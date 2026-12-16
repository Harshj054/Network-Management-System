import { Callout } from '../ui'

/**
 * One row per CSV header: the header, a sample value and the target it maps
 * to (IP address, a standard field, a custom field, or Ignore). Targets come
 * from POST /inventory/fields/csv/preview. Shared by Discovery and the
 * Inventory custom-field import (Task 6.1).
 */
export default function CsvColumnMapper({ headers, sample = [], targets, mapping, onChange, disabled, requireIp = true }) {
  const used = new Set(Object.values(mapping).filter(Boolean))
  const hasIp = Object.values(mapping).includes('ip')
  return (
    <div>
      <table className="ui-table" style={{ fontSize: 12 }}>
        <thead>
          <tr>
            <th scope="col">CSV column</th>
            <th scope="col">Example</th>
            <th scope="col">Maps to</th>
          </tr>
        </thead>
        <tbody>
          {headers.map((h, i) => (
            <tr key={`${h}-${i}`}>
              <td className="ui-cell-primary">{h || <em>column {i + 1}</em>}</td>
              <td className="ui-meta font-mono truncate" style={{ maxWidth: 200 }}>{sample[i] || ''}</td>
              <td>
                <select
                  className="ui-input"
                  aria-label={`Target for column ${h || i + 1}`}
                  value={mapping[i] || ''}
                  disabled={disabled}
                  onChange={(e) => onChange({ ...mapping, [i]: e.target.value || null })}
                >
                  <option value="">Ignore</option>
                  {targets.map((t) => (
                    <option key={t.value} value={t.value} disabled={used.has(t.value) && mapping[i] !== t.value}>
                      {t.kind === 'custom' ? `Custom: ${t.label}` : t.label}
                    </option>
                  ))}
                </select>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {requireIp && !hasIp && (
        <div className="mt-2"><Callout tone="warning">Map one column to “IP address”.</Callout></div>
      )}
    </div>
  )
}

