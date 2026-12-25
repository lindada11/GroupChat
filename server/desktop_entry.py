"""Standalone entrypoint used by the PyInstaller desktop sidecar binary."""

from __future__ import annotations

import argparse
import os
import signal
import sys
import threading

import uvicorn

from server.app import create_app


def _watch_parent_stdin() -> None:
    """Exit cleanly if the parent desktop process closes stdin or crashes."""
    try:
        while sys.stdin and sys.stdin.buffer.read(1):
            pass
    except Exception:
        pass
    try:
        os.kill(os.getpid(), signal.SIGTERM)
    except Exception:
        os._exit(0)


def main() -> None:
    parser = argparse.ArgumentParser(description="GroupChat desktop backend sidecar.")
    parser.add_argument("--host", default=os.environ.get("GROUPCHAT_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("GROUPCHAT_PORT", "8770")))
    parser.add_argument("--home", help="GroupChat application directory")
    parser.add_argument("--watch-stdin", action="store_true", help="Exit when stdin reaches EOF")
    args = parser.parse_args()

    if args.home:
        os.environ["GROUPCHAT_HOME"] = args.home
    os.environ["GROUPCHAT_BIND_HOST"] = args.host
    os.environ["GROUPCHAT_BIND_PORT"] = str(args.port)
    if args.watch_stdin:
        threading.Thread(target=_watch_parent_stdin, daemon=True, name="parent-stdin-watchdog").start()

    uvicorn.run(
        create_app(),
        host=args.host,
        port=args.port,
        reload=False,
        log_level="info",
    )


if __name__ == "__main__":
    main()
