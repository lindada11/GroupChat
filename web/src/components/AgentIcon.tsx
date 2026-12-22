import antigravityLogo from "@lobehub/icons-static-svg/icons/antigravity-color.svg";
import claudeCodeLogo from "@lobehub/icons-static-svg/icons/claudecode-color.svg";
import codexLogo from "@lobehub/icons-static-svg/icons/codex-color.svg";
import cursorLogo from "@lobehub/icons-static-svg/icons/cursor.svg";
import kimiLogo from "@lobehub/icons-static-svg/icons/kimi-color.svg";
import piLogo from "@lobehub/icons-static-svg/icons/pi.svg";
import { useState } from "react";
import { Icon } from "./Icon";

const JIUWENSWARM_LOGO = "https://raw.githubusercontent.com/openJiuwen-ai/jiuwenswarm/develop/docs/assets/images/logo.svg";

export interface AgentIconProps {
  backend?: string;
  name?: string;
  size?: number;
  title?: string;
  className?: string;
}

/** One visual identity for every Agent surface in the app. */
export function AgentIcon({ backend = "", name = "", size = 24, title, className = "" }: AgentIconProps) {
  const normalized = backend.toLowerCase();
  const label = title || name || backend || "Agent";
  const classNames = `agent-brand-icon agent-brand-${normalized || "unknown"} ${className}`.trim();

  return (
    <span className={classNames} role="img" aria-label={label} style={{ width: size, height: size }}>
      {normalized === "codex" && <img src={codexLogo} alt="" />}
      {normalized === "claude" && <img src={claudeCodeLogo} alt="" />}
      {normalized === "cursor" && <img src={cursorLogo} alt="" />}
      {normalized === "kimi" && <img src={kimiLogo} alt="" />}
      {normalized === "agy" && <img src={antigravityLogo} alt="" />}
      {normalized === "pi" && <img src={piLogo} alt="" />}
      {normalized === "adapter" && /jiuwen|swarm/i.test(name) && <JiuwenSwarmIcon size={size} />}
      {!(["codex", "claude", "cursor", "kimi", "agy", "pi"].includes(normalized) || (normalized === "adapter" && /jiuwen|swarm/i.test(name))) && <Icon name="bot" size={Math.max(13, Math.round(size * 0.72))} strokeWidth={1.65} />}
    </span>
  );
}

function JiuwenSwarmIcon({ size }: { size: number }) {
  const [failed, setFailed] = useState(false);
  if (failed) return <Icon name="bot" size={Math.max(13, Math.round(size * 0.72))} strokeWidth={1.65} />;
  return <img src={JIUWENSWARM_LOGO} alt="" width={size} height={size} onError={() => setFailed(true)} />;
}
