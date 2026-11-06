import { Loader2 } from 'lucide-react'

const VARIANTS = {
  primary: 'ui-btn-primary',
  secondary: 'ui-btn-secondary',
  ghost: 'ui-btn-ghost',
  danger: 'ui-btn-danger',
  dangerSolid: 'ui-btn-danger-solid',
}

const SIZES = { sm: 'ui-btn-sm', md: '', lg: 'ui-btn-lg' }

/**
 * Standard application button.
 *
 * While `loading` is true the button is disabled and its leading icon is
 * swapped for a spinner, so callers never have to hand-roll that pairing.
 */
export default function Button({
  variant = 'secondary',
  size = 'md',
  icon: Icon,
  iconRight: IconRight,
  loading = false,
  block = false,
  disabled = false,
  className = '',
  children,
  ...rest
}) {
  const iconSize = size === 'sm' ? 13 : 15
  return (
    <button
      type="button"
      disabled={disabled || loading}
      className={[
        'ui-btn',
        VARIANTS[variant] || VARIANTS.secondary,
        SIZES[size] || '',
        block ? 'ui-btn-block' : '',
        className,
      ].filter(Boolean).join(' ')}
      {...rest}
    >
      {loading
        ? <Loader2 size={iconSize} className="animate-spin" aria-hidden="true" />
        : Icon && <Icon size={iconSize} aria-hidden="true" />}
      {children}
      {IconRight && !loading && <IconRight size={iconSize} aria-hidden="true" />}
    </button>
  )
}

/** Icon-only button. `label` is required — it becomes the accessible name. */
export function IconButton({
  icon: Icon,
  label,
  size = 'md',
  danger = false,
  loading = false,
  className = '',
  ...rest
}) {
  return (
    <button
      type="button"
      title={label}
      aria-label={label}
      className={[
        'ui-icon-btn',
        size === 'sm' ? 'ui-icon-btn-sm' : '',
        danger ? 'ui-icon-btn-danger' : '',
        className,
      ].filter(Boolean).join(' ')}
      {...rest}
    >
      {loading
        ? <Loader2 size={size === 'sm' ? 13 : 15} className="animate-spin" aria-hidden="true" />
        : <Icon size={size === 'sm' ? 13 : 15} aria-hidden="true" />}
    </button>
  )
}
