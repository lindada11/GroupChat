"""FastAPI application entrypoint.

Wires together the roster, data store, independent agent bridge and the route
modules.  Run with ``python -m server.app`` or the ``groupchat-server`` script.
"""

from __future__ import annotations

import logging
import argparse
import asyncio
import contextlib
import os
import shutil
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .config import load_config
from .store import DataStore
from .ws_hub import Hub
from .channels import ChannelRegistry
from .settings import WorkspaceSettings
from .channel_setups import ChannelSetupService
from .identity_drafts import IdentityDraftService
from .channel_storage import migrate_channel_group_dir
from .agents.installer import AgentInstallerService
from . import __version__

log = logging.getLogger("groupchat")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def create_installation_registry(settings):
    from .agents.discovery import InstallationRegistry
    values = settings.to_dict()
    return InstallationRegistry(Path.home(), extra_dirs=settings.cli_search_dirs(), overrides=values["cli_overrides"])


def _migrate_legacy_group_artifacts(config) -> None:
    """Copy pre-channel group artifacts into the safest channel namespace.

    Older versions stored one ``project_dir/.groupchat`` for the whole
    project.  That directory is ambiguous once several channels share a
    project, so migration is intentionally conservative: a project with one
    channel is unambiguous; with several channels, a matching legacy notice
    identifies the owner.  Ambiguous artifacts stay in place instead of being
    copied into the wrong chat.
    """
    by_project: dict[Path, list] = {}
    for channel in config.channels:
        project = Path(channel.project_dir).expanduser().resolve()
        by_project.setdefault(project, []).append(channel)

    for project, channels in by_project.items():
        legacy_dir = project / ".groupchat"
        if not legacy_dir.exists():
            continue
        legacy_notice_path = legacy_dir / "notice.md"
        legacy_notice = ""
        if legacy_notice_path.is_file():
            try:
                legacy_notice = legacy_notice_path.read_text(encoding="utf-8").strip()
            except Exception:
                legacy_notice = ""

        if len(channels) == 1:
            target = channels[0]
        else:
            matches = [
                channel for channel in channels
                if legacy_notice and channel.notice.strip() == legacy_notice
            ]
            if len(matches) != 1:
                log.warning(
                    "legacy .groupchat for %s is ambiguous across channels %s; "
                    "leaving it untouched",
                    project,
                    ", ".join(channel.id for channel in channels),
                )
                continue
            target = matches[0]

        copied = 0
        for subdir in ("files", "transcript", "traces"):
            source_dir = legacy_dir / subdir
            if not source_dir.is_dir():
                continue
            for source in source_dir.rglob("*"):
                if not source.is_file():
                    continue
                destination = target.group_dir / subdir / source.relative_to(source_dir)
                if destination.exists():
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.copy2(source, destination)
                    copied += 1
                except OSError as exc:
                    log.warning("could not migrate legacy artifact %s: %s", source, exc)

        if legacy_notice_path.is_file() and not target.notice_path.exists():
            try:
                target.notice_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(legacy_notice_path, target.notice_path)
                copied += 1
            except OSError as exc:
                log.warning("could not migrate legacy notice %s: %s", legacy_notice_path, exc)

        if copied:
            log.info(
                "migrated %d legacy group artifacts for channel %s -> %s",
                copied,
                target.id,
                target.group_dir,
            )


@asynccontextmanager
async def lifespan(app: FastAPI):
    config = load_config()
    for channel in config.channels:
        migrate_channel_group_dir(channel.project_dir, channel.id)
    _migrate_legacy_group_artifacts(config)
    for channel in config.channels:
        channel.files_dir.mkdir(parents=True, exist_ok=True)
    store = DataStore(config.data_dir)
    hub = Hub(store)
    settings = WorkspaceSettings()
    installations = create_installation_registry(settings)
    registry = ChannelRegistry(config=config, store=store, hub=hub, installations=installations, settings=settings)
    # wire the per-channel files dir resolver so uploads land in
    # <project_dir>/.groupchat/channels/<channel_id>/files/ (agents perceive them)
    store.set_files_dir_resolver(lambda cid: registry.files_dir(cid))
    # wire the per-channel transcript dir resolver so chat history lands in
    # <project_dir>/.groupchat/channels/<channel_id>/transcript/ (agents can read it directly)
    store.set_transcript_dir_resolver(lambda cid: registry.transcript_dir(cid))
    # migrate any legacy data/<id>/messages.jsonl into the per-day transcript
    for ch in config.channels:
        try:
            await store.migrate_legacy(ch.id)
        except Exception as exc:
            log.warning("migrate channel %s: %s", ch.id, exc)
    app.state.config = config
    app.state.store = store
    app.state.hub = hub
    app.state.registry = registry
    app.state.settings = settings
    app.state.installations = installations
    app.state.setups = ChannelSetupService(registry, settings, installations)
    app.state.identity_drafts = IdentityDraftService(config, settings, installations)
    app.state.agent_installers = AgentInstallerService(settings, installations)

    async def scan_installations():
        try:
            await installations.scan()
            if not settings.to_dict()["default_preparer_id"]:
                available = [i for i in installations.list_installations() if i["status"] == "available"]
                selected = next((i for i in available if i["backend"] == "jiuwenswarm"), next(iter(available), None))
                if selected:
                    settings.update({"default_preparer_id": selected["id"]})
        except Exception:
            log.exception("CLI discovery failed; manual configuration remains available")

    scan_task = None if os.environ.get("GROUPCHAT_SKIP_DISCOVERY") == "1" else asyncio.create_task(scan_installations())
    log.info(
        "groupchat ready: channels=%d agents=%d",
        len(config.channels),
        len(config.agents),
    )
    try:
        yield
    finally:
        if scan_task:
            scan_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await scan_task
        await app.state.agent_installers.close()
        await app.state.setups.close()
        await registry.shutdown_all()


def create_app() -> FastAPI:
    app = FastAPI(title="groupchat", version=__version__, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    from .api import routes_chat, routes_members, routes_files, routes_context, routes_models, routes_workspace

    app.include_router(routes_members.router, prefix="/api")
    app.include_router(routes_chat.router, prefix="/api")
    app.include_router(routes_files.router, prefix="/api")
    app.include_router(routes_context.router, prefix="/api")
    app.include_router(routes_models.router, prefix="/api")
    app.include_router(routes_workspace.router, prefix="/api")

    # WebSocket
    from .api import routes_ws

    app.include_router(routes_ws.router)

    # serve the built frontend if present (supports PyInstaller frozen bundles too)
    meipass = getattr(sys, "_MEIPASS", None)
    candidates = [Path(__file__).resolve().parent / "static"]
    if meipass:
        candidates.insert(0, Path(meipass) / "server" / "static")
    # Retain compatibility with earlier source-checkout frontend builds.
    candidates.append(Path(__file__).resolve().parent.parent / "web" / "dist")
    web_dist = next((p for p in candidates if (p / "index.html").is_file()), candidates[0])
    if (web_dist / "index.html").is_file():
        app.mount("/", StaticFiles(directory=web_dist, html=True), name="web")

    return app


app = create_app()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local GroupChat workspace.")
    parser.add_argument("--version", action="version", version=f"groupchat {__version__}")
    parser.add_argument("--host", default=os.environ.get("GROUPCHAT_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=os.environ.get("GROUPCHAT_PORT", "8770"))
    parser.add_argument("--home", help="GroupChat application directory (default: ~/.groupchat)")
    parser.add_argument("--config", help="Use an existing members.yaml")
    args = parser.parse_args()
    if args.home:
        os.environ["GROUPCHAT_HOME"] = args.home
    if args.config:
        os.environ["GROUPCHAT_CONFIG"] = args.config
    os.environ["GROUPCHAT_BIND_HOST"] = args.host
    os.environ["GROUPCHAT_BIND_PORT"] = str(args.port)
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        reload=False,
    )


if __name__ == "__main__":
    main()
