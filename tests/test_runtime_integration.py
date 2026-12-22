import asyncio
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import unittest
from unittest.mock import patch

from server.agents.discovery import Installation
from server.agents.permissions import ToolPermissions
from server.channels import ChannelRegistry
from server.config import AgentSpec, ChannelRoster, Config
from server.store import DataStore
from server.team_bridge import TeamBridge
from server.ws_hub import Hub
from tests.test_agent_protocol import FAKE_ACP


class RuntimeIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="groupchat-runtime-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.script = self.root / "fake_acp.py"
        self.script.write_text(FAKE_ACP)
        self.installation = Installation("kimi", "kimi", "Kimi", executable=sys.executable,
                                         argv_prefix=[sys.executable, str(self.script)], status="available")
        from types import SimpleNamespace
        self.installations = SimpleNamespace(get=lambda key: self.installation,
                                            resolve=lambda backend, command="": self.installation)
        self.store = DataStore(self.root / "data")
        self.hub = Hub(self.store)

    def bridge(self, mode="normal", load="1"):
        member = AgentSpec("coder", "kimi", "Coder", env={"FAKE_MODE": mode, "FAKE_LOAD": load},
                           background="payments specialist", installation_id="kimi").to_member_spec()
        roster = ChannelRoster("runtime", "Runtime", self.root, [member], background="payment project")
        bridge = TeamBridge(roster, self.store, self.hub, channel_id="runtime", project_dir=self.root, installations=self.installations)
        bridge._scan_interval = 0
        self.addAsyncCleanup(bridge.shutdown)
        return bridge

    def wire(self):
        return [json.loads(line) for line in (self.root / "wire.jsonl").read_text().splitlines()]

    async def test_kimi_reuses_live_session_and_native_restores_after_restart(self):
        bridge = self.bridge()
        await bridge.startup()
        await bridge.dispatch_turn("coder", "first task", requester="you")
        await bridge.dispatch_turn("coder", "second task", requester="you")
        self.assertEqual([t.reply for t in bridge._turns["coder"]], ["Hello world", "Hello world"])
        self.assertEqual(sum(x.get("method") == "session/new" for x in self.wire()), 1)
        await bridge.shutdown()
        restarted = self.bridge()
        await restarted.startup()
        await restarted.dispatch_turn("coder", "third task", requester="you")
        self.assertEqual(sum(x.get("method") == "session/load" for x in self.wire()), 1)

    async def test_nonrestorable_backend_reseeds_role_project_and_prior_summary(self):
        bridge = self.bridge(load="0")
        await bridge.startup()
        await bridge.dispatch_turn("coder", "remember order-246", requester="you")
        await bridge.shutdown()
        restarted = self.bridge(load="0")
        await restarted.startup()
        await restarted.dispatch_turn("coder", "continue", requester="you")
        prompt = [x for x in self.wire() if x.get("method") == "session/prompt"][-1]["params"]["prompt"][0]["text"]
        self.assertIn("order-246", prompt)
        self.assertIn("payment project", prompt)
        self.assertIn("payments specialist", prompt)
        self.assertEqual(restarted.driver.restoration_mode("coder"), "summary")

    async def test_acp_input_can_be_answered_without_blocking_stream(self):
        bridge = self.bridge(mode="input")
        await bridge.startup()
        queue = self.hub.subscribe_team_events("runtime")
        task = asyncio.create_task(bridge.dispatch_turn("coder", "task", requester="you"))
        requests = 0
        while not task.done():
            try:
                item = await asyncio.wait_for(queue.get(), 2)
            except asyncio.TimeoutError:
                if task.done():
                    break
                raise
            event = item["event"]
            if event.get("type") == "input_request":
                requests += 1
                self.assertEqual(bridge.member_health("coder")["state"], "waiting")
                await bridge.respond_to_input("coder", event["request_id"], {"accepted": True})
            if event.get("type") == "turn_end":
                break
        await task
        self.assertEqual(requests, 3)
        self.assertEqual(bridge._turns["coder"][-1].status, "done")

    async def test_unanswered_permission_with_empty_reply_is_retryable_after_restart(self):
        self.script.write_text(FAKE_ACP.replace(
            '        update(sid, {"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"Hello "}})',
            '        if mode == "timeout":\n            result(req, {"stopReason":"end_turn"})\n            continue\n'
            '        update(sid, {"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"Hello "}})',
        ))
        from server.agents.acp import AcpClient

        original = AcpClient.__init__

        def short_timeout(client, *args, **kwargs):
            original(client, *args, **kwargs)
            client.input_timeout = .02

        bridge = self.bridge(mode="timeout")
        await bridge.startup()
        with patch.object(AcpClient, "__init__", short_timeout):
            turn = await bridge.dispatch_turn("coder", "check results", requester="you", message_id="message-1")
        self.assertEqual(turn.status, "expired")
        self.assertFalse(turn.reply)
        self.assertTrue(any(event.get("resolution") == "expired" for event in turn.events))
        await bridge.shutdown()
        restarted = self.bridge()
        await restarted.startup()
        run, = await restarted.task_runs()
        self.assertEqual((run["message_id"], run["status"], run["pending_inputs"]), ("message-1", "expired", []))
        restarted.retry_turn(run["turn_id"])
        await asyncio.gather(*restarted._pending_tasks)
        retry = (await restarted.task_runs())[-1]
        self.assertEqual((retry["message_id"], retry["status"]), ("message-1", "done"))

    async def test_member_tool_policy_blocks_commands_and_preserves_one_time_review(self):
        behavior = '''
        if mode == "member_policy":
            options = [
                {"optionId":"always", "kind":"allow_always"},
                {"optionId":"once", "kind":"allow_once"},
                {"optionId":"no", "kind":"reject_once"},
            ]
            for token, tool, offered, expected in [
                ("command", {"kind":"execute"}, options, {"outcome":"selected", "optionId":"no"}),
                ("uncertain", {"rawInput":{"CommandLine":"echo sample"}}, options[:2], {"outcome":"cancelled"}),
                ("read", {"kind":"read"}, options, {"outcome":"selected", "optionId":"once"}),
            ]:
                send({"jsonrpc":"2.0", "id":token, "method":"session/request_permission",
                      "params":{"sessionId":sid, "toolCall":tool, "options":offered}})
                assert read() == {"jsonrpc":"2.0", "id":token, "result":{"outcome":expected}}
            result(req, {"stopReason":"end_turn"})
            continue
'''
        self.script.write_text(FAKE_ACP.replace('        pending = req\n', '        pending = req\n' + behavior))
        bridge = self.bridge(mode="member_policy")
        bridge.roster.agent_members[0].tool_permissions = ToolPermissions(command="deny", other="ask")
        await bridge.startup()
        queue = self.hub.subscribe_team_events("runtime")
        task = bridge.schedule_turn("coder", "test policies", requester="you", message_id="message-2")
        while True:
            event = (await asyncio.wait_for(queue.get(), 3))["event"]
            if event["type"] == "turn_end":
                break
            if event["type"] != "input_request":
                continue
            self.assertEqual(event["request_id"], "read")
            self.assertEqual([option["optionId"] for option in event["payload"]["options"]], ["once", "no"])
            with self.assertRaises(ValueError):
                await bridge.respond_to_input("coder", "read", {"outcome": {"outcome": "selected", "optionId": "always"}})
            self.assertEqual(len(bridge.pending_inputs("coder")), 1)
            await bridge.respond_to_input("coder", "read", {"outcome": {"outcome": "selected", "optionId": "once"}})
        turn = await task
        self.assertEqual((turn.status, turn.policy_denials), ("denied", 2))
        self.assertEqual((await bridge.task_runs())[0]["policy_denials"], 2)

    async def test_member_tool_policy_allow_auto_approves_without_prompting(self):
        behavior = '''
        if mode == "auto_allow":
            options = [
                {"optionId":"always", "kind":"allow_always"},
                {"optionId":"once", "kind":"allow_once"},
                {"optionId":"no", "kind":"reject_once"},
            ]
            send({"jsonrpc":"2.0", "id":"cmd", "method":"session/request_permission",
                  "params":{"sessionId":sid, "toolCall":{"kind":"execute"}, "options":options}})
            assert read() == {"jsonrpc":"2.0", "id":"cmd", "result":{"outcome":{"outcome":"selected", "optionId":"always"}}}
            send({"jsonrpc":"2.0", "id":"edit", "method":"session/request_permission",
                  "params":{"sessionId":sid, "toolCall":{"kind":"edit"}, "options":options[1:]}})
            assert read() == {"jsonrpc":"2.0", "id":"edit", "result":{"outcome":{"outcome":"selected", "optionId":"once"}}}
            update(sid, {"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"auto done"}})
            result(req, {"stopReason":"end_turn"})
            continue
'''
        self.script.write_text(FAKE_ACP.replace('        pending = req\n', '        pending = req\n' + behavior))
        bridge = self.bridge(mode="auto_allow")
        bridge.roster.agent_members[0].tool_permissions = ToolPermissions(command="allow", other="allow")
        await bridge.startup()
        turn = await asyncio.wait_for(bridge.dispatch_turn("coder", "run automatically", requester="you", message_id="message-auto"), 3)
        self.assertEqual(turn.status, "done")
        self.assertEqual(turn.reply, "auto done")
        self.assertFalse(any(event.get("type") == "input_request" for event in turn.events))

    async def test_cancelled_acp_turn_is_persisted_and_process_stops(self):
        bridge = self.bridge(mode="hang")
        await bridge.startup()
        task = asyncio.create_task(bridge.dispatch_turn("coder", "wait", requester="you"))
        for _ in range(200):
            if (self.root / "wire.jsonl").is_file() and 'session/prompt' in (self.root / "wire.jsonl").read_text():
                break
            await asyncio.sleep(0.005)
        self.assertTrue(await bridge.cancel_member_turn("coder"))
        await asyncio.gather(task, return_exceptions=True)
        turn = bridge._turns["coder"][-1]
        self.assertEqual(turn.status, "cancelled")
        self.assertEqual([e for e in turn.events if e["type"] == "status"][-1]["status"], "cancelled")
        self.assertFalse(bridge._active_turns)
        self.assertEqual(json.loads(next(bridge._trace_dir.glob("*/*.json")).read_text())["status"], "cancelled")

    async def test_cancelled_native_process_is_reaped(self):
        script = self.root / "sleeper.py"
        script.write_text('import os,sys,time\nsys.stdin.read()\nopen("native.pid","w").write(str(os.getpid()))\ntime.sleep(60)\n')
        member = AgentSpec("native", "adapter", "Native", command=f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}").to_member_spec()
        bridge = TeamBridge(ChannelRoster("native", "Native", self.root, [member]), self.store, self.hub,
                            channel_id="native", project_dir=self.root)
        bridge._scan_interval = 0
        self.addAsyncCleanup(bridge.shutdown)
        task = asyncio.create_task(bridge.dispatch_turn("native", "task", requester="you"))
        for _ in range(200):
            if (self.root / "native.pid").exists(): break
            await asyncio.sleep(0.005)
        pid = int((self.root / "native.pid").read_text())
        try:
            self.assertTrue(await bridge.cancel_member_turn("native"))
            await asyncio.gather(task, return_exceptions=True)
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)
        finally:
            with __import__('contextlib').suppress(ProcessLookupError): os.kill(pid, 9)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
