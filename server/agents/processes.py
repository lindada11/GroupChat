"""Cleanup for process groups created with start_new_session=True."""
import asyncio
import contextlib
import os
import signal
from pathlib import Path


def launch_environment(argv, env=None) -> dict[str, str]:
    """Make the discovered CLI's sibling binaries available to its launcher."""
    values = dict(os.environ if env is None else env)
    executable = Path(argv[0])
    if executable.is_absolute():
        directory = str(executable.parent)
        paths = values.get("PATH", os.defpath).split(os.pathsep)
        if directory not in paths:
            values["PATH"] = os.pathsep.join([directory, *paths])
    return values


async def terminate_owned_group(process) -> None:
    """Terminate descendants even when the wrapper/group leader already exited."""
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
