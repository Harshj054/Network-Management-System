"""What a group's entries mean, and which group a device belongs to.

Pure logic with no database, so the rules can be tested directly and shared by
the API, access control and the discovery scan.

A group holds subnets, ranges, single addresses and specific devices, any of
which can be an exclusion. Addresses are compared as (version, start, end)
integer intervals, which makes overlap checks exact however entries are written.

An address belongs to at most one group. Saving enforces that. Specific devices
are what can still drift: a pinned laptop can move onto an address inside another
group's range. A pin therefore wins over ranges, so the device stays in the group
that named it and is never in two at once.
"""
import ipaddress
import re
from dataclasses import dataclass, field

KIND_SUBNET, KIND_RANGE, KIND_IP, KIND_DEVICE = "subnet", "range", "ip", "device"

# The most addresses one scan request may cover: a whole /16.
MAX_SCAN_ADDRESSES = 65536

# How a discovery scan's target was entered on the Discovery page.
SCAN_METHOD_IP, SCAN_METHOD_SUBNET, SCAN_METHOD_RANGE, SCAN_METHOD_CSV = (
    "ip", "subnet", "range", "csv",
)

Interval = tuple[int, int, int]  # version, first address, last address


@dataclass(frozen=True)
class ParsedEntry:
    kind: str
    value: str
    interval: Interval

    @property
    def address_count(self) -> int:
        return self.interval[2] - self.interval[1] + 1


def _ip(text: str):
    try:
        return ipaddress.ip_address(text.strip())
    except ValueError as exc:
        raise ValueError(f"“{text.strip()}” is not a valid IP address") from exc


def _short_range_end(start, text: str):
    """`192.168.2.3-16`: the end replaces the last part of the start address."""
    if start.version == 4 and re.fullmatch(r"\d{1,3}", text.strip()):
        return _ip(".".join(str(start).split(".")[:3] + [text.strip()]))
    return _ip(text)


def parse_entry(text: str) -> ParsedEntry:
    """Read one subnet, range or address. Raises ValueError saying what is wrong."""
    raw = re.sub(r"\s+to\s+", "-", text.strip(), flags=re.I)
    raw = re.sub(r"\s*[-–—]\s*", "-", raw)
    if not raw:
        raise ValueError("Enter an IP address, range or subnet")

    if "/" in raw:
        try:
            net = ipaddress.ip_network(raw, strict=False)
        except ValueError as exc:
            raise ValueError(f"“{text.strip()}” is not a valid subnet") from exc
        first, last = int(net.network_address), int(net.broadcast_address)
        return ParsedEntry(KIND_SUBNET, str(net), (net.version, first, last))

    if "-" in raw:
        left, right = raw.split("-", 1)
        try:
            start = _ip(left)
            end = _short_range_end(start, right)
        except ValueError as exc:
            raise ValueError(f"“{text.strip()}” is not a valid IP range") from exc
        if start.version != end.version:
            raise ValueError(f"“{text.strip()}” mixes IPv4 and IPv6")
        if int(start) > int(end):
            start, end = end, start
        if start != end:
            return ParsedEntry(
                KIND_RANGE, f"{start}-{end}", (start.version, int(start), int(end)),
            )
        raw = str(start)

    ip = _ip(raw)
    return ParsedEntry(KIND_IP, str(ip), (ip.version, int(ip), int(ip)))


def split_entries(text: str) -> list[str]:
    """Break pasted text into entries, on newlines, commas, semicolons or spaces."""
    tidy = re.sub(r"\s+to\s+", "-", text, flags=re.I)
    tidy = re.sub(r"\s*[-–—]\s*", "-", tidy)
    return [part for part in re.split(r"[\s,;]+", tidy) if part]


def expand_scan_targets(text: str) -> list[str]:
    """Addresses to scan for entries like `10.0.0.0/24, 10.0.1.5-20`, in order."""
    parsed = [parse_entry(part) for part in split_entries(text)]
    if not parsed:
        raise ValueError("Enter an IP address, range or subnet to scan")
    if scan_address_count(text) > MAX_SCAN_ADDRESSES:
        raise ValueError(
            f"Too many addresses to scan at once (the limit is {MAX_SCAN_ADDRESSES:,}, a /16)"
        )

    seen: dict[str, None] = {}
    for p in parsed:
        if p.kind == KIND_SUBNET:
            for host in ipaddress.ip_network(p.value).hosts():
                seen[str(host)] = None
        else:
            version, first, last = p.interval
            cls = ipaddress.IPv4Address if version == 4 else ipaddress.IPv6Address
            for n in range(first, last + 1):
                seen[str(cls(n))] = None
    return list(seen)


def check_scan_method(method: str | None, text: str) -> None:
    """Refuse a target that does not match the method chosen for it.

    No method means the free-form box older clients send, which takes any mix.
    """
    if method is None:
        return
    parts = split_entries(text)
    if not parts:
        raise ValueError("Enter an IP address, range or subnet to scan")
    parsed = [parse_entry(part) for part in parts]
    if method == SCAN_METHOD_IP:
        if len(parsed) != 1 or parsed[0].kind != KIND_IP:
            raise ValueError("Enter one IP address, such as 192.168.1.10")
    elif method == SCAN_METHOD_SUBNET:
        if any(p.kind != KIND_SUBNET for p in parsed):
            raise ValueError("Enter a subnet in CIDR form, such as 192.168.1.0/24")
    elif method == SCAN_METHOD_RANGE:
        # A range whose start and end are the same address reads back as one IP.
        if len(parsed) != 1 or parsed[0].kind not in (KIND_RANGE, KIND_IP):
            raise ValueError("Enter a start and an end IP address")
    elif method == SCAN_METHOD_CSV:
        if any(p.kind != KIND_IP for p in parsed):
            raise ValueError("Every CSV line must be one IP address, with no header or range")
    else:
        raise ValueError(f"Unknown scan method “{method}”")


def scan_address_count(text: str) -> int:
    """How many addresses expand_scan_targets would return, without expanding."""
    total = 0
    for p in (parse_entry(part) for part in split_entries(text)):
        count = p.address_count
        if p.kind == KIND_SUBNET and count > 2:
            count -= 2  # network and broadcast, as ip_network.hosts() skips them
        total += count
    return total


def format_interval(interval: Interval) -> str:
    version, first, last = interval
    cls = ipaddress.IPv4Address if version == 4 else ipaddress.IPv6Address
    return str(cls(first)) if first == last else f"{cls(first)} to {cls(last)}"


def merge(intervals: list[Interval]) -> list[Interval]:
    out: list[list[int]] = []
    for version, first, last in sorted(intervals):
        if out and out[-1][0] == version and first <= out[-1][2] + 1:
            out[-1][2] = max(out[-1][2], last)
        else:
            out.append([version, first, last])
    return [tuple(i) for i in out]


def subtract(keep: list[Interval], remove: list[Interval]) -> list[Interval]:
    """`keep` with every address in `remove` taken out."""
    result = merge(keep)
    for rv, rfirst, rlast in merge(remove):
        next_result = []
        for v, first, last in result:
            if v != rv or rlast < first or rfirst > last:
                next_result.append((v, first, last))
                continue
            if first < rfirst:
                next_result.append((v, first, rfirst - 1))
            if last > rlast:
                next_result.append((v, rlast + 1, last))
        result = next_result
    return result


def intersection(a: list[Interval], b: list[Interval]) -> list[Interval]:
    found = []
    for av, afirst, alast in a:
        for bv, bfirst, blast in b:
            if av == bv and afirst <= blast and bfirst <= alast:
                found.append((av, max(afirst, bfirst), min(alast, blast)))
    return merge(found)


def _contains(intervals: list[Interval], ip_text: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_text)
    except ValueError:
        return False
    n = int(ip)
    return any(v == ip.version and first <= n <= last for v, first, last in intervals)


@dataclass
class Rules:
    """One group's entries, compiled."""

    addresses: list[Interval] = field(default_factory=list)
    devices: set[int] = field(default_factory=set)
    excluded_devices: set[int] = field(default_factory=set)

    def has_ip(self, ip_text: str) -> bool:
        return _contains(self.addresses, ip_text)


def build_rules(entries) -> Rules:
    """Compile entries, which need `kind`, `value`, `device_id` and `exclude`."""
    include: list[Interval] = []
    exclude: list[Interval] = []
    rules = Rules()
    for entry in entries:
        if entry.kind == KIND_DEVICE:
            target = rules.excluded_devices if entry.exclude else rules.devices
            if entry.device_id is not None:
                target.add(entry.device_id)
        else:
            (exclude if entry.exclude else include).append(parse_entry(entry.value).interval)
    rules.addresses = subtract(include, exclude)
    return rules


def compute_membership(
    rules_by_group: dict[int, Rules], devices,
) -> dict[int, set[int]]:
    """Group id to its device ids, with each device in at most one group.

    `devices` yields (id, ip_address). Lowest group id settles any overlap left
    by data older than the no-overlap rule, so the answer is always the same.
    """
    members: dict[int, set[int]] = {gid: set() for gid in rules_by_group}
    ordered = sorted(rules_by_group.items())
    pinned = {}
    for gid, rules in ordered:
        for device_id in rules.devices - rules.excluded_devices:
            pinned.setdefault(device_id, gid)

    for device_id, ip_text in devices:
        gid = pinned.get(device_id)
        if gid is not None:
            members[gid].add(device_id)
            continue
        for gid, rules in ordered:
            if device_id not in rules.excluded_devices and rules.has_ip(ip_text):
                members[gid].add(device_id)
                break
    return members


def find_conflicts(
    rules: Rules, others: dict[str, Rules], device_ips: dict[int, str],
    device_labels: dict[int, str] | None = None,
) -> list[str]:
    """Why these entries would put an address or device in a second group."""
    labels = device_labels or {}

    def describe(device_id: int) -> str:
        """A device's name and address, without repeating an address used as its name."""
        ip_text = device_ips.get(device_id, "")
        label = labels.get(device_id) or ip_text or f"Device #{device_id}"
        return f"{label} ({ip_text})" if ip_text and label != ip_text else label

    problems: list[str] = []
    for group_name, other in others.items():
        for clash in intersection(rules.addresses, other.addresses):
            problems.append(f"{format_interval(clash)} is already in {group_name}")
        for device_id in sorted(rules.devices - rules.excluded_devices):
            ip_text = device_ips.get(device_id, "")
            if device_id in other.devices - other.excluded_devices:
                problems.append(f"{describe(device_id)} is already in {group_name}")
            elif device_id not in other.excluded_devices and other.has_ip(ip_text):
                problems.append(f"{describe(device_id)} is already in {group_name}")
        for device_id in sorted(other.devices - other.excluded_devices):
            ip_text = device_ips.get(device_id, "")
            if device_id not in rules.excluded_devices and rules.has_ip(ip_text):
                problems.append(f"{describe(device_id)} is already in {group_name}")
    return list(dict.fromkeys(problems))
