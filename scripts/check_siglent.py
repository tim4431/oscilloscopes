"""Read-only check of the Siglent SDS1000X-E driver through the running insthub server

    .venv/bin/python scripts/check_siglent_bus.py [--name siglent] [--shot screen.bmp]

Never connect to the Siglent directly while a server runs: it accepts only one LAN client.
"""
import argparse
import statistics
import time

import insthub
from scopes.waveform import Waveform  # noqa: F401 - so that waveforms arrive as Waveform objects (with .n)

ap = argparse.ArgumentParser()
ap.add_argument("--name", default="siglent", help="device name in instruments.toml")
ap.add_argument("--shot", help="save the screenshot (BMP) here")
a = ap.parse_args()
s = insthub.device(a.name)
SYNC = ("TDIV?", "C1:VDIV?", "SARA?", "CMR?")


def bench(label, fn, n=5):
    ts, out = [], None
    for _ in range(n):
        t = time.perf_counter()
        out = fn()
        ts.append(time.perf_counter() - t)
    print(f"{label:30s} median {1e3 * statistics.median(ts):7.1f} ms  (max {1e3 * max(ts):.1f})")
    return out


def in_sync() -> bool:
    """Raw replies must echo their own query; a stale reply would echo an earlier one."""
    return all(s.scpi_query(q).split(" ")[0] == q.rstrip("?") for q in SYNC)


chdr = s.scpi_query("CHDR?")
print(s.identify()["idn"])
bench("get_timebase()", s.get_timebase)
bench("get_trigger()", s.get_trigger)
st = bench("get_settings()", s.get_settings, n=3)
print("  ", st["timebase"], "|", st["acquisition"], "|", st["trigger"])
bench("measure('PKPK', 1)", lambda: s.measure("PKPK", 1))
bmp = bench("screenshot()", s.screenshot, n=2)
print(f"   {len(bmp)} bytes, header {bmp[:2]!r}, in sync after: {in_sync()}")
if a.shot:
    with open(a.shot, "wb") as f:
        f.write(bmp)

shown = [int(c) for c, ch in st["channels"].items() if ch["display"]]
try:
    w = bench(f"get_waveform({shown[0]})", lambda: s.get_waveform(shown[0]))
except insthub.BusError as e:
    print(f"get_waveform: {type(e).__name__}: {e}")
    print(f"   in sync after: {in_sync()}  (no capture in memory: waveform checks skipped)")
else:
    sara, pts = st["acquisition"]["sample_rate"], st["acquisition"]["points"]
    print(f"   {w}  in sync after: {in_sync()}")
    print(f"   points {w.n} (scope says {pts}); span {w.n * w.dt:.4g} s (14 div x {st['timebase']['scale']} s"
          f" = {14 * st['timebase']['scale']:.4g} s); dt {w.dt:.4g} (1/SARA {1 / sara:.4g})")
    for c in shown:
        wc = s.get_waveform(c)
        print(f"   C{c}: samples min {wc.volts.min():.4g} max {wc.volts.max():.4g} | scope PKPK {s.measure('PKPK', c)}"
              f" MAX {s.measure('MAX', c)} MIN {s.measure('MIN', c)}")
    t = time.perf_counter()
    ok = sum(s.get_waveform(shown[i % len(shown)]).n > 0 for i in range(20))
    print(f"20 back-to-back reads: {ok}/20 in {time.perf_counter() - t:.2f} s, in sync after: {in_sync()}")

print("errors:", s.get_errors(), "| CHDR before/after:", chdr, "/", s.scpi_query("CHDR?"))
