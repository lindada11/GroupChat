import { useEffect, useState } from "react";
import { api, errorText } from "../../workspace-api";
import { Modal } from "../Modal/Modal";
import { confirmAction } from "../../feedback";
import { useGuardedClose } from "../../overlay";

const encodePath = (value: string) => value.split("/").map(encodeURIComponent).join("/");

export function FileEditor({ channelId, fileId, onClose, onSaved }: { channelId: string; fileId: string; onClose: () => void; onSaved: () => void }) {
  const [content, setContent] = useState("");
  const [original, setOriginal] = useState("");
  const [revision, setRevision] = useState("");
  const [busy, setBusy] = useState(true);
  const [ready, setReady] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [error, setError] = useState("");
  const requestClose = useGuardedClose(onClose, async () => content === original || await confirmAction({ title: "放弃未保存的修改？", description: "关闭后这次编辑的内容不会保留。", confirmLabel: "放弃修改", danger: true }));
  const load = async () => { setBusy(true); setError(""); try { const result = await api(`/channels/${channelId}/file-content?file_id=${encodeURIComponent(fileId)}`); setContent(result.content); setOriginal(result.content); setRevision(result.revision); setReady(true); setConflict(false); } catch (error) { setError(errorText(error)); } finally { setBusy(false); } };
  useEffect(() => { void load(); }, [channelId, fileId]);
  const save = async () => { setBusy(true); setError(""); try { const response = await fetch(`/api/channels/${channelId}/files/${encodePath(fileId)}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ content, base_revision: revision }) }); const result = await response.json().catch(() => ({})); if (response.status === 409) { setConflict(true); throw new Error("文件已被其他人修改。请重新加载最新内容后再编辑。"); } if (!response.ok) throw new Error(result.detail || "保存失败"); setOriginal(content); setRevision(result.revision || revision); onSaved(); onClose(); } catch (error) { setError(errorText(error)); } finally { setBusy(false); } };
  return <Modal title={fileId} eyebrow="群文件" onClose={requestClose} className="file-editor-modal" footer={<><button className="button button-quiet" onClick={() => void requestClose()}>关闭</button>{conflict && <button className="button button-quiet" disabled={busy} onClick={() => { void confirmAction({ title: "重新加载最新内容？", description: "当前未保存的修改会被覆盖。", confirmLabel: "重新加载", danger: true }).then(approved => { if (approved) void load(); }); }}>重新加载</button>}<button className="button button-primary" disabled={busy || !ready || conflict || content === original} onClick={() => void save()}>{busy ? "处理中…" : "保存文件"}</button></>}><div className="form-stack">{error && <div className="form-error" role="alert">{error}</div>}<textarea aria-label={`${fileId} 内容`} className="form-input form-textarea is-mono file-editor-input" value={content} onChange={event => setContent(event.target.value)} disabled={busy || !ready} spellCheck={false} onKeyDown={event => { if ((event.metaKey || event.ctrlKey) && event.key === "s") { event.preventDefault(); if (!busy && ready && !conflict && content !== original) void save(); } }} /></div></Modal>;
}
