"""Smoke-test an installed wheel from outside the source checkout."""

import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import Request, urlopen


def eventually(check, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            result = check()
            if result:
                return result
        except (OSError, ValueError):
            pass
        time.sleep(0.2)
    raise RuntimeError("Timed out waiting for the installed application")


def main():
    with tempfile.TemporaryDirectory(prefix="groupchat-wheel-smoke-") as temporary:
        root = Path(temporary).resolve()
        bin_dir = root / "bin"
        bin_dir.mkdir()
        is_win = sys.platform == "win32"
        expected_exec: dict[str, str] = {}
        for backend, version, events in [
            ("claude", "2.1.0 (Claude Code)", [
                {"type": "system", "subtype": "init", "session_id": "smoke-claude"},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "Claude smoke reply"}]}},
                {"type": "result", "subtype": "success"},
            ]),
            ("pi", "Pi 1.8.0", [
                {"type": "session", "id": "smoke-pi"},
                {"type": "message_update", "assistantMessageEvent": {"type": "text_end", "content": "Pi smoke reply"}},
                {"type": "agent_end"},
            ]),
        ]:
            body = (
                f"import sys, json\n"
                f"if '--version' in sys.argv or '--help' in sys.argv:\n    print({version!r})\n"
                f"else:\n    sys.stdin.read()\n    for event in {events!r}:\n        print(json.dumps(event), flush=True)\n"
            )
            if is_win:
                py_script = bin_dir / f"{backend}_stub.py"
                py_script.write_text(body, encoding="utf-8")
                executable = bin_dir / f"{backend}.cmd"
                executable.write_text(f'@echo off\r\n"{sys.executable}" "{py_script}" %*\r\n', encoding="utf-8")
            else:
                executable = bin_dir / backend
                executable.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
                executable.chmod(0o755)
            expected_exec[backend] = str(executable)

        env = dict(os.environ)
        for key in ("GROUPCHAT_HOME", "GROUPCHAT_CONFIG", "GROUPCHAT_DATA_DIR", "GROUPCHAT_SKIP_DISCOVERY"):
            env.pop(key, None)
        env["PATH"] = os.pathsep.join([str(bin_dir), env.get("PATH", os.defpath)])
        env["GROUPCHAT_PROACTIVE_INTERVAL"] = "0"
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        base = f"http://127.0.0.1:{port}"

        def request(path, body=None, method=None):
            data = json.dumps(body).encode() if body is not None else None
            headers = {"Content-Type": "application/json"} if data is not None else {}
            with urlopen(Request(base + path, data=data, headers=headers, method=method), timeout=30) as response:
                return response.read()

        def api(path, body=None, method=None):
            return json.loads(request("/api" + path, body, method))

        groupchat_bin = Path(sys.executable).parent / ("groupchat.exe" if is_win else "groupchat")
        command = [str(groupchat_bin), "--home", str(root / "home"), "--port", str(port)]
        log_path = root / "server.log"
        with log_path.open("wb") as log:
            server = subprocess.Popen(command, cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                eventually(lambda: api("/channels") is not None)
                assert api("/channels")["channels"] == []
                html = request("/").decode()
                assets = re.findall(r'(?:src|href)="(/assets/[^\"]+)"', html)
                assert assets and all(request(asset) for asset in assets)
                assert request("/manifest.webmanifest")

                def detected():
                    rows = {row["backend"]: row for row in api("/agent-installations")["installations"]}
                    return all(rows[backend]["status"] == "available" and rows[backend]["executable"] == expected_exec[backend]
                               for backend in ("claude", "pi"))

                eventually(detected)
                channel = api("/channels", {
                    "name": "Smoke team", "project_dir": str(root / "project"),
                    "members": [{"name": "reviewer", "backend": "claude"}, {"name": "developer", "backend": "pi"}],
                })
                path = f"/channels/{channel['id']}"
                result = api(path + "/messages", {"author": "you", "text": "@reviewer @developer Check smoke test"})
                assert set(result["mentions"]) == {"reviewer", "developer"}

                def done():
                    runs = api(path + "/runs")["runs"]
                    return len(runs) == 2 and all(run["status"] == "done" for run in runs)

                eventually(done)
                messages = api(path + "/messages")["messages"]
                assert {message["author"] for message in messages} >= {"you", "reviewer", "developer"}
                assert (root / "home/config/channels.state.yaml").is_file()
                print("Installed app, frontend assets, CLI discovery, two-agent chat and persistence passed.")
            except BaseException:
                print(log_path.read_text(encoding="utf-8", errors="replace"), file=sys.stderr)
                raise
            finally:
                server.terminate()
                try:
                    server.wait(10)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()


if __name__ == "__main__":
    main()
