import { useEffect, useRef, useState } from "react";
import { useChat } from "../../stores/chat";
import { Icon } from "../Icon";
import { AgentIcon } from "../AgentIcon";
import { memberLabel } from "../../member-display";

export function Composer({ mention, onMentionHandled }: { mention?: { name: string } | null; onMentionHandled?: () => void }) {
  const { members, activeChannel, postMessage, quoteTargets, removeQuote, clearQuotes } = useChat();
  const draftKey = `groupchat-draft:${activeChannel}`;
  const [text, setText] = useState(() => sessionStorage.getItem(draftKey) || "");
  const [error, setError] = useState("");
  const [selection, setSelection] = useState(0);
  const [showMentions, setShowMentions] = useState(false);
  const [sending, setSending] = useState(false);
  const [allowDelegation, setAllowDelegation] = useState(false);
  const [receipt, setReceipt] = useState("");
  const activeChannelMeta = useChat(state => state.channels.find(channel => channel.id === state.activeChannel));
  const agentWakeup = activeChannelMeta?.agent_wakeup_enabled;
  const ref = useRef<HTMLTextAreaElement>(null);
  const agents = members.filter((member) => member.kind === "external_cli");
  const primaryAgent = activeChannelMeta?.primary_agent_name || activeChannelMeta?.coordinator_name || agents[0]?.name || "";
  const handles = [...new Set([...text.matchAll(/@([A-Za-z0-9][A-Za-z0-9_-]*|[\p{L}\p{N}]+)/gu)].map(match => match[1]))];
  const selectedAgents = agents.filter(member => handles.includes(member.name));
  const hasDispatchTarget = selectedAgents.length > 0 || Boolean(primaryAgent);
  const unknown = handles.filter(handle => !members.some(member => member.name === handle));
  const mentionToken = text.slice(0, ref.current?.selectionStart ?? text.length).match(/(?:^|\s)@([^\s@]*)$/);
  const choices = agents.filter((member) => !mentionToken || `${member.name} ${member.display_name}`.toLowerCase().includes(mentionToken[1].toLowerCase()));
  useEffect(() => { sessionStorage.setItem(draftKey, text); }, [draftKey, text]);
  useEffect(() => {
    const input = ref.current;
    if (!input) return;
    const resize = () => {
      input.style.height = "auto";
      input.style.height = `${Math.min(input.scrollHeight, 180)}px`;
    };
    resize();
    let width = input.clientWidth;
    const observer = new ResizeObserver(() => {
      if (input.clientWidth !== width) {
        width = input.clientWidth;
        resize();
      }
    });
    observer.observe(input);
    return () => observer.disconnect();
  }, [text]);

  const send = async () => {
    const value = text.trim();
    if (!value || sending || !activeChannel) return;
    setError("");
    setReceipt("");
    setShowMentions(false);
    setSending(true);
    try {
      const dispatched = await postMessage("you", value, allowDelegation && hasDispatchTarget);
      setText("");
      setAllowDelegation(false);
      setReceipt(dispatched.length ? `已派给 ${dispatched.map(name => `@${name}`).join("、")}` : agents.length ? "已发送，近期成员跟进中（无人回复时由主 Agent 接手）" : "已发送群消息");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "发送失败，请重试");
    } finally {
      setSending(false);
    }
  };

  const onChange = (value: string) => {
    setReceipt("");
    setText(value);
    setSelection(0);
    setShowMentions(/(?:^|\s)@[^\s@]*$/.test(value.slice(0, ref.current?.selectionStart ?? value.length)) && agents.length > 0);
  };

  const insertMention = (name: string) => {
    const cursor = ref.current?.selectionStart ?? text.length;
    const before = text.slice(0, cursor);
    const next = /(?:^|\s)@[^\s@]*$/.test(before) ? before.replace(/@[^\s@]*$/, `@${name} `) : `${before}${before && !/\s$/.test(before) ? " " : ""}@${name} `;
    setText(next + text.slice(cursor));
    setShowMentions(false);
    ref.current?.focus();
    requestAnimationFrame(() => ref.current?.setSelectionRange(next.length, next.length));
  };

  useEffect(() => {
    if (!mention) return;
    if (!handles.includes(mention.name)) insertMention(mention.name);
    else ref.current?.focus();
    onMentionHandled?.();
  }, [mention]);

  return (
    <div className="composer-area">
      {quoteTargets.length > 0 && (
        <div className="quote-strip">
          <div className="quote-strip-label"><Icon name="link" size={13} /> 引用</div>
          <div className="quote-chips">
            {quoteTargets.map((quote) => (
              <div key={quote.id} className="quote-chip">
                <span>{quote.author}: {quote.text}</span>
                <button onClick={() => removeQuote(quote.id)} title="取消引用" aria-label="取消引用">
                  <Icon name="close" size={12} />
                </button>
              </div>
            ))}
          </div>
          <button className="quote-clear" onClick={clearQuotes}>清除</button>
        </div>
      )}

      {showMentions && (
        <div className="mention-popover" id="mention-list" role="listbox" aria-label="选择 Agent">
          <div className="mention-popover-heading">选择协作 Agent</div>
          {choices.length === 0 && <div className="section-empty">没有匹配的 Agent</div>}
          {choices.map((member, index) => (
            <button key={member.name} id={`mention-${index}`} role="option" aria-selected={index === selection} className={`mention-option ${index === selection ? "is-selected" : ""}`} onMouseDown={(event) => event.preventDefault()} onClick={() => insertMention(member.name)}>
              <span className="mention-avatar"><AgentIcon backend={member.backend} name={member.name} title={memberLabel(member)} size={18} /></span>
              <span><strong>{memberLabel(member)}</strong><small>@{member.name}</small></span>
              <Icon name="chevronRight" size={13} />
            </button>
          ))}
        </div>
      )}

      <div className="composer-box">
        {(selectedAgents.length > 0 || unknown.length > 0) && <div className="composer-recipients">
          {selectedAgents.map(agent => <span key={agent.name} className="mention-chip">@{agent.name}</span>)}
          {unknown.length > 0 && <span className="unknown-mention">未匹配 {unknown.map(name => `@${name}`).join("、")}</span>}
        </div>}
        <textarea
          ref={ref}
          className="composer-input"
          placeholder={activeChannel ? "发送消息，@ Agent 一起完成…" : "先创建一个频道，开始协作"}
          aria-label="消息内容"
          aria-controls={showMentions ? "mention-list" : undefined}
          aria-activedescendant={showMentions && choices.length ? `mention-${selection}` : undefined}
          disabled={!activeChannel || sending}
          value={text}
          onChange={(event) => onChange(event.target.value)}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing || event.keyCode === 229) return;
            if (showMentions) {
              if (event.key === "Escape") { event.preventDefault(); setShowMentions(false); return; }
              if (choices.length && ["ArrowDown", "ArrowUp"].includes(event.key)) { event.preventDefault(); setSelection((value) => (value + (event.key === "ArrowDown" ? 1 : -1) + choices.length) % choices.length); return; }
              if (choices.length && (event.key === "Enter" || event.key === "Tab")) { event.preventDefault(); insertMention(choices[selection]?.name || choices[0].name); return; }
            }
            if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
              event.preventDefault();
              send();
            }
          }}
        />
        <div className="composer-footer">
          <button className="mention-trigger" disabled={!agents.length || sending} onClick={() => { setShowMentions(!showMentions); setSelection(0); ref.current?.focus(); }} aria-label="选择 Agent">@<span>指定成员</span></button>
          <span className="composer-target-status">
            {selectedAgents.length ? `派给 ${selectedAgents.length} 位 Agent` : primaryAgent ? `主 Agent @${primaryAgent} 回复` : "群消息"}
          </span>
          {hasDispatchTarget && (agentWakeup
            ? <span className="delegate-toggle">Agent 可互相唤醒</span>
            : <label className="delegate-toggle"><input type="checkbox" checked={allowDelegation} onChange={event => setAllowDelegation(event.target.checked)} />本轮允许派子任务</label>)}
          <button className="send-button" onClick={send} disabled={!text.trim() || sending || !activeChannel} title="发送消息" aria-label="发送消息">
            {sending ? <span className="button-spinner" /> : <Icon name="arrowUp" size={17} />}
          </button>
        </div>
      </div>
      {error && <div className="composer-error" role="alert">{error} · 草稿已保留，可重新发送。</div>}
      {receipt && <span className="composer-receipt" role="status">{receipt}</span>}
    </div>
  );
}
