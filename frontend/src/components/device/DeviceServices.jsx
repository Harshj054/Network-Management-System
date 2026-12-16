import { useCallback, useEffect, useState } from 'react'
import { Radar } from 'lucide-react'
import api from '../../api'
import { Button, Card, CardHeader, Callout, EmptyState, Tag, TableSkeleton, friendlyError, useToast } from '../ui'
import { fmtRelative } from '../../utils/format'

/**
 * Protocols and services found on the device (Task 6.1): what answered, on
 * which port, its banner, and the roles that implies (e.g. domain controller).
 */
const SERVICE_LABEL = {
  ssh: 'SSH', telnet: 'Telnet', smtp: 'SMTP', pop3: 'POP3', pop3s: 'POP3S', http: 'HTTP', https: 'HTTPS',
  rest: 'REST API', soap: 'SOAP', wmi: 'WMI (RPC)', winrm: 'WinRM', jmx: 'JMX (RMI)', ldap: 'LDAP',
  ldaps: 'LDAPS', kerberos: 'Kerberos', smb: 'SMB', snmpv3: 'SNMPv3',
}
const ROLE_LABEL = {
  domain_controller: 'Domain controller (PDC/AD)', windows_management: 'Windows management',
  java_application: 'Java application', mail: 'Mail server', web_service: 'Web service',
}

function detailText(s) {
  const d = s.detail || {}
  const bits = []
  if (d.title) bits.push(`“${d.title}”`)
  if (d.path) bits.push(d.path)
  if (d.defaultNamingContext) bits.push(d.defaultNamingContext)
  if (d.global_catalog) bits.push('global catalog')
  if (d.vendor) bits.push(d.vendor)
  if (d.engine_id) bits.push(`engine ${d.engine_id}`)
  if (d.ehlo?.length) bits.push(d.ehlo.slice(0, 4).join(', '))
  if (d.auth) bits.push(d.auth)
  return bits.join(' · ')
}

export default function DeviceServices({ deviceId, canScan }) {
  const toast = useToast()
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [scanning, setScanning] = useState(false)

  const load = useCallback(async () => {
    try {
      const res = await api.get(`/devices/${deviceId}/services`)
      setData(res.data)
      setError(null)
    } catch (err) {
      setError(friendlyError(err, 'Could not load services'))
    }
  }, [deviceId])

  // load sets state only after awaiting the request.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { load() }, [load])

  const scan = async () => {
    setScanning(true)
    try {
      const res = await api.post(`/devices/${deviceId}/services/scan`)
      setData(res.data)
      toast.success(`Found ${res.data.services.length} service${res.data.services.length === 1 ? '' : 's'}`)
    } catch (err) {
      toast.error('Could not scan this device', friendlyError(err, 'Please try again.'))
    } finally {
      setScanning(false)
    }
  }

  return (
    <Card className="p-5">
      <CardHeader
        title="Protocols and services"
        action={(
          <div className="flex items-center gap-2">
            {data?.last_seen_at && <span className="ui-meta">Last checked {fmtRelative(data.last_seen_at)}</span>}
            {canScan && (
              <Button size="sm" variant="secondary" icon={Radar} loading={scanning} onClick={scan}>Scan now</Button>
            )}
          </div>
        )}
      />
      {error && <Callout tone="danger">{error}</Callout>}
      {!data && !error && <TableSkeleton rows={4} />}
      {data && (
        <>
          {data.roles?.length > 0 && (
            <div className="flex items-center gap-1.5 mt-3 flex-wrap">
              <span className="ui-meta">Roles:</span>
              {data.roles.map((r) => <Tag key={r} tone="info">{ROLE_LABEL[r] || r}</Tag>)}
            </div>
          )}
          {data.services.length === 0 ? (
            <EmptyState
              icon={Radar}
              title="No services recorded"
              description={canScan
                ? 'Scan now probes SSH, Telnet, SMTP, POP3, HTTP(S), REST/SOAP, WMI, WinRM, JMX, LDAP, Kerberos and SNMPv3. Discovery scans can do this too.'
                : 'Nobody has probed this device for services yet.'}
            />
          ) : (
            <div className="overflow-x-auto mt-3">
              <table className="ui-table w-full">
                <thead>
                  <tr><th>Service</th><th>Port</th><th>Banner</th><th>Detail</th><th>First seen</th><th>Last seen</th></tr>
                </thead>
                <tbody>
                  {data.services.map((s) => (
                    <tr key={`${s.service}-${s.port}`}>
                      <td><Tag>{SERVICE_LABEL[s.service] || s.service}</Tag></td>
                      <td className="font-mono text-[12px]">{s.port}/{s.transport}</td>
                      <td className="text-[12px] break-all">{s.banner || '—'}</td>
                      <td className="ui-meta text-[12px]">{detailText(s) || '—'}</td>
                      <td className="ui-meta">{fmtRelative(s.first_seen_at)}</td>
                      <td className="ui-meta">{fmtRelative(s.last_seen_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </Card>
  )
}
