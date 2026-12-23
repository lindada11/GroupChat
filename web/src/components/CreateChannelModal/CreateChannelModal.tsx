import { useEffect, useState } from "react";
import { useChat } from "../../stores/chat";
import { api, emptyMember, errorText, installationLabel, useBackendModels, type Installation, type LocalMember } from "../../workspace-api";
import { Modal } from "../Modal/Modal";
import { MemberFields } from "../ChannelSettings/MemberFields";
import { AgentIcon } from "../AgentIcon";
import { Icon } from "../Icon";
import { confirmAction } from "../../feedback";
import { useGuardedClose } from "../../overlay";
import { memberLabel, memberSubline } from "../../member-display";
import { QuickCreateChannel, type ChannelSeed } from "./QuickCreateChannel";
import { CoordinatorControl } from "./CoordinatorControl";

interface CatalogAgent { name: string; display_name: string; avatar?: string; backend: string; role?: string; model?: string; responsibility?: string; background?: string; installation_id?: string }
interface DraftFile { path: string; content: string }
interface PrepMessage { role: "user" | "assistant"; content: string }
interface PrepResult { reply: string; draft: { members: LocalMember[]; background: string; notice: string; files: DraftFile[]; folders?: string[]; coordinator_name?: string }; preparer_id: string; warnings: string[] }
type DraftMember = LocalMember & { uid: string; drafted?: boolean };

const NAME_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/;
const newUid = () => `member-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`;
const asDraftMember = (member: LocalMember): DraftMember => ({ ...member, uid: newUid() });
const toApiMember = (member: DraftMember): LocalMember => ({
  name: member.name, agent_name: member.agent_name, backend: member.backend, installation_id: member.installation_id,
  display_name: member.display_name, role: member.role, background: member.background, responsibility: member.responsibility,
  model: member.model, avatar: member.avatar, tool_permissions: member.tool_permissions,
});
const displayModel = (model: string) => {
  if (!model) return "Harness 默认";
  if (model.startsWith("catalog:")) return `项目模型池 · ${model.slice("catalog:".length)}`;
  if (model.startsWith("harness:")) return `Harness · ${model.slice("harness:".length)}`;
  return model;
};

/** A project-aware preparation chat. Nothing is written until the user creates the channel. */
export function CreateChannelModal({ onClose, onInstall }: { onClose: () => void; onInstall: () => void }) {
  const [seed, setSeed] = useState<ChannelSeed | null>(null);
  return seed ? <CreateChannelStudio onClose={onClose} seed={seed} /> : <QuickCreateChannel onClose={onClose} onAdvanced={setSeed} onInstall={onInstall} />;
}

function CreateChannelStudio({ onClose, seed }: { onClose: () => void; seed: ChannelSeed }) {
  const { loadChannels, setActiveChannel } = useChat();
  const [name, setName] = useState(seed.name);
  const [projectDir, setProjectDir] = useState(seed.projectDir);
  const [agentWakeup, setAgentWakeup] = useState(true);
  const [notice, setNotice] = useState("");
  const [background, setBackground] = useState("");
  const [installations, setInstallations] = useState<Installation[]>([]);
  const [preparer, setPreparer] = useState("");
  const [agents, setAgents] = useState<CatalogAgent[]>([]);
  const [members, setMembers] = useState<DraftMember[]>(() => seed.members.map(asDraftMember));
  const [coordinatorEnabled, setCoordinatorEnabled] = useState(seed.coordinatorEnabled);
  const [coordinatorSelection, setCoordinatorSelection] = useState(seed.coordinatorSelection);
  const [recommendedCoordinator, setRecommendedCoordinator] = useState("");
  const [selectedUid, setSelectedUid] = useState<string | null>(() => members[0]?.uid || null);
  const [chatMessages, setChatMessages] = useState<PrepMessage[]>([]);
  const [chatInput, setChatInput] = useState("");
  const [drafting, setDrafting] = useState(false);
  const [creating, setCreating] = useState(false);
  const [drafted, setDrafted] = useState(false);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [draftFiles, setDraftFiles] = useState<DraftFile[]>([]);
  const [draftFolders, setDraftFolders] = useState<string[]>([]);
  const [newDraftFolder, setNewDraftFolder] = useState("");
  const [editingDraftFolder, setEditingDraftFolder] = useState<string | null>(null);
  const [draftFolderValue, setDraftFolderValue] = useState("");
  const [selectedFilePath, setSelectedFilePath] = useState<string | null>(null);
  const [filePath, setFilePath] = useState("");
  const [fileContent, setFileContent] = useState("");
  const [error, setError] = useState("");
  const busy = drafting || creating;
  const modelOptions = useBackendModels(members.map(member => member.backend));
  const selectedCoordinator = members.some(member => member.name && member.name === coordinatorSelection) ? coordinatorSelection : "";
  const recommendedName = members.some(member => member.name && member.name === recommendedCoordinator) ? recommendedCoordinator : "";
  const coordinatorName = coordinatorEnabled && members.length > 2 ? selectedCoordinator || recommendedName || members.find(member => member.name)?.name || "" : "";

  const enterChannel = async (channelId: string) => { await loadChannels(); if (useChat.getState().activeChannel !== channelId) await setActiveChannel(channelId); onClose(); };
  useEffect(() => {
    let alive = true;
    void Promise.all([api("/agents"), api("/agent-installations"), api("/settings")]).then(([catalog, registry, settings]) => {
      if (!alive) return;
      setAgents(catalog.agents || []);
      setInstallations(registry.installations || []);
      setPreparer(settings.default_preparer_id || "");
    }).catch(reason => { if (alive) setError(errorText(reason)); });
    return () => { alive = false; };
  }, []);

  const requestClose = useGuardedClose(onClose, async () => {
    const typed = name.trim() || projectDir.trim() || chatInput.trim() || chatMessages.length || notice.trim() || background.trim() || members.length || draftFiles.length || draftFolders.length;
    return !typed || await confirmAction({ title: "放弃这个频道的配置？", description: "关闭后对话、成员身份、群公告和群文件草稿都不会保留。", confirmLabel: "放弃", danger: true });
  });

  const updateMember = (uid: string, next: LocalMember) => {
    const previous = members.find(member => member.uid === uid);
    if (previous?.name && previous.name !== next.name) {
      if (coordinatorSelection === previous.name) setCoordinatorSelection(next.name);
      if (recommendedCoordinator === previous.name) setRecommendedCoordinator(next.name);
    }
    setMembers(list => list.map(member => member.uid === uid ? { ...next, uid, drafted: false } : member));
  };
  const removeMember = (uid: string) => {
    const next = members.filter(member => member.uid !== uid);
    setMembers(next);
    if (selectedUid === uid) setSelectedUid(next[0]?.uid || null);
  };
  const toggleAgent = (agent: CatalogAgent) => {
    const existing = members.find(member => member.agent_name === agent.name);
    if (existing) { removeMember(existing.uid); return; }
    const member = asDraftMember({
      name: agent.name, agent_name: agent.name, backend: agent.backend,
      installation_id: agent.installation_id || "", display_name: agent.display_name,
      role: agent.role || "", background: agent.background || "", responsibility: agent.responsibility || "", model: agent.model || "",
    });
    setMembers(list => [...list, member]);
    setSelectedUid(member.uid);
  };
  const addLocalMember = () => {
    const member = asDraftMember(emptyMember());
    setMembers(list => [...list, member]);
    setSelectedUid(member.uid);
  };

  const memberProblem = () => {
    const names = members.map(member => member.name.trim());
    if (names.some(value => !NAME_PATTERN.test(value) || value === "you")) return "成员调用名只能用字母、数字、下划线或连字符";
    if (new Set(names).size !== names.length) return "成员调用名不能重复";
    return "";
  };
  const missing = () => {
    const gaps: string[] = [];
    if (!name.trim()) gaps.push("频道名称");
    if (!projectDir.trim()) gaps.push("项目目录");
    if (!members.length) gaps.push("至少一个成员");
    else if (memberProblem()) gaps.push(memberProblem());
    return gaps;
  };
  const preparationMissing = () => {
    const gaps: string[] = [];
    if (!projectDir.trim()) gaps.push("项目目录");
    if (!members.length) gaps.push("至少一个成员");
    else if (memberProblem()) gaps.push(memberProblem());
    return gaps;
  };

  const sendPrepMessage = () => void (async () => {
    const message = chatInput.trim();
    const gaps = preparationMissing();
    if (gaps.length) { setError(`请先填写：${gaps.join("、")}`); return; }
    if (!message) return;
    setDrafting(true); setError("");
    const previousInput = chatInput;
    setChatInput("");
    setChatMessages(list => [...list, { role: "user", content: message }]);
    try {
      const result = await api<PrepResult>("/identity-drafts/chat", "POST", {
        message, history: chatMessages, project_dir: projectDir.trim(), preparer_id: preparer || null,
        coordinator_enabled: coordinatorEnabled, coordinator_name: selectedCoordinator,
        members: members.map(toApiMember), draft: { members: members.map(toApiMember), background, notice, files: draftFiles, folders: draftFolders, coordinator_name: selectedCoordinator || recommendedName },
      });
      const previousByName = new Map(members.map(member => [member.name, member]));
      const next = result.draft.members.map(member => ({ ...member, uid: previousByName.get(member.name)?.uid || newUid(), drafted: true }));
      setMembers(next);
      setRecommendedCoordinator(result.draft.coordinator_name || "");
      setSelectedUid(previousByName.get(selectedUid || "")?.uid || next[0]?.uid || null);
      setBackground(result.draft.background || "");
      setNotice(result.draft.notice || "");
      setDraftFiles(result.draft.files || []);
      setDraftFolders(result.draft.folders || []);
      setWarnings(result.warnings || []);
      if (result.preparer_id) setPreparer(result.preparer_id);
      setDrafted(true);
      setChatMessages(list => [...list, { role: "assistant", content: result.reply }]);
    } catch (reason) {
      setChatInput(previousInput);
      setError(errorText(reason));
    } finally { setDrafting(false); }
  })();

  const isValidRelPath = (value: string) =>
    !!value && !value.startsWith("/") && !value.includes("\\") && !value.split("/").some(part => !part || part === ".." || part.startsWith("."));

  const addDraftFolder = () => {
    const cleaned = newDraftFolder.trim().replace(/^\/+|\/+$/g, "");
    if (!isValidRelPath(cleaned)) {
      setError("目录名必须是安全的相对路径，例如 plans 或 reports/week1");
      return;
    }
    if (!draftFolders.includes(cleaned)) setDraftFolders(list => [...list, cleaned]);
    setNewDraftFolder("");
    setError("");
  };

  const renameDraftFolder = (oldFolder: string) => {
    const nextFolder = draftFolderValue.trim().replace(/^\/+|\/+$/g, "");
    if (!isValidRelPath(nextFolder)) {
      setError("目录名必须是安全的相对路径");
      return;
    }
    if (nextFolder === oldFolder) {
      setEditingDraftFolder(null);
      return;
    }
    if (draftFolders.includes(nextFolder)) {
      setError("目标目录已存在");
      return;
    }
    setDraftFolders(list => list.map(item =>
      item === oldFolder ? nextFolder : item.startsWith(oldFolder + "/") ? nextFolder + item.slice(oldFolder.length) : item
    ));
    setDraftFiles(list => list.map(file =>
      file.path.startsWith(oldFolder + "/") ? { ...file, path: nextFolder + file.path.slice(oldFolder.length) } : file
    ));
    if (selectedFilePath?.startsWith(oldFolder + "/")) {
      const updated = nextFolder + selectedFilePath.slice(oldFolder.length);
      setSelectedFilePath(updated);
      setFilePath(updated);
    }
    setEditingDraftFolder(null);
    setError("");
  };

  const removeDraftFolder = (folder: string) => {
    setDraftFolders(list => list.filter(item => item !== folder && !item.startsWith(folder + "/")));
    // Move any draft files inside the removed folder up to root so nothing is silently lost.
    setDraftFiles(list => list.map(file =>
      file.path.startsWith(folder + "/") ? { ...file, path: file.path.slice(file.path.lastIndexOf("/") + 1) } : file
    ));
  };

  const selectFile = (file: DraftFile) => { setSelectedFilePath(file.path); setFilePath(file.path); setFileContent(file.content); };
  const newFile = () => { setSelectedFilePath(""); setFilePath(draftFolders[0] ? `${draftFolders[0]}/` : ""); setFileContent(""); };
  const saveFile = () => {
    const path = filePath.trim();
    if (!isValidRelPath(path)) {
      setError("群文件路径必须是安全的相对路径，例如 plans/implementation-plan.md"); return;
    }
    const parent = path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "";
    if (parent && !draftFolders.includes(parent)) setDraftFolders(list => [...list, parent]);
    setDraftFiles(list => [...list.filter(file => file.path !== selectedFilePath && file.path !== path), { path, content: fileContent }]);
    setSelectedFilePath(path); setError("");
  };
  const create = () => void (async () => {
    const gaps = missing();
    if (gaps.length) { setError(`请先填写：${gaps.join("、")}`); return; }
    setCreating(true); setError("");
    try {
      const result = await api("/channels", "POST", { name: name.trim(), project_dir: projectDir.trim(), notice, background, members: members.map(toApiMember), files: draftFiles, folders: draftFolders, agent_wakeup_enabled: agentWakeup, coordinator_name: coordinatorName });
      await enterChannel(result.id);
    } catch (reason) { setError(errorText(reason)); } finally { setCreating(false); }
  })();

  const selectedMember = members.find(member => member.uid === selectedUid) || members[0];
  const recoveryAgents = installations.filter(item => ["codex", "claude", "agy"].includes(item.backend) && item.status === "available");
  const footer = <><button className="button button-quiet" onClick={() => void requestClose()} disabled={busy}>关闭</button><button className="button button-primary" onClick={create} disabled={busy || !!missing().length}>{creating ? "创建中…" : drafted ? "确认并创建频道" : "直接创建频道"}</button></>;

  return <Modal title="新建频道" eyebrow="团队工作区" subtitle="先选项目和 Agent，再和筹备 Agent 对话；它会读取项目现状，生成可编辑的成员身份、群公告和群文件。" onClose={requestClose} className="channel-modal" footer={footer}>
    <div className="channel-studio">
      <aside className="channel-studio-nav">
        <div className="studio-nav-title"><span className="studio-nav-mark"><Icon name="spark" size={15} /></span><span><strong>团队编排</strong><small>新建项目频道</small></span></div>
        <div className="studio-steps" aria-label="建群步骤"><div className="is-active"><span>01</span><div><strong>配置工作区</strong><small>目录与成员</small></div></div><div className={drafted ? "is-active" : ""}><span>02</span><div><strong>对话式筹备</strong><small>探索项目并生成草稿</small></div></div></div>
        <div className="studio-nav-fields"><label className="form-field"><span className="form-label">频道名称</span><input className="form-input" value={name} onChange={event => setName(event.target.value)} autoFocus placeholder="深度研究项目" /></label><label className="form-field"><span className="form-label">项目目录</span><input className="form-input is-mono" value={projectDir} onChange={event => setProjectDir(event.target.value)} placeholder="/Users/you/project" /></label>
          <label className="agent-wakeup-toggle"><input type="checkbox" checked={agentWakeup} onChange={event => setAgentWakeup(event.target.checked)} />Agent 互相唤醒</label>
          <CoordinatorControl members={members} enabled={coordinatorEnabled} selected={selectedCoordinator} automaticLabel={recommendedName ? `筹备推荐 · @${recommendedName}` : "由筹备 Agent 推荐"} disabled={busy} onEnabled={setCoordinatorEnabled} onSelected={setCoordinatorSelection} />
        </div>
        <div className="studio-agent-picker"><div className="studio-side-heading"><span>使用哪些 Agent</span><em>{agents.length}</em></div><div className="agent-selection-grid">{agents.map(agent => <button key={agent.name} type="button" className={`agent-selection ${members.some(member => member.agent_name === agent.name) ? "is-selected" : ""}`} aria-pressed={members.some(member => member.agent_name === agent.name)} onClick={() => toggleAgent(agent)}><span className="selection-avatar"><AgentIcon backend={agent.backend} name={agent.name} title={agent.display_name || agent.name} size={19} /></span><span className="selection-copy"><strong>{agent.display_name || agent.name}</strong><small>@{agent.name} · {agent.backend}</small></span><span className="selection-check"><Icon name="check" size={12} /></span></button>)}</div><button type="button" className="button button-quiet button-small member-add-button" onClick={addLocalMember}><Icon name="plus" size={13} /> 新建专属角色</button></div>
        <div className="studio-preparer-choice"><span className="form-label">筹备 Agent</span><select className="form-input" value={preparer} onChange={event => setPreparer(event.target.value)}><option value="">自动选择</option>{preparer && !installations.some(item => item.id === preparer) && <option value={preparer}>{preparer} · 未检测到</option>}{installations.map(item => <option key={item.id} value={item.id}>{installationLabel(item)}</option>)}</select></div>
      </aside>
      <main className="channel-studio-canvas preparer-canvas">
        <div className="studio-canvas-head"><div><span className="studio-overline">PROJECT EXPLORATION / 02</span><h3>和筹备 Agent 一起把团队搭好</h3><p>它会先读取项目结构、README、配置和 docs，再根据现状提出团队方案。</p></div><div className="studio-canvas-status"><span className="health-orb is-online" />{drafted ? "草稿可编辑" : "等待你的目标"}</div></div>
        <div className="preparer-chat" role="log" aria-live="polite">
          {chatMessages.length === 0 && <div className="preparer-welcome"><span className="preparer-welcome-icon"><Icon name="spark" size={18} /></span><strong>先告诉我这个团队要完成什么</strong><p>例如：先了解这个支付项目的现状，组建后端、测试和代码审查角色，并生成一份实施计划。</p><small>对话不会直接修改源码；生成的身份、公告和群文件都会先留在右侧草稿区。</small></div>}
          {chatMessages.map((item, index) => <div key={`${item.role}-${index}`} className={`preparer-message is-${item.role}`}><span className="preparer-message-label">{item.role === "user" ? "你" : "筹备 Agent"}</span><div className="preparer-message-body">{item.content}</div></div>)}
          {drafting && <div className="preparer-message is-assistant is-loading"><span className="preparer-message-label">筹备 Agent</span><div className="preparer-message-body"><span className="button-spinner" />正在读取项目资料并整理方案…</div></div>}
          {members.length > 0 && <section className="studio-member-review" aria-label="团队身份草稿">
            <div className="studio-member-review-head"><div><span className="studio-overline">TEAM BLUEPRINT</span><h4>{drafted ? "生成的团队身份" : "待配置的团队成员"}</h4><p>{drafted ? "点击任意成员卡片，在右侧编辑身份、职责和模型。" : "先选择成员；筹备 Agent 生成后会把完整身份填入这些卡片。"}</p></div><span className="studio-member-review-count">{members.length} 个角色</span></div>
            <div className="studio-member-cards">
              {members.map(member => <article key={member.uid} className={`member-card ${selectedUid === member.uid ? "is-selected" : ""}`}>
                <div className="member-card-head">
                  <button type="button" className="member-card-toggle" onClick={() => setSelectedUid(member.uid)} aria-label={`编辑 ${member.display_name || member.name}`}>
                    <span className="member-card-avatar"><AgentIcon backend={member.backend} name={member.name} title={memberLabel(member)} size={20} /></span>
                    <span className="member-card-copy"><strong>{memberLabel(member)}</strong><small>{memberSubline(member)} · {member.backend || "agent"}</small></span>
                  </button>
                  <div className="studio-member-actions"><button type="button" className="member-card-edit" onClick={() => setSelectedUid(member.uid)}>编辑</button><button type="button" className="icon-button" aria-label={`移除 ${memberLabel(member)}`} title="移除成员" disabled={busy} onClick={() => removeMember(member.uid)}><Icon name="close" size={13} /></button></div>
                </div>
                <div className="studio-member-card-details">
                  <div className="studio-member-card-role">{member.role || "待补充角色"}{coordinatorName === member.name && member.name && <span className="coordinator-badge">{recommendedName || selectedCoordinator ? "统筹者" : "默认统筹者"}</span>}</div>
                  <p>{member.responsibility || member.background || "点击右侧编辑器补充职责与背景。"}</p>
                  <span className="studio-member-model">{displayModel(member.model)}</span>
                </div>
              </article>)}
            </div>
          </section>}
        </div>
        <div className="preparer-composer"><textarea value={chatInput} onChange={event => setChatInput(event.target.value)} onKeyDown={event => { if ((event.metaKey || event.ctrlKey) && event.key === "Enter") { event.preventDefault(); sendPrepMessage(); } }} disabled={busy} rows={4} placeholder="继续告诉筹备 Agent：需要补充什么、修改哪个角色、生成或调整哪份群文件…" /><div className="preparer-composer-footer"><span>⌘/Ctrl + Enter 发送 · 可以连续对话修改</span><button className="button button-primary" onClick={sendPrepMessage} disabled={busy || !chatInput.trim() || !!preparationMissing().length}>{drafting ? "探索中…" : "发送给筹备 Agent"}</button></div></div>
        {error && <div className="form-error studio-error" role="alert">
          <div className="studio-error-copy"><strong>筹备没有完成</strong><span>{error}</span></div>
          <div className="studio-error-actions">
            <button type="button" className="button button-quiet button-small" onClick={() => { setError(""); sendPrepMessage(); }} disabled={busy || !chatInput.trim()}>重试</button>
            {recoveryAgents.map(item => <button type="button" className="button button-quiet button-small" key={item.id} onClick={() => { setPreparer(item.id); setError(""); }}>{item.display_name}筹备</button>)}
            <button type="button" className="button button-quiet button-small" onClick={() => setError("")}>继续手动填写</button>
          </div>
        </div>}
      </main>
      <aside className="channel-studio-inspector"><div className="studio-inspector-head"><div><span className="studio-overline">DRAFT INSPECTOR</span><h3>{selectedMember ? memberLabel(selectedMember) : "团队草稿"}</h3>{selectedMember && <small className="studio-inspector-subline">{memberSubline(selectedMember)}</small>}</div>{selectedMember && <span className="studio-inspector-index">{members.findIndex(member => member.uid === selectedMember.uid) + 1}/{members.length}</span>}</div><div className="studio-inspector-scroll">
        {selectedMember ? <><MemberFields value={selectedMember} onChange={next => updateMember(selectedMember.uid, next)} installations={installations} editing={!!selectedMember.agent_name} lockBackend={!!selectedMember.agent_name} models={modelOptions[selectedMember.backend] ?? null} />{selectedMember.drafted && <div className="studio-draft-badge"><Icon name="spark" size={13} />身份草稿，可直接修改</div>}</> : <div className="studio-inspector-empty"><Icon name="user" size={18} /><strong>先选择一个 Agent</strong><span>左侧选择成员后，可以在这里改身份和模型。</span></div>}
        <section className="studio-context-editor"><div className="studio-asset-heading"><span>群公告与项目背景</span><small>可编辑草稿</small></div><label className="form-field"><span className="form-label">项目背景</span><textarea className="form-input form-textarea" rows={3} value={background} onChange={event => setBackground(event.target.value)} placeholder="筹备 Agent 会根据项目现状补充，也可以手动改。" /></label><label className="form-field"><span className="form-label">群公告</span><textarea className="form-input form-textarea" rows={3} value={notice} onChange={event => setNotice(event.target.value)} placeholder="给所有 Agent 的长期协作规则。" /></label></section>
        <section className="studio-files-editor">
          <div className="studio-asset-heading"><span>群文件目录 · {draftFolders.length}</span><small>Agent 初始化，可自由增删改</small></div>
          <div className="studio-draft-folders">
            {draftFolders.length === 0 && <div className="studio-asset-empty">筹备 Agent 会根据团队分工建议分类目录，你也可以手动添加。</div>}
            {draftFolders.map(folder => (
              <div key={folder} className="studio-draft-folder-row">
                {editingDraftFolder === folder ? (
                  <div className="file-inline-editor">
                    <input className="file-folder-input" value={draftFolderValue} autoFocus onChange={event => setDraftFolderValue(event.target.value)} onKeyDown={event => { if (event.key === "Enter") { event.preventDefault(); renameDraftFolder(folder); } if (event.key === "Escape") setEditingDraftFolder(null); }} />
                    <button type="button" className="file-edit-button" onClick={() => renameDraftFolder(folder)}>保存</button>
                    <button type="button" className="file-edit-button" onClick={() => setEditingDraftFolder(null)}>取消</button>
                  </div>
                ) : (
                  <>
                    <span className="studio-draft-folder-name"><Icon name="folder" size={12} />{folder}</span>
                    <button type="button" className="file-icon-action" title="重命名目录" aria-label={`重命名目录 ${folder}`} onClick={() => { setEditingDraftFolder(folder); setDraftFolderValue(folder); }}><Icon name="edit" size={12} /></button>
                    <button type="button" className="file-icon-action is-danger" title="移除目录" aria-label={`移除目录 ${folder}`} onClick={() => removeDraftFolder(folder)}><Icon name="close" size={12} /></button>
                  </>
                )}
              </div>
            ))}
            <div className="file-new-folder">
              <input className="file-folder-input" value={newDraftFolder} onChange={event => setNewDraftFolder(event.target.value)} placeholder="添加目录，如 plans、research" onKeyDown={event => { if (event.key === "Enter") { event.preventDefault(); addDraftFolder(); } }} />
              <button type="button" className="file-edit-button" disabled={!newDraftFolder.trim()} onClick={addDraftFolder}>添加</button>
            </div>
          </div>
          <div className="studio-asset-heading"><span>群文件草稿 · {draftFiles.length}</span><button type="button" className="button button-quiet button-small" onClick={newFile}><Icon name="plus" size={12} /> 新建文件</button></div>{draftFiles.length === 0 && selectedFilePath === null && <div className="studio-asset-empty">筹备 Agent 可以根据对话生成实施计划、项目说明等文件。</div>}<div className="studio-draft-file-list">{draftFiles.map(file => <button type="button" key={file.path} className={selectedFilePath === file.path ? "is-active" : ""} onClick={() => selectFile(file)}><Icon name="file" size={13} /><span>{file.path}</span><Icon name="chevronRight" size={12} /></button>)}</div>{selectedFilePath !== null && <div className="studio-file-editor"><input className="form-input is-mono" value={filePath} onChange={event => setFilePath(event.target.value)} placeholder="plans/implementation-plan.md" /><textarea className="form-input form-textarea is-mono" rows={8} value={fileContent} onChange={event => setFileContent(event.target.value)} placeholder="Markdown 文件内容" /><button type="button" className="button button-quiet button-small" onClick={saveFile}>保存文件草稿</button></div>}
        </section>
        {warnings.length > 0 && <ul className="ai-draft-notes">{warnings.map((warning, index) => <li key={index}>{warning}</li>)}</ul>}
      </div></aside>
    </div>
  </Modal>;
}
