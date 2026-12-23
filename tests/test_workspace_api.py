"""HTTP workspace contracts with isolated installation and setup runners."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from server.app import create_app
from server.config import AgentSpec, Config, HumanSpec


class FakeInstallations:
    def __init__(self):
        self.item = SimpleNamespace(id="kimi", backend="kimi", display_name="Kimi", status="available", detail="test", executable="fake", argv_prefix=["fake"], version="1", capabilities={})
        self.scanning = False
        self.overrides = {}
        self.extra_dirs = []

    async def scan(self):
        return self.list_installations()

    def list_installations(self):
        return [vars(self.item)]

    def get(self, key):
        return self.item if key == "kimi" else None

    def resolve(self, backend, command=""):
        return self.item


class WorkspaceApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="groupchat-api-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict(os.environ, {"GROUPCHAT_HOME": str(self.root / "home"), "GROUPCHAT_SKIP_DISCOVERY": "1", "GROUPCHAT_PROACTIVE_INTERVAL": "0"})
        env.start(); self.addCleanup(env.stop)
        cfg = Config([AgentSpec("codex", "codex", "Codex")], [HumanSpec("you", "You")], [], self.root / "data")
        self.cfg = cfg
        config_patch = patch("server.app.load_config", return_value=cfg)
        config_patch.start(); self.addCleanup(config_patch.stop)
        installs = patch("server.app.create_installation_registry", return_value=FakeInstallations(), create=True)
        installs.start(); self.addCleanup(installs.stop)
        self.app = create_app()
        self.client = TestClient(self.app)
        self.client.__enter__(); self.addCleanup(self.client.__exit__, None, None, None)

    def create_group(self):
        result = self.client.post("/api/channels", json={"name": "work", "project_dir": str(self.root), "background": "背景",
             "members": [{"name": "architect", "agent_name": "codex", "role": "架构师", "background": "背景经验"}]})
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()["id"]

    def test_local_roles_and_profile_are_editable(self):
        cid = self.create_group()
        members = self.client.get(f"/api/channels/{cid}/members").json()["members"]
        self.assertEqual(members[0]["role"], "架构师")
        result = self.client.put(f"/api/channels/{cid}/members/architect", json={"role": "审核", "background": "检查风险"})
        self.assertEqual(result.status_code, 200, result.text)
        result = self.client.put(f"/api/channels/{cid}/profile", json={"background": "新项目背景"})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.client.get(f"/api/channels/{cid}/info").json()["background"], "新项目背景")
        self.assertEqual(self.cfg.agent("codex").role, "")

    def test_member_tool_permissions_are_validated_and_persisted_per_channel(self):
        self.cfg._state_path = self.root / "channels.state.yaml"
        for name in ("channel-a", "channel-b"):
            response = self.client.post("/api/channels", json={
                "name": name, "project_dir": str(self.root), "members": [{"name": "reviewer", "backend": "agy"}],
            })
            self.assertEqual(response.status_code, 200, response.text)
            if name == "channel-a":
                channel_a = response.json()["id"]
            else:
                channel_b = response.json()["id"]
        path = f"/api/channels/{channel_a}/members"
        self.assertTrue(self.client.get(path).json()["members"][0]["tool_permissions_supported"])
        permissions = {"command": "deny", "other": "ask"}
        self.assertEqual(self.client.put(f"{path}/reviewer", json={"tool_permissions": permissions}).status_code, 200)
        self.assertEqual(self.client.get(path).json()["members"][0]["tool_permissions"], permissions)
        self.assertEqual(self.client.get(f"/api/channels/{channel_b}/members").json()["members"][0]["tool_permissions"],
                         {"command": "default", "other": "default"})
        self.assertEqual(self.client.put(f"{path}/reviewer", json={"tool_permissions": {"command": "always"}}).status_code, 400)
        import yaml
        channels = yaml.safe_load(self.cfg._state_path.read_text(encoding="utf-8"))["channels"]
        self.assertEqual(channels[0]["member_configs"][0]["tool_permissions"], permissions)
        native = self.create_group()
        self.assertEqual(self.client.put(f"/api/channels/{native}/members/architect", json={"tool_permissions": permissions}).status_code, 400)
        full_auto = {"command": "allow", "other": "allow"}
        self.assertEqual(self.client.put(f"/api/channels/{native}/members/architect", json={"tool_permissions": full_auto}).status_code, 200)
        member = self.client.get(f"/api/channels/{native}/members").json()["members"][0]
        self.assertTrue(member["tool_permissions_supported"])
        self.assertEqual(member["tool_permissions"], full_auto)
        self.assertEqual(member["tool_permission_modes"], ["allow", "default", "deny"])

    def test_proactive_profile_is_configurable_per_channel(self):
        cid = self.create_group()
        result = self.client.put(f"/api/channels/{cid}/profile", json={
            "proactive_enabled": True,
            "proactive_agents": ["architect"],
            "proactive_interval_minutes": 15,
        })
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()["proactive_enabled"])
        self.assertEqual(result.json()["proactive_agents"], ["architect"])
        self.assertEqual(result.json()["proactive_interval_minutes"], 15)
        invalid = self.client.put(f"/api/channels/{cid}/profile", json={
            "proactive_agents": ["missing"],
        })
        self.assertEqual(invalid.status_code, 400)

    def test_channel_wakeup_is_enabled_by_default_and_can_be_disabled(self):
        cid = self.create_group()
        path = f"/api/channels/{cid}"
        self.assertTrue(self.client.get(path + "/info").json()["agent_wakeup_enabled"])
        self.client.get(path + "/members")
        result = self.client.put(path + "/profile", json={"agent_wakeup_enabled": False})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertFalse(result.json()["agent_wakeup_enabled"])
        self.assertFalse(self.app.state.registry._bridges[cid].agent_wakeup_enabled)
        self.assertEqual(self.client.put(path + "/profile", json={"agent_wakeup_enabled": "false"}).status_code, 400)

    def test_settings_and_discovery_contracts(self):
        self.assertEqual(self.client.get("/api/agent-installations").json()["installations"][0]["backend"], "kimi")
        self.assertEqual(self.client.post("/api/agent-installations/rescan").status_code, 200)
        result = self.client.put("/api/settings", json={"default_preparer_id": "kimi"})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.client.get("/api/settings").json()["default_preparer_id"], "kimi")
        self.assertEqual(self.client.put("/api/agent-installations/unknown", json={"argv": ["anything"]}).status_code, 400)

    def test_coordinator_is_persisted_channel_local_and_editable(self):
        from server.cli_driver import CliDriver
        from server.config import load_config

        path = self.root / "members.yaml"
        path.write_text("agents: []\nchannels: []\n", encoding="utf-8")
        self.cfg._state_path = self.root / "channels.state.yaml"
        members = [{"name": name, "backend": "kimi"} for name in ("developer", "architect", "reviewer")]
        body = {"name": "Team", "project_dir": str(self.root), "members": members, "coordinator_name": "architect"}
        response = self.client.post("/api/channels", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        channel_id = response.json()["id"]
        self.assertEqual(response.json()["coordinator_name"], "architect")
        self.assertEqual(load_config(path).channel(channel_id).coordinator_name, "architect")
        roster = self.cfg.roster_for(self.cfg.channel(channel_id))
        driver = CliDriver(channel_id=channel_id, project_dir=str(self.root))
        self.assertIn("你同时是本频道的统筹者", driver._roster_context(roster.member("architect"), roster))
        self.assertIn("本频道统筹者：@architect", driver._roster_context(roster.member("developer"), roster))
        profile = f"/api/channels/{channel_id}/profile"
        self.assertEqual(self.client.put(profile, json={"coordinator_name": "you"}).status_code, 400)
        self.assertEqual(self.client.put(profile, json={"coordinator_name": "reviewer"}).status_code, 200)
        self.assertEqual(self.client.get("/api/channels").json()["channels"][0]["coordinator_name"], "reviewer")
        self.assertEqual(self.client.delete(f"/api/channels/{channel_id}/members/reviewer").status_code, 200)
        self.assertEqual(self.client.get(f"/api/channels/{channel_id}/info").json()["coordinator_name"], "")

    def test_agent_install_catalog_and_same_origin_contract(self):
        data = self.client.get("/api/agent-installers").json()
        self.assertEqual(len(data["installers"]), 7)
        kimi = next(item for item in data["installers"] if item["backend"] == "kimi")
        self.assertEqual(kimi["installation"]["status"], "available")
        path = "/api/agent-installers/kimi/install"
        self.assertEqual(self.client.post(path, json={"confirm": False}).status_code, 422)
        self.assertEqual(self.client.post(path, json={"confirm": True}, headers={"Origin": "https://wrong.example"}).status_code, 403)
        result = self.client.post(path, json={"confirm": True}, headers={"Origin": "http://testserver"})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["status"], "completed")
        self.assertEqual(self.client.post("/api/agent-installers/unknown/install", json={"confirm": True}).status_code, 404)

    def test_setup_http_job_creates_group_and_returns_progress(self):
        blueprint = {"version": 1, "name": "自动群", "background": "自动配置", "notice": "", "members": [
            {"name": "coder", "backend": "kimi", "installation_id": "kimi", "role": "开发"}], "files": []}
        async def runner(installation, prompt, cwd):
            yield {"type": "text", "text": json.dumps(blueprint)}
        self.app.state.setups.runner = runner
        result = self.client.post("/api/channel-setups", json={"description": "开发支付服务", "preparer_id": "kimi", "idempotency_key": "one"})
        self.assertEqual(result.status_code, 200, result.text)
        job_id = result.json()["id"]
        for _ in range(50):
            job = self.client.get(f"/api/channel-setups/{job_id}").json()
            if job["status"] in ("completed", "failed"):
                break
        self.assertEqual(job["status"], "completed", job)
        self.assertTrue(job["events"])
        self.assertEqual(self.client.post(f"/api/channel-setups/{job_id}/retry").json()["channel_id"], job["channel_id"])

    def test_identity_chat_http_returns_a_reviewable_draft_bundle(self):
        project = self.root / "project"
        project.mkdir()
        (project / "README.md").write_text("支付服务项目", encoding="utf-8")

        prompts = []

        async def runner(installation, prompt, cwd):
            prompts.append(prompt)
            yield {"type": "text", "text": json.dumps({
                "reply": "我已经看过项目说明，先生成一份可编辑草稿。",
                "members": [{"name": "codex", "role": "支付后端"}],
                "background": "维护支付服务",
                "notice": "先测试后改代码",
                "files": [{"path": "implementation-plan.md", "content": "# Plan"}],
            }, ensure_ascii=False)}

        self.app.state.identity_drafts.runner = runner
        result = self.client.post("/api/identity-drafts/chat", json={
            "message": "先探索项目并准备团队",
            "members": ["codex"],
            "project_dir": str(project),
            "preparer_id": "kimi",
        })
        self.assertEqual(result.status_code, 200, result.text)
        body = result.json()
        self.assertIn("支付服务项目", prompts[0])
        self.assertEqual(body["draft"]["notice"], "先测试后改代码")
        self.assertEqual(body["draft"]["files"][0]["path"], "implementation-plan.md")

    def test_model_pool_accepts_harness_api_backends(self):
        for backend in ("claude", "pi", "kimi"):
            result = self.client.post("/api/models", json={
                "id": f"{backend}-api-model",
                "backend": backend,
                "label": f"{backend} API 模型",
                "base_url": "https://models.example/v1",
                "api_key": "secret",
            })
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["backend"], backend)

    def test_harness_accounts_endpoint_returns_account_snapshot(self):
        snapshot = [{"backend": "codex", "status": "authenticated", "quota": []}]
        with patch("server.api.routes_workspace.inspect_harness_accounts", return_value=snapshot):
            result = self.client.get("/api/harness-accounts")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["accounts"], snapshot)

    def test_nested_group_file_edit_and_revision_conflict(self):
        cid = self.create_group()
        files_dir = self.cfg.channel(cid).files_dir
        (files_dir / "design").mkdir(exist_ok=True)
        (files_dir / "design/notes.md").write_text("before")
        files = self.client.get(f"/api/channels/{cid}/files").json()["files"]
        self.assertEqual(files[0]["name"], "design/notes.md")
        loaded = self.client.get(f"/api/channels/{cid}/file-content", params={"file_id": files[0]["id"]})
        self.assertEqual(loaded.status_code, 200, loaded.text)
        body = {"content": "after", "base_revision": loaded.json()["revision"]}
        saved = self.client.put(f"/api/channels/{cid}/files/design/notes.md", json=body)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(self.client.put(f"/api/channels/{cid}/files/design/notes.md", json=body).status_code, 409)
        self.assertEqual((files_dir / "design/notes.md").read_text(), "after")
        self.assertEqual(self.client.get(f"/api/channels/{cid}/files/design/notes.md").content, b"after")

    def test_channel_uses_dot_prefixed_dir_and_migrates_legacy_dir(self):
        from server.channel_storage import channel_group_dir, legacy_channel_group_dir, migrate_channel_group_dir
        cid = self.create_group()
        channel = self.cfg.channel(cid)
        self.assertTrue(channel.group_dir.name.startswith("."))
        self.assertEqual(channel.group_dir.resolve(), channel_group_dir(self.root.resolve(), cid))
        # Simulate a legacy channel directory from an older version and verify atomic migration.
        legacy_dir = legacy_channel_group_dir(self.root, "legacy-chat")
        (legacy_dir / "files").mkdir(parents=True)
        (legacy_dir / "files" / "old-note.md").write_text("legacy content", encoding="utf-8")
        (legacy_dir / "notice.md").write_text("legacy notice", encoding="utf-8")
        migrated = migrate_channel_group_dir(self.root, "legacy-chat")
        self.assertEqual(migrated.name, ".legacy-chat")
        self.assertFalse(legacy_dir.exists())
        self.assertEqual((migrated / "files" / "old-note.md").read_text(encoding="utf-8"), "legacy content")
        self.assertEqual((migrated / "notice.md").read_text(encoding="utf-8"), "legacy notice")

    def test_group_files_dynamic_folders_rename_delete_and_file_ops(self):
        # Channel created with agent/user-defined folders only creates those folders (no hardcoded defaults).
        created_ch = self.client.post("/api/channels", json={
            "name": "Dynamic Folders",
            "project_dir": str(self.root),
            "members": [{"name": "reviewer", "backend": "kimi"}],
            "folders": ["experiments", "reports"],
            "files": [{"path": "experiments/baseline.md", "content": "# Baseline"}],
        })
        self.assertEqual(created_ch.status_code, 200, created_ch.text)
        cid = created_ch.json()["id"]
        listing = self.client.get(f"/api/channels/{cid}/files")
        self.assertEqual(listing.status_code, 200)
        payload = listing.json()
        self.assertEqual(payload["folders"], ["experiments", "reports"])

        # User creates a custom subfolder
        created = self.client.post(f"/api/channels/{cid}/file-folders", json={"folder": "research/benchmarks"})
        self.assertEqual(created.status_code, 200, created.text)
        self.assertEqual(created.json()["folder"], "research/benchmarks")
        self.assertEqual(self.client.post(f"/api/channels/{cid}/file-folders", json={"folder": "../escape"}).status_code, 400)

        # User renames a folder containing files
        renamed_dir = self.client.post(
            f"/api/channels/{cid}/file-folders/rename",
            json={"old_folder": "experiments", "new_folder": "runs"},
        )
        self.assertEqual(renamed_dir.status_code, 200, renamed_dir.text)
        self.assertEqual(renamed_dir.json()["folder"], "runs")
        self.assertEqual(
            self.client.post(
                f"/api/channels/{cid}/file-folders/rename",
                json={"old_folder": "runs", "new_folder": "runs/sub"},
            ).status_code,
            400,
        )
        files_dir = self.cfg.channel(cid).files_dir
        self.assertTrue((files_dir / "runs/baseline.md").is_file())
        self.assertFalse((files_dir / "experiments").exists())

        # User uploads into reports, renames file, moves file, and deletes file
        uploaded = self.client.post(
            f"/api/channels/{cid}/files",
            files={"file": ("summary.md", b"# Summary", "text/markdown")},
            data={"folder": "reports"},
        )
        self.assertEqual(uploaded.status_code, 200, uploaded.text)
        up_id = uploaded.json()["id"]
        renamed_file = self.client.post(
            f"/api/channels/{cid}/file-rename",
            json={"file_id": up_id, "new_name": "final-summary.md"},
        )
        self.assertEqual(renamed_file.status_code, 200, renamed_file.text)
        listed_names = [f["name"] for f in self.client.get(f"/api/channels/{cid}/files").json()["files"]]
        self.assertIn("reports/final-summary.md", listed_names)

        # Non-empty folder delete in empty mode returns 409; move_to_root moves files out safely
        self.assertEqual(
            self.client.post(f"/api/channels/{cid}/file-folders/delete", json={"folder": "runs", "mode": "empty"}).status_code,
            409,
        )
        moved_out = self.client.post(
            f"/api/channels/{cid}/file-folders/delete",
            json={"folder": "runs", "mode": "move_to_root"},
        )
        self.assertEqual(moved_out.status_code, 200, moved_out.text)
        self.assertTrue((files_dir / "baseline.md").is_file())
        self.assertFalse((files_dir / "runs").exists())

        # Delete file via DELETE endpoint
        deleted_file = self.client.delete(f"/api/channels/{cid}/files/baseline.md")
        self.assertEqual(deleted_file.status_code, 200, deleted_file.text)
        self.assertFalse((files_dir / "baseline.md").exists())

        # Delete folder and contents via delete_all
        deleted_all = self.client.post(
            f"/api/channels/{cid}/file-folders/delete",
            json={"folder": "reports", "mode": "delete_all"},
        )
        self.assertEqual(deleted_all.status_code, 200, deleted_all.text)
        self.assertFalse((files_dir / "reports").exists())

    def test_creating_channel_preserves_files_from_preparation_draft(self):
        result = self.client.post("/api/channels", json={
            "name": "Prepared team", "project_dir": str(self.root),
            "members": [{"name": "reviewer", "backend": "kimi"}],
            "files": [{"path": "design/plan.md", "content": "Team plan"}],
        })
        self.assertEqual(result.status_code, 200, result.text)
        channel = self.cfg.channel(result.json()["id"])
        self.assertEqual((channel.files_dir / "design/plan.md").read_text(), "Team plan")

    def test_group_files_are_isolated_between_channels_sharing_a_project(self):
        first = self.create_group()
        second = self.client.post("/api/channels", json={
            "name": "another", "project_dir": str(self.root), "members": [],
        })
        self.assertEqual(second.status_code, 200, second.text)
        second_id = second.json()["id"]
        uploaded = self.client.post(
            f"/api/channels/{first}/files",
            files={"file": ("first.md", b"first channel only", "text/markdown")},
        )
        self.assertEqual(uploaded.status_code, 200, uploaded.text)
        self.assertEqual([f["name"] for f in self.client.get(f"/api/channels/{first}/files").json()["files"]], ["first.md"])
        self.assertEqual(self.client.get(f"/api/channels/{second_id}/files").json()["files"], [])

    def test_invalid_manual_members_do_not_create_a_group(self):
        result = self.client.post("/api/channels", json={"name": "bad", "project_dir": str(self.root), "members": [{"name": "x", "backend": "invented"}]})
        self.assertEqual(result.status_code, 400)
        self.assertEqual(self.cfg.channels, [])
