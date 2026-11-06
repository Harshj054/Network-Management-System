const KIND_LABEL = { subnet: 'Subnet', range: 'Range', ip: 'IP', device: 'Device' }

export function entryKindLabel(kind) {
  return KIND_LABEL[kind] || 'Entry'
}

export function entryText(entry) {
  if (entry.device_id) return entry.device_label || `Device #${entry.device_id}`
  return (entry.value || '').replace('-', ' to ')
}

/** A short line saying what a group covers, for lists and headers. */
export function groupSummary(group, shown = 2) {
  const included = group.entries.filter((e) => !e.exclude)
  const first = included.slice(0, shown).map(entryText).join(', ')
  const more = included.length - shown
  return more > 0 ? `${first}, +${more} more` : first
}

/** Break pasted text into entries. The server makes the final call on each. */
export function splitEntries(text) {
  return text
    .replace(/\s+to\s+/gi, '-')
    .replace(/\s*[-–—]\s*/g, '-')
    .split(/[\s,;]+/)
    .filter(Boolean)
}
