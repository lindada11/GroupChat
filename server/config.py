"""Config: agent catalog + channel definitions.

A channel is one project window (like a Claude Code multi-window): it binds a
project directory, a subset of the agent catalog, and owns independent agent
context.  Agents are defined once in the catalog and instantiated per
channel — so @codex in channel A and @codex in channel B have separate
sessions and run in different project directories.

Dynamic channels (created at runtime via the UI) are persisted to
``config/channels.state.yaml`` so they survive restarts; the base
``members.yaml`` is never rewritten.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .agents.permissions import ToolPermissions
from .settings import application_home
from .channel_storage import channel_group_dir, legacy_channel_group_dir, migrate_channel_group_dir

_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def split_model_binding(value: str | None) -> tuple[str, str]:
    """Return ``(source, model_id)`` for a persisted model selection.

    New UI selections carry their source explicitly so a project-pool model
    cannot be confused with a same-named model supplied by the harness. Bare
    ids remain a ``legacy`` binding for backwards compatibility; the config
    resolver may still match those against the project catalog.
    """
    raw = str(value or "").strip()
    if raw.startswith("catalog:"):
        return "catalog", raw[len("catalog:"):]
    if raw.startswith("harness:"):
        return "harness", raw[len("harness:"):]
    return "legacy", raw


def _default_role_for_backend(backend: str) -> str:
    """Default team-member role when none is configured.

    The agents in this group chat are framed as *team members*, not command
    tools — so a codex-backed agent defaults to an engineering role, a
    claude-backed one to a senior-engineer role, etc. Overridable per-agent
    via ``role:`` in members.yaml.
    """
    b = (backend or "").lower()
    if b == "codex":
        return "工程师（代码与执行）"
    if b == "claude":
        return "资深工程师（架构与实现）"
    if b == "adapter":
        return "团队协作者"
    return "团队成员"


@dataclass
class AgentSpec:
    """Global agent definition (the catalog)."""

    name: str
    backend: str  # "codex" | "claude" | "adapter"
    display_name: str
    avatar: str = "🤖"
    command: str = ""  # for adapter backends
    role: str = ""  # 团队成员角色/身份（e.g. "资深工程师", "产品经理"）
    responsibility: str = ""  # 职责范围（e.g. "代码审查、架构问题、安全漏洞"）
    model: str = ""  # 模型绑定（catalog:<id> 为项目池，harness:<id> 为 harness 模型；留空=默认）
    env: dict[str, str] = field(default_factory=dict)
    background: str = ""
    installation_id: str = ""

    def to_member_spec(self) -> "MemberSpec":
        role = self.role or _default_role_for_backend(self.backend)
        return MemberSpec(
            name=self.name,
            kind="external_cli",
            display_name=self.display_name,
            avatar=self.avatar,
            backend=self.backend,
            command=self.command,
            role=role,
            responsibility=self.responsibility,
            model=self.model,
            env=dict(self.env),
            background=self.background,
            installation_id=self.installation_id,
        )


@dataclass
class HumanSpec:
    name: str
    display_name: str
    avatar: str = "🙂"

    def to_member_spec(self) -> "MemberSpec":
        return MemberSpec(
            name=self.name,
            kind="human",
            display_name=self.display_name,
            avatar=self.avatar,
        )


@dataclass
class MemberSpec:
    """A concrete member of a channel (an agent instance or a human)."""

    name: str
    kind: str  # "external_cli" | "human"
    display_name: str
    avatar: str = "🤖"
    backend: str = ""
    command: str = ""
    role: str = ""  # 团队成员角色/身份
    responsibility: str = ""  # 职责范围（用于主动巡查）
    model: str = ""  # 模型绑定（catalog:<id> 为项目池，harness:<id> 为 harness 模型；留空=默认）
    env: dict[str, str] = field(default_factory=dict)
    background: str = ""
    installation_id: str = ""
    member_id: str = ""
    tool_permissions: ToolPermissions = field(default_factory=ToolPermissions)


@dataclass
class ModelSpec:
    """A model entry in the global model catalog.

    ``backend`` tags which harness consumes this model (codex / claude / pi /
    kimi). Each harness has its own model name space and launch/configuration
    mechanism, so the catalog filters by backend when the UI offers model
    choices for an agent.

    ``base_url`` and ``api_key`` are the endpoint + credential for the model's
    API. They are injected per-CLI at drive time:
    - codex: a custom ``model_provider`` is declared via ``-c`` overrides, with
      ``env_key`` pointing at a well-known env var that carries the key.
    - claude: ``ANTHROPIC_BASE_URL`` + ``ANTHROPIC_AUTH_TOKEN`` env vars.
    - pi: an isolated ``models.json`` under a temporary ``--agent-dir``.
    - kimi: an isolated ``KIMI_CODE_HOME`` with an OpenAI-compatible provider.
    """

    id: str  # 传给 CLI 的模型名（codex -m 值 / claude --model 值）
    backend: str  # "codex" | "claude" | "pi" | "kimi"
    label: str = ""  # UI 显示名
    base_url: str = ""  # API endpoint
    api_key: str = ""  # API key

    def to_dict(self, *, mask_key: bool = True) -> dict:
        d = {"id": self.id, "backend": self.backend, "label": self.label or self.id,
             "base_url": self.base_url}
        if mask_key and self.api_key:
            d["api_key"] = self.api_key[:3] + "••••" + self.api_key[-4:]
            d["has_key"] = True
        else:
            d["api_key"] = self.api_key
            d["has_key"] = bool(self.api_key)
        return d


@dataclass
class ChannelSpec:
    """A channel = one project window with its own agents + project dir."""

    id: str
    name: str
    project_dir: Path
    agent_names: list[str]  # subset of the catalog
    human_name: str = "you"
    notice: str = ""  # 群公告（持久化到本频道的 group_dir/notice.md）
    background: str = ""
    # Event-driven proactive wake-up. Empty list means all channel agents.
    proactive_enabled: bool = False
    proactive_agents: list[str] = field(default_factory=list)
    # 0 means wake on human messages only; positive values enable periodic scans.
    proactive_interval_minutes: int = 0
    member_configs: list[dict] = field(default_factory=list)
    agent_wakeup_enabled: bool = True
    coordinator_name: str = ""

    @property
    def group_dir(self) -> Path:
        """The channel-scoped group meta dir under the shared project.

        ``project_dir`` is the agents' shared code cwd and may be reused by
        several channels. Everything that belongs to one chat therefore
        lives below its stable channel id.
        """
        return channel_group_dir(self.project_dir, self.id)

    @property
    def files_dir(self) -> Path:
        return self.group_dir / "files"

    @property
    def transcript_dir(self) -> Path:
        """Per-day markdown chat transcript for this channel.

        Layout: ``.groupchat/channels/.<channel_id>/transcript/``.

        One file per local day (``YYYY-MM-DD.md``), append-only. This is the
        canonical chat history — the server reads it back for the history API,
        and agents (whose cwd is the project dir) read it directly with
        ``cat``/``tail``/``ls`` to see what's been said in the group.
        """
        return self.group_dir / "transcript"

    @property
    def notice_path(self) -> Path:
        return self.group_dir / "notice.md"


@dataclass
class ChannelRoster:
    """Per-channel roster: the members + project dir + channel identity."""

    channel_id: str
    channel_name: str
    project_dir: Path
    members: list[MemberSpec]
    notice: str = ""
    background: str = ""
    coordinator_name: str = ""

    @property
    def agent_members(self) -> list[MemberSpec]:
        return [m for m in self.members if m.kind == "external_cli"]

    @property
    def primary_agent_name(self) -> str:
        agents = self.agent_members
        if any(member.name == self.coordinator_name for member in agents):
            return self.coordinator_name
        return agents[0].name if agents else ""

    def member(self, name: str) -> MemberSpec | None:
        for m in self.members:
            if m.name == name:
                return m
        return None


@dataclass
class Config:
    agents: list[AgentSpec]  # catalog
    humans: list[HumanSpec]
    channels: list[ChannelSpec]
    data_dir: Path
    models: list[ModelSpec] = field(default_factory=list)  # model catalog

    def agent(self, name: str) -> AgentSpec | None:
        for a in self.agents:
            if a.name == name:
                return a
        return None

    def human(self, name: str) -> HumanSpec | None:
        for h in self.humans:
            if h.name == name:
                return h
        return None

    def roster_for(self, channel: ChannelSpec) -> ChannelRoster:
        members: list[MemberSpec] = []
        overrides = {item["name"]: item for item in channel.member_configs}
        for aname in channel.agent_names:
            local = overrides.get(aname, {})
            a = self.agent(local.get("agent_name") or aname)
            if a is None and not local.get("backend"):
                continue
            member = a.to_member_spec() if a else AgentSpec(aname, local["backend"], aname).to_member_spec()
            for key in ("name", "backend", "display_name", "avatar", "role", "background", "responsibility", "model", "installation_id"):
                if key in local:
                    setattr(member, key, local[key])
            member.member_id = local.get("id", aname)
            member.tool_permissions = ToolPermissions.from_dict(local.get("tool_permissions", {}))
            members.append(member)
        h = self.human(channel.human_name) or HumanSpec(name="you", display_name="你")
        members.append(h.to_member_spec())
        return ChannelRoster(
            channel_id=channel.id,
            channel_name=channel.name,
            project_dir=channel.project_dir,
            members=members,
            notice=channel.notice,
            background=channel.background,
            coordinator_name=channel.coordinator_name if any(m.kind == "external_cli" and m.name == channel.coordinator_name for m in members) else "",
        )

    # --- dynamic channel/member management ---
    def channel(self, channel_id: str) -> ChannelSpec | None:
        for c in self.channels:
            if c.id == channel_id:
                return c
        return None

    def upsert_agent(self, spec: AgentSpec) -> None:
        """Insert or replace an agent in the catalog; persist dynamic agents.

        Custom agents (created at runtime via the UI) are saved to
        ``config/agents.state.yaml`` so they survive restarts; the base
        ``members.yaml`` is never rewritten.
        """
        for i, a in enumerate(self.agents):
            if a.name == spec.name:
                self.agents[i] = spec
                break
        else:
            self.agents.append(spec)
        self._save_agents_state()

    def remove_agent(self, name: str) -> bool:
        for i, a in enumerate(self.agents):
            if a.name == name:
                self.agents.pop(i)
                self._save_agents_state()
                return True
        return False

    # --- model catalog management ---
    def model(self, model_id: str, backend: str) -> ModelSpec | None:
        for m in self.models:
            if m.id == model_id and m.backend == backend:
                return m
        return None

    def model_for_binding(self, binding: str, backend: str) -> ModelSpec | None:
        """Resolve only project-pool bindings; harness bindings use its own API."""
        source, model_id = split_model_binding(binding)
        if source == "harness" or not model_id:
            return None
        return self.model(model_id, backend)

    def models_for(self, backend: str) -> list[ModelSpec]:
        return [m for m in self.models if m.backend == backend]

    def upsert_model(self, spec: ModelSpec) -> None:
        for i, m in enumerate(self.models):
            if m.id == spec.id and m.backend == spec.backend:
                self.models[i] = spec
                break
        else:
            self.models.append(spec)
        self._save_models_state()

    def remove_model(self, model_id: str, backend: str) -> bool:
        for i, m in enumerate(self.models):
            if m.id == model_id and m.backend == backend:
                self.models.pop(i)
                self._save_models_state()
                return True
        return False

    def upsert_channel(self, spec: ChannelSpec) -> None:
        """Insert or replace a channel by id; persist dynamic channels."""
        for i, c in enumerate(self.channels):
            if c.id == spec.id:
                self.channels[i] = spec
                break
        else:
            self.channels.append(spec)
        self._deleted_channel_ids.discard(spec.id)
        self._save_state()

    def remove_channel(self, channel_id: str) -> bool:
        for i, c in enumerate(self.channels):
            if c.id == channel_id:
                self.channels.pop(i)
                self._deleted_channel_ids.add(channel_id)
                self._save_state()
                return True
        return False

    def add_member(self, channel_id: str, agent_name: str) -> bool:
        c = self.channel(channel_id)
        if c is None or agent_name in c.agent_names:
            return False
        if self.agent(agent_name) is None:
            return False
        c.agent_names.append(agent_name)
        self._save_state()
        return True

    def remove_member(self, channel_id: str, agent_name: str) -> bool:
        c = self.channel(channel_id)
        if c is None or agent_name not in c.agent_names:
            return False
        c.agent_names.remove(agent_name)
        c.member_configs = [m for m in c.member_configs if m["name"] != agent_name]
        if c.coordinator_name == agent_name:
            c.coordinator_name = ""
        self._save_state()
        return True

    def set_channel_notice(self, channel_id: str, notice: str) -> bool:
        c = self.channel(channel_id)
        if c is None:
            return False
        c.notice = notice
        # also persist to this channel's scoped notice.md so agents read it
        try:
            migrate_channel_group_dir(c.project_dir, c.id)
            c.group_dir.mkdir(parents=True, exist_ok=True)
            c.notice_path.write_text(notice, encoding="utf-8")
        except Exception:
            pass
        self._save_state()
        return True

    _state_path: Path | None = None
    _deleted_channel_ids: set[str] = field(default_factory=set, repr=False)

    def _save_state(self) -> None:
        """Persist live overrides and deletion markers without rewriting base YAML."""
        if self._state_path is None:
            return
        data = {
            "deleted_channels": sorted(self._deleted_channel_ids),
            "channels": [
                {
                    "id": c.id,
                    "name": c.name,
                    "project_dir": str(c.project_dir),
                    "agents": list(c.agent_names),
                    "human": c.human_name,
                    "notice": c.notice,
                    "background": c.background,
                    "proactive_enabled": c.proactive_enabled,
                    "proactive_agents": list(c.proactive_agents),
                    "proactive_interval_minutes": c.proactive_interval_minutes,
                    "agent_wakeup_enabled": c.agent_wakeup_enabled,
                    "coordinator_name": c.coordinator_name,
                    "member_configs": c.member_configs,
                }
                for c in self.channels
            ]
        }
        tmp = self._state_path.with_suffix(".yaml.tmp")
        tmp.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
        tmp.replace(self._state_path)

    def _save_agents_state(self) -> None:
        """Persist custom agents to config/agents.state.yaml.

        Only agents not present in the base members.yaml are written, so the
        base config stays the source of truth for seed agents.
        """
        if self._state_path is None:
            return
        base_names = _load_base_agent_names(self._state_path.parent / "members.yaml")
        dyn = [
            {
                "name": a.name,
                "backend": a.backend,
                "display_name": a.display_name,
                "avatar": a.avatar,
                "command": a.command,
                "role": a.role,
                "responsibility": a.responsibility,
                "model": a.model,
                "env": a.env,
                "background": a.background,
                "installation_id": a.installation_id,
            }
            for a in self.agents
            if a.name not in base_names
        ]
        try:
            self._state_path.parent.joinpath("agents.state.yaml").write_text(
                yaml.safe_dump({"agents": dyn}, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _save_models_state(self) -> None:
        """Persist custom models to config/models.state.yaml.

        Only models not present in the base models.yaml are written, so the
        base config stays the source of truth for seed models.
        """
        if self._state_path is None:
            return
        base_keys = _load_base_model_keys(self._state_path.parent / "models.yaml")
        dyn = [
            {"id": m.id, "backend": m.backend, "label": m.label,
             "base_url": m.base_url, "api_key": m.api_key}
            for m in self.models
            if (m.id, m.backend) not in base_keys
        ]
        try:
            self._state_path.parent.joinpath("models.state.yaml").write_text(
                yaml.safe_dump({"models": dyn}, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
        except Exception:
            pass


def _expand_env(value: Any) -> Any:
    if isinstance(value, str):
        def repl(m: re.Match[str]) -> str:
            name, default = m.group(1), m.group(2)
            return os.environ.get(name, default if default is not None else m.group(0))

        return _ENV_REF.sub(repl, value)
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    return value


def default_config_path() -> Path:
    # Frozen desktop builds always use the user's application home (~/.groupchat).
    if getattr(sys, "frozen", False):
        return application_home() / "config" / "members.yaml"
    # Existing source checkouts may already contain a private roster. An
    # explicit application home always selects an independent workspace.
    checkout = Path(__file__).resolve().parent.parent
    legacy = checkout / "config" / "members.yaml"
    if not os.environ.get("GROUPCHAT_HOME") and (checkout / "pyproject.toml").is_file() and legacy.is_file():
        return legacy
    return application_home() / "config" / "members.yaml"


def _initialize_config(path: Path) -> None:
    """Create a portable roster on first launch, without vendor credentials."""
    application_home().mkdir(mode=0o700, parents=True, exist_ok=True)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    agents = {
        "codex": "Codex",
        "claude": "Claude Code",
        "jiuwenswarm": "JiuwenSwarm",
        "cursor": "Cursor Agent",
        "kimi": "Kimi Code",
        "agy": "Antigravity CLI",
        "pi": "Pi",
    }
    initial = {
        "agents": [{"name": backend, "backend": backend, "display_name": label}
                   for backend, label in agents.items()],
        "humans": [{"name": "you", "display_name": "你"}],
        "channels": [],
    }
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        yaml.safe_dump(initial, file, allow_unicode=True, sort_keys=False)
    try:
        # Publish a complete file and preserve a concurrently created roster.
        os.link(temporary, path)
    except FileExistsError:
        pass
    except OSError:
        if not path.exists():
            temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _load_base_channel_ids(base_path: Path) -> set[str]:
    """Return the set of channel ids declared in the base members.yaml."""
    try:
        raw = yaml.safe_load(base_path.read_text(encoding="utf-8"))
    except Exception:
        return set()
    return {c["id"] for c in (raw.get("channels") or []) if "id" in c}


def _load_base_agent_names(base_path: Path) -> set[str]:
    """Return the set of agent names declared in the base members.yaml."""
    try:
        raw = yaml.safe_load(base_path.read_text(encoding="utf-8"))
    except Exception:
        return set()
    return {a["name"] for a in (raw.get("agents") or []) if "name" in a}


def _load_base_model_keys(base_path: Path) -> set[tuple[str, str]]:
    """Return the set of (id, backend) model keys in the base models.yaml."""
    try:
        raw = yaml.safe_load(base_path.read_text(encoding="utf-8"))
    except Exception:
        return set()
    return {(m["id"], m["backend"]) for m in (raw.get("models") or []) if "id" in m and "backend" in m}


def load_config(path: Path | None = None) -> Config:
    configured = os.environ.get("GROUPCHAT_CONFIG")
    if path is None and not configured:
        path = default_config_path()
        if not path.exists():
            _initialize_config(path)
    else:
        path = Path(path or configured).expanduser().resolve()
    raw = _expand_env(yaml.safe_load(path.read_text(encoding="utf-8")) or {})

    agents: list[AgentSpec] = []
    for a in raw.get("agents", []):
        agents.append(
            AgentSpec(
                name=a["name"],
                backend=a.get("backend", ""),
                display_name=a.get("display_name", a["name"]),
                avatar=a.get("avatar", "🤖"),
                command=a.get("command", ""),
                role=a.get("role", ""),
                responsibility=a.get("responsibility", ""),
                model=a.get("model", ""),
                env=a.get("env", {}),
                background=a.get("background", ""),
                installation_id=a.get("installation_id", ""),
            )
        )
    humans: list[HumanSpec] = []
    for h in raw.get("humans", []):
        humans.append(
            HumanSpec(
                name=h["name"],
                display_name=h.get("display_name", h["name"]),
                avatar=h.get("avatar", "🙂"),
            )
        )

    channels: list[ChannelSpec] = []
    seen_ids: set[str] = set()
    for c in raw.get("channels", []):
        spec = _channel_spec_from_dict(c, agents)
        channels.append(spec)
        seen_ids.add(spec.id)

    # Legacy files contain only dynamic channels. New files also override seed
    # channels and retain explicit deletion markers across unrelated saves.
    state_path = path.parent / "channels.state.yaml"
    deleted_channel_ids: set[str] = set()
    if state_path.exists():
        try:
            state = yaml.safe_load(state_path.read_text(encoding="utf-8")) or {}
            deleted_channel_ids = set(state.get("deleted_channels", []))
            by_id = {c.id: c for c in channels}
            for c in state.get("channels", []):
                spec = _channel_spec_from_dict(c, agents)
                by_id[spec.id] = spec
            channels = [c for cid, c in by_id.items() if cid not in deleted_channel_ids]
        except Exception:
            pass

    # merge custom agents from agents.state.yaml (survive restarts)
    agents_state_path = path.parent / "agents.state.yaml"
    seen_agent_names = {a.name for a in agents}
    if agents_state_path.exists():
        try:
            astate = yaml.safe_load(agents_state_path.read_text(encoding="utf-8")) or {}
            for a in astate.get("agents", []):
                spec = AgentSpec(
                    name=a["name"],
                    backend=a.get("backend", ""),
                    display_name=a.get("display_name", a["name"]),
                    avatar=a.get("avatar", "🤖"),
                    command=a.get("command", ""),
                    role=a.get("role", ""),
                    responsibility=a.get("responsibility", ""),
                    model=a.get("model", ""),
                    env=a.get("env", {}),
                    background=a.get("background", ""),
                    installation_id=a.get("installation_id", ""),
                )
                if spec.name not in seen_agent_names:
                    agents.append(spec)
                    seen_agent_names.add(spec.name)
        except Exception:
            pass

    data_dir = Path(os.environ.get("GROUPCHAT_DATA_DIR") or raw.get("storage", {}).get("data_dir") or application_home() / "data").expanduser()

    # --- model catalog: base models.yaml + dynamic models.state.yaml ---
    models: list[ModelSpec] = []
    models_path = path.parent / "models.yaml"
    if models_path.exists():
        try:
            mraw = yaml.safe_load(models_path.read_text(encoding="utf-8")) or {}
            for m in mraw.get("models", []):
                models.append(ModelSpec(
                    id=m["id"], backend=m["backend"],
                    label=m.get("label", m["id"]),
                    base_url=m.get("base_url", ""),
                    api_key=m.get("api_key", ""),
                ))
        except Exception:
            pass
    models_state_path = path.parent / "models.state.yaml"
    seen_model_keys = {(m.id, m.backend) for m in models}
    if models_state_path.exists():
        try:
            mstate = yaml.safe_load(models_state_path.read_text(encoding="utf-8")) or {}
            for m in mstate.get("models", []):
                spec = ModelSpec(
                    id=m["id"], backend=m["backend"],
                    label=m.get("label", m["id"]),
                    base_url=m.get("base_url", ""),
                    api_key=m.get("api_key", ""),
                )
                if (spec.id, spec.backend) not in seen_model_keys:
                    models.append(spec)
                    seen_model_keys.add((spec.id, spec.backend))
        except Exception:
            pass

    cfg = Config(agents=agents, humans=humans, channels=channels, data_dir=data_dir, models=models)
    cfg._state_path = state_path  # type: ignore[attr-defined]
    cfg._deleted_channel_ids = deleted_channel_ids
    # load persisted notices from each channel's scoped notice.md where present
    for c in channels:
        if c.notice:
            continue
        try:
            notice = c.notice_path
            if not notice.exists():
                notice = legacy_channel_group_dir(c.project_dir, c.id) / "notice.md"
            if notice.exists():
                c.notice = notice.read_text(encoding="utf-8")
        except Exception:
            pass
    return cfg


def _channel_spec_from_dict(c: dict, agents: list[AgentSpec]) -> ChannelSpec:
    names = c.get("agents", [a.name for a in agents])
    coordinator = c.get("coordinator_name", "")
    return ChannelSpec(
        id=c["id"],
        name=c.get("name", c["id"]),
        project_dir=Path(c["project_dir"]).expanduser(),
        agent_names=names,
        human_name=c.get("human", "you"),
        notice=c.get("notice", ""),
        background=c.get("background", ""),
        proactive_enabled=bool(c.get("proactive_enabled", False)),
        proactive_agents=list(c.get("proactive_agents", [])),
        proactive_interval_minutes=int(c.get("proactive_interval_minutes", 0) or 0),
        member_configs=list(c.get("member_configs", [])),
        agent_wakeup_enabled=bool(c.get("agent_wakeup_enabled", True)),
        coordinator_name=coordinator if isinstance(coordinator, str) and coordinator in names else "",
    )


def make_channel_id(name: str) -> str:
    """Slugify a name into a stable channel id."""
    slug = re.sub(r"[^a-z0-9_-]", "-", name.lower()).strip("-")
    return slug or uuid.uuid4().hex[:8]
