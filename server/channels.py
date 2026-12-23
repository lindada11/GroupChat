"""Channel registry — one TeamBridge per channel.

Each channel is a project window: it binds a project directory, owns its own
TeamBridge (so @codex in channel A and @codex in channel B have independent
agent sessions), and shares a single DataStore + Hub (both already key by
channel id internally).
"""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
import logging
import uuid
from pathlib import Path
from typing import Any

from .config import ChannelRoster, ChannelSpec, Config, MemberSpec, make_channel_id
from .profiles import normalize_members, validate_files, validate_folders
from .store import DataStore
from .team_bridge import TeamBridge
from .channel_storage import legacy_channel_group_dir
from .ws_hub import Hub

log = logging.getLogger("groupchat.channels")


class ChannelRegistry:
    """Owns all live channels. Singleton per app process."""

    def __init__(self, config: Config, store: DataStore, hub: Hub, *, installations=None, settings=None) -> None:
        self.config = config
        self.store = store
        self.hub = hub
        self.installations = installations
        self.settings = settings
        self._bridges: dict[str, TeamBridge] = {}
        # Opening a chat, loading members, and posting a message can all race
        # while a channel is cold.  Serialize lazy bridge creation so those
        # requests cannot start duplicate Agent runtimes.
        self._bridge_lock = asyncio.Lock()
        # ensure project dirs exist
        for ch in config.channels:
            ch.project_dir.mkdir(parents=True, exist_ok=True)

    def channel_spec(self, channel_id: str) -> ChannelSpec | None:
        for c in self.config.channels:
            if c.id == channel_id:
                return c
        return None

    def list_channels(self) -> list[dict]:
        out = []
        for c in self.config.channels:
            bridge = self._bridges.get(c.id)
            out.append(
                {
                    "id": c.id,
                    "name": c.name,
                    "project_dir": str(c.project_dir),
                    "agents": list(c.agent_names),
                    "active": bridge is not None,
                    "proactive_enabled": c.proactive_enabled,
                    "proactive_agents": list(c.proactive_agents),
                    "proactive_interval_minutes": c.proactive_interval_minutes,
                    "agent_wakeup_enabled": c.agent_wakeup_enabled,
                    "coordinator_name": c.coordinator_name,
                    "primary_agent_name": self.config.roster_for(c).primary_agent_name,
                }
            )
        return out

    def roster(self, channel_id: str) -> ChannelRoster | None:
        spec = self.channel_spec(channel_id)
        if spec is None:
            return None
        return self.config.roster_for(spec)

    async def get_or_create_bridge(self, channel_id: str) -> TeamBridge | None:
        """Return (lazily starting) the bridge for a channel."""
        spec = self.channel_spec(channel_id)
        if spec is None:
            return None
        async with self._bridge_lock:
            if channel_id in self._bridges:
                return self._bridges[channel_id]
            roster = self.config.roster_for(spec)
            bridge = TeamBridge(
                roster=roster,
                store=self.store,
                hub=self.hub,
                channel_id=channel_id,
                project_dir=spec.project_dir,
                config=self.config,
                installations=self.installations,
                settings=self.settings,
                proactive_enabled=spec.proactive_enabled,
                proactive_agents=spec.proactive_agents,
                proactive_interval_minutes=spec.proactive_interval_minutes,
                agent_wakeup_enabled=spec.agent_wakeup_enabled,
            )
            await bridge.startup()
            self._bridges[channel_id] = bridge
            log.info("channel %s (%s) bridge started: project=%s", channel_id, spec.name, spec.project_dir)
            return bridge

    async def shutdown_all(self) -> None:
        for cid, bridge in list(self._bridges.items()):
            try:
                await bridge.shutdown()
            except Exception as exc:
                log.warning("shutdown channel %s: %s", cid, exc)
        self._bridges.clear()

    # --- channel management (create on the fly) ---
    def add_channel(self, name: str, project_dir: Path, agent_names: list[str] | None = None) -> ChannelSpec:
        cid = make_channel_id(name)
        # avoid id collision
        existing_ids = {c.id for c in self.config.channels}
        if cid in existing_ids:
            cid = f"{cid}-{make_channel_id(name)[:4]}"
        agent_names = agent_names or [a.name for a in self.config.agents]
        spec = ChannelSpec(
            id=cid,
            name=name,
            project_dir=project_dir,
            agent_names=agent_names,
        )
        project_dir.mkdir(parents=True, exist_ok=True)
        self.config.channels.append(spec)
        return spec

    async def create_channel(
        self, name: str, project_dir: Path, member_names: list[str | dict], notice: str = "",
        *, background: str = "", channel_id: str | None = None,
        files: list[dict] | None = None, folders: list[str] | None = None,
        agent_wakeup_enabled: bool = True, coordinator_name: str = "",
    ) -> ChannelSpec:
        """Create a new channel bound to a project dir + member subset + notice.

        Sets up this channel's scoped .groupchat layout (files dir + notice.md)
        and persists the channel so it survives restarts.
        """
        if not name.strip() or len(name) > 200 or len(background) > 100000:
            raise ValueError("invalid channel name or background")
        names, records = normalize_members(self.config, member_names)
        if not isinstance(coordinator_name, str) or (coordinator_name and coordinator_name not in names):
            raise ValueError("统筹者必须是当前频道的 Agent 成员")
        prepared_files = validate_files(files or [])
        prepared_folders = validate_folders(folders or [])
        cid = channel_id or make_channel_id(name)
        existing_ids = {c.id for c in self.config.channels}
        if channel_id and cid in existing_ids:
            raise ValueError("channel id already exists")
        while cid in existing_ids:
            cid = f"{cid}-{uuid.uuid4().hex[:4]}"
        project_dir = project_dir.expanduser().resolve()
        project_dir.mkdir(parents=True, exist_ok=True)
        spec = ChannelSpec(
            id=cid,
            name=name,
            project_dir=project_dir,
            agent_names=names,
            notice=notice,
            background=background,
            member_configs=records,
            agent_wakeup_enabled=agent_wakeup_enabled,
            coordinator_name=coordinator_name,
        )
        if spec.group_dir.exists() or legacy_channel_group_dir(project_dir, cid).exists():
            raise ValueError("channel artifact directory already exists")
        previous_channels = list(self.config.channels)
        previous_deleted = set(self.config._deleted_channel_ids)
        try:
            spec.files_dir.mkdir(parents=True, exist_ok=False)
            if notice:
                spec.notice_path.write_text(notice, encoding="utf-8")
            for folder in prepared_folders:
                (spec.files_dir / folder).mkdir(parents=True, exist_ok=True)
            for item in prepared_files:
                target = spec.files_dir / item["path"]
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(item["content"], encoding="utf-8")
            self.config.upsert_channel(spec)
        except BaseException:
            import shutil
            self.config.channels = previous_channels
            self.config._deleted_channel_ids = previous_deleted
            shutil.rmtree(spec.group_dir, ignore_errors=True)
            raise
        log.info("channel %s (%s) created: project=%s members=%s", cid, name, project_dir, member_names)
        return spec

    async def add_member(self, channel_id: str, agent_name: str | dict) -> bool:
        spec = self.channel_spec(channel_id)
        if spec is None:
            return False
        existing = spec.member_configs or [{"name": n, "agent_name": n} for n in spec.agent_names]
        names, records = normalize_members(self.config, [*existing, agent_name])
        from dataclasses import replace
        self.config.upsert_channel(replace(spec, agent_names=names, member_configs=records))
        bridge = self._bridges.get(channel_id)
        if bridge is not None:
            member = self.roster(channel_id).member(names[-1])
            await bridge.spawn_member_spec(member)
        return True

    async def update_member(self, channel_id: str, name: str, changes: dict) -> bool:
        """Update one local role while preserving other groups and durable traces."""
        async with self._bridge_lock:
            spec = self.channel_spec(channel_id)
            if spec is None or name not in spec.agent_names:
                return False
            bridge = self._bridges.get(channel_id)
            lock = bridge._member_locks.setdefault(name, asyncio.Lock()) if bridge else None
            if lock is not None and lock.locked():
                raise RuntimeError(f"agent is still running: {name}")
            async with lock if lock is not None else nullcontext():
                existing = spec.member_configs or [{"name": n, "agent_name": n} for n in spec.agent_names]
                merged = [
                    {**item, **changes, "name": name, "id": item.get("id", name)}
                    if item["name"] == name else item for item in existing
                ]
                names, records = normalize_members(self.config, merged)
                from dataclasses import replace
                updated = replace(spec, agent_names=names, member_configs=records)
                self.config.upsert_channel(updated)
                if bridge:
                    bridge.roster = self.config.roster_for(updated)
                    await bridge.compact_member_context(name)
                    # Empty histories can still have a vendor-native session id.
                    if not bridge._turns.get(name):
                        bridge.driver.clear_session(name)
                    if hasattr(bridge.driver, "close_member_runtime"):
                        await bridge.driver.close_member_runtime(name)
                return True

    async def update_profile(self, channel_id: str, changes: dict) -> bool:
        spec = self.channel_spec(channel_id)
        if spec is None:
            return False
        proactive_fields = {"proactive_enabled", "proactive_agents", "proactive_interval_minutes"}
        allowed = {"name", "background", "notice", "agent_wakeup_enabled", "coordinator_name"} | proactive_fields
        if set(changes) - allowed:
            raise ValueError("unknown channel profile field")
        for key in ("name", "background", "notice"):
            if key in changes and (not isinstance(changes[key], str) or len(changes[key]) > 100000):
                raise ValueError("invalid profile value")
        if "name" in changes and not changes["name"].strip():
            raise ValueError("channel name must not be empty")
        if "coordinator_name" in changes:
            coordinator = changes["coordinator_name"]
            if not isinstance(coordinator, str) or (coordinator and coordinator not in spec.agent_names):
                raise ValueError("统筹者必须是当前频道的 Agent 成员")
        for key in ("proactive_enabled", "agent_wakeup_enabled"):
            if key in changes and not isinstance(changes[key], bool):
                raise ValueError(f"{key} must be a boolean")
        if "proactive_agents" in changes:
            selected = changes["proactive_agents"]
            if not isinstance(selected, list) or not all(isinstance(name, str) for name in selected):
                raise ValueError("proactive_agents must be a list of member names")
            if len(set(selected)) != len(selected) or any(name not in spec.agent_names for name in selected):
                raise ValueError("proactive_agents must contain only unique channel members")
        if "proactive_interval_minutes" in changes:
            interval = changes["proactive_interval_minutes"]
            if not isinstance(interval, int) or isinstance(interval, bool) or interval < 0 or interval > 10080:
                raise ValueError("proactive_interval_minutes must be between 0 and 10080")
        bridge = self._bridges.get(channel_id)
        if bridge and bridge._active_turns and set(changes) - {"agent_wakeup_enabled"}:
            raise RuntimeError("agents are still running; update the profile after completion")
        from dataclasses import replace
        updated = replace(spec, **changes)
        self.config.upsert_channel(updated)
        if bridge:
            bridge.agent_wakeup_enabled = updated.agent_wakeup_enabled
        if bridge and set(changes) <= proactive_fields | {"agent_wakeup_enabled"}:
            if set(changes) & proactive_fields:
                bridge.set_proactive_config(updated.proactive_enabled, updated.proactive_agents, updated.proactive_interval_minutes)
            return True
        if "notice" in changes:
            updated.notice_path.write_text(updated.notice, encoding="utf-8")
        if bridge:
            for member in bridge.roster.agent_members:
                await bridge.compact_member_context(member.name)
                if not bridge._turns.get(member.name):
                    bridge.driver.clear_session(member.name)
                if hasattr(bridge.driver, "close_member_runtime"):
                    await bridge.driver.close_member_runtime(member.name)
            bridge.roster = self.config.roster_for(updated)
            bridge.set_proactive_config(updated.proactive_enabled, updated.proactive_agents, updated.proactive_interval_minutes)
        return True

    async def remove_member(self, channel_id: str, agent_name: str) -> bool:
        bridge = self._bridges.get(channel_id)
        if bridge and agent_name in bridge._active_turns:
            raise RuntimeError(f"agent is still running: {agent_name}")
        if bridge is not None:
            try:
                await bridge.shutdown_member(agent_name)
            except Exception as exc:
                log.warning("remove_member shutdown %s: %s", agent_name, exc)
        removed = self.config.remove_member(channel_id, agent_name)
        if removed and bridge:
            bridge.roster = self.roster(channel_id)
        return removed

    async def delete_channel(self, channel_id: str) -> bool:
        spec = self.channel_spec(channel_id)
        bridge = self._bridges.pop(channel_id, None)
        if bridge is not None:
            try:
                await bridge.shutdown()
            except Exception:
                pass
        ok = self.config.remove_channel(channel_id)
        if ok and spec is not None:
            # clean up the channel's group artifacts on disk: transcript /
            # files / notice all live under
            # <project_dir>/.groupchat/channels/<channel_id>/. The project_dir
            # itself (the user's repo) is left untouched.
            import shutil
            try:
                shutil.rmtree(spec.group_dir, ignore_errors=True)
            except Exception as exc:
                log.warning("delete channel %s: could not remove %s: %s",
                            channel_id, spec.group_dir, exc)
        return ok

    async def set_notice(self, channel_id: str, notice: str) -> bool:
        return self.config.set_channel_notice(channel_id, notice)

    def channel_info(self, channel_id: str) -> dict | None:
        spec = self.channel_spec(channel_id)
        if spec is None:
            return None
        return {
            "id": spec.id,
            "name": spec.name,
            "project_dir": str(spec.project_dir),
            "agents": list(spec.agent_names),
            "notice": spec.notice,
            "background": spec.background,
            "proactive_enabled": spec.proactive_enabled,
            "proactive_agents": list(spec.proactive_agents),
            "proactive_interval_minutes": spec.proactive_interval_minutes,
            "agent_wakeup_enabled": spec.agent_wakeup_enabled,
            "coordinator_name": spec.coordinator_name,
            "primary_agent_name": self.config.roster_for(spec).primary_agent_name,
            "member_configs": spec.member_configs,
        }

    def files_dir(self, channel_id: str) -> Path | None:
        """Return this channel's group files dir.

        Layout: ``<project>/.groupchat/channels/<channel_id>/files/``.
        """
        spec = self.channel_spec(channel_id)
        if spec is None:
            return None
        return spec.files_dir

    def transcript_dir(self, channel_id: str) -> Path | None:
        """Return this channel's transcript dir.

        Layout: ``<project>/.groupchat/channels/<channel_id>/transcript/``.
        """
        spec = self.channel_spec(channel_id)
        if spec is None:
            return None
        return spec.transcript_dir
