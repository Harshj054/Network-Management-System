import { deviceName } from '../../utils/device'
/**
 * Which selected devices would lose an existing SSH profile.
 *
 * Lives apart from the picker component so both the create dialog and the
 * assign dialog can call it without importing a component, and so the picker
 * file exports only a component (which is what keeps fast refresh working).
 *
 * The one-SSH-credential-per-device rule is not cosmetic: the SSH terminal
 * and the config worker each resolve a single SSH credential for a device, so
 * attaching a second one displaces the first.
 */
export function conflictsFor(devices, selectedIds, credentialId) {
  const chosen = new Set(selectedIds)
  return devices
    .filter((d) => chosen.has(d.id))
    .map((d) => {
      const other = (d.credentials || []).find(
        (c) => c.type === 'ssh' && c.id !== credentialId
      )
      return other ? { device: deviceName(d), previous: other.name } : null
    })
    .filter(Boolean)
}
