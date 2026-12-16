import { useState } from 'react'
import ScopeThresholds from '../thresholds/ScopeThresholds'
import { SelectField } from '../ui'

/** Thresholds for a group as a whole, or for one of its branches. Groups
 *  are an administrator's page, so profiles can be created from here too. */
export default function GroupThresholdsTab({ group }) {
  const [branchId, setBranchId] = useState('')
  const branch = group.branches.find((b) => String(b.id) === branchId)
  return (
    <div className="space-y-3 mt-3">
      {group.branches.length > 0 && (
        <div className="max-w-xs">
          <SelectField label="Applies to" value={branchId} onChange={(e) => setBranchId(e.target.value)}
                       help="A branch setting wins over the group's for the devices in that branch; a device setting wins over both.">
            <option value="">The whole group</option>
            {group.branches.map((b) => <option key={b.id} value={b.id}>Branch: {b.name}</option>)}
          </SelectField>
        </div>
      )}
      {branch
        ? <ScopeThresholds key={`b${branch.id}`} scopeType="branch" scopeId={branch.id}
                           label={`branch “${branch.name}”`} inheritedHint="The group's setting, or above it the global default." />
        : <ScopeThresholds key={`g${group.id}`} scopeType="group" scopeId={group.id}
                           label={`group “${group.name}”`} inheritedHint="The critical-device or global default." />}
    </div>
  )
}
