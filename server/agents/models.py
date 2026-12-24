"""List the models each agent CLI offers, for the member model picker.

Every listing is read-only and bounded: one short subprocess, a config file, or
a scan of the installed binary. Results are cached per process because several
of these commands take a second or two to start.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import tomllib
from pathlib import Path
from typing import Any, Callable
from .processes import launch_environment, resolve_launch_argv, subprocess_group_kwargs

CACHE_TTL = 300.0
COMMAND_TIMEOUT = 40.0
MAX_MODELS = 200

_cache: dict[str, tuple[float, list[dict]]] = {}
# Backends whose listing runs the CLI itself. Until discovery has found the
# executable we do not guess a PATH name: ``cursor`` on PATH is the editor, not
# the Cursor Agent.
_NEEDS_EXECUTABLE = {"codex", "claude", "pi", "cursor", "agy"}


async def list_cli_models(backend: str, installation: Any = None) -> tuple[list[dict], str]:
    """Return ``(models, error)`` for one backend; never raises.

    Each model is ``{"id": <value to store as the member's model>, "label": …}``.
    A backend with no listing, an undetected CLI, or a failing command yields an
    empty list and an error message, so the picker can fall back to the default.
    """
    lister = _LISTERS.get(backend)
    if lister is None:
        return [], ""
    executable = str(getattr(installation, "executable", "") or "")
    if backend in _NEEDS_EXECUTABLE and not executable:
        return [], "CLI 尚未检测完成或未安装"
    now = time.monotonic()
    hit = _cache.get(backend)
    if hit and now - hit[0] < CACHE_TTL:
        return hit[1], ""
    try:
        models = _clean(await asyncio.wait_for(lister(executable), COMMAND_TIMEOUT))
    except Exception as exc:  # a slow or broken CLI must not break the picker
        return [], f"{type(exc).__name__}: {exc}"[:300]
    _cache[backend] = (now, models)
    return models, ""


def _clean(models: list[dict]) -> list[dict]:
    seen: set[str] = set()
    out: list[dict] = []
    for model in models:
        mid = str(model.get("id") or "").strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        out.append({"id": mid, "label": str(model.get("label") or mid)})
        if len(out) >= MAX_MODELS:
            break
    return out


async def _run(argv: list[str]) -> str:
    launch_argv = resolve_launch_argv(argv)
    process = await asyncio.create_subprocess_exec(
        *launch_argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, env=launch_environment(argv), **subprocess_group_kwargs(),
    )
    try:
        out, _ = await process.communicate()
    except BaseException:
        from .processes import terminate_owned_group

        await terminate_owned_group(process)
        raise
    return out.decode("utf-8", errors="replace")


async def _codex(executable: str) -> list[dict]:
    """``codex debug models --bundled``: the catalog shipped with the binary, no network."""
    data = json.loads(await _run([executable, "debug", "models", "--bundled"]))
    rows = [m for m in data.get("models", []) if isinstance(m, dict) and m.get("slug")]
    listed = [m for m in rows if m.get("visibility") == "list"] or rows
    listed.sort(key=lambda m: m.get("priority") if isinstance(m.get("priority"), int) else 9999)
    return [{"id": m["slug"], "label": m.get("display_name") or m["slug"]} for m in listed]


async def _pi(executable: str) -> list[dict]:
    """``pi --list-models``: a table of provider, model, context, max-out, thinking, images."""
    text = await _run([executable, "--list-models"])
    out: list[dict] = []
    for line in text.splitlines()[1:]:
        columns = re.split(r"\s{2,}", line.strip())
        if len(columns) >= 2 and columns[0] and columns[1]:
            out.append({"id": f"{columns[0]}/{columns[1]}", "label": f"{columns[1]} · {columns[0]}"})
    return out


async def _cursor(executable: str) -> list[dict]:
    """``agent --list-models``: one ``id - Label`` per line."""
    text = await _run([executable, "--list-models"])
    out: list[dict] = []
    for line in text.replace("\u200b", "").splitlines():
        match = re.match(r"^(\S+)\s+-\s+(.+)$", line.strip())
        if match:
            out.append({"id": match.group(1), "label": match.group(2).strip()})
    return out


async def _agy(executable: str) -> list[dict]:
    """``agy models``: one ``id<TAB>Label`` per line after a progress line."""
    text = await _run([executable, "models"])
    out: list[dict] = []
    for line in text.splitlines():
        mid, tab, label = line.partition("\t")
        mid = mid.strip()
        if tab and mid and " " not in mid:
            out.append({"id": mid, "label": label.strip() or mid})
    return out


def _kimi_config() -> list[dict]:
    path = Path.home() / ".kimi-code" / "config.toml"
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    models = data.get("models")
    if not isinstance(models, dict):
        return []
    return [
        {"id": alias, "label": spec.get("display_name") or alias}
        for alias, spec in models.items() if isinstance(spec, dict)
    ]


async def _kimi(executable: str) -> list[dict]:
    """Kimi keeps its model aliases in its own config file; read the names only."""
    return await asyncio.to_thread(_kimi_config)


_CLAUDE_ID = re.compile(rb"claude-(fable|opus|sonnet|haiku)-(\d+(?:-\d+)*)")


def _claude_ids(executable: str) -> list[dict]:
    """Aliases (always the newest of each family) plus the newest pinned ids.

    Claude Code has no command that lists models, so the pinned ids are read
    from the installed binary; the aliases are the ones its ``--model`` help
    documents.
    """
    out = [{"id": name, "label": f"{name}（最新）"} for name in ("fable", "opus", "sonnet", "haiku")]
    try:
        data = Path(executable).read_bytes()
    except OSError:
        return out
    newest: dict[bytes, tuple[int, ...]] = {}
    for family, version in _CLAUDE_ID.findall(data):
        parts = version.split(b"-")
        if any(len(part) == 8 for part in parts):  # dated snapshot ids
            continue
        try:
            numbers = tuple(int(part) for part in parts)
        except ValueError:
            continue
        if family not in newest or numbers > newest[family]:
            newest[family] = numbers
    for family in (b"fable", b"opus", b"sonnet", b"haiku"):
        if family in newest:
            name = family.decode()
            numbers = newest[family]
            out.append({
                "id": "claude-" + name + "-" + "-".join(str(n) for n in numbers),
                "label": f"{name.capitalize()} {'.'.join(str(n) for n in numbers)}",
            })
    return out


async def _claude(executable: str) -> list[dict]:
    return await asyncio.to_thread(_claude_ids, executable)


async def _none(executable: str) -> list[dict]:
    return []


_LISTERS: dict[str, Callable[[str], Any]] = {
    "codex": _codex, "claude": _claude, "pi": _pi, "cursor": _cursor,
    "kimi": _kimi, "agy": _agy, "jiuwenswarm": _none,
}
