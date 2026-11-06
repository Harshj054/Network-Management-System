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
