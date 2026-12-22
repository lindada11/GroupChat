"""Review regressions: backpressure, multi-chunk probes and exited wrappers."""
import asyncio
import contextlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from server.agents.acp import AcpClient
from server.agents.discovery import InstallationRegistry
from tests.test_agent_protocol import FAKE_ACP


def alive(pid):
    output = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(output) and not output.startswith("Z")


class CleanupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="groupchat-cleanup-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    async def test_discovery_reads_all_chunks_before_fingerprinting(self):
        script = self.root / "slow.py"
        script.write_text('import time\nprint("startup warning",flush=True)\ntime.sleep(.03)\nprint("Kimi Code CLI 1.2.3",flush=True)\n')
        registry = InstallationRegistry(self.root, overrides={"kimi": [sys.executable, str(script)]})
        row = await registry._discover("kimi")
        self.assertEqual(row.status, "available", row.detail)

    async def test_cancel_wakes_a_prompt_with_backpressured_stdin(self):
        script = self.root / "blocked.py"
        script.write_text(FAKE_ACP)
        client = AcpClient([sys.executable, str(script)], self.root, env={"FAKE_MODE": "blocked"})
        await client.start()
        session = await client.create_session()
        async def collect():
            return [event async for event in client.prompt(session, "x" * 2000000)]
        task = asyncio.create_task(collect())
        timely = False
        try:
            await asyncio.sleep(.04)
            try:
                await asyncio.wait_for(client.cancel(session), .4)
                timely = True
            except asyncio.TimeoutError:
                pass
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await client.close()
        self.assertTrue(timely, "local cancellation waited for a blocked stdin writer")

    async def test_probe_cleans_descendant_after_wrapper_has_exited(self):
        pid_file = self.root / "child.pid"
        script = self.root / "wrapper.py"
        script.write_text('import subprocess,sys\np=subprocess.Popen([sys.executable,"-c","import time;time.sleep(60)"])\nopen(sys.argv[1],"w").write(str(p.pid))\nprint("Kimi Code CLI 1.2.3",flush=True)\n')
        registry = InstallationRegistry(self.root)
        registry.probe_timeout = .2
        pid = None
        try:
            with contextlib.suppress(ValueError):
                await registry._probe([sys.executable, str(script), str(pid_file)], "--version")
            pid = int(pid_file.read_text())
            await asyncio.sleep(.03)
            self.assertFalse(alive(pid), "probe left its wrapper's child alive")
        finally:
            if pid:
                with contextlib.suppress(ProcessLookupError): os.kill(pid, 9)

    async def test_acp_close_cleans_descendant_after_wrapper_has_exited(self):
        pid_file = self.root / "child.pid"
        script = self.root / "wrapper.py"
        script.write_text('import json,subprocess,sys\nr=json.loads(sys.stdin.readline())\np=subprocess.Popen([sys.executable,"-c","import time;time.sleep(60)"])\nopen(sys.argv[1],"w").write(str(p.pid))\nprint(json.dumps({"jsonrpc":"2.0","id":r["id"],"result":{"protocolVersion":1,"agentCapabilities":{}}}),flush=True)\n')
        client = AcpClient([sys.executable, str(script), str(pid_file)], self.root)
        pid = None
        try:
            await client.start()
            await asyncio.sleep(.05)
            self.assertIsNotNone(client.process.returncode)
            pid = int(pid_file.read_text())
            await client.close()
            await asyncio.sleep(.03)
            self.assertFalse(alive(pid), "ACP wrapper left its child alive")
        finally:
            await client.close()
            if pid:
                with contextlib.suppress(ProcessLookupError): os.kill(pid, 9)
