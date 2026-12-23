import { useEffect, useRef, useState } from "react";
import { useChat, type Member } from "../../stores/chat";
import { api, emptyMember, errorText, toolPermissionSummary, useBackendModels, type Installation, type LocalMember } from "../../workspace-api";
import { Modal } from "../Modal/Modal";
import { MemberFields } from "./MemberFields";
import { confirmAction } from "../../feedback";
import { useGuardedClose } from "../../overlay";
import { memberLabel } from "../../member-display";

interface ChannelProfile {
  name: string;
  background: string;
  notice: string;
  agent_wakeup_enabled?: boolean;
  coordinator_name?: string;
}

export function ChannelSettingsModal({ channelId, onClose }: { channelId: string; onClose: () => void }) {
  const { loadChannels, loadMembers, loadNotice } = useChat();
  const [profile, setProfile] = useState<ChannelProfile>({ name: "", background: "", notice: "" });
  const [savedProfile, setSavedProfile] = useState<ChannelProfile>({ name: "", background: "", notice: "" });
  const [members, setMembers] = useState<Member[]>([]);
  const [installations, setInstallations] = useState<Installation[]>([]);
  const [draft, setDraft] = useState<LocalMember | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  const editorRef = useRef<HTMLDivElement>(null);
  const selectedMember = members.find(member => member.name === editing && member.backend === draft?.backend);
  const hasDraft = !!draft;
  useEffect(() => {
    if (!hasDraft) return;
    requestAnimationFrame(() => editorRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" }));
  }, [editing, hasDraft]);
  const path = `/channels/${channelId}`;
  const modelOptions = useBackendModels(draft ? [draft.backend] : []);
  const changes = Object.fromEntries(Object.entries(profile).filter(
    ([key, value]) => value !== savedProfile[key as keyof ChannelProfile],
  ));
  const dirty = !!draft || Object.keys(changes).length > 0;
  const requestClose = useGuardedClose(onClose, async () => !dirty || await confirmAction({ title: "放弃未保存的频道设置？", description: "关闭后修改的名称、背景、公告和正在编辑的成员都不会保留。", confirmLabel: "放弃", danger: true }));
  const refreshMembers = async () => {
    const data = await api(`${path}/members`);
    const next: Member[] = (data.members || []).filter((member: Member) => member.kind !== "human");
    setMembers(next);
    const clearMissingCoordinator = (current: ChannelProfile) => current.coordinator_name && !next.some(member => member.name === current.coordinator_name) ? { ...current, coordinator_name: "" } : current;
    setProfile(clearMissingCoordinator); setSavedProfile(clearMissingCoordinator);
    await Promise.all([loadMembers(), loadChannels()]);
  };
  useEffect(() => { let alive = true; void Promise.all([api(`${path}/info`), api(`${path}/members`), api("/agent-installations")]).then(([info, roster, registry]) => { if (!alive) return; const loaded = { name: info.name || "", background: info.background || "", notice: info.notice || "", agent_wakeup_enabled: info.agent_wakeup_enabled, coordinator_name: info.coordinator_name || "" }; setProfile(loaded); setSavedProfile(loaded); setMembers((roster.members || []).filter((member: Member) => member.kind !== "human")); setInstallations(registry.installations || []); }).catch(error => { if (alive) setError(errorText(error)); }).finally(() => { if (alive) setLoading(false); }); return () => { alive = false; }; }, [channelId]);
  const act = async (work: () => Promise<void>) => { setBusy(true); setError(""); setSaved(false); try { await work(); } catch (error) { setError(errorText(error)); } finally { setBusy(false); } };
  const saveMember = () => void act(async () => { if (!draft?.name.trim()) throw new Error("成员调用名必填"); const { name, ...fields } = draft; await api(editing ? `${path}/members/${encodeURIComponent(editing)}` : `${path}/members`, editing ? "PUT" : "POST", editing ? fields : { ...fields, name: name.trim() }); setDraft(null); setEditing(null); await refreshMembers(); });
  return <Modal title="频道设置" subtitle="维护项目背景与频道专属角色。" onClose={requestClose} className="channel-settings-modal" footer={<><button className="button button-quiet" onClick={() => void requestClose()}>关闭</button><button className="button button-primary" disabled={loading || busy || !!draft} onClick={() => void act(async () => { await api(`${path}/profile`, "PUT", changes); setSavedProfile(profile); await Promise.all([loadChannels(), loadNotice()]); setSaved(true); })}>{busy ? "保存中…" : "保存频道"}</button></>}>
    {loading ? <p role="status">加载中…</p> : <div className="form-stack"><label className="form-field"><span className="form-label">频道名称</span><input className="form-input" value={profile.name} onChange={event => setProfile({ ...profile, name: event.target.value })} /></label><label className="form-field"><span className="form-label">项目背景</span><textarea className="form-input form-textarea" rows={4} value={profile.background} onChange={event => setProfile({ ...profile, background: event.target.value })} /></label><label className="form-field"><span className="form-label">群公告</span><textarea className="form-input form-textarea" rows={3} value={profile.notice} onChange={event => setProfile({ ...profile, notice: event.target.value })} /></label>
    {profile.agent_wakeup_enabled !== undefined && <div className="form-field">
      <label className="agent-wakeup-toggle">
        <input type="checkbox" checked={profile.agent_wakeup_enabled}
          onChange={event => setProfile({ ...profile, agent_wakeup_enabled: event.target.checked })} />
        Agent 互相唤醒
      </label>
      <span className="form-hint">开启后，Agent 可用独立一行「@成员 具体任务」唤醒同频道成员。关闭后，可在发送单条消息时授权派活。</span>
    </div>}
    <label className="form-field"><span className="form-label">统筹者</span><select className="form-input" value={profile.coordinator_name || ""} onChange={event => setProfile({ ...profile, coordinator_name: event.target.value })}><option value="">关闭统筹者</option>{members.map(member => <option key={member.name} value={member.name}>{memberLabel(member)} · @{member.name}</option>)}</select><span className="form-hint">统筹者负责团队分工、进度跟踪与成果汇总。</span></label>
    <div className="form-field"><span className="form-label">频道成员</span>{members.map(member => <div key={member.name} className={`member-config-row${editing === member.name && draft ? " is-editing" : ""}`}><span><strong>{memberLabel(member)}</strong><small>@{member.name} · {member.backend} · {member.role || "未设角色"}</small>{member.tool_permissions_supported && member.tool_permissions && (
      <small>{toolPermissionSummary(member.backend, member.tool_permissions)}</small>
    )}</span><div className="inline-actions"><button className="button button-quiet button-small" disabled={busy} onClick={() => { setEditing(member.name); setDraft({ name: member.name, backend: member.backend || "codex", installation_id: member.installation_id || "", display_name: member.display_name || "", role: member.role || "", background: member.background || "", responsibility: member.responsibility || "", model: member.model || "", avatar: member.avatar, tool_permissions: member.tool_permissions }); }}>编辑</button><button className="button button-quiet button-small" disabled={busy} onClick={() => void act(async () => { if (!(await confirmAction({ title: `从频道移除 ${memberLabel(member)}？`, description: "它的会话会被清除，之后可以重新添加。", confirmLabel: "移除", danger: true }))) return; await api(`${path}/members/${encodeURIComponent(member.name)}`, "DELETE"); await refreshMembers(); })}>移除</button></div></div>)}{!draft && <button className="button button-quiet button-small" disabled={busy} onClick={() => { setEditing(null); setDraft(emptyMember()); }}>添加频道角色</button>}</div>
    {draft && <div ref={editorRef} className="member-editor"><h3>{editing ? `编辑 @${editing}` : "新建频道角色"}</h3><MemberFields value={draft} onChange={setDraft} installations={installations} editing={!!editing} toolPermissionsSupported={selectedMember?.tool_permissions_supported} toolPermissionModes={selectedMember?.tool_permission_modes} models={modelOptions[draft.backend] ?? null} /><div className="inline-actions"><button className="button button-primary button-small" disabled={busy} onClick={saveMember}>{busy ? "保存中…" : "保存角色"}</button><button className="button button-quiet button-small" disabled={busy} onClick={() => { setDraft(null); setEditing(null); }}>取消</button></div></div>}{saved && <span className="form-hint" role="status">频道已保存</span>}</div>}{error && <div className="form-error" role="alert">{error}</div>}
  </Modal>;
}
