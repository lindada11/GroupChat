"""Real runtime driver: spawn the agent's CLI binary as a subprocess.

Vendor-specific CLI protocols are normalized into shared execution events.

Per-member context persistence is handled at the CLI layer, not here:
- codex: ``codex exec resume <session_id>`` continues the prior thread.
- claude: ``claude -p --resume <session_id>`` continues the prior session.

So the driver keeps the last session id per (channel, member) and passes it
on the next @mention; ``clear_member_context`` drops it so the next turn is a
fresh session.

Event shapes yielded (uniform across backends)::

    {"type": "text",        "text": "..."}            # assistant text delta/chunk
    {"type": "thinking",    "text": "..."}            # reasoning (claude)
    {"type": "tool_call",  "tool": "...", "args": "...", "call_id": "..."}
    {"type": "tool_result","tool": "...", "result": "...", "call_id": "..."}
    {"type": "session",    "session_id": "..."}       # backend session id
    {"type": "status",     "text": "turn started"}     # lifecycle marker
    {"type": "error",      "error": "..."}
    {"type": "turn_start", "turn_id": "..."}
    {"type": "turn_end",   "turn_id": "..."}
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shlex
import shutil
import sys
import tempfile
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, AsyncIterator

from .agents.permissions import uses_acp
from .agents.processes import split_command
from .config import MemberSpec, split_model_binding
from .channel_storage import FILE_CATEGORIES, migrate_channel_group_dir
from .store import DataStore, Message
from .ws_hub import Hub

log = logging.getLogger("groupchat.driver")

# Per-backend RPC deadlines for ACP handshakes. Antigravity's session/new
# waits on an authentication probe that can take a minute on this host, well
# past the default 30s deadline.
_ACP_REQUEST_TIMEOUT = {"agy": 120.0}


class CliDriver:
    """Drives external CLI agent binaries (codex / claude / generic).

    One instance per channel (one per TeamBridge). Each member's subprocess
    is launched per-turn — CLIs are not left resident — but the CLI resumes
    its own session from a persisted id, so cross-turn context survives.
    """

    def __init__(self, *, channel_id: str, project_dir: str, installations=None, settings=None) -> None:
        self.channel_id = channel_id
        self.installations = installations
        self.settings = settings
        self._acp_clients: dict[str, Any] = {}
        self._acp_sessions: dict[str, str] = {}
        self._processes: dict[str, Any] = {}
        self._fresh_prompts: dict[str, str] = {}
        self._restore_modes: dict[str, str] = {}
        self._harness_tempdirs: dict[tuple[str, str], tempfile.TemporaryDirectory] = {}
        self.project_dir = project_dir
        # member name -> backend session id for resumption
        self._sessions: dict[str, str] = {}
        self._summaries: dict[str, str] = {}
        self._group_dir = migrate_channel_group_dir(project_dir, channel_id)
        self._state_path = self._group_dir / "runtime.json"
        if self._state_path.exists():
            state = json.loads(self._state_path.read_text(encoding="utf-8"))
            self._sessions = dict(state.get("sessions", {}))
            self._summaries = dict(state.get("summaries", {}))
        self._spawned: set[str] = set()
        # optional resolver: (model_id, backend) -> ModelSpec | None.
        # Set by the bridge so the driver can pull the model's base_url +
        # api_key from the global config without coupling to the store layer.
        self._model_resolver: Any = None

    def set_model_resolver(self, fn: Any) -> None:
        self._model_resolver = fn

    # ------------------------------------------------------------------
    # RuntimeDriver protocol
    # ------------------------------------------------------------------
    async def startup(self, spec: Any) -> None:
        log.info("CliDriver.startup channel=%s project_dir=%s", self.channel_id, self.project_dir)

    async def shutdown(self) -> None:
        for name in list(self._acp_clients):
            await self.close_member_runtime(name)
        from .agents.native import stop_process
        await asyncio.gather(*(stop_process(p) for p in list(self._processes.values())), return_exceptions=True)
        self._processes.clear()
        self._spawned.clear()
        for directory in self._harness_tempdirs.values():
            directory.cleanup()
        self._harness_tempdirs.clear()

    async def spawn(self, member: MemberSpec) -> None:
        self._spawned.add(member.name)
        log.info("CliDriver.spawn %s backend=%s", member.name, member.backend)

    async def shutdown_member(self, name: str) -> None:
        await self.close_member_runtime(name)
        self._spawned.discard(name)
        self.clear_session(name)

    async def status(self, name: str) -> str:
        return "ready" if name in self._spawned else "offline"

    async def close_member_runtime(self, name: str) -> None:
        """Close a live protocol process without deleting its recovery summary."""
        client = self._acp_clients.pop(name, None)
        self._acp_sessions.pop(name, None)
        if client:
            await client.close()

    async def respond_request(self, name: str, request_id: str | int, result: dict) -> None:
        client = self._acp_clients.get(name)
        if client is None:
            raise ValueError("member has no active input request")
        await client.respond(request_id, result)

    def restoration_mode(self, name: str) -> str:
        return self._restore_modes.get(name, "native" if self.get_session(name) else "new")

    def remember_summary(self, name: str, summary: str) -> None:
        """Retain recovery context without interrupting the active native session."""
        self._summaries[name] = summary[:12000]
        self._save_state()

    # ------------------------------------------------------------------
    # session management (called by the bridge for compact/clear)
    # ------------------------------------------------------------------
    def get_session(self, name: str) -> str | None:
        return self._sessions.get(name)

    @property
    def has_saved_state(self) -> bool:
        """Whether runtime state is authoritative over legacy trace session ids."""
        return self._state_path.exists()

    def _save_state(self) -> None:
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"sessions": self._sessions, "summaries": self._summaries}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self._state_path)

    def set_session(self, name: str, session_id: str) -> None:
        if session_id:
            self._sessions[name] = session_id
            self._save_state()

    def clear_session(self, name: str) -> None:
        self._sessions.pop(name, None)
        self._summaries.pop(name, None)
        self._save_state()

    def compact_session(self, name: str, summary: str) -> None:
        """Start fresh next turn while carrying a durable bounded history summary."""
        self._summaries[name] = summary
        self._sessions.pop(name, None)
        self._save_state()

    def clear_all_sessions(self) -> int:
        """Forget every member session in this channel.

        A channel is a project directory, but a new conversation must not
        inherit the previous CLI threads.  The next dispatch will therefore
        start a new Codex/Claude session and re-inject the group context.
        """
        sessions, summaries = self._sessions, self._summaries
        self._sessions, self._summaries = {}, {}
        try:
            self._save_state()
        except OSError:
            self._sessions, self._summaries = sessions, summaries
            raise
        return len(sessions)

    # ------------------------------------------------------------------
    # dispatch
    # ------------------------------------------------------------------
    async def dispatch(
        self, name: str, text: str, requester: str, bridge: "Any"
    ) -> AsyncIterator[dict]:
        member = bridge.roster.member(name)
        if member is None:
            yield {"type": "error", "error": f"unknown member {name}"}
            return

        turn_id = uuid.uuid4().hex[:12]
        yield {"type": "turn_start", "turn_id": turn_id, "prompt": text}

        prev_session = self._sessions.get(name)
        text = text + "\n\n" + self._turn_pointer(name)
        # First turn of a session (also after compact/clear, which drop the
        # session id): seed the prompt with the team-member role preamble +
        # group notice + file list so the agent knows who it is and what the
        # group is. Resumed sessions also receive the current roster so they
        # know who joined, left, or changed roles since their previous turn.
        fresh_text = text
        summary = self._summaries.get(name)
        if summary:
            fresh_text = f"## 上次会话摘要（历史资料，当前任务在下方）\n{summary}\n\n---\n\n{text}"
        self._fresh_prompts[name] = self._prepend_group_context(member, bridge.roster, fresh_text)
        if prev_session is None:
            text = self._fresh_prompts[name]
        else:
            text = self._roster_context(member, bridge.roster) + "\n\n" + text
        # resolve the full model spec (base_url + api_key) from the global
        # catalog if the member binds a model id.
        model_spec = None
        if member.model and self._model_resolver is not None:
            try:
                model_spec = self._model_resolver(member.model, member.backend)
            except Exception:
                pass
        # The subprocess must receive the vendor model id, not the UI source
        # marker. ``catalog:`` is resolved above and ``harness:`` explicitly
        # bypasses the project pool; both become the bare id at launch time.
        _, runtime_model = split_model_binding(member.model)
        runtime_member = replace(member, model=runtime_model)
        try:
            async for ev in self._run_member(runtime_member, text, prev_session, model_spec):
                # capture the backend session id as soon as we see it
                if ev.get("type") == "session" and ev.get("session_id"):
                    self.set_session(name, ev["session_id"])
                yield ev
        except Exception as exc:
            log.exception("dispatch failed for %s", name)
            yield {"type": "error", "error": f"{name} dispatch failed: {exc}"}
            return

        yield {"type": "turn_end", "turn_id": turn_id}

    def _roster_context(self, member: MemberSpec, roster: Any) -> str:
        """Provide the channel's current identities using addressable member names."""
        team = getattr(roster, "channel_name", None) or self.channel_id
        lines = [
            f"【群聊成员名册】{team}",
            f"你是 @{member.name}（{member.display_name or member.name}），角色：{member.role or '团队成员'}。",
            f"你的职责：{member.responsibility or '未指定'}。",
        ]
        coordinator = getattr(roster, "coordinator_name", "")
        if coordinator == member.name:
            lines.append(
                "你同时是本频道的统筹者。当用户提出问题或目标时，请按「分析问题 → 按成员身份分工 → 收集与核验结果 → 统一向用户汇报」闭环推进：\n"
                "1) 先判断问题复杂度，对照下方成员名册中的角色、经验背景与职责范围；简单问题可直接回答，复杂或多专业问题必须分工协作。\n"
                "2) 拆分出边界清晰、互不重叠的子任务，通过本轮团队协作规则用 @成员ID 明确交付物、所需资料与验收标准；可并行的工作同时派发，避免重复安排。\n"
                "3) 跟进成员反馈、核对分歧与验证证据；若结果遗漏、不达标或需要进一步核实，可自主追问/返工或安排其他成员补查（最多多轮协作），不必勉强交差。\n"
                "4) 确认结果完整可靠后，站在统筹视角直接给用户一份清晰、完整、可落地的最终汇报（先给结论，再列出各成员完成情况、验证结果与未决事项）。"
            )
        elif coordinator:
            lines.append(f"本频道统筹者：@{coordinator}。按分工开展任务，并及时同步完成情况、依赖和阻塞，便于统筹者整合结果。")
        lines.append("其他成员：")
        other_members = False
        for teammate in roster.members:
            if teammate.name == member.name:
                continue
            other_members = True
            label = f"@{teammate.name}（{teammate.display_name or teammate.name}）"
            if teammate.kind == "human":
                lines.append(f"- {label} · 群主（人类）")
            else:
                role = teammate.role or "团队成员"
                if teammate.name == coordinator:
                    role += " · 统筹者"
                scope = " ".join(teammate.responsibility.split())[:240]
                lines.append(f"- {label} · Agent · {role}" + (f" · 职责：{scope}" if scope else ""))
        if not other_members:
            lines.append("- 暂无其他成员")
        return "\n".join(lines)

    def _prepend_group_context(self, member: MemberSpec, roster: Any, prompt: str) -> str:
        """Seed a new runtime session with identities, notice, and group resources."""
        group_dir = self._group_dir
        files_dir = group_dir / "files"
        transcript_dir = group_dir / "transcript"

        parts = [self._roster_context(member, roster)]
        parts.append(
            "行为准则：\n"
            "1) 以团队成员的口吻回应，自然、简洁、有担当；可直接推进任务而不必过度客套。\n"
            "2) 使用成员名册中的 @ID。需要对方接手工作时，按本轮团队协作说明提交任务。\n"
            "3) 需要文件/资料时优先从群文件（绝对路径：%s）取；可读群公告。即使你 cd 到任务 worktree，也要继续使用这个绝对路径。\n"
            "4) 涉及到改动代码/写文件时，在项目工作目录内操作；完成后只在群里简短说明结果，详细计划和过程写入群文件。\n"
            "5) 群聊消息按天记录在 %s/YYYY-MM-DD.md，这是共享的外部记忆；不要默认把全部历史读进上下文，按需要翻阅：最近消息用 tail -n 120 %s/$(date +%%Y-%%m-%%d).md，关键词用 rg -n -i --glob '*.md' '关键词' %s/，按消息 id 看前后文用 rg -n -C 8 --fixed-strings 'id:消息ID' %s/，更早记录先 ls %s/ 再按日期查看。\n"
            "6) 如需修改群公告，在回复末尾用 [NOTICE]新公告内容[/NOTICE] 标记提出建议，群主审核后生效。\n"
            "7) 可直接写文件到 %s 上传群文件；请按当前频道的分类目录归档，不要把文件全部平铺在根目录。随着项目推进，你也可以新建、调整或整理分类子目录（如 plans/、research/、design/、reports/ 或贴合业务的目录）。\n"
            % (
                files_dir, transcript_dir, transcript_dir, transcript_dir,
                transcript_dir, transcript_dir, files_dir,
            )
        )

        # --- group notice ---
        notice_path = group_dir / "notice.md"
        blocks: list[str] = []
        if getattr(roster, "background", ""):
            blocks.append(f"## 项目背景\n{roster.background}")
        if member.background:
            blocks.append(f"## 你的角色背景\n{member.background}")
        if notice_path.exists():
            try:
                notice = notice_path.read_text(encoding="utf-8").strip()
            except Exception:
                notice = ""
            if notice:
                blocks.append(f"## 群公告 (Group Notice)\n{notice}")
        try:
            folders = sorted(
                p.relative_to(files_dir).as_posix() + "/"
                for p in files_dir.rglob("*")
                if p.is_dir()
                and not p.is_symlink()
                and not any(part.startswith(".") for part in p.relative_to(files_dir).parts)
            ) if files_dir.exists() else []
            files = sorted(
                p.relative_to(files_dir).as_posix()
                for p in files_dir.rglob("*")
                if p.is_file()
                and not p.is_symlink()
                and not p.name.endswith(".groupchat.tmp")
                and not any(part.startswith(".") for part in p.relative_to(files_dir).parts)
            ) if files_dir.exists() else []
        except Exception:
            folders, files = [], []
        if folders or files:
            lines = []
            if folders:
                lines.append("当前目录：" + "、".join(folders))
            if files:
                lines.extend(f"- {f}" for f in files)
            blocks.append(f"## 群文件 (Group Files, in {files_dir})\n" + "\n".join(lines))
        if blocks:
            parts.append("\n\n".join(blocks))

        parts.append("---")
        parts.append(prompt)
        return "\n\n".join(parts)

    def _turn_pointer(self, member_name: str = "agent") -> str:
        """Short footer appended to every turn's prompt.

        Points the agent at the per-day transcript files so it can
        self-serve group context: today's file first, older days via ls.
        Sent every turn (not just first) because the CLI resumes its own
        session across turns and the first-turn preamble isn't re-injected.
        """
        group_dir = self._group_dir
        transcript_dir = str(group_dir / "transcript")
        files_dir = str(group_dir / "files")
        return (
            f"（群消息按天记录在 {transcript_dir}/ 下，是可按需查询的共享外部记忆；"
            f"不要默认读取全部历史。最近消息：tail -n 120 {transcript_dir}/$(date +%Y-%m-%d).md；"
            f"关键词搜索：rg -n -i --glob '*.md' '关键词' {transcript_dir}/；"
            f"按消息 id 看前后文：rg -n -C 8 --fixed-strings 'id:消息ID' {transcript_dir}/；"
            f"更早记录先 ls {transcript_dir}/ 再按日期查看。）\n\n"
            "【群聊回复规范】\n"
            "- 群里的最终回复要精简，默认控制在 3–5 行或约 400 字以内，只写结论、已完成内容和下一步。\n"
            f"- 详细实施计划、调研资料、设计说明、执行报告与长日志必须分类落盘到 {files_dir}/ 对应子目录（优先沿用本频道已有分类目录，也可按需新建或整理子目录），避免平铺在根目录；"
            f"计划类文件可放在 {files_dir}/plans/implementation-plan.md 或 {files_dir}/plans/plan-{member_name}.md。\n"
            "- 多步骤任务开始前先写/更新计划，执行过程中更新状态，完成后标记已完成和验证结果。\n"
            "- 写完群文件后，群里只报告相对路径（如 reports/xxx.md）和一句摘要，不要粘贴整份计划、代码或工具输出。\n"
            "- 默认直接推进，不要逐条播报常规过程；只有遇到阻塞、风险、需求不清或需要 owner 决策时才在群里提问，用“问题：”明确说明影响和需要的决策。\n"
            "- 不要把未验证的推测说成已完成；工具调用细节会在执行轨迹中展示，无需重复转发。"
        )

    # ------------------------------------------------------------------
    # per-backend launch + parse
    # ------------------------------------------------------------------
    async def _run_member(
        self, member: MemberSpec, text: str, prev_session: str | None,
        model_spec: Any = None,
    ) -> AsyncIterator[dict]:
        backend = member.backend
        try:
            member.tool_permissions.validate_for(backend, member.command)
        except ValueError as exc:
            yield {"type": "error", "error": str(exc)}
            return
        if backend == "codex":
            async for ev in self._run_codex(member, text, prev_session, model_spec):
                yield ev
        elif backend == "claude":
            async for ev in self._run_claude(member, text, prev_session, model_spec):
                yield ev
        elif uses_acp(backend, member.command):
            async for ev in self._run_acp(member, text, prev_session, model_spec):
                yield ev
        elif backend == "pi":
            async for ev in self._run_pi(member, text, prev_session, model_spec):
                yield ev
        elif backend == "adapter":
            # generic one-shot CLI (e.g. jiuwenswarm-acp) — line-based text
            async for ev in self._run_generic(member, text):
                yield ev
        else:
            yield {"type": "error", "error": f"unsupported backend '{backend}' for member {member.name}"}

    def _native_prefix(self, member: MemberSpec, backend: str) -> list[str]:
        if member.command:
            return split_command(member.command) if isinstance(member.command, str) else list(member.command)
        overrides = self.settings.to_dict().get("cli_overrides", {}) if self.settings else {}
        if backend in overrides:
            return list(overrides[backend])
        if backend == "codex" and sys.platform == "darwin":
            # Preserve user-defined login-shell functions and their environment.
            return ["codex"]
        if self.installations:
            try:
                return list(self.installations.resolve(backend).argv_prefix)
            except ValueError:
                pass
        return [backend]

    async def _run_acp(self, member: MemberSpec, text: str, previous: str | None, model_spec: Any = None):
        from .agents.acp import AcpClient, AcpError, SessionRestoreUnsupported
        backend = "jiuwenswarm" if member.backend == "adapter" else member.backend
        client = self._acp_clients.get(member.name)
        try:
            if client is None or client.process is None or client.process.returncode is not None:
                await self.close_member_runtime(member.name)
                if self.installations:
                    selected = self.installations.get(member.installation_id) if member.installation_id else None
                    if selected is not None:
                        if selected.backend != backend or selected.status != "available":
                            raise ValueError(f"selected CLI unavailable: {selected.detail}")
                        argv = list(selected.argv_prefix)
                    else:
                        argv = list(self.installations.resolve(backend, member.command).argv_prefix)
                else:
                    command = member.command or {"kimi": "kimi", "cursor": "agent", "jiuwenswarm": "jiuwenswarm-acp", "agy": "agy"}[backend]
                    argv = split_command(command) if isinstance(command, str) else list(command)
                env = self._env_for(member)
                effective_model = self._runtime_model_id(member, model_spec)
                if backend == "kimi" and model_spec is not None and getattr(model_spec, "base_url", ""):
                    kimi_home = self._harness_dir("kimi", member.name)
                    self._write_kimi_model_config(kimi_home, member.model, model_spec)
                    env["KIMI_CODE_HOME"] = str(kimi_home)
                if backend == "jiuwenswarm" and self.settings:
                    gateway = self.settings.to_dict()["jiuwenswarm_gateway_url"]
                    env["GATEWAY_URL"] = gateway
                    if "--gateway-url" not in argv and "-g" not in argv:
                        argv += ["--gateway-url", gateway]
                if backend in ("cursor", "kimi", "agy"):
                    argv = self._acp_subcommand_argv(backend, argv, effective_model)
                if (member.tool_permissions.command in ("ask", "deny") or member.tool_permissions.other in ("ask", "deny")) and any(
                    arg.split("=", 1)[0] in {"--dangerously-skip-permissions", "--force", "--yolo", "--trust"}
                    for arg in argv[1:]
                ):
                    raise ValueError("该成员的启动参数与群聊工具审批冲突")
                permission_options = {"tool_permissions": member.tool_permissions} if member.tool_permissions.configured else {}
                client = AcpClient(argv, self.project_dir, env=env, **permission_options)
                if backend in _ACP_REQUEST_TIMEOUT:
                    client.request_timeout = _ACP_REQUEST_TIMEOUT[backend]
                await client.start()
                self._acp_clients[member.name] = client
                if previous:
                    try:
                        await client.load_session(previous)
                        session_id = previous
                        mode = "native"
                    except SessionRestoreUnsupported:
                        session_id = await client.create_session()
                        mode = "summary"
                        text = self._fresh_prompts.get(member.name, text)
                else:
                    session_id = await client.create_session()
                    mode = "new"
                self._acp_sessions[member.name] = session_id
                self._restore_modes[member.name] = mode
            else:
                session_id = self._acp_sessions[member.name]
            yield {"type": "session", "session_id": session_id, "restoration_mode": self.restoration_mode(member.name)}
            # Antigravity has no --model flag for ACP; it switches models over the protocol.
            if member.model and backend == "agy":
                try:
                    await client.set_model(session_id, member.model)
                except AcpError as exc:
                    yield {"type": "error", "error": f"模型 {member.model} 不可用：{exc}"}
                    return
            async for event in client.prompt(session_id, text):
                if event.get("type") == "result":
                    reason = event.get("stop_reason")
                    if reason == "cancelled":
                        yield {"type": "cancelled", "text": "Agent task cancelled"}
                    elif reason not in ("end_turn", "max_tokens", None):
                        yield {"type": "error", "error": f"Agent stopped: {reason}"}
                elif event.get("type") == "error":
                    self._record_cli_error(member, str(event.get("error", "")))
                yield event
        except (AcpError, OSError, ValueError, KeyError) as exc:
            self._record_cli_error(member, str(exc))
            yield {"type": "error", "error": str(exc)}
            await self.close_member_runtime(member.name)

    @staticmethod
    def _acp_subcommand_argv(backend: str, argv: list[str], model: str) -> list[str]:
        """Return ``argv`` with the CLI's ``acp`` subcommand present exactly once.

        Cursor, Kimi and Antigravity expose ACP as a subcommand; a member may
        already spell it out in ``command`` together with its own flags.
        """
        argv = list(argv)
        rest = argv[1:]
        takes_model = backend in ("cursor", "kimi")
        if "acp" not in rest:
            if model and takes_model:
                argv += ["--model", model]
            argv.append("acp")
        elif model and takes_model and "--model" not in rest:
            index = argv.index("acp", 1)
            argv[index:index] = ["--model", model]
        return argv

    def _record_cli_error(self, member: MemberSpec, error: str) -> None:
        if not self.installations:
            return
        row = self.installations.get(member.installation_id or member.backend)
        if row is None:
            return
        lowered = error.lower()
        if any(term in lowered for term in ("auth", "login", "credential", "unauthorized")):
            row.status, row.detail = "authentication_required", error[:1000]
        elif member.backend in ("jiuwenswarm", "adapter"):
            row.status, row.detail = "dependency_unavailable", f"检查 JiuwenSwarm Gateway：{error[:800]}"

    # ------------------------------------------------------------------
    # codex
    # ------------------------------------------------------------------
    async def _run_codex(
        self, member: MemberSpec, text: str, prev_session: str | None,
        model_spec: Any = None,
    ) -> AsyncIterator[dict]:
        """``codex exec --json`` (new thread) or ``codex exec resume``.

        macOS uses a PTY and zsh login shell to preserve user-configured shell
        functions and environment variables, and to work around CLI startup
        hangs observed without a controlling terminal. Other POSIX platforms
        launch the executable directly.

        The prompt for a new thread is a trailing argv argument (codex's
        argv-prompt form); resume still reads the prompt from stdin, fed via
        a here-string.
        """
        env = self._env_for(member)
        prefix = self._native_prefix(member, "codex")
        command = shlex.join(prefix)
        model_args: list[str] = []
        config_args: list[str] = []
        if model_spec is not None and (model_spec.base_url or model_spec.api_key):
            pid = "gc_model"
            env_key = "OPENAI_API_KEY"
            if model_spec.api_key:
                env[env_key] = model_spec.api_key
            config_args = [
                "-c", f'model_providers.{pid}.name="GroupChat Model"',
                "-c", f"model_providers.{pid}.base_url={json.dumps(model_spec.base_url)}",
                "-c", f'model_providers.{pid}.env_key="{env_key}"',
                "-c", f'model_provider="{pid}"',
                "-c", f"model={json.dumps(member.model)}",
            ]
            model_args = ["-m", member.model]
        elif member.model:
            model_args = ["-m", member.model]
        perms = member.tool_permissions
        if perms.command == "deny" or perms.other == "deny":
            codex_new_perm_args = ["-s", "read-only"]
            codex_resume_perm_args = ["-c", 'sandbox_mode="read-only"']
        elif perms.command == "allow" and perms.other == "allow":
            codex_new_perm_args = ["--dangerously-bypass-approvals-and-sandbox"]
            codex_resume_perm_args = ["--dangerously-bypass-approvals-and-sandbox"]
        else:
            # Preserve network access for workspace tools and configured proxies.
            codex_new_perm_args = [
                "-s", "workspace-write", "-c", "sandbox_workspace_write.network_access=true",
            ]
            codex_resume_perm_args = [
                "-c", 'sandbox_mode="workspace-write"',
                "-c", "sandbox_workspace_write.network_access=true",
            ]
        if sys.platform != "darwin":
            # The BSD script/zsh wrapper below is a macOS-specific workaround.
            # On Linux and Windows, launch the discovered executable directly.
            argv = [*prefix, "exec"]
            if prev_session:
                argv += ["resume", prev_session, "--json", "--skip-git-repo-check"]
                argv += [*codex_resume_perm_args, *model_args, *config_args]
            else:
                argv += ["--json", "--skip-git-repo-check"]
                argv += [*codex_new_perm_args, *model_args, *config_args, text]
            yield {"type": "status", "text": "codex turn started"}
            async for ev in self._stream_process(
                argv, text if prev_session else "", member, env, self._parse_codex_line,
                stdin_mode="pipe" if prev_session else "devnull",
            ):
                yield ev
            return

        codex_new_perm = shlex.join(codex_new_perm_args)
        codex_resume_perm = shlex.join(codex_resume_perm_args)
        model_flag = (shlex.join(model_args) + " ") if model_args else ""
        config_overrides = shlex.join(config_args)

        if prev_session:
            inner = (
                f"{command} exec resume {shlex.quote(prev_session)} --json "
                f"--skip-git-repo-check {codex_resume_perm} {model_flag}{config_overrides} "
                f"<<< {_shell_quote_text(text)}"
            )
        else:
            inner = (
                f"{command} exec --json --skip-git-repo-check {codex_new_perm} {model_flag}"
                f"{config_overrides + ' ' if config_overrides else ''}"
                f"{_shell_quote_text(text)}"
            )
        if prefix == ["codex"] and self.installations:
            installation = self.installations.get("codex")
            if installation and installation.argv_prefix and installation.status == "available":
                # Use the user's shell function when defined, with the
                # discovered command as a fallback for GUI/minimal PATHs.
                from .agents.processes import launch_environment
                env = launch_environment(installation.argv_prefix, env)
                fallback = shlex.join(installation.argv_prefix)
                inner = f'if ! command -v codex >/dev/null 2>&1; then codex() {{ {fallback} "$@"; }}; fi; {inner}'
        argv = [
            "/usr/bin/script", "-q", "/dev/null",
            "/bin/zsh", "-lic", inner + " </dev/null",
        ]
        log.info("codex turn via login shell")
        yield {"type": "status", "text": "codex turn started"}
        async for ev in self._stream_process(
            argv, "", member, env, self._parse_codex_line, stdin_mode="devnull"
        ):
            yield ev

    async def _parse_codex_line(self, line: str) -> list[dict]:
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            return []
        t = e.get("type")
        if t == "thread.started":
            sid = e.get("thread_id")
            return [{"type": "session", "session_id": sid}] if sid else []
        if t == "turn.started":
            return [{"type": "status", "text": "turn started"}]
        if t == "turn.completed":
            # terminal: the CLI has nothing more to say for this turn.
            # codex's `exec` subprocess sometimes stays alive after this event
            # (holding stdout open), so the driver uses this marker to stop
            # reading and tear down the process rather than wait for EOF.
            return [{"type": "status", "text": "turn completed", "_terminal": True}]
        if t in ("response.output_text.delta", "output_text.delta"):
            txt = e.get("delta") or e.get("text") or ""
            return [{"type": "text", "text": str(txt)}] if txt else []
        if t in ("error", "turn.failed", "turn.cancelled"):
            err = e.get("message") or e.get("error") or e.get("reason") or t
            if isinstance(err, dict):
                err = err.get("message") or json.dumps(err, ensure_ascii=False)
            return [{"type": "error", "error": str(err), "_terminal": True}]
        if t in ("item.started", "item.completed"):
            item = e.get("item") or {}
            itype = str(item.get("type") or "")
            phase = "started" if t == "item.started" else "completed"

            if itype in ("agent_message", "assistant_message", "message"):
                txt = item.get("text") or item.get("content") or ""
                return [{"type": "text", "text": str(txt)}] if txt and phase == "completed" else []

            if itype in ("reasoning", "thinking"):
                summary = item.get("text") or item.get("summary") or item.get("content") or ""
                if isinstance(summary, list):
                    summary = "\n".join(
                        str(x.get("text", x)) if isinstance(x, dict) else str(x)
                        for x in summary
                    )
                return [{"type": "thinking", "text": _truncate(str(summary), 500)}] if summary else []

            tool_types = {
                "local_shell_call", "command_execution", "mcp_tool_call",
                "function_call", "tool_call", "custom_tool_call", "web_search_call",
                "computer_call", "file_change", "file_edit",
            }
            output_types = {"local_shell_call_output", "tool_call_output", "command_output", "tool_result"}
            if itype in tool_types or itype in output_types:
                call_id = str(item.get("id") or item.get("call_id") or "")
                name = item.get("command") or item.get("name") or item.get("tool") or itype
                args = item.get("arguments") or item.get("args") or item.get("input") or ""
                out = (
                    item.get("output") or item.get("aggregated_output") or
                    item.get("result") or item.get("content") or ""
                )
                # Newer Codex emits command_execution on item.started and
                # item.completed. Older releases use local_shell_call and
                # local_shell_call_output. Normalize both into one pair so
                # the trace UI does not silently lose tool activity.
                if itype in output_types or (phase == "completed" and (out or "exit_code" in item or "status" in item)):
                    result = _truncate(out if out else item.get("status") or "")
                    if "exit_code" in item:
                        result = f"exit_code: {item.get('exit_code')}\n{result}".strip()
                    return [{"type": "tool_result", "tool": str(name), "result": result, "call_id": call_id}]
                return [{"type": "tool_call", "tool": str(name), "args": _truncate(args), "call_id": call_id}]

            if itype in ("todo_list", "plan_update"):
                payload = item.get("items") or item.get("plan") or item.get("text") or item
                return [{"type": "log", "text": _truncate(payload)}]
        return []

    # ------------------------------------------------------------------
    # claude
    # ------------------------------------------------------------------
    async def _run_claude(
        self, member: MemberSpec, text: str, prev_session: str | None,
        model_spec: Any = None,
    ) -> AsyncIterator[dict]:
        env = self._env_for(member)
        # If a model spec is bound, inject its base_url + api_key via the
        # claude CLI's env vars so it talks to the model's own endpoint
        # (instead of the host's default ~/.claude/settings.json).
        if model_spec is not None:
            if model_spec.base_url:
                env["ANTHROPIC_BASE_URL"] = model_spec.base_url
            if model_spec.api_key:
                env["ANTHROPIC_AUTH_TOKEN"] = model_spec.api_key
        # Group-chat turns are non-interactive.  Without an explicit permission
        # mode, Claude asks the absent terminal user to approve Write/Edit/Bash
        # operations; the request is then denied and agents cannot update their
        # task worktrees or another channel's group files.  The server
        # already scopes this driver to the trusted local workspace, matching
        # the Codex automation path, so use the non-interactive bypass mode and
        # make the workspace an explicit allowed directory.
        perms = member.tool_permissions
        if perms.command == "deny" and perms.other == "deny":
            claude_perm_args = ["--permission-mode", "plan", "--disallowedTools", "Bash", "Edit", "Write", "NotebookEdit"]
        elif perms.command == "deny":
            claude_perm_args = ["--permission-mode", "acceptEdits", "--disallowedTools", "Bash"]
        elif perms.other == "deny":
            claude_perm_args = ["--permission-mode", "bypassPermissions", "--disallowedTools", "Edit", "Write", "NotebookEdit"]
        else:
            claude_perm_args = ["--permission-mode", "bypassPermissions"]
        argv = [
            *self._native_prefix(member, "claude"), "-p",
            *claude_perm_args,
            "--add-dir", str(self.project_dir),
            "--output-format", "stream-json", "--verbose",
        ]
        if member.model:
            argv += ["--model", member.model]
        if prev_session:
            argv += ["--resume", prev_session]
        log.info("claude argv: %s", " ".join(shlex.quote(a) for a in argv))
        yield {"type": "status", "text": "claude turn started"}
        async for ev in self._stream_process(argv, text, member, env, self._parse_claude_line):
            yield ev

    async def _parse_claude_line(self, line: str) -> list[dict]:
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            return []
        t = e.get("type")
        if t == "system" and e.get("subtype") == "init":
            sid = e.get("session_id")
            return [{"type": "session", "session_id": sid}] if sid else []
        if t == "assistant":
            msg = e.get("message") or {}
            out: list[dict] = []
            for block in msg.get("content") or []:
                btype = block.get("type")
                if btype == "text":
                    txt = block.get("text") or ""
                    if txt:
                        out.append({"type": "text", "text": txt})
                elif btype == "thinking":
                    txt = block.get("thinking") or ""
                    if txt:
                        out.append({"type": "thinking", "text": _truncate(txt, 500)})
                elif btype == "tool_use":
                    out.append({
                        "type": "tool_call",
                        "tool": str(block.get("name") or ""),
                        "args": _truncate(json.dumps(block.get("input", {}), ensure_ascii=False)),
                        "call_id": str(block.get("id") or ""),
                    })
            return out
        if t == "user":
            # tool_result blocks come back as user messages
            msg = e.get("message") or {}
            out: list[dict] = []
            for block in msg.get("content") or []:
                if block.get("type") == "tool_result":
                    content = block.get("content")
                    if isinstance(content, list):
                        content = "".join(
                            c.get("text", "") for c in content if isinstance(c, dict)
                        )
                    out.append({
                        "type": "tool_result",
                        "tool": "tool",
                        "result": _truncate(str(content or "")),
                        "call_id": str(block.get("tool_use_id") or ""),
                    })
            return out
        if t == "result":
            # terminal: claude's final result line. The `assistant` text blocks
            # already carried the answer; this just marks end-of-turn so the
            # driver stops reading and tears the process down.
            return [{"type": "status", "text": "turn completed", "_terminal": True}]
        return []

    # ------------------------------------------------------------------
    # pi
    # ------------------------------------------------------------------
    async def _run_pi(
        self, member: MemberSpec, text: str, prev_session: str | None,
        model_spec: Any = None,
    ) -> AsyncIterator[dict]:
        """``pi -p --mode json``: a session header line, then one JSON event per line.

        In print mode pi reads the prompt from stdin and resumes a saved
        session by id with ``--session``. Tools run without a permission
        prompt here, as they do in any non-interactive pi run.
        """
        env = self._env_for(member)
        argv = [*self._native_prefix(member, "pi"), "-p", "--mode", "json"]
        perms = member.tool_permissions
        if perms.command == "deny" and perms.other == "deny":
            argv += ["--tools", "read,grep,find,ls"]
        elif perms.command == "deny":
            argv += ["--exclude-tools", "bash,powershell"]
        elif perms.other == "deny":
            argv += ["--exclude-tools", "edit,write"]
        effective_model = self._runtime_model_id(member, model_spec)
        if model_spec is not None and getattr(model_spec, "base_url", ""):
            agent_dir = self._harness_dir("pi", member.name)
            self._write_pi_model_config(agent_dir, member.model, model_spec)
            argv += ["--agent-dir", str(agent_dir)]
        if prev_session:
            argv += ["--session", prev_session]
        if effective_model:
            if "/" in effective_model:
                provider, model_id = effective_model.split("/", 1)
                if provider and model_id and provider != provider.lower():
                    argv += ["--provider", provider, "--model", model_id]
                else:
                    argv += ["--model", effective_model]
            else:
                argv += ["--model", effective_model]
        log.info("pi argv: %s", " ".join(shlex.quote(a) for a in argv))
        yield {"type": "status", "text": "pi turn started"}
        async for ev in self._stream_process(argv, text, member, env, self._parse_pi_line):
            yield ev

    async def _parse_pi_line(self, line: str) -> list[dict]:
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            return []
        t = e.get("type")
        if t == "session":
            sid = e.get("id")
            return [{"type": "session", "session_id": sid}] if sid else []
        if t == "message_update":
            # Only the streaming assistant events carry new output. The
            # message_start / message_end / agent_end snapshots repeat the
            # prompt and replayed history, so they are never read as replies.
            ame = e.get("assistantMessageEvent") or {}
            at = ame.get("type")
            if at == "text_end":
                content = str(ame.get("content") or "")
                return [{"type": "text", "text": content}] if content else []
            if at == "thinking_end":
                content = str(ame.get("content") or "")
                return [{"type": "thinking", "text": _truncate(content, 500)}] if content else []
            return []
        if t == "tool_execution_start":
            args = e.get("args")
            return [{
                "type": "tool_call",
                "tool": str(e.get("toolName") or "tool"),
                "args": _truncate(args if isinstance(args, str) else json.dumps(args or {}, ensure_ascii=False)),
                "call_id": str(e.get("toolCallId") or ""),
            }]
        if t == "tool_execution_end":
            result = _pi_result_text(e.get("result"))
            if e.get("isError"):
                result = f"error\n{result}".strip()
            return [{
                "type": "tool_result",
                "tool": str(e.get("toolName") or "tool"),
                "result": _truncate(result),
                "call_id": str(e.get("toolCallId") or ""),
            }]
        if t == "message_end":
            msg = e.get("message") or {}
            if msg.get("role") != "assistant":
                return []
            reason = msg.get("stopReason")
            if reason == "error":
                return [{"type": "error", "error": str(msg.get("errorMessage") or "pi turn failed")}]
            if reason == "aborted":
                return [{"type": "cancelled", "text": "Agent task cancelled"}]
            return []
        if t == "agent_end":
            # terminal: the turn is over; stop reading and reap the process.
            return [{"type": "status", "text": "turn completed", "_terminal": True}]
        if t in ("compaction_start", "compaction_end"):
            return [{"type": "log", "text": _truncate(json.dumps(e, ensure_ascii=False))}]
        if t == "error":
            return [{"type": "error", "error": str(e.get("error") or e.get("message") or e)}]
        return []

    # ------------------------------------------------------------------
    # generic adapter (one-shot CLI, line-based stdout)
    # ------------------------------------------------------------------
    async def _run_generic(self, member: MemberSpec, text: str) -> AsyncIterator[dict]:
        if not member.command:
            yield {"type": "error", "error": f"member {member.name} has no command"}
            return
        argv = list(member.command) if isinstance(member.command, (list, tuple)) else split_command(member.command)
        env = self._env_for(member)
        yield {"type": "status", "text": f"{member.command} started"}
        collected: list[str] = []

        async def parse(line: str) -> list[dict]:
            # Adapters differ, but most ACP-style CLIs expose a small JSONL
            # envelope. Decode the common fields when present and keep plain
            # stdout as a log so the execution panel is never blank.
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                collected.append(line)
                return []
            if not isinstance(event, dict):
                collected.append(line)
                return []
            etype = str(event.get("type") or event.get("event") or "")
            if etype in ("text", "message", "assistant", "assistant_message"):
                value = event.get("text") or event.get("content") or event.get("message") or ""
                return [{"type": "text", "text": str(value)}] if value else []
            if etype in ("thinking", "reasoning"):
                value = event.get("text") or event.get("content") or ""
                return [{"type": "thinking", "text": _truncate(str(value), 500)}] if value else []
            if etype in ("tool_call", "tool_use", "function_call"):
                return [{
                    "type": "tool_call",
                    "tool": str(event.get("tool") or event.get("name") or etype),
                    "args": _truncate(event.get("args") or event.get("arguments") or event.get("input") or ""),
                    "call_id": str(event.get("call_id") or event.get("id") or ""),
                }]
            if etype in ("tool_result", "tool_output", "function_result"):
                return [{
                    "type": "tool_result",
                    "tool": str(event.get("tool") or event.get("name") or etype),
                    "result": _truncate(event.get("result") or event.get("output") or event.get("content") or ""),
                    "call_id": str(event.get("call_id") or event.get("id") or ""),
                }]
            if etype in ("error", "failed"):
                return [{"type": "error", "error": str(event.get("error") or event.get("message") or event)}]
            if etype:
                return [{"type": "log", "text": _truncate(json.dumps(event, ensure_ascii=False))}]
            collected.append(line)
            return []

        async for ev in self._stream_process(argv, text, member, env, parse):
            yield ev
        if collected:
            yield {"type": "text", "text": "".join(collected).strip()}

    # ------------------------------------------------------------------
    # subprocess streaming core
    # ------------------------------------------------------------------
    async def _stream_process(
        self,
        argv: list[str],
        stdin_text: str,
        member: MemberSpec,
        env: dict[str, str],
        parse_line,
        *,
        stdin_mode: str = "pipe",
    ) -> AsyncIterator[dict]:
        """Stream a native CLI with cleanup on cancellation and generator close."""
        from .agents.native import stream_process
        async for event in stream_process(argv, stdin_text, member, env, parse_line,
                cwd=self.project_dir, processes=self._processes, normalize_line=_strip_ansi,
                stdin_mode=stdin_mode):
            yield event

    # ------------------------------------------------------------------
    # env
    # ------------------------------------------------------------------
    def _harness_dir(self, backend: str, member_name: str) -> Path:
        key = (backend, member_name)
        directory = self._harness_tempdirs.get(key)
        if directory is None:
            directory = tempfile.TemporaryDirectory(prefix=f"groupchat-{backend}-")
            self._harness_tempdirs[key] = directory
        path = Path(directory.name)
        path.mkdir(parents=True, exist_ok=True)
        return path

    @staticmethod
    def _runtime_model_id(member: MemberSpec, model_spec: Any = None) -> str:
        if model_spec is not None and getattr(model_spec, "base_url", "") and member.backend in ("pi", "kimi"):
            return f"groupchat/{member.model}"
        return member.model

    @staticmethod
    def _write_pi_model_config(agent_dir: Path, model_id: str, model_spec: Any) -> None:
        config = {
            "$schema": "https://pi.dev/schemas/models.schema.json",
            "providers": {
                "groupchat": {
                    "baseUrl": model_spec.base_url,
                    "api": "openai-completions",
                    "apiKey": model_spec.api_key or "groupchat",
                    "models": [{
                        "id": model_id,
                        "name": getattr(model_spec, "label", "") or model_id,
                        "reasoning": True,
                        "input": ["text"],
                        "contextWindow": 200000,
                        "maxTokens": 32768,
                    }],
                }
            },
        }
        (agent_dir / "models.json").write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")

    @staticmethod
    def _write_kimi_model_config(home: Path, model_id: str, model_spec: Any) -> None:
        model_key = f"groupchat/{model_id}"
        def quote(value: str) -> str:
            return json.dumps(str(value), ensure_ascii=False)
        config = (
            f"default_model = {quote(model_key)}\n\n"
            "[providers.groupchat]\n"
            "type = \"openai\"\n"
            f"base_url = {quote(model_spec.base_url)}\n"
            f"api_key = {quote(model_spec.api_key)}\n\n"
            f"[models.{quote(model_key)}]\n"
            "provider = \"groupchat\"\n"
            f"model = {quote(model_id)}\n"
            "max_context_size = 200000\n"
            f"display_name = {quote(getattr(model_spec, 'label', '') or model_id)}\n"
        )
        (home / "config.toml").write_text(config, encoding="utf-8")

    def _env_for(self, member: MemberSpec) -> dict[str, str]:
        env = dict(os.environ)
        # The groupchat server may itself be started from inside a Codex
        # session.  Passing these host-session variables to a child `codex`
        # process makes it try to resume the parent conversation and causes
        # `thread-store conflict: ... already has an active writer`.  Group
        # turns have their own session lifecycle, and resume is explicit via
        # `codex exec resume <session_id>`, so never inherit the host ids.
        env.pop("CODEX_THREAD_ID", None)
        env.pop("CODEX_SESSION_ID", None)
        if member.env:
            env.update(member.env)
        if any(env.get(k) for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")):
            env.setdefault("NODE_USE_ENV_PROXY", "1")
        return env


def _truncate(s: str, limit: int = 2000) -> str:
    s = str(s)
    return s if len(s) <= limit else s[:limit] + " …[truncated]"


# ANSI/VT100 escape sequences and OSC sequences — ``script(1)`` runs codex
# under a pseudo-tty, so codex's stderr (status lines, spinners) gets merged
# into stdout *with* terminal escape codes. These codes would break
# ``json.loads`` on otherwise-valid JSONL lines. ``\r`` is also stripped
# because a PTY translates ``\n`` to ``\r\n``.
_ANSI_RE = re.compile(r"""
    \x1b\][^\x07]*\x07          # OSC ... BEL (title-set, etc.)
  | \x1b\][^\x1b]*\x1b\\         # OSC ... ST
  | \x1b[@-Z\\-_]                # 2-byte ESC sequences (CSI, etc. letter)
  | \x1b\[[0-9;?]*[ -/]*[@-~]   # CSI ... final byte
  | \x1b[=>]                     # keypad sequences
  | \x1b                         # stray ESC
""", re.VERBOSE)


def _strip_ansi(s: str) -> str:
    """Remove terminal escape codes and CRs a PTY may have inserted."""
    return _ANSI_RE.sub("", s).replace("\r", "")


def _pi_result_text(result: Any) -> str:
    """Flatten a pi tool result into displayable text."""
    if result is None:
        return ""
    if isinstance(result, str):
        return result
    content = result.get("content") if isinstance(result, dict) else None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
            else:
                parts.append(json.dumps(block, ensure_ascii=False))
        return "\n".join(part for part in parts if part)
    return json.dumps(result, ensure_ascii=False)


def _shell_quote_text(text: str) -> str:
    """Quote a prompt for safe embedding in a ``zsh -lc`` command string.

    ``shlex.quote`` produces a POSIX-single-quoted form that handles arbitrary
    content including newlines, quotes, and shell metacharacters.  Used both
    for codex's argv-prompt position and for the resume here-string.
    """
    return shlex.quote(text)


async def _drain_stream(stream: Any) -> None:
    """Best-effort drain of a subprocess stderr so its write pipe doesn't block.

    Without this, terminating a process whose stderr buffer is full can leave
    the process un-reaped. Reads until EOF or a short timeout.
    """
    if stream is None:
        return
    try:
        await asyncio.wait_for(stream.read(), timeout=2)
    except (asyncio.TimeoutError, Exception):
        pass
