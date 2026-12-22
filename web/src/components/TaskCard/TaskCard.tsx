import type { Member, MemberEvent } from "../../stores/chat";
import { memberLabel, memberSubline } from "../../member-display";
import { AgentIcon } from "../AgentIcon";
import { Icon } from "../Icon";
import { buildTraceItems, traceItemSummary } from "../MemberContext/tracePresentation";

export function TaskCard({ member, status, events, onOpen }: { member: Member; status: string; events: MemberEvent[]; onOpen: () => void }) {
  const items = buildTraceItems(events);
  const latest = items[items.length - 1];
  const prompt = events.find(event => event.type === "turn_start")?.prompt;
  const tools = events.filter(event => event.type === "tool_call").length;
  const labels: Record<string, string> = { running: "执行中", waiting: "等待确认", error: "执行失败", quota_exhausted: "配额不足", cancelled: "已停止", expired: "确认超时", denied: "请求已拒绝" };
  const state = status in labels ? status : events.length ? "done" : "idle";
  const stateLabel = labels[state] || (state === "done" ? "已完成" : "就绪");
  const latestDetail = latest ? traceItemSummary(latest) : member.runtime_detail || "尚未产生执行步骤";
  return <article className={`task-card is-${state}`}>
    <div className="task-card-head"><span className="task-card-avatar"><AgentIcon backend={member.backend} name={member.name} title={memberLabel(member)} size={21} /></span><div className="task-card-identity"><strong>{memberLabel(member)}</strong><small>{memberSubline(member)}</small></div><span className={`task-card-state is-${state}`}><i />{stateLabel}</span></div>
    <p className="task-card-prompt">{prompt ? String(prompt).replace(/\s+/g, " ").trim() : state === "idle" ? "等待下一条任务" : "正在处理当前任务"}</p>
    <div className="task-card-foot"><span>{latestDetail}</span><span>{tools ? `${tools} 次工具` : "无工具调用"}</span><button type="button" onClick={onOpen}><Icon name="activity" size={12} />查看轨迹</button></div>
  </article>;
}
