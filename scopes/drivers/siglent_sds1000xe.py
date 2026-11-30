"""Siglent SDS1000X-E series (SDS1104X-E, SDS1204X-E, SDS1202X-E, ...).

These scopes use Siglent's *legacy* command set (TDIV?, C1:VDIV?, C1:WF? DAT2);
the newer ':TIMebase:SCALe'-style commands time out on them (checked on an
SDS1104X-E with firmware 8.3.6.1.37R10).

IMPORTANT: the LAN stack accepts only ONE client. A second simultaneous
connection can make it refuse all remote control until power-cycled. Run all
access through the insthub server and close other tools (EasyScopeX, scripts) first.

The scope can also emit stray bytes after a binary reply: normally a newline or
two, but after reading an empty waveform memory a duplicate header plus stale
output-buffer contents. So every binary read ends with a resync (send *IDN? and
discard everything before its reply), and with CHDR SHORT (the default) every
reply's echo header is checked against the query; a mismatch triggers a resync
and one retry instead of returning a stale value.

Formulas (SDS1000X-E programming guide):
    volts  = code * (VDIV / 25) - OFST            (code = signed 8-bit)
    time_i = -(TDIV * 14 / 2) - TRDL + (FP + i*SP) / SARA

The common interface (scopes.common): the screen centre is at t = -TRDL, so the
common `timebase.position` is -TRDL.  TRMD is both the trigger sweep (AUTO/NORM/
SINGLE) and the run state (STOP), so a stopped scope does not say which sweep it
will run in: the driver remembers the last one it saw or was asked for, and
configure(trigger_sweep=...) on a stopped scope only remembers it (sending TRMD
would start the scope).
"""
from __future__ import annotations

import logging
import struct
import time

import numpy as np

from .. import common
from ..base import Instrument, InstrumentError, expose, parse_number, reply_value
from ..waveform import Waveform

log = logging.getLogger("scopes")

CHANNELS = (1, 2, 3, 4)
HORIZONTAL_DIVS = 14
CODES_PER_DIV = 25.0
_COUPLING_TO_SCOPE = {"DC": "D1M", "AC": "A1M", "GND": "GND"}
_COUPLING_FROM_SCOPE = {"D1M": "DC", "A1M": "AC", "GND": "GND", "D50": "DC50", "A50": "AC50"}


def _ch(channel) -> int:
    c = int(channel)
    if c not in CHANNELS:
        raise ValueError(f"channel must be one of {CHANNELS}, got {channel!r}")
    return c


class SiglentSDS1000XE(Instrument):
    driver_name = "Siglent SDS1000X-E (legacy SCPI)"
    default_timeout_s = 15.0
    family = "siglent"          # which channel colours and conventions (scopes_gui)
    min_reconnect_interval_s = 2.0  # be gentle with the fragile LAN stack

    _chdr: str | None = None  # reply header mode (SHORT/LONG/OFF); None = not read yet

    def on_connect(self) -> None:
        if "SDS" not in (self.idn_string or "").upper():
            log.warning("%s: %r does not look like a Siglent SDS scope", self.name, self.idn_string)
        self._res.encoding = "latin-1"  # stale binary bytes must not break text decoding
        self._chdr = None
        self._resync()  # stale output can survive from an earlier connection

    def on_raw_command(self, command: str) -> None:
        super().on_raw_command(command)
        if "CHDR" in command.upper():
            self._chdr = None

    # ---- staying in step with the reply stream ----------------------------------------
    # The scope can put stale bytes in front of a reply: whole old lines, or a fragment with
    # no newline glued to the start of the next reply ('F,C4,OFFSAST ReadyTDIV 5.00E-01S' +
    # 'CHDR SHORT'). *IDN? replies bypass this, so resync uses ordinary queries.

    def _ask_until(self, cmd: str, matches, max_lines: int = 64) -> str:
        """Send cmd, read lines until one satisfies matches(line); anything before it is stale."""
        self._write(cmd)
        for _ in range(max_lines):
            line = self._res.read_raw().decode("latin-1").strip()
            if matches(line):
                return line
        self._drop()
        raise InstrumentError(f"no reply to {cmd!r} after {max_lines} lines; the connection was reset")

    @staticmethod
    def _echo_of(line: str) -> str:
        """Header word of a reply, even with stale bytes glued in front ('...ReadySARA 1.00E+04Sa/s')."""
        toks = line.upper().split(" ")
        return toks[-2] if len(toks) >= 2 else ""

    @staticmethod
    def _is_chdr_reply(line: str) -> bool:
        toks = line.upper().split(" ")
        return toks[-1] in ("SHORT", "LONG", "OFF") and (
            len(toks) == 1 or toks[-2].endswith(("CHDR", "COMM_HEADER")))

    def _header_mode(self) -> str:
        """CHDR setting (SHORT/LONG/OFF), read once per connection and after a raw CHDR command."""
        if self._chdr is None:
            self._chdr = self._ask_until("CHDR?", self._is_chdr_reply).upper().split(" ")[-1]
        return self._chdr

    def _resync(self) -> None:
        if self._header_mode() != "SHORT":  # no echo headers to align on; the *IDN? reply is recognizable
            parts = (self.idn_string or "").split(",")
            marker = parts[2].strip() if len(parts) > 3 else "Siglent"  # serial number
            self._ask_until("*IDN?", lambda line: marker in line)
            return
        # The reply ends with the echo ('...SARA 1.00E+04Sa/s'). If a stale copy of that line stops
        # the first probe early, the second probe reads past the leftover; header checks in _val
        # catch anything that still slips through.
        for header in ("SARA", "TDIV"):
            self._ask_until(f"{header}?", lambda line, h=header: self._echo_of(line).endswith(h))

    def _header_ok(self, cmd: str, reply: str) -> bool:
        """With CHDR SHORT (the default) a reply echoes its query ('C1:VDIV?' -> 'C1:VDIV 5.00E+00V')."""
        if self._header_mode() != "SHORT":
            return True
        return reply.split(" ", 1)[0].upper() == cmd.split("?", 1)[0].strip().upper()

    def _val(self, cmd: str) -> str:
        """Query and strip the echo header ('C1:TRA ON' -> 'ON'). A reply whose header does not
        match the query is a stale one: resync and ask once more."""
        reply = self._query(cmd)
        if not self._header_ok(cmd, reply):
            log.warning("%s: reply %r does not match %r; resynchronizing", self.name, reply[:60], cmd)
            self._resync()
            reply = self._query(cmd)
            if not self._header_ok(cmd, reply):
                raise InstrumentError(f"reply {reply[:60]!r} does not match query {cmd!r}")
        return reply_value(reply).strip()

    def _num(self, cmd: str) -> float:
        return parse_number(self._val(cmd))

    def _read_block_tail(self) -> None:
        self._resync()

    # ------------------------------------------------------------------ settings
    @expose
    def get_timebase(self) -> dict:
        """Horizontal scale (s/div) and trigger delay (s)."""
        return {"scale": self._num("TDIV?"), "delay": self._num("TRDL?")}

    @expose
    def set_timebase(self, scale: float | None = None, delay: float | None = None) -> dict:
        """Set horizontal scale (s/div) and/or trigger delay (s). Returns the resulting timebase."""
        if scale is not None:
            self._write(f"TDIV {float(scale):.2E}S")
        if delay is not None:
            self._write(f"TRDL {float(delay):.2E}S")
        return self.get_timebase()

    def _bwl(self) -> dict:
        items = self._val("BWL?").split(",")  # 'C1,OFF,C2,OFF,...'
        return {items[i].strip(): items[i + 1].strip() for i in range(0, len(items) - 1, 2)}

    @expose
    def get_channel(self, channel: int = 1) -> dict:
        """Display state, V/div, offset (V), coupling, probe ratio and bandwidth limit of one channel."""
        c = _ch(channel)
        cpl = self._val(f"C{c}:CPL?")
        return {"channel": c, "display": self._val(f"C{c}:TRA?") == "ON", "scale": self._num(f"C{c}:VDIV?"),
                "offset": self._num(f"C{c}:OFST?"), "coupling": _COUPLING_FROM_SCOPE.get(cpl, cpl),
                "probe": self._num(f"C{c}:ATTN?"), "bwlimit": self._bwl().get(f"C{c}", "?")}

    @expose
    def set_channel(self, channel: int = 1, display: bool | None = None, scale: float | None = None,
                    offset: float | None = None, coupling: str | None = None, probe: float | None = None,
                    bwlimit: bool | None = None) -> dict:
        """Change any of: display (bool), scale (V/div), offset (V), coupling (DC/AC/GND),
        probe ratio, bwlimit (bool, 20 MHz). Returns the resulting channel settings."""
        c = _ch(channel)
        if display is not None:
            self._write(f"C{c}:TRA {'ON' if display else 'OFF'}")
        if probe is not None:
            self._write(f"C{c}:ATTN {probe:g}")
        if scale is not None:
            self._write(f"C{c}:VDIV {float(scale):.2E}V")
        if offset is not None:
            self._write(f"C{c}:OFST {float(offset):.2E}V")
        if coupling is not None:
            self._write(f"C{c}:CPL {_COUPLING_TO_SCOPE.get(coupling.upper(), coupling.upper())}")
        if bwlimit is not None:
            self._write(f"BWL C{c},{'ON' if bwlimit else 'OFF'}")
        return self.get_channel(c)

    @expose
    def get_acquisition(self) -> dict:
        """Sample rate (Sa/s), points in memory (channel 1), memory size setting, acquire mode, averages."""
        return {"sample_rate": self._num("SARA?"), "points": int(self._num("SANU? C1")),
                "memory_size": self._val("MSIZ?"), "acquire_way": self._val("ACQW?"),
                "averages": self._val("AVGA?")}

    def _trigger_source(self) -> str:
        sel = self._val("TRSE?").split(",")  # 'EDGE,SR,C1,HT,OFF'
        return sel[sel.index("SR") + 1] if "SR" in sel else "C1"

    @expose
    def get_trigger(self) -> dict:
        """Trigger mode (AUTO/NORM/SINGLE/STOP), sample status, type, source, level (V), slope, coupling."""
        sel = self._val("TRSE?").split(",")
        src = sel[sel.index("SR") + 1] if "SR" in sel else "C1"
        return {"mode": self._val("TRMD?"), "status": self._val("SAST?"), "type": sel[0], "source": src,
                "level": self._num(f"{src}:TRLV?"), "slope": self._val(f"{src}:TRSL?"),
                "coupling": self._val(f"{src}:TRCP?")}

    @expose
    def set_trigger(self, mode: str | None = None, source: str | int | None = None,
                    level: float | None = None, slope: str | None = None) -> dict:
        """Set mode (AUTO/NORM/SINGLE/STOP), edge source (1-4 or 'C1'/'EX'), level (V), slope (POS/NEG/WINDOW)."""
        if source is not None:
            src = f"C{_ch(source)}" if str(source).isdigit() else str(source).upper()
            self._write(f"TRSE EDGE,SR,{src},HT,OFF")
        src = self._trigger_source()
        if level is not None:
            self._write(f"{src}:TRLV {float(level):.2E}V")
        if slope is not None:
            self._write(f"{src}:TRSL {slope.upper()}")
        if mode is not None:
            self._write(f"TRMD {mode.upper()}")
        return self.get_trigger()

    @expose
    def get_settings(self) -> dict:
        """Snapshot of timebase, acquisition, trigger and all channels (useful as measurement metadata)."""
        return {"identity": self.identify(), "timebase": self.get_timebase(),
                "acquisition": self.get_acquisition(), "trigger": self.get_trigger(),
                "channels": {str(c): self.get_channel(c) for c in CHANNELS}}

    # ------------------------------------------------------------------ run control
    @expose
    def run(self, mode: str = "AUTO") -> None:
        """Start continuous acquisition (trigger mode AUTO or NORM)."""
        self._write(f"TRMD {mode.upper()}")

    @expose
    def stop(self) -> None:
        """Stop acquisition."""
        self._write("STOP")

    @expose
    def single(self) -> None:
        """Arm a single acquisition."""
        self._write("TRMD SINGLE")

    @expose
    def force_trigger(self) -> None:
        """Force a trigger event."""
        self._write("FRTR")

    @expose
    def acquire_single(self, timeout_s: float = 10.0, force_after_s: float | None = None) -> bool:
        """Arm single and wait until the acquisition has completed (status 'Stop').
        Optionally force a trigger after force_after_s. Returns True on success.
        Blocks other callers of this instrument while waiting."""
        self._write("TRMD SINGLE")
        t_start = time.monotonic()
        forced = False
        time.sleep(0.1)
        while time.monotonic() - t_start < timeout_s:
            if self._val("SAST?").upper() == "STOP":
                return True
            if force_after_s is not None and not forced and time.monotonic() - t_start > force_after_s:
                self._write("FRTR")
                forced = True
            time.sleep(0.05)
        return False

    # ------------------------------------------------------------------ measurements
    @expose
    def measure(self, item: str, channel: int = 1) -> float:
        """One automatic measurement, e.g. measure('PKPK', 1). Items include PKPK MAX MIN AMPL TOP BASE
        MEAN CMEAN RMS CRMS FREQ PER RISE FALL WID NWID DUTY NDUTY OVSN OVSP.
        Returns NaN (JSON null) when the scope shows '****'."""
        reply = self._val(f"C{_ch(channel)}:PAVA? {item.upper()}")  # 'PKPK,1.23E+00V'
        value = reply.split(",", 1)[-1]
        try:
            return parse_number(value)
        except InstrumentError:
            return float("nan")

    @expose
    def measure_many(self, items: list[str], channel: int = 1) -> dict:
        """Several measurements of one channel: {item: value}."""
        return {it: self.measure(it, channel) for it in items}

    # ------------------------------------------------------------------ waveforms
    @expose
    def get_waveform(self, channel: int = 1) -> Waveform:
        """Read one channel's full acquisition memory (all points, as set by WFSU).
        Works while running (returns the latest acquisition)."""
        c = _ch(channel)
        if self._val(f"C{c}:TRA?") != "ON":
            raise InstrumentError(f"C{c} is not displayed; the scope only returns displayed channels "
                                  f"(set_channel({c}, display=True))")
        vdiv, ofst = self._num(f"C{c}:VDIV?"), self._num(f"C{c}:OFST?")
        tdiv, trdl, sara = self._num("TDIV?"), self._num("TRDL?"), self._num("SARA?")
        if sara <= 0:
            raise InstrumentError(f"scope reports sample rate {sara}")
        wfsu = self._val("WFSU?").split(",")  # 'SP,1,NP,0,FP,0'
        sp = int(wfsu[wfsu.index("SP") + 1]) if "SP" in wfsu else 1
        fp = int(wfsu[wfsu.index("FP") + 1]) if "FP" in wfsu else 0
        sp = max(sp, 1)
        ts = time.time()
        self._write(f"C{c}:WF? DAT2")
        codes = np.frombuffer(self._read_block(), dtype=np.int8)
        if codes.size == 0:
            raise InstrumentError(f"C{c} memory is empty: nothing acquired since power-on or the last settings "
                                  f"change (trigger status {self._val('SAST?')!r}). Wait for a trigger, or use "
                                  f"run('AUTO') / force_trigger(), then read again")
        volts = (codes.astype(np.float32) * np.float32(vdiv / CODES_PER_DIV) - np.float32(ofst)).astype(np.float32)
        t0 = -(tdiv * HORIZONTAL_DIVS / 2) - trdl + fp / sara
        high, low = bool(codes.max() >= 127), bool(codes.min() <= -128)
        return Waveform(channel=f"C{c}", volts=volts, t0=t0, dt=sp / sara, instrument=self.name,
                        mode="memory", timestamp=ts,
                        meta={"vdiv": vdiv, "offset": ofst, "tdiv": tdiv, "trdl": trdl, "sample_rate": sara,
                              "wfsu": {"sparsing": sp, "first_point": fp},
                              # the same, in the common words (scopes.common), read with this trace
                              "scale": vdiv, "h_scale": tdiv, "h_position": -trdl,
                              "clipped": "both" if high and low else "high" if high else "low" if low else None})

    @expose
    def get_waveforms(self, channels: list[int] | None = None) -> dict:
        """Read several channels (default: all displayed). On a running scope each channel may come
        from a different acquisition; stop() or acquire_single() first if they must match."""
        if channels is None:
            channels = [c for c in CHANNELS if self._val(f"C{c}:TRA?") == "ON"]
        return {f"C{_ch(c)}": self.get_waveform(c) for c in channels}

    # ------------------------------------------------------------------ the common interface (scopes.common)
    screen = {"h_divs": HORIZONTAL_DIVS, "v_divs": 8}
    _last_sweep: str | None = None     # TRMD of the last run (a stopped scope does not say)

    def _part(self, part: str, raw: dict | None = None) -> dict:
        """One section in the common words: read now, or made from `raw`, the read-back that a
        vendor set_* method already returned (so that configure() does not read it twice)."""
        if part == "timebase":
            tb = raw or self.get_timebase()
            return {"timebase": {"scale": tb["scale"], "position": -tb["delay"]}}
        if part == "acquisition":
            a = raw or self.get_acquisition()
            try:
                averages = int(parse_number(a["averages"]))
            except InstrumentError:
                averages = None
            return {"acquisition": {"sample_rate": a["sample_rate"], "memory_depth": a["points"],
                                    "type": common.norm_acq_type(a["acquire_way"]), "averages": averages}}
        if part == "trigger":
            t = raw or self.get_trigger()
            sweep = common.norm_sweep(t["mode"]) if t["mode"].upper() != "STOP" else None
            if sweep is not None:
                self._last_sweep = sweep
            try:
                slope = common.norm_slope(t["slope"])
            except ValueError:
                slope = t["slope"].lower()
            return {"trigger": {"type": t["type"].lower(), "source": common.norm_source(t["source"]),
                                "level": t["level"], "slope": slope, "sweep": sweep or self._last_sweep,
                                "status": common.norm_status(t["status"]), "coupling": t["coupling"]}}
        if part in ("ch1", "ch2", "ch3", "ch4"):
            ch = raw or self.get_channel(int(part[2]))
            return {"channels": {part[2]: {"display": ch["display"], "scale": ch["scale"], "offset": ch["offset"],
                                           "coupling": ch["coupling"], "probe": ch["probe"],
                                           "bwlimit": str(ch["bwlimit"]).upper() == "ON"}}}
        raise ValueError(f"part must be one of {common.PARTS}, got {part!r}")

    @expose
    def settings(self, part: str | None = None) -> dict:
        """All settings in the common vocabulary (scopes.common), or one section: part = "timebase",
        "acquisition", "trigger" or "ch1".."ch4".  The full read takes about 0.1 s."""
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
        rounds and clamps without an error.  trigger_sweep on a stopped scope is remembered for
        the next run() instead of sent, because sending it would start the scope."""
        channels, timebase, trigger = common.split_flat(settings)
        out: dict = {}
        for c, kw in sorted(channels.items()):
            if "coupling" in kw:
                kw["coupling"] = common.norm_coupling(kw["coupling"])
            out = common.merge(out, self._part(f"ch{c}", self.set_channel(c, **kw)))
        if timebase:
            pos = timebase.get("position")
            tb = self.set_timebase(scale=timebase.get("scale"), delay=None if pos is None else -pos)
            out = common.merge(out, self._part("timebase", tb))
            out = common.merge(out, self._part("acquisition"))   # the sample rate follows the timebase
        if trigger:
            mode = None
            if trigger.get("sweep") is not None:
                sweep = common.norm_sweep(trigger["sweep"])
                self._last_sweep = sweep
                if self._val("TRMD?").upper() != "STOP":
                    mode = {"auto": "AUTO", "normal": "NORM", "single": "SINGLE"}[sweep]
            slope = trigger.get("slope")
            if slope is not None:
                slope = common.norm_slope(slope)
                if slope == "either":
                    raise ValueError("the SDS1000X-E edge trigger has slopes rise, fall and window, not either")
                slope = {"rise": "POS", "fall": "NEG", "window": "WINDOW"}[slope]
            source = trigger.get("source")
            if source is not None:
                source = common.norm_source(source)
                c = common.source_channel(source)
                source = c if c else {"EXT": "EX", "EXT5": "EX5"}.get(source, source)
            t = self.set_trigger(mode=mode, source=source, level=trigger.get("level"), slope=slope)
            out = common.merge(out, self._part("trigger", t))
        return out

    @expose
    def set_running(self, state: str) -> None:
        """"run", "stop" or "single".  "run" uses the last trigger sweep the driver saw (TRMD
        does not keep it while stopped), or AUTO if it never saw one."""
        if state == "run":
            self.run({"normal": "NORM", "single": "SINGLE"}.get(self._last_sweep or "auto", "AUTO"))
        elif state == "stop":
            self.stop()
        elif state == "single":
            self.single()
        else:
            raise ValueError(f"state must be one of {common.RUN_STATES}, got {state!r}")

    @expose
    def trigger_status(self) -> str:
        """The acquisition status in the common words: stopped, waiting, triggered, auto, running."""
        return common.norm_status(self._val("SAST?"))

    # ------------------------------------------------------------------ misc
    @expose
    def screenshot(self) -> bytes:
        """Screen image as BMP bytes (SCDP)."""
        self._resync()  # a raw query could have left a reply unread; the BMP must start the stream
        self._write("SCDP")
        head = self._res.read_bytes(6)
        if head[:2] != b"BM":
            self._resync()
            raise InstrumentError(f"unexpected screenshot header {head!r}")
        size = struct.unpack("<I", head[2:6])[0]
        data = head + self._res.read_bytes(size - 6)
        self._resync()
        return data

    @expose
    def get_errors(self) -> list[str]:
        """Command error register (CMR?); empty list when there is no error."""
        cmr = self._val("CMR?")
        return [] if parse_number(cmr) == 0 else [f"CMR {cmr}"]
