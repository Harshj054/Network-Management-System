"""Identity facts: sysName, sysLocation, sysDescr, model, device type hints.

Only reads. The rules for what may overwrite what (operator-entered names
beat sysName, an agent-stated model beats a parsed one, and so on) live in
app.collection.apply.apply_inventory, moved there from the legacy loop.
"""
from __future__ import annotations

from app.collection.contract import CollectContext, CollectResult, INVENTORY, register
from app.collection.core.base import BaseCollector, snmp_session, subtree_exists
from app.collection.snmp_helpers import (
    ENT_MODEL_OID, HR_DEVICE_DESCR_OID, PRINTER_MIB_OID, SYS_DESCR_OID,
    SYS_LOCATION_OID, SYS_NAME_OID, SYS_OBJECT_ID_OID, _snmp_get, _snmp_str,
    _snmp_walk_under, _val,
)
from app.snmp import fortinet


class InventoryCollector(BaseCollector):
    name = INVENTORY

    async def collect(self, ctx: CollectContext) -> CollectResult:
        dev = ctx.device
        facts: dict = {}
        try:
            async with snmp_session(dev.ip, dev.snmp_community, timeout=3) as snmp:
                facts["sys_name"] = await _snmp_str(snmp, SYS_NAME_OID)
                facts["sys_location"] = await _snmp_str(snmp, SYS_LOCATION_OID)
                facts["sys_descr"] = await _snmp_str(snmp, SYS_DESCR_OID)
                sys_oid = await _snmp_str(snmp, SYS_OBJECT_ID_OID)
                facts["sys_object_id"] = sys_oid
                services = await _snmp_get(snmp, "1.3.6.1.2.1.1.7.0")
                facts["sys_services"] = int(services) if services is not None else None

                # A FortiGate's identity belongs to the vendor collector;
                # reading ENTITY-MIB here would put the internal model name
                # back on the next run and the two would alternate.
                facts["vendor_owns_identity"] = fortinet.is_fortinet(sys_oid)
                if not facts["vendor_owns_identity"]:
                    for r in await _snmp_walk_under(snmp, ENT_MODEL_OID):
                        val = _val(r)
                        if val and val.strip():
                            facts["entity_model"] = val.strip()
                            break

                is_printer = dev.device_type == "printer" or await subtree_exists(snmp, PRINTER_MIB_OID)
                facts["is_printer"] = is_printer
                if is_printer:
                    for r in await _snmp_walk_under(snmp, HR_DEVICE_DESCR_OID):
                        val = _val(r)
                        if val and val.strip():
                            facts["hr_device_descr"] = val.strip()
                            break
        except Exception as e:
            return CollectResult(extras={"facts": facts}, error=repr(e))
        return CollectResult(extras={"facts": facts})


register(InventoryCollector())
