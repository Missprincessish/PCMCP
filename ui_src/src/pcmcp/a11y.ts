import { useEffect, useRef, type RefObject } from "react";

/**
 * Shared dismissable overlay behavior for floating menus and search popovers.
 * Closes on Escape (restoring focus to triggerRef), outside pointerdown,
 * or focusout leaving containerRef.
 */
export function useDismissableOverlay(
  open: boolean,
  onClose: () => void,
  containerRef: RefObject<HTMLElement | null>,
  triggerRef?: RefObject<HTMLElement | null>,
) {
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!open) return;

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      if (document.querySelector("dialog[open]")) return;
      e.preventDefault();
      e.stopPropagation();
      onCloseRef.current();
      const trigger = triggerRef?.current;
      if (trigger && trigger.isConnected) {
        trigger.focus();
      }
    };

    const onPointerDown = (e: PointerEvent) => {
      const container = containerRef.current;
      if (!container) return;
      if (e.target instanceof Node && !container.contains(e.target)) {
        onCloseRef.current();
      }
    };

    const container = containerRef.current;
    const onFocusOut = (e: FocusEvent) => {
      if (!container) return;
      const next = e.relatedTarget;
      if (next instanceof Node && !container.contains(next)) {
        onCloseRef.current();
      }
    };

    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("pointerdown", onPointerDown);
    container?.addEventListener("focusout", onFocusOut);

    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("pointerdown", onPointerDown);
      container?.removeEventListener("focusout", onFocusOut);
    };
  }, [open, containerRef, triggerRef]);
}
