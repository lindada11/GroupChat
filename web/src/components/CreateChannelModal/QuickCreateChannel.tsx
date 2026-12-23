import { useEffect, useRef, useState } from "react";
import { api, emptyMember, errorText, type Installation, type LocalMember } from "../../workspace-api";
import { useChat } from "../../stores/chat";
import { Modal } from "../Modal/Modal";
import { RuntimeList, useRuntimeDiscovery } from "../RuntimeDiscovery";
import { AgentIcon } from "../AgentIcon";
import { Icon } from "../Icon";
import { confirmAction } from "../../feedback";
import { CoordinatorControl } from "./CoordinatorControl";

export interface ChannelSeed { name: string; projectDir: string; members: LocalMember[]; coordinatorEnabled: boolean; coordinatorSelection: string }

const starterRoles = [
  { name: "developer", role: "开发工程师", responsibility: "实现需求、修复问题并运行验证。" },
  { name: "reviewer", role: "代码审查员", responsibility: "检查设计和实现，发现问题并提出改进建议。" },
];

function createMember(item: Installation, members: LocalMember[]): LocalMember {
  const starter = starterRoles.find(role => !members.some(member => member.name === role.name));
  let name = starter?.name || item.backend;
  let index = 2;
  while (members.some(member => member.name === name)) name = `${item.backend}-${index++}`;
  return { ...emptyMember(), name, role: starter?.role || "团队成员", responsibility: starter?.responsibility || "",
    backend: item.backend, installation_id: item.id, display_name: item.display_name };
}

export function QuickCreateChannel({ onClose, onAdvanced, onInstall }: { onClose: () => void; onAdvanced: (seed: ChannelSeed) => void; onInstall: () => void }) {
  const runtime = useRuntimeDiscovery();
  const { loadChannels, setActiveChannel } = useChat();
  const [name, setName] = useState("");
  const [projectDir, setProjectDir] = useState<string | null>(null);
  const [projectsDir, setProjectsDir] = useState("");
  const [members, setMembers] = useState<LocalMember[]>([]);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState("");
  const [teamEdited, setTeamEdited] = useState(false);
  const [coordinatorEnabled, setCoordinatorEnabled] = useState(true);
  const [coordinatorSelection, setCoordinatorSelection] = useState("");
  const initialized = useRef(false);

  useEffect(() => { void api<{ projects_dir: string }>("/settings").then(settings => setProjectsDir(settings.projects_dir)).catch(reason => setError(errorText(reason))); }, []);
  useEffect(() => {
    if (initialized.current || runtime.scanning || !runtime.available.length) return;
    initialized.current = true;
    const first = createMember(runtime.available[0], []);
    setMembers([first, createMember(runtime.available[1] || runtime.available[0], [first])]);
  }, [runtime.scanning, runtime.available]);

  const slug = name.trim().replace(/[\\/:*?"<>|\u0000-\u001f]/g, "-").replace(/^\.+|\.+$/g, "");
  const defaultDir = projectsDir && slug ? `${projectsDir.replace(/\/$/, "")}/${slug}` : "";
  const directory = projectDir ?? defaultDir;
  const selectedCoordinator = members.some(member => member.name === coordinatorSelection) ? coordinatorSelection : "";
  const coordinatorName = coordinatorEnabled && members.length > 2 ? selectedCoordinator || members[0].name : "";
  const seed: ChannelSeed = { name: name.trim(), projectDir: directory.trim(), members, coordinatorEnabled, coordinatorSelection: selectedCoordinator };
  const missingRuntime = members.some(member => !runtime.available.some(item => item.id === member.installation_id));
  const ready = !!seed.name && !!seed.projectDir && !!members.length && !missingRuntime;
  const addMember = (item: Installation) => { setTeamEdited(true); setMembers(current => current.length < 20 ? [...current, createMember(item, current)] : current); };
  const create = async () => {
    if (!ready || creating) return;
    setCreating(true); setError("");
    try {
      const result = await api<{ id: string }>("/channels", "POST", { name: seed.name, project_dir: seed.projectDir, members: seed.members, coordinator_name: coordinatorName });
      await loadChannels();
      if (useChat.getState().activeChannel !== result.id) await setActiveChannel(result.id);
      onClose();
    } catch (reason) { setError(errorText(reason)); }
    finally { setCreating(false); }
  };
  const beforeClose = () => !creating && (!name.trim() && projectDir === null && !teamEdited || confirmAction({ title: "放弃新频道？", description: "还没有创建频道。", confirmLabel: "放弃", danger: true }));
  const footer = <><button className="button button-quiet quick-advanced" disabled={creating} onClick={() => onAdvanced(seed)}><Icon name="spark" size={15} />高级筹备</button><button className="button button-primary" disabled={!ready || creating} onClick={() => void create()}>{creating ? "创建中…" : "创建频道"}<Icon name="chevronRight" size={15} /></button></>;

  return <Modal title="新建频道" eyebrow="项目与团队" onClose={onClose} beforeClose={beforeClose} footer={footer} className="quick-channel-modal">
    <div className="quick-channel-content">
      <section className="quick-project-fields">
        <label className="form-field"><span className="form-label">频道名称</span><input className="form-input" autoFocus value={name} onChange={event => setName(event.target.value)} placeholder="例如：应用开发" /></label>
        <label className="form-field"><span className="form-label">项目目录</span><input className="form-input is-mono" value={directory} onChange={event => setProjectDir(event.target.value)} placeholder={projectsDir || "输入本机目录路径"} />{projectDir !== null && <button className="quick-link" type="button" onClick={() => setProjectDir(null)}>使用默认目录</button>}</label>
      </section>
      <div className="quick-team-grid">
        <section className="quick-runtimes"><header><h3>本地 Agent <span>{runtime.available.length}</span></h3><button className="quick-link" disabled={runtime.scanning} onClick={() => void runtime.rescan()}>{runtime.scanning ? "检测中…" : "重新检测"}</button></header>
          {runtime.available.length ? <RuntimeList installations={runtime.available} onAdd={addMember} addDisabled={members.length >= 20} /> : <p className="quick-empty">{runtime.scanning ? "正在搜索本机 Agent…" : "尚未发现 CLI。安装并登录后重新检测，或在高级筹备中手动选择。"}</p>}
          {runtime.error && <p className="form-error" role="alert">{runtime.error}</p>}
          {(runtime.available.length < runtime.installations.length || (!runtime.scanning && !runtime.available.length)) && <button className="quick-link quick-install-more" disabled={creating} onClick={() => void Promise.resolve(beforeClose()).then(confirmed => { if (confirmed) onInstall(); })}><Icon name="terminal" size={14} />安装更多 Agent</button>}
        </section>
        <section className="quick-roster"><header><h3>协作团队 <span>{members.length}</span></h3></header>
          {members.length ? <div className="quick-member-list">{members.map((member, index) => <div className="quick-member" key={member.name}><span className="quick-member-icon"><AgentIcon backend={member.backend} name={member.display_name} size={22} /></span><div className="quick-member-fields"><input aria-label={`角色 ${index + 1}`} value={member.role} onChange={event => { setTeamEdited(true); setMembers(current => current.map(item => item.name === member.name ? { ...item, role: event.target.value } : item)); }} /><small>{member.display_name} · @{member.name}{coordinatorName === member.name && <span className="coordinator-badge">统筹者</span>}</small></div><button className="icon-button" type="button" title="移除角色" aria-label={`移除 ${member.role}`} onClick={() => { setTeamEdited(true); setMembers(current => current.filter(item => item.name !== member.name)); }}><Icon name="close" size={15} /></button></div>)}</div> : <p className="quick-empty">从左侧添加 Agent，也可以让同一个 CLI 担任多个角色。</p>}
          <CoordinatorControl members={members} enabled={coordinatorEnabled} selected={selectedCoordinator} automaticLabel={`自动选择 · @${members[0]?.name || ""}`} disabled={creating} onEnabled={value => { setTeamEdited(true); setCoordinatorEnabled(value); }} onSelected={value => { setTeamEdited(true); setCoordinatorSelection(value); }} />
          {missingRuntime && <p className="form-error">部分成员的 CLI 已不可用，请重新检测或移除该成员。</p>}
        </section>
      </div>
      {error && <p className="form-error" role="alert">{error}</p>}
    </div>
  </Modal>;
}
