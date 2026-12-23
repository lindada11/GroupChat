import { useEffect, useState } from "react";
import { api, errorText, INSTALLATION_STATUS, type Installation } from "../workspace-api";
import { AgentIcon } from "./AgentIcon";
import { Icon } from "./Icon";

interface Snapshot { installations: Installation[]; scanning: boolean }

export function useRuntimeDiscovery() {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const load = async () => {
    try { setSnapshot(await api<Snapshot>("/agent-installations")); setError(""); }
    catch (reason) { setError(errorText(reason)); }
  };
  useEffect(() => { void load(); }, []);
  useEffect(() => {
    if (!snapshot?.scanning) return;
    const timer = window.setInterval(() => void load(), 1200);
    return () => window.clearInterval(timer);
  }, [snapshot?.scanning]);
  const rescan = async () => {
    setRefreshing(true); setError("");
    try { setSnapshot(await api<Snapshot>("/agent-installations/rescan", "POST")); }
    catch (reason) { setError(errorText(reason)); }
    finally { setRefreshing(false); }
  };
  const scanning = refreshing || Boolean(snapshot?.scanning) || (!snapshot && !error);
  const installations = snapshot?.installations || [];
  return { installations, available: installations.filter(item => item.status === "available"), scanning, error, rescan };
}

export function RuntimeList({ installations, onAdd, addDisabled = false }: { installations: Installation[]; onAdd?: (item: Installation) => void; addDisabled?: boolean }) {
  return <div className="runtime-list">
    {installations.map(item => <div key={item.id} className={`runtime-choice ${item.status === "available" ? "is-available" : ""}`}>
      <span className="runtime-choice-icon"><AgentIcon backend={item.backend} name={item.display_name} size={22} /></span>
      <span className="runtime-choice-copy"><strong>{item.display_name}</strong><small>{item.status === "available" && item.version ? `v${item.version}` : INSTALLATION_STATUS[item.status] || item.status}{item.backend === "jiuwenswarm" ? " · 需要 Gateway" : ""}</small></span>
      {onAdd ? <button type="button" disabled={addDisabled} className="button button-quiet button-small" onClick={() => onAdd(item)} aria-label={`添加 ${item.display_name}`}><Icon name="plus" size={15} />添加</button>
        : item.status === "available" && <span className="runtime-detected" aria-label="已检测到"><Icon name="check" size={15} /></span>}
    </div>)}
  </div>;
}

export function Welcome({ onCreate, onSettings, onInstall }: { onCreate: () => void; onSettings: () => void; onInstall: () => void }) {
  const runtime = useRuntimeDiscovery();
  return <section className="welcome-workspace">
    <div className="welcome-intro">
      <div className="welcome-mark"><Icon name="layers" size={27} /></div>
      <h1>和你的 Agent 一起工作</h1>
      <p>选择一个项目，组建团队。所有成员都在你的电脑上运行，拥有独立的角色和会话。</p>
      <div className="welcome-actions"><button className={`button ${runtime.available.length ? "button-primary" : "button-quiet"}`} onClick={onCreate}><Icon name="plus" size={16} />创建第一个频道</button><button className={`button ${runtime.available.length ? "button-quiet" : "button-primary"}`} onClick={onInstall}><Icon name="terminal" size={16} />安装 Agent</button><button className="button button-quiet" onClick={onSettings}>运行时设置</button></div>
    </div>
    <div className="welcome-runtime-panel">
      <header><div><h2>本地 Agent</h2><p>{runtime.scanning ? "正在检测电脑上的 CLI…" : `已发现 ${runtime.available.length} 种运行时`}</p></div><button className="button button-quiet button-small" disabled={runtime.scanning} onClick={() => void runtime.rescan()}><Icon name="refresh" size={13} />重新检测</button></header>
      {runtime.error && <p className="form-error" role="alert">{runtime.error}</p>}
      {runtime.available.length ? <RuntimeList installations={runtime.available} /> : <div className="welcome-runtime-empty">{runtime.scanning ? <><span className="button-spinner" />搜索 CLI 安装路径</> : "先安装并登录 Codex、Claude Code、Pi 等任一支持的 CLI，再重新检测。"}</div>}
      {!!runtime.available.length && <p className="form-hint">使用 CLI 已有的登录配置。一个 CLI 也可以创建多个独立角色。</p>}
    </div>
  </section>;
}
