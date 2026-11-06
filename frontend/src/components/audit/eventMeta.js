import {
  LogIn, LogOut, ShieldAlert, Server, KeyRound, Bell, SlidersHorizontal,
  Terminal, FileCode2, Radar, Activity, FileDown, ShieldCheck, UserCog,
  Archive, HelpCircle, ClipboardCheck, FileText,
} from 'lucide-react'

/**
 * How an action is presented.
 *
 * Keyed by namespace rather than by full action name: the action vocabulary
 * is read from the data (`GET /audit/actions`), so an action added on the
 * server must not become unlabelled or iconless in the UI. Anything
 * unrecognised falls back to its namespace, then to a neutral default.
 */
const NAMESPACE = {
  auth: { icon: LogIn, label: 'Authentication' },
  device: { icon: Server, label: 'Devices' },
  credential: { icon: KeyRound, label: 'Credentials' },
  alert: { icon: Bell, label: 'Alerts' },
  alert_rule: { icon: SlidersHorizontal, label: 'Alert rules' },
  user: { icon: UserCog, label: 'Users' },
  config: { icon: FileCode2, label: 'Configuration' },
  config_backup: { icon: Archive, label: 'Config backups' },
  ssh: { icon: Terminal, label: 'SSH sessions' },
  agent_script: { icon: FileCode2, label: 'Agent scripts' },
  discovery: { icon: Radar, label: 'Discovery' },
  poller: { icon: Activity, label: 'Collection' },
  audit: { icon: ShieldCheck, label: 'Audit' },
  compliance: { icon: ClipboardCheck, label: 'Compliance' },
  report: { icon: FileText, label: 'Reports' },
  service: { icon: Activity, label: 'Service' },
}

/* Only where the namespace icon would actively mislead. */
const EXACT = {
  'auth.login.failed': ShieldAlert,
  'auth.login.denied': ShieldAlert,
  'auth.access.denied': ShieldAlert,
  'auth.logout': LogOut,
  'ssh.session.denied': ShieldAlert,
  'ssh.session.failed': ShieldAlert,
  'audit.export': FileDown,
}

export function namespaceOf(action) {
  return String(action || '').split('.')[0]
}

export function actionIcon(action) {
  return EXACT[action] || NAMESPACE[namespaceOf(action)]?.icon || HelpCircle
}

export function namespaceLabel(ns) {
  return NAMESPACE[ns]?.label || ns
}

/** Namespaces present in the data, ordered for the filter dropdown. */
export function namespacesFrom(actions) {
  const seen = new Map()
  for (const { action, count } of actions) {
    const ns = namespaceOf(action)
    seen.set(ns, (seen.get(ns) || 0) + count)
  }
  return [...seen.entries()]
    .map(([key, count]) => ({ key, count, label: namespaceLabel(key) }))
    .sort((a, b) => a.label.localeCompare(b.label))
}

/**
 * "device.update" -> "Device updated".
 *
 * Generated rather than tabulated, for the same reason as the icons: a new
 * action on the server should read correctly here without a UI change.
 */
const VERB = {
  create: 'created', update: 'updated', delete: 'deleted',
  login: 'signed in', logout: 'signed out', denied: 'denied',
  failed: 'failed', open: 'opened', close: 'closed',
  start: 'started', stop: 'stopped', trigger: 'triggered',
  view: 'viewed', download: 'downloaded', export: 'exported',
  verified: 'verified', anchored: 'anchored', assign: 'assigned',
  initialised: 'initialised',
}

/**
 * Phrases for actions whose generated form reads badly.
 *
 * The generator composes "<subject> <verb>", which works for
 * "device.update" -> "Device updated" and fails for "auth.login" ->
 * "Authentication signed in". Kept small and explicitly a override list:
 * anything absent still renders from the generator, so a new action on the
 * server is never blank here.
 */
const EXACT_LABEL = {
  'auth.login': 'Signed in',
  'auth.logout': 'Signed out',
  'auth.login.failed': 'Sign-in failed',
  'auth.login.denied': 'Sign-in denied',
  'auth.access.denied': 'Access denied',
  'audit.export': 'Trail exported',
  'audit.chain.verified': 'Chain verified',
  'audit.chain.anchored': 'Chain anchored',
  'audit.trail.initialised': 'Trail started',
  'credential.devices.assign': 'Devices assigned',
  'ssh.session.open': 'SSH session opened',
  'ssh.session.close': 'SSH session closed',
  'ssh.session.failed': 'SSH session failed',
  'ssh.session.denied': 'SSH access denied',
  'config.backup.trigger': 'Backup requested',
  'config.view': 'Config viewed',
  'agent_script.download': 'Setup script downloaded',
  'discovery.scan.start': 'Discovery scan started',
  'poller.start': 'Collection started',
  'poller.stop': 'Collection stopped',
  'compliance.run': 'Compliance evaluated',
  'compliance.waiver.create': 'Waiver approved',
  'compliance.waiver.revoke': 'Waiver revoked',
  'service.start': 'Service started',
  'report.generate': 'Report issued',
  'report.download': 'Report downloaded',
}

export function describeAction(action) {
  if (EXACT_LABEL[action]) return EXACT_LABEL[action]
  const parts = String(action || '').split('.')
  if (parts.length < 2) return action || 'unknown'
  const subject = namespaceLabel(parts[0])
  const tail = parts.slice(1)
  const verb = VERB[tail[tail.length - 1]]
  if (!verb) return `${subject}: ${tail.join(' ')}`
  const qualifier = tail.slice(0, -1).filter((t) => !VERB[t]).join(' ')
  return qualifier
    ? `${subject} ${qualifier} ${verb}`
    : `${subject.replace(/s$/, '')} ${verb}`
}

export const OUTCOME_STYLE = {
  success: { background: 'var(--bg-hover)', color: 'var(--text-secondary)' },
  failure: { background: 'var(--danger-dim)', color: 'var(--danger)' },
  denied: { background: 'var(--warning-dim)', color: 'var(--warning)' },
}

/* Where an audited object lives in the UI, for the "open" link on a row. */
export function objectLink(objectType, objectId) {
  if (!objectId) return null
  if (objectType === 'device') return `/inventory/${objectId}`
  if (objectType === 'credential') return '/credentials'
  return null
}
