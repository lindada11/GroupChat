"""Member context routes (per-channel): inspect, compress, clear, trace."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

router = APIRouter(tags=["context"])


@router.get("/channels/{channel_id}/runs")
async def list_runs(channel_id: str, request: Request):
    bridge = await request.app.state.registry.get_or_create_bridge(channel_id)
    if bridge is None:
        raise HTTPException(404, "unknown channel")
    return {"runs": await bridge.task_runs()}


@router.post("/channels/{channel_id}/runs/{turn_id}/retry")
async def retry_run(channel_id: str, turn_id: str, request: Request):
    store = request.app.state.store
    async with store.conversation_lock(channel_id):
        bridge = await request.app.state.registry.get_or_create_bridge(channel_id)
        if bridge is None:
            raise HTTPException(404, "unknown channel")
        try:
            bridge.retry_turn(turn_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


@router.get("/channels/{channel_id}/members/{name}/context")
async def get_context(channel_id: str, name: str, request: Request):
    registry = request.app.state.registry
    bridge = await registry.get_or_create_bridge(channel_id)
    if bridge is None:
        raise HTTPException(404, f"unknown channel {channel_id}")
    turns = await bridge.member_context(name)
    return {"name": name, "turns": turns, "pending_inputs": bridge.pending_inputs(name)}


@router.get("/channels/{channel_id}/members/{name}/trace")
async def get_trace(channel_id: str, name: str, turn_id: str, request: Request):
    registry = request.app.state.registry
    bridge = await registry.get_or_create_bridge(channel_id)
    if bridge is None:
        raise HTTPException(404, f"unknown channel {channel_id}")
    events = await bridge.member_trace(name, turn_id)
    return {"name": name, "turn_id": turn_id, "events": events}


@router.post("/channels/{channel_id}/members/{name}/context/compact")
async def compact_context(channel_id: str, name: str, request: Request):
    registry = request.app.state.registry
    bridge = await registry.get_or_create_bridge(channel_id)
    if bridge is None:
        raise HTTPException(404, f"unknown channel {channel_id}")
    try:
        result = await bridge.compact_member_context(name)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"name": name, "compacted": result}


@router.post("/channels/{channel_id}/members/{name}/context/clear")
async def clear_context(channel_id: str, name: str, request: Request):
    registry = request.app.state.registry
    bridge = await registry.get_or_create_bridge(channel_id)
    if bridge is None:
        raise HTTPException(404, f"unknown channel {channel_id}")
    try:
        result = await bridge.clear_member_context(name)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"name": name, "cleared": result}
