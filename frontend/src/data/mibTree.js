/**
 * Curated MIB-II tree (RFC 1213) plus the HOST-RESOURCES and UCD-SNMP branches
 * this NMS already polls.
 *
 * Shipping a static tree keeps the browser usable with zero server round-trips
 * and no MIB compiler in the stack. Every node carries the metadata the detail
 * pane renders:
 *
 *   name        short object name (ifInOctets)
 *   oid         numeric OID, no leading dot
 *   type        SMI syntax, or 'Folder' for containers
 *   access      read-only | read-write | not-accessible
 *   description one-line summary of what the object holds
 *   children    present on containers only — a node without children is a leaf
 *
 * Leaf OIDs ending in `.0` are scalars and can be read with a plain GET.
 * Columnar objects (inside a table) need an instance suffix appended before
 * they return a value; `columnar: true` tells the UI to say so.
 */

const FOLDER = 'Folder'

export const MIB_TREE = [
  {
    name: 'iso',
    oid: '1',
    type: FOLDER,
    access: 'not-accessible',
    description: 'ISO-assigned root of the global OID namespace.',
    children: [
      {
        name: 'org.dod.internet',
        oid: '1.3.6.1',
        type: FOLDER,
        access: 'not-accessible',
        description: 'The internet subtree — everything an SNMP agent exposes lives below here.',
        children: [
          {
            name: 'mgmt.mib-2',
            oid: '1.3.6.1.2.1',
            type: FOLDER,
            access: 'not-accessible',
            description: 'MIB-II (RFC 1213): the standard objects every SNMP agent implements.',
            children: [
              {
                name: 'system',
                oid: '1.3.6.1.2.1.1',
                type: FOLDER,
                access: 'not-accessible',
                description: 'Identity, uptime and contact details of the managed device.',
                children: [
                  {
                    name: 'sysDescr',
                    oid: '1.3.6.1.2.1.1.1.0',
                    type: 'OctetString',
                    access: 'read-only',
                    description: 'Vendor description of the hardware, OS and networking software.',
                  },
                  {
                    name: 'sysObjectID',
                    oid: '1.3.6.1.2.1.1.2.0',
                    type: 'ObjectIdentifier',
                    access: 'read-only',
                    description: "Vendor's authoritative identification of the device model.",
                  },
                  {
                    name: 'sysUpTime',
                    oid: '1.3.6.1.2.1.1.3.0',
                    type: 'TimeTicks',
                    access: 'read-only',
                    description: 'Time since the network management portion of the system was last re-initialised.',
                  },
                  {
                    name: 'sysContact',
                    oid: '1.3.6.1.2.1.1.4.0',
                    type: 'OctetString',
                    access: 'read-write',
                    description: 'Contact person for this managed node, together with how to reach them.',
                  },
                  {
                    name: 'sysName',
                    oid: '1.3.6.1.2.1.1.5.0',
                    type: 'OctetString',
                    access: 'read-write',
                    description: "Administratively assigned name — by convention the node's fully-qualified domain name.",
                  },
                  {
                    name: 'sysLocation',
                    oid: '1.3.6.1.2.1.1.6.0',
                    type: 'OctetString',
                    access: 'read-write',
                    description: 'Physical location of this node (e.g. "DC1, rack 12").',
                  },
                  {
                    name: 'sysServices',
                    oid: '1.3.6.1.2.1.1.7.0',
                    type: 'Integer32',
                    access: 'read-only',
                    description: 'Bitmask of the OSI layers at which this node offers services.',
                  },
                ],
              },
              {
                name: 'interfaces',
                oid: '1.3.6.1.2.1.2',
                type: FOLDER,
                access: 'not-accessible',
                description: 'Per-interface configuration, state and traffic counters.',
                children: [
                  {
                    name: 'ifNumber',
                    oid: '1.3.6.1.2.1.2.1.0',
                    type: 'Integer32',
                    access: 'read-only',
                    description: 'Number of network interfaces present on this system.',
                  },
                  {
                    name: 'ifTable',
                    oid: '1.3.6.1.2.1.2.2',
                    type: FOLDER,
                    access: 'not-accessible',
                    description: 'One row per interface. Append the interface index to any column below.',
                    children: [
                      {
                        name: 'ifIndex',
                        oid: '1.3.6.1.2.1.2.2.1.1',
                        type: 'Integer32',
                        access: 'read-only',
                        columnar: true,
                        description: 'Unique value identifying each interface.',
                      },
                      {
                        name: 'ifDescr',
                        oid: '1.3.6.1.2.1.2.2.1.2',
                        type: 'OctetString',
                        access: 'read-only',
                        columnar: true,
                        description: 'Textual name of the interface (e.g. "GigabitEthernet0/1").',
                      },
                      {
                        name: 'ifType',
                        oid: '1.3.6.1.2.1.2.2.1.3',
                        type: 'Integer32',
                        access: 'read-only',
                        columnar: true,
                        description: 'Interface type per IANAifType (6 = ethernetCsmacd, 24 = softwareLoopback).',
                      },
                      {
                        name: 'ifMtu',
                        oid: '1.3.6.1.2.1.2.2.1.4',
                        type: 'Integer32',
                        access: 'read-only',
                        columnar: true,
                        description: 'Size of the largest datagram that can be sent on the interface.',
                      },
                      {
                        name: 'ifSpeed',
                        oid: '1.3.6.1.2.1.2.2.1.5',
                        type: 'Gauge32',
                        access: 'read-only',
                        columnar: true,
                        description: "Estimate of the interface's current bandwidth in bits per second.",
                      },
                      {
                        name: 'ifPhysAddress',
                        oid: '1.3.6.1.2.1.2.2.1.6',
                        type: 'OctetString',
                        access: 'read-only',
                        columnar: true,
                        description: 'Interface address at the protocol layer below IP — typically the MAC address.',
                      },
                      {
                        name: 'ifAdminStatus',
                        oid: '1.3.6.1.2.1.2.2.1.7',
                        type: 'Integer32',
                        access: 'read-write',
                        columnar: true,
                        description: 'Desired interface state: 1 = up, 2 = down, 3 = testing.',
                      },
                      {
                        name: 'ifOperStatus',
                        oid: '1.3.6.1.2.1.2.2.1.8',
                        type: 'Integer32',
                        access: 'read-only',
                        columnar: true,
                        description: 'Current operational state: 1 = up, 2 = down, 3 = testing.',
                      },
                      {
                        name: 'ifInOctets',
                        oid: '1.3.6.1.2.1.2.2.1.10',
                        type: 'Counter32',
                        access: 'read-only',
                        columnar: true,
                        description: 'Total octets received on the interface, including framing characters.',
                      },
                      {
                        name: 'ifInErrors',
                        oid: '1.3.6.1.2.1.2.2.1.14',
                        type: 'Counter32',
                        access: 'read-only',
                        columnar: true,
                        description: 'Inbound packets that contained errors preventing delivery to a higher layer.',
                      },
                      {
                        name: 'ifOutOctets',
                        oid: '1.3.6.1.2.1.2.2.1.16',
                        type: 'Counter32',
                        access: 'read-only',
                        columnar: true,
                        description: 'Total octets transmitted out of the interface, including framing characters.',
                      },
                      {
                        name: 'ifOutErrors',
                        oid: '1.3.6.1.2.1.2.2.1.20',
                        type: 'Counter32',
                        access: 'read-only',
                        columnar: true,
                        description: 'Outbound packets that could not be transmitted because of errors.',
                      },
                    ],
                  },
                ],
              },
              {
                name: 'ip',
                oid: '1.3.6.1.2.1.4',
                type: FOLDER,
                access: 'not-accessible',
                description: 'IP layer configuration and datagram counters.',
                children: [
                  {
                    name: 'ipForwarding',
                    oid: '1.3.6.1.2.1.4.1.0',
                    type: 'Integer32',
                    access: 'read-write',
                    description: 'Whether this entity forwards datagrams: 1 = forwarding (router), 2 = not-forwarding (host).',
                  },
                  {
                    name: 'ipDefaultTTL',
                    oid: '1.3.6.1.2.1.4.2.0',
                    type: 'Integer32',
                    access: 'read-write',
                    description: 'Default TTL inserted into datagrams originated here when the transport supplies none.',
                  },
                  {
                    name: 'ipInReceives',
                    oid: '1.3.6.1.2.1.4.3.0',
                    type: 'Counter32',
                    access: 'read-only',
                    description: 'Total input datagrams received from all interfaces, errors included.',
                  },
                  {
                    name: 'ipInDiscards',
                    oid: '1.3.6.1.2.1.4.8.0',
                    type: 'Counter32',
                    access: 'read-only',
                    description: 'Input datagrams discarded for reasons other than a problem with the datagram (e.g. no buffer space).',
                  },
                  {
                    name: 'ipOutRequests',
                    oid: '1.3.6.1.2.1.4.10.0',
                    type: 'Counter32',
                    access: 'read-only',
                    description: 'Datagrams supplied to IP by local protocols for transmission.',
                  },
                ],
              },
              {
                name: 'icmp',
                oid: '1.3.6.1.2.1.5',
                type: FOLDER,
                access: 'not-accessible',
                description: 'ICMP message counters.',
                children: [
                  {
                    name: 'icmpInMsgs',
                    oid: '1.3.6.1.2.1.5.1.0',
                    type: 'Counter32',
                    access: 'read-only',
                    description: 'Total ICMP messages received, including those counted as errors.',
                  },
                  {
                    name: 'icmpInEchos',
                    oid: '1.3.6.1.2.1.5.8.0',
                    type: 'Counter32',
                    access: 'read-only',
                    description: 'ICMP Echo (request) messages received.',
                  },
                  {
                    name: 'icmpOutMsgs',
                    oid: '1.3.6.1.2.1.5.14.0',
                    type: 'Counter32',
                    access: 'read-only',
                    description: 'Total ICMP messages this entity attempted to send.',
                  },
                ],
              },
              {
                name: 'tcp',
                oid: '1.3.6.1.2.1.6',
                type: FOLDER,
                access: 'not-accessible',
                description: 'TCP connection state and segment counters.',
                children: [
                  {
                    name: 'tcpActiveOpens',
                    oid: '1.3.6.1.2.1.6.5.0',
                    type: 'Counter32',
                    access: 'read-only',
                    description: 'Transitions directly from CLOSED to SYN-SENT — outbound connection attempts.',
                  },
                  {
                    name: 'tcpCurrEstab',
                    oid: '1.3.6.1.2.1.6.9.0',
                    type: 'Gauge32',
                    access: 'read-only',
                    description: 'Connections currently in ESTABLISHED or CLOSE-WAIT.',
                  },
                  {
                    name: 'tcpRetransSegs',
                    oid: '1.3.6.1.2.1.6.12.0',
                    type: 'Counter32',
                    access: 'read-only',
                    description: 'Segments retransmitted — a useful health signal for a congested link.',
                  },
                ],
              },
              {
                name: 'udp',
                oid: '1.3.6.1.2.1.7',
                type: FOLDER,
                access: 'not-accessible',
                description: 'UDP datagram counters.',
                children: [
                  {
                    name: 'udpInDatagrams',
                    oid: '1.3.6.1.2.1.7.1.0',
                    type: 'Counter32',
                    access: 'read-only',
                    description: 'UDP datagrams delivered to UDP users.',
                  },
                  {
                    name: 'udpNoPorts',
                    oid: '1.3.6.1.2.1.7.2.0',
                    type: 'Counter32',
                    access: 'read-only',
                    description: 'Datagrams received for which there was no application at the destination port.',
                  },
                ],
              },
              {
                name: 'host',
                oid: '1.3.6.1.2.1.25',
                type: FOLDER,
                access: 'not-accessible',
                description: 'HOST-RESOURCES-MIB (RFC 2790): CPU, storage, memory and running software.',
                children: [
                  {
                    name: 'hrSystemUptime',
                    oid: '1.3.6.1.2.1.25.1.1.0',
                    type: 'TimeTicks',
                    access: 'read-only',
                    description: 'Time since the host was last initialised — the OS uptime, not the agent uptime.',
                  },
                  {
                    name: 'hrSystemNumUsers',
                    oid: '1.3.6.1.2.1.25.1.5.0',
                    type: 'Gauge32',
                    access: 'read-only',
                    description: 'User sessions currently logged in.',
                  },
                  {
                    name: 'hrSystemProcesses',
                    oid: '1.3.6.1.2.1.25.1.6.0',
                    type: 'Gauge32',
                    access: 'read-only',
                    description: 'Process contexts currently loaded or running.',
                  },
                  {
                    name: 'hrMemorySize',
                    oid: '1.3.6.1.2.1.25.2.2.0',
                    type: 'Integer32',
                    access: 'read-only',
                    description: 'Amount of physical read-write main memory, in kilobytes.',
                  },
                  {
                    name: 'hrStorageDescr',
                    oid: '1.3.6.1.2.1.25.2.3.1.3',
                    type: 'OctetString',
                    access: 'read-only',
                    columnar: true,
                    description: 'Description of a storage area — a mount point, physical memory or swap.',
                  },
                  {
                    name: 'hrStorageSize',
                    oid: '1.3.6.1.2.1.25.2.3.1.5',
                    type: 'Integer32',
                    access: 'read-only',
                    columnar: true,
                    description: 'Size of the storage area, in units of hrStorageAllocationUnits.',
                  },
                  {
                    name: 'hrStorageUsed',
                    oid: '1.3.6.1.2.1.25.2.3.1.6',
                    type: 'Integer32',
                    access: 'read-only',
                    columnar: true,
                    description: 'Amount of the storage area in use, in allocation units.',
                  },
                  {
                    name: 'hrProcessorLoad',
                    oid: '1.3.6.1.2.1.25.3.3.1.2',
                    type: 'Integer32',
                    access: 'read-only',
                    columnar: true,
                    description: 'Average percentage of time this processor was busy over the last minute.',
                  },
                ],
              },
            ],
          },
          {
            name: 'private.enterprises',
            oid: '1.3.6.1.4.1',
            type: FOLDER,
            access: 'not-accessible',
            description: 'Vendor-specific subtrees, keyed by IANA enterprise number.',
            children: [
              {
                name: 'ucdavis',
                oid: '1.3.6.1.4.1.2021',
                type: FOLDER,
                access: 'not-accessible',
                description: 'UCD-SNMP-MIB — load, memory and CPU objects exposed by net-snmp on Linux hosts.',
                children: [
                  {
                    name: 'laLoad.1 (1 min)',
                    oid: '1.3.6.1.4.1.2021.10.1.3.1',
                    type: 'OctetString',
                    access: 'read-only',
                    description: '1-minute load average, as a string.',
                  },
                  {
                    name: 'laLoad.2 (5 min)',
                    oid: '1.3.6.1.4.1.2021.10.1.3.2',
                    type: 'OctetString',
                    access: 'read-only',
                    description: '5-minute load average, as a string.',
                  },
                  {
                    name: 'memTotalReal',
                    oid: '1.3.6.1.4.1.2021.4.5.0',
                    type: 'Integer32',
                    access: 'read-only',
                    description: 'Total physical memory, in kilobytes.',
                  },
                  {
                    name: 'memAvailReal',
                    oid: '1.3.6.1.4.1.2021.4.6.0',
                    type: 'Integer32',
                    access: 'read-only',
                    description: 'Available physical memory, in kilobytes.',
                  },
                  {
                    name: 'ssCpuIdle',
                    oid: '1.3.6.1.4.1.2021.11.11.0',
                    type: 'Integer32',
                    access: 'read-only',
                    description: 'Percentage of CPU time spent idle.',
                  },
                ],
              },
              {
                name: 'cisco',
                oid: '1.3.6.1.4.1.9',
                type: FOLDER,
                access: 'not-accessible',
                description: 'CISCO-* MIBs.',
                children: [
                  {
                    name: 'cpmCPUTotal5minRev',
                    oid: '1.3.6.1.4.1.9.9.109.1.1.1.1.8',
                    type: 'Gauge32',
                    access: 'read-only',
                    columnar: true,
                    description: 'Overall CPU busy percentage over the last 5 minutes, per CPU index.',
                  },
                  {
                    name: 'ciscoMemoryPoolUsed',
                    oid: '1.3.6.1.4.1.9.9.48.1.1.1.5',
                    type: 'Gauge32',
                    access: 'read-only',
                    columnar: true,
                    description: 'Bytes currently in use from a named memory pool.',
                  },
                ],
              },
            ],
          },
        ],
      },
    ],
  },
]

/** A node is a leaf when it has no children — only leaves are readable. */
export const isLeaf = (node) => !node.children || node.children.length === 0

/**
 * Depth-first filter that keeps a node when it (or any descendant) matches the
 * query on name or OID. Ancestors of a match are retained so the path to the
 * hit stays visible.
 *
 * @returns {{ nodes: Array, matches: Set<string> }} pruned tree plus the OIDs
 *          that matched directly, which the caller uses to auto-expand.
 */
export function filterTree(nodes, query) {
  const term = query.trim().toLowerCase()
  if (!term) return { nodes, matches: new Set() }

  const matches = new Set()

  const walk = (list) =>
    list.reduce((kept, node) => {
      const selfMatch =
        node.name.toLowerCase().includes(term) || node.oid.includes(term)
      const children = node.children ? walk(node.children) : []

      if (selfMatch || children.length > 0) {
        if (selfMatch) matches.add(node.oid)
        kept.push(children.length > 0 ? { ...node, children } : node)
      }
      return kept
    }, [])

  return { nodes: walk(nodes), matches }
}

/**
 * Graft a vendor branch under private.enterprises.
 *
 * Vendor MIBs are generated (see backend/scripts/gen_fortinet_mibtree.py) and
 * large — the Fortinet one alone is 1344 objects — so they are not part of
 * this module's static export. The browser imports them on demand and calls
 * this to splice them in, which keeps the first paint on the curated tree.
 *
 * Returns a new tree; the input is not mutated, so React sees a changed
 * reference and the grafted branch actually renders.
 */
export function withVendorBranch(nodes, branch) {
  if (!branch) return nodes
  return nodes.map((node) => {
    if (node.oid === ENTERPRISES_OID) {
      const rest = (node.children || []).filter((c) => c.oid !== branch.oid)
      return {
        ...node,
        children: [...rest, branch].sort((a, b) => a.name.localeCompare(b.name)),
      }
    }
    if (node.children) {
      return { ...node, children: withVendorBranch(node.children, branch) }
    }
    return node
  })
}

export const ENTERPRISES_OID = '1.3.6.1.4.1'

/** OIDs of every container in the tree — used to expand/collapse everything. */
export function collectFolderOids(nodes, acc = []) {
  for (const node of nodes) {
    if (!isLeaf(node)) {
      acc.push(node.oid)
      collectFolderOids(node.children, acc)
    }
  }
  return acc
}

/** Containers on the path from the root down to `oid`, excluding the node itself. */
export function ancestorsOf(oid, nodes = MIB_TREE, trail = []) {
  for (const node of nodes) {
    if (node.oid === oid) return trail
    if (node.children) {
      const found = ancestorsOf(oid, node.children, [...trail, node.oid])
      if (found) return found
    }
  }
  return null
}

/** The OIDs expanded on first paint: the spine down to the `system` group. */
export const DEFAULT_EXPANDED = [
  '1',
  '1.3.6.1',
  '1.3.6.1.2.1',
  '1.3.6.1.2.1.1',
]
