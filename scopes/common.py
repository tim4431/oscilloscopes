"""What every oscilloscope driver here offers in the same words, so that one GUI
(scopes_gui), one bus device (scopes.bus.Scope) and any script can drive every
model.  Plain Python: no Qt, no insthub, no VISA.

Each driver keeps its own vendor methods (get_timebase, set_trigger, ...), whose
arguments and results follow the instrument's command set and stay as they were.
On top of those it implements three methods in this module's vocabulary:

    settings(part=None) -> dict       read from the instrument; `part` reads one section
    configure(**flat) -> dict         change any of FLAT_KEYS; returns settings() read back
    set_running(state)                "run", "stop" or "single"

Normalized settings (every value in SI units: V, s, Sa/s):

    {"channels": {"1": {"display": True, "scale": 0.2, "offset": 2.112, "coupling": "DC",
                        "probe": 1.0, "bwlimit": False}, "2": {...}, ...},
     "timebase": {"scale": 2e-3, "position": -6.4e-4},
     "acquisition": {"sample_rate": 5e5, "memory_depth": 10000, "type": "normal", "averages": 2},
     "trigger": {"type": "edge", "source": "CH1", "level": -1.212, "slope": "rise",
                 "sweep": "auto", "status": "auto", "coupling": "DC"},
     "screen": {"h_divs": 10, "v_divs": 8}}

Conventions, the same on every model:
  * channel keys are strings "1".."4" (msgpack and JSON keys);
  * `offset` is what the instrument calls offset: the trace is drawn at
    (volts + offset) / scale divisions above the centre line (both Rigol and Siglent);
  * `timebase.position` is the time at the centre of the screen, relative to the
    trigger.  Rigol calls it :TIM:OFFS (same sign); Siglent's TRDL has the
    opposite sign (its screen centre is at -TRDL);
  * `trigger.status`: "stopped", "waiting" (armed, no trigger yet), "triggered",
    "auto" (running untriggered in auto sweep), "running" (acquiring, e.g. roll);
  * `trigger.sweep`: "auto", "normal" or "single"; None when the instrument does
    not say (a stopped Siglent forgets it).
"""
from __future__ import annotations

import math

CHANNEL_KEYS = ("display", "scale", "offset", "coupling", "bwlimit")
TIMEBASE_KEYS = ("timebase_scale", "timebase_position")
TRIGGER_KEYS = ("trigger_source", "trigger_level", "trigger_slope", "trigger_sweep")
#: Every key configure() takes: ch1_scale ... ch4_bwlimit, timebase_*, trigger_*.
FLAT_KEYS = tuple(f"ch{c}_{k}" for c in (1, 2, 3, 4) for k in CHANNEL_KEYS) + TIMEBASE_KEYS + TRIGGER_KEYS
PARTS = ("timebase", "acquisition", "trigger", "ch1", "ch2", "ch3", "ch4")

SWEEPS = ("auto", "normal", "single")
SLOPES = ("rise", "fall", "either")
COUPLINGS = ("DC", "AC", "GND")
STATUSES = ("stopped", "waiting", "triggered", "auto", "running")
RUN_STATES = ("run", "stop", "single")

_SWEEP = {"AUTO": "auto", "NORM": "normal", "NORMAL": "normal", "SING": "single", "SINGLE": "single"}
_SLOPE = {"POS": "rise", "POSITIVE": "rise", "RISE": "rise", "RISING": "rise", "NEG": "fall", "NEGATIVE": "fall",
          "FALL": "fall", "FALLING": "fall", "RFAL": "either", "RFALL": "either", "EITHER": "either",
          "WINDOW": "window", "WIND": "window"}
_STATUS = {"TD": "triggered", "TRIG'D": "triggered", "TRIGD": "triggered", "TRIGGERED": "triggered",
           "WAIT": "waiting", "READY": "waiting", "ARM": "waiting", "WAITING": "waiting",
           "AUTO": "auto", "STOP": "stopped", "STOPPED": "stopped", "RUN": "running", "ROLL": "running",
           "RUNNING": "running"}
_ACQ = {"NORM": "normal", "NORMAL": "normal", "SAMPLING": "normal", "PEAK": "peak", "PEAK_DETECT": "peak",
        "AVER": "average", "AVERAGE": "average", "AVERAGES": "average", "HIGH_RES": "hires", "HRES": "hires",
        "ULTR": "ultra", "ULTRA": "ultra"}


def _word(text) -> str:
    return str(text).strip().upper()


def norm_sweep(text) -> str | None:
    """'AUTO'/'NORM'/'SING' (any vendor spelling, or ours) -> 'auto'/'normal'/'single'; 'STOP' -> None."""
    if text is None:
        return None
    w = _word(text)
    if w in ("STOP", ""):
        return None
    if w not in _SWEEP:
        raise ValueError(f"unknown trigger sweep {text!r}; use one of {', '.join(SWEEPS)}")
    return _SWEEP[w]


def norm_slope(text) -> str:
    w = _word(text)
    if w not in _SLOPE:
        raise ValueError(f"unknown trigger slope {text!r}; use one of {', '.join(SLOPES)}")
    return _SLOPE[w]


def norm_status(text) -> str:
    return _STATUS.get(_word(text), str(text).strip().lower())


def norm_acq_type(text) -> str:
    w = _word(text).split(",")[0]
    return _ACQ.get(w, w.lower())


def norm_coupling(text) -> str:
    w = _word(text)
    if w not in COUPLINGS and w not in ("DC50", "AC50"):
        raise ValueError(f"unknown coupling {text!r}; use one of {', '.join(COUPLINGS)}")
    return w


def norm_source(source) -> str:
    """1, '1', 'C1', 'CH1', 'CHAN1' -> 'CH1'; 'EX', 'EXT' -> 'EXT'; 'LINE' stays."""
    w = _word(source)
    for prefix in ("CHAN", "CH", "C"):
        if w.startswith(prefix) and w[len(prefix):].isdigit():
            return f"CH{int(w[len(prefix):])}"
    if w.isdigit():
        return f"CH{int(w)}"
    if w in ("EX", "EXT", "EXTERNAL"):
        return "EXT"
    if w in ("EX5", "EXT5", "EXT/5"):
        return "EXT5"
    return w


def source_channel(source: str | None) -> int | None:
    """'CH2' -> 2; anything else (EXT, LINE, None) -> None."""
    if source and source.startswith("CH") and source[2:].isdigit():
        return int(source[2:])
    return None


def split_flat(kw: dict) -> tuple[dict, dict, dict]:
    """configure()'s flat keys -> ({channel: {key: value}}, {timebase key: value}, {trigger key: value}).
    Unknown keys are an error that lists the known ones; None values are dropped."""
    unknown = sorted(k for k in kw if k not in FLAT_KEYS)
    if unknown:
        raise TypeError(f"unknown settings {unknown}; known: ch1_scale, ch1_offset, ch1_display, ch1_coupling, "
                        "ch1_bwlimit (and ch2..ch4), timebase_scale, timebase_position, trigger_source, "
                        "trigger_level, trigger_slope, trigger_sweep")
    channels: dict[int, dict] = {}
    timebase, trigger = {}, {}
    for k, v in kw.items():
        if v is None:
            continue
        if k.startswith("ch"):
            c, key = k[2:].split("_", 1)
            channels.setdefault(int(c), {})[key] = v
        elif k.startswith("timebase_"):
            timebase[k[len("timebase_"):]] = float(v)
        else:
            trigger[k[len("trigger_"):]] = v
    return channels, timebase, trigger


def flatten(settings: dict) -> dict:
    """The settings as configure()'s flat keys (for undo, and for comparing asked with got)."""
    out = {}
    for c, ch in settings.get("channels", {}).items():
        for k in CHANNEL_KEYS:
            if k in ch:
                out[f"ch{c}_{k}"] = ch[k]
    tb, tr = settings.get("timebase", {}), settings.get("trigger", {})
    for k in ("scale", "position"):
        if k in tb:
            out[f"timebase_{k}"] = tb[k]
    for k in ("source", "level", "slope", "sweep"):
        if k in tr:
            out[f"trigger_{k}"] = tr[k]
    return out


def merge(settings: dict, part: dict) -> dict:
    """A copy of `settings` with the sections in `part` replaced (channels one by one)."""
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in settings.items()}
    for k, v in part.items():
        if k == "channels":
            out["channels"] = {**settings.get("channels", {}), **v}
        else:
            out[k] = v
    return out


# --- 1-2-5 sequences ----------------------------------------------------------------------
def step_125(value: float, direction: int) -> float:
    """The next value of the 1-2-5 sequence above (direction > 0) or below (< 0) `value`.
    A value between two steps goes to the neighbouring step in that direction."""
    if not value or not math.isfinite(value) or value <= 0:
        raise ValueError(f"cannot step {value!r}")
    exp = math.floor(math.log10(value))
    seq = [m * 10.0 ** e for e in (exp - 1, exp, exp + 1) for m in (1, 2, 5)]
    if direction > 0:
        return next(s for s in seq if s > value * (1 + 1e-9))
    return next(s for s in reversed(seq) if s < value * (1 - 1e-9))


def nearest_125(value: float) -> float:
    """The 1-2-5 value closest to `value` on a log scale (what most scopes snap a scale to)."""
    if value <= 0:
        raise ValueError(f"cannot snap {value!r}")
    exp = math.floor(math.log10(value))
    seq = [m * 10.0 ** e for e in (exp, exp + 1) for m in (1, 2, 5)]
    return min(seq, key=lambda s: abs(math.log(s / value)))


# --- numbers with units (also used by scopes_gui.units) ---------------------------------------------
MINUS = "\u2212"
PREFIXES = [(1e9, "G"), (1e6, "M"), (1e3, "k"), (1.0, ""), (1e-3, "m"), (1e-6, "µ"), (1e-9, "n"), (1e-12, "p")]


def prefix_for(value: float) -> tuple[float, str]:
    """(scale, prefix) so that 1 <= |value / scale| < 1000 (value 0 or not finite: 1, "")."""
    a = abs(value)
    if a == 0 or not math.isfinite(a):
        return 1.0, ""
    for scale, p in PREFIXES:
        if a >= scale * (1 - 1e-12):
            return scale, p
    return PREFIXES[-1]


def format_si(value: float | None, unit: str, digits: int = 4, scale: tuple[float, str] | None = None,
              sign: bool = False) -> str:
    """'200 mV', '2.112 V', '−640 µs', '500 kSa/s'.  `digits` significant digits, trailing zeros
    dropped; `scale` forces a prefix; `sign` writes + for positive values."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "—"
    if math.isinf(value):
        return ("−" if value < 0 else "") + "∞"
    s, p = scale or prefix_for(value)
    m = value / s
    if m == 0:
        text = "0"
    else:
        dec = max(0, digits - 1 - math.floor(math.log10(abs(m)) + 1e-12))
        text = f"{m:.{dec}f}"
        if "." in text:
            text = text.rstrip("0").rstrip(".")
    if text in ("-0", "+0"):
        text = "0"
    if text.startswith("-"):
        text = MINUS + text[1:]
    elif sign and m > 0:
        text = "+" + text
    return f"{text} {p}{unit}"


_SLOPE_MARK = {"rise": "↑", "fall": "↓", "either": "↕", "window": "⇕"}


def summary(settings: dict) -> dict:
    """A few short strings that say what the scope is doing: {"timebase": "500 ms/div at 0 s",
    "trigger": "CH4 ↑ −800 mV, normal", "channels": "CH1 CH3 CH4"}.  For a device's state, where
    insthub's window shows them on the device's tile while it has no trace to show."""
    out = {}
    tb, tr = settings.get("timebase") or {}, settings.get("trigger") or {}
    if "scale" in tb:
        out["timebase"] = f"{format_si(tb['scale'], 's')}/div at {format_si(tb.get('position', 0), 's')}"
    if tr.get("source"):
        sweep = f", {tr['sweep']}" if tr.get("sweep") else ""
        out["trigger"] = f"{tr['source']} {_SLOPE_MARK.get(tr.get('slope'), '')} {format_si(tr.get('level'), 'V')}{sweep}"
    if settings.get("channels"):
        shown = [f"CH{c}" for c, ch in sorted(settings["channels"].items(), key=lambda kv: int(kv[0])) if ch.get("display")]
        out["channels"] = " ".join(shown) or "none shown"
    return out
