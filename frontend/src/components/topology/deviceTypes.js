import {
  Router,
  Network,
  Wifi,
  Shield,
  Server,
  Monitor,
  Smartphone,
  Printer,
  HelpCircle,
} from 'lucide-react'

/**
 * The device roles a user can assign on the designed canvas.
 *
 * `key` matches the `DeviceType` Literal in the backend's device schema
 * exactly — snake_case on the wire, title-case only for display. The list is
 * the single source of truth for the role menu, the designed node icon, and
 * anywhere else a role needs rendering.
 *
 * A device with no role is not "other": `null` means nobody has classified it
 * yet, while `other` is a deliberate choice.
 */
export const DEVICE_TYPES = [
  { key: 'router', label: 'Router', icon: Router },
  { key: 'switch', label: 'Switch', icon: Network },
  { key: 'access_point', label: 'Access point', icon: Wifi },
  { key: 'firewall', label: 'Firewall', icon: Shield },
  { key: 'server', label: 'Server', icon: Server },
  { key: 'pc', label: 'PC', icon: Monitor },
  { key: 'phone', label: 'Phone', icon: Smartphone },
  { key: 'printer', label: 'Printer', icon: Printer },
  { key: 'other', label: 'Other', icon: HelpCircle },
]

const BY_KEY = Object.fromEntries(DEVICE_TYPES.map((t) => [t.key, t]))

/** @returns {{key, label, icon}|null} */
export function deviceTypeInfo(key) {
  return key ? BY_KEY[key] || null : null
}

export function deviceTypeLabel(key) {
  return deviceTypeInfo(key)?.label || null
}
