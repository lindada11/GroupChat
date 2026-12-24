import { useEffect, useRef, useState } from "react";
import { api, errorText, installationDetail, type Installation } from "../workspace-api";
import { AgentIcon } from "./AgentIcon";
import { Icon } from "./Icon";

interface InstallJob {
  backend: string;
  status: string;
  message: string;
  log: string;
  error: string;
}

interface Installer {
  backend: string;
  display_name: string;
  docs_url: string;
  source_url: string;
  command: string;
  login_command: string;
  login_hint: string;
  auto_supported: boolean;
  support_error: string;
  installation: Installation | null;
  job: InstallJob | null;
}

interface InstallerSnapshot { installers: Installer[]; scanning: boolean }

const activeStatuses = new Set(["queued", "checking", "downloading", "installing", "verifying"]);
const installedStatuses = new Set(["available", "authentication_required", "dependency_unavailable"]);
const isInstalled = (row: Installer) => !!row.installation?.executable && installedStatuses.has(row.installation.status);
const isActive = (row: Installer) => activeStatuses.has(row.job?.status || "");
const statusLabel = (item: Installer) => {
  if (isActive(item)) return item.job!.message;
  if (isInstalled(item) && item.installation?.status === "authentication_required") return "已安装 · 待登录";
  if (isInstalled(item) && item.installation?.status === "dependency_unavailable") return "已安装 · 服务未就绪";
  if (isInstalled(item)) return "已安装";
  if (item.job?.status === "failed") return "安装失败";
  if (item.job?.status === "cancelled") return "已取消";
  return item.installation?.status === "error" ? "检测失败" : "未安装";
};

export function AgentInstallPage({ onSettings, onCreate }: { onSettings: () => void; onCreate: () => void }) {
  const [snapshot, setSnapshot] = useState<InstallerSnapshot | null>(null);
  const [pending, setPending] = useState<string[]>([]);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [loadError, setLoadError] = useState("");
  const requestId = useRef(0);
  const mounted = useRef(true);

  const refresh = async () => {
    const id = ++requestId.current;
    try {
      const next = await api<InstallerSnapshot>("/agent-installers");
      if (mounted.current && id === requestId.current) { setSnapshot(next); setLoadError(""); }
    } catch (reason) {
      if (mounted.current && id === requestId.current) setLoadError(errorText(reason));
    }
  };
  useEffect(() => {
    mounted.current = true;
    void refresh();
    const timer = window.setInterval(() => void refresh(), 1500);
    return () => { mounted.current = false; window.clearInterval(timer); };
  }, []);
  const changeJob = async (backend: string, action: "install" | "cancel") => {
    setPending(current => [...current, backend]); setError("");
    try {
      const job = await api<InstallJob>(`/agent-installers/${encodeURIComponent(backend)}/${action}`, "POST", { confirm: true });
      if (mounted.current) {
        ++requestId.current;
        setSnapshot(current => current ? { ...current, installers: current.installers.map(item => item.backend === backend ? { ...item, job } : item) } : current);
        await refresh();
      }
    } catch (reason) { if (mounted.current) setError(errorText(reason)); }
    finally { if (mounted.current) setPending(current => current.filter(name => name !== backend)); }
  };
  const rescan = async () => {
    setRefreshing(true); setError("");
    try { await api("/agent-installations/rescan", "POST"); await refresh(); }
    catch (reason) { if (mounted.current) setError(errorText(reason)); }
    finally { if (mounted.current) setRefreshing(false); }
  };

  const rows = snapshot?.installers || [];
  const installed = rows.filter(isInstalled).length;
  const active = rows.filter(isActive).length;
  return <section className="page-view agent-install-view">
    <header className="page-header install-page-header"><div><h1>安装 Agent</h1><p>安装到运行 GroupChat 的电脑。点击安装后，系统会执行该 Agent 的官方安装程序并重新检测。</p></div><div className="install-page-actions"><button className="button button-quiet" disabled={refreshing || snapshot?.scanning} onClick={() => void rescan()}><Icon name="refresh" size={15} />{refreshing || snapshot?.scanning ? "检测中…" : "重新检测"}</button><button className="button button-primary" onClick={onCreate} disabled={!installed}><Icon name="plus" size={15} />新建频道</button></div></header>
    <div className="install-summary"><span><strong>{installed}</strong> / {rows.length || 7} 个 Agent 已安装</span>{active > 0 && <span className="install-active-count"><span className="button-spinner" />{active} 个安装任务</span>}<button className="quick-link" onClick={onSettings}>自定义 CLI 路径与账号设置</button></div>
    {(error || loadError) && <div className="form-error" role="alert">{error || loadError}</div>}
    {!snapshot && !loadError && <div className="install-empty" role="status"><span className="button-spinner" /> 正在读取安装信息…</div>}
    <div className="agent-install-grid">
      {rows.map(item => <InstallerCard key={item.backend} item={item} pending={pending.includes(item.backend)} scanning={refreshing || !!snapshot?.scanning} onAction={action => void changeJob(item.backend, action)} />)}
    </div>
    <p className="install-footnote">支持 macOS、Linux 和 Windows（含 WSL）。安装完成后，按照对应 CLI 的提示完成登录或模型配置。</p>
  </section>;
}

function InstallerCard({ item, pending, scanning, onAction }: { item: Installer; pending: boolean; scanning: boolean; onAction: (action: "install" | "cancel") => void }) {
  const installed = isInstalled(item);
  const active = isActive(item);
  const job = item.job;
  const status = statusLabel(item);
  return <article className={`agent-install-card ${installed ? "is-installed" : ""} ${active ? "is-installing" : ""}`}>
    <header className="agent-install-card-head"><div className="install-agent-icon"><AgentIcon backend={item.backend} name={item.display_name} size={32} /></div><div className="install-agent-title"><h2>{item.display_name}</h2><span className={`install-status ${installed ? "is-ready" : job?.status === "failed" ? "is-error" : ""}`}>{active && <span className="button-spinner" />}{status}</span></div>
      {active ? <button className="button button-quiet button-small" disabled={pending} onClick={() => onAction("cancel")}>取消</button> : installed ? <span className="install-check"><Icon name="check" size={18} /></span> : <button className="button button-primary button-small" disabled={pending || scanning || !item.auto_supported} onClick={() => onAction("install")}><Icon name="terminal" size={14} />{pending ? "提交中…" : job?.status === "failed" ? "重试安装" : "安装"}</button>}
    </header>
    {installed && <div className="install-version"><span>{item.installation?.version ? `v${item.installation.version}` : "本地 CLI"}</span><code title={item.installation?.executable}>{item.installation?.executable}</code></div>}
    {!item.auto_supported && !installed && <p className="install-note">{item.support_error}</p>}
    {item.installation?.detail && item.installation.status !== "available" && item.installation.status !== "missing" && !active && <p className="install-note">{installationDetail(item.installation.detail)}</p>}
    <div className="install-source"><span>安装来源</span><a href={item.docs_url} target="_blank" rel="noreferrer" title={item.source_url}>官方文档 <Icon name="chevronRight" size={12} /></a></div>
    {job && <div className="install-job" role={job.error ? "alert" : "status"}><span>{job.message}</span>{job.error && <p className="install-job-error">{job.error}</p>}{job.log && <details className="install-log" open={active || undefined}><summary>安装日志</summary><pre>{job.log}</pre></details>}</div>}
    <details className="install-instructions"><summary>{installed ? "登录与运行" : "安装命令 / 登录方式"}</summary>
      {!installed && <><p className="install-note">终端手动安装命令</p><pre>{item.command}</pre></>}
      <p className="install-note">安装后，在终端运行</p><pre>{item.login_command}</pre><p className="install-note">{item.login_hint}</p>
    </details>
  </article>;
}
