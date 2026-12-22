import { useEffect, useState } from "react";
import { Icon } from "./Icon";

interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed" }>;
}

function isStandalone(): boolean {
  return window.matchMedia("(display-mode: standalone)").matches ||
    ("standalone" in navigator && Boolean((navigator as Navigator & { standalone?: boolean }).standalone));
}

function isIOS(): boolean {
  return /iphone|ipad|ipod/i.test(window.navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
}

export function InstallAppButton({ compact = false }: { compact?: boolean }) {
  const [promptEvent, setPromptEvent] = useState<BeforeInstallPromptEvent | null>(null);
  const [installed, setInstalled] = useState(isStandalone);
  const [guideOpen, setGuideOpen] = useState(false);
  const ios = isIOS();

  useEffect(() => {
    const onBeforeInstallPrompt = (event: Event) => {
      event.preventDefault();
      setPromptEvent(event as BeforeInstallPromptEvent);
    };
    const onInstalled = () => {
      setInstalled(true);
      setPromptEvent(null);
      setGuideOpen(false);
    };
    window.addEventListener("beforeinstallprompt", onBeforeInstallPrompt);
    window.addEventListener("appinstalled", onInstalled);
    return () => {
      window.removeEventListener("beforeinstallprompt", onBeforeInstallPrompt);
      window.removeEventListener("appinstalled", onInstalled);
    };
  }, []);

  const install = async () => {
    if (installed) return;
    if (promptEvent) {
      await promptEvent.prompt();
      const choice = await promptEvent.userChoice;
      if (choice.outcome === "accepted") setInstalled(true);
      setPromptEvent(null);
      return;
    }
    setGuideOpen((open) => !open);
  };

  return (
    <div className={`install-app-control ${compact ? "is-compact" : ""}`}>
      <button
        className="install-app-button"
        type="button"
        onClick={() => void install()}
        aria-expanded={guideOpen}
        aria-label={installed ? "groupchat 已安装" : ios ? "添加 groupchat 到主屏幕" : "安装 groupchat App"}
        title={installed ? "groupchat 已安装" : ios ? "添加到主屏幕" : "安装到手机主屏幕"}
      >
        <Icon name={installed ? "check" : "smartphone"} size={compact ? 15 : 16} />
        <span className="install-button-label">{installed ? "已安装" : ios ? "添加到主屏幕" : "安装 App"}</span>
      </button>
      {guideOpen && !installed && (
        <div className="install-guide" role="status">
          <strong>{ios ? "在 Safari 中安装" : "安装手机 App"}</strong>
          <span>{ios ? "点击浏览器的分享按钮，再选择「添加到主屏幕」。" : "在浏览器菜单中选择「安装应用」或「添加到主屏幕」。"}</span>
        </div>
      )}
    </div>
  );
}
