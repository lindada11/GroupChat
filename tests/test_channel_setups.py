"""Transactional one-sentence setup tests; no model calls or user projects."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from server.config import Config, load_config
from server.channels import ChannelRegistry
from server.settings import WorkspaceSettings
from server.store import DataStore
from server.ws_hub import Hub


class SetupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="groupchat-setups-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.settings = WorkspaceSettings(self.root / "home")
        self.installation = SimpleNamespace(id="kimi", backend="kimi", status="available", display_name="Kimi", detail="", argv_prefix=["fake-kimi"])
        self.installations = SimpleNamespace(get=lambda key: self.installation if key == "kimi" else None,
                                            list_installations=lambda: [vars(self.installation)])
        self.cfg = Config([], [], [], self.root / "data")
        self.store = DataStore(self.cfg.data_dir)
        self.registry = ChannelRegistry(self.cfg, self.store, Hub(self.store))
        self.blueprint = {"version": 1, "name": "支付项目", "background": "处理重复扣费", "notice": "先验证再改动",
                          "members": [{"name": "developer", "backend": "kimi", "installation_id": "kimi", "role": "开发者", "background": "熟悉幂等"}],
                          "files": [{"path": "design/notes.md", "content": "设计记录"}]}

    def service(self, runner):
        from server.channel_setups import ChannelSetupService
        service = ChannelSetupService(self.registry, self.settings, self.installations, runner=runner)
        self.addAsyncCleanup(service.close)
        return service

    async def wait(self, service, job_id):
        for _ in range(200):
            job = service.get(job_id)
            if job["status"] in ("completed", "failed", "cancelled"):
                return job
            await asyncio.sleep(0.005)
        self.fail("setup did not finish")

    async def test_existing_project_creates_group_files_and_leaves_code_alone(self):
        project = self.root / "existing"
        project.mkdir()
        (project / "README.md").write_text("existing payment system")
        (project / "main.py").write_text("print('unchanged')")
        (project / ".env").write_text("SECRET_MUST_NOT_APPEAR=private")
        prompts = []

        async def run(installation, prompt, cwd):
            prompts.append(prompt)
            self.assertNotEqual(Path(cwd), project)
            yield {"type": "text", "text": json.dumps(self.blueprint)}

        service = self.service(run)
        job = await service.create("修复重复扣费", project_dir=str(project), preparer_id="kimi")
        done = await self.wait(service, job["id"])
        self.assertEqual(done["status"], "completed", done.get("error"))
        channel = self.cfg.channel(done["channel_id"])
        self.assertEqual((project / "main.py").read_text(), "print('unchanged')")
        self.assertEqual((channel.files_dir / "design/notes.md").read_text(), "设计记录")
        self.assertTrue((channel.files_dir / "plans/project-brief.md").is_file())
        self.assertTrue((channel.files_dir / "plans/implementation-plan.md").is_file())
        self.assertIn("existing payment system", prompts[0])
        self.assertNotIn("SECRET_MUST_NOT_APPEAR", prompts[0])
        self.assertEqual(self.cfg.roster_for(channel).member("developer").background, "熟悉幂等")

    async def test_new_project_uses_managed_directory_and_idempotent_retry_key(self):
        async def run(installation, prompt, cwd):
            yield {"type": "text", "text": json.dumps(self.blueprint)}
        service = self.service(run)
        job = await service.create("new app", preparer_id="kimi", idempotency_key="request-1")
        await self.wait(service, job["id"])
        again = await service.create("new app", preparer_id="kimi", idempotency_key="request-1")
        self.assertEqual(job["id"], again["id"])
        self.assertEqual(len(self.cfg.channels), 1)
        self.assertTrue(self.cfg.channels[0].project_dir.is_relative_to(self.settings.home / "projects"))

    async def test_generated_team_chooses_coordinator_and_respects_disabled_option(self):
        blueprint = {**self.blueprint, "members": [
            {"name": name, "backend": "kimi", "installation_id": "kimi"}
            for name in ("developer", "architect", "reviewer")
        ], "coordinator_name": "architect"}

        async def run(installation, prompt, cwd):
            yield {"type": "text", "text": json.dumps(blueprint)}

        service = self.service(run)
        for enabled, expected in ((True, "architect"), (False, "")):
            job = await service.create("new team", preparer_id="kimi", coordinator_enabled=enabled)
            done = await self.wait(service, job["id"])
            self.assertEqual(done["status"], "completed", done.get("error"))
            self.assertEqual(self.cfg.channel(done["channel_id"]).coordinator_name, expected)

    async def test_invalid_output_repairs_once_then_can_retry_without_duplicate_group(self):
        calls = []
        async def run(installation, prompt, cwd):
            calls.append(prompt)
            yield {"type": "text", "text": "invalid" if len(calls) < 3 else json.dumps(self.blueprint)}
        service = self.service(run)
        job = await service.create("new app", preparer_id="kimi")
        failed = await self.wait(service, job["id"])
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.cfg.channels, [])
        await service.retry(job["id"])
        done = await self.wait(service, job["id"])
        self.assertEqual(done["status"], "completed", done.get("error"))
        self.assertEqual(len(self.cfg.channels), 1)

    async def test_traversal_or_unknown_installation_never_commits(self):
        for mutation in ("path", "installation"):
            bad = json.loads(json.dumps(self.blueprint))
            if mutation == "path":
                bad["files"][0]["path"] = "../../main.py"
            else:
                bad["members"][0]["installation_id"] = "not-installed"
            async def run(installation, prompt, cwd):
                yield {"type": "text", "text": json.dumps(bad)}
            service = self.service(run)
            job = await service.create("new app", preparer_id="kimi")
            done = await self.wait(service, job["id"])
            self.assertEqual(done["status"], "failed")
            self.assertEqual(self.cfg.channels, [])

    async def test_cancel_does_not_delete_user_directory(self):
        started = asyncio.Event()
        async def run(installation, prompt, cwd):
            started.set()
            await asyncio.Event().wait()
            yield {"type": "text", "text": "never"}
        project = self.root / "user-project"
        project.mkdir()
        (project / "important.txt").write_text("keep")
        service = self.service(run)
        job = await service.create("work", project_dir=str(project), preparer_id="kimi")
        await asyncio.wait_for(started.wait(), 2)
        await service.cancel(job["id"])
        self.assertEqual(service.get(job["id"])["status"], "cancelled")
        self.assertEqual((project / "important.txt").read_text(), "keep")
        self.assertEqual(self.cfg.channels, [])

    async def test_restart_reconciles_committed_group_instead_of_creating_again(self):
        async def run(installation, prompt, cwd):
            yield {"type": "text", "text": json.dumps(self.blueprint)}
        service = self.service(run)
        job = await service.create("work", preparer_id="kimi")
        done = await self.wait(service, job["id"])
        saved = self.settings.home / "channel-setups" / f"{job['id']}.json"
        data = json.loads(saved.read_text())
        data["status"] = "validating"
        saved.write_text(json.dumps(data))
        restarted = self.service(run)
        self.assertEqual(restarted.get(job["id"])["status"], "completed")
        await restarted.retry(job["id"])
        self.assertEqual(len(self.cfg.channels), 1)
