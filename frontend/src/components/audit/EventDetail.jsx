import { ArrowRight, Lock, Link2, Link2Off, EyeOff, Hash } from 'lucide-react'
import { fmtDateTime } from '../../utils/format'

/**
 * The expanded view of one audit event.
 *
 * `detail` has a few known shapes produced by the recorder, plus free-form
 * dicts from explicit `record()` calls. Each known shape gets a purpose-built
 * rendering because the whole value of the trail is in reading it quickly --
 * a JSON blob in a <pre> is technically complete and practically unread.
 * Anything unrecognised falls through to a key/value list rather than being
 * hidden.
 */

function Empty({ children }) {
  return (
    <span className="ui-meta" style={{ fontStyle: 'italic' }}>{children}</span>
  )
}

/** A scalar as it should read in evidence: null is "not set", not blank. */
function Scalar({ value }) {
  if (value === null || value === undefined) return <Empty>not set</Empty>
  if (value === '') return <Empty>empty</Empty>
  if (typeof value === 'boolean') return <span className="ui-num">{String(value)}</span>
  if (typeof value === 'object') {
    return (
      <code className="text-[11.5px]" style={{ wordBreak: 'break-all' }}>
        {JSON.stringify(value)}
      </code>
    )
  }
  return <span style={{ wordBreak: 'break-word' }}>{String(value)}</span>
}

function Section({ title, icon: Icon, children, tone }) {
  return (
    <div className="flex flex-col gap-1.5">
      <h4
        className="flex items-center gap-1.5 m-0 text-[11px] uppercase tracking-wider"
        style={{ color: tone || 'var(--text-muted)' }}
      >
        {Icon && <Icon size={11} aria-hidden="true" />}
        {title}
      </h4>
      {children}
    </div>
  )
}

/** field: old -> new. The arrow is the point of the whole feature. */
function ChangeTable({ changed }) {
  return (
    <table className="ui-table ui-table-dense" style={{ tableLayout: 'fixed' }}>
      <thead>
        <tr>
          <th scope="col" style={{ width: '26%' }}>Field</th>
          <th scope="col" style={{ width: '37%' }}>Before</th>
          <th scope="col">After</th>
        </tr>
      </thead>
      <tbody>
        {Object.entries(changed).map(([field, { from, to }]) => (
          <tr key={field}>
            <td className="ui-cell-mono">{field}</td>
            <td style={{ color: 'var(--text-muted)' }}><Scalar value={from} /></td>
            <td className="ui-cell-primary">
              <span className="flex items-start gap-1.5">
                <ArrowRight
                  size={11}
                  className="shrink-0 mt-[3px]"
                  style={{ color: 'var(--accent-text)' }}
                  aria-hidden="true"
                />
                <Scalar value={to} />
              </span>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function ValueTable({ values }) {
  return (
    <table className="ui-table ui-table-dense" style={{ tableLayout: 'fixed' }}>
      <tbody>
        {Object.entries(values).map(([field, value]) => (
          <tr key={field}>
            <td className="ui-cell-mono" style={{ width: '26%' }}>{field}</td>
            <td><Scalar value={value} /></td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

/* The marker is the entire record of the value, by design: an audit row is
   immutable and kept indefinitely, so a secret written here could never be
   cleaned up. */
const SENSITIVE_WORDING = {
  '<set>': 'set for the first time',
  '<changed>': 'changed',
  '<cleared>': 'cleared',
}

function SensitiveList({ sensitive }) {
  return (
    <ul className="m-0 p-0 flex flex-col gap-1" style={{ listStyle: 'none' }}>
      {sensitive.map(({ field, change }) => (
        <li key={field} className="flex items-center gap-2 text-[12.5px]">
          <span className="ui-cell-mono">{field}</span>
          <span style={{ color: 'var(--text-secondary)' }}>
            {SENSITIVE_WORDING[change] || change}
          </span>
          <span className="ui-meta">— value not recorded</span>
        </li>
      ))}
    </ul>
  )
}

function LinkDelta({ links }) {
  return (
    <div className="flex flex-col gap-2">
      {Object.entries(links).map(([name, delta]) => (
        <div key={name} className="flex flex-col gap-1">
          <span className="ui-meta ui-cell-mono">{name}</span>
          {(delta.attached || []).map((item) => (
            <span
              key={`a-${item.id}`}
              className="flex items-center gap-1.5 text-[12.5px]"
              style={{ color: 'var(--success)' }}
            >
              <Link2 size={11} aria-hidden="true" />
              attached {item.label || `#${item.id}`}
            </span>
          ))}
          {(delta.detached || []).map((item) => (
            <span
              key={`d-${item.id}`}
              className="flex items-center gap-1.5 text-[12.5px]"
              style={{ color: 'var(--danger)' }}
            >
              <Link2Off size={11} aria-hidden="true" />
              detached {item.label || `#${item.id}`}
            </span>
          ))}
        </div>
      ))}
    </div>
  )
}

/* Device lists from credential.devices.assign, which the ORM listener cannot
   see because that endpoint writes the join table with Core statements. */
function DeviceList({ title, rows, tone, icon }) {
  if (!rows?.length) return null
  return (
    <Section title={`${title} (${rows.length})`} icon={icon} tone={tone}>
      <div className="flex flex-wrap gap-1.5">
        {rows.map((r) => (
          <span key={r.device_id} className="ui-badge"
            style={{ background: 'var(--bg-hover)', color: 'var(--text-secondary)' }}>
            {r.device || `#${r.device_id}`}
          </span>
        ))}
      </div>
    </Section>
  )
}

const HANDLED = new Set([
  'values', 'changed', 'sensitive', 'links', '_withheld',
  'attached', 'detached', 'replaced_ssh',
])

export default function EventDetail({ event }) {
  const detail = event.detail || {}

  if (detail._withheld) {
    return (
      <div
        className="flex items-start gap-2 p-3 text-[12.5px]"
        style={{
          background: 'var(--bg-elevated)',
          border: '1px solid var(--border)',
          borderRadius: 'var(--r-md)',
          color: 'var(--text-secondary)',
        }}
      >
        <EyeOff size={14} className="shrink-0 mt-[1px]" aria-hidden="true" />
        <span>
          {detail._withheld}. The event itself — who acted, what they acted on
          and the outcome — is shown above.
        </span>
      </div>
    )
  }

  const rest = Object.fromEntries(
    Object.entries(detail).filter(([k]) => !HANDLED.has(k))
  )

  return (
    <div className="flex flex-col gap-4">
      {detail.changed && (
        <Section title="What changed" icon={ArrowRight}>
          <ChangeTable changed={detail.changed} />
        </Section>
      )}

      {detail.values && (
        <Section
          title={event.action?.endsWith('.delete') ? 'Final state before deletion' : 'Values'}
        >
          <ValueTable values={detail.values} />
        </Section>
      )}

      {detail.sensitive?.length > 0 && (
        <Section title="Secret fields" icon={Lock} tone="var(--warning)">
          <SensitiveList sensitive={detail.sensitive} />
        </Section>
      )}

      {detail.links && (
        <Section title="Credential links" icon={Link2}>
          <LinkDelta links={detail.links} />
        </Section>
      )}

      <DeviceList title="Attached" rows={detail.attached} icon={Link2}
        tone="var(--success)" />
      <DeviceList title="Detached" rows={detail.detached} icon={Link2Off}
        tone="var(--danger)" />

      {detail.replaced_ssh?.length > 0 && (
        <Section title="Displaced SSH profiles" icon={Link2Off} tone="var(--warning)">
          <ul className="m-0 p-0 flex flex-col gap-1" style={{ listStyle: 'none' }}>
            {detail.replaced_ssh.map((r) => (
              <li key={r.device_id} className="text-[12.5px]"
                style={{ color: 'var(--text-secondary)' }}>
                <strong style={{ color: 'var(--text-primary)' }}>{r.device}</strong>
                {' no longer uses '}
                <span className="ui-cell-mono">{r.previous_credential}</span>
              </li>
            ))}
          </ul>
        </Section>
      )}

      {Object.keys(rest).length > 0 && (
        <Section title="Context">
          <ValueTable values={rest} />
        </Section>
      )}

      {/* The row's position and fingerprint, so a finding can quote them. */}
      <Section title="Chain" icon={Hash}>
        <table className="ui-table ui-table-dense" style={{ tableLayout: 'fixed' }}>
          <tbody>
            <tr>
              <td className="ui-cell-mono" style={{ width: '26%' }}>seq</td>
              <td className="ui-num">{event.seq}</td>
            </tr>
            <tr>
              <td className="ui-cell-mono">recorded</td>
              <td>{fmtDateTime(event.occurred_at)}</td>
            </tr>
            <tr>
              <td className="ui-cell-mono">row_hash</td>
              <td className="ui-cell-mono text-[11px]" style={{ wordBreak: 'break-all' }}>
                {event.row_hash}
              </td>
            </tr>
            <tr>
              <td className="ui-cell-mono">prev_hash</td>
              <td className="ui-cell-mono text-[11px]" style={{ wordBreak: 'break-all' }}>
                {event.prev_hash}
              </td>
            </tr>
          </tbody>
        </table>
      </Section>
    </div>
  )
}
