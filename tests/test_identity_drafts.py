"""Identity drafting for new channels: advisory only, no model calls, no writes."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from server.config import AgentSpec, Config
from server.identity_drafts import IdentityDraftService
from server.preparer import run_preparer
from server.settings import WorkspaceSettings


class IdentityDraftTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="groupchat-identities-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.settings = WorkspaceSettings(self.root / "home")
        self.installation = SimpleNamespace(id="kimi", backend="kimi", status="available", display_name="Kimi", detail="", argv_prefix=["fake-kimi"])
        self.installation.available = True
        self.installations = SimpleNamespace(
            get=lambda key: self.installation if key == "kimi" else None,
            list_installations=lambda: [vars(self.installation)],
        )
        self.cfg = Config([AgentSpec("codex", "codex", "Codex", role="工程师")], [], [], self.root / "data")
        self.calls = []

    def service(self, runner):
        return IdentityDraftService(self.cfg, self.settings, self.installations, runner=runner)

    def reply(self, *members):
        async def run(installation, prompt, cwd):
            self.calls.append(prompt)
            self.assertNotEqual(Path(cwd), self.root / "existing")
            yield {"type": "text", "text": "```json\n" + json.dumps({"members": list(members)}, ensure_ascii=False) + "\n```"}
        return run

    async def test_draft_fills_identities_and_touches_nothing(self):
        project = self.root / "existing"
        project.mkdir()
        (project / "README.md").write_text("existing payment system")
        (project / ".env").write_text("SECRET_MUST_NOT_APPEAR=private")
        service = self.service(self.reply(
            {"name": "codex", "display_name": "后端执行", "role": "支付后端工程师", "background": "熟悉幂等与对账", "responsibility": "实现与回归"},
            {"name": "reviewer", "display_name": "审查", "role": "代码审查员"},
            {"name": "ghost", "role": "不存在的成员"},
        ))
        result = await service.draft(
            "修复重复扣费",
            ["codex", {"name": "reviewer", "backend": "kimi", "installation_id": "kimi", "role": "初审"}],
            project_dir=str(project), preparer_id="kimi",
        )
        members = result["draft"]["members"]
        self.assertEqual([m["name"] for m in members], ["codex", "reviewer"])
        self.assertEqual(members[0], {
            "id": "codex", "name": "codex", "agent_name": "codex", "backend": "codex",
            "display_name": "后端执行", "role": "支付后端工程师", "background": "熟悉幂等与对账", "responsibility": "实现与回归",
        })
        # The draft overrides what the user typed; fields it left out stay absent.
        self.assertEqual((members[1]["role"], members[1]["display_name"]), ("代码审查员", "审查"))
        self.assertNotIn("background", members[1])
        self.assertEqual(members[1]["installation_id"], "kimi")
        self.assertEqual(result["preparer_id"], "kimi")
        self.assertEqual(len(result["warnings"]), 1)
        self.assertIn("ghost", result["warnings"][0])
        prompt = self.calls[0]
        for expected in ("修复重复扣费", "codex", "reviewer", "existing payment system", "Kimi"):
            self.assertIn(expected, prompt)
        self.assertNotIn("SECRET_MUST_NOT_APPEAR", prompt)
        # Advisory only: no channel, no state file, no project change.
        self.assertEqual(self.cfg.channels, [])
        self.assertFalse((self.settings.home / "settings.json").exists())
        self.assertEqual(sorted(p.name for p in project.iterdir()), [".env", "README.md"])

    async def test_member_the_preparer_skipped_keeps_the_users_input(self):
        service = self.service(self.reply({"name": "codex", "role": "支付后端工程师"}))
        result = await service.draft("修复重复扣费", [
            "codex",
            {"name": "reviewer", "backend": "kimi", "installation_id": "kimi", "role": "初审", "background": "熟悉并发"},
        ], preparer_id="kimi")
        reviewer = result["draft"]["members"][1]
        self.assertEqual((reviewer["role"], reviewer["background"]), ("初审", "熟悉并发"))
        self.assertIn("reviewer", result["warnings"][0])

    async def test_invalid_output_is_repaired_once_then_fails(self):
        async def run(installation, prompt, cwd):
            self.calls.append(prompt)
            yield {"type": "text", "text": "not json" if len(self.calls) < 2 else json.dumps({"members": [{"name": "codex", "role": "工程师"}]})}
        service = self.service(run)
        result = await service.draft("目标", ["codex"], preparer_id="kimi")
        self.assertEqual(result["draft"]["members"][0]["role"], "工程师")
        self.assertIn("上次输出未通过校验", self.calls[1])

        self.calls.clear()
        service = self.service(self.reply({"name": "codex", "role": "x" * 5000}))
        with self.assertRaisesRegex(ValueError, "校验失败"):
            await service.draft("目标", ["codex"], preparer_id="kimi")
        self.assertEqual(len(self.calls), 2)

    async def test_unusable_input_is_rejected_before_any_preparer_runs(self):
        service = self.service(self.reply({"name": "codex", "role": "工程师"}))
        with self.assertRaises(ValueError):
            await service.draft("  ", ["codex"], preparer_id="kimi")
        with self.assertRaises(ValueError):
            await service.draft("目标", [], preparer_id="kimi")
        with self.assertRaises(ValueError):
            await service.draft("目标", ["unknown-template"], preparer_id="kimi")
        with self.assertRaises(ValueError):
            await service.draft("目标", ["codex"], project_dir=str(self.root / "missing"), preparer_id="kimi")
        with self.assertRaisesRegex(ValueError, "筹备 Agent 不可用"):
            await service.draft("目标", ["codex"], preparer_id="absent")
        self.assertEqual(self.calls, [])

    async def test_interactive_or_failed_preparer_is_reported(self):
        async def asks(installation, prompt, cwd):
            yield {"type": "input_request", "request_id": "1", "kind": "permission"}
        with self.assertRaisesRegex(RuntimeError, "交互"):
            await self.service(asks).draft("目标", ["codex"], preparer_id="kimi")

        async def fails(installation, prompt, cwd):
            yield {"type": "error", "error": "model refused"}
        with self.assertRaisesRegex(RuntimeError, "model refused"):
            await self.service(fails).draft("目标", ["codex"], preparer_id="kimi")

    async def test_preparer_auto_handles_isolated_permission_request(self):
        responses = []

        class FakeDriver:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

            async def _run_member(self, member, text, previous):
                yield {
                    "type": "input_request", "request_id": "permission-1", "kind": "permission",
                    "payload": {"options": [
                        {"optionId": "deny", "name": "拒绝"},
                        {"optionId": "allow-once", "name": "允许本次"},
                    ]},
                }
                yield {"type": "text", "text": '{"members": []}'}

            async def respond_request(self, name, request_id, result):
                responses.append((name, request_id, result))

            async def shutdown(self):
                return None

        installation = SimpleNamespace(id="agy", backend="agy")
        with patch("server.cli_driver.CliDriver", FakeDriver):
            events = [event async for event in run_preparer(installation, "prompt", self.root)]
        self.assertEqual([event["type"] for event in events], ["text"])
        self.assertEqual(responses, [("preparer", "permission-1", {"outcome": {"outcome": "selected", "optionId": "allow-once"}})])

    async def test_chat_falls_back_when_selected_preparer_has_no_runtime_access(self):
        fallback = SimpleNamespace(id="codex", backend="codex", status="available", display_name="Codex", detail="", argv_prefix=["fake-codex"])
        self.installations.get = lambda key: self.installation if key == "kimi" else fallback if key == "codex" else None
        self.installations.list_installations = lambda: [vars(self.installation), vars(fallback)]
        calls = []

        async def run(installation, prompt, cwd):
            calls.append(installation.id)
            if installation.id == "kimi":
                yield {"type": "error", "error": "Authentication required"}
                return
            yield {"type": "text", "text": json.dumps({
                "reply": "已切换到可用筹备 Agent。",
                "members": [{"name": "codex", "role": "工程师"}],
                "background": "项目背景",
                "notice": "先测试后改动",
                "files": [],
            }, ensure_ascii=False)}

        service = self.service(run)
        result = await service.chat("准备团队", ["codex"], preparer_id="kimi")
        self.assertEqual(calls, ["kimi", "codex"])
        self.assertEqual(result["preparer_id"], "codex")
        self.assertTrue(any("Kimi" in warning and "Codex" in warning for warning in result["warnings"]))

    async def test_chat_returns_editable_team_and_group_artifacts_from_project_context(self):
        project = self.root / "project"
        project.mkdir()
        (project / "README.md").write_text("这是一个支付服务，使用 FastAPI 和 PostgreSQL。", encoding="utf-8")
        calls = []

        async def run(installation, prompt, cwd):
            calls.append(prompt)
            yield {"type": "text", "text": json.dumps({
                "reply": "我先看过 README，建议加入支付后端和审查角色，并建立一份实施计划。",
                "members": [{"name": "codex", "display_name": "支付后端", "role": "支付后端工程师", "background": "熟悉 FastAPI", "responsibility": "接口与回归"}],
                "background": "维护支付服务，优先保证幂等与可回滚。",
                "notice": "所有改动先补测试，再更新实施计划。",
                "files": [{"path": "implementation-plan.md", "content": "# 实施计划\n\n- [ ] 梳理支付流程"}],
            }, ensure_ascii=False)}

        result = await self.service(run).chat(
            "先探索项目并准备团队",
            ["codex"],
            project_dir=str(project),
            preparer_id="kimi",
            history=[{"role": "user", "content": "我想维护支付服务"}],
            draft={"members": [{"name": "codex", "agent_name": "codex"}]},
        )
        self.assertIn("README", calls[0])
        self.assertIn("我想维护支付服务", calls[0])
        self.assertEqual(result["reply"].split("，")[0], "我先看过 README")
        self.assertEqual(result["draft"]["notice"], "所有改动先补测试，再更新实施计划。")
        self.assertEqual(result["draft"]["files"][0]["path"], "implementation-plan.md")

    async def test_three_member_draft_assigns_one_coordinator_with_an_opt_out(self):
        members = [{"name": name, "backend": "kimi"} for name in ("developer", "architect", "reviewer")]

        async def run(installation, prompt, cwd):
            self.calls.append(prompt)
            yield {"type": "text", "text": json.dumps({
                "members": [{"name": member["name"], "role": "工程师"} for member in members],
                "coordinator_name": "architect",
            })}

        service = self.service(run)
        result = await service.draft("组建项目团队", members)
        self.assertEqual(result["draft"]["coordinator_name"], "architect")
        self.assertEqual(len(result["draft"]["members"]), 3)
        self.assertIn("统筹者负责", self.calls[-1])
        result = await service.draft("组建项目团队", members, coordinator_enabled=False)
        self.assertEqual(result["draft"]["coordinator_name"], "")
        result = await service.draft("组建项目团队", members[:2])
        self.assertEqual(result["draft"]["coordinator_name"], "")
        result = await service.draft("组建项目团队", members, coordinator_name="reviewer")
        self.assertEqual(result["draft"]["coordinator_name"], "reviewer")
        with self.assertRaisesRegex(ValueError, "当前成员"):
            await service.draft("组建项目团队", members, coordinator_name="missing")

    async def test_chat_preserves_a_valid_coordinator_and_falls_back_when_omitted(self):
        members = [{"name": name, "backend": "kimi"} for name in ("developer", "architect", "reviewer")]

        async def run(installation, prompt, cwd):
            yield {"type": "text", "text": json.dumps({"reply": "已生成", "coordinator_name": "unlisted"})}

        service = self.service(run)
        result = await service.chat("组建团队", members)
        self.assertEqual(result["draft"]["coordinator_name"], "developer")
        result = await service.chat("更新背景", members, draft={"members": members, "coordinator_name": "reviewer"})
        self.assertEqual(result["draft"]["coordinator_name"], "reviewer")
        result = await service.chat("关闭统筹者", members, draft=result["draft"], coordinator_enabled=False)
        self.assertEqual(result["draft"]["coordinator_name"], "")

    async def test_chat_generates_and_preserves_editable_group_file_folders(self):
        async def run(installation, prompt, cwd):
            yield {"type": "text", "text": json.dumps({
                "reply": "已按实验场景规划目录",
                "folders": ["experiments", "diagnostics"],
                "files": [{"path": "reports/overview.md", "content": "# Overview"}],
            }, ensure_ascii=False)}

        service = self.service(run)
        result = await service.chat("组建实验团队", ["codex"])
        self.assertEqual(result["draft"]["folders"], ["experiments", "diagnostics", "reports"])


if __name__ == "__main__":
    unittest.main()
