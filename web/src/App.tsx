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
import { MobileConnectModal } from "./components/MobileConnectModal/MobileConnectModal";
import { ChatStream } from "./components/ChatStream";
import { RunCard, type OpenTrace } from "./components/TaskCard/RunCard";
import { FeedbackHost, confirmAction, toast } from "./feedback";
import { memberLabel } from "./member-display";
import { api, errorText } from "./workspace-api";
import { Welcome } from "./components/RuntimeDiscovery";
import { AgentInstallPage } from "./components/AgentInstallPage";

type ViewMode = "chat" | "activity" | "install" | "settings";
type InspectorTab = "members" | "files";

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
    startNewConversation,
    clearMessages,
    agentStatus,
    liveEvents,
    runs,
  } = useChat();
  const [trace, setTrace] = useState<{ member: string; turnId?: string } | null>(null);
  const [jumpTo, setJumpTo] = useState<{ id: string } | null>(null);
  const [mention, setMention] = useState<{ name: string } | null>(null);
  const openTrace: OpenTrace = (member, turnId) => setTrace({ member, turnId });
  const openMessage = (id: string) => { setTrace(null); setJumpTo({ id }); setView("chat"); };
  const [showCreateChannel, setShowCreateChannel] = useState(false);
  const [showCreateAgent, setShowCreateAgent] = useState(false);
  const [showModels, setShowModels] = useState(false);
  const [showChannelSettings, setShowChannelSettings] = useState(false);
  const [showMobileConnect, setShowMobileConnect] = useState(false);
  const [view, setView] = useState<ViewMode>("chat");
  const [sidebarVisible, setSidebarVisible] = useState(true);
  const [navigationOpen, setNavigationOpen] = useState(false);
  const [inspectorOpen, setInspectorOpen] = useState(false);
  const [inspectorVisible, setInspectorVisible] = useState(true);
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>("members");
  const [searchOpen, setSearchOpen] = useState(false);
  const [chatRevision, setChatRevision] = useState(0);
  const [startingConversation, setStartingConversation] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const [workspaceReady, setWorkspaceReady] = useState(false);
  const [theme, toggleTheme] = useTheme();

  useEffect(() => {
    setTrace(null);
    setJumpTo(null);
    setMention(null);
    setSearchOpen(false);
    if (activeChannel) setView("chat");
  }, [activeChannel]);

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
  const hasInspector = !!active && (view === "chat" || view === "activity");
  const connectionText = active ? (connected ? "已连接" : "连接中") : (workspaceReady ? "在线" : "连接中");
  const openCreate = () => { setNavigationOpen(false); setShowCreateChannel(true); };
  const openInstall = () => { setView("install"); setNavigationOpen(false); setInspectorOpen(false); };
  const mentionMember = (name: string) => { setView("chat"); setInspectorOpen(false); setMention({ name }); };

  const toggleLeftSidebar = () => {
    if (window.innerWidth <= 960) {
      setNavigationOpen((open) => !open);
      setInspectorOpen(false);
    } else {
      setSidebarVisible((visible) => !visible);
    }
  };

  const toggleRightInspector = () => {
    if (window.innerWidth <= 960) {
      setInspectorOpen((open) => !open);
      setNavigationOpen(false);
    } else {
      setInspectorVisible((visible) => !visible);
    }
  };

  const handleStartConversation = async () => {
    if (!active || startingConversation) return;
    if (!(await confirmAction({ title: `在「${active.name}」开始新对话？`, description: "当前对话会归档。所有 Agent 将从新的会话开始。", confirmLabel: "开始新对话" }))) return;
    setStartingConversation(true);
    try {
      await startNewConversation();
      setChatRevision(value => value + 1);
    } catch (error: any) {
      toast(String(error?.message || "新建对话失败"), "error");
    } finally {
      setStartingConversation(false);
    }
  };

  const handleClearMessages = async () => {
    if (!active || startingConversation) return;
    const approved = await confirmAction({ title: "清空当前消息？", description: "当前对话的群聊消息将永久删除。", confirmLabel: "清空消息", danger: true });
    if (!approved) return;
    try {
      await clearMessages();
      setChatRevision(value => value + 1);
    } catch (error) {
      toast(errorText(error), "error");
    }
  };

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

  const topbarTitle = view === "install" ? "安装 Agent" : view === "settings" ? "设置" : view === "activity" ? "执行中心" : active?.name || "工作区";

  return (
    <div className={`app-shell codex-shell ${sidebarVisible ? "has-sidebar" : "sidebar-collapsed"} ${hasInspector && inspectorVisible ? "has-inspector" : ""} ${navigationOpen ? "navigation-open" : ""} ${inspectorOpen ? "inspector-open" : ""}`}>
      {(navigationOpen || inspectorOpen) && <button className="panel-scrim" aria-label="关闭侧栏" onClick={() => { setNavigationOpen(false); setInspectorOpen(false); }} />}

      <aside id="channel-navigation" className="workspace-sidebar codex-sidebar" aria-label="工作区和频道">
        <header className="codex-sidebar-head">
          <div className="codex-brand">
            <span className="codex-brand-mark"><Icon name="layers" size={16} /></span>
            <strong>GroupChat</strong>
          </div>
          <button
            type="button"
            className="codex-icon-btn"
            onClick={toggleLeftSidebar}
            title="收起侧栏"
            aria-label="收起侧栏"
          >
            <Icon name="panelLeft" size={16} />
          </button>
        </header>

        <button type="button" className="codex-new-thread" onClick={openCreate}>
          <Icon name="edit" size={15} />
          <span>新建频道</span>
        </button>

        <nav className="codex-nav" aria-label="主导航">
          <button type="button" className={view === "chat" ? "is-active" : ""} onClick={() => { setView("chat"); setNavigationOpen(false); }}>
            <Icon name="messageSquare" size={15} />
            <span>对话</span>
          </button>
          <button type="button" className={view === "activity" ? "is-active" : ""} onClick={() => { setView("activity"); setNavigationOpen(false); }}>
            <Icon name="activity" size={15} />
            <span>执行中心</span>
            {runningCount > 0 && <span className="codex-nav-badge">{runningCount}</span>}
          </button>
          <button type="button" className={view === "install" ? "is-active" : ""} onClick={openInstall}>
            <Icon name="terminal" size={15} />
            <span>安装 Agent</span>
          </button>
          <button type="button" className={view === "settings" ? "is-active" : ""} onClick={() => { setView("settings"); setNavigationOpen(false); }}>
            <Icon name="settings" size={15} />
            <span>设置</span>
          </button>
          <button type="button" onClick={() => { setNavigationOpen(false); setShowMobileConnect(true); }}>
            <Icon name="smartphone" size={15} />
            <span>连接手机</span>
          </button>
        </nav>

        <div className="codex-section-label">
          <span>项目频道</span>
          <span>{channels.length}</span>
        </div>

        <nav className="channel-nav codex-channel-list" aria-label="频道列表">
          {channels.length === 0 && <div className="sidebar-empty">还没有项目频道，点击上方「新建频道」开始。</div>}
          {channels.map((channel) => (
            <div key={channel.id} className={`channel-item ${channel.id === activeChannel && view === "chat" ? "is-active" : ""}`}>
              <button
                type="button"
                className="channel-main"
                aria-current={channel.id === activeChannel ? "page" : undefined}
                onClick={() => { void useChat.getState().setActiveChannel(channel.id); setView("chat"); setNavigationOpen(false); }}
                title={channel.project_dir}
              >
                <span className="channel-copy">
                  <strong>{channel.name}</strong>
                  <small>{shortDir(channel.project_dir)}</small>
                </span>
              </button>
              <button
                type="button"
                className="channel-remove"
                title="删除频道"
                aria-label={`删除频道 ${channel.name}`}
                onClick={(event) => { event.stopPropagation(); void deleteChannel(channel.id, channel.name); }}
              >
                <Icon name="close" size={13} />
              </button>
            </div>
          ))}
        </nav>

        <footer className="codex-sidebar-footer">
          <div className="codex-user-chip" title={loadError ? "服务不可用" : connectionText}>
            <span className="codex-user-avatar"><Icon name="user" size={14} /></span>
            <span className="codex-user-copy">
              <strong>你</strong>
              <small><span className={`codex-status-dot ${serviceOnline ? "is-online" : ""}`} />{loadError ? "连接异常" : connectionText}</small>
            </span>
          </div>
          <button
            type="button"
            className="codex-icon-btn"
            onClick={toggleTheme}
            title={theme === "dark" ? "切换到浅色外观" : "切换到深色外观"}
            aria-label={theme === "dark" ? "浅色外观" : "深色外观"}
          >
            <Icon name={theme === "dark" ? "sun" : "moon"} size={15} />
          </button>
        </footer>
      </aside>

      <main className="main-stage codex-stage">
        <header className="stage-topbar codex-topbar">
          <div className="codex-topbar-left">
            <button
              type="button"
              className={`codex-icon-btn codex-sidebar-reveal ${sidebarVisible ? "is-desktop-hidden" : ""}`}
              onClick={toggleLeftSidebar}
              title="展开侧栏"
              aria-label="展开侧栏"
              aria-controls="channel-navigation"
              aria-expanded={navigationOpen || sidebarVisible}
            >
              <Icon name="panelLeft" size={16} />
            </button>
            <div className="codex-title-group">
              <h1>{topbarTitle}</h1>
              {view === "chat" && active?.project_dir && (
                <span className="codex-path-chip" title={active.project_dir}>
                  <Icon name="folder" size={12} />
                  <span>{shortDir(active.project_dir)}</span>
                </span>
              )}
            </div>
          </div>

          <div className="codex-topbar-actions">
            {pendingCount > 0 && (
              <button type="button" className="pending-pill" onClick={() => setView("chat")}>
                <Icon name="clock" size={13} />{pendingCount} 项待确认
              </button>
            )}
            {runningCount > 0 && (
              <span className="running-pill">
                <span className="pulse-dot" />{runningCount} 运行中
              </span>
            )}
            {view === "chat" && active && (
              <>
                <button
                  type="button"
                  className={`codex-icon-btn ${searchOpen ? "is-active" : ""}`}
                  onClick={() => setSearchOpen((open) => !open)}
                  title="搜索历史与归档"
                  aria-label="搜索历史与归档"
                  aria-pressed={searchOpen}
                >
                  <Icon name="search" size={15} />
                </button>
                <button
                  type="button"
                  className="codex-icon-btn is-mobile-hidden"
                  disabled={startingConversation}
                  onClick={() => void handleClearMessages()}
                  title="清空当前消息"
                  aria-label="清空当前消息"
                >
                  <Icon name="trash" size={15} />
                </button>
                <button
                  type="button"
                  className="codex-icon-btn"
                  onClick={() => setShowChannelSettings(true)}
                  title="频道资料与设置"
                  aria-label="频道资料与设置"
                >
                  <Icon name="settings" size={15} />
                </button>
                <button
                  type="button"
                  className="codex-pill-btn"
                  onClick={() => void handleStartConversation()}
                  disabled={startingConversation}
                  title="归档当前对话并开启新会话"
                >
                  <Icon name="plus" size={14} />
                  <span>{startingConversation ? "新建中…" : "新对话"}</span>
                </button>
              </>
            )}
            <button
              type="button"
              className="codex-icon-btn is-mobile-hidden"
              onClick={() => setShowMobileConnect(true)}
              title="连接手机端（扫码访问）"
              aria-label="连接手机端"
            >
              <Icon name="smartphone" size={15} />
            </button>
            <InstallAppButton compact />
            {hasInspector && (
              <button
                type="button"
                className={`codex-icon-btn codex-inspector-toggle ${inspectorVisible || inspectorOpen ? "is-active" : ""}`}
                onClick={toggleRightInspector}
                title="切换成员与群文件面板"
                aria-label="切换成员与群文件面板"
                aria-controls="channel-inspector"
                aria-expanded={inspectorVisible || inspectorOpen}
              >
                <Icon name="panelRight" size={16} />
              </button>
            )}
          </div>
        </header>

        {loadError && <div className="load-error" role="alert">暂时无法连接工作区<button onClick={connectWorkspace}>重新连接</button></div>}

        {view === "chat" && (active ? (
          <section className="chat-view codex-chat-view">
            <NoticeBar />
            <ChatStream
              key={activeChannel}
              members={members}
              onTrace={openTrace}
              jumpTo={jumpTo}
              revision={chatRevision}
              searchOpen={searchOpen}
              onSearchOpenChange={setSearchOpen}
            />
            <Composer mention={mention} onMentionHandled={() => setMention(null)} />
          </section>
        ) : (
          <Welcome onCreate={openCreate} onSettings={() => setView("settings")} onInstall={openInstall} />
        ))}
        {view === "activity" && <ActivityView onMessage={openMessage} members={members} agentStatus={agentStatus} liveEvents={liveEvents} onOpenTrace={openTrace} />}
        {view === "install" && <AgentInstallPage onSettings={() => setView("settings")} onCreate={openCreate} />}
        {view === "settings" && <SettingsView active={active} onManageModels={() => setShowModels(true)} onEditChannel={() => setShowChannelSettings(true)} onCreateAgent={() => setShowCreateAgent(true)} onInstall={openInstall} />}
      </main>

      {hasInspector && (
        <aside id="channel-inspector" className="inspector codex-inspector" aria-label="成员与群文件">
          <header className="codex-inspector-head">
            <div className="codex-segmented" role="tablist" aria-label="频道资源视图">
              <button
                type="button"
                role="tab"
                aria-selected={inspectorTab === "members"}
                className={inspectorTab === "members" ? "is-active" : ""}
                onClick={() => setInspectorTab("members")}
              >
                <Icon name="bot" size={14} />
                <span>成员</span>
                <small>{loadingChannel ? "—" : members.filter(m => m.kind === "external_cli").length}</small>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={inspectorTab === "files"}
                className={inspectorTab === "files" ? "is-active" : ""}
                onClick={() => setInspectorTab("files")}
              >
                <Icon name="folder" size={14} />
                <span>群文件</span>
              </button>
            </div>
            <button
              type="button"
              className="codex-icon-btn"
              onClick={() => { setInspectorOpen(false); setInspectorVisible(false); }}
              aria-label="收起右侧面板"
              title="收起右侧面板"
            >
              <Icon name="close" size={15} />
            </button>
          </header>

          <div className="inspector-scroll codex-inspector-scroll">
            {inspectorTab === "members" ? (
              <>
                <section className="inspector-section team-inspector">
                  <MemberList
                    onOpenContext={openTrace}
                    onMention={mentionMember}
                    onManage={() => setShowChannelSettings(true)}
                    coordinatorName={active?.coordinator_name}
                    primaryAgentName={active?.primary_agent_name}
                  />
                </section>
                <ProactiveControl
                  active={active}
                  members={members.filter(member => member.kind === "external_cli")}
                  onSaved={loadChannels}
                />
              </>
            ) : (
              <section className="inspector-section files-inspector">
                <GroupFiles />
              </section>
            )}
          </div>
        </aside>
      )}

      {trace && <MemberContextDrawer key={`${activeChannel}:${trace.member}:${trace.turnId || ""}`} name={trace.member} initialTurnId={trace.turnId} onClose={() => setTrace(null)} />}
      {showCreateChannel && <CreateChannelModal onClose={() => setShowCreateChannel(false)} onInstall={() => { setShowCreateChannel(false); openInstall(); }} />}
      {showCreateAgent && <CreateAgentModal onClose={() => setShowCreateAgent(false)} />}
      {showChannelSettings && activeChannel && <ChannelSettingsModal channelId={activeChannel} onClose={() => setShowChannelSettings(false)} />}
      {showModels && <ModelsModal onClose={() => setShowModels(false)} />}
      {showMobileConnect && <MobileConnectModal onClose={() => setShowMobileConnect(false)} />}
      <FeedbackHost />
    </div>
  );
}

function NoticeBar() {
  const { notice, proposals, setNotice, approveProposal, rejectProposal } = useChat();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [expanded, setExpanded] = useState(false);
  const startEdit = () => { setDraft(notice); setEditing(true); };
  const save = async () => { await setNotice(draft.trim()); setEditing(false); };
  return (
    <div className="notice-region codex-notice-region">
      {proposals.length > 0 && proposals.map((proposal) => (
        <div key={proposal.id} className="proposal-card">
          <div className="proposal-icon"><Icon name="activity" size={14} /></div>
          <div className="proposal-content">
            <span className="proposal-label">{proposal.proposed_by} 提议更新公告</span>
            <p>{proposal.text}</p>
          </div>
          <div className="proposal-actions">
            <button className="button button-primary button-small" onClick={() => void approveProposal(proposal.id)}>通过</button>
            <button className="button button-quiet button-small" onClick={() => void rejectProposal(proposal.id)}>忽略</button>
          </div>
        </div>
      ))}
      {editing ? (
        <div className="notice-card notice-editor">
          <textarea className="notice-input" value={draft} onChange={(event) => setDraft(event.target.value)} autoFocus rows={3} placeholder="输入频道公告…" />
          <div className="notice-editor-actions">
            <button className="button button-quiet button-small" onClick={() => setEditing(false)}>取消</button>
            <button className="button button-primary button-small" onClick={() => void save()}>保存</button>
          </div>
        </div>
      ) : (
        <div className={`notice-card${expanded ? " is-expanded" : ""}${notice ? "" : " is-empty"}`}>
          <button type="button" className="notice-toggle" aria-expanded={expanded} onClick={() => notice ? setExpanded(value => !value) : startEdit()}>
            <span className="notice-label">公告</span>
            <span className="notice-text">{notice || "添加频道公告…"}</span>
            {notice && <Icon name="chevronDown" size={13} />}
          </button>
          <button type="button" className="notice-edit" onClick={startEdit} title="编辑公告" aria-label="编辑公告">
            <Icon name="edit" size={13} />
          </button>
        </div>
      )}
    </div>
  );
}

function ActivityView({ members, agentStatus, liveEvents, onOpenTrace, onMessage }: {
  members: Member[]; agentStatus: Record<string, string>; liveEvents: Record<string, MemberEvent[]>; onOpenTrace: OpenTrace; onMessage: (id: string) => void;
}) {
  const { activeChannel, runs } = useChat();
  const agents = members.filter(member => member.kind === "external_cli");
  const ordered = Object.values(runs).sort((a, b) => Number(Boolean(a.ended_at)) - Number(Boolean(b.ended_at)) || b.started_at - a.started_at);
  const running = ordered.filter(run => run.status === "running").length;
  const waiting = ordered.filter(run => run.status === "waiting").length;
  return (
    <section className="page-view activity-view">
      <div className="metric-grid">
        <Metric label="执行中" value={running} detail="当前频道" tone="purple" />
        <Metric label="待确认" value={waiting} detail="当前频道" tone="orange" />
        <Metric label="历史任务" value={ordered.filter(run => run.ended_at).length} detail="当前对话" tone="blue" />
        <Metric label="工作成员" value={agents.length} detail="当前频道" tone="green" />
      </div>
      {activeChannel && ordered.length > 0 && (
        <div className="activity-run-list">
          {ordered.map(run => <RunCard key={run.turn_id} run={run} channelId={activeChannel} onTrace={onOpenTrace} onMessage={onMessage} summary />)}
        </div>
      )}
      <div className="runtime-list">
        {agents.map(member => (
          <TaskCard key={member.name} member={member} status={agentStatus[member.name] || member.status} events={liveEvents[member.name] || []} onOpen={() => onOpenTrace(member.name)} />
        ))}
      </div>
    </section>
  );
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

  return (
    <section className="proactive-inline" aria-label="主动唤起 Agent">
      <div className="proactive-inline-head">
        <strong>自动协作</strong>
        <button type="button" className="button button-primary button-small proactive-trigger-button" disabled={!active || triggering || saving || !members.length} onClick={() => void trigger()}>
          {triggering ? "提交中…" : "主动唤起"}
        </button>
      </div>
      {triggerMessage && <p className="proactive-trigger-feedback" role="status">{triggerMessage}</p>}
      {error && <p className="form-error" role="alert">{error}</p>}
      <details className="proactive-options">
        <summary>{interval ? `每 ${interval} 分钟自动巡查` : "仅手动唤起"} · {mode === "all" ? "全部 Agent" : `${selected.length} 位 Agent`}</summary>
        <div className="proactive-inline-mode">
          <button type="button" className={`button button-small ${mode === "all" ? "is-active" : "button-quiet"}`} onClick={selectAll}>全部</button>
          <button type="button" className={`button button-small ${mode === "selected" ? "is-active" : "button-quiet"}`} onClick={selectSpecific}>指定</button>
        </div>
        {mode === "selected" && (
          <div className="proactive-inline-members">
            {members.map(member => (
              <label key={member.name}>
                <input type="checkbox" checked={selected.includes(member.name)} onChange={() => toggleMember(member.name)} />
                <span>{memberLabel(member)}</span>
              </label>
            ))}
          </div>
        )}
        <label className="proactive-inline-interval">
          <span>自动唤醒间隔</span>
          <select value={interval} onChange={event => setInterval(Number(event.target.value))}>
            <option value={0}>关闭自动间隔</option>
            <option value={5}>每 5 分钟</option>
            <option value={15}>每 15 分钟</option>
            <option value={30}>每 30 分钟</option>
            <option value={60}>每 1 小时</option>
            <option value={180}>每 3 小时</option>
            <option value={360}>每 6 小时</option>
            <option value={720}>每 12 小时</option>
            <option value={1440}>每天</option>
          </select>
        </label>
        <div className="proactive-inline-footer">
          <span className={error && !saved ? "is-error" : ""}>{saved ? error || "已保存" : error || (interval ? "已设置自动间隔" : "仅手动唤起")}</span>
          <button className="button button-quiet button-small" disabled={!active || saving || triggering} onClick={() => void save()}>{saving ? "保存中…" : "保存设置"}</button>
        </div>
      </details>
    </section>
  );
}

function SettingsView({ active, onManageModels, onEditChannel, onCreateAgent, onInstall }: { active: { id: string; name: string; project_dir: string } | undefined; onManageModels: () => void; onEditChannel: () => void; onCreateAgent: () => void; onInstall: () => void }) {
  const { models } = useChat();
  return (
    <section className="page-view settings-view">
      <div className="settings-layout">
        <div className="settings-main">
          <WorkspaceSettings onInstall={onInstall} />
          <section className="settings-card">
            <div className="settings-card-header">
              <div>
                <h2>模型目录</h2>
                <p>{models.length ? `${models.length} 个模型已配置` : "使用 Agent 自带模型，或添加自定义模型。"}</p>
              </div>
              <button className="button button-quiet button-small" onClick={onManageModels}><Icon name="settings" size={13} />管理模型</button>
            </div>
            <ModelList onManage={onManageModels} />
          </section>
        </div>
        <aside className="settings-side">
          <section className="settings-card project-settings-card">
            <h2>当前项目</h2>
            <p>{active?.name || "未选择频道"}</p>
            {active && <p className="project-path">{active.project_dir}</p>}
            <button className="button button-quiet button-small" disabled={!active} onClick={onEditChannel}>编辑频道与成员</button>
          </section>
          <section className="settings-card project-settings-card">
            <h2>Agent 模板</h2>
            <p>保存可在多个频道复用的 Agent 配置。</p>
            <button className="button button-quiet button-small" onClick={onCreateAgent}><Icon name="plus" size={13} />新建模板</button>
          </section>
        </aside>
      </div>
    </section>
  );
}

function Metric({ label, value, detail, tone }: { label: string; value: number; detail: string; tone: string }) {
  return <div className={`metric-card tone-${tone}`}><span className="metric-label">{label}</span><strong>{value}</strong><small>{detail}</small></div>;
}

function shortDir(path: string): string {
  if (!path) return "";
  const parts = path.split("/").filter(Boolean);
  return parts.length > 2 ? "…/" + parts.slice(-2).join("/") : "/" + parts.join("/");
}
