import { useId, useState } from 'react'
import { Eye, EyeOff } from 'lucide-react'

/**
 * Form field wrapper. Owns the label/control association, the required
 * marker, help text and the error message so no form has to repeat it.
 */
export function Field({ label, required, help, error, htmlFor, children, className = '' }) {
  return (
    <div className={className}>
      {label && (
        <label className="ui-label" htmlFor={htmlFor}>
          {label}
          {required && <span className="req" aria-hidden="true">*</span>}
        </label>
      )}
      {children}
      {error
        ? <p className="ui-error-text">{error}</p>
        : help && <p className="ui-help">{help}</p>}
    </div>
  )
}

export function TextField({ label, required, help, error, className = '', id, ...rest }) {
  const autoId = useId()
  const fieldId = id || autoId
  return (
    <Field
      label={label} required={required} help={help} error={error}
      htmlFor={fieldId} className={className}
    >
      <input
        id={fieldId}
        className="ui-input"
        required={required}
        aria-invalid={error ? 'true' : undefined}
        {...rest}
      />
    </Field>
  )
}

export function SelectField({
  label, required, help, error, className = '', id, children, ...rest
}) {
  const autoId = useId()
  const fieldId = id || autoId
  return (
    <Field
      label={label} required={required} help={help} error={error}
      htmlFor={fieldId} className={className}
    >
      <select id={fieldId} className="ui-select" required={required} {...rest}>
        {children}
      </select>
    </Field>
  )
}

/**
 * Password input with a reveal toggle.
 *
 * The toggle only ever affects what the user typed into this control — it is
 * a typing aid and is never used to display a stored secret.
 */
export function PasswordField({
  label, required, help, error, className = '', id, ...rest
}) {
  const autoId = useId()
  const fieldId = id || autoId
  const [visible, setVisible] = useState(false)
  return (
    <Field
      label={label} required={required} help={help} error={error}
      htmlFor={fieldId} className={className}
    >
      <div className="relative flex items-center">
        <input
          id={fieldId}
          type={visible ? 'text' : 'password'}
          className="ui-input"
          style={{ paddingRight: 36 }}
          required={required}
          aria-invalid={error ? 'true' : undefined}
          {...rest}
        />
        <button
          type="button"
          onClick={() => setVisible((v) => !v)}
          className="ui-icon-btn ui-icon-btn-sm"
          style={{ position: 'absolute', right: 3 }}
          aria-label={visible ? 'Hide password' : 'Show password'}
          title={visible ? 'Hide password' : 'Show password'}
        >
          {visible ? <EyeOff size={14} /> : <Eye size={14} />}
        </button>
      </div>
    </Field>
  )
}

export function Checkbox({ label, description, id, className = '', ...rest }) {
  const autoId = useId()
  const fieldId = id || autoId
  return (
    <div className={`flex items-start gap-2.5 ${className}`}>
      <input id={fieldId} type="checkbox" className="ui-check mt-0.5" {...rest} />
      <label htmlFor={fieldId} className="cursor-pointer select-none">
        <span className="text-[12.5px]" style={{ color: 'var(--text-primary)' }}>{label}</span>
        {description && <span className="ui-help block mt-0.5">{description}</span>}
      </label>
    </div>
  )
}

export function Switch({ checked, onChange, label, disabled, id }) {
  const autoId = useId()
  const fieldId = id || autoId
  return (
    <div className="flex items-center gap-2.5">
      <button
        id={fieldId}
        type="button"
        role="switch"
        aria-checked={checked}
        aria-label={label}
        disabled={disabled}
        onClick={() => onChange?.(!checked)}
        className="ui-switch"
      />
      {label && (
        <label
          htmlFor={fieldId}
          className="text-[12.5px] cursor-pointer select-none"
          style={{ color: 'var(--text-primary)' }}
        >
          {label}
        </label>
      )}
    </div>
  )
}

/** Groups related inputs under a small heading inside a form or modal. */
export function FieldGroup({ title, description, children, className = '' }) {
  return (
    <fieldset className={`min-w-0 ${className}`}>
      {title && (
        <legend className="ui-eyebrow mb-1">{title}</legend>
      )}
      {description && <p className="ui-help mt-0 mb-3">{description}</p>}
      <div className={title || description ? 'mt-3 space-y-3.5' : 'space-y-3.5'}>
        {children}
      </div>
    </fieldset>
  )
}
