/** Base shimmer block. */
export default function Skeleton({ width = '100%', height = 12, radius, className = '', style }) {
  return (
    <span
      className={`ui-skeleton block ${className}`}
      aria-hidden="true"
      style={{ width, height, borderRadius: radius ?? 'var(--r-sm)', ...style }}
    />
  )
}

/**
 * Table placeholder that mirrors the real row rhythm, so content does not
 * jump when the request resolves.
 */
export function TableSkeleton({ rows = 8, columns = 5, dense = false }) {
  return (
    <div role="status" aria-label="Loading table data">
      <div
        className="flex items-center gap-4 px-4"
        style={{
          height: dense ? 32 : 38,
          background: 'var(--bg-elevated)',
          borderBottom: '1px solid var(--border)',
        }}
      >
        {Array.from({ length: columns }).map((_, i) => (
          <Skeleton key={i} width={i === 0 ? 90 : `${Math.max(50, 130 - i * 12)}px`} height={8} />
        ))}
      </div>
      {Array.from({ length: rows }).map((_, r) => (
        <div
          key={r}
          className="flex items-center gap-4 px-4"
          style={{
            height: dense ? 34 : 44,
            borderBottom: '1px solid var(--border-subtle)',
            opacity: Math.max(0.25, 1 - r * 0.09),
          }}
        >
          {Array.from({ length: columns }).map((_, c) => (
            <Skeleton key={c} width={c === 0 ? 90 : `${Math.max(48, 120 - c * 10)}px`} height={9} />
          ))}
        </div>
      ))}
    </div>
  )
}

/** Placeholder for a row of metric tiles. */
export function MetricSkeleton({ count = 6 }) {
  return (
    <div
      className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-3"
      role="status"
      aria-label="Loading metrics"
    >
      {Array.from({ length: count }).map((_, i) => (
        <div key={i} className="card-glass p-4">
          <div className="flex items-center justify-between mb-3">
            <Skeleton width={64} height={8} />
            <Skeleton width={26} height={26} radius="var(--r-md)" />
          </div>
          <Skeleton width={54} height={22} />
          <Skeleton width={80} height={8} className="mt-2.5" />
        </div>
      ))}
    </div>
  )
}

/** Placeholder for a panel with a heading and stacked rows. */
export function PanelSkeleton({ rows = 4, height = 220 }) {
  return (
    <div className="card-glass p-5" style={{ minHeight: height }} role="status" aria-label="Loading">
      <Skeleton width={110} height={8} />
      <div className="mt-4 space-y-2.5">
        {Array.from({ length: rows }).map((_, i) => (
          <Skeleton key={i} height={30} radius="var(--r-md)" style={{ opacity: 1 - i * 0.15 }} />
        ))}
      </div>
    </div>
  )
}
