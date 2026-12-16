# Monitoring Microsoft Hyper-V with the NMS

The NMS reads Hyper-V hosts and failover clusters (Windows Server 2016, 2019,
2022 and 2025) directly, over PowerShell Remoting (WinRM). It only reads, and
it never needs an administrator account.

| Setting | Value |
|---|---|
| Transport | WinRM over **HTTPS**, port **5986** (HTTP is never used) |
| Authentication | **Negotiate** (Kerberos, or NTLM). **Basic and CredSSP are never used** |
| TLS | Certificate checked by default (the connection's "Verify TLS" option) |
| Access | A **JEA** endpoint that exposes only read cmdlets (`Install-NmsHyperVJea.ps1`) |
| Commands | A fixed list of cmdlets with constant parameters, sent as commands, never as script text |
| Timeouts | 10 s to connect, 30 s per WinRM operation, 45 s read; 180 s for the whole poll |

## 1. Prepare Active Directory

1. Create a service account, e.g. `LAB\svc-nms-hyperv`, with a strong password.
   **Do not** add it to Administrators, Hyper-V Administrators or Remote
   Management Users on any host. Its rights come only from the JEA endpoint.
   That the NMS only sends read commands does not make an account read-only.
2. Create a group, e.g. `LAB\NMS-HyperV-Readers`, and add the account to it.

## 2. On every Hyper-V host and every cluster node

1. Get a server-authentication certificate for the host's DNS name (for example
   from your enterprise CA) into `LocalMachine\My`. Note its thumbprint.
2. Copy `Install-NmsHyperVJea.ps1` to the host and, in an elevated PowerShell, run:

   ```powershell
   .\Install-NmsHyperVJea.ps1 -NmsGroup 'LAB\NMS-HyperV-Readers' `
       -CertificateThumbprint '<thumbprint>' -NmsAddress <NMS server IP> `
       -GrantClusterRead          # cluster nodes only
   ```

   This registers the endpoint `NMS.HyperV.ReadOnly`, turns off Basic and
   CredSSP, refuses unencrypted WinRM, creates the HTTPS listener and opens
   5986 to the NMS only. Without `-CertificateThumbprint` the listener and
   firewall are left as they are.
3. Check it from a management PC, signed in as (or with credentials of) the
   service account:

   ```powershell
   $s = New-PSSession -ComputerName hv1.lab.local -UseSSL -ConfigurationName NMS.HyperV.ReadOnly -Credential LAB\svc-nms-hyperv
   Invoke-Command $s { Get-Command }          # only the read cmdlets are listed
   Invoke-Command $s { Get-VM }               # works
   Invoke-Command $s { Stop-VM -Name x }      # fails: not recognized
   Remove-PSSession $s
   ```

The endpoint runs each session as a temporary virtual account that is a member
of *Hyper-V Administrators* only. The role capability limits that account to:

- `Get-VM`, `Get-VMHost`
- `Get-VMNetworkAdapter -VMName *`, `Get-VMHardDiskDrive -VMName *`, `Get-VHD -Path`
- `Get-CimInstance` for `Win32_OperatingSystem`, `Win32_ComputerSystem`,
  `Win32_Processor` and `Msvm_KvpExchangeComponent` in `root/cimv2` and
  `root/virtualization/v2`
- `Get-Cluster`, `Get-ClusterNode` (when the Failover Clustering tools are installed)

Session transcripts are written to `%ProgramData%\NmsHyperVJea\Transcripts`.
To remove the endpoint, run `.\Install-NmsHyperVJea.ps1 -Uninstall`.

## 3. In the NMS

1. **Credentials → Add**, type **Microsoft Hyper-V (WinRM)**: user name
   `LAB\svc-nms-hyperv` (or `svc-nms-hyperv@lab.local`) and its password.
   The password is stored encrypted and is never shown, logged or returned by the API.
2. **Virtualization → Add connection**, platform **Microsoft Hyper-V**:
   - Address: the host's (or one cluster node's) **DNS name**, matching its certificate
   - Port: empty means 5986
   - Credential: the one above
   - Verify TLS: on. Turn it off only for a lab host with a self-signed certificate.
   - JEA endpoint: `NMS.HyperV.ReadOnly`. If you leave it empty, the default
     endpoint is used, which needs an administrator account (not recommended).
3. **Test**, then **Save**.

For a cluster, one connection is enough. The NMS reads the cluster, lists its
nodes with `Get-ClusterNode`, and opens its own session to each node by
`<node>.<cluster domain>`, so it never relies on credential delegation. Every
node therefore needs the endpoint, the certificate and the firewall rule.

## What is collected

- **Hosts**: name, IP, Windows version and build, CPU model, sockets, cores and
  logical processors, CPU %, total and available memory, memory %, cluster
  node state (connected, disconnected, maintenance, unreachable).
- **VMs**: name, VMId, state (Running → on; Off → off; Saved and Paused →
  suspended, with the exact state kept), guest OS and FQDN (from integration
  services, when available), vCPUs, assigned memory, dynamic memory settings
  and demand, memory % (demand/assigned), CPU %, virtual disks (path, size,
  type), network adapters (MAC, switch), IP addresses (when integration
  services report them; otherwise shown as unavailable), uptime.
- **Cluster**: name, domain, nodes and their state, and the host each VM runs
  on. A live migration moves the VM to its new host at the next poll. While
  it is in progress, the running copy wins.

New VMs appear and deleted VMs disappear automatically at each poll.

## Failures

- **A cluster node is down or unreachable**: the rest of the cluster is still
  read. The node is shown as *disconnected* or *unreachable*, and its VMs are kept
  as last known, with state *unknown* and a "Host unreachable" tag.
- **The connection's own host cannot be read**: the poll fails with a clear
  message and nothing previously discovered is deleted.
- **Wrong password**: after 3 refused logins in a row the connection stops
  polling, so the service account is not locked out. Fix the credential, then
  **Test** (or edit and save) the connection to resume.

| Message | Meaning |
|---|---|
| Hyper-V refused the user name or password | Wrong password, expired or locked account |
| The TLS certificate of host:5986 is not trusted | The certificate does not match the name or is not trusted. Use the DNS name |
| Cannot reach WinRM on host:5986 | No listener, firewall, or wrong address |
| The JEA endpoint was not found on host:5986 | The endpoint is not registered on that host, or the name differs |
| Access denied / refused the account (check the JEA role mapping) | The account is not in the group named by `-NmsGroup` |
| The account cannot run Get-VM | The endpoint is missing Hyper-V rights, or the default endpoint is used without admin rights |
