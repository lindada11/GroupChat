"""Shared message-posting service used by HTTP and channel adapters.

The browser and future external channels must enter
the same path so mention parsing, transcript persistence and agent dispatch do
not drift apart.  Keeping this small service outside the FastAPI route also
lets an adapter post a message without making an in-process HTTP request.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from .agent_wakeup import WakeChain
from .mention import parse_mentions, strip_mentions
from .store import DataStore, Message, Quote


class MessagePostError(ValueError):
    """A message cannot be posted to the requested channel/member."""


async def post_channel_message(
    registry,
    store: DataStore,
    channel_id: str,
    *,
    author: str,
    text: str,
    quotes: Iterable[Quote] | None = None,
    message_id: str | None = None,
    allow_delegation: bool = False,
) -> tuple[Message, list[str]]:
    """Persist one human message and dispatch any mentioned agents.

    ``message_id`` is optional so an adapter can reserve an id before
    persisting the message.  That lets the adapter suppress the immediate
    outbound echo of a message that originated in the same channel.
    """

    roster = registry.roster(channel_id)
    if roster is None:
        raise MessagePostError(f"unknown channel {channel_id}")

    author_spec = roster.member(author)
    if author_spec is None:
        raise MessagePostError(f"unknown author {author}")
    if author_spec.kind != "human":
        raise MessagePostError("only human members post via this service")

    text = text.strip()
    if not text:
        raise MessagePostError("message text is empty")

    known = {member.name for member in roster.members}
    mentions = parse_mentions(text, known)
    quote_list = list(quotes or [])
    msg = Message(
        id=message_id or uuid.uuid4().hex[:16],
        team=channel_id,
        author=author,
        author_kind="human",
        text=text,
        mentions=mentions,
        avatar=author_spec.avatar,
        quotes=quote_list,
    )
    agent_mentions = [
        name
        for name in mentions
        if (roster.member(name) and roster.member(name).kind == "external_cli")
    ]
    async with store.conversation_lock(channel_id):
        await store.append_message(msg)
        bridge = await registry.get_or_create_bridge(channel_id) if agent_mentions else None
        if bridge is not None:
            clean_text = strip_mentions(text)
            shared_chain = WakeChain()
            for name in agent_mentions:
                bridge.schedule_turn(
                    name, clean_text, requester=author, quotes=quote_list,
                    message_id=msg.id, allow_delegation=allow_delegation,
                    wake_chain=shared_chain.for_root(name),
                )
    return msg, agent_mentions
