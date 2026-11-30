"""Rigol DHO800 / DHO900 oscilloscopes.

Tested on a DHO814, firmware 00.01.05. Commands follow Rigol's
"DHO800/DHO900 Programming Guide".

Connect through the raw socket, TCPIP0::<address>::5555::SOCKET, not VXI-11 (::INSTR): on
2026-11-25 it was as fast per query and faster for traces and screenshots, and its timeout runs
on this PC, while a silent scope blocked a VXI-11 caller for minutes (see below).

Notes from the guide and from testing:
  * Each command costs ~20-25 ms on this firmware regardless of transport, so the
    driver joins related commands with ';' and caches waveform-transfer settings.
  * Screen data (:WAV:MODE NORM) is at most 1000 points and works while running.
  * Memory data (:WAV:MODE RAW) is only readable while the scope is STOPPED;
    while running it returns 0 points.
  * volts = (code - YORigin - YREFerence) * YINCrement; t_i = XORigin + (i - XREFerence) * XINCrement
  * Batching does not save time: 38 settings queries joined with ';' took 822 ms in one
    round trip, the same as one by one (about 21.6 ms per query; measured 2026-11-25).
    So settings() can read one section at a time (part="ch1", "trigger", ...), and
    configure() reads back only the sections it changed.
  * A screen trace at the top or bottom of the ADC range reads code 65535 or 0 (seen with
    the trace above the screen); get_waveform reports that as meta["clipped"].
  * ONE connection at a time, like the Siglent.  The DHO814 seems to share one reply buffer
    between its VXI-11 links: a second link's *IDN? was answered with the first link's
    timebase reply, and a new link right after another closed got a reply meant for the old
    one (2026-11-25).  So everything goes through the insthub server, and on connect the
    driver reads past stale replies until the answer to its *IDN? arrives.
  * Twice on 2026-11-25, right after a timebase change, the scope stopped answering queries
    (once a screen block came short, once an I/O error) and refused new links for 30-50 s;
    the third time it stayed silent for minutes while its web page still answered.  With
    VXI-11, pyvisa-py leaves the timeout to the instrument, so a scope that never replies
    blocked its caller for minutes: the raw socket (TCPIP0::addr::5555::SOCKET) times out on
    our side.
  * It does not round V/div or s/div to 1-2-5 (0.3 V/div, 0.0123 V/div and 3 ms/div were kept
    as asked) but clamps: offset 1000 V became 20 V at 1 V/div, position 10 s became 1 s, the
    trigger level stays within 4.5 divisions of the screen centre (2026-11-25).
  * Right after :RUN, :TRIG:STAT? still says STOP for a moment.
"""
from __future__ import annotations

import logging
import time

import numpy as np

from .. import common
from ..base import Instrument, InstrumentError, expose, parse_number
from ..waveform import Waveform

log = logging.getLogger("scopes")

CHANNELS = (1, 2, 3, 4)
_SOURCES = {"screen": "NORM", "memory": "RAW"}


def _ch(channel) -> int:
    c = int(channel)
    if c not in CHANNELS:
        raise ValueError(f"channel must be one of {CHANNELS}, got {channel!r}")
    return c


def _clipped(codes: np.ndarray, lo: int, hi: int) -> str | None:
    """"high", "low", "both" or None: whether any sample sits at the ADC's limit."""
    if codes.size == 0:
        return None
    high, low = bool(codes.max() >= hi), bool(codes.min() <= lo)
    return "both" if high and low else "high" if high else "low" if low else None


def _float_or_nan(text: str) -> float:
    v = parse_number(text)
    return float("nan") if abs(v) >= 9.9e37 else v  # Rigol reports 9.9E37 for "no valid value"


class RigolDHO800(Instrument):
    driver_name = "Rigol DHO800/DHO900"
    default_timeout_s = 5.0     # a query takes 21.6 ms, a memory chunk under a second: a dead scope shows in 5 s
    family = "rigol"          # which channel colours and conventions (scopes_gui)
    #: points per :WAV:DATA? when reading deep memory
    memory_chunk_points = 1_000_000
    #: A 1000-point screen read takes about 70 ms.  Right after a timebase change the scope once
    #: sent fewer bytes than its block header announced, and the read waited for the whole 15 s
    #: timeout while every other caller queued behind it (2026-11-25).  So screen reads give up
    #: after this long; memory reads keep the long timeout they need.
    screen_timeout_s = 2.0

    def on_connect(self) -> None:
        if "RIGOL" not in (self.idn_string or "").upper():
            self._skip_stale_replies()
        if "DHO" not in (self.idn_string or "").upper():
            log.warning("%s: %r does not look like a DHO800/900; commands may not match", self.name, self.idn_string)

    def _skip_stale_replies(self, max_lines: int = 8) -> None:
        """The *IDN? of connect() was answered with a reply left from another or an earlier link:
        read on, without sending anything, until the real answer arrives."""
        log.warning("%s: stale reply %r on a new connection; reading past it", self.name, self.idn_string)
        old = self._res.timeout
        self._res.timeout = 1000
        try:
            for _ in range(max_lines):
                line = self._res.read().strip()
                if "RIGOL" in line.upper():
                    self.idn_string = line
                    return
        finally:
            self._res.timeout = old
        raise ConnectionError(f"{self.name}: no *IDN? reply among {max_lines} stale ones")

    def on_disconnect(self) -> None:
        self._wav_state = None

    _wav_state = None

    def _query_many(self, *cmds: str) -> list[str]:
        """Several queries in one round trip; the scope answers 'a;b;c'."""
        parts = self._query(";".join(cmds)).split(";")
        if len(parts) != len(cmds):     # another query's reply: the stream is out of step, so reconnect
            raise ConnectionError(f"reply out of step: expected {len(cmds)} replies to {cmds}, got {parts}")
        return [p.strip() for p in parts]

    # ------------------------------------------------------------------ settings
    @expose
    def get_timebase(self) -> dict:
        """Horizontal scale (s/div), offset (s) and mode."""
        scale, offset, mode = self._query_many(":TIM:MAIN:SCAL?", ":TIM:MAIN:OFFS?", ":TIM:MODE?")
        return {"scale": float(scale), "offset": float(offset), "mode": mode}

    @expose
    def set_timebase(self, scale: float | None = None, offset: float | None = None) -> dict:
        """Set horizontal scale (s/div) and/or offset (s). Returns the resulting timebase."""
        cmds = []
        if scale is not None:
            cmds.append(f":TIM:MAIN:SCAL {float(scale):.6E}")
        if offset is not None:
            cmds.append(f":TIM:MAIN:OFFS {float(offset):.6E}")
        if cmds:
            self._write(";".join(cmds))
        return self.get_timebase()

    @expose
    def get_channel(self, channel: int = 1) -> dict:
        """Display state, V/div, offset (V), coupling, probe ratio and bandwidth limit of one channel."""
        c = _ch(channel)
        disp, scale, offs, coup, probe, bwl = self._query_many(
            f":CHAN{c}:DISP?", f":CHAN{c}:SCAL?", f":CHAN{c}:OFFS?", f":CHAN{c}:COUP?",
            f":CHAN{c}:PROB?", f":CHAN{c}:BWL?")
        return {"channel": c, "display": disp == "1", "scale": float(scale), "offset": float(offs),
                "coupling": coup, "probe": float(probe), "bwlimit": bwl}

    @expose
    def set_channel(self, channel: int = 1, display: bool | None = None, scale: float | None = None,
                    offset: float | None = None, coupling: str | None = None, probe: float | None = None,
                    bwlimit: str | None = None) -> dict:
        """Change any of: display (bool), scale (V/div), offset (V), coupling (DC/AC/GND),
        probe ratio, bwlimit (20M/OFF). Returns the resulting channel settings."""
        c = _ch(channel)
        cmds = []
        if display is not None:
            cmds.append(f":CHAN{c}:DISP {'ON' if display else 'OFF'}")
        if probe is not None:  # before scale: the probe ratio rescales V/div
            cmds.append(f":CHAN{c}:PROB {probe:g}")
        if scale is not None:
            cmds.append(f":CHAN{c}:SCAL {float(scale):.6E}")
        if offset is not None:
            cmds.append(f":CHAN{c}:OFFS {float(offset):.6E}")
        if coupling is not None:
            cmds.append(f":CHAN{c}:COUP {coupling.upper()}")
        if bwlimit is not None:
            cmds.append(f":CHAN{c}:BWL {bwlimit.upper()}")
        if cmds:
            self._write(";".join(cmds))
        return self.get_channel(c)

    @expose
    def get_acquisition(self) -> dict:
        """Sample rate (Sa/s), memory depth (points), acquisition type and average count."""
        srate, mdep, typ, avg = self._query_many(":ACQ:SRAT?", ":ACQ:MDEP?", ":ACQ:TYPE?", ":ACQ:AVER?")
        try:
            mdep_v: float | str = int(float(mdep))
        except ValueError:
            mdep_v = mdep
        return {"sample_rate": float(srate), "memory_depth": mdep_v, "type": typ, "averages": int(float(avg))}

    @expose
    def set_acquisition(self, memory_depth: str | int | None = None, type: str | None = None,
                        averages: int | None = None) -> dict:
        """Set memory depth (e.g. '10k', '1M', 10000), type (NORMal/PEAK/AVERages/ULTRa) and/or averages."""
        cmds = []
        if memory_depth is not None:
            cmds.append(f":ACQ:MDEP {memory_depth}")
        if type is not None:
            cmds.append(f":ACQ:TYPE {type}")
        if averages is not None:
            cmds.append(f":ACQ:AVER {int(averages)}")
        if cmds:
            self._write(";".join(cmds))
        return self.get_acquisition()

    @expose
    def get_trigger(self) -> dict:
        """Trigger status (TD/WAIT/RUN/AUTO/STOP), sweep, mode, and edge source/level/slope."""
        status, sweep, mode, src, lev, slope = self._query_many(
            ":TRIG:STAT?", ":TRIG:SWE?", ":TRIG:MODE?", ":TRIG:EDGE:SOUR?", ":TRIG:EDGE:LEV?", ":TRIG:EDGE:SLOP?")
        return {"status": status, "sweep": sweep, "mode": mode, "edge_source": src,
                "edge_level": float(lev), "edge_slope": slope}

    @expose
    def set_trigger(self, sweep: str | None = None, source: str | int | None = None,
                    level: float | None = None, slope: str | None = None) -> dict:
        """Set sweep (AUTO/NORMal/SINGle) and edge source (1-4 or 'CHAN1'), level (V), slope (POS/NEG/RFALl)."""
        cmds = []
        if sweep is not None:
            cmds.append(f":TRIG:SWE {sweep}")
        if source is not None:
            src = f"CHAN{_ch(source)}" if str(source).isdigit() else str(source)
            cmds.append(f":TRIG:EDGE:SOUR {src}")
        if level is not None:
            cmds.append(f":TRIG:EDGE:LEV {float(level):.6E}")
        if slope is not None:
            cmds.append(f":TRIG:EDGE:SLOP {slope}")
        if cmds:
            self._write(";".join(cmds))
        return self.get_trigger()

    @expose
    def get_settings(self) -> dict:
        """Snapshot of timebase, acquisition, trigger and all channels (useful as measurement metadata)."""
        return {"identity": self.identify(), "timebase": self.get_timebase(),
                "acquisition": self.get_acquisition(), "trigger": self.get_trigger(),
                "channels": {str(c): self.get_channel(c) for c in CHANNELS}}

    # ------------------------------------------------------------------ run control
    @expose
    def run(self) -> None:
        """Start continuous acquisition."""
        self._write(":RUN")

    @expose
    def stop(self) -> None:
        """Stop acquisition (required before reading memory waveforms)."""
        self._write(":STOP")

    @expose
    def single(self) -> None:
        """Arm a single acquisition."""
        self._write(":SING")

    @expose
    def force_trigger(self) -> None:
        """Force a trigger event."""
        self._write(":TFOR")

    @expose
    def acquire_single(self, timeout_s: float = 10.0, force_after_s: float | None = None) -> bool:
        """Arm single, wait until the scope has triggered and stopped. Optionally force a
        trigger after force_after_s. Returns True if it stopped within timeout_s.
        Blocks other callers of this instrument while waiting."""
        self._write(":SING")
        t_start = time.monotonic()
        forced = False
        time.sleep(0.1)
        while time.monotonic() - t_start < timeout_s:
            if self._query(":TRIG:STAT?") == "STOP":
                return True
            if force_after_s is not None and not forced and time.monotonic() - t_start > force_after_s:
                self._write(":TFOR")
                forced = True
            time.sleep(0.05)
        return False

    # ------------------------------------------------------------------ measurements
    @expose
    def measure(self, item: str, channel: int = 1) -> float:
        """One automatic measurement, e.g. measure('VPP', 1). Items include VMAX VMIN VPP VTOP VBASe
        VAMP VAVG VRMS OVERshoot PREShoot PERiod FREQuency RTIMe FTIMe PWIDth NWIDth PDUTy NDUTy.
        Returns NaN (JSON null) when the scope has no valid value.
        Side effect: the scope adds a queried item to its on-screen measurement panel."""
        return _float_or_nan(self._query(f":MEAS:ITEM? {item},CHAN{_ch(channel)}"))

    @expose
    def measure_many(self, items: list[str], channel: int = 1) -> dict:
        """Several measurements of one channel: {item: value}.
        (Sent one by one: firmware 00.01.05 answers a ';'-joined batch of :MEAS:ITEM? queries
        with the LAST item's value repeated.)"""
        c = _ch(channel)
        return {it: _float_or_nan(self._query(f":MEAS:ITEM? {it},CHAN{c}")) for it in items}

    # ------------------------------------------------------------------ waveforms
    def _set_wav(self, channel: int, mode: str, fmt: str = "WORD") -> None:
        state = (channel, mode, fmt)
        if self._wav_state != state:
            self._write(f":WAV:SOUR CHAN{channel};:WAV:MODE {mode};:WAV:FORM {fmt}")
            self._wav_state = state

    def _preamble(self) -> dict:
        p = self._query(":WAV:PRE?").split(",")
        if len(p) != 10:
            raise InstrumentError(f"unexpected preamble {p}")
        return {"format": int(p[0]), "type": int(p[1]), "points": int(p[2]), "count": int(p[3]),
                "xincrement": float(p[4]), "xorigin": float(p[5]), "xreference": float(p[6]),
                "yincrement": float(p[7]), "yorigin": float(p[8]), "yreference": float(p[9])}

    def _read_codes(self) -> np.ndarray:
        self._write(":WAV:DATA?")
        return np.frombuffer(self._read_block(), dtype="<u2")

    @expose
    def get_waveform(self, channel: int = 1, source: str = "screen", chunk_points: int | None = None) -> Waveform:
        """Read one channel. source='screen': the displayed trace (<=1000 points, works while running).
        source='memory': the full acquisition memory; the scope must be stopped (stop()/acquire_single()).
        chunk_points: points per transfer for memory reads (default 1,000,000)."""
        c = _ch(channel)
        chunk = int(chunk_points or self.memory_chunk_points)
        if source not in _SOURCES:
            raise ValueError(f"source must be one of {list(_SOURCES)}")
        mode = _SOURCES[source]
        if mode == "RAW":
            status = self._query(":TRIG:STAT?")
            if status != "STOP":
                raise InstrumentError(f"memory read needs a stopped scope (trigger status is {status}); "
                                      "call stop() or acquire_single() first")
        self._set_wav(c, mode)
        ts = time.time()
        if mode == "NORM":
            old = self._res.timeout
            self._res.timeout = int(self.screen_timeout_s * 1000)   # see screen_timeout_s
            try:
                pre = self._preamble()
                codes = self._read_codes()
            finally:
                self._res.timeout = old
        else:
            self._write(":WAV:STAR 1")
            pre = self._preamble()
            total = pre["points"]
            chunks, start = [], 1
            while start <= total:
                stop = min(start + chunk - 1, total)
                self._write(f":WAV:STOP {stop};:WAV:STAR {start}")  # STOP first: STAR may not exceed STOP
                chunks.append(self._read_codes())
                start = stop + 1
            codes = np.concatenate(chunks) if chunks else np.empty(0, "<u2")
            if len(codes) != total:
                raise InstrumentError(f"read {len(codes)} points, preamble said {total}")
        volts = ((codes.astype(np.float64) - pre["yorigin"] - pre["yreference"]) * pre["yincrement"]).astype(np.float32)
        return Waveform(channel=f"CH{c}", volts=volts, t0=pre["xorigin"] - pre["xreference"] * pre["xincrement"],
                        dt=pre["xincrement"], instrument=self.name, mode=source, timestamp=ts,
                        meta={"preamble": pre, "clipped": _clipped(codes, 0, 65535)})

    @expose
    def get_waveforms(self, channels: list[int] | None = None, source: str = "screen") -> dict:
        """Read several channels (default: all displayed). With source='screen' on a running scope
        each channel comes from a different acquisition; stop first if they must be simultaneous."""
        if channels is None:
            disp = self._query_many(*[f":CHAN{c}:DISP?" for c in CHANNELS])
            channels = [c for c, d in zip(CHANNELS, disp, strict=True) if d == "1"]
        return {f"CH{_ch(c)}": self.get_waveform(c, source) for c in channels}

    # ------------------------------------------------------------------ the common interface (scopes.common)
    screen = {"h_divs": 10, "v_divs": 8}

    def _part(self, part: str, raw: dict | None = None) -> dict:
        """One section in the common words: read now, or made from `raw`, the read-back that a
        vendor set_* method already returned (so that configure() does not read it twice)."""
        if part == "timebase":
            tb = raw or self.get_timebase()
            return {"timebase": {"scale": tb["scale"], "position": tb["offset"]}}
        if part == "acquisition":
            a = raw or self.get_acquisition()
            return {"acquisition": {"sample_rate": a["sample_rate"], "memory_depth": a["memory_depth"],
                                    "type": common.norm_acq_type(a["type"]), "averages": a["averages"]}}
        if part == "trigger":
            t = raw or self.get_trigger()
            try:
                slope = common.norm_slope(t["edge_slope"])
            except ValueError:
                slope = t["edge_slope"].lower()
            return {"trigger": {"type": t["mode"].lower(), "source": common.norm_source(t["edge_source"]),
                                "level": t["edge_level"], "slope": slope, "sweep": common.norm_sweep(t["sweep"]),
                                "status": common.norm_status(t["status"])}}
        if part in ("ch1", "ch2", "ch3", "ch4"):
            ch = raw or self.get_channel(int(part[2]))
            return {"channels": {part[2]: {"display": ch["display"], "scale": ch["scale"], "offset": ch["offset"],
                                           "coupling": common.norm_coupling(ch["coupling"]), "probe": ch["probe"],
                                           "bwlimit": str(ch["bwlimit"]).upper() != "OFF"}}}
        raise ValueError(f"part must be one of {common.PARTS}, got {part!r}")

    @expose
    def settings(self, part: str | None = None) -> dict:
        """All settings in the common vocabulary (scopes.common), or one section: part = "timebase",
        "acquisition", "trigger" or "ch1".."ch4".  The full read takes about 0.8 s on a DHO814."""
        if part is not None:
            return self._part(part)
        out = {"screen": dict(self.screen)}
        for p in common.PARTS:
            out = common.merge(out, self._part(p))
        return out

    @expose
    def configure(self, **settings) -> dict:
        """Change settings named as in scopes.common.FLAT_KEYS (ch1_scale=0.1, timebase_position=0,
        trigger_level=0.5, ...).  Returns the sections it changed, read back from the scope: it
        rounds and clamps without an error."""
        channels, timebase, trigger = common.split_flat(settings)
        out: dict = {}
        for c, kw in sorted(channels.items()):
            if "coupling" in kw:
                kw["coupling"] = common.norm_coupling(kw["coupling"])
            if "bwlimit" in kw:
                kw["bwlimit"] = "20M" if kw["bwlimit"] else "OFF"
            # before the trigger: the level's limits follow the source's scale
            out = common.merge(out, self._part(f"ch{c}", self.set_channel(c, **kw)))
        if timebase:
            tb = self.set_timebase(scale=timebase.get("scale"), offset=timebase.get("position"))
            out = common.merge(out, self._part("timebase", tb))
            out = common.merge(out, self._part("acquisition"))   # the sample rate follows the timebase
        if trigger:
            sweep, slope, source = trigger.get("sweep"), trigger.get("slope"), trigger.get("source")
            if source is not None:
                source = common.norm_source(source)
                c = common.source_channel(source)
                source = f"CHAN{c}" if c else source
            t = self.set_trigger(
                sweep={"auto": "AUTO", "normal": "NORM", "single": "SING"}[common.norm_sweep(sweep)] if sweep else None,
                source=source, level=trigger.get("level"),
                slope={"rise": "POS", "fall": "NEG", "either": "RFAL"}[common.norm_slope(slope)] if slope else None)
            out = common.merge(out, self._part("trigger", t))
        return out

    @expose
    def set_running(self, state: str) -> None:
        """"run", "stop" or "single"."""
        {"run": self.run, "stop": self.stop, "single": self.single}[state]()

    @expose
    def trigger_status(self) -> str:
        """The acquisition status in the common words: stopped, waiting, triggered, auto, running."""
        return common.norm_status(self._query(":TRIG:STAT?"))

    # ------------------------------------------------------------------ misc
    @expose
    def screenshot(self, fmt: str = "PNG") -> bytes:
        """Screen image bytes (PNG, BMP or JPG)."""
        fmt = fmt.upper()
        if fmt not in ("PNG", "BMP", "JPG"):
            raise ValueError("fmt must be PNG, BMP or JPG")
        self._write(f":DISP:DATA? {fmt}")
        return self._read_block()

    @expose
    def get_errors(self) -> list[str]:
        """Drain the instrument error queue (empty list = no errors)."""
        errs = []
        for _ in range(50):
            e = self._query(":SYST:ERR?")
            if e.startswith(("0,", "+0,")):
                break
            errs.append(e)
        return errs
