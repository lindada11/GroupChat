import { useEffect, useRef, useState } from "react";
import { useChat } from "../../stores/chat";
import { FileEditor } from "./FileEditor";
import { Icon } from "../Icon";
import { canPreview, FilePreview } from "./FilePreview";

interface GFile {
  id: string;
  name: string;
  size: number;
  mime: string;
  uploaded_by: string;
  created_at: number;
}

const base = "/api";

export function GroupFiles() {
  const { activeChannel, filesVersion } = useChat();
  const [files, setFiles] = useState<GFile[]>([]);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [preview, setPreview] = useState<GFile | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const load = async () => {
    const requestChannel = activeChannel;
    if (!requestChannel) {
      setFiles([]);
      return;
    }
    try {
      const response = await fetch(`${base}/channels/${requestChannel}/files`);
      const json = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(json.detail || `读取群文件失败 (${response.status})`);
      // A previous channel request can finish after the user has switched
      // channels. Never let that stale response repaint the new channel's
      // file list.
      if (useChat.getState().activeChannel !== requestChannel) return;
      setFiles(json.files || []);
      setError("");
    } catch (reason) {
      if (useChat.getState().activeChannel !== requestChannel) return;
      setError(reason instanceof Error ? reason.message : "读取群文件失败");
    }
  };

  useEffect(() => {
    // Clear the old channel immediately; the scoped request below will fill
    // this list when the new channel's directory has been read.
    setFiles([]);
    setError("");
    void load();
  }, [activeChannel, filesVersion]);

  useEffect(() => { setEditing(null); setPreview(null); }, [activeChannel]);

  const upload = async (file: File) => {
    if (!activeChannel) return;
    setUploading(true);
    setError("");
    const form = new FormData();
    form.append("file", file);
    try {
      const response = await fetch(`${base}/channels/${activeChannel}/files`, { method: "POST", body: form });
      const json = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(json.detail || `上传失败 (${response.status})`);
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "上传失败，请重试");
    } finally {
      setUploading(false);
      if (inputRef.current) inputRef.current.value = "";
    }
  };

  return (
    <section className="files-section">
      <div className="section-toolbar">
        <div className="section-title">
          <span className="section-icon"><Icon name="folder" size={14} /></span>
          <span>群文件</span>
          <span className="section-badge">{files.length}</span>
        </div>
        <button type="button" className="section-action" onClick={() => inputRef.current?.click()} title="上传文件" aria-label="上传文件">
          <Icon name="plus" size={14} />
        </button>
      </div>
      <input
        ref={inputRef}
        className="visually-hidden"
        type="file"
        onChange={(event) => {
          const file = event.target.files?.[0];
          if (file) upload(file);
        }}
      />
      <button type="button" className="upload-button" onClick={() => inputRef.current?.click()} disabled={uploading}>
        <Icon name="folder" size={14} />
        {uploading ? "上传中…" : "上传文件"}
      </button>
      {error && <div className="file-error" role="alert">{error}</div>}
      <div className="file-list">
        {files.length === 0 && <div className="section-empty">这个频道还没有文件。</div>}
        {files.map((file) => (
          <div key={file.id} className="file-row"><a
            key={file.id}
            href={`${base}/channels/${activeChannel}/files/${encodeURIComponent(file.id)}`}
            className="file-item"
            download={file.name}
            title={`下载 ${file.name}`}
            aria-label={`下载 ${file.name}`}
          >
            <span className="file-icon"><Icon name="file" size={14} /></span>
            <span className="file-copy">
              <strong>{file.name}</strong>
              <small>{fmtSize(file.size)} · {new Date(file.created_at * 1000).toLocaleDateString()}</small>
            </span>
            <span className="file-download-label">下载</span>
          </a>{canPreview(file) && <button type="button" className="file-edit-button" onClick={() => setPreview(file)} aria-label={`预览 ${file.name}`}>预览</button>}
            <button type="button" className="file-edit-button" onClick={() => setEditing(file.id)} aria-label={`编辑 ${file.name}`} title="查看 / 编辑文本文件">编辑</button></div>
        ))}
      </div>
      {editing && activeChannel && <FileEditor channelId={activeChannel} fileId={editing} onClose={() => setEditing(null)} onSaved={() => void load()} />}
      {preview && activeChannel && <FilePreview key={preview.id} channelId={activeChannel} file={preview} onClose={() => setPreview(null)} />}
    </section>
  );
}

function fmtSize(size: number): string {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / 1024 / 1024).toFixed(1)} MB`;
}
