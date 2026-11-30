"""A simulated oscilloscope: the common interface (scopes.common) with no hardware.

    model = "simulated"                  # in instruments.toml, with family = "rigol" or "siglent"
    python -m scopes_gui --sim           # the GUI on it

It stands in for a real scope in tests, demos and GUI development.  Its data is
marked simulated everywhere (`simulated = True` on the class: insthub shows SIM,
the GUI an amber chip, saved files say SIMULATED).

What it does like the real ones:
  * four channels with fixed test signals (CH1 1 kHz sine 2 Vpp, CH2 1 kHz 3.3 V
    square, CH3 2.5 kHz sine 0.6 Vpp on 0.2 V, CH4 noise), seen through each
    channel's scale, offset and coupling, quantized to 8 bits (siglent family) or
    12 bits (rigol family) over 10 divisions, and clipped at that range (meta["clipped"]);
  * an edge trigger on any channel: in auto sweep it free-runs when the level is
    outside the signal ("auto"), in normal sweep it keeps the last trace and waits,
    single stops after one trigger;
  * V/div and s/div snap to 1-2-5 and are clamped, the offset and trigger level are
    clamped, so a GUI must read values back (configure() returns what it set);
  * every call takes about as long as on the instrument (latency per query, from the
    timings in the drivers: 21.6 ms Rigol, 2 ms Siglent), divided by `speed`;
  * the siglent family has 14 horizontal divisions, reads its whole memory, refuses
    hidden channels and has an empty memory until the first trigger;
  * `model.unplugged = True` makes every call fail with OSError, like a dead link
    (on the bus: `Scope.sim_model.unplugged = True`; the model outlives reconnects).

The rounding and clamping limits are plausible, not measured on the instruments.
"""
from __future__ import annotations

import math
import threading
import time

import numpy as np

from .. import common
from ..base import Instrument, InstrumentError, expose
from ..waveform import Waveform

FAMILIES = {
    "rigol": {"h_divs": 10, "v_divs": 8, "bits": 12, "points": 1000, "memory": 10_000, "max_rate": 1.25e9,
              "latency": 0.0216, "idn": "RIGOL TECHNOLOGIES,DHO814 (simulated),SIM00001,sim",
              "empty_memory": False, "hidden_ok": True},
    "siglent": {"h_divs": 14, "v_divs": 8, "bits": 8, "points": 7000, "memory": 7000, "max_rate": 1e9,
                "latency": 0.002, "idn": "Siglent Technologies,SDS1104X-E (simulated),SIM00002,sim",
                "empty_memory": True, "hidden_ok": False},
}
V_SCALES = (500e-6, 10.0)          # V/div limits
T_SCALES = (1e-9, 100.0)           # s/div limits
ACQ_PERIOD = 0.02                  # s between acquisitions while running (about 50 triggers/s)


def _clamp(v, lo, hi):
    return min(max(v, lo), hi)


def signal(channel: int, t: np.ndarray) -> np.ndarray:
    """The test signal on a channel, in volts at the probe, at absolute times t (s)."""
    if channel == 1:
        return np.sin(2 * np.pi * 1e3 * t)
    if channel == 2:
        return 1.65 + 1.65 * np.tanh(30 * np.sin(2 * np.pi * 1e3 * t))      # rise time about 5 us
    if channel == 3:
        return 0.2 + 0.3 * np.sin(2 * np.pi * 2.5e3 * t + 0.7)
    return np.zeros_like(t)


DC = {1: 0.0, 2: 1.65, 3: 0.2, 4: 0.0}           # the mean of each signal, for AC coupling
NOISE = {1: 0.004, 2: 0.006, 3: 0.003, 4: 0.010}  # V rms


class Model:
    """The instrument's state: survives reconnects, like a real scope's settings."""

    def __init__(self, family: str = "rigol", channels: int = 4):
        if family not in FAMILIES:
            raise ValueError(f"family must be one of {sorted(FAMILIES)}")
        self.f = FAMILIES[family]
        self.family = family
        self.lock = threading.Lock()
        self.unplugged = False
        self.n_channels = channels
        self.channels = {str(c): {"display": c <= 3, "scale": (0.5, 1.0, 0.2, 0.05)[c - 1],
                                  "offset": (0.0, -2.0, -0.2, 0.0)[c - 1], "coupling": "DC", "probe": 1.0,
                                  "bwlimit": False} for c in range(1, channels + 1)}
        self.timebase = {"scale": 200e-6, "position": 0.0}
        self.trigger = {"type": "edge", "source": "CH1", "level": 0.0, "slope": "rise", "sweep": "auto",
                        "coupling": "DC"}
        self.running = True
        self.single = False
        self.status = "auto"
        self.acq_t = None              # absolute time of the current acquisition's trigger point
        self.acq_wall = 0.0            # when it was taken (monotonic)
        self.acq_seq = 0
        self.triggered = False
        self.t_origin = time.monotonic()
        self.rng = np.random.default_rng(1)

    # --- derived ------------------------------------------------------------------
    def sample_rate(self) -> float:
        return min(self.f["max_rate"], self.f["memory"] / (self.f["h_divs"] * self.timebase["scale"]))

    def window(self) -> tuple[float, float]:
        half = self.f["h_divs"] / 2 * self.timebase["scale"]
        return self.timebase["position"] - half, self.timebase["position"] + half

    # --- acquisitions -------------------------------------------------------------
    def _find_trigger(self, after: float) -> float | None:
        src = common.source_channel(self.trigger["source"])
        if src is None or src > self.n_channels:
            return None
        ch = self.channels[str(src)]
        lo_t, hi_t = self.window()
        span = max(hi_t - lo_t, 1e-6)
        look = max(4e-3, 3 * span)                    # a few periods of the slowest test signal
        n = 20_000
        t = after + np.linspace(0, look, n)
        v = signal(src, t)
        if ch["coupling"] == "AC":
            v = v - DC[src]
        elif ch["coupling"] == "GND":
            v = np.zeros_like(v)
        lvl = self.trigger["level"]
        a, b = v[:-1] - lvl, v[1:] - lvl
        slope = self.trigger["slope"]
        rise, fall = (a < 0) & (b >= 0), (a > 0) & (b <= 0)
        hits = np.flatnonzero(rise if slope == "rise" else fall if slope == "fall" else rise | fall)
        if hits.size == 0:
            return None
        i = hits[0]
        frac = a[i] / (a[i] - b[i]) if a[i] != b[i] else 0.0
        return float(t[i] + frac * (t[1] - t[0]))

    def acquire(self) -> None:
        """Take a new acquisition if the scope is running and the last one is old enough."""
        now = time.monotonic()
        if not self.running or (self.acq_t is not None and now - self.acq_wall < ACQ_PERIOD):
            return
        t_abs = now - self.t_origin
        trig = self._find_trigger(t_abs)
        if trig is not None:
            self.acq_t, self.triggered, self.status = trig, True, "triggered"
        elif self.trigger["sweep"] == "auto" and not self.single:
            self.acq_t, self.triggered, self.status = t_abs, False, "auto"
        else:
            self.status = "waiting"
            return
        self.acq_wall = now
        self.acq_seq += 1
        if self.single:
            self.running, self.single, self.status = False, False, "stopped"

    def record(self, channel: int, points: int) -> tuple[np.ndarray, float, float, str | None]:
        """(volts, t0, dt, clipped) of `channel` in the current acquisition."""
        ch = self.channels[str(channel)]
        lo_t, hi_t = self.window()
        dt = (hi_t - lo_t) / points
        t_rel = lo_t + dt * np.arange(points)
        rng = np.random.default_rng(self.acq_seq * 10 + channel)
        v = signal(channel, self.acq_t + t_rel) * 1.0
        if ch["coupling"] == "AC":
            v = v - DC[channel]
        elif ch["coupling"] == "GND":
            v = np.zeros_like(v)
        v = v + rng.normal(0.0, NOISE[channel], points)
        # 10 divisions of ADC range around the screen centre, as the instrument's codes
        scale, offset = ch["scale"], ch["offset"]
        levels = 2 ** self.f["bits"]
        lsb = 10 * scale / levels
        codes = np.round((v + offset) / lsb)
        top, bottom = levels / 2 - 1, -levels / 2
        high, low = bool(np.any(codes >= top)), bool(np.any(codes <= bottom))
        codes = np.clip(codes, bottom, top)
        volts = (codes * lsb - offset).astype(np.float32)
        clipped = "both" if high and low else "high" if high else "low" if low else None
        return volts, float(lo_t), float(dt), clipped


class SimulatedScope(Instrument):
    """A simulated oscilloscope (see the module doc).  family: "rigol" or "siglent"."""

    driver_name = "simulated oscilloscope"
    simulated = True

    def __init__(self, name: str = "scope-sim", resource: str = "simulator", family: str = "rigol",
                 channels: int = 4, speed: float = 1.0, sim_model: Model | None = None, **options):
        super().__init__(name, resource, **options)
        self.model = sim_model or Model(family, channels)
        self.family = self.model.family
        self.speed = float(speed)
        self.screen = {"h_divs": self.model.f["h_divs"], "v_divs": self.model.f["v_divs"]}

    @classmethod
    def new_model(cls, family: str = "rigol", channels: int = 4, **_ignored) -> Model:
        """The instrument's state, made once by the bus device so that it survives reconnects
        (a reconnect makes a new driver object, as for a real scope)."""
        return Model(family, channels)

    # --- connection: nothing to open ------------------------------------------------------
    def connect(self) -> None:
        with self.lock:
            if self._res is not None:
                return
            if self.model.unplugged:
                raise OSError(f"{self.name}: the simulated scope is unplugged")
            self._res = object()
            self.idn_string = self.model.f["idn"]
            self.connected_since = time.time()
            self.stats["connects"] += 1
            self.last_error = None

    def _check_if_idle(self) -> None:
        pass

    def _io(self, queries: int = 1) -> None:
        """Take as long as `queries` queries take on the instrument; fail if unplugged."""
        if self.model.unplugged:
            raise OSError(f"{self.name}: the simulated scope does not answer (unplugged)")
        time.sleep(self.model.f["latency"] * queries / self.speed)

    def _ch(self, channel) -> int:
        c = int(channel)
        if not 1 <= c <= self.model.n_channels:
            raise ValueError(f"channel must be 1..{self.model.n_channels}, got {channel!r}")
        return c

    # --- the common interface -------------------------------------------------------------
    def _part(self, part: str) -> dict:
        m = self.model
        if part == "timebase":
            return {"timebase": dict(m.timebase)}
        if part == "acquisition":
            return {"acquisition": {"sample_rate": m.sample_rate(), "memory_depth": m.f["memory"],
                                    "type": "normal", "averages": 1}}
        if part == "trigger":
            m.acquire()
            return {"trigger": {**m.trigger, "status": m.status if m.running else "stopped"}}
        if part in ("ch1", "ch2", "ch3", "ch4"):
            if int(part[2]) > m.n_channels:
                return {}
            return {"channels": {part[2]: dict(m.channels[part[2]])}}
        raise ValueError(f"part must be one of {common.PARTS}, got {part!r}")

    @expose
    def settings(self, part: str | None = None) -> dict:
        """All settings in the common vocabulary (scopes.common), or one section."""
        with self.model.lock:
            if part is not None:
                self._io(6)
                return self._part(part)
            self._io(38)
            out = {"screen": dict(self.screen)}
            for p in common.PARTS:
                out = common.merge(out, self._part(p))
            return out

    @expose
    def configure(self, **settings) -> dict:
        """Change settings named as in scopes.common.FLAT_KEYS.  Returns the sections it changed,
        as the simulated scope rounded and clamped them."""
        channels, timebase, trigger = common.split_flat(settings)
        m = self.model
        out: dict = {}
        with m.lock:
            for c, kw in sorted(channels.items()):
                c = self._ch(c)
                ch = m.channels[str(c)]
                self._io(len(kw) + 6)
                if "display" in kw:
                    ch["display"] = bool(kw["display"])
                if "scale" in kw:
                    ch["scale"] = _clamp(common.nearest_125(float(kw["scale"])), *V_SCALES)
                if "offset" in kw:
                    lim = max(1.0, 20 * ch["scale"])
                    ch["offset"] = _clamp(round(float(kw["offset"]) / (ch["scale"] / 50)) * (ch["scale"] / 50),
                                          -lim, lim)
                if "coupling" in kw:
                    ch["coupling"] = common.norm_coupling(kw["coupling"])
                if "bwlimit" in kw:
                    ch["bwlimit"] = bool(kw["bwlimit"])
                out = common.merge(out, self._part(f"ch{c}"))
                m.acq_t = None if m.running else m.acq_t      # a running scope takes a new acquisition
            if timebase:
                self._io(len(timebase) + 7)
                if "scale" in timebase:
                    m.timebase["scale"] = _clamp(common.nearest_125(timebase["scale"]), *T_SCALES)
                if "position" in timebase:
                    lim = 50 * m.timebase["scale"]
                    m.timebase["position"] = _clamp(timebase["position"], -lim, lim)
                out = common.merge(out, self._part("timebase"))
                out = common.merge(out, self._part("acquisition"))
                if m.running:
                    m.acq_t = None
            if trigger:
                self._io(len(trigger) + 7)
                if "source" in trigger:
                    src = common.norm_source(trigger["source"])
                    c = common.source_channel(src)
                    if c is None or c > m.n_channels:
                        raise ValueError(f"the simulated scope triggers on CH1..CH{m.n_channels}, not {src}")
                    m.trigger["source"] = src
                if "slope" in trigger:
                    m.trigger["slope"] = common.norm_slope(trigger["slope"])
                if "sweep" in trigger:
                    m.trigger["sweep"] = common.norm_sweep(trigger["sweep"]) or m.trigger["sweep"]
                if "level" in trigger:
                    ch = m.channels[m.trigger["source"][2:]]
                    lim = 4.5 * ch["scale"]
                    m.trigger["level"] = _clamp(float(trigger["level"]), -lim - ch["offset"], lim - ch["offset"])
                out = common.merge(out, self._part("trigger"))
        return out

    @expose
    def set_running(self, state: str) -> None:
        """"run", "stop" or "single"."""
        m = self.model
        with m.lock:
            self._io()
            if state == "run":
                m.running, m.single, m.status = True, False, "waiting"
                m.acq_wall = 0.0                       # armed: the next look at it acquires
                m.acquire()
            elif state == "stop":
                m.running, m.single, m.status = False, False, "stopped"
            elif state == "single":
                m.running, m.single, m.status = True, True, "waiting"
                m.acq_t = None if m.f["empty_memory"] else m.acq_t
                m.acq_wall = 0.0
            else:
                raise ValueError(f"state must be one of {common.RUN_STATES}, got {state!r}")

    @expose
    def trigger_status(self) -> str:
        """stopped, waiting, triggered or auto."""
        m = self.model
        with m.lock:
            self._io()
            m.acquire()
            return m.status if m.running else "stopped"

    # --- the vendor-style methods every driver here has -------------------------------------
    @expose
    def run(self) -> None:
        """Start continuous acquisition."""
        self.set_running("run")

    @expose
    def stop(self) -> None:
        """Stop acquisition."""
        self.set_running("stop")

    @expose
    def single(self) -> None:
        """Arm a single acquisition."""
        self.set_running("single")

    @expose
    def force_trigger(self) -> None:
        """Force a trigger event: an untriggered acquisition now."""
        m = self.model
        with m.lock:
            self._io()
            if m.running:
                m.acq_t, m.acq_wall, m.triggered = time.monotonic() - m.t_origin, time.monotonic(), False
                m.acq_seq += 1
                m.status = "triggered"
                if m.single:
                    m.running, m.single, m.status = False, False, "stopped"

    @expose
    def get_waveform(self, channel: int = 1, source: str = "screen") -> Waveform:
        """One channel of the current acquisition (rigol family: 1000 screen points; siglent
        family: its whole memory)."""
        c = self._ch(channel)
        m = self.model
        with m.lock:
            ch = m.channels[str(c)]
            self._io(4 if m.family == "rigol" else 8)
            if not ch["display"] and not m.f["hidden_ok"]:
                raise InstrumentError(f"C{c} is not displayed; the scope only returns displayed channels "
                                      f"(set_channel({c}, display=True))")
            m.acquire()
            if m.acq_t is None:
                if m.f["empty_memory"]:
                    raise InstrumentError(f"C{c} memory is empty: nothing acquired since power-on or the last "
                                          f"settings change (trigger status {m.status!r}). Wait for a trigger, or "
                                          "use run('AUTO') / force_trigger(), then read again")
                m.acq_t = time.monotonic() - m.t_origin
            volts, t0, dt, clipped = m.record(c, m.f["points"])
            return Waveform(channel=f"CH{c}", volts=volts, t0=t0, dt=dt, instrument=self.name,
                            mode="memory" if m.family == "siglent" else source, timestamp=time.time(),
                            meta={"clipped": clipped, "scale": ch["scale"], "offset": ch["offset"],
                                  "h_scale": m.timebase["scale"], "h_position": m.timebase["position"],
                                  "acquisition": m.acq_seq, "triggered": m.triggered, "simulated": True})

    @expose
    def get_waveforms(self, channels: list[int] | None = None) -> dict:
        """Several channels (default: all displayed)."""
        if channels is None:
            channels = [int(c) for c, ch in self.model.channels.items() if ch["display"]]
        return {f"CH{c}": self.get_waveform(c) for c in channels}

    @expose
    def get_settings(self) -> dict:
        """The settings (in the common vocabulary; the simulator has no vendor format)."""
        return self.settings()

    @expose
    def measure(self, item: str, channel: int = 1) -> float:
        """Computed from the current trace: VPP/PKPK, MAX, MIN, MEAN, RMS."""
        v = np.asarray(self.get_waveform(channel).volts, dtype=float)
        fns = {"VPP": np.ptp, "PKPK": np.ptp, "MAX": np.max, "MIN": np.min, "MEAN": np.mean,
               "RMS": lambda x: math.sqrt(float(np.mean(x * x)))}
        key = item.upper()
        if key not in fns:
            raise ValueError(f"the simulator measures {sorted(fns)}, not {item!r}")
        return float(fns[key](v))

    @expose
    def get_errors(self) -> list[str]:
        """Always empty."""
        self._io()
        return []

    @expose
    def scpi_query(self, command: str) -> str:
        """Not available: the simulator understands no SCPI."""
        raise InstrumentError("the simulated scope understands no SCPI")

    @expose
    def scpi_write(self, command: str) -> None:
        """Not available: the simulator understands no SCPI."""
        raise InstrumentError("the simulated scope understands no SCPI")

    @expose
    def scpi_query_block(self, command: str) -> bytes:
        """Not available: the simulator understands no SCPI."""
        raise InstrumentError("the simulated scope understands no SCPI")
