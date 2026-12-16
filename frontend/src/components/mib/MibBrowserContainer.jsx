import { deviceName } from '../../utils/device'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Binary, ChevronsDownUp, ChevronsUpDown, Clock, Loader2, RefreshCw, Radio,
} from 'lucide-react'
import api from '../../api'
import TreeNode from './TreeNode'
import WalkPanel from './WalkPanel'
import {
  MIB_TREE, DEFAULT_EXPANDED, ancestorsOf, collectFolderOids, filterTree,
  isLeaf, withVendorBranch,
} from '../../data/mibTree'
import {
  Button, Card, CardHeader, Callout, EmptyState, PageHeader, SearchInput,
  Switch, friendlyError,
} from '../ui'

const REFRESH_OPTIONS = [
  { value: 5000, label: 'every 5s' },
  { value: 10000, label: 'every 10s' },
  { value: 30000, label: 'every 30s' },
]

/** Access levels get a colour so read-write objects stand out from read-only. */
const ACCESS_TONE = {
  'read-only': { bg: 'var(--bg-hover)', fg: 'var(--text-secondary)' },
  'read-write': { bg: 'var(--warning-dim)', fg: 'var(--warning)' },
  'not-accessible': { bg: 'var(--bg-hover)', fg: 'var(--text-muted)' },
}

/** Small labelled row used throughout the metadata card. */
function MetaRow({ label, children, mono = false }) {
  return (
    <div className="flex flex-col gap-1 min-w-0">
      <span className="ui-eyebrow">{label}</span>
      <span
        className={`min-w-0 break-words ${mono ? 'font-mono' : ''}`}
        style={{ fontSize: mono ? 12 : 12.5, color: 'var(--text-primary)' }}
      >
        {children}
      </span>
    </div>
  )
}

/**
 * Two-column MIB browser.
 *
 * Left  — searchable, collapsible MIB tree (static, from data/mibTree.js).
 * Right — device selector, metadata for the selected node, and a live value
 *         card that reads the OID from the chosen device over SNMP.
 *
 * Expansion state lives here rather than in TreeNode so that search can open
 * the path to a hit and the expand/collapse-all controls stay cheap.
 */
export default function MibBrowserContainer() {
  // ---- Tree state ---------------------------------------------------------
  const [query, setQuery] = useState('')
  const [expanded, setExpanded] = useState(() => new Set(DEFAULT_EXPANDED))
  const [selected, setSelected] = useState(null)
  // Instance suffix for columnar objects (ifInOctets needs an interface index).
  const [instance, setInstance] = useState('1')

  // ---- Device / SNMP state ------------------------------------------------
  const [devices, setDevices] = useState([])
  const [devicesError, setDevicesError] = useState(false)
  const [selectedIp, setSelectedIp] = useState('')
  const [targetQuery, setTargetQuery] = useState('')
  const [targetError, setTargetError] = useState('')
  const [community, setCommunity] = useState('public')

  const [result, setResult] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  const [autoRefresh, setAutoRefresh] = useState(false)
  const [interval, setIntervalMs] = useState(10000)

  // Lets an in-flight request be cancelled when the selection changes, so a
  // slow reply for the previous OID can never overwrite a newer one.
  const requestRef = useRef(null)
  // An unreachable device takes ~9s to time out, which outlasts the 5s
  // cadence. Auto-refresh consults this so ticks are skipped rather than
  // queued behind a request that is still waiting on the agent.
  const inFlightRef = useRef(false)

  // ---- Device list --------------------------------------------------------
  useEffect(() => {
    let cancelled = false
    api.get('/devices')
      .then((r) => {
        if (cancelled) return
        const list = Array.isArray(r.data) ? r.data : []
        // SNMP-capable devices first — those are the ones that will answer.
        const sorted = [...list].sort((a, b) => {
          const rank = (d) => (d.snmp_status === 'ok' ? 0 : d.status === 'up' ? 1 : 2)
          return rank(a) - rank(b) || (deviceName(a)).localeCompare(deviceName(b))
        })
        setDevices(sorted)
        setDevicesError(false)
        if (sorted.length > 0) setSelectedIp((cur) => cur || sorted[0].ip_address)
      })
      .catch(() => { if (!cancelled) setDevicesError(true) })
    return () => { cancelled = true }
  }, [])

  // ---- Vendor branches ----------------------------------------------------
  // Generated from the MIBs in backend/mibs/ and an order of magnitude bigger
  // than the curated tree, so they are fetched as their own chunk after the
  // page is interactive rather than bundled into it. The tree renders without
  // them and gains the branch when it arrives.
  const [tree, setTree] = useState(MIB_TREE)
  useEffect(() => {
    let cancelled = false
    import('../../data/mibTreeFortinet')
      .then(({ FORTINET_BRANCH }) => {
        if (!cancelled) setTree((cur) => withVendorBranch(cur, FORTINET_BRANCH))
      })
      .catch(() => { /* the curated tree is still fully usable without it */ })
    return () => { cancelled = true }
  }, [])

  // ---- Search -------------------------------------------------------------
  const { nodes: visibleNodes, matches } = useMemo(
    () => filterTree(tree, query),
    [query, tree]
  )

  // While searching, open everything that survived the filter so hits are
  // visible without clicking; restore the manual state when the query clears.
  const manualExpanded = useRef(expanded)
  useEffect(() => {
    if (query.trim()) {
      setExpanded(new Set(collectFolderOids(visibleNodes)))
    } else {
      setExpanded(manualExpanded.current)
    }
  }, [query, visibleNodes])

  const toggleNode = useCallback((oid) => {
    setExpanded((prev) => {
      const next = new Set(prev)
      if (next.has(oid)) next.delete(oid)
      else next.add(oid)
      if (!query.trim()) manualExpanded.current = next
      return next
    })
  }, [query])

  const expandAll = () => {
    const all = new Set(collectFolderOids(tree))
    manualExpanded.current = all
    setExpanded(all)
  }

  const collapseAll = () => {
    const none = new Set()
    manualExpanded.current = none
    setExpanded(none)
  }

  const selectNode = useCallback((node) => {
    setSelected(node)
    setResult(null)
    setError('')
    // Keep the path to the selection open once the search is cleared.
    // Searched against `tree`, not the module default — a node in a lazily
    // grafted vendor branch has no ancestors in the curated tree.
    const trail = ancestorsOf(node.oid, tree)
    if (trail) {
      manualExpanded.current = new Set([...manualExpanded.current, ...trail])
    }
  }, [tree])

  // The OID actually sent to the device: columnar objects need an instance.
  const effectiveOid = useMemo(() => {
    if (!selected || !isLeaf(selected)) return null
    if (!selected.columnar) return selected.oid
    const suffix = instance.trim()
    return suffix ? `${selected.oid}.${suffix}` : null
  }, [selected, instance])

  // ---- SNMP fetch ---------------------------------------------------------
  const fetchValue = useCallback(async () => {
    if (!selectedIp || !effectiveOid) return

    requestRef.current?.abort()
    const controller = new AbortController()
    requestRef.current = controller

    setLoading(true)
    inFlightRef.current = true
    setError('')
    try {
      const r = await api.get('/v1/snmp/get', {
        params: { ip: selectedIp, oid: effectiveOid, community: community || 'public' },
        signal: controller.signal,
      })
      setResult(r.data)
    } catch (err) {
      if (err.name === 'CanceledError' || err.code === 'ERR_CANCELED') return
      setResult(null)
      setError(friendlyError(err, 'The SNMP request failed. Please try again.'))
    } finally {
      if (requestRef.current === controller) {
        setLoading(false)
        inFlightRef.current = false
        requestRef.current = null
      }
    }
  }, [selectedIp, effectiveOid, community])

  /* The search bar replaces the device dropdown: Enter or the orange button
     resolves what was typed to one device and makes it the SNMP target. */
  const applyTarget = useCallback((text) => {
    const q = String(text || '').trim().toLowerCase()
    if (!q) {
      setTargetError('Enter an IP address or hostname.')
      return
    }
    const exactIp = devices.find((d) => d.ip_address.toLowerCase() === q)
    const exactName = devices.find((d) => [d.hostname, d.display_name, deviceName(d)]
      .some((v) => String(v || '').toLowerCase() === q))
    const partial = devices.find((d) => [d.ip_address, d.hostname, d.display_name, deviceName(d)]
      .some((v) => String(v || '').toLowerCase().includes(q)))
    const device = exactIp || exactName || partial
    if (!device) {
      setTargetError('No device matches that IP address or hostname.')
      return
    }
    setTargetError('')
    setTargetQuery(`${deviceName(device)} — ${device.ip_address}`)
    setSelectedIp(device.ip_address)
    // Re-applying the current target should still refresh its value.
    if (device.ip_address === selectedIp && effectiveOid) fetchValue()
  }, [devices, selectedIp, effectiveOid, fetchValue])

  // Read automatically whenever the leaf or the target device changes.
  useEffect(() => {
    if (selectedIp && effectiveOid) fetchValue()
    return () => requestRef.current?.abort()
  }, [selectedIp, effectiveOid]) // eslint-disable-line react-hooks/exhaustive-deps

  // Auto-refresh. Re-created whenever the cadence or the request target
  // changes, and always torn down on unmount so no timer outlives the page.
  useEffect(() => {
    if (!autoRefresh || !selectedIp || !effectiveOid) return undefined
    const id = setInterval(() => {
      if (!inFlightRef.current) fetchValue()
    }, interval)
    return () => clearInterval(id)
  }, [autoRefresh, interval, fetchValue, selectedIp, effectiveOid])

  const leafSelected = selected && isLeaf(selected)
  const accessTone = ACCESS_TONE[selected?.access] || ACCESS_TONE['read-only']
  const targetDevice = devices.find((d) => d.ip_address === selectedIp)

  return (
    /* 4rem: the shell's top padding (24px) plus the footer and its gap (40px). */
    <div className="flex flex-col" style={{ height: 'calc(100vh - 4rem)' }}>
      <PageHeader
        title="MIB Browser"
        subtitle="Explore the SNMP object tree and read live values from any device."
        leading={<Binary size={20} style={{ color: 'var(--accent-text)' }} aria-hidden="true" />}
      />

      {/* Two columns: 35% tree / 65% detail, each scrolling independently. */}
      <div
        className="grid gap-4 min-h-0 flex-1"
        style={{ gridTemplateColumns: 'minmax(280px, 35%) 1fr' }}
      >
        {/* ------------------------------------------------------ COLUMN 1 */}
        <Card className="flex flex-col min-h-0 overflow-hidden p-0">
          <div
            className="flex flex-col gap-2 p-3 shrink-0"
            style={{ borderBottom: '1px solid var(--border)' }}
          >
            <SearchInput
              value={query}
              onChange={setQuery}
              placeholder="Filter by name or OID…"
              ariaLabel="Filter MIB tree"
            />
            <div className="flex items-center justify-between gap-2">
              <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                {query.trim()
                  ? `${matches.size} match${matches.size === 1 ? '' : 'es'}`
                  : 'MIB-II · HOST-RESOURCES · enterprises'}
              </span>
              <div className="flex items-center gap-1">
                <Button variant="ghost" size="sm" icon={ChevronsUpDown} onClick={expandAll}>
                  Expand
                </Button>
                <Button variant="ghost" size="sm" icon={ChevronsDownUp} onClick={collapseAll}>
                  Collapse
                </Button>
              </div>
            </div>
          </div>

          <nav className="flex-1 min-h-0 overflow-auto p-2" aria-label="MIB tree">
            {visibleNodes.length === 0 ? (
              <EmptyState
                title="No matching objects"
                description={`Nothing in the loaded MIBs matches "${query}".`}
                action={
                  <Button variant="secondary" size="sm" onClick={() => setQuery('')}>
                    Clear filter
                  </Button>
                }
              />
            ) : (
              <ul role="tree" style={{ margin: 0, padding: 0, listStyle: 'none' }}>
                {visibleNodes.map((node) => (
                  <TreeNode
                    key={node.oid}
                    node={node}
                    expanded={expanded}
                    onToggle={toggleNode}
                    onSelect={selectNode}
                    selectedOid={selected?.oid}
                    highlighted={matches}
                  />
                ))}
              </ul>
            )}
          </nav>
        </Card>

        {/* ------------------------------------------------------ COLUMN 2 */}
        <div className="flex flex-col gap-4 min-h-0 overflow-auto pr-0.5">
          {/* Device selector */}
          <Card className="p-3.5 shrink-0">
            <div className="flex flex-wrap items-start gap-3">
              <div className="flex flex-col gap-1 min-w-[220px] flex-1">
                <label className="ui-eyebrow" htmlFor="mib-target-search">Target device</label>
                <SearchInput
                  id="mib-target-search"
                  value={targetQuery}
                  onChange={(v) => { setTargetQuery(v); setTargetError('') }}
                  onClear={() => { setTargetQuery(''); setTargetError('') }}
                  onSearch={applyTarget}
                  placeholder="Search IP or hostname, then press Enter…"
                  ariaLabel="Target device IP or hostname"
                  searchLabel=""
                  searchAriaLabel="Apply target device"
                  submitClassName="mib-target-submit"
                  className="mib-target-search w-full"
                  disabled={devices.length === 0}
                />
                <div className="ui-meta mt-0.5 truncate" title={targetDevice ? `${deviceName(targetDevice)} — ${targetDevice.ip_address}` : undefined}>
                  {targetDevice ? (
                    <>
                      Target: <span style={{ color: 'var(--text-primary)' }}>{deviceName(targetDevice)}</span>
                      {' · '}<span className="font-mono">{targetDevice.ip_address}</span>
                      {targetDevice.snmp_status !== 'ok' && ' · SNMP unverified'}
                    </>
                  ) : (devices.length === 0 ? 'No devices available' : 'No target selected')}
                </div>
                {targetError && <p className="ui-error-text">{targetError}</p>}
              </div>
              <div className="flex flex-col gap-1" style={{ width: 160 }}>
                <label className="ui-eyebrow" htmlFor="mib-community">Community</label>
                <input
                  id="mib-community"
                  className="ui-input"
                  value={community}
                  onChange={(e) => setCommunity(e.target.value)}
                  placeholder="public"
                  autoComplete="off"
                />
              </div>
            </div>
            {devicesError && (
              <Callout tone="danger" className="mt-3">
                The device list could not be loaded. Reload the page to try again.
              </Callout>
            )}
          </Card>

          {!selected ? (
            <Card className="flex-1 flex items-center justify-center p-6">
              <EmptyState
                icon={Binary}
                title="Select an object"
                description="Pick a leaf node from the tree to see its definition and read its current value from the selected device."
              />
            </Card>
          ) : (
            <>
              {/* Metadata card */}
              <Card className="p-4 shrink-0">
                <CardHeader title="Object definition" />
                <h2
                  className="mt-2 mb-3 truncate"
                  style={{ fontSize: 17, fontWeight: 600, color: 'var(--text-primary)' }}
                >
                  {selected.name}
                </h2>
                <div className="grid gap-3.5" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))' }}>
                  <MetaRow label="OID" mono>{selected.oid}</MetaRow>
                  <MetaRow label="Syntax">{selected.type}</MetaRow>
                  <MetaRow label="Access">
                    <span
                      className="ui-badge"
                      style={{ background: accessTone.bg, color: accessTone.fg }}
                    >
                      {selected.access}
                    </span>
                  </MetaRow>
                  <MetaRow label="Kind">{leafSelected ? 'Scalar / column' : 'Container'}</MetaRow>
                </div>
                <div className="mt-3.5">
                  <MetaRow label="Description">{selected.description}</MetaRow>
                </div>
              </Card>

              {/* Live value card — leaves only */}
              {leafSelected && (
                <Card className="p-4 shrink-0">
                  <CardHeader
                    title="Live value"
                    action={
                      <div className="flex items-center gap-2.5">
                        <Switch
                          checked={autoRefresh}
                          onChange={setAutoRefresh}
                          label="Auto-refresh"
                        />
                        <select
                          className="ui-select"
                          style={{ width: 118 }}
                          value={interval}
                          onChange={(e) => setIntervalMs(Number(e.target.value))}
                          disabled={!autoRefresh}
                          aria-label="Auto-refresh interval"
                        >
                          {REFRESH_OPTIONS.map((o) => (
                            <option key={o.value} value={o.value}>{o.label}</option>
                          ))}
                        </select>
                        <Button
                          variant="secondary"
                          size="sm"
                          icon={RefreshCw}
                          loading={loading}
                          onClick={fetchValue}
                          disabled={!selectedIp || !effectiveOid}
                        >
                          Refresh now
                        </Button>
                      </div>
                    }
                  />

                  {/* Columnar objects are not readable without an instance index. */}
                  {selected.columnar && (
                    <div className="flex items-end gap-3 mt-3.5">
                      <div className="flex flex-col gap-1" style={{ width: 150 }}>
                        <label className="ui-eyebrow" htmlFor="mib-instance">Instance index</label>
                        <input
                          id="mib-instance"
                          className="ui-input font-mono"
                          value={instance}
                          onChange={(e) => setInstance(e.target.value)}
                          placeholder="1"
                          inputMode="numeric"
                        />
                      </div>
                      <p className="ui-help pb-1.5">
                        This object is a table column — the index selects the row (e.g. the interface).
                      </p>
                    </div>
                  )}

                  <div className="mt-3.5">
                    {!selectedIp ? (
                      <Callout tone="info">
                        Select a target device to read this object.
                      </Callout>
                    ) : !effectiveOid ? (
                      <Callout tone="warning">
                        Enter an instance index to read {selected.name}.
                      </Callout>
                    ) : error ? (
                      <Callout tone="danger">{error}</Callout>
                    ) : loading && !result ? (
                      <div
                        className="flex items-center gap-2.5 py-6 justify-center"
                        style={{ color: 'var(--text-secondary)' }}
                      >
                        <Loader2 size={16} className="animate-spin" aria-hidden="true" />
                        <span style={{ fontSize: 12.5 }}>
                          Querying {selectedIp} over SNMP…
                        </span>
                      </div>
                    ) : result ? (
                      <>
                        <div
                          className="rounded-lg px-4 py-3.5"
                          style={{ background: 'var(--bg-hover)', border: '1px solid var(--border-subtle)' }}
                        >
                          <p
                            className="font-mono break-words"
                            style={{ fontSize: 19, color: 'var(--text-primary)', lineHeight: 1.35 }}
                          >
                            {result.value === '' ? '(empty)' : result.value}
                          </p>
                        </div>
                        <div
                          className="flex flex-wrap items-center gap-x-4 gap-y-1.5 mt-3"
                          style={{ fontSize: 11, color: 'var(--text-muted)' }}
                        >
                          <span className="flex items-center gap-1.5">
                            <Radio size={11} aria-hidden="true" />
                            {result.ip}
                          </span>
                          <span className="font-mono">{result.oid}</span>
                          <span>{result.data_type}</span>
                          <span className="flex items-center gap-1.5">
                            <Clock size={11} aria-hidden="true" />
                            {new Date(result.timestamp).toLocaleTimeString()}
                          </span>
                          {loading && (
                            <span className="flex items-center gap-1.5" style={{ color: 'var(--accent-text)' }}>
                              <Loader2 size={11} className="animate-spin" aria-hidden="true" />
                              refreshing
                            </span>
                          )}
                        </div>
                      </>
                    ) : null}
                  </div>
                </Card>
              )}

              {/* Walk the selected subtree (or any OID typed in). Keyed by node so
                  choosing another one starts from its OID. */}
              <WalkPanel key={selected.oid} ip={selectedIp} community={community} oid={selected.oid} />
            </>
          )}
        </div>
      </div>
    </div>
  )
}
