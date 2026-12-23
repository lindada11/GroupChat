import { useEffect, useMemo, useRef, useState } from "react";
import { useChat } from "../../stores/chat";
import { FileEditor } from "./FileEditor";
import { Icon } from "../Icon";
import { canPreview, encodeFilePath, FilePreview } from "./FilePreview";
import { confirmAction } from "../../feedback";

interface GFile {
  id: string;
  name: string;
  folder?: string;
  size: number;
  mime: string;
  uploaded_by: string;
  created_at: number;
}

const base = "/api";

const CATEGORY_HINTS: Record<string, string> = {
  plans: "计划与分工",
  research: "调研资料",
  design: "设计方案",
  reports: "成果报告",
  attachments: "附件素材",
};

function folderTitle(folder: string): string {
  if (!folder) return "根目录（未分类）";
  return CATEGORY_HINTS[folder] ? `${folder} · ${CATEGORY_HINTS[folder]}` : folder;
}

function fileBasename(name: string): string {
  const idx = name.lastIndexOf("/");
  return idx >= 0 ? name.slice(idx + 1) : name;
}

export function GroupFiles() {
  const { activeChannel, filesVersion } = useChat();
  const [files, setFiles] = useState<GFile[]>([]);
  const [folders, setFolders] = useState<string[]>([]);
  const [categories, setCategories] = useState<Record<string, string>>({});
  const [uploadFolder, setUploadFolder] = useState("");
  const [creatingFolder, setCreatingFolder] = useState(false);
  const [newFolderName, setNewFolderName] = useState("");
  const [renamingFolder, setRenamingFolder] = useState<string | null>(null);
  const [renameFolderValue, setRenameFolderValue] = useState("");
  const [deletingFolder, setDeletingFolder] = useState<string | null>(null);
  const [movingFile, setMovingFile] = useState<string | null>(null);
  const [renamingFile, setRenamingFile] = useState<string | null>(null);
  const [renameFileValue, setRenameFileValue] = useState("");
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const [uploading, setUploading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [preview, setPreview] = useState<GFile | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const load = async () => {
    const requestChannel = activeChannel;
    if (!requestChannel) {
      setFiles([]);
      setFolders([]);
      return;
    }
    try {
      const response = await fetch(`${base}/channels/${requestChannel}/files`);
      const json = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(json.detail || `读取群文件失败 (${response.status})`);
      if (useChat.getState().activeChannel !== requestChannel) return;
      const loadedFolders: string[] = json.folders || [];
      setFiles(json.files || []);
      setFolders(loadedFolders);
      setCategories(json.categories || {});
      setUploadFolder((current) => {
        if (current && loadedFolders.includes(current)) return current;
        return loadedFolders[0] || "";
      });
      setError("");
    } catch (reason) {
      if (useChat.getState().activeChannel !== requestChannel) return;
      setError(reason instanceof Error ? reason.message : "读取群文件失败");
    }
  };

  useEffect(() => {
    setFiles([]);
    setFolders([]);
    setError("");
    setMovingFile(null);
    setRenamingFile(null);
    setRenamingFolder(null);
    setDeletingFolder(null);
    setCreatingFolder(false);
    setNewFolderName("");
    void load();
  }, [activeChannel, filesVersion]);

  useEffect(() => { setEditing(null); setPreview(null); }, [activeChannel]);

  const allFolders = useMemo(() => {
    const set = new Set<string>(folders);
    for (const file of files) {
      if (file.folder) set.add(file.folder);
    }
    return Array.from(set).filter(Boolean).sort((a, b) => a.localeCompare(b));
  }, [folders, files]);

  const grouped = useMemo(() => {
    const map = new Map<string, GFile[]>();
    for (const folder of allFolders) map.set(folder, []);
    for (const file of files) {
      const key = file.folder || "";
      if (!map.has(key)) map.set(key, []);
      map.get(key)!.push(file);
    }
    const result: { folder: string; items: GFile[] }[] = [];
    for (const folder of allFolders) {
      result.push({ folder, items: map.get(folder) || [] });
    }
    const rootItems = map.get("") || [];
    if (rootItems.length > 0) {
      result.push({ folder: "", items: rootItems });
    }
    return result;
  }, [allFolders, files]);

  const upload = async (file: File, targetFolder = uploadFolder) => {
    if (!activeChannel) return;
    setUploading(true);
    setError("");
    const form = new FormData();
    form.append("file", file);
    if (targetFolder) form.append("folder", targetFolder);
    try {
      const response = await fetch(`${base}/channels/${activeChannel}/files`, { method: "POST", body: form });
      const json = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(json.detail || `上传失败 (${response.status})`);
      setCollapsed((prev) => ({ ...prev, [targetFolder]: false }));
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "上传失败，请重试");
    } finally {
      setUploading(false);
      if (inputRef.current) inputRef.current.value = "";
    }
  };

  const createFolder = async () => {
    const name = newFolderName.trim().replace(/^\/+|\/+$/g, "");
    if (!activeChannel || !name) return;
    setBusy(true);
    setError("");
    try {
      const response = await fetch(`${base}/channels/${activeChannel}/file-folders`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ folder: name }),
      });
      const json = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(json.detail || `新建目录失败 (${response.status})`);
      const created = json.folder || name;
      setUploadFolder(created);
      setCollapsed((prev) => ({ ...prev, [created]: false }));
      setNewFolderName("");
      setCreatingFolder(false);
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "新建目录失败");
    } finally {
      setBusy(false);
    }
  };

  const submitRenameFolder = async (oldFolder: string) => {
    const nextName = renameFolderValue.trim().replace(/^\/+|\/+$/g, "");
    if (!activeChannel || !nextName) return;
    if (nextName === oldFolder) {
      setRenamingFolder(null);
      return;
    }
    setBusy(true);
    setError("");
    try {
      const response = await fetch(`${base}/channels/${activeChannel}/file-folders/rename`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ old_folder: oldFolder, new_folder: nextName }),
      });
      const json = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(json.detail || `重命名目录失败 (${response.status})`);
      if (uploadFolder === oldFolder) setUploadFolder(json.folder || nextName);
      setRenamingFolder(null);
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "重命名目录失败");
    } finally {
      setBusy(false);
    }
  };

  const submitDeleteFolder = async (folder: string, mode: "empty" | "move_to_root" | "delete_all") => {
    if (!activeChannel) return;
    if (mode === "delete_all") {
      const ok = await confirmAction({
        title: `删除目录「${folder}」及其中全部文件？`,
        description: "该目录下的所有文件都会被永久删除，无法恢复。",
        confirmLabel: "确认删除",
        danger: true,
      });
      if (!ok) return;
    }
    setBusy(true);
    setError("");
    try {
      const response = await fetch(`${base}/channels/${activeChannel}/file-folders/delete`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ folder, mode }),
      });
      const json = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(json.detail || `删除目录失败 (${response.status})`);
      setDeletingFolder(null);
      if (uploadFolder === folder) setUploadFolder("");
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "删除目录失败");
    } finally {
      setBusy(false);
    }
  };

  const requestDeleteFolder = async (folder: string, hasContent: boolean) => {
    setRenamingFolder(null);
    if (!hasContent) {
      const ok = await confirmAction({
        title: `删除空目录「${folder}」？`,
        description: "删除后可随时重新创建。",
        confirmLabel: "删除目录",
        danger: true,
      });
      if (ok) await submitDeleteFolder(folder, "empty");
      return;
    }
    setDeletingFolder((current) => (current === folder ? null : folder));
  };

  const moveFile = async (fileId: string, targetFolder: string) => {
    if (!activeChannel) return;
    setBusy(true);
    setError("");
    try {
      const response = await fetch(`${base}/channels/${activeChannel}/file-move`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ file_id: fileId, folder: targetFolder }),
      });
      const json = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(json.detail || `移动失败 (${response.status})`);
      setMovingFile(null);
      setCollapsed((prev) => ({ ...prev, [targetFolder]: false }));
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "移动文件失败");
    } finally {
      setBusy(false);
    }
  };

  const submitRenameFile = async (fileId: string, currentBasename: string) => {
    const nextName = renameFileValue.trim();
    if (!activeChannel || !nextName) return;
    if (nextName === currentBasename) {
      setRenamingFile(null);
      return;
    }
    setBusy(true);
    setError("");
    try {
      const response = await fetch(`${base}/channels/${activeChannel}/file-rename`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ file_id: fileId, new_name: nextName }),
      });
      const json = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(json.detail || `重命名失败 (${response.status})`);
      setRenamingFile(null);
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "重命名文件失败");
    } finally {
      setBusy(false);
    }
  };

  const deleteFile = async (file: GFile) => {
    if (!activeChannel) return;
    const ok = await confirmAction({
      title: `删除群文件「${file.name}」？`,
      description: "删除后无法恢复。",
      confirmLabel: "删除",
      danger: true,
    });
    if (!ok) return;
    setBusy(true);
    setError("");
    try {
      const response = await fetch(`${base}/channels/${activeChannel}/files/${encodeFilePath(file.id)}`, {
        method: "DELETE",
      });
      const json = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(json.detail || `删除失败 (${response.status})`);
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "删除文件失败");
    } finally {
      setBusy(false);
    }
  };

  const isCollapsed = (folder: string, count: number) => {
    if (folder in collapsed) return collapsed[folder];
    return count === 0 && allFolders.length > 4;
  };

  const folderHasDescendants = (folder: string, directCount: number) =>
    directCount > 0 || allFolders.some((other) => other.startsWith(folder + "/"));

  return (
    <section className="files-section">
      <div className="section-toolbar">
        <div className="section-title">
          <span className="section-icon"><Icon name="folder" size={14} /></span>
          <span>群文件</span>
          <span className="section-badge">{files.length}</span>
        </div>
        <div className="files-toolbar-actions">
          <button
            type="button"
            className="section-action"
            onClick={() => setCreatingFolder((value) => !value)}
            title="新建目录"
            aria-label="新建目录"
          >
            <Icon name="folder" size={13} />
          </button>
          <button
            type="button"
            className="section-action"
            onClick={() => inputRef.current?.click()}
            title="上传文件"
            aria-label="上传文件"
          >
            <Icon name="plus" size={14} />
          </button>
        </div>
      </div>

      <input
        ref={inputRef}
        className="visually-hidden"
        type="file"
        onChange={(event) => {
          const file = event.target.files?.[0];
          if (file) void upload(file);
        }}
      />

      <div className="file-upload-bar">
        <select
          className="file-folder-select"
          aria-label="上传目标目录"
          value={uploadFolder}
          onChange={(event) => setUploadFolder(event.target.value)}
        >
          {allFolders.map((folder) => (
            <option key={folder} value={folder}>
              {folderTitle(folder)}
            </option>
          ))}
          <option value="">根目录（未分类）</option>
        </select>
        <button type="button" className="upload-button" onClick={() => inputRef.current?.click()} disabled={uploading}>
          <Icon name="plus" size={13} />
          {uploading ? "上传中…" : "上传"}
        </button>
      </div>

      {creatingFolder && (
        <div className="file-new-folder">
          <input
            type="text"
            className="file-folder-input"
            placeholder="新目录名，如 plans 或 reports/week1"
            aria-label="新目录名称"
            autoFocus
            value={newFolderName}
            onChange={(event) => setNewFolderName(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                void createFolder();
              }
              if (event.key === "Escape") setCreatingFolder(false);
            }}
          />
          <button type="button" className="file-edit-button" disabled={busy || !newFolderName.trim()} onClick={() => void createFolder()}>
            创建
          </button>
        </div>
      )}

      {error && <div className="file-error" role="alert">{error}</div>}

      <div className="file-list">
        {grouped.length === 0 && (
          <div className="file-empty-card">
            <p>这个频道还没有群文件目录。</p>
            <small>建群筹备时由 Agent 初始化目录，你和 Agent 也可以随时新建或调整目录结构。</small>
            <button type="button" className="button button-quiet button-small" onClick={() => setCreatingFolder(true)}>
              <Icon name="plus" size={13} />新建目录
            </button>
          </div>
        )}

        {grouped.map(({ folder, items }) => {
          const closed = isCollapsed(folder, items.length);
          const desc = categories[folder];
          const hasContent = folder ? folderHasDescendants(folder, items.length) : items.length > 0;
          return (
            <div key={folder || "__root__"} className={`file-group ${items.length === 0 ? "is-empty" : ""}`}>
              <div className="file-group-head-row">
                <button
                  type="button"
                  className="file-group-header"
                  aria-expanded={!closed}
                  title={desc || folderTitle(folder)}
                  onClick={() => setCollapsed((prev) => ({ ...prev, [folder]: !closed }))}
                >
                  <span className="file-group-chevron">
                    <Icon name={closed ? "chevronRight" : "chevronDown"} size={12} />
                  </span>
                  <span className="file-group-name">{folderTitle(folder)}</span>
                  <span className="file-group-count">{items.length}</span>
                </button>
                {folder && (
                  <div className="file-group-actions">
                    <button
                      type="button"
                      className="file-icon-action"
                      title="上传到此目录"
                      aria-label={`上传文件到 ${folder}`}
                      onClick={() => {
                        setUploadFolder(folder);
                        inputRef.current?.click();
                      }}
                    >
                      <Icon name="plus" size={12} />
                    </button>
                    <button
                      type="button"
                      className="file-icon-action"
                      title="重命名或调整目录路径"
                      aria-label={`重命名目录 ${folder}`}
                      onClick={() => {
                        setDeletingFolder(null);
                        if (renamingFolder === folder) {
                          setRenamingFolder(null);
                        } else {
                          setRenamingFolder(folder);
                          setRenameFolderValue(folder);
                        }
                      }}
                    >
                      <Icon name="edit" size={12} />
                    </button>
                    <button
                      type="button"
                      className="file-icon-action is-danger"
                      title="删除目录"
                      aria-label={`删除目录 ${folder}`}
                      onClick={() => void requestDeleteFolder(folder, hasContent)}
                    >
                      <Icon name="trash" size={12} />
                    </button>
                  </div>
                )}
              </div>

              {renamingFolder === folder && folder && (
                <div className="file-inline-editor">
                  <input
                    type="text"
                    className="file-folder-input"
                    aria-label={`重命名目录 ${folder}`}
                    autoFocus
                    value={renameFolderValue}
                    onChange={(event) => setRenameFolderValue(event.target.value)}
                    onKeyDown={(event) => {
                      if (event.key === "Enter") {
                        event.preventDefault();
                        void submitRenameFolder(folder);
                      }
                      if (event.key === "Escape") setRenamingFolder(null);
                    }}
                  />
                  <button type="button" className="file-edit-button" disabled={busy || !renameFolderValue.trim()} onClick={() => void submitRenameFolder(folder)}>
                    保存
                  </button>
                  <button type="button" className="file-edit-button" onClick={() => setRenamingFolder(null)}>
                    取消
                  </button>
                </div>
              )}

              {deletingFolder === folder && folder && (
                <div className="file-folder-delete-confirm" role="region" aria-label={`删除非空目录 ${folder}`}>
                  <span>目录内仍有文件或子目录，如何处理？</span>
                  <div className="file-folder-delete-actions">
                    <button type="button" className="file-edit-button" disabled={busy} onClick={() => void submitDeleteFolder(folder, "move_to_root")}>
                      文件移至根目录
                    </button>
                    <button type="button" className="file-edit-button is-danger" disabled={busy} onClick={() => void submitDeleteFolder(folder, "delete_all")}>
                      连同文件删除
                    </button>
                    <button type="button" className="file-edit-button" onClick={() => setDeletingFolder(null)}>
                      取消
                    </button>
                  </div>
                </div>
              )}

              {!closed && (
                <div className="file-group-items">
                  {items.length === 0 && (
                    <div className="file-group-empty">
                      <span>{desc || "暂无文件"}</span>
                      <button
                        type="button"
                        className="file-edit-button"
                        onClick={() => {
                          setUploadFolder(folder);
                          inputRef.current?.click();
                        }}
                      >
                        上传到此
                      </button>
                    </div>
                  )}
                  {items.map((file) => {
                    const basename = fileBasename(file.name);
                    const fileUrl = `${base}/channels/${activeChannel}/files/${encodeFilePath(file.id)}`;
                    return (
                      <div key={file.id} className="file-row-wrap">
                        <div className="file-row">
                          <a
                            href={fileUrl}
                            className="file-item"
                            download={basename}
                            title={`下载 ${file.name}`}
                            aria-label={`下载 ${file.name}`}
                          >
                            <span className="file-icon"><Icon name="file" size={14} /></span>
                            <span className="file-copy">
                              <strong>{basename}</strong>
                              <small>{fmtSize(file.size)} · {new Date(file.created_at * 1000).toLocaleDateString()}</small>
                            </span>
                            <span className="file-download-label">下载</span>
                          </a>
                          <div className="file-row-actions">
                            {canPreview(file) && (
                              <button type="button" className="file-edit-button" onClick={() => setPreview(file)} aria-label={`预览 ${file.name}`}>
                                预览
                              </button>
                            )}
                            <button
                              type="button"
                              className="file-edit-button"
                              onClick={() => setEditing(file.id)}
                              aria-label={`编辑 ${file.name}`}
                              title="查看 / 编辑文本文件"
                            >
                              编辑
                            </button>
                            <button
                              type="button"
                              className="file-edit-button"
                              onClick={() => {
                                setRenamingFile(null);
                                setMovingFile((current) => (current === file.id ? null : file.id));
                              }}
                              aria-label={`移动 ${file.name}`}
                              title="移动到其他目录"
                            >
                              移动
                            </button>
                            <button
                              type="button"
                              className="file-edit-button"
                              onClick={() => {
                                setMovingFile(null);
                                if (renamingFile === file.id) {
                                  setRenamingFile(null);
                                } else {
                                  setRenamingFile(file.id);
                                  setRenameFileValue(basename);
                                }
                              }}
                              aria-label={`重命名 ${file.name}`}
                              title="重命名文件"
                            >
                              改名
                            </button>
                            <button
                              type="button"
                              className="file-edit-button is-danger"
                              onClick={() => void deleteFile(file)}
                              aria-label={`删除 ${file.name}`}
                              title="删除文件"
                            >
                              删
                            </button>
                          </div>
                        </div>

                        {renamingFile === file.id && (
                          <div className="file-inline-editor">
                            <input
                              type="text"
                              className="file-folder-input"
                              aria-label={`重命名文件 ${file.name}`}
                              autoFocus
                              value={renameFileValue}
                              onChange={(event) => setRenameFileValue(event.target.value)}
                              onKeyDown={(event) => {
                                if (event.key === "Enter") {
                                  event.preventDefault();
                                  void submitRenameFile(file.id, basename);
                                }
                                if (event.key === "Escape") setRenamingFile(null);
                              }}
                            />
                            <button type="button" className="file-edit-button" disabled={busy || !renameFileValue.trim()} onClick={() => void submitRenameFile(file.id, basename)}>
                              保存
                            </button>
                            <button type="button" className="file-edit-button" onClick={() => setRenamingFile(null)}>
                              取消
                            </button>
                          </div>
                        )}

                        {movingFile === file.id && (
                          <div className="file-move-bar">
                            <span>移至：</span>
                            <select
                              aria-label={`移动 ${file.name} 到目录`}
                              defaultValue={file.folder || ""}
                              disabled={busy}
                              onChange={(event) => void moveFile(file.id, event.target.value)}
                            >
                              <option value="">根目录（未分类）</option>
                              {allFolders.map((target) => (
                                <option key={target} value={target}>
                                  {folderTitle(target)}
                                </option>
                              ))}
                            </select>
                            <button type="button" className="file-edit-button" onClick={() => setMovingFile(null)}>取消</button>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          );
        })}
      </div>

      {editing && activeChannel && (
        <FileEditor channelId={activeChannel} fileId={editing} onClose={() => setEditing(null)} onSaved={() => void load()} />
      )}
      {preview && activeChannel && (
        <FilePreview key={preview.id} channelId={activeChannel} file={preview} onClose={() => setPreview(null)} />
      )}
    </section>
  );
}

function fmtSize(size: number): string {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / 1024 / 1024).toFixed(1)} MB`;
}
