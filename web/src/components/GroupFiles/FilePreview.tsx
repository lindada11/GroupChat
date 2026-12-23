import { useEffect, useState } from "react";
import { api, errorText } from "../../workspace-api";
import { Modal } from "../Modal/Modal";
import { MessageContent } from "../MessageContent";

export interface GroupFileEntry {
  id: string;
  name: string;
}

export function canPreview(file: GroupFileEntry) {
  return /\.(?:html?|md|markdown)$/i.test(file.name);
}

export function encodeFilePath(fileId: string): string {
  return fileId.split("/").map(encodeURIComponent).join("/");
}

export function FilePreview({ channelId, file, onClose }: { channelId: string; file: GroupFileEntry; onClose: () => void }) {
  const [content, setContent] = useState<string | null>(null);
  const [error, setError] = useState("");
  const html = /\.html?$/i.test(file.name);
  const channelPath = `/channels/${channelId}`;
  useEffect(() => {
    if (html) return;
    let active = true;
    void api<{ content: string }>(`${channelPath}/file-content?file_id=${encodeURIComponent(file.id)}`)
      .then(data => { if (active) setContent(data.content); })
      .catch(reason => { if (active) setError(errorText(reason)); });
    return () => { active = false; };
  }, [channelPath, file.id, html]);

  return <Modal title={file.name} eyebrow="群文件" onClose={onClose} className="report-preview-modal"
    footer={<a className="button button-quiet" href={`/api${channelPath}/files/${encodeFilePath(file.id)}`} download={file.name.split("/").pop() || file.name}>下载</a>}>
    {html ? <iframe className="report-preview-frame" title={file.name} sandbox="" src={`/api${channelPath}/report-preview?file_id=${encodeURIComponent(file.id)}`} />
      : error ? <p className="form-error" role="alert">{error}</p>
      : content === null ? <p role="status">正在加载…</p> : <MessageContent text={content} />}
  </Modal>;
}
