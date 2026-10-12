"""Token streaming for notebook chat and source chat (F0f).

A tiny checkpointed graph shaped like the chat graphs, whose node calls a fake
LangChain chat model the same way the real nodes do
(``with_token_streaming(model).invoke(payload, config=config)``).
"""

import json
import sqlite3
from typing import Annotated, TypedDict
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from open_notebook.utils.graph_utils import stream_chat_turn, with_token_streaming

ANSWER = "Rayleigh scattering makes the sky look blue at noon."


class _State(TypedDict, total=False):
    messages: Annotated[list, add_messages]
    source_id: str
    model_override: str
    context_indicators: dict
    context: dict
    notebook: object


class _Boom(Exception):
    pass


def _graph(answers: list):
    """Checkpointed graph; each turn pops one answer ("" -> the model fails)."""

    def node(state, config: RunnableConfig):
        answer = answers.pop(0)
        if not answer:
            raise _Boom("model down")
        model = GenericFakeChatModel(messages=iter([AIMessage(content=answer)]))
        reply = with_token_streaming(model).invoke(state["messages"], config=config)
        return {
            "messages": AIMessage(content=reply.content, id=reply.id),
            "context_indicators": {
                "sources": ["source:1"],
                "insights": [],
                "notes": [],
            },
        }

    builder = StateGraph(_State)
    builder.add_node("agent", node)
    builder.add_edge(START, "agent")
    builder.add_edge("agent", END)
    saver = SqliteSaver(sqlite3.connect(":memory:", check_same_thread=False))
    return builder.compile(checkpointer=saver)


def _history(graph, thread_id):
    state = graph.get_state(RunnableConfig(configurable={"thread_id": thread_id}))
    return [(m.type, m.content) for m in state.values.get("messages", [])]


def _sse(text: str) -> list:
    return [
        json.loads(line[len("data: ") :])
        for line in text.splitlines()
        if line.startswith("data: ")
    ]


# --- with_token_streaming -----------------------------------------------------


def test_with_token_streaming_clears_explicit_false():
    from langchain_openai import ChatOpenAI

    model = ChatOpenAI(model="m", api_key="x", base_url="http://x/v1", streaming=False)
    assert "streaming" in model.model_fields_set

    patched = with_token_streaming(model)

    assert "streaming" not in patched.model_fields_set
    assert "streaming" in model.model_fields_set  # original untouched
    assert not patched._streaming_disabled()


def test_with_token_streaming_leaves_other_models_alone():
    model = GenericFakeChatModel(messages=iter([]))
    assert with_token_streaming(model) is model
    sentinel = object()
    assert with_token_streaming(sentinel) is sentinel


# --- stream_chat_turn ---------------------------------------------------------


def test_stream_chat_turn_emits_tokens_and_saves_turn():
    graph = _graph([ANSWER])
    config = RunnableConfig(configurable={"thread_id": "t"})
    question = HumanMessage(content="why blue?", id="h1")
    tokens: list[str] = []

    values = stream_chat_turn(
        graph, {"messages": [question]}, config, question, tokens.append
    )

    assert len(tokens) > 1
    assert "".join(tokens) == ANSWER
    assert values["messages"][-1].content == ANSWER
    assert _history(graph, "t") == [("human", "why blue?"), ("ai", ANSWER)]


def test_stream_chat_turn_failure_rolls_back_question():
    graph = _graph([""])
    config = RunnableConfig(configurable={"thread_id": "t"})
    question = HumanMessage(content="why blue?", id="h1")

    with pytest.raises(_Boom):
        stream_chat_turn(graph, {"messages": [question]}, config, question, print)

    assert _history(graph, "t") == []


# --- POST /api/chat/execute/stream --------------------------------------------


@pytest.fixture
def client():
    from api.main import app

    return TestClient(app)


def _patched_chat(graph):
    session = MagicMock(model_override=None, save=AsyncMock())
    return (
        patch("api.routers.chat.chat_graph", graph),
        patch(
            "api.routers.chat.get_session_or_404",
            new=AsyncMock(return_value=("chat_session:n", session)),
        ),
        patch("api.routers.chat.repo_query", new=AsyncMock(return_value=[])),
    )


def test_execute_stream_sends_deltas_then_complete(client):
    graph = _graph([ANSWER])
    p1, p2, p3 = _patched_chat(graph)
    payload = {"session_id": "chat_session:n", "message": "why blue?", "context": {}}
    with p1, p2, p3:
        resp = client.post("/api/chat/execute/stream", json=payload)

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    # Proxies (Next.js /api rewrite) must not gzip-buffer the stream.
    assert "no-transform" in resp.headers["cache-control"]
    events = _sse(resp.text)
    deltas = [e["content"] for e in events if e["type"] == "ai_message"]
    assert len(deltas) > 1
    assert "".join(deltas) == ANSWER
    assert events[-1] == {"type": "complete"}
    assert _history(graph, "chat_session:n") == [("human", "why blue?"), ("ai", ANSWER)]


def test_execute_stream_error_event_and_rollback(client):
    graph = _graph([""])
    p1, p2, p3 = _patched_chat(graph)
    payload = {"session_id": "chat_session:n", "message": "why blue?", "context": {}}
    with p1, p2, p3:
        resp = client.post("/api/chat/execute/stream", json=payload)

    events = _sse(resp.text)
    assert events[-1]["type"] == "error"
    assert events[-1]["message"]
    assert not any(e["type"] == "complete" for e in events)
    assert _history(graph, "chat_session:n") == []


def test_execute_stream_unknown_session_is_404(client):
    with patch(
        "api.routers._chat_shared.ChatSession.get", new=AsyncMock(return_value=None)
    ):
        resp = client.post(
            "/api/chat/execute/stream",
            json={"session_id": "nope", "message": "q", "context": {}},
        )
    assert resp.status_code == 404


# --- source chat SSE ----------------------------------------------------------


@pytest.mark.asyncio
async def test_source_chat_stream_sends_deltas():
    from api.routers.source_chat import stream_source_chat_response

    graph = _graph([ANSWER])
    with patch("api.routers.source_chat.source_chat_graph", graph):
        events = [
            json.loads(chunk[len("data: ") :])
            async for chunk in stream_source_chat_response(
                "chat_session:s", "source:1", "why blue?"
            )
        ]

    types = [e["type"] for e in events]
    assert types[0] == "user_message"
    assert types[-2:] == ["context_indicators", "complete"]
    deltas = [e["content"] for e in events if e["type"] == "ai_message"]
    assert len(deltas) > 1
    assert "".join(deltas) == ANSWER
