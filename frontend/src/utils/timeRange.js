/* Chart time ranges (RFP #23). 1H and 6H read raw samples; Day, Week, Month
   and Year are rolling windows ending now, served from the 5-minute, hourly
   and daily summaries. Every label is in IST, the organisation timezone. */

export const ORG_TZ = 'Asia/Kolkata'

export const TIME_RANGES = [
  { key: '1h', label: '1H', hours: 1 },
  { key: '6h', label: '6H', hours: 6 },
  { key: 'day', label: 'Day', hours: 24, preset: 'day' },
  { key: 'week', label: 'Week', hours: 168, preset: 'week' },
  { key: 'month', label: 'Month', hours: 720, preset: 'month' },
  { key: 'year', label: 'Year', hours: 8760, preset: 'year' },
]

export const PRESET_RANGES = TIME_RANGES.filter((r) => r.preset)

export const TIER_LABEL = {
  raw: '1-minute', '5m': '5-minute', '1h': 'hourly', '1d': 'daily',
}

export function findRange(key) {
  return TIME_RANGES.find((r) => r.key === key) ?? TIME_RANGES[0]
}

/** Query parameters for /metrics/series and /metrics/aggregate*. */
export function rangeParams(range) {
  if (range.preset) return { preset: range.preset }
  const end = new Date()
  return {
    start: new Date(end.getTime() - range.hours * 3600000).toISOString(),
    end: end.toISOString(),
  }
}

const FMT = {
  time: { hour: '2-digit', minute: '2-digit', hour12: false },
  dayTime: { weekday: 'short', hour: '2-digit', minute: '2-digit', hour12: false },
  date: { day: 'numeric', month: 'short' },
  dateTime: { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false },
  full: { day: 'numeric', month: 'short', year: 'numeric' },
}

function fmt(iso, opts) {
  return new Date(iso).toLocaleString('en-IN', { timeZone: ORG_TZ, ...opts })
}

/** Axis label for a bucket, coarser as the range widens. */
export function fmtTick(iso, rangeKey) {
  if (rangeKey === '1h' || rangeKey === '6h' || rangeKey === 'day') return fmt(iso, FMT.time)
  if (rangeKey === 'week') return fmt(iso, FMT.dayTime)
  return fmt(iso, FMT.date)
}

/** Tooltip heading: the bucket's start, precise enough for its width. */
export function fmtBucket(iso, tier) {
  if (tier === '1d') return `${fmt(iso, FMT.full)} (IST day)`
  return `${fmt(iso, FMT.dateTime)} IST`
}
