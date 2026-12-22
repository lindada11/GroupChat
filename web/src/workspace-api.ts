import { useEffect, useState } from "react";
export interface Installation {
  id: string; backend: string; display_name: string; executable: string;
  argv_prefix: string[]; version?: string; status: string; detail?: string; capabilities?: unknown;
}
export interface HarnessQuotaBucket {
  group: string; name: string; window: string; remaining_fraction: number | null;
  remaining_percent: number | null; reset_at: string; description: string;
}
export interface HarnessAccount {
  backend: string; display_name: string; status: string; auth_mode: string;
  plan: { label: string; known: boolean; detail: string };
  quota: HarnessQuotaBucket[]; message: string; checked_at: number;
}
export const BACKENDS = ["codex", "claude", "jiuwenswarm", "cursor", "kimi", "agy", "pi"];
export async function api<T = any>(path: string, method = "GET", body?: unknown): Promise<T> {
  const response = await fetch(`/api${path}`, { method, ...(body === undefined ? {} : { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }) });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    let detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail || data.error || "请求失败");
    for (let depth = 0; depth < 3; depth += 1) {
      try {
        const nested = JSON.parse(detail);
        const next = nested?.error?.message || nested?.message;
        if (typeof next !== "string" || next === detail) break;
        detail = next;
      } catch { break; /* detail is already human-readable text */ }
    }
    throw new Error(response.status === 409 ? `${detail}（状态已变化或成员正在执行，请刷新后重试）` : `${detail} (${response.status})`);
  }
  return data;
}
export function errorText(error: unknown) { return error instanceof Error ? error.message : String(error); }
export type ToolPermissionMode = "allow" | "default" | "ask" | "deny";
export type ToolPermissions = Record<"command" | "other", ToolPermissionMode>;
export const DEFAULT_TOOL_PERMISSIONS: ToolPermissions = { command: "default", other: "default" };
export const TOOL_PERMISSION_LABELS: Record<ToolPermissionMode, string> = {
  allow: "自动执行", default: "适时询问", ask: "每次询问", deny: "禁止使用",
};
export const ACP_BACKENDS = ["agy", "cursor", "kimi", "jiuwenswarm"];
export const NATIVE_PERMISSION_BACKENDS = ["codex", "claude", "pi"];
export function supportsToolPermissions(backend: string): boolean {
  return ACP_BACKENDS.includes(backend) || NATIVE_PERMISSION_BACKENDS.includes(backend);
}
export function toolPermissionSummary(backend: string, permissions?: ToolPermissions): string {
  const { command, other } = permissions || DEFAULT_TOOL_PERMISSIONS;
  if (ACP_BACKENDS.includes(backend) || backend === "adapter") {
    if (command === "allow" && other === "allow") return "权限 · 全自动执行";
    if (command === "default" && other === "default") return "权限 · 适时询问（默认）";
    if (command === "ask" && other === "ask") return "权限 · 每次询问";
    if (command === "deny" && other === "deny") return "权限 · 只读分析";
    return `命令 · ${TOOL_PERMISSION_LABELS[command]} · 其他工具 · ${TOOL_PERMISSION_LABELS[other]}`;
  }
  if (backend === "codex") {
    if (command === "deny" || other === "deny") return "权限 · 只读模式";
    if (command === "allow" && other === "allow") return "权限 · 全自动执行（放开沙箱）";
    return "权限 · 工作区可写（默认）";
  }
  if (command === "deny" && other === "deny") return "权限 · 只读模式";
  if (command === "deny") return "权限 · 允许改文件，禁止命令";
  if (other === "deny") return "权限 · 允许命令，禁止改文件";
  if (command === "allow" && other === "allow") return "权限 · 全自动执行";
  return "权限 · 默认策略";
}

export interface LocalMember {
  name: string; agent_name?: string; backend: string; installation_id: string;
  display_name: string; role: string; background: string; responsibility: string; model: string; avatar?: string;
  tool_permissions?: ToolPermissions;
}
export const emptyMember = (): LocalMember => ({ name: "", backend: "codex", installation_id: "", display_name: "", role: "", background: "", responsibility: "", model: "" });

export const INSTALLATION_STATUS: Record<string, string> = {
  available: "已发现", missing: "未找到", error: "检测失败", authentication_required: "需要登录", dependency_unavailable: "服务未就绪",
};
// Discovery reports in English; the UI is Chinese. Unknown text is shown as-is.
const DETAIL_TRANSLATIONS: [string, string][] = [
  ["CLI detected; authentication has not been checked. Requires an already running JiuwenSwarm Gateway; it is never started automatically.", "已检测到 CLI，尚未验证登录状态。需要先启动 JiuwenSwarm Gateway，groupchat 不会自动启动它。"],
  ["CLI detected; authentication has not been checked.", "已检测到 CLI，尚未验证登录状态。"],
  ["CLI not found. Install and authenticate with the vendor CLI separately.", "未找到 CLI。请先自行安装并登录。"],
  ["CLI version/help probe timed out", "检测超时（CLI 启动较慢），可点「重新检测」再试。"],
  ["Explicit member command; identity and authentication have not been checked.", "使用成员指定的命令，尚未验证身份和登录状态。"],
];
export const installationLabel = (item: Installation) => `${item.display_name} · ${INSTALLATION_STATUS[item.status] || item.status}`;
export function installationDetail(detail?: string): string {
  if (!detail || detail.startsWith("检查 JiuwenSwarm Gateway")) return detail || "";
  for (const [english, chinese] of DETAIL_TRANSLATIONS) {
    if (detail.startsWith(english)) return chinese + detail.slice(english.length);
  }
  return detail;
}

/** One selectable model: ``id`` is what is stored on the member. */
export interface ModelChoice { id: string; label: string; base_url?: string }
export const CATALOG_MODEL_PREFIX = "catalog:";
export const HARNESS_MODEL_PREFIX = "harness:";
/** Models a backend can use: the CLI's own list plus the project catalog. */
export interface BackendModels { backend: string; cli: ModelChoice[]; catalog: ModelChoice[]; error: string }

const modelRequests = new Map<string, Promise<BackendModels>>();
/** Read a backend's models once per page session; failures resolve to an empty list with ``error``. */
export function fetchBackendModels(backend: string): Promise<BackendModels> {
  let pending = modelRequests.get(backend);
  if (!pending) {
    pending = api<BackendModels>(`/backend-models/${encodeURIComponent(backend)}`)
      .catch((error) => ({ backend, cli: [], catalog: [], error: errorText(error) }));
    modelRequests.set(backend, pending);
  }
  return pending;
}

/** Drop cached options after the model catalog or CLI installation changes. */
export function invalidateBackendModels(backend?: string): void {
  if (backend) modelRequests.delete(backend);
  else modelRequests.clear();
}

/** Load the model lists for the given backends; an unknown backend stays undefined. */
export function useBackendModels(backends: string[]): Record<string, BackendModels | null> {
  const [options, setOptions] = useState<Record<string, BackendModels | null>>({});
  const requested = [...new Set(backends)];
  const key = requested.join(",");
  useEffect(() => {
    key.split(",").filter(Boolean).forEach((backend) => {
      const supported = BACKENDS.includes(backend);
      setOptions((current) => (current[backend] !== undefined ? current : {
        ...current,
        [backend]: supported ? null : { backend, cli: [], catalog: [], error: "该后端没有可选择的模型，使用 CLI 默认" },
      }));
      if (!supported) return;
      void fetchBackendModels(backend).then((result) => setOptions((current) => ({ ...current, [backend]: result })));
    });
  }, [key]);
  return options;
}
