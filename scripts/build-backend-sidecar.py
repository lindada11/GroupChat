"""Build the standalone Python backend sidecar for the Tauri desktop app.

Outputs ``desktop/src-tauri/binaries/groupchat-backend-<target-triple>[.exe]``.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent


def detect_target_triple() -> str:
    output = subprocess.check_output(["rustc", "-vV"], text=True)
    for line in output.splitlines():
        if line.startswith("host:"):
            return line.split(":", 1)[1].strip()
    raise RuntimeError("Could not detect Rust host target triple from `rustc -vV`")


def main() -> None:
    parser = argparse.ArgumentParser(description="Bundle GroupChat backend sidecar with PyInstaller.")
    parser.add_argument("--target", help="Rust target triple (defaults to `rustc -vV` host)")
    parser.add_argument("--skip-web", action="store_true", help="Skip rebuilding the web frontend")
    args = parser.parse_args()

    target = args.target or detect_target_triple()
    is_win = sys.platform == "win32" or "windows" in target

    if not args.skip_web:
        npm = shutil.which("npm.cmd" if sys.platform == "win32" else "npm") or "npm"
        subprocess.run([npm, "run", "build", "--prefix", str(ROOT / "web")], check=True)

    static_dir = ROOT / "server" / "static"
    if not (static_dir / "index.html").is_file():
        raise FileNotFoundError(f"Built frontend missing at {static_dir}")

    add_data_sep = ";" if sys.platform == "win32" else ":"
    out_dir = ROOT / "desktop" / "src-tauri" / "binaries"
    out_dir.mkdir(parents=True, exist_ok=True)
    ext = ".exe" if is_win else ""
    final_binary = out_dir / f"groupchat-backend-{target}{ext}"

    with tempfile.TemporaryDirectory(prefix="groupchat-sidecar-") as temp:
        temp_path = Path(temp)
        dist_path = temp_path / "dist"
        work_path = temp_path / "build"
        spec_path = temp_path / "spec"

        uv = shutil.which("uv")
        if uv:
            cmd = [uv, "run", "--with", "pyinstaller", "pyinstaller"]
        else:
            cmd = [sys.executable, "-m", "PyInstaller"]

        cmd += [
            "--onefile",
            "--clean",
            "--noconfirm",
            "--name", "groupchat-backend",
            "--distpath", str(dist_path),
            "--workpath", str(work_path),
            "--specpath", str(spec_path),
            "--add-data", f"{static_dir}{add_data_sep}server/static",
            "--hidden-import", "uvicorn.logging",
            "--hidden-import", "uvicorn.loops",
            "--hidden-import", "uvicorn.loops.auto",
            "--hidden-import", "uvicorn.protocols",
            "--hidden-import", "uvicorn.protocols.http",
            "--hidden-import", "uvicorn.protocols.http.auto",
            "--hidden-import", "uvicorn.protocols.websockets",
            "--hidden-import", "uvicorn.protocols.websockets.auto",
            "--hidden-import", "uvicorn.lifespan",
            "--hidden-import", "uvicorn.lifespan.on",
            "--hidden-import", "websockets",
            "--hidden-import", "aiofiles",
            "--hidden-import", "multipart",
            "--collect-submodules", "server",
            str(ROOT / "server" / "desktop_entry.py"),
        ]
        print("Building backend sidecar for", target, flush=True)
        subprocess.run(cmd, cwd=ROOT, check=True)

        built = dist_path / f"groupchat-backend{ext}"
        if not built.is_file():
            raise FileNotFoundError(f"PyInstaller did not produce {built}")
        shutil.copy2(built, final_binary)
        if not is_win:
            final_binary.chmod(0o755)
        size_mb = final_binary.stat().st_size / (1024 * 1024)
        print(f"Sidecar ready: {final_binary} ({size_mb:.1f} MB)", flush=True)


if __name__ == "__main__":
    main()
