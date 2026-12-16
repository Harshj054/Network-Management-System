#Requires -RunAsAdministrator
#Requires -Version 5.1
<#
.SYNOPSIS
    Creates the read-only JEA endpoint the NMS uses to monitor a Hyper-V host.

.DESCRIPTION
    Run on EVERY Hyper-V host and EVERY failover-cluster node the NMS should
    read (the NMS opens its own session to each cluster node).

    It creates:
      * a role capability (module NmsHyperVJea, role NmsHyperVReader) that
        exposes ONLY these commands, with their parameters restricted:
            Get-VM, Get-VMHost, Get-VMNetworkAdapter -VMName *,
            Get-VMHardDiskDrive -VMName *, Get-VHD -Path <path>,
            Get-CimInstance for five fixed classes in two fixed namespaces,
            Get-Cluster, Get-ClusterNode
        No Set-*, Start-*, Stop-*, Remove-*, New-* or script is reachable.
      * a session configuration (default name NMS.HyperV.ReadOnly):
        RestrictedRemoteServer (NoLanguage mode), run as a temporary virtual
        account that is a member of "Hyper-V Administrators" only, never of
        local Administrators; transcripts written to TranscriptDirectory.
      * optionally (-CertificateThumbprint) the WinRM HTTPS listener on 5986,
        with Basic and CredSSP turned off and unencrypted traffic refused,
        and a firewall rule for 5986 (limited to -NmsAddress if given).
      * optionally (-GrantClusterRead) read-only cluster access, so
        Get-Cluster/Get-ClusterNode work inside the endpoint.

    The NMS account itself must NOT be an administrator or a member of
    "Hyper-V Administrators": what it may do is decided by this endpoint, not
    by the fact that the NMS only sends read commands.

.PARAMETER NmsGroup
    The domain (or local) group whose members may use the endpoint, e.g.
    'LAB\NMS-HyperV-Readers'. Put the NMS service account in this group.

.PARAMETER EndpointName
    Session configuration name. Enter the same name in the NMS connection's
    "JEA endpoint" field. Default NMS.HyperV.ReadOnly.

.PARAMETER CertificateThumbprint
    Thumbprint of a server-authentication certificate in LocalMachine\My whose
    subject/SAN is this host's DNS name. When given, the HTTPS listener and
    firewall rule are configured.

.PARAMETER NmsAddress
    IP address(es) of the NMS server(s); limits the firewall rule to them.

.PARAMETER GrantClusterRead
    Grant BUILTIN\Hyper-V Administrators read-only cluster access (needed on
    cluster nodes so the endpoint's virtual account can read the cluster).

.PARAMETER Uninstall
    Remove the endpoint and role capability (the listener and firewall rule
    are left in place; remove them manually if no longer needed).

.EXAMPLE
    .\Install-NmsHyperVJea.ps1 -NmsGroup 'LAB\NMS-HyperV-Readers' `
        -CertificateThumbprint 'AB12...' -NmsAddress 192.168.2.190 -GrantClusterRead
#>
[CmdletBinding(SupportsShouldProcess, DefaultParameterSetName = 'Install')]
param(
    [Parameter(Mandatory, ParameterSetName = 'Install')]
    [ValidatePattern('^[^\s"]+$')]
    [string] $NmsGroup,

    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')]
    [string] $EndpointName = 'NMS.HyperV.ReadOnly',

    [Parameter(ParameterSetName = 'Install')]
    [ValidatePattern('^[0-9A-Fa-f]{40}$')]
    [string] $CertificateThumbprint,

    [Parameter(ParameterSetName = 'Install')]
    [string[]] $NmsAddress,

    [Parameter(ParameterSetName = 'Install')]
    [switch] $GrantClusterRead,

    [Parameter(Mandatory, ParameterSetName = 'Uninstall')]
    [switch] $Uninstall
)

$ErrorActionPreference = 'Stop'
$ModuleName = 'NmsHyperVJea'
$RoleName   = 'NmsHyperVReader'
$ModuleRoot = Join-Path $env:ProgramFiles "WindowsPowerShell\Modules\$ModuleName"
$Transcripts = Join-Path $env:ProgramData 'NmsHyperVJea\Transcripts'

if ($Uninstall) {
    if (Get-PSSessionConfiguration -Name $EndpointName -ErrorAction SilentlyContinue) {
        Unregister-PSSessionConfiguration -Name $EndpointName -Force
    }
    if (Test-Path $ModuleRoot) { Remove-Item $ModuleRoot -Recurse -Force }
    Write-Host "Removed endpoint '$EndpointName' and module $ModuleName."
    return
}

if (-not (Get-Command Get-VM -ErrorAction SilentlyContinue)) {
    throw 'The Hyper-V PowerShell module is not installed on this host.'
}

# ── 1. role capability ──────────────────────────────────────────────────────
New-Item -ItemType Directory -Force -Path (Join-Path $ModuleRoot 'RoleCapabilities') | Out-Null
New-Item -ItemType Directory -Force -Path $Transcripts | Out-Null
New-ModuleManifest -Path (Join-Path $ModuleRoot "$ModuleName.psd1") -RootModule "$ModuleName.psm1" `
    -Description 'NMS read-only Hyper-V JEA role' -ModuleVersion '1.0.0'
Set-Content -Path (Join-Path $ModuleRoot "$ModuleName.psm1") -Value '# role capabilities only'

$visible = @(
    'Hyper-V\Get-VM'
    'Hyper-V\Get-VMHost'
    @{ Name = 'Hyper-V\Get-VMNetworkAdapter'; Parameters = @{ Name = 'VMName'; ValidateSet = '*' } }
    @{ Name = 'Hyper-V\Get-VMHardDiskDrive';  Parameters = @{ Name = 'VMName'; ValidateSet = '*' } }
    @{ Name = 'Hyper-V\Get-VHD';              Parameters = @{ Name = 'Path' } }
    @{ Name = 'CimCmdlets\Get-CimInstance'; Parameters =
        @{ Name = 'ClassName'; ValidateSet = 'Win32_OperatingSystem', 'Win32_ComputerSystem',
                                              'Win32_Processor', 'Msvm_KvpExchangeComponent' },
        @{ Name = 'Namespace'; ValidateSet = 'root/cimv2', 'root/virtualization/v2' } }
)
if (Get-Module -ListAvailable -Name FailoverClusters) {
    $visible += 'FailoverClusters\Get-Cluster', 'FailoverClusters\Get-ClusterNode'
}
New-PSRoleCapabilityFile -Path (Join-Path $ModuleRoot "RoleCapabilities\$RoleName.psrc") `
    -Description 'NMS: read Hyper-V hosts, VMs and cluster membership; nothing else' `
    -VisibleCmdlets $visible

# ── 2. session configuration ────────────────────────────────────────────────
$pssc = Join-Path $env:TEMP "$EndpointName.pssc"
New-PSSessionConfigurationFile -Path $pssc -SessionType RestrictedRemoteServer `
    -RunAsVirtualAccount -RunAsVirtualAccountGroups 'Hyper-V Administrators' `
    -TranscriptDirectory $Transcripts `
    -RoleDefinitions @{ $NmsGroup = @{ RoleCapabilities = $RoleName } }
if (-not (Test-PSSessionConfigurationFile -Path $pssc)) { throw "Invalid session configuration file $pssc" }
if (Get-PSSessionConfiguration -Name $EndpointName -ErrorAction SilentlyContinue) {
    Unregister-PSSessionConfiguration -Name $EndpointName -Force -NoServiceRestart
}
Register-PSSessionConfiguration -Name $EndpointName -Path $pssc -Force -NoServiceRestart | Out-Null
Remove-Item $pssc -Force

# ── 3. WinRM over HTTPS only for this purpose; Basic and CredSSP off ────────
Set-Item WSMan:\localhost\Service\Auth\Basic -Value $false
Set-Item WSMan:\localhost\Service\Auth\CredSSP -Value $false
Set-Item WSMan:\localhost\Service\AllowUnencrypted -Value $false
if ($CertificateThumbprint) {
    $cert = Get-Item "Cert:\LocalMachine\My\$CertificateThumbprint"
    if (-not $cert.HasPrivateKey) { throw 'The certificate has no private key.' }
    Get-ChildItem WSMan:\localhost\Listener |
        Where-Object { ($_.Keys -contains 'Transport=HTTPS') } |
        Remove-Item -Recurse -Force
    New-Item -Path WSMan:\localhost\Listener -Transport HTTPS -Address * `
        -CertificateThumbPrint $CertificateThumbprint -Force | Out-Null
    $rule = @{ DisplayName = 'NMS WinRM over HTTPS (5986)'; Direction = 'Inbound'; Protocol = 'TCP'
               LocalPort = 5986; Action = 'Allow'; Profile = 'Domain,Private' }
    if ($NmsAddress) { $rule.RemoteAddress = $NmsAddress }
    Get-NetFirewallRule -DisplayName $rule.DisplayName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule @rule | Out-Null
}

# ── 4. cluster read access ──────────────────────────────────────────────────
if ($GrantClusterRead) {
    Import-Module FailoverClusters
    Grant-ClusterAccess -User 'BUILTIN\Hyper-V Administrators' -ReadOnly
}

Restart-Service WinRM
Write-Host "Endpoint '$EndpointName' ready for members of $NmsGroup."
Write-Host "Check from another machine:  Enter-PSSession -ComputerName $(([Net.Dns]::GetHostEntry('').HostName)) -UseSSL -ConfigurationName $EndpointName"
