"""Shared helpers for the chat and source-chat routers.

Both `api/routers/chat.py` and `api/routers/source_chat.py` operate on
`chat_session` records linked to their parent (notebook or source) via the
`refers_to` relation, and both convert LangGraph state messages into API
response models. This module holds the single definition of those pieces.

Behavior notes:
- The helpers raise exactly what the previously inlined blocks raised
  (`NotFoundError` propagates from `ObjectModel.get`, `HTTPException(404)` for
  a missing relation), so each router's existing try/except arms keep mapping
  them to the same status codes and messages as before.
"""

import asyncio
import json
from typing import Any, AsyncGenerator, Iterable, List, Optional, Tuple

from fastapi import HTTPException
from langchain_core.messages import BaseMessage
from langchain_core.runnables import RunnableConfig
from loguru import logger
from pydantic import BaseModel, Field

from open_notebook.database.repository import ensure_record_id, repo_query
from open_notebook.domain.notebook import ChatSession, Source
from open_notebook.exceptions import OpenNotebookError
from open_notebook.utils.citations import MessageCitations
from open_notebook.utils.error_classifier import classify_error
from open_notebook.utils.graph_utils import stream_chat_turn

# "no-transform" stops gzip in the Next.js /api rewrite (and other proxies)
# from buffering the whole stream before the browser sees any event.
SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

# Turns whose client went away keep running to the end (checkpoint saved);
# hold a reference so the bridging task isn't garbage-collected meanwhile.
_running_turns: set[asyncio.Task] = set()


# Shared response models
class ChatMessage(BaseModel):
    id: str = Field(..., description="Message ID")
    type: str = Field(..., description="Message type (human|ai)")
    content: str = Field(..., description="Message content")
    timestamp: Optional[str] = Field(None, description="Message timestamp")
    citations: Optional[MessageCitations] = Field(
        None,
        description="Verified quotes of an answer built on retrieved passages (F4)",
    )


class SuccessResponse(BaseModel):
    success: bool = Field(True, description="Operation success status")
    message: str = Field(..., description="Success message")


def normalize_record_id(table: str, record_id: str) -> str:
    """Ensure a record ID carries its table prefix (`table:id`)."""
    prefix = f"{table}:"
    return record_id if record_id.startswith(prefix) else f"{prefix}{record_id}"


async def get_source_or_404(source_id: str) -> Tuple[str, Source]:
    """Normalize a source ID and fetch the source, 404 if missing."""
    full_source_id = normalize_record_id("source", source_id)
    source = await Source.get(full_source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    return full_source_id, source


async def get_session_or_404(session_id: str) -> Tuple[str, ChatSession]:
    """Normalize a session ID and fetch the chat session, 404 if missing."""
    full_session_id = normalize_record_id("chat_session", session_id)
    session = await ChatSession.get(full_session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return full_session_id, session


async def get_verified_source_session(
    source_id: str, session_id: str
) -> Tuple[str, Source, str, ChatSession]:
    """Verify the source exists, the session exists, and the session refers to
    the source. Returns the normalized IDs plus both records."""
    full_source_id, source = await get_source_or_404(source_id)
    full_session_id, session = await get_session_or_404(session_id)

    relation_query = await repo_query(
        "SELECT * FROM refers_to WHERE in = $session_id AND out = $source_id",
        {
            "session_id": ensure_record_id(full_session_id),
            "source_id": ensure_record_id(full_source_id),
        },
    )
    if not relation_query:
        raise HTTPException(status_code=404, detail="Session not found for this source")

    return full_source_id, source, full_session_id, session


def message_citations(msg: Any) -> Optional[MessageCitations]:
    """Citations stored on an AI message (``additional_kwargs["citations"]``)."""
    if getattr(msg, "type", None) != "ai":
        return None
    raw = (getattr(msg, "additional_kwargs", None) or {}).get("citations")
    if not raw:
        return None
    try:
        return MessageCitations.model_validate(raw)
    except Exception as e:
        logger.warning(f"Ignoring invalid stored citations: {e!r}")
        return None


def extract_chat_messages(raw_messages: Iterable[Any]) -> List[ChatMessage]:
    """Convert LangGraph/LangChain state messages into `ChatMessage` models."""
    messages: List[ChatMessage] = []
    for msg in raw_messages:
        messages.append(
            ChatMessage(
                id=getattr(msg, "id", f"msg_{len(messages)}"),
                type=msg.type if hasattr(msg, "type") else "unknown",
                content=msg.content if hasattr(msg, "content") else str(msg),
                timestamp=None,  # LangChain messages don't have timestamps by default
                citations=message_citations(msg),
            )
        )
    return messages


def sse_event(event: dict) -> str:
    """Format one Server-Sent Event line."""
    return f"data: {json.dumps(event)}\n\n"


def sse_error_event(e: Exception, where: str) -> str:
    """SSE error event with a user-facing message (typed errors keep theirs)."""
    if isinstance(e, OpenNotebookError):
        message = str(e)
    else:
        _, message = classify_error(e)
    logger.error(f"Error in {where} streaming: {str(e)}")
    return sse_event({"type": "error", "message": message})


async def sse_chat_turn(
    graph, state: dict, config: RunnableConfig, user_message: BaseMessage
) -> AsyncGenerator[Tuple[str, Any], None]:
    """Run one checkpointed chat turn in a thread, streaming its tokens.

    Yields ``("token", text)`` for each text delta as the model produces it,
    then ``("done", final_state_values)``. A failed turn raises (after
    ``stream_chat_turn`` dropped the unanswered question). If the consumer
    stops early (client disconnect), the turn still runs to the end.
    """
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[Optional[str]] = asyncio.Queue()

    def on_token(text: str) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, text)

    task = asyncio.ensure_future(
        asyncio.to_thread(
            stream_chat_turn, graph, state, config, user_message, on_token
        )
    )
    _running_turns.add(task)
    task.add_done_callback(_running_turns.discard)
    # Runs after every token callback the thread scheduled (FIFO), so the
    # sentinel is always the last queue item.
    task.add_done_callback(lambda _t: queue.put_nowait(None))

    while (text := await queue.get()) is not None:
        yield ("token", text)
    yield ("done", await task)
