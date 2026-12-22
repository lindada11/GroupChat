import { useEffect, useState } from "react";
import { Modal } from "./components/Modal/Modal";
import { Icon } from "./components/Icon";

/**
 * App-level confirmations and toasts, so destructive actions no longer rely on
 * the browser's native confirm()/alert() dialogs.
 */

export interface ConfirmOptions {
  title: string;
  description?: string;
  confirmLabel?: string;
  cancelLabel?: string;
  danger?: boolean;
}

interface ToastItem { id: number; message: string; tone: "info" | "error" }

let showConfirm: ((options: ConfirmOptions) => void) | null = null;
let settleConfirm: ((approved: boolean) => void) | null = null;
let pushToast: ((message: string, tone: "info" | "error") => void) | null = null;
let toastId = 0;

/** Ask the user to approve an action; resolves to true only on approval. */
export function confirmAction(options: ConfirmOptions): Promise<boolean> {
  if (!showConfirm) return Promise.resolve(window.confirm(options.description || options.title));
  return new Promise((resolve) => {
    settleConfirm = resolve;
    showConfirm!(options);
  });
}

/** Show a short, non-blocking message. Errors stay until dismissed. */
export function toast(message: string, tone: "info" | "error" = "info") {
  pushToast?.(message, tone);
}

export function FeedbackHost() {
  const [pending, setPending] = useState<ConfirmOptions | null>(null);
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  useEffect(() => {
    showConfirm = setPending;
    pushToast = (message, tone) => {
      const id = ++toastId;
      setToasts((current) => [...current, { id, message, tone }]);
      if (tone === "info") window.setTimeout(() => setToasts((current) => current.filter((item) => item.id !== id)), 3200);
    };
    return () => { showConfirm = null; pushToast = null; };
  }, []);
  const settle = (approved: boolean) => {
    setPending(null);
    const resolve = settleConfirm;
    settleConfirm = null;
    resolve?.(approved);
  };
  return (
    <>
      {pending && (
        <Modal
          title={pending.title}
          eyebrow="请确认"
          onClose={() => settle(false)}
          dismissOnBackdrop
          className="confirm-modal"
          footer={(
            <>
              <button className="button button-quiet" data-initial-focus={pending.danger ? true : undefined} onClick={() => settle(false)}>{pending.cancelLabel || "取消"}</button>
              <button className={`button ${pending.danger ? "is-danger" : "button-primary"}`} data-initial-focus={pending.danger ? undefined : true} onClick={() => settle(true)}>{pending.confirmLabel || "确认"}</button>
            </>
          )}
        >
          {pending.description && <p className="confirm-description">{pending.description}</p>}
        </Modal>
      )}
      <div className="toast-stack" role="status" aria-live="polite">
        {toasts.map((item) => (
          <div key={item.id} className={`toast ${item.tone === "error" ? "is-error" : ""}`}>
            <span>{item.message}</span>
            <button type="button" onClick={() => setToasts((current) => current.filter((entry) => entry.id !== item.id))} aria-label="关闭提示"><Icon name="close" size={13} /></button>
          </div>
        ))}
      </div>
    </>
  );
}
