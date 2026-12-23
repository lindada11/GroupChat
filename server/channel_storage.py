"""Shared paths and file categories for one channel's private workspace."""

from __future__ import annotations

import logging
from pathlib import Path, PurePosixPath

log = logging.getLogger("groupchat.storage")

FILE_CATEGORIES = {
    "plans": "目标、计划与任务分工",
    "research": "调研记录、参考资料与证据",
    "design": "架构、方案与设计说明",
    "reports": "执行成果、验证报告与总结",
    "attachments": "上传附件、数据与素材",
}


def legacy_channel_group_dir(project_dir: Path | str, channel_id: str) -> Path:
    return Path(project_dir) / ".groupchat" / "channels" / channel_id


def channel_group_dir(project_dir: Path | str, channel_id: str) -> Path:
    name = channel_id if channel_id.startswith(".") else f".{channel_id}"
    return legacy_channel_group_dir(project_dir, name)


def migrate_channel_group_dir(project_dir: Path | str, channel_id: str) -> Path:
    """Rename the old channel directory atomically, keeping every artifact."""
    source = legacy_channel_group_dir(project_dir, channel_id)
    target = channel_group_dir(project_dir, channel_id)
    if source == target or not source.exists():
        return target
    if target.exists():
        if not source.exists():
            return target
        if not target.is_dir() or any(target.iterdir()):
            raise FileExistsError(f"Both channel directories contain data: {source}, {target}")
    try:
        source.rename(target)
    except FileNotFoundError:
        if not target.is_dir():
            raise
    else:
        log.info("migrated channel workspace %s -> %s", source, target)
    return target


def ensure_file_categories(files_dir: Path) -> None:
    files_dir.mkdir(parents=True, exist_ok=True)
    for name in FILE_CATEGORIES:
        path = files_dir / name
        # An existing file with the same name belongs to the user.
        if not path.exists():
            path.mkdir(exist_ok=True)


def validated_relative_folder(folder: str) -> PurePosixPath:
    if not isinstance(folder, str) or len(folder) > 240 or "\\" in folder or "\x00" in folder:
        raise ValueError("文件夹路径无效")
    path = PurePosixPath(folder)
    if folder and (path.is_absolute() or not path.parts or any(part.startswith(".") for part in path.parts) or path.as_posix() != folder):
        raise ValueError("文件夹必须是安全的相对路径")
    return path
