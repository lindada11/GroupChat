"""Channel-scoped orchestration, durable execution traces and local CLI runtimes."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Protocol

from .agent_wakeup import MAX_HANDOFFS_PER_REPLY, WakeChain, parse_handoffs
from .cli_driver import CliDriver
from .config import ChannelRoster, MemberSpec
from .mention import strip_mentions
from .store import DataStore, Message, Quote
from .channel_storage import migrate_channel_group_dir
from .ws_hub import Hub

log = logging.getLogger("groupchat.bridge")
MAX_COORDINATION_ROUNDS = 3

@dataclass
class TurnRecord:
    """One dispatched turn of a member (execution-flow timeline entry)."""

    turn_id: str
    member: str
    requester: str
    prompt: str
    events: list[dict] = field(default_factory=list)
    status: str = "running"
    reply: str = ""
    started_at: float = 0.0
    ended_at: float = 0.0
    tool_calls: int = 0
    policy_denials: int = 0
    session_id: str = ""
    message_id: str = ""
    reply_id: str = ""
    parent_turn_id: str = ""
    quotes: list[Quote] = field(default_factory=list)
    allow_delegation: bool = False
    wakeups: list[dict] = field(default_factory=list)
    proactive: bool = False
    draft: str = ""
    detail: str = ""
    updated_at: float = 0
    delivery: str = "direct"  # direct / primary / context / summary
    summary_results: list[str] = field(default_factory=list)


class RuntimeDriver(Protocol):
    """Pluggable local agent runtime contract."""

    async def startup(self, spec: Any = None) -> None: ...
    async def shutdown(self) -> None: ...
    async def spawn(self, member: MemberSpec) -> None: ...
    async def shutdown_member(self, name: str) -> None: ...
    async def status(self, name: str) -> str: ...
    async def dispatch(
        self, name: str, text: str, requester: str, bridge: "TeamBridge"
    ) -> AsyncIterator[dict]: ...


class StubDriver:
    """Bootable no-op driver.

    Every dispatch yields a single event explaining the member is declared but
    the live runtime is not wired yet. Keeps the server + UI fully functional
    so the roster, chat, files and context views can be developed and verified
    independently of installed agent binaries.
    """

    def __init__(self) -> None:
        self._spawned: set[str] = set()

    async def startup(self, spec: Any) -> None:
        log.info("StubDriver.startup")

    async def shutdown(self) -> None:
        self._spawned.clear()

    async def spawn(self, member: MemberSpec) -> None:
        self._spawned.add(member.name)
        log.info("StubDriver.spawn %s (backend=%s)", member.name, member.backend)

    async def shutdown_member(self, name: str) -> None:
        self._spawned.discard(name)

    async def status(self, name: str) -> str:
        return "ready" if name in self._spawned else "offline"

    async def dispatch(
        self, name: str, text: str, requester: str, bridge: "TeamBridge"
    ) -> AsyncIterator[dict]:
        yield {
            "type": "text",
            "text": (
                f"[{name}] runtime driver is a stub; "
                f"the roster is correct, but the live team drive is not wired yet. "
                f"Prompt was: {text[:200]}"
            ),
        }


class TeamBridge:
    """Owns the team spec, the driver, and per-member turn records.

    One bridge per channel. The ``channel_id`` is the team/namespace key into
    the shared DataStore + Hub; ``project_dir`` is the cwd the agent subprocess
    inherits (each channel = its own project window).
    """

    def __init__(
        self,
        roster: ChannelRoster,
        store: DataStore,
        hub: Hub,
        *,
        channel_id: str,
        project_dir: "Any",
        config: "Any" = None,
        installations: "Any" = None,
        settings: "Any" = None,
        proactive_enabled: bool = False,
        proactive_agents: list[str] | None = None,
        proactive_interval_minutes: int = 0,
        agent_wakeup_enabled: bool = True,
    ) -> None:
        self.roster = roster
        self.store = store
        self.hub = hub
        self.channel_id = channel_id  # shared store keys by this
        self.team_name = channel_id
        self.project_dir = project_dir
        # project_dir is the shared code cwd; channel_id owns all chat
        # artifacts so two chats can safely point at the same repository.
        self._group_dir = migrate_channel_group_dir(project_dir, channel_id)
        self._trace_dir = self._group_dir / "traces"
        self._group_dir.mkdir(parents=True, exist_ok=True)
        self._turns: dict[str, list[TurnRecord]] = {}
        self._active_turns: dict[str, TurnRecord] = {}
        self._member_locks: dict[str, asyncio.Lock] = {}
        self._dispatch_tasks: dict[str, asyncio.Task] = {}
        self._scheduled_members: dict[str, int] = {}
        self._pending_tasks: set[asyncio.Task] = set()
        self._retrying: set[str] = set()
        self._resetting = False
        self._member_health: dict[str, dict] = {}
        self.proactive_enabled = bool(proactive_enabled)
        self.agent_wakeup_enabled = agent_wakeup_enabled
        self.proactive_agents = set(proactive_agents or [])
        self.proactive_interval_minutes = max(0, int(proactive_interval_minutes or 0))
        self._proactive_pending: dict[str, TurnRecord] = {}
        self._proactive_task: asyncio.Task | None = None
        self._proactive_cursor: str | None = None
        self.driver: RuntimeDriver = CliDriver(
            channel_id=channel_id, project_dir=str(project_dir), installations=installations, settings=settings
        )
        # wire model-spec resolver so the driver can pull a bound model's
        # base_url + api_key from the global catalog.
        if config is not None and isinstance(self.driver, CliDriver):
            self.driver.set_model_resolver(
                lambda binding, backend: config.model_for_binding(binding, backend)
            )
        # pending notice-change proposals from agents (awaiting user approval)
        self._notice_proposals: list[dict] = []
        self._coordination_continuations: dict[str, asyncio.Task] = {}

    # ---------- lifecycle ----------
    async def startup(self) -> None:
        self._restore_turns()
        await self.driver.startup(None)
        # pre-spawn declared external members (recorded as ready/offline by stub)
        for m in self.roster.agent_members:
            try:
                await self.driver.spawn(m)
            except Exception as exc:
                log.warning("spawn %s failed: %s", m.name, exc)
        self._proactive_cursor = await self._latest_human_message_id()
        self._ensure_proactive_task()

    async def shutdown(self) -> None:
        current = asyncio.current_task()
        running = [t for t in self._pending_tasks if t is not current]
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        if self._proactive_task is not None:
            self._proactive_task.cancel()
            with contextlib_suppress_cancel():
                await self._proactive_task
            self._proactive_task = None
        await self.driver.shutdown()

    # ---------- member ops ----------
    async def member_status(self, name: str) -> str:
        return await self.driver.status(name)

    def member_health(self, name: str) -> dict:
        return dict(self._member_health.get(name, {"state": "ready", "detail": "", "updated_at": 0}))

    def _set_member_health(self, name: str, state: str, detail: str = "") -> None:
        self._member_health[name] = {"state": state, "detail": str(detail or "")[:500], "updated_at": time.time()}

    @staticmethod
    def _error_health_state(detail: str) -> str:
        """Normalize provider failures so quota exhaustion is actionable."""
        text = str(detail or "").lower()
        quota_markers = (
            "quota", "rate limit", "rate_limit", "resource_exhausted", "resource exhausted",
            "too many requests", "429", "credits", "billing", "payment required",
            "配额", "额度", "限流", "余额",
        )
        return "quota_exhausted" if any(marker in text for marker in quota_markers) else "error"

    async def spawn_member(self, name: str) -> None:
        m = self.roster.member(name)
        if m is None or m.kind != "external_cli":
            return
        await self.driver.spawn(m)

    async def spawn_member_spec(self, m: MemberSpec) -> None:
        """Spawn a member from a spec (used when adding members at runtime).

        Also refreshes the bridge's roster snapshot so the new member is
        resolvable for subsequent dispatches.
        """
        if m.kind != "external_cli":
            return
        if self.roster.member(m.name) is None:
            self.roster.members.append(m)
        await self.driver.spawn(m)

    async def shutdown_member(self, name: str) -> None:
        await self.driver.shutdown_member(name)
        # drop from roster snapshot so the UI member list reflects removal
        self.roster.members = [x for x in self.roster.members if x.name != name]

    # ---------- event-driven proactive wake-up ----------
    def set_proactive_config(self, enabled: bool, agents: list[str] | None = None, interval_minutes: int = 0) -> None:
        self.proactive_enabled = bool(enabled)
        self.proactive_agents = set(agents or [])
        self.proactive_interval_minutes = max(0, int(interval_minutes or 0))
        if self._proactive_task is not None:
            self._proactive_task.cancel()
            self._proactive_task = None
        self._ensure_proactive_task()

    def _ensure_proactive_task(self) -> None:
        if self.proactive_enabled and self.proactive_interval_minutes > 0 and self._proactive_task is None:
            self._proactive_task = asyncio.create_task(self._proactive_loop(), name=f"proactive-loop-{self.channel_id}")

    async def _proactive_loop(self) -> None:
        try:
            while self.proactive_enabled and self.proactive_interval_minutes > 0:
                await asyncio.sleep(self.proactive_interval_minutes * 60)
                await self.trigger_proactive_scans_if_new()
        except asyncio.CancelledError:
            raise

    async def _latest_human_message_id(self) -> str | None:
        messages = await self.store.list_messages(self.channel_id, limit=2000)
        for message in reversed(messages):
            if message.get("author_kind") == "human":
                return str(message.get("id") or "") or None
        return None

    async def trigger_proactive_scans_if_new(
        self, *, manual: bool = False, members: list[str] | None = None,
    ) -> dict:
        """Run on explicit request, or when automatic scans have new messages."""
        known = {member.name for member in self.roster.agent_members}
        if members is not None and not set(members) <= known:
            raise ValueError("巡查成员必须属于当前频道")
        selected = (set(members) or known) if members is not None else (self.proactive_agents or known)
        latest = await self._latest_human_message_id()
        has_new = latest is not None and latest != self._proactive_cursor
        if not manual and not has_new:
            return {"triggered": [], "has_new_messages": False, "reason": "no_new_messages"}
        already_scheduled = sorted(selected & self._proactive_pending.keys())
        triggered = self.trigger_proactive_scans(allow_disabled=manual, selected=selected)
        if triggered and latest is not None:
            self._proactive_cursor = latest
        reason = "scheduled" if triggered else "already_scheduled" if already_scheduled else "no_selected_members"
        return {
            "triggered": triggered,
            "already_scheduled": already_scheduled,
            "has_new_messages": has_new,
            "reason": reason,
            "runs": [
                self._run_summary(self._proactive_pending[name])
                for name in [*triggered, *already_scheduled]
                if name in self._proactive_pending
            ],
        }

    def trigger_proactive_scans(
        self, *, exclude: set[str] | None = None, allow_disabled: bool = False, selected: set[str] | None = None,
    ) -> list[str]:
        """Queue one read-only scan per target, including busy targets when requested manually."""
        if self._resetting or (not self.proactive_enabled and not allow_disabled):
            return []
        excluded = exclude or set()
        if selected is None:
            selected = self.proactive_agents or {member.name for member in self.roster.agent_members}
        scheduled: list[str] = []
        for member in list(self.roster.agent_members):
            if (
                member.name not in selected
                or member.name in excluded
                or member.name in self._proactive_pending
                or (member.name in self._active_turns and not allow_disabled)
            ):
                continue
            self._proactive_pending[member.name] = TurnRecord(
                turn_id=uuid.uuid4().hex[:12], member=member.name, requester="system",
                prompt="主动巡查", status="queued", started_at=time.time(), proactive=True,
            )
            task = asyncio.create_task(self._run_proactive_scan(member), name=f"proactive-scan-{member.name}")
            self._pending_tasks.add(task)
            task.add_done_callback(self._pending_tasks.discard)
            scheduled.append(member.name)
        return scheduled

    async def _run_proactive_scan(self, member: "MemberSpec") -> None:
        turn = self._proactive_pending[member.name]
        try:
            await self._publish_run(turn)
            await self._proactive_scan(member)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("proactive scan %s failed: %s", member.name, exc)
            turn.status, turn.detail, turn.ended_at = "error", str(exc), time.time()
            if turn not in self._turns.setdefault(member.name, []):
                self._turns[member.name].append(turn)
            self._persist_turn(turn)
            await self._publish_run(turn)
        finally:
            self._proactive_pending.pop(member.name, None)

    async def _proactive_scan(self, member: "MemberSpec") -> None:
        """One proactive scan turn for one agent."""
        transcript_dir = self._group_dir / "transcript"
        scope = member.responsibility or member.role or member.display_name or "本群角色"
        if self.roster.coordinator_name == member.name:
            scope += "；统筹频道目标、成员分工、尚未解决的依赖、执行进度和成果汇总。"
        notice_path = self._group_dir / "notice.md"
        notice = self.roster.notice
        try:
            if notice_path.is_file():
                notice = notice_path.read_text(encoding="utf-8").strip()
        except OSError:
            log.warning("could not load notice for proactive scan in %s", self.channel_id)
        prompt = (
            "【主动巡查】你的职责范围：" + scope + "\n\n"
            f"请查看 {transcript_dir}/ 下**最近一天的**群聊记录（先 cat 今天的那份，"
            "如果没有再 cat 昨天的，仅限今天和昨天两份，不要翻更早的历史）。如果"
            "发现属于你职责范围内、且尚未被处理或响应的事项（如果你之前已经就某事"
            "提议过且用户尚未回复，不必重复提议），\n"
            "如果当前没有聊天记录，请根据群公告、项目背景和只读检查能取得的信息巡查。\n"
            "**只做调查（不改代码、不写文件、不启动待办任务）**，只在群里"
            "发一条消息：简要说明你注意到了什么，并询问用户是否要你处理。\n\n"
            "如果没有发现属于你职责范围内需要响应的事项，只回复 `[NO_ACTION]`，"
            "不要发其他任何消息。"
        )
        if self.roster.background:
            prompt += f"\n\n【项目背景】\n{self.roster.background[:8000]}"
        if notice:
            prompt += f"\n\n【群公告】\n{notice[:8000]}"
        await self.dispatch_turn(
            member.name, prompt, requester="system", proactive=True,
            queued_turn=self._proactive_pending[member.name],
        )

    # ---------- dispatch a turn ----------
    def schedule_turn(self, name: str, text: str, **kwargs) -> asyncio.Task:
        self._scheduled_members[name] = self._scheduled_members.get(name, 0) + 1
        task = asyncio.create_task(self.dispatch_turn(name, text, **kwargs))
        self._pending_tasks.add(task)

        def finished(completed: asyncio.Task) -> None:
            self._pending_tasks.discard(completed)
            self._scheduled_members[name] -= 1
            if not self._scheduled_members[name]:
                del self._scheduled_members[name]

        task.add_done_callback(finished)
        return task

    def schedule_primary_fallback(
        self,
        primary_name: str,
        reader_tasks: list[asyncio.Task],
        text: str,
        *,
        requester: str,
        quotes: list | None = None,
        message_id: str = "",
        allow_delegation: bool = False,
    ) -> asyncio.Task:
        """Let recent speakers answer first; only invoke primary if every reader stays silent."""

        async def _wait_and_fallback() -> None:
            results = await asyncio.gather(*reader_tasks, return_exceptions=True)
            if self._resetting:
                return
            replied = any(
                isinstance(turn, TurnRecord) and bool(turn.reply_id)
                for turn in results
            )
            if replied:
                return
            self.schedule_turn(
                primary_name,
                text,
                requester=requester,
                quotes=quotes,
                message_id=message_id,
                allow_delegation=allow_delegation,
                wake_chain=WakeChain().for_root(primary_name),
                delivery="primary",
            )

        task = asyncio.create_task(_wait_and_fallback(), name=f"primary-fallback-{message_id or primary_name}")
        self._pending_tasks.add(task)
        task.add_done_callback(self._pending_tasks.discard)
        return task

    async def dispatch_turn(
        self, member_name: str, text: str, *, requester: str,
        quotes: list | None = None, proactive: bool = False,
        message_id: str = "", parent_turn_id: str = "", allow_delegation: bool = False,
        wake_chain: WakeChain | None = None,
        queued_turn: TurnRecord | None = None,
        delivery: str = "direct", summary_results: list[str] | None = None,
        coordination_round: int = 0,
    ) -> TurnRecord | None:
        """Serialize each member's turns, keeping it active through final persistence."""
        if self._resetting:
            return None
        task = asyncio.current_task()
        self._pending_tasks.add(task)
        lock = self._member_locks.setdefault(member_name, asyncio.Lock())
        try:
            async with lock:
                self._dispatch_tasks[member_name] = task
                try:
                    return await self._dispatch_turn(
                        member_name, text, requester=requester, quotes=quotes, proactive=proactive,
                        message_id=message_id, parent_turn_id=parent_turn_id, allow_delegation=allow_delegation,
                        wake_chain=wake_chain or WakeChain({member_name}),
                        queued_turn=queued_turn,
                        delivery=delivery, summary_results=summary_results,
                        coordination_round=coordination_round,
                    )
                except asyncio.CancelledError:
                    turn = self._active_turns.get(member_name)
                    if turn:
                        turn.status, turn.ended_at = "cancelled", time.time()
                        turn.detail = "任务已停止"
                        self._set_member_health(member_name, "cancelled", "任务已停止")
                        event = {"type": "turn_end", "member": member_name, "turn_id": turn.turn_id, "status": "cancelled"}
                        ready = {"type": "status", "member": member_name, "turn_id": turn.turn_id, "status": "cancelled"}
                        turn.events.extend([event, ready])
                        self._persist_turn(turn)
                        await self.hub.emit_member_event(self.channel_id, member_name, event)
                        await self.hub.emit_member_event(self.channel_id, member_name, ready)
                        await self._publish_run(turn)
                    raise
                finally:
                    self._active_turns.pop(member_name, None)
                    self._dispatch_tasks.pop(member_name, None)
        finally:
            self._pending_tasks.discard(task)

    async def cancel_member_turn(self, name: str) -> bool:
        """Cancel the active turn and wait until its trace and child cleanup finish."""
        task = self._dispatch_tasks.get(name)
        if task is None:
            return False
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return True

    async def respond_to_input(self, name: str, request_id, result: dict, *, turn_id: str | None = None) -> None:
        turn = self._active_turns.get(name)
        request = next((event for event in self.pending_inputs(name) if event["request_id"] == str(request_id)), None)
        if turn is None or request is None or (turn_id is not None and turn.turn_id != turn_id):
            raise ValueError("确认请求已过期或已处理")
        outcome = result.get("outcome")
        outcome = outcome if isinstance(outcome, dict) else {}
        selected = outcome.get("optionId")
        denied = result.get("action") in ("cancel", "decline") or outcome.get("outcome") in ("rejected", "cancelled")
        if request["kind"] == "permission" and outcome == {"outcome": "cancelled"}:
            denied = True
        elif request["kind"] == "permission" and (turn_id is not None or selected is not None):
            options = request["payload"].get("options", [])
            option = next((option for option in options if option.get("optionId") == selected), None)
            if outcome.get("outcome") != "selected" or option is None:
                raise ValueError("请选择此命令请求中提供的选项")
            denied = str(option.get("kind", "")).startswith("reject")
        await self.driver.respond_request(name, request_id, result)
        event = {"type": "input_resolved", "request_id": str(request_id), "member": name,
                 "turn_id": turn.turn_id, "resolution": "denied" if denied else "answered"}
        turn.events.append(event)
        if self._active_turns.get(name) is turn and not turn.ended_at:
            turn.status = "waiting" if self.pending_inputs(name) else "running"
            self._set_member_health(name, turn.status, "已收到确认")
        await self.hub.emit_member_event(self.channel_id, name, event)
        await self._publish_run(turn)

    def pending_inputs(self, name: str) -> list[dict]:
        turn = self._active_turns.get(name)
        client = getattr(self.driver, "_acp_clients", {}).get(name)
        if turn is None or client is None:
            return []
        pending = getattr(client, "_inputs", {})
        return [event for event in turn.events if event.get("type") == "input_request" and str(event.get("request_id")) in pending]

    def _run_summary(self, turn: TurnRecord) -> dict:
        active = not turn.ended_at and self._active_turns.get(turn.member) is turn
        return {
            "turn_id": turn.turn_id, "member": turn.member, "message_id": turn.message_id,
            "requester": turn.requester, "wakeups": turn.wakeups,
            "proactive": turn.proactive,
            "delivery": turn.delivery,
            "reply_id": turn.reply_id, "parent_turn_id": turn.parent_turn_id,
            "prompt": turn.prompt, "status": turn.status, "detail": turn.detail,
            "draft": turn.draft if active else "", "updated_at": turn.updated_at,
            "started_at": turn.started_at, "ended_at": turn.ended_at, "tool_calls": turn.tool_calls,
            "policy_denials": turn.policy_denials,
            "pending_inputs": self.pending_inputs(turn.member) if active else [],
        }

    async def _publish_run(self, turn: TurnRecord) -> None:
        turn.updated_at = time.time()
        await self.hub.emit_member_event(self.channel_id, turn.member, {
            "type": "task_run", "run": self._run_summary(turn),
        })

    async def _task_events(
        self, turn: TurnRecord, prompt: str, wake_chain: WakeChain, *, proactive: bool,
        coordination_round: int = 0,
    ) -> AsyncIterator[dict]:
        names = [
            member.name for member in self.roster.agent_members
            if member.name != turn.member and wake_chain.can_claim(member.name)
        ]
        coordinating = turn.member == self.roster.coordinator_name
        can_assign = (
            not proactive
            and turn.delivery not in {"context", "context_fallback"}
            and (
                turn.delivery != "summary"
                or (coordinating and coordination_round < MAX_COORDINATION_ROUNDS)
            )
        )
        auto_wakeup = self.agent_wakeup_enabled and can_assign
        can_delegate = can_assign and bool(names) and (auto_wakeup or turn.allow_delegation)
        if can_delegate and turn.delivery != "summary":
            prompt += (
                "\n\n【本轮团队协作】可唤醒的同频道成员：" + "、".join(f"@{name}" for name in names)
                + "\n任务需要其他人的职责时，先委派给相应成员，再根据返回结果汇报。每次最多委派三个明确任务。"
                + ("\n要实际派活或回呼，请把「@成员ID 具体任务」单独写一行（也可加列表符号或加粗）。仅提及不唤醒时把 @ 放在正文中间。"
                   if auto_wakeup else
                   '\n用独立的 [DELEGATE][{"member":"成员ID","task":"具体任务"}][/DELEGATE] 提交。')
                + "\n需要对方执行的任务请在群聊回复里提交，计划文件用于查阅。以系统反馈的实际派发结果为准。"
            )
            if coordinating:
                prompt += (
                    "\n你是统筹者，先分析用户问题和成员名册中的角色、能力背景与职责。简单问题直接回答；需协作时，"
                    "挑选最合适的成员，将任务拆成边界清楚、可独立执行的子任务，标明目标、所需资料、交付物和验收标准。"
                    "并行安排互不冲突的工作；对共享文件或代码明确责任，避免重复分工。提交任务后等待实际执行结果，"
                    "核对不同成员的结论：如果存在遗漏、错误或需要补充验证，可自主继续追问或要求返工；确认达标后直接向用户输出最终汇报。"
                )
        collected: list[str] = []
        async for event in self.driver.dispatch(turn.member, prompt, turn.requester, self):
            if event.get("type") == "text":
                collected.append(event["text"])
            yield event
        if turn.delivery in {"primary", "summary"} and _is_no_action("".join(collected)) and turn.status not in {"error", "cancelled"}:
            collected.clear()
            yield {"type": "reply_retry", "text": "正在补充对用户的回复"}
            clarification = f"用户需要明确的文字回复。请对这项请求给出直接且真实的答复，无法完成时说明原因。\n\n{turn.prompt}"
            async for event in self.driver.dispatch(turn.member, clarification, turn.requester, self):
                if event.get("type") == "text":
                    collected.append(event["text"])
                yield event
        if not can_delegate or turn.status in {"error", "cancelled"} or not (self.agent_wakeup_enabled or turn.allow_delegation):
            return
        all_results: list[str] = list(turn.summary_results)
        round_num = coordination_round
        current_message = "".join(collected)
        while True:
            try:
                requests = parse_handoffs(current_message, allow_mentions=auto_wakeup and self.agent_wakeup_enabled)
            except ValueError as error:
                yield {"type": "error", "error": str(error)}
                return
            if not requests:
                return
            eligible = {member.name for member in self.roster.agent_members} - {turn.member}
            seen_in_reply: set[str] = set()
            waiting: dict[str, asyncio.Task] = {}
            handoffs: list[dict] = []
            round_results: list[str] = []
            has_queued = False
            for name, task in requests:
                if len(handoffs) >= MAX_HANDOFFS_PER_REPLY:
                    break
                if name not in eligible or name in seen_in_reply:
                    continue
                seen_in_reply.add(name)
                if not wake_chain.claim(name):
                    round_results.append(wake_chain.skip_reason(name))
                    continue
                lock = self._member_locks.get(name)
                queued = bool(self._scheduled_members.get(name) or (lock and lock.locked()))
                has_queued = has_queued or queued
                child = self.schedule_turn(
                    name, task[:8000], requester=turn.member, message_id=turn.message_id,
                    parent_turn_id=turn.turn_id,
                    wake_chain=wake_chain.for_child(name, waiting=coordinating or not queued),
                )
                handoffs.append({"member": name, "status": "queued" if queued else "dispatched"})
                if queued and not coordinating:
                    round_results.append(f"@{name} 已排队，将在当前任务后处理。")
                else:
                    waiting[name] = child
            if not handoffs:
                if round_results:
                    yield {"type": "wakeup_skipped", "text": round_results[0]}
                if round_num > coordination_round:
                    all_results.extend(round_results)
                    yield {"type": "reply_retry", "text": "已达到协作上限，正在汇总最终答复"}
                    final_prompt = self._coordination_report_prompt(
                        turn, all_results, _visible_draft(current_message).strip(),
                    )
                    final_chunks: list[str] = []
                    async for event in self.driver.dispatch(turn.member, final_prompt, turn.requester, self):
                        if event.get("type") == "text" and str(event.get("text") or "").strip():
                            final_chunks.append(event["text"])
                        yield event
                    if _is_no_action("".join(final_chunks)) and turn.status != "cancelled":
                        yield {"type": "follow_up_fallback", "results": list(all_results)}
                return
            round_num += 1
            targets = "、".join(f'@{item["member"]}' for item in handoffs)
            round_label = f"（第 {round_num} 轮）" if round_num > 1 else ""
            yield {"type": "delegating", "text": f"已派给 {targets}{round_label}", "wakeups": handoffs}
            notes = _visible_draft(current_message).strip()
            if coordinating and has_queued:
                # Release the coordinator's member lock while queued teammates
                # finish earlier work. A separate summary turn waits for actual
                # results, avoiding cross-task lock cycles and premature reports.
                continuation = asyncio.create_task(
                    self._complete_coordination(
                        turn, waiting, all_results + round_results, notes,
                        wake_chain=wake_chain, round_num=round_num,
                        auto_wakeup=auto_wakeup,
                    ),
                    name=f"coordination-summary-{turn.turn_id}-r{round_num}",
                )
                self._coordination_continuations[turn.turn_id] = continuation
                self._pending_tasks.add(continuation)
                continuation.add_done_callback(lambda done, tid=turn.turn_id: (
                    self._pending_tasks.discard(done),
                    self._coordination_continuations.pop(tid, None) if self._coordination_continuations.get(tid) is done else None,
                ))
                yield {"type": "coordination_pending", "text": f"已安排 {targets}{round_label}，等待各成员完成子任务后汇总给你。"}
                return
            if waiting:
                round_results.extend(await self._completed_child_results(waiting))
            all_results.extend(round_results)
            claimable = [
                member.name for member in self.roster.agent_members
                if member.name != turn.member and wake_chain.can_claim(member.name)
            ]
            can_continue = (
                coordinating
                and round_num < MAX_COORDINATION_ROUNDS
                and bool(claimable)
                and turn.status not in {"error", "cancelled"}
            )
            follow_up = self._coordination_report_prompt(
                turn, all_results, notes,
                claimable=claimable if can_continue else None,
                round_num=round_num,
                max_rounds=MAX_COORDINATION_ROUNDS,
                auto_wakeup=auto_wakeup,
            )
            follow_up_chunks: list[str] = []
            async for event in self.driver.dispatch(turn.member, follow_up, turn.requester, self):
                if event.get("type") == "text":
                    follow_up_chunks.append(event["text"])
                yield event
            follow_up_text = "".join(follow_up_chunks)
            if _is_no_action(follow_up_text) and turn.status != "cancelled":
                yield {"type": "follow_up_fallback", "results": list(all_results)}
                return
            if not can_continue or turn.status in {"error", "cancelled"}:
                return
            current_message = follow_up_text

    @staticmethod
    async def _completed_child_results(children: dict[str, asyncio.Task]) -> list[str]:
        completed = await asyncio.gather(*children.values(), return_exceptions=True)
        return [
            (f"@{name} [{child.status}]：{child.reply or child.detail or '无输出'}"[:6000]
             if isinstance(child, TurnRecord) else f"@{name} 子任务已中断。")
            for name, child in zip(children, completed)
        ]

    @staticmethod
    def _coordination_report_prompt(
        turn: TurnRecord,
        results: list[str],
        notes: str,
        *,
        claimable: list[str] | None = None,
        round_num: int = 1,
        max_rounds: int = MAX_COORDINATION_ROUNDS,
        auto_wakeup: bool = True,
    ) -> str:
        if claimable:
            remaining_rounds = max(1, max_rounds - round_num)
            delegate_hint = (
                "把「@成员ID 具体追问或返工要求」单独写一行"
                if auto_wakeup else
                '用独立的 [DELEGATE][{"member":"成员ID","task":"具体追问或返工要求"}][/DELEGATE] 提交'
            )
            prompt = (
                f"原始任务：{turn.prompt}\n以下是本次派活结果（第 {round_num} 轮），请结合原问题与验收标准核对各成员的实际结论：\n"
                "- 如果结果已经完整准确、可以直接回答用户：请直接输出面向用户的最终汇总（先给明确答案，再说明完成内容、验证结果与尚未解决的问题），不要单独起行 @成员。\n"
                f"- 如果发现遗漏、错误、分歧，或需要继续追问、返工、补充核查：请{delegate_hint}发起下一轮协作"
                f"（当前可继续唤醒：{'、'.join(f'@{name}' for name in claimable)}；还剩 {remaining_rounds} 轮协作机会），系统会自动等待结果并再次回传给你。\n\n"
                + "\n\n".join(results or ["未找到可派发的有效子任务。"])[:18000]
            )
        else:
            prompt = (
                f"原始任务：{turn.prompt}\n以下是本次派活结果，请据实向用户汇报。"
                "结合原问题整合各成员的实际结论，核对分歧、证据和验收标准，先给明确答案，再说明完成内容、验证结果与尚未解决的问题。"
                "本轮汇报无需再次派活，请直接输出文字汇总；如果缺少或失败的子任务，请清楚说明。\n\n"
                + "\n\n".join(results or ["未找到可派发的有效子任务。"])[:18000]
            )
        if notes:
            prompt += f"\n\n你的前一轮分析及分工：\n{notes}"
        return prompt

    async def _complete_coordination(
        self,
        turn: TurnRecord,
        children: dict[str, asyncio.Task],
        results: list[str],
        notes: str,
        *,
        wake_chain: WakeChain | None = None,
        round_num: int = 1,
        auto_wakeup: bool = True,
    ) -> None:
        try:
            results.extend(await self._completed_child_results(children))
            if turn.status == "cancelled":
                return
            chain = wake_chain or WakeChain({turn.member})
            claimable = [
                member.name for member in self.roster.agent_members
                if member.name != turn.member and chain.can_claim(member.name)
            ]
            can_continue = (
                turn.member == self.roster.coordinator_name
                and round_num < MAX_COORDINATION_ROUNDS
                and bool(claimable)
                and (auto_wakeup or turn.allow_delegation)
            )
            report = await self.schedule_turn(
                turn.member,
                self._coordination_report_prompt(
                    turn, results, notes,
                    claimable=claimable if can_continue else None,
                    round_num=round_num,
                    max_rounds=MAX_COORDINATION_ROUNDS,
                    auto_wakeup=auto_wakeup,
                ),
                requester=turn.requester,
                message_id=turn.message_id,
                parent_turn_id=turn.turn_id,
                allow_delegation=turn.allow_delegation,
                wake_chain=chain,
                delivery="summary",
                summary_results=results,
                coordination_round=round_num,
            )
            if report is None:
                raise RuntimeError("未能启动统筹汇报")
            if report.status == "delegated":
                nested = self._coordination_continuations.get(report.turn_id)
                if nested is not None:
                    await nested
            turn.status = report.status
            turn.detail = "已收齐子任务结果并汇报" if report.status == "done" else report.detail
            turn.reply = report.reply
            turn.reply_id = report.reply_id or turn.reply_id
            turn.ended_at = report.ended_at or time.time()
        except asyncio.CancelledError:
            turn.status, turn.detail, turn.ended_at = "cancelled", "统筹汇报已停止", time.time()
            raise
        except Exception as exc:
            turn.status, turn.detail, turn.ended_at = "error", str(exc), time.time()
        finally:
            for event in reversed(turn.events):
                if event.get("type") == "turn_end":
                    event["status"] = turn.status
                    break
            self._persist_turn(turn)
            await self._publish_run(turn)

    async def task_runs(self) -> list[dict]:
        by_id = {turn.turn_id: turn for group in self._turns.values() for turn in group}
        by_id.update({turn.turn_id: turn for turn in self._proactive_pending.values()})
        turns = sorted(by_id.values(), key=lambda turn: turn.started_at)
        humans = {member.name for member in self.roster.members if member.kind == "human"}
        legacy = [turn for turn in turns if not turn.message_id and turn.requester in humans]
        recent = await self.store.list_messages(self.channel_id, 100) if legacy else []
        for turn in legacy:
            source = next((
                m for m in reversed(recent) if turn.member in m["mentions"]
                and turn.requester == m["author"]
                and 0 <= turn.started_at - m["created_at"] <= 2
                and strip_mentions(m["text"]) == turn.prompt
            ), None)
            if source:
                turn.message_id = source["id"]
                turn.quotes = [Quote(**quote) for quote in source.get("quotes", [])]
        last_scan = {turn.member: turn.turn_id for turn in turns if turn.proactive}
        return [
            self._run_summary(turn) for turn in turns
            if turn.message_id or last_scan.get(turn.member) == turn.turn_id or turn is self._active_turns.get(turn.member)
        ]

    def retry_turn(self, turn_id: str) -> None:
        turn = next((t for group in self._turns.values() for t in group if t.turn_id == turn_id), None)
        if turn is None or not turn.ended_at or turn.status not in {"error", "cancelled", "expired", "denied"}:
            raise ValueError("这轮任务当前无法重新发起")
        if self.roster.member(turn.member) is None:
            raise ValueError("成员已离开频道")
        if turn.proactive:
            if not self.trigger_proactive_scans(allow_disabled=True, selected={turn.member}):
                raise ValueError("该成员已在巡查队列中")
            return
        if turn_id in self._retrying or turn.member in self._dispatch_tasks:
            raise ValueError("该成员正在执行任务")
        self._retrying.add(turn_id)
        wake_chain = WakeChain({turn.member})
        if turn.message_id and not turn.parent_turn_id:
            done_members = {
                previous.member for group in self._turns.values() for previous in group
                if previous.message_id == turn.message_id and previous.status == "done" and previous.member != turn.member
            }
            wake_chain.mark_exhausted(done_members)
        task = self.schedule_turn(
            turn.member, turn.prompt, requester=turn.requester, quotes=turn.quotes,
            message_id=turn.message_id, parent_turn_id=turn.parent_turn_id, allow_delegation=turn.allow_delegation,
            wake_chain=wake_chain, delivery=turn.delivery, summary_results=turn.summary_results,
        )
        task.add_done_callback(lambda _: self._retrying.discard(turn_id))

    def context_digest(self, name: str) -> str:
        """Bounded local recovery context for protocols without native restore."""
        parts = [f"完整轨迹：{self._trace_dir}；聊天记录：{self._group_dir / 'transcript'}"]
        for turn in self._turns.get(name, [])[-6:]:
            parts.append(f"[{turn.turn_id} {turn.status}]\n任务：{turn.prompt[:700]}\n回复：{turn.reply[:1100]}")
        return "\n\n".join(parts)[-12000:]

    async def _dispatch_turn(
        self, member_name: str, text: str, *, requester: str,
        quotes: list | None = None, proactive: bool = False,
        message_id: str = "", parent_turn_id: str = "", allow_delegation: bool = False,
        wake_chain: WakeChain,
        queued_turn: TurnRecord | None = None,
        delivery: str = "direct", summary_results: list[str] | None = None,
        coordination_round: int = 0,
    ) -> TurnRecord:
        """Send ``text`` to the named agent member and stream its reply as chat.

        The driver yields uniform execution events (text / tool_call /
        tool_result / thinking / status / error / turn_start / turn_end).
        Each is recorded on the turn's timeline and pushed to the live member
        event channel so the context drawer updates in real time. Text events
        accumulate into one agent chat message, posted when the turn ends.

        ``quotes`` (if given) is injected as a quoted-message block ahead of
        the task text so the agent sees the referenced messages inline, with
        each quote's transcript id for a ``grep`` deep-dive into surrounding
        context. The quotes are NOT part of ``text`` (so they don't trigger
        @-mention dispatch on the quoted authors).

        ``proactive`` marks this as a proactive-scan turn: if the agent's
        reply is ``[NO_ACTION]`` (nothing in its responsibility scope), the
        reply is NOT posted to the chat — the agent stays silent.
        """
        turn = queued_turn or TurnRecord(
            turn_id=uuid.uuid4().hex[:12],
            member=member_name,
            requester=requester,
            prompt=text,
            started_at=time.time(),
            message_id=message_id, parent_turn_id=parent_turn_id,
            quotes=quotes or [], allow_delegation=allow_delegation,
            proactive=proactive,
            delivery=delivery, summary_results=summary_results or [],
        )
        turn.status = "running"
        turn.prompt = text
        self._turns.setdefault(member_name, []).append(turn)
        self._active_turns[member_name] = turn
        self._set_member_health(member_name, "running", "正在执行")

        # build the prompt the CLI actually receives: quote block + task text.
        # turn.prompt records only the task text (for the context drawer).
        prompt = text
        if quotes:
            prompt = self._format_quote_block(quotes, self._group_dir / "transcript") + "\n\n---\n\n" + text
        if delivery == "primary":
            prompt = ("【主 Agent 回复】用户这条消息未指定 @Agent，由你负责回应。结合问题与群内身份选择直接回答或组织协作；"
                      "需要其他成员时先分工、后汇总，最终必须向用户提供清楚的文字答复。简单交流直接回复。\n\n" + prompt)
        elif delivery == "context_fallback":
            prompt = ("【近期对话跟进】用户发了一条未指定 @ 的新消息，你最近在群中回复过。请结合你之前的回复和职责判断："
                      "如果这是延续你刚才的话题、或属于你的职责且你能直接回答，请正常给出清晰回复（一旦你回复，统筹者将不再重复作答）；"
                      "如果与你无关或不需要你发言，仅输出 [NO_ACTION] 保持静默，由统筹者/主 Agent 接手回应。\n\n" + prompt)
        elif delivery == "context":
            prompt = ("【近期对话跟进】这是用户的新消息，你最近在群中回复过。根据你之前的回复和职责判断是否值得回应。"
                      "有与自己相关的补充、澄清、纠错或实质性回答时简短回复；若其他成员正在处理且没有新增信息，仅输出 [NO_ACTION] 保持静默。"
                      "这次是上下文阅读，可选择回答；请避免重复执行任务、修改项目或继续唤醒成员。\n\n" + prompt)
        if parent_turn_id and delivery != "summary":
            if requester in wake_chain.active:
                source = f"这项任务由同频道成员 @{requester} 唤醒，对方正在等待你的结果并会自动汇总。请直接完成并回复结果，无需在行首再 @{requester}。"
            else:
                source = f"这项任务由同频道成员 @{requester} 唤醒（对方未阻塞等待本轮输出）。完成后如需对方继续统筹，可单独起一行「@{requester} 具体事项」唤醒对方。"
            if message_id:
                source += f" 本任务关联群聊消息 ID：{message_id}，需要时可查阅原始请求。"
            prompt = f"{source}\n\n{prompt}"

        # Tell the UI this agent is now running. Lifecycle events are also
        # stored in the trace so a completed run has a complete beginning and
        # end instead of only the tool payloads.
        running_event = {"type": "status", "member": member_name, "status": "running", "turn_id": turn.turn_id}
        start_event = {"type": "turn_start", "turn_id": turn.turn_id, "prompt": text}
        turn.events.extend([running_event, start_event])
        await self.hub.emit_member_event(self.team_name, member_name, running_event)
        await self.hub.emit_member_event(self.team_name, member_name, start_event)
        await self._publish_run(turn)

        reply_chunks: list[str] = []
        follow_up_fallback: list[str] = list(turn.summary_results)
        # snapshot files before the turn so we can detect new uploads (including categorized subfolders)
        files_dir = self._group_dir / "files"
        files_before = _scan_group_files(files_dir)
        try:
            async for ev in self._task_events(
                turn, prompt, wake_chain, proactive=proactive, coordination_round=coordination_round,
            ):
                etype = ev.get("type")
                if etype == "input_request":
                    turn.status = "waiting"
                    turn.detail = "等待你的确认"
                    self._set_member_health(member_name, "waiting", "等待你的确认")
                elif etype == "input_resolved":
                    turn.status = "waiting" if self.pending_inputs(member_name) else "running"
                    turn.detail = "确认已超时"
                    self._set_member_health(member_name, turn.status, turn.detail)
                elif etype == "error":
                    detail = str(ev.get("error") or "Agent 执行失败")
                    turn.detail = detail
                    self._set_member_health(member_name, self._error_health_state(detail), detail)
                elif etype == "cancelled":
                    self._set_member_health(member_name, "cancelled", str(ev.get("text") or "任务已停止"))
                # capture the backend session id for the summary card
                if etype == "session" and ev.get("session_id"):
                    turn.session_id = ev["session_id"]
                    # A native session id is runtime metadata, not a user
                    # visible execution step. Keeping it in the TurnRecord
                    # still lets the driver resume the conversation and the
                    # context API report it, without polluting the timeline.
                    continue
                # The driver emits its own lifecycle markers. Coalesce them
                # into the bridge-owned lifecycle so every event shares the
                # same trace id and the UI can group live + historical data.
                if etype == "follow_up_fallback":
                    follow_up_fallback = list(ev.get("results") or [])
                    continue
                if etype == "turn_start":
                    # Keep the bridge id as the public id. The subprocess may
                    # generate its own id, but exposing two ids made the live
                    # card fail to match the running turn summary.
                    continue
                if etype == "turn_end":
                    continue
                # Fill in member + turn_id on backend events. Some CLI
                # schemas omit both, which made the timeline hard to inspect
                # and impossible for the client to associate reliably.
                ev = {**ev, "member": member_name, "turn_id": ev.get("turn_id", turn.turn_id)}
                turn.events.append(ev)
                await self.hub.emit_member_event(self.team_name, member_name, ev)
                if etype == "text":
                    reply_chunks.append(ev.get("text", ""))
                    if time.time() - turn.updated_at >= 0.12:
                        turn.draft = _visible_draft("".join(reply_chunks))
                        if (proactive or turn.delivery in {"context", "context_fallback"}) and _is_no_action(turn.draft):
                            turn.draft = ""
                        await self._publish_run(turn)
                elif etype == "delegating":
                    reply_chunks.clear()
                    turn.draft = ""
                    turn.wakeups = [*turn.wakeups, *ev["wakeups"]]
                    turn.detail = str(ev["text"])
                elif etype == "reply_retry":
                    reply_chunks.clear()
                    turn.draft = ""
                    turn.detail = str(ev["text"])
                elif etype == "coordination_pending":
                    reply_chunks.clear()
                    reply_chunks.append(str(ev["text"]))
                    turn.status = "delegated"
                    turn.detail = "等待成员结果后自动汇报"
                elif etype == "wakeup_skipped":
                    turn.detail = str(ev["text"])
                elif etype == "tool_call":
                    turn.tool_calls += 1
                    turn.detail = "正在调用 " + str(ev.get("tool") or "工具")[:90]
                elif etype == "tool_result" and turn.status == "running":
                    turn.detail = "工具已返回，正在继续"
                elif etype == "permission_denied":
                    turn.policy_denials += 1
                    turn.detail = str(ev["text"])
                elif etype == "error":
                    turn.status = "error"
                elif etype == "cancelled":
                    turn.status = "cancelled"
                if etype in {"input_request", "input_resolved", "delegating", "coordination_pending", "reply_retry", "wakeup_skipped", "tool_call", "tool_result", "permission_denied", "error"}:
                    await self._publish_run(turn)
        except Exception as exc:
            turn.status = "error"
            turn.ended_at = time.time()
            health_state = self._error_health_state(str(exc))
            self._set_member_health(member_name, health_state, str(exc))
            err = f"[{member_name}] dispatch error: {exc}"
            turn.detail = str(exc)
            if turn.delivery not in {"context", "context_fallback"}:
                turn.reply = _format_follow_up_fallback(turn, turn.summary_results) if turn.summary_results else err
                turn.reply_id = await self._post_agent_message(member_name, turn.reply)
            error_event = {"type": "error", "turn_id": turn.turn_id, "member": member_name, "error": str(exc)}
            end_event = {"type": "turn_end", "turn_id": turn.turn_id, "member": member_name, "status": "error"}
            ready_event = {"type": "status", "member": member_name, "turn_id": turn.turn_id, "status": health_state}
            await self.hub.emit_member_event(
                self.team_name, member_name, error_event
            )
            await self.hub.emit_member_event(
                self.team_name, member_name, end_event
            )
            await self.hub.emit_member_event(
                self.team_name, member_name, ready_event
            )
            turn.events.extend([error_event, end_event, ready_event])
            self._persist_turn(turn)
            await self._publish_run(turn)
            return turn
        if turn.status not in ("error", "cancelled", "delegated"):
            turn.status = "done"
            self._set_member_health(member_name, "ready", "")
        elif turn.status == "delegated":
            self._set_member_health(member_name, "ready", "等待子任务结果")
        turn.ended_at = time.time()
        turn.reply = "".join(reply_chunks).strip()
        if (turn.delivery in {"primary", "summary"} or follow_up_fallback) and _is_no_action(turn.reply):
            turn.reply = ""
        if not turn.reply and turn.status == "done":
            _mark_incomplete(turn)
            if turn.status != "done":
                self._set_member_health(member_name, turn.status, turn.detail)
        if not turn.reply and follow_up_fallback and turn.status != "cancelled":
            turn.reply = _format_follow_up_fallback(turn, follow_up_fallback)
        # --- parse notice-change proposal ([NOTICE]...[/NOTICE]) ---
        proposal_text = None
        if turn.reply:
            import re
            m = re.search(r"\[NOTICE\](.*?)\[/NOTICE\]", turn.reply, re.DOTALL)
            if m:
                proposal_text = m.group(1).strip()
                turn.reply = re.sub(r"\s*\[NOTICE\].*?\[/NOTICE\]\s*", "", turn.reply, flags=re.DOTALL).strip()
        if turn.delivery in {"context", "context_fallback"} and _is_no_action(turn.reply):
            if turn.status == "done":
                turn.status, turn.detail = "skipped", "已阅读近期对话，选择静默"
            turn.reply = ""
        elif proactive and _is_no_action(turn.reply):
            if turn.status == "done":
                if turn.reply:
                    turn.status, turn.detail = "skipped", "巡查完成，暂无待跟进事项"
                    log.info("proactive scan %s: no action", member_name)
                else:
                    turn.status, turn.detail = "error", "Agent 没有返回巡查结果"
                    self._set_member_health(member_name, "error", turn.detail)
        else:
            if turn.delivery in {"primary", "summary"} and not turn.reply and turn.status != "cancelled":
                if turn.status == "done":
                    turn.status, turn.detail = "error", "未生成有效回复"
                    self._set_member_health(member_name, "error", turn.detail)
                turn.reply = f"已收到你的消息，但本轮未能完成答复（{turn.detail or '执行失败'}）。请查看执行记录或重试。"
            if turn.reply:
                turn.reply_id = await self._post_agent_message(member_name, turn.reply)
        # --- create notice proposal if agent proposed one ---
        if proposal_text:
            prop = {
                "id": uuid.uuid4().hex[:12],
                "proposed_by": member_name,
                "text": proposal_text,
                "status": "pending",
                "created_at": time.time(),
            }
            self._notice_proposals.append(prop)
            proposal_event = {
                "type": "notice_proposal", "member": member_name,
                "turn_id": turn.turn_id, "proposal": prop,
            }
            turn.events.append(proposal_event)
            await self.hub.emit_member_event(
                self.team_name, member_name, proposal_event
            )
        # --- detect new files uploaded during the turn ---
        files_after = _scan_group_files(files_dir)
        new_files = files_after - files_before
        if new_files:
            files_event = {
                "type": "files_changed", "member": member_name,
                "turn_id": turn.turn_id, "new_files": sorted(new_files),
            }
            turn.events.append(files_event)
            await self.hub.emit_member_event(
                self.team_name, member_name, files_event
            )
        # Always publish one canonical end marker. The old implementation
        # suppressed the driver's marker and only sometimes emitted its own,
        # leaving the UI with an incomplete-looking trace.
        end_event = {"type": "turn_end", "turn_id": turn.turn_id, "member": member_name, "status": turn.status}
        turn.events.append(end_event)
        await self.hub.emit_member_event(self.team_name, member_name, end_event)
        # back to ready now the turn is over
        terminal_status = self.member_health(member_name).get("state", "error") if turn.status in {"error", "expired", "denied", "cancelled"} else "ready"
        ready_event = {"type": "status", "member": member_name, "turn_id": turn.turn_id, "status": terminal_status}
        turn.events.append(ready_event)
        await self.hub.emit_member_event(self.team_name, member_name, ready_event)
        self._persist_turn(turn)
        await self._publish_run(turn)
        if isinstance(self.driver, CliDriver):
            self.driver.remember_summary(member_name, self.context_digest(member_name))
        return turn

    async def _post_agent_message(self, member_name: str, text: str) -> str:
        m = self.roster.member(member_name)
        msg = Message(
            id=uuid.uuid4().hex[:16],
            team=self.team_name,
            author=member_name,
            author_kind="external_cli",
            text=text,
            avatar=(m.avatar if m else "🤖"),
        )
        await self.store.append_message(msg)
        return msg.id

    @staticmethod
    def _format_quote_block(quotes: list, transcript_dir: Path) -> str:
        """Render quoted messages for injection into the agent prompt.

        Each quote shows its full text inline (no need to look) plus a
        transcript id pointer so the agent can ``grep`` for surrounding
        context if it wants the before/after of that message.
        """
        lines = ["[被引用的群消息]"]
        for q in quotes:
            qid = getattr(q, "id", "")
            qauthor = getattr(q, "author", "")
            qtext = getattr(q, "text", "")
            lines.append("> " + qtext)
            lines.append(
                f"（id: {qid}，作者: {qauthor}；完整上下文："
                f"rg -n -C 8 --fixed-strings 'id:{qid}' {transcript_dir}/）"
            )
            lines.append("")
        return "\n".join(lines)

    # ---------- context inspection / compress / clear ----------
    async def member_context(self, name: str) -> list[dict]:
        """Per-turn summary cards (one per dispatched turn)."""
        out = []
        for t in self._turns.get(name, []):
            elapsed = (t.ended_at - t.started_at) if t.ended_at and t.started_at else 0.0
            out.append(
                {
                    "turn_id": t.turn_id,
                    "prompt": t.prompt,
                    "reply": t.reply,
                    "status": t.status,
                    "event_count": len(t.events),
                    "tool_calls": t.tool_calls,
                    "started_at": t.started_at,
                    "ended_at": t.ended_at,
                    "elapsed": round(elapsed, 2),
                    "session_id": t.session_id,
                    "message_id": t.message_id,
                }
            )
        return out

    async def member_trace(self, name: str, turn_id: str) -> list[dict]:
        for t in self._turns.get(name, []):
            if t.turn_id == turn_id:
                return t.events
        safe_member = re.sub(r"[^A-Za-z0-9_.-]+", "_", name)
        if not re.fullmatch(r"[a-f0-9]{12}", turn_id) or safe_member in {"", ".", ".."}:
            return []
        for path in (self._group_dir / "archives").glob(f"*/traces/{safe_member}/{turn_id}.json"):
            try:
                return json.loads(path.read_text(encoding="utf-8")).get("events", [])
            except (OSError, ValueError):
                continue
        return []

    def _restore_turns(self) -> None:
        """Restore completed traces so a page/server restart does not erase them."""
        if not self._trace_dir.exists():
            return
        restored = 0
        for path in sorted(self._trace_dir.glob("*/*.json"), key=lambda p: p.stat().st_mtime):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("status") == "running":
                    continue
                turn = TurnRecord(
                    turn_id=str(data["turn_id"]),
                    member=str(data["member"]),
                    requester=str(data.get("requester", "")),
                    prompt=str(data.get("prompt", "")),
                    events=list(data.get("events") or []),
                    status=str(data.get("status", "done")),
                    reply=str(data.get("reply", "")),
                    started_at=float(data.get("started_at") or 0),
                    ended_at=float(data.get("ended_at") or 0),
                    tool_calls=int(data.get("tool_calls") or 0),
                    policy_denials=sum(e.get("type") == "permission_denied" for e in data.get("events") or []),
                    session_id=str(data.get("session_id") or ""),
                    message_id=str(data.get("message_id") or ""),
                    reply_id=str(data.get("reply_id") or ""),
                    parent_turn_id=str(data.get("parent_turn_id") or ""),
                    quotes=[Quote(**item) for item in data.get("quotes", [])],
                    allow_delegation=bool(data.get("allow_delegation")),
                    proactive=bool(data.get("proactive", str(data.get("prompt", "")).startswith("【主动巡查】"))),
                    delivery=str(data.get("delivery", "direct")),
                    summary_results=list(data.get("summary_results") or []),
                    wakeups=next((event["wakeups"] for event in data.get("events") or [] if event.get("type") == "delegating" and "wakeups" in event), []),
                    detail=str(data.get("detail") or ""),
                    updated_at=float(data.get("updated_at") or data.get("ended_at") or 0),
                )
            except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
                log.warning("could not restore trace %s", path)
                continue
            if turn.status == "done" and not turn.reply:
                _mark_incomplete(turn)
            if turn.status == "delegated":
                turn.status, turn.detail = "cancelled", "服务重启时统筹汇报尚未完成，可重新发起或查看已有成员回复"
            self._turns.setdefault(turn.member, []).append(turn)
            restored += 1
        if restored:
            log.info("restored %d agent traces for channel %s", restored, self.channel_id)
        # Upgrade installations that predate runtime.json. Once a state file
        # exists (even with no sessions), never resurrect cleared/compacted ids.
        if isinstance(self.driver, CliDriver) and not self.driver.has_saved_state:
            for name, turns in self._turns.items():
                latest = next((t.session_id for t in reversed(turns) if t.session_id), None)
                if latest:
                    self.driver.set_session(name, latest)

    def _persist_turn(self, turn: TurnRecord) -> None:
        """Write one completed turn atomically for durable context inspection."""
        safe_member = re.sub(r"[^A-Za-z0-9_.-]+", "_", turn.member) or "member"
        target_dir = self._trace_dir / safe_member
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{turn.turn_id}.json"
        tmp = target.with_suffix(".json.tmp")
        payload = {
            "turn_id": turn.turn_id,
            "member": turn.member,
            "requester": turn.requester,
            "prompt": turn.prompt,
            "events": turn.events,
            "status": turn.status,
            "reply": turn.reply,
            "started_at": turn.started_at,
            "ended_at": turn.ended_at,
            "tool_calls": turn.tool_calls,
            "session_id": turn.session_id,
            "message_id": turn.message_id,
            "reply_id": turn.reply_id,
            "parent_turn_id": turn.parent_turn_id,
            "quotes": [quote.to_dict() for quote in turn.quotes],
            "allow_delegation": turn.allow_delegation,
            "proactive": turn.proactive,
            "delivery": turn.delivery,
            "summary_results": turn.summary_results,
            "detail": turn.detail,
            "updated_at": turn.updated_at,
        }
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8")
            tmp.replace(target)
        except OSError as exc:
            log.warning("could not persist trace %s: %s", target, exc)

    def _delete_persisted_traces(self, member_name: str) -> None:
        """Remove durable trace files when the user clears/compacts context."""
        safe_member = re.sub(r"[^A-Za-z0-9_.-]+", "_", member_name) or "member"
        member_dir = self._trace_dir / safe_member
        if not member_dir.exists():
            return
        try:
            for path in member_dir.glob("*.json"):
                path.unlink()
            member_dir.rmdir()
        except OSError as exc:
            log.warning("could not clear persisted traces for %s: %s", member_name, exc)

    async def compact_member_context(self, name: str) -> dict:
        """Reseed a fresh CLI context with an extractive summary, retaining traces.

        This is a bounded local digest, not a model-generated summary. Recent
        prompts/results and errors are retained; full details remain in traces.
        """
        if name in self._active_turns:
            raise RuntimeError(f"agent is still running: {name}")
        turns = self._turns.get(name, [])
        session_id = None
        if isinstance(self.driver, CliDriver):
            session_id = self.driver.get_session(name)
        # Fit complete recent turn digests in a 12k-character budget rather
        # than truncating a whole history and accidentally losing the result.
        entries: list[str] = []
        used = 0

        def excerpt(text: str, limit: int) -> str:
            if len(text) <= limit:
                return text
            return text[:limit // 2] + "\n…（省略，详见原始轨迹）…\n" + text[-limit // 2:]

        for t in reversed(turns):
            errors = "\n".join(str(e.get("error", "")) for e in t.events if e.get("type") == "error")
            entry = (
                f"### Turn {t.turn_id} [{t.status}]\n"
                f"任务：{excerpt(t.prompt, 800)}\n"
                f"结果：{excerpt(t.reply, 1600)}\n"
            )
            if errors:
                entry += f"错误：{excerpt(errors, 400)}\n"
            if used + len(entry) > 11000:
                break
            entries.append(entry)
            used += len(entry)
        summary = (
            f"本地摘录摘要，保留最近 {len(entries)}/{len(turns)} 轮；细节可能省略。\n"
            f"完整执行轨迹：{self._trace_dir}\n"
            f"共享聊天记录：{self._group_dir / 'transcript'}\n\n"
            + "\n".join(reversed(entries))
        )
        if turns and isinstance(self.driver, CliDriver):
            self.driver.compact_session(name, summary)
        return {
            "name": name,
            "before_turns": len(turns),
            "after_turns": len(turns),
            "summary_chars": len(summary) if turns else 0,
            "traces_preserved": True,
            "session_was": session_id,
            "note": "local extractive summary retained for the next session; original traces preserved",
        }

    async def clear_member_context(self, name: str) -> dict:
        """Clear a member's context entirely — next @ starts a fresh session."""
        if name in self._active_turns:
            raise RuntimeError(f"agent is still running: {name}")
        self._turns.pop(name, None)
        self._active_turns.pop(name, None)
        if isinstance(self.driver, CliDriver):
            self.driver.clear_session(name)
        self._delete_persisted_traces(name)
        return {"name": name, "cleared": True}

    async def reset_conversation(self, *, archive: bool = False) -> dict:
        """Start a fresh conversation for every agent in this channel.

        The project directory, group files, notice and code are intentionally
        left alone.  Only the chat transcript is cleared by the route; this
        method resets the agent-side conversation state and execution traces
        so the next @mention cannot resume an earlier CLI thread.
        """
        if self._resetting or self._pending_tasks or self._active_turns:
            raise RuntimeError("请等待正在执行或排队的任务结束")
        self._resetting = True
        try:
            return await self._reset_conversation(archive=archive)
        finally:
            self._resetting = False

    async def _reset_conversation(self, *, archive: bool) -> dict:
        previous_turns = sum(len(turns) for turns in self._turns.values())
        previous_sessions = 0
        archived = None
        if isinstance(self.driver, CliDriver):
            for member in self.roster.agent_members:
                await self.driver.close_member_runtime(member.name)
        if archive:
            reset_runtime = self.driver.clear_all_sessions if isinstance(self.driver, CliDriver) else lambda: 0
            runs = await self.task_runs()
            archived, previous_sessions = await self.store.archive_conversation(
                self.channel_id, self._trace_dir, runs, reset_runtime,
            )
        elif isinstance(self.driver, CliDriver):
            previous_sessions = self.driver.clear_all_sessions()

        self._turns.clear()
        self._active_turns.clear()
        self._notice_proposals.clear()
        self._member_health.clear()

        import shutil
        if not archive:
            shutil.rmtree(self._trace_dir, ignore_errors=True)

        return {
            "conversation_reset": True,
            "turns_cleared": previous_turns,
            "sessions_cleared": previous_sessions,
            "files_preserved": True,
            "notice_preserved": True,
            "archive_id": archived,
        }

    # ---------- notice proposals ----------
    def get_proposals(self) -> list[dict]:
        return [p for p in self._notice_proposals if p["status"] == "pending"]

    async def approve_proposal(self, pid: str) -> dict | None:
        for p in self._notice_proposals:
            if p["id"] == pid and p["status"] == "pending":
                p["status"] = "approved"
                # apply the notice via the registry (set by channels.py)
                return p
        return None

    async def reject_proposal(self, pid: str) -> dict | None:
        for p in self._notice_proposals:
            if p["id"] == pid and p["status"] == "pending":
                p["status"] = "rejected"
                return p
        return None


_NO_ACTION_MARKERS = ("[no_action]", "[no action]", "no_action", "(no_action)")


def _visible_draft(text: str) -> str:
    for tag in ("[DELEGATE]", "[NOTICE]"):
        if tag in text:
            text = text.split(tag, 1)[0]
        else:
            for size in range(len(tag) - 1, 0, -1):
                if text.endswith(tag[:size]):
                    text = text[:-size]
                    break
    return text[-5000:]


def _format_follow_up_fallback(turn: TurnRecord, results: list[str]) -> str:
    reason = turn.detail or "汇总阶段未返回文本"
    lines = [f"【降级汇总】本轮汇总未完整完成（{reason}），以下是已收到的成员结果："]
    for item in results:
        text = item.strip()
        if len(text) > 1200:
            text = text[:1200] + "…"
        lines.append(f"- {text}")
    return "\n".join(lines)[:6000]


def _mark_incomplete(turn: TurnRecord) -> None:
    answers = {
        event.get("request_id"): event.get("resolution")
        for event in turn.events if event["type"] == "input_resolved"
    }
    requests = {event.get("request_id") for event in turn.events if event["type"] == "input_request"}
    if "expired" in answers.values() or requests.difference(answers):
        turn.status, turn.detail = "expired", "确认请求未得到响应，任务已结束"
    elif turn.policy_denials:
        turn.status, turn.detail = "denied", "成员工具权限拒绝了请求，任务已结束"
    elif "denied" in answers.values():
        turn.status, turn.detail = "denied", "请求已拒绝，任务已结束"


def _scan_group_files(files_dir: Path) -> set[str]:
    if not files_dir.exists():
        return set()
    root = files_dir.resolve()
    found: set[str] = set()
    for path in files_dir.rglob("*"):
        if not path.is_file() or path.is_symlink() or path.name.endswith(".groupchat.tmp"):
            continue
        if not path.resolve().is_relative_to(root):
            continue
        rel = path.relative_to(files_dir)
        if any(part.startswith(".") for part in rel.parts):
            continue
        found.add(rel.as_posix())
    return found


def _is_no_action(reply: str) -> bool:
    """Check if a proactive-scan reply means 'nothing to do' (be silent)."""
    marker = reply.strip().lower().strip("`").strip()
    return not marker or marker in _NO_ACTION_MARKERS


@contextlib.contextmanager
def contextlib_suppress_cancel():
    """Suppress only CancelledError, let other exceptions through."""
    try:
        yield
    except asyncio.CancelledError:
        pass
