"""Cross-platform subprocess launching and process-tree cleanup."""
from __future__ import annotations

import asyncio
import contextlib
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
from typing import Any


def is_windows() -> bool:
    return sys.platform == "win32"


def split_command(command: str) -> list[str]:
    """Split a CLI command string without stripping Windows drive backslashes."""
    if is_windows():
        parts = shlex.split(command, posix=False)
        cleaned: list[str] = []
        for part in parts:
            if len(part) >= 2 and part[0] == part[-1] and part[0] in ('"', "'"):
                cleaned.append(part[1:-1])
            else:
                cleaned.append(part)
        return cleaned
    return shlex.split(command)


def subprocess_group_kwargs() -> dict[str, Any]:
    """Return platform-appropriate kwargs to isolate child process groups."""
    if is_windows():
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)}
    return {"start_new_session": True}


def resolve_launch_argv(argv: list[str]) -> list[str]:
    """Wrap Windows .cmd/.bat shims via cmd.exe so create_subprocess_exec succeeds."""
    if not argv or not is_windows():
        return list(argv)
    suffix = Path(argv[0]).suffix.lower()
    if suffix in {".cmd", ".bat"}:
        comspec = os.environ.get("COMSPEC", "cmd.exe")
        return [comspec, "/d", "/c", *argv]
    return list(argv)


def launch_environment(argv, env=None) -> dict[str, str]:
    """Make the discovered CLI's sibling binaries available to its launcher."""
    values = dict(os.environ if env is None else env)
    if not argv:
        return values
    executable = Path(argv[0])
    if executable.is_absolute():
        directory = str(executable.parent)
        path_key = "Path" if is_windows() and "Path" in values and "PATH" not in values else "PATH"
        paths = values.get(path_key, os.defpath).split(os.pathsep)
        if directory not in paths:
            values[path_key] = os.pathsep.join([directory, *paths])
    return values


async def _taskkill_windows(pid: int, *, force: bool) -> None:
    cmd = ["taskkill", "/T", "/PID", str(pid)]
    if force:
        cmd.insert(1, "/F")
    try:
        killer = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(killer.wait(), 2.0)
    except (OSError, asyncio.TimeoutError):
        pass


async def terminate_owned_group(process) -> None:
    """Terminate descendants even when the wrapper/group leader already exited."""
    if is_windows():
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                process.terminate()
        if process.pid:
            await _taskkill_windows(process.pid, force=False)
        try:
            await asyncio.wait_for(process.wait(), .25)
        except asyncio.TimeoutError:
            pass
        if process.pid:
            await _taskkill_windows(process.pid, force=True)
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                process.kill()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(process.wait(), 2)
        return

    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    except PermissionError:
        # macOS can report EPERM for an already-exited group containing only
        # unreaped zombies. A still-running owned leader can be signalled directly.
        if process.returncode is None:
            process.terminate()
    try:
        await asyncio.wait_for(process.wait(), .25)
    except asyncio.TimeoutError:
        pass
    # A completed leader does not imply that inherited pipe holders exited.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        if process.returncode is None:
            process.kill()
    await asyncio.wait_for(process.wait(), 2)
