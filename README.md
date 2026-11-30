# oscilloscopes

Drivers for the lab's oscilloscopes, served on
[insthub](../insthub/README.md): one background program holds the scopes, and
any Python program on this computer uses them through it (experiment scripts,
notebooks, live plots and the command line, all at the same time). One window,
`python -m scopes_gui`, shows and sets up every one of them
([docs/gui.md](docs/gui.md)).

![The Rigol DHO814 in the window](docs/images/gui-rigol.png)

```
 your scripts / notebooks / GUIs ──insthub──▶ scopes server ──VISA──▶ Siglent SDS1104X-E
 insthub call / watch / view                  (one connection,       Rigol DHO814
                                               one thread per scope)
```

Why a server rather than each script connecting itself:
* **The Siglent SDS1000X-E accepts only one LAN client.** A second simultaneous
  connection made it refuse all remote control (raw socket :5025 and VXI-11)
  for more than an hour, while its web page kept working. Only a power cycle
  or a LAN off/on on the front panel brings it back.
  With the server, there is exactly one connection, held for the whole session.
* Calls from several programs are queued per instrument, so their commands
  never interleave.
* A link error drops the connection and the next call reconnects cleanly.

> **Status, 2026-11-25.** The insthub server runs on both scopes, and so does the
> window, attached to each through the server. `configure()`, `run()`, `stop()` and
> `single()` were tested on the Rigol (V/div, offset, timebase, position, trigger
> level and slope, then put back); on the Siglent only read-only checks, plus SCPI
> fakes of its commands. The Rigol's remote control hung several times that day
> after quick link changes and settings changes, and recovered by itself: see
> [docs/gui.md](docs/gui.md#how-traces-are-taken). Not measured yet: the
> Siglent's trace rate with a capture in memory.

## Setup

```bash
cd ~/Code/oscilloscopes
./setup.sh             # the venv (pyvisa, numpy, insthub with Qt, this package) and a launcher in the app list
```

`setup.sh` takes insthub from `../insthub`, editable, when that checkout is
there, else the newest commit of its repository's `main` (run it again to
update). By hand, `uv venv .venv && uv pip install -p .venv/bin/python -r requirements.txt`
always takes the repository's `main`. `./setup.sh --launcher` only (re)writes the app-list
entry and the desktop icon (*Oscilloscopes*).

## Run it

```bash
.venv/bin/insthub serve instruments.toml                              # foreground; Ctrl-C to stop
.venv/bin/insthub service install instruments.toml --name scopes      # or: in the background, restarted on failure
```

`instruments.toml` lists the scopes and their VISA addresses. With the service,
`.venv/bin/insthub service logs scopes -f` shows the output.

## Use it

**The window**, for any scope (Rigol, Siglent, the simulator):

```bash
./run.sh                                   # the scope on the bus (asks which if there are several), or the icon
.venv/bin/python -m scopes_gui --name rigol
.venv/bin/python -m scopes_gui --sim       # no hardware: a simulated scope (--sim siglent: Siglent-like)
```

It uses the running server, or hosts that one scope itself from `instruments.toml`;
scripts can use the scope while it is open. Keys, measurements, saving and what it
does when something breaks: [docs/gui.md](docs/gui.md).

**Python**, from any environment that has insthub installed:

```python
import insthub
from scopes.waveform import Waveform    # optional: waveforms then arrive as Waveform objects

rigol, siglent = insthub.device("rigol"), insthub.device("siglent")

print(rigol.bus.help())                      # every command, with signature and doc
wf = rigol.get_waveform(1)                   # Waveform: wf.volts (float32), wf.t, wf.t0, wf.dt, wf.meta
rigol.measure("VPP", 1)
rigol.set_channel(1, scale=0.1, coupling="AC")
rigol.acquire_single(timeout_s=5)            # arm, wait for trigger + stop
deep = rigol.get_waveform(1, source="memory")  # full memory (scope must be stopped)
rigol.run()
open("screen.png", "wb").write(rigol.screenshot())

sig = siglent.get_waveform(1)                # full memory, works while running

a, b = insthub.gather(rigol.get_waveform.future(1), siglent.get_waveform.future(1))   # both scopes at once

rigol.live(True)                             # live traces on the streams ch1..ch4
with rigol.subscribe("ch1") as sub:
    frame = sub.get(timeout=2)               # frame.data = volts; frame.meta: t0, dt and the settings of the trace

# the same words on every scope (scopes/common.py):
rigol.settings()                             # {"channels": {"1": {"scale", "offset", ...}}, "timebase", "trigger", ...}
rigol.configure(ch1_scale=0.5, timebase_scale=1e-3, trigger_level=0.2)   # returns the settings, read back
siglent.configure(timebase_position=0, trigger_sweep="normal")
```

Without `scopes` importable, a waveform arrives as a record with the same
fields (`wf.volts`, `wf.t0`, `wf.dt`) but without the `.t` property.
`examples/capture.py` is a runnable version.

**Shell:**

```bash
.venv/bin/insthub list
.venv/bin/insthub info rigol
.venv/bin/insthub call rigol measure VPP channel=1
.venv/bin/insthub call rigol screenshot --save screen.png
.venv/bin/insthub release siglent        # let vendor software (EasyScopeX) connect; the next call reconnects
.venv/bin/insthub call rigol live true
.venv/bin/insthub view rigol             # live plot of the traces
```

There is no HTTP interface any more: clients are Python programs and the
`insthub` command. (The old HTTP version had one; see below.)

## Methods (both scopes)

`identify, get_settings, get_timebase/set_timebase, get_channel/set_channel,
get_acquisition, get_trigger/set_trigger, run, stop, single, force_trigger,
acquire_single, measure, measure_many, get_waveform, get_waveforms, screenshot,
get_errors, scpi_query, scpi_write, scpi_query_block` (the last three are the raw
SCPI escape hatch; `scpi_query_block` returns the data of a binary-block reply).
Rigol also has `set_acquisition`. Units are SI (V, s, Sa/s).

**The same on every scope** ([scopes/common.py](scopes/common.py)), added by the
server on top of each driver's own methods, so one window and any script drive
every make the same way:

| Command | Does |
|---|---|
| `settings(part=None)` | all settings in common words (V, V/div, s, s/div), read now; or one section: `timebase`, `acquisition`, `trigger`, `ch1`..`ch4` |
| `configure(**settings)` | `chN_display`, `chN_scale`, `chN_offset`, `chN_coupling`, `chN_bwlimit`, `timebase_scale`, `timebase_position` (time at the screen centre), `trigger_source`, `trigger_level`, `trigger_slope`, `trigger_sweep`; returns the settings, the changed ones read back (the scopes round and clamp silently) |
| `run(sweep=None)`, `stop()`, `single()`, `force_trigger()` | return the trigger status: `stopped`, `waiting`, `triggered`, `auto`, `running` |
| `live(on, interval)` | publish the traces of the shown channels that somebody subscribed to, on `ch1`..`ch4`; each frame carries the settings it was taken with. Every 0.5 s the live task also reads one section of the settings, so front-panel changes show within seconds |

`scpi_query`, `scpi_write` and `scpi_query_block` are marked dangerous (any SCPI
string, `*RST` included): AI agents need `call_dangerous` for them, and insthub's
window asks first. Each scope announces `extension = "scopes"` (and the simulator
`simulated`), which is how the window and insthub's manager recognise it.

A server refuses to open a scope that another insthub server on this computer
already holds at the same address: a second connection to the Siglent once locked
its remote control for an hour.

## Testing

```bash
.venv/bin/python -m pytest tests          # 56 tests, about 30 s; no scope, network or display needed
```

They run the real drivers against SCPI fakes of both instruments, the bus device
and the window on the simulated scope (`scopes/drivers/simulated.py`, also
`model = "simulated"` in a server file), and check that `instruments.toml` and
`insthub-extension.toml` fit the code. See [docs/gui.md](docs/gui.md#testing-and-screenshots).

## Checking the hardware

`scripts/check_siglent.py` exercises the Siglent through the running server
(read-only): timings, empty-memory handling, stream sync after binary reads,
and, when the scope holds a capture, waveform scaling and time axis.

```bash
.venv/bin/python scripts/check_siglent.py
```

## Adding instruments

* Another SCPI device with no driver yet: add a block to `instruments.toml` with
  `driver = "scopes.bus:Scope"` and `model = "scpi"`. That gives you
  `identify`, `scpi_query` and `scpi_write`.
* Per-instrument settings in `instruments.toml`: `timeout_s`, `idle_check_s`
  (probe a link idle this long before using it; default 60),
  `min_reconnect_interval_s`, and for the Rigol `memory_chunk_points`.
  `lazy = true` connects on first use instead of at start (the old
  `connect_on_start = false`).
* A proper driver: subclass `scopes.base.Instrument`, decorate public methods
  with `@expose`, use `self._query / _write / _read_block`, and register it in
  `scopes/drivers/__init__.py` (or set `model = "package.module:Class"`). For the
  window to show and set it up, add `settings()`, `configure()`, `set_running()`
  and `trigger_status()` in the common words: [docs/gui.md, Adding a scope](docs/gui.md#adding-a-scope).

## Layout

```
scopes/
  base.py               Instrument: one VISA connection, @expose, reconnect on link errors
  common.py             the words every scope shares: settings names, units, conventions, 1-2-5 steps
  drivers/              rigol_dho800.py, siglent_sds1000xe.py, simulated.py, and the registry
  waveform.py           Waveform
  bus.py                Scope: a driver as an insthub device; common commands; live streams; the guards
scopes_gui/             the window (python -m scopes_gui); see docs/gui.md
instruments.toml        the server: which scopes, at which addresses
insthub-extension.toml  what this folder offers insthub (its planned extension format)
run.sh, setup.sh        launch the window; set up the venv and the launcher
docs/gui.md             the window: use, measurements, timings, adding a scope
examples/capture.py     using the scopes from a script
scripts/check_siglent.py
tests/                  pytest, no hardware
tools/gui_screenshots.py
```

## Coming from the old HTTP version

Until 2026-11-24 this folder carried its own server: an HTTP version, also
called `insthub`, that lived in the package here and listened on port 8765. It
has been replaced by the general insthub in `~/Code/insthub`
([github.com/tim4431/insthub](https://github.com/tim4431/insthub)), and this
folder now keeps only the drivers. A copy of the old server was still running
when the switch was made; stop it (Ctrl-C in its terminal) before starting the
new one.

| Old HTTP version | Now |
|---|---|
| `insthub serve` | `insthub serve instruments.toml` |
| `insthub list`, `insthub info rigol` | the same |
| `insthub call rigol measure VPP channel=1` | the same |
| `insthub release siglent` | the same |
| `from insthub import connect; hub = connect(); hub.rigol.get_waveform(1)` | `import insthub; rigol = insthub.device("rigol"); rigol.get_waveform(1)` |
| `systemd/insthub.service` | `insthub service install instruments.toml --name scopes` |
| `curl` / MATLAB / any language over HTTP | Python and the `insthub` command only |

The driver methods, their arguments and their results are the same. Old
scripts need one change: the `hub = connect()` line becomes
`insthub.device("rigol")` (and so on per scope).

What the transport costs, measured on this PC on 2026-11-24 with a fake
instrument (no VISA I/O) behind each:

| | old HTTP version | insthub |
|---|---|---|
| empty call | 281 µs | 12.5 µs |
| fetch a 4 kB array | 320 µs | 25 µs |
| fetch a 4 MB array | 16.6 ms | 0.46 ms |
| fetch a 100 MB array | 590 ms | 7.4 ms |

The scopes answer in 2 ms (Siglent) to 25 ms (Rigol) per query, so single
commands feel the same. The difference shows with deep-memory waveforms and
live traces.

`fastapi` and `uvicorn` are still installed in `.venv` because the running
copy of the old server uses them. Once it is stopped, remove them:
`uv pip uninstall -p .venv/bin/python fastapi uvicorn`.

## Measured on these instruments (2026-11-23/24, through the old HTTP version)

| | Siglent SDS1104X-E (fw 8.3.6.1.37R10) | Rigol DHO814 (fw 00.01.05) |
|---|---|---|
| Command set | legacy only (`TDIV?`, `C1:WF? DAT2`); `:TIM:SCAL?`-style commands time out | standard `:WAV:...` |
| Transport used | raw socket :5025 (~2 ms/query; VXI-11 slower) | raw socket :5555 since 2026-11-25: as fast per query as VXI-11 and faster for traces and screenshots, and its timeout runs on this PC (a silent scope blocked a VXI-11 caller for minutes; see docs/gui.md) |
| Per-query latency | ~2 ms | ~25 ms, whatever the transport |
| Waveform via hub | not yet measured (no capture in memory during testing) | 1000-pt screen read: ~53 ms; 10k-pt memory read: ~120 ms |
| Other calls via hub | `measure` ~5 ms, `get_settings` ~100 ms, BMP screenshot ~117 ms | `measure` ~25 ms, `get_trigger` ~156 ms, PNG screenshot ~364 ms |
| Quirks (see also docs/gui.md) | ONE LAN client only; reading an empty memory (nothing captured since power-on or a settings change) returns an empty block, then stale bytes that land in front of later replies, even on a new connection. The driver resyncs after every binary read and on connect, and checks each reply's echo header | memory (RAW) reads need STOP; `;`-joined `:MEAS:ITEM?` queries all return the last item's value; querying a measurement adds it to the on-screen panel; use ONE connection too (its VXI-11 links seem to share a reply buffer); after quick link or timebase changes it can stop answering for 30 s to minutes (2026-11-25) |

Libraries evaluated before this was written: PyMeasure (no driver for either
scope), QCoDeS (no DHO driver; its SDS1000X-E driver has scaling bugs),
siglent-sds (newer command set only, so it can't talk to the SDS1104X-E),
SCPI-Instrument-Control (Siglent only; sends `CHDR OFF` on connect),
pydho800 (ASCII transfer; sends a malformed `:WAV:POIN` command on every read).
