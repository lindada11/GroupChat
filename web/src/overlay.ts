import { useCallback, useRef } from "react";

const stack: symbol[] = [];

/**
 * Register an open overlay (dialog, drawer). `isTop` tells whether it is the
 * topmost one, so stacked overlays do not all react to the same Escape or Tab.
 * `release` must be called when the overlay closes, or it stays on top forever.
 */
export function registerOverlay(id: symbol) {
  stack.push(id);
  return {
    isTop: () => stack[stack.length - 1] === id,
    release: () => {
      const index = stack.lastIndexOf(id);
      if (index >= 0) stack.splice(index, 1);
    },
  };
}

/**
 * A close action that first asks a guard, e.g. "discard unsaved changes?".
 * The returned function is stable, so effects that depend on it run once
 * instead of on every parent render (which used to steal focus back to the
 * dialog's close button while the user was typing).
 */
export function useGuardedClose(onClose: () => void, guard?: () => boolean | Promise<boolean>) {
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const guardRef = useRef(guard);
  guardRef.current = guard;
  return useCallback(async () => {
    if (guardRef.current && !(await guardRef.current())) return;
    onCloseRef.current();
  }, []);
}
