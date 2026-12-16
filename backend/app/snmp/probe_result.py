"""What every WAN QoS probe source reports, whatever the vendor."""
from __future__ import annotations

from dataclasses import asdict, dataclass

OP_TYPES = ("icmp", "udp-jitter", "icmp-jitter", "udp", "http", "tcp", "dns", "ftp", "dhcp", "other")
# Operations whose single figure is an application response time rather
# than a network round trip.
APPLICATION_OPS = {"http", "tcp", "dns", "ftp", "dhcp"}


@dataclass
class ProbeResult:
    source: str            # ipsla | rpm | nqa | nms
    key: str
    op_type: str = "other"
    name: str | None = None
    target: str | None = None
    ok: bool | None = None
    rtt_ms: float | None = None
    jitter_ms: float | None = None
    loss_pct: float | None = None
    latency_ms: float | None = None      # one-way, where the probe measures it
    response_ms: float | None = None     # application response time
    detail: dict | None = None

    def values(self) -> dict:
        return {k: v for k, v in asdict(self).items()
                if k in ("rtt_ms", "jitter_ms", "loss_pct", "latency_ms", "response_ms")
                and v is not None}

    def metrics(self) -> list[tuple[str, float, dict]]:
        labels = {"probe": self.key, "source": self.source, "type": self.op_type,
                  "target": self.target or ""}
        if self.name:
            labels["name"] = self.name
        names = {"rtt_ms": "qos_rtt_ms", "jitter_ms": "qos_jitter_ms", "loss_pct": "qos_loss_pct",
                 "latency_ms": "qos_latency_ms", "response_ms": "qos_response_ms"}
        return [(names[k], round(float(v), 3), labels) for k, v in self.values().items()]

    def as_dict(self) -> dict:
        return asdict(self)


def loss(sent: float | None, received: float | None) -> float | None:
    if not sent:
        return None
    return round(100.0 * max(0.0, sent - (received or 0)) / sent, 2)
