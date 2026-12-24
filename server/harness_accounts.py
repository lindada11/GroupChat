"""Safe account/quota probes for harnesses that expose a local status command.

These probes deliberately do not read credential files or return raw CLI
output. Codex currently exposes its authentication method through
``codex login status``; Antigravity exposes quota buckets through
``agy usage --json``. Neither command is guaranteed to include the vendor's
commercial plan name, so the response keeps that uncertainty explicit.
"""

from __future__ import annotations

import asyncio
import json
import re
import tempfile
import time
from typing import Any

from .agents.processes import launch_environment, resolve_launch_argv, subprocess_group_kwargs, terminate_owned_group

_PROBE_TIMEOUT = 25.0
_MAX_OUTPUT = 64 * 1024


async def inspect_harness_accounts(installations: Any) -> list[dict[str, Any]]:
    """Return bounded, non-secret account snapshots for Codex and Antigravity."""
    rows = await asyncio.gather(
        _inspect_codex(installations.get("codex")),
        _inspect_antigravity(installations.get("agy")),
    )
    return rows


def _base(backend: str, display_name: str) -> dict[str, Any]:
    return {
        "backend": backend,
        "display_name": display_name,
        "status": "unavailable",
        "auth_mode": "",
        "plan": {"label": "套餐信息未公开", "known": False, "detail": "CLI 没有返回可验证的套餐名称。"},
        "quota": [],
        "message": "",
        "checked_at": time.time(),
    }


async def _inspect_codex(installation: Any) -> dict[str, Any]:
    row = _base("codex", "Codex")
    if not _available(installation):
        row["message"] = "未检测到可用的 Codex CLI。"
        return row
    code, stdout, stderr = await _run_command([*installation.argv_prefix, "login", "status"])
    # Codex currently writes this status line to stderr even on success.
    text = f"{stdout}\n{stderr}".strip()
    lowered = text.lower()
    if code == 0 and "logged in" in lowered:
        row["status"] = "authenticated"
        if "chatgpt" in lowered:
            row["auth_mode"] = "ChatGPT"
            row["plan"] = {
                "label": "ChatGPT 账号额度",
                "known": False,
                "detail": "Codex CLI 识别到 ChatGPT 登录，但没有返回 Plus / Pro / Business 等具体套餐名。",
            }
        elif "api key" in lowered or "api_key" in lowered:
            row["auth_mode"] = "API Key"
            row["plan"] = {
                "label": "OpenAI API 按量",
                "known": True,
                "detail": "当前使用 API Key 认证，不属于 ChatGPT 套餐额度。",
            }
        elif "access token" in lowered or "token" in lowered:
            row["auth_mode"] = "Access Token"
            row["plan"] = {
                "label": "Access Token",
                "known": False,
                "detail": "已识别为 token 认证，具体计费归属未由 CLI 返回。",
            }
        else:
            row["auth_mode"] = "已登录"
        row["message"] = "已读取 Codex 登录方式。"
    elif re.search(r"not\s+logged|logged\s+out|no\s+auth", lowered):
        row["status"] = "not_authenticated"
        row["message"] = "Codex 尚未登录。"
    else:
        row["status"] = "unknown"
        row["message"] = "Codex 返回了无法识别的登录状态。"
    return row


async def _inspect_antigravity(installation: Any) -> dict[str, Any]:
    row = _base("agy", "Antigravity")
    if not _available(installation):
        row["message"] = "未检测到可用的 Antigravity CLI。"
        return row
    code, stdout, _ = await _run_command([*installation.argv_prefix, "usage", "--json"])
    try:
        payload = json.loads(stdout)
    except (TypeError, json.JSONDecodeError):
        row["status"] = "error"
        row["message"] = "Antigravity 的 usage 输出不是有效 JSON。"
        return row
    if code != 0 or str(payload.get("status", "")).upper() not in ("", "SUCCESS", "OK"):
        row["status"] = "not_authenticated" if _looks_unauthenticated(payload) else "error"
        row["message"] = "Antigravity 未返回可用的额度信息。"
        return row

    row["status"] = "authenticated"
    row["auth_mode"] = "Antigravity account"
    data = ((payload.get("command") or {}).get("data") or {})
    row["quota"] = _quota_buckets(data.get("groups"))
    plan_name = _plan_name(payload, data)
    if plan_name:
        row["plan"] = {"label": plan_name, "known": True, "detail": "由 Antigravity CLI 返回。"}
    else:
        row["plan"] = {
            "label": "Antigravity 套餐名未公开",
            "known": False,
            "detail": "已读取模型额度和刷新时间；当前 usage 接口没有返回 Free / Pro / Ultra 等套餐名。",
        }
    row["message"] = "已读取 Antigravity 模型额度。"
    return row


def _available(installation: Any) -> bool:
    return bool(installation and getattr(installation, "status", "") == "available" and getattr(installation, "argv_prefix", None))


def _quota_buckets(groups: Any) -> list[dict[str, Any]]:
    if not isinstance(groups, list):
        return []
    out: list[dict[str, Any]] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        group_name = str(group.get("name") or "模型额度")
        buckets = group.get("buckets")
        if not isinstance(buckets, list):
            continue
        for bucket in buckets:
            if not isinstance(bucket, dict):
                continue
            fraction = bucket.get("remaining_fraction")
            try:
                fraction = max(0.0, min(1.0, float(fraction)))
            except (TypeError, ValueError):
                fraction = None
            out.append({
                "group": group_name,
                "name": str(bucket.get("name") or bucket.get("window") or "额度"),
                "window": str(bucket.get("window") or ""),
                "remaining_fraction": fraction,
                "remaining_percent": round(fraction * 100, 1) if fraction is not None else None,
                "reset_at": str(bucket.get("reset_time") or ""),
                "description": str(bucket.get("description") or ""),
            })
    return out


def _plan_name(payload: dict[str, Any], data: dict[str, Any]) -> str:
    for container in (payload, data):
        for key in ("plan", "plan_name", "tier", "subscription"):
            value = container.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:120]
            if isinstance(value, dict):
                for nested in ("name", "label", "display_name", "tier"):
                    candidate = value.get(nested)
                    if isinstance(candidate, str) and candidate.strip():
                        return candidate.strip()[:120]
    return ""


def _looks_unauthenticated(payload: dict[str, Any]) -> bool:
    text = json.dumps(payload, ensure_ascii=False).lower()
    return bool(re.search(r"not\s+(?:logged|authenticated)|sign\s+in|unauthor", text))


async def _run_command(argv: list[str]) -> tuple[int, str, str]:
    """Run one status command in a throwaway cwd with bounded lifetime/output."""
    process = None
    with tempfile.TemporaryDirectory(prefix="groupchat-account-probe-") as cwd:
        try:
            launch_argv = resolve_launch_argv(argv)
            process = await asyncio.create_subprocess_exec(
                *launch_argv,
                cwd=cwd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=launch_environment(argv),
                **subprocess_group_kwargs(),
            )
            stdout, stderr = await asyncio.wait_for(process.communicate(), _PROBE_TIMEOUT)
            return (
                int(process.returncode or 0),
                stdout.decode("utf-8", errors="replace")[:_MAX_OUTPUT],
                stderr.decode("utf-8", errors="replace")[:_MAX_OUTPUT],
            )
        except asyncio.TimeoutError:
            if process is not None:
                await terminate_owned_group(process)
            return -1, "", "timeout"
        except (OSError, ValueError):
            if process is not None:
                await terminate_owned_group(process)
            return -1, "", "error"
