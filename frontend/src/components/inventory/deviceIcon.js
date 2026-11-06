import {
  Server, Monitor, Terminal, Router, Printer, HardDrive, Shield,
  Network, Wifi, Smartphone, HelpCircle,
} from 'lucide-react'

/**
 * Classifies a device into an icon type.
 *
 * A user-assigned `device_type` wins outright — it is someone stating what the
 * thing is, which beats any guess. Only when a device is untagged do we infer:
 * `vendor` is authoritative when the fingerprinter managed to read one, and
 * `os_info` is the fallback because it is populated far more often. Everything
 * else lands on a generic server rather than guessing.
 *
 * `deviceIconKey` returns a plain string and `DEVICE_ICONS` maps it to a
 * component. Splitting it that way keeps the classification pure and testable,
 * and keeps callers from constructing a component during render.
 */

export const DEVICE_ICONS = {
  server: Server,
  desktop: Monitor,
  shell: Terminal,
  network: Router,
  printer: Printer,
  storage: HardDrive,
  firewall: Shield,
  // Added for user-assigned roles. `network` above already means "routing
  // gear" generically; these split it into the specific roles a user can pick.
  router: Router,
  switch: Network,
  access_point: Wifi,
  phone: Smartphone,
  other: HelpCircle,
}

/**
 * Role -> icon key. Mostly identity; `pc` reuses the existing `desktop` glyph
 * rather than adding a duplicate entry.
 */
const TYPE_KEYS = {
  router: 'router',
  switch: 'switch',
  access_point: 'access_point',
  firewall: 'firewall',
  server: 'server',
  pc: 'desktop',
  phone: 'phone',
  printer: 'printer',
  other: 'other',
}

const VENDOR_KEYS = {
  linux: 'shell',
  microsoft: 'desktop',
  hp: 'printer',
  siemens: 'storage',
  cisco: 'network',
  juniper: 'network',
  arista: 'network',
  mikrotik: 'network',
  fortinet: 'firewall',
}

/* Checked in order; first match wins. */
const OS_PATTERNS = [
  [/windows|microsoft/i, 'desktop'],
  [/linux|ubuntu|debian|centos|red\s?hat|fedora/i, 'shell'],
  [/cisco|ios|junos|routeros|edgeos|mikrotik/i, 'network'],
  [/fortigate|fortios|palo\s?alto|firewall/i, 'firewall'],
  [/jetdirect|printer|laserjet/i, 'printer'],
  [/esx|vmware|hyper-v|proxmox/i, 'storage'],
  [/solaris|hp-ux|aix|bsd/i, 'server'],
]

/** @returns {keyof DEVICE_ICONS} */
export function deviceIconKey(device) {
  const type = device?.device_type
  if (type && TYPE_KEYS[type]) return TYPE_KEYS[type]

  const vendor = (device?.vendor || '').trim().toLowerCase()
  if (vendor && VENDOR_KEYS[vendor]) return VENDOR_KEYS[vendor]

  const os = device?.os_info || ''
  if (os) {
    for (const [pattern, key] of OS_PATTERNS) {
      if (pattern.test(os)) return key
    }
  }

  return 'server'
}
