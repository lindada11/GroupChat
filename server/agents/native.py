"""Bounded native CLI streaming with process-group cleanup on every exit path."""
from __future__ import annotations

import asyncio
from collections import deque
import contextlib
import os
import signal
from .processes import launch_environment, resolve_launch_argv, subprocess_group_kwargs


async def stop_process(process) -> None:
    """Reap a child and its process group, escalating if it ignores termination."""
    from .processes import terminate_owned_group
    await terminate_owned_group(process)


async def stream_process(argv, text, member, env, parse_line, *, cwd, processes, normalize_line, stdin_mode="pipe"):
    process = None
    stderr_task = None
    stderr = deque(maxlen=8)
    logs = deque(maxlen=8)
    terminal = False
    try:
        try:
            launch_argv = resolve_launch_argv(list(argv))
            process = await asyncio.create_subprocess_exec(
                *launch_argv, cwd=cwd, env=launch_environment(argv, env),
                stdin=asyncio.subprocess.DEVNULL if stdin_mode == "devnull" else asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                **subprocess_group_kwargs(),
            )
        except OSError as exc:
            yield {"type": "error", "error": f"failed to launch {argv[0]}: {exc}"}
            return
        processes[member.name] = process

        async def drain_stderr():
            while chunk := await process.stderr.read(8192):
                stderr.append(chunk.decode(errors="replace")[-8192:])

        stderr_task = asyncio.create_task(drain_stderr(), name="native-stderr")
        if process.stdin is not None:
            try:
                async with asyncio.timeout(30):
                    if text:
                        process.stdin.write(text.encode("utf-8"))
                        await process.stdin.drain()
                    process.stdin.close()
            except (OSError, asyncio.TimeoutError) as exc:
                yield {"type": "error", "error": f"failed to write CLI input: {exc}"}
                return

        buffer = b""
        while not terminal:
            chunk = await process.stdout.read(8192)
            if chunk:
                buffer += chunk
            if len(buffer) > 8 * 1024 * 1024:
                yield {"type": "error", "error": "CLI output line exceeded 8 MB"}
                return
            lines = []
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                lines.append(line)
            if not chunk and buffer:
                lines.append(buffer)
                buffer = b""
            for raw in lines:
                line = normalize_line(raw.decode(errors="replace")).strip()
                if not line:
                    continue
                try:
                    events = await parse_line(line)
                except Exception as exc:
                    logs.append(f"unrecognized CLI event: {type(exc).__name__}")
                    continue
                if not events:
                    logs.append(line[:2000])
                for event in events:
                    terminal = event.pop("_terminal", False) or terminal
                    yield event
                if terminal:
                    break
            if not chunk:
                break
        if not terminal:
            try:
                await asyncio.wait_for(process.wait(), 1.0)
            except asyncio.TimeoutError:
                yield {"type": "error", "error": "CLI closed output without finishing"}
                return
        tail = "\n".join(stderr)[-4000:]
        if process.returncode not in (0, None):
            yield {"type": "error", "error": f"{argv[0]} exited {process.returncode}" + (f"\n{tail}" if tail else "")}
        elif tail:
            logs.append(tail)
        if logs:
            yield {"type": "log", "text": "\n".join(logs)}
    finally:
        if process is not None:
            await stop_process(process)
            if processes.get(member.name) is process:
                processes.pop(member.name, None)
        if stderr_task:
            stderr_task.cancel()
            await asyncio.gather(stderr_task, return_exceptions=True)
