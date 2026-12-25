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


RECENT_REPLY_INTERVAL = 3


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
    """Persist a human message, route it, and notify recent conversation participants.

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

    agent_names = {member.name for member in roster.agent_members}
    explicit = parse_mentions(text, agent_names)
    coordinator = roster.primary_agent_name
    primary = coordinator if not explicit else ""
    quote_list = list(quotes or [])
    async with store.conversation_lock(channel_id):
        prior = await store.load_history(channel_id, RECENT_REPLY_INTERVAL) if agent_names and not explicit else []
        latest_agent = next(
            (item["author"] for item in reversed(prior)
             if item["author_kind"] == "external_cli" and item["author"] in agent_names),
            "",
        )
        coordinator_was_last = bool(not explicit and coordinator and latest_agent == coordinator)
        deferred_reader = latest_agent if (not explicit and latest_agent and latest_agent != coordinator) else ""
        deferred_primary = bool(primary and deferred_reader)
        initial_recipients = explicit or ([primary] if primary and not deferred_primary else [])
        msg = Message(
            id=message_id or uuid.uuid4().hex[:16],
            team=channel_id,
            author=author,
            author_kind="human",
            text=text,
            mentions=initial_recipients,
            avatar=author_spec.avatar,
            quotes=quote_list,
        )
        recent = await store.append_message(msg, recent_limit=RECENT_REPLY_INTERVAL if agent_names else 0)
        excluded = set(explicit) | ({coordinator} if coordinator else set())
        if explicit:
            readers = list(dict.fromkeys(
                item["author"] for item in recent
                if item["author_kind"] == "external_cli" and item["author"] in agent_names and item["author"] not in excluded
            ))
        else:
            recent_latest = next(
                (item["author"] for item in reversed(recent)
                 if item["author_kind"] == "external_cli" and item["author"] in agent_names),
                "",
            )
            readers = [recent_latest] if (recent_latest and recent_latest not in excluded and not coordinator_was_last) else []
        use_deferred_primary = bool(not explicit and primary and readers)
        recipients = explicit or ([primary] if primary and not use_deferred_primary else [])
        bridge = await registry.get_or_create_bridge(channel_id) if recipients or readers or primary else None
        if bridge is not None:
            clean_text = strip_mentions(text)
            shared_chain = WakeChain()
            for name in recipients:
                bridge.schedule_turn(
                    name, clean_text, requester=author, quotes=quote_list,
                    message_id=msg.id, allow_delegation=allow_delegation,
                    wake_chain=shared_chain.for_root(name),
                    delivery="primary" if name == primary else "direct",
                )
            reader_tasks = [
                bridge.schedule_turn(
                    name, text, requester=author, quotes=quote_list,
                    message_id=msg.id,
                    delivery="context_fallback" if use_deferred_primary else "context",
                )
                for name in readers
            ]
            if use_deferred_primary:
                bridge.schedule_primary_fallback(
                    primary,
                    reader_tasks,
                    clean_text,
                    requester=author,
                    quotes=quote_list,
                    message_id=msg.id,
                    allow_delegation=allow_delegation,
                )
    return msg, recipients
