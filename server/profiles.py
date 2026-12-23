"""Validation shared by manual configuration and generated channel blueprints."""
from __future__ import annotations

import re
from pathlib import PurePosixPath

from .agents.permissions import ToolPermissions
from .channel_storage import validated_relative_folder
from .config import Config
from .settings import BACKENDS

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
MEMBER_FIELDS = {"id", "name", "agent_name", "backend", "installation_id", "display_name", "avatar", "role", "background", "responsibility", "model", "tool_permissions"}


def normalize_members(config: Config, items: list[str | dict]) -> tuple[list[str], list[dict]]:
    """Resolve templates and validate unique channel-local names before any writes."""
    if len(items) > 20:
        raise ValueError("a channel supports at most 20 agent members")
    names: list[str] = []
    ids: set[str] = set()
    records: list[dict] = []
    for item in items:
        if isinstance(item, str):
            if config.agent(item) is None:
                raise ValueError(f"unknown agent template: {item}")
            record = {"name": item, "agent_name": item}
        elif isinstance(item, dict):
            if set(item) - MEMBER_FIELDS:
                raise ValueError("unknown member configuration field")
            record = dict(item)
        else:
            raise ValueError("members must be names or member objects")
        name = record.get("name", "")
        if not isinstance(name, str) or not _NAME.fullmatch(name) or name == "you":
            raise ValueError("member name must be unique ASCII letters, numbers, underscores or hyphens")
        if name in names:
            raise ValueError(f"duplicate member name: {name}")
        for key, value in record.items():
            if key == "tool_permissions":
                continue
            if not isinstance(value, str) or len(value) > (20000 if key == "background" else 4000):
                raise ValueError(f"invalid member field: {key}")
        template_name = record.get("agent_name") or name
        template = config.agent(template_name)
        if record.get("agent_name") and template is None:
            raise ValueError(f"unknown agent template: {template_name}")
        backend = record.get("backend") or (template.backend if template else "")
        if backend not in (*BACKENDS, "adapter"):
            raise ValueError(f"unsupported member backend: {backend}")
        if "tool_permissions" in record:
            permissions = ToolPermissions.from_dict(record["tool_permissions"])
            permissions.validate_for(backend, template.command if template else "")
            if permissions.configured:
                record["tool_permissions"] = permissions.to_dict()
            else:
                record.pop("tool_permissions")
        member_id = record.setdefault("id", name)
        if not _NAME.fullmatch(member_id) or member_id in ids:
            raise ValueError("member ids must be unique and use the same format as names")
        record["backend"] = backend
        record.setdefault("display_name", template.display_name if template else name)
        names.append(name)
        ids.add(member_id)
        records.append(record)
    return names, records


def validate_files(files: list[dict]) -> list[dict]:
    """Only bounded relative text paths may be materialized as group files."""
    if not isinstance(files, list) or len(files) > 30:
        raise ValueError("at most 30 group files can be created")
    seen: set[str] = set()
    total = 0
    result = []
    for item in files:
        if not isinstance(item, dict) or set(item) != {"path", "content"}:
            raise ValueError("files require path and content")
        name, content = item["path"], item["content"]
        if not isinstance(name, str) or not name or len(name) > 240 or "\\" in name or "\x00" in name:
            raise ValueError("invalid group file path")
        path = PurePosixPath(name)
        if path.is_absolute() or any(p.startswith(".") for p in path.parts) or str(path) != name:
            raise ValueError("group file paths must be safe relative paths")
        if name in seen or any(name.startswith(p + "/") or p.startswith(name + "/") for p in seen):
            raise ValueError("duplicate or conflicting group file paths")
        if not isinstance(content, str) or "\x00" in content or len(content) > 128000:
            raise ValueError("group files must contain bounded text")
        total += len(content)
        if total > 512000:
            raise ValueError("generated files exceed total size limit")
        seen.add(name)
        result.append({"path": name, "content": content})
    return result


def validate_folders(folders: list[str]) -> list[str]:
    """Validate bounded relative directory paths for channel group files."""
    if not isinstance(folders, list) or len(folders) > 30:
        raise ValueError("at most 30 group file folders can be created")
    result: list[str] = []
    seen: set[str] = set()
    for item in folders:
        if not isinstance(item, str):
            raise ValueError("group file folder names must be strings")
        cleaned = item.strip().strip("/")
        if not cleaned:
            continue
        normalized = validated_relative_folder(cleaned).as_posix()
        if normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result
