import { create } from "zustand";
import type { ToolPermissionMode, ToolPermissions } from "../workspace-api";

export interface Channel {
  id: string;
  name: string;
  project_dir: string;
  agents: string[];
  active: boolean;
  proactive_enabled?: boolean;
  proactive_agents?: string[];
  proactive_interval_minutes?: number;
  agent_wakeup_enabled?: boolean;
  coordinator_name?: string;
  primary_agent_name?: string;
}

export interface Member {
  id?: string;
  role?: string;
  background?: string;
  responsibility?: string;
  model?: string;
  installation_id?: string;
  restoration_mode?: string;
  name: string;
  kind: "human" | "external_cli";
  display_name: string;
  avatar: string;
  backend: string;
  status: string;
  runtime_state?: string;
  runtime_detail?: string;
  runtime_updated_at?: number;
  tool_permissions?: ToolPermissions;
  tool_permissions_supported?: boolean;
  tool_permission_modes?: ToolPermissionMode[];
}

export interface ChatMessage {
  id: string;
  author: string;
  author_kind: string;
  text: string;
  mentions: string[];
  created_at: number;
  avatar?: string;
  quotes?: Quote[];
  archive_id?: string;
}

export interface Quote {
  id: string;
  author: string;
  text: string;
}

export interface ModelEntry {
  id: string;
  /** Harness key, e.g. codex / claude / pi / kimi. */
  backend: string;
  label: string;
  base_url: string;
  api_key: string;  // masked from server (sk-••••t123)
  has_key: boolean;
}

export interface NoticeProposal {
  id: string;
  proposed_by: string;
  text: string;
  status: string;
  created_at: number;
}

export interface MemberEvent {
  type: string;
  turn_id?: string;
  text?: string;
  prompt?: string;
  tool?: string;
  args?: unknown;
  result?: unknown;
  call_id?: string;
  session_id?: string;
  error?: string;
  status?: string;
  member?: string;
  [k: string]: unknown;
}

export interface InputRequest extends MemberEvent {
  request_id: string;
  kind: string;
  payload: Record<string, any>;
  expires_at?: number;
}

export interface TaskRun {
  turn_id: string;
  member: string;
  message_id: string;
  reply_id: string;
  parent_turn_id: string;
  requester?: string;
  proactive?: boolean;
  delivery?: string;
  wakeups?: { member: string; status: "dispatched" | "queued" }[];
  prompt: string;
  status: string;
  detail: string;
  draft: string;
  started_at: number;
  ended_at: number;
  updated_at: number;
  tool_calls: number;
  policy_denials?: number;
  pending_inputs: InputRequest[];
}

interface ChatState {
  channels: Channel[];
  memberToolPermissionsAvailable: boolean;
  activeChannel: string | null;
  loadingChannel: boolean;
  members: Member[];
  messages: ChatMessage[];
  ws: WebSocket | null;
  connected: boolean;
  contextMember: string | null;
  /** Live member execution events, keyed by member name. The context drawer
   * reads from here for real-time updates; falls back to trace polling. */
  liveEvents: Record<string, MemberEvent[]>;
  runs: Record<string, TaskRun>;
  /** Per-agent runtime status: "ready" | "running" | "offline". Updated from
   * WS status events and on send. Drives the status dot/spinner in the
   * member list. */
  agentStatus: Record<string, string>;
  /** Messages the user is quoting in the current draft (clicks the quote action).
   * Sent as a structured field alongside the next post — NOT mixed into the
   * text, so quoting an agent doesn't also @-dispatch them. */
  quoteTargets: Quote[];
  /** Current group notice text for the active channel. */
  notice: string;
  /** Pending notice-change proposals from agents (awaiting user approval). */
  proposals: NoticeProposal[];
  /** Bumped whenever a `files_changed` event arrives, so the GroupFiles
   * component can reactively re-fetch. */
  filesVersion: number;
  loadChannels: () => Promise<void>;
  setActiveChannel: (id: string) => Promise<void>;
  loadMembers: () => Promise<void>;
  loadMessages: () => Promise<void>;
  loadRuns: () => Promise<void>;
  clearMessages: () => Promise<number>;
  startNewConversation: () => Promise<void>;
  connectWS: () => void;
  postMessage: (author: string, text: string, allowDelegation?: boolean) => Promise<string[]>;
  setContextMember: (name: string | null) => void;
  compactContext: (name: string) => Promise<void>;
  clearContext: (name: string) => Promise<void>;
  fetchTrace: (name: string, turnId: string) => Promise<MemberEvent[]>;
  setAgentStatus: (name: string, status: string) => void;
  addQuote: (q: Quote) => void;
  removeQuote: (id: string) => void;
  clearQuotes: () => void;
  createAgent: (body: {
    name: string; backend: string; display_name: string; avatar: string;
    role: string; responsibility: string; model: string; command: string; env: Record<string, string>;
  }) => Promise<boolean>;
  deleteAgent: (name: string) => Promise<void>;
  loadModels: () => Promise<void>;
  models: ModelEntry[];
  createModel: (body: { id: string; backend: string; label: string; base_url: string; api_key: string }) => Promise<void>;
  updateModel: (backend: string, id: string, body: { id: string; backend: string; label: string; base_url: string; api_key: string }) => Promise<void>;
  deleteModel: (id: string, backend: string) => Promise<void>;
  loadNotice: () => Promise<void>;
  setNotice: (text: string) => Promise<void>;
  loadProposals: () => Promise<void>;
  approveProposal: (pid: string) => Promise<void>;
  rejectProposal: (pid: string) => Promise<void>;
}

const base = "/api";
const cid = (): string | null => useChat.getState().activeChannel;

function mergeMessages(current: ChatMessage[], incoming: ChatMessage[]): ChatMessage[] {
  const byId = new Map<string, ChatMessage>();
  for (const message of current) byId.set(message.id, message);
  for (const message of incoming) byId.set(message.id, message);
  return Array.from(byId.values()).sort((a, b) => a.created_at - b.created_at);
}

function sameMessages(left: ChatMessage[], right: ChatMessage[]): boolean {
  if (left.length !== right.length) return false;
  return left.every((message, index) => {
    const other = right[index];
    return message.id === other.id &&
      message.author === other.author &&
      message.text === other.text &&
      message.created_at === other.created_at &&
      JSON.stringify(message.quotes || []) === JSON.stringify(other.quotes || []);
  });
}

export const useChat = create<ChatState>((set, get) => {
  let channelSelection = 0;
  let conversationRevision = 0;
  let reconnectTimer: number | null = null;
  let reconnectAttempt = 0;
  let reconnectChannel: string | null = null;

  const cancelReconnect = () => {
    if (reconnectTimer !== null) {
      window.clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    reconnectAttempt = 0;
    reconnectChannel = null;
  };

  const scheduleReconnect = (channelId: string) => {
    if (get().activeChannel !== channelId || reconnectTimer !== null) return;
    if (reconnectChannel !== channelId) {
      reconnectChannel = channelId;
      reconnectAttempt = 0;
    }
    const delay = Math.min(1000 * (2 ** reconnectAttempt), 10000);
    reconnectAttempt = Math.min(reconnectAttempt + 1, 4);
    reconnectTimer = window.setTimeout(() => {
      reconnectTimer = null;
      if (get().activeChannel === channelId && !get().ws) get().connectWS();
    }, delay);
  };

  return ({
  channels: [],
  memberToolPermissionsAvailable: false,
  activeChannel: null,
  loadingChannel: false,
  members: [],
  messages: [],
  ws: null,
  connected: false,
  contextMember: null,
  liveEvents: {},
  runs: {},
  agentStatus: {},
  quoteTargets: [],
  models: [],
  notice: "",
  proposals: [],
  filesVersion: 0,
  loadChannels: async () => {
    const r = await fetch(`${base}/channels`);
    if (!r.ok) throw new Error(`无法读取频道 (${r.status})`);
    const j = await r.json();
    const channels: Channel[] = j.channels || [];
    set({ channels, memberToolPermissionsAvailable: j.capabilities?.member_tool_permissions === true });
    const current = get().activeChannel;
    if (channels.length > 0 && !channels.some(channel => channel.id === current)) {
      const saved = localStorage.getItem("groupchat-active-channel");
      const channel = channels.find(candidate => candidate.id === saved);
      await get().setActiveChannel(channel?.id || channels[0].id);
    } else if (!channels.length && current) {
      ++channelSelection;
      cancelReconnect();
      get().ws?.close();
      localStorage.removeItem("groupchat-active-channel");
      set({ activeChannel: null, loadingChannel: false, ws: null, connected: false, messages: [], members: [], liveEvents: {}, runs: {}, agentStatus: {}, notice: "", proposals: [], quoteTargets: [] });
    }
  },

  setActiveChannel: async (id) => {
    const selection = ++channelSelection;
    localStorage.setItem("groupchat-active-channel", id);
    cancelReconnect();
    reconnectChannel = id;
    // close old ws
    get().ws?.close();
    set({ activeChannel: id, loadingChannel: true, ws: null, connected: false, messages: [], members: [], liveEvents: {}, runs: {}, agentStatus: {}, notice: "", proposals: [], quoteTargets: [] });
    // Open the chat stream immediately.  A member bridge can take a while to
    // boot (especially for a local JiuwenSwarm worktree); waiting for it here
    // made a channel look like it had failed to open.
    get().connectWS();
    await Promise.all([
      get().loadMembers().catch(() => undefined),
      get().loadMessages().catch(() => undefined),
      get().loadNotice().catch(() => undefined),
      get().loadProposals().catch(() => undefined),
    ]);
    if (selection !== channelSelection || get().activeChannel !== id) return;
    set({ loadingChannel: false });
  },

  loadMembers: async () => {
    const id = cid();
    if (!id) return;
    const r = await fetch(`${base}/channels/${id}/members`);
    const j = await r.json();
    if (cid() !== id) return;
    const members: Member[] = j.members || [];
    const previousMembers = get().members;
    const prev = get().agentStatus;
    const agentStatus: Record<string, string> = {};
    for (const m of members) {
      if (m.kind !== "external_cli") continue;
      // keep the live "running" state if the server hasn't flipped it back;
      // otherwise adopt the server's view (ready/offline).
      const live = prev[m.name];
      if (live === "running" && !m.runtime_state) agentStatus[m.name] = "running";
      else agentStatus[m.name] = m.runtime_state || m.status || "offline";
    }
    const membersChanged = members.length !== previousMembers.length || members.some((member, index) => {
      const previous = previousMembers[index];
      if (previous?.tool_permissions?.command !== member.tool_permissions?.command ||
          previous?.tool_permissions?.other !== member.tool_permissions?.other ||
          previous?.tool_permissions_supported !== member.tool_permissions_supported) return true;
      return !previous || previous.name !== member.name || previous.status !== member.status || previous.runtime_state !== member.runtime_state || previous.runtime_detail !== member.runtime_detail || previous.display_name !== member.display_name || previous.avatar !== member.avatar || previous.role !== member.role || previous.backend !== member.backend || previous.background !== member.background || previous.responsibility !== member.responsibility || previous.model !== member.model || previous.installation_id !== member.installation_id || previous.restoration_mode !== member.restoration_mode;
    });
    const statusChanged = Object.keys(agentStatus).length !== Object.keys(prev).length || Object.entries(agentStatus).some(([name, status]) => prev[name] !== status);
    if (membersChanged || statusChanged) set({ members, agentStatus });
  },

  loadMessages: async () => {
    const id = cid();
    const revision = conversationRevision;
    if (!id) return;
    const r = await fetch(`${base}/channels/${id}/messages`);
    const j = await r.json();
    if (cid() !== id || revision !== conversationRevision) return;
    const incoming = (j.messages || []) as ChatMessage[];
    set((state) => {
      if (state.activeChannel !== id) return {};
      // Keep a message received from the socket while this REST request was
      // in flight. This matters on mobile, where the API and WS can resume at
      // slightly different times after the page returns from the background.
      const next = mergeMessages(state.messages, incoming);
      return sameMessages(state.messages, next) ? {} : { messages: next };
    });
  },

  loadRuns: async () => {
    const id = cid();
    const revision = conversationRevision;
    const selection = channelSelection;
    if (!id) return;
    const response = await fetch(`${base}/channels/${id}/runs`);
    if (!response.ok) return;
    const { runs } = await response.json() as { runs: TaskRun[] };
    if (channelSelection !== selection || revision !== conversationRevision) return;
    set(state => {
      const next = { ...state.runs };
      const statuses = { ...state.agentStatus };
      for (const run of runs) {
        if ((next[run.turn_id]?.updated_at || 0) <= run.updated_at) {
          next[run.turn_id] = run;
          if (!run.ended_at && run.status !== "queued") statuses[run.member] = run.status;
        }
      }
      return { runs: next, agentStatus: statuses };
    });
  },

  clearMessages: async () => {
    const id = cid();
    if (!id) return 0;
    const r = await fetch(`${base}/channels/${id}/messages`, { method: "DELETE" });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || `清除记录失败 (${r.status})`);
    if (cid() === id) set({ messages: [], quoteTargets: [] });
    return Number(j.messages_cleared || 0);
  },

  startNewConversation: async () => {
    const id = cid();
    if (!id) return;
    const r = await fetch(`${base}/channels/${id}/conversation/archive`, { method: "POST" });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || `新建对话失败 (${r.status})`);
    if (cid() === id) {
      conversationRevision++;
      set((state) => ({
        messages: [],
        liveEvents: {},
        runs: {},
        proposals: [],
        quoteTargets: [],
        agentStatus: Object.fromEntries(
          state.members
            .filter((member) => member.kind === "external_cli")
            .map((member) => [member.name, "ready"]),
        ),
      }));
      await Promise.all([get().loadMembers(), get().loadMessages(), get().loadRuns()]);
    }
  },

  connectWS: () => {
    const id = cid();
    if (!id || get().ws) return;
    if (reconnectChannel !== id) {
      reconnectChannel = id;
      reconnectAttempt = 0;
    }
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws/${id}`);
    let opened = false;
    const connectionTimeout = window.setTimeout(() => {
      if (!opened && get().ws === ws) ws.close();
    }, 12000);
    ws.onopen = () => {
      window.clearTimeout(connectionTimeout);
      if (get().ws === ws && get().activeChannel === id) {
        opened = true;
        reconnectAttempt = 0;
        set({ connected: true });
        void get().loadRuns().catch(() => undefined);
      }
    };
    ws.onerror = () => {
      // onclose owns the reconnect path; closing here also handles a socket
      // that failed before the browser emits a close event by itself.
      if (get().ws === ws) ws.close();
    };
    ws.onclose = () => {
      window.clearTimeout(connectionTimeout);
      if (get().ws !== ws || get().activeChannel !== id) return;
      set({ connected: false, ws: null });
      scheduleReconnect(id);
    };
    ws.onmessage = (ev) => {
      if (get().ws !== ws || get().activeChannel !== id) return;
      let msg: { type?: string; [key: string]: any };
      try {
        msg = JSON.parse(ev.data);
      } catch {
        return;
      }
      if (msg.type === "ping") return;
      if (msg.type === "message") {
        const incoming = msg.message as ChatMessage;
        set((s) => {
          // de-dup: if a matching optimistic placeholder exists (same author +
          // text, still flagged pending), replace it in place; otherwise append.
          const idx = s.messages.findIndex(
            (m) => m.id === incoming.id || (m.id.startsWith("pending-") && m.author === incoming.author && m.text === incoming.text)
          );
          if (idx >= 0) {
            const copy = [...s.messages];
            copy[idx] = incoming;
            return { messages: copy };
          }
          return { messages: [...s.messages, incoming] };
        });
      } else if (msg.type === "history") {
        if (msg.reset) {
          conversationRevision++;
          set({ messages: [], quoteTargets: [], ...(msg.conversation ? { runs: {}, liveEvents: {}, proposals: [], agentStatus: {} } : {}) });
          return;
        }
        const incoming = (msg.messages || []) as ChatMessage[];
        set((state) => {
          const next = mergeMessages(state.messages, incoming);
          return sameMessages(state.messages, next) ? {} : { messages: next };
        });
      } else if (msg.type === "member_event") {
        const member = msg.member as string;
        const evData = msg.event as MemberEvent;
        if (evData.type === "task_run") {
          const run = evData.run as TaskRun;
          set(state => {
            const prior = state.runs[run.turn_id];
            if (prior && prior.updated_at > run.updated_at) return {};
            if (run.status === "queued") {
              return { runs: { ...state.runs, [run.turn_id]: run } };
            }
            const status = !run.ended_at ? run.status : ["error", "expired", "denied", "cancelled"].includes(run.status) ? run.status : "ready";
            return { runs: { ...state.runs, [run.turn_id]: run }, agentStatus: { ...state.agentStatus, [member]: status } };
          });
          return;
        }
        // Fold all effects of one event into a single store update. Agent
        // traces can be bursty; separate updates here made the whole mobile
        // chat tree render twice for every event.
        set((s) => {
          const agentStatus = evData.type === "status" && evData.status
            ? { ...s.agentStatus, [member]: evData.status }
            : s.agentStatus;
          const proposals = evData.type === "notice_proposal" && (evData as any).proposal
            ? [...s.proposals, (evData as any).proposal]
            : s.proposals;
          const filesVersion = evData.type === "files_changed" ? s.filesVersion + 1 : s.filesVersion;
          // A new turn starts a fresh timeline. Keeping the previous turn in
          // this array was the source of duplicated live cards on the next
          // run, especially when the drawer stayed open.
          const startsNewTurn =
            evData.type === "turn_start" ||
            (evData.type === "status" && evData.status === "running");
          const prev = startsNewTurn ? [] : (s.liveEvents[member] || []);
          // cap to keep memory bounded
          const next = [...prev, evData].slice(-500);
          return {
            agentStatus,
            proposals,
            filesVersion,
            liveEvents: { ...s.liveEvents, [member]: next },
          };
        });
      }
    };
    set({ ws });
  },

  postMessage: async (author, text, allowDelegation) => {
    const id = cid();
    if (!id) return [];

    // snapshot the quotes being attached (cleared after send)
    const quotes = get().quoteTargets.map((q) => ({
      id: q.id, author: q.author, text: q.text,
    }));

    // --- optimistic update: show the message immediately ---
    const tempId = `pending-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    const optimistic: ChatMessage = {
      id: tempId,
      author,
      author_kind: "human",
      text,
      mentions: [],
      created_at: Date.now() / 1000,
      avatar: "🧑",
      quotes,
    };
    set(state => ({ messages: [...state.messages, optimistic] }));

    // --- fire-and-forget the actual POST; reconcile on response ---
    try {
      const r = await fetch(`${base}/channels/${id}/messages`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ author, text, quotes, allow_delegation: allowDelegation }),
      });
      const j = await r.json();
      const realId: string | undefined = j.id;
      if (!r.ok) throw new Error(j.detail || `发送失败 (${r.status})`);
      if (realId && cid() === id) {
        // swap the temp id for the real one so the WS-broadcast copy de-dups
        // against this row instead of appearing as a duplicate.
        set((s) => {
          const idx = s.messages.findIndex((m) => m.id === tempId);
          if (idx < 0) return {};
          const copy = [...s.messages];
          copy[idx] = { ...copy[idx], id: realId, mentions: j.mentions || [] };
          return { messages: copy };
        });
      }
      // quotes were attached to this message; clear them now.
      if (get().activeChannel === id) set({ quoteTargets: [] });
      return j.mentions || [];
    } catch (error) {
      if (get().activeChannel === id) {
        set((state) => ({ messages: state.messages.filter((message) => message.id !== tempId) }));
        void get().loadMembers().catch(() => undefined);
      }
      throw error;
    }
  },

  setContextMember: (name) => set({ contextMember: name }),

  setAgentStatus: (name, status) =>
    set((s) => ({ agentStatus: { ...s.agentStatus, [name]: status } })),

  addQuote: (q) =>
    set((s) => {
      // de-dup by id; keep order, newest last
      const prev = s.quoteTargets.filter((x) => x.id !== q.id);
      return { quoteTargets: [...prev, q] };
    }),
  removeQuote: (id) =>
    set((s) => ({ quoteTargets: s.quoteTargets.filter((x) => x.id !== id) })),
  clearQuotes: () => set({ quoteTargets: [] }),

  createAgent: async (body) => {
    const r = await fetch(`${base}/agents`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!r.ok) {
      const j = await r.json().catch(() => ({}));
      throw new Error(j.detail || `创建失败 (${r.status})`);
    }
    return true;
  },
  deleteAgent: async (name) => {
    await fetch(`${base}/agents/${name}`, { method: "DELETE" });
    // the active channel's member list may change; refresh
    await get().loadMembers();
  },

  loadModels: async () => {
    const r = await fetch(`${base}/models`);
    const j = await r.json();
    set({ models: j.models || [] });
  },
  createModel: async (body) => {
    const r = await fetch(`${base}/models`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!r.ok) {
      const j = await r.json().catch(() => ({}));
      throw new Error(j.detail || `添加失败 (${r.status})`);
    }
    await get().loadModels();
  },
  updateModel: async (backend, id, body) => {
    const r = await fetch(`${base}/models/${backend}/${encodeURIComponent(id)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!r.ok) {
      const j = await r.json().catch(() => ({}));
      throw new Error(j.detail || `保存失败 (${r.status})`);
    }
    await get().loadModels();
  },
  deleteModel: async (id, backend) => {
    await fetch(`${base}/models/${backend}/${encodeURIComponent(id)}`, { method: "DELETE" });
    await get().loadModels();
  },

  loadNotice: async () => {
    const id = cid();
    if (!id) return;
    const r = await fetch(`${base}/channels/${id}/notice`);
    const j = await r.json();
    if (cid() !== id) return;
    set({ notice: j.notice || "" });
  },

  setNotice: async (text) => {
    const id = cid();
    if (!id) return;
    await fetch(`${base}/channels/${id}/notice`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ notice: text }),
    });
    set({ notice: text });
  },

  loadProposals: async () => {
    const id = cid();
    if (!id) return;
    const r = await fetch(`${base}/channels/${id}/notice/proposals`);
    const j = await r.json();
    if (cid() !== id) return;
    set({ proposals: j.proposals || [] });
  },

  approveProposal: async (pid) => {
    const id = cid();
    if (!id) return;
    const r = await fetch(`${base}/channels/${id}/notice/proposals/${pid}/approve`, { method: "POST" });
    const j = await r.json();
    if (j.ok) {
      set((s) => ({
        proposals: s.proposals.filter((p) => p.id !== pid),
        notice: j.proposal.text,
      }));
    }
  },

  rejectProposal: async (pid) => {
    const id = cid();
    if (!id) return;
    await fetch(`${base}/channels/${id}/notice/proposals/${pid}/reject`, { method: "POST" });
    set((s) => ({ proposals: s.proposals.filter((p) => p.id !== pid) }));
  },

  compactContext: async (name) => {
    const id = cid();
    if (!id) return;
    const r = await fetch(`${base}/channels/${id}/members/${name}/context/compact`, { method: "POST" });
    if (!r.ok) {
      const j = await r.json().catch(() => ({}));
      throw new Error(j.detail || `压缩失败 (${r.status})`);
    }
  },

  clearContext: async (name) => {
    const id = cid();
    if (!id) return;
    const r = await fetch(`${base}/channels/${id}/members/${name}/context/clear`, { method: "POST" });
    if (!r.ok) {
      const j = await r.json().catch(() => ({}));
      throw new Error(j.detail || `清空失败 (${r.status})`);
    }
    if (cid() !== id) return;
    set((s) => {
      const next = { ...s.liveEvents };
      delete next[name];
      return { liveEvents: next };
    });
  },

  fetchTrace: async (name, turnId) => {
    const id = cid();
    if (!id) return [];
    const r = await fetch(
      `${base}/channels/${id}/members/${name}/trace?turn_id=${encodeURIComponent(turnId)}`
    );
    if (!r.ok) {
      throw new Error(`轨迹加载失败 (${r.status})`);
    }
    const j = await r.json();
    return (j.events as MemberEvent[]) || [];
  },
  });
});
