import { useEffect, useRef, useState } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import DeviceCard from './DeviceCard'

const ROW_HEIGHT = 168

/** Grid view that draws only the rows currently on screen. */
export default function VirtualDeviceGrid({
  devices, selectedIds, scanningIds, scanAllLoading, scanResults, statusOf,
  onToggleSelect, onScan, onOpen, onOpenWebUi, onDelete, onRename, menuExtras,
}) {
  const scrollRef = useRef(null)
  const [columns, setColumns] = useState(4)

  useEffect(() => {
    const el = scrollRef.current
    if (!el) return undefined
    const measure = () => setColumns(Math.max(1, Math.min(6, Math.floor(el.clientWidth / 260)) || 1))
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  const rowCount = Math.ceil(devices.length / columns)
  const virtualizer = useVirtualizer({
    count: rowCount,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => ROW_HEIGHT,
    overscan: 3,
  })

  return (
    <div ref={scrollRef} style={{ height: '100%', overflow: 'auto' }}>
      <div style={{ height: virtualizer.getTotalSize(), position: 'relative', width: '100%' }}>
        {virtualizer.getVirtualItems().map((row) => {
          const start = row.index * columns
          return (
            <div
              key={row.key}
              style={{
                position: 'absolute', top: 0, left: 0, width: '100%',
                height: row.size, transform: `translateY(${row.start}px)`,
                display: 'grid', gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`,
                gap: 12, padding: '6px 12px', boxSizing: 'border-box',
              }}
            >
              {devices.slice(start, start + columns).map((d) => (
                <DeviceCard
                  key={d.id}
                  device={d}
                  status={statusOf(d)}
                  isSelected={selectedIds.has(d.id)}
                  isScanning={scanningIds.has(d.id)}
                  scanDisabled={scanAllLoading}
                  scanResult={scanResults[d.id]}
                  onToggleSelect={onToggleSelect}
                  onScan={onScan}
                  onOpen={onOpen}
                  onOpenWebUi={onOpenWebUi}
                  onDelete={onDelete}
                  onRename={onRename}
                  menuExtras={menuExtras}
                />
              ))}
            </div>
          )
        })}
      </div>
    </div>
  )
}
