"""Application-owned workspace settings, independent of vendor CLI accounts."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

BACKENDS = ("codex", "claude", "jiuwenswarm", "cursor", "kimi", "agy", "pi")


def venv_bin_dir(env_dir: Path) -> Path:
    return env_dir / ("Scripts" if sys.platform == "win32" else "bin")


def venv_python(env_dir: Path) -> Path:
    return venv_bin_dir(env_dir) / ("python.exe" if sys.platform == "win32" else "python")


def application_home() -> Path:
    return Path(os.environ.get("GROUPCHAT_HOME", "~/.groupchat")).expanduser().resolve()


class WorkspaceSettings:
    """Persist non-secret application preferences using atomic replacements."""

    def __init__(self, home: Path | None = None):
        self.home = Path(home).expanduser().resolve() if home is not None else application_home()
        self.path = self.home / "settings.json"
        self._values = {
            "default_preparer_id": "", "extra_cli_dirs": [], "cli_overrides": {},
            "projects_dir": str(self.home / "projects"),
            "jiuwenswarm_gateway_url": "ws://127.0.0.1:19001/acp",
        }
        if self.path.is_file():
            self._values.update(json.loads(self.path.read_text(encoding="utf-8")))

    def to_dict(self) -> dict:
        return json.loads(json.dumps(self._values))

    @property
    def workswarm_env(self) -> Path:
        return self.home / "cli-tools" / "workswarm"

    def cli_search_dirs(self) -> list[Path]:
        return [Path(p).expanduser() for p in self._values["extra_cli_dirs"]] + [venv_bin_dir(self.workswarm_env)]

    def update(self, values: dict) -> dict:
        allowed = {"default_preparer_id", "extra_cli_dirs", "projects_dir", "jiuwenswarm_gateway_url"}
        if set(values) - allowed:
            raise ValueError("unknown settings field")
        new = {**self._values, **values}
        if not isinstance(new["default_preparer_id"], str):
            raise ValueError("default_preparer_id must be a string")
        if not isinstance(new["extra_cli_dirs"], list) or not all(isinstance(x, str) and x.strip() for x in new["extra_cli_dirs"]):
            raise ValueError("extra_cli_dirs must contain directory paths")
        if not isinstance(new["projects_dir"], str) or not new["projects_dir"].strip():
            raise ValueError("projects_dir must be a directory path")
        url = new["jiuwenswarm_gateway_url"]
        if not isinstance(url, str) or not url.startswith(("ws://", "wss://")):
            raise ValueError("JiuwenSwarm Gateway must use ws:// or wss://")
        self._save(new)
        return self.to_dict()

    def set_override(self, backend: str, argv: list[str]) -> None:
        if backend not in BACKENDS:
            raise ValueError("unsupported CLI backend")
        if not isinstance(argv, list) or not all(isinstance(x, str) and x.strip() and "\x00" not in x for x in argv):
            raise ValueError("argv must be a list of command arguments")
        new = self.to_dict()
        if argv:
            new["cli_overrides"][backend] = argv
        else:
            new["cli_overrides"].pop(backend, None)
        self._save(new)

    def _save(self, values: dict) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(values, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)
        self._values = values
