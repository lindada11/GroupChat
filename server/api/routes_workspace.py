"""Local CLI discovery, workspace preferences and durable setup jobs."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
import asyncio
import ipaddress
import os
import re
import socket
import subprocess
from typing import Literal
from urllib.parse import urlsplit
from pydantic import BaseModel, Field

from ..harness_accounts import inspect_harness_accounts

router = APIRouter(tags=["workspace"])


def installation_snapshot(request: Request) -> dict:
    registry = request.app.state.installations
    return {"installations": registry.list_installations(), "scanning": bool(getattr(registry, "scanning", False))}


@router.get("/agent-installations")
async def installations(request: Request):
    return installation_snapshot(request)


async def refresh(request: Request):
    preferences = request.app.state.settings
    settings = preferences.to_dict()
    registry = request.app.state.installations
    registry.extra_dirs = preferences.cli_search_dirs()
    registry.overrides = settings["cli_overrides"]
    await registry.scan()
    return installation_snapshot(request)


@router.post("/agent-installations/rescan")
async def rescan(request: Request):
    return await refresh(request)


@router.get("/harness-accounts")
async def harness_accounts(request: Request):
    """Read vendor-exposed auth/quota details without reading credential files."""
    return {"accounts": await inspect_harness_accounts(request.app.state.installations)}


class OverrideBody(BaseModel):
    argv: list[str] = Field(default_factory=list)


@router.put("/agent-installations/{backend}")
async def installation_override(backend: str, body: OverrideBody, request: Request):
    try:
        request.app.state.settings.set_override(backend, body.argv)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return await refresh(request)


def _check_installer_origin(request: Request) -> None:
    """Installation is a local action initiated from the GroupChat workspace."""
    origin = request.headers.get("origin")
    if origin:
        try:
            parsed = urlsplit(origin)
            same_host = parsed.netloc.lower() == request.headers.get("host", "").lower()
        except ValueError:
            same_host = False
        if not same_host or parsed.scheme not in {"http", "https"}:
            raise HTTPException(403, "请在 GroupChat 工作区中操作 Agent 安装")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "请在 GroupChat 工作区中操作 Agent 安装")


class InstallAgentBody(BaseModel):
    confirm: Literal[True]


@router.get("/agent-installers")
async def agent_installers(request: Request):
    _check_installer_origin(request)
    return request.app.state.agent_installers.snapshot()


@router.post("/agent-installers/{backend}/install")
async def install_agent(backend: str, body: InstallAgentBody, request: Request):
    _check_installer_origin(request)
    try:
        return await request.app.state.agent_installers.start(backend)
    except KeyError as exc:
        raise HTTPException(404, "unsupported agent backend") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/agent-installers/{backend}/cancel")
async def cancel_agent_install(backend: str, body: InstallAgentBody, request: Request):
    _check_installer_origin(request)
    try:
        return await request.app.state.agent_installers.cancel(backend)
    except KeyError as exc:
        raise HTTPException(404, "unknown installation job") from exc


@router.get("/settings")
async def settings(request: Request):
    return request.app.state.settings.to_dict()


@router.put("/settings")
async def update_settings(body: dict, request: Request):
    try:
        return request.app.state.settings.update(body)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


class SetupBody(BaseModel):
    description: str = Field(min_length=1, max_length=12000)
    project_dir: str | None = None
    preparer_id: str | None = None
    idempotency_key: str | None = Field(None, max_length=200)
    coordinator_enabled: bool = True


@router.post("/channel-setups")
async def create_setup(body: SetupBody, request: Request):
    try:
        return await request.app.state.setups.create(**body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/channel-setups")
async def list_setups(request: Request):
    return {"jobs": request.app.state.setups.list_jobs()}


@router.get("/channel-setups/{job_id}")
async def get_setup(job_id: str, request: Request):
    job = request.app.state.setups.get(job_id)
    if job is None:
        raise HTTPException(404, "unknown setup job")
    return job


@router.post("/channel-setups/{job_id}/{action}")
async def setup_action(job_id: str, action: str, request: Request):
    if action not in ("retry", "cancel"):
        raise HTTPException(404, "unknown action")
    try:
        return await getattr(request.app.state.setups, action)(job_id)
    except KeyError as exc:
        raise HTTPException(404, "unknown setup job") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/backend-models/{backend}")
async def backend_models(backend: str, request: Request):
    """Models a member on this backend can pick: the CLI's own plus the project catalog."""
    from ..agents.models import list_cli_models
    from ..settings import BACKENDS

    if backend not in BACKENDS:
        raise HTTPException(404, "unsupported backend")
    cli, error = await list_cli_models(backend, request.app.state.installations.get(backend))
    catalog = [m.to_dict() for m in request.app.state.config.models_for(backend)]
    return {"backend": backend, "cli": cli, "catalog": catalog, "error": error}


class IdentityDraftBody(BaseModel):
    description: str = Field(min_length=1, max_length=12000)
    members: list[str | dict] = Field(default_factory=list)
    project_dir: str | None = None
    preparer_id: str | None = None
    coordinator_enabled: bool = True
    coordinator_name: str = ""


class IdentityChatBody(BaseModel):
    message: str = Field(min_length=1, max_length=12000)
    members: list[str | dict] = Field(default_factory=list)
    project_dir: str | None = None
    preparer_id: str | None = None
    history: list[dict] = Field(default_factory=list)
    draft: dict = Field(default_factory=dict)
    coordinator_enabled: bool = True
    coordinator_name: str = ""


@router.post("/identity-drafts")
async def create_identity_draft(body: IdentityDraftBody, request: Request):
    """Draft member identities from a one-sentence goal; nothing is persisted."""
    try:
        return await request.app.state.identity_drafts.draft(
            body.description, body.members, project_dir=body.project_dir, preparer_id=body.preparer_id,
            coordinator_enabled=body.coordinator_enabled, coordinator_name=body.coordinator_name,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        # The preparer failed or asked for interaction; the user can fill in manually.
        raise HTTPException(502, str(exc)) from exc


@router.post("/identity-drafts/chat")
async def chat_identity_draft(body: IdentityChatBody, request: Request):
    """Continue the editable, project-aware channel-preparation conversation."""
    try:
        return await request.app.state.identity_drafts.chat(
            body.message,
            body.members,
            project_dir=body.project_dir,
            preparer_id=body.preparer_id,
            history=body.history,
            draft=body.draft,
            coordinator_enabled=body.coordinator_enabled,
            coordinator_name=body.coordinator_name,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)) from exc


class InputBody(BaseModel):
    request_id: str | int
    result: dict
    turn_id: str | None = None


@router.post("/channels/{channel_id}/members/{name}/input")
async def respond_input(channel_id: str, name: str, body: InputBody, request: Request):
    registry = request.app.state.registry
    bridge = registry._bridges.get(channel_id)
    if bridge is None or bridge.roster.member(name) is None:
        raise HTTPException(404, "unknown running member")
    try:
        await bridge.respond_to_input(name, body.request_id, body.result, turn_id=body.turn_id)
    except (ValueError, KeyError) as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


@router.post("/channels/{channel_id}/members/{name}/cancel")
async def cancel_turn(channel_id: str, name: str, request: Request):
    bridge = request.app.state.registry._bridges.get(channel_id)
    if bridge is None or bridge.roster.member(name) is None:
        raise HTTPException(404, "unknown running member")
    cancelled = await bridge.cancel_member_turn(name)
    return {"ok": True, "cancelled": cancelled}


_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")


def _detect_local_ipv4s() -> list[tuple[str, str]]:
    """Return ordered (ip, kind) pairs for local LAN and Tailscale IPv4 endpoints."""
    found: list[str] = []

    def add(raw: str) -> None:
        raw = raw.strip()
        if not raw or raw in found:
            return
        try:
            addr = ipaddress.IPv4Address(raw)
        except ValueError:
            return
        if addr.is_loopback or addr.is_link_local or addr.is_unspecified or addr.is_multicast:
            return
        found.append(str(addr))

    # 1. Primary default-route LAN IP (cross-platform, sends no packets).
    for target in (("10.255.255.255", 1), ("8.8.8.8", 80)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(target)
            add(sock.getsockname()[0])
        except OSError:
            pass
        finally:
            sock.close()

    # 2. Interface enumeration on macOS/Linux (fast, avoids slow mDNS .local lookups).
    if os.name != "nt":
        for cmd in (["ifconfig"], ["ip", "-4", "addr"]):
            try:
                out = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=1.5)
            except Exception:
                continue
            for match in re.finditer(r"\binet\s+(\d+\.\d+\.\d+\.\d+)\b", out):
                add(match.group(1))
            break
    else:
        # Windows hostname resolution is local/fast and lists active NICs.
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                add(str(info[4][0]))
        except OSError:
            pass

    lan: list[tuple[str, str]] = []
    tailscale: list[tuple[str, str]] = []
    other: list[tuple[str, str]] = []
    for ip in found:
        addr = ipaddress.IPv4Address(ip)
        if addr in _CGNAT_NET:
            tailscale.append((ip, "tailscale"))
        elif addr.is_private:
            lan.append((ip, "lan"))
        else:
            other.append((ip, "other"))
    return lan + tailscale + other


@router.get("/mobile-access")
async def mobile_access(request: Request):
    """Return LAN / mobile connection URLs and bind status for QR code onboarding."""
    scope_server = request.scope.get("server") or ("", None)
    bind_host = (
        os.environ.get("GROUPCHAT_BIND_HOST")
        or (scope_server[0] if isinstance(scope_server[0], str) else "")
        or "127.0.0.1"
    )
    port_raw = os.environ.get("GROUPCHAT_BIND_PORT") or request.url.port or scope_server[1] or 8770
    try:
        port = int(port_raw)
    except (TypeError, ValueError):
        port = 8770

    req_host = (request.url.hostname or "").lower()
    lan_enabled = (
        bind_host not in {"127.0.0.1", "localhost", "::1"}
        or req_host not in {"", "127.0.0.1", "localhost", "::1"}
    )
    labels = {"lan": "局域网 Wi-Fi", "tailscale": "Tailscale 远程", "other": "网络地址"}
    detected = await asyncio.to_thread(_detect_local_ipv4s)
    endpoints = [
        {
            "kind": kind,
            "label": labels.get(kind, "网络地址"),
            "ip": ip,
            "url": f"http://{ip}:{port}",
        }
        for ip, kind in detected
    ]
    if req_host not in {"", "127.0.0.1", "localhost", "::1"} and not any(e["ip"] == req_host for e in endpoints):
        endpoints.insert(0, {
            "kind": "current",
            "label": "当前访问地址",
            "ip": req_host,
            "url": f"{request.url.scheme or 'http'}://{req_host}:{port}",
        })
    recommended = endpoints[0]["url"] if endpoints else f"http://127.0.0.1:{port}"
    return {
        "bind_host": bind_host,
        "port": port,
        "lan_enabled": lan_enabled,
        "recommended_url": recommended,
        "endpoints": endpoints,
        "cli_command": f"groupchat --host 0.0.0.0 --port {port}",
        "hostname": socket.gethostname(),
    }
