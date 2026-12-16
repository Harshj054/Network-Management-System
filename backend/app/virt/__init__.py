"""Hypervisor and cluster connectors (Task 8.3, RFP #41)."""


def load_connectors():
    """Import every connector so the registry is complete."""
    from app.virt import hyperv, kvm, nutanix, proxmox, vmware, xen  # noqa: F401
    from app.virt.base import REGISTRY
    return REGISTRY
