import {
  ACP_BACKENDS, BACKENDS, DEFAULT_TOOL_PERMISSIONS, TOOL_PERMISSION_LABELS,
  supportsToolPermissions,
  type BackendModels, type Installation, type LocalMember, type ToolPermissionMode, type ToolPermissions,
} from "../../workspace-api";
import { ModelPicker } from "../ModelPicker";
import { useChat } from "../../stores/chat";

interface Props {
  value: LocalMember;
  onChange: (value: LocalMember) => void;
  installations: Installation[];
  editing?: boolean;
  lockBackend?: boolean;
  models: BackendModels | null;
  toolPermissionsSupported?: boolean;
  toolPermissionModes?: ToolPermissionMode[];
}

type PermissionPreset = "full_auto" | "balanced" | "ask_all" | "no_cmd" | "read_only" | "custom";

function detectPreset(backend: string, isAcp: boolean, perms: ToolPermissions): PermissionPreset {
  const { command, other } = perms;
  if (isAcp) {
    if (command === "allow" && other === "allow") return "full_auto";
    if (command === "default" && other === "default") return "balanced";
    if (command === "ask" && other === "ask") return "ask_all";
    if (command === "deny" && other === "deny") return "read_only";
    return "custom";
  }
  if (backend === "codex") {
    if (command === "deny" || other === "deny") return "read_only";
    if (command === "allow" && other === "allow") return "full_auto";
    return "balanced";
  }
  if (command === "deny" && other === "deny") return "read_only";
  if (command === "deny") return "no_cmd";
  if (command === "allow" && other === "allow") return "full_auto";
  if (command === "default" && other === "default") return "balanced";
  return "custom";
}

function permissionsForPreset(preset: PermissionPreset): ToolPermissions {
  switch (preset) {
    case "full_auto": return { command: "allow", other: "allow" };
    case "ask_all": return { command: "ask", other: "ask" };
    case "no_cmd": return { command: "deny", other: "allow" };
    case "read_only": return { command: "deny", other: "deny" };
    default: return { command: "default", other: "default" };
  }
}

export function MemberFields({ value, onChange, installations, editing = false, lockBackend = false, models, toolPermissionsSupported, toolPermissionModes }: Props) {
  const field = (key: keyof Omit<LocalMember, "tool_permissions">, label: string, placeholder = "") => (
    <label className="form-field">
      <span className="form-label">{label}</span>
      <input className="form-input" value={value[key] || ""} onChange={event => onChange({ ...value, [key]: event.target.value })}
        placeholder={placeholder} disabled={editing && key === "name"} />
    </label>
  );
  const toolPermissions = value.tool_permissions || DEFAULT_TOOL_PERMISSIONS;
  const permissionFeature = useChat(state => state.memberToolPermissionsAvailable);
  const isAcp = toolPermissionModes ? toolPermissionModes.includes("ask") : ACP_BACKENDS.includes(value.backend);
  const supportsTools = toolPermissionsSupported ?? supportsToolPermissions(value.backend);
  const preset = detectPreset(value.backend, isAcp, toolPermissions);
  const changeBackend = (backend: string) => {
    const nextIsAcp = ACP_BACKENDS.includes(backend);
    const sanitized: ToolPermissions = !supportsToolPermissions(backend)
      ? DEFAULT_TOOL_PERMISSIONS
      : nextIsAcp
        ? toolPermissions
        : {
            command: toolPermissions.command === "ask" ? "default" : toolPermissions.command,
            other: toolPermissions.other === "ask" ? "default" : toolPermissions.other,
          };
    onChange({ ...value, backend, installation_id: "", tool_permissions: sanitized });
  };
  const setPermissions = (next: ToolPermissions) => onChange({ ...value, tool_permissions: next });
  const backends = value.backend === "adapter" ? [...BACKENDS, "adapter"] : BACKENDS;

  return <div className="form-stack">
    <div className="form-grid-two">{field("name", "调用名", "architect / reviewer")}{field("display_name", "显示名", "架构师")}</div>
    <div className="form-grid-two">
      <label className="form-field">
        <span className="form-label">CLI 后端</span>
        <select className="form-input" value={value.backend} disabled={lockBackend} onChange={event => changeBackend(event.target.value)}>
          {backends.map(backend => <option key={backend}>{backend}</option>)}
        </select>
      </label>
      <label className="form-field">
        <span className="form-label">本地安装</span>
        <select className="form-input" value={value.installation_id} disabled={lockBackend} onChange={event => onChange({ ...value, installation_id: event.target.value })}>
          <option value="">自动检测</option>
          {installations.filter(item => item.backend === value.backend).map(item => <option key={item.id} value={item.id}>{item.display_name} · {item.status}</option>)}
        </select>
      </label>
    </div>
    {field("role", "角色 / 身份", "资深架构师")}
    <label className="form-field">
      <span className="form-label">成员背景</span>
      <textarea className="form-input form-textarea" rows={3} value={value.background} onChange={event => onChange({ ...value, background: event.target.value })} />
    </label>
    {field("responsibility", "职责范围", "架构设计、接口评审")}
    <ModelPicker value={value.model || ""} models={models} onChange={model => onChange({ ...value, model })} />
    {permissionFeature && <fieldset className="member-tool-permissions">
      <legend>Agent 权限</legend>
      {supportsTools ? <div className="form-stack">
        <label className="form-field">
          <span className="form-label">执行模式</span>
          <select className="form-input" value={preset} onChange={event => {
            const next = event.target.value as PermissionPreset;
            if (next !== "custom") setPermissions(permissionsForPreset(next));
          }}>
            {isAcp ? <>
              <option value="full_auto">全自动执行（自主执行命令与文件操作，不打断）</option>
              <option value="balanced">适时询问（默认，必要时弹窗向你确认）</option>
              <option value="ask_all">每次询问（每次工具调用均需单次确认）</option>
              <option value="read_only">只读分析（禁止执行命令与修改文件）</option>
              {preset === "custom" && <option value="custom">自定义（命令与其他工具分别设置）</option>}
            </> : value.backend === "codex" ? <>
              <option value="full_auto">全自动执行（放开沙箱，允许跨目录写入与 Docker 等）</option>
              <option value="balanced">工作区可写（默认沙箱，仅限工作区内读写）</option>
              <option value="read_only">只读模式（仅阅读与分析，禁止写入）</option>
            </> : <>
              <option value="full_auto">全自动执行（允许命令执行与文件修改）</option>
              <option value="balanced">默认策略（沿用 CLI 非交互默认权限）</option>
              <option value="no_cmd">仅改文件，禁止执行命令</option>
              <option value="read_only">只读模式（禁止执行命令与修改文件）</option>
              {preset === "custom" && <option value="custom">自定义</option>}
            </>}
          </select>
        </label>
        {isAcp && <div className="form-grid-two">{([["command", "命令执行"], ["other", "其他工具"]] as const).map(([kind, label]) => (
          <label className="form-field" key={kind}>
            <span className="form-label">{label}</span>
            <select className="form-input" value={toolPermissions[kind]}
              onChange={event => setPermissions({ ...toolPermissions, [kind]: event.target.value as ToolPermissionMode })}>
              {Object.entries(TOOL_PERMISSION_LABELS).map(([mode, title]) => <option value={mode} key={mode}>{title}</option>)}
            </select>
          </label>
        ))}</div>}
        <p className="form-hint">
          {isAcp
            ? "支持按需细调：例如「命令执行」选每次询问、「其他工具」选自动执行。"
            : value.backend === "codex"
              ? "Codex 非交互模式不支持弹窗询问，通过沙箱档位控制执行权限（新建与续聊均生效）。"
              : "非交互模式不支持弹窗询问，通过 CLI 权限模式与工具限制生效。"}
        </p>
      </div> : <p className="form-hint">此运行方式未接入群聊的权限设置。</p>}
    </fieldset>}
  </div>;
}
