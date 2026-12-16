// Shared enterprise UI kit.
// Import from here so pages depend on one stable surface:
//   import { Button, PageHeader, StatusBadge } from '../components/ui'

export { default as Button, IconButton } from './Button'
export { default as StatusBadge, Tag, StatusDot, statusTone } from './StatusBadge'
export { default as Card, CardHeader, MetricCard } from './Card'
export { default as PageHeader } from './PageHeader'
export { default as SearchInput } from './SearchInput'
export { default as Modal, ConfirmDialog } from './Modal'
export {
  default as TableContainer,
  TableToolbar,
  TableFooter,
  SortHeader,
  Value,
} from './Table'
export { EmptyState, ErrorState, Callout, friendlyError } from './States'
export {
  default as Skeleton,
  TableSkeleton,
  MetricSkeleton,
  PanelSkeleton,
} from './Skeleton'
export { ToastProvider, useToast } from './ToastProvider'
export { default as ActionMenu } from './ActionMenu'
export { SegmentedControl, Tabs, Tooltip } from './Tabs'
export {
  Field,
  TextField,
  SelectField,
  PasswordField,
  Checkbox,
  Switch,
  FieldGroup,
} from './Field'

export { default as CommandPalette } from './CommandPalette'
export { default as useCommandPalette } from './useCommandPalette'
export { default as SeverityBadge } from './SeverityBadge'
export {
  SEVERITY_ORDER,
  SEVERITY_META,
  severityKey,
  severityMeta,
  severityRank,
  worstSeverity,
} from './severity'
