"""Drivers for the lab's oscilloscopes, and their devices on insthub.

    scopes.drivers    Rigol DHO800/900, Siglent SDS1000X-E, generic SCPI (need pyvisa)
    scopes.bus        Scope: one of these drivers as an insthub device
    scopes.waveform   Waveform: what get_waveform returns

Serve them:   insthub serve instruments.toml
Use them:     rigol = insthub.device("rigol"); wf = rigol.get_waveform(1)
"""
from .waveform import Waveform

__all__ = ["Waveform"]
__version__ = "0.2.0"
