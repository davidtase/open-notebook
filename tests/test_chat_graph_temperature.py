"""F4: chat turns answered from retrieved passages run at a fixed temperature
(``OPEN_NOTEBOOK_CHAT_SEARCH_TEMPERATURE``, default 0.0)."""

from unittest.mock import AsyncMock, patch

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig

from open_notebook.graphs import chat as chat_mod
from open_notebook.graphs.chat import call_model_with_messages, search_temperature

ENV = "OPEN_NOTEBOOK_CHAT_SEARCH_TEMPERATURE"


def _run(retrieved):
    model = GenericFakeChatModel(messages=iter([AIMessage(content="Answer.")]))
    provision = AsyncMock(return_value=model)
    state = {
        "messages": [HumanMessage(content="q")],
        "notebook": None,
        "context": None,
        "context_config": None,
        "model_override": None,
        "retrieved": retrieved,
    }
    with patch.object(chat_mod, "provision_langchain_model", new=provision):
        out = call_model_with_messages(state, RunnableConfig(configurable={}))  # type: ignore[arg-type]
    assert out["messages"].content == "Answer."
    call = provision.await_args
    assert call is not None
    return call.kwargs


def test_search_temperature_default_zero(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    assert search_temperature() == 0.0
    kwargs = _run("## T [source:a]\n\n[P1]\ntext")
    assert kwargs["temperature"] == 0.0
    assert kwargs["max_tokens"] == 8192


def test_search_temperature_env_value(monkeypatch):
    monkeypatch.setenv(ENV, "0.3")
    assert _run("[P1]\ntext")["temperature"] == 0.3


def test_search_temperature_env_empty_keeps_provider_default(monkeypatch):
    monkeypatch.setenv(ENV, "")
    assert search_temperature() is None
    assert "temperature" not in _run("[P1]\ntext")


def test_search_temperature_invalid_falls_back_to_zero(monkeypatch):
    monkeypatch.setenv(ENV, "warm")
    assert search_temperature() == 0.0


@pytest.mark.parametrize("retrieved", [None, ""])
def test_search_temperature_not_set_without_retrieved(monkeypatch, retrieved):
    monkeypatch.delenv(ENV, raising=False)
    kwargs = _run(retrieved)
    assert "temperature" not in kwargs
    assert kwargs["max_tokens"] == 8192


# --- B20: full-content turn after quote-first turns -------------------------


def _system_prompt(messages, retrieved=None) -> str:
    model = GenericFakeChatModel(messages=iter([AIMessage(content="Answer.")]))
    seen = {}

    async def provision(payload, *args, **kwargs):
        seen["payload"] = payload
        return model

    state = {
        "messages": messages,
        "notebook": None,
        "context": None,
        "context_config": None,
        "model_override": None,
        "retrieved": retrieved,
    }
    with patch.object(chat_mod, "provision_langchain_model", new=provision):
        call_model_with_messages(state, RunnableConfig(configurable={}))  # type: ignore[arg-type]
    return seen["payload"]


QUOTE_ANSWER = AIMessage(content='<quotes>\n[1] P2 "text"\n</quotes>\nIt says so [1].')


def test_has_quote_history():
    assert chat_mod.has_quote_history([HumanMessage(content="q"), QUOTE_ANSWER])
    assert not chat_mod.has_quote_history(
        [HumanMessage(content="<quotes>"), AIMessage(content="Old [source:a].")]
    )


def test_full_turn_after_quote_turns_warns_against_bare_markers():
    prompt = _system_prompt(
        [HumanMessage(content="q1"), QUOTE_ANSWER, HumanMessage(content="q2")]
    )
    assert "never cite with bare numbers" in prompt
    assert "Bare numbered markers" in prompt


def test_no_bare_marker_warning_without_quote_history_or_in_search_turns():
    assert "bare numbers" not in _system_prompt([HumanMessage(content="q")])
    prompt = _system_prompt(
        [HumanMessage(content="q1"), QUOTE_ANSWER, HumanMessage(content="q2")],
        retrieved="[P1]\ntext",
    )
    assert "bare numbers" not in prompt
