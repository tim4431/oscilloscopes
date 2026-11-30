"""What get_waveform returns.

Over insthub it arrives as a `Waveform` in any program that has imported this
module (with `.t`, `.n`, `.sample_rate`), and otherwise as a record with the
same fields (`wf.volts`, `wf.t0`, `wf.dt`, ...).
"""
from __future__ import annotations

from dataclasses import dataclass, field

try:
    import numpy as np
except ImportError:  # the client works without numpy (arrays decode to lists)
    np = None


@dataclass
class Waveform:
    """One channel's samples. Time of sample i is t0 + i*dt."""

    channel: str
    volts: object  # numpy float32 array (list if numpy is unavailable)
    t0: float
    dt: float
    instrument: str = ""
    mode: str = ""
    timestamp: float = 0.0
    meta: dict = field(default_factory=dict)

    @property
    def n(self) -> int:
        return len(self.volts)

    @property
    def sample_rate(self) -> float:
        return 1.0 / self.dt if self.dt else float("nan")

    @property
    def t(self):
        """Time axis in seconds (computed on demand)."""
        if np is None:
            return [self.t0 + i * self.dt for i in range(self.n)]
        return self.t0 + self.dt * np.arange(self.n)

    def __repr__(self) -> str:
        return (f"Waveform({self.instrument}:{self.channel}, n={self.n}, t0={self.t0:.4g} s, "
                f"dt={self.dt:.4g} s, mode={self.mode!r})")
