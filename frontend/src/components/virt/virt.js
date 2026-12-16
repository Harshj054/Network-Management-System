export const PLATFORM_LABEL = { vmware: 'VMware vSphere', nutanix: 'Nutanix Prism', xen: 'Citrix Hypervisor / XenServer', kvm: 'Linux KVM (libvirt)', proxmox: 'Proxmox VE', hyperv: 'Microsoft Hyper-V' }
export const PLATFORM_CREDENTIAL = { vmware: 'vcenter', nutanix: 'prism', xen: 'xapi', kvm: 'ssh', proxmox: 'proxmox', hyperv: 'winrm' }
export const DEFAULT_PORT_HELP = { kvm: 'SSH, default 22', nutanix: 'Default 9440', proxmox: 'Default 8006', hyperv: 'WinRM over HTTPS, default 5986' }
// The JEA endpoint name that docs/hyperv/Install-NmsHyperVJea.ps1 registers.
export const HYPERV_JEA_DEFAULT = 'NMS.HyperV.ReadOnly'
export const POWER_TONE = { on: 'success', off: 'neutral', suspended: 'warning', unknown: 'warning' }

export function pct(v) {
  return v === null || v === undefined ? '—' : `${Number(v).toFixed(0)}%`
}

export function gib(b) {
  return b ? `${(b / 1024 ** 3).toFixed(b >= 100 * 1024 ** 3 ? 0 : 1)} GiB` : '—'
}
