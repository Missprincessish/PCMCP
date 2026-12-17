import { useRef, type AriaAttributes, type ReactNode, type Ref, type RefObject } from 'react'
import { useModalDrawer } from './a11y'

type ToggleSwitchLabelProps =
  | { label: string; labelledBy?: never }
  | { label?: never; labelledBy: string }

export type ToggleSwitchProps = ToggleSwitchLabelProps & {
  checked: boolean
  onChange?: (next: boolean) => void
  disabled?: boolean
  className?: string
  id?: string
}

export function ToggleSwitch({
  checked,
  onChange,
  disabled,
  className,
  id,
  label,
  labelledBy,
}: ToggleSwitchProps) {
  return (
    <button
      type="button"
      id={id}
      role="switch"
      aria-checked={checked}
      aria-label={label}
      aria-labelledby={labelledBy}
      className={`toggle${checked ? ' on' : ''}${className ? ` ${className}` : ''}`}
      disabled={disabled}
      onClick={() => onChange?.(!checked)}
    >
      <i aria-hidden="true" />
    </button>
  )
}

export type DisclosureButtonProps = {
  ref?: Ref<HTMLButtonElement>
  label: string
  expanded: boolean
  controlsId: string
  hasPopup?: AriaAttributes['aria-haspopup']
  onClick: () => void
  className?: string
  children: ReactNode
}

export function DisclosureButton({
  ref,
  label,
  expanded,
  controlsId,
  hasPopup,
  onClick,
  className,
  children,
}: DisclosureButtonProps) {
  return (
    <button
      ref={ref}
      type="button"
      className={className}
      aria-label={label}
      aria-expanded={expanded}
      aria-controls={controlsId}
      aria-haspopup={hasPopup}
      onClick={onClick}
    >
      {children}
    </button>
  )
}

export type ResponsiveDrawerProps = {
  open: boolean
  isDrawerMode: boolean
  onClose: () => void
  triggerRef: RefObject<HTMLElement | null>
  label: string
  className: string
  backgroundInert?: boolean
  children: ReactNode
}

export function ResponsiveDrawer({
  open,
  isDrawerMode,
  onClose,
  triggerRef,
  label,
  className,
  backgroundInert = false,
  children,
}: ResponsiveDrawerProps) {
  const drawerRef = useRef<HTMLElement>(null)
  const isClosedDrawer = isDrawerMode && !open
  const isOpenDrawer = isDrawerMode && open
  const isInert = isClosedDrawer || backgroundInert

  useModalDrawer(open, isDrawerMode, onClose, drawerRef, triggerRef)

  return (
    <aside
      ref={drawerRef}
      className={`${className}${isOpenDrawer ? ' drawer-open' : ''}`}
      inert={isInert}
      aria-hidden={isInert ? true : undefined}
      role={isOpenDrawer ? 'dialog' : undefined}
      aria-modal={isOpenDrawer ? true : undefined}
      aria-label={isOpenDrawer ? label : undefined}
      tabIndex={isOpenDrawer ? -1 : undefined}
    >
      {children}
    </aside>
  )
}
