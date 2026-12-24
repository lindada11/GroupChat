"""Installation jobs use the official catalog with no network writes in tests."""

import asyncio
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from server.agents.discovery import Installation
from server.agents.installer import AgentInstallerService, INSTALLERS, LOG_LIMIT
from server.settings import WorkspaceSettings, venv_bin_dir, venv_python


class FakeRegistry:
    def __init__(self):
        self.rows = {name: Installation(name, name, spec.display_name) for name, spec in INSTALLERS.items()}
        self.scanning = False
        self.scans = []

    def get(self, backend):
        return self.rows.get(backend)

    def list_installations(self):
        return [row.to_dict() for row in self.rows.values()]

    async def scan_backend(self, backend):
        self.scans.append(backend)
        return self.rows[backend]

    def install(self, backend):
        row = self.rows[backend]
        row.status = "available"
        row.executable = f"/example/bin/{backend}"
        row.argv_prefix = [row.executable]


class AgentInstallerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="groupchat-installer-test-")
        self.addCleanup(self.temp.cleanup)
        self.settings = WorkspaceSettings(Path(self.temp.name))
        self.registry = FakeRegistry()
        support = patch("server.agents.installer._support_error", return_value="")
        support.start()
        self.addCleanup(support.stop)

    def service(self, runner):
        service = AgentInstallerService(self.settings, self.registry, runner=runner)
        self.addAsyncCleanup(service.close)
        return service

    async def test_vendor_installers_download_then_run_and_verify(self):
        for backend, spec in INSTALLERS.items():
            if not spec.shell:
                continue
            calls = []

            async def run(argv, cwd, emit):
                calls.append(argv)
                if "--output" in argv:
                    self.assertEqual(argv[-1], spec.source_url)
                    script = Path(argv[argv.index("--output") + 1])
                    self.assertEqual(script.parent, cwd)
                    script.write_text("#!/bin/sh\n", encoding="utf-8")
                else:
                    self.assertEqual(Path(argv[0]).name, spec.shell)
                    self.assertTrue(Path(argv[-1]).is_file())
                    self.registry.install(backend)
                emit("test installer step\n")

            service = self.service(run)
            first = await service.start(backend)
            repeated = await service.start(backend)
            self.assertEqual(first["created_at"], repeated["created_at"])
            await service.tasks[backend]
            self.assertEqual(service.jobs[backend]["status"], "completed", service.jobs[backend])
            self.assertEqual(len(calls), 2)
            self.assertEqual(self.registry.scans[-2:], [backend, backend])
            await service.start(backend)
            self.assertEqual(len(calls), 2)

    async def test_workswarm_uses_separate_virtual_environment(self):
        calls = []

        async def run(argv, cwd, emit):
            calls.append(argv)
            if "pip" in argv:
                self.registry.install("jiuwenswarm")

        service = self.service(run)
        await service.start("jiuwenswarm")
        await service.tasks["jiuwenswarm"]
        target = self.settings.workswarm_env
        self.assertEqual(calls[0], [sys.executable, "-m", "venv", str(target)])
        self.assertEqual(calls[1][0], str(venv_python(target)))
        self.assertEqual(calls[1][-1], "workswarm")
        self.assertEqual(service.jobs["jiuwenswarm"]["status"], "completed")
        self.assertIn(venv_bin_dir(target), self.settings.cli_search_dirs())

    async def test_windows_installer_uses_powershell_scripts_and_scripts_venv(self):
        calls = []

        async def run(argv, cwd, emit):
            calls.append(argv)
            if "--output" in argv:
                script = Path(argv[argv.index("--output") + 1])
                self.assertEqual(script.name, "install.ps1")
                script.write_text("Write-Host 'ok'\n", encoding="utf-8")
            elif "-File" in argv:
                self.registry.install("codex")
            elif "pip" in argv:
                self.registry.install("jiuwenswarm")

        with patch("server.agents.installer.sys.platform", "win32"), \
             patch("server.agents.processes.sys.platform", "win32"), \
             patch("server.settings.sys.platform", "win32"), \
             patch("server.agents.installer._powershell_exe", return_value="powershell.exe"), \
             patch("server.agents.installer._curl_exe", return_value="curl.exe"):
            service = self.service(run)
            snap = service.snapshot()
            codex_row = next(r for r in snap["installers"] if r["backend"] == "codex")
            self.assertTrue(codex_row["auto_supported"])
            self.assertIn("install.ps1", codex_row["command"])
            await service.start("codex")
            await service.tasks["codex"]
            self.assertEqual(service.jobs["codex"]["status"], "completed")
            self.assertEqual(calls[0][-1], INSTALLERS["codex"].windows_source_url)
            self.assertEqual(calls[1][:4], ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass"])

            await service.start("jiuwenswarm")
            await service.tasks["jiuwenswarm"]
            self.assertEqual(service.jobs["jiuwenswarm"]["status"], "completed")
            self.assertTrue(calls[-1][0].endswith("Scripts/python.exe") or calls[-1][0].endswith("Scripts\\python.exe"))

    async def test_missing_detection_is_failure_and_retry_can_succeed(self):
        succeeds = False

        async def run(argv, cwd, emit):
            if "--output" in argv:
                Path(argv[argv.index("--output") + 1]).write_text("#!/bin/sh\n")
            elif succeeds:
                self.registry.install("codex")

        service = self.service(run)
        await service.start("codex")
        await service.tasks["codex"]
        self.assertEqual(service.jobs["codex"]["status"], "failed")
        self.assertIn("未识别到 CLI", service.jobs["codex"]["error"])
        succeeds = True
        await service.start("codex")
        await service.tasks["codex"]
        self.assertEqual(service.jobs["codex"]["status"], "completed")

    async def test_running_and_queued_jobs_cancel_without_duplicate_install(self):
        started = asyncio.Event()
        interrupted = asyncio.Event()
        commands = []

        async def run(argv, cwd, emit):
            commands.append(argv)
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                interrupted.set()

        service = self.service(run)
        await service.start("codex")
        await asyncio.wait_for(started.wait(), 2)
        await service.start("claude")
        self.assertEqual((await service.cancel("claude"))["status"], "cancelled")
        self.assertEqual((await service.cancel("codex"))["status"], "cancelled")
        self.assertTrue(interrupted.is_set())
        self.assertEqual(len(commands), 1)

    async def test_real_subprocess_output_and_nonzero_exit_are_reported(self):
        log = []
        with self.assertRaisesRegex(RuntimeError, "退出码 4"):
            await AgentInstallerService._run_command([sys.executable, "-c", "print('安装失败'); raise SystemExit(4)"], self.settings.home, log.append)
        self.assertIn("安装失败", "".join(log))
        job = {"log": ""}
        AgentInstallerService._append_log(job, "https://example:secret")
        AgentInstallerService._append_log(job, "@packages.example/\n")
        self.assertNotIn("secret", job["log"])
        AgentInstallerService._append_log(job, "x" * (LOG_LIMIT + 10))
        self.assertEqual(len(job["log"]), LOG_LIMIT)
