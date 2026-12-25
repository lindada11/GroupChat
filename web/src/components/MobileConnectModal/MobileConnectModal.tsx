import { useEffect, useMemo, useState } from "react";
import { renderSVG } from "uqr";
import { Modal } from "../Modal/Modal";
import { Icon } from "../Icon";
import { api, errorText } from "../../workspace-api";
import { toast } from "../../feedback";

interface MobileEndpoint {
  kind: string;
  label: string;
  ip: string;
  url: string;
}

interface MobileAccessInfo {
  bind_host: string;
  port: number;
  lan_enabled: boolean;
  recommended_url: string;
  endpoints: MobileEndpoint[];
  cli_command: string;
  hostname: string;
}

function copyText(value: string, label: string) {
  if (navigator.clipboard?.writeText) {
    void navigator.clipboard.writeText(value).then(
      () => toast(`已复制${label}`, "info"),
      () => toast("复制失败，请手动选中复制", "error"),
    );
    return;
  }
  const textarea = document.createElement("textarea");
  textarea.value = value;
  textarea.style.position = "fixed";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);
  textarea.select();
  try {
    document.execCommand("copy");
    toast(`已复制${label}`, "info");
  } catch {
    toast("复制失败，请手动选中复制", "error");
  } finally {
    textarea.remove();
  }
}

export function MobileConnectModal({ onClose }: { onClose: () => void }) {
  const [info, setInfo] = useState<MobileAccessInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [selectedUrl, setSelectedUrl] = useState("");

  const load = async () => {
    setLoading(true);
    setError("");
    try {
      const data = await api<MobileAccessInfo>("/mobile-access");
      setInfo(data);
      setSelectedUrl((prev) => {
        if (prev && data.endpoints.some((e) => e.url === prev)) return prev;
        return data.endpoints[0]?.url || data.recommended_url;
      });
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const activeUrl = selectedUrl || info?.recommended_url || "";
  const activeEndpoint = info?.endpoints.find((e) => e.url === activeUrl) || info?.endpoints[0];

  const qrDataUrl = useMemo(() => {
    if (!activeUrl) return "";
    try {
      const svg = renderSVG(activeUrl, {
        ecc: "M",
        border: 2,
        blackColor: "#0d0d0d",
        whiteColor: "#ffffff",
      });
      return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
    } catch {
      return "";
    }
  }, [activeUrl]);

  const isMobileDevice = /iphone|ipad|ipod|android/i.test(navigator.userAgent);

  return (
    <Modal
      eyebrow="多端协同"
      title="连接手机端"
      subtitle="手机与电脑共用同一套实时频道和本地 Agent，扫码即可在手机上随时跟进任务。"
      onClose={onClose}
      dismissOnBackdrop
      className="mobile-connect-modal"
      footer={
        <>
          <button type="button" className="button button-quiet" onClick={() => void load()} disabled={loading}>
            <Icon name="refresh" size={14} />
            刷新网络
          </button>
          <button type="button" className="button button-primary" onClick={onClose}>
            完成
          </button>
        </>
      }
    >
      {loading && !info && <p className="section-empty">正在检测本机局域网地址…</p>}
      {error && <p className="form-error" role="alert">{error}</p>}

      {info && (
        <div className="mobile-connect-body">
          <div className={`mobile-connect-status ${info.lan_enabled ? "is-ready" : "is-local-only"}`}>
            <span className={`codex-status-dot ${info.lan_enabled ? "is-online" : ""}`} />
            <div className="mobile-connect-status-copy">
              <strong>
                {info.lan_enabled
                  ? `已开启局域网连接 · 端口 ${info.port}`
                  : `当前仅监听本机 ${info.bind_host}:${info.port}`}
              </strong>
              <span>
                {info.lan_enabled
                  ? "手机连入同一 Wi-Fi（或 Tailscale）后，直接扫码即可访问。"
                  : "手机直连需要让服务监听 0.0.0.0。可直接打开 GroupChat 桌面端（已默认开启），或用下方命令重启 CLI："}
              </span>
              {!info.lan_enabled && (
                <div className="mobile-cmd-row">
                  <code>{info.cli_command}</code>
                  <button
                    type="button"
                    className="button button-quiet button-small"
                    onClick={() => copyText(info.cli_command, "启动命令")}
                  >
                    复制命令
                  </button>
                </div>
              )}
            </div>
          </div>

          {info.endpoints.length > 1 && (
            <div className="mobile-endpoint-tabs" role="tablist" aria-label="选择访问地址">
              {info.endpoints.map((ep) => (
                <button
                  key={ep.url}
                  type="button"
                  role="tab"
                  aria-selected={ep.url === activeUrl}
                  className={ep.url === activeUrl ? "is-active" : ""}
                  onClick={() => setSelectedUrl(ep.url)}
                >
                  <span>{ep.label}</span>
                  <small>{ep.ip}</small>
                </button>
              ))}
            </div>
          )}

          <div className="mobile-connect-hero">
            <div className={`mobile-qr-frame ${info.lan_enabled ? "" : "is-dimmed"}`}>
              {qrDataUrl ? (
                <img src={qrDataUrl} alt={`扫码打开 ${activeUrl}`} width={184} height={184} />
              ) : (
                <div className="mobile-qr-placeholder">
                  <Icon name="smartphone" size={28} />
                  <span>未检测到局域网 IP</span>
                </div>
              )}
            </div>

            <div className="mobile-connect-details">
              <div className="mobile-url-label">
                <span>{activeEndpoint ? `${activeEndpoint.label} 访问地址` : "访问地址"}</span>
              </div>
              <div className="mobile-url-box">
                <code>{activeUrl || "未检测到局域网地址"}</code>
                <button
                  type="button"
                  className="button button-small"
                  disabled={!activeUrl}
                  onClick={() => copyText(activeUrl, "访问地址")}
                >
                  复制链接
                </button>
              </div>

              <ol className="mobile-steps">
                <li>
                  <strong>确保同一网络</strong>
                  <span>手机与这台电脑连接同一个 Wi-Fi；如果不在同一局域网，可安装 Tailscale 后切换上方 Tailscale 地址。</span>
                </li>
                <li>
                  <strong>扫码在手机浏览器打开</strong>
                  <span>用系统相机或浏览器扫描左侧二维码（iPhone 推荐 Safari，Android 推荐 Chrome / Edge）。</span>
                </li>
                <li>
                  <strong>添加到主屏幕，像原生 App 一样使用</strong>
                  <span>
                    {isMobileDevice
                      ? "你当前已在移动设备上：iOS Safari 点底部「分享 → 添加到主屏幕」；Android 点浏览器菜单「安装应用」。"
                      : "iOS Safari 点底部「分享 → 添加到主屏幕」；Android Chrome 点右上角菜单「安装应用 / 添加到主屏幕」。"}
                  </span>
                </li>
              </ol>
            </div>
          </div>
        </div>
      )}
    </Modal>
  );
}
