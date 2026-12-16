"""Importing this package registers every core collector in the K2 registry."""
from app.collection.core import (  # noqa: F401
    availability, interfaces, inventory, processes, storage, system, vendor,
)
from app.collection import cbqos, hardware, wan_qos  # noqa: F401,E402  (Phase 8)
