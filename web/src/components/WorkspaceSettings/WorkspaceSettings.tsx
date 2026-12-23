import { useEffect, useState } from "react";
import { api, BACKENDS, errorText, installationDetail, installationLabel, INSTALLATION_STATUS, type HarnessAccount, type Installation } from "../../workspace-api";
import { AgentIcon } from "../AgentIcon";
interface Settings { default_preparer_id: string; extra_cli_dirs: string[]; projects_dir: string; jiuwenswarm_gateway_url: string; cli_overrides?: Record<string, string[]>; }

export function WorkspaceSettings({ onInstall }: { onInstall: () => void }) {
  const [installations, setInstallations] = useState<Installation[]>([]);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [dirs, setDirs] = useState("");
  const [overrides, setOverrides] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  const [accounts, setAccounts] = useState<HarnessAccount[]>([]);
  const [accountBusy, setAccountBusy] = useState(false);
  const [accountError, setAccountError] = useState("");
  const load = async () => {
    const [registry, value] = await Promise.all([api("/agent-installations"), api<Settings>("/settings")]);
    setInstallations(registry.installations || []); setSettings(value); setDirs((value.extra_cli_dirs || []).join("\n"));
    setOverrides(Object.fromEntries(BACKENDS.map(backend => [backend, (value.cli_overrides?.[backend] || []).join("\n")])));
    if (registry.scanning) setBusy("scan");
    else setBusy("");
  };
  const loadAccounts = async () => {
    setAccountBusy(true); setAccountError("");
    try {
      const data = await api<{ accounts: HarnessAccount[] }>("/harness-accounts");
      setAccounts(data.accounts || []);
    } catch (error) {
      setAccountError(errorText(error));
    } finally {
      setAccountBusy(false);
    }
  };
  useEffect(() => { void load().then(() => void loadAccounts()).catch(error => setError(errorText(error))); }, []);
  useEffect(() => {
    if (busy !== "scan") return;
    const timer = setInterval(() => { void api("/agent-installations").then(registry => { setInstallations(registry.installations || []); if (!registry.scanning) { setBusy(""); void loadAccounts(); } }).catch(error => { setError(errorText(error)); setBusy(""); }); }, 1500);
    return () => clearInterval(timer);
  }, [busy]);
  const action = async (key: string, work: () => Promise<void>) => { setBusy(key); setError(""); setSaved(false); try { await work(); } catch (error) { setError(errorText(error)); if (key === "scan") setBusy(""); } finally { if (key !== "scan") setBusy(""); } };
  return <section className="settings-card workspace-runtime-settings">
    <div className="settings-card-header"><div><h2>本地运行时</h2><p>已发现 {installations.filter(item => item.status === "available").length} 种 CLI，使用各自的登录配置。</p></div><div className="inline-actions"><button className="button button-quiet button-small" disabled={!!busy} onClick={() => void action("scan", async () => { const data = await api("/agent-installations/rescan", "POST"); setInstallations(data.installations || []); if (!data.scanning) { setBusy(""); await loadAccounts(); } })}>{busy === "scan" ? "检测中…" : "重新检测"}</button><button className="button button-primary button-small" onClick={onInstall}>安装 Agent</button></div></div>
    {error && <div className="form-error" role="alert">{error}</div>}
    <div className="installation-list">{installations.filter(item => item.status === "available").map(item => <InstallationRow key={item.id} item={item} />)}{!installations.some(item => item.status === "available") && <p className="form-hint">{busy === "scan" ? "正在检测本地 CLI…" : "尚未发现可用 CLI。可添加搜索目录或手动指定执行参数。"}</p>}</div>
    {installations.some(item => item.status !== "available") && <details className="cli-overrides"><summary>其他运行时 · {installations.filter(item => item.status !== "available").length}</summary><div className="installation-list">{installations.filter(item => item.status !== "available").map(item => <InstallationRow key={item.id} item={item} />)}</div></details>}
    <HarnessAccounts accounts={accounts} busy={accountBusy} error={accountError} onRefresh={() => void loadAccounts()} />
    {settings && <details className="cli-overrides"><summary>高级运行时配置</summary><div className="form-stack"><label className="form-field"><span className="form-label">默认筹备 Agent</span><select className="form-input" value={settings.default_preparer_id || ""} onChange={event => setSettings({ ...settings, default_preparer_id: event.target.value })}><option value="">自动选择</option>{settings.default_preparer_id && !installations.some(item => item.id === settings.default_preparer_id) && <option value={settings.default_preparer_id}>{settings.default_preparer_id} · 未检测到</option>}{installations.map(item => <option key={item.id} value={item.id}>{installationLabel(item)}</option>)}</select></label>
    <label className="form-field"><span className="form-label">新项目保存目录</span><input className="form-input is-mono" value={settings.projects_dir || ""} onChange={event => setSettings({ ...settings, projects_dir: event.target.value })} /></label>
    <label className="form-field"><span className="form-label">额外 CLI 搜索目录（每行一个）</span><textarea rows={2} className="form-input form-textarea is-mono" value={dirs} onChange={event => setDirs(event.target.value)} /></label>
    <label className="form-field"><span className="form-label">JiuwenSwarm Gateway URL</span><input className="form-input is-mono" value={settings.jiuwenswarm_gateway_url || ""} onChange={event => setSettings({ ...settings, jiuwenswarm_gateway_url: event.target.value })} placeholder="ws://127.0.0.1:19001/acp" /></label>
    <div className="inline-actions"><button className="button button-primary" disabled={!!busy} onClick={() => void action("save", async () => { const { cli_overrides, ...body } = settings; await api("/settings", "PUT", { ...body, extra_cli_dirs: dirs.split("\n").map(item => item.trim()).filter(Boolean) }); setSaved(true); })}>{busy === "save" ? "保存中…" : "保存设置"}</button>{saved && <span className="form-hint" role="status">已保存</span>}</div>
    <details className="cli-overrides"><summary>手动指定 CLI 命令</summary><p className="form-hint">每行一个参数；首行为可执行文件的完整路径。清空后恢复自动检测。</p>{BACKENDS.map(backend => <div key={backend} className="override-row"><label className="form-field"><span className="form-label">{backend}</span><textarea className="form-input form-textarea is-mono" rows={2} value={overrides[backend] || ""} onChange={event => setOverrides({ ...overrides, [backend]: event.target.value })} placeholder={"/path/to/cli\n--argument"} /></label><button className="button button-quiet button-small" disabled={!!busy} onClick={() => void action(backend, async () => { await api(`/agent-installations/${backend}`, "PUT", { argv: (overrides[backend] || "").split("\n").map(item => item.trim()).filter(Boolean) }); await load(); })}>应用</button></div>)}</details>
    </div></details>}
  </section>;
}

function InstallationRow({ item }: { item: Installation }) {
  return <div className="installation-row"><span className="runtime-choice-icon"><AgentIcon backend={item.backend} name={item.display_name} size={20} /></span><div><strong>{item.display_name}</strong><span className={`installation-status ${item.status === "available" ? "is-ready" : ""}`}>{INSTALLATION_STATUS[item.status] || item.status}</span>{item.executable && <small className="is-mono">{item.executable}{item.version ? ` · ${item.version}` : ""}</small>}{item.detail && <p>{installationDetail(item.detail)}</p>}</div></div>;
}

function HarnessAccounts({ accounts, busy, error, onRefresh }: { accounts: HarnessAccount[]; busy: boolean; error: string; onRefresh: () => void }) {
  return <section className="harness-accounts">
    <div className="harness-accounts-head"><div><span className="eyebrow">账号与额度</span><h3>套餐 / 配额详情</h3><p>只读取 Codex 与 Antigravity CLI 暴露的登录和额度信息，不读取密钥。</p></div><button className="button button-quiet button-small" disabled={busy} onClick={onRefresh}>{busy ? "读取中…" : "刷新"}</button></div>
    {error && <div className="form-error" role="alert">{error}</div>}
    <div className="harness-account-grid">{accounts.map(account => <HarnessAccountCard key={account.backend} account={account} />)}{!accounts.length && !busy && <p className="form-hint">暂无 Codex / Antigravity 账号快照。</p>}</div>
  </section>;
}

function HarnessAccountCard({ account }: { account: HarnessAccount }) {
  const status = account.status === "authenticated" ? "已连接" : account.status === "not_authenticated" ? "未登录" : account.status === "unavailable" ? "未安装" : "未确认";
  return <article className={`harness-account-card is-${account.status}`}>
    <div className="harness-account-card-head"><span className={`harness-account-mark ${account.backend}`}><AgentIcon backend={account.backend} name={account.display_name} size={18} /></span><div><strong>{account.display_name}</strong><span className="installation-status">{status}</span></div></div>
    <div className="harness-account-meta"><span>认证方式</span><strong>{account.auth_mode || "—"}</strong></div>
    <div className="harness-account-plan"><span>套餐 / 计费</span><strong>{account.plan.label}</strong><small>{account.plan.detail}</small></div>
    {!!account.quota.length ? <div className="harness-quota-list">{account.quota.map((bucket, index) => <QuotaBucket key={`${bucket.group}-${bucket.name}-${index}`} bucket={bucket} />)}</div> : <p className="harness-account-note">{account.message || "当前 CLI 没有返回可显示的额度数据。"}</p>}
    {account.message && !!account.quota.length && <p className="harness-account-note">{account.message}</p>}
  </article>;
}

function QuotaBucket({ bucket }: { bucket: HarnessAccount["quota"][number] }) {
  const percent = bucket.remaining_percent === null ? null : Math.max(0, Math.min(100, bucket.remaining_percent));
  return <div className="harness-quota"><div className="harness-quota-label"><span>{bucket.group} · {bucket.name}</span><strong>{percent === null ? "—" : `${percent}% 剩余`}</strong></div><div className="harness-quota-track"><span style={{ width: `${percent ?? 0}%` }} /></div><small>{bucket.reset_at ? `刷新：${formatReset(bucket.reset_at)}` : bucket.description}</small></div>;
}

function formatReset(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
}
