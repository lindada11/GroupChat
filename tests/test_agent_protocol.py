"""Discovery/ACP regressions; every child and writable fixture lives in a temp dir."""
import asyncio
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


FAKE_ACP = r'''
import json, os, sys, time
mode = os.environ.get("FAKE_MODE", "normal")
pending = None

def send(value):
    print(json.dumps(value), flush=True)

def result(request, value):
    send({"jsonrpc":"2.0", "id": request["id"], "result":value})

def update(sid, value):
    send({"jsonrpc":"2.0", "method":"session/update", "params":{"sessionId":sid,"update":value}})

def read():
    line = sys.stdin.readline()
    if not line: sys.exit(0)
    value = json.loads(line)
    with open("wire.jsonl", "a") as f: f.write(json.dumps(value) + "\n")
    return value

while True:
    req = read()
    method = req.get("method")
    p = req.get("params", {})
    if method == "initialize":
        assert p["protocolVersion"] == 1
        assert p["clientCapabilities"].get("terminal") is False
        assert not p["clientCapabilities"].get("fs", {}).get("readTextFile")
        result(req, {"protocolVersion":1,"agentCapabilities":{"loadSession": os.environ.get("FAKE_LOAD", "1") == "1"},"authMethods":[]})
    elif method == "session/new":
        assert p["cwd"] == os.getcwd() and p["mcpServers"] == []
        result(req, {"sessionId":"fake-session"})
        if mode == "blocked": time.sleep(10)
    elif method == "session/load":
        if mode == "unsupported":
            send({"jsonrpc":"2.0","id":req["id"],"error":{"code":-32601,"message":"unsupported"}})
        else: result(req, {})
    elif method == "session/set_model":
        if mode == "no_model":
            send({"jsonrpc":"2.0","id":req["id"],"error":{"code":-32601,"message":"unsupported"}})
        else:
            assert p["sessionId"] and p["modelId"]
            result(req, {})
    elif method == "session/prompt":
        sid = p["sessionId"]
        assert p["prompt"][0]["type"] == "text"
        pending = req
        if mode == "exit": sys.exit(7)
        if mode == "hang": continue
        if mode == "malformed":
            print("not-json", flush=True)
            continue
        if mode == "auth":
            send({"jsonrpc":"2.0","id":req["id"],"error":{"code":-32000,"message":"Authentication required; run agent login"}})
            continue
        send({"jsonrpc":"2.0","id":"unknown-rpc","method":"fs/read_text_file","params":{"path":"/secret"}})
        unknown = read()
        assert unknown["error"]["code"] == -32601
        if mode in ("input", "timeout"):
            for request_id, method in [("permission", "session/request_permission"), ("question", "cursor/ask_question"), ("plan", "cursor/create_plan")]:
                send({"jsonrpc":"2.0","id":request_id,"method":method,"params":{"sessionId":sid,"options":[{"optionId":"allow","kind":"allow_once"}],"toolCall":{"toolCallId":"t1"}}})
                answer = read()
                assert answer["id"] == request_id
                if mode == "timeout":
                    assert answer["result"]["outcome"]["outcome"] == "cancelled"
                else: assert answer["result"]["accepted"] is True
        update(sid, {"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"Hello "}})
        update(sid, {"sessionUpdate":"agent_thought_chunk","content":{"type":"text","text":"Thinking"}})
        update(sid, {"sessionUpdate":"tool_call","toolCallId":"t1","title":"Read","kind":"read","status":"pending","rawInput":{"path":"demo"}})
        update(sid, {"sessionUpdate":"tool_call_update","toolCallId":"t1","status":"completed","content":[{"type":"content","content":{"type":"text","text":"contents"}}]})
        update(sid, {"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"world"}})
        result(req, {"stopReason":"end_turn"})
    elif method == "session/cancel":
        if pending is not None: result(pending, {"stopReason":"cancelled"})
'''


class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="groupchat-agent-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.script = self.root / "fake_acp.py"
        self.script.write_text(FAKE_ACP)

    def module(self, name):
        try:
            return importlib.import_module("server.agents." + name)
        except ImportError as exc:
            self.fail(f"agent protocol module is missing: {exc}")

    async def client(self, mode="normal", load="1"):
        client = self.module("acp").AcpClient([sys.executable, str(self.script)], self.root,
            env={"FAKE_MODE":mode, "FAKE_LOAD":load, "HOME":str(self.root)})
        self.addAsyncCleanup(client.close)
        await client.start()
        return client

    async def test_ndjson_stream_normalizes_text_thoughts_tools_and_terminal_result(self):
        client = await self.client()
        self.assertTrue(client.agent_capabilities["loadSession"])
        sid = await client.create_session()
        await client.load_session(sid)
        events = [e async for e in client.prompt(sid, "hello")]
        self.assertEqual("".join(e["text"] for e in events if e["type"] == "text"), "Hello world")
        self.assertEqual(next(e["text"] for e in events if e["type"] == "thinking"), "Thinking")
        self.assertEqual(next(e["call_id"] for e in events if e["type"] == "tool_call"), "t1")
        self.assertIn("contents", next(e["result"] for e in events if e["type"] == "tool_result"))
        self.assertEqual(events[-1]["stop_reason"], "end_turn")

    async def test_model_can_be_switched_on_a_live_session(self):
        module = self.module("acp")
        client = await self.client()
        sid = await client.create_session()
        await client.set_model(sid, "model-x")
        wire = [json.loads(line) for line in (self.root / "wire.jsonl").read_text().splitlines()]
        self.assertEqual(wire[-1]["method"], "session/set_model")
        self.assertEqual(wire[-1]["params"], {"sessionId": sid, "modelId": "model-x"})
        other = await self.client("no_model")
        with self.assertRaises(module.AcpError):
            await other.set_model("fake-session", "model-x")

    async def test_reverse_requests_are_delivered_and_responded_without_reader_deadlock(self):
        client = await self.client("input")
        sid = await client.create_session()
        kinds = []
        async def consume():
            async for event in client.prompt(sid, "needs input"):
                if event["type"] == "input_request":
                    kinds.append(event["kind"])
                    self.assertIn("options", event["payload"])
                    await client.respond(event["request_id"], {"accepted":True})
        await asyncio.wait_for(consume(), 3)
        self.assertEqual(kinds, ["permission", "question", "plan"])
        with self.assertRaises(ValueError):
            await client.respond("permission", {})

    async def test_unanswered_inputs_have_bounded_cancelled_replies(self):
        client = await self.client("timeout")
        client.input_timeout = 0.02
        sid = await client.create_session()
        events = await asyncio.wait_for(self.collect(client, sid), 3)
        self.assertEqual(len([e for e in events if e["type"] == "input_request"]), 3)
        self.assertEqual(events[-1]["stop_reason"], "end_turn")

    async def collect(self, client, sid):
        return [event async for event in client.prompt(sid, "hello")]

    async def test_restore_capability_false_and_method_not_found_are_explicit(self):
        module = self.module("acp")
        client = await self.client(load="0")
        with self.assertRaises(module.SessionRestoreUnsupported):
            await client.load_session("old")
        await client.close()
        other = await self.client("unsupported")
        with self.assertRaises(module.SessionRestoreUnsupported):
            await other.load_session("old")

    async def test_prompt_errors_and_abrupt_process_exit_are_terminal(self):
        for mode, message in [("auth", "Authentication required"), ("exit", "exited")]:
            client = await self.client(mode)
            sid = await client.create_session()
            events = await asyncio.wait_for(self.collect(client, sid), 3)
            self.assertEqual(events[-1]["type"], "error")
            self.assertIn(message, events[-1]["error"])
            await client.close()

    async def test_cancel_wakes_prompt_and_close_reaps_process(self):
        client = await self.client("hang")
        sid = await client.create_session()
        task = asyncio.create_task(self.collect(client, sid))
        await asyncio.sleep(0.04)
        await client.cancel(sid)
        events = await asyncio.wait_for(task, 2)
        self.assertEqual(events[-1]["stop_reason"], "cancelled")
        await client.close()
        self.assertIsNotNone(client.process.returncode)
        self.assertFalse(client._pending)

    async def test_cancelling_consumer_reaps_process_and_input_tasks(self):
        client = await self.client("hang")
        task = asyncio.create_task(self.collect(client, await client.create_session()))
        await asyncio.sleep(0.04)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertIsNotNone(client.process.returncode)
        self.assertFalse(client._inputs)
        self.assertFalse(client._pending)

    async def test_prompt_timeout_and_malformed_output_stop_the_process(self):
        for mode, expected in [("hang", "timed out"), ("malformed", "malformed NDJSON")]:
            client = await self.client(mode)
            client.prompt_timeout = 0.03
            events = await asyncio.wait_for(self.collect(client, await client.create_session()), 2)
            self.assertEqual(events[-1]["type"], "error")
            self.assertIn(expected, events[-1]["error"])
            self.assertIsNotNone(client.process.returncode)

    async def test_prompt_timeout_bounds_blocked_stdin_writes(self):
        client = await self.client("blocked")
        client.prompt_timeout = 0.04
        sid = await client.create_session()
        async def collect_large():
            return [e async for e in client.prompt(sid, "x" * 2_000_000)]
        events = await asyncio.wait_for(collect_large(), 2)
        self.assertIn("timed out", events[-1]["error"])
        self.assertIsNotNone(client.process.returncode)

    async def test_close_wakes_blocked_prompt_and_is_idempotent(self):
        client = await self.client("hang")
        task = asyncio.create_task(self.collect(client, await client.create_session()))
        await asyncio.sleep(0.04)
        await client.close()
        events = await asyncio.wait_for(task, 2)
        self.assertEqual(events[-1]["type"], "error")
        await client.close()


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="groupchat-discovery-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.environment = patch.dict(os.environ, {"PATH":str(self.bin), "HOME":str(self.root)})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def registry(self, **kwargs):
        try:
            module = importlib.import_module("server.agents.discovery")
        except ImportError as exc:
            self.fail(f"agent discovery module is missing: {exc}")
        system_dirs = patch.object(module, "_SYSTEM_DIRS", [self.root / "system/bin"], create=True)
        system_dirs.start()
        self.addCleanup(system_dirs.stop)
        return module.InstallationRegistry(self.root, **kwargs)

    def _write_cli(self, path: Path, body: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            py_file = path.with_name(path.name + "_stub.py")
            py_file.write_text(body, encoding="utf-8")
            cmd_file = path.with_suffix(".cmd")
            cmd_file.write_text(f'@echo off\r\n"{sys.executable}" "{py_file}" %*\r\n', encoding="utf-8")
            return cmd_file
        path.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
        path.chmod(0o755)
        return path

    def executable(self, path, output, delay=0):
        return self._write_cli(path, f"import sys,time\ntime.sleep({delay})\nprint({output!r})\n")

    def version_and_help(self, path, version, help_text):
        return self._write_cli(path, f"import sys\nprint({version!r} if '--version' in sys.argv else {help_text!r})\n")

    async def test_agy_and_pi_are_identified_by_help_when_version_is_bare(self):
        self.version_and_help(self.bin / "agy", "1.5.25", "Usage of agy:\n  --print")
        self.version_and_help(self.root / ".local/bin/pi", "1.8.0", "pi - AI coding assistant")
        registry = self.registry()
        await registry.scan()
        for backend, version in (("agy", "1.5.25"), ("pi", "1.8.0")):
            row = registry.get(backend)
            self.assertEqual(row.status, "available", row.detail)
            self.assertEqual(row.version, version)
        self.assertTrue(registry.get("agy").capabilities["acp"])
        self.assertFalse(registry.get("pi").capabilities["acp"])

    async def test_known_paths_and_missing_backends_are_reported(self):
        kimi = self.executable(self.root / ".kimi-code/bin/kimi", "kimi, version 1.2.3")
        self.executable(self.bin / "codex", "codex-cli 0.99.0")
        self.executable(self.bin / "claude", "2.1.0 (Claude Code)")
        self.executable(self.bin / "jiuwenswarm-acp", "usage: jiuwenswarm-acp --gateway-url URL")
        registry = self.registry()
        await registry.scan()
        rows = {item["backend"]:item for item in registry.list_installations()}
        self.assertEqual(set(rows), {"codex", "claude", "jiuwenswarm", "cursor", "kimi", "agy", "pi"})
        self.assertEqual(rows["kimi"]["executable"], str(kimi))
        self.assertEqual(rows["codex"]["status"], "available")
        self.assertEqual(rows["cursor"]["status"], "missing")
        self.assertIn("gateway", rows["jiuwenswarm"]["detail"].lower())
        self.assertEqual(registry.get(rows["kimi"]["id"]).to_dict()["argv_prefix"], [str(kimi)])
        self.assertEqual(registry.resolve("kimi").backend, "kimi")
        with self.assertRaises(ValueError): registry.resolve("cursor")

    async def test_cursor_editor_and_unrelated_agent_are_not_cursor_cli(self):
        self.executable(self.bin / "cursor", "Cursor 1.0.0 editor")
        self.executable(self.bin / "agent", "Unrelated Agent 2.0")
        registry = self.registry()
        await registry.scan()
        self.assertNotEqual(registry.get("cursor").status, "available")
        self.executable(self.root / ".local/bin/cursor-agent", "Cursor Agent 2026.10.20")
        await registry.scan()
        self.assertEqual(registry.get("cursor").status, "available")
        self.assertEqual(Path(registry.resolve("cursor").executable).stem.lower(), "cursor-agent")

    async def test_override_preserves_argv_prefix_and_does_not_fall_back_if_invalid(self):
        wrapper = self.root / "wrapper.py"
        wrapper.write_text("import sys\nassert sys.argv[1] == 'kimi'\nprint('Kimi Code CLI 1.0.0')\n")
        registry = self.registry(overrides={"kimi":[sys.executable, str(wrapper), "kimi"]})
        await registry.scan()
        self.assertEqual(registry.resolve("kimi").argv_prefix, [sys.executable, str(wrapper), "kimi"])
        self.executable(self.bin / "codex", "codex-cli 0.99")
        registry = self.registry(overrides={"codex":[str(self.root / "absent")]})
        await registry.scan()
        self.assertNotEqual(registry.get("codex").status, "available")
        with self.assertRaises(ValueError): registry.resolve("codex")

    async def test_gui_launch_system_dirs_are_searched(self):
        if sys.platform == "win32":
            appdata = self.root / "appdata"
            self.executable(appdata / "npm" / "kimi", "Kimi Code CLI 1.0.0")
            with patch.dict(os.environ, {"APPDATA": str(appdata)}):
                registry = self.registry()
                await registry.scan()
        else:
            self.executable(self.root / "system/bin/kimi", "Kimi Code CLI 1.0.0")
            registry = self.registry()
            await registry.scan()
        self.assertEqual(registry.get("kimi").status, "available")

    async def test_refresh_discovers_pi_in_its_official_managed_bin_directory(self):
        installed = self.executable(self.root / ".pi/agent/bin/pi", "Pi 1.8.0")
        registry = self.registry()
        result = await registry.scan_backend("pi")
        self.assertEqual(result.status, "available")
        self.assertEqual(result.executable, str(installed))
        self.assertEqual(registry.get("codex").status, "missing")

    async def test_discovered_cli_can_find_its_sibling_runtime(self):
        directory = (self.root / "appdata" / "npm") if sys.platform == "win32" else (self.root / ".nvm/versions/node/v20/bin")
        self.executable(directory / "agent-runtime", "Codex CLI 1.2.3")
        sibling_cmd = "agent-runtime.cmd" if sys.platform == "win32" else "agent-runtime"
        self._write_cli(
            directory / "codex",
            f"import shutil, subprocess\ncmd = shutil.which({sibling_cmd!r}) or {sibling_cmd!r}\nsubprocess.run([cmd], check=True, shell={sys.platform == 'win32'})\n",
        )
        env_patch = {"APPDATA": str(self.root / "appdata")} if sys.platform == "win32" else {}
        with patch.dict(os.environ, env_patch):
            registry = self.registry()
            await registry.scan()
        self.assertEqual(registry.get("codex").status, "available")

    async def test_probe_timeout_is_bounded_and_reaps_slow_cli(self):
        self.executable(self.bin / "kimi", "kimi 1.0.0", delay=10)
        registry = self.registry()
        registry.probe_timeout = 0.05
        started = time.monotonic()
        await registry.scan()
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(registry.get("kimi").status, "error")
        self.assertIn("timed out", registry.get("kimi").detail)

    async def test_windows_process_helpers_and_pathext_discovery(self):
        from server.agents import processes

        npm_dir = self.root / "appdata" / "npm"
        npm_dir.mkdir(parents=True)
        # npm on Windows installs both an extensionless Unix shim and a .cmd wrapper.
        (npm_dir / "codex").write_text("#!/bin/sh\n", encoding="utf-8")
        (npm_dir / "codex.cmd").write_text("@echo off\r\necho codex-cli 1.0.0\r\n", encoding="utf-8")
        with patch("server.agents.processes.sys.platform", "win32"), \
             patch.dict(os.environ, {"APPDATA": str(self.root / "appdata"), "PATHEXT": ".EXE;.CMD;.BAT", "COMSPEC": "cmd.exe"}):
            self.assertEqual(processes.split_command(r'C:\Users\me\codex.exe --flag "hello world"'), [r"C:\Users\me\codex.exe", "--flag", "hello world"])
            self.assertIn("creationflags", processes.subprocess_group_kwargs())
            self.assertEqual(processes.resolve_launch_argv([str(npm_dir / "codex.cmd"), "--version"]), ["cmd.exe", "/d", "/c", str(npm_dir / "codex.cmd"), "--version"])
            self.assertEqual(processes.resolve_launch_argv([r"C:\bin\codex.exe", "--version"]), [r"C:\bin\codex.exe", "--version"])
            registry = self.registry()
            candidates = registry._candidates("codex")
            self.assertTrue(any(argv[0].endswith("codex.cmd") for argv in candidates))
            self.assertFalse(any(Path(argv[0]).name == "codex" for argv in candidates))
