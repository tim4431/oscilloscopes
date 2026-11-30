"""Example: use the scopes from any Python program, through insthub.

    .venv/bin/insthub serve instruments.toml    # in another terminal, or as a background service
    .venv/bin/python examples/capture_bus.py
"""
from pathlib import Path

import insthub
from scopes.waveform import Waveform  # noqa: F401 - imported so that waveforms arrive as Waveform objects (with .t, .n)

rigol = insthub.device("rigol")             # found by name; no address or port
print(rigol.bus.help())                     # every command, with signature and doc
print("status:", rigol.bus.status())

wf = rigol.get_waveform(1)                  # displayed trace, works while running
print(wf, "Vpp from samples:", float(wf.volts.max() - wf.volts.min()))
print("Vpp from scope:", rigol.measure("VPP", 1))

# Full-memory capture of one triggered acquisition:
#   rigol.acquire_single(timeout_s=5, force_after_s=1)
#   deep = rigol.get_waveform(1, source="memory")
#   rigol.run()

# Not waiting: both scopes read at the same time.
siglent = insthub.device("siglent")
try:
    a, b = insthub.gather(rigol.get_waveform.future(1), siglent.get_waveform.future(1), timeout=30)
    print(a, b)
except insthub.BusError as e:               # e.g. the Siglent has no capture in memory
    print("siglent:", e)

Path("screen.png").write_bytes(rigol.screenshot("PNG"))

# Live traces: switch them on, then read the newest one whenever you like.
#   rigol.live(True, 0.2)
#   with rigol.subscribe("ch1") as sub:
#       frame = sub.get(timeout=2)          # frame.data = volts, frame.meta = {"t0", "dt", "unit"}
