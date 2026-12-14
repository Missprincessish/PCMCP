import { useEffect, useRef, type RefObject } from 'react'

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
  const onCloseRef = useRef(onClose)
  onCloseRef.current = onClose

  useEffect(() => {
    if (!open) return

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      if (document.querySelector('dialog[open]')) return
      e.preventDefault()
      e.stopPropagation()
      onCloseRef.current()
      const trigger = triggerRef?.current
      if (trigger && trigger.isConnected) {
        trigger.focus()
      }
    }

    const onPointerDown = (e: PointerEvent) => {
      const container = containerRef.current
      if (!container) return
      if (e.target instanceof Node && !container.contains(e.target)) {
        onCloseRef.current()
      }
    }

    const container = containerRef.current
    const onFocusOut = (e: FocusEvent) => {
      if (!container) return
      const next = e.relatedTarget
      if (next instanceof Node && !container.contains(next)) {
        onCloseRef.current()
      }
    }

    document.addEventListener('keydown', onKeyDown)
    document.addEventListener('pointerdown', onPointerDown)
    container?.addEventListener('focusout', onFocusOut)

    return () => {
      document.removeEventListener('keydown', onKeyDown)
      document.removeEventListener('pointerdown', onPointerDown)
      container?.removeEventListener('focusout', onFocusOut)
    }
  }, [open, containerRef, triggerRef])
}

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

function getVisibleFocusableElements(container: HTMLElement): HTMLElement[] {
  return Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter((el) => {
    if (el.closest('[inert]')) return false
    if (el.getClientRects().length === 0) return false
    return window.getComputedStyle(el).visibility !== 'hidden'
  })
}

/**
 * Shared modal drawer focus and dismissal behavior for responsive off-canvas drawers.
 * When active (isDrawerMode && open), moves initial focus inside containerRef,
 * traps Tab / Shift+Tab among visible focusable descendants, closes on Escape
 * when no native dialog[open] is active, and restores focus to triggerRef on dismiss.
 */
export function useModalDrawer(
  open: boolean,
  isDrawerMode: boolean,
  onClose: () => void,
  containerRef: RefObject<HTMLElement | null>,
  triggerRef?: RefObject<HTMLElement | null>,
) {
  const active = isDrawerMode && open
  const onCloseRef = useRef(onClose)
  onCloseRef.current = onClose
  const wasActiveRef = useRef(false)

  useEffect(() => {
    const prevActive = wasActiveRef.current
    wasActiveRef.current = active

    if (prevActive && !active && isDrawerMode) {
      const trigger = triggerRef?.current
      if (trigger && trigger.isConnected) {
        trigger.focus()
      }
      return
    }

    if (!active) return

    const container = containerRef.current
    if (container && !container.contains(document.activeElement)) {
      const focusable = getVisibleFocusableElements(container)
      const target = focusable[0] ?? container
      target.focus()
    }

    const onKeyDown = (e: KeyboardEvent) => {
      if (document.querySelector('dialog[open]')) return

      if (e.key === 'Escape') {
        e.preventDefault()
        e.stopPropagation()
        onCloseRef.current()
        return
      }

      if (e.key !== 'Tab') return
      const currentContainer = containerRef.current
      if (!currentContainer) return

      const focusable = getVisibleFocusableElements(currentContainer)
      if (!focusable.length) {
        e.preventDefault()
        currentContainer.focus()
        return
      }

      const first = focusable[0]
      const last = focusable[focusable.length - 1]
      const activeEl = document.activeElement

      if (e.shiftKey) {
        if (activeEl === first || activeEl === currentContainer || !currentContainer.contains(activeEl)) {
          e.preventDefault()
          last.focus()
        }
      } else if (activeEl === last || !currentContainer.contains(activeEl)) {
        e.preventDefault()
        first.focus()
      }
    }

    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [active, isDrawerMode, containerRef, triggerRef])
}
