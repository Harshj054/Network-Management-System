@echo off
setlocal EnableExtensions EnableDelayedExpansion
::
:: NMS end-device setup -- Windows
::
:: Installs and configures the built-in Windows SNMP Service so this host can
:: be monitored, and optionally forwards the event log to the NMS syslog
:: collector. Safe to re-run.
::
::   nms-agent-setup.bat /manager:<NMS_IP> /community:<STRING> [options]
::
:: Required:
::   /manager:<IP>        Address of the NMS server. The SNMP service and the
::                        Windows firewall will both reject every other source.
::   /community:<STRING>  SNMP v2c read-only community. Must match the
::                        credential configured in the NMS.
::
:: Options:
::   /syslog              Forward the Windows event log to the manager (UDP).
::   /syslogport:<PORT>   Syslog destination port (default 514).
::   /source:<PATH>       Where to get the SNMP feature payload from, for a
::                        machine that cannot reach Windows Update: a mounted
::                        "Features on Demand" ISO, or \sources\sxs from the
::                        Windows installation media. This is what to reach
::                        for when the DISM step fails with 0x800f0954.
::   /wufix               If the feature download is refused because this
::                        host is pointed at WSUS (error 0x800f0954), set the
::                        policy that sends optional features to Windows
::                        Update, retry, and put the policy back exactly as
::                        it was. Needs Windows Update to be reachable; if it
::                        is not, use /source: instead. Not the default: it
::                        changes an update policy on a managed machine,
::                        which is the domain's decision, not this script's.
::   /nofirewall          Skip firewall changes.
::   /nopause             Exit immediately instead of waiting for a keypress.
::                        Use this when running from a deployment tool, where
::                        a prompt nobody can answer would hang the job.
::   /dryrun              Print what would happen; change nothing.
::   /?                   This text.
::
:: Why the built-in service rather than Net-SNMP: it is Microsoft-maintained,
:: already present as an optional feature, needs no download, and implements
:: the Host Resources MIB -- which is exactly what Net-SNMP 5.5 for Windows
:: lacks, and the reason CPU, storage and process tabs come back empty.
::
:: Exit codes: 0 ok, 1 usage error, 2 install/platform failure, 3 verify failed,
::             4 feature staged but the host must reboot to finish.
::
:: The window stays open on every outcome, success or failure, unless
:: /nopause is given -- a failure the operator never got to read is the same
:: as no diagnostic at all, and this script is normally double-clicked.

set "MANAGER="
set "COMMUNITY="
set "WITH_SYSLOG=0"
set "SYSLOG_PORT=514"
set "TOUCH_FIREWALL=1"
set "DRY_RUN=0"
set "FOD_SOURCE="
set "NO_PAUSE=0"
set "SNMP_KEY=HKLM\SYSTEM\CurrentControlSet\Services\SNMP\Parameters"
:: Every exit goes through :end so the keypress wait happens exactly once.
set "RC=0"
set "NMS_DIR=%ProgramData%\NMS"
set "LOG=%ProgramData%\NMS\nms-agent-setup.log"
:: DISM writes to RUNLOG, truncated at the start of every run, and RUNLOG is
:: appended to LOG afterwards for history. The error-code search reads RUNLOG
:: only. Searching the cumulative log instead reports errors from *previous*
:: runs as if they were this one's -- which is what made a 0x800f080c from an
:: earlier attempt appear under a run that never tried the legacy route.
set "RUNLOG=%ProgramData%\NMS\nms-agent-setup.run.log"
set "WU_FIX=0"
:: Where the "optional component installation and component repair" policy
:: lives. RepairContentServerSource=2 there means optional features come from
:: Windows Update rather than from WSUS, which does not serve them.
set "SVC_KEY=HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\Servicing"
set "AU_KEY=HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU"
set "WU_KEY=HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate"
:: The capability identity is version-suffixed and the suffix is not the same
:: on every build, so this is only the fallback -- the real name is read off
:: the machine below.
set "CAP_FALLBACK=SNMP.Client~~~~0.0.1.0"

:: ------------------------------------------------------------- arguments

:parse
if "%~1"=="" goto parsed
set "ARG=%~1"
if /i "%ARG%"=="/?"         goto usage
if /i "%ARG%"=="/help"      goto usage
if /i "%ARG%"=="/syslog"    ( set "WITH_SYSLOG=1" & shift & goto parse )
if /i "%ARG%"=="/nofirewall" ( set "TOUCH_FIREWALL=0" & shift & goto parse )
if /i "%ARG%"=="/nopause"   ( set "NO_PAUSE=1" & shift & goto parse )
if /i "%ARG%"=="/wufix"     ( set "WU_FIX=1" & shift & goto parse )
if /i "%ARG%"=="/dryrun"    ( set "DRY_RUN=1" & shift & goto parse )
for /f "tokens=1* delims=:" %%A in ("%ARG%") do (
  if /i "%%A"=="/manager"    set "MANAGER=%%B"
  if /i "%%A"=="/community"  set "COMMUNITY=%%B"
  if /i "%%A"=="/syslogport" set "SYSLOG_PORT=%%B"
  if /i "%%A"=="/source"     set "FOD_SOURCE=%%B"
)
:: Prefix-matched with substring expansion rather than findstr. findstr reads
:: space-separated patterns that begin with '/' as its own switches, so
::   findstr /b /i "/manager: /community:"
:: matches nothing and every argument looks unknown.
set "KNOWN="
if /i "%ARG:~0,9%"=="/manager:"    set "KNOWN=1"
if /i "%ARG:~0,11%"=="/community:"  set "KNOWN=1"
if /i "%ARG:~0,12%"=="/syslogport:" set "KNOWN=1"
if /i "%ARG:~0,8%"=="/source:"     set "KNOWN=1"
if not defined KNOWN (
  echo [FAIL] unknown argument: %ARG%
  echo.
  goto usage
)
shift
goto parse
:parsed

:: Both required with no default on purpose: a baked-in manager address will
:: eventually be run against the wrong network, and a baked-in community is
:: the first string any scanner tries.
if "%MANAGER%"=="" (
  echo [FAIL] /manager: and /community: are both required
  echo.
  goto usage
)
if "%COMMUNITY%"=="" (
  echo [FAIL] /manager: and /community: are both required
  echo.
  goto usage
)

:: Validated by splitting on dots rather than with findstr. `echo %VAR% | findstr`
:: pipes the space *before* the pipe as part of the string, so a '$'-anchored
:: pattern can never match and every address is rejected. Splitting also lets
:: each octet be range-checked, which the old regex did not do at all.
set "IP_BAD="
set "O1=" & set "O2=" & set "O3=" & set "O4=" & set "O5="
for /f "tokens=1-5 delims=." %%A in ("%MANAGER%") do (
  set "O1=%%A" & set "O2=%%B" & set "O3=%%C" & set "O4=%%D" & set "O5=%%E"
)
if not defined O4 set "IP_BAD=1"
if defined O5 set "IP_BAD=1"
:: Each check is an explicit `if errorlevel` on its own line, never
:: `call :label || ...`: conditional chaining after a call does not reliably
:: see the subroutine's exit code, and runs both branches.
call :checkoctet "%O1%"
if errorlevel 1 set "IP_BAD=1"
call :checkoctet "%O2%"
if errorlevel 1 set "IP_BAD=1"
call :checkoctet "%O3%"
if errorlevel 1 set "IP_BAD=1"
call :checkoctet "%O4%"
if errorlevel 1 set "IP_BAD=1"
if defined IP_BAD (
  echo [FAIL] /manager: must be an IPv4 address, got '%MANAGER%'
  set "RC=1" & goto :end
)

:: The community becomes a registry value name, so reject anything exotic.
:: The 'x' prefix guarantees the first character is never ';', which for /f
:: would otherwise read as an end-of-line comment and silently accept the value.
set "C_BAD="
for /f "delims=ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.@-" %%X in ("x%COMMUNITY%") do set "C_BAD=1"
if defined C_BAD (
  echo [FAIL] /community: may contain only letters, digits and _ . @ -
  set "RC=1" & goto :end
)
:: No length cap here, unlike the Linux script. Enforcing one needs a
:: substring read past the end of the value, which is the single construct
:: that cannot be verified off-Windows, and a check that silently rejects
:: every community is far worse than no check. The character restriction
:: above is the control that matters; length is cosmetic for a registry
:: value name.
if /i "%COMMUNITY%"=="public"  echo [WARN] 'public' is a default community string and is widely scanned for
if /i "%COMMUNITY%"=="private" echo [WARN] 'private' is a default community string and is widely scanned for

net session >nul 2>&1
if errorlevel 1 (
  echo [FAIL] this script must run from an elevated prompt
  echo        right-click cmd.exe and choose "Run as administrator"
  set "RC=1" & goto :end
)

:: ------------------------------------------------------------- platform

echo.
echo == Detecting platform
:: Queried through CIM, not wmic: wmic is deprecated and is absent from
:: Windows 11 24H2 and later, where it returns nothing at all. This is for
:: the banner only -- the install below does not branch on the answer.
for /f "usebackq delims=" %%I in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "(Get-CimInstance Win32_OperatingSystem).Caption" 2^>nul`) do set "OSCAPTION=%%I"
for /f "usebackq delims=" %%I in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "(Get-CimInstance Win32_OperatingSystem).ProductType" 2^>nul`) do set "PRODTYPE=%%I"
if "%OSCAPTION%"=="" set "OSCAPTION=Windows (edition not detected)"
echo   [ok] %OSCAPTION%

:: ------------------------------------------------------------- install

echo.
echo == Installing the SNMP service
sc query SNMP >nul 2>&1
if not errorlevel 1 (
  echo   [ok] SNMP service already present -- reconfiguring
  goto configure
)

if "%DRY_RUN%"=="1" (
  echo   would install the SNMP feature
  goto configure
)

if not exist "%NMS_DIR%" mkdir "%NMS_DIR%" >nul 2>&1
echo ==== %DATE% %TIME%  nms-agent-setup install attempt >"%RUNLOG%" 2>nul

:: ----------------------------------------------------------- why it fails
:: Reached only when SNMP is absent, i.e. only when a feature install is
:: about to run. SNMP is a Feature on Demand: its payload is not in the
:: installed image and has to be fetched. Three machine states stop that
:: fetch, none of them visible in DISM's own message, and all three differ
:: between a stock laptop (where this script works first time) and a managed
:: desktop (where it does not). They are reported before the attempt rather
:: than guessed at after it.
set "REBOOT_PENDING="
reg query "HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending" >nul 2>&1
if not errorlevel 1 set "REBOOT_PENDING=1"
reg query "HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired" >nul 2>&1
if not errorlevel 1 set "REBOOT_PENDING=1"
if defined REBOOT_PENDING (
  echo   [WARN] a servicing reboot is already pending on this host.
  echo          Feature installs routinely fail until it has been taken.
)

:: UseWUServer=1 means Windows Update requests go to WSUS. WSUS does not
:: serve Feature-on-Demand payloads, so unless the companion policy
:: "Download repair content and optional features directly from Windows
:: Update" is enabled, the fetch is refused -- error 0x800f0954.
set "WSUS="
for /f "tokens=3" %%V in ('reg query "%AU_KEY%" /v UseWUServer 2^>nul ^| findstr /i "UseWUServer"') do set "WSUS=%%V"
:: RepairContentServerSource=2 is the "download optional features directly
:: from Windows Update instead of WSUS" opt-out. Without reading it the WSUS
:: warning fires on hosts already configured correctly, and a warning that
:: cries wolf gets ignored on the host where it is true.
set "RCS="
for /f "tokens=3" %%V in ('reg query "%SVC_KEY%" /v RepairContentServerSource 2^>nul ^| findstr /i "RepairContentServerSource"') do set "RCS=%%V"
if /i "%WSUS%"=="0x1" if not "%RCS%"=="0x2" (
  if not defined FOD_SOURCE (
    echo   [WARN] this host is pointed at a WSUS server, which does not serve
    echo          optional-feature payloads, and the policy that sends
    echo          optional features to Windows Update instead is not set.
    echo          This is the usual cause of 0x800f0954 below. Either:
    echo            re-run with /wufix       sets that policy for one DISM
    echo                                     run and puts it back after, and
    echo                                     needs Windows Update reachable
    echo            re-run with /source:     install from Features on Demand
    echo                                     media, no internet needed
    echo          The durable fix is the Group Policy "Specify settings for
    echo          optional component installation and component repair".
  )
)

:: This one overrides the opt-out above: with it set, the host is forbidden
:: from touching Windows Update at all, so no amount of policy juggling will
:: fetch a payload and Features on Demand media is the only route. Knowing
:: that before spending ten minutes on /wufix is the point of checking.
set "NOWU="
for /f "tokens=3" %%V in ('reg query "%WU_KEY%" /v DoNotConnectToWindowsUpdateInternetLocations 2^>nul ^| findstr /i "DoNotConnect"') do set "NOWU=%%V"
if /i "%NOWU%"=="0x1" (
  echo   [WARN] policy "Do not connect to any Windows Update Internet
  echo          locations" is set on this host. It overrides the
  echo          optional-features opt-out, so /wufix cannot work here.
  echo          Use /source: with Features on Demand media.
)

:: And whether the payload CDN is reachable at all. A policy change cannot
:: conjure a route, so this is the difference between /wufix being worth a
:: try and being ten wasted minutes. Raw TCP, so a proxy-only network reads
:: as unreachable -- which, for DISM's purposes, it effectively is.
set "WU_REACH="
for /f "usebackq delims=" %%R in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "if (Test-NetConnection -ComputerName 'tlu.dl.delivery.mp.microsoft.com' -Port 443 -InformationLevel Quiet -WarningAction SilentlyContinue) { 'yes' } else { 'no' }" 2^>nul`) do set "WU_REACH=%%R"
if "%WU_REACH%"=="yes" echo   [ok] the Windows Update payload CDN answers on 443
if "%WU_REACH%"=="no" (
  echo   [WARN] the Windows Update payload CDN does not answer on 443 from
  echo          this host. No policy change can fix that; use /source:.
)

:: A disabled Windows Update service does not stop DISM asking, it stops
:: DISM getting an answer, so the symptom is a long silence.
set "WUSTART="
for /f "tokens=3" %%V in ('sc qc wuauserv 2^>nul ^| findstr /i "START_TYPE"') do set "WUSTART=%%V"
if "%WUSTART%"=="4" (
  echo   [WARN] the Windows Update service is disabled. The payload download
  echo          cannot run; use /source: or start wuauserv.
)

:: ----------------------------------------------------------- the attempts
:: Each method is attempted in turn and success is decided by whether the
:: service actually appears, rather than by trusting a SKU guess. Picking the
:: branch up front is what breaks on current Windows 11, where the SKU query
:: can come back empty and the script then runs the server-only path on a
:: client OS. Running the wrong one here is merely a no-op.

:: Read the capability identity off this machine instead of hardcoding the
:: version suffix. /English pins the label so the parse survives a localised
:: Windows.
set "CAPNAME="
set "CAP_FOUND="
for /f "usebackq tokens=2 delims=:" %%I in (`dism /Online /English /Get-Capabilities 2^>nul ^| findstr /i /c:"SNMP.Client"`) do (
  if not defined CAPNAME set "CAPNAME=%%I"
)
if defined CAPNAME set "CAPNAME=%CAPNAME: =%"
if defined CAPNAME set "CAP_FOUND=1"
if not defined CAPNAME (
  set "CAPNAME=%CAP_FALLBACK%"
  echo   [WARN] could not list capabilities; assuming %CAP_FALLBACK%
)

echo   trying client capability via DISM: %CAPNAME%
if defined FOD_SOURCE echo   payload source: %FOD_SOURCE%
echo   this normally takes 1-3 minutes and can take longer on a slow link.
echo   DISM output goes to %RUNLOG%
call :dismcap "%CAPNAME%"
set "DRC=%errorlevel%"
echo   DISM exit code: %DRC%

:: 3010 is ERROR_SUCCESS_REBOOT_REQUIRED: the payload is staged and the
:: service appears after the restart. Reporting that as "could not be
:: installed" -- which is what this script used to do -- sends the operator
:: looking for a problem that has already been solved.
if "%DRC%"=="3010" set "REBOOT_PENDING=1"

sc query SNMP >nul 2>&1
if not errorlevel 1 goto installed

:: Retry with the WSUS opt-out set, if that was asked for. Placed here, after
:: the first attempt and before the older routes, because it is a retry of
:: the attempt that matters and not a fallback to a different one.
if "%WU_FIX%"=="1" call :wuretry

:: The two older install routes are skipped when /Get-Capabilities answered,
:: because a host that reports SNMP.Client as a capability is a host where
:: neither of them can work: Install-WindowsFeature has no ServerManager to
:: import, and /Enable-Feature /FeatureName:SNMP returns 0x800f080c "Feature
:: name SNMP is unknown" -- which, being the last thing written, became the
:: tail of the log and hid the real 0x800f0954 above it. This is not the SKU
:: guess the comment above warns against: it branches on what the machine
:: itself reported is available.
if defined CAP_FOUND (
  echo   skipping the server and legacy feature routes: this host offers
  echo   SNMP as a capability, so neither of them applies here
  goto installcheck
)

sc query SNMP >nul 2>&1
if errorlevel 1 (
  echo   trying server feature via Install-WindowsFeature...
  powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "Import-Module ServerManager -ErrorAction SilentlyContinue; Install-WindowsFeature -Name SNMP-Service -IncludeManagementTools | Out-Null" >>"%RUNLOG%" 2>&1
)
sc query SNMP >nul 2>&1
if errorlevel 1 (
  echo   trying legacy optional feature via DISM /Enable-Feature...
  dism /Online /English /NoRestart /Enable-Feature /FeatureName:SNMP /All >>"%RUNLOG%" 2>&1
)

:installcheck
sc query SNMP >nul 2>&1
if not errorlevel 1 goto installed

:: 3010 from DISM is ERROR_SUCCESS_REBOOT_REQUIRED: the payload went on
:: successfully and the service register completes at the restart. That is a
:: different answer from "could not be installed", and exits 4 rather than 2
:: so a deployment tool can tell the two apart.
if "%DRC%"=="3010" (
  echo.
  echo   [WARN] the SNMP feature is installed but this host must restart
  echo          before the service appears.
  echo.
  echo          Restart, then run this script again to finish the
  echo          configuration. Nothing done so far needs repeating.
  set "RC=4" & goto :end
)

:: Still absent. The exit code alone is not enough to act on, so the log is
:: searched for the specific failures that have a specific remedy. The search
:: reads this run's log only, so an error from a previous attempt is never
:: reported as if it had just happened.
echo.
echo   [FAIL] the SNMP feature could not be installed
call :logsays "0x800f0954" "the payload download was refused -- this host cannot fetch optional features from Windows Update. See the note below."
call :logsays "0x800f081f" "the source given does not contain the SNMP payload. Features on Demand media is required; the plain Windows installation ISO does not carry it."
call :logsays "0x800f0906" "the payload source could not be reached or read."
call :logsays "0x800f0922" "servicing failed part-way. Take the pending reboot, then re-run."
call :logsays "0x8024402c" "Windows Update could not be contacted (proxy or name resolution)."
call :logsays "0x80240438" "Windows Update is blocked by policy on this host."
call :logsays "0x800f0907" "the download was refused and the configured source is unusable -- see 0x800f0954."
call :logsays "0x800f080c" "a feature name was not recognised. On its own this is harmless: it is the legacy route, which no current build offers. The real error is further up the log."
if defined REBOOT_PENDING (
  echo          A reboot is pending. That alone is enough to block this;
  echo          restart the host and re-run.
)
echo.
:: The heading is printed by PowerShell, not by echo, so that a run with no
:: log -- DISM absent, or the write refused -- does not print a heading over
:: nothing and leave the operator looking for output that was never there.
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "if ((Test-Path $env:RUNLOG) -and ((Get-Item $env:RUNLOG).Length -gt 0)) { '         Last lines of the DISM log:'; Get-Content -LiteralPath $env:RUNLOG -Tail 10 | ForEach-Object { '            ' + $_ }; '' }" 2>nul
if /i "%WSUS%"=="0x1" if not "%RCS%"=="0x2" if "%WU_FIX%"=="0" (
  echo.
  echo          This host is WSUS-managed and the optional-feature opt-out is
  echo          not set, which matches 0x800f0954 exactly. Try, in order:
  echo            1. re-run with /wufix
  echo            2. re-run with /source: pointed at Features on Demand media
  echo            3. ask for the Group Policy to be set for these machines
  echo.
)
if "%WU_FIX%"=="1" if "%WU_REACH%"=="no" (
  echo.
  echo          /wufix was tried and this host cannot reach the Windows
  echo          Update payload CDN, so there was nowhere for the payload to
  echo          come from. /source: with Features on Demand media is the
  echo          only route left.
  echo.
)
echo          Check by hand whether the feature is even offered here:
echo            DISM /Online /English /Get-Capabilities ^| findstr /i snmp
echo          This run: %RUNLOG%
echo          All runs: %LOG%
echo          DISM's own detail: %WINDIR%\Logs\DISM\dism.log
call :keeplog
set "RC=2" & goto :end

:installed
call :keeplog
echo   [ok] installed
if defined REBOOT_PENDING echo   [WARN] a reboot is pending; take it when convenient

:: ------------------------------------------------------------- configure

:configure
echo.
echo == Configuring community and permitted manager

if "%DRY_RUN%"=="1" (
  echo   would set community '%COMMUNITY%' READ ONLY, permitted manager %MANAGER%
  goto firewall
)

:: Drop any community this script previously created, so re-running with a
:: new community does not leave the old one authorised.
for /f "skip=2 tokens=1,2*" %%A in ('reg query "%SNMP_KEY%\ValidCommunities" 2^>nul') do (
  if /i not "%%A"=="%COMMUNITY%" reg delete "%SNMP_KEY%\ValidCommunities" /v "%%A" /f >nul 2>&1
)

:: Access right 4 = READ ONLY. (2 = read-only w/o notify, 8 = read-write,
:: 16 = read-create.) Read-only is all this NMS needs.
reg add "%SNMP_KEY%\ValidCommunities" /v "%COMMUNITY%" /t REG_DWORD /d 4 /f >nul
if errorlevel 1 ( echo   [FAIL] could not write the community & set "RC=2" & goto :end )
echo   [ok] community '%COMMUNITY%' set READ ONLY

:: PermittedManagers is an ordered list of REG_SZ values named 1,2,3...
:: Clearing it first is what enforces "this manager only" -- an empty key
:: means "accept from any host".
for /f "skip=2 tokens=1" %%A in ('reg query "%SNMP_KEY%\PermittedManagers" 2^>nul') do (
  reg delete "%SNMP_KEY%\PermittedManagers" /v "%%A" /f >nul 2>&1
)
reg add "%SNMP_KEY%\PermittedManagers" /v "1" /t REG_SZ /d "%MANAGER%" /f >nul
if errorlevel 1 ( echo   [FAIL] could not write the permitted manager & set "RC=2" & goto :end )
echo   [ok] SNMP accepted only from %MANAGER%

:: sysServices 79 advertises the full agent capability bitmask, and the
:: RFC1156Agent values populate sysContact / sysLocation in the inventory.
reg add "%SNMP_KEY%\RFC1156Agent" /v "sysServices" /t REG_DWORD /d 79 /f >nul 2>&1
reg add "%SNMP_KEY%\RFC1156Agent" /v "sysContact"  /t REG_SZ /d "NMS Administrator" /f >nul 2>&1
reg add "%SNMP_KEY%\RFC1156Agent" /v "sysLocation" /t REG_SZ /d "Set via nms-agent-setup.bat" /f >nul 2>&1

:: Ensure the extension agents that serve Host Resources (CPU, storage,
:: processes) and the LAN manager MIB are registered. Present by default,
:: re-asserted here because a stripped image can be missing them.
reg add "%SNMP_KEY%\ExtensionAgents" /v "LANManagerMIB2Agent" /t REG_SZ ^
  /d "SOFTWARE\Microsoft\LANManagerMIB2Agent\CurrentVersion" /f >nul 2>&1
reg add "%SNMP_KEY%\ExtensionAgents" /v "HostMIB" /t REG_SZ ^
  /d "SOFTWARE\Microsoft\HostMIB\CurrentVersion" /f >nul 2>&1
echo   [ok] host-resources extension agent registered

:: ------------------------------------------------------------- firewall

:firewall
if "%TOUCH_FIREWALL%"=="0" (
  echo.
  echo   [WARN] skipping firewall changes ^(/nofirewall^)
  goto service
)
echo.
echo == Allowing UDP/161 from %MANAGER%
if "%DRY_RUN%"=="1" (
  echo   would add firewall rule "NMS SNMP from %MANAGER%"
  goto service
)
netsh advfirewall firewall delete rule name="NMS SNMP from %MANAGER%" >nul 2>&1
netsh advfirewall firewall add rule name="NMS SNMP from %MANAGER%" ^
  dir=in action=allow protocol=UDP localport=161 remoteip=%MANAGER% profile=any >nul
if errorlevel 1 (
  echo   [WARN] could not add the firewall rule -- add it by hand if the
  echo          firewall is enabled
) else (
  echo   [ok] inbound rule added
)

:: ------------------------------------------------------------- service

:service
echo.
echo == Starting the SNMP service
if "%DRY_RUN%"=="1" (
  echo   would set SNMP to automatic start and restart it
  goto syslog
)
sc config SNMP start= auto >nul 2>&1
net stop SNMP >nul 2>&1
net start SNMP >nul 2>&1
:: Polled rather than read once. A freshly installed service on a slow or
:: busy host is still START_PENDING when the single check used to run, and
:: reporting "did not start" for a service that starts a second later sends
:: the operator after a fault that does not exist.
set "STARTED="
for /l %%N in (1,1,5) do (
  if not defined STARTED (
    sc query SNMP | findstr /i "RUNNING" >nul
    if not errorlevel 1 set "STARTED=1"
    if not defined STARTED call :waitsec 2
  )
)
if not defined STARTED (
  echo   [FAIL] the SNMP service did not start
  echo          check: eventvwr.msc  ^> Windows Logs ^> System
  echo          and:   sc query SNMP
  set "RC=3" & goto :end
)
echo   [ok] SNMP running, set to start automatically

:: ------------------------------------------------------------- syslog

:syslog
if "%WITH_SYSLOG%"=="0" goto verify
echo.
echo == Forwarding the event log to %MANAGER%:%SYSLOG_PORT%/udp

:: Windows has no built-in syslog client, so rather than pull in a
:: third-party agent this installs a small PowerShell forwarder driven by a
:: scheduled task. It keeps a bookmark of the last record it sent, so a
:: restart does not replay the whole log.
set "FWD_DIR=%ProgramData%\NMS"
set "FWD_PS=%FWD_DIR%\nms-syslog-forward.ps1"

if "%DRY_RUN%"=="1" (
  echo   would install %FWD_PS% and a scheduled task running it every 5 minutes
  goto verify
)

if not exist "%FWD_DIR%" mkdir "%FWD_DIR%" >nul 2>&1

set "B64="
set "B64=%B64%77u/IyBOTVMgc3lzbG9nIGZvcndhcmRlciBmb3IgV2luZG93cy4KIwojIFdpbmRvd3MgaGFzIG5vIGJ1aWx0LWluIHN5c2xvZyBjbGllbnQsIHNvIHRoaXMgc2VuZHMgbmV3IGV2ZW50LWxvZyByZWNvcmRzCiMgdG8gdGhlIE5NUyBjb2xsZWN0b3IgYXMgUkZDIDMxNjQgVURQIHBhY2tldHMuIG5tcy1hZ2VudC1zZXR1cC5iYXQgaW5zdGFsbHMKIyBpdCB0byAlUHJvZ3JhbURhdGElXE5NUyBhbmQgZHJpdmVzIGl0IGZyb20gYSBzY2hlZHVsZWQgdGFzazsgaXQgaXMgYWxzbwojIGZpbmUgdG8gcnVuIGJ5IGhhbmQuCiMKIyAgIHBv"
set "B64=%B64%d2Vyc2hlbGwgLUV4ZWN1dGlvblBvbGljeSBCeXBhc3MgLUZpbGUgbm1zLXN5c2xvZy1mb3J3YXJkLnBzMSBgCiMgICAgICAgLVNlcnZlciAxOTIuMTY4LjIuMTkwIC1Qb3J0IDUxNAojCiMgQSBib29rbWFyayBmaWxlIGhvbGRzIHRoZSB0aW1lc3RhbXAgb2YgdGhlIG5ld2VzdCByZWNvcmQgYWxyZWFkeSBzZW50LCBzbyBhCiMgcmVzdGFydCByZXN1bWVzIHJhdGhlciB0aGFuIHJlcGxheWluZyB0aGUgd2hvbGUgbG9nLgoKW0NtZGxldEJpbmRpbmcoKV0KcGFyYW0oCiAgICBbUGFyYW1ldGVyKE1hbmRhdG9yeSA9ICR0cnVlKV1b"
set "B64=%B64%c3RyaW5nXSAkU2VydmVyLAogICAgW2ludF0gICAgICAkUG9ydCAgICAgID0gNTE0LAogICAgW3N0cmluZ1tdXSAkTG9nTmFtZSAgID0gQCgnU3lzdGVtJywgJ0FwcGxpY2F0aW9uJyksCiAgICBbaW50XSAgICAgICRNYXhFdmVudHMgPSA1MDAsCiAgICBbc3RyaW5nXSAgICRTdGF0ZVBhdGggPSAoSm9pbi1QYXRoICRlbnY6UHJvZ3JhbURhdGEgJ05NU1xzeXNsb2ctYm9va21hcmsudHh0JykKKQoKJEVycm9yQWN0aW9uUHJlZmVyZW5jZSA9ICdTdG9wJwoKIyBXaW5kb3dzIGV2ZW50IGxldmVsIC0+IHN5c2xvZyBzZXZlcml0eS4K"
set "B64=%B64%IyAgIDEgQ3JpdGljYWwgLT4gMiBjcml0aWNhbCAgIDIgRXJyb3IgICAtPiAzIGVycm9yCiMgICAzIFdhcm5pbmcgIC0+IDQgd2FybmluZyAgICA0IEluZm8gICAgLT4gNiBpbmZvICAgIDUgVmVyYm9zZSAtPiA3IGRlYnVnCiRzZXZlcml0eU9mID0gQHsgMSA9IDI7IDIgPSAzOyAzID0gNDsgNCA9IDY7IDUgPSA3IH0KJGZhY2lsaXR5ID0gMTYgICAjIGxvY2FsMAoKJHN0YXRlRGlyID0gU3BsaXQtUGF0aCAtUGFyZW50ICRTdGF0ZVBhdGgKaWYgKCRzdGF0ZURpciAtYW5kIC1ub3QgKFRlc3QtUGF0aCAkc3RhdGVEaXIpKSB7CiAg"
set "B64=%B64%ICBOZXctSXRlbSAtSXRlbVR5cGUgRGlyZWN0b3J5IC1QYXRoICRzdGF0ZURpciAtRm9yY2UgfCBPdXQtTnVsbAp9CgojIFJlc3VtZSBmcm9tIHRoZSBib29rbWFyazsgZmlyc3QgcnVuIGNvdmVycyB0aGUgbGFzdCBmaXZlIG1pbnV0ZXMgc28gYSBmcmVzaAojIGluc3RhbGwgZG9lcyBub3QgZmxvb2QgdGhlIGNvbGxlY3RvciB3aXRoIGhpc3RvcmljYWwgcmVjb3Jkcy4KJGFmdGVyID0gKEdldC1EYXRlKS5BZGRNaW51dGVzKC01KQppZiAoVGVzdC1QYXRoICRTdGF0ZVBhdGgpIHsKICAgICRzYXZlZCA9IChHZXQtQ29udGVudCAt"
set "B64=%B64%UGF0aCAkU3RhdGVQYXRoIC1GaXJzdCAxKS5UcmltKCkKICAgICRwYXJzZWQgPSBbZGF0ZXRpbWVdOjpNaW5WYWx1ZQogICAgaWYgKFtkYXRldGltZV06OlRyeVBhcnNlKCRzYXZlZCwgW3JlZl0gJHBhcnNlZCkpIHsgJGFmdGVyID0gJHBhcnNlZCB9Cn0KCiRldmVudHMgPSBAKCkKdHJ5IHsKICAgICRldmVudHMgPSBAKEdldC1XaW5FdmVudCAtTWF4RXZlbnRzICRNYXhFdmVudHMgLUZpbHRlckhhc2h0YWJsZSBAewogICAgICAgIExvZ05hbWUgICA9ICRMb2dOYW1lCiAgICAgICAgU3RhcnRUaW1lID0gJGFmdGVyCiAgICB9IC1F"
set "B64=%B64%cnJvckFjdGlvbiBTaWxlbnRseUNvbnRpbnVlIHwgU29ydC1PYmplY3QgVGltZUNyZWF0ZWQpCn0KY2F0Y2ggewogICAgIyBObyBtYXRjaGluZyByZWNvcmRzIGlzIHJlcG9ydGVkIGFzIGEgdGVybWluYXRpbmcgZXJyb3IgYnkgR2V0LVdpbkV2ZW50LgogICAgJGV2ZW50cyA9IEAoKQp9CgppZiAoJGV2ZW50cy5Db3VudCAtZXEgMCkgewogICAgV3JpdGUtVmVyYm9zZSAnbm8gbmV3IGV2ZW50cycKICAgIGV4aXQgMAp9CgokaG9zdE5hbWUgPSAkZW52OkNPTVBVVEVSTkFNRQokbmV3ZXN0ID0gJGFmdGVyCiRzZW50ID0gMAokdWRw"
set "B64=%B64%ID0gTmV3LU9iamVjdCBTeXN0ZW0uTmV0LlNvY2tldHMuVWRwQ2xpZW50Cgp0cnkgewogICAgZm9yZWFjaCAoJGUgaW4gJGV2ZW50cykgewogICAgICAgICRzZXZlcml0eSA9ICRzZXZlcml0eU9mW1tpbnRdICRlLkxldmVsXQogICAgICAgIGlmICgtbm90ICRzZXZlcml0eSkgeyAkc2V2ZXJpdHkgPSA2IH0KICAgICAgICAkcHJpID0gKCRmYWNpbGl0eSAqIDgpICsgJHNldmVyaXR5CgogICAgICAgICRzdGFtcCA9ICRlLlRpbWVDcmVhdGVkLlRvU3RyaW5nKCdNTU0gZGQgSEg6bW06c3MnLCBbR2xvYmFsaXphdGlvbi5DdWx0dXJl"
set "B64=%B64%SW5mb106OkludmFyaWFudEN1bHR1cmUpCgogICAgICAgICMgQ29sbGFwc2UgbmV3bGluZXM6IG9uZSBzeXNsb2cgcmVjb3JkIGlzIG9uZSBsaW5lLCBhbmQgZXZlbnQKICAgICAgICAjIG1lc3NhZ2VzIGFyZSBmcmVxdWVudGx5IG11bHRpLXBhcmFncmFwaC4KICAgICAgICAkbWVzc2FnZSA9ICgkZS5NZXNzYWdlIC1yZXBsYWNlICdccysnLCAnICcpLlRyaW0oKQogICAgICAgIGlmICgkbWVzc2FnZS5MZW5ndGggLWd0IDkwMCkgeyAkbWVzc2FnZSA9ICRtZXNzYWdlLlN1YnN0cmluZygwLCA5MDApIH0KCiAgICAgICAgJHRhZyA9"
set "B64=%B64%ICgkZS5Qcm92aWRlck5hbWUgLXJlcGxhY2UgJ1teQS1aYS16MC05Ll8tXScsICcnKQogICAgICAgICRsaW5lID0gJzx7MH0+ezF9IHsyfSB7M31bezR9XTogezV9JyAtZiAkcHJpLCAkc3RhbXAsICRob3N0TmFtZSwgJHRhZywgJGUuSWQsICRtZXNzYWdlCgogICAgICAgICRieXRlcyA9IFtUZXh0LkVuY29kaW5nXTo6QVNDSUkuR2V0Qnl0ZXMoJGxpbmUpCiAgICAgICAgJG51bGwgPSAkdWRwLlNlbmQoJGJ5dGVzLCAkYnl0ZXMuTGVuZ3RoLCAkU2VydmVyLCAkUG9ydCkKICAgICAgICAkc2VudCsrCgogICAgICAgIGlmICgkZS5U"
set "B64=%B64%aW1lQ3JlYXRlZCAtZ3QgJG5ld2VzdCkgeyAkbmV3ZXN0ID0gJGUuVGltZUNyZWF0ZWQgfQogICAgfQp9CmZpbmFsbHkgewogICAgJHVkcC5DbG9zZSgpCn0KCiMgQWR2YW5jZSB0aGUgYm9va21hcmsgcGFzdCB0aGUgbmV3ZXN0IHJlY29yZCBzZW50LgokbmV3ZXN0LkFkZFNlY29uZHMoMSkuVG9TdHJpbmcoJ28nKSB8IFNldC1Db250ZW50IC1QYXRoICRTdGF0ZVBhdGggLUVuY29kaW5nIEFTQ0lJCgpXcml0ZS1WZXJib3NlICgiZm9yd2FyZGVkIHswfSBldmVudChzKSB0byB7MX06ezJ9IiAtZiAkc2VudCwgJFNlcnZlciwgJFBv"
set "B64=%B64%cnQpCg=="

:: The forwarder is embedded as base64 rather than built with echo lines:
:: batch escaping of a PowerShell script's parentheses, pipes and angle
:: brackets is a reliable source of silent corruption.
powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command ^
  "[IO.File]::WriteAllBytes('%FWD_PS%', [Convert]::FromBase64String($env:B64))" 2>nul

if not exist "%FWD_PS%" (
  echo   [WARN] could not write the forwarder script; syslog not enabled
  goto verify
)

schtasks /Delete /TN "NMS Syslog Forward" /F >nul 2>&1
schtasks /Create /TN "NMS Syslog Forward" /SC MINUTE /MO 5 /RU SYSTEM /RL HIGHEST /F ^
  /TR "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File \"%FWD_PS%\" -Server %MANAGER% -Port %SYSLOG_PORT%" >nul 2>&1
if errorlevel 1 (
  echo   [WARN] could not register the scheduled task; syslog not enabled
) else (
  schtasks /Run /TN "NMS Syslog Forward" >nul 2>&1
  echo   [ok] forwarder installed, runs every 5 minutes as SYSTEM
  echo   [ok] script: %FWD_PS%
)

:: ------------------------------------------------------------- verify

:verify
echo.
echo == Verifying
if "%DRY_RUN%"=="1" (
  echo dry run complete -- nothing was changed
  set "RC=0" & goto :end
)

sc query SNMP | findstr /i "RUNNING" >nul
if errorlevel 1 (
  echo   [FAIL] SNMP is not running
  set "RC=3" & goto :end
)
echo   [ok] service state: RUNNING

:: /c: keeps this one literal. Without it findstr splits the quoted value on
:: the space into two patterns, ":161" and an empty one, and an empty pattern
:: matches every line -- so the check would always report success.
set "BOUND="
for /l %%N in (1,1,4) do (
  if not defined BOUND (
    netstat -ano -p UDP | findstr /c:":161 " >nul
    if not errorlevel 1 set "BOUND=1"
    if not defined BOUND call :waitsec 2
  )
)
if defined BOUND (
  echo   [ok] listening on UDP/161
) else (
  echo   [WARN] nothing is listening on UDP/161 yet -- give the service a
  echo          moment, then re-check with: netstat -ano -p UDP ^| findstr ":161"
)

for /f "skip=2 tokens=1" %%A in ('reg query "%SNMP_KEY%\PermittedManagers" 2^>nul') do set "HAS_MGR=1"
if defined HAS_MGR ( echo   [ok] permitted-manager list is set ) else ( echo   [WARN] permitted-manager list is empty -- any host could poll this device )

:: The host's own address, not the manager's. It is the next thing the
:: operator has to type into the NMS, and until now the script printed every
:: address except the one it was asked about.
call :hostip

echo.
echo  ============================================================
echo    INSTALLATION COMPLETED SUCCESSFULLY
echo  ============================================================
echo.
echo    This device's IP address : %HOST_IP%
echo    Hostname                 : %COMPUTERNAME%
if defined HOST_IP_EXTRA echo    Other addresses          : %HOST_IP_EXTRA%
echo.
echo    Manager allowed          : %MANAGER%
echo    Community                : %COMMUNITY%
echo    Listening on             : udp/161
if "%WITH_SYSLOG%"=="1" echo    Syslog target            : %MANAGER%:%SYSLOG_PORT%/udp
echo.
echo  ============================================================
echo.
if defined HOST_IP_EXTRA (
  echo  This host has more than one address. The one shown first is the one
  echo  %MANAGER% will see, so that is the one to add in the NMS.
  echo.
)
echo  Next, in the NMS: add a credential with this community, then run
echo  Discovery against this host's subnet -- or Rescan, if this host is
echo  already in the inventory -- and add it as %HOST_IP%.
echo.
echo  Verify from the NMS server:
echo    snmpwalk -v2c -c %COMMUNITY% %HOST_IP% 1.3.6.1.2.1.25.2.3.1.3
set "RC=0" & goto :end

:: ------------------------------------------------------------- usage

:usage
echo.
echo NMS end-device setup -- Windows
echo.
echo   nms-agent-setup.bat /manager:^<NMS_IP^> /community:^<STRING^> [options]
echo.
echo Required:
echo   /manager:^<IP^>        Address of the NMS server. The SNMP service and
echo                        the Windows firewall reject every other source.
echo   /community:^<STRING^>  SNMP v2c read-only community. Must match the
echo                        credential configured in the NMS.
echo.
echo Options:
echo   /syslog              Forward the Windows event log to the manager.
echo   /syslogport:^<PORT^>   Syslog destination port ^(default 514^).
echo   /source:^<PATH^>       Feature payload source for a host that cannot
echo                        reach Windows Update ^(a Features on Demand ISO^).
echo   /wufix               Work around a WSUS-blocked feature download
echo                        ^(0x800f0954^): set the policy, retry, restore it.
echo   /nofirewall          Skip firewall changes.
echo   /nopause             Do not wait for a keypress before closing.
echo   /dryrun              Print what would happen; change nothing.
echo   /help, /?           This text.
echo.
echo Must be run from an elevated command prompt.
set "RC=1" & goto :end

:: ------------------------------------------------------------- helpers

:dismcap
:: Add a capability by name. Returns DISM's own exit code, which the previous
:: version of this script discarded along with DISM's output -- so a failure
:: here produced the words "trying client capability (DISM)..." and nothing
:: else, on any machine, for any cause. /Quiet is deliberately not used: the
:: log is the only record of why an install failed on a machine the operator
:: may not be sitting at.
if defined FOD_SOURCE (
  dism /Online /English /NoRestart /Add-Capability /CapabilityName:%~1 /Source:"%FOD_SOURCE%" /LimitAccess >>"%RUNLOG%" 2>&1
) else (
  dism /Online /English /NoRestart /Add-Capability /CapabilityName:%~1 >>"%RUNLOG%" 2>&1
)
exit /b %errorlevel%

:wuretry
:: Two stages, because the first real host to run this proved one was not
:: enough. Every value is read before it is written and written back
:: afterwards whatever the outcome: these are policy values on a managed
:: machine, and a setup script that leaves an update policy changed is a
:: change nobody would think to look for later. A domain policy refresh would
:: revert them anyway; this only has to hold for the length of a DISM run.
set "OLD_RCS="
set "OLD_UWS="
set "UWS_TOUCHED="
echo.
echo == Retrying with optional features sent to Windows Update, per /wufix
for /f "tokens=3" %%V in ('reg query "%SVC_KEY%" /v RepairContentServerSource 2^>nul ^| findstr /i "RepairContentServerSource"') do set "OLD_RCS=%%V"
reg add "%SVC_KEY%" /v RepairContentServerSource /t REG_DWORD /d 2 /f >nul 2>&1
if errorlevel 1 (
  echo   [WARN] could not set the policy value; skipping the retry
  exit /b 0
)
if defined OLD_RCS (
  echo   stage 1: RepairContentServerSource was %OLD_RCS%, now 0x2
) else (
  echo   stage 1: RepairContentServerSource was unset, now 0x2
)
call :dismcap "%CAPNAME%"
set "DRC=%errorlevel%"
echo   DISM exit code: %DRC%
if "%DRC%"=="3010" set "REBOOT_PENDING=1"
sc query SNMP >nul 2>&1
if not errorlevel 1 goto wurestore

:: Stage 2. The servicing stack reads the opt-out above, but the Windows
:: Update agent still holds the WSUS redirect, and on some hosts that is what
:: the payload request follows -- which is exactly what stage 1 failing with
:: 0x800f0954 a second time looks like. Clearing UseWUServer and restarting
:: the agent is the step that gets past that.
if not "%WSUS%"=="0x1" goto wurestore
if /i "%NOWU%"=="0x1" (
  echo   stage 2 skipped: this host is barred from Windows Update by policy
  goto wurestore
)
if "%WU_REACH%"=="no" (
  echo   stage 2 skipped: the payload CDN is unreachable from this host
  goto wurestore
)
echo   stage 2: clearing UseWUServer and restarting the update agent
for /f "tokens=3" %%V in ('reg query "%AU_KEY%" /v UseWUServer 2^>nul ^| findstr /i "UseWUServer"') do set "OLD_UWS=%%V"
reg add "%AU_KEY%" /v UseWUServer /t REG_DWORD /d 0 /f >nul 2>&1
if errorlevel 1 (
  echo   [WARN] could not clear UseWUServer; leaving stage 2
  goto wurestore
)
set "UWS_TOUCHED=1"
net stop wuauserv >nul 2>&1
net start wuauserv >nul 2>&1
call :waitsec 3
call :dismcap "%CAPNAME%"
set "DRC=%errorlevel%"
echo   DISM exit code: %DRC%
if "%DRC%"=="3010" set "REBOOT_PENDING=1"

:wurestore
if defined OLD_RCS (
  reg add "%SVC_KEY%" /v RepairContentServerSource /t REG_DWORD /d %OLD_RCS% /f >nul 2>&1
  echo   restored RepairContentServerSource to %OLD_RCS%
) else (
  reg delete "%SVC_KEY%" /v RepairContentServerSource /f >nul 2>&1
  echo   restored RepairContentServerSource to unset
)
if defined UWS_TOUCHED (
  if defined OLD_UWS (
    reg add "%AU_KEY%" /v UseWUServer /t REG_DWORD /d %OLD_UWS% /f >nul 2>&1
    echo   restored UseWUServer to %OLD_UWS%
  ) else (
    reg delete "%AU_KEY%" /v UseWUServer /f >nul 2>&1
    echo   restored UseWUServer to unset
  )
  net stop wuauserv >nul 2>&1
  net start wuauserv >nul 2>&1
  echo   update agent restarted
)
exit /b 0

:keeplog
:: Fold this run's DISM output into the cumulative log, so both "what just
:: happened" and "what has happened on this host" stay answerable.
if not exist "%RUNLOG%" exit /b 0
type "%RUNLOG%" >>"%LOG%" 2>nul
exit /b 0

:logsays
:: If this run's DISM log mentions error code %1, print explanation %2.
:: /c: because the pattern has to be literal -- see the findstr trap in
:: README.md. Wine implements neither findstr /c: nor find, so this one
:: subroutine cannot be exercised off Windows; it is kept to a single
:: errorlevel test for that reason, and the failure message and log path
:: above do not depend on it.
::
:: Two constraints on the message text, both learned the hard way on the
:: first real host to reach this code.
::
:: Keep it under about 200 characters. Nothing in cmd minds a longer one --
:: the line limit is 8191 -- but Wine rejects the `call` outright above
:: roughly 220, so a longer message is one that cannot be rehearsed before it
:: ships to a machine nobody is sitting at.
::
:: No angle brackets. `echo %~2` strips the quotes the argument arrived in,
:: so a '<' becomes a redirection operator and cmd replaces the whole line
:: with "The system cannot find the file specified." -- which is what
:: happened to the 0x800f0954 explanation on the first real host that hit it,
:: the one run where that line was the entire point.
if not exist "%RUNLOG%" exit /b 0
findstr /i /c:%1 "%RUNLOG%" >nul 2>&1
if errorlevel 1 exit /b 0
echo          %~1: %~2
exit /b 0

:waitsec
:: Sleep %1 seconds. ping rather than timeout: timeout fails outright when
:: stdin is redirected, which is exactly how a deployment tool runs this.
ping -n %~1 -w 1000 127.0.0.1 >nul 2>&1
exit /b 0

:hostip
:: Preference order matters. Find-NetRoute answers "which of my addresses
:: would be the source address for traffic to the manager", which on a
:: multi-homed host -- a laptop with Wi-Fi and a dock, a VM with a host-only
:: adapter -- is the only answer that matches what the NMS will actually see.
:: The other two are fallbacks for hosts that lack the cmdlet.
set "HOST_IP="
set "HOST_IP_EXTRA="
for /f "usebackq delims=" %%I in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "(Find-NetRoute -RemoteIPAddress $env:MANAGER -ErrorAction Stop | Select-Object -First 1).IPAddress" 2^>nul`) do if not defined HOST_IP set "HOST_IP=%%I"
if not defined HOST_IP (
  for /f "usebackq delims=" %%I in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop | Where-Object { $_.IPAddress -ne '127.0.0.1' -and $_.PrefixOrigin -ne 'WellKnown' } | Select-Object -First 1).IPAddress" 2^>nul`) do if not defined HOST_IP set "HOST_IP=%%I"
)
if not defined HOST_IP (
  for /f "tokens=2 delims=:" %%I in ('ipconfig ^| findstr /i /c:"IPv4 Address"') do (
    if not defined HOST_IP set "HOST_IP=%%I"
  )
  if defined HOST_IP set "HOST_IP=!HOST_IP: =!"
)
if not defined HOST_IP set "HOST_IP=(could not be determined -- run ipconfig)"

:: Any other IPv4 on the box, so a multi-homed host is obvious rather than
:: silently reported as single-homed.
for /f "usebackq delims=" %%I in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "((Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -ne '127.0.0.1' -and $_.IPAddress -ne $env:HOST_IP }).IPAddress) -join ', '" 2^>nul`) do set "HOST_IP_EXTRA=%%I"
exit /b 0

:checkoctet
:: One IPv4 octet: 1-3 digits, 0-255. Returns 1 if invalid.
set "_O=%~1"
if "%_O%"=="" exit /b 1
:: Any non-digit? The leading 0 keeps a stray ';' from being read as eol.
for /f "delims=0123456789" %%X in ("0%_O%") do exit /b 1
:: The 1-prefix makes the compare numeric regardless of length and sidesteps
:: batch reading a leading-zero value as octal.
if 1%_O% GTR 1255 exit /b 1
exit /b 0

:: ------------------------------------------------------------- exit

:end
:: Single exit point, and the reason the window stays open: this script is
:: normally double-clicked from an elevated prompt, where cmd closes the
:: console the moment the script returns. Every failure message above was
:: therefore written to a window that disappeared before it could be read.
:: /nopause skips the wait, for deployment tools where nobody is watching
:: and a prompt would hang the job.
if "%NO_PAUSE%"=="1" exit /b %RC%
echo.
if "%RC%"=="0" (
  echo Press any key to close this window.
) else (
  echo Finished with errors ^(exit code %RC%^). Nothing above has been lost --
  echo this window stays open until you close it.
  echo Press any key to close.
)
pause >nul
exit /b %RC%
