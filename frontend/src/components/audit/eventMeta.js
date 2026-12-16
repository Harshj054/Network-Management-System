import {
  LogIn, LogOut, ShieldAlert, Server, KeyRound, Bell, SlidersHorizontal,
  Terminal, FileCode2, Radar, Activity, FileDown, ShieldCheck, UserCog,
  Archive, HelpCircle, ClipboardCheck, FileText, Timer, Gauge, BellOff, Settings2,
  Wrench, Target, Cable, Network, Workflow, Sigma, Inbox, Filter, Users, Clock,
  BellRing, Volume2, MessageSquareWarning, Binary,
  Columns3, Map as MapIcon, MapPin, Shapes, Image as ImageIcon, Route, Waypoints, CalendarClock,
  Hourglass, Boxes, LayoutDashboard, LayoutGrid, Target as TargetIcon, FolderOutput, CalendarRange,
  ServerCog, Split, ShieldOff,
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
  polling: { icon: Timer, label: 'Polling' },
  polling_policy: { icon: Timer, label: 'Polling settings' },
  polling_profile: { icon: Timer, label: 'Polling profiles' },
  polling_profile_window: { icon: Timer, label: 'Polling profiles' },
  metrics: { icon: Activity, label: 'Metric summaries' },
  threshold_profile: { icon: Gauge, label: 'Threshold profiles' },
  threshold_level: { icon: Gauge, label: 'Threshold levels' },
  threshold_binding: { icon: Gauge, label: 'Thresholds' },
  suppression_rule: { icon: BellOff, label: 'Suppression rules' },
  alarm_settings: { icon: Settings2, label: 'Alarm settings' },
  alarm: { icon: Bell, label: 'Alarms' },
  maintenance: { icon: Wrench, label: 'Maintenance' },
  maintenance_window: { icon: Wrench, label: 'Maintenance windows' },
  sla_definition: { icon: Target, label: 'SLAs' },
  sla_target: { icon: Target, label: 'SLA targets' },
  link_group: { icon: Network, label: 'Link groups' },
  link_member: { icon: Cable, label: 'Link group members' },
  rule: { icon: Workflow, label: 'Rules' },
  baseline_profile: { icon: Sigma, label: 'Dynamic thresholds' },
  event_source: { icon: Inbox, label: 'Event sources' },
  classification_rule: { icon: Filter, label: 'Event classification rules' },
  team: { icon: Users, label: 'Teams' },
  team_member: { icon: Users, label: 'Team members' },
  assignment_rule: { icon: Workflow, label: 'Assignment rules' },
  deadline_policy: { icon: Clock, label: 'Deadline policies' },
  stakeholder_rule: { icon: Users, label: 'Stakeholder rules' },
  notification_channel: { icon: BellRing, label: 'Notification channels' },
  notification_policy: { icon: BellRing, label: 'Notification policies' },
  notification_preference: { icon: Volume2, label: 'Alert sound settings' },
  notification_inbox: { icon: MessageSquareWarning, label: 'Pop-up alerts' },
  notification: { icon: BellRing, label: 'Notifications' },
  syslog_filter: { icon: Filter, label: 'Saved syslog filters' },
  telnet: { icon: Terminal, label: 'Telnet sessions' },
  snmp: { icon: Binary, label: 'SNMP' },
  custom_field: { icon: Columns3, label: 'Custom fields' },
  inventory: { icon: Columns3, label: 'Inventory fields' },
  subnet: { icon: Network, label: 'Subnets' },
  topology_settings: { icon: CalendarClock, label: 'Topology schedule' },
  topology: { icon: Waypoints, label: 'Topology discovery' },
  topology_map: { icon: MapIcon, label: 'Network maps' },
  map_shape: { icon: Shapes, label: 'Map shapes' },
  map_asset: { icon: ImageIcon, label: 'Map images' },
  site: { icon: MapPin, label: 'Sites' },
  site_link: { icon: Route, label: 'Site links' },
  geo: { icon: MapPin, label: 'Geographic view' },
  // Phase 8
  lifecycle: { icon: Hourglass, label: 'Lifecycle (EoL / EoS)' },
  lifecycle_record: { icon: Hourglass, label: 'Lifecycle records' },
  virt: { icon: Boxes, label: 'Virtualisation' },
  virt_connection: { icon: Boxes, label: 'Hypervisor connections' },
  // Phase 9
  dashboard: { icon: LayoutDashboard, label: 'Dashboards' },
  dashboard_widget: { icon: LayoutGrid, label: 'Dashboard widgets' },
  kpi: { icon: TargetIcon, label: 'KPIs' },
  delivery_target: { icon: FolderOutput, label: 'Report delivery targets' },
  report_target: { icon: FolderOutput, label: 'Report delivery targets' },
  report_schedule: { icon: CalendarRange, label: 'Report schedules' },
  // Phase 10
  poller_node: { icon: ServerCog, label: 'Poller nodes' },
  poller_assignment: { icon: Split, label: 'Poller assignments' },
  ot: { icon: ShieldOff, label: 'OT edges' },
}

/* Only where the namespace icon would actively mislead. */
const EXACT = {
  'auth.login.failed': ShieldAlert,
  'auth.login.denied': ShieldAlert,
  'auth.access.denied': ShieldAlert,
  'auth.logout': LogOut,
  'ssh.session.denied': ShieldAlert,
  'ssh.session.failed': ShieldAlert,
  'telnet.session.denied': ShieldAlert,
  'telnet.session.failed': ShieldAlert,
  'audit.export': FileDown,
  'poller.failover': ServerCog,
  'poller.recovered': ServerCog,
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
  'discovery.scan.stop': 'Discovery scan stopped',
  'device.ping': 'Device pinged',
  'device.traceroute': 'Route traced',
  'device.webui.open': 'Web UI opened',
  'poller.start': 'Collection started',
  'poller.stop': 'Collection stopped',
  'compliance.run': 'Compliance evaluated',
  'compliance.waiver.create': 'Waiver approved',
  'compliance.waiver.revoke': 'Waiver revoked',
  'service.start': 'Service started',
  'report.generate': 'Report issued',
  'report.download': 'Report downloaded',
  'polling.poll_now': 'Poll requested',
  'metrics.rollup_rebuild': 'Summaries rebuilt',
  'alarm.unsuppress': 'Alarm unsuppressed',
  'maintenance.end': 'Maintenance ended early',
  'event_source.rotate_key': 'Event source API key rotated',
  'event_source.poll': 'Event source polled',
  'alarm.note': 'Alarm note added',
  'telnet.session.open': 'Telnet session opened',
  'telnet.session.close': 'Telnet session closed',
  'telnet.session.failed': 'Telnet session failed',
  'telnet.session.denied': 'Telnet access denied',
  'notification.channel.test': 'Notification channel tested',
  'notification.popup.ack': 'Pop-up alert acknowledged',
  'snmp.walk': 'SNMP walk',
  'device.monitor': 'Reachability monitor started',
  'device.custom_fields.update': 'Custom field values changed',
  'inventory.fields.import': 'Custom field values imported from CSV',
  'inventory.field.values_cleared': 'Custom field values cleared',
  'device.services.scan': 'Services and protocols detected',
  'topology.discover': 'Topology discovery run',
  'topology.discover.scheduled': 'Scheduled topology discovery run',
  'topology.map.export': 'Network map exported',
  'topology.map.import': 'Network map imported',
  'geo.locations.from_text': 'Coordinates set from device locations',
  'lifecycle.import': 'Lifecycle records imported from CSV',
  'lifecycle.eox_sync': 'Lifecycle dates fetched from Cisco EoX',
  'virt.connection.test': 'Hypervisor connection tested',
  'virt.connection.poll': 'Hypervisor connection polled',
  'dashboard.layout': 'Dashboard layout changed',
  'dashboard.export': 'Dashboard exported',
  'kpi.create': 'KPI created',
  'kpi.update': 'KPI updated',
  'kpi.delete': 'KPI deleted',
  'report_target.test': 'Report delivery target tested',
  'report_schedule.run': 'Scheduled report run',
  'poller_node.create': 'Poller node added',
  'poller_node.update': 'Poller node changed',
  'poller_node.delete': 'Poller node removed',
  'poller_node.rotate_token': 'Rotated poller token',
  'poller_node.release_lease': 'Released poller lease',
  'poller_assignment.create': 'Poller assignment added',
  'poller_assignment.update': 'Poller assignment changed',
  'poller_assignment.delete': 'Poller assignment removed',
  'poller.failover': 'Poller failed over',
  'poller.recovered': 'Poller recovered',
  'ot.bundle.export': 'Exported OT edge bundle',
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
  if (objectType === 'maintenance_window') return '/maintenance'
  if (['sla_definition', 'sla_target', 'link_group', 'link_member'].includes(objectType)) return '/sla'
  if (objectType === 'rule') return '/thresholds?tab=rules'
  if (objectType === 'baseline_profile') return '/thresholds?tab=dynamic'
  if (['event_source', 'classification_rule'].includes(objectType)) return '/event-sources'
  if (['team', 'team_member', 'assignment_rule', 'deadline_policy', 'stakeholder_rule'].includes(objectType)) return '/workflow'
  if (['notification_channel', 'notification_policy'].includes(objectType)) return '/notifications'
  if (objectType === 'syslog_filter') return '/logs'
  if (objectType === 'custom_field') return '/inventory'
  if (['subnet', 'topology_settings', 'topology', 'topology_map', 'map_shape', 'map_asset',
    'site', 'site_link'].includes(objectType)) return '/topology'
  if (objectType === 'lifecycle_record') return '/lifecycle'
  if (objectType === 'virt_connection') return '/inventory?view=virt&connections=1'
  if (objectType === 'dashboard') return `/dashboards/${objectId}`
  if (objectType === 'dashboard_widget') return '/dashboards'
  if (objectType === 'kpi') return '/kpis'
  if (['delivery_target', 'report_schedule'].includes(objectType)) return '/reports?tab=schedules'
  if (['poller_node', 'poller_assignment'].includes(objectType)) return '/polling?tab=remote'
  return null
}
