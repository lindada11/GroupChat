import { useEffect, useState } from "react";
import { useChat } from "../../stores/chat";
import { Icon } from "../Icon";
import { AgentIcon } from "../AgentIcon";
import { confirmAction, toast } from "../../feedback";
import { memberLabel, memberSubline } from "../../member-display";
import { api, errorText, type Installation } from "../../workspace-api";

export function MemberList({ onOpenContext, onMention, onManage, coordinatorName, primaryAgentName }: { onOpenContext: (name: string) => void; onMention?: (name: string) => void; onManage?: () => void; coordinatorName?: string; primaryAgentName?: string }) {
  const { members, agentStatus, loadMembers } = useChat();
  const agents = members.filter((member) => member.kind === "external_cli");
  const humans = members.filter((member) => member.kind === "human");
  const [picking, setPicking] = useState(false);

  const removeMember = async (name: string, displayName: string) => {
    const id = useChat.getState().activeChannel;
    if (!id) return;
    const approved = await confirmAction({ title: `从频道移除 ${displayName}？`, description: "它的会话会被清除，之后可以重新添加。", confirmLabel: "移除", danger: true });
    if (!approved) return;
    try {
      const response = await fetch(`/api/channels/${id}/members/${encodeURIComponent(name)}`, { method: "DELETE" });
      if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || `移除失败 (${response.status})`);
      await Promise.all([loadMembers(), useChat.getState().loadChannels()]);
    } catch (error) {
      toast(error instanceof Error ? error.message : "移除失败", "error");
    }
  };

  return (
    <section className="members-section">
      <div className="section-toolbar">
        <div className="section-title">
          <span className="section-icon"><Icon name="bot" size={14} /></span>
          <span>Agent</span>
          <span className="section-badge">{agents.length}</span>
        </div>
        <button
          className="section-action"
          onClick={() => setPicking((value) => !value)}
          title="添加成员"
          aria-label="添加成员"
        >
          <Icon name="plus" size={14} />
        </button>
      </div>

      {picking && <AgentPicker onClose={() => setPicking(false)} onManage={onManage ? () => { setPicking(false); onManage(); } : undefined} />}

      <div className="member-list">
        {agents.map((member) => {
          const status = agentStatus[member.name] || member.status || "offline";
          return (
            <div key={member.name} className="member-item">
              <div className="member-avatar"><AgentIcon backend={member.backend} name={member.name} title={memberLabel(member)} size={21} /></div>
              <button type="button" className="member-copy member-open-button" onClick={() => onOpenContext(member.name)} title="打开执行轨迹">
                <strong>{memberLabel(member)}</strong>
                <span><StatusBadge status={status} /> {memberSubline(member)}</span>
                <small className={`member-state-label is-${status}`}>
                  {statusLabel(status)}
                  {coordinatorName === member.name
                    ? <span className="coordinator-badge">统筹者</span>
                    : !coordinatorName && primaryAgentName === member.name
                      ? <span className="coordinator-badge is-primary">主 Agent</span>
                      : null}
                </small>
                {member.runtime_detail && <small className={`member-runtime-detail is-${status}`}>{member.runtime_detail}</small>}
              </button>
              <div className="member-actions">
                {onMention && <button className="member-action mention-member-action" onClick={() => onMention(member.name)} title={`@${member.name}`} aria-label={`给 ${memberLabel(member)} 派活`}>@</button>}
                <button className="member-action" onClick={(event) => { event.stopPropagation(); onOpenContext(member.name); }} title="查看执行轨迹" aria-label={`查看 ${member.display_name} 的执行轨迹`}>
                  <Icon name="activity" size={13} />
                </button>
                <button className="member-action is-danger" onClick={(event) => { event.stopPropagation(); void removeMember(member.name, member.display_name); }} title="移除成员" aria-label={`移除 ${member.display_name}`}>
                  <Icon name="close" size={13} />
                </button>
              </div>
            </div>
          );
        })}
      </div>

      {agents.length === 0 && !picking && <div className="section-empty">还没有 agent，点击右上角添加。</div>}

      <div className="subsection-title">
        <span>成员</span>
        <span className="subsection-line" />
      </div>
      <div className="member-list people-list">
        {humans.map((member) => (
          <div key={member.name} className="member-item person-item">
            <div className="member-avatar">{member.avatar || "🙂"}</div>
            <div className="member-copy">
              <strong>{member.display_name}</strong>
              <span><StatusBadge status="online" /> 群主</span>
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}

function StatusBadge({ status }: { status: string }) {
  if (status === "running") return <span className="presence-spinner" title="运行中" />;
  const state = status === "ready" || status === "online" ? "is-online" : status === "waiting" ? "is-waiting" : status === "quota_exhausted" ? "is-quota" : status === "error" || status === "cancelled" ? "is-error" : "is-offline";
  return <span className={`presence-dot ${state}`} title={status} />;
}

function statusLabel(status: string) {
  return ({ ready: "就绪", online: "在线", running: "执行中", waiting: "待确认", error: "执行失败", quota_exhausted: "额度不足", offline: "离线", cancelled: "已停止" } as Record<string, string>)[status] || status;
}

function AgentPicker({ onClose, onManage }: { onClose: () => void; onManage?: () => void }) {
  const { loadMembers, members } = useChat();
  const [catalog, setCatalog] = useState<{ name: string; display_name: string; avatar: string; backend: string; command?: string }[]>([]);
  const [installations, setInstallations] = useState<Installation[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [adding, setAdding] = useState(false);
  const present = new Set(members.map((member) => member.name));

  useEffect(() => {
    let alive = true;
    Promise.all([api("/agents"), api("/agent-installations")])
      .then(([catalog, registry]) => {
        if (alive) { setCatalog(catalog.agents || []); setInstallations(registry.installations || []); }
      })
      .catch(reason => { if (alive) setError(errorText(reason)); })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => { alive = false; };
  }, []);

  const add = async (name: string) => {
    const id = useChat.getState().activeChannel;
    if (!id) return;
    setAdding(true); setError("");
    try { await api(`/channels/${id}/members`, "POST", { name }); await loadMembers(); onClose(); }
    catch (reason) { setError(errorText(reason)); }
    finally { setAdding(false); }
  };

  return (
    <div className="agent-picker">
      <div className="picker-heading">
        <span>添加 Agent</span>
        <button onClick={onClose} title="关闭" aria-label="关闭"><Icon name="close" size={13} /></button>
      </div>
      {loading && <div className="picker-empty">加载中…</div>}
      {error && <div className="form-error" role="alert">{error}</div>}
      {!loading && catalog.length === 0 && <div className="picker-empty">还没有 Agent 模板</div>}
      {!loading && catalog.map((agent) => {
        const available = !!agent.command || installations.some(item => item.backend === agent.backend && item.status === "available");
        return (
        <button
          key={agent.name}
          className={`picker-item ${present.has(agent.name) || !available ? "is-disabled" : ""}`}
          disabled={present.has(agent.name) || !available || adding}
          onClick={() => add(agent.name)}
        >
          <span className="picker-avatar"><AgentIcon backend={agent.backend} name={agent.name} title={agent.display_name} size={18} /></span>
          <span className="picker-copy">
            <strong>{agent.display_name}</strong>
            <small>@{agent.name}</small>
          </span>
          {present.has(agent.name) ? <span className="picker-added">已在场</span> : !available && <span className="picker-added">CLI 未就绪</span>}
        </button>
      ); })}
      {onManage && <button className="button button-quiet button-small picker-custom" onClick={onManage}><Icon name="plus" size={13} />创建频道角色</button>}
    </div>
  );
}
