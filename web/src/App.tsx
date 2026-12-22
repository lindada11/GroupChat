import { useEffect, useState } from "react";
import { useChat, type Channel, type Member, type MemberEvent } from "./stores/chat";
import { useTheme } from "./theme";
import { Icon } from "./components/Icon";
import { MemberList } from "./components/MemberList/MemberList";
import { Composer } from "./components/Composer/Composer";
import { GroupFiles } from "./components/GroupFiles/GroupFiles";
import { MemberContextDrawer } from "./components/MemberContext/MemberContextDrawer";
import { TaskCard } from "./components/TaskCard/TaskCard";
import { CreateChannelModal } from "./components/CreateChannelModal/CreateChannelModal";
import { CreateAgentModal } from "./components/CreateAgentModal/CreateAgentModal";
import { ModelsModal } from "./components/ModelsModal/ModelsModal";
import { ModelList } from "./components/ModelList/ModelList";
import { WorkspaceSettings } from "./components/WorkspaceSettings/WorkspaceSettings";
import { ChannelSettingsModal } from "./components/ChannelSettings/ChannelSettingsModal";
import { InstallAppButton } from "./components/InstallAppButton";
import { ChatStream } from "./components/ChatStream";
import { RunCard, type OpenTrace } from "./components/TaskCard/RunCard";
import { AgentIcon } from "./components/AgentIcon";
import { FeedbackHost, confirmAction, toast } from "./feedback";
import { memberLabel, memberSubline } from "./member-display";
import { api, errorText } from "./workspace-api";
import { Welcome } from "./components/RuntimeDiscovery";

type ViewMode = "chat" | "activity" | "settings";

export default function App() {
  const {
    channels,
    activeChannel,
    members,
    loadingChannel,
    connected,
    loadChannels,
    loadMembers,
    loadMessages,
    loadModels,
    agentStatus,
    liveEvents,
    runs,
  } = useChat();
  const [trace, setTrace] = useState<{ member: string; turnId?: string } | null>(null);
  const [jumpTo, setJumpTo] = useState<{ id: string } | null>(null);
  const [mention, setMention] = useState<{ name: string } | null>(null);
  const openTrace: OpenTrace = (member, turnId) => setTrace({ member, turnId });
  const openMessage = (id: string) => { setTrace(null); setJumpTo({ id }); setView("chat"); };
  useEffect(() => { setTrace(null); setJumpTo(null); setMention(null); if (activeChannel) setView("chat"); }, [activeChannel]);
  const [showCreateChannel, setShowCreateChannel] = useState(false);
  const [showCreateAgent, setShowCreateAgent] = useState(false);
  const [showModels, setShowModels] = useState(false);
  const [showChannelSettings, setShowChannelSettings] = useState(false);
  const [view, setView] = useState<ViewMode>("chat");
  const [navigationOpen, setNavigationOpen] = useState(false);
  const [inspectorOpen, setInspectorOpen] = useState(false);
  const [inspectorVisible, setInspectorVisible] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [workspaceReady, setWorkspaceReady] = useState(false);
  const [theme, toggleTheme] = useTheme();

  const connectWorkspace = () => void loadChannels().then(() => { setWorkspaceReady(true); setLoadError(false); }).catch(() => { setWorkspaceReady(false); setLoadError(true); });
  useEffect(() => {
    connectWorkspace();
    void loadModels().catch(() => undefined);
  }, []);

  useEffect(() => {
    if (activeChannel) void loadMembers().catch(() => undefined);
    const timer = window.setInterval(() => {
      if (activeChannel && document.visibilityState === "visible") void loadMembers().catch(() => undefined);
    }, 10000);
    return () => window.clearInterval(timer);
  }, [activeChannel]);

  useEffect(() => {
    if (!activeChannel) return;

    const resync = () => {
      if (document.visibilityState !== "visible") return;
      const state = useChat.getState();
      // Mobile browsers often keep the JS object around while suspending the
      // underlying socket. Reopen it on resume so the server sends a fresh
      // history frame instead of leaving the UI stuck on stale messages.
      if (state.ws) state.ws.close(1000, "resume");
      else state.connectWS();
      void loadMessages().catch(() => undefined);
      void state.loadMembers().catch(() => undefined);
    };

    const onOnline = () => resync();
    document.addEventListener("visibilitychange", resync);
    window.addEventListener("online", onOnline);
    const fallback = window.setInterval(() => {
      const state = useChat.getState();
      if (document.visibilityState === "visible" && !state.connected) {
        state.connectWS();
        void state.loadMessages().catch(() => undefined);
      }
    }, 15000);
    return () => {
      document.removeEventListener("visibilitychange", resync);
      window.removeEventListener("online", onOnline);
      window.clearInterval(fallback);
    };
  }, [activeChannel]);

  const active = channels.find((channel) => channel.id === activeChannel);
  const runningCount = Object.values(agentStatus).filter((status) => status === "running").length;
  const pendingCount = Object.values(runs).reduce((count, run) => count + run.pending_inputs.length, 0);
  const serviceOnline = active ? connected : workspaceReady;
  const hasInspector = !!active && view !== "settings";
  const connectionText = active ? (connected ? "已连接" : "连接频道中") : (workspaceReady ? "本地服务在线" : "连接服务中");
  const openCreate = () => { setNavigationOpen(false); setShowCreateChannel(true); };
  const mentionMember = (name: string) => { setView("chat"); setInspectorOpen(false); setMention({ name }); };

  const deleteChannel = async (id: string, name: string) => {
    const approved = await confirmAction({ title: `删除频道「${name}」？`, description: "聊天记录、群文件、公告会一并删除，项目目录保留。", confirmLabel: "删除", danger: true });
    if (!approved) return;
    try {
      const response = await fetch(`/api/channels/${id}`, { method: "DELETE" });
      if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || `删除失败 (${response.status})`);
      await loadChannels();
    } catch (error) {
      toast(error instanceof Error ? error.message : "删除失败", "error");
    }
  };

  return (
    <div className={`app-shell streamlined-shell ${hasInspector && inspectorVisible ? "has-inspector" : ""} ${navigationOpen ? "navigation-open" : ""} ${inspectorOpen ? "inspector-open" : ""}`}>
      {(navigationOpen || inspectorOpen) && <button className="panel-scrim" aria-label="关闭侧栏" onClick={() => { setNavigationOpen(false); setInspectorOpen(false); }} />}
      <aside id="channel-navigation" className="workspace-sidebar" aria-label="工作区和频道">
        <header className="workspace-header">
          <div className="workspace-brand"><span className="workspace-logo"><Icon name="layers" size={18} /></span><span><strong>groupchat<span className="brand-period">.</span></strong><small>本地 Agent 工作区</small></span></div>
          <button className="command-key" onClick={openCreate} title="新建频道" aria-label="新建频道"><Icon name="plus" size={16} /></button>
        </header>
        <div className="workspace-health"><span className={`health-orb ${serviceOnline ? "is-online" : ""}`} /><span>{loadError ? "服务不可用" : connectionText}</span></div>
        <div className="workspace-views"><button className={view === "chat" ? "is-active" : ""} onClick={() => { setView("chat"); setNavigationOpen(false); }}><Icon name="layers" />对话</button><button className={view === "activity" ? "is-active" : ""} onClick={() => { setView("activity"); setNavigationOpen(false); }}><Icon name="activity" />执行中心{runningCount > 0 && <small>{runningCount}</small>}</button><button className={view === "settings" ? "is-active" : ""} onClick={() => { setView("settings"); setNavigationOpen(false); }}><Icon name="settings" />设置</button></div>
        <div className="sidebar-heading"><span>项目频道</span><span>{channels.length.toString().padStart(2, "0")}</span></div>
        <nav className="channel-nav" aria-label="频道列表">
          {channels.length === 0 && <div className="sidebar-empty">还没有工作区<br />创建一个项目频道开始。</div>}
          {channels.map((channel) => (
            <div key={channel.id} className={`channel-item ${channel.id === activeChannel ? "is-active" : ""}`}>
              <button className="channel-main" aria-current={channel.id === activeChannel ? "page" : undefined} onClick={() => { void useChat.getState().setActiveChannel(channel.id); setView("chat"); setNavigationOpen(false); }} title={channel.project_dir}>
                <span className="channel-mark"><Icon name="hash" size={14} /></span><span className="channel-copy" onClick={() => setNavigationOpen(false)}><strong>{channel.name}</strong><small>{shortDir(channel.project_dir)}</small></span>{channel.id === activeChannel && <span className="channel-live-dot" />}
              </button>
              <button className="channel-remove" title="删除频道" aria-label={`删除频道 ${channel.name}`} onClick={(event) => { event.stopPropagation(); void deleteChannel(channel.id, channel.name); }}><Icon name="close" size={12} /></button>
            </div>
          ))}
        </nav>
        <button className="new-channel-button" onClick={openCreate}><Icon name="plus" size={15} />新建频道</button>
        <div className="sidebar-spacer" />
        <button className="sidebar-theme" onClick={toggleTheme}><Icon name={theme === "dark" ? "sun" : "moon"} size={16} />{theme === "dark" ? "浅色外观" : "深色外观"}</button>
        <div className="sidebar-user"><span className="user-avatar"><Icon name="user" size={16} /></span><span><strong>你</strong><small>工作区所有者</small></span><span className={`mini-presence ${serviceOnline ? "is-online" : ""}`} /></div>
      </aside>

      <main className="main-stage">
        <header className="stage-topbar"><div className="breadcrumb"><span>GROUPCHAT</span><b>/</b><strong>{active?.name || "工作区"}</strong></div><div className="stage-topbar-actions">{pendingCount > 0 && <button className="pending-pill" onClick={() => setView("chat")}><Icon name="clock" size={13} />{pendingCount} 项待确认</button>}{runningCount > 0 && <span className="running-pill"><span className="pulse-dot" />{runningCount} 个 Agent 执行中</span>}<span className={`connection-pill ${serviceOnline ? "is-online" : ""}`}><span className="connection-dot" />{loadError ? "连接失败" : connectionText}</span>{hasInspector && !inspectorVisible && <button className="button button-quiet button-small desktop-inspector-button" onClick={() => setInspectorVisible(true)}><Icon name="user" size={14} />成员与文件</button>}<button className="topbar-icon" onClick={() => setView("settings")} title="打开设置"><Icon name="settings" size={16} /></button></div></header>
        {loadError && <div className="load-error" role="alert">暂时无法连接工作区<button onClick={connectWorkspace}>重新连接</button></div>}
        <div className="mobile-panel-controls"><button onClick={() => { setNavigationOpen((open) => !open); setInspectorOpen(false); }} aria-label="打开频道导航" aria-controls="channel-navigation" aria-expanded={navigationOpen}><Icon name="layers" size={17} /><span>频道</span></button>{hasInspector && <button onClick={() => { setInspectorOpen((open) => !open); setNavigationOpen(false); }} aria-label="切换成员面板" aria-controls="channel-inspector" aria-expanded={inspectorOpen}><Icon name="user" size={17} /><span>成员与文件</span></button>}<InstallAppButton compact /></div>
        {view === "chat" && (active ? <ChatView key={activeChannel} active={active} members={members} jumpTo={jumpTo} mention={mention} onMentionHandled={() => setMention(null)} onOpenChannelSettings={() => setShowChannelSettings(true)} onOpenTrace={openTrace} /> : <Welcome onCreate={openCreate} onSettings={() => setView("settings")} />)}
        {view === "activity" && <ActivityView onMessage={openMessage} members={members} agentStatus={agentStatus} liveEvents={liveEvents} onOpenTrace={openTrace} />}
        {view === "settings" && <SettingsView active={active} onManageModels={() => setShowModels(true)} onEditChannel={() => setShowChannelSettings(true)} onCreateAgent={() => setShowCreateAgent(true)} />}
      </main>

      {hasInspector && <aside id="channel-inspector" className="inspector" aria-label="频道信息">
        <header className="inspector-header"><div><span className="eyebrow">频道信息</span><h2>成员与资源</h2></div><button className="icon-button" onClick={() => { setInspectorOpen(false); setInspectorVisible(false); }} aria-label="关闭成员面板"><Icon name="close" size={16} /></button></header>
        <div className="inspector-scroll">
          <section className="inspector-section team-inspector"><div className="inspector-section-title"><span>协作成员 · {loadingChannel ? "—" : members.length}</span><button className="sidebar-add" onClick={() => setShowChannelSettings(true)} title="频道设置：角色、背景、公告" aria-label="频道设置"><Icon name="settings" size={14} /></button></div><MemberList onOpenContext={openTrace} onMention={mentionMember} onManage={() => setShowChannelSettings(true)} /></section>
          <ProactiveControl active={active} members={members.filter(member => member.kind === "external_cli")} onSaved={loadChannels} />
          <section className="inspector-section files-inspector"><GroupFiles /></section>
        </div>
      </aside>}

      {trace && <MemberContextDrawer key={`${activeChannel}:${trace.member}:${trace.turnId || ""}`} name={trace.member} initialTurnId={trace.turnId} onClose={() => setTrace(null)} />}
      {showCreateChannel && <CreateChannelModal onClose={() => setShowCreateChannel(false)} />}
      {showCreateAgent && <CreateAgentModal onClose={() => setShowCreateAgent(false)} />}
      {showChannelSettings && activeChannel && <ChannelSettingsModal channelId={activeChannel} onClose={() => setShowChannelSettings(false)} />}
      {showModels && <ModelsModal onClose={() => setShowModels(false)} />}
      <FeedbackHost />
    </div>
  );
}

function ChatView({ active, members, jumpTo, mention, onMentionHandled, onOpenChannelSettings, onOpenTrace }: {
  active: Channel | undefined; members: Member[]; jumpTo: { id: string } | null; mention: { name: string } | null;
  onMentionHandled: () => void; onOpenChannelSettings: () => void; onOpenTrace: OpenTrace;
}) {
  const { startNewConversation, clearMessages } = useChat();
  const [revision, setRevision] = useState(0);
  const [starting, setStarting] = useState(false);

  const startConversation = async () => {
    if (!active || starting) return;
    if (!(await confirmAction({ title: `在「${active.name}」开始新对话？`, description: "当前对话会归档。所有 Agent 将从新的会话开始。", confirmLabel: "开始新对话" }))) return;
    setStarting(true);
    try {
      await startNewConversation();
      setRevision(value => value + 1);
    } catch (error: any) {
      toast(String(error?.message || "新建对话失败"), "error");
    } finally {
      setStarting(false);
    }
  };

  return <section className="chat-view">
    <header className="chat-view-header">
      <div className="chat-view-title">
        <h1>{active?.name || "选择一个频道开始"}</h1>
        {active?.project_dir && <p><Icon name="folder" size={13} />{active.project_dir}</p>}
      </div>
      <div className="chat-view-header-actions">
        <button className="button button-quiet button-small clear-chat-button" disabled={!active || starting} title="清空当前消息" aria-label="清空当前消息" onClick={() => {
          void confirmAction({ title: "清空当前消息？", description: "当前对话的群聊消息将永久删除。", confirmLabel: "清空消息", danger: true })
            .then(async approved => {
              if (!approved) return;
              await clearMessages();
              setRevision(value => value + 1);
            }).catch(error => toast(errorText(error), "error"));
        }}><Icon name="trash" size={14} /></button>
        <button className="button button-quiet button-small chat-channel-settings-button" onClick={onOpenChannelSettings} disabled={!active} title="频道资料"><Icon name="settings" size={13} />频道资料</button>
        <button className="chat-clear-button chat-new-conversation-button" onClick={() => void startConversation()} disabled={!active || starting} aria-label="开始新对话"><Icon name="plus" size={14} />{starting ? "新建中…" : "新对话"}</button>
      </div>
    </header>
    <NoticeBar />
    <ChatStream members={members} onTrace={onOpenTrace} jumpTo={jumpTo} revision={revision} />
    <Composer mention={mention} onMentionHandled={onMentionHandled} />
  </section>;
}

function NoticeBar() {
  const { notice, proposals, setNotice, approveProposal, rejectProposal } = useChat();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [expanded, setExpanded] = useState(false);
  const startEdit = () => { setDraft(notice); setEditing(true); };
  const save = async () => { await setNotice(draft.trim()); setEditing(false); };
  return <div className="notice-region">
    {proposals.length > 0 && proposals.map((proposal) => <div key={proposal.id} className="proposal-card"><div className="proposal-icon"><Icon name="activity" size={14} /></div><div className="proposal-content"><span className="proposal-label">{proposal.proposed_by} 提议更新公告</span><p>{proposal.text}</p></div><div className="proposal-actions"><button className="button button-primary button-small" onClick={() => void approveProposal(proposal.id)}>通过</button><button className="button button-quiet button-small" onClick={() => void rejectProposal(proposal.id)}>忽略</button></div></div>)}
    {editing ? <div className="notice-card notice-editor"><div className="notice-marker"><Icon name="activity" size={13} /></div><textarea className="notice-input" value={draft} onChange={(event) => setDraft(event.target.value)} autoFocus rows={2} /><div className="notice-editor-actions"><button className="button button-quiet button-small" onClick={() => setEditing(false)}>取消</button><button className="button button-primary button-small" onClick={() => void save()}>保存</button></div></div> : <div className={`notice-card${expanded ? " is-expanded" : ""}`}><div className="notice-marker"><Icon name="activity" size={13} /></div><button type="button" className="notice-toggle" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}><span className="notice-label">公告</span><span className="notice-text">{notice || "还没有频道公告"}</span><Icon name="chevronDown" size={13} /></button><button className="notice-edit" onClick={startEdit} title="编辑公告" aria-label="编辑公告"><Icon name="settings" size={13} /></button></div>}
  </div>;
}

function ActivityView({ members, agentStatus, liveEvents, onOpenTrace, onMessage }: {
  members: Member[]; agentStatus: Record<string, string>; liveEvents: Record<string, MemberEvent[]>; onOpenTrace: OpenTrace; onMessage: (id: string) => void;
}) {
  const { activeChannel, runs } = useChat();
  const agents = members.filter(member => member.kind === "external_cli");
  const ordered = Object.values(runs).sort((a, b) => Number(Boolean(a.ended_at)) - Number(Boolean(b.ended_at)) || b.started_at - a.started_at);
  const running = ordered.filter(run => run.status === "running").length;
  const waiting = ordered.filter(run => run.status === "waiting").length;
  return <section className="page-view activity-view">
    <header className="page-header"><h1>执行中心</h1></header>
    <div className="metric-grid">
      <Metric label="执行中" value={running} detail="当前频道" tone="purple" />
      <Metric label="待确认" value={waiting} detail="当前频道" tone="orange" />
      <Metric label="历史任务" value={ordered.filter(run => run.ended_at).length} detail="当前对话" tone="blue" />
      <Metric label="工作成员" value={agents.length} detail="当前频道" tone="green" />
    </div>
    {activeChannel && ordered.length > 0 && <div className="activity-run-list">
      {ordered.map(run => <RunCard key={run.turn_id} run={run} channelId={activeChannel} onTrace={onOpenTrace} onMessage={onMessage} summary />)}
    </div>}
    <div className="runtime-list">{agents.map(member =>
      <TaskCard key={member.name} member={member} status={agentStatus[member.name] || member.status} events={liveEvents[member.name] || []} onOpen={() => onOpenTrace(member.name)} />)}
    </div>
  </section>;
}

function ProactiveControl({ active, members, onSaved }: { active: Channel | undefined; members: Member[]; onSaved: () => Promise<void> }) {
  const [mode, setMode] = useState<"all" | "selected">(active?.proactive_agents?.length ? "selected" : "all");
  const [selected, setSelected] = useState<string[]>(active?.proactive_agents || []);
  const [interval, setInterval] = useState(active?.proactive_interval_minutes || 0);
  const [saving, setSaving] = useState(false);
  const [triggering, setTriggering] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState("");
  const [triggerMessage, setTriggerMessage] = useState("");

  useEffect(() => {
    setMode(active?.proactive_agents?.length ? "selected" : "all");
    setSelected(active?.proactive_agents || []);
    setInterval(active?.proactive_interval_minutes || 0);
    setSaved(false); setError(""); setTriggerMessage("");
  }, [active?.id, active?.proactive_enabled, JSON.stringify(active?.proactive_agents), active?.proactive_interval_minutes]);

  const selectAll = () => { setMode("all"); setSelected([]); };
  const selectSpecific = () => { setMode("selected"); setSelected(selected.length ? selected : members.map(member => member.name)); };
  const toggleMember = (name: string) => {
    const next = selected.includes(name) ? selected.filter(item => item !== name) : [...selected, name];
    if (!next.length) return;
    setMode("selected"); setSelected(next);
  };
  const save = async () => {
    if (!active) return;
    setSaving(true); setSaved(false); setError(""); setTriggerMessage("");
    try {
      await api(`/channels/${active.id}/profile`, "PUT", {
        proactive_enabled: interval > 0,
        proactive_agents: mode === "all" ? [] : selected,
        proactive_interval_minutes: interval,
      });
      await onSaved();
      setSaved(true);
    } catch (cause) {
      setError(errorText(cause));
    } finally { setSaving(false); }
  };

  const trigger = async () => {
    if (!active || triggering || saving) return;
    setTriggering(true); setSaved(false); setError(""); setTriggerMessage("");
    try {
      const result = await api<{ triggered: string[]; already_scheduled?: string[]; reason: string }>(
        `/channels/${active.id}/proactive/trigger`, "POST", { members: mode === "all" ? [] : selected },
      );
      if (useChat.getState().activeChannel !== active.id) return;
      const format = (names: string[]) => names.map(name => `@${name}`).join("、");
      const notices = [];
      if (result.triggered.length) notices.push(`已提交巡查：${format(result.triggered)}。`);
      if (result.already_scheduled?.length) notices.push(`已在巡查队列：${format(result.already_scheduled)}。`);
      const feedback = notices.join(" ") || "当前没有可唤起的 Agent。";
      setTriggerMessage(feedback);
      toast(feedback, "info");
      void useChat.getState().loadRuns().catch(() => undefined);
    } catch (cause) {
      setError(errorText(cause));
    } finally { setTriggering(false); }
  };

  return <section className="proactive-inline" aria-label="主动唤起 Agent">
    <div className="proactive-inline-head"><strong>自动协作</strong><button type="button" className="button button-primary button-small proactive-trigger-button" disabled={!active || triggering || saving || !members.length} onClick={() => void trigger()}>{triggering ? "提交中…" : "主动唤起"}</button></div>
    {triggerMessage && <p className="proactive-trigger-feedback" role="status">{triggerMessage}</p>}
    {error && <p className="form-error" role="alert">{error}</p>}
    <details className="proactive-options"><summary>{interval ? `每 ${interval} 分钟自动巡查` : "仅手动唤起"} · {mode === "all" ? "全部 Agent" : `${selected.length} 位 Agent`}</summary>
      <div className="proactive-inline-mode"><button type="button" className={`button button-small ${mode === "all" ? "is-active" : "button-quiet"}`} onClick={selectAll}>全部</button><button type="button" className={`button button-small ${mode === "selected" ? "is-active" : "button-quiet"}`} onClick={selectSpecific}>指定</button></div>
      {mode === "selected" && <div className="proactive-inline-members">{members.map(member => <label key={member.name}><input type="checkbox" checked={selected.includes(member.name)} onChange={() => toggleMember(member.name)} /><span>{memberLabel(member)}</span></label>)}</div>}
      <label className="proactive-inline-interval"><span>自动唤醒间隔</span><select value={interval} onChange={event => setInterval(Number(event.target.value))}><option value={0}>关闭自动间隔</option><option value={5}>每 5 分钟</option><option value={15}>每 15 分钟</option><option value={30}>每 30 分钟</option><option value={60}>每 1 小时</option><option value={180}>每 3 小时</option><option value={360}>每 6 小时</option><option value={720}>每 12 小时</option><option value={1440}>每天</option></select></label>
    <div className="proactive-inline-footer"><span className={error && !saved ? "is-error" : ""}>{saved ? error || "已保存" : error || (interval ? "已设置自动间隔" : "仅手动唤起")}</span><button className="button button-quiet button-small" disabled={!active || saving || triggering} onClick={() => void save()}>{saving ? "保存中…" : "保存设置"}</button></div>
    </details>
  </section>;
}

function SettingsView({ active, onManageModels, onEditChannel, onCreateAgent }: { active: { id: string; name: string; project_dir: string } | undefined; onManageModels: () => void; onEditChannel: () => void; onCreateAgent: () => void }) {
  const { models } = useChat();
  return <section className="page-view settings-view">
    <header className="page-header"><h1>设置</h1></header>
    <div className="settings-layout"><div className="settings-main"><WorkspaceSettings />
      <section className="settings-card"><div className="settings-card-header"><div><h2>模型目录</h2><p>{models.length ? `${models.length} 个模型已配置` : "使用 Agent 自带模型，或添加自定义模型。"}</p></div><button className="button button-quiet button-small" onClick={onManageModels}><Icon name="settings" size={13} />管理模型</button></div><ModelList onManage={onManageModels} /></section>
    </div><aside className="settings-side">
      <section className="settings-card project-settings-card"><h2>当前项目</h2><p>{active?.name || "未选择频道"}</p>{active && <p className="project-path">{active.project_dir}</p>}<button className="button button-quiet button-small" disabled={!active} onClick={onEditChannel}>编辑频道与成员</button></section>
      <section className="settings-card project-settings-card"><h2>Agent 模板</h2><p>保存可在多个频道复用的 Agent 配置。</p><button className="button button-quiet button-small" onClick={onCreateAgent}><Icon name="plus" size={13} />新建模板</button></section>
    </aside></div>
  </section>;
}

function Metric({ label, value, detail, tone }: { label: string; value: number; detail: string; tone: string }) {
  return <div className={`metric-card tone-${tone}`}><span className="metric-label">{label}</span><strong>{value}</strong><small>{detail}</small></div>;
}

function shortDir(path: string): string {
  if (!path) return "";
  const parts = path.split("/").filter(Boolean);
  return parts.length > 2 ? "…/" + parts.slice(-2).join("/") : "/" + parts.join("/");
}
