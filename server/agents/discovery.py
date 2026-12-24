"""Discover supported local CLIs without installing, logging in, or running models.

``home`` is the user's home directory, not GROUPCHAT_HOME. ``argv_prefix`` is
always the entire executable + fixed-argument prefix; callers append protocol
arguments (``acp`` for Cursor/Kimi) only if absent from the configured prefix.
Availability means a bounded version/help probe recognized the CLI; vendor
credentials and a JiuwenSwarm Gateway are checked only when actually used.
"""
from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass, field
import os
from pathlib import Path
import re
import shlex
import signal
import tempfile
from typing import Any
from .processes import is_windows, launch_environment, resolve_launch_argv, split_command, subprocess_group_kwargs


_SYSTEM_DIRS = (Path("/opt/homebrew/bin"), Path("/usr/local/bin"))
_WINDOWS_EXTS = (".exe", ".cmd", ".bat", ".com")

_BACKENDS = {
    "codex": ("Codex", ("codex",), r"\bcodex(?:[- ]cli)?\b"),
    "claude": ("Claude Code", ("claude",), r"\bclaude(?:[- ]code)?\b"),
    "jiuwenswarm": ("JiuwenSwarm", ("jiuwenswarm-acp",), r"\bjiuwenswarm(?:-acp)?\b"),
    "cursor": ("Cursor Agent", ("agent", "cursor-agent"), r"\bcursor[\s-]+(?:agent|cli)\b"),
    "kimi": ("Kimi Code", ("kimi",), r"\bkimi(?:[- ]code)?\b"),
    # Both print a bare version number, so identity comes from --help.
    "agy": ("Antigravity CLI", ("agy",), r"\bagy\b|antigravity"),
    "pi": ("Pi", ("pi",), r"\bpi\b"),
}


@dataclass
class Installation:
    id: str
    backend: str
    display_name: str
    executable: str = ""
    argv_prefix: list[str] = field(default_factory=list)
    version: str = ""
    status: str = "missing"
    detail: str = "CLI not found. Install and authenticate with the vendor CLI separately."
    capabilities: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class InstallationRegistry:
    def __init__(self, home, extra_dirs=None, overrides=None):
        self.home = Path(home).expanduser()
        self.extra_dirs = [Path(p).expanduser() for p in (extra_dirs or [])]
        self.overrides = dict(overrides or {})
        # Several CLIs need 2-4s to start (Python/Node shims, large binaries), and
        # all backends are probed in parallel, so a tight deadline reports
        # installed CLIs as "error" whenever the machine is busy.
        self.probe_timeout = 8.0
        self.scanning = False
        self._scan_lock = asyncio.Lock()
        self._installations = {backend: self._empty(backend) for backend in _BACKENDS}

    @staticmethod
    def _empty(backend: str) -> Installation:
        return Installation(backend, backend, _BACKENDS[backend][0], capabilities={
            "acp": backend in {"jiuwenswarm", "cursor", "kimi", "agy"},
            "requires_gateway": backend == "jiuwenswarm",
            "authentication_checked": False,
        })

    def _directories(self) -> list[Path]:
        paths = [*self.extra_dirs, *(Path(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p)]
        if is_windows():
            if appdata := os.environ.get("APPDATA"):
                appdata_path = Path(appdata)
                paths.append(appdata_path / "npm")
                paths.extend(sorted((appdata_path / "Python").glob("Python*/Scripts"))[-8:])
            if localappdata := os.environ.get("LOCALAPPDATA"):
                local_path = Path(localappdata)
                paths.extend([
                    local_path / "agy" / "bin",
                    local_path / "Microsoft" / "WinGet" / "Links",
                    local_path / "Microsoft" / "WindowsApps",
                    local_path / "Programs",
                    local_path / "cursor-agent",
                ])
                paths.extend(sorted((local_path / "Programs" / "Python").glob("Python*/Scripts"))[-8:])
            paths.extend(self.home / name for name in (
                ".local/bin", "bin", ".claude/local", ".kimi-code/bin", ".kimi/bin",
                ".cursor/bin", ".cursor-agent/bin", ".pi/agent/bin", ".bun/bin", ".cargo/bin", "scoop/shims",
            ))
        else:
            paths.extend(_SYSTEM_DIRS)
            paths.extend(self.home / name for name in (
                ".local/bin", "bin", ".npm-global/bin", ".bun/bin", ".claude/local",
                ".kimi-code/bin", ".kimi/bin", ".cursor/bin", ".cursor-agent/bin", ".pi/agent/bin", ".bin", "local/bin",
            ))
            # GUI launches often omit shell-managed Node installation directories.
            paths.extend(sorted((self.home / ".nvm/versions/node").glob("*/bin"))[-32:])
        for variable, subdir in (("CODEX_INSTALL_DIR", ""), ("KIMI_INSTALL_DIR", "bin"), ("PI_CODING_AGENT_DIR", "bin")):
            if directory := os.environ.get(variable):
                paths.append(Path(directory).expanduser() / subdir)
        return list(dict.fromkeys(paths))

    @staticmethod
    def _candidate_names(name: str) -> list[str]:
        if not is_windows():
            return [name]
        suffix = Path(name).suffix.lower()
        if suffix in _WINDOWS_EXTS:
            return [name]
        pathext = [ext.lower() for ext in os.environ.get("PATHEXT", ".EXE;.CMD;.BAT;.COM").split(os.pathsep) if ext]
        exts = [ext for ext in _WINDOWS_EXTS if ext in pathext] or list(_WINDOWS_EXTS)
        return [f"{name}{ext}" for ext in exts]

    @staticmethod
    def _is_runnable_file(candidate: Path) -> bool:
        if not candidate.is_file():
            return False
        if is_windows():
            return candidate.suffix.lower() in _WINDOWS_EXTS
        return os.access(candidate, os.X_OK)

    def _executable(self, value: str) -> str | None:
        value = os.path.expanduser(value)
        if os.sep in value or (os.altsep and os.altsep in value):
            base = Path(value).absolute()
            if self._is_runnable_file(base):
                return str(base)
            if is_windows():
                for name in self._candidate_names(base.name):
                    alt = base.with_name(name)
                    if self._is_runnable_file(alt):
                        return str(alt)
            return None
        for directory in self._directories():
            for candidate_name in self._candidate_names(value):
                candidate = directory / candidate_name
                if self._is_runnable_file(candidate):
                    return str(candidate.absolute())
        return None

    def _candidates(self, backend: str) -> list[list[str]]:
        if backend in self.overrides:
            prefix = self.overrides[backend]
            if not isinstance(prefix, list) or not prefix or not all(isinstance(p, str) and p for p in prefix):
                raise ValueError("Override must be a nonempty argv list of strings")
            executable = self._executable(prefix[0])
            if not executable:
                raise ValueError("Configured executable does not exist or is not executable")
            return [[executable, *prefix[1:]]]
        found = []
        seen = set()
        for directory in self._directories():
            for name in _BACKENDS[backend][1]:
                for candidate_name in self._candidate_names(name):
                    candidate = directory / candidate_name
                    if self._is_runnable_file(candidate):
                        resolved = str(candidate.resolve())
                        if resolved not in seen:
                            seen.add(resolved)
                            found.append([str(candidate.absolute())])
        return found

    async def _probe(self, argv: list[str], flag: str) -> str:
        process = None
        # A temporary cwd prevents even poorly behaved probes writing into a repo.
        with tempfile.TemporaryDirectory(prefix="groupchat-cli-probe-") as directory:
            try:
                launch_argv = resolve_launch_argv([*argv, flag])
                process = await asyncio.create_subprocess_exec(
                    *launch_argv, cwd=directory, stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                    env=launch_environment(argv), **subprocess_group_kwargs(),
                )
                async def read_bounded():
                    output = bytearray()
                    while chunk := await process.stdout.read(4096):
                        output.extend(chunk)
                        if len(output) > 16_384:
                            raise ValueError("CLI probe output exceeded limit")
                    await process.wait()
                    return output.decode("utf-8", errors="replace")
                return await asyncio.wait_for(read_bounded(), self.probe_timeout)
            except asyncio.TimeoutError as exc:
                raise ValueError("CLI version/help probe timed out") from exc
            finally:
                if process is not None:
                    from .processes import terminate_owned_group
                    await terminate_owned_group(process)

    async def _discover(self, backend: str) -> Installation:
        row = self._empty(backend)
        try:
            candidates = self._candidates(backend)
        except ValueError as exc:
            row.status, row.detail = "error", str(exc)
            return row
        for argv in candidates:
            row.executable, row.argv_prefix = argv[0], argv
            try:
                output = await self._probe(argv, "--version")
                version_output = output
                if not re.search(_BACKENDS[backend][2], output, re.I):
                    output = await self._probe(argv, "--help")
                if not re.search(_BACKENDS[backend][2], output, re.I):
                    raise ValueError(f"Executable did not identify itself as {_BACKENDS[backend][0]}")
                row.status = "available"
                version = re.search(r"(?<![\w/])v?(\d+(?:\.\d+){1,3}(?:[-+][\w.-]+)?)", version_output)
                row.version = version.group(1) if version else ""
                row.detail = "CLI detected; authentication has not been checked."
                if backend == "jiuwenswarm":
                    row.detail += " Requires an already running JiuwenSwarm Gateway; it is never started automatically."
                return row
            except (OSError, ValueError) as exc:
                row.status, row.detail = "error", str(exc)
        return row

    async def scan(self) -> list[Installation]:
        async with self._scan_lock:
            self.scanning = True
            try:
                rows = await asyncio.gather(*(self._discover(backend) for backend in _BACKENDS))
                self._installations = {row.id: row for row in rows}
                return rows
            finally:
                self.scanning = False

    async def scan_backend(self, backend: str) -> Installation:
        """Refresh one CLI after installation using the same discovery lock."""
        if backend not in _BACKENDS:
            raise ValueError(f"Unsupported agent backend: {backend}")
        async with self._scan_lock:
            self.scanning = True
            try:
                row = await self._discover(backend)
                self._installations[backend] = row
                return row
            finally:
                self.scanning = False

    def list_installations(self) -> list[dict[str, Any]]:
        return [row.to_dict() for row in self._installations.values()]

    def get(self, id: str) -> Installation | None:
        return self._installations.get(id)

    def resolve(self, backend: str, command="") -> Installation:
        if backend not in _BACKENDS:
            raise ValueError(f"Unsupported agent backend: {backend}")
        if command:
            prefix = split_command(command) if isinstance(command, str) else list(command)
            if not prefix or not all(isinstance(arg, str) and arg for arg in prefix):
                raise ValueError("Agent command must be a nonempty argv prefix")
            executable = self._executable(prefix[0])
            if not executable:
                raise ValueError(f"Configured {backend} command is missing or not executable")
            row = self._empty(backend)
            row.executable, row.argv_prefix = executable, [executable, *prefix[1:]]
            row.status, row.detail = "available", "Explicit member command; identity and authentication have not been checked."
            return row
        row = self._installations[backend]
        if row.status != "available":
            raise ValueError(f"{row.display_name} is unavailable: {row.detail}")
        return row
