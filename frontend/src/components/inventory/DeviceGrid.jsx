import DeviceCard from './DeviceCard'

/**
 * Grid presentation of the inventory.
 *
 * Deliberately holds no state and derives nothing: `devices` is the exact
 * `filtered` array List View renders, already searched, filtered and sorted by
 * Inventory. Every callback is Inventory's existing handler. Swapping views
 * therefore preserves search, filters, sort and selection for free — none of
 * that state is view-scoped.
 */
export default function DeviceGrid({
  devices,
  selectedIds,
  scanningIds,
  scanAllLoading,
  scanResults,
  onToggleSelect,
  onScan,
  onOpen,
  onOpenWebUi,
  onDelete,
  onRename,
  menuExtras,
}) {
  return (
    <div className="inv-grid">
      {devices.map((d) => (
        <DeviceCard
          key={d.id}
          device={d}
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
}
