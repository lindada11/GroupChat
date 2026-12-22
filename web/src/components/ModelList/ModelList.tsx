import { useChat } from "../../stores/chat";
import { Icon } from "../Icon";

const PROTO_LABEL: Record<string, string> = {
  codex: "OpenAI",
  claude: "Claude",
  pi: "Pi",
  kimi: "Kimi",
};

const PROTO_MARK: Record<string, string> = { codex: "O", claude: "C", pi: "π", kimi: "K" };

export function ModelList({ onManage }: { onManage?: () => void }) {
  const { models } = useChat();
  const groups: Record<string, typeof models> = {};
  for (const model of models) (groups[model.backend] ||= []).push(model);

  return (
    <section className="models-section">
      <div className="section-toolbar">
        <div className="section-title">
          <span className="section-icon"><Icon name="layers" size={14} /></span>
          <span>模型</span>
          <span className="section-badge">{models.length}</span>
        </div>
        <button className="section-action" onClick={onManage} title="模型管理" aria-label="模型管理">
          <Icon name="settings" size={14} />
        </button>
      </div>
      {models.length === 0 && <div className="section-empty">还没有配置模型。</div>}
      {Object.entries(groups).map(([backend, entries]) => (
        <div key={backend} className="model-group">
          <div className="model-provider">
            <span className={`provider-mark ${backend}`}>{PROTO_MARK[backend] || "·"}</span>
            <span>{PROTO_LABEL[backend] || backend}</span>
          </div>
          {entries.map((model) => (
            <div key={model.id} className="model-item" title={`${model.id}${model.base_url ? ` @ ${model.base_url}` : ""}`}>
              <span className="model-status-dot" data-ready={model.has_key ? "true" : "false"} />
              <span className="model-copy">
                <strong>{model.id}</strong>
                {model.label && model.label !== model.id && <small>{model.label}</small>}
              </span>
            </div>
          ))}
        </div>
      ))}
    </section>
  );
}
