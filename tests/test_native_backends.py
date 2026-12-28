"""Antigravity (ACP) and Pi (JSON stream) launch and event normalization."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from server.cli_driver import CliDriver
from server.config import AgentSpec


# One real ``pi -p --mode json`` turn, trimmed to the fields the driver reads.
PI_EVENTS = [
    {"type": "session", "version": 3, "id": "01a27819-9d75-717d-8a37-51f85303e874", "cwd": "/tmp"},
    {"type": "agent_start"},
    {"type": "turn_start"},
    {"type": "message_start", "message": {"role": "system", "content": "", "sections": {"preamble": "You are a coding assistant"}}},
    {"type": "message_end", "message": {"role": "system", "content": "", "sections": {"preamble": "You are a coding assistant"}}},
    {"type": "message_start", "message": {"role": "user", "content": [{"type": "text", "text": "read a.txt"}]}},
    {"type": "message_end", "message": {"role": "user", "content": [{"type": "text", "text": "read a.txt"}]}},
    {"type": "message_start", "message": {"role": "assistant", "content": [], "stopReason": "pending"}},
    {"type": "message_update", "usage": {}, "assistantMessageEvent": {"type": "text_start", "contentIndex": 0}},
    {"type": "message_update", "usage": {}, "assistantMessageEvent": {"type": "text_delta", "contentIndex": 0, "delta": "Reading"}},
    {"type": "message_update", "usage": {}, "assistantMessageEvent": {"type": "text_end", "contentIndex": 0, "content": "Reading"}},
    {"type": "message_update", "usage": {}, "assistantMessageEvent": {"type": "thinking_end", "contentIndex": 1, "content": "open the file first"}},
    {"type": "message_update", "usage": {}, "assistantMessageEvent": {"type": "toolcall_end", "contentIndex": 2, "toolCall": {"id": "call-1", "name": "read", "arguments": {"path": "a.txt"}}}},
    {"type": "message_end", "message": {"role": "assistant", "content": [], "stopReason": "toolUse"}},
    {"type": "tool_execution_start", "toolCallId": "call-1", "toolName": "read", "args": {"path": "a.txt"}},
    {"type": "tool_execution_end", "toolCallId": "call-1", "toolName": "read", "result": {"content": [{"type": "text", "text": "hello"}]}, "isError": False, "durationMs": 3},
    {"type": "turn_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "Reading"}]}, "toolResults": []},
    {"type": "agent_end", "messages": [{"role": "assistant", "content": [{"type": "text", "text": "Reading"}]}]},
    {"type": "agent_settled", "aborted": False},
]


class PiEventTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="groupchat-pi-")
        self.addCleanup(self.temp.cleanup)
        self.driver = CliDriver(channel_id="pi", project_dir=self.temp.name)

    async def parse(self, *events):
        out = []
        for event in events:
            out.extend(await self.driver._parse_pi_line(json.dumps(event)))
        return out

    async def test_stream_is_normalized_without_duplicating_snapshots(self):
        events = await self.parse(*PI_EVENTS)
        self.assertEqual(
            [(e["type"], e.get("text") or e.get("result") or e.get("tool") or e.get("session_id")) for e in events],
            [
                ("session", "01a27819-9d75-717d-8a37-51f85303e874"),
                ("text", "Reading"),
                ("thinking", "open the file first"),
                ("tool_call", "read"),
                ("tool_result", "hello"),
                ("status", "turn completed"),
            ],
        )
        self.assertTrue(events[-1]["_terminal"])
        self.assertEqual(events[3]["args"], '{"path": "a.txt"}')
        self.assertEqual(events[3]["call_id"], "call-1")
        self.assertEqual(events[4]["call_id"], "call-1")

    async def test_failed_and_aborted_turns_are_reported(self):
        failed = await self.parse({"type": "message_end", "message": {"role": "assistant", "stopReason": "error", "errorMessage": "model refused"}})
        self.assertEqual(failed, [{"type": "error", "error": "model refused"}])
        aborted = await self.parse({"type": "message_end", "message": {"role": "assistant", "stopReason": "aborted"}})
        self.assertEqual(aborted[0]["type"], "cancelled")
        # A user or system snapshot is never an assistant failure.
        self.assertEqual(await self.parse({"type": "message_end", "message": {"role": "user", "stopReason": "error"}}), [])

    async def test_tool_errors_and_malformed_lines(self):
        events = await self.parse({"type": "tool_execution_end", "toolCallId": "c", "toolName": "bash", "result": {"content": [{"type": "text", "text": "denied"}]}, "isError": True})
        self.assertEqual(events[0]["result"], "error\ndenied")
        self.assertEqual(await self.driver._parse_pi_line("not json"), [])
        self.assertEqual(await self.parse({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "x"}}), [])


class PiLaunchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="groupchat-pi-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.driver = CliDriver(channel_id="pi", project_dir=str(self.root))
        self.calls = []
        self.envs = []

        async def fake_stream(_driver, argv, stdin_text, member, env, parse_line, **kwargs):
            self.calls.append((list(argv), stdin_text, kwargs))
            self.envs.append(dict(env))
            for event in PI_EVENTS:
                for normalized in await parse_line(json.dumps(event)):
                    yield normalized

        self.stream = patch.object(CliDriver, "_stream_process", fake_stream)
        self.stream.start()
        self.addCleanup(self.stream.stop)

    async def run_turn(self, previous, **spec):
        member = AgentSpec("coder", "pi", "Coder", **spec).to_member_spec()
        return [event async for event in self.driver._run_member(member, "task text", previous)]

    async def test_new_turn_pipes_the_prompt_and_records_the_session(self):
        events = await self.run_turn(None, model="openai/gpt-4o")
        argv, stdin_text, kwargs = self.calls[0]
        self.assertEqual(argv, ["pi", "-p", "--mode", "json", "--model", "openai/gpt-4o"])
        self.assertEqual(stdin_text, "task text")
        self.assertEqual(kwargs, {})
        self.assertEqual(events[0]["type"], "status")
        self.assertEqual([e for e in events if e["type"] == "session"][0]["session_id"], PI_EVENTS[0]["id"])

    async def test_resume_passes_the_saved_session_id(self):
        await self.run_turn("01a27819-9d75-717d-8a37-51f85303e874")
        self.assertEqual(self.calls[0][0], ["pi", "-p", "--mode", "json", "--session", "01a27819-9d75-717d-8a37-51f85303e874"])

    async def test_mixed_case_custom_provider_uses_explicit_provider_flag(self):
        await self.run_turn(None, model="OpenAI/DeepSeek-V4.1-Flash-1214")
        self.assertEqual(
            self.calls[0][0],
            ["pi", "-p", "--mode", "json", "--provider", "OpenAI", "--model", "DeepSeek-V4.1-Flash-1214"],
        )

    async def test_project_model_pool_is_written_to_an_isolated_pi_agent_dir(self):
        member = AgentSpec("coder", "pi", "Coder", model="GLM-5.4").to_member_spec()
        model = SimpleNamespace(id="GLM-5.4", label="GLM 5.4", base_url="https://models.example/v1", api_key="secret")
        [event async for event in self.driver._run_member(member, "task text", None, model)]
        argv = self.calls[0][0]
        agent_dir = Path(argv[argv.index("--agent-dir") + 1])
        self.assertEqual(argv[argv.index("--model") + 1], "groupchat/GLM-5.4")
        config = json.loads((agent_dir / "models.json").read_text())
        provider = config["providers"]["groupchat"]
        self.assertEqual(provider["baseUrl"], "https://models.example/v1")
        self.assertEqual(provider["apiKey"], "secret")
        self.assertEqual(provider["models"][0]["id"], "GLM-5.4")

    async def test_native_cli_permission_modes_map_to_backend_flags(self):
        from server.agents.permissions import ToolPermissions

        def make_member(name, backend, command_mode, other_mode):
            member = AgentSpec(name, backend, name).to_member_spec()
            member.tool_permissions = ToolPermissions(command_mode, other_mode)
            return member

        pi_ro = make_member("coder", "pi", "deny", "deny")
        [event async for event in self.driver._run_member(pi_ro, "read only", None)]
        self.assertIn("--tools", self.calls[-1][0])
        self.assertIn("read,grep,find,ls", self.calls[-1][0])

        pi_no_cmd = make_member("coder", "pi", "deny", "allow")
        [event async for event in self.driver._run_member(pi_no_cmd, "no bash", None)]
        self.assertIn("--exclude-tools", self.calls[-1][0])
        self.assertIn("bash,powershell", self.calls[-1][0])

        claude_ro = make_member("reviewer", "claude", "deny", "deny")
        [event async for event in self.driver._run_member(claude_ro, "review", None)]
        self.assertIn("plan", self.calls[-1][0])
        self.assertIn("--disallowedTools", self.calls[-1][0])

        codex_auto = make_member("execer", "codex", "allow", "allow")
        [event async for event in self.driver._run_member(codex_auto, "run docker", "thread-1")]
        self.assertTrue(any("--dangerously-bypass-approvals-and-sandbox" in arg for arg in self.calls[-1][0]))

        codex_ro = make_member("execer", "codex", "deny", "deny")
        [event async for event in self.driver._run_member(codex_ro, "inspect", "thread-1")]
        self.assertTrue(any('sandbox_mode=read-only' in arg or 'sandbox_mode="read-only"' in arg for arg in self.calls[-1][0]))

    async def test_linux_codex_uses_discovered_executable_without_macos_shell(self):
        member = AgentSpec("coder", "codex", "Coder").to_member_spec()
        self.driver.installations = SimpleNamespace(resolve=lambda backend: SimpleNamespace(argv_prefix=["/opt/codex/bin/codex"]))
        prompt = "Inspect 'quoted' text\nwithout shell expansion $HOME"
        with patch("server.cli_driver.sys.platform", "linux"):
            [event async for event in self.driver._run_member(member, prompt, None)]
            argv = self.calls[-1][0]
            self.assertEqual(argv[0], "/opt/codex/bin/codex")
            self.assertEqual(argv[-1], prompt)
            [event async for event in self.driver._run_member(member, prompt, "thread-1")]
            self.assertEqual(self.calls[-1][0][:4], ["/opt/codex/bin/codex", "exec", "resume", "thread-1"])


class AgyLaunchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="groupchat-agy-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.driver = CliDriver(channel_id="agy", project_dir=str(self.root))
        self.clients = []
        test = self

        class FakeAcp:
            def __init__(self, argv, cwd, env=None):
                self.argv, self.cwd = list(argv), cwd
                self.process = None
                self.request_timeout = 30.0
                test.clients.append(self)

            async def start(self):
                self.process = SimpleNamespace(returncode=None)
                return {"protocolVersion": 1}

            async def create_session(self):
                return "agy-session"

            async def load_session(self, session_id):
                return {}

            async def prompt(self, session_id, text):
                yield {"type": "text", "text": "hi"}
                yield {"type": "result", "stop_reason": "end_turn", "_terminal": True}

            async def close(self):
                self.process = None

        self.acp = patch("server.agents.acp.AcpClient", FakeAcp)
        self.acp.start()
        self.addCleanup(self.acp.stop)
        self.addAsyncCleanup(self.driver.shutdown)

    async def run_turn(self, **spec):
        member = AgentSpec("pilot", "agy", "Pilot", **spec).to_member_spec()
        return [event async for event in self.driver._run_member(member, "task", None)]

    async def test_agy_runs_over_acp_with_a_longer_handshake_deadline(self):
        events = await self.run_turn()
        self.assertEqual(self.clients[0].argv, ["agy", "acp"])
        self.assertEqual(self.clients[0].request_timeout, 120.0)
        self.assertEqual(self.clients[0].cwd, str(self.root))
        self.assertEqual([e for e in events if e["type"] == "session"][0]["session_id"], "agy-session")

    async def test_explicit_command_keeps_its_flags_and_does_not_repeat_acp(self):
        await self.run_turn(command="agy acp --dangerously-skip-permissions")
        self.assertEqual(self.clients[0].argv, ["agy", "acp", "--dangerously-skip-permissions"])


class KimiModelPoolTests(unittest.IsolatedAsyncioTestCase):
    async def test_project_model_pool_isolated_home_is_used_by_kimi_acp(self):
        temp = tempfile.TemporaryDirectory(prefix="groupchat-kimi-")
        self.addCleanup(temp.cleanup)
        driver = CliDriver(channel_id="kimi", project_dir=temp.name)
        clients = []

        class FakeAcp:
            def __init__(self, argv, cwd, env=None):
                self.argv, self.cwd, self.env = list(argv), cwd, dict(env or {})
                self.process = None
                self.request_timeout = 30.0
                clients.append(self)

            async def start(self):
                self.process = SimpleNamespace(returncode=None)
                return {"protocolVersion": 1}

            async def create_session(self):
                return "kimi-session"

            async def prompt(self, session_id, text):
                yield {"type": "result", "stop_reason": "end_turn", "_terminal": True}

            async def close(self):
                self.process = None

        model = SimpleNamespace(id="GLM-5.4", label="GLM 5.4", base_url="https://models.example/v1", api_key="secret")
        member = AgentSpec("coder", "kimi", "Coder", model="GLM-5.4").to_member_spec()
        with patch("server.agents.acp.AcpClient", FakeAcp):
            [event async for event in driver._run_member(member, "task", None, model)]
        self.addAsyncCleanup(driver.shutdown)
        self.assertEqual(clients[0].argv, ["kimi", "--model", "groupchat/GLM-5.4", "acp"])
        home = Path(clients[0].env["KIMI_CODE_HOME"])
        config = (home / "config.toml").read_text(encoding="utf-8")
        self.assertIn('base_url = "https://models.example/v1"', config)
        self.assertIn('api_key = "secret"', config)
        self.assertIn('[models."groupchat/GLM-5.4"]', config)

if __name__ == "__main__":
    unittest.main()
