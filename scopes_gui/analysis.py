"""Measurements on a trace: pure functions over arrays.  No Qt, no instrument.

The window's measurement table, cursor readouts and "trigger to 50 %" all come from
here, so a script that loads a saved trace (np.load) gets the same numbers with the
same functions.

Measurements are computed from the samples the window received: for a Rigol screen
read that is the 1000-point screen record, for a Siglent its whole memory.  They can
differ from the instrument's own measurements, which use its full memory and its own
definitions, and the window says which record they come from.  A clipped trace (samples
at the ADC limit) makes max, min, Vpp and RMS bounds rather than values; the window
marks them with ≥ or ≤.
"""
from __future__ import annotations

import math

import numpy as np

HYSTERESIS = 0.1      # of Vpp, around the middle level, for counting crossings


def basic(v: np.ndarray) -> dict:
    """vmax, vmin, vpp, mean, rms (DC+AC), ac_rms (the standard deviation), n."""
    v = np.asarray(v, dtype=np.float64)
    if v.size == 0:
        nan = float("nan")
        return {"vmax": nan, "vmin": nan, "vpp": nan, "mean": nan, "rms": nan, "ac_rms": nan, "n": 0}
    vmax, vmin, mean = float(v.max()), float(v.min()), float(v.mean())
    return {"vmax": vmax, "vmin": vmin, "vpp": vmax - vmin, "mean": mean,
            "rms": math.sqrt(float(np.mean(v * v))), "ac_rms": float(v.std()), "n": int(v.size)}


def rising_crossings(v: np.ndarray, dt: float, hysteresis: float = HYSTERESIS) -> np.ndarray:
    """Times (from the first sample, s) at which v rises through its middle level, with hysteresis
    (a crossing counts only after v was below mid - h*Vpp/2), linearly interpolated."""
    v = np.asarray(v, dtype=np.float64)
    if v.size < 3:
        return np.empty(0)
    hi, lo = float(v.max()), float(v.min())
    if hi - lo <= 0:
        return np.empty(0)
    mid = (hi + lo) / 2
    band = hysteresis * (hi - lo) / 2
    below = v < mid - band
    above = v > mid + band
    # state: +1 above, -1 below, 0 in the band (carry the last state through the band)
    state = np.where(above, 1, np.where(below, -1, 0))
    idx = np.flatnonzero(state)
    if idx.size < 2:
        return np.empty(0)
    s = state[idx]
    ups = idx[1:][(s[1:] == 1) & (s[:-1] == -1)]             # first sample above after being below
    times = []
    for i in ups:
        j = i
        while j > 0 and v[j - 1] >= mid:                        # back to where it crossed the middle
            j -= 1
        if j == 0:
            continue
        a, b = v[j - 1] - mid, v[j] - mid
        frac = a / (a - b) if a != b else 0.0
        times.append((j - 1 + frac) * dt)
    return np.asarray(times)


def period(v: np.ndarray, dt: float) -> float:
    """Mean period between rising crossings (s); NaN with fewer than two crossings."""
    t = rising_crossings(v, dt)
    if t.size < 2:
        return float("nan")
    return float((t[-1] - t[0]) / (t.size - 1))


def measure(v: np.ndarray, dt: float) -> dict:
    """basic() plus period (s), freq (Hz) and cycles (full periods seen)."""
    out = basic(v)
    t = rising_crossings(v, dt)
    p = float((t[-1] - t[0]) / (t.size - 1)) if t.size >= 2 else float("nan")
    out.update(period=p, freq=1 / p if p > 0 else float("nan"), cycles=max(0, t.size - 1))
    return out


def value_at(t0: float, dt: float, v: np.ndarray, t: float) -> float:
    """The trace's value at time t, linearly interpolated; NaN outside the record."""
    v = np.asarray(v)
    if v.size == 0 or dt <= 0:
        return float("nan")
    x = (t - t0) / dt
    if x < 0 or x > v.size - 1:
        return float("nan")
    i = min(math.floor(x), v.size - 2) if v.size > 1 else 0
    if v.size == 1:
        return float(v[0])
    f = x - i
    return float(v[i] * (1 - f) + v[i + 1] * f)


def level_50(v: np.ndarray) -> float:
    """Halfway between the trace's min and max: a trigger level that crosses it."""
    v = np.asarray(v, dtype=np.float64)
    if v.size == 0:
        return float("nan")
    return float((v.max() + v.min()) / 2)


def to_divisions(v: np.ndarray, scale: float, offset: float) -> np.ndarray:
    """Volts to screen divisions above the centre line, as the scope draws them."""
    return (np.asarray(v, dtype=np.float64) + offset) / scale


def from_divisions(div: float, scale: float, offset: float) -> float:
    """Screen divisions above the centre line to volts (inverse of to_divisions)."""
    return div * scale - offset


def off_screen(v: np.ndarray, scale: float, offset: float, v_divs: int) -> float:
    """The fraction of samples above or below the screen."""
    v = np.asarray(v)
    if v.size == 0:
        return 0.0
    d = to_divisions(v, scale, offset)
    return float(np.mean(np.abs(d) > v_divs / 2))
