import { useEffect, useRef, useState } from "react";
import { useChat, type InputRequest, type MemberEvent } from "../../stores/chat";
import { api, errorText } from "../../workspace-api";
import { InputRequestCard } from "./InputRequestCard";
import { Icon, type IconName } from "../Icon";
import { AgentIcon } from "../AgentIcon";
import { confirmAction, toast } from "../../feedback";
import { registerOverlay } from "../../overlay";
import { buildTraceItems, type TraceItem } from "./tracePresentation";
import { memberLabel, memberSubline } from "../../member-display";

interface Turn {
  turn_id: string;
  prompt: string;
  reply?: string;
  status: string;
  event_count: number;
  tool_calls?: number;
  started_at?: number;
  ended_at?: number;
  elapsed?: number;
  session_id?: string;
}

const base = "/api";

export function MemberContextDrawer({ name, initialTurnId, onClose }: { name: string; initialTurnId?: string; onClose: () => void }) {
  const { compactContext, clearContext, fetchTrace, activeChannel, liveEvents, agentStatus, members } = useChat();
  const [turns, setTurns] = useState<Turn[]>([]);
  const [expandedTurn, setExpandedTurn] = useState<string | null>(null);
  const [events, setEvents] = useState<MemberEvent[]>([]);
  const [collapsedEvents, setCollapsedEvents] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState(false);
  const [traceLoading, setTraceLoading] = useState(false);
  const [traceError, setTraceError] = useState("");
  const [pendingInputs, setPendingInputs] = useState<InputRequest[]>([]);
  const [resolved, setResolved] = useState<Set<string>>(new Set());
  const [restoration, setRestoration] = useState("");
  const [stopBusy, setStopBusy] = useState(false);
  const [showTechnical, setShowTechnical] = useState(false);
  const liveListRef = useRef<HTMLDivElement>(null);
  const drawerRef = useRef<HTMLElement>(null);
  const scopeRef = useRef("");
  scopeRef.current = `${activeChannel}/${name}`;

  const liveForMe = liveEvents[name] || [];
  const liveItems = buildTraceItems(liveForMe, { technical: showTechnical });
  const historyItems = buildTraceItems(events, { technical: showTechnical });
  const status = agentStatus[name] || "offline";
  const isRunning = status === "running" || status === "waiting";
  const member = members.find((item) => item.name === name);
  const requestKey = (request: MemberEvent) => `${request.turn_id || ""}:${request.request_id}`;
  const requests = new Map<string, InputRequest>();
  for (const request of pendingInputs) requests.set(requestKey(request), request);
  const resolvedIds = new Set(resolved);
  for (const event of liveForMe) {
    if (event.type === "input_request" && typeof event.request_id === "string") requests.set(requestKey(event), event as InputRequest);
    if (event.type === "input_resolved" && typeof event.request_id === "string") resolvedIds.add(requestKey(event));
  }
  const visibleRequests = isRunning ? [...requests.values()].filter(request => !resolvedIds.has(requestKey(request))) : [];
  const liveTurnId = liveForMe.find((event) => event.type === "turn_start")?.turn_id;
  const showLive = isRunning && liveForMe.length > 0 && expandedTurn !== liveTurnId;
  const visibleTurns = turns
    .filter((turn) => !(showLive && turn.status === "running" && (!liveTurnId || turn.turn_id === liveTurnId)))
    .slice()
    .reverse();

  const load = async () => {
    if (!activeChannel) return;
    const scope = `${activeChannel}/${name}`;
    try {
      const json = await api(`/channels/${activeChannel}/members/${encodeURIComponent(name)}/context`);
      if (scopeRef.current !== scope) return;
      setTurns(json.turns || []);
      setPendingInputs(json.pending_inputs || []);
      if (json.restoration_mode) setRestoration(json.restoration_mode);
    } catch (error) { if (scopeRef.current === scope) setTraceError(errorText(error)); }
  };

  useEffect(() => {
    void load();
    const id = setInterval(load, 3000);
    return () => clearInterval(id);
  }, [name, activeChannel]);

  useEffect(() => {
    setExpandedTurn(null);
    setEvents([]);
    setTraceError("");
    setPendingInputs([]);
    setResolved(new Set());
    setRestoration("");
    setShowTechnical(false);
  }, [name, activeChannel]);

  useEffect(() => {
    if (initialTurnId) void openTurn(initialTurnId);
  }, [initialTurnId]);

  useEffect(() => {
    const list = liveListRef.current;
    if (list) list.scrollTop = list.scrollHeight;
  }, [liveForMe.length]);

  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const panel = drawerRef.current;
    const overlay = registerOverlay(Symbol("drawer"));
    const focusable = () => Array.from(panel?.querySelectorAll<HTMLElement>('button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled),a[href]') || []).filter(element => element.getClientRects().length);
    if (!panel?.contains(document.activeElement)) (focusable()[0] || panel)?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (!overlay.isTop()) return;
      if (event.key === "Escape") { event.preventDefault(); onCloseRef.current(); }
      if (event.key === "Tab") {
        const items = focusable(); const first = items[0]; const last = items[items.length - 1];
        if (!first) { event.preventDefault(); panel?.focus(); }
        else if (!panel?.contains(document.activeElement)) { event.preventDefault(); (event.shiftKey ? last : first).focus(); }
        else if (event.shiftKey && (document.activeElement === first || document.activeElement === panel)) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => { window.removeEventListener("keydown", onKeyDown); overlay.release(); if (previous?.isConnected) previous.focus(); };
  }, []);

  const openTurn = async (turnId: string) => {
    if (expandedTurn === turnId) {
      setExpandedTurn(null);
      setTraceError("");
      return;
    }
    setExpandedTurn(turnId);
    setEvents([]);
    setTraceError("");
    setTraceLoading(true);
    try {
      const next = await fetchTrace(name, turnId);
      setEvents(next);
      const nextItems = buildTraceItems(next, { technical: showTechnical });
      const collapsed = new Set(nextItems.map((_, index) => index));
      if (nextItems.length > 0) collapsed.delete(nextItems.length - 1);
      setCollapsedEvents(collapsed);
    } catch (error: any) {
      setTraceError(String(error?.message || "轨迹加载失败"));
    } finally {
      setTraceLoading(false);
    }
  };

  const toggleEvent = (index: number) => {
    setCollapsedEvents((previous) => {
      const next = new Set(previous);
      if (next.has(index)) next.delete(index);
      else next.add(index);
      return next;
    });
  };

  const compact = async () => {
    setBusy(true);
    setTraceError("");
    try {
      await compactContext(name);
      await load();
    } catch (error: any) {
      toast(String(error?.message || "压缩失败"), "error");
    } finally {
      setBusy(false);
    }
  };

  const clear = async () => {
    const approved = await confirmAction({ title: `清空 ${name} 的上下文？`, description: "下次 @ 将是全新会话，这个成员的历史轨迹会被删除。", confirmLabel: "清空", danger: true });
    if (!approved) return;
    setBusy(true);
    try {
      await clearContext(name);
      await load();
      setEvents([]);
      setExpandedTurn(null);
    } catch (error: any) {
      toast(String(error?.message || "清空失败"), "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <div className="drawer-backdrop" onClick={onClose} aria-hidden="true" />
      <aside ref={drawerRef} tabIndex={-1} role="dialog" aria-modal="true" className="trace-drawer" aria-label={`${name} 的执行轨迹`}>
        <header className="trace-header">
          <div className="trace-member">
            <div className="trace-avatar"><AgentIcon backend={member?.backend} name={member?.name || name} title={memberLabel(member || { name })} size={30} /></div>
            <div className="trace-heading">
              <span className="eyebrow">执行轨迹</span>
              <h2>{memberLabel(member || { name })}</h2>
              <span>{memberSubline(member || { name })} · {member?.backend || "agent"}</span>
              {(restoration || member?.restoration_mode) && <span className="restoration-mode">会话恢复：{({ native: "原生会话", new: "全新会话", summary: "摘要续接" } as Record<string, string>)[restoration || member?.restoration_mode || ""] || restoration || member?.restoration_mode}</span>}
            </div>
          </div>
          <button className="icon-button trace-close" onClick={onClose} title="关闭" aria-label="关闭">
            <Icon name="close" size={17} />
          </button>
        </header>

        <div className="trace-summary">
          <div className="trace-current-state">
            <StatusBadge status={status} />
            <div><strong>{statusLabel(status)}</strong><span>{status === "waiting" ? "需要你的确认" : status === "error" || status === "quota_exhausted" || status === "cancelled" ? (member?.runtime_detail || "请打开轨迹查看详情") : isRunning ? "正在执行" : "当前空闲"}</span></div>
          </div>
          <div className="trace-total"><strong>{turns.length}</strong><span>轮</span></div>
        </div>

        <div className="trace-actions">
          {(isRunning || visibleRequests.length > 0) && <button className="trace-action is-danger" disabled={stopBusy} onClick={() => { setStopBusy(true); setTraceError(""); void api(`/channels/${activeChannel}/members/${encodeURIComponent(name)}/cancel`, "POST").then(() => { setResolved(new Set([...resolved, ...visibleRequests.map(requestKey)])); void load(); }).catch(error => setTraceError(errorText(error))).finally(() => setStopBusy(false)); }}>{stopBusy ? "停止中…" : "停止任务"}</button>}
          <button className="trace-action" onClick={compact} disabled={busy || isRunning} title="保留本地摘要供新会话使用，原始轨迹仍可查看">
            <Icon name="layers" size={13} /> 压缩上下文
          </button>
          <button className={`trace-action ${showTechnical ? "is-active" : ""}`} onClick={() => setShowTechnical(value => !value)} title="显示或隐藏内部协议事件">
            <Icon name="terminal" size={13} /> {showTechnical ? "隐藏技术细节" : "技术细节"}
          </button>
          <button className="trace-action is-danger" onClick={clear} disabled={busy || isRunning}>
            <Icon name="trash" size={13} /> 清空记录
          </button>
        </div>
        <div className="trace-explainer"><Icon name="activity" size={13} />默认只显示任务、工具、结果和回复；session 与协议日志已隐藏。</div>

        <div className="trace-body">
          {traceError && !expandedTurn && <div className="trace-error" role="alert">{traceError}</div>}
          {activeChannel && visibleRequests.map(request => <InputRequestCard key={requestKey(request)} request={request} channelId={activeChannel} memberName={name} onResolved={() => setResolved(previous => new Set([...previous, requestKey(request)]))} />)}
          {showLive && (
            <section className="trace-section live-trace-section">
              <div className="trace-section-head">
                <div className="trace-section-title"><span className="live-pulse" />实时执行</div>
                <span>{liveItems.length} 个步骤</span>
              </div>
              <div ref={liveListRef} className="trace-timeline live-timeline" aria-live="polite">
                {liveItems.map((item, index) => (
                  <TraceCard key={item.id} item={item} step={index + 1} collapsed={item.kind === "tool" || item.kind === "thinking" || item.kind === "technical"} interactive={false} onToggle={() => {}} />
                ))}
              </div>
            </section>
          )}

          {expandedTurn && !visibleTurns.some(turn => turn.turn_id === expandedTurn) && (
            <section className="trace-section">
              <div className="trace-section-head"><strong>本次执行轨迹</strong></div>
              {traceLoading ? <div className="section-empty">正在读取…</div> : traceError ? <div role="alert">{traceError}</div> :
                historyItems.map((item, index) => <TraceCard key={item.id} item={item} step={index + 1}
                  collapsed={collapsedEvents.has(index)} interactive onToggle={() => toggleEvent(index)} />)}
            </section>
          )}
          {visibleTurns.length === 0 && !showLive && !expandedTurn && (
            <div className="trace-empty">
              <div className="trace-empty-icon"><Icon name="activity" size={18} /></div>
              <strong>还没有执行记录</strong>
              <span>发送一条 @{name} 任务后，轨迹会出现在这里。</span>
            </div>
          )}

          {visibleTurns.length > 0 && (
            <section className="trace-section history-trace-section">
              <div className="trace-section-head">
                <div className="trace-section-title">历史运行</div>
                <span>按时间倒序</span>
              </div>
              <div className="run-list">
                {visibleTurns.map((turn) => (
                  <div key={turn.turn_id} className={`run-card ${expandedTurn === turn.turn_id ? "is-expanded" : ""}`}>
                    <button className="run-header" onClick={() => openTurn(turn.turn_id)} aria-expanded={expandedTurn === turn.turn_id}>
                      <span className={`run-status ${statusClass(turn.status)}`} />
                      <span className="run-copy">
                        <strong>{(turn.prompt || "").slice(0, 96) || "（无任务描述）"}</strong>
                        {turn.reply && <small>{summarize(turn.reply, 112)}</small>}
                      </span>
                      <span className="run-stats">
                        <span>{turn.event_count} 条记录</span>
                        {turn.tool_calls ? <span>{turn.tool_calls} 次工具</span> : null}
                        {turn.session_id ? <span title="该 Agent 的原生运行会话已保存，用于下一轮续接">会话已续接</span> : null}
                        <span>{turn.elapsed != null ? `${turn.elapsed}s` : "…"}</span>
                      </span>
                      <Icon name={expandedTurn === turn.turn_id ? "chevronDown" : "chevronRight"} size={14} className="run-chevron" />
                    </button>
                    {expandedTurn === turn.turn_id && (
                      <div className="trace-timeline history-timeline">
                        {traceLoading && <div className="trace-loading"><span className="button-spinner" />加载轨迹…</div>}
                        {!traceLoading && traceError && <div className="trace-error">{traceError}</div>}
                        {!traceLoading && !traceError && historyItems.length === 0 && <div className="trace-no-events">这一轮没有可展示的步骤</div>}
                        {!traceLoading && !traceError && historyItems.map((item, index) => (
                          <TraceCard
                            key={item.id}
                            item={item}
                            step={index + 1}
                            collapsed={collapsedEvents.has(index)}
                            interactive
                            onToggle={() => toggleEvent(index)}
                          />
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </section>
          )}
        </div>
      </aside>
    </>
  );
}

function StatusBadge({ status }: { status: string }) {
  if (status === "running") return <span className="trace-spinner" title="运行中" />;
  const state = status === "ready" || status === "online" ? "is-online" : status === "waiting" ? "is-waiting" : status === "quota_exhausted" ? "is-quota" : status === "error" || status === "cancelled" ? "is-error" : "is-offline";
  return <span className={`trace-presence ${state}`} title={status} />;
}

function TraceCard({
  item,
  step,
  collapsed,
  interactive,
  onToggle,
}: {
  item: TraceItem;
  step: number;
  collapsed: boolean;
  interactive: boolean;
  onToggle: () => void;
}) {
  const detail = item.detail;
  const hasBody = detail.length > 0;
  const preview = detail.replace(/\s+/g, " ").trim();
  const icon = traceIcon(item.kind);

  return (
    <div className={`trace-event ${traceClass(item.kind)} ${item.status ? `has-${item.status}` : ""}`}>
      <button className="trace-event-head" onClick={interactive && hasBody ? onToggle : undefined} disabled={!interactive || !hasBody}>
        <span className="event-step">{String(step).padStart(2, "0")}</span>
        <span className="event-icon"><Icon name={icon} size={12} /></span>
        <span className="event-type">{item.title}</span>
        {item.meta && <span className="event-tool">{item.meta}</span>}
        {hasBody && <span className="event-preview">{preview.slice(0, 82)}{preview.length > 82 ? "…" : ""}</span>}
        {interactive && hasBody && <Icon name={collapsed ? "chevronRight" : "chevronDown"} size={12} className="event-chevron" />}
      </button>
      {!collapsed && hasBody && <pre className="event-body">{detail}</pre>}
    </div>
  );
}

function traceIcon(kind: TraceItem["kind"]): IconName {
  if (kind === "tool") return "terminal";
  if (kind === "thinking") return "spark";
  if (kind === "reply") return "arrowUp";
  if (kind === "error") return "close";
  if (kind === "task") return "activity";
  if (kind === "file") return "file";
  if (kind === "notice") return "file";
  if (kind === "waiting") return "user";
  if (kind === "technical") return "terminal";
  return "activity";
}

function traceClass(kind: TraceItem["kind"]): string {
  if (kind === "tool") return "is-tool";
  if (kind === "thinking") return "is-thinking";
  if (kind === "reply") return "is-text";
  if (kind === "error") return "is-error";
  if (kind === "technical") return "is-technical";
  return "is-neutral";
}

function summarize(value: string, max: number): string {
  const text = value.replace(/\s+/g, " ").trim();
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

function statusLabel(status: string): string {
  if (status === "running") return "运行中";
  if (status === "waiting") return "等待确认";
  if (status === "quota_exhausted") return "配额不足";
  if (status === "error") return "执行失败";
  if (status === "expired") return "确认超时";
  if (status === "denied") return "请求已拒绝";
  if (status === "done") return "已完成";
  if (status === "cancelled") return "已停止";
  if (status === "ready" || status === "online") return "就绪";
  return "离线";
}

function statusClass(status: string): string {
  if (status === "running") return "is-running";
  if (status === "done") return "is-done";
  if (["error", "expired", "denied"].includes(status)) return "is-error";
  if (status === "quota_exhausted") return "is-error";
  return "is-offline";
}
