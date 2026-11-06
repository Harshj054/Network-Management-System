import { ChevronRight, Folder, FolderOpen, FileText } from 'lucide-react'
import { isLeaf } from '../../data/mibTree'

/**
 * One row of the MIB tree, rendered recursively.
 *
 * Expansion state is owned by the container (a Set of expanded OIDs) rather
 * than by each row, so search can expand the path to a match and the
 * expand/collapse-all controls work without touching every child.
 *
 * @param {object}   node       node from mibTree.js
 * @param {number}   depth      nesting level, drives the indent
 * @param {Set}      expanded   OIDs currently expanded
 * @param {Function} onToggle   (oid) => void — folder clicked
 * @param {Function} onSelect   (node) => void — leaf clicked
 * @param {string}   selectedOid  OID of the currently selected leaf
 * @param {Set}      highlighted  OIDs that matched the active search
 */
export default function TreeNode({
  node,
  depth = 0,
  expanded,
  onToggle,
  onSelect,
  selectedOid,
  highlighted,
}) {
  const leaf = isLeaf(node)
  const isOpen = expanded.has(node.oid)
  const isSelected = leaf && node.oid === selectedOid
  const isMatch = highlighted?.has(node.oid)

  const handleActivate = () => {
    if (leaf) onSelect(node)
    else onToggle(node.oid)
  }

  return (
    <li role="none">
      <div
        role="treeitem"
        aria-expanded={leaf ? undefined : isOpen}
        aria-selected={isSelected}
        tabIndex={0}
        onClick={handleActivate}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault()
            handleActivate()
          }
          if (e.key === 'ArrowRight' && !leaf && !isOpen) onToggle(node.oid)
          if (e.key === 'ArrowLeft' && !leaf && isOpen) onToggle(node.oid)
        }}
        title={`${node.name} — ${node.oid}`}
        className="flex items-center gap-1.5 cursor-pointer select-none rounded-md transition-colors"
        style={{
          // Indent grows with depth; the first level sits flush with the panel.
          paddingLeft: 6 + depth * 14,
          paddingRight: 8,
          paddingTop: 4,
          paddingBottom: 4,
          background: isSelected
            ? 'var(--accent-dim)'
            : isMatch
              ? 'var(--bg-hover)'
              : 'transparent',
          color: isSelected ? 'var(--accent)' : 'var(--text-primary)',
        }}
        onMouseEnter={(e) => {
          if (!isSelected) e.currentTarget.style.background = 'var(--bg-hover)'
        }}
        onMouseLeave={(e) => {
          if (!isSelected) {
            e.currentTarget.style.background = isMatch ? 'var(--bg-hover)' : 'transparent'
          }
        }}
      >
        {/* Chevron column — kept for leaves too, so labels stay aligned. */}
        <span className="shrink-0 flex items-center justify-center" style={{ width: 14 }}>
          {!leaf && (
            <ChevronRight
              size={13}
              aria-hidden="true"
              style={{
                color: 'var(--text-muted)',
                transform: isOpen ? 'rotate(90deg)' : 'none',
                transition: 'transform 120ms ease',
              }}
            />
          )}
        </span>

        <span className="shrink-0 flex items-center">
          {leaf ? (
            <FileText
              size={13}
              aria-hidden="true"
              style={{ color: isSelected ? 'var(--accent)' : 'var(--text-muted)' }}
            />
          ) : isOpen ? (
            <FolderOpen size={13} aria-hidden="true" style={{ color: 'var(--accent-text)' }} />
          ) : (
            <Folder size={13} aria-hidden="true" style={{ color: 'var(--text-secondary)' }} />
          )}
        </span>

        <span
          className="truncate"
          style={{
            fontSize: 12.5,
            fontWeight: isSelected ? 600 : leaf ? 400 : 500,
          }}
        >
          {node.name}
        </span>

        {/* The OID trails the name, dimmed — scannable without competing. */}
        <span
          className="ml-auto shrink-0 font-mono truncate"
          style={{ fontSize: 10.5, color: 'var(--text-muted)', maxWidth: '45%' }}
        >
          {node.oid}
        </span>
      </div>

      {!leaf && isOpen && (
        <ul role="group" style={{ margin: 0, padding: 0, listStyle: 'none' }}>
          {node.children.map((child) => (
            <TreeNode
              key={child.oid}
              node={child}
              depth={depth + 1}
              expanded={expanded}
              onToggle={onToggle}
              onSelect={onSelect}
              selectedOid={selectedOid}
              highlighted={highlighted}
            />
          ))}
        </ul>
      )}
    </li>
  )
}
