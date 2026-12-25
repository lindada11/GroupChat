"""Regression coverage for the defects reproduced in the project assessment.

Run with: ./.venv/bin/python -m unittest discover -s tests -v
All disk writes and child processes are confined to temporary workspaces.
"""

import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from server.channels import ChannelRegistry
from server.cli_driver import CliDriver
from server.config import AgentSpec, ChannelRoster, Config, load_config
from server.store import DataStore
from server.team_bridge import TeamBridge, TurnRecord
from server.ws_hub import Hub


class TemporaryWorkspace(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="groupchat-tests-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict(os.environ, {"GROUPCHAT_HOME": str(self.root / "home"), "GROUPCHAT_SKIP_DISCOVERY": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.store = DataStore(self.root / "data")
        self.hub = Hub(self.store)

    def bridge(self, channel="review", command=""):
        member = AgentSpec("agent", "adapter", "Agent", command=command).to_member_spec()
        roster = ChannelRoster(channel, channel, self.root, [member])
        return TeamBridge(roster, self.store, self.hub, channel_id=channel, project_dir=self.root)


class ChannelTests(TemporaryWorkspace):
    def config_path(self):
        path = self.root / "members.yaml"
        path.write_text(yaml.safe_dump({
            "agents": [{"name": "agent", "backend": "codex"}],
            "humans": [{"name": "you"}],
            "channels": [{"id": "seed", "project_dir": str(self.root), "agents": ["agent"], "notice": "initial"}],
        }), encoding="utf-8")
        return path

    async def test_base_channel_member_changes_survive_restart(self):
        path = self.config_path()
        original = path.read_bytes()
        cfg = load_config(path)
        cfg.remove_member("seed", "agent")
        self.assertEqual(load_config(path).channel("seed").agent_names, [])
        self.assertEqual(path.read_bytes(), original)

    async def test_base_channel_notice_change_survives_restart(self):
        path = self.config_path()
        cfg = load_config(path)
        cfg.set_channel_notice("seed", "updated")
        self.assertEqual(load_config(path).channel("seed").notice, "updated")
        cfg.set_channel_notice("seed", "")
        self.assertEqual(load_config(path).channel("seed").notice, "")

    async def test_deleted_base_channel_stays_deleted_after_another_save(self):
        path = self.config_path()
        cfg = load_config(path)
        cfg.remove_channel("seed")
        reloaded = load_config(path)
        self.assertIsNone(reloaded.channel("seed"))
        registry = ChannelRegistry(reloaded, self.store, self.hub)
        await registry.create_channel("another", self.root, [])
        self.assertIsNone(load_config(path).channel("seed"))

    async def test_deleted_base_channel_can_be_recreated(self):
        path = self.config_path()
        cfg = load_config(path)
        original = cfg.channel("seed")
        cfg.remove_channel("seed")
        cfg.upsert_channel(original)
        self.assertEqual(load_config(path).channel("seed").agent_names, ["agent"])

    async def test_legacy_dynamic_channels_still_load(self):
        path = self.config_path()
        (self.root / "channels.state.yaml").write_text(yaml.safe_dump({
            "channels": [{"id": "dynamic", "project_dir": str(self.root), "agents": []}],
        }))
        self.assertEqual([c.id for c in load_config(path).channels], ["seed", "dynamic"])

    async def test_duplicate_channel_names_get_distinct_ids(self):
        cfg = Config([], [], [], self.root / "data")
        registry = ChannelRegistry(cfg, self.store, self.hub)
        first = await registry.create_channel("same-name", self.root, [])
        try:
            second = await registry.create_channel("same-name", self.root, [])
        except Exception as exc:
            self.fail(f"Creating the second channel raised {exc!r}")
        self.assertNotEqual(first.id, second.id)


class RuntimeTests(TemporaryWorkspace):
    async def test_agent_mentions_wake_teammates_and_stop_cycles(self):
        from server.team_bridge import StubDriver

        prompts = {
            "lead": "上下文参考 @tester。\n> @tester 这是一段引用\n```text\n@tester 这是示例\n```\n- @reviewer 请复核方案",
            "reviewer": "@tester：跑测试\n@lead 再做一次统筹",
            "tester": "@lead 重复唤醒\n测试通过",
        }
        called = []

        class HandoffDriver(StubDriver):
            async def dispatch(self, name, text, requester, bridge):
                if "以下是本次派活结果" in text:
                    yield {"type": "text", "text": f"{name} 汇报完毕"}
                    return
                called.append((name, requester, text))
                yield {"type": "text", "text": prompts[name]}

        roster = ChannelRoster("review", "评审群", self.root, [
            AgentSpec(name, "adapter", name).to_member_spec() for name in prompts
        ])
        bridge = TeamBridge(roster, self.store, self.hub, channel_id="review", project_dir=self.root)
        bridge.driver = HandoffDriver()
        self.addAsyncCleanup(bridge.shutdown)
        await bridge.startup()
        lead = await asyncio.wait_for(bridge.dispatch_turn("lead", "协调复核", requester="you", message_id="request-1"), 2)
        self.assertEqual([(name, requester) for name, requester, _ in called],
                         [("lead", "you"), ("reviewer", "lead"), ("tester", "reviewer")])
        self.assertIn("由同频道成员 @lead 唤醒", called[1][2])
        self.assertIn("群聊消息 ID：request-1", called[2][2])
        runs = {run["member"]: run for run in await bridge.task_runs()}
        self.assertEqual(lead.wakeups, [{"member": "reviewer", "status": "dispatched"}])
        self.assertEqual(runs["reviewer"]["parent_turn_id"], runs["lead"]["turn_id"])
        self.assertEqual(runs["tester"]["parent_turn_id"], runs["reviewer"]["turn_id"])
        self.assertIn("lead 汇报完毕", lead.reply)

    async def test_agent_wakeup_queues_a_busy_member_without_waiting_on_its_lock(self):
        from server.team_bridge import StubDriver

        started = asyncio.Event()
        release = asyncio.Event()

        class BusyDriver(StubDriver):
            async def dispatch(self, name, text, requester, bridge):
                if name == "reviewer" and requester == "you":
                    started.set()
                    await release.wait()
                reply = "@reviewer 接力检查" if name == "lead" and "以下是本次派活结果" not in text else "完成"
                yield {"type": "text", "text": reply}

        roster = ChannelRoster("review", "评审群", self.root, [
            AgentSpec(name, "adapter", name).to_member_spec() for name in ("lead", "reviewer")
        ])
        bridge = TeamBridge(roster, self.store, self.hub, channel_id="review", project_dir=self.root)
        bridge.driver = BusyDriver()
        self.addAsyncCleanup(bridge.shutdown)
        await bridge.startup()
        bridge.schedule_turn("reviewer", "先处理本轮", requester="you", message_id="busy")
        await asyncio.wait_for(started.wait(), 2)
        lead = await asyncio.wait_for(bridge.dispatch_turn("lead", "协调复核", requester="you", message_id="request-1"), 2)
        self.assertEqual(lead.wakeups, [{"member": "reviewer", "status": "queued"}])
        release.set()
        await asyncio.wait_for(asyncio.gather(*bridge._pending_tasks), 2)
        self.assertEqual([turn.requester for turn in bridge._turns["reviewer"]], ["you", "lead"])
        self.assertEqual(bridge._turns["reviewer"][-1].parent_turn_id, lead.turn_id)

    async def test_queued_teammate_can_wake_coordinator_and_stops_at_member_cap(self):
        from server.team_bridge import StubDriver

        started = asyncio.Event()
        release = asyncio.Event()
        seen_prompts: list[tuple[str, str, str]] = []

        class CallbackDriver(StubDriver):
            async def dispatch(self, name, text, requester, bridge):
                seen_prompts.append((name, requester, text))
                if name == "reviewer" and requester == "you":
                    started.set()
                    await release.wait()
                    yield {"type": "text", "text": "前序完成"}
                    return
                if "以下是本次派活结果" in text:
                    yield {"type": "text", "text": f"{name} 已汇总"}
                    return
                if name == "lead":
                    yield {"type": "text", "text": "@reviewer 接力检查"}
                else:
                    yield {"type": "text", "text": "**@lead**：排查已完成，请统筹下一步"}

        roster = ChannelRoster("review", "评审群", self.root, [
            AgentSpec(name, "adapter", name).to_member_spec() for name in ("lead", "reviewer")
        ])
        bridge = TeamBridge(roster, self.store, self.hub, channel_id="review", project_dir=self.root)
        bridge.driver = CallbackDriver()
        self.addAsyncCleanup(bridge.shutdown)
        await bridge.startup()
        bridge.schedule_turn("reviewer", "先处理本轮", requester="you", message_id="busy")
        await asyncio.wait_for(started.wait(), 2)
        lead = await asyncio.wait_for(bridge.dispatch_turn("lead", "协调复核", requester="you", message_id="request-1"), 2)
        self.assertEqual(lead.wakeups, [{"member": "reviewer", "status": "queued"}])
        release.set()
        while bridge._pending_tasks:
            await asyncio.wait_for(asyncio.gather(*list(bridge._pending_tasks)), 2)
        # Queued reviewer woke lead back up; bounded cap stopped any infinite ping-pong.
        self.assertGreaterEqual(len(bridge._turns["lead"]), 2)
        self.assertEqual(bridge._turns["lead"][1].requester, "reviewer")
        reviewer_queued_prompt = next(text for n, req, text in seen_prompts if n == "reviewer" and req == "lead")
        self.assertIn("对方未阻塞等待本轮输出", reviewer_queued_prompt)
        self.assertIn("可唤醒的同频道成员：@lead", reviewer_queued_prompt)
        # Total agent-initiated wakeups stay bounded by MAX_WAKEUPS_PER_MEMBER (2 each) and MAX_WAKEUPS_PER_TASK (6).
        self.assertLessEqual(len(bridge._turns["lead"]), 3)
        self.assertLessEqual(len(bridge._turns["reviewer"]), 4)

    async def test_multi_mention_root_allows_teammate_to_wake_coordinator(self):
        from server.chat_service import post_channel_message
        from server.config import MemberSpec
        from server.team_bridge import StubDriver

        class MultiRootDriver(StubDriver):
            async def dispatch(self, name, text, requester, bridge):
                if "以下是本次派活结果" in text:
                    yield {"type": "text", "text": f"{name} 汇总完毕"}
                    return
                if name == "codex" and requester == "you":
                    yield {"type": "text", "text": "- **@agy**：排查完成，请统筹下一步"}
                    return
                yield {"type": "text", "text": f"{name} 收到（requester={requester}）"}

        roster = ChannelRoster("review", "评审群", self.root, [
            MemberSpec(name="you", kind="human", display_name="You"),
            AgentSpec("agy", "adapter", "agy").to_member_spec(),
            AgentSpec("codex", "adapter", "codex").to_member_spec(),
        ])
        bridge = TeamBridge(roster, self.store, self.hub, channel_id="review", project_dir=self.root)
        bridge.driver = MultiRootDriver()
        self.addAsyncCleanup(bridge.shutdown)
        await bridge.startup()

        class FakeRegistry:
            def roster(self, cid):
                return roster if cid == "review" else None

            async def get_or_create_bridge(self, cid):
                return bridge

        await post_channel_message(FakeRegistry(), self.store, "review", author="you", text="@agy @codex 各自看一下")
        while bridge._pending_tasks:
            await asyncio.wait_for(asyncio.gather(*list(bridge._pending_tasks)), 2)
        self.assertEqual([t.requester for t in bridge._turns["agy"]], ["you", "codex"])

    async def test_waiting_parent_excluded_from_child_prompt_and_followup_falls_back_on_expiry(self):
        from server.team_bridge import StubDriver

        seen_prompts: dict[str, str] = {}

        class ExpiringFollowUpDriver(StubDriver):
            async def dispatch(self, name, text, requester, bridge):
                if name == "reviewer":
                    seen_prompts["reviewer"] = text
                    yield {"type": "text", "text": "诊断结论：测试噪声导致波动"}
                    return
                if "以下是本次派活结果" in text:
                    seen_prompts["follow_up"] = text
                    yield {"type": "input_request", "request_id": "perm-1", "kind": "permission", "payload": {}}
                    yield {"type": "input_resolved", "request_id": "perm-1", "resolution": "expired"}
                    return
                yield {"type": "text", "text": "@reviewer 排查波动原因"}

        roster = ChannelRoster("review", "评审群", self.root, [
            AgentSpec(name, "adapter", name).to_member_spec() for name in ("lead", "reviewer")
        ])
        bridge = TeamBridge(roster, self.store, self.hub, channel_id="review", project_dir=self.root)
        bridge.driver = ExpiringFollowUpDriver()
        self.addAsyncCleanup(bridge.shutdown)
        await bridge.startup()
        lead = await asyncio.wait_for(bridge.dispatch_turn("lead", "统筹诊断", requester="you", message_id="req-fallback"), 2)
        self.assertIn("对方正在等待你的结果并会自动汇总", seen_prompts["reviewer"])
        self.assertNotIn("可唤醒的同频道成员", seen_prompts["reviewer"])
        self.assertEqual(lead.status, "expired")
        self.assertIn("【降级汇总】", lead.reply)
        self.assertIn("诊断结论：测试噪声导致波动", lead.reply)
        self.assertTrue(lead.reply_id)
        messages = await self.store.list_messages("review")
        self.assertTrue(any(m["id"] == lead.reply_id and "【降级汇总】" in m["text"] for m in messages))

    async def test_retried_child_can_wake_finished_parent(self):
        from server.team_bridge import StubDriver

        attempts = {"pi": 0}

        class RetryChildDriver(StubDriver):
            async def dispatch(self, name, text, requester, bridge):
                if "以下是本次派活结果" in text:
                    yield {"type": "text", "text": f"{name} 汇总完成"}
                    return
                if name == "lead" and requester == "you":
                    yield {"type": "text", "text": "@pi 产出报告"}
                    return
                if name == "pi":
                    attempts["pi"] += 1
                    if attempts["pi"] == 1:
                        yield {"type": "error", "error": "content_filter"}
                    else:
                        yield {"type": "text", "text": "@lead 报告已补齐，请更新最终汇总"}
                    return
                yield {"type": "text", "text": f"{name} 已收到补齐结果"}

        roster = ChannelRoster("review", "评审群", self.root, [
            AgentSpec(name, "adapter", name).to_member_spec() for name in ("lead", "pi")
        ])
        bridge = TeamBridge(roster, self.store, self.hub, channel_id="review", project_dir=self.root)
        bridge.driver = RetryChildDriver()
        self.addAsyncCleanup(bridge.shutdown)
        await bridge.startup()
        await asyncio.wait_for(bridge.dispatch_turn("lead", "统筹出报告", requester="you", message_id="req-retry"), 2)
        failed_pi = bridge._turns["pi"][-1]
        self.assertEqual(failed_pi.status, "error")
        bridge.retry_turn(failed_pi.turn_id)
        while bridge._pending_tasks:
            await asyncio.wait_for(asyncio.gather(*list(bridge._pending_tasks)), 2)
        self.assertEqual([t.requester for t in bridge._turns["lead"]], ["you", "pi"])

    async def test_archived_conversation_remains_searchable_and_keeps_its_trace(self):
        from server.store import Message
        from server.team_bridge import StubDriver

        bridge = self.bridge()
        self.store.set_transcript_dir_resolver(lambda _: bridge._group_dir / "transcript")
        bridge.driver = StubDriver()
        await bridge.startup()
        await self.store.append_message(Message(
            id="old-request", team="review", author="you", author_kind="human",
            text="archive needle\n\n---\n\nbody after separator", avatar="",
        ))
        turn = await bridge.dispatch_turn("agent", "archive needle", requester="you", message_id="old-request")
        archived = await bridge.reset_conversation(archive=True)
        self.assertEqual(await self.store.list_messages("review"), [])
        self.assertEqual(await bridge.task_runs(), [])
        results = await self.store.search_messages("review", "body after separator")
        self.assertEqual([(row["id"], row["archive_id"], row["author"]) for row in results], [
            ("old-request", archived["archive_id"], "you"),
        ])
        found = await self.store.message_context("review", "old-request")
        self.assertEqual(found["message"]["text"], "archive needle\n\n---\n\nbody after separator")
        self.assertTrue(await bridge.member_trace("agent", turn.turn_id))
        await bridge.shutdown()

    def add_turn(self, bridge, *, session="session-123", prompt="修复账单重复扣费", reply="已加入幂等键，待上线验证"):
        turn = TurnRecord("turn-123", "agent", "you", prompt, status="done", reply=reply,
                          started_at=time.time() - 1, ended_at=time.time(), session_id=session)
        turn.events = [{"type": "text", "text": reply}]
        bridge._turns.setdefault("agent", []).append(turn)
        bridge._persist_turn(turn)
        bridge.driver.set_session("agent", session)
        return turn

    async def test_session_survives_driver_restart(self):
        bridge = self.bridge()
        bridge.driver.set_session("agent", "session-123")
        self.assertEqual(self.bridge().driver.get_session("agent"), "session-123")

    async def test_sessions_are_isolated_by_channel(self):
        self.bridge("one").driver.set_session("agent", "one-session")
        self.bridge("two").driver.set_session("agent", "two-session")
        self.assertEqual(self.bridge("one").driver.get_session("agent"), "one-session")
        self.assertEqual(self.bridge("two").driver.get_session("agent"), "two-session")

    async def test_legacy_trace_session_is_restored_on_startup(self):
        bridge = self.bridge()
        self.add_turn(bridge)
        # Before durable runtime state was introduced, only completed traces existed.
        (bridge._group_dir / "runtime.json").unlink(missing_ok=True)
        restarted = self.bridge()
        with patch.dict(os.environ, {"GROUPCHAT_PROACTIVE_INTERVAL": "0"}):
            restarted._scan_interval = 0
            await restarted.startup()
        self.assertEqual(restarted.driver.get_session("agent"), "session-123")
        await restarted.shutdown()

    async def test_cleared_session_is_not_resurrected_from_legacy_traces(self):
        bridge = self.bridge()
        self.add_turn(bridge)
        bridge.driver.clear_session("agent")
        restarted = self.bridge()
        restarted._scan_interval = 0
        await restarted.startup()
        self.assertIsNone(restarted.driver.get_session("agent"))
        await restarted.shutdown()

    async def test_missing_binary_marks_turn_and_end_event_as_error(self):
        bridge = self.bridge(command=str(self.root / "nonexistent-binary"))
        await bridge.dispatch_turn("agent", "probe", requester="you")
        turn = bridge._turns["agent"][0]
        self.assertTrue(any(e["type"] == "error" for e in turn.events))
        self.assertEqual(turn.status, "error")
        self.assertEqual(next(e for e in turn.events if e["type"] == "turn_end")["status"], "error")
        self.assertEqual([e for e in turn.events if e["type"] == "status"][-1]["status"], "error")
        saved = json.loads(next(bridge._trace_dir.glob("*/*.json")).read_text())
        self.assertEqual(saved["status"], "error")

    async def test_failed_turn_exposes_terminal_member_health(self):
        bridge = self.bridge(command=str(self.root / "nonexistent-binary"))
        await bridge.dispatch_turn("agent", "probe", requester="you")
        health = bridge.member_health("agent")
        self.assertEqual(health["state"], "error")
        self.assertIn("failed", health["detail"].lower())

    async def test_proactive_no_action_does_not_hide_cli_failure(self):
        bridge = self.bridge()

        async def run(member, text, prev_session, model_spec=None):
            yield {"type": "text", "text": "[NO_ACTION]"}
            yield {"type": "error", "error": "failed to finish"}

        with patch.object(bridge.driver, "_run_member", run):
            await bridge.dispatch_turn("agent", "scan", requester="system", proactive=True)
        self.assertEqual(bridge._turns["agent"][0].status, "error")

    async def test_quota_failure_exposes_quota_health_and_terminal_status(self):
        bridge = self.bridge()

        async def run(member, text, prev_session, model_spec=None):
            yield {"type": "error", "error": "429 quota exceeded; resource exhausted"}

        with patch.object(bridge.driver, "_run_member", run):
            await bridge.dispatch_turn("agent", "scan", requester="you")
        self.assertEqual(bridge.member_health("agent")["state"], "quota_exhausted")
        self.assertEqual([e for e in bridge._turns["agent"][0].events if e["type"] == "status"][-1]["status"], "quota_exhausted")

    async def test_proactive_trigger_only_schedules_selected_members(self):
        from server.config import MemberSpec

        first = MemberSpec("first", "external_cli", "First", backend="codex", responsibility="执行")
        second = MemberSpec("second", "external_cli", "Second", backend="claude", responsibility="审查")
        roster = ChannelRoster("proactive", "Proactive", self.root, [first, second])
        bridge = TeamBridge(roster, self.store, self.hub, channel_id="proactive", project_dir=self.root)
        bridge.set_proactive_config(True, ["second"])
        calls = []

        async def scan(member):
            calls.append(member.name)

        bridge._proactive_scan = scan
        self.assertEqual(bridge.trigger_proactive_scans(), ["second"])
        await asyncio.sleep(0)
        self.assertEqual(calls, ["second"])

    async def test_manual_proactive_trigger_can_scan_empty_conversation_and_deduplicates_pending_work(self):
        from server.config import MemberSpec
        from server.team_bridge import StubDriver

        member = MemberSpec("agent", "external_cli", "Agent", backend="codex", responsibility="审查")
        roster = ChannelRoster("manual", "Manual", self.root, [member], notice="空频道的巡查职责")
        bridge = TeamBridge(roster, self.store, self.hub, channel_id="manual", project_dir=self.root)
        release = asyncio.Event()

        class ScanDriver(StubDriver):
            async def dispatch(self, name, text, requester, active_bridge):
                self.prompt = text
                await release.wait()
                yield {"type": "text", "text": "[NO_ACTION]"}

        bridge.driver = ScanDriver()
        await bridge.startup()
        self.addAsyncCleanup(bridge.shutdown)
        bridge.set_proactive_config(False, ["agent"], 0)
        first = await bridge.trigger_proactive_scans_if_new(manual=True)
        self.assertEqual(first["triggered"], ["agent"])
        self.assertFalse(first["has_new_messages"])
        self.assertEqual(first["runs"][0]["status"], "queued")
        repeated = await bridge.trigger_proactive_scans_if_new(manual=True)
        self.assertEqual(repeated["triggered"], [])
        self.assertEqual(repeated["already_scheduled"], ["agent"])
        self.assertEqual(repeated["runs"][0]["turn_id"], first["runs"][0]["turn_id"])
        release.set()
        await asyncio.gather(*bridge._pending_tasks)
        latest, = await bridge.task_runs()
        self.assertEqual(latest["status"], "skipped")
        self.assertIn("如果当前没有聊天记录", bridge.driver.prompt)
        self.assertIn("空频道的巡查职责", bridge.driver.prompt)
        self.assertEqual(await self.store.list_messages("manual"), [])
        second = await bridge.trigger_proactive_scans_if_new(manual=True)
        self.assertEqual(second["triggered"], ["agent"])
        await asyncio.gather(*bridge._pending_tasks)
        self.assertEqual(await self.store.list_messages("manual"), [])

    async def test_manual_proactive_trigger_queues_behind_current_turn(self):
        from server.team_bridge import StubDriver

        started = asyncio.Event()
        release = asyncio.Event()

        class BusyDriver(StubDriver):
            async def dispatch(self, name, text, requester, active_bridge):
                if requester == "you":
                    started.set()
                    await release.wait()
                    yield {"type": "text", "text": "已完成原任务"}
                else:
                    yield {"type": "text", "text": "巡查发现一个待办"}

        bridge = self.bridge()
        bridge.driver = BusyDriver()
        await bridge.startup()
        self.addAsyncCleanup(bridge.shutdown)
        bridge.schedule_turn("agent", "原任务", requester="you", message_id="first")
        await asyncio.wait_for(started.wait(), 2)
        result = await bridge.trigger_proactive_scans_if_new(manual=True, members=["agent"])
        self.assertEqual(result["runs"][0]["status"], "queued")
        self.assertEqual(bridge.member_health("agent")["state"], "running")
        release.set()
        await asyncio.wait_for(asyncio.gather(*bridge._pending_tasks), 2)
        self.assertEqual((await bridge.task_runs())[-1]["status"], "done")
        self.assertEqual((await self.store.list_messages("review"))[-1]["text"], "巡查发现一个待办")

    async def test_automatic_proactive_scans_still_require_new_human_messages(self):
        from server.store import Message
        from server.team_bridge import StubDriver

        bridge = self.bridge()
        bridge.driver = StubDriver()
        await bridge.startup()
        self.addAsyncCleanup(bridge.shutdown)
        bridge.set_proactive_config(True)
        self.assertEqual((await bridge.trigger_proactive_scans_if_new())["reason"], "no_new_messages")
        await self.store.append_message(Message("first", "review", "you", "human", "请查看"))
        self.assertEqual((await bridge.trigger_proactive_scans_if_new())["triggered"], ["agent"])
        await asyncio.gather(*bridge._pending_tasks)
        self.assertEqual((await bridge.trigger_proactive_scans_if_new())["reason"], "no_new_messages")

    async def test_session_handshake_is_metadata_not_a_user_timeline_step(self):
        bridge = self.bridge()

        async def run(member, text, prev_session, model_spec=None):
            yield {"type": "session", "session_id": "native-session"}
            yield {"type": "text", "text": "完成"}

        with patch.object(bridge.driver, "_run_member", run):
            await bridge.dispatch_turn("agent", "执行任务", requester="you")

        turn = bridge._turns["agent"][0]
        self.assertEqual(turn.session_id, "native-session")
        self.assertFalse(any(event.get("type") == "session" for event in turn.events))

    async def test_local_child_process_reply_is_successful(self):
        script = self.root / "reply.py"
        script.write_text('import sys\nsys.stdin.read()\nprint(\'{"type":"text","text":"hello"}\')\n')
        import shlex
        bridge = self.bridge(command=f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}")
        await bridge.dispatch_turn("agent", "probe", requester="you")
        turn = bridge._turns["agent"][0]
        self.assertEqual(turn.status, "done")
        self.assertEqual(turn.reply, "hello")

    async def captured_prompt(self, bridge):
        seen = []

        async def run(member, text, prev_session, model_spec=None):
            seen.append((text, prev_session))
            yield {"type": "session", "session_id": "next-session"}
            yield {"type": "text", "text": "continued"}

        with patch.object(bridge.driver, "_run_member", run):
            await bridge.dispatch_turn("agent", "继续", requester="you")
        return seen[0]

    async def test_compact_preserves_traces_and_injects_summary_after_restart(self):
        bridge = self.bridge()
        old = self.add_turn(bridge)
        await bridge.compact_member_context("agent")
        self.assertTrue((bridge._trace_dir / "agent" / "turn-123.json").is_file(), "Compaction deleted original trace")
        restarted = self.bridge()
        restarted._restore_turns()
        text, session = await self.captured_prompt(restarted)
        self.assertIsNone(session)
        self.assertIn("修复账单重复扣费", text)
        self.assertIn("已加入幂等键，待上线验证", text)
        self.assertEqual(await restarted.member_trace("agent", old.turn_id), old.events)

    async def test_resume_uses_saved_session(self):
        self.add_turn(self.bridge())
        text, session = await self.captured_prompt(self.bridge())
        self.assertEqual(session, "session-123")

    async def test_clear_removes_compacted_summary_after_restart(self):
        bridge = self.bridge()
        self.add_turn(bridge)
        await bridge.compact_member_context("agent")
        await bridge.clear_member_context("agent")
        text, session = await self.captured_prompt(self.bridge())
        self.assertIsNone(session)
        self.assertNotIn("已加入幂等键", text)

    async def test_reset_removes_all_sessions_and_summaries_after_restart(self):
        bridge = self.bridge()
        self.add_turn(bridge)
        await bridge.compact_member_context("agent")
        bridge.driver.set_session("other", "other-session")
        await bridge.reset_conversation()
        restarted = self.bridge()
        text, session = await self.captured_prompt(restarted)
        self.assertIsNone(session)
        self.assertIsNone(restarted.driver.get_session("other"))
        self.assertNotIn("已加入幂等键", text)

    async def test_compact_rejects_an_active_turn(self):
        bridge = self.bridge()
        self.add_turn(bridge)
        bridge._active_turns["agent"] = bridge._turns["agent"][0]
        with self.assertRaises(RuntimeError):
            await bridge.compact_member_context("agent")
        self.assertEqual(bridge.driver.get_session("agent"), "session-123")

    async def test_clear_rejects_an_active_turn(self):
        bridge = self.bridge()
        self.add_turn(bridge)
        bridge._active_turns["agent"] = bridge._turns["agent"][0]
        with self.assertRaises(RuntimeError):
            await bridge.clear_member_context("agent")
        self.assertEqual(bridge.driver.get_session("agent"), "session-123")

    async def test_clear_and_reset_reject_while_reply_is_still_being_persisted(self):
        bridge = self.bridge()
        reached_store = asyncio.Event()
        release_store = asyncio.Event()
        append = self.store.append_message

        async def paused_append(message):
            reached_store.set()
            await release_store.wait()
            await append(message)

        async def run(member, text, prev_session, model_spec=None):
            yield {"type": "text", "text": "reply"}

        with patch.object(self.store, "append_message", paused_append), patch.object(bridge.driver, "_run_member", run):
            task = asyncio.create_task(bridge.dispatch_turn("agent", "task", requester="you"))
            try:
                await asyncio.wait_for(reached_store.wait(), timeout=2)
                with self.assertRaises(RuntimeError):
                    await bridge.clear_member_context("agent")
                with self.assertRaises(RuntimeError):
                    await bridge.reset_conversation()
            finally:
                release_store.set()
                await task
        await bridge.clear_member_context("agent")
        restarted = self.bridge()
        restarted._restore_turns()
        self.assertEqual(await restarted.member_context("agent"), [])

    async def test_same_member_turns_run_serially(self):
        bridge = self.bridge()
        active = 0
        peak = 0

        async def run(member, text, prev_session, model_spec=None):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0)
            yield {"type": "text", "text": "reply"}
            active -= 1

        with patch.object(bridge.driver, "_run_member", run):
            await asyncio.gather(bridge.dispatch_turn("agent", "one", requester="you"),
                                 bridge.dispatch_turn("agent", "two", requester="you"))
        self.assertEqual(peak, 1, "Concurrent turns use the same native CLI session")
        self.assertEqual(len(await bridge.member_context("agent")), 2)

    async def test_compact_reports_retained_history_count(self):
        bridge = self.bridge()
        self.add_turn(bridge)
        bridge._turns["agent"].append(TurnRecord("turn-456", "agent", "you", "continue", reply="done", status="done"))
        result = await bridge.compact_member_context("agent")
        self.assertEqual(result["after_turns"], 2)

    async def test_summary_is_bounded_for_large_history(self):
        bridge = self.bridge()
        for i in range(30):
            bridge._turns.setdefault("agent", []).append(TurnRecord(
                f"large-{i}", "agent", "you", "X" * 10000, reply=f"result-{i}-" + "Y" * 10000, status="done"))
        await bridge.compact_member_context("agent")
        text, _ = await self.captured_prompt(self.bridge())
        self.assertLess(len(text), 20000)
        self.assertIn("result-29-", text)


class FileTests(TemporaryWorkspace):
    async def test_deleted_direct_file_id_does_not_resolve_a_different_file(self):
        directory = self.store._files_dir("review")
        (directory / "report").write_text("old")
        (directory / "report-other.txt").write_text("different file")
        (directory / "report").unlink()
        self.assertIsNone(await self.store.file_path("review", "report"))

    async def test_direct_file_keeps_its_name_and_can_be_downloaded(self):
        path = self.store._files_dir("review") / "design-notes.md"
        path.write_text("design")
        entry = (await self.store.list_files("review"))[0]
        self.assertEqual(entry["name"], "design-notes.md")
        self.assertEqual(await self.store.file_path("review", entry["id"]), path)

    async def test_direct_file_appears_after_upload(self):
        await self.store.save_file("review", "uploaded.txt", b"upload", "text/plain", "you")
        (self.store._files_dir("review") / "manual.txt").write_text("manual")
        self.assertEqual({x["name"] for x in await self.store.list_files("review")}, {"uploaded.txt", "manual.txt"})

    async def test_old_uploads_remain_visible_after_restart_and_new_upload(self):
        await self.store.save_file("review", "old.txt", b"old", "text/plain", "you")
        restarted = DataStore(self.root / "data")
        await restarted.save_file("review", "new.txt", b"new", "text/plain", "you")
        self.assertEqual({x["name"] for x in await restarted.list_files("review")}, {"old.txt", "new.txt"})

    async def test_file_list_reflects_disk_size_and_deletion(self):
        uploaded = await self.store.save_file("review", "uploaded.txt", b"old", "text/plain", "you")
        path = Path(uploaded.path)
        path.write_bytes(b"new-long-content")
        entry = (await self.store.list_files("review"))[0]
        self.assertEqual(entry["size"], 16)
        self.assertEqual(entry["mime"], "text/plain")
        path.unlink()
        self.assertEqual(await self.store.list_files("review"), [])
        self.assertIsNone(await self.store.file_path("review", uploaded.id))


class CoordinationAndRoutingTests(TemporaryWorkspace):
    async def test_unmentioned_message_routes_to_primary_agent_and_forces_reply(self):
        from server.chat_service import post_channel_message
        from server.config import MemberSpec
        from server.team_bridge import StubDriver

        calls: list[tuple[str, str]] = []

        class SilentPrimaryDriver(StubDriver):
            async def dispatch(self, name, text, requester, bridge):
                calls.append((name, text))
                yield {"type": "text", "text": "[NO_ACTION]"}

        roster = ChannelRoster("team", "协作群", self.root, [
            MemberSpec(name="you", kind="human", display_name="You"),
            AgentSpec("alpha", "adapter", "Alpha").to_member_spec(),
            AgentSpec("coord", "adapter", "Coord").to_member_spec(),
        ], coordinator_name="coord")
        bridge = TeamBridge(roster, self.store, self.hub, channel_id="team", project_dir=self.root)
        bridge.driver = SilentPrimaryDriver()
        self.addAsyncCleanup(bridge.shutdown)
        await bridge.startup()

        class FakeRegistry:
            def roster(self, cid):
                return roster if cid == "team" else None

            async def get_or_create_bridge(self, cid):
                return bridge

        msg, recipients = await post_channel_message(FakeRegistry(), self.store, "team", author="you", text="现在进度如何？")
        self.assertEqual(recipients, ["coord"])
        self.assertEqual(msg.mentions, ["coord"])
        while bridge._pending_tasks:
            await asyncio.wait_for(asyncio.gather(*list(bridge._pending_tasks)), 2)
        # Primary agent tried [NO_ACTION], retried once, and still posted a guaranteed fallback reply.
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0], "coord")
        self.assertIn("【主 Agent 回复】", calls[0][1])
        history = await self.store.list_messages("team")
        agent_replies = [m for m in history if m["author"] == "coord"]
        self.assertEqual(len(agent_replies), 1)
        self.assertTrue(agent_replies[0]["text"].strip())

    async def test_recent_agent_within_3_intervals_reads_and_can_stay_silent_or_reply(self):
        from server.chat_service import post_channel_message
        from server.config import MemberSpec
        from server.team_bridge import StubDriver

        seen: list[tuple[str, str]] = []
        mode = {"beta": "silent"}

        class ContextAwareDriver(StubDriver):
            async def dispatch(self, name, text, requester, bridge):
                seen.append((name, text))
                if "【近期对话跟进】" in text:
                    if mode.get(name) == "silent":
                        yield {"type": "text", "text": "[NO_ACTION]"}
                    else:
                        yield {"type": "text", "text": f"{name} 补充说明"}
                    return
                yield {"type": "text", "text": f"{name} 正式回答"}

        roster = ChannelRoster("team", "协作群", self.root, [
            MemberSpec(name="you", kind="human", display_name="You"),
            AgentSpec("alpha", "adapter", "Alpha").to_member_spec(),
            AgentSpec("beta", "adapter", "Beta").to_member_spec(),
            AgentSpec("gamma", "adapter", "Gamma").to_member_spec(),
        ], coordinator_name="alpha")
        bridge = TeamBridge(roster, self.store, self.hub, channel_id="team", project_dir=self.root)
        bridge.driver = ContextAwareDriver()
        self.addAsyncCleanup(bridge.shutdown)
        await bridge.startup()

        class FakeRegistry:
            def roster(self, cid):
                return roster if cid == "team" else None

            async def get_or_create_bridge(self, cid):
                return bridge

        # Seed: beta replied once, then 1 user message follows (interval 1 -> beta reads and stays silent).
        await bridge._post_agent_message("beta", "我刚检查了日志")
        await post_channel_message(FakeRegistry(), self.store, "team", author="you", text="@gamma 看看配置")
        while bridge._pending_tasks:
            await asyncio.wait_for(asyncio.gather(*list(bridge._pending_tasks)), 2)
        beta_turns = bridge._turns.get("beta", [])
        self.assertEqual(len(beta_turns), 1)
        self.assertEqual(beta_turns[0].delivery, "context")
        self.assertEqual(beta_turns[0].status, "skipped")
        self.assertEqual(beta_turns[0].reply, "")

        # Interval 3: after beta's reply we now have [user(@gamma), gamma reply], so next user msg is at interval 3 -> beta reads and chooses to reply!
        mode["beta"] = "reply"
        await post_channel_message(FakeRegistry(), self.store, "team", author="you", text="@alpha 总结一下")
        while bridge._pending_tasks:
            await asyncio.wait_for(asyncio.gather(*list(bridge._pending_tasks)), 2)
        self.assertEqual(len(bridge._turns["beta"]), 2)
        self.assertEqual(bridge._turns["beta"][1].status, "done")
        self.assertEqual(bridge._turns["beta"][1].reply, "beta 补充说明")

        # Now seed 3 messages after gamma's reply so gamma is > 3 intervals away.
        await bridge._post_agent_message("alpha", "消息A")
        await bridge._post_agent_message("alpha", "消息B")
        await bridge._post_agent_message("alpha", "消息C")
        gamma_count_before = len(bridge._turns.get("gamma", []))
        await post_channel_message(FakeRegistry(), self.store, "team", author="you", text="@alpha 再确认一下")
        while bridge._pending_tasks:
            await asyncio.wait_for(asyncio.gather(*list(bridge._pending_tasks)), 2)
        self.assertEqual(len(bridge._turns.get("gamma", [])), gamma_count_before)

    async def test_unmentioned_followup_skips_coordinator_when_recent_member_replies(self):
        from server.chat_service import post_channel_message
        from server.config import HumanSpec
        from server.team_bridge import StubDriver

        class FollowupReplyDriver(StubDriver):
            async def dispatch(self, name, text, requester, bridge):
                if name == "beta":
                    yield {"type": "text", "text": "beta 接着回答：写入会有轻微开销"}
                    return
                yield {"type": "text", "text": f"{name} 回复"}

        roster = ChannelRoster("team", "测试群", self.root, [
            HumanSpec("you", "You").to_member_spec(),
            AgentSpec("alpha", "adapter", "Alpha").to_member_spec(),
            AgentSpec("beta", "adapter", "Beta").to_member_spec(),
        ], coordinator_name="alpha")
        bridge = TeamBridge(roster, self.store, self.hub, channel_id="team", project_dir=self.root)
        bridge.driver = FollowupReplyDriver()
        self.addAsyncCleanup(bridge.shutdown)
        await bridge.startup()

        class FakeRegistry:
            def roster(self, cid):
                return roster if cid == "team" else None

            async def get_or_create_bridge(self, cid):
                return bridge

        await bridge._post_agent_message("beta", "我刚分析了索引方案")
        _, recipients = await post_channel_message(
            FakeRegistry(), self.store, "team", author="you", text="这个索引会影响写入吗？",
        )
        self.assertEqual(recipients, [])
        while bridge._pending_tasks:
            await asyncio.wait_for(asyncio.gather(*list(bridge._pending_tasks)), 2)
        beta_turns = bridge._turns.get("beta", [])
        self.assertEqual(len(beta_turns), 1)
        self.assertEqual(beta_turns[0].delivery, "context_fallback")
        self.assertEqual(beta_turns[0].status, "done")
        self.assertTrue(beta_turns[0].reply_id)
        # Coordinator should NOT be invoked since a recent member replied.
        self.assertEqual(len(bridge._turns.get("alpha", [])), 0)

    async def test_unmentioned_followup_falls_back_to_coordinator_when_recent_members_stay_silent(self):
        from server.chat_service import post_channel_message
        from server.config import HumanSpec
        from server.team_bridge import StubDriver

        class SilentReaderDriver(StubDriver):
            async def dispatch(self, name, text, requester, bridge):
                if name == "beta":
                    yield {"type": "text", "text": "[NO_ACTION]"}
                    return
                yield {"type": "text", "text": "alpha 统筹接手回复：我来帮你安排"}

        roster = ChannelRoster("team", "测试群", self.root, [
            HumanSpec("you", "You").to_member_spec(),
            AgentSpec("alpha", "adapter", "Alpha").to_member_spec(),
            AgentSpec("beta", "adapter", "Beta").to_member_spec(),
        ], coordinator_name="alpha")
        bridge = TeamBridge(roster, self.store, self.hub, channel_id="team", project_dir=self.root)
        bridge.driver = SilentReaderDriver()
        self.addAsyncCleanup(bridge.shutdown)
        await bridge.startup()

        class FakeRegistry:
            def roster(self, cid):
                return roster if cid == "team" else None

            async def get_or_create_bridge(self, cid):
                return bridge

        await bridge._post_agent_message("beta", "我刚检查完前端样式")
        await post_channel_message(
            FakeRegistry(), self.store, "team", author="you", text="帮我规划下后端发版流程",
        )
        while bridge._pending_tasks:
            await asyncio.wait_for(asyncio.gather(*list(bridge._pending_tasks)), 2)
        beta_turns = bridge._turns.get("beta", [])
        self.assertEqual(len(beta_turns), 1)
        self.assertEqual(beta_turns[0].delivery, "context_fallback")
        self.assertEqual(beta_turns[0].status, "skipped")
        self.assertEqual(beta_turns[0].reply_id, "")
        alpha_turns = bridge._turns.get("alpha", [])
        self.assertEqual(len(alpha_turns), 1)
        self.assertEqual(alpha_turns[0].delivery, "primary")
        self.assertEqual(alpha_turns[0].status, "done")
        self.assertIn("alpha 统筹接手回复", alpha_turns[0].reply)
        self.assertTrue(alpha_turns[0].reply_id)

    async def test_explicit_mention_does_not_wake_coordinator_from_recent_context(self):
        from server.chat_service import post_channel_message
        from server.config import HumanSpec
        from server.team_bridge import StubDriver

        class DirectOnlyDriver(StubDriver):
            async def dispatch(self, name, text, requester, bridge):
                yield {"type": "text", "text": f"{name} 直接回复"}

        roster = ChannelRoster("team", "测试群", self.root, [
            HumanSpec("you", "You").to_member_spec(),
            AgentSpec("alpha", "adapter", "Alpha").to_member_spec(),
            AgentSpec("beta", "adapter", "Beta").to_member_spec(),
        ], coordinator_name="alpha")
        bridge = TeamBridge(roster, self.store, self.hub, channel_id="team", project_dir=self.root)
        bridge.driver = DirectOnlyDriver()
        self.addAsyncCleanup(bridge.shutdown)
        await bridge.startup()

        class FakeRegistry:
            def roster(self, cid):
                return roster if cid == "team" else None

            async def get_or_create_bridge(self, cid):
                return bridge

        # Coordinator replied immediately before, then user explicitly @mentions beta.
        await bridge._post_agent_message("alpha", "统筹者刚刚回复过")
        _, recipients = await post_channel_message(
            FakeRegistry(), self.store, "team", author="you", text="@beta 介绍一下每个 issue",
        )
        self.assertEqual(recipients, ["beta"])
        while bridge._pending_tasks:
            await asyncio.wait_for(asyncio.gather(*list(bridge._pending_tasks)), 2)
        self.assertEqual(len(bridge._turns.get("beta", [])), 1)
        self.assertEqual(bridge._turns["beta"][0].delivery, "direct")
        # Coordinator must NOT be woken as a recent context reader when user explicitly @mentions another member.
        self.assertEqual(len(bridge._turns.get("alpha", [])), 0)

    async def test_unmentioned_followup_after_coordinator_reply_routes_directly_to_coordinator(self):
        from server.chat_service import post_channel_message
        from server.config import HumanSpec
        from server.team_bridge import StubDriver

        class DirectCoordDriver(StubDriver):
            async def dispatch(self, name, text, requester, bridge):
                yield {"type": "text", "text": f"{name} 立即回复"}

        roster = ChannelRoster("team", "测试群", self.root, [
            HumanSpec("you", "You").to_member_spec(),
            AgentSpec("alpha", "adapter", "Alpha").to_member_spec(),
            AgentSpec("beta", "adapter", "Beta").to_member_spec(),
        ], coordinator_name="alpha")
        bridge = TeamBridge(roster, self.store, self.hub, channel_id="team", project_dir=self.root)
        bridge.driver = DirectCoordDriver()
        self.addAsyncCleanup(bridge.shutdown)
        await bridge.startup()

        class FakeRegistry:
            def roster(self, cid):
                return roster if cid == "team" else None

            async def get_or_create_bridge(self, cid):
                return bridge

        # Seed: beta spoke earlier, then alpha (coordinator) replied most recently.
        await bridge._post_agent_message("beta", "beta 之前发过一条")
        await bridge._post_agent_message("alpha", "统筹者刚才的回复")
        _, recipients = await post_channel_message(
            FakeRegistry(), self.store, "team", author="you", text="再展开说说第二点",
        )
        self.assertEqual(recipients, ["alpha"])
        while bridge._pending_tasks:
            await asyncio.wait_for(asyncio.gather(*list(bridge._pending_tasks)), 2)
        self.assertEqual(len(bridge._turns.get("alpha", [])), 1)
        self.assertEqual(bridge._turns["alpha"][0].delivery, "primary")
        self.assertEqual(len(bridge._turns.get("beta", [])), 0)

    async def test_unmentioned_followup_only_dispatches_last_agent_speaker(self):
        from server.chat_service import post_channel_message
        from server.config import HumanSpec
        from server.team_bridge import StubDriver

        class SingleReplyDriver(StubDriver):
            async def dispatch(self, name, text, requester, bridge):
                yield {"type": "text", "text": f"{name} 回复"}

        roster = ChannelRoster("team", "测试群", self.root, [
            HumanSpec("you", "You").to_member_spec(),
            AgentSpec("alpha", "adapter", "Alpha").to_member_spec(),
            AgentSpec("beta", "adapter", "Beta").to_member_spec(),
            AgentSpec("gamma", "adapter", "Gamma").to_member_spec(),
        ], coordinator_name="alpha")
        bridge = TeamBridge(roster, self.store, self.hub, channel_id="team", project_dir=self.root)
        bridge.driver = SingleReplyDriver()
        self.addAsyncCleanup(bridge.shutdown)
        await bridge.startup()

        class FakeRegistry:
            def roster(self, cid):
                return roster if cid == "team" else None

            async def get_or_create_bridge(self, cid):
                return bridge

        # Seed: beta replied earlier, then gamma replied most recently (both within 3 intervals).
        await bridge._post_agent_message("beta", "beta 的看法")
        await bridge._post_agent_message("gamma", "gamma 的最新回复")
        await post_channel_message(
            FakeRegistry(), self.store, "team", author="you", text="那你觉得还有必要保留吗？",
        )
        while bridge._pending_tasks:
            await asyncio.wait_for(asyncio.gather(*list(bridge._pending_tasks)), 2)
        # Only the last speaker (gamma) should be dispatched; neither beta nor coordinator alpha runs.
        self.assertEqual(len(bridge._turns.get("gamma", [])), 1)
        self.assertEqual(bridge._turns["gamma"][0].delivery, "context_fallback")
        self.assertEqual(len(bridge._turns.get("beta", [])), 0)
        self.assertEqual(len(bridge._turns.get("alpha", [])), 0)

    async def test_coordinator_multi_round_rework_and_final_report(self):
        from server.team_bridge import StubDriver

        worker_calls: list[str] = []
        coord_calls: list[str] = []

        class MultiRoundCoordDriver(StubDriver):
            async def dispatch(self, name, text, requester, bridge):
                if name == "worker":
                    worker_calls.append(text)
                    if len(worker_calls) == 1:
                        yield {"type": "text", "text": "初版结果：改了代码，但还没跑压测"}
                    else:
                        yield {"type": "text", "text": "返工结果：压测通过，P99 下降 40%"}
                    return
                coord_calls.append(text)
                if len(coord_calls) == 1:
                    yield {"type": "text", "text": "@worker 优化查询并验证性能"}
                elif len(coord_calls) == 2:
                    # Round 1 review: incomplete -> coordinator decides to ask for rework!
                    yield {"type": "text", "text": "@worker 缺少压测数据，请补充压测验证后再交"}
                else:
                    # Round 2 review: satisfied -> coordinator gives final answer to user!
                    yield {"type": "text", "text": "最终答复：查询已优化且压测通过，P99 下降 40%。"}

        roster = ChannelRoster("team", "协作群", self.root, [
            AgentSpec("coord", "adapter", "Coord", role="架构师").to_member_spec(),
            AgentSpec("worker", "adapter", "Worker", role="工程师").to_member_spec(),
        ], coordinator_name="coord")
        bridge = TeamBridge(roster, self.store, self.hub, channel_id="team", project_dir=self.root)
        bridge.driver = MultiRoundCoordDriver()
        self.addAsyncCleanup(bridge.shutdown)
        await bridge.startup()

        turn = await asyncio.wait_for(
            bridge.dispatch_turn("coord", "请优化查询性能并给出压测数据", requester="you", message_id="m-mr", delivery="primary"),
            2,
        )
        self.assertEqual(turn.status, "done")
        self.assertEqual(len(worker_calls), 2)
        self.assertIn("缺少压测数据", worker_calls[1])
        self.assertEqual(len(coord_calls), 3)
        self.assertIn("第 1 轮", coord_calls[1])
        self.assertIn("最终答复", turn.reply)
        self.assertNotIn("@worker", turn.reply)
        self.assertEqual(len(turn.wakeups), 2)

    async def test_coordinator_multi_round_respects_budget_and_forces_final_summary(self):
        from server.team_bridge import StubDriver

        worker_calls = 0

        class AlwaysDelegateCoordDriver(StubDriver):
            async def dispatch(self, name, text, requester, bridge):
                nonlocal worker_calls
                if name == "worker":
                    worker_calls += 1
                    yield {"type": "text", "text": f"worker 第 {worker_calls} 次产出"}
                    return
                if "无需再次派活" in text:
                    yield {"type": "text", "text": "已达协作上限，汇总现有结果如下。"}
                else:
                    yield {"type": "text", "text": "@worker 请继续补充细节"}

        roster = ChannelRoster("team", "协作群", self.root, [
            AgentSpec("coord", "adapter", "Coord", role="架构师").to_member_spec(),
            AgentSpec("worker", "adapter", "Worker", role="工程师").to_member_spec(),
        ], coordinator_name="coord")
        bridge = TeamBridge(roster, self.store, self.hub, channel_id="team", project_dir=self.root)
        bridge.driver = AlwaysDelegateCoordDriver()
        self.addAsyncCleanup(bridge.shutdown)
        await bridge.startup()

        turn = await asyncio.wait_for(
            bridge.dispatch_turn("coord", "持续核查", requester="you", message_id="m-cap", delivery="primary"),
            2,
        )
        self.assertEqual(turn.status, "done")
        self.assertEqual(worker_calls, 2)  # Bounded by MAX_WAKEUPS_PER_MEMBER = 2
        self.assertIn("汇总现有结果如下", turn.reply)

    async def test_coordinator_waits_for_queued_member_and_posts_final_summary(self):
        from server.team_bridge import StubDriver

        started = asyncio.Event()
        release = asyncio.Event()

        class CoordQueuedDriver(StubDriver):
            async def dispatch(self, name, text, requester, bridge):
                if name == "worker" and requester == "you":
                    started.set()
                    await release.wait()
                    yield {"type": "text", "text": "前序任务完成"}
                    return
                if name == "worker" and requester == "coord":
                    yield {"type": "text", "text": "worker 子任务结论：已修复根因"}
                    return
                if name == "coord" and "以下是本次派活结果" in text:
                    yield {"type": "text", "text": "最终汇总：worker 已修复根因，验证通过。"}
                    return
                yield {"type": "text", "text": "@worker 排查并修复根因"}

        roster = ChannelRoster("team", "协作群", self.root, [
            AgentSpec("coord", "adapter", "Coord", role="架构师").to_member_spec(),
            AgentSpec("worker", "adapter", "Worker", role="工程师").to_member_spec(),
            AgentSpec("reviewer", "adapter", "Reviewer", role="审查员").to_member_spec(),
        ], coordinator_name="coord")
        bridge = TeamBridge(roster, self.store, self.hub, channel_id="team", project_dir=self.root)
        bridge.driver = CoordQueuedDriver()
        self.addAsyncCleanup(bridge.shutdown)
        await bridge.startup()

        # Make worker busy first
        bridge.schedule_turn("worker", "先做手头工作", requester="you", message_id="m0")
        await asyncio.wait_for(started.wait(), 2)
        lead_turn = await asyncio.wait_for(
            bridge.dispatch_turn("coord", "请分工排查并汇报", requester="you", message_id="m1", delivery="primary"),
            2,
        )
        self.assertEqual(lead_turn.status, "delegated")
        release.set()
        while bridge._pending_tasks:
            await asyncio.wait_for(asyncio.gather(*list(bridge._pending_tasks)), 2)
        self.assertEqual(lead_turn.status, "done")
        self.assertIn("最终汇总", lead_turn.reply)
        summary_turns = [t for t in bridge._turns["coord"] if t.delivery == "summary"]
        self.assertEqual(len(summary_turns), 1)
        self.assertEqual(summary_turns[0].status, "done")

    async def test_coordinator_prompt_and_nested_file_change_event(self):
        from server.cli_driver import CliDriver
        from server.team_bridge import StubDriver

        roster = ChannelRoster("team", "协作群", self.root, [
            AgentSpec("coord", "adapter", "Coord", role="架构师", responsibility="方案设计").to_member_spec(),
            AgentSpec("dev", "adapter", "Dev", role="后端", responsibility="代码实现").to_member_spec(),
            AgentSpec("qa", "adapter", "QA", role="测试", responsibility="回归验证").to_member_spec(),
        ], coordinator_name="coord")
        driver = CliDriver(channel_id="team", project_dir=str(self.root))
        prompt = driver._prepend_group_context(roster.member("coord"), roster, "请协作分析")
        self.assertIn("分析问题 → 按成员身份分工 → 收集与核验结果 → 统一向用户汇报", prompt)
        self.assertIn("plans/", prompt)
        self.assertIn("reports/", prompt)
        self.assertIn("plans/implementation-plan.md", driver._turn_pointer("coord"))

        # Verify nested file creation inside a category folder emits files_changed
        class FileWriterDriver(StubDriver):
            async def dispatch(self, name, text, requester, bridge):
                target = bridge._group_dir / "files" / "reports" / "result.md"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("# Result", encoding="utf-8")
                yield {"type": "text", "text": "已输出 reports/result.md"}

        bridge = TeamBridge(roster, self.store, self.hub, channel_id="team", project_dir=self.root)
        bridge.driver = FileWriterDriver()
        self.addAsyncCleanup(bridge.shutdown)
        await bridge.startup()
        turn = await bridge.dispatch_turn("coord", "写报告", requester="you", message_id="m-file")
        file_events = [e for e in turn.events if e.get("type") == "files_changed"]
        self.assertEqual(len(file_events), 1)
        self.assertIn("reports/result.md", file_events[0]["new_files"])


class HttpTests(TemporaryWorkspace):
    async def test_http_and_websocket_message_file_and_channel_lifecycle(self):
        from fastapi.testclient import TestClient
        from server.app import create_app
        from server.config import ChannelSpec, HumanSpec

        cfg = Config([], [HumanSpec("you", "You")], [ChannelSpec("review", "review", self.root, [])], self.root / "data")
        with patch("server.app.load_config", return_value=cfg), patch.dict(os.environ, {"GROUPCHAT_PROACTIVE_INTERVAL": "0"}):
            with TestClient(create_app()) as client:
                self.assertEqual(client.get("/api/channels").status_code, 200)
                with client.websocket_connect("/ws/review") as ws:
                    self.assertEqual(ws.receive_json()["type"], "history")
                    sent = client.post("/api/channels/review/messages", json={"author": "you", "text": "smoke-needle"})
                    self.assertEqual(sent.status_code, 200)
                    self.assertEqual(ws.receive_json()["message"]["id"], sent.json()["id"])
                self.assertEqual(len(client.get("/api/channels/review/messages/search?q=smoke-needle").json()["messages"]), 1)
                for _ in range(2):
                    result = client.post("/api/channels", json={"name": "same", "project_dir": str(self.root), "members": []})
                    self.assertEqual(result.status_code, 200)
                result = client.post("/api/channels/review/files", files={"file": ("test.txt", b"data", "text/plain")})
                self.assertEqual(result.status_code, 200)
                self.assertEqual(client.get("/api/channels/review/files/" + result.json()["id"]).content, b"data")
                with patch.dict(os.environ, {"GROUPCHAT_BIND_HOST": "0.0.0.0", "GROUPCHAT_BIND_PORT": "8770"}):
                    mobile = client.get("/api/mobile-access")
                    self.assertEqual(mobile.status_code, 200)
                    payload = mobile.json()
                    self.assertTrue(payload["lan_enabled"])
                    self.assertEqual(payload["port"], 8770)
                    self.assertIn("cli_command", payload)
                    self.assertIsInstance(payload["endpoints"], list)

    async def test_context_operations_return_conflict_while_agent_is_running(self):
        from fastapi.testclient import TestClient
        from server.app import create_app
        from server.config import ChannelSpec, HumanSpec

        cfg = Config([AgentSpec("agent", "adapter", "Agent")], [HumanSpec("you", "You")],
                     [ChannelSpec("review", "review", self.root, ["agent"])], self.root / "data")
        with patch("server.app.load_config", return_value=cfg), patch.dict(os.environ, {"GROUPCHAT_PROACTIVE_INTERVAL": "0"}):
            app = create_app()
            with TestClient(app) as client:
                client.get("/api/channels/review/members")
                bridge = app.state.registry._bridges["review"]
                bridge._active_turns["agent"] = TurnRecord("running", "agent", "you", "task")
                for operation in ("compact", "clear"):
                    result = client.post(f"/api/channels/review/members/agent/context/{operation}")
                    self.assertEqual(result.status_code, 409)
                    self.assertIn("running", result.json()["detail"])
                bridge._active_turns.clear()


if __name__ == "__main__":
    unittest.main()
