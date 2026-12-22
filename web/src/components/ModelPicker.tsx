import { CATALOG_MODEL_PREFIX, HARNESS_MODEL_PREFIX, type BackendModels } from "../workspace-api";

/**
 * Model dropdown shared by member and Agent forms.
 *
 * The source marker is persisted with the selection so a CLI model and a
 * project-pool model with the same vendor id remain unambiguous.
 */
export function ModelPicker({ value, models, onChange }: { value: string; models: BackendModels | null; onChange: (model: string) => void }) {
  const explicitSource = value.startsWith(CATALOG_MODEL_PREFIX) ? "catalog" : value.startsWith(HARNESS_MODEL_PREFIX) ? "harness" : "legacy";
  const bareValue = explicitSource === "catalog" ? value.slice(CATALOG_MODEL_PREFIX.length) : explicitSource === "harness" ? value.slice(HARNESS_MODEL_PREFIX.length) : value;
  const legacySource = explicitSource === "legacy" && models?.catalog.some((entry) => entry.id === bareValue) ? "catalog" : explicitSource === "legacy" && models?.cli.some((entry) => entry.id === bareValue) ? "harness" : "legacy";
  const selectedValue = explicitSource === "legacy" && legacySource === "catalog" ? `${CATALOG_MODEL_PREFIX}${bareValue}` : explicitSource === "legacy" && legacySource === "harness" ? `${HARNESS_MODEL_PREFIX}${bareValue}` : value;
  const known = !!selectedValue && !!models && (sourceEntries(models, selectedValue).some((entry) => entry.id === bareValue));
  const empty = !!models && !models.error && !models.cli.length && !models.catalog.length;
  const source = selectedValue.startsWith(CATALOG_MODEL_PREFIX) ? "catalog" : selectedValue.startsWith(HARNESS_MODEL_PREFIX) ? "harness" : "legacy";
  return (
    <label className="form-field">
      <span className="form-label">模型</span>
      <select className="form-input" value={selectedValue} onChange={(event) => onChange(event.target.value)} disabled={!models}>
        <option value="">Harness 默认（本地配置）</option>
        {value && !known && <option value={value}>{bareValue}（当前配置）</option>}
        {!!models?.cli.length && <optgroup label="Harness 自带 / 账号模型">{models.cli.map((entry) => <option key={`${HARNESS_MODEL_PREFIX}${entry.id}`} value={`${HARNESS_MODEL_PREFIX}${entry.id}`}>{entry.label}</option>)}</optgroup>}
        {!!models?.catalog.length && <optgroup label="项目模型池 · API">{models.catalog.map((entry) => <option key={`${CATALOG_MODEL_PREFIX}${entry.id}`} value={`${CATALOG_MODEL_PREFIX}${entry.id}`}>{entry.label}{entry.base_url ? ` · ${entry.base_url}` : ""}</option>)}</optgroup>}
      </select>
      {!models && <span className="form-hint">正在读取该 CLI 的模型…</span>}
      {models?.error && <span className="form-hint">{models.backend === "adapter" ? models.error : `读取 CLI 模型失败：${models.error}`}</span>}
      {empty && <span className="form-hint">这个 CLI 没有可选模型，使用它的默认模型。</span>}
      {models && !models.error && source === "catalog" && <span className="form-hint">来源：项目模型池 API；运行时不会使用该 harness 的默认账号。</span>}
      {models && !models.error && (source === "harness" || !selectedValue) && <span className="form-hint">来源：harness 自带或本地 API 配置；groupchat 不判断厂商计费套餐。</span>}
    </label>
  );
}

function sourceEntries(models: BackendModels, selectedValue: string) {
  if (selectedValue.startsWith(CATALOG_MODEL_PREFIX)) return models.catalog;
  if (selectedValue.startsWith(HARNESS_MODEL_PREFIX)) return models.cli;
  return [...models.cli, ...models.catalog];
}
