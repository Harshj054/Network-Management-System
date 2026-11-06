import { useMemo } from 'react'
import { Layers } from 'lucide-react'

function branchOptions(group) {
  const children = new Map()
  for (const b of group.branches) {
    const key = b.parent_id ?? null
    if (!children.has(key)) children.set(key, [])
    children.get(key).push(b)
  }
  const out = []
  const walk = (parent, depth) => {
    for (const b of children.get(parent) || []) {
      out.push({ id: b.id, name: b.name, depth })
      walk(b.id, depth + 1)
    }
  }
  walk(null, 1)
  return out
}

/** Narrows a page to one group, or one branch within it. */
export default function GroupSelect({ groups, value, onChange, hideWhenEmpty = false, branches = true }) {
  const options = useMemo(
    () => groups.map((g) => ({ group: g, branches: branches ? branchOptions(g) : [] })),
    [groups, branches],
  )
  if (hideWhenEmpty && groups.length === 0) return null

  return (
    <label className="topo-subnet">
      <Layers size={13} aria-hidden="true" />
      <span className="sr-only">Group</span>
      <select
        className="ui-select"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        disabled={groups.length === 0}
        title={groups.length === 0 ? 'No groups have been created' : undefined}
      >
        <option value="">{groups.length === 0 ? 'No groups' : 'All groups'}</option>
        {options.map(({ group, branches: list }) => [
          <option key={group.id} value={`g:${group.id}`}>{group.name}</option>,
          ...list.map((b) => (
            <option key={`${group.id}-${b.id}`} value={`g:${group.id}:${b.id}`}>
              {`${'   '.repeat(b.depth)}${b.name}`}
            </option>
          )),
        ])}
      </select>
    </label>
  )
}
