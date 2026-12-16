import { deviceName } from '../../utils/device'
import { ScanLine, ExternalLink, Trash2, Pencil, Globe, ShieldAlert } from 'lucide-react'
import { Card, StatusBadge, Tag, Value, Button, ActionMenu } from '../ui'
import { DEVICE_ICONS, deviceIconKey } from './deviceIcon'
import MaintenanceBadge from '../maintenance/MaintenanceBadge'

/**
 * One device as a card. Presentation only — every value comes from the same
 * `filtered` collection List View renders, and every action is the handler
 * Inventory already owns.
 *
 * Field policy matches the agreed plan: the IP is the primary identifier and
 * hostname always renders (falling back to N/A exactly as the table cell
 * does), while vendor/model appear only when populated — on this inventory
 * they are empty on ~96% of assets, and three N/A rows per card is noise, not
 * consistency.
 */
export default function DeviceCard({
  device,
  status,
  isSelected,
  isScanning,
  scanDisabled,
  scanResult,
  onToggleSelect,
  onScan,
  onOpen,
  onOpenWebUi,
  onDelete,
  onRename,
  menuExtras,
}) {
  const Icon = DEVICE_ICONS[deviceIconKey(device)]
  const label = deviceName(device)
  const vendorModel = [device.vendor, device.model].filter(Boolean).join(' · ')

  // Same contract as the table's action cells: anything interactive inside a
  // navigable container stops the click from reaching the container.
  const stop = (e) => e.stopPropagation()

  return (
    <Card
      interactive
      onClick={() => onOpen(device.id)}
      className="inv-card p-3 flex flex-col gap-2"
      data-selected={isSelected || undefined}
      aria-label={`Device ${device.ip_address}`}
    >
      {/* Header: selection · type · status · actions */}
      <div className="flex items-center gap-2">
        <span onClick={stop} className="flex shrink-0">
          <input
            type="checkbox"
            className="ui-check"
            checked={isSelected}
            onChange={() => onToggleSelect(device.id)}
            aria-label={`Select ${label}`}
          />
        </span>

        <Icon size={15} className="shrink-0" style={{ color: 'var(--text-muted)' }} aria-hidden="true" />

        <StatusBadge status={status || 'unknown'} />
        <MaintenanceBadge deviceId={device.id} compact />

        <span onClick={stop} className="ml-auto shrink-0 flex">
          <ActionMenu
            label={`Actions for ${label}`}
            items={[
              {
                label: 'Open device',
                icon: ExternalLink,
                onSelect: () => onOpen(device.id),
              },
              ...(onOpenWebUi ? [{
                label: 'Open web UI',
                icon: Globe,
                onSelect: () => onOpenWebUi(device.id),
              }] : []),
              ...(onRename ? [{
                label: 'Edit device name',
                icon: Pencil,
                onSelect: () => onRename(device),
              }] : []),
              ...(menuExtras ? menuExtras(device) : []),
              {
                label: 'Delete device',
                icon: Trash2,
                danger: true,
                separatorBefore: true,
                onSelect: () => onDelete(device),
              },
            ]}
          />
        </span>
      </div>

      {/* Identity: IP is the primary visual anchor */}
      <div className="min-w-0">
        <p
          className="font-mono font-semibold truncate leading-tight m-0"
          style={{ fontSize: 14, color: 'var(--text-primary)' }}
          title={device.ip_address}
        >
          {device.ip_address}
          {device.is_critical && (
            <span className="inv-critical" title="Critical infrastructure">
              <ShieldAlert size={13} aria-label="Critical infrastructure" />
            </span>
          )}
        </p>
        <p className="text-[12px] truncate m-0 mt-0.5" style={{ color: 'var(--text-secondary)' }}>
          <Value>{device.display_name || device.hostname}</Value>
        </p>
        <p
          className="ui-meta font-mono truncate m-0 mt-1"
          title={device.os_info || undefined}
        >
          {status === 'up'
            ? (device.os_info || 'Pending poll')
            : <Value>{null}</Value>}
        </p>
        {vendorModel && (
          <p className="ui-meta truncate m-0 mt-0.5" title={vendorModel}>{vendorModel}</p>
        )}
      </div>

      {/* Footer: SNMP · credentials · scan */}
      <div className="flex items-center gap-1.5 mt-auto pt-2" style={{ borderTop: '1px solid var(--border-subtle)' }}>
        <StatusBadge status={device.snmp_status === 'on' ? 'on' : 'off'} dot={false} />

        {device.credential_names?.length
          ? (
            <span className="flex items-center gap-1 min-w-0">
              <Tag>{device.credential_names[0]}</Tag>
              {device.credential_names.length > 1 && <Tag>+{device.credential_names.length - 1}</Tag>}
            </span>
          )
          : <span className="ui-meta truncate">No credential</span>}

        <span onClick={stop} className="ml-auto shrink-0 flex">
          <Button
            size="sm"
            variant="ghost"
            icon={ScanLine}
            loading={isScanning}
            disabled={scanDisabled}
            onClick={() => onScan(device.id)}
            title="Force scan this device"
            style={scanResult
              ? { color: scanResult.status === 'up' ? 'var(--success)' : 'var(--danger)' }
              : undefined}
          >
            Scan
          </Button>
        </span>
      </div>
    </Card>
  )
}
