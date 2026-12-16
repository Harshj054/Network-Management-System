"""SNMP v2c and v3 access for discovery and topology (Task 6.1/6.2).

One ``SnmpAuth`` per credential, decrypted once, and two calls built on the
pysnmp hlapi: ``get`` for scalars and ``walk`` for a subtree (GETBULK with a
row cap and a deadline). v3 supports noAuthNoPriv, authNoPriv and authPriv
with MD5/SHA-1/SHA-2 authentication and DES/3DES/AES privacy.
"""
import asyncio
import time
from dataclasses import dataclass

from pysnmp.hlapi.asyncio import (
    CommunityData, ContextData, ObjectIdentity, ObjectType, SnmpEngine,
    UdpTransportTarget, UsmUserData, bulkWalkCmd, getCmd,
)
import pysnmp.hlapi.asyncio as _A

AUTH_PROTOCOLS = {
    "MD5": _A.usmHMACMD5AuthProtocol,
    "SHA": _A.usmHMACSHAAuthProtocol,
    "SHA224": _A.usmHMAC128SHA224AuthProtocol,
    "SHA256": _A.usmHMAC192SHA256AuthProtocol,
    "SHA384": _A.usmHMAC256SHA384AuthProtocol,
    "SHA512": _A.usmHMAC384SHA512AuthProtocol,
}
PRIV_PROTOCOLS = {
    "DES": _A.usmDESPrivProtocol,
    "3DES": _A.usm3DESEDEPrivProtocol,
    "AES": _A.usmAesCfb128Protocol,
    # Key extension differs by vendor: Net-SNMP and most agents follow the
    # Blumenthal draft; Cisco follows Reeder ("C" variants).
    "AES192": _A.usmAesBlumenthalCfb192Protocol,
    "AES256": _A.usmAesBlumenthalCfb256Protocol,
    "AES192C": _A.usmAesCfb192Protocol,
    "AES256C": _A.usmAesCfb256Protocol,
}
SECURITY_LEVELS = ("noAuthNoPriv", "authNoPriv", "authPriv")
_ABSENT = {"NoSuchObject", "NoSuchInstance", "EndOfMibView", "Null"}


@dataclass(frozen=True)
class SnmpAuth:
    version: str                       # "2c" or "3"
    community: str | None = None
    user: str | None = None
    auth_key: str | None = None
    auth_protocol: str | None = None
    priv_key: str | None = None
    priv_protocol: str | None = None
    level: str | None = None
    context: str = ""
    credential_id: int | None = None

    @property
    def label(self) -> str:
        return f"v3:{self.user}" if self.version == "3" else "v2c"

    def hlapi(self):
        if self.version != "3":
            return CommunityData(self.community or "public", mpModel=1)
        level = self.level or ("authPriv" if self.priv_key else "authNoPriv" if self.auth_key
                               else "noAuthNoPriv")
        kw = {}
        if level in ("authNoPriv", "authPriv") and self.auth_key:
            kw["authKey"] = self.auth_key
            kw["authProtocol"] = AUTH_PROTOCOLS.get((self.auth_protocol or "SHA").upper(),
                                                    _A.usmHMACSHAAuthProtocol)
        if level == "authPriv" and self.priv_key:
            kw["privKey"] = self.priv_key
            kw["privProtocol"] = PRIV_PROTOCOLS.get((self.priv_protocol or "AES").upper(),
                                                    _A.usmAesCfb128Protocol)
        return UsmUserData(self.user or "", **kw)

    def context_data(self):
        return ContextData(contextName=self.context or "")

    @classmethod
    def from_credential(cls, cred, decrypt) -> "SnmpAuth | None":
        def plain(v):
            if not v:
                return None
            try:
                return decrypt(v)
            except Exception:
                return v
        if cred.type == "snmp_v3" and cred.username:
            return cls(version="3", user=cred.username, auth_key=plain(cred.password),
                       auth_protocol=cred.auth_protocol, priv_key=plain(cred.priv_password),
                       priv_protocol=cred.priv_protocol, level=cred.security_level,
                       context=cred.context_name or "", credential_id=cred.id)
        community = plain(cred.community_string)
        if community:
            return cls(version="2c", community=community, credential_id=cred.id)
        return None


def present(value) -> bool:
    return value is not None and value.__class__.__name__ not in _ABSENT


def as_str(value) -> str | None:
    if not present(value):
        return None
    if hasattr(value, "asOctets") and value.__class__.__name__ in ("OctetString", "DisplayString"):
        raw = value.asOctets()
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("latin-1")
    return value.prettyPrint()


def as_bytes(value) -> bytes | None:
    if not present(value):
        return None
    if hasattr(value, "asOctets"):
        return value.asOctets()
    return None


def as_int(value) -> int | None:
    if not present(value):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def mac_str(raw: bytes | None) -> str | None:
    if not raw or len(raw) != 6:
        return None
    return ":".join(f"{b:02x}" for b in raw)


async def get(ip: str, auth: SnmpAuth, oids: list[str], *, port: int = 161,
              timeout: float = 2, retries: int = 1, engine: SnmpEngine | None = None) -> dict:
    """{oid: value or None}. Never raises for an unreachable agent."""
    own = engine is None
    engine = engine or SnmpEngine()
    out = {o: None for o in oids}
    try:
        target = UdpTransportTarget((ip, port), timeout=timeout, retries=retries)
        err_ind, err_status, _, varbinds = await asyncio.wait_for(getCmd(
            engine, auth.hlapi(), target, auth.context_data(),
            *[ObjectType(ObjectIdentity(o)) for o in oids], lookupMib=False,
        ), timeout=timeout * (retries + 1) + 2)
        if not err_ind and not err_status:
            for name, value in varbinds:
                key = str(name).lstrip(".")
                if key in out and present(value):
                    out[key] = value
    except (OSError, asyncio.TimeoutError, Exception):
        pass
    finally:
        if own:
            engine.transportDispatcher.closeDispatcher()
    return out


async def walk(ip: str, auth: SnmpAuth, oid: str, *, port: int = 161, timeout: float = 3,
               retries: int = 1, max_rows: int = 20000, deadline: float = 60,
               max_repetitions: int = 25, engine: SnmpEngine | None = None) -> list[tuple[str, object]]:
    """[(oid, value)] under ``oid``, in order. An error ends the walk quietly."""
    own = engine is None
    engine = engine or SnmpEngine()
    rows: list[tuple[str, object]] = []
    prefix = oid + "."
    started = time.monotonic()
    try:
        target = UdpTransportTarget((ip, port), timeout=timeout, retries=retries)
        gen = bulkWalkCmd(engine, auth.hlapi(), target, auth.context_data(), 0, max_repetitions,
                          ObjectType(ObjectIdentity(oid)), lexicographicMode=False,
                          lookupMib=False)
        async for err_ind, err_status, _, varbinds in gen:
            if err_ind or err_status:
                break
            stop = False
            for name, value in varbinds:
                key = str(name).lstrip(".")
                if not present(value) or not key.startswith(prefix):
                    stop = True
                    break
                rows.append((key, value))
                if len(rows) >= max_rows:
                    stop = True
                    break
            if stop or time.monotonic() - started > deadline:
                break
    except (OSError, asyncio.TimeoutError, Exception):
        pass
    finally:
        if own:
            engine.transportDispatcher.closeDispatcher()
    return rows


def index_of(oid: str, base: str) -> str:
    """The instance part of ``oid`` below ``base``."""
    return oid[len(base) + 1:] if oid.startswith(base + ".") else oid
