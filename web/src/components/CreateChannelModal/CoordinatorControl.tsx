import { memberLabel } from "../../member-display";
import type { LocalMember } from "../../workspace-api";

export function CoordinatorControl({ members, enabled, selected, automaticLabel, disabled, onEnabled, onSelected }: {
  members: LocalMember[];
  enabled: boolean;
  selected: string;
  automaticLabel: string;
  disabled?: boolean;
  onEnabled: (value: boolean) => void;
  onSelected: (value: string) => void;
}) {
  if (members.length <= 2) return null;
  const options = members.filter(member => member.name.trim());
  return <div className="coordinator-control">
    <label className="coordinator-switch"><input type="checkbox" checked={enabled} disabled={disabled} onChange={event => onEnabled(event.target.checked)} /><strong>设置统筹者</strong><span>建议开启</span></label>
    {enabled && <><select className="form-input" aria-label="选择统筹者" value={selected} disabled={disabled} onChange={event => onSelected(event.target.value)}>
      <option value="">{automaticLabel}</option>
      {options.map((member, index) => <option key={`${member.name}-${index}`} value={member.name}>{memberLabel(member)} · @{member.name}</option>)}
    </select><small className="form-hint">统筹者负责分工、协调依赖、跟进进度和汇总成果。</small></>}
  </div>;
}
