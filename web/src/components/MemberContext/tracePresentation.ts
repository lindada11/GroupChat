import type { MemberEvent } from "../../stores/chat";

export type TraceItemKind = "task" | "thinking" | "tool" | "reply" | "error" | "waiting" | "file" | "notice" | "status" | "technical";

export interface TraceItem {
  id: string;
  kind: TraceItemKind;
  title: string;
  detail: string;
  status?: "pending" | "running" | "completed" | "failed";
  meta?: string;
  tool?: string;
}

interface PresentationOptions {
  technical?: boolean;
}

/** Convert protocol events into a short, human-readable execution timeline. */
export function buildTraceItems(events: MemberEvent[], options: PresentationOptions = {}): TraceItem[] {
  const items: TraceItem[] = [];
  const tools = new Map<string, TraceItem>();
  let lastContent: TraceItem | undefined;

  const add = (item: Omit<TraceItem, "id">) => {
    const next = { ...item, id: `${item.kind}-${items.length}` };
    items.push(next);
    lastContent = item.kind === "reply" || item.kind === "thinking" ? next : undefined;
    return next;
  };

  for (const event of events) {
    const type = event.type;
    if (type === "session") {
      if (options.technical && event.session_id) {
        add({ kind: "technical", title: "技术细节 · 原生会话", detail: `session: ${event.session_id}`, meta: "仅供排查" });
      }
      continue;
    }
    if (type === "turn_start") {
      add({ kind: "task", title: "收到任务", detail: event.prompt ? String(event.prompt) : "开始执行" });
      continue;
    }
    if (type === "turn_end") continue;
    if (type === "status") {
      const status = String(event.status || event.text || "");
      if (["running", "ready", "turn started", "turn completed", "codex turn started", "claude turn started", "pi turn started"].includes(status.toLowerCase())) continue;
      add({ kind: "status", title: "运行状态", detail: status || "状态更新", meta: status });
      continue;
    }
    if (type === "tool_call" || type === "tool_update" || type === "tool_result") {
      const callId = String(event.call_id || "");
      const existing = callId ? tools.get(callId) : [...tools.values()].reverse().find((item) => item.status === "running");
      const tool = String(event.tool || "工具");
      if (type === "tool_call") {
        const item = existing || add({ kind: "tool", title: `工具：${tool}`, detail: event.args ? displayValue(event.args) : "等待工具执行", status: "running", meta: "执行中", tool });
        if (callId) tools.set(callId, item);
        lastContent = undefined;
        continue;
      }
      if (existing) {
        const failed = type === "tool_result" && (String(event.result || "").startsWith("error") || String(event.status || "").toLowerCase() === "failed");
        existing.detail = type === "tool_update" ? existing.detail : event.result ? displayValue(event.result) : existing.detail;
        existing.status = type === "tool_update" ? "running" : failed ? "failed" : "completed";
        existing.meta = failed ? "失败" : type === "tool_update" ? "执行中" : "已完成";
      } else {
        const failed = String(event.result || "").startsWith("error");
        add({ kind: "tool", title: `工具：${tool}`, detail: event.result ? displayValue(event.result) : "工具执行", status: failed ? "failed" : "completed", meta: failed ? "失败" : "已完成", tool });
      }
      lastContent = undefined;
      continue;
    }
    if (type === "text") {
      const detail = String(event.text || "");
      if (!detail) continue;
      if (lastContent?.kind === "reply") lastContent.detail += detail;
      else add({ kind: "reply", title: "Agent 回复", detail });
      continue;
    }
    if (type === "thinking") {
      const detail = String(event.text || "");
      if (!detail) continue;
      if (lastContent?.kind === "thinking") lastContent.detail += `\n${detail}`;
      else add({ kind: "thinking", title: "思考过程", detail, meta: "可展开" });
      continue;
    }
    if (type === "error") {
      add({ kind: "error", title: "执行失败", detail: String(event.error || event.text || "未知错误"), status: "failed", meta: "需要处理" });
      continue;
    }
    if (type === "cancelled") {
      add({ kind: "status", title: "任务已停止", detail: String(event.text || "用户停止了本轮任务"), status: "failed" });
      continue;
    }
    if (type === "input_request") {
      add({ kind: "waiting", title: "等待你的确认", detail: inputSummary(event), status: "pending", meta: "需要输入" });
      continue;
    }
    if (type === "input_resolved") {
      add({ kind: "status", title: "确认已提交", detail: "Agent 继续执行", meta: "已处理" });
      continue;
    }
    if (type === "permission_denied") {
      add({ kind: "status", title: "工具请求已拦截", detail: [event.text, event.tool].filter(Boolean).join("\n"), status: "failed", meta: "成员权限" });
      continue;
    }
    if (type === "delegating" || type === "wakeup_skipped") {
      add({ kind: "status", title: type === "delegating" ? "唤醒群成员" : "未新增派发", detail: String(event.text || "") });
      continue;
    }
    if (type === "files_changed") {
      const files = Array.isArray(event.new_files) ? event.new_files.map(String).join("、") : "群文件";
      add({ kind: "file", title: "群文件已更新", detail: files });
      continue;
    }
    if (type === "notice_proposal") {
      add({ kind: "notice", title: "Agent 提议修改群公告", detail: String((event.proposal as any)?.text || "请在群公告区域审核") });
      continue;
    }
    if (options.technical && type === "log") {
      add({ kind: "technical", title: "技术日志", detail: String(event.text || formatUnknown(event)), meta: "仅供排查" });
    }
  }
  return items;
}

export function traceItemSummary(item: TraceItem): string {
  if (item.kind === "tool") return `${item.title} · ${item.meta || "执行中"}`;
  if (item.kind === "error") return `执行失败：${compact(item.detail, 90)}`;
  if (item.kind === "reply") return "正在生成回复";
  if (item.kind === "thinking") return "正在整理执行计划";
  if (item.kind === "file") return "更新了群文件";
  if (item.kind === "waiting") return "等待你的确认";
  return item.title;
}

function inputSummary(event: MemberEvent): string {
  const payload = event.payload as any;
  if (payload && typeof payload === "object") {
    const text = payload.question || payload.prompt || payload.message || payload.title;
    if (text) return String(text);
  }
  return event.kind ? `请求类型：${String(event.kind)}` : "Agent 暂停等待输入";
}

function formatUnknown(event: MemberEvent): string {
  return displayValue(event) || String(event.type || "未知事件");
}

function displayValue(value: unknown): string {
  if (typeof value === "string") return value;
  try { return JSON.stringify(value, null, 2); } catch { return String(value); }
}

function compact(value: string, max: number): string {
  const text = value.replace(/\s+/g, " ").trim();
  return text.length > max ? `${text.slice(0, max)}…` : text;
}
