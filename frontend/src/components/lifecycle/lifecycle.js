/** EoL/EoS status (Task 8.4), most severe first. */
export const LIFECYCLE_STATUS = {
  end_of_support: { tone: 'danger', label: 'Past end of support' },
  end_of_sale: { tone: 'warning', label: 'Past end of sale' },
  announced: { tone: 'accent', label: 'EoL announced' },
  supported: { tone: 'success', label: 'Supported' },
  unknown: { tone: 'neutral', label: 'No record' },
}

/** Inventory filter values understood by the device query. */
export const LIFECYCLE_FILTERS = [
  { value: '', label: 'Any lifecycle' },
  { value: 'end_of_support', label: 'Past end of support' },
  { value: 'end_of_sale', label: 'Past end of sale' },
  { value: 'announced', label: 'EoL announced' },
  { value: 'eos_within', label: 'End of sale within N days' },
  { value: 'eol_within', label: 'End of support within N days' },
  { value: 'any', label: 'Has a lifecycle record' },
  { value: 'none', label: 'No lifecycle record' },
]

export function fmtDay(d) {
  return d ? String(d).slice(0, 10) : '—'
}
