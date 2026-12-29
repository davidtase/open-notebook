import asyncio
import traceback
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from loguru import logger
from pydantic import BaseModel, Field

from api.routers._chat_shared import (
    SSE_HEADERS,
    ChatMessage,
    SuccessResponse,
    extract_chat_messages,
    get_session_or_404,
    sse_chat_turn,
    sse_error_event,
    sse_event,
)
from open_notebook.database.repository import ensure_record_id, repo_query
from open_notebook.domain.notebook import ChatSession, Notebook
from open_notebook.exceptions import (
    NotFoundError,
    OpenNotebookError,
)
from open_notebook.graphs.chat import graph as chat_graph
from open_notebook.utils import token_count
from open_notebook.utils.citations import MessageCitations, build_citations
from open_notebook.utils.context_builder import build_notebook_context
from open_notebook.utils.graph_utils import (
    get_session_message_count,
    invoke_chat_turn,
)
from open_notebook.utils.retrieval import (
    RetrievalResult,
    format_passages,
    retrieve_chunks,
)

router = APIRouter()


# Request/Response models
class CreateSessionRequest(BaseModel):
    notebook_id: str = Field(..., description="Notebook ID to create session for")
    title: Optional[str] = Field(None, description="Optional session title")
    model_override: Optional[str] = Field(
        None, description="Optional model override for this session"
    )


class UpdateSessionRequest(BaseModel):
    title: Optional[str] = Field(None, description="New session title")
    model_override: Optional[str] = Field(
        None, description="Model override for this session"
    )


class ChatSessionResponse(BaseModel):
    id: str = Field(..., description="Session ID")
    title: str = Field(..., description="Session title")
    notebook_id: Optional[str] = Field(None, description="Notebook ID")
    created: str = Field(..., description="Creation timestamp")
    updated: str = Field(..., description="Last update timestamp")
    message_count: Optional[int] = Field(
        None, description="Number of messages in session"
    )
    model_override: Optional[str] = Field(
        None, description="Model override for this session"
    )


class ChatSessionWithMessagesResponse(ChatSessionResponse):
    messages: List[ChatMessage] = Field(
        default_factory=list, description="Session messages"
    )


class ExecuteChatRequest(BaseModel):
    session_id: str = Field(..., description="Chat session ID")
    message: str = Field(..., description="User message content")
    context: Dict[str, Any] = Field(
        ..., description="Chat context with sources and notes"
    )
    model_override: Optional[str] = Field(
        None, description="Optional model override for this message"
    )


class ExecuteChatResponse(BaseModel):
    session_id: str = Field(..., description="Session ID")
    messages: List[ChatMessage] = Field(..., description="Updated message list")


class BuildContextRequest(BaseModel):
    notebook_id: str = Field(..., description="Notebook ID")
    context_config: Dict[str, Any] = Field(..., description="Context configuration")


class BuildContextResponse(BaseModel):
    context: Dict[str, Any] = Field(..., description="Built context data")
    token_count: int = Field(..., description="Estimated token count")
    char_count: int = Field(..., description="Character count")


@router.get("/chat/sessions", response_model=List[ChatSessionResponse])
async def get_sessions(notebook_id: str = Query(..., description="Notebook ID")):
    """Get all chat sessions for a notebook."""
    try:
        # Get notebook to verify it exists
        notebook = await Notebook.get(notebook_id)
        if not notebook:
            raise HTTPException(status_code=404, detail="Notebook not found")

        # Get sessions for this notebook
        sessions_list = await notebook.get_chat_sessions()

        results = []
        for session in sessions_list:
            session_id = str(session.id)

            # Get message count from LangGraph state
            msg_count = await get_session_message_count(chat_graph, session_id)

            results.append(
                ChatSessionResponse(
                    id=session.id or "",
                    title=session.title or "Untitled Session",
                    notebook_id=notebook_id,
                    created=str(session.created),
                    updated=str(session.updated),
                    message_count=msg_count,
                    model_override=getattr(session, "model_override", None),
                )
            )

        return results
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Notebook not found")
    except HTTPException:
        raise
    except OpenNotebookError:
        raise
    except Exception as e:
        logger.error(f"Error fetching chat sessions: {str(e)}")
        raise HTTPException(
            status_code=500, detail=f"Error fetching chat sessions: {str(e)}"
        )


@router.post("/chat/sessions", response_model=ChatSessionResponse)
async def create_session(request: CreateSessionRequest):
    """Create a new chat session."""
    try:
        # Verify notebook exists
        notebook = await Notebook.get(request.notebook_id)
        if not notebook:
            raise HTTPException(status_code=404, detail="Notebook not found")

        # Create new session
        session = ChatSession(
            title=request.title
            or f"Chat Session {asyncio.get_event_loop().time():.0f}",
            model_override=request.model_override,
        )
        await session.save()

        # Relate session to notebook
        await session.relate_to_notebook(request.notebook_id)

        return ChatSessionResponse(
            id=session.id or "",
            title=session.title or "",
            notebook_id=request.notebook_id,
            created=str(session.created),
            updated=str(session.updated),
            message_count=0,
            model_override=session.model_override,
        )
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Notebook not found")
    except HTTPException:
        raise
    except OpenNotebookError:
        raise
    except Exception as e:
        logger.error(f"Error creating chat session: {str(e)}")
        raise HTTPException(
            status_code=500, detail=f"Error creating chat session: {str(e)}"
        )


@router.get(
    "/chat/sessions/{session_id}", response_model=ChatSessionWithMessagesResponse
)
async def get_session(session_id: str):
    """Get a specific session with its messages."""
    try:
        # Get session (normalizes the ID and 404s if missing)
        full_session_id, session = await get_session_or_404(session_id)

        # Get session state from LangGraph to retrieve messages
        # Use sync get_state() in a thread since SqliteSaver doesn't support async
        thread_state = await asyncio.to_thread(
            chat_graph.get_state,
            config=RunnableConfig(configurable={"thread_id": full_session_id}),
        )

        # Extract messages from state
        messages: list[ChatMessage] = []
        if thread_state and thread_state.values and "messages" in thread_state.values:
            messages = extract_chat_messages(thread_state.values["messages"])

        # Find notebook_id (we need to query the relationship)
        notebook_query = await repo_query(
            "SELECT out FROM refers_to WHERE in = $session_id",
            {"session_id": ensure_record_id(full_session_id)},
        )

        notebook_id = notebook_query[0]["out"] if notebook_query else None

        if not notebook_id:
            # This might be an old session created before API migration
            logger.warning(
                f"No notebook relationship found for session {session_id} - may be an orphaned session"
            )

        return ChatSessionWithMessagesResponse(
            id=session.id or "",
            title=session.title or "Untitled Session",
            notebook_id=notebook_id,
            created=str(session.created),
            updated=str(session.updated),
            message_count=len(messages),
            messages=messages,
            model_override=getattr(session, "model_override", None),
        )
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Session not found")
    except HTTPException:
        raise
    except OpenNotebookError:
        raise
    except Exception as e:
        logger.error(f"Error fetching session: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Error fetching session: {str(e)}")


@router.put("/chat/sessions/{session_id}", response_model=ChatSessionResponse)
async def update_session(session_id: str, request: UpdateSessionRequest):
    """Update session title."""
    try:
        # Get session (normalizes the ID and 404s if missing)
        full_session_id, session = await get_session_or_404(session_id)

        update_data = request.model_dump(exclude_unset=True)

        if "title" in update_data:
            session.title = update_data["title"]

        if "model_override" in update_data:
            session.model_override = update_data["model_override"]

        await session.save()

        # Find notebook_id
        notebook_query = await repo_query(
            "SELECT out FROM refers_to WHERE in = $session_id",
            {"session_id": ensure_record_id(full_session_id)},
        )
        notebook_id = notebook_query[0]["out"] if notebook_query else None

        # Get message count from LangGraph state
        msg_count = await get_session_message_count(chat_graph, full_session_id)

        return ChatSessionResponse(
            id=session.id or "",
            title=session.title or "",
            notebook_id=notebook_id,
            created=str(session.created),
            updated=str(session.updated),
            message_count=msg_count,
            model_override=session.model_override,
        )
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Session not found")
    except HTTPException:
        raise
    except OpenNotebookError:
        raise
    except Exception as e:
        logger.error(f"Error updating session: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Error updating session: {str(e)}")


@router.delete("/chat/sessions/{session_id}", response_model=SuccessResponse)
async def delete_session(session_id: str):
    """Delete a chat session."""
    try:
        # Get session (normalizes the ID and 404s if missing)
        _full_session_id, session = await get_session_or_404(session_id)

        await session.delete()

        return SuccessResponse(success=True, message="Session deleted successfully")
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Session not found")
    except HTTPException:
        raise
    except OpenNotebookError:
        raise
    except Exception as e:
        logger.error(f"Error deleting session: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Error deleting session: {str(e)}")


SHORT_QUERY_WORDS = 6
MAX_RETRIEVAL_QUERY_CHARS = 300


def _retrieval_query(message: str, history: List[Any]) -> str:
    """The search query for a turn: the message, with the previous question
    prepended when the message is a short follow-up ("And the limits?")."""
    query = message.strip()
    if len(query.split()) <= SHORT_QUERY_WORDS:
        previous = next(
            (
                m.content
                for m in reversed(history)
                if getattr(m, "type", None) == "human" and isinstance(m.content, str)
            ),
            None,
        )
        if previous:
            query = f"{previous.strip()} {query}"
    return (
        query[-MAX_RETRIEVAL_QUERY_CHARS:]
        if len(query) > MAX_RETRIEVAL_QUERY_CHARS
        else query
    )


async def _notebook_source_ids(notebook_id: str) -> set[str]:
    rows = await repo_query(
        "SELECT VALUE in FROM reference WHERE out = $nb",
        {"nb": ensure_record_id(notebook_id)},
    )
    return {str(r) for r in rows or []}


async def _retrieve_for_turn(
    notebook: Optional[Notebook],
    context: Dict[str, Any],
    search_ids: List[str],
    message: str,
    history: List[Any],
) -> Tuple[Optional[str], Optional[RetrievalResult]]:
    """Retrieve passages for the "search" sources of a notebook chat turn.

    Only sources linked to the session's notebook are searched. Returns
    (formatted passages or None, retrieval result or None). When nothing is
    found the sources' full content is merged into ``context["sources"]``
    instead (old behavior), so the turn still has its context.
    """
    if not notebook or not notebook.id or not search_ids:
        return None, None
    try:
        allowed = await _notebook_source_ids(notebook.id)
    except Exception as e:
        logger.warning(f"Could not list notebook sources for retrieval: {e}")
        allowed = set()
    scope = [sid for sid in dict.fromkeys(search_ids) if str(sid) in allowed]
    if not scope:
        return None, None

    query = _retrieval_query(message, history)
    try:
        result = await retrieve_chunks(query, scope, mode="auto")
    except Exception as e:
        logger.warning(f"Chunk retrieval failed: {e!r}")
        result = RetrievalResult([], {}, "none")
    if result.chunks:
        return format_passages(result.chunks), result

    logger.warning(
        f"Retrieval found no passages for {len(scope)} source(s); "
        "falling back to their full content"
    )
    fallback, _ = await build_notebook_context(
        notebook, {"sources": {sid: "full content" for sid in scope}, "notes": {}}
    )
    sources = context.get("sources")
    context["sources"] = [
        *(sources if isinstance(sources, list) else []),
        *fallback["sources"],
    ]
    return None, result


async def _prepare_chat_turn(
    request: ExecuteChatRequest,
) -> Tuple[
    str,
    ChatSession,
    Dict[str, Any],
    HumanMessage,
    Optional[str],
    Optional[RetrievalResult],
]:
    """Load session + notebook + checkpointed state and append the question.

    Sources the client sent under ``context["search_sources"]`` are searched
    for this question (``retrieve_chunks``); the passages go into
    ``state["retrieved"]`` for the system prompt.

    Returns (full_session_id, session, state_values, user_message,
    model_override, retrieval result or None). Raises like
    ``get_session_or_404`` / ``Notebook.get``.
    """
    # Verify session exists (normalizes the ID and 404s if missing)
    full_session_id, session = await get_session_or_404(request.session_id)

    # Fetch notebook linked to this session
    notebook_query = await repo_query(
        "SELECT out FROM refers_to WHERE in = $session_id",
        {"session_id": ensure_record_id(full_session_id)},
    )
    notebook = None
    if notebook_query:
        notebook = await Notebook.get(notebook_query[0]["out"])

    # Determine model override (per-request override takes precedence over session-level)
    model_override = (
        request.model_override
        if request.model_override is not None
        else getattr(session, "model_override", None)
    )

    # Get current state
    # Use sync get_state() in a thread since SqliteSaver doesn't support async
    current_state = await asyncio.to_thread(
        chat_graph.get_state,
        config=RunnableConfig(configurable={"thread_id": full_session_id}),
    )

    # Prepare state for execution
    state_values = current_state.values if current_state else {}
    state_values["messages"] = state_values.get("messages", [])

    context = dict(request.context or {})
    search_ids = [str(i) for i in (context.pop("search_sources", None) or [])]
    retrieved, retrieval = await _retrieve_for_turn(
        notebook, context, search_ids, request.message, state_values["messages"]
    )

    state_values["context"] = context
    state_values["notebook"] = notebook
    state_values["model_override"] = model_override
    # Always set: passages of an earlier turn must not stick in the checkpoint.
    state_values["retrieved"] = retrieved

    # Explicit id so a failed turn can remove it from the checkpoint.
    user_message = HumanMessage(content=request.message, id=str(uuid4()))
    state_values["messages"].append(user_message)

    return (
        full_session_id,
        session,
        state_values,
        user_message,
        model_override,
        retrieval,
    )


def _retrieval_event(retrieval: RetrievalResult) -> Dict[str, Any]:
    event: Dict[str, Any] = {
        "type": "retrieval",
        "mode_used": retrieval.mode_used,
        "chunks": [
            {
                "id": c.id,
                "source_id": c.source_id,
                "order": c.order,
                "score": round(c.score, 4),
            }
            for c in retrieval.chunks
        ],
        "timings_ms": retrieval.timings_ms,
    }
    if not retrieval.chunks:
        event["fallback"] = "full content"
    return event


def _turn_config(full_session_id: str, model_override: Optional[str]) -> RunnableConfig:
    return RunnableConfig(
        configurable={"thread_id": full_session_id, "model_id": model_override}
    )


async def _attach_citations(
    full_session_id: str,
    result_state: Dict[str, Any],
    retrieval: Optional[RetrievalResult],
) -> Optional[MessageCitations]:
    """Verify the answer's quotes against this turn's passages and store them.

    Saved on the AI message as ``additional_kwargs["citations"]`` (same
    message id, content unchanged) via ``update_state``. Never raises: any
    failure is logged and the turn goes on without citations.
    """
    if retrieval is None or not retrieval.chunks:
        return None
    try:
        messages = result_state.get("messages") or []
        if not messages or getattr(messages[-1], "type", None) != "ai":
            return None
        msg = messages[-1]
        content = msg.content if isinstance(msg.content, str) else str(msg.content)
        citations = await asyncio.to_thread(build_citations, content, retrieval.chunks)
        updated = msg.model_copy(
            update={
                "additional_kwargs": {
                    **(msg.additional_kwargs or {}),
                    "citations": citations.model_dump(),
                }
            }
        )
        await asyncio.to_thread(
            chat_graph.update_state,
            RunnableConfig(configurable={"thread_id": full_session_id}),
            {"messages": [updated]},
            as_node="agent",
        )
        messages[-1] = updated
        return citations
    except Exception as e:
        logger.warning(f"Could not build chat citations: {e!r}")
        return None


@router.post("/chat/execute", response_model=ExecuteChatResponse)
async def execute_chat(request: ExecuteChatRequest):
    """Execute a chat request and get AI response."""
    try:
        (
            full_session_id,
            session,
            state_values,
            user_message,
            model_override,
            retrieval,
        ) = await _prepare_chat_turn(request)

        # Execute chat graph in a thread so the synchronous LangGraph invoke
        # (SqliteSaver checkpoints are sync) doesn't block the event loop and
        # freeze the rest of the API while the LLM responds. Mirrors the
        # get_state() calls above.
        # invoke_chat_turn also drops the question from the checkpoint when the
        # turn fails, so a retry doesn't add it twice.
        result = await asyncio.to_thread(
            invoke_chat_turn,
            chat_graph,
            state_values,
            _turn_config(full_session_id, model_override),
            user_message,
        )
        await _attach_citations(full_session_id, result, retrieval)

        # Update session timestamp
        await session.save()

        # Convert messages to response format
        messages = extract_chat_messages(result.get("messages", []))

        return ExecuteChatResponse(session_id=request.session_id, messages=messages)
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Session not found")
    except HTTPException:
        raise
    except OpenNotebookError:
        raise
    except Exception as e:
        # Log detailed error with context for debugging
        logger.error(
            f"Error executing chat: {str(e)}\n"
            f"  Session ID: {request.session_id}\n"
            f"  Model override: {request.model_override}\n"
            f"  Traceback:\n{traceback.format_exc()}"
        )
        raise HTTPException(status_code=500, detail=f"Error executing chat: {str(e)}")


async def _stream_chat_events(
    full_session_id: str,
    state_values: Dict[str, Any],
    user_message: HumanMessage,
    model_override: Optional[str],
    retrieval: Optional[RetrievalResult] = None,
) -> AsyncGenerator[str, None]:
    """SSE body for /chat/execute/stream: [retrieval], ai_message deltas,
    [citations], complete."""
    try:
        if retrieval is not None:
            yield sse_event(_retrieval_event(retrieval))
        result: Dict[str, Any] = {}
        streamed = False
        async for kind, value in sse_chat_turn(
            chat_graph,
            state_values,
            _turn_config(full_session_id, model_override),
            user_message,
        ):
            if kind == "token":
                streamed = True
                yield sse_event({"type": "ai_message", "content": value})
            else:
                result = value or {}

        # Model didn't stream tokens: send the answer in one event.
        if not streamed and result.get("messages"):
            msg = result["messages"][-1]
            if getattr(msg, "type", None) == "ai":
                yield sse_event({"type": "ai_message", "content": msg.content})

        citations = await _attach_citations(full_session_id, result, retrieval)
        if citations is not None:
            yield sse_event(
                {
                    "type": "citations",
                    "message_id": result["messages"][-1].id,
                    **citations.model_dump(),
                }
            )

        yield sse_event({"type": "complete"})
    except Exception as e:
        yield sse_error_event(e, "chat")


@router.post("/chat/execute/stream")
async def execute_chat_stream(request: ExecuteChatRequest):
    """Execute a chat turn, streaming the answer as Server-Sent Events.

    Events: ``{"type": "retrieval", "mode_used", "chunks", "timings_ms"}``
    first when "search" sources were retrieved, then
    ``{"type": "ai_message", "content": <delta>}`` per token, then (search
    turns only) ``{"type": "citations", "message_id", "quotes", "passages",
    "marker_map", "unresolved_markers", ...}`` (``MessageCitations``, also
    saved on the message), then ``{"type": "complete"}``; on failure
    ``{"type": "error", "message": ...}``.
    """
    try:
        (
            full_session_id,
            session,
            state_values,
            user_message,
            model_override,
            retrieval,
        ) = await _prepare_chat_turn(request)

        # Update session timestamp
        await session.save()

        return StreamingResponse(
            _stream_chat_events(
                full_session_id, state_values, user_message, model_override, retrieval
            ),
            media_type="text/event-stream",
            headers=SSE_HEADERS,
        )
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Session not found")
    except HTTPException:
        raise
    except OpenNotebookError:
        raise
    except Exception as e:
        logger.error(f"Error starting chat stream: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Error executing chat: {str(e)}")


@router.post("/chat/context", response_model=BuildContextResponse)
async def build_context(request: BuildContextRequest):
    """Build context for a notebook based on context configuration."""
    try:
        # Verify notebook exists
        notebook = await Notebook.get(request.notebook_id)
        if not notebook:
            raise HTTPException(status_code=404, detail="Notebook not found")

        context_data, total_content = await build_notebook_context(
            notebook, request.context_config
        )

        char_count = len(total_content)
        estimated_tokens = token_count(total_content) if total_content else 0

        return BuildContextResponse(
            context=context_data, token_count=estimated_tokens, char_count=char_count
        )
    except HTTPException:
        raise
    except OpenNotebookError:
        raise
    except Exception as e:
        logger.error(f"Error building context: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Error building context: {str(e)}")
