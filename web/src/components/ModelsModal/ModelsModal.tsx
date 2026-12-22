import { useEffect, useRef, useState } from "react";
import { useChat, type ModelEntry } from "../../stores/chat";
import { Icon } from "../Icon";
import { Modal } from "../Modal/Modal";
import { confirmAction } from "../../feedback";
import { useGuardedClose } from "../../overlay";
import { invalidateBackendModels } from "../../workspace-api";

const PROTOCOLS = [
  { key: "codex" as const, name: "OpenAI", mark: "O" },
  { key: "claude" as const, name: "Claude", mark: "C" },
  { key: "pi" as const, name: "Pi", mark: "π" },
  { key: "kimi" as const, name: "Kimi", mark: "K" },
];
type ModelBackend = typeof PROTOCOLS[number]["key"];

export function ModelsModal({ onClose }: { onClose: () => void }) {
  const { models, loadModels, createModel, updateModel, deleteModel } = useChat();
  const [protoKey, setProtoKey] = useState<ModelBackend>("codex");
  const [editing, setEditing] = useState<ModelEntry | null>(null);
  const [showForm, setShowForm] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState("");
  const discard = () => confirmAction({ title: "放弃未保存的模型修改？", description: "关闭后这次编辑的内容不会保留。", confirmLabel: "放弃修改", danger: true });
  const requestClose = useGuardedClose(onClose, async () => !dirty || await discard());
  const requestBack = async () => {
    if (dirty && !(await discard())) return;
    setShowForm(false); setEditing(null); setDirty(false);
  };

  useEffect(() => { void loadModels(); }, []);

  const proto = PROTOCOLS.find((item) => item.key === protoKey)!;
  const list = models.filter((model) => model.backend === protoKey);

  const startAdd = () => { setEditing(null); setShowForm(true); setError(""); };
  const startEdit = (model: ModelEntry) => { setEditing(model); setShowForm(true); setError(""); };

  return (
    <Modal
      title="模型目录"
      eyebrow="运行时配置"
      subtitle="配置 harness 使用的 API 模型，不代表厂商订阅套餐。"
      onClose={requestClose}
      className="models-modal"
    >
      {!showForm ? (
        <>
          <div className="protocol-tabs">
            {PROTOCOLS.map((item) => {
              const count = models.filter((model) => model.backend === item.key).length;
              return (
                <button key={item.key} className={`protocol-tab ${protoKey === item.key ? "is-active" : ""} protocol-${item.key}`} onClick={() => { setProtoKey(item.key); setError(""); }}>
                  <span className="protocol-mark">{item.mark}</span>
                  <span><strong>{item.name}</strong><small>{item.key}</small></span>
                  <em>{count}</em>
                </button>
              );
            })}
          </div>

          <div className="model-catalog">
            {list.length === 0 && (
              <div className="catalog-empty">
                <div className={`catalog-empty-mark protocol-${protoKey}`}>{proto.mark}</div>
                <strong>还没有 {proto.name} 模型</strong>
                <span>添加一个模型后，就可以在 Agent 配置中绑定它。</span>
              </div>
            )}
            {list.map((model) => (
              <div key={model.id} className="catalog-card">
                <div className={`catalog-mark protocol-${model.backend}`}>{proto.mark}</div>
                <div className="catalog-copy">
                  <strong>{model.id}</strong>
                  {model.label && model.label !== model.id && <span>{model.label}</span>}
                  <small>{model.base_url || "默认端点"}</small>
                  <small className={model.has_key ? "has-key" : "no-key"}>{model.has_key ? `密钥 ${model.api_key}` : "未设置密钥"}</small>
                </div>
                <div className="catalog-actions">
                  <button onClick={() => startEdit(model)} title="编辑"><Icon name="settings" size={13} /></button>
                  <button className="is-danger" onClick={() => { void confirmAction({ title: `删除模型 ${model.id}？`, description: "绑定它的 Agent 会改用 CLI 默认模型。", confirmLabel: "删除", danger: true }).then(async approved => { if (approved) { await deleteModel(model.id, model.backend); invalidateBackendModels(model.backend); } }); }} title="删除"><Icon name="trash" size={13} /></button>
                </div>
              </div>
            ))}
          </div>

          <button className="add-model-button" onClick={startAdd}><Icon name="plus" size={14} /> 添加 {proto.name} 模型</button>
        </>
      ) : (
        <ModelForm
          proto={proto}
          editing={editing}
          onDirtyChange={setDirty}
          onBack={() => void requestBack()}
          onSave={async (values) => {
            setError("");
            try {
              if (editing) await updateModel(editing.backend, editing.id, values);
              else await createModel(values);
              invalidateBackendModels(values.backend);
              setDirty(false);
              setShowForm(false);
              setEditing(null);
            } catch (exception: any) {
              setError(String(exception?.message || exception));
            }
          }}
          error={error}
        />
      )}
    </Modal>
  );
}

function ModelForm({
  proto,
  editing,
  onDirtyChange,
  onBack,
  onSave,
  error,
}: {
  proto: { key: ModelBackend; name: string; mark: string };
  editing: ModelEntry | null;
  onDirtyChange: (dirty: boolean) => void;
  onBack: () => void;
  onSave: (values: { id: string; backend: string; label: string; base_url: string; api_key: string }) => Promise<void>;
  error: string;
}) {
  const [id, setId] = useState(editing?.id || "");
  const [label, setLabel] = useState(editing?.label || "");
  const [baseUrl, setBaseUrl] = useState(editing?.base_url || "");
  const [apiKey, setApiKey] = useState("");
  const [saving, setSaving] = useState(false);
  const idRef = useRef<HTMLInputElement>(null);
  const labelRef = useRef<HTMLInputElement>(null);
  const dirty = id.trim() !== (editing?.id || "") || label.trim() !== (editing?.label || "") || baseUrl.trim() !== (editing?.base_url || "") || apiKey.trim() !== "";
  useEffect(() => { onDirtyChange(dirty); return () => onDirtyChange(false); }, [dirty]);
  // Put the caret in the first editable field, not on the dialog's close button.
  useEffect(() => { (editing ? labelRef.current : idRef.current)?.focus(); }, []);

  const save = async () => {
    if (!id.trim()) return;
    setSaving(true);
    try {
      await onSave({
        id: id.trim(), backend: proto.key,
        label: label.trim() || id.trim(),
        base_url: baseUrl.trim(), api_key: apiKey.trim(),
      });
    } finally {
      setSaving(false);
    }
  };
  return (
    <div className="model-form">
      <div className="form-back-row">
        <button className="back-button" onClick={onBack}><Icon name="chevronRight" size={14} className="back-icon" /> 返回模型目录</button>
        <span className={`form-provider protocol-${proto.key}`}><b>{proto.mark}</b>{proto.name}</span>
      </div>
      <div className="form-title-block">
        <span className="modal-eyebrow">{editing ? "编辑模型" : "添加模型"}</span>
        <h3>{editing ? "编辑模型" : "添加模型"}</h3>
      </div>
      <div className="form-stack">
        <label className="form-field">
          <span className="form-label">模型名</span>
          <input ref={idRef} className="form-input is-mono" value={id} onChange={(event) => setId(event.target.value)} placeholder="gpt-5.6-luna" disabled={!!editing} />
        </label>
        <label className="form-field">
          <span className="form-label">显示名 <em>可选</em></span>
          <input ref={labelRef} className="form-input" value={label} onChange={(event) => setLabel(event.target.value)} placeholder="留空则使用模型名" />
        </label>
        <label className="form-field">
          <span className="form-label">API 端点</span>
          <input className="form-input is-mono" value={baseUrl} onChange={(event) => setBaseUrl(event.target.value)} placeholder="https://api.openai.com/v1" />
        </label>
        <label className="form-field">
          <span className="form-label">API Key <em>留空则保留原密钥</em></span>
          <input className="form-input is-mono" type="password" value={apiKey} onChange={(event) => setApiKey(event.target.value)} placeholder={editing?.has_key ? `当前密钥 ${editing.api_key}` : "sk-…"} />
        </label>
        {error && <div className="form-error">{error}</div>}
      </div>
      <div className="inline-form-actions">
        <button className="button button-quiet" onClick={onBack} disabled={saving}>取消</button>
        <button className="button button-primary" onClick={save} disabled={saving || !id.trim()}>{saving ? "保存中…" : "保存模型"}</button>
      </div>
    </div>
  );
}
