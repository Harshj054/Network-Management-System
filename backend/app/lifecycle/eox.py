"""Optional Cisco EoX API connector (Task 8.4).

Uses a credential of type `cisco_eox` (client ID as the username, client
secret as the password) for the OAuth2 client-credentials flow, then asks
EOXByProductID for up to 20 product IDs per request. Nothing is sent but
the product IDs themselves.
"""
from __future__ import annotations

import os
from datetime import date

import json
from urllib.parse import quote, urlencode

from app.core import http_client
from app.lifecycle.service import parse_date

TOKEN_URL = os.environ.get("CISCO_EOX_TOKEN_URL", "https://id.cisco.com/oauth2/default/v1/token")
API_URL = os.environ.get("CISCO_EOX_API_URL",
                         "https://apix.cisco.com/supporttools/eox/rest/5/EOXByProductID")
BATCH = 20


def _d(v) -> date | None:
    if isinstance(v, dict):
        v = v.get("value")
    try:
        return parse_date(v or "")
    except ValueError:
        return None


def parse_records(payload: dict) -> list[dict]:
    out = []
    for r in payload.get("EOXRecord") or []:
        pid = (r.get("EOLProductID") or "").strip().upper()
        if not pid or (r.get("EOXError") and not r.get("EndOfSaleDate")):
            continue
        row = {
            "product_id": pid[:100], "match_type": "exact", "vendor": "Cisco", "source": "cisco_eox",
            "description": (r.get("ProductIDDescription") or None) and r["ProductIDDescription"][:255],
            "announced": _d(r.get("EOXExternalAnnouncementDate")),
            "end_of_sale": _d(r.get("EndOfSaleDate")),
            "end_of_sw_maintenance": _d(r.get("EndOfSWMaintenanceReleases")),
            "end_of_security": _d(r.get("EndOfSecurityVulSupportDate")),
            "last_day_of_support": _d(r.get("LastDateOfSupport")),
            "replacement": ((r.get("EOXMigrationDetails") or {}).get("MigrationProductId") or None),
            "url": r.get("LinkToProductBulletinURL") or None,
            "notes": None,
        }
        if row["replacement"]:
            row["replacement"] = row["replacement"][:100]
        if row["url"] and not str(row["url"]).lower().startswith("https://"):
            row["url"] = None
        if any(row[k] for k in ("end_of_sale", "last_day_of_support", "announced")):
            out.append(row)
    return out


async def fetch(client_id: str, client_secret: str, pids: list[str]) -> tuple[list[dict], list[str]]:
    """Records found, and the product IDs Cisco has no notice for."""
    pids = sorted({p.strip().upper() for p in pids if p and p.strip()})
    records: list[dict] = []
    status, _, body = await http_client.request(
        "POST", TOKEN_URL, headers={"Content-Type": "application/x-www-form-urlencoded"},
        body=urlencode({"grant_type": "client_credentials", "client_id": client_id,
                        "client_secret": client_secret}).encode())
    if status != 200:
        raise RuntimeError(f"Cisco token request refused (HTTP {status})")
    token = json.loads(body or b"{}").get("access_token")
    if not token:
        raise RuntimeError("Cisco token response had no access_token")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    for i in range(0, len(pids), BATCH):
        chunk = ",".join(quote(p, safe="") for p in pids[i:i + BATCH])
        page, last = 1, 1
        while page <= last and page <= 20:
            payload = await http_client.get_json(f"{API_URL}/{page}/{chunk}?responseencoding=json",
                                                 headers=headers)
            records.extend(parse_records(payload or {}))
            last = int(((payload or {}).get("PaginationResponseRecord") or {}).get("LastIndex") or 1)
            page += 1
    found = {r["product_id"] for r in records}
    return records, [p for p in pids if p not in found]
