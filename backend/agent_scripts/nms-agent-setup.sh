#!/usr/bin/env bash
#
# NMS end-device setup -- Linux
#
# Installs and configures the SNMP agent so this host can be monitored, and
# optionally forwards syslog to the NMS collector. Safe to re-run: existing
# config is backed up once per run and rewritten from scratch, so a second
# run converges rather than appending duplicates.
#
#   sudo ./nms-agent-setup.sh --manager <NMS_IP> --community <STRING> [options]
#
# Required:
#   --manager <IP>        Address of the NMS server. The agent and the local
#                         firewall will both reject SNMP from anywhere else.
#   --community <STRING>  SNMP v2c read-only community. Must match the
#                         credential configured in the NMS.
#
# Options:
#   --syslog              Also forward syslog to the manager over UDP.
#   --syslog-port <PORT>  Syslog destination port (default 514).
#   --no-firewall         Skip firewall changes (use when a central policy
#                         already permits UDP/161 from the manager).
#   --no-loopback         Do not also permit SNMP from 127.0.0.1. The agent is
#                         then readable only by the manager, but this script
#                         can no longer verify it and will say so.
#   --dry-run             Print what would happen; change nothing.
#   -h, --help            This text.
#
# Exit codes: 0 ok, 1 usage error, 2 unsupported platform, 3 verification failed.

set -o errexit
set -o nounset
set -o pipefail

MANAGER=""
COMMUNITY=""
WITH_SYSLOG=0
SYSLOG_PORT=514
TOUCH_FIREWALL=1
ALLOW_LOOPBACK=1
DRY_RUN=0
STAMP="$(date +%Y%m%d_%H%M%S)"

C_OK=$'\033[32m'; C_WARN=$'\033[33m'; C_ERR=$'\033[31m'; C_DIM=$'\033[2m'; C_OFF=$'\033[0m'
[ -t 1 ] || { C_OK=""; C_WARN=""; C_ERR=""; C_DIM=""; C_OFF=""; }

say  () { printf '%s\n' "$*"; }
ok   () { printf '%s  ok  %s%s\n' "$C_OK" "$*" "$C_OFF"; }
warn () { printf '%s warn %s%s\n' "$C_WARN" "$*" "$C_OFF"; }
err  () { printf '%s fail %s%s\n' "$C_ERR" "$*" "$C_OFF" >&2; }
step () { printf '\n%s== %s%s\n' "$C_DIM" "$*" "$C_OFF"; }

run () {  # run a mutating command, honouring --dry-run
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '%s  would run: %s%s\n' "$C_DIM" "$*" "$C_OFF"
  else
    "$@"
  fi
}

usage () { sed -n '2,/^# Exit codes/p' "$0" | sed 's/^#\{1,2\} \{0,1\}//'; }

# ---------------------------------------------------------------- arguments

while [ $# -gt 0 ]; do
  case "$1" in
    --manager)      MANAGER="${2:-}"; shift 2 ;;
    --community)    COMMUNITY="${2:-}"; shift 2 ;;
    --syslog)       WITH_SYSLOG=1; shift ;;
    --syslog-port)  SYSLOG_PORT="${2:-}"; shift 2 ;;
    --no-firewall)  TOUCH_FIREWALL=0; shift ;;
    --no-loopback)  ALLOW_LOOPBACK=0; shift ;;
    --dry-run)      DRY_RUN=1; shift ;;
    -h|--help)      usage; exit 0 ;;
    *) err "unknown argument: $1"; say; usage; exit 1 ;;
  esac
done

# Both are deliberately required with no default: a script that ships a
# default manager address will eventually be run against the wrong network,
# and a default community is the string every scanner tries first.
if [ -z "$MANAGER" ] || [ -z "$COMMUNITY" ]; then
  err "--manager and --community are both required"
  say; usage; exit 1
fi

if ! printf '%s' "$MANAGER" | grep -Eq '^[0-9]{1,3}(\.[0-9]{1,3}){3}$'; then
  err "--manager must be an IPv4 address, got '$MANAGER'"; exit 1
fi
for octet in ${MANAGER//./ }; do
  [ "$octet" -le 255 ] || { err "invalid IPv4 address: $MANAGER"; exit 1; }
done

# The community lands inside snmpd.conf unquoted, so refuse anything that
# could terminate the directive or smuggle a second one.
if ! printf '%s' "$COMMUNITY" | grep -Eq '^[A-Za-z0-9_.@-]{1,64}$'; then
  err "--community may contain only letters, digits and _ . @ - (max 64)"; exit 1
fi
if [ "$COMMUNITY" = "public" ] || [ "$COMMUNITY" = "private" ]; then
  warn "'$COMMUNITY' is a default community string and is widely scanned for"
fi

case "$SYSLOG_PORT" in
  ''|*[!0-9]*) err "--syslog-port must be a number"; exit 1 ;;
  *) [ "$SYSLOG_PORT" -ge 1 ] && [ "$SYSLOG_PORT" -le 65535 ] \
       || { err "--syslog-port out of range"; exit 1; } ;;
esac

if [ "$(id -u)" -ne 0 ] && [ "$DRY_RUN" -eq 0 ]; then
  err "must run as root (try: sudo $0 ...)"; exit 1
fi

# ---------------------------------------------------------------- platform

step "Detecting platform"

PKG=""
for candidate in apt-get dnf yum zypper pacman; do
  if command -v "$candidate" >/dev/null 2>&1; then PKG="$candidate"; break; fi
done
[ -n "$PKG" ] || { err "no supported package manager (apt-get/dnf/yum/zypper/pacman)"; exit 2; }

OS_NAME="$( . /etc/os-release 2>/dev/null && printf '%s %s' "${NAME:-}" "${VERSION_ID:-}" )"
ok "${OS_NAME:-unknown distribution} -- using $PKG"

# Package and unit names differ across families.
case "$PKG" in
  apt-get)        SNMP_PKGS="snmpd snmp";        SVC="snmpd" ;;
  dnf|yum)        SNMP_PKGS="net-snmp net-snmp-utils"; SVC="snmpd" ;;
  zypper)         SNMP_PKGS="net-snmp";          SVC="snmpd" ;;
  pacman)         SNMP_PKGS="net-snmp";          SVC="snmpd" ;;
esac

CONF="/etc/snmp/snmpd.conf"

# ---------------------------------------------------------------- install

step "Installing SNMP agent ($SNMP_PKGS)"

install_pkgs () {
  case "$PKG" in
    apt-get) run env DEBIAN_FRONTEND=noninteractive apt-get update -qq
             run env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq $SNMP_PKGS ;;
    dnf)     run dnf install -y -q $SNMP_PKGS ;;
    yum)     run yum install -y -q $SNMP_PKGS ;;
    zypper)  run zypper --non-interactive --quiet install $SNMP_PKGS ;;
    pacman)  run pacman -Sy --noconfirm --needed $SNMP_PKGS ;;
  esac
}

if command -v snmpd >/dev/null 2>&1 && [ -f "$CONF" ]; then
  ok "agent already installed -- reconfiguring"
else
  install_pkgs && ok "installed" || { err "package install failed"; exit 2; }
fi

# ---------------------------------------------------------------- configure

step "Writing $CONF"

if [ -f "$CONF" ] && [ "$DRY_RUN" -eq 0 ]; then
  cp -a "$CONF" "${CONF}.nms-backup.${STAMP}"
  ok "existing config backed up to ${CONF}.nms-backup.${STAMP}"
fi

# Why each directive matters for this NMS:
#   agentaddress   -- the stock Debian/Ubuntu config binds 127.0.0.1 only, so
#                     the agent is invisible from the network until this changes.
#   rocommunity    -- the trailing source restriction is the access control;
#                     without it any host on the LAN can read the whole tree.
#   view all       -- the stock config exposes only systemonly (.1.3.6.1.2.1.1
#                     plus hrSystem), which is why CPU, memory, storage,
#                     processes and even interfaces come back empty. The NMS
#                     needs IF-MIB (.1.3.6.1.2.1.2 / .31), Host Resources
#                     (.1.3.6.1.2.1.25) and the UCD extensions (.1.3.6.1.4.1.2021).
#   includeAllDisks-- populates hrStorage with real mounted filesystems.
# A second grant for 127.0.0.1. The first rocommunity line is scoped to the
# manager's address, and that restriction applies to *every* source, loopback
# included -- so without this the agent refuses this script's own
# verification query and a perfectly good install reports as a failure.
# It is not a meaningful widening: everything the view exposes (process list,
# mounts, installed packages) is already readable by any local shell through
# ps, df and dpkg.
if [ "$ALLOW_LOOPBACK" -eq 1 ]; then
  LOOPBACK_LINE="# Allow this host to query itself, so the install can be verified.
rocommunity ${COMMUNITY} 127.0.0.1 -V nmsview"
else
  LOOPBACK_LINE="# Loopback access withheld (--no-loopback)."
fi

write_conf () {
  cat > "$CONF" <<EOF
# Managed by nms-agent-setup.sh on ${STAMP}. Manual edits may be overwritten.
# Previous configuration: ${CONF}.nms-backup.${STAMP}

# Listen on all interfaces; access control is enforced by the source
# restriction on the rocommunity line below plus the host firewall.
agentaddress udp:161

# Read-only access for the NMS.
rocommunity ${COMMUNITY} ${MANAGER} -V nmsview
${LOOPBACK_LINE}

# The subtrees this NMS actually polls. Net-SNMP reads the token after the
# OID as the view MASK, so these cannot carry trailing comments -- a '#' on
# a view line is an "invalid MASK" error and the view is silently dropped.
#   .1.3.6.1.2.1.1   system
#   .1.3.6.1.2.1.2   interfaces (IF-MIB)
#   .1.3.6.1.2.1.4   ip / ipAddrTable
#   .1.3.6.1.2.1.6   tcp
#   .1.3.6.1.2.1.7   udp
#   .1.3.6.1.2.1.25  host resources: cpu, memory, disk, processes, software
#   .1.3.6.1.2.1.31  ifXTable: 64-bit counters and ifAlias
#   .1.3.6.1.2.1.47  entity: model, serial, firmware
#   .1.3.6.1.4.1.2021 UCD-SNMP: load, memory, cpu
view nmsview included .1.3.6.1.2.1.1
view nmsview included .1.3.6.1.2.1.2
view nmsview included .1.3.6.1.2.1.4
view nmsview included .1.3.6.1.2.1.6
view nmsview included .1.3.6.1.2.1.7
view nmsview included .1.3.6.1.2.1.25
view nmsview included .1.3.6.1.2.1.31
view nmsview included .1.3.6.1.2.1.47
view nmsview included .1.3.6.1.4.1.2021

# Report every mounted filesystem in hrStorage, not just the ones over a
# threshold, so the NMS storage tab lists them all.
includeAllDisks 10%

# Identification shown in the NMS inventory.
sysLocation  Set via nms-agent-setup.sh
sysContact   NMS Administrator
# Full agent capability bitmask (physical..application layers).
sysServices  79

# Keep the agent's own disk writes bounded.
dontLogTCPWrappersConnects yes
EOF
}

if [ "$DRY_RUN" -eq 1 ]; then
  printf '%s  would write %s with community=%s manager=%s%s\n' \
    "$C_DIM" "$CONF" "$COMMUNITY" "$MANAGER" "$C_OFF"
else
  write_conf
  ok "configuration written"
fi

# Debian ships a sysv-style default file that can re-pin the listen address
# and override agentaddress; neutralise it if present.
if [ -f /etc/default/snmpd ] && [ "$DRY_RUN" -eq 0 ]; then
  if grep -Eq '^[^#]*SNMPDOPTS.*127\.0\.0\.1' /etc/default/snmpd; then
    cp -a /etc/default/snmpd "/etc/default/snmpd.nms-backup.${STAMP}"
    sed -i 's/^\([^#]*SNMPDOPTS.*\)127\.0\.0\.1\(.*\)$/#&\n# rewritten by nms-agent-setup.sh: listen address comes from snmpd.conf\n\1\2/' \
      /etc/default/snmpd || true
    ok "/etc/default/snmpd no longer pins 127.0.0.1"
  fi
fi

# ---------------------------------------------------------------- firewall

if [ "$TOUCH_FIREWALL" -eq 1 ]; then
  step "Allowing UDP/161 from $MANAGER"
  if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "^Status: active"; then
    run ufw allow from "$MANAGER" to any port 161 proto udp
    ok "ufw rule added"
  elif command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
    run firewall-cmd --permanent --add-rich-rule="rule family=ipv4 source address=$MANAGER port port=161 protocol=udp accept"
    run firewall-cmd --reload
    ok "firewalld rule added"
  elif command -v iptables >/dev/null 2>&1; then
    if ! iptables -C INPUT -p udp -s "$MANAGER" --dport 161 -j ACCEPT 2>/dev/null; then
      run iptables -I INPUT -p udp -s "$MANAGER" --dport 161 -j ACCEPT
      ok "iptables rule added (not persisted -- save it with your distro's tool)"
    else
      ok "iptables rule already present"
    fi
  else
    warn "no recognised firewall; if one is active, permit UDP/161 from $MANAGER"
  fi
else
  warn "skipping firewall changes (--no-firewall)"
fi

# SELinux keeps snmpd from reading parts of /proc on RHEL derivatives.
if command -v getenforce >/dev/null 2>&1 && [ "$(getenforce 2>/dev/null)" = "Enforcing" ]; then
  if command -v setsebool >/dev/null 2>&1; then
    run setsebool -P snmpd_read_never_mind 1 2>/dev/null \
      || warn "could not set SELinux boolean; some metrics may be unavailable"
  fi
fi

# ---------------------------------------------------------------- service

step "Enabling and starting $SVC"

if command -v systemctl >/dev/null 2>&1; then
  run systemctl enable "$SVC" >/dev/null 2>&1 || warn "could not enable $SVC at boot"
  run systemctl restart "$SVC"
  if [ "$DRY_RUN" -eq 0 ]; then
    if systemctl is-active --quiet "$SVC"; then
      ok "$SVC running and enabled at boot"
    else
      err "$SVC failed to start -- see: journalctl -u $SVC -n 40"
      exit 3
    fi
  fi
elif command -v service >/dev/null 2>&1; then
  run service "$SVC" restart && ok "$SVC restarted"
else
  warn "no systemctl/service; start $SVC by hand"
fi

# ---------------------------------------------------------------- syslog

if [ "$WITH_SYSLOG" -eq 1 ]; then
  step "Forwarding syslog to ${MANAGER}:${SYSLOG_PORT}/udp"
  if [ -d /etc/rsyslog.d ]; then
    SYSLOG_CONF="/etc/rsyslog.d/90-nms-forward.conf"
    if [ "$DRY_RUN" -eq 1 ]; then
      printf '%s  would write %s%s\n' "$C_DIM" "$SYSLOG_CONF" "$C_OFF"
    else
      cat > "$SYSLOG_CONF" <<EOF
# Managed by nms-agent-setup.sh on ${STAMP}.
# Forward all messages to the NMS syslog collector over UDP.
# The queue settings keep logs from piling up on disk if the collector is down.
\$ActionQueueType LinkedList
\$ActionQueueFileName nmsfwd
\$ActionQueueMaxDiskSpace 32m
\$ActionQueueSaveOnShutdown on
\$ActionResumeRetryCount 10
*.* @${MANAGER}:${SYSLOG_PORT}
EOF
      if rsyslogd -N1 >/dev/null 2>&1; then
        run systemctl restart rsyslog 2>/dev/null || run service rsyslog restart
        ok "rsyslog forwarding configured"
      else
        rm -f "$SYSLOG_CONF"
        err "rsyslog rejected the generated config; forwarding not enabled"
      fi
    fi
  elif command -v systemd-cat >/dev/null 2>&1 && [ -d /etc/systemd/journald.conf.d ]; then
    warn "no rsyslog on this host; install rsyslog to forward, or configure"
    warn "journald forwarding manually"
  else
    warn "no rsyslog directory found; syslog forwarding skipped"
  fi
fi

# ---------------------------------------------------------------- verify

step "Verifying"

if [ "$DRY_RUN" -eq 1 ]; then
  say "dry run complete -- nothing was changed"
  exit 0
fi

# Is the agent actually listening? This holds whether or not loopback is
# permitted to query, so it is checked first and separately from the SNMP
# self-test below.
if command -v ss >/dev/null 2>&1 && ss -lun 2>/dev/null | grep -q ':161\b'; then
  ok "agent is listening on udp/161"
elif command -v netstat >/dev/null 2>&1 && netstat -lun 2>/dev/null | grep -q ':161\b'; then
  ok "agent is listening on udp/161"
else
  warn "could not confirm a listener on udp/161"
fi

if [ "$ALLOW_LOOPBACK" -eq 0 ]; then
  warn "--no-loopback was used, so this host may not query itself"
  warn "verify from the NMS: snmpwalk -v2c -c '$COMMUNITY' $(hostname -I 2>/dev/null | awk '{print $1}') 1.3.6.1.2.1.1"
elif ! command -v snmpwalk >/dev/null 2>&1; then
  warn "snmpwalk not installed locally; skipping self-test"
  warn "verify from the NMS: snmpwalk -v2c -c '$COMMUNITY' <this host> 1.3.6.1.2.1.1"
else
  probe () {  # $1 = label, $2 = oid
    local n
    n=$(snmpwalk -v2c -c "$COMMUNITY" -t 3 -r 1 127.0.0.1 "$2" 2>/dev/null | grep -c . || true)
    if [ "${n:-0}" -gt 0 ]; then
      printf '%s  ok  %-26s %s objects%s\n' "$C_OK" "$1" "$n" "$C_OFF"
    else
      printf '%s warn %-26s no response%s\n' "$C_WARN" "$1" "$C_OFF"
    fi
    return 0
  }
  # Queried over loopback, which the config grants explicitly above. A pass
  # proves the agent is up and the view is right; it says nothing about
  # whether the manager can reach us across the network, which only the NMS
  # can confirm.
  SYS_N=$(snmpwalk -v2c -c "$COMMUNITY" -t 3 -r 1 127.0.0.1 1.3.6.1.2.1.1 2>/dev/null | grep -c . || true)
  if [ "${SYS_N:-0}" -eq 0 ]; then
    err "agent did not answer on loopback"
    err "  the service may still be fine for the manager -- check from the NMS:"
    err "    snmpwalk -v2c -c '$COMMUNITY' <this host> 1.3.6.1.2.1.1"
    err "  locally: journalctl -u $SVC -n 40"
    exit 3
  fi
  probe "system"             1.3.6.1.2.1.1
  probe "interfaces"         1.3.6.1.2.1.2.2.1.2
  probe "64-bit counters"    1.3.6.1.2.1.31.1.1.1.6
  probe "cpu (hrProcessor)"  1.3.6.1.2.1.25.3.3.1.2
  probe "memory (UCD)"       1.3.6.1.4.1.2021.4
  probe "storage"            1.3.6.1.2.1.25.2.3.1.3
  probe "processes"          1.3.6.1.2.1.25.4.2.1.2
fi

step "Done"
say "This host is ready to be polled."
say
say "  Manager allowed : ${MANAGER}"
say "  Community       : ${COMMUNITY}"
say "  Listening on    : udp/161 (all interfaces)"
[ "$WITH_SYSLOG" -eq 1 ] && say "  Syslog target   : ${MANAGER}:${SYSLOG_PORT}/udp"
say
say "In the NMS: add a credential with this community, then run Discovery"
say "against this host's subnet (or Rescan if it is already in the inventory)."
