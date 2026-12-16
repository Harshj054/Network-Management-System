import { useState } from 'react'
import PollingPanel from '../polling/PollingPanel'
import { SelectField } from '../ui'

/** Polling for a group as a whole, or for one of its branches. */
export default function GroupPollingTab({ group }) {
  const [branchId, setBranchId] = useState('')
  const branch = group.branches.find((b) => String(b.id) === branchId)
  return (
    <div className="space-y-3 mt-3">
      {group.branches.length > 0 && (
        <div className="max-w-xs">
          <SelectField label="Applies to" value={branchId} onChange={(e) => setBranchId(e.target.value)}
                       help="A branch setting wins over the group's for the devices in that branch.">
            <option value="">The whole group</option>
            {group.branches.map((b) => <option key={b.id} value={b.id}>Branch: {b.name}</option>)}
          </SelectField>
        </div>
      )}
      {branch
        ? <PollingPanel key={`b${branch.id}`} scopeType="branch" scopeId={branch.id} label={`branch “${branch.name}”`} />
        : <PollingPanel key={`g${group.id}`} scopeType="group" scopeId={group.id} label={`group “${group.name}”`} />}
    </div>
  )
}
