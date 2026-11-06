/**
 * What to call a device on screen: the name an administrator gave it, then what
 * the device reports, then its address.
 */
export function deviceName(device) {
  return (
    device?.display_name?.trim()
    || device?.hostname?.trim()
    || device?.ip_address
    || ''
  )
}

/** A named device's text for a name column, or null when it has no name at all. */
export function deviceAlias(device) {
  return device?.display_name?.trim() || device?.hostname?.trim() || null
}

/** IPv4 to a sortable number, or null for anything else. */
export function ipv4ToNumber(ip) {
  const parts = String(ip).trim().split('.')
  if (parts.length !== 4) return null
  let n = 0
  for (const part of parts) {
    if (!/^\d{1,3}$/.test(part) || Number(part) > 255) return null
    n = n * 256 + Number(part)
  }
  return n
}
