"""User-initiated installation of supported CLIs using fixed vendor sources."""

from __future__ import annotations

import asyncio
import codecs
from copy import deepcopy
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import tempfile
import time
from typing import Callable

from ..settings import venv_bin_dir, venv_python
from .processes import is_windows, resolve_launch_argv, subprocess_group_kwargs, terminate_owned_group


@dataclass(frozen=True)
class InstallerSpec:
    backend: str
    display_name: str
    docs_url: str
    source_url: str
    shell: str
    login_command: str
    login_hint: str
    windows_source_url: str = ""


INSTALLERS = {
    spec.backend: spec for spec in (
        InstallerSpec(
            "codex", "Codex", "https://learn.chatgpt.com/docs/cli",
            "https://chatgpt.com/codex/install.sh", "sh", "codex login",
            "登录 ChatGPT 或使用已有的 API 配置。",
            windows_source_url="https://chatgpt.com/codex/install.ps1",
        ),
        InstallerSpec(
            "claude", "Claude Code", "https://code.claude.com/docs/en/setup",
            "https://claude.ai/install.sh", "bash", "claude",
            "按照终端提示完成 Claude 账号登录。",
            windows_source_url="https://claude.ai/install.ps1",
        ),
        InstallerSpec(
            "cursor", "Cursor Agent", "https://cursor.com/download",
            "https://cursor.com/install", "bash", "agent login",
            "使用 Cursor 账号登录 CLI。",
            windows_source_url="https://cursor.com/install?win32=true",
        ),
        InstallerSpec(
            "kimi", "Kimi Code", "https://www.kimi.com/code/docs/en/",
            "https://code.kimi.ai/kimi-code/install.sh", "bash", "kimi",
            "启动后输入 /login 完成授权。",
            windows_source_url="https://code.kimi.ai/kimi-code/install.ps1",
        ),
        InstallerSpec(
            "agy", "Antigravity CLI", "https://antigravity.google/docs/getting-started/?app=antigravity&tab=cli",
            "https://antigravity.google/cli/install.sh", "bash", "agy",
            "首次启动时完成 Google 账号认证和终端配置。",
            windows_source_url="https://antigravity.google/cli/install.ps1",
        ),
        InstallerSpec(
            "pi", "Pi", "https://github.com/earendil-works/pi",
            "https://pi.dev/install.sh", "sh", "pi",
            "启动后输入 /login，选择模型提供方。",
            windows_source_url="https://pi.dev/install.ps1",
        ),
        InstallerSpec(
            "jiuwenswarm", "JiuwenSwarm", "https://pypi.org/project/workswarm/",
            "https://pypi.org/project/workswarm/", "", "jiuwenswarm-init && jiuwenswarm-start",
            "初始化并启动 Gateway，在 JiuwenSwarm 中配置默认模型后即可连接。",
        ),
    )
}

TERMINAL = {"completed", "failed", "cancelled"}
INSTALLED_STATUSES = {"available", "authentication_required", "dependency_unavailable"}
INSTALL_TIMEOUT = 20 * 60
LOG_LIMIT = 16000
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_URL_CREDENTIALS = re.compile(r"(https?://)[^/\s@]+:[^/\s@]+@", re.I)


def _is_installed(row) -> bool:
    return row is not None and bool(row.executable) and row.status in INSTALLED_STATUSES


def _quote_path(value: str) -> str:
    if is_windows():
        return f'"{value}"' if any(ch in value for ch in (" ", "\t", "&")) else value
    return shlex.quote(value)


def _powershell_exe() -> str | None:
    return shutil.which("pwsh") or shutil.which("powershell.exe") or shutil.which("powershell")


def _curl_exe() -> str | None:
    if is_windows():
        return shutil.which("curl.exe") or shutil.which("curl")
    return shutil.which("curl")


def _support_error(spec: InstallerSpec) -> str:
    if sys.platform not in ("darwin", "linux", "win32"):
        return "自动安装支持 macOS、Linux 和 Windows，请参考官方安装文档。"
    if is_windows():
        if spec.shell:
            if not spec.windows_source_url:
                return "当前平台暂不支持自动安装，请参考官方安装文档。"
            if not _powershell_exe() or not _curl_exe():
                return "自动安装需要 PowerShell 和 curl.exe（Windows 10/11 默认内置）。"
        return ""
    if spec.shell and (not shutil.which("curl") or not shutil.which(spec.shell)):
        return f"自动安装需要 curl 和 {spec.shell}，请先安装这些基础工具。"
    return ""


class AgentInstallerService:
    """Keep one recent, cancellable job per backend and serialize installations."""

    def __init__(self, settings, installations, *, runner=None):
        self.settings = settings
        self.installations = installations
        self.runner = runner or self._run_command
        self.jobs: dict[str, dict] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        # Vendor scripts may update the same shell files and user-owned bin directory.
        self._lock = asyncio.Lock()
        self.closing = False

    def _command_preview(self, spec: InstallerSpec) -> str:
        if spec.shell:
            if is_windows() and spec.windows_source_url:
                return f'powershell -NoProfile -ExecutionPolicy Bypass -Command "irm \'{spec.windows_source_url}\' | iex"'
            return f"curl -fsSL {spec.source_url} | {spec.shell}"
        target = _quote_path(str(self.settings.workswarm_env))
        python = _quote_path(str(venv_python(self.settings.workswarm_env)))
        return f"{_quote_path(sys.executable)} -m venv {target}\n{python} -m pip install workswarm"

    def snapshot(self) -> dict:
        detected = {row["backend"]: row for row in self.installations.list_installations()}
        rows = []
        for spec in INSTALLERS.values():
            installation = detected.get(spec.backend)
            support_error = _support_error(spec)
            login_command = spec.login_command
            if installation and installation.get("executable"):
                if spec.backend == "jiuwenswarm":
                    bin_dir = Path(installation["executable"]).parent
                    ext = ".exe" if is_windows() else ""
                    login_command = (
                        f"{_quote_path(str(bin_dir / f'jiuwenswarm-init{ext}'))} && "
                        f"{_quote_path(str(bin_dir / f'jiuwenswarm-start{ext}'))}"
                    )
                elif len(installation.get("argv_prefix", [])) == 1:
                    login_command = _quote_path(installation["executable"]) + (" login" if spec.backend in {"codex", "cursor"} else "")
            source_url = spec.windows_source_url if (is_windows() and spec.windows_source_url) else spec.source_url
            rows.append({
                "backend": spec.backend,
                "display_name": spec.display_name,
                "docs_url": spec.docs_url,
                "source_url": source_url,
                "command": self._command_preview(spec),
                "login_command": login_command,
                "login_hint": spec.login_hint,
                "auto_supported": not support_error,
                "support_error": support_error,
                "installation": installation,
                "job": deepcopy(self.jobs.get(spec.backend)),
            })
        return {"installers": rows, "scanning": self.installations.scanning}

    def _spec(self, backend: str) -> InstallerSpec:
        spec = INSTALLERS.get(backend)
        if spec is None:
            raise KeyError(backend)
        return spec

    @staticmethod
    def _phase(job: dict, status: str, message: str) -> None:
        job.update(status=status, message=message, updated_at=time.time())

    @staticmethod
    def _append_log(job: dict, chunk: str) -> None:
        output = _ANSI.sub("", chunk).replace("\x00", "")
        job["log"] = _URL_CREDENTIALS.sub(r"\1[redacted]@", job["log"] + output)[-LOG_LIMIT:]
        job["updated_at"] = time.time()

    async def start(self, backend: str) -> dict:
        spec = self._spec(backend)
        if self.closing:
            raise RuntimeError("服务正在关闭")
        existing = self.jobs.get(backend)
        if existing and existing["status"] not in TERMINAL:
            return deepcopy(existing)
        installed = _is_installed(self.installations.get(backend))
        if not installed and (error := _support_error(spec)):
            raise ValueError(error)
        job = {"backend": backend, "status": "queued", "message": "等待安装", "log": "", "error": "",
               "created_at": time.time(), "updated_at": time.time()}
        self.jobs[backend] = job
        if installed:
            self._phase(job, "completed", "已检测到 CLI，无需重复安装")
        else:
            self.tasks[backend] = asyncio.create_task(self._execute(spec, job))
        return deepcopy(job)

    async def cancel(self, backend: str) -> dict:
        self._spec(backend)
        job = self.jobs.get(backend)
        if job is None:
            raise KeyError(backend)
        if job["status"] in TERMINAL:
            return deepcopy(job)
        if task := self.tasks.get(backend):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.tasks.pop(backend, None)
        if job["status"] not in TERMINAL:
            self._phase(job, "cancelled", "已取消安装")
        return deepcopy(job)

    async def close(self) -> None:
        self.closing = True
        tasks = list(self.tasks.items())
        for _, task in tasks:
            task.cancel()
        await asyncio.gather(*(task for _, task in tasks), return_exceptions=True)
        for backend, _ in tasks:
            job = self.jobs[backend]
            if job["status"] not in TERMINAL:
                self._phase(job, "cancelled", "服务已停止安装")
        self.tasks.clear()

    async def _execute(self, spec: InstallerSpec, job: dict) -> None:
        def emit(chunk: str) -> None:
            self._append_log(job, chunk)

        try:
            async with self._lock:
                async with asyncio.timeout(INSTALL_TIMEOUT):
                    self._phase(job, "checking", "检测是否已安装")
                    if _is_installed(await self.installations.scan_backend(spec.backend)):
                        self._phase(job, "completed", "已检测到 CLI，无需重复安装")
                        return
                    with tempfile.TemporaryDirectory(prefix=f"groupchat-install-{spec.backend}-") as directory:
                        cwd = Path(directory)
                        if spec.shell:
                            self._phase(job, "downloading", "下载官方安装脚本")
                            win = is_windows()
                            source_url = spec.windows_source_url if win else spec.source_url
                            script = cwd / ("install.ps1" if win else "install.sh")
                            curl = _curl_exe() or ("curl.exe" if win else "curl")
                            await self.runner([
                                curl, "--fail", "--silent", "--show-error", "--location",
                                "--proto", "=https", "--proto-redir", "=https", "--connect-timeout", "20",
                                "--max-time", "120", "--max-filesize", "2097152", "--output", str(script), source_url,
                            ], cwd, emit)
                            if not script.is_file() or not 0 < script.stat().st_size <= 2097152:
                                raise RuntimeError("没有下载到有效的安装脚本")
                            self._phase(job, "installing", "执行官方安装程序")
                            if win:
                                ps = _powershell_exe() or "powershell.exe"
                                await self.runner([ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)], cwd, emit)
                            else:
                                await self.runner([shutil.which(spec.shell) or spec.shell, str(script)], cwd, emit)
                        else:
                            self._phase(job, "installing", "在独立 Python 环境中安装 workswarm")
                            target = self.settings.workswarm_env
                            target.parent.mkdir(parents=True, exist_ok=True)
                            await self.runner([sys.executable, "-m", "venv", str(target)], cwd, emit)
                            python = venv_python(target)
                            await self.runner([str(python), "-m", "pip", "install", "--no-input", "--disable-pip-version-check", "workswarm"], cwd, emit)
                    self._phase(job, "verifying", "重新检测 CLI")
                    row = await self.installations.scan_backend(spec.backend)
                    if not _is_installed(row):
                        raise RuntimeError(f"安装程序执行完毕，但未识别到 CLI。{row.detail} 请检查运行时搜索路径或重新检测。")
                    self._phase(job, "completed", "安装完成，已检测到 CLI")
        except asyncio.CancelledError:
            self._phase(job, "cancelled", "已取消安装；可以重新检测本机状态")
            raise
        except TimeoutError:
            job["error"] = "安装超时，请检查网络后重试。"
            self._phase(job, "failed", "安装未完成")
        except Exception as exc:
            job["error"] = _URL_CREDENTIALS.sub(r"\1[redacted]@", str(exc))[:2000]
            self._phase(job, "failed", "安装未完成")
        finally:
            self.tasks.pop(spec.backend, None)

    @staticmethod
    async def _run_command(argv: list[str], cwd: Path, emit: Callable[[str], None]) -> None:
        env = dict(os.environ)
        # Installation programs need the system and proxy environment, but do
        # not need model authentication or a live CLI session's identifiers.
        for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "KIMI_API_KEY",
                     "GEMINI_API_KEY", "GOOGLE_API_KEY", "CURSOR_API_KEY", "CODEX_THREAD_ID", "CODEX_SESSION_ID"):
            env.pop(name, None)
        launch_argv = resolve_launch_argv(argv)
        process = await asyncio.create_subprocess_exec(
            *launch_argv, cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, **subprocess_group_kwargs(),
        )
        try:
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            while chunk := await process.stdout.read(4096):
                emit(decoder.decode(chunk))
            if remaining := decoder.decode(b"", final=True):
                emit(remaining)
            code = await process.wait()
            if code:
                raise RuntimeError(f"{Path(argv[0]).name} 退出码 {code}，请查看安装日志。")
        finally:
            await terminate_owned_group(process)
