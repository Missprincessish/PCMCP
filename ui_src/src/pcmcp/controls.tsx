import type { AriaAttributes, ReactNode, Ref } from 'react'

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
  /**
   * Accessible label for the disclosure button.
   * Callers with visible text children should omit `label` (so the accessible name
   * comes directly from `children`) or start `label` with that visible text per
   * WCAG 2.2 SC 2.5.3 (Label in Name). Icon-only callers must provide a non-empty `label`.
   */
  label?: string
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
      aria-label={label || undefined}
      aria-expanded={expanded}
      aria-controls={controlsId}
      aria-haspopup={hasPopup}
      onClick={onClick}
    >
      {children}
    </button>
  )
}
