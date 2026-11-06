import { useMemo, useState } from 'react'
import { CornerDownRight, FolderPlus, Pencil, Plus, Trash2 } from 'lucide-react'
import api from '../../api'
import {
  Button, ConfirmDialog, EmptyState, IconButton, Modal, SearchInput, SelectField, StatusBadge,
  TableContainer, TableFooter, TextField, Value, friendlyError, useToast,
} from '../ui'
import { ipv4ToNumber } from '../../utils/device'

const ALL = 'all'
const UNASSIGNED = 'none'
const PAGE = 200

/** Branches flattened depth-first, each with its depth, for the tree and selects. */
function flattenTree(branches) {
  const children = new Map()
  for (const b of branches) {
    const key = b.parent_id ?? null
    if (!children.has(key)) children.set(key, [])
    children.get(key).push(b)
  }
  const out = []
  const walk = (parent, depth) => {
    for (const b of children.get(parent) || []) {
      out.push({ ...b, depth })
      walk(b.id, depth + 1)
    }
  }
  walk(null, 0)
  return out
}

function subtreeIds(branches, rootId) {
  const ids = new Set([rootId])
  let grew = true
  while (grew) {
    grew = false
    for (const b of branches) {
      if (b.parent_id != null && ids.has(b.parent_id) && !ids.has(b.id)) {
        ids.add(b.id)
        grew = true
      }
    }
  }
  return ids
}

/** "10.0.0.5-10.0.0.40" as numbers, or null if it does not parse. */
function parseRange(text) {
  const [from, to] = text.split('-').map((s) => s.trim())
  const a = ipv4ToNumber(from)
  const b = to === undefined ? a : ipv4ToNumber(to)
  if (a === null || b === null) return null
  return [Math.min(a, b), Math.max(a, b)]
}

export default function GroupDevicesTab({ group, onChanged }) {
  const toast = useToast()
  const [view, setView] = useState(ALL)
  const [search, setSearch] = useState('')
  const [picked, setPicked] = useState(() => new Set())
  const [range, setRange] = useState('')
  const [rangeError, setRangeError] = useState('')
  const [target, setTarget] = useState('')
  const [moving, setMoving] = useState(false)
  const [limit, setLimit] = useState(PAGE)

  const [branchForm, setBranchForm] = useState(null) // { id?, name, parent_id }
  const [branchSaving, setBranchSaving] = useState(false)
  const [branchError, setBranchError] = useState('')
  const [deleting, setDeleting] = useState(null)

  const [renaming, setRenaming] = useState(null)
  const [newName, setNewName] = useState('')
  const [renameSaving, setRenameSaving] = useState(false)
  const [renameError, setRenameError] = useState('')

  const tree = useMemo(() => flattenTree(group.branches), [group.branches])
  const branchName = useMemo(() => new Map(group.branches.map((b) => [b.id, b.name])), [group.branches])
  const unassignedCount = useMemo(
    () => group.devices.filter((d) => d.branch_id == null).length,
    [group.devices],
  )

  const shown = useMemo(() => {
    let list = group.devices
    if (view === UNASSIGNED) {
      list = list.filter((d) => d.branch_id == null)
    } else if (view !== ALL) {
      const ids = subtreeIds(group.branches, view)
      list = list.filter((d) => ids.has(d.branch_id))
    }
    const q = search.trim().toLowerCase()
    if (q) {
      list = list.filter((d) => (
        d.ip_address.includes(q)
        || (d.display_name || '').toLowerCase().includes(q)
        || (d.hostname || '').toLowerCase().includes(q)
        || (d.vendor || '').toLowerCase().includes(q)
      ))
    }
    return list
  }, [group.devices, group.branches, view, search])

  const page = shown.slice(0, limit)
  const allPicked = shown.length > 0 && shown.every((d) => picked.has(d.id))

  const togglePick = (id) => setPicked((p) => {
    const next = new Set(p)
    if (next.has(id)) next.delete(id); else next.add(id)
    return next
  })

  const togglePickAll = () => setPicked((p) => {
    const next = new Set(p)
    for (const d of shown) {
      if (allPicked) next.delete(d.id); else next.add(d.id)
    }
    return next
  })

  const pickRange = () => {
    const bounds = parseRange(range)
    if (!bounds) {
      setRangeError('Enter a range like 10.200.10.1-10.200.10.50')
      return
    }
    setRangeError('')
    const matches = group.devices.filter((d) => {
      const n = ipv4ToNumber(d.ip_address)
      return n !== null && n >= bounds[0] && n <= bounds[1]
    })
    setPicked((p) => new Set([...p, ...matches.map((d) => d.id)]))
    toast.info(`Selected ${matches.length} device${matches.length === 1 ? '' : 's'}`)
  }

  const move = async () => {
    setMoving(true)
    try {
      await api.put(`/subnet-groups/${group.id}/assignments`, {
        device_ids: [...picked],
        branch_id: target === UNASSIGNED ? null : Number(target),
      })
      toast.success(
        target === UNASSIGNED
          ? `Removed ${picked.size} from their branches`
          : `Moved ${picked.size} to ${branchName.get(Number(target))}`,
      )
      setPicked(new Set())
      await onChanged()
    } catch (err) {
      toast.error('Could not move those devices', friendlyError(err))
    } finally {
      setMoving(false)
    }
  }

  const saveBranch = async (e) => {
    e.preventDefault()
    setBranchSaving(true)
    setBranchError('')
    const parent = branchForm.parent_id === '' ? null : Number(branchForm.parent_id)
    try {
      if (branchForm.id) {
        await api.put(`/subnet-groups/${group.id}/branches/${branchForm.id}`, {
          name: branchForm.name, parent_id: parent, move: true,
        })
      } else {
        await api.post(`/subnet-groups/${group.id}/branches`, {
          name: branchForm.name, parent_id: parent,
        })
      }
      setBranchForm(null)
      await onChanged()
    } catch (err) {
      setBranchError(friendlyError(err, 'The branch could not be saved.'))
    } finally {
      setBranchSaving(false)
    }
  }

  const deleteBranch = async () => {
    try {
      await api.delete(`/subnet-groups/${group.id}/branches/${deleting.id}`)
      if (view !== ALL && view !== UNASSIGNED && subtreeIds(group.branches, deleting.id).has(view)) {
        setView(ALL)
      }
      setDeleting(null)
      await onChanged()
    } catch (err) {
      toast.error('Could not delete the branch', friendlyError(err))
    }
  }

  const saveName = async (e) => {
    e.preventDefault()
    setRenameSaving(true)
    setRenameError('')
    try {
      await api.put(`/devices/${renaming.id}`, { display_name: newName })
      setRenaming(null)
      await onChanged()
    } catch (err) {
      setRenameError(friendlyError(err, 'The name could not be saved.'))
    } finally {
      setRenameSaving(false)
    }
  }

  // A branch cannot move inside itself, so those are not offered as parents.
  const parentChoices = branchForm?.id
    ? tree.filter((b) => !subtreeIds(group.branches, branchForm.id).has(b.id))
    : tree

  return (
    <div className="subnet-devices">
      <aside className="card-glass subnet-tree" aria-label="Branches">
        <div className="flex items-center justify-between px-2.5 pt-2 pb-1.5">
          <span className="ui-section-title" style={{ fontSize: 12.5 }}>Branches</span>
          <IconButton
            icon={FolderPlus}
            label="Add branch"
            size="sm"
            onClick={() => { setBranchError(''); setBranchForm({ name: '', parent_id: '' }) }}
          />
        </div>

        <TreeRow label="All devices" count={group.device_count} active={view === ALL} onClick={() => setView(ALL)} />
        <TreeRow label="Not in a branch" count={unassignedCount} active={view === UNASSIGNED} onClick={() => setView(UNASSIGNED)} />

        {tree.map((b) => (
          <TreeRow
            key={b.id}
            label={b.name}
            count={b.device_count}
            depth={b.depth}
            active={view === b.id}
            onClick={() => setView(b.id)}
            actions={(
              <>
                <IconButton
                  icon={Plus}
                  label={`Add a branch inside ${b.name}`}
                  size="sm"
                  onClick={() => { setBranchError(''); setBranchForm({ name: '', parent_id: String(b.id) }) }}
                />
                <IconButton
                  icon={Pencil}
                  label={`Edit ${b.name}`}
                  size="sm"
                  onClick={() => {
                    setBranchError('')
                    setBranchForm({ id: b.id, name: b.name, parent_id: b.parent_id == null ? '' : String(b.parent_id) })
                  }}
                />
                <IconButton
                  icon={Trash2}
                  label={`Delete ${b.name}`}
                  size="sm"
                  danger
                  onClick={() => setDeleting(b)}
                />
              </>
            )}
          />
        ))}

        {tree.length === 0 && (
          <p className="ui-meta px-2.5 py-2 m-0">Add branches to divide this group, for example by office or floor.</p>
        )}
      </aside>

      <div className="min-w-0">
        <div className="subnet-toolbar">
          <SearchInput
            value={search}
            onChange={setSearch}
            placeholder="Search IP, name or vendor…"
            className="flex-1 min-w-[180px]"
          />
          <form
            className="flex items-center gap-1.5"
            onSubmit={(e) => { e.preventDefault(); pickRange() }}
          >
            <input
              className="ui-input"
              style={{ width: 190 }}
              aria-label="IP range to select"
              aria-invalid={rangeError ? 'true' : undefined}
              title={rangeError || undefined}
              value={range}
              onChange={(e) => { setRange(e.target.value); setRangeError('') }}
              placeholder="10.200.10.1-10.200.10.50"
            />
            <Button type="submit" size="sm" disabled={!range.trim()}>Select range</Button>
          </form>
        </div>
        {rangeError && <p className="ui-help mb-2" style={{ color: 'var(--danger)' }}>{rangeError}</p>}

        {picked.size > 0 && (
          <div className="subnet-move" role="region" aria-label="Move selected devices">
            <span className="text-[12.5px] font-medium">{picked.size} selected</span>
            <select
              className="ui-select"
              style={{ width: 'auto', minWidth: 170 }}
              aria-label="Destination"
              value={target}
              onChange={(e) => setTarget(e.target.value)}
            >
              <option value="">Move to…</option>
              {tree.map((b) => (
                <option key={b.id} value={b.id}>{`${'  '.repeat(b.depth)}${b.name}`}</option>
              ))}
              <option value={UNASSIGNED}>Not in a branch</option>
            </select>
            <Button size="sm" variant="primary" disabled={!target} loading={moving} onClick={move}>Move</Button>
            <Button size="sm" variant="ghost" onClick={() => setPicked(new Set())}>Clear</Button>
          </div>
        )}

        <TableContainer maxHeight="calc(100vh - 360px)">
          {shown.length === 0 ? (
            <EmptyState
              title={search.trim() ? 'No devices match your search' : 'No devices here'}
              description={view === ALL
                ? 'Inventory has no devices in this group yet. Any discovered in its addresses join automatically.'
                : 'Select devices under All devices, then move them to this branch.'}
            />
          ) : (
            <table className="ui-table">
              <thead>
                <tr>
                  <th style={{ width: 36 }} scope="col">
                    <input
                      type="checkbox"
                      className="ui-check"
                      aria-label="Select all shown devices"
                      checked={allPicked}
                      onChange={togglePickAll}
                    />
                  </th>
                  <th scope="col">IP address</th>
                  <th scope="col">Name</th>
                  <th scope="col">Reported hostname</th>
                  <th scope="col">Branch</th>
                  <th scope="col">Status</th>
                  <th className="ui-cell-actions" scope="col"><span className="sr-only">Actions</span></th>
                </tr>
              </thead>
              <tbody>
                {page.map((d) => (
                  <tr key={d.id}>
                    <td>
                      <input
                        type="checkbox"
                        className="ui-check"
                        aria-label={`Select ${d.ip_address}`}
                        checked={picked.has(d.id)}
                        onChange={() => togglePick(d.id)}
                      />
                    </td>
                    <td className="ui-num ui-cell-primary">{d.ip_address}</td>
                    <td><Value fallback="Not named">{d.display_name}</Value></td>
                    <td><Value>{d.hostname}</Value></td>
                    <td>
                      {d.branch_id
                        ? <span className="inline-flex items-center gap-1"><CornerDownRight size={11} aria-hidden="true" />{branchName.get(d.branch_id)}</span>
                        : <Value fallback="None">{null}</Value>}
                    </td>
                    <td><StatusBadge status={d.status} /></td>
                    <td className="ui-cell-actions">
                      <IconButton
                        icon={Pencil}
                        label={`Rename ${d.ip_address}`}
                        size="sm"
                        onClick={() => {
                          setRenameError('')
                          setRenaming(d)
                          setNewName(d.display_name || '')
                        }}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {shown.length > 0 && (
            <TableFooter
              left={`Showing ${page.length} of ${shown.length} device${shown.length === 1 ? '' : 's'}`}
              right={shown.length > limit && (
                <Button size="sm" variant="ghost" onClick={() => setLimit((l) => l + PAGE)}>Show more</Button>
              )}
            />
          )}
        </TableContainer>
      </div>

      {branchForm && (
        <Modal
          open
          onClose={() => setBranchForm(null)}
          title={branchForm.id ? 'Edit branch' : 'Add branch'}
          size="sm"
          footer={(
            <>
              <Button variant="ghost" onClick={() => setBranchForm(null)}>Cancel</Button>
              <Button variant="primary" type="submit" form="branch-form" loading={branchSaving} disabled={!branchForm.name.trim()}>
                {branchForm.id ? 'Save branch' : 'Add branch'}
              </Button>
            </>
          )}
        >
          <form id="branch-form" className="space-y-3" onSubmit={saveBranch}>
            <TextField
              label="Branch name"
              required
              maxLength={100}
              value={branchForm.name}
              onChange={(e) => setBranchForm((f) => ({ ...f, name: e.target.value }))}
              error={branchError || undefined}
            />
            <SelectField
              label="Inside"
              value={branchForm.parent_id}
              onChange={(e) => setBranchForm((f) => ({ ...f, parent_id: e.target.value }))}
            >
              <option value="">Top level of {group.name}</option>
              {parentChoices.map((b) => (
                <option key={b.id} value={b.id}>{`${'  '.repeat(b.depth)}${b.name}`}</option>
              ))}
            </SelectField>
          </form>
        </Modal>
      )}

      {renaming && (
        <Modal
          open
          onClose={() => setRenaming(null)}
          title={`Rename ${renaming.ip_address}`}
          description="The name appears across the application, including the topology. The IP address and reported hostname do not change."
          size="sm"
          footer={(
            <>
              <Button variant="ghost" onClick={() => setRenaming(null)}>Cancel</Button>
              <Button variant="primary" type="submit" form="rename-form" loading={renameSaving}>Save name</Button>
            </>
          )}
        >
          <form id="rename-form" className="space-y-3" onSubmit={saveName}>
            <TextField
              label="Display name"
              maxLength={255}
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              placeholder={renaming.hostname || renaming.ip_address}
              help="Leave empty to go back to the reported hostname."
              error={renameError || undefined}
            />
          </form>
        </Modal>
      )}

      <ConfirmDialog
        open={Boolean(deleting)}
        onClose={() => setDeleting(null)}
        onConfirm={deleteBranch}
        title={`Delete ${deleting?.name}?`}
        message="This also deletes any branches inside it. Their devices stay in the group."
        confirmLabel="Delete branch"
      />
    </div>
  )
}

function TreeRow({ label, count, depth = 0, active, onClick, actions }) {
  return (
    <div className="subnet-tree-row" data-active={active ? 'true' : undefined}>
      <button
        type="button"
        className="subnet-tree-label"
        style={{ paddingLeft: 10 + depth * 14 }}
        aria-current={active ? 'true' : undefined}
        onClick={onClick}
        title={label}
      >
        <span className="truncate">{label}</span>
        <span className="ui-meta ui-num shrink-0">{count}</span>
      </button>
      {actions && <span className="subnet-tree-actions">{actions}</span>}
    </div>
  )
}
