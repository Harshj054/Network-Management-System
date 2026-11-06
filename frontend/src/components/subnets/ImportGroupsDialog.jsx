import { useState } from 'react'
import { FileUp, ShieldCheck, Upload } from 'lucide-react'
import api from '../../api'
import {
  Button, Callout, Modal, PasswordField, TableContainer, friendlyError, useToast,
} from '../ui'

const EXAMPLE = `group,entries,description
Accounts,192.168.2.3-16 192.168.2.50,Accounts team
Servers,10.200.10.0/24 !10.200.10.1,All except the gateway`

/** Create several groups from a CSV file, checked first, then all or nothing. */
export default function ImportGroupsDialog({ onClose, onImported }) {
  const toast = useToast()
  const [csv, setCsv] = useState('')
  const [password, setPassword] = useState('')
  const [result, setResult] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const readFile = async (e) => {
    const file = e.target.files?.[0]
    if (!file) return
    setCsv(await file.text())
    setResult(null)
  }

  const send = async (dryRun) => {
    if (!csv.trim()) {
      setError('Choose a file or paste your rows first.')
      return
    }
    if (!dryRun && password.length < 8) {
      setError('Set a default password of at least 8 characters.')
      return
    }
    setBusy(true)
    setError('')
    try {
      const r = await api.post('/subnet-groups/import', {
        csv, default_password: dryRun ? null : password, dry_run: dryRun,
      })
      setResult(r.data)
      if (!dryRun && r.data.created > 0) {
        toast.success(`Created ${r.data.created} group${r.data.created === 1 ? '' : 's'}`)
        await onImported()
      }
    } catch (err) {
      setError(friendlyError(err, 'The file could not be imported.'))
    } finally {
      setBusy(false)
    }
  }

  const ready = result && result.problems.length === 0 && result.groups.length > 0

  return (
    <Modal
      open
      onClose={onClose}
      closeOnOverlay={false}
      size="lg"
      icon={FileUp}
      title="Import groups from CSV"
      description="Nothing is saved until every row is valid. A group can span several rows."
      footer={(
        <>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button onClick={() => send(true)} loading={busy && !ready}>Check file</Button>
          <Button variant="primary" icon={Upload} disabled={!ready} loading={busy && Boolean(ready)} onClick={() => send(false)}>
            {ready ? `Import ${result.groups.length} group${result.groups.length === 1 ? '' : 's'}` : 'Import'}
          </Button>
        </>
      )}
    >
      <div className="space-y-3">
        {error && <Callout tone="danger" icon={ShieldCheck}>{error}</Callout>}
        <input
          type="file"
          accept=".csv,text/csv,text/plain"
          aria-label="CSV file"
          className="ui-input"
          onChange={readFile}
        />
        <textarea
          className="ui-textarea w-full font-mono"
          rows={6}
          aria-label="CSV rows"
          value={csv}
          onChange={(e) => { setCsv(e.target.value); setResult(null) }}
          placeholder={EXAMPLE}
        />
        <p className="ui-help m-0">
          Separate entries with a space. A leading ! makes an entry an exclusion. Specific devices cannot be imported.
        </p>
        <PasswordField
          label="Default password for these groups"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          autoComplete="new-password"
        />

        {result?.problems?.length > 0 && (
          <Callout tone="danger" icon={ShieldCheck}>
            Nothing has been saved. Fix these and check again:
            <ul className="mt-1 mb-0 pl-4" style={{ listStyle: 'disc' }}>
              {result.problems.slice(0, 12).map((p) => (
                <li key={`${p.line}-${p.message}`}>{p.line ? `Row ${p.line}: ` : ''}{p.message}</li>
              ))}
            </ul>
            {result.problems.length > 12 && `And ${result.problems.length - 12} more.`}
          </Callout>
        )}

        {result?.groups?.length > 0 && (
          <TableContainer maxHeight="200px">
            <table className="ui-table">
              <thead>
                <tr>
                  <th scope="col">Group</th>
                  <th scope="col">Entries</th>
                  <th scope="col">Known devices</th>
                </tr>
              </thead>
              <tbody>
                {result.groups.map((g) => (
                  <tr key={g.name}>
                    <td className="ui-cell-primary">{g.name}</td>
                    <td className="ui-num">{g.entries.join(', ')}</td>
                    <td className="ui-num">{g.device_count}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableContainer>
        )}
      </div>
    </Modal>
  )
}
