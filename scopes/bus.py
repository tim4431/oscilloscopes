"""The scopes as insthub devices.  The server is defined in instruments.toml:

    .venv/bin/insthub serve instruments.toml                          # foreground; Ctrl-C to stop
    .venv/bin/insthub service install instruments.toml --name scopes  # or keep it running in the background

Every @expose method of a driver becomes a command of the same name, with the
same arguments and results (get_waveform, measure, screenshot, ...).  On top of
those, every scope has the same commands in the common vocabulary of
scopes.common, whatever its make, so one GUI (python -m scopes_gui), and any
script, drives every model:

    settings(part=None)       the settings, read from the scope (all, or one section)
    configure(**settings)     ch1_scale=0.1, timebase_position=0, trigger_level=0.5, ...;
                              returns the settings read back (the scope rounds and clamps)
    run(sweep=None), stop(), single(), force_trigger()
    live(on, interval)        publish the traces of the displayed channels that somebody
                              subscribed to, on the streams "ch1".."ch4"

Each trace frame carries the settings it was taken with (scale, offset, coupling,
timebase, trigger, sample rate, clipped, status, ...), so a display or a file
labelled from the frame can never disagree with its data.  The stream "state"
has the settings, the trigger status, the live rate and the link status.

Settings while live.  A full settings read takes 0.84 s on the Rigol (21.6 ms per
query, however they are batched) and 0.09 s on the Siglent (measured 2026-11-25).  So the live loop reads
one section (timebase, acquisition, trigger or one channel) every
REFRESH_PERIOD_S, to catch front-panel changes within a few seconds, and
configure() reads back at once the sections it changed.

The Siglent accepts ONE LAN client; a second connection made it refuse all
remote control for more than an hour.  So `Scope.open()` refuses to connect
while another insthub server on this computer already has a scope at the same
address (for example the GUI hosting it while `insthub serve` starts), and while
the old HTTP version of this server (removed from this folder on 2026-11-24)
still answers on its port, in case a copy of it is still running.
"""
from __future__ import annotations

import inspect
import json
import os
import time
import urllib.request
from typing import Literal

import insthub

from . import common
from .base import LINK_ERRORS, InstrumentError
from .drivers import load_driver

#: Where the old HTTP version listened.
OLD_HUB = "http://127.0.0.1:8765"
#: Seconds between two section reads while live (one of common.PARTS each time).
REFRESH_PERIOD_S = 0.5
#: A stopped scope's traces do not change: read them again only this often (and after a change).
STOPPED_REREAD_S = 1.0

_CHANNEL_META = {"scale": {"unit": "V/div", "min": 0}, "offset": {"unit": "V"},
                 "coupling": {"choices": list(common.COUPLINGS)}}
CONFIGURE_META = {
    **{f"ch{c}_{k}": m for c in (1, 2, 3, 4) for k, m in _CHANNEL_META.items()},
    "timebase_scale": {"unit": "s/div", "min": 0}, "timebase_position": {"unit": "s"},
    "trigger_source": {"choices": ["CH1", "CH2", "CH3", "CH4", "EXT"]}, "trigger_level": {"unit": "V"},
    "trigger_slope": {"choices": [*common.SLOPES, "window"]}, "trigger_sweep": {"choices": list(common.SWEEPS)},
}
_CONFIGURE_TYPES = {"display": bool, "scale": float, "offset": float, "coupling": str, "bwlimit": bool}


def http_hub_instruments() -> list | None:
    """Names of the instruments held by a running old HTTP server, or None if
    none answers.  Reads its /health page only; no instrument is touched."""
    try:
        with urllib.request.urlopen(f"{OLD_HUB}/health", timeout=0.5) as reply:
            data = json.loads(reply.read())
    except Exception:  # nothing there, or something that is not the old server (e.g. an insthub TCP port)
        return None
    return list(data.get("instruments", [])) if isinstance(data, dict) and data.get("ok") else None


def other_holder(resource: str) -> str | None:
    """'device on server (pid N)' if another insthub server on this computer (another process)
    already has a device at this VISA address, else None.  A second connection to the Siglent
    locks its remote control for an hour, so a second server must not open it."""
    for srv in insthub.discover():
        if srv.get("pid") == os.getpid():
            continue
        for name in srv.get("devices", []):
            try:
                d = insthub.device(name, (srv.get("addresses") or [None])[0]).bus.with_timeout(1).describe()
            except Exception:
                continue
            if d.get("extension") == "scopes" and d.get("address") == resource:
                return f"'{name}' on the server '{srv.get('server')}' (pid {srv.get('pid')})"
    return None


def _configure_signature() -> inspect.Signature:
    params = [inspect.Parameter("self", inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    for key in common.FLAT_KEYS:
        if key.startswith("ch"):
            kind = _CONFIGURE_TYPES[key.split("_", 1)[1]]
        elif key in ("timebase_scale", "timebase_position", "trigger_level"):
            kind = float
        else:
            kind = str
        params.append(inspect.Parameter(key, inspect.Parameter.KEYWORD_ONLY, default=None,
                                        annotation=f"{kind.__name__} | None"))
    return inspect.Signature(params, return_annotation="dict")


class Scope(insthub.Wrapped):
    """One oscilloscope on the bus.  `model` is a key of scopes.drivers.DRIVERS
    ("rigol_dho800", "siglent_sds1000xe", "simulated", "scpi") or "package.module:Class"."""

    extension = "scopes"                           # what the GUI (scopes_gui) and insthub's window look for
    extension_version = "0.3"
    link_errors = LINK_ERRORS
    reconnect_interval = 1.0                       # at least 1 s between two connections to a scope
    dangerous = ("scpi_write", "scpi_query", "scpi_query_block")   # any SCPI string (*RST, calibration...)
    streams = {**{f"ch{c}": f"live trace of channel {c} (V); meta: t0, dt and the settings it was taken with "
                            "(scale, offset, coupling, h_scale, h_position, trigger_*, sample_rate, clipped, status)"
                  for c in (1, 2, 3, 4)},
               "state": "settings (scopes.common), trigger status, live rate, link status"}

    def __init__(self, name: str, model: str, resource: str = "simulator", **options):
        cls = load_driver(model)
        self.address = resource
        self.description = str(options.get("description", ""))
        self.simulated = bool(getattr(cls, "simulated", False))
        self.sim_model = None
        if self.simulated and hasattr(cls, "new_model") and "sim_model" not in options:
            self.sim_model = options["sim_model"] = cls.new_model(**options)   # outlives reconnects, like a scope
        super().__init__(cls, name, kwargs={"name": name, "resource": resource, **options},
                         include=cls.exposed_method_names(), close="disconnect")
        self._common = all(hasattr(cls, m) for m in ("settings", "configure", "set_running", "trigger_status"))
        self._settings: dict = {}
        self._read_t: dict[str, float] = {}       # when each section was last read
        self._rotation = 0
        self._next_part_t = 0.0
        self._cycle = 0
        self._changed = True                      # settings changed since the traces were last read
        self._last_traces_t = 0.0
        self._rate_n, self._rate_t0 = 0, time.monotonic()

    # --- session ---------------------------------------------------------------------
    def open(self) -> None:
        held = http_hub_instruments()
        if held is not None:
            raise RuntimeError(
                f"the old HTTP server is still running and holds {held}. Stop it first: the Siglent "
                "accepts ONE LAN client and a second connection can lock it for an hour")
        if not self.simulated:
            holder = other_holder(self.address)
            if holder is not None:
                raise RuntimeError(
                    f"another insthub server already holds {self.address}: {holder}. Use that one "
                    f"(insthub.device(...), python -m scopes_gui --name ...) instead of opening a second "
                    "connection: the Siglent accepts ONE LAN client and a second one can lock it for an hour")
        try:
            super().open()                         # creates the driver object ...
            t = self.target
            t.connect()                            # ... which would otherwise connect on first use
            ident = t.identify()
            # In this order: insthub's window shows the first six plain values on the device's tile
            # while the device has published no trace (status, model, timebase, trigger, channels, address).
            state = {"status": None, "model": ident["model"]}
            if self._common:
                self._settings = t.settings()
                now = time.monotonic()
                self._read_t = {p: now for p in common.PARTS}
                state["status"] = self._settings.get("trigger", {}).get("status")
                state.update(common.summary(self._settings))
            state.update(address=t.resource, vendor=ident["manufacturer"], firmware=ident["firmware"],
                         simulated=self.simulated, family=getattr(t, "family", "scpi"), idn=t.idn_string,
                         common=self._common, link_error=None)
            if self._common:
                state["settings"] = self._settings
        except Exception as e:
            self.set_state(link_error=f"{type(e).__name__}: {e}")
            raise
        self._changed = True
        self.set_state(**state)

    # --- settings ----------------------------------------------------------------------
    def _need_common(self) -> None:
        if not self._common:
            raise InstrumentError(f"the {type(self.target).__name__} driver has no settings()/configure() in the "
                                  "common vocabulary (scopes.common); use its own get_*/set_* commands")

    def _merge(self, part: dict) -> None:
        self._settings = common.merge(self._settings, part)
        now = time.monotonic()
        for k in part:
            if k == "channels":
                for c in part["channels"]:
                    self._read_t[f"ch{c}"] = now
            else:
                self._read_t[k] = now
        self._changed = True
        status = self._settings.get("trigger", {}).get("status")
        self.set_state(settings=self._settings, status=status, **common.summary(self._settings))

    @insthub.command(params={"part": {"choices": list(common.PARTS)}})
    def settings(self, part: Literal["timebase", "acquisition", "trigger", "ch1", "ch2", "ch3", "ch4"] | None = None
                 ) -> dict:
        """The settings in the common vocabulary (scopes.common), read from the scope now: all of
        them, or only one section (the others as last read).  V, V/div, s, s/div, Sa/s."""
        self._need_common()
        self._merge(self.target.settings(part) if part else self.target.settings())
        return self._settings

    def configure(self, **settings) -> dict:
        """Change any of the settings, by their names in scopes.common.FLAT_KEYS: chN_display,
        chN_scale (V/div), chN_offset (V), chN_coupling (DC/AC/GND), chN_bwlimit, timebase_scale
        (s/div), timebase_position (s, the time at the screen centre), trigger_source, trigger_level
        (V), trigger_slope (rise/fall), trigger_sweep (auto/normal).  Returns all settings, with the
        changed sections read back: the scope rounds and clamps without an error."""
        self._need_common()
        kw = {k: v for k, v in settings.items() if v is not None}
        try:
            part = self.target.configure(**kw)
        except LINK_ERRORS:
            raise
        except Exception:
            self._merge(self.target.settings())    # a refused value may have left others changed
            raise
        self._merge(part)
        return self._settings

    configure.__signature__ = _configure_signature()
    configure = insthub.command(params=CONFIGURE_META)(configure)

    # --- run control ---------------------------------------------------------------------
    def _set_running(self, state: str) -> str:
        self._need_common()
        self.target.set_running(state)
        status = self.target.trigger_status()
        deadline = time.monotonic() + 0.5           # the Rigol says STOP for a moment after :RUN
        while state != "stop" and status == "stopped" and time.monotonic() < deadline:
            time.sleep(0.05)
            status = self.target.trigger_status()
        self._merge({"trigger": {**self._settings.get("trigger", {}), "status": status}})
        return status

    @insthub.command(params={"sweep": {"choices": list(common.SWEEPS)}})
    def run(self, sweep: str | None = None) -> str:
        """Start acquiring (in trigger sweep `sweep`, auto or normal, if given).  Returns the status."""
        if sweep is not None:
            self.configure(trigger_sweep=sweep)
        return self._set_running("run")

    @insthub.command
    def stop(self) -> str:
        """Stop acquiring; the last acquisition stays on the screen.  Returns the status."""
        return self._set_running("stop")

    @insthub.command
    def single(self) -> str:
        """Arm one acquisition; the scope stops after the next trigger.  Returns the status."""
        return self._set_running("single")

    @insthub.command
    def force_trigger(self) -> str:
        """Trigger now, whatever the trigger condition.  Returns the status."""
        self.target.force_trigger()
        if not self._common:
            return ""
        status = self.target.trigger_status()
        self._merge({"trigger": {**self._settings.get("trigger", {}), "status": status}})
        return status

    # --- live traces ---------------------------------------------------------------------
    @insthub.command(needs_open=False, params={"interval": {"unit": "s", "min": 0}})
    def live(self, on: bool = True, interval: float = 0.2) -> None:
        """Publish the traces of the displayed channels that somebody subscribed to, every
        `interval` seconds (or as fast as the scope answers), on the streams "ch1".."ch4"."""
        task = self.tasks["_live"]
        if on:
            task.start(interval)
        else:
            task.stop()
        self.set_state(live=bool(on), interval=float(interval))

    def _refresh_one_part(self) -> None:
        """Read the section read longest ago, at most once per REFRESH_PERIOD_S."""
        now = time.monotonic()
        if now < self._next_part_t:
            return
        self._next_part_t = now + REFRESH_PERIOD_S
        n = len(self._settings.get("channels", {})) or 4
        parts = [p for p in common.PARTS if not p.startswith("ch") or int(p[2]) <= n]
        part = min(parts, key=lambda p: self._read_t.get(p, 0.0))
        old = self._settings
        new = self.target.settings(part)
        if common.flatten(common.merge(old, new)) != common.flatten(old):
            self.log.info("settings changed on the instrument (%s)", part)
        self._merge(new)

    def _frame_meta(self, c: int, wf, status: str) -> dict:
        s = self._settings
        ch = s.get("channels", {}).get(str(c), {})
        tb, tr, acq, scr = (s.get(k, {}) for k in ("timebase", "trigger", "acquisition", "screen"))
        wm = wf.meta or {}
        now = time.monotonic()
        return dict(
            channel=c, t0=wf.t0, dt=wf.dt, unit="V", mode=wf.mode,
            scale=wm.get("scale", ch.get("scale")), offset=wm.get("offset", ch.get("offset")),
            coupling=ch.get("coupling"), probe=ch.get("probe"), bwlimit=ch.get("bwlimit"),
            h_scale=wm.get("h_scale", tb.get("scale")), h_position=wm.get("h_position", tb.get("position")),
            h_divs=scr.get("h_divs", 10), v_divs=scr.get("v_divs", 8),
            sample_rate=acq.get("sample_rate"), memory_depth=acq.get("memory_depth"), acq_type=acq.get("type"),
            trigger_source=tr.get("source"), trigger_level=tr.get("level"), trigger_slope=tr.get("slope"),
            trigger_sweep=tr.get("sweep"), status=status, clipped=wm.get("clipped"), cycle=self._cycle,
            settings_age=round(now - min(self._read_t.get(f"ch{c}", now), self._read_t.get("timebase", now)), 3),
            simulated=self.simulated)

    @insthub.periodic(0.2, enabled=False)
    def _live(self) -> None:
        t = self.target
        try:
            if not self._common:
                for c in (1, 2, 3, 4):              # a driver without the common interface: traces only
                    if self.subscribers(f"ch{c}"):
                        wf = t.get_waveform(c)
                        self.publish(f"ch{c}", wf.volts, t0=wf.t0, dt=wf.dt, unit="V", channel=c)
                return
            self._refresh_one_part()
            status = t.trigger_status()
            if status != self._settings.get("trigger", {}).get("status"):
                self._merge({"trigger": {**self._settings.get("trigger", {}), "status": status}})
            now = time.monotonic()
            if status == "stopped" and not self._changed and now - self._last_traces_t < STOPPED_REREAD_S:
                return                              # a stopped scope's traces do not change
            self._changed = False
            self._cycle += 1
            notes, published = [], False
            for c, ch in sorted(self._settings.get("channels", {}).items(), key=lambda kv: int(kv[0])):
                c = int(c)
                if not ch.get("display") or not self.subscribers(f"ch{c}"):
                    continue
                try:
                    wf = t.get_waveform(c)
                except InstrumentError as e:        # memory empty (nothing triggered yet), channel hidden ...
                    notes.append(str(e))
                    continue
                self.publish(f"ch{c}", wf.volts, **self._frame_meta(c, wf, status))
                published = True
            self._rate_n += published               # live cycles that brought traces: "traces/s" per channel
            self._last_traces_t = now
            state = {"note": notes[0] if notes else None, "link_error": None}
            if now - self._rate_t0 >= 1.0:
                state["rate"] = round(self._rate_n / (now - self._rate_t0), 1)
                self._rate_n, self._rate_t0 = 0, now
            self.set_state(**state)
        except LINK_ERRORS as e:
            self.set_state(link_error=f"{type(e).__name__}: {e}")
            raise
