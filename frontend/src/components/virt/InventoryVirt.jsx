import Virtualization from '../../pages/Virtualization'

/** Inventory's Virtualization view: the whole virtual estate (summary, the
    host → VM tree with power filter, and the connections drawer). This was
    the separate Virtualization page; /virtualization redirects here. */
export default function InventoryVirt() {
  return (
    <div className="p-4">
      <Virtualization />
    </div>
  )
}
