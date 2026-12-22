"""Workspace configuration and dependency-boundary regression tests."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

from server.config import AgentSpec, ChannelSpec, Config, load_config, split_model_binding
from server.channels import ChannelRegistry
from server.store import DataStore
from server.ws_hub import Hub


class WorkspaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="groupchat-workspace-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict(os.environ, {"GROUPCHAT_HOME": str(self.root / "home"), "GROUPCHAT_SKIP_DISCOVERY": "1", "GROUPCHAT_PROACTIVE_INTERVAL": "0"})
        env.start()
        self.addCleanup(env.stop)
        self.cfg = Config([AgentSpec("codex", "codex", "Codex")], [], [], self.root / "data")
        self.store = DataStore(self.cfg.data_dir)
        self.registry = ChannelRegistry(self.cfg, self.store, Hub(self.store))

    async def test_two_local_roles_can_share_one_template_and_survive_reload(self):
        path = self.root / "members.yaml"
        path.write_text(yaml.safe_dump({"agents": [{"name": "codex", "backend": "codex"}], "channels": []}))
        cfg = load_config(path)
        registry = ChannelRegistry(cfg, self.store, Hub(self.store))
        ch = await registry.create_channel("test", self.root, [
            {"name": "architect", "agent_name": "codex", "role": "架构师", "background": "熟悉支付系统"},
            {"name": "reviewer", "agent_name": "codex", "role": "审查员", "background": "关注并发与幂等"},
        ], background="支付项目")
        restored = load_config(path)
        roster = restored.roster_for(restored.channel(ch.id))
        self.assertEqual([m.name for m in roster.agent_members], ["architect", "reviewer"])
        self.assertEqual([m.role for m in roster.agent_members], ["架构师", "审查员"])
        self.assertEqual(roster.agent_members[1].background, "关注并发与幂等")
        self.assertEqual(restored.channel(ch.id).background, "支付项目")
        self.assertEqual(restored.agent("codex").role, "")

    async def test_channel_creation_rejects_duplicate_role_names_without_artifacts(self):
        with self.assertRaises(ValueError):
            await self.registry.create_channel("bad", self.root, [
                {"name": "same", "agent_name": "codex"}, {"name": "same", "agent_name": "codex"},
            ])
        self.assertEqual(self.cfg.channels, [])
        self.assertFalse((self.root / ".groupchat").exists())

    async def test_legacy_member_string_keeps_name_and_template_role(self):
        self.cfg.agents[0].role = "原角色"
        ch = await self.registry.create_channel("legacy", self.root, ["codex"])
        member = self.cfg.roster_for(ch).agent_members[0]
        self.assertEqual((member.name, member.backend, member.role), ("codex", "codex", "原角色"))

    async def test_model_binding_keeps_harness_and_project_pool_sources_distinct(self):
        self.assertEqual(split_model_binding("catalog:GLM-5.4"), ("catalog", "GLM-5.4"))
        self.assertEqual(split_model_binding("harness:GLM-5.4"), ("harness", "GLM-5.4"))
        # Older saved configs used a bare model id; keep those readable and
        # resolve them as legacy bindings for backwards compatibility.
        self.assertEqual(split_model_binding("GLM-5.4"), ("legacy", "GLM-5.4"))

    async def test_edit_role_resets_only_affected_member_and_preserves_traces(self):
        ch = await self.registry.create_channel("roles", self.root, ["codex"])
        bridge = await self.registry.get_or_create_bridge(ch.id)
        self.addAsyncCleanup(self.registry.shutdown_all)
        bridge.driver.set_session("codex", "old-session")
        bridge._trace_dir.mkdir(parents=True, exist_ok=True)
        sentinel = bridge._trace_dir / "keep.txt"
        sentinel.write_text("trace")
        await self.registry.update_member(ch.id, "codex", {"role": "新角色", "background": "新背景"})
        self.assertEqual(bridge.roster.member("codex").role, "新角色")
        self.assertIsNone(bridge.driver.get_session("codex"))
        self.assertTrue(sentinel.exists())

    async def test_running_role_edit_is_rejected_without_changing_config(self):
        ch = await self.registry.create_channel("busy", self.root, ["codex"])
        bridge = await self.registry.get_or_create_bridge(ch.id)
        self.addAsyncCleanup(self.registry.shutdown_all)
        bridge._active_turns["codex"] = object()
        with self.assertRaises(RuntimeError):
            await self.registry.update_member(ch.id, "codex", {"role": "new"})
        self.assertNotEqual(self.cfg.roster_for(ch).member("codex").role, "new")
        bridge._active_turns.clear()

    async def test_settings_persist_and_reject_unknown_backend_overrides(self):
        from server.settings import WorkspaceSettings
        settings = WorkspaceSettings(self.root / "home")
        settings.update({"default_preparer_id": "kimi", "extra_cli_dirs": [str(self.root / "bin")]})
        self.assertEqual(WorkspaceSettings(self.root / "home").to_dict()["default_preparer_id"], "kimi")
        with self.assertRaises(ValueError):
            settings.set_override("unknown-vendor", ["anything"])

    async def test_channel_proactive_roster_can_be_enabled_and_selected(self):
        self.cfg.agents.append(AgentSpec("reviewer", "claude", "Reviewer", responsibility="代码审查"))
        channel = await self.registry.create_channel("proactive", self.root, ["codex", "reviewer"])
        await self.registry.update_profile(channel.id, {
            "proactive_enabled": True,
            "proactive_agents": ["reviewer"],
            "proactive_interval_minutes": 30,
        })
        updated = self.cfg.channel(channel.id)
        self.assertTrue(updated.proactive_enabled)
        self.assertEqual(updated.proactive_agents, ["reviewer"])
        self.assertEqual(updated.proactive_interval_minutes, 30)
        with self.assertRaises(ValueError):
            await self.registry.update_profile(channel.id, {"proactive_agents": ["missing"]})

    async def test_import_does_not_attempt_openjiuwen(self):
        script = '''
import sys, importlib.abc
attempts = []
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith("openjiuwen"):
            attempts.append(fullname)
            raise ImportError("forbidden dependency")
sys.meta_path.insert(0, Block())
from server.app import create_app
assert create_app().title == "groupchat"
assert not attempts, attempts
'''
        proc = await asyncio.create_subprocess_exec(sys.executable, "-c", script, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out, err = await proc.communicate()
        self.assertEqual(proc.returncode, 0, err.decode()[-2000:])


if __name__ == "__main__":
    unittest.main()
