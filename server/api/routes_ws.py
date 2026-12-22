"""WebSocket route: live message + member-execution-event stream (per-channel)."""

from __future__ import annotations

from fastapi import APIRouter, WebSocket

router = APIRouter(tags=["ws"])


@router.websocket("/ws/{channel_id}")
async def ws_channel(websocket: WebSocket, channel_id: str):
    hub = websocket.app.state.hub
    # Accept the chat stream before starting a cold Agent bridge.  Starting a
    # JiuwenSwarm runtime can take several seconds; making the WebSocket
    # handshake wait made the channel look like it could not be opened.  The
    # member API starts the bridge when the roster is loaded, and posting a
    # message starts it as a fallback.
    registry = websocket.app.state.registry
    if registry.channel_spec(channel_id) is None:
        await websocket.close(code=1008, reason=f"unknown channel {channel_id}")
        return
    await hub.serve(websocket, channel_id)
