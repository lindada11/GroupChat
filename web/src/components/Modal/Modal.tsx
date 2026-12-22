import { useEffect, useRef, type ReactNode } from "react";
import { Icon } from "../Icon";
import { registerOverlay, useGuardedClose } from "../../overlay";

export function Modal({
  title,
  eyebrow = "工作区",
  subtitle,
  onClose,
  beforeClose,
  dismissOnBackdrop = false,
  children,
  footer,
  className = "",
}: {
  title: string;
  eyebrow?: string;
  subtitle?: string;
  onClose: () => void;
  /** Return false (or a promise of false) to keep the dialog open, e.g. when edits are unsaved. */
  beforeClose?: () => boolean | Promise<boolean>;
  /** Forms ignore backdrop clicks by default, so a stray click cannot discard typed input. */
  dismissOnBackdrop?: boolean;
  children: ReactNode;
  footer?: ReactNode;
  className?: string;
}) {
  const card = useRef<HTMLElement>(null);
  const requestClose = useGuardedClose(onClose, beforeClose);
  const closeRef = useRef(requestClose);
  closeRef.current = requestClose;
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const panel = card.current;
    const overlay = registerOverlay(Symbol("modal"));
    const focusable = () => Array.from(panel?.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), a[href], [tabindex="0"]') || []).filter((element) => element.getClientRects().length);
    if (!panel?.contains(document.activeElement)) (panel?.querySelector<HTMLElement>("[data-initial-focus]") || focusable()[0] || panel)?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (!overlay.isTop()) return;
      if (event.key === "Escape") { event.preventDefault(); void closeRef.current(); }
      if (event.key === "Tab") {
        const items = focusable();
        const first = items[0];
        const last = items[items.length - 1];
        if (!first) { event.preventDefault(); panel?.focus(); }
        else if (!panel?.contains(document.activeElement)) { event.preventDefault(); (event.shiftKey ? last : first).focus(); }
        else if (event.shiftKey && (document.activeElement === first || document.activeElement === panel)) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
      }
    };
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("keydown", onKey); overlay.release(); previous?.focus(); };
  }, []);
  return (
    // Preserve focus only when the actual backdrop is pressed. If this handler
    // prevents every bubbled mousedown, clicking the second input in a form
    // can never move focus away from the auto-focused first input.
    <div className="modal-backdrop" onMouseDown={dismissOnBackdrop ? undefined : (event) => { if (event.target === event.currentTarget) event.preventDefault(); }} onClick={dismissOnBackdrop ? () => void requestClose() : undefined}>
      <section
        ref={card}
        tabIndex={-1}
        className={`modal-card ${className}`}
        onClick={(event) => event.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-label={title}
      >
        <header className="modal-header">
          <div className="modal-heading">
            <span className="modal-eyebrow">{eyebrow}</span>
            <h2>{title}</h2>
            {subtitle && <p>{subtitle}</p>}
          </div>
          <button className="icon-button modal-close" onClick={() => void requestClose()} title="关闭" aria-label="关闭">
            <Icon name="close" size={17} />
          </button>
        </header>
        <div className="modal-content">{children}</div>
        {footer && <footer className="modal-footer">{footer}</footer>}
      </section>
    </div>
  );
}
