# End-device setup scripts

These run **on the device you want to monitor**, not on the NMS server. Each
one installs and configures an SNMP agent, restricts it to a single manager,
opens the host firewall, and optionally forwards syslog to the NMS.

Operators normally get them from the dashboard — *Operations overview →
Device setup scripts* — which serves a copy with the manager address and
community already filled in. The files here are the generic form and refuse
to run without `--manager`/`--community`, deliberately: a copy that escapes
this deployment cannot be run blind against the wrong network.

| File | Platform | Purpose |
|---|---|---|
| `nms-agent-setup.sh` | Linux | apt / dnf / yum / zypper / pacman |
| `nms-agent-setup.bat` | Windows | built-in Windows SNMP Service, client and server SKUs |
| `nms-syslog-forward.ps1` | Windows | event-log → syslog forwarder (embedded in the `.bat`) |

## Usage

```bash
sudo ./nms-agent-setup.sh --manager 192.168.2.190 --community <string> [--syslog]
```

```bat
nms-agent-setup.bat /manager:192.168.2.190 /community:<string> [/syslog]
```

Both support `--dry-run` / `/dryrun` (print, change nothing) and `--help` /
`/?`. Both are idempotent: re-running backs up the existing configuration and
rewrites it, rather than appending duplicate directives.

The `.bat` keeps its window open on every outcome and ends with the device's
own IP address, which is the value the operator then has to enter in the NMS.
Pass `/nopause` when running it from a deployment tool, where a keypress
prompt nobody can answer would hang the job.

## When the Windows script stops at "trying client capability"

SNMP on client Windows is a **Feature on Demand**: the payload is not in the
installed image, and `/Add-Capability` has to fetch it. That fetch is the
step that separates a machine where this script works first time from one
where it does not, and three machine states stop it:

| State | What you see | Fix |
|---|---|---|
| Pointed at WSUS, FoD policy not enabled | `0x800f0954` (DISM exit `-2146498220`) | `/wufix`, or `/source:`, or enable the Group Policy |
| Windows Update unreachable or blocked | `0x8024402c`, `0x80240438`, or a long silence | `/source:` |
| Servicing reboot pending | `0x800f0922`, or the service never appears | reboot, re-run |

The first row is what this deployment actually hit, on Windows 11 Pro build
26200 against a WSUS-managed estate. `/Get-Capabilities` listed
`SNMP.Client~~~~0.0.1.0` as available — so the feature is offered, the name
is right, and only the payload download is refused.

`/wufix` works in two stages, because on the first real host to run it one
was not enough:

1. `RepairContentServerSource=2` under
   `HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\Servicing` —
   the registry form of *Download repair content and optional features
   directly from Windows Update instead of WSUS* — then retry.
2. If that still returns `0x800f0954`: `UseWUServer=0` and restart
   `wuauserv`, then retry again. The servicing stack reads the stage-1
   opt-out, but the update *agent* still holds the WSUS redirect, and on
   some hosts that is what the payload request follows.

Every value is read before it is written and written back afterwards
whatever the outcome, and the agent is restarted again if it was touched —
verified under Wine with `UseWUServer=0x1` seeded, which came back `0x1`
with the stage-1 value removed again. Stage 2 is skipped when the host is
barred from Windows Update by policy or the CDN is unreachable, since
neither can be fixed by clearing a redirect. It needs Windows Update to be
reachable. It is not the default and should not become
one: it changes an update policy on a managed machine, which is the
domain's call. A domain policy refresh will revert it anyway; it only has
to hold for one DISM run. The durable fix is to set that policy for these
machines centrally.

`/source:` wants mounted **Features on Demand** media, not the plain Windows
installation ISO — the installation media does not carry the SNMP payload,
and pointing at it gives `0x800f081f`. The FoD ISO must match the host's
build, and the path to pass is its `LanguagesAndOptionalFeatures` folder.

Two more things are checked before the attempt, both because they decide
whether `/wufix` is worth trying at all:

- **`DoNotConnectToWindowsUpdateInternetLocations`** under
  `HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate`. This one
  overrides the optional-features opt-out — with it set, no policy change
  will fetch a payload and FoD media is the only route.
- **Whether `tlu.dl.delivery.mp.microsoft.com:443` answers.** Raw TCP, so a
  proxy-only network reads as unreachable, which for DISM's purposes it
  effectively is. A policy change cannot conjure a route.

The script checks all three states before it attempts the install and names
them, because none of them is visible in DISM's own output. DISM runs
without `/Quiet`, its exit code is kept, and everything it printed is
written to `%ProgramData%\NMS\nms-agent-setup.run.log`, which is truncated
at the start of every run and folded into the cumulative
`nms-agent-setup.log` afterwards. The error-code search reads the per-run
file only: searching the cumulative log reported a `0x800f080c` left by an
earlier attempt under a run that never tried the legacy route at all.

The server and legacy install routes are **skipped** when
`/Get-Capabilities` answered. On a host that offers SNMP as a capability
neither can work, and `/Enable-Feature /FeatureName:SNMP` returning
`0x800f080c` *"Feature name SNMP is unknown"* was the last thing written to
the log — so it became the log tail and hid the real `0x800f0954` above it.
This is not the SKU guess trap below: it branches on what the machine
itself reported is available.

Exit code 4 means the payload is staged and the host needs a restart to
finish — distinct from 2, "could not be installed". An earlier version of
this script reported the first as the second, which sends the operator
looking for a fault that has already been fixed.

## What they fix

The three gaps that left device tabs empty in this deployment:

- **Restricted view.** Stock Ubuntu `snmpd.conf` exposes only `systemonly`
  (`.1.3.6.1.2.1.1` plus `hrSystem`), so interfaces, CPU, memory, storage and
  processes all return nothing. The Linux script replaces it with a named view
  covering exactly what the poller walks.
- **Loopback bind.** Stock `snmpd` listens on `127.0.0.1` only and is
  invisible from the network. The script sets `agentaddress udp:161` and
  neutralises a conflicting `/etc/default/snmpd`.
- **No Host Resources on Windows.** Net-SNMP 5.5 for Windows is built without
  the host module, which is why CPU, storage and processes are empty on hosts
  running it. The `.bat` uses the built-in Windows SNMP Service instead, which
  implements Host Resources and needs no download.

## Design notes

**No default manager or community.** Both are required arguments. A script
shipping a default manager address eventually gets run against the wrong
network, and a default community is the first string any scanner tries.
Personalisation happens at download time, in
`app/api/routes/agent_scripts.py`, by substituting the script's own
initialisers — so the script keeps one source of truth per setting and
`--help` still describes real behaviour.

**No trailing comments on `view` lines.** Net-SNMP parses the token after the
OID as the view MASK, so `view nmsview included .1.3.6.1.2.1.1  # system`
fails with `invalid MASK` and silently drops the view. Comments for those
lines sit above the block.

**The Windows forwarder is embedded as base64.** Building a 25-line
PowerShell script out of batch `echo` lines means escaping parentheses,
pipes and angle brackets by hand, which corrupts silently. The `.bat` carries
`nms-syslog-forward.ps1` base64-encoded and decodes it in one call. If you
edit the `.ps1`, re-embed it:

```bash
python3 - <<'PY'
import base64, pathlib, re
ps1 = pathlib.Path("nms-syslog-forward.ps1").read_bytes()
b64 = base64.b64encode(b"\xef\xbb\xbf" + ps1).decode()
chunks = [b64[i:i+400] for i in range(0, len(b64), 400)]
block = "\n".join(['set "B64="'] + [f'set "B64=%B64%{c}"' for c in chunks])
bat = pathlib.Path("nms-agent-setup.bat")
t = bat.read_text()
start, end = t.index('set "B64="'), t.index("\n\n:: The forwarder is embedded")
bat.write_text(t[:start] + block + t[end:])
print(f"re-embedded {len(ps1)} bytes as {len(chunks)} chunks")
PY
```

## Testing the .bat without Windows

`wine cmd` runs it well enough to catch argument-parsing and control-flow
bugs. Run it with stdin closed (`</dev/null`) now that the script pauses
before exit, or `/nopause`. The first release of this script rejected every valid IP address and
nobody noticed until it ran on a real machine, so changes to the parsing or
validation should be exercised here first:

```bash
export WINEPREFIX=/tmp/batwine WINEDEBUG=-all
wine cmd /c nms-agent-setup.bat /manager:10.0.0.5 /community:test /dryrun
```

Four batch traps this script has already hit, all of which look correct on
reading and fail at runtime:

1. **`echo %VAR% | findstr`** pipes the space *before* the pipe as part of the
   string, so a `$`-anchored pattern never matches. This is what rejected
   every address.
2. **`findstr "/a /b"`** reads space-separated patterns that begin with `/`
   as findstr's own switches, so the match silently never fires. Use `/c:`,
   or avoid findstr. The same shape, `findstr ":161 "`, splits into `:161`
   and an *empty* pattern, which matches every line.
3. **`call :label || ...`** does not reliably see the subroutine's exit code.
   Always `call` on one line and test `if errorlevel 1` on the next.
4. **Branching the install on a detected SKU** breaks on Windows 11 24H2+,
   where `wmic` is gone and the query returns nothing. Attempt each install
   method and decide by whether the service appeared.
5. **`echo /?`** prints ECHO's own manual, leading spaces and trailing text
   notwithstanding, so a usage line documenting `/?` has to put something
   else first. `echo(` is the usual way round it and is one of the
   constructs Wine gets wrong, so it cannot be verified here.
6. **A literal `)` inside a parenthesised block** needs `^)`, which Wine
   mishandles — so a bracketed `echo` inside an `if (...)` is untestable
   here. The install path now avoids brackets in those strings rather than
   shipping a line nothing could exercise.
7. **`%VAR%` inside a parenthesised block** is expanded before the block
   runs, so a `for` loop that fills a variable and a `set "V=%V: =%"` after
   it, both inside the same `(...)`, reads the value from before the loop.
   Use `!V!`.
8. **`timeout /t`** fails outright when stdin is redirected, which is how a
   deployment tool runs the script. `ping -n` is the portable sleep.
9. **`echo %~2` strips the quotes the argument arrived in**, so a `<` or `>`
   anywhere in a message string becomes a live redirection operator and the
   whole line is replaced by *"The system cannot find the file specified."*
   This ate the `0x800f0954` explanation on the first real host that hit it
   — the one run where that line was the entire point. No angle brackets in
   text passed to a subroutine for echoing.
10. **Wine rejects a `call` line over roughly 220 characters** with *"File
   name is too long."* cmd's real limit is 8191, so this is Wine-only — but
   a message longer than that is one that cannot be rehearsed before it
   ships to a machine nobody is sitting at. Keep them under ~200.

Wine is not Windows. Constructs it gets wrong that are fine on Windows:
`&&`/`||` (it runs *both* branches, so never conclude anything from a
conditional chain under Wine) and substring reads past the end of a value
(`%VAR:~64,1%` returns junk instead of empty). Avoid depending on either, so
that what you can test is what ships. Wine's `findstr` is also a stub that
ignores `/i`, mishandles `/c:` and prints loader errors that redirection
does not catch, and it has no `find` at all — so the part of the script that
searches the DISM log for a known error code is the one piece that has to be
verified on a real machine.

## A trap in snmpd.conf, for the same reason

`rocommunity <community> <manager>` restricts that community to **every**
source except the one named — loopback included. A self-test that queries
`127.0.0.1` therefore gets `Timeout: No Response` even though the agent is
healthy and answering the manager perfectly. The first version of this
script did exactly that and reported a successful install as
`fail agent is not answering on loopback`.

The config now grants loopback a second, explicit `rocommunity` line so the
script can verify its own work. `--no-loopback` omits it, and the script
then says it cannot self-verify rather than failing. The grant is not a
meaningful widening: everything in the view (process list, mounts,
installed packages) is already readable by any local shell via `ps`, `df`
and `dpkg`.

## Verifying a device afterwards

From the NMS server:

```bash
snmpwalk -v2c -c <community> <device> 1.3.6.1.2.1.1          # system
snmpwalk -v2c -c <community> <device> 1.3.6.1.2.1.2.2.1.2    # interfaces
snmpwalk -v2c -c <community> <device> 1.3.6.1.2.1.25.2.3.1.3 # storage
```

Then add a credential with that community in the NMS and run Discovery over
the device's subnet, or Rescan if it is already in the inventory. The device
page's **SNMP coverage** card shows which MIB groups answered on the last
poll and why any are missing.
