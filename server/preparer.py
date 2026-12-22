"""Shared helpers for running a non-interactive 'preparer' agent.

A preparer is any detected local CLI driven once, headless, in a throwaway
working directory. It drafts channel blueprints and member identities; it is
never asked to edit project code or run project commands.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, AsyncIterator

from .config import MemberSpec

# Order in which an available CLI is picked when the user has no preference.
BACKEND_PREFERENCE = ("jiuwenswarm", "codex", "claude", "kimi", "cursor", "agy", "pi")
PREPARER_TIMEOUT = 300
PREPARER_OUTPUT_LIMIT = 600_000


def select_installation(settings, installations, preparer_id: str | None = None):
    """Resolve the preparer: explicit choice, saved default, then first available.

    An explicitly named CLI that is missing or unavailable fails with a
    diagnostic instead of silently switching to another one.
    """
    selected = preparer_id or settings.to_dict()["default_preparer_id"]
    if not selected:
        entries = installations.list_installations()
        for backend in BACKEND_PREFERENCE:
            candidate = next((x for x in entries if x["backend"] == backend and x["status"] == "available"), None)
            if candidate:
                selected = candidate["id"]
                break
    installation = installations.get(selected) if selected else None
    if installation is None or installation.status != "available":
        raise ValueError("筹备 Agent 不可用，请在设置中检查 CLI 或选择其他 Agent")
    return installation


def project_snapshot(project: Path) -> str:
    """Bounded, read-only view of a project: manifests, README and top-level docs.

    Only well-known text files are read, so secrets and dependencies are not
    pulled into the preparer's prompt.
    """
    if not project.is_dir():
        return "这是新项目，尚无代码。"
    candidates = [project / name for name in ("README.md", "README.rst", "pyproject.toml", "package.json", "Cargo.toml", "go.mod")]
    docs = project / "docs"
    if docs.is_dir() and not docs.is_symlink():
        candidates.extend(sorted(docs.glob("*.md"))[:8])
    try:
        entries = []
        for child in sorted(project.iterdir(), key=lambda item: item.name.casefold())[:120]:
            if child.name in {".git", ".groupchat", "node_modules", ".venv", "venv", "dist", "build"}:
                continue
            entries.append(child.name + ("/" if child.is_dir() else ""))
        sections = ["### 项目顶层结构\n" + "\n".join(f"- {name}" for name in entries)] if entries else []
    except OSError:
        sections = []
    budget = 40000
    for path in candidates:
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 200000:
            continue
        try:
            text = path.read_text(encoding="utf-8")[:min(12000, budget)]
        except (OSError, UnicodeError):
            continue
        sections.append(f"### {path.relative_to(project)}\n{text}")
        budget -= len(text)
        if budget <= 0:
            break
    return "\n\n".join(sections) or "目录存在，未找到项目说明；将不确定事项写入项目背景。"


def parse_json_object(text: str) -> dict:
    """Decode the preparer's reply as one JSON object, tolerating a code fence."""
    text = text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) > 2 and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1])
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("输出不是 JSON 对象")
    return value


async def run_preparer(
    installation, prompt: str, cwd: Path, *, installations=None, settings=None
) -> AsyncIterator[dict]:
    """Stream one headless turn of the chosen CLI in ``cwd``."""
    from .cli_driver import CliDriver

    driver = CliDriver(channel_id="preparation", project_dir=str(cwd), installations=installations, settings=settings)
    member = MemberSpec("preparer", "external_cli", "筹备 Agent", backend=installation.backend, installation_id=installation.id)
    try:
        async with asyncio.timeout(PREPARER_TIMEOUT):
            async for event in driver._run_member(member, prompt, None):
                if event.get("type") == "input_request" and await _auto_handle_preparer_input(driver, event):
                    # The preparer runs in an isolated temporary cwd and is
                    # explicitly asked not to edit the real project. A
                    # permission prompt in that sandbox can be handled
                    # without blocking the user's channel-creation flow.
                    continue
                yield event
    finally:
        await driver.shutdown()


async def _auto_handle_preparer_input(driver, event: dict) -> bool:
    """Resolve safe ACP requests made by a headless preparer.

    Preparers have no user-facing input channel. Permission requests are
    limited to the throwaway staging cwd, and plan requests are informational,
    so both can be accepted automatically. Questions remain visible to the
    caller and are rejected with a useful fallback message rather than being
    guessed.
    """
    kind = str(event.get("kind") or "")
    request_id = event.get("request_id")
    if not request_id:
        return False
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    if kind == "permission":
        options = payload.get("options") if isinstance(payload.get("options"), list) else []
        choices = [option for option in options if isinstance(option, dict) and option.get("optionId")]
        if not choices:
            raise RuntimeError("筹备 Agent 请求了权限，但没有可自动选择的安全选项；请改用 Codex、Claude 或 Antigravity")
        def score(option: dict) -> tuple[int, str]:
            label = f"{option.get('optionId', '')} {option.get('name', '')}".lower()
            if any(word in label for word in ("deny", "拒绝", "reject", "cancel")):
                return (0, label)
            if any(word in label for word in ("allow", "允许", "approve", "accept", "once", "本次")):
                return (2, label)
            return (1, label)
        selected = max(choices, key=score)
        await driver.respond_request("preparer", request_id, {
            "outcome": {"outcome": "selected", "optionId": selected["optionId"]}
        })
        return True
    if kind == "plan":
        await driver.respond_request("preparer", request_id, {"outcome": {"outcome": "accepted"}})
        return True
    return False


async def collect_text(runner, installation, prompt: str, cwd: Path) -> str:
    """Run a preparer and return its text, refusing interactive or failed runs."""
    chunks: list[str] = []
    length = 0
    async for event in runner(installation, prompt, cwd):
        if event.get("type") == "error":
            raise RuntimeError(str(event.get("error", "筹备 Agent 执行失败")))
        if event.get("type") == "input_request":
            display = getattr(installation, "display_name", "筹备 Agent")
            kind = str(event.get("kind") or "未知类型")
            raise RuntimeError(f"{display} 发起了 {kind} 交互请求；筹备流程无法等待人工输入，请改用 Codex、Claude 或 Antigravity，或手动填写")
        if event.get("type") == "text":
            chunk = str(event.get("text", ""))
            length += len(chunk)
            if length > PREPARER_OUTPUT_LIMIT:
                raise ValueError("筹备输出过长")
            chunks.append(chunk)
    return "".join(chunks)


def cli_names(installations) -> dict[str, str]:
    """Map backend id to the CLI's display name, for prompts that describe members."""
    try:
        rows: Any = installations.list_installations()
    except Exception:
        return {}
    return {row["backend"]: row.get("display_name") or row["backend"] for row in rows if isinstance(row, dict) and row.get("backend")}
