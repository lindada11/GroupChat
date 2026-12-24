"""Async NDJSON JSON-RPC ACP transport with streamed, vendor-neutral events.

The reader never waits for user input: reverse RPCs are queued for the prompt
consumer, which may call ``respond`` while stdout continues to be consumed.
Filesystem and terminal execution are deliberately not advertised or served.
"""
from __future__ import annotations

import asyncio
from collections import Counter, deque
import contextlib
import json
import os
from pathlib import Path
import signal
import time
from typing import Any, AsyncIterator

from .permissions import ToolPermissions
from .processes import launch_environment, resolve_launch_argv, subprocess_group_kwargs


class AcpError(RuntimeError):
    def __init__(self, message: str, code: int | None = None, data: Any = None):
        super().__init__(message)
        self.code, self.data = code, data


class SessionRestoreUnsupported(AcpError):
    """The agent cannot restore a saved ACP session; use a fresh session."""


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(part for item in value if (part := _text(item)))
    if isinstance(value, dict):
        if value.get("type") == "text":
            return str(value.get("text", ""))
        if "content" in value:
            return _text(value["content"])
        if "text" in value:
            return str(value["text"])
    return ""


class AcpClient:
    def __init__(self, argv, cwd, env=None, *, tool_permissions: ToolPermissions | None = None):
        if not argv or not all(isinstance(arg, str) and arg for arg in argv):
            raise ValueError("ACP argv must be a nonempty list of strings")
        self.argv = list(argv)
        self.cwd = str(Path(cwd).resolve())
        self.env = launch_environment(self.argv, {**os.environ, **(env or {})})
        self.tool_permissions = tool_permissions or ToolPermissions()
        self.process: asyncio.subprocess.Process | None = None
        self.initialize_result: dict[str, Any] = {}
        self.agent_capabilities: dict[str, Any] = {}
        self.request_timeout = 30.0
        self.prompt_timeout = 1800.0
        self.input_timeout = 300.0
        self._next_id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._queues: dict[str, asyncio.Queue] = {}
        self._inputs: dict[str, dict] = {}
        self._tools: dict[str, dict[str, dict]] = {}
        self._reader: asyncio.Task | None = None
        self._stderr_reader: asyncio.Task | None = None
        self._stderr = deque(maxlen=16)
        self._write_lock = asyncio.Lock()
        self._closed = False

    async def start(self) -> dict[str, Any]:
        if self._closed:
            raise AcpError("ACP client is closed")
        if self.process is not None:
            return self.initialize_result
        try:
            launch_argv = resolve_launch_argv(self.argv)
            self.process = await asyncio.create_subprocess_exec(
                *launch_argv, cwd=self.cwd, env=self.env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, limit=1024 * 1024, **subprocess_group_kwargs(),
            )
            self._reader = asyncio.create_task(self._read_loop(), name="acp-stdout")
            self._stderr_reader = asyncio.create_task(self._read_stderr(), name="acp-stderr")
            result = await self._request("initialize", {
                "protocolVersion": 1,
                "clientInfo": {"name": "groupchat", "version": "0.1.0"},
                "clientCapabilities": {
                    "fs": {"readTextFile": False, "writeTextFile": False},
                    "terminal": False,
                },
            })
            if not isinstance(result, dict) or result.get("protocolVersion") != 1:
                raise AcpError("Agent negotiated an unsupported ACP protocol version")
            self.initialize_result = result
            capabilities = result.get("agentCapabilities", {})
            self.agent_capabilities = capabilities if isinstance(capabilities, dict) else {}
            return result
        except BaseException:
            await self.close()
            raise

    async def create_session(self) -> str:
        result = await self._request("session/new", {"cwd": self.cwd, "mcpServers": []})
        sid = result.get("sessionId") if isinstance(result, dict) else None
        if not isinstance(sid, str) or not sid:
            raise AcpError("Agent session/new returned no sessionId")
        return sid

    async def load_session(self, id: str):
        if not self.agent_capabilities.get("loadSession", False):
            raise SessionRestoreUnsupported("Agent does not support session/load")
        try:
            return await self._request("session/load", {"sessionId": id, "cwd": self.cwd, "mcpServers": []})
        except AcpError as exc:
            if exc.code == -32601:
                raise SessionRestoreUnsupported("Agent does not support session/load", exc.code) from exc
            raise

    async def set_model(self, id: str, model_id: str):
        """Switch the model of a live session, for agents that expose it over ACP."""
        return await self._request("session/set_model", {"sessionId": id, "modelId": model_id})

    async def _write(self, frame: dict):
        process = self.process
        if self._closed or process is None or process.stdin is None or process.returncode is not None:
            raise AcpError("ACP process is closed or exited")
        async with self._write_lock:
            process.stdin.write((json.dumps(frame, ensure_ascii=False) + "\n").encode("utf-8"))
            try:
                await process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError) as exc:
                raise AcpError("ACP process exited while writing") from exc

    async def _request(self, method: str, params: dict, timeout=None):
        self._next_id += 1
        request_id = self._next_id
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            async with asyncio.timeout(timeout if timeout is not None else self.request_timeout):
                await self._write({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
                return await future
        except asyncio.TimeoutError as exc:
            raise AcpError(f"ACP {method} timed out") from exc
        finally:
            self._pending.pop(request_id, None)
            if not future.done():
                future.cancel()

    async def _read_stderr(self):
        try:
            while data := await self.process.stderr.read(4096):
                self._stderr.append(data.decode("utf-8", errors="replace")[-4096:])
        except (asyncio.CancelledError, OSError):
            pass

    def _fail_pending(self, error: Exception):
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(error)

    async def _read_loop(self):
        try:
            while line := await self.process.stdout.readline():
                try:
                    message = json.loads(line)
                except (ValueError, UnicodeDecodeError) as exc:
                    raise AcpError("Agent wrote malformed NDJSON to ACP stdout") from exc
                if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                    raise AcpError("Agent wrote an invalid JSON-RPC envelope")
                method = message.get("method")
                if isinstance(method, str):
                    params = message.get("params", {})
                    if not isinstance(params, dict):
                        params = {}
                    if "id" in message:
                        await self._reverse_request(message["id"], method, params)
                    elif method == "session/update":
                        sid = params.get("sessionId", "")
                        queue = self._queues.get(sid)
                        if queue is not None:
                            for event in self._normalize_update(sid, params.get("update", {})):
                                queue.put_nowait(event)
                    else:
                        sid = params.get("sessionId")
                        queue = self._queues.get(sid)
                        if queue is None and len(self._queues) == 1:
                            queue = next(iter(self._queues.values()))
                        if queue is not None:
                            queue.put_nowait({"type": "log", "method": method, "payload": params,
                                              "text": _text(params)})
                elif "id" in message:
                    future = self._pending.get(message["id"])
                    if future is not None and not future.done():
                        if "error" in message:
                            error = message["error"]
                            if isinstance(error, dict):
                                future.set_exception(AcpError(str(error.get("message", "ACP request failed")),
                                                              error.get("code"), error.get("data")))
                            else:
                                future.set_exception(AcpError(str(error)))
                        else:
                            future.set_result(message.get("result"))
            # stdout can close before wait() publishes the return code.
            tail = "".join(self._stderr)[-2000:].strip()
            self._fail_pending(AcpError("ACP process exited" + (f": {tail}" if tail else "")))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._fail_pending(exc if isinstance(exc, AcpError) else AcpError(str(exc)))

    async def _reverse_request(self, request_id, method: str, params: dict):
        kinds = {"session/request_permission": "permission", "cursor/ask_question": "question",
                 "cursor/create_plan": "plan", "elicitation/create": "question"}
        if method not in kinds:
            await self._write({"jsonrpc": "2.0", "id": request_id,
                               "error": {"code": -32601, "message": f"Method not found: {method}"}})
            return
        sid = params.get("sessionId", "")
        if not sid and len(self._queues) == 1:
            sid = next(iter(self._queues))
        queue = self._queues.get(sid)
        token = str(request_id)
        if queue is None or token in self._inputs:
            await self._write({"jsonrpc": "2.0", "id": request_id,
                               "error": {"code": -32602, "message": "No active prompt or duplicate input request"}})
            return
        option_ids = None
        if method == "session/request_permission" and self.tool_permissions.configured:
            tool = params.get("toolCall") or params.get("tool_call") or {}
            if not isinstance(tool, dict):
                tool = {}
            category = self.tool_permissions.category_for(tool)
            mode = getattr(self.tool_permissions, category)
            options = params.get("options")
            options = [
                option for option in options if isinstance(option, dict) and isinstance(option.get("optionId"), str)
            ] if isinstance(options, list) else []
            occurrences = Counter(option["optionId"] for option in options)
            once = [
                option for option in options
                if option.get("kind") in ("allow_once", "reject_once") and occurrences[option["optionId"]] == 1
            ]
            reject = next((option for option in once if option["kind"] == "reject_once"), None)
            if mode == "allow":
                preferred = (
                    next((option for option in options if option.get("kind") == "allow_always"), None)
                    or next((option for option in options if option.get("kind") == "allow_once"), None)
                    or next((option for option in options if "allow" in str(option.get("kind", "")).casefold()), None)
                )
                if preferred is not None:
                    result = {"outcome": {"outcome": "selected", "optionId": preferred["optionId"]}}
                    await self._write({"jsonrpc": "2.0", "id": request_id, "result": result})
                    return
            if mode == "deny":
                policy_label = "命令执行" if category == "command" else "其他工具"
                queue.put_nowait({
                    "type": "permission_denied", "request_id": token, "category": category,
                    "tool": str(tool.get("title") or tool.get("name") or "工具调用")[:200],
                    "text": f"成员工具权限已拒绝{policy_label}请求",
                })
                result = {"outcome": {"outcome": "selected", "optionId": reject["optionId"]}} if reject else self._cancelled_input(method)
                await self._write({"jsonrpc": "2.0", "id": request_id, "result": result})
                return
            if mode == "ask":
                option_ids = {option["optionId"] for option in once}
                params = {**params, "options": once, "permission_policy": "ask"}
        task = asyncio.create_task(self._expire_input(token), name="acp-input-timeout")
        self._inputs[token] = {
            "id": request_id, "session_id": sid, "method": method, "task": task,
            "approval_option_ids": option_ids,
        }
        queue.put_nowait({"type": "input_request", "request_id": token,
                          "kind": kinds[method], "payload": params,
                          "expires_at": time.time() + self.input_timeout})

    @staticmethod
    def _cancelled_input(method: str) -> dict:
        if method == "elicitation/create":
            return {"action": "cancel"}
        return {"outcome": {"outcome": "cancelled"}}

    async def _expire_input(self, token: str):
        await asyncio.sleep(self.input_timeout)
        entry = self._inputs.pop(token, None)
        if entry:
            queue = self._queues.get(entry["session_id"])
            if queue is not None:
                queue.put_nowait({"type": "input_resolved", "request_id": token, "resolution": "expired"})
            with contextlib.suppress(AcpError, asyncio.TimeoutError):
                await asyncio.wait_for(self._write({"jsonrpc": "2.0", "id": entry["id"],
                                   "result": self._cancelled_input(entry["method"])}), .1)

    async def respond(self, request_id, result):
        token = str(request_id)
        entry = self._inputs.get(token)
        if entry is None:
            raise ValueError("Input request is unknown, expired, or already answered")
        option_ids = entry["approval_option_ids"]
        if option_ids is not None:
            outcome = result.get("outcome")
            if not isinstance(outcome, dict):
                raise ValueError("该成员设置了每次确认，请选择单次操作")
            if outcome == {"outcome": "cancelled"}:
                result = self._cancelled_input(entry["method"])
            else:
                option = outcome.get("optionId")
                if outcome.get("outcome") != "selected" or not isinstance(option, str) or option not in option_ids:
                    raise ValueError("该成员设置了每次确认，请选择单次操作")
                result = {"outcome": {"outcome": "selected", "optionId": option}}
        self._inputs.pop(token)
        task = entry["task"]
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await self._write({"jsonrpc": "2.0", "id": entry["id"], "result": result})

    async def _cancel_inputs(self, session_id=None):
        entries = [(token, entry) for token, entry in self._inputs.items()
                   if session_id is None or entry["session_id"] == session_id]
        for token, entry in entries:
            self._inputs.pop(token, None)
            entry["task"].cancel()
            with contextlib.suppress(AcpError, asyncio.TimeoutError):
                await asyncio.wait_for(self._write({"jsonrpc": "2.0", "id": entry["id"],
                                   "result": self._cancelled_input(entry["method"])}), .1)
        await asyncio.gather(*(entry["task"] for _, entry in entries), return_exceptions=True)

    def _normalize_update(self, sid: str, update: dict) -> list[dict]:
        if not isinstance(update, dict):
            return []
        kind = update.get("sessionUpdate")
        if kind in {"agent_message_chunk", "agent_thought_chunk"}:
            text = _text(update.get("content"))
            return [{"type": "text" if kind == "agent_message_chunk" else "thinking", "text": text}] if text else []
        if kind in {"tool_call", "tool_call_update"}:
            call_id = str(update.get("toolCallId", ""))
            tools = self._tools.setdefault(sid, {})
            tool = tools.setdefault(call_id, {})
            tool.update(update)
            event = {"call_id": call_id, "tool": tool.get("title") or tool.get("kind") or "tool",
                     "status": tool.get("status", ""), "payload": dict(tool)}
            if kind == "tool_call":
                args = tool.get("rawInput", {})
                return [{**event, "type": "tool_call", "args": args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)}]
            output = tool.get("rawOutput")
            if output is None:
                output = _text(tool.get("content", []))
            if not isinstance(output, str):
                output = json.dumps(output, ensure_ascii=False)
            return [{**event, "type": "tool_result" if tool.get("status") in {"completed", "failed"} else "tool_update",
                     "result": output}]
        return [{"type": "log", "text": _text(update), "update": update}]

    async def prompt(self, id: str, text: str) -> AsyncIterator[dict]:
        if id in self._queues:
            raise AcpError("A prompt is already active for this ACP session")
        queue = asyncio.Queue()
        self._queues[id] = queue
        rpc_task = asyncio.create_task(self._request("session/prompt", {
            "sessionId": id, "prompt": [{"type": "text", "text": text}],
        }, timeout=self.prompt_timeout), name="acp-prompt")
        get_task = None
        completed = False
        try:
            while True:
                if not queue.empty():
                    event = queue.get_nowait()
                else:
                    get_task = asyncio.create_task(queue.get())
                    done, _ = await asyncio.wait({rpc_task, get_task}, return_when=asyncio.FIRST_COMPLETED)
                    if get_task not in done:
                        get_task.cancel()
                        await asyncio.gather(get_task, return_exceptions=True)
                        get_task = None
                        break
                    event = get_task.result()
                    get_task = None
                if event.get("_cancelled"):
                    completed = True
                    yield {"type": "result", "stop_reason": "cancelled", "_terminal": True}
                    return
                yield event
            result = await rpc_task
            completed = True
            yield {"type": "result", "stop_reason": result.get("stopReason", "end_turn") if isinstance(result, dict) else "end_turn",
                   "result": result, "_terminal": True}
        except (AcpError, OSError) as exc:
            yield {"type": "error", "error": str(exc), "_terminal": True}
        finally:
            if get_task is not None:
                get_task.cancel()
                await asyncio.gather(get_task, return_exceptions=True)
            if not rpc_task.done():
                rpc_task.cancel()
            await asyncio.gather(rpc_task, return_exceptions=True)
            self._queues.pop(id, None)
            self._tools.pop(id, None)
            await self._cancel_inputs(id)
            if not completed:
                # A cancelled/abandoned generator must not leave an agent running.
                with contextlib.suppress(AcpError, asyncio.TimeoutError):
                    await asyncio.wait_for(self._write({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": id}}), 0.1)
                await self.close()

    async def cancel(self, session_id: str):
        queue = self._queues.get(session_id)
        if queue is not None:
            queue.put_nowait({"_cancelled": True})
        await self._cancel_inputs(session_id)
        with contextlib.suppress(AcpError, asyncio.TimeoutError):
            await asyncio.wait_for(self._write({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": session_id}}), .1)

    async def close(self):
        if self._closed:
            return
        await self._cancel_inputs()
        self._closed = True
        self._fail_pending(AcpError("ACP client closed"))
        process = self.process
        if process is not None:
            from .processes import terminate_owned_group
            await terminate_owned_group(process)
            if process.stdin:
                process.stdin.close()
        tasks = [task for task in (self._reader, self._stderr_reader) if task is not None and task is not asyncio.current_task()]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
