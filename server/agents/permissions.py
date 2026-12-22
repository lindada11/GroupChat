"""Channel-member tool/execution permission rules across ACP and CLI backends."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

ToolMode = Literal["allow", "default", "ask", "deny"]
ACP_BACKENDS = ("jiuwenswarm", "cursor", "kimi", "agy")
NATIVE_PERMISSION_BACKENDS = ("codex", "claude", "pi")
_TOOL_MODES: tuple[ToolMode, ...] = ("allow", "default", "ask", "deny")
_NON_ACP_MODES: tuple[ToolMode, ...] = ("allow", "default", "deny")


def uses_acp(backend: str, command: str = "") -> bool:
    return backend in ACP_BACKENDS or (backend == "adapter" and "jiuwenswarm-acp" in str(command))


def supports_tool_permissions(backend: str, command: str = "") -> bool:
    return uses_acp(backend, command) or backend in NATIVE_PERMISSION_BACKENDS


def supported_tool_modes(backend: str, command: str = "") -> tuple[ToolMode, ...]:
    if uses_acp(backend, command):
        return _TOOL_MODES
    if backend in NATIVE_PERMISSION_BACKENDS:
        return _NON_ACP_MODES
    return ()


@dataclass(frozen=True)
class ToolPermissions:
    command: ToolMode = "default"
    other: ToolMode = "default"

    @classmethod
    def from_dict(cls, value: dict) -> ToolPermissions:
        if not isinstance(value, dict) or set(value) - {"command", "other"}:
            raise ValueError("工具权限只支持命令执行和其他工具两项设置")
        if any(mode not in _TOOL_MODES for mode in value.values()):
            raise ValueError("工具权限必须为 allow、default、ask 或 deny")
        return cls(**value)

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def configured(self) -> bool:
        return self.command != "default" or self.other != "default"

    def validate_for(self, backend: str, command: str = "") -> None:
        if not self.configured:
            return
        if not supports_tool_permissions(backend, command):
            raise ValueError("该运行方式未接入群聊的权限设置")
        allowed = supported_tool_modes(backend, command)
        if self.command not in allowed or self.other not in allowed:
            raise ValueError("该运行方式为非交互模式，不支持「每次询问」，请选择自动执行、默认或禁止")

    def category_for(self, tool: dict) -> Literal["command", "other"]:
        name = str(tool.get("name") or "").casefold()
        for field in ("args", "rawInput"):
            args = tool.get(field)
            if isinstance(args, dict) and ({"CommandLine", "command", "cmd"} & args.keys()):
                return "command"
        if tool.get("kind") == "execute" or name in {"bash", "shell", "run_command", "run_terminal_command", "exec_command", "terminal"}:
            return "command"
        return "other"
