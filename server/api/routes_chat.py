"""Chat message routes (per-channel)."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from ..chat_service import MessagePostError, post_channel_message
from ..store import Quote

router = APIRouter(tags=["chat"])


class QuoteIn(BaseModel):
    id: str
    author: str
    text: str


class PostMessage(BaseModel):
    author: str
    text: str
    quotes: list[QuoteIn] = Field(default_factory=list)
    allow_delegation: bool = False


@router.get("/channels/{channel_id}/messages")
async def list_messages(channel_id: str, request: Request, limit: int = 100):
    store = request.app.state.store
    return {"messages": await store.list_messages(channel_id, limit)}


@router.get("/channels/{channel_id}/messages/search")
async def search_messages(
    channel_id: str,
    request: Request,
    q: str = Query("", max_length=1000),
    limit: int = Query(50, ge=1, le=500),
    author: str | None = Query(None),
    day: date | None = Query(None),
):
    registry = request.app.state.registry
    if registry.channel_spec(channel_id) is None:
        raise HTTPException(404, f"unknown channel {channel_id}")
    messages = await request.app.state.store.search_messages(
        channel_id, q, limit=limit, author=author, day=day.isoformat() if day else None,
    )
    return {"query": q, "messages": messages}


@router.get("/channels/{channel_id}/messages/{message_id}")
async def message_context(
    channel_id: str,
    message_id: str,
    request: Request,
    before: int = Query(5, ge=0, le=50),
    after: int = Query(5, ge=0, le=50),
):
    registry = request.app.state.registry
    if registry.channel_spec(channel_id) is None:
        raise HTTPException(404, f"unknown channel {channel_id}")
    result = await request.app.state.store.message_context(
        channel_id, message_id, before=before, after=after
    )
    if result is None:
        raise HTTPException(404, f"message not found: {message_id}")
    if archive_id := result["message"].get("archive_id"):
        result["runs"] = request.app.state.store.archive_runs(channel_id, archive_id)
    return result


@router.get("/channels/{channel_id}/transcript/days")
async def transcript_days(channel_id: str, request: Request):
    registry = request.app.state.registry
    if registry.channel_spec(channel_id) is None:
        raise HTTPException(404, f"unknown channel {channel_id}")
    return {"days": request.app.state.store.transcript_days(channel_id)}


@router.delete("/channels/{channel_id}/messages")
async def clear_messages(channel_id: str, request: Request):
    registry = request.app.state.registry
    if registry.channel_spec(channel_id) is None:
        raise HTTPException(404, f"unknown channel {channel_id}")
    store = request.app.state.store
    async with store.conversation_lock(channel_id):
        result = await store.clear_messages(channel_id)
    return {"ok": True, **result}


@router.post("/channels/{channel_id}/conversation/reset")
async def reset_conversation(channel_id: str, request: Request):
    """Clear the chat and start fresh Agent sessions in this project channel.

    The project directory, code, group files and notice are preserved.  This
    is the explicit boundary between two conversations that happen to use the
    same project directory.
    """
    registry = request.app.state.registry
    if registry.channel_spec(channel_id) is None:
        raise HTTPException(404, f"unknown channel {channel_id}")
    store = request.app.state.store
    async with store.conversation_lock(channel_id):
        bridge = await registry.get_or_create_bridge(channel_id)
        try:
            context = await bridge.reset_conversation()
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        messages = await store.clear_messages(channel_id)
    return {"ok": True, **context, **messages}


@router.post("/channels/{channel_id}/conversation/archive")
async def archive_conversation(channel_id: str, request: Request):
    store = request.app.state.store
    async with store.conversation_lock(channel_id):
        bridge = await request.app.state.registry.get_or_create_bridge(channel_id)
        if bridge is None:
            raise HTTPException(404, "unknown channel")
        try:
            return await bridge.reset_conversation(archive=True)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc


@router.get("/channels/{channel_id}/archives")
async def list_archives(channel_id: str, request: Request):
    if request.app.state.registry.channel_spec(channel_id) is None:
        raise HTTPException(404, "unknown channel")
    return {"archives": request.app.state.store.archives(channel_id)}


@router.get("/channels/{channel_id}/archives/{archive_id}")
async def read_archive(channel_id: str, archive_id: str, request: Request):
    if request.app.state.registry.channel_spec(channel_id) is None:
        raise HTTPException(404, "unknown channel")
    messages = request.app.state.store.archive_messages(channel_id, archive_id)
    if messages is None:
        raise HTTPException(404, "unknown archive")
    return {"messages": messages, "runs": request.app.state.store.archive_runs(channel_id, archive_id)}


@router.post("/channels/{channel_id}/messages")
async def post_message(channel_id: str, body: PostMessage, request: Request):
    registry = request.app.state.registry
    store = request.app.state.store
    try:
        msg, agent_mentions = await post_channel_message(
            registry,
            store,
            channel_id,
            author=body.author,
            text=body.text,
            quotes=[Quote(id=q.id, author=q.author, text=q.text) for q in body.quotes],
            allow_delegation=body.allow_delegation,
        )
    except MessagePostError as exc:
        message = str(exc)
        status = 404 if message.startswith("unknown channel") or message.startswith("unknown author") else 400
        raise HTTPException(status, message) from exc

    return {"ok": True, "id": msg.id, "mentions": agent_mentions}


class TriggerProactiveBody(BaseModel):
    members: list[str] | None = Field(default=None, max_length=20)


@router.post("/channels/{channel_id}/proactive/trigger")
async def trigger_proactive(channel_id: str, request: Request, body: TriggerProactiveBody | None = None):
    """Manually ask the configured channel Agents to inspect new messages."""
    registry = request.app.state.registry
    bridge = await registry.get_or_create_bridge(channel_id)
    if bridge is None:
        raise HTTPException(404, f"unknown channel {channel_id}")
    try:
        result = await bridge.trigger_proactive_scans_if_new(manual=True, members=body.members if body else None)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, **result}
