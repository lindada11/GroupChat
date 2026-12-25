import { useEffect, useRef, useState } from "react";
import { useChat, type ChatMessage, type Member, type TaskRun } from "../stores/chat";
import { api, errorText } from "../workspace-api";
import { memberLabel, memberSubline } from "../member-display";
import { AgentIcon } from "./AgentIcon";
import { Icon } from "./Icon";
import { MessageContent } from "./MessageContent";
import { RunCard, type OpenTrace } from "./TaskCard/RunCard";
import { canPreview, encodeFilePath, FilePreview, type GroupFileEntry } from "./GroupFiles/FilePreview";

interface Archive {
  id: string;
  created_at: number;
}

interface HistoryView {
  messages: ChatMessage[];
  label: string;
  focus?: string;
  runs?: TaskRun[];
}

function localDate(value: number, options: Intl.DateTimeFormatOptions) {
  return new Date(value * 1000).toLocaleString("zh-CN", options);
}

export function ChatStream({ members, onTrace, jumpTo, revision, searchOpen = false, onSearchOpenChange }: {
  members: Member[];
  onTrace: OpenTrace;
  jumpTo: { id: string } | null;
  revision: number;
  searchOpen?: boolean;
  onSearchOpenChange?: (open: boolean) => void;
}) {
  const { messages, connected, addQuote, loadingChannel, activeChannel, runs, filesVersion } = useChat();
  const feed = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const browseRequest = useRef(0);
  const [showLatest, setShowLatest] = useState(false);
  const [query, setQuery] = useState("");
  const [showFilters, setShowFilters] = useState(false);
  const [author, setAuthor] = useState("");
  const [day, setDay] = useState("");
  const [searchResult, setSearchResult] = useState<ChatMessage[] | null>(null);
  const [searchError, setSearchError] = useState("");
  const [archives, setArchives] = useState<Archive[] | null>(null);
  const [history, setHistory] = useState<HistoryView | null>(null);
  const [browseError, setBrowseError] = useState("");
  const [files, setFiles] = useState<GroupFileEntry[]>([]);
  const [preview, setPreview] = useState<GroupFileEntry | null>(null);
  const [reveal, setReveal] = useState<string | null>(null);
  const searching = Boolean(query.trim() || author || day);
  const channelPath = `/channels/${activeChannel}`;

  useEffect(() => {
    if (!activeChannel) return;
    let active = true;
    void api<{ files: GroupFileEntry[] }>(`${channelPath}/files`)
      .then(data => { if (active) setFiles(data.files); })
      .catch(() => undefined);
    return () => { active = false; };
  }, [activeChannel, channelPath, filesVersion]);
  useEffect(() => {
    if (!activeChannel || !searching || history) return;
    let active = true;
    setSearchResult(null);
    setSearchError("");
    const timer = window.setTimeout(() => {
      const params = new URLSearchParams({ q: query.trim() });
      if (author) params.set("author", author);
      if (day) params.set("day", day);
      void api<{ messages: ChatMessage[] }>(`${channelPath}/messages/search?${params}`)
        .then(data => { if (active) setSearchResult(data.messages); })
        .catch(error => { if (active) setSearchError(errorText(error)); });
    }, 220);
    return () => { active = false; window.clearTimeout(timer); };
  }, [activeChannel, channelPath, searching, query, author, day, history, revision]);

  const jump = async (id: string) => {
    const request = ++browseRequest.current;
    setBrowseError("");
    try {
      const data = await api<{ message: ChatMessage; before: ChatMessage[]; after: ChatMessage[]; runs?: TaskRun[] }>(
        `${channelPath}/messages/${encodeURIComponent(id)}`,
      );
      if (request !== browseRequest.current) return;
      setArchives(null);
      setHistory({ messages: [...data.before, data.message, ...data.after], label: "消息上下文", focus: id, runs: data.runs });
    } catch (error) {
      if (request === browseRequest.current) setBrowseError(errorText(error));
    }
  };

  useEffect(() => {
    if (jumpTo && activeChannel) void jump(jumpTo.id);
  }, [jumpTo, activeChannel]);

  const toggleArchives = async () => {
    if (archives) { setArchives(null); return; }
    const request = ++browseRequest.current;
    setBrowseError("");
    try {
      const data = await api<{ archives: Archive[] }>(`${channelPath}/archives`);
      if (request === browseRequest.current) {
        setHistory(null);
        setArchives(data.archives);
      }
    } catch (error) {
      if (request === browseRequest.current) setBrowseError(errorText(error));
    }
  };

  const readArchive = async (archive: Archive) => {
    const request = ++browseRequest.current;
    setBrowseError("");
    try {
      const data = await api<{ messages: ChatMessage[]; runs: TaskRun[] }>(`${channelPath}/archives/${archive.id}`);
      if (request !== browseRequest.current) return;
      setArchives(null);
      setHistory({ messages: data.messages, runs: data.runs, label: `归档 · ${localDate(archive.created_at, { dateStyle: "medium", timeStyle: "short" })}` });
    } catch (error) {
      if (request === browseRequest.current) setBrowseError(errorText(error));
    }
  };

  const closeHistory = () => {
    browseRequest.current++;
    setHistory(null);
    setArchives(null);
    setBrowseError("");
    follow.current = true;
  };
  useEffect(() => {
    if (revision) {
      setQuery("");
      setAuthor("");
      setDay("");
      closeHistory();
    }
  }, [revision]);

  const timeline = history?.messages || (searching ? searchResult || [] : messages);
  const timelineIds = new Set(timeline.map(message => message.id));
  const currentRuns = [...(history?.runs || Object.values(runs))].sort((left, right) => left.started_at - right.started_at);
  const grouped = new Map<string, typeof currentRuns>();
  for (const run of currentRuns) {
    if (!grouped.has(run.message_id)) grouped.set(run.message_id, []);
    grouped.get(run.message_id)?.push(run);
  }
  const latestScanByMember = new Map(currentRuns.filter(run => run.proactive).map(run => [run.member, run.turn_id]));
  const lastMessageAt = timeline.length ? timeline[timeline.length - 1].created_at : 0;
  const visibleMessageRun = (run: TaskRun) =>
    !(run.status === "skipped" && (run.delivery === "context" || run.delivery === "context_fallback"));
  const looseRuns = currentRuns.filter(run => !timelineIds.has(run.message_id)
    && (
      !run.ended_at
      || (latestScanByMember.get(run.member) === run.turn_id && run.started_at > lastMessageAt && !run.reply_id)
    ));
  const pending = Object.values(runs).filter(run => run.pending_inputs.length > 0);
  const runChange = currentRuns.map(run => `${run.status}/${run.draft.length}/${run.pending_inputs.length}`).join(";");

  useEffect(() => {
    if (history) {
      const target = history.focus ? document.getElementById(`message-${history.focus}`) : null;
      if (target && feed.current) {
        const scroller = feed.current;
        scroller.scrollTop += target.getBoundingClientRect().top - scroller.getBoundingClientRect().top - 18;
      } else if (feed.current) {
        feed.current.scrollTop = 0;
      }
      return;
    }
    if (searching || archives) {
      if (feed.current) feed.current.scrollTop = 0;
      return;
    }
    if (follow.current && feed.current) feed.current.scrollTop = feed.current.scrollHeight;
    else setShowLatest(true);
  }, [messages.length, history, searching, searchResult, archives, runChange]);

  useEffect(() => {
    if (!reveal) return;
    const target = document.getElementById(`run-${reveal}`);
    if (target && feed.current) {
      feed.current.scrollTop += target.getBoundingClientRect().top - feed.current.getBoundingClientRect().top - 10;
      target.querySelector("button")?.focus({ preventScroll: true });
    }
    setReveal(null);
  }, [reveal]);

  const memberByName = new Map(members.map(member => [member.name, member]));
  let lastDay = "";
  const showSearchResults = searching && !history && !archives;
  const showToolbar = searchOpen || Boolean(history || archives || searching);
  return <div className="chat-history-pane">
    {showToolbar && <div className="feed-toolbar chat-history-toolbar">
      <span className="feed-count">{history?.label || (showSearchResults ? `${searchResult?.length ?? "…"} 条结果` : `${messages.length} 条消息`)}</span>
      <div className="history-controls">
        {(history || archives) ? <button className="button button-quiet button-small" onClick={closeHistory}>{searching ? "返回搜索" : "回到对话"}</button>
          : <>
            <label className="message-search"><Icon name="search" size={13} /><input aria-label="搜索频道历史" autoFocus={searchOpen && !searching} value={query} onChange={event => setQuery(event.target.value)} placeholder="搜索频道历史…" /></label>
            <button className="button button-quiet button-small" aria-pressed={showFilters} onClick={() => setShowFilters(value => !value)}>筛选</button>
            <button className="button button-quiet button-small" onClick={() => void toggleArchives()} disabled={!activeChannel}>归档</button>
            {onSearchOpenChange && !searching && <button type="button" className="codex-icon-btn" onClick={() => { setShowFilters(false); onSearchOpenChange(false); }} aria-label="关闭搜索栏" title="关闭"><Icon name="close" size={14} /></button>}
          </>}
      </div>
    </div>}
    {showToolbar && showFilters && !history && !archives && <div className="history-filters">
      <label>成员<select aria-label="搜索成员" value={author} onChange={event => setAuthor(event.target.value)}>
        <option value="">所有成员</option>
        {members.map(member => <option key={member.name} value={member.name}>{memberLabel(member)} · @{member.name}</option>)}
      </select></label>
      <label>日期<input aria-label="搜索日期" type="date" value={day} onChange={event => setDay(event.target.value)} /></label>
      {(query || author || day) && <button className="button button-quiet button-small" onClick={() => { setQuery(""); setAuthor(""); setDay(""); }}>清除</button>}
    </div>}
    {pending.length > 0 && <div className="pending-confirmations">
      <button type="button" onClick={() => {
        closeHistory();
        setQuery("");
        setAuthor("");
        setDay("");
        setShowFilters(false);
        setReveal(pending[0].turn_id);
      }}><Icon name="clock" size={13} />{pending.reduce((count, run) => count + run.pending_inputs.length, 0)} 项待确认 · 去处理</button>
    </div>}
    <div ref={feed} className={`message-feed ${connected ? "" : "is-disconnected"}`} onScroll={() => {
      const node = feed.current;
      if (!node || history || searching || archives) return;
      follow.current = node.scrollHeight - node.scrollTop - node.clientHeight < 100;
      if (follow.current) setShowLatest(false);
    }}>
      {browseError && <p className="form-error" role="alert">{browseError}</p>}
      {searchError && showSearchResults && <p className="form-error" role="alert">{searchError}</p>}
      {showSearchResults && searchResult === null && !searchError && <p className="section-empty" role="status">正在搜索频道历史…</p>}
      {archives && <div className="archive-list">
        {archives.length ? archives.map(archive => <button className="button button-quiet" key={archive.id} onClick={() => void readArchive(archive)}>
          <Icon name="clock" size={14} />{localDate(archive.created_at, { dateStyle: "medium", timeStyle: "short" })}
        </button>) : <p className="section-empty">还没有归档对话。</p>}
      </div>}
      {!archives && timeline.length === 0 && (!searching || searchResult) && !searchError && <div className="empty-state">
        <div className="empty-icon"><Icon name="spark" size={20} /></div>
        <strong>{showSearchResults ? "没有匹配消息" : loadingChannel ? "正在同步频道" : "还没有消息"}</strong>
      </div>}
      {!archives && timeline.map(message => {
        const human = message.author_kind === "human";
        const member = memberByName.get(message.author);
        const label = human ? "你" : memberLabel(member || { name: message.author });
        const date = localDate(message.created_at, { month: "long", day: "numeric", weekday: "short" });
        const showDay = date !== lastDay;
        lastDay = date;
        return <div key={message.id} id={`message-${message.id}`} className={history?.focus === message.id ? "message-focus" : undefined}>
          {showDay && <div className="day-divider"><span>{date}</span></div>}
          <article className={`message-row ${human ? "is-human" : "is-agent"} ${message.id.startsWith("pending-") ? "is-pending" : ""}`}>
            <div className={`message-avatar ${human ? "human-avatar" : "agent-avatar"}`}>{human ? (message.avatar || "🙂") : <AgentIcon backend={member?.backend} name={message.author} title={label} size={22} />}</div>
            <div className="message-main">
              <header className="message-meta">
                <strong>{label}</strong><span className="message-kind">{human ? "群主" : memberSubline(member || { name: message.author })}</span>
                <time>{localDate(message.created_at, { hour: "2-digit", minute: "2-digit" })}</time>
                {showSearchResults ? <button className="button button-quiet button-small" onClick={() => void jump(message.id)}>查看上下文</button>
                  : <button className="message-quote" title="引用这条消息" aria-label="引用这条消息" onClick={() => addQuote({ id: message.id, author: message.author, text: message.text })}><Icon name="link" size={13} /></button>}
              </header>
              {message.quotes?.length ? <div className="message-quotes">{message.quotes.map(quote => <div key={quote.id}><button className="quote-link" onClick={() => void jump(quote.id)}>↳ {memberLabel(memberByName.get(quote.author) || { name: quote.author })}</button> {quote.text}</div>)}</div> : null}
              <div className="message-bubble"><MessageContent text={message.text} /></div>
              {human && message.mentions.length > 0 && <div className="dispatch-receipt">已派给 {message.mentions.map(name => `@${name}`).join("、")}</div>}
              {!human && <div className="message-attachments">{files.filter(file => message.text.includes(file.name)).map(file => canPreview(file)
                ? <button className="button button-quiet button-small" key={file.id} onClick={() => setPreview(file)}><Icon name="file" size={13} />{file.name}</button>
                : <a className="button button-quiet button-small" key={file.id} href={`/api${channelPath}/files/${encodeFilePath(file.id)}`} download={file.name.split("/").pop() || file.name}><Icon name="file" size={13} />{file.name}</a>)}</div>}
            </div>
          </article>
          {activeChannel && !showSearchResults && grouped.get(message.id)?.filter(visibleMessageRun).map(run =>
            <RunCard run={run} key={run.turn_id} channelId={activeChannel} onTrace={onTrace} onMessage={id => void jump(id)} readOnly={Boolean(message.archive_id)} />)}
        </div>;
      })}
      {activeChannel && !history && !searching && !archives && looseRuns.map(run =>
        <RunCard run={run} key={run.turn_id} channelId={activeChannel} onTrace={onTrace} onMessage={id => void jump(id)} summary />)}
    </div>
    {showLatest && !searching && !history && !archives && <button className="latest-button" onClick={() => {
      follow.current = true;
      if (feed.current) feed.current.scrollTop = feed.current.scrollHeight;
      setShowLatest(false);
    }}><Icon name="chevronDown" size={14} />回到最新消息</button>}
    {preview && activeChannel && <FilePreview key={preview.id} channelId={activeChannel} file={preview} onClose={() => setPreview(null)} />}
  </div>;
}
