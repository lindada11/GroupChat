import { useEffect, useState } from "react";
import { useChat } from "../../stores/chat";
import { useBackendModels } from "../../workspace-api";
import { ModelPicker } from "../ModelPicker";
import { Modal } from "../Modal/Modal";
import { confirmAction } from "../../feedback";
import { useGuardedClose } from "../../overlay";

const AVATARS = ["🤖", "🟢", "🟠", "🔵", "🟣", "🟡", "🟥", "🧑‍💻", "🐱", "🦊", "🐼", "🐧"];
const BACKENDS = [
  { value: "codex", label: "codex · OpenAI protocol" },
  { value: "claude", label: "claude · Anthropic protocol" },
  { value: "jiuwenswarm", label: "JiuwenSwarm · ACP" },
  { value: "cursor", label: "Cursor Agent · ACP" },
  { value: "kimi", label: "Kimi · ACP" },
  { value: "agy", label: "Antigravity · ACP" },
  { value: "pi", label: "Pi · JSON stream" },
  { value: "adapter", label: "adapter · custom command" },
];

export function CreateAgentModal({ onClose }: { onClose: () => void }) {
  const { createAgent } = useChat();
  const [name, setName] = useState("");
  const [backend, setBackend] = useState("codex");
  const [displayName, setDisplayName] = useState("");
  const [avatar, setAvatar] = useState("🤖");
  const [role, setRole] = useState("");
  const [responsibility, setResponsibility] = useState("");
  const [model, setModel] = useState("");
  const [command, setCommand] = useState("");
  const [envText, setEnvText] = useState("");
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState("");

  const modelOptions = useBackendModels(backend === "adapter" ? [] : [backend]);
  const requestClose = useGuardedClose(onClose, async () => {
    const typed = name.trim() || displayName.trim() || role.trim() || responsibility.trim() || model.trim() || command.trim() || envText.trim();
    return !typed || await confirmAction({ title: "放弃这个 Agent 的配置？", description: "关闭后填写的内容不会保留。", confirmLabel: "放弃", danger: true });
  });


  const create = async () => {
    setError("");
    if (!name.trim()) {
      setError("名字必填");
      return;
    }
    const env: Record<string, string> = {};
    for (const line of envText.split("\n")) {
      const value = line.trim();
      if (!value || value.startsWith("#")) continue;
      const splitAt = value.indexOf("=");
      if (splitAt <= 0) {
        setError(`环境变量格式错误：${value}（应为 KEY=VALUE）`);
        return;
      }
      env[value.slice(0, splitAt).trim()] = value.slice(splitAt + 1).trim();
    }

    setCreating(true);
    try {
      await createAgent({
        name: name.trim(),
        backend,
        display_name: displayName.trim(),
        avatar,
        role: role.trim(),
        responsibility: responsibility.trim(),
        model: backend === "adapter" ? "" : model.trim(),
        command: command.trim(),
        env,
      });
      onClose();
    } catch (exception: any) {
      setError(String(exception?.message || exception));
      setCreating(false);
    }
  };

  return (
    <Modal
      title="新建 Agent"
      eyebrow="团队工作区"
      subtitle="配置一个可以被 @ 调用的工作成员。"
      onClose={requestClose}
      className="agent-modal"
      footer={(
        <>
          <button className="button button-quiet" onClick={() => void requestClose()} disabled={creating}>取消</button>
          <button className="button button-primary" onClick={create} disabled={creating}>
            {creating ? "创建中…" : "创建 Agent"}
          </button>
        </>
      )}
    >
      <div className="form-stack">
        <div className="form-grid-two">
          <label className="form-field">
            <span className="form-label">调用名</span>
            <input className="form-input is-mono" value={name} onChange={(event) => setName(event.target.value)} placeholder="reviewer" autoFocus />
            <span className="form-hint">在消息中使用 @{name || "name"}</span>
          </label>
          <label className="form-field">
            <span className="form-label">显示名</span>
            <input className="form-input" value={displayName} onChange={(event) => setDisplayName(event.target.value)} placeholder="代码审查员" />
          </label>
        </div>

        <label className="form-field">
          <span className="form-label">头像</span>
          <div className="avatar-picker">
            {AVATARS.map((item) => (
              <button key={item} type="button" className={`avatar-option ${item === avatar ? "is-selected" : ""}`} onClick={() => setAvatar(item)}>
                {item}
              </button>
            ))}
          </div>
        </label>

        <div className="form-grid-two">
          <label className="form-field">
            <span className="form-label">后端</span>
            <select className="form-input" value={backend} onChange={(event) => { setBackend(event.target.value); setModel(""); }}>
              {BACKENDS.map((entry) => <option key={entry.value} value={entry.value}>{entry.label}</option>)}
            </select>
          </label>
          {backend !== "adapter" ? (
            <ModelPicker value={model} models={modelOptions[backend] ?? null} onChange={setModel} />
          ) : (
            <label className="form-field">
              <span className="form-label">执行命令</span>
              <input className="form-input is-mono" value={command} onChange={(event) => setCommand(event.target.value)} placeholder="/usr/local/bin/my-agent" />
            </label>
          )}
        </div>

        <label className="form-field">
          <span className="form-label">角色 / 身份</span>
          <input className="form-input" value={role} onChange={(event) => setRole(event.target.value)} placeholder="资深代码审查员" />
        </label>

        <label className="form-field">
          <span className="form-label">职责范围</span>
          <input className="form-input" value={responsibility} onChange={(event) => setResponsibility(event.target.value)} placeholder="代码审查、架构问题、安全漏洞" />
          <span className="form-hint">填写后，Agent 会在主动巡查时关注这些内容。</span>
        </label>

        <label className="form-field">
          <span className="form-label">环境变量 <em>可选</em></span>
          <textarea className="form-input form-textarea is-mono" value={envText} onChange={(event) => setEnvText(event.target.value)} placeholder={"OPENAI_API_KEY=sk-…\nMODEL=gpt-4o"} rows={3} />
          <span className="form-hint">每行一个 KEY=VALUE，注释行以 # 开头。</span>
        </label>

        {error && <div className="form-error">{error}</div>}
      </div>
    </Modal>
  );
}
