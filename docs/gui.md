# The oscilloscope window

`python -m scopes_gui` shows a scope's traces live, sets it up, and measures on the traces. One
window serves every scope of this package: the Rigol DHO800/900, the Siglent SDS1000X-E and the
simulator, and any make added later (see *Adding a scope*). It follows the lab's guide for
instrument interfaces (`~/Code/inst_gui_design`); the choices specific to this app are listed at
the end.

```bash
.venv/bin/python -m scopes_gui                  # the scope on the bus; asks which if there are several
.venv/bin/python -m scopes_gui --name rigol     # that one: the running server's, or hosted here
.venv/bin/python -m scopes_gui --sim            # a simulated scope, Rigol-like; --sim siglent
./run.sh --name siglent                         # the same, from the launch script (as the desktop icon)
```

Setup: `uv pip install -p .venv/bin/python -r requirements.txt` (PyQt6 and pyqtgraph come with
`insthub[gui]`). `./setup.sh --launcher` adds it to the app list and the desktop.

![The Rigol DHO814 through the window: CH1 is above the ADC range, so it is flagged as clipped](images/gui-rigol.png)

The palette follows the desktop's light or dark setting; Ctrl+Shift+L (or the moon button) cycles
follow the desktop, dark and light, and the choice is remembered.

![The simulator, with time cursors](images/gui-sim.png)

## What is where

| Place | Shows |
|---|---|
| Top bar | Status dot, make and model, address; chips: `Simulated scope` (amber), `CH1 clipped · V/div or offset` (amber), the insthub name; on the right `Reference CH2`, the acquisition (`Running · triggered`, `Running · auto, untriggered`, `Waiting for trigger`, `Stopped`, `Paused by …`, `Disconnected`) and the trace rate |
| Above the plot | One label per shown channel, in its colour: V/div, offset, coupling, BW limit and probe ratio *of the trace on screen*; the selected channel is framed. On the right the cursor readout (Δt, ΔV of the selected channel) |
| Plot | The instrument's graticule (10 × 8 divisions on the Rigol, 14 × 8 on the Siglent), each channel at (V + offset) / (V/div) divisions as on the scope; `1▶` marks each channel's 0 V (`1▲`/`1▼` when it is off screen); the dashed T line is the trigger level, `▼` the trigger time; the left axis is in volts of the selected channel, in its colour |
| Below the plot | Time/div and position, sample rate and record length, trigger source, slope, level and sweep, all *of the trace on screen* |
| Right panel (`I`) | The scope's current settings, editable: acquisition, horizontal, trigger, each channel; measurements on the traces; cursors; instrument and bus |
| Bottom | The tool dock: run, single, force; trigger 50 %; cursors, reference; undo; save, copy; panel, theme, help |
| Centre | A banner when the scope or the bus server is unreachable, or the scope is paused; `?` shows the help card |
| Bottom right of the plot | Toasts: saved files, rounded values, settings changed elsewhere, errors |

Channel colours follow each make's front panel (Rigol: yellow, cyan, magenta, blue; Siglent:
yellow, magenta, cyan, green), so a trace has the colour of the ring on its probe. They appear on
traces and channel labels only, never on a status chip.

The labels around the plot come from the traces themselves (each trace carries the settings it was
taken with), so a screenshot or a saved picture always describes the data in it. The panel shows the
scope's current settings; the two differ only while a change is on its way.

## Setting up

- **Fields** take a number and a unit: `200m`, `200 mV`, `0.2`, `1.5u`, `-640us`. A bare number is in
  the unit the field shows (with `200 mV/div` shown, `500` means 500 mV/div). Enter applies, Esc puts
  the scope's value back, Up/Down step (Shift: finer). `V`, `O`, `S` and `T` jump to the selected
  channel's V/div and offset, the time/div and the trigger level.
- **Keys:** `1`-`4` select a channel (and show it), Ctrl+1-4 show or hide one. ↑/↓ step its V/div
  1-2-5 (↑: taller trace), Shift+↑/↓ move it a division. ←/→ step the time/div, Shift+←/→ move the
  window a division, `Z` puts the trigger point in the centre. Space runs or stops the scope, `G` arms a
  single acquisition, `F` forces a trigger, `E` switches the edge, Shift+T sets the level to 50 %.
- **The trigger level** can also be dragged: the T line follows the mouse with the level in a pill, and
  the level is sent once, on release.
- **While a value is on its way** its field is amber and the traces are already drawn in the new
  scale, offset or timebase, dimmed, until a trace taken with the new settings arrives.
- **The scope clamps silently.** The Rigol keeps any V/div and time/div as typed (0.3 V/div, 3 ms/div)
  but clamps the offset (1000 V became 20 V at 1 V/div), the position (10 s became 1 s) and the trigger
  level (to 4.5 divisions around the screen centre). The simulator also snaps scales to 1-2-5. The
  window compares what it asked for with what the scope reports and says so: *CH1 offset is 20 V: the
  scope's nearest to the 1000 V asked*. The arrow keys step through 1-2-5 values either way.
- **Changes made on the front panel or by another program** show within a few seconds, with a toast:
  *CH3 V/div changed on the scope or by another program: 200 mV/div → 500 mV/div*.
- `Ctrl+Z` (or Backspace) undoes the last change made in this window (50 steps).
- There is no wheel zoom and no panning: each step would be a settings change the scope takes
  0.15-0.3 s to show.

## Measuring

- **Measurements** (panel): Vpp, max, min, mean, RMS, frequency and period of each shown channel,
  computed from the trace the window received (`scopes_gui/analysis.py`): the 1000-point screen record
  on the Rigol, the whole memory on the Siglent. The scope's own measurements use its full memory and
  its own definitions and can differ; the window does not query them, because on the Rigol a query adds
  the item to the on-screen panel. Frequency counts rising crossings of the middle level, with 10 %
  hysteresis; fewer than two edges on screen give `—`. On a clipped trace max, min, Vpp and RMS are
  bounds (`≥`, `≤`) and shown in amber.
- **Cursors** (`C`): two times, dragged on the plot. The panel shows t1, t2, Δt, 1/Δt and each channel's
  value at both (interpolated). They are times, so they stay put when the timebase changes.
- **Reference trace** (`B`): the selected channel's trace stays on screen, dashed, drawn in that
  channel's current scale and offset. Shift+B removes it.

## Saving

Ctrl+S writes `data/scope_NAME_YYYYmmdd-HHMMSS` as `.npz`, `.csv` and `.png`; Ctrl+Shift+S asks
where.

- The `.npz` has each channel's `chN_volts`, `chN_t0` and `chN_dt`, and `meta_json`: the scope, its
  address, every setting, and each trace's own metadata (`np.load(f)["ch1_volts"]`).
- The `.csv` starts with `#` lines: the scope and address (with `SIMULATED, not a measurement` for the
  simulator), every setting, and per channel its points, t0, dt, scale, offset, coupling and whether it
  was clipped. Then the columns `time_s, ch1_V, ...` when the channels share a time axis, or a time
  column per channel. Records longer than 2 M points go into the `.npz` only.
- The `.png` is the plot with its labels. Ctrl+C copies the same picture.

## When something is wrong

![The simulated scope unplugged: banner over the dimmed traces](images/gui-offline.png)

| Situation | What the window shows |
|---|---|
| Opening the scope | Amber dot and a pill: *Connecting to the scope at …*. A lazy server (`lazy = true`) is asked to open it at once, and every 3 s until it answers |
| Waiting for a trigger (normal sweep, nothing captured yet) | Amber `Waiting for trigger` chip; pill *Waiting for the first trigger · F forces one* |
| A setting on its way | Amber field; pill *Setting CH1 V/div…* |
| Scope not answering (off, cable) | Red dot, `Disconnected`, dimmed traces, banner: what happened, that insthub retries and the scope keeps its settings, and what to check (for the Siglent: its one LAN client, and how to free it). The actions that need the scope are greyed out. When it answers again the banner goes and the traces resume |
| Paused by another program (`insthub pause siglent`, or Pause in `insthub gui`) | Amber dot, chip and banner *Paused by … since 15:08*, dimmed traces, how to resume. Amber, not red: nothing is broken. This is how to let EasyScopeX use the Siglent while the window stays open |
| Bus server gone (when another program serves the scope) | Banner *Lost the bus server for 'rigol'*; the window reconnects by itself when the server is back |
| Not a scope of this package, or a server older than the common interface | A message at start, saying which, and to restart the server |
| A request failed | Red toast with the scope's or insthub's message |

![Paused by another program: amber, since nothing is broken](images/gui-paused.png)

## Scripts while the window is open

The window talks to the scope through insthub. If a server has it (the `scopes` service, or
`insthub serve instruments.toml`), the window uses it; otherwise it hosts that one scope from
`instruments.toml`. Either way scripts, the `insthub` command and other viewers can use the scope at
the same time:

```bash
insthub call rigol configure ch1_scale=0.5 timebase_scale=1e-3   # the window follows: panel and plot
insthub call rigol settings part=trigger
insthub view rigol                                                 # another live view, at the same time
```

```python
import insthub
rigol = insthub.device("rigol")
rigol.configure(trigger_level=0.25, trigger_sweep="normal")         # returns all settings, read back
rigol.single()
```

The window checks that the device it found is one of these scopes (it says `extension = "scopes"`).
`--address tcp://host:port` (or `ipc://...`) attaches only to the server there and never hosts one, which
is how insthub's window is to start it for a device (`insthub-extension.toml`).

A server refuses to open a scope that another insthub server on this computer already holds (the
same VISA address): the Siglent takes one LAN client, and a second connection once locked its remote
control for over an hour. So starting `insthub serve instruments.toml` while a window hosts the
Siglent fails with a message naming the window's server, instead of locking the scope.

When the window closes it hands the scope back: it puts the device's live read-out as it found it, or,
if it hosted the server, stops it. It never stops or reconfigures the scope itself.

## How traces are taken

The window uses only the common commands of `scopes.bus.Scope` (`settings`, `configure`, `run`,
`stop`, `single`, `force_trigger`, `live`) and its streams `ch1`..`ch4` and `state`. The device's live
task reads, per cycle: the trigger status, and the trace of every shown channel somebody watches; every
0.5 s also one section of the settings (timebase, acquisition, trigger or one channel), to catch
front-panel changes. Each trace frame carries the settings it was taken with.

Measured on 2026-11-25, through the server on this PC:

| | Rigol DHO814 (VXI-11, its transport that day) | Siglent SDS1104X-E (socket 5025) |
|---|---|---|
| One query | 21.6 ms, however batched: 38 settings queries joined with `;` took 822 ms, one by one 809 ms | 2-3 ms |
| All settings (`settings()`) | 841 ms | 91 ms |
| One section (`settings(part)`) | 72 ms (timebase) to 147 ms (trigger) | 3 ms (timebase) to 19 ms (a channel) |
| Trigger status | 26 ms | 1.9 ms |
| One channel's trace | 95 ms (1000 screen points) | not measured: no capture in memory during testing |
| Opening, with the settings | 0.82 s | 0.1 s |
| Window attached to the running server | first trace after 0.31 s; 9.4 traces/s with one channel shown | waited for a trigger (normal sweep, empty memory), as the instrument did |

So on the Rigol a live cycle with one channel costs about 0.12 s, plus up to 0.15 s every 0.5 s for a
settings section, and each shown channel adds about 0.1 s.

Settings changes on the Rigol, measured through the server on 2026-11-25 (then put back):

| Change | `configure()` with its read-back | First trace with the new setting |
|---|---|---|
| CH1 V/div | 200-290 ms | 280 ms |
| Time/div | 230-360 ms (reads the acquisition too) | 440 ms |
| Trigger level, slope | 230-360 ms | |
| `stop()`, `run()`, `single()` | 50-100 ms | |

**The Rigol's remote control is fragile.** Twice that day, right after a timebase change, it stopped
answering (once a screen block came short of its header, once an I/O error), refused new links for
30-50 s, then recovered by itself; a third time it stayed silent for minutes while its web page
answered. It also handed a reply meant for one VXI-11 link to another. What the code does about it:
screen reads give up after 2 s and other queries after 5 s (not 15 s), a reply out of step is a link
error (the session reconnects), a new link reads past stale replies before trusting `*IDN?`, and the
server waits 10 s before opening a new link (`reconnect_interval` in `instruments.toml`). Use the Rigol
through the server only, like the Siglent. One more trap: with VXI-11, pyvisa-py leaves the timeout to
the instrument, so a scope that never replies blocked the server's Rigol thread for minutes, until the
server was stopped. So the Rigol now uses its raw socket (`TCPIP0::10.108.57.31::5555::SOCKET`), where
the timeout runs on this PC (a read with nothing to read gave up after 3.02 s of 3 s), and which was
no slower (below). Whether `*OPC?` after a change prevents the hang was not found out: the test itself
set off the silent state.

The two transports on the Rigol, through the server on 2026-11-25:

| | VXI-11 (until then) | Raw socket 5555 (since) |
|---|---|---|
| Trigger status (one query) | 26 ms | 27 ms |
| All settings | 841 ms | 902 ms |
| One section | 72-147 ms | 67-173 ms |
| Screen trace (1000 points) | 95 ms | 51 ms |
| Screenshot (PNG) | 518 ms | 347 ms |
| Window: first trace, live rate (one channel) | 0.31 s, 9.4 traces/s | 0.32 s, 9.0 traces/s |

Not yet measured: the Siglent's trace rate with a capture in memory, and the speed of deep memory
(millions of points); both need the scope's settings changed, which was not done on the instruments.
The Siglent reads its whole memory each cycle, which at 14 Mpts will be slow; the rate in the top bar
shows what it is.

## Keeping the window fast

- **Plot lines are 1 px.** With antialiasing, Qt strokes a wider pen as a polygon; the HP 8562A GUI
  measured 1.1 s against 2.3 ms per repaint on a noisy trace at 2400 × 1300. A test checks every plot
  line's width.
- **Deep records** are drawn with pyqtgraph's peak downsampling, clipped to the view.
- **Digits** update on a 150 ms tick (about 7 Hz); the plot redraws at up to 30 fps, only when
  something changed.

## Testing and screenshots

`.venv/bin/python -m pytest tests` runs 56 tests in about 30 s with no scope, network or display:

- the common vocabulary, units and measurements (`test_common_units_analysis.py`);
- the real Rigol and Siglent drivers against SCPI fakes that answer in each instrument's reply format
  and round like it (`test_drivers_scpi.py`): what `configure()` sends (Siglent's TRDL sign, no TRMD
  to a stopped Siglent) and how the replies are read;
- the simulator and the bus device (`test_simulator_and_device.py`): rounding, trigger modes, empty
  memory, frames that carry their settings, front-panel changes, unplug and recovery, what the device
  tells insthub about itself, the guard against a second server (with a real second process), and that
  `instruments.toml` and `insthub-extension.toml` fit the code;
- the window, headless (`test_gui.py`): one action table, 1-2-5 steps merged into few commands, the
  preview and dimming, rounding and outside-change toasts, the trigger drag, cursors, 50 %, undo, saving,
  the offline and paused banners, run/stop/single, the wheel doing nothing, 1 px lines, both palettes,
  the Siglent's divisions and colours, handing the live task back, refusing a device that is not a scope.

The simulator (`scopes/drivers/simulated.py`) has four test signals, an edge trigger with auto, normal
and single sweep, 1-2-5 snapping and clamping (plausible, not measured), the families' divisions,
record lengths and ADC resolution, and can be unplugged (`Scope.sim_model.unplugged = True`).

`tools/gui_screenshots.py` renders the simulator images in this document;
`tools/gui_screenshots.py --real rigol` (and `siglent`) captures a real scope through the running server,
read-only.

## Adding a scope

The window needs nothing new for a new make. Its driver needs, besides its own vendor methods:

- `settings(part=None)`: the settings in the common words of `scopes/common.py` (V, V/div, s, s/div;
  `position` is the time at the screen centre; offset as the instrument defines it, trace at
  (V + offset) / scale), and the screen's `h_divs` and `v_divs`;
- `configure(**flat)`: the keys of `common.FLAT_KEYS`, returning the sections it changed, read back;
- `set_running("run" | "stop" | "single")`, `trigger_status()`, `force_trigger()`, and
  `get_waveform(channel)` returning a `Waveform` (with `meta["clipped"]` if it can tell);
- a `family` attribute, for the channel colours (add the make's colours to `theme.CHANNELS`, both
  palettes).

Then one line in `scopes/drivers/__init__.py`, a block in `instruments.toml`, and a fake of its reply
format in `tests/test_drivers_scpi.py`. A driver without the common methods still serves its traces
on the bus; the window then says that it cannot show its settings.

## Where the code is

| File | Holds |
|---|---|
| `scopes/common.py` | The common vocabulary: setting names, units, sign conventions, 1-2-5 steps |
| `scopes/drivers/rigol_dho800.py`, `siglent_sds1000xe.py` | The drivers: vendor methods, and the common interface on top |
| `scopes/drivers/simulated.py` | The simulated scope |
| `scopes/bus.py` | The insthub device: common commands, the live task, frames with their settings, the second-server guard |
| `scopes_gui/window.py` | The window: action table, plot, panel, health, saving |
| `scopes_gui/widgets.py` | Chips, cards, value fields, segmented choices, tool dock, toasts, banner, pill, help card |
| `scopes_gui/theme.py` | The palettes and channel colours (the only place colours are defined) |
| `scopes_gui/icons.py` | Toolbar and window icons, drawn in code |
| `scopes_gui/units.py`, `analysis.py` | Units and parsing; measurements (no Qt) |
| `scopes_gui/config.py` | Interface preferences: `~/.config/scopes-gui.json` |
| `insthub-extension.toml` | What the folder offers insthub, in its planned extension format |

## Choices specific to this app

- **The panel sits beside the plot instead of floating over it.** Traces span the whole width, so
  floating cards would cover data. `I` hides the panel and gives the space back.
- **y is in divisions, as on the scope.** Several channels with their own V/div share one graticule;
  the left axis is labelled in volts of the selected channel. A trace off screen is off screen here too,
  as on the instrument, with its 0 V marker at the edge.
- **Channel colours follow the instrument's front panel**, an exception to "colour means state" that
  stays inside the plot and the channel controls.
- **No continuous controls**: the Rigol takes 0.15-0.3 s per change, so steps are keys and typed values;
  the trigger level is the one drag, sent once on release.
- **Measurements are the window's own**, from the samples it received, never the scope's (querying one on
  the Rigol adds it to the scope's screen).
- **Esc never quits.** It closes the help card, puts a field's value back, then hides the cursors. Ctrl+Q
  or the window's close button quits.
- **The interface zoom is Ctrl+= / Ctrl+− / Ctrl+0**, because `+` and `−` would also type into fields.
