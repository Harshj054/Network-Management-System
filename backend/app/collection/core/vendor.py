"""Vendor MIBs: Printer MIB consumables and Fortinet health.

Owns the vendor-reported facts (`Device.attributes`) and, for a FortiGate,
the model and OS identity. Those used to be applied in the same cycle as
the generic fingerprint, after it, so they always won. As separate jobs the
inventory collector defers to them instead (see inventory.py), otherwise the
two would overwrite each other on alternate runs.
"""
from __future__ import annotations

from app.collection.contract import CollectContext, CollectResult, VENDOR, register
from app.collection.core.base import BaseCollector, snmp_session, subtree_exists
from app.collection.snmp_helpers import (
    PRINTER_MIB_OID, SYS_OBJECT_ID_OID, _m, _snmp_get, _snmp_str, _snmp_walk_pairs,
)
from app.snmp import fortinet, printer


class VendorCollector(BaseCollector):
    name = VENDOR

    async def collect(self, ctx: CollectContext) -> CollectResult:
        dev, now = ctx.device, ctx.now
        metrics: list[dict] = []
        extras: dict = {"attributes": {}, "identity": {}, "is_printer": False}
        errors = []
        try:
            async with snmp_session(dev.ip, dev.snmp_community) as snmp:
                sys_oid = await _snmp_str(snmp, SYS_OBJECT_ID_OID)
                extras["sys_object_id"] = sys_oid

                if await subtree_exists(snmp, PRINTER_MIB_OID):
                    extras["is_printer"] = True
                    try:
                        pr_metrics, pr_attrs, _ = await printer.poll(
                            snmp, _snmp_str, _snmp_get, _snmp_walk_pairs)
                        for name, value, labels in pr_metrics:
                            metrics.append(_m(now, dev.id, name, value, labels))
                        extras["attributes"].update(pr_attrs)
                    except Exception as e:
                        errors.append(f"printer: {e!r}")

                if fortinet.is_fortinet(sys_oid):
                    try:
                        fg_metrics, fg_attrs, fg_ident = await fortinet.poll(
                            snmp, _snmp_str, _snmp_get, _snmp_walk_pairs)
                        for name, value, labels in fg_metrics:
                            metrics.append(_m(now, dev.id, name, value, labels))
                        extras["attributes"].update(fg_attrs)
                        fg_model = fortinet.model_from_sys_object_id(sys_oid)
                        if fg_model:
                            fg_ident["model"] = fg_model
                        extras["identity"].update({k: v for k, v in fg_ident.items() if v})
                    except Exception as e:
                        errors.append(f"fortinet: {e!r}")
        except Exception as e:
            errors.append(repr(e))
        return CollectResult(metrics=metrics, extras=extras,
                             error="; ".join(errors) or None)


register(VendorCollector())
