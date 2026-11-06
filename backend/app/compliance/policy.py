"""Loading the policy file, and the defaults it overrides.

Defaults live here rather than only in the YAML so that a deployment with no
policy file still runs every check with sensible values -- a missing config
file must not silently disable the compliance engine.
"""
import logging
import os
from pathlib import Path

import yaml

log = logging.getLogger("nms.compliance")

BACKEND_ROOT = Path(__file__).resolve().parents[2]
POLICY_PATH = Path(
    os.environ.get("COMPLIANCE_POLICY", BACKEND_ROOT / "compliance_policy.yml")
)

DEFAULTS: dict = {
    "metric_staleness_minutes": 15,
    "device_down_max_days": 7,
    "credential_max_devices": 200,
    "max_admin_accounts": 3,
    "critical_alert_sla_hours": 24,
    "syslog_silence_days": 30,
    "expected_metrics_retention_days": 30,
    # How many individual objects one check may list before the rest are
    # rolled into a single summary finding. See the runner for why.
    "max_findings_per_check": 50,
    "default_communities": ["public", "private", "community", "snmp", "default"],
    "eol_os_patterns": [],
    "software_denylist": [],
}


class Policy:
    def __init__(self, raw: dict | None = None):
        raw = raw or {}
        self.settings = {**DEFAULTS, **(raw.get("settings") or {})}
        self.checks = raw.get("checks") or {}
        self.source = str(POLICY_PATH)

    def __getitem__(self, key):
        return self.settings[key]

    def get(self, key, default=None):
        return self.settings.get(key, default)

    def enabled(self, check_id: str) -> bool:
        return bool((self.checks.get(check_id) or {}).get("enabled", True))

    def severity_for(self, check_id: str, default: str) -> str:
        return (self.checks.get(check_id) or {}).get("severity", default)

    def tags_for(self, check_id: str, default: tuple[str, ...]) -> list[str]:
        override = (self.checks.get(check_id) or {}).get("tags")
        return list(override) if override is not None else list(default)

    def as_dict(self) -> dict:
        """What goes into checks_version. Includes the per-check overrides,
        since disabling a check changes what a run means."""
        return {"settings": self.settings, "checks": self.checks}


def load_policy() -> Policy:
    if not POLICY_PATH.exists():
        log.warning(
            "compliance: no policy file at %s, using built-in defaults", POLICY_PATH
        )
        return Policy()
    try:
        with POLICY_PATH.open(encoding="utf-8") as fh:
            return Policy(yaml.safe_load(fh) or {})
    except Exception:
        # Running with defaults silently would mean a typo in the policy
        # quietly changes what "compliant" means, so this is loud and the
        # run records it.
        log.exception("compliance: could not parse %s, using defaults", POLICY_PATH)
        return Policy()
