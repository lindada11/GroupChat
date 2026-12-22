"""WebSocket fan-out.

Each connected client subscribes to a team's message stream.  The hub keeps a
reference to the :class:`~server.store.DataStore` and, for agent members, a
live update channel (tool calls / text deltas) keyed by channel.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import WebSocket

from .store import DataStore


class Hub:
    def __init__(self, store: DataStore) -> None:
        self.store = store
        # team -> queues carrying live agent execution events for that channel.
        # Subscribing at team scope means members added after a WS connects are
        # visible immediately, while the team key still prevents cross-channel
        # leakage when member names repeat.
        self._team_events: dict[str, list[asyncio.Queue]] = {}
    async def serve(self, ws: WebSocket, team: str, members: list[str] | None = None) -> None:
        await ws.accept()
        q = self.store.subscribe(team)
        # ``members`` remains in the signature for callers from older builds;
        # event delivery is intentionally channel-scoped now.
        # One queue per channel lets the client receive live execution events
        # for members that are added while this WebSocket remains open.
        event_q = self.subscribe_team_events(team)

        async def send_store_item(item: dict) -> None:
            if item.get("__groupchat_control__") == "history_reset":
                await ws.send_text(json.dumps({"type": "history", "messages": [], "reset": True, "conversation": item.get("conversation", False)}))
            else:
                await ws.send_text(json.dumps({"type": "message", "message": item}))

        try:
            # send recent history first
            history = await self.store.list_messages(team, limit=100)
            await ws.send_text(json.dumps({"type": "history", "messages": history}))
            while True:
                # one waiter per source queue; recreated each pass so a fired
                # future doesn't linger as a ghost after we drain the queue.
                #
                # IMPORTANT: when a producer does ``put_nowait`` on an *empty*
                # queue, asyncio hands the item straight to the waiting getter —
                # the item is never placed in the queue's internal buffer. So we
                # must read the completed getter futures' results (below); draining
                # via ``get_nowait`` alone would only see buffered items and
                # silently drop the one that woke the getter. That drop was the
                # bug that made agent replies never reach the chat window live
                # (the reply was persisted, but the WS fan-out lost it).
                msg_fut = asyncio.ensure_future(q.get())
                event_fut = asyncio.ensure_future(event_q.get())
                all_futs = [msg_fut, event_fut]
                done, _pending = await asyncio.wait(
                    all_futs, timeout=25.0, return_when=asyncio.FIRST_COMPLETED
                )
                # cancel the waiters that didn't fire, and await them so their
                # CancelledError is absorbed (otherwise asyncio complains about
                # never-retrieved exceptions / pending tasks).
                for fut in all_futs:
                    if not fut.done():
                        fut.cancel()
                await asyncio.gather(*all_futs, return_exceptions=True)
                if not done:
                    await ws.send_text(json.dumps({"type": "ping"}))
                    continue
                # first, deliver whatever the *fired* getters already pulled
                # out of their queues (these items are in the future results,
                # not in the buffers).
                if msg_fut.done() and not msg_fut.cancelled():
                    try:
                        msg = msg_fut.result()
                        await send_store_item(msg)
                    except Exception:
                        pass
                if event_fut.done() and not event_fut.cancelled():
                    try:
                        payload = event_fut.result()
                        await ws.send_text(json.dumps({"type": "member_event", **payload}))
                    except Exception:
                        pass
                # then drain anything else that buffered while we were sending,
                # so bursts stay ordered and nothing is left for the next pass.
                while not event_q.empty():
                    payload = event_q.get_nowait()
                    await ws.send_text(json.dumps({"type": "member_event", **payload}))
                while not q.empty():
                    msg = q.get_nowait()
                    await send_store_item(msg)
        except Exception:
            pass
        finally:
            self.store.unsubscribe(team, q)
            self._unsubscribe_team_events(team, event_q)
            try:
                await ws.close()
            except Exception:
                pass

    # --- live agent execution events ---
    def subscribe_team_events(self, team: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1024)
        self._team_events.setdefault(team, []).append(q)
        return q

    def _unsubscribe_team_events(self, team: str, q: asyncio.Queue) -> None:
        subs = self._team_events.get(team, [])
        if q in subs:
            subs.remove(q)
        if not subs:
            self._team_events.pop(team, None)

    async def emit_member_event(self, team: str, member_name: str, event: dict[str, Any]) -> None:
        payload = {"member": member_name, "event": event}
        for q in list(self._team_events.get(team, [])):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass
