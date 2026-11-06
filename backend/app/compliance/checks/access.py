"""Accounts and secrets."""
from app.compliance.registry import Finding, check
from app.core.security import verify_password

# The password app.main seeds on first boot. Testing for exactly this value
# is the whole check: it is in the source, so it is public knowledge.
SEEDED_ADMIN_PASSWORD = "admin123"


@check(
    id="USER-01",
    title="Seeded administrator password has been changed",
    severity="critical",
    scope="user",
    expected="No account still accepts the password seeded at first boot",
    rationale=(
        "app/main.py creates admin/admin123 when the database is empty. The "
        "value is in the source, so anyone who can read the repository can "
        "log in as an administrator until it is changed."
    ),
)
async def seeded_admin_password(snap):
    out = []
    for user in snap.users:
        if not user.hashed_password:
            continue
        try:
            still_default = verify_password(SEEDED_ADMIN_PASSWORD, user.hashed_password)
        except Exception:
            continue
        if still_default:
            out.append(Finding(
                object_type="user", object_id=user.id, object_label=user.username,
                observed={"role": user.role, "is_active": bool(user.is_active)},
                message=(
                    f"{user.username} still accepts the password seeded in "
                    f"app/main.py. Change it with: "
                    f"./venv/bin/python manage.py set-password {user.username}"
                ),
            ))
    return out


@check(
    id="USER-02",
    title="Administrator accounts are kept to a minimum",
    severity="medium",
    scope="user",
    expected="At most the configured number of active admin accounts",
    rationale=(
        "Every admin account can read credentials and the whole audit trail. "
        "The auditor role exists so a reviewer does not need to be one."
    ),
)
async def admin_account_count(snap):
    admins = [u for u in snap.users if u.role == "admin" and u.is_active]
    limit = snap.policy["max_admin_accounts"]
    if len(admins) <= limit:
        return []
    return [Finding(
        object_type="estate", object_label="administrator accounts",
        observed={"count": len(admins), "limit": limit,
                  "accounts": sorted(u.username for u in admins)},
        message=(
            f"{len(admins)} active admin accounts, policy allows {limit}. "
            f"Consider moving reviewers to the auditor role."
        ),
    )]


@check(
    id="USER-03",
    title="Accounts that have never signed in are not left enabled",
    severity="low",
    scope="user",
    expected="Every enabled account has signed in since the audit trail began",
    rationale=(
        "An enabled account nobody uses is an unmonitored way in. This can "
        "only see sign-ins since the trail started, so it is advisory until "
        "the trail has been running longer than a normal absence."
    ),
)
async def dormant_accounts(snap):
    # Deliberately reads the audit trail rather than a last_login column,
    # because there is no last_login column -- and adding one would record
    # the same fact in a second, mutable place.
    seen = snap.signed_in_usernames
    out = []
    for user in snap.users:
        if not user.is_active or user.username in seen:
            continue
        out.append(Finding(
            status="warn",
            object_type="user", object_id=user.id, object_label=user.username,
            observed={"role": user.role, "trail_begins": snap.trail_begins},
            message=(
                f"{user.username} ({user.role}) is enabled but has not signed "
                f"in since the audit trail began. Disable it with: "
                f"./venv/bin/python manage.py deactivate {user.username}"
            ),
        ))
    return out


@check(
    id="CRED-01",
    title="No SNMP credential uses a well-known community string",
    severity="high",
    scope="credential",
    expected="No credential's community appears in the default-community list",
    rationale=(
        "A default community is a published password. Anyone who can reach "
        "the device can read its full SNMP tree, which includes interfaces, "
        "ARP tables, routes and running processes."
    ),
)
async def default_community(snap):
    defaults = {c.lower() for c in snap.policy["default_communities"]}
    out = []
    for cred in snap.credentials:
        community = snap.cred_community.get(cred.id)
        if not community or community.lower() not in defaults:
            continue
        devices = snap.cred_devices.get(cred.id, set())
        out.append(Finding(
            object_type="credential", object_id=cred.id, object_label=cred.name,
            # The community itself is never recorded. A report that quotes
            # the credential it is complaining about has published it to
            # everyone who reads the report.
            observed={"type": cred.type, "devices_using_it": len(devices)},
            message=(
                f"Credential “{cred.name}” uses a well-known community string"
                + (f", and {len(devices)} device(s) are polled with it"
                   if devices else " (currently unused)")
                + "."
            ),
        ))
    return out


@check(
    id="CRED-03",
    title="No single credential covers too much of the estate",
    severity="medium",
    scope="credential",
    expected="No credential is attached to more than the configured number of devices",
    rationale=(
        "One credential across the whole estate means one disclosure "
        "compromises the whole estate, and one rotation touches everything."
    ),
)
async def credential_blast_radius(snap):
    limit = snap.policy["credential_max_devices"]
    out = []
    for cred in snap.credentials:
        count = len(snap.cred_devices.get(cred.id, set()))
        if count <= limit:
            continue
        out.append(Finding(
            object_type="credential", object_id=cred.id, object_label=cred.name,
            observed={"devices": count, "limit": limit, "type": cred.type},
            message=(
                f"“{cred.name}” is attached to {count} devices (policy: {limit}). "
                f"Disclosure or rotation affects all of them at once."
            ),
        ))
    return out


@check(
    id="CRED-04",
    title="No credential is stored without being used",
    severity="low",
    scope="credential",
    expected="Every credential is attached to at least one device",
    rationale=(
        "An unused credential is a stored secret with no operational "
        "purpose. It still has to be rotated, and it is still a disclosure "
        "if the database leaks."
    ),
)
async def orphaned_credential(snap):
    out = []
    for cred in snap.credentials:
        if snap.cred_devices.get(cred.id):
            continue
        out.append(Finding(
            status="warn",
            object_type="credential", object_id=cred.id, object_label=cred.name,
            observed={"type": cred.type},
            message=f"“{cred.name}” is not attached to any device.",
        ))
    return out


@check(
    id="CRED-05",
    title="Credential names are free of stray whitespace",
    severity="low",
    scope="credential",
    expected="No credential name has leading or trailing whitespace",
    rationale=(
        "A name that differs from its visible text by an invisible character "
        "makes two credentials look identical in the UI, and makes the wrong "
        "one easy to pick."
    ),
)
async def credential_name_whitespace(snap):
    out = []
    for cred in snap.credentials:
        if cred.name == cred.name.strip():
            continue
        out.append(Finding(
            status="warn",
            object_type="credential", object_id=cred.id, object_label=cred.name,
            observed={"name_repr": repr(cred.name)},
            message=(
                f"Credential name {cred.name!r} has leading or trailing "
                f"whitespace and reads identically to “{cred.name.strip()}”."
            ),
        ))
    return out
