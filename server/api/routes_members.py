"""Channel + member roster + lifecycle routes."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..agents.permissions import supported_tool_modes, supports_tool_permissions

router = APIRouter(tags=["channels"])


class CreateChannelBody(BaseModel):
    name: str
    project_dir: str
    members: list[str | dict] = Field(default_factory=list)
    notice: str = ""
    background: str = ""
    agent_wakeup_enabled: bool = True
    coordinator_name: str = ""
    files: list[dict] = Field(default_factory=list)
    folders: list[str] = Field(default_factory=list)


class AddMemberBody(BaseModel):
    name: str
    agent_name: str | None = None
    backend: str | None = None
    installation_id: str | None = None
    display_name: str | None = None
    role: str | None = None
    background: str | None = None
    responsibility: str | None = None
    model: str | None = None
    avatar: str | None = None
    tool_permissions: dict[str, str] | None = None


class SetNoticeBody(BaseModel):
    notice: str


class CreateAgentBody(BaseModel):
    name: str
    backend: str = "adapter"  # "codex" | "claude" | "adapter"
    display_name: str = ""
    avatar: str = "🤖"
    role: str = ""
    responsibility: str = ""  # 职责范围（用于主动巡查）
    model: str = ""  # 模型绑定（catalog:<id> 为项目池，harness:<id> 为 harness 模型；留空=默认）
    command: str = ""  # for adapter backends
    env: dict[str, str] = {}
    background: str = ""
    installation_id: str = ""


@router.get("/channels")
async def list_channels(request: Request):
    return {"channels": request.app.state.registry.list_channels(), "capabilities": {"member_tool_permissions": True}}


@router.post("/channels")
async def create_channel(body: CreateChannelBody, request: Request):
    registry = request.app.state.registry
    if not body.name.strip():
        raise HTTPException(400, "name is required")
    if not body.project_dir.strip():
        raise HTTPException(400, "project_dir is required")
    try:
        spec = await registry.create_channel(body.name.strip(), Path(body.project_dir), body.members,
                                             body.notice, background=body.background,
                                             agent_wakeup_enabled=body.agent_wakeup_enabled,
                                             files=body.files, folders=body.folders,
                                             coordinator_name=body.coordinator_name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return registry.channel_info(spec.id)


@router.put("/channels/{channel_id}/profile")
async def update_profile(channel_id: str, body: dict, request: Request):
    try:
        ok = await request.app.state.registry.update_profile(channel_id, body)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    if not ok:
        raise HTTPException(404, "unknown channel")
    return request.app.state.registry.channel_info(channel_id)


@router.delete("/channels/{channel_id}")
async def delete_channel(channel_id: str, request: Request):
    registry = request.app.state.registry
    ok = await registry.delete_channel(channel_id)
    if not ok:
        raise HTTPException(404, f"unknown channel {channel_id}")
    return {"ok": True, "id": channel_id}


@router.get("/channels/{channel_id}/info")
async def channel_info(channel_id: str, request: Request):
    registry = request.app.state.registry
    info = registry.channel_info(channel_id)
    if info is None:
        raise HTTPException(404, f"unknown channel {channel_id}")
    return info


@router.get("/channels/{channel_id}/members")
async def list_members(channel_id: str, request: Request):
    registry = request.app.state.registry
    roster = registry.roster(channel_id)
    if roster is None:
        raise HTTPException(404, f"unknown channel {channel_id}")
    bridge = await registry.get_or_create_bridge(channel_id)
    out = []
    for m in roster.members:
        status = await bridge.member_status(m.name) if m.kind == "external_cli" else "online"
        health = bridge.member_health(m.name) if m.kind == "external_cli" else {"state": "online", "detail": "", "updated_at": 0}
        out.append(
            {
                "name": m.name,
                "kind": m.kind,
                "display_name": m.display_name,
                "avatar": m.avatar,
                "backend": m.backend,
                "status": status,
                "runtime_state": health.get("state", status),
                "runtime_detail": health.get("detail", ""),
                "runtime_updated_at": health.get("updated_at", 0),
                "id": m.member_id or m.name,
                "role": m.role,
                "background": m.background,
                "responsibility": m.responsibility,
                "model": m.model,
                "installation_id": m.installation_id,
                **({
                    "tool_permissions": m.tool_permissions.to_dict(),
                    "tool_permissions_supported": supports_tool_permissions(m.backend, m.command),
                    "tool_permission_modes": list(supported_tool_modes(m.backend, m.command)),
                } if m.kind == "external_cli" else {}),
                "restoration_mode": getattr(bridge.driver, "restoration_mode", lambda n: "native")(m.name),
            }
        )
    return {"channel_id": channel_id, "members": out}


@router.post("/channels/{channel_id}/members")
async def add_member(channel_id: str, body: AddMemberBody, request: Request):
    registry = request.app.state.registry
    value = body.model_dump(exclude_none=True)
    try:
        ok = await registry.add_member(channel_id, body.name if set(value) == {"name"} else value)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not ok:
        raise HTTPException(400, f"cannot add member {body.name} (unknown agent or already present)")
    return {"ok": True, "name": body.name}


@router.put("/channels/{channel_id}/members/{name}")
async def update_member(channel_id: str, name: str, body: dict, request: Request):
    try:
        ok = await request.app.state.registry.update_member(channel_id, name, body)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    if not ok:
        raise HTTPException(404, "unknown channel member")
    return {"ok": True}


@router.delete("/channels/{channel_id}/members/{name}")
async def remove_member(channel_id: str, name: str, request: Request):
    registry = request.app.state.registry
    try:
        ok = await registry.remove_member(channel_id, name)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    if not ok:
        raise HTTPException(404, f"member {name} not in channel {channel_id}")
    return {"ok": True, "name": name}


@router.get("/channels/{channel_id}/notice")
async def get_notice(channel_id: str, request: Request):
    registry = request.app.state.registry
    info = registry.channel_info(channel_id)
    if info is None:
        raise HTTPException(404, f"unknown channel {channel_id}")
    return {"notice": info.get("notice", "")}


@router.put("/channels/{channel_id}/notice")
async def set_notice(channel_id: str, body: SetNoticeBody, request: Request):
    registry = request.app.state.registry
    ok = await registry.set_notice(channel_id, body.notice)
    if not ok:
        raise HTTPException(404, f"unknown channel {channel_id}")
    return {"ok": True, "notice": body.notice}


@router.get("/channels/{channel_id}/notice/proposals")
async def list_proposals(channel_id: str, request: Request):
    """List pending notice-change proposals from agents."""
    registry = request.app.state.registry
    bridge = await registry.get_or_create_bridge(channel_id)
    if bridge is None:
        raise HTTPException(404, f"unknown channel {channel_id}")
    return {"proposals": bridge.get_proposals()}


@router.post("/channels/{channel_id}/notice/proposals/{pid}/approve")
async def approve_proposal(channel_id: str, pid: str, request: Request):
    registry = request.app.state.registry
    bridge = await registry.get_or_create_bridge(channel_id)
    if bridge is None:
        raise HTTPException(404, f"unknown channel {channel_id}")
    prop = await bridge.approve_proposal(pid)
    if prop is None:
        raise HTTPException(404, f"unknown or already-resolved proposal {pid}")
    # apply the proposed notice text
    await registry.set_notice(channel_id, prop["text"])
    return {"ok": True, "proposal": prop}


@router.post("/channels/{channel_id}/notice/proposals/{pid}/reject")
async def reject_proposal(channel_id: str, pid: str, request: Request):
    registry = request.app.state.registry
    bridge = await registry.get_or_create_bridge(channel_id)
    if bridge is None:
        raise HTTPException(404, f"unknown channel {channel_id}")
    prop = await bridge.reject_proposal(pid)
    if prop is None:
        raise HTTPException(404, f"unknown or already-resolved proposal {pid}")
    return {"ok": True, "proposal": prop}


@router.get("/agents")
async def list_agents(request: Request):
    """Return the global agent catalog (for the new-channel member picker)."""
    config = request.app.state.config
    return {
        "agents": [
            {
                "name": a.name,
                "backend": a.backend,
                "display_name": a.display_name,
                "avatar": a.avatar,
                "role": a.role,
                "responsibility": a.responsibility,
                "model": a.model,
                "command": a.command,
                "env": a.env,
                "background": a.background,
                "installation_id": a.installation_id,
            }
            for a in config.agents
        ]
    }


@router.post("/agents")
async def create_agent(body: CreateAgentBody, request: Request):
    """Create a custom agent in the catalog (persisted to agents.state.yaml)."""
    config = request.app.state.config
    import re
    name = body.name.strip()
    if not name or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_-]*$", name):
        raise HTTPException(400, "name must be [A-Za-z0-9][A-Za-z0-9_-]*")
    from ..settings import BACKENDS
    if body.backend not in (*BACKENDS, "adapter"):
        raise HTTPException(400, "unsupported agent backend")
    if config.agent(name) is not None:
        raise HTTPException(409, f"agent {name} already exists")
    from ..config import AgentSpec
    spec = AgentSpec(
        name=name,
        backend=body.backend,
        display_name=body.display_name.strip() or name,
        avatar=body.avatar or "🤖",
        role=body.role.strip(),
        responsibility=body.responsibility.strip(),
        model=body.model.strip(),
        command=body.command.strip(),
        env=body.env or {},
        background=body.background,
        installation_id=body.installation_id,
    )
    config.upsert_agent(spec)
    return {
        "name": spec.name,
        "backend": spec.backend,
        "display_name": spec.display_name,
        "avatar": spec.avatar,
        "role": spec.role,
        "responsibility": spec.responsibility,
        "model": spec.model,
        "command": spec.command,
        "env": spec.env,
    }


@router.delete("/agents/{name}")
async def delete_agent(name: str, request: Request):
    """Remove a custom agent from the catalog.

    Also removes it from any channel's agent list so dangling references
    don't linger. Base agents (from members.yaml) can be removed at runtime
    too (they'll reappear on restart from the base config).
    """
    config = request.app.state.config
    # remove from all channels
    for c in config.channels:
        if name in c.agent_names:
            config.remove_member(c.id, name)
    ok = config.remove_agent(name)
    if not ok:
        raise HTTPException(404, f"unknown agent {name}")
    return {"ok": True, "name": name}


@router.post("/channels/{channel_id}/members/{name}/spawn")
async def spawn_member(channel_id: str, name: str, request: Request):
    registry = request.app.state.registry
    bridge = await registry.get_or_create_bridge(channel_id)
    if bridge is None:
        raise HTTPException(404, f"unknown channel {channel_id}")
    await bridge.spawn_member(name)
    return {"ok": True, "name": name}


@router.post("/channels/{channel_id}/members/{name}/shutdown")
async def shutdown_member(channel_id: str, name: str, request: Request):
    registry = request.app.state.registry
    bridge = await registry.get_or_create_bridge(channel_id)
    if bridge is None:
        raise HTTPException(404, f"unknown channel {channel_id}")
    await bridge.shutdown_member(name)
    return {"ok": True, "name": name}
