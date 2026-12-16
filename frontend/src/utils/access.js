/* Pages an auditor does not get. Their work is in Inventory, Topology and Audit. */
const AUDITOR_HIDDEN = new Set(['/', '/discovery', '/credentials', '/mib', '/alerts', '/logs'])

export function isAuditor(user) {
  return user?.role === 'auditor'
}

/** Whether this account has no such page. Used by routing, the menu and search. */
export function hiddenFromUser(user, path) {
  return isAuditor(user) && AUDITOR_HIDDEN.has(path)
}

/** Where this account lands. Never a hidden page, or the route guard would loop. */
export function homePath(user) {
  return isAuditor(user) ? '/inventory' : '/'
}

/** Which Reports tabs this account has: on-demand reports cover the whole
    estate (not for accounts limited to their groups); schedules are for admins
    (edit) and auditors (read). */
export function reportAccess(user) {
  return {
    reports: Boolean(user) && !user.restricted,
    schedules: ['admin', 'auditor'].includes(user?.role),
  }
}
