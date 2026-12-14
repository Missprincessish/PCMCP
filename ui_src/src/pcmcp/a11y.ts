import { useCallback, useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type RefObject } from 'react'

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

export interface UseComboboxListboxOptions {
  open: boolean
  itemCount: number
  listboxId: string
  onOpen?: () => void
  onSelect: (index: number) => void
  resetKey?: string
}

/**
 * Shared ARIA combobox + listbox keyboard navigation hook.
 * Keeps DOM focus on the text input while managing activeIndex,
 * deterministic option IDs, aria-activedescendant, and ArrowDown/ArrowUp/Enter.
 * Leaves Home, End, ArrowLeft, and ArrowRight unhandled for text editing,
 * and leaves Escape/outside-click/focusout dismissal to useDismissableOverlay.
 */
export function useComboboxListbox({
  open,
  itemCount,
  listboxId,
  onOpen,
  onSelect,
  resetKey,
}: UseComboboxListboxOptions) {
  const [activeIndex, setActiveIndex] = useState(-1)
  const onOpenRef = useRef(onOpen)
  onOpenRef.current = onOpen
  const onSelectRef = useRef(onSelect)
  onSelectRef.current = onSelect

  useEffect(() => {
    if (!open) setActiveIndex(-1)
  }, [open])

  useEffect(() => {
    setActiveIndex(-1)
  }, [itemCount, resetKey])

  const getOptionId = useCallback(
    (index: number) => `${listboxId}-option-${index}`,
    [listboxId],
  )

  const activeOptionId =
    open && activeIndex >= 0 && activeIndex < itemCount
      ? getOptionId(activeIndex)
      : undefined

  const onKeyDown = useCallback(
    (e: ReactKeyboardEvent<HTMLInputElement>) => {
      if (e.key === 'ArrowDown') {
        e.preventDefault()
        if (!open) {
          onOpenRef.current?.()
          setActiveIndex(itemCount > 0 ? 0 : -1)
          return
        }
        if (itemCount === 0) return
        setActiveIndex((prev) => (prev < 0 || prev >= itemCount - 1 ? 0 : prev + 1))
        return
      }

      if (e.key === 'ArrowUp') {
        e.preventDefault()
        if (!open) {
          onOpenRef.current?.()
          setActiveIndex(itemCount > 0 ? itemCount - 1 : -1)
          return
        }
        if (itemCount === 0) return
        setActiveIndex((prev) => (prev <= 0 ? itemCount - 1 : prev - 1))
        return
      }

      if (e.key === 'Enter' && open && activeIndex >= 0 && activeIndex < itemCount) {
        e.preventDefault()
        onSelectRef.current(activeIndex)
      }
    },
    [open, itemCount, activeIndex],
  )

  return {
    activeIndex,
    setActiveIndex,
    activeOptionId,
    getOptionId,
    onKeyDown,
  }
}
