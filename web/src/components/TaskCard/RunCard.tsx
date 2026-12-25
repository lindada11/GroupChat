import { useState } from "react";
import { api, errorText } from "../../workspace-api";
import { useChat, type TaskRun } from "../../stores/chat";
import { InputRequestCard } from "../MemberContext/InputRequestCard";
import { MessageContent } from "../MessageContent";
import { toast } from "../../feedback";
import { Icon } from "../Icon";

const labels: Record<string, string> = {
  queued: "已排队", running: "执行中", waiting: "待你确认", delegated: "等待汇总", done: "已完成", error: "执行失败",
  expired: "确认超时", denied: "请求已拒绝", cancelled: "已停止", skipped: "已跳过",
};

export type OpenTrace = (member: string, turnId?: string) => void;

export function RunCard({ run, channelId, onTrace, onMessage, summary = false, readOnly = false }: {
  run: TaskRun; channelId: string; onTrace: OpenTrace; onMessage?: (id: string) => void; summary?: boolean; readOnly?: boolean;
}) {
  const [retrying, setRetrying] = useState(false);
  const [resolved, setResolved] = useState<string[]>([]);
  const retryable = ["error", "expired", "denied", "cancelled"].includes(run.status);
  const current = useChat(state => Object.values(state.runs).some(other => other.member === run.member && !other.ended_at));
  const retry = async () => {
    setRetrying(true);
    try {
      await api(`/channels/${channelId}/runs/${run.turn_id}/retry`, "POST");
      toast(`已重新派给 @${run.member}`, "info");
      await useChat.getState().loadRuns();
    } catch (error) {
      toast(errorText(error), "error");
    } finally {
      setRetrying(false);
    }
  };
  return <section id={`run-${run.turn_id}`} className={`run-inline is-${run.status}${run.parent_turn_id ? " is-subtask" : ""}`} aria-label={`@${run.member} 执行记录`}>
    <div className="run-inline-head">
      <span className="run-inline-member">
        {run.proactive && <span>主动巡查 · </span>}
        {!run.proactive && run.delivery === "primary" && <span>主 Agent · </span>}
        {!run.proactive && (run.delivery === "context" || run.delivery === "context_fallback") && <span>近期跟进 · </span>}
        {!run.proactive && run.delivery === "summary" && <span>统筹汇总 · </span>}
        {run.parent_turn_id && run.delivery !== "summary" && <span>{run.requester ? `由 @${run.requester} 唤醒 · ` : "子任务 · "}</span>}
        @{run.member}
      </span>
      <span className="run-inline-state">
        {run.proactive && run.status === "skipped"
          ? "暂无待办"
          : (run.delivery === "context" || run.delivery === "context_fallback") && run.status === "skipped"
            ? "已阅静默"
            : labels[run.status] || run.status}
      </span>
      <div className="run-inline-actions">
        <button type="button" disabled={run.status === "queued"} onClick={() => onTrace(run.member, run.turn_id)}><Icon name="activity" size={13} />查看轨迹</button>
        {summary && onMessage && run.message_id && <button type="button" onClick={() => onMessage(run.message_id)}>原消息</button>}
        {onMessage && run.reply_id && <button type="button" onClick={() => onMessage(run.reply_id)}>最终回复</button>}
        {retryable && !readOnly && <button type="button" disabled={current || retrying} onClick={() => void retry()}>重新发起</button>}
      </div>
    </div>
    {!run.proactive && (summary || run.parent_turn_id) && <p className="run-inline-prompt">{run.prompt}</p>}
    {run.wakeups?.length ? <div className="run-wakeup-list" aria-label="派发结果">
      {run.wakeups.map((wakeup, index) => <span key={`${wakeup.member}-${index}`} className="mention-chip">
        {wakeup.status === "queued" ? "已排队" : "已唤醒"} @{wakeup.member}
      </span>)}
    </div> : null}
    {run.detail && run.status !== "waiting" && (!run.ended_at || retryable) && <p className="run-inline-detail">{run.detail}</p>}
    {run.policy_denials ? <p className="run-inline-detail">成员工具权限已拦截 {run.policy_denials} 项请求</p> : null}
    {run.pending_inputs.filter(request => !resolved.includes(request.request_id)).map(request =>
      <InputRequestCard key={`${run.turn_id}:${request.request_id}`} request={request} channelId={channelId}
        memberName={run.member} onResolved={id => setResolved(current => [...current, id])} />)}
    {run.draft && !run.ended_at && !summary && <div className="run-inline-draft"><MessageContent text={run.draft} /></div>}
  </section>;
}
