import asyncio
from typing import Any, Callable

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessageChunk, BaseMessage, RemoveMessage
from langchain_core.runnables import RunnableConfig
from loguru import logger

from open_notebook.utils.text_utils import extract_text_content


def with_token_streaming(model: Any) -> Any:
    """Let LangGraph ``stream_mode="messages"`` see the model's tokens.

    Esperanto's ``to_langchain()`` passes ``streaming=False`` explicitly, and
    langchain-core treats an explicit False as "never stream", even when a
    streaming callback handler is attached. Clearing the explicit flag restores
    the default: a plain ``invoke`` still makes one non-streaming request, and
    under ``graph.stream(..., stream_mode="messages")`` tokens are streamed.
    """
    if (
        isinstance(model, BaseChatModel)
        and "streaming" in model.model_fields_set
        and getattr(model, "streaming", None) is False
    ):
        model = model.model_copy()
        model.model_fields_set.discard("streaming")
    return model


async def get_session_message_count(graph, session_id: str) -> int:
    """Get message count from LangGraph state, returns 0 on error."""
    try:
        # Use sync get_state() in a thread (SqliteSaver doesn't support async)
        thread_state = await asyncio.to_thread(
            graph.get_state,
            config=RunnableConfig(configurable={"thread_id": session_id}),
        )
        if thread_state and thread_state.values and "messages" in thread_state.values:
            return len(thread_state.values["messages"])
    except Exception as e:
        logger.warning(f"Could not fetch message count for session {session_id}: {e}")
    return 0


def discard_unanswered_message(graph, thread_id: str, message: BaseMessage) -> None:
    """Remove a user message whose turn failed from the thread's checkpoint.

    LangGraph checkpoints the graph input before running the nodes, so when the
    model call fails the question stays in history with no answer, and a retry
    adds it a second time. Synchronous (SqliteSaver). Best-effort: never raises,
    so it can't mask the original error.
    """
    if not message.id:
        return
    try:
        config = RunnableConfig(configurable={"thread_id": thread_id})
        state = graph.get_state(config)
        messages = (state.values or {}).get("messages", []) if state else []
        if any(getattr(m, "id", None) == message.id for m in messages):
            graph.update_state(config, {"messages": [RemoveMessage(id=message.id)]})
    except Exception:
        logger.exception(f"Could not discard unanswered message in {thread_id}")


def invoke_chat_turn(
    graph, state: dict, config: RunnableConfig, user_message: BaseMessage
) -> Any:
    """Run one chat turn; if it fails, drop the unanswered question.

    Synchronous on purpose: call it via asyncio.to_thread so the invoke and the
    rollback run together in the worker thread, even if the request task is
    cancelled while waiting (client disconnect).
    """
    try:
        # LangGraph accepts a partial state dict at runtime, but its typed
        # signature requires the full state type.
        return graph.invoke(input=state, config=config)
    except Exception:
        thread_id = config.get("configurable", {}).get("thread_id")
        if thread_id:
            discard_unanswered_message(graph, thread_id, user_message)
        raise


def stream_chat_turn(
    graph,
    state: dict,
    config: RunnableConfig,
    user_message: BaseMessage,
    on_token: Callable[[str], None],
) -> Any:
    """Run one chat turn, calling ``on_token`` with each streamed text delta.

    Same contract as ``invoke_chat_turn`` (sync, run via asyncio.to_thread;
    failed turn drops the unanswered question) but uses LangGraph's
    ``stream_mode="messages"``. Returns the thread's final state values.
    """
    try:
        for chunk, _meta in graph.stream(
            input=state, config=config, stream_mode="messages"
        ):
            if isinstance(chunk, AIMessageChunk):
                text = extract_text_content(chunk.content)
                if text:
                    on_token(text)
        return graph.get_state(config).values
    except Exception:
        thread_id = config.get("configurable", {}).get("thread_id")
        if thread_id:
            discard_unanswered_message(graph, thread_id, user_message)
        raise
