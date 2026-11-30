"""Driver registry: `model = "<key>"` in instruments.toml -> class. Imported
lazily, so that importing the registry does not need pyvisa."""
from __future__ import annotations

import importlib

DRIVERS = {
    "scpi": "scopes.base:Instrument",
    "rigol_dho800": "scopes.drivers.rigol_dho800:RigolDHO800",
    "siglent_sds1000xe": "scopes.drivers.siglent_sds1000xe:SiglentSDS1000XE",
    "simulated": "scopes.drivers.simulated:SimulatedScope",       # family = "rigol" or "siglent"
}


def load_driver(key: str):
    """Return the driver class for a registry key or a 'package.module:Class' path."""
    target = DRIVERS.get(key, key)
    if ":" not in target:
        raise KeyError(f"unknown driver {key!r}; known: {sorted(DRIVERS)} (or use 'module:Class')")
    module, cls = target.split(":", 1)
    return getattr(importlib.import_module(module), cls)
