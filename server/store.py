"""In-memory message store + group file storage.

Messages are kept in memory (a bounded ring per team) and persisted as
append-only, human-readable daily Markdown transcripts under
``<project_dir>/.groupchat/channels/<channel_id>/transcript/``. A legacy JSONL
file is supported only as a migration fallback. Group files land under the
same channel namespace so that agents (whose cwd is the project dir) can
perceive the current chat's files directly.
"""

from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import os
import re
import shutil
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import AsyncIterator, Callable

import aiofiles

from .channel_storage import validated_relative_folder

log = logging.getLogger("groupchat.store")


@dataclass
class Quote:
    """A message quoted when dispatching a turn ("see what X said, then do Y").

    Carried as a structured field on :class:`Message` (not mixed into body
    text) so that @-mention parsing only fires on the real task text — quoting
    codex in a turn dispatched to claude-code does NOT also wake codex.
    """
    id: str
    author: str
    text: str

    def to_dict(self) -> dict:
        return {"id": self.id, "author": self.author, "text": self.text}


@dataclass
class Message:
    id: str
    team: str
    author: str  # member name
    author_kind: str  # "human" | "external_cli"
    text: str
    mentions: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    avatar: str = ""
    quotes: list[Quote] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "team": self.team,
            "author": self.author,
            "author_kind": self.author_kind,
            "text": self.text,
            "mentions": self.mentions,
            "created_at": self.created_at,
            "avatar": self.avatar,
            "quotes": [q.to_dict() for q in self.quotes],
        }


@dataclass
class GroupFile:
    id: str
    team: str
    name: str
    size: int
    mime: str
    path: str
    uploaded_by: str
    created_at: float = field(default_factory=time.time)
    folder: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "team": self.team,
            "name": self.name,
            "size": self.size,
            "mime": self.mime,
            "uploaded_by": self.uploaded_by,
            "created_at": self.created_at,
            "folder": self.folder,
        }


def _exclusive_move(source: Path, destination: Path) -> None:
    """Move ``source`` to ``destination`` without overwriting an existing file."""
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"destination already exists: {destination}")
    try:
        if sys.platform == "win32":
            os.link(source, destination)
        else:
            os.link(source, destination, follow_symlinks=False)
    except (NotImplementedError, OSError) as exc:
        if isinstance(exc, FileExistsError):
            raise
        # Fallback for filesystems without hard links (e.g. FAT32/exFAT/cross-device).
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(f"destination already exists: {destination}") from exc
        shutil.copy2(source, destination)
    try:
        source.unlink()
    except OSError:
        destination.unlink(missing_ok=True)
        raise


class DataStore:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self._messages: dict[str, list[Message]] = {}
        self._files: dict[str, list[GroupFile]] = {}
        self._subs: dict[str, list[asyncio.Queue]] = {}
        self._lock = asyncio.Lock()
        self._file_lock = asyncio.Lock()
        self._conversation_locks: dict[str, asyncio.Lock] = {}
        # resolver: channel_id -> files_dir (set by app lifespan once registry is up)
        self._files_dir_for: Callable[[str], Path | None] | None = None
        # resolver: channel_id -> transcript_dir (set by app lifespan)
        self._transcript_dir_for: Callable[[str], Path | None] | None = None

    def set_files_dir_resolver(self, fn: Callable[[str], Path | None]) -> None:
        """Register a callback that maps a channel id to its group files dir."""
        self._files_dir_for = fn

    def set_transcript_dir_resolver(self, fn: Callable[[str], Path | None]) -> None:
        """Register a callback that maps a channel id to its transcript dir."""
        self._transcript_dir_for = fn

    def _team_dir(self, team: str) -> Path:
        d = self.data_dir / team
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _msg_path(self, team: str) -> Path:
        """Legacy jsonl path (pre-transcript layout); used only as a migration source."""
        return self._team_dir(team) / "messages.jsonl"

    def _transcript_dir(self, team: str) -> Path:
        """Transcript dir for a channel.

        Falls back to ``<data_dir>/<team>/transcript/`` if no resolver (so the
        store works standalone in tests); the app wires the project-dir resolver
        in production so agents (cwd = project dir) can read it.
        """
        if self._transcript_dir_for is not None:
            d = self._transcript_dir_for(team)
            if d is not None:
                d.mkdir(parents=True, exist_ok=True)
                return d
        d = self._team_dir(team) / "transcript"
        d.mkdir(exist_ok=True)
        return d

    def _transcript_path(self, team: str, ts: float) -> Path:
        """Per-day file for a timestamp: ``transcript/YYYY-MM-DD.md`` (local date)."""
        day = datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
        return self._transcript_dir(team) / f"{day}.md"

    def _files_dir(self, team: str) -> Path:
        """Resolve the files dir for a channel.

        Prefers the channel's scoped project files dir (so agents perceive
        uploaded files); falls back to ``<data_dir>/<team>/files/``.
        """
        if self._files_dir_for is not None:
            d = self._files_dir_for(team)
            if d is not None:
                d.mkdir(parents=True, exist_ok=True)
                return d
        d = self._team_dir(team) / "files"
        d.mkdir(exist_ok=True)
        return d

    async def append_message(self, msg: Message, *, recent_limit: int = 0) -> list[dict]:
        """Append a message and optionally return the messages immediately before it."""
        async with self._lock:
            cached = self._messages.get(msg.team, [])
            recent: list[dict] = []
            if recent_limit:
                recent = ([item.to_dict() for item in cached[-recent_limit:]] if len(cached) >= recent_limit
                          else await self.load_history(msg.team, recent_limit))
            # --- canonical store: per-day markdown transcript ---
            # One file per local day under the channel-scoped project namespace.
            # Appended atomically inside the lock so concurrent writers (multi-
            # agent replies + human posts) never interleave. The WS fan-out
            # happens *after* the write, so any client seeing the message can
            # be sure it's already on disk for an agent to read.
            path = self._transcript_path(msg.team, msg.created_at)
            path.parent.mkdir(parents=True, exist_ok=True)
            seg = self._format_segment(msg)
            async with aiofiles.open(path, "a", encoding="utf-8") as f:
                await f.write(seg)
            self._messages.setdefault(msg.team, []).append(msg)
            if len(self._messages[msg.team]) > 2000:
                self._messages[msg.team] = self._messages[msg.team][-2000:]
            # Publish while the store lock is held so a concurrent clear cannot
            # enqueue a message after its history-reset marker.  This keeps a
            # browser connected during a clear operation consistent with the
            # transcript on disk.
            await self._publish(msg)
            return recent

    async def load_history(self, team: str, limit: int = 100) -> list[dict]:
        """Read recent messages back from the per-day transcript files.

        Scans files newest-day first, parsing markdown segments into message
        dicts, until ``limit`` are collected. Falls back to the legacy jsonl
        if the transcript dir is empty (e.g. before migration ran).
        """
        tdir = self._transcript_dir(team)
        files = sorted(tdir.glob("*.md"), reverse=True) if tdir.exists() else []
        out: list[dict] = []
        for f in files:
            msgs = self._parse_transcript_file(f, team)
            out = msgs + out  # prepend older day's messages
            if len(out) >= limit:
                break
        if out:
            return out[-limit:]
        # nothing in transcript yet — try legacy jsonl (pre-migration)
        return await self._load_legacy_jsonl(team, limit)

    async def list_messages(self, team: str, limit: int = 100) -> list[dict]:
        return await self.load_history(team, limit)

    def conversation_lock(self, team: str) -> asyncio.Lock:
        return self._conversation_locks.setdefault(team, asyncio.Lock())

    def _archive_root(self, team: str) -> Path:
        return self._transcript_dir(team).parent / "archives"

    async def archive_conversation(
        self, team: str, traces: Path, runs: list[dict], reset_runtime: Callable[[], int],
    ) -> tuple[str | None, int]:
        async with self._lock:
            transcript = self._transcript_dir(team)
            legacy = self._msg_path(team)
            if not any(transcript.glob("*.md")) and not any(traces.glob("*/*.json")) and not legacy.exists():
                return None, reset_runtime()
            archive_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
            destination = self._archive_root(team) / archive_id
            destination.mkdir(parents=True)
            moved: list[tuple[Path, Path]] = []
            manifest = destination / "runs.json"
            try:
                manifest.write_text(json.dumps(runs, ensure_ascii=False), encoding="utf-8")
                for source in (transcript, traces, legacy):
                    if source.exists():
                        target = destination / source.name
                        if source == legacy:
                            shutil.move(source, target)
                        else:
                            source.rename(target)
                        moved.append((source, target))
                sessions_cleared = reset_runtime()
            except Exception:
                for source, target in reversed(moved):
                    if source == legacy:
                        shutil.move(target, source)
                    else:
                        target.rename(source)
                manifest.unlink(missing_ok=True)
                destination.rmdir()
                raise
            self._messages.pop(team, None)
            self._publish_history_reset(team, conversation=True)
            return archive_id, sessions_cleared

    def archives(self, team: str) -> list[dict]:
        root = self._archive_root(team)
        if not root.exists():
            return []
        return [
            {"id": path.name, "created_at": datetime.strptime(path.name[:15], "%Y%m%d-%H%M%S").timestamp()}
            for path in sorted(root.iterdir(), reverse=True)
            if path.is_dir() and re.fullmatch(r"\d{8}-\d{6}-[a-f0-9]{8}", path.name)
        ]

    def archive_messages(self, team: str, archive_id: str) -> list[dict] | None:
        if not re.fullmatch(r"\d{8}-\d{6}-[a-f0-9]{8}", archive_id):
            return None
        directory = self._archive_root(team) / archive_id
        if not directory.is_dir():
            return None
        messages = [
            message for path in sorted((directory / "transcript").glob("*.md"))
            for message in self._parse_transcript_file(path, team)
        ]
        if not messages and (directory / "messages.jsonl").is_file():
            messages = [json.loads(line) for line in (directory / "messages.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        return [{**message, "archive_id": archive_id} for message in messages]

    def archive_runs(self, team: str, archive_id: str) -> list[dict]:
        if not re.fullmatch(r"\d{8}-\d{6}-[a-f0-9]{8}", archive_id):
            return []
        path = self._archive_root(team) / archive_id / "runs.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def _transcript_files(self, team: str) -> list[Path]:
        """Return transcript files in chronological order."""
        tdir = self._transcript_dir(team)
        return sorted(tdir.glob("*.md")) if tdir.exists() else []

    async def _load_all_messages(self, team: str) -> list[dict]:
        """Load the complete on-disk history for read-only retrieval.

        The in-memory ring is deliberately not used here: it is bounded for
        runtime efficiency, while search and context lookup must be able to
        reach older messages too.  The per-day markdown transcript is the
        source of truth; legacy JSONL is only a migration fallback.
        """
        out: list[dict] = []
        for path in self._transcript_files(team):
            out.extend(self._parse_transcript_file(path, team))
        if out:
            return out
        # Keep this fallback bounded enough to avoid an accidental enormous
        # allocation while still covering the practical legacy store.
        return await self._load_legacy_jsonl(team, limit=2_000_000)

    @staticmethod
    def _search_text(message: dict) -> str:
        """Build the human-visible text searched by the group-history API."""
        parts = [
            str(message.get("author", "")),
            str(message.get("text", "")),
            " ".join(str(item) for item in message.get("mentions", [])),
        ]
        for quote in message.get("quotes", []) or []:
            if isinstance(quote, dict):
                parts.extend([str(quote.get("author", "")), str(quote.get("text", ""))])
        return "\n".join(parts)

    async def search_messages(
        self,
        team: str,
        query: str,
        *,
        limit: int = 50,
        author: str | None = None,
        day: str | None = None,
    ) -> list[dict]:
        """Search the persisted transcript, newest matching message first.

        Search is intentionally a simple case-insensitive substring search.
        It is predictable for both humans and agents, works without an
        external index, and can later be backed by FTS without changing the
        API contract.
        """
        needle = query.strip().casefold()
        if not needle and not author and not day:
            return []
        author_needle = author.strip().casefold() if author else ""
        messages = await self._load_all_messages(team)
        for archive in self.archives(team):
            messages.extend(self.archive_messages(team, archive["id"]) or [])
        messages.sort(key=lambda message: message.get("created_at", 0))
        matches: list[dict] = []
        for message in reversed(messages):
            if author_needle and author_needle not in str(message.get("author", "")).casefold():
                continue
            if day and datetime.fromtimestamp(message["created_at"]).date().isoformat() != day:
                continue
            if needle not in self._search_text(message).casefold():
                continue
            matches.append(message)
            if len(matches) >= max(1, min(limit, 500)):
                break
        return matches

    async def message_context(
        self,
        team: str,
        message_id: str,
        *,
        before: int = 5,
        after: int = 5,
    ) -> dict | None:
        """Return one persisted message together with nearby messages."""
        messages = await self._load_all_messages(team)
        if not any(message.get("id") == message_id for message in messages):
            for archive in self.archives(team):
                archived = self.archive_messages(team, archive["id"]) or []
                if any(message.get("id") == message_id for message in archived):
                    messages = archived
                    break
        index = next(
            (i for i, message in enumerate(messages) if message.get("id") == message_id),
            None,
        )
        if index is None:
            return None
        before = max(0, min(before, 50))
        after = max(0, min(after, 50))
        return {
            "message": messages[index],
            "before": messages[max(0, index - before):index],
            "after": messages[index + 1:index + 1 + after],
        }

    def transcript_days(self, team: str) -> list[dict]:
        """List available transcript days, newest day first."""
        days: list[dict] = []
        for path in reversed(self._transcript_files(team)):
            days.append({
                "date": path.stem,
                "messages": len(self._parse_transcript_file(path, team)),
            })
        return days

    async def clear_messages(self, team: str) -> dict[str, int]:
        """Remove only a channel's chat messages and transcript history.

        Agent traces, group files, and the channel notice intentionally live
        in separate stores and are left untouched.  The legacy JSONL file is
        removed as well so an old message store cannot reappear after restart.
        """
        async with self._lock:
            in_memory = self._messages.pop(team, [])
            transcript_dir = self._transcript_dir(team)
            transcript_files = [
                path for path in transcript_dir.glob("*.md") if path.is_file()
            ]
            disk_count = sum(
                len(self._parse_transcript_file(path, team))
                for path in transcript_files
            )
            legacy = self._msg_path(team)
            legacy_count = 0
            if legacy.exists():
                try:
                    legacy_count = sum(
                        1
                        for line in legacy.read_text(encoding="utf-8").splitlines()
                        if line.strip()
                    )
                except OSError:
                    legacy_count = 0

            removed_files = 0
            for path in transcript_files:
                try:
                    path.unlink()
                    removed_files += 1
                except FileNotFoundError:
                    pass
            if legacy.exists():
                try:
                    legacy.unlink()
                    removed_files += 1
                except FileNotFoundError:
                    pass

            # A control payload is consumed by the WS hub as a fresh empty
            # history frame, rather than being rendered as a chat message.
            self._publish_history_reset(team)
            return {
                "messages_cleared": max(len(in_memory), disk_count, legacy_count),
                "files_removed": removed_files,
            }

    # --- transcript markdown format / parse ---
    def _format_segment(self, msg: Message) -> str:
        """Render one message as a markdown segment for the transcript file.

        ::

            <!-- id:HEX mentions:["x"] quotes:[{...}] -->
            ## YYYY-MM-DD HH:MM:SS · author avatar
            ↳ 引用 author：text…
            body

            ---

        The HTML-comment header carries the structured fields (id, mentions,
        quotes) so the parser can round-trip them exactly; the markdown body
        is for humans + agents reading the file directly.
        """
        ts = datetime.fromtimestamp(msg.created_at).strftime("%Y-%m-%d %H:%M:%S")
        comment = f"<!-- id:{msg.id}"
        if msg.mentions:
            comment += " mentions:" + json.dumps(msg.mentions, ensure_ascii=False)
        if msg.quotes:
            comment += " quotes:" + json.dumps(
                [{"id": q.id, "author": q.author, "text": q.text} for q in msg.quotes],
                ensure_ascii=False,
            )
        comment += " -->"
        header = f"## {ts} · {msg.author} {msg.avatar}".rstrip()
        lines = [comment, header]
        for q in msg.quotes:
            snippet = q.text.replace("\n", " ").strip()
            if len(snippet) > 80:
                snippet = snippet[:80] + "…"
            lines.append(f"↳ 引用 {q.author}：{snippet}")
        lines.append(msg.text)
        lines.append("")
        lines.append("---")
        lines.append("")
        return "\n".join(lines) + "\n"

    _COMMENT_RE = re.compile(r"^<!--\s*id:([A-Za-z0-9_-]+)(.*)-->$")

    @staticmethod
    def _parse_comment_rest(rest: str) -> tuple[list, list]:
        """Parse the ``mentions:[...] quotes:[...]`` tail of a comment line.

        Splits on the `` quotes:`` separator (member names never contain that
        token) so the mentions array is bounded correctly even when the quotes
        JSON contains ``]`` characters (e.g. a quoted text like "[truncated]").
        """
        rest = rest.strip()
        mentions_str = quotes_str = ""
        if " quotes:" in rest:
            left, quotes_str = rest.split(" quotes:", 1)
            if left.startswith("mentions:"):
                mentions_str = left[len("mentions:"):].strip()
        elif rest.startswith("mentions:"):
            mentions_str = rest[len("mentions:"):].strip()
        import json as _json
        mentions = _json.loads(mentions_str) if mentions_str else []
        quotes = _json.loads(quotes_str) if quotes_str else []
        return mentions, quotes

    def _parse_transcript_file(self, path: Path, team: str) -> list[dict]:
        """Parse a per-day transcript file into message dicts (chronological)."""
        try:
            raw = path.read_text(encoding="utf-8")
        except Exception:
            return []
        out: list[dict] = []
        cur: dict | None = None
        body_lines: list[str] = []
        state = "out"  # out | header | body
        lines = raw.splitlines()
        next_content = ""
        boundaries: set[int] = set()
        for index in range(len(lines) - 1, -1, -1):
            line = lines[index].strip()
            if line == "---" and (not next_content or self._COMMENT_RE.fullmatch(next_content)):
                boundaries.add(index)
            if line:
                next_content = line
        quote_lines = 0
        for index, line in enumerate(lines):
            if state == "out":
                m = self._COMMENT_RE.match(line.strip())
                if not m:
                    continue
                mentions, quotes = self._parse_comment_rest(m.group(2))
                quote_lines = len(quotes)
                cur = {
                    "id": m.group(1),
                    "mentions": mentions,
                    "quotes": quotes,
                    "team": team,
                }
                body_lines = []
                state = "header"
                continue
            if state == "header":
                # "## YYYY-MM-DD HH:MM:SS · author avatar"
                rest = line.lstrip("#").strip()
                ts_part, sep, after = rest.partition(" · ")
                if sep:
                    tokens = after.split()
                    avatar = tokens[-1] if len(tokens) > 1 else ""
                    author = after[: -len(avatar)].strip() if avatar else after.strip()
                else:
                    ts_part, author, avatar = rest, "", ""
                try:
                    created = datetime.strptime(ts_part, "%Y-%m-%d %H:%M:%S").timestamp()
                except ValueError:
                    created = 0.0
                cur["created_at"] = created
                cur["author"] = author
                cur["avatar"] = avatar
                cur["author_kind"] = "human" if author == "you" else "external_cli"
                state = "body"
                continue
            if state == "body":
                if index in boundaries:
                    cur["text"] = "\n".join(body_lines).strip()
                    out.append(cur)
                    cur = None
                    state = "out"
                    continue
                # skip the quote display lines (data already in the comment)
                if quote_lines and line.startswith("↳ 引用 "):
                    quote_lines -= 1
                    continue
                body_lines.append(line)
        # handle a trailing segment without a closing ---
        if cur is not None:
            cur["text"] = "\n".join(body_lines).strip()
            out.append(cur)
        return out

    async def _load_legacy_jsonl(self, team: str, limit: int) -> list[dict]:
        path = self._msg_path(team)
        if not path.exists():
            return []
        try:
            async with aiofiles.open(path, "r", encoding="utf-8") as f:
                raw = await f.read()
        except Exception:
            return []
        return [json.loads(ln) for ln in raw.splitlines() if ln.strip()][-limit:]

    async def migrate_legacy(self, team: str) -> None:
        """Import old ``data/<team>/messages.jsonl`` into the per-day transcript.

        Runs once at startup per channel. If the transcript dir already has
        any ``.md`` file, migration is a no-op (idempotent).
        """
        legacy = self._msg_path(team)
        if not legacy.exists():
            return
        tdir = self._transcript_dir(team)
        if any(tdir.glob("*.md")):
            return  # already migrated
        try:
            async with aiofiles.open(legacy, "r", encoding="utf-8") as f:
                raw = await f.read()
        except Exception:
            return
        n = 0
        for ln in raw.splitlines():
            if not ln.strip():
                continue
            try:
                d = json.loads(ln)
            except Exception:
                continue
            msg = Message(
                id=d.get("id") or uuid.uuid4().hex[:16],
                team=team,
                author=d.get("author", ""),
                author_kind=d.get("author_kind", ""),
                text=d.get("text", ""),
                mentions=d.get("mentions", []),
                created_at=d.get("created_at") or time.time(),
                avatar=d.get("avatar", ""),
            )
            path = self._transcript_path(team, msg.created_at)
            async with aiofiles.open(path, "a", encoding="utf-8") as f:
                await f.write(self._format_segment(msg))
            n += 1
        if n:
            log.info("migrated %d legacy messages for channel %s -> transcript", n, team)

    # --- subscriptions for WebSocket fan-out ---
    def subscribe(self, team: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=512)
        self._subs.setdefault(team, []).append(q)
        return q

    def unsubscribe(self, team: str, q: asyncio.Queue) -> None:
        subs = self._subs.get(team, [])
        if q in subs:
            subs.remove(q)

    def _publish_history_reset(self, team: str, *, conversation: bool = False) -> None:
        payload = {"__groupchat_control__": "history_reset", "conversation": conversation}
        for q in list(self._subs.get(team, [])):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                # The next reconnect will receive the empty history from disk.
                pass

    async def _publish(self, msg: Message) -> None:
        payload = msg.to_dict()
        for q in list(self._subs.get(msg.team, [])):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass  # slow client drops; history file keeps the record

    # --- group files ---
    def _file_folder(self, team: str, folder: str, *, create: bool = False) -> Path:
        root = self._files_dir(team)
        path = root
        for part in validated_relative_folder(folder).parts:
            path = path / part
            if path.is_symlink() or (path.exists() and not path.is_dir()):
                raise ValueError("文件夹路径不可用")
            if not path.resolve().is_relative_to(root.resolve()):
                raise ValueError("文件夹必须位于群文件目录中")
            if create:
                path.mkdir(exist_ok=True)
        return path

    async def create_file_folder(self, team: str, folder: str) -> str:
        if not folder:
            raise ValueError("请填写文件夹名称")
        async with self._file_lock:
            directory = self._file_folder(team, folder, create=True)
        return directory.relative_to(self._files_dir(team)).as_posix()

    async def list_file_folders(self, team: str) -> list[str]:
        root = self._files_dir(team)
        resolved_root = root.resolve()
        folders: list[str] = []
        for path in sorted(root.rglob("*")):
            if not path.is_dir() or path.is_symlink():
                continue
            if not path.resolve().is_relative_to(resolved_root):
                continue
            rel = path.relative_to(root)
            if any(part.startswith(".") for part in rel.parts):
                continue
            folders.append(rel.as_posix())
        return folders

    async def save_file(
        self, team: str, name: str, data: bytes, mime: str, uploaded_by: str, *, folder: str = ""
    ) -> GroupFile:
        fid = uuid.uuid4().hex[:12]
        safe_name = Path(name.replace("\\", "/")).name
        if not safe_name or safe_name in {".", ".."}:
            raise ValueError("文件名无效")
        async with self._file_lock:
            directory = self._file_folder(team, folder, create=True)
            dest = directory / f"{fid}-{safe_name}"
            async with aiofiles.open(dest, "xb") as f:
                await f.write(data)
        gf = GroupFile(
            id=fid,
            team=team,
            name=f"{folder}/{safe_name}" if folder else safe_name,
            size=len(data),
            mime=mime,
            path=str(dest),
            uploaded_by=uploaded_by,
            folder=folder,
        )
        self._files.setdefault(team, []).append(gf)
        return gf

    async def list_files(self, team: str) -> list[dict]:
        # Disk is authoritative: agents can add/remove/edit files directly and
        # older uploads are not necessarily present in this process's cache.
        cached = {Path(gf.path): gf for gf in self._files.get(team, [])}
        d = self._files_dir(team)
        out: list[dict] = []
        if d.exists():
            resolved_root = d.resolve()
            for p in sorted(d.rglob("*")):
                if not p.is_file() or p.is_symlink() or p.name.endswith(".groupchat.tmp"):
                    continue
                if not p.resolve().is_relative_to(resolved_root):
                    continue
                # Only uploads use a generated 12-hex id prefix. Agent-created
                # filenames (including hyphens) are their own stable ids.
                relative = p.relative_to(d)
                if any(part.startswith(".") for part in relative.parts):
                    continue
                folder = relative.parent.as_posix() if relative.parent != Path(".") else ""
                match = re.fullmatch(r"([0-9a-f]{12})-([^/]+)", p.name)
                fid, basename = match.groups() if match else (relative.as_posix(), p.name)
                name = f"{folder}/{basename}" if folder else basename
                gf = cached.get(p)
                if gf is not None:
                    entry = gf.to_dict()
                    entry["size"] = p.stat().st_size
                    out.append(entry)
                    continue
                out.append(
                    {
                        "id": fid,
                        "team": team,
                        "name": name,
                        "folder": folder,
                        "size": p.stat().st_size,
                        "mime": mimetypes.guess_type(basename)[0] or "application/octet-stream",
                        "uploaded_by": "",
                        "created_at": p.stat().st_mtime,
                    }
                )
        return out

    async def file_path(self, team: str, file_id: str) -> Path | None:
        d = self._files_dir(team)
        def within(path: Path) -> bool:
            return path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(d.resolve())
        for gf in self._files.get(team, []):
            if gf.id == file_id:
                path = Path(gf.path)
                if within(path):
                    return path
        # fall back to filename scan (after restart / direct file drop)
        if not file_id or Path(file_id).is_absolute() or ".." in Path(file_id).parts or "\\" in file_id:
            return None
        direct = d / file_id
        if within(direct):
            return direct
        # Prefix lookup is valid only for generated upload ids. A missing
        # direct filename must not resolve a different file sharing its prefix.
        if not re.fullmatch(r"[0-9a-f]{12}", file_id):
            return None
        for p in d.rglob(f"{file_id}-*"):
            if within(p):
                return p
        return None

    async def move_file(self, team: str, file_id: str, folder: str) -> str:
        """Move a group file to another category without replacing an existing file."""
        async with self._file_lock:
            source = await self.file_path(team, file_id)
            if source is None:
                raise FileNotFoundError("群文件不存在")
            destination = self._file_folder(team, folder, create=True) / source.name
            if source != destination:
                _exclusive_move(source, destination)
            for gf in self._files.get(team, []):
                if Path(gf.path) == source:
                    gf.path = str(destination)
                    gf.folder = folder
                    basename = gf.name.rsplit("/", 1)[-1]
                    gf.name = f"{folder}/{basename}" if folder else basename
            match = re.fullmatch(r"([0-9a-f]{12})-([^/]+)", destination.name)
            return match.group(1) if match else destination.relative_to(self._files_dir(team)).as_posix()

    async def rename_file_folder(self, team: str, old_folder: str, new_folder: str) -> str:
        """Rename or relocate a group file directory without overwriting existing paths."""
        old_clean = old_folder.strip().strip("/")
        new_clean = new_folder.strip().strip("/")
        if not old_clean or not new_clean:
            raise ValueError("请填写原目录名和新目录名")
        async with self._file_lock:
            root = self._files_dir(team)
            source = self._file_folder(team, old_clean, create=False)
            if not source.is_dir():
                raise FileNotFoundError("原文件夹不存在")
            old_rel = validated_relative_folder(old_clean)
            new_rel = validated_relative_folder(new_clean)
            if old_rel == new_rel:
                return new_rel.as_posix()
            if new_rel.is_relative_to(old_rel):
                raise ValueError("不能将文件夹移动到自身子目录下")
            destination = root / Path(*new_rel.parts)
            if destination.exists() or destination.is_symlink():
                raise FileExistsError("目标文件夹已存在")
            if not destination.parent.resolve().is_relative_to(root.resolve()) if destination.parent.exists() else False:
                raise ValueError("目标目录必须位于群文件目录中")
            # Validate parent chain safely before creating
            parent_str = new_rel.parent.as_posix() if new_rel.parent.parts else ""
            if parent_str:
                self._file_folder(team, parent_str, create=True)
            source.rename(destination)
            # Refresh cached GroupFile entries that lived under the renamed directory
            old_prefix = old_rel.as_posix()
            new_prefix = new_rel.as_posix()
            for gf in self._files.get(team, []):
                gf_path = Path(gf.path)
                if gf_path.is_relative_to(source):
                    rel_inside = gf_path.relative_to(source)
                    gf.path = str(destination / rel_inside)
                    if gf.folder == old_prefix:
                        gf.folder = new_prefix
                    elif gf.folder.startswith(old_prefix + "/"):
                        gf.folder = new_prefix + gf.folder[len(old_prefix):]
                    basename = gf.name.rsplit("/", 1)[-1]
                    gf.name = f"{gf.folder}/{basename}" if gf.folder else basename
            return new_prefix

    async def delete_file_folder(self, team: str, folder: str, *, mode: str = "empty") -> dict:
        """Delete a group file directory.

        ``mode``:
        - ``"empty"``: only remove when empty (raises ValueError if non-empty).
        - ``"move_to_root"``: move contained files to the files root, then remove directory.
        - ``"delete_all"``: remove the directory and all files inside it.
        """
        clean = folder.strip().strip("/")
        if not clean:
            raise ValueError("请指定要删除的文件夹")
        if mode not in {"empty", "move_to_root", "delete_all"}:
            raise ValueError("不支持的删除模式")
        async with self._file_lock:
            root = self._files_dir(team)
            target = self._file_folder(team, clean, create=False)
            if not target.is_dir():
                raise FileNotFoundError("文件夹不存在")
            files_inside = [
                p for p in sorted(target.rglob("*"))
                if p.is_file() and not p.is_symlink() and not p.name.endswith(".groupchat.tmp")
            ]
            has_entries = any(target.iterdir())
            if mode == "empty" and has_entries:
                raise FileExistsError("文件夹不为空，请先移走文件或选择一并处理")
            moved_count = 0
            if mode == "move_to_root":
                for src in files_inside:
                    dest = root / src.name
                    if dest.exists():
                        raise FileExistsError(f"根目录已存在同名文件：{src.name}")
                for src in files_inside:
                    dest = root / src.name
                    _exclusive_move(src, dest)
                    for gf in self._files.get(team, []):
                        if Path(gf.path) == src:
                            gf.path = str(dest)
                            gf.folder = ""
                            gf.name = gf.name.rsplit("/", 1)[-1]
                    moved_count += 1
                shutil.rmtree(target)
            elif mode == "delete_all":
                shutil.rmtree(target)
                self._files[team] = [
                    gf for gf in self._files.get(team, [])
                    if not Path(gf.path).is_relative_to(target)
                ]
            else:
                target.rmdir()
            return {"folder": clean, "mode": mode, "moved_files": moved_count}

    async def rename_file(self, team: str, file_id: str, new_name: str) -> str:
        """Rename a group file within its current directory."""
        clean_name = new_name.strip()
        if (
            not clean_name
            or len(clean_name) > 200
            or "/" in clean_name
            or "\\" in clean_name
            or "\x00" in clean_name
            or clean_name.startswith(".")
        ):
            raise ValueError("文件名无效，不能包含路径分隔符或以点开头")
        async with self._file_lock:
            source = await self.file_path(team, file_id)
            if source is None:
                raise FileNotFoundError("群文件不存在")
            match = re.fullmatch(r"([0-9a-f]{12})-([^/]+)", source.name)
            dest_filename = f"{match.group(1)}-{clean_name}" if match else clean_name
            destination = source.with_name(dest_filename)
            if destination == source:
                return match.group(1) if match else destination.relative_to(self._files_dir(team)).as_posix()
            if destination.exists() or destination.is_symlink():
                raise FileExistsError("同目录下已存在同名文件")
            _exclusive_move(source, destination)
            root = self._files_dir(team)
            rel_folder = destination.parent.relative_to(root).as_posix()
            folder = "" if rel_folder == "." else rel_folder
            for gf in self._files.get(team, []):
                if Path(gf.path) == source:
                    gf.path = str(destination)
                    gf.folder = folder
                    gf.name = f"{folder}/{clean_name}" if folder else clean_name
            return match.group(1) if match else destination.relative_to(root).as_posix()

    async def delete_file(self, team: str, file_id: str) -> bool:
        """Delete a single group file safely inside the channel's files dir."""
        async with self._file_lock:
            source = await self.file_path(team, file_id)
            if source is None:
                return False
            source.unlink()
            self._files[team] = [
                gf for gf in self._files.get(team, [])
                if Path(gf.path) != source
            ]
            return True
