"""The main window: the traces on a graticule, the settings panel, the tool dock and overlays.

One window for every oscilloscope that speaks the common vocabulary (scopes.common): it
uses only the commands of scopes.bus.Scope (settings, configure, run, stop, single,
force_trigger, live) and the streams ch1..ch4 and state, so a new make needs a driver, not
a new window.  Rows and colours follow the instrument: 2 or 4 channels, 10 or 14
horizontal divisions, the make's own channel colours.

Threads.  The scope belongs to its insthub device thread (scopes.bus.Scope), in this
process or another one.  This window never waits for it: commands go out as futures and
their results come back through `qt.deliver`; traces and state arrive on subscriptions
polled by `qt.watch`.  A small thread polls the bus status once a second (pauses, a lost
server).

Plot coordinates.  x is time in seconds relative to the trigger; y is screen divisions
above the centre line, as on the instrument: channel c is drawn at (V + offset) / scale.
Each channel has its own scale and offset, so the left axis is labelled in volts of the
selected channel, in its colour.

Honesty rules, from the lab's interface guide (~/Code/inst_gui_design):
- every number carries its unit; the labels around the plot come from the frames' own
  metadata (the settings each trace was taken with), the panel shows the current settings
- a change shows at once: every trace is drawn in the requested scale, offset and timebase,
  and dimmed until a trace taken with those settings arrives
- values the scope rounded or clamped are announced, never silently shown as asked; so
  are settings changed on the instrument or by another program
- clipped traces (samples at the ADC limit) are flagged, and measurements on them are
  bounds (≥, ≤); simulated data says so in the status bar, the title and saved files

Drawing cost.  Every line in the plot is 1 px wide: with antialiasing Qt strokes a wider
pen as a polygon, and the HP 8562A GUI measured 1.1 s against 2.3 ms per repaint on a
noisy trace at 2400 x 1300.  Deep memory (a Siglent's millions of points) is drawn with
pyqtgraph's peak downsampling, clipped to the view.

No continuous controls.  A settings change costs the Rigol 150-300 ms (21.6 ms per query,
plus the read-back) before the next trace can show it, so a wheel or a dragged slider
would lag behind the hand.  Steps are keys and arrows, values are typed, and the trigger
level is dragged with a preview and sent once, on release.
"""
from __future__ import annotations

import csv
import json
import logging
import threading
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from insthub import qt
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QAction, QColor, QFont, QGuiApplication, QKeySequence
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from scopes import common

from . import analysis, config, icons, theme, units
from . import widgets as W

log = logging.getLogger("scopes_gui")
APP_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = APP_DIR / "data"
PLOT_PEN = 1                 # px; see "Drawing cost" above
READOUT_PERIOD_MS = 150      # digits change at most about 7 times a second
OPEN_RETRY_S = 3.0           # until the scope has answered once, ask the server to open it this often
LIVE_INTERVAL = 0.05         # s between live cycles asked of the device (the Rigol itself needs about 0.15 s)
STALE_ALPHA = 80             # a trace taken with other settings than the ones shown: dimmed
CSV_MAX_POINTS = 2_000_000   # per channel; deeper records are saved in the .npz only
CHANNELS = (1, 2, 3, 4)

# The one action table: keys, toolbar buttons, tooltips and the help card all come from it.
# name, label, keys, icon, group, checkable, hint
ACTIONS = [
    ("run_stop", "Run / Stop", ["Space"], "play", "Acquire", True,
     "Start or stop the scope's acquisition; a stopped scope keeps its last trace"),
    ("single", "Single", ["G"], "single", "Acquire", False, "Arm one acquisition; the scope stops after the next trigger"),
    ("force", "Force trigger", ["F"], "force", "Acquire", False, "Trigger now, whatever the trigger condition"),
    *[(f"sel{c}", f"Select channel {c}", [str(c)], None, "Channels", False,
       "For the arrow keys and the left axis; shows the channel if it is hidden") for c in CHANNELS],
    *[(f"show{c}", f"Show or hide channel {c}", [f"Ctrl+{c}"], None, "Channels", False, "") for c in CHANNELS],
    ("scale_down", "Smaller V/div (taller trace)", ["Up"], None, "Vertical", False, ""),
    ("scale_up", "Larger V/div (shorter trace)", ["Down"], None, "Vertical", False, ""),
    ("offset_up", "Trace up one division", ["Shift+Up"], None, "Vertical", False, ""),
    ("offset_down", "Trace down one division", ["Shift+Down"], None, "Vertical", False, ""),
    ("edit_scale", "Type the V/div", ["V"], None, "Vertical", False, ""),
    ("edit_offset", "Type the offset", ["O"], None, "Vertical", False, ""),
    ("tscale_down", "Smaller time/div (zoom in)", ["Right"], None, "Horizontal", False, ""),
    ("tscale_up", "Larger time/div (zoom out)", ["Left"], None, "Horizontal", False, ""),
    ("pos_earlier", "Window one division earlier", ["Shift+Left"], None, "Horizontal", False, ""),
    ("pos_later", "Window one division later", ["Shift+Right"], None, "Horizontal", False, ""),
    ("pos_zero", "Trigger point to the centre", ["Z"], None, "Horizontal", False, "Position 0 s"),
    ("edit_tscale", "Type the time/div", ["S"], None, "Horizontal", False, ""),
    ("trig50", "Trigger level to 50 %", ["Shift+T"], "trigger50", "Trigger", False,
     "Halfway between the source channel's lowest and highest point on screen"),
    ("edit_level", "Type the trigger level", ["T"], None, "Trigger", False, ""),
    ("slope", "Rising or falling edge", ["E"], None, "Trigger", False, ""),
    ("cursors", "Time cursors", ["C"], "cursors", "Measure", True,
     "Two cursors in time: drag them. The panel shows Δt, 1/Δt and each channel's value at both"),
    ("reference", "Store reference trace", ["B"], "reference", "Measure", False,
     "Keep the selected channel's trace, dashed, to compare against. Shift+B removes it"),
    ("reference_off", "Remove reference trace", ["Shift+B"], None, "Measure", False, ""),
    ("undo", "Undo the last change", ["Ctrl+Z", "Backspace"], "undo", "Settings", False,
     "Back to the settings before the last change made in this window (50 steps)"),
    ("save", "Save", ["Ctrl+S"], "save", "Output", False,
     "The traces (CSV and NPZ, with the settings) and a picture (PNG) in data/. Shift+Ctrl+S: choose where"),
    ("save_as", "Save as", ["Ctrl+Shift+S"], None, "Output", False, ""),
    ("copy", "Copy picture", ["Ctrl+C"], "copy", "Output", False, "Copy the plot, with its labels"),
    ("panel", "Settings panel", ["I"], "panel", "View", True, "Show or hide the settings panel"),
    ("theme", "Light or dark", ["Ctrl+Shift+L"], "theme", "View", False, "Cycle: follow the desktop, dark, light"),
    ("help", "Keys and mouse", ["?", "F1", "Shift+/"], "help", "View", False, "Every shortcut on one card"),
    ("zoom_in", "Larger interface", ["Ctrl+=", "Ctrl++"], None, "View", False, ""),
    ("zoom_out", "Smaller interface", ["Ctrl+-"], None, "View", False, ""),
    ("zoom_reset", "Interface 100 %", ["Ctrl+0"], None, "View", False, ""),
    ("escape", "Back out: card, field, cursors", ["Esc"], None, "View", False, ""),
    ("quit", "Quit", ["Ctrl+Q"], None, "View", False, ""),
]
# Shorter names for buttons that show text (the panel); tooltips and the help card use the full label.
SHORT = {"run_stop": "Run / Stop", "single": "Single", "force": "Force", "trig50": "50 %"}
DOCK = [["run_stop", "single", "force"], ["trig50"], ["cursors", "reference"], ["undo"], ["save", "copy"],
        ["panel", "theme", "help"]]
MOUSE_HELP = ("Mouse", [("Drag T", "Trigger level: preview while dragging, set on release"),
                        ("Drag 1 2", "Move a time cursor (C shows them)"),
                        ("Click CH", "A channel label above the plot selects that channel")])
FIELD_HELP = ("Fields", [("Enter", "Apply"), ("Esc", "Put the scope's value back"), ("↑ ↓", "Step (Shift: finer)"),
                         ("200m 1.5u", "Prefixes G M k m u n; a bare number is in the field's unit")])
LABELS = {"display": "display", "scale": "V/div", "offset": "offset", "coupling": "coupling", "bwlimit": "BW limit",
          "timebase_scale": "time/div", "timebase_position": "position", "trigger_source": "trigger source",
          "trigger_level": "trigger level", "trigger_slope": "trigger slope", "trigger_sweep": "trigger sweep"}
STATUS_TEXT = {"triggered": ("Running · triggered", "good"), "running": ("Running", "good"),
               "auto": ("Running · auto, untriggered", "neutral"), "waiting": ("Waiting for trigger", "warn"),
               "stopped": ("Stopped", "neutral")}
SLOPE_TEXT = {"rise": "↑", "fall": "↓", "either": "↕", "window": "⇕"}


def _close(a, b, rel=1e-6, abs_=1e-12) -> bool:
    try:
        return abs(float(a) - float(b)) <= max(abs_, rel * max(abs(float(a)), abs(float(b))))
    except (TypeError, ValueError):
        return a == b


def label_of(key: str) -> str:
    """'ch1_scale' -> 'CH1 V/div', 'trigger_level' -> 'trigger level'."""
    if key.startswith("ch") and "_" in key:
        c, k = key[2:].split("_", 1)
        return f"CH{c} {LABELS.get(k, k)}"
    return LABELS.get(key, key)


def format_setting(key: str, value) -> str:
    k = key.split("_", 1)[1] if key.startswith("ch") else key
    if value is None:
        return "—"
    if k in ("scale",):
        return f"{units.format_si(value, 'V')}/div"
    if k in ("offset", "trigger_level"):
        return units.format_volts(value)
    if k == "timebase_scale":
        return f"{units.format_si(value, 's')}/div"
    if k == "timebase_position":
        return units.format_time(value)
    if isinstance(value, bool):
        return "on" if value else "off"
    return str(value)


class ScopeViewBox(pg.ViewBox):
    """The plot area.  The view follows the scope's settings, never the mouse: no wheel zoom,
    no panning (each would be a settings change the scope takes 0.15-0.3 s to follow)."""

    def __init__(self):
        super().__init__(enableMenu=False)
        self.setMouseEnabled(False, False)

    def wheelEvent(self, ev, axis=None):
        ev.accept()

    def mouseDragEvent(self, ev, axis=None):
        ev.ignore()      # the trigger line and the cursors take their own drags

    def mouseClickEvent(self, ev):
        ev.accept()


class MainWindow(QMainWindow):
    def __init__(self, dev, *, hosted: bool, server=None, name: str = "scope", cfg: dict | None = None,
                 cfg_path: Path | None = None):
        super().__init__()
        self.dev, self.server, self.hosted, self.bus_name = dev, server, hosted, name
        self.cfg = dict(config.DEFAULTS) if cfg is None else cfg
        self.cfg_path = cfg_path
        self.m = theme.Metrics(self.cfg["zoom"])
        self.theme_mode = self.cfg.get("theme", "system")
        self.state: dict = {}
        self.settings: dict = {}          # the scope's current settings (scopes.common), from state and replies
        self.family = "rigol"
        self.frames: dict[int, object] = {}
        self._xcache: dict[int, tuple] = {}
        self.meas: dict[int, dict] = {}
        self._meas_seq: dict[int, int] = {}
        self.active = 1
        self.reference = None             # {"channel", "t", "v"}
        self.cursor_t: list[float] | None = None
        self.undo_stack: list[dict] = []
        self._pending: dict = {}          # settings waiting to be sent (merged)
        self._inflight: dict | None = None
        self._recent: dict[str, float] = {}   # keys this window sent, and when (not "changed on the scope")
        self._status: dict = {}
        self._bus_error: str | None = None
        self._ever_connected = False
        self._opening = False
        self._open_t = -OPEN_RETRY_S
        self._initial_live: tuple | None = None
        self._live_asked_t = -10.0
        self._was_offline = False
        self._trig_dragging = False
        self._errors_logged: dict[str, float] = {}
        self._closing = False
        self._dirty = True
        self._last_view = None

        self.setWindowTitle("Oscilloscope")
        self._build_actions()
        self._build_ui()
        self._apply_zoom(self.cfg["zoom"], announce=False)
        geo = self.cfg.get("geometry")
        if geo:
            self.setGeometry(*geo)
        else:
            self.resize(1440, 860)
        self.actions["panel"].setChecked(self.cfg["panel"])
        self.side.setVisible(self.cfg["panel"])
        self._connect_bus()

        self.tick = QTimer(self)
        self.tick.timeout.connect(self._safe(self._on_tick))
        self.tick.start(READOUT_PERIOD_MS)
        self.render_timer = QTimer(self)
        self.render_timer.timeout.connect(self._safe(self._render_if_dirty))
        self.render_timer.start(33)
        hints = QGuiApplication.styleHints()
        if hasattr(hints, "colorSchemeChanged"):
            hints.colorSchemeChanged.connect(self._safe(lambda *_: self.theme_mode == "system" and self._restyle()))

    # ------------------------------------------------------------------ actions
    def _build_actions(self) -> None:
        self.actions: dict[str, QAction] = {}
        handlers = {
            "run_stop": self._run_stop, "single": lambda: self._run_control("single"),
            "force": lambda: self._run_control("force_trigger"),
            **{f"sel{c}": (lambda c=c: self._select(c)) for c in CHANNELS},
            **{f"show{c}": (lambda c=c: self._toggle_display(c)) for c in CHANNELS},
            "scale_down": lambda: self._step_scale(-1), "scale_up": lambda: self._step_scale(+1),
            "offset_up": lambda: self._step_offset(+1), "offset_down": lambda: self._step_offset(-1),
            "edit_scale": lambda: self._edit(self.ch_rows[self.active]["scale"]),
            "edit_offset": lambda: self._edit(self.ch_rows[self.active]["offset"]),
            "tscale_down": lambda: self._step_tscale(-1), "tscale_up": lambda: self._step_tscale(+1),
            "pos_earlier": lambda: self._step_position(-1), "pos_later": lambda: self._step_position(+1),
            "pos_zero": lambda: self._configure(timebase_position=0.0),
            "edit_tscale": lambda: self._edit(self.f_tscale),
            "trig50": self._trigger_50, "edit_level": lambda: self._edit(self.f_level),
            "slope": self._toggle_slope,
            "cursors": self._toggle_cursors, "reference": self._store_reference,
            "reference_off": self._remove_reference, "undo": self._undo,
            "save": lambda: self._save(), "save_as": self._save_as, "copy": self._copy,
            "panel": self._toggle_panel, "theme": self._cycle_theme, "help": self._toggle_help,
            "zoom_in": lambda: self._apply_zoom(self.m.zoom + 0.1), "zoom_out": lambda: self._apply_zoom(self.m.zoom - 0.1),
            "zoom_reset": lambda: self._apply_zoom(1.0), "escape": self._escape, "quit": self.close,
        }
        self.action_meta = {}
        for name, text, keys, icon, group, checkable, hint in ACTIONS:
            a = QAction(text, self)
            a.setShortcuts([QKeySequence(k) for k in keys])
            a.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
            a.setCheckable(checkable)
            if name in SHORT:
                a.setIconText(SHORT[name])
            handler = handlers[name]

            def run(*_checked, h=handler):   # triggered(bool) passes the checked state; the handlers read it
                h()

            run.__name__ = f"action_{name}"
            a.triggered.connect(self._safe(run))
            self.addAction(a)
            self.actions[name] = a
            self.action_meta[name] = (text, keys, icon, group, hint)
            self._set_tooltip(name)

    def _set_tooltip(self, name: str) -> None:
        text, keys, _icon, _group, hint = self.action_meta[name]
        caps = " ".join(theme.keycap_html(k) for k in keys[:1])
        tip = f"<b>{text}</b>&nbsp;&nbsp;{caps}"
        if hint:
            tip += f"<br><span style='color:{theme.SUBTEXT}'>{hint}</span>"
        self.actions[name].setToolTip(tip)

    def act(self, name: str) -> None:
        """Run an action by name, as its key or button would (tests use this)."""
        self.actions[name].trigger()

    # ------------------------------------------------------------------ layout
    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("central")
        self.setCentralWidget(central)
        self.central = central
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.status = W.StatusBar(self.m)
        self.chip_sim = self.status.chip()
        self.chip_clip = self.status.chip()
        self.chip_bus = self.status.chip()
        self.chip_ref = self.status.chip("right")
        self.chip_mode = self.status.chip("right")
        outer.addWidget(self.status)

        body = QHBoxLayout()
        self.body = body
        outer.addLayout(body, 1)
        self._build_plot()
        body.addWidget(self.plot_frame, 1)
        self._build_side()
        body.addWidget(self.side)

        dock_row = QHBoxLayout()
        self.dock_row = dock_row
        dock_row.addStretch(1)
        self.dock = W.ToolDock([[self.actions[n] for n in g] for g in DOCK], self.m)
        dock_row.addWidget(self.dock)
        dock_row.addStretch(1)
        outer.addLayout(dock_row)

        self.toasts = W.Toasts(central, self.m)
        self.toasts.anchor = self.plot_frame
        self.pill = W.Pill(central, self.m)
        self.banner = W.Banner(central, self.m)
        self.help = W.HelpCard(central, self.m)
        self._build_help()

    def _build_plot(self) -> None:
        self.plot_frame = QFrame()
        self.plot_frame.setObjectName("plotFrame")
        lay = QVBoxLayout(self.plot_frame)
        self.plot_lay = lay
        top = QHBoxLayout()
        self.badges: dict[int, W.ClickLabel] = {}
        for c in CHANNELS:
            b = W.ClickLabel("")
            W.styled(b, "badge")
            b.clicked.connect(self._safe(lambda c=c: self._select(c)))
            b.setToolTip(f"Channel {c}: the settings its trace was taken with. Click (or {c}) to select it")
            top.addWidget(b)
            self.badges[c] = b
        top.addStretch(1)
        self.readout = QLabel("")
        self.readout.setObjectName("markerReadout")
        top.addWidget(self.readout)
        lay.addLayout(top)

        self.vb = ScopeViewBox()
        self.plot = pg.PlotWidget(viewBox=self.vb)
        pi = self.plot.getPlotItem()
        pi.hideButtons()
        pi.setMenuEnabled(False)
        for side in ("top", "right"):
            pi.hideAxis(side)
        for side in ("left", "bottom"):
            pi.getAxis(side).enableAutoSIPrefix(False)      # the tick labels carry their units already
        self.vb.disableAutoRange()
        self.grid = pg.PlotDataItem(connect="pairs", skipFiniteCheck=True)
        self.grid_major = pg.PlotDataItem(connect="pairs", skipFiniteCheck=True)
        self.vb.addItem(self.grid)
        self.vb.addItem(self.grid_major)
        self.c_ref = pg.PlotDataItem(skipFiniteCheck=True)
        self.vb.addItem(self.c_ref)
        self.curves: dict[int, pg.PlotDataItem] = {}
        self.ground: dict[int, pg.TextItem] = {}
        for c in CHANNELS:
            curve = pg.PlotDataItem(skipFiniteCheck=True)
            curve.setDownsampling(auto=True, method="peak")
            curve.setClipToView(True)
            self.vb.addItem(curve)
            self.curves[c] = curve
            g = pg.TextItem(f"{c}▶", anchor=(0, 0.5))
            self.vb.addItem(g)
            self.ground[c] = g
        self.trig_line = pg.InfiniteLine(angle=0, movable=True)
        self.trig_line.setZValue(20)
        self.trig_line.sigDragged.connect(self._safe(self._on_trig_drag))
        self.trig_line.sigPositionChangeFinished.connect(self._safe(self._on_trig_released))
        self.vb.addItem(self.trig_line)
        self.trig_label = pg.TextItem("◀T", anchor=(1, 0.5))
        self.vb.addItem(self.trig_label)
        self.trig_time = pg.TextItem("▼", anchor=(0.5, 0))
        self.vb.addItem(self.trig_time)
        self.cursor_lines = []
        for i in (1, 2):
            line = pg.InfiniteLine(angle=90, movable=True, label=str(i),
                                   labelOpts={"position": 0.97, "anchors": [(0.5, 0), (0.5, 0)]})
            line.setZValue(25)
            line.sigPositionChanged.connect(self._safe(self._on_cursor_moved))
            line.hide()
            self.vb.addItem(line)
            self.cursor_lines.append(line)
        lay.addWidget(self.plot, 1)

        bottom = QHBoxLayout()
        self.annot_h = W.label("", "annot")
        self.annot_acq = W.label("", "annot")
        self.annot_trig = W.label("", "annot")
        for w in (self.annot_h, self.annot_acq, self.annot_trig):
            w.setTextFormat(Qt.TextFormat.RichText)
        bottom.addWidget(self.annot_h)
        bottom.addStretch(1)
        bottom.addWidget(self.annot_acq)
        bottom.addStretch(1)
        bottom.addWidget(self.annot_trig)
        lay.addLayout(bottom)

    def _field(self, unit: str, tip: str, commit, step=None) -> W.ValueField:
        f = W.ValueField(unit, tip)
        f.committed.connect(self._safe(commit))
        f.invalid.connect(self._safe(lambda msg: self.toast(msg, "bad")))
        if step is not None:
            f.stepped.connect(self._safe(step))
        return f

    def _action_button(self, name: str) -> QToolButton:
        b = QToolButton()
        b.setDefaultAction(self.actions[name])
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)   # shows the action's icon text (SHORT)
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        W.styled(b, "textAction")
        return b

    def _build_side(self) -> None:
        self.side = QScrollArea()
        self.side.setObjectName("sidePanel")
        self.side.setWidgetResizable(True)
        self.side.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        col = QVBoxLayout(inner)
        self.side_col = col
        self.side.setWidget(inner)

        # acquisition
        c = W.Card("Acquisition", self.m)
        row = QHBoxLayout()
        self.b_run = self._action_button("run_stop")
        row.addWidget(self.b_run)
        row.addWidget(self._action_button("single"))
        row.addWidget(self._action_button("force"))
        row.addStretch(1)
        holder = QWidget()
        holder.setLayout(row)
        row.setContentsMargins(0, 0, 0, 0)
        c.add_wide(holder)
        self.v_status = W.label("—")
        c.add_row("Status", self.v_status)
        self.seg_sweep = W.Segmented([("auto", "Auto"), ("normal", "Normal")],
                                     "Auto: runs untriggered when no trigger comes. Normal: waits for a trigger")
        self.seg_sweep.picked.connect(self._safe(lambda v: self._configure(trigger_sweep=v)))
        c.add_row("Sweep", self.seg_sweep)
        self.v_rate = W.label("—")
        self.v_mem = W.label("—")
        self.v_acq = W.label("—")
        c.add_row("Sample rate", self.v_rate)
        c.add_row("Memory", self.v_mem)
        c.add_row("Mode", self.v_acq)
        self.card_acq = c
        col.addWidget(c)

        # horizontal
        c = W.Card("Horizontal", self.m, "← → · Shift: move")
        self.f_tscale = self._field("s/div", "Time per division (S). Steps 1-2-5",
                                    lambda v: self._configure(timebase_scale=v), lambda d, fine: self._step_tscale(d))
        self.f_pos = self._field("s", "Time at the screen centre, relative to the trigger (Z: 0)",
                                 lambda v: self._configure(timebase_position=v),
                                 lambda d, fine: self._step_position(d, fine))
        c.add_row("Time/div", self.f_tscale)
        c.add_row("Position", self.f_pos)
        self.card_h = c
        col.addWidget(c)

        # trigger
        c = W.Card("Trigger", self.m, "T level · E edge")
        self.seg_src = W.Segmented([(f"CH{i}", f"CH{i}") for i in CHANNELS], "Trigger source")
        self.seg_src.picked.connect(self._safe(lambda v: self._configure(trigger_source=v)))
        self.seg_slope = W.Segmented([("rise", "↑ Rise"), ("fall", "↓ Fall")], "Trigger on the rising or falling edge (E)")
        self.seg_slope.picked.connect(self._safe(lambda v: self._configure(trigger_slope=v)))
        self.f_level = self._field("V", "Trigger level (T). Drag the T line on the plot; Shift+T: 50 %",
                                   lambda v: self._configure(trigger_level=v), lambda d, fine: self._step_level(d, fine))
        lvl = QHBoxLayout()
        lvl.setContentsMargins(0, 0, 0, 0)
        lvl.addWidget(self.f_level, 1)
        lvl.addWidget(self._action_button("trig50"))
        holder = QWidget()
        holder.setLayout(lvl)
        c.add_row("Source", self.seg_src)
        c.add_row("Slope", self.seg_slope)
        c.add_row("Level", holder)
        self.card_trig = c
        col.addWidget(c)

        # channels
        c = W.Card("Channels", self.m, "1-4 select · ↑ ↓ V/div · Shift: move")
        self.ch_rows: dict[int, dict] = {}
        grid = c.grid
        for i in CHANNELS:
            r = 2 * (i - 1)
            show = QPushButton(f"CH{i}")
            show.setCheckable(True)
            show.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            show.setToolTip(f"Show or hide channel {i} (Ctrl+{i}); select it with {i}")
            show.clicked.connect(self._safe(lambda _c=False, i=i: self._toggle_display(i)))
            scale = self._field("V/div", f"Volts per division of channel {i}. Steps 1-2-5",
                                lambda v, i=i: self._configure(**{f"ch{i}_scale": v}),
                                lambda d, fine, i=i: self._step_scale(-d, i))
            offset = self._field("V", f"Offset of channel {i}: the trace sits (V + offset) / (V/div) divisions "
                                      "above the centre", lambda v, i=i: self._configure(**{f"ch{i}_offset": v}),
                                 lambda d, fine, i=i: self._step_offset(d, i, fine))
            for f in (scale, offset):
                f.setMinimumWidth(self.m.px(70))
            coupling = W.Segmented([(k, k) for k in common.COUPLINGS], f"Coupling of channel {i}")
            coupling.picked.connect(self._safe(lambda v, i=i: self._configure(**{f"ch{i}_coupling": v})))
            bw = QPushButton("20 MHz")
            bw.setCheckable(True)
            bw.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            W.styled(bw, "seg")
            bw.setProperty("pos", "only")
            bw.setToolTip(f"Bandwidth limit of channel {i}")
            bw.clicked.connect(self._safe(lambda on, i=i: self._configure(**{f"ch{i}_bwlimit": bool(on)})))
            probe = W.label("", "hint")
            sub = QHBoxLayout()
            sub.setContentsMargins(0, 0, 0, 0)
            sub.addWidget(coupling)
            sub.addWidget(bw)
            sub.addWidget(probe)
            sub.addStretch(1)
            holder = QWidget()
            holder.setLayout(sub)
            grid.addWidget(show, r, 0)
            grid.addWidget(scale, r, 1)
            grid.addWidget(offset, r, 2)
            grid.addWidget(holder, r + 1, 1, 1, 2)
            self.ch_rows[i] = {"show": show, "scale": scale, "offset": offset, "coupling": coupling, "bw": bw,
                               "probe": probe, "holder": holder}
        c.rows = 8
        self.card_ch = c
        col.addWidget(c)

        # measurements
        c = W.Card("Measurements", self.m, "from the traces received")
        self.meas_rows = ("vpp", "vmax", "vmin", "mean", "rms", "freq", "period")
        names = {"vpp": "Vpp", "vmax": "Max", "vmin": "Min", "mean": "Mean", "rms": "RMS", "freq": "Freq",
                 "period": "Period"}
        self.meas_head: dict[int, QLabel] = {}
        self.meas_cells: dict[tuple, QLabel] = {}
        g = c.grid
        g.setColumnStretch(1, 0)
        for j, ch in enumerate(CHANNELS, start=1):
            h = W.label(f"CH{ch}", "colHead")
            h.setAlignment(Qt.AlignmentFlag.AlignRight)
            g.addWidget(h, 0, j)
            self.meas_head[ch] = h
        for r, key in enumerate(self.meas_rows, start=1):
            g.addWidget(W.label(names[key], "fieldLabel"), r, 0)
            for j, ch in enumerate(CHANNELS, start=1):
                cell = W.label("", "value")
                cell.setAlignment(Qt.AlignmentFlag.AlignRight)
                g.addWidget(cell, r, j)
                self.meas_cells[(key, ch)] = cell
        self.meas_note = W.label("", "hint")
        self.meas_note.setWordWrap(True)
        g.addWidget(self.meas_note, len(self.meas_rows) + 1, 0, 1, 5)
        self.card_meas = c
        col.addWidget(c)

        # cursors
        c = W.Card("Cursors", self.m, "C · drag 1 and 2")
        self.cur_vals = {k: W.label("—") for k in ("t1", "t2", "dt", "inv")}
        c.add_row("t1", self.cur_vals["t1"])
        c.add_row("t2", self.cur_vals["t2"])
        c.add_row("Δt", self.cur_vals["dt"])
        c.add_row("1/Δt", self.cur_vals["inv"])
        self.cur_ch: dict[int, QLabel] = {}
        for ch in CHANNELS:
            v = W.label("—")
            self.cur_ch[ch] = v
            c.add_row(f"CH{ch}", v)
        self.card_cur = c
        c.hide()
        col.addWidget(c)

        # instrument
        c = W.Card("Instrument", self.m)
        self.info = {k: W.label("—") for k in ("model", "firmware", "address", "bus", "rate")}
        for w in self.info.values():
            w.setWordWrap(True)
        c.add_row("Model", self.info["model"])
        c.add_row("Firmware", self.info["firmware"])
        c.add_row("Address", self.info["address"])
        c.add_row("insthub", self.info["bus"])
        c.add_row("Traces", self.info["rate"])
        self.card_info = c
        col.addWidget(c)
        col.addStretch(1)
        self.cards = (self.card_acq, self.card_h, self.card_trig, self.card_ch, self.card_meas, self.card_cur,
                      self.card_info)

    def _build_help(self) -> None:
        groups: dict[str, list] = {}
        for name, text, keys, _icon, group, _chk, _hint in ACTIONS:
            if name.startswith(("sel", "show")) and name[-1] in "234":
                continue
            if name in ("sel1", "show1"):
                text = "Select channel 1-4" if name == "sel1" else "Show or hide channel 1-4"
                keys = ["1-4"] if name == "sel1" else ["Ctrl+1-4"]
            groups.setdefault(group, []).append((" ".join(keys[:2]) if len(keys) > 1 and len(keys[1]) <= 6
                                                 else keys[0], text))
        self.help.build([*groups.items(), MOUSE_HELP, FIELD_HELP])

    # ------------------------------------------------------------------ zoom and theme
    def _apply_zoom(self, z: float, announce: bool = True) -> None:
        z = round(min(max(z, 0.5), 2.5), 2)
        self.m.zoom = z
        self.cfg["zoom"] = z
        self._restyle()
        if announce:
            self.toast(f"Interface zoom {round(z * 100)} %")

    def _cycle_theme(self) -> None:
        order = list(theme.MODES)
        self.theme_mode = order[(order.index(self.theme_mode) + 1) % len(order)] if self.theme_mode in order else "system"
        self.cfg["theme"] = self.theme_mode
        self._restyle()
        nxt = order[(order.index(self.theme_mode) + 1) % len(order)]
        what = f"follows the desktop ({theme.NAME} now)" if self.theme_mode == "system" else self.theme_mode
        self.toast(f"Theme {what}. Ctrl+Shift+L: {'follow the desktop' if nxt == 'system' else nxt}")

    def _restyle(self) -> None:
        """Apply the interface zoom and the palette to everything that holds a size or a colour."""
        theme.use(theme.resolve(self.theme_mode))
        app = QApplication.instance()
        app.setPalette(theme.qpalette())
        app.setStyleSheet(theme.stylesheet(self.m))
        px = self.m.px
        dpr = self.devicePixelRatioF() or 1.0
        for name, a in self.actions.items():
            ic = self.action_meta[name][2]
            if ic:
                a.setIcon(icons.icon(ic, px(22), max(dpr, 2.0)))
            self._set_tooltip(name)
        for chip in (self.chip_sim, self.chip_clip, self.chip_bus, self.chip_ref, self.chip_mode):
            chip.refresh()
        self.status.rescale()
        for card in self.cards:
            card.rescale()
        self.dock.rescale()
        self.pill.rescale()
        self.banner.rescale()
        self.body.setContentsMargins(px(12), px(12), px(12), px(6))
        self.body.setSpacing(px(12))
        self.dock_row.setContentsMargins(px(12), px(4), px(12), px(10))
        self.side_col.setContentsMargins(0, 0, px(4), 0)
        self.side_col.setSpacing(px(10))
        self.side.setFixedWidth(px(370))
        self.plot_lay.setContentsMargins(px(12), px(8), px(12), px(8))
        self.plot_lay.setSpacing(px(4))
        self._style_plot()
        self._style_channels()
        self._last_view = None
        self._build_help()
        self._dirty = True

    def _colour(self, c: int) -> str:
        return theme.channel(c, self.family)

    def _style_plot(self) -> None:
        px = self.m.px
        font = QFont()
        font.setPixelSize(self.m.font(12))
        self.plot.setBackground(theme.PLOT_BG)
        pi = self.plot.getPlotItem()
        for side in ("left", "bottom"):
            ax = pi.getAxis(side)
            ax.setPen(pg.mkPen(theme.GRID, width=PLOT_PEN))
            ax.setTextPen(pg.mkPen(theme.SUBTEXT))
            ax.setTickFont(font)
            ax.setStyle(tickTextOffset=px(6))
        self.grid.setPen(pg.mkPen(theme.GRID, width=PLOT_PEN))
        self.grid_major.setPen(pg.mkPen(theme.GRID_MAJOR, width=PLOT_PEN))
        self.c_ref.setPen(pg.mkPen(theme.REFERENCE, width=PLOT_PEN, style=Qt.PenStyle.DashLine))
        small = QFont()
        small.setPixelSize(self.m.font(11))
        small.setBold(True)
        for c in CHANNELS:
            self.ground[c].setFont(small)
            self.ground[c].setColor(self._colour(c))
        for t in (self.trig_label, self.trig_time):
            t.setFont(small)
        for line in self.cursor_lines:
            line.setPen(pg.mkPen(theme.CURSOR, width=PLOT_PEN, style=Qt.PenStyle.DashLine))
            line.setHoverPen(pg.mkPen(theme.ACCENT, width=PLOT_PEN))
            line.label.setColor(theme.CURSOR)
            line.label.setFont(small)
        self._style_trigger()

    def _style_trigger(self) -> None:
        src = common.source_channel(self._target_trigger().get("source"))
        colour = QColor(self._colour(src) if src else theme.SUBTEXT)
        dim = QColor(colour)
        dim.setAlpha(150)
        self.trig_line.setPen(pg.mkPen(dim, width=PLOT_PEN, style=Qt.PenStyle.DashLine))
        self.trig_line.setHoverPen(pg.mkPen(colour, width=PLOT_PEN))
        self.trig_label.setColor(colour)
        self.trig_time.setColor(colour)

    def _style_channels(self) -> None:
        for c, row in self.ch_rows.items():
            col = self._colour(c)
            row["show"].setStyleSheet(
                f"QPushButton {{ color: {col}; font-weight: 600; }}"
                f"QPushButton:checked {{ background: {col}; border: 1px solid {col}; color: {theme.PLOT_BG}; }}")
            self.meas_head[c].setStyleSheet(f"color: {col};")
            self.badges[c].setStyleSheet("")
        self._update_badges()

    # ------------------------------------------------------------------ bus
    def _connect_bus(self) -> None:
        self.subs = {c: self.dev.subscribe(f"ch{c}") for c in CHANNELS}
        self.state_sub = self.dev.subscribe("state")
        self.watchers = [qt.watch(self.subs[c], self._safe(lambda f, c=c: self._on_trace(c, f)), fps=30, parent=self)
                         for c in CHANNELS]
        self.w_state = qt.watch(self.state_sub, self._safe(self._on_state), fps=15, parent=self)
        self._stop = threading.Event()
        self._poller = threading.Thread(target=self._poll_status, name="scopes-gui-status", daemon=True)
        self._poller.start()

    def _poll_status(self) -> None:
        bus = self.dev.bus.with_timeout(3)
        while not self._stop.is_set():
            try:
                self._status, self._bus_error = bus.status(), None
            except Exception as e:
                self._bus_error = f"{type(e).__name__}: {e}"
            self._stop.wait(1.0)

    def _request(self, what: str, fut, done=None) -> None:
        qt.deliver(fut, self._safe(done) if done else None, self._safe(lambda e: self._failed(what, e)))

    def _failed(self, what: str, e: Exception) -> None:
        msg = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
        self.toast(f"{what} failed: {msg}", "bad")
        log.warning("%s failed: %s", what, e)

    def _safe(self, fn):
        """Wrap a slot: an exception is logged (once per 10 s per kind) and shown, never raised into Qt."""
        def run(*args):
            try:
                return fn(*args)
            except Exception as e:
                key = f"{getattr(fn, '__name__', 'slot')}:{type(e).__name__}"
                now = time.monotonic()
                if now - self._errors_logged.get(key, 0) > 10:
                    self._errors_logged[key] = now
                    log.exception("error in %s", key)
                    if hasattr(self, "toasts"):
                        self.toast(f"Internal error ({type(e).__name__}: {e}); see the log", "bad")
        run.__name__ = getattr(fn, "__name__", "slot")
        return run

    # ------------------------------------------------------------------ incoming
    def _on_state(self, frame) -> None:
        st = dict(frame.data or {})
        old = self.state
        self.state = st
        if st.get("family") and st["family"] != self.family:
            self.family = st["family"]
            self._style_plot()
            self._style_channels()
        if "settings" in st and st["settings"] is not self.settings:
            if self.settings and self._ever_connected:
                self._announce_outside_changes(self.settings, st["settings"])
            self.settings = st["settings"]
            self._show_settings()
        if st.get("model") and not st.get("link_error"):
            if not self._ever_connected:
                self._ever_connected = True
                self._initial_live = (bool(st.get("live")), st.get("interval"))
            self._ensure_live()
        self._update_title()
        if old.get("status") != st.get("status"):
            self._dirty = True

    def _ensure_live(self) -> None:
        """The window shows traces only while the device's live task runs: switch it on (and again
        after a server restart), at most every 5 s, never while the device is paused."""
        if self.state.get("live") or self._closing or self._paused():
            return
        if time.monotonic() - self._live_asked_t < 5:
            return
        self._live_asked_t = time.monotonic()
        self._request("Starting the live traces", self.dev.live.future(True, LIVE_INTERVAL))

    def _on_trace(self, c: int, frame) -> None:
        self.frames[c] = frame
        self._dirty = True

    def _announce_outside_changes(self, old: dict, new: dict) -> None:
        """Settings changed by the front panel or another program (not by this window) get a toast."""
        if self._inflight is not None or self._pending:
            return
        a, b = common.flatten(old), common.flatten(new)
        now = time.monotonic()

        def hidden(k: str) -> bool:      # a hidden channel's scale or offset matters to nobody watching
            if not k.startswith("ch") or k.endswith("_display"):
                return False
            return not new.get("channels", {}).get(k[2:].split("_")[0], {}).get("display")

        changed = [k for k in b if k in a and not _close(a[k], b[k]) and now - self._recent.get(k, -99) > 3
                   and not hidden(k)]
        for k in changed[:3]:
            self.toast(f"{label_of(k)} changed on the scope or by another program: "
                       f"{format_setting(k, a[k])} → {format_setting(k, b[k])}", "info")

    # ------------------------------------------------------------------ settings in the panel
    def _n_channels(self) -> int:
        return len(self.settings.get("channels", {})) or 4

    def _show_settings(self) -> None:
        s = self.settings
        if not s:
            return
        busy = set((self._inflight or {}) | self._pending)
        tb, tr, acq = s.get("timebase", {}), s.get("trigger", {}), s.get("acquisition", {})
        if "timebase_scale" not in busy and "scale" in tb:
            self.f_tscale.show_value(f"{units.format_si(tb['scale'], 's')}/div")
            self.f_tscale.set_state("")
        if "timebase_position" not in busy and "position" in tb:
            self.f_pos.show_value(units.format_time(tb["position"]))
            self.f_pos.set_state("")
        if "trigger_level" not in busy and tr.get("level") is not None:
            self.f_level.show_value(units.format_volts(tr["level"]))
            self.f_level.set_state("")
        if "trigger_sweep" not in busy:
            self.seg_sweep.set_value(tr.get("sweep"))
            self.seg_sweep.set_pending(False)
        if "trigger_source" not in busy:
            self.seg_src.set_value(tr.get("source"))
        if "trigger_slope" not in busy:
            self.seg_slope.set_value(tr.get("slope"))
        n = self._n_channels()
        for c in CHANNELS:
            self.seg_src.buttons[f"CH{c}"].setVisible(c <= n)
        self.v_rate.setText(units.format_rate(acq.get("sample_rate")))
        self.v_mem.setText(units.format_points(acq.get("memory_depth")))
        avg = f" ({acq['averages']})" if acq.get("type") == "average" and acq.get("averages") else ""
        self.v_acq.setText(f"{acq.get('type', '—')}{avg}")
        for c, row in self.ch_rows.items():
            ch = s.get("channels", {}).get(str(c))
            visible = ch is not None
            for w in (row["show"], row["scale"], row["offset"], row["holder"]):
                w.setVisible(visible)
            for w in (self.meas_head[c], *(self.meas_cells[(k, c)] for k in self.meas_rows), self.cur_ch[c]):
                w.setVisible(visible)
            if not visible:
                continue
            if f"ch{c}_display" not in busy:
                row["show"].setChecked(bool(ch.get("display")))
            if f"ch{c}_scale" not in busy:
                row["scale"].show_value(f"{units.format_si(ch['scale'], 'V')}/div")
                row["scale"].set_state("")
            if f"ch{c}_offset" not in busy:
                row["offset"].show_value(units.format_volts(ch["offset"]))
                row["offset"].set_state("")
            if f"ch{c}_coupling" not in busy:
                row["coupling"].set_value(ch.get("coupling"))
            if f"ch{c}_bwlimit" not in busy:
                row["bw"].setChecked(bool(ch.get("bwlimit")))
            probe = ch.get("probe")
            row["probe"].setText(f"probe {probe:g}×" if probe else "")
            row["probe"].setToolTip("The probe ratio set on the scope: volts are at the probe tip only if it "
                                    "matches the probe. Set it on the instrument.")
        self._style_trigger()
        self._dirty = True

    def _target_channel(self, c: int) -> dict:
        """Channel c as it will be: the settings, with the changes on their way applied."""
        ch = dict(self.settings.get("channels", {}).get(str(c), {}))
        for src in (self._inflight or {}, self._pending):
            for k in common.CHANNEL_KEYS:
                if f"ch{c}_{k}" in src:
                    ch[k] = src[f"ch{c}_{k}"]
        return ch

    def _target_timebase(self) -> dict:
        tb = dict(self.settings.get("timebase", {}))
        for src in (self._inflight or {}, self._pending):
            for k in ("scale", "position"):
                if f"timebase_{k}" in src:
                    tb[k] = src[f"timebase_{k}"]
        return tb

    def _target_trigger(self) -> dict:
        tr = dict(self.settings.get("trigger", {}))
        for src in (self._inflight or {}, self._pending):
            for k in ("source", "level", "slope", "sweep"):
                if f"trigger_{k}" in src:
                    tr[k] = src[f"trigger_{k}"]
        return tr

    def _screen(self) -> tuple[int, int]:
        scr = self.settings.get("screen", {})
        return int(scr.get("h_divs", 10)), int(scr.get("v_divs", 8))

    # ------------------------------------------------------------------ changing settings
    def _configure(self, undo: bool = True, **kw) -> None:
        """Send settings to the scope; requests made while one is on its way are merged (the
        last value of each setting wins), so ten arrow presses become one or two commands."""
        if not kw or not self.settings:
            return
        if undo:
            flat = common.flatten(self.settings)
            snap = {k: flat[k] for k in kw if k in flat}
            if snap:
                self.undo_stack.append(snap)
                del self.undo_stack[:-50]
                self.actions["undo"].setEnabled(self._connected())   # now, not at the next tick
        self._pending.update(kw)
        now = time.monotonic()
        for k in kw:
            self._recent[k] = now
            self._mark_pending(k, True)
        if self._inflight is None:
            self._send_pending()
        self._dirty = True

    def _mark_pending(self, key: str, on: bool) -> None:
        field = self._field_for(key)
        if isinstance(field, W.ValueField):
            field.set_state("pending" if on else "")
        elif isinstance(field, W.Segmented):
            field.set_pending(on)

    def _field_for(self, key: str):
        if key.startswith("ch"):
            c, k = key[2:].split("_", 1)
            row = self.ch_rows.get(int(c), {})
            return {"scale": row.get("scale"), "offset": row.get("offset"), "coupling": row.get("coupling")}.get(k)
        return {"timebase_scale": self.f_tscale, "timebase_position": self.f_pos, "trigger_level": self.f_level,
                "trigger_sweep": self.seg_sweep, "trigger_source": self.seg_src,
                "trigger_slope": self.seg_slope}.get(key)

    def _send_pending(self) -> None:
        kw, self._pending = self._pending, {}
        self._inflight = kw
        qt.deliver(self.dev.configure.future(**kw), self._safe(lambda s: self._configured(kw, s)),
                   self._safe(lambda e: self._configure_failed(kw, e)))

    def _configured(self, kw: dict, s: dict) -> None:
        self._inflight = None
        self.settings = s
        for k in kw:
            if k not in self._pending:
                self._mark_pending(k, False)
        self._show_settings()
        self._report_coercion(kw, s)
        if self._pending:
            self._send_pending()
        self._dirty = True

    def _configure_failed(self, kw: dict, e: Exception) -> None:
        self._inflight = None
        for k in kw:
            if k not in self._pending:
                self._mark_pending(k, False)
            f = self._field_for(k)
            if isinstance(f, W.ValueField):
                f.set_state("error")
        self._failed("Changing " + ", ".join(label_of(k) for k in kw), e)
        self._show_settings()
        if self._pending:
            self._send_pending()
        self._dirty = True

    def _report_coercion(self, kw: dict, s: dict) -> None:
        got = common.flatten(s)
        for k, asked in kw.items():
            if k not in got or isinstance(asked, bool):
                continue
            a = common.norm_source(asked) if k == "trigger_source" else asked
            if not _close(a, got[k], 1e-4, 1e-9):
                self.toast(f"{label_of(k)} is {format_setting(k, got[k])}: the scope's nearest to the "
                           f"{format_setting(k, asked)} asked", "warn")

    def _undo(self) -> None:
        if not self.undo_stack:
            self.toast("Nothing to undo", "warn")
            return
        snap = self.undo_stack.pop()
        self._configure(undo=False, **snap)
        self.toast("Back to " + ", ".join(f"{label_of(k)} {format_setting(k, v)}" for k, v in snap.items()))

    def _select(self, c: int) -> None:
        if c > self._n_channels():
            self.toast(f"This scope has no channel {c}", "warn")
            return
        self.active = c
        if not self._target_channel(c).get("display"):
            self._configure(**{f"ch{c}_display": True})
        self._update_badges()
        self._last_view = None
        self._dirty = True

    def _toggle_display(self, c: int) -> None:
        if c > self._n_channels():
            return
        on = not self._target_channel(c).get("display")
        self._configure(**{f"ch{c}_display": on})
        if on:
            self.active = c
        elif c == self.active:               # the left axis and the keys move to a channel still shown
            shown = [i for i in range(1, self._n_channels() + 1) if i != c and self._target_channel(i).get("display")]
            if shown:
                self.active = shown[0]
        self._update_badges()
        self._last_view = None

    def _step_scale(self, direction: int, c: int | None = None) -> None:
        c = c or self.active
        ch = self._target_channel(c)
        if "scale" in ch:
            self._configure(**{f"ch{c}_scale": common.step_125(ch["scale"], direction)})

    def _step_offset(self, direction: int, c: int | None = None, fine: bool = False) -> None:
        c = c or self.active
        ch = self._target_channel(c)
        if "scale" in ch:
            step = ch["scale"] * (0.1 if fine else 1.0)
            self._configure(**{f"ch{c}_offset": ch["offset"] + direction * step})

    def _step_tscale(self, direction: int) -> None:
        tb = self._target_timebase()
        if "scale" in tb:
            self._configure(timebase_scale=common.step_125(tb["scale"], direction))

    def _step_position(self, direction: int, fine: bool = False) -> None:
        tb = self._target_timebase()
        if "scale" in tb:
            step = tb["scale"] * (0.1 if fine else 1.0)
            self._configure(timebase_position=tb["position"] + direction * step)

    def _step_level(self, direction: int, fine: bool) -> None:
        tr = self._target_trigger()
        c = common.source_channel(tr.get("source"))
        if c is None or tr.get("level") is None:
            return
        scale = self._target_channel(c).get("scale", 1.0)
        self._configure(trigger_level=tr["level"] + direction * scale * (0.02 if fine else 0.2))

    def _toggle_slope(self) -> None:
        cur = self._target_trigger().get("slope")
        self._configure(trigger_slope="fall" if cur == "rise" else "rise")

    def _trigger_50(self) -> None:
        tr = self._target_trigger()
        c = common.source_channel(tr.get("source"))
        f = self.frames.get(c) if c else None
        if f is None:
            self.toast(f"No trace of the trigger source {tr.get('source') or '?'} yet: show it, or wait for a trace",
                       "warn")
            return
        self._configure(trigger_level=round(analysis.level_50(f.data), 6))

    def _edit(self, field) -> None:
        if field is not None and field.isVisible():
            field.setFocus()
        elif field is not None:
            self.toast("Show the settings panel (I) to type a value", "warn")

    def _run_stop(self) -> None:
        running = self.state.get("status") not in ("stopped", None)
        self._run_control("stop" if running else "run")

    def _run_control(self, what: str) -> None:
        if not self._connected():
            return
        names = {"run": "Run", "stop": "Stop", "single": "Single", "force_trigger": "Force trigger"}
        if what == "run" and self.family == "siglent" and not self.settings.get("trigger", {}).get("sweep"):
            self.toast("Running in auto sweep: the Siglent was stopped when the window connected, and a stopped "
                       "Siglent does not say which sweep it had", "warn")
        self._request(names[what], getattr(self.dev, what).future(), lambda status: self._ran(status))

    def _ran(self, status) -> None:
        if status:
            self.state = {**self.state, "status": status}
        self._update_status()

    # ------------------------------------------------------------------ mouse on the plot
    def _on_trig_drag(self, line) -> None:
        self._trig_dragging = True
        tr = self._target_trigger()
        c = common.source_channel(tr.get("source"))
        if c is None:
            return
        ch = self._target_channel(c)
        v = analysis.from_divisions(line.value(), ch["scale"], ch["offset"])
        self.pill.show_text(f"Trigger level {units.format_volts(v)} · release to set", self.plot)
        self._place_trigger_label(line.value())

    def _on_trig_released(self, line) -> None:
        if not self._trig_dragging:
            return
        self._trig_dragging = False
        tr = self._target_trigger()
        c = common.source_channel(tr.get("source"))
        if c is None:
            return
        ch = self._target_channel(c)
        self._configure(trigger_level=round(analysis.from_divisions(line.value(), ch["scale"], ch["offset"]), 6))

    def _on_cursor_moved(self, _line=None) -> None:
        if self.cursor_t is not None:
            self.cursor_t = [float(line.value()) for line in self.cursor_lines]

    def _toggle_cursors(self) -> None:
        on = self.actions["cursors"].isChecked()
        if on:
            tb = self._target_timebase()
            h, _v = self._screen()
            if self.cursor_t is None and "scale" in tb:
                self.cursor_t = [tb["position"] - h / 4 * tb["scale"], tb["position"] + h / 4 * tb["scale"]]
            for line, t in zip(self.cursor_lines, self.cursor_t or [0, 0]):
                line.setValue(t)
                line.show()
        else:
            for line in self.cursor_lines:
                line.hide()
        self.card_cur.setVisible(on)

    def _store_reference(self) -> None:
        f = self.frames.get(self.active)
        if f is None:
            self.toast(f"No trace of CH{self.active} to keep yet", "warn")
            return
        v = np.array(f.data, dtype=np.float32)
        self.reference = {"channel": self.active, "t": f.meta["t0"] + f.meta["dt"] * np.arange(v.size), "v": v}
        self.toast(f"Reference: CH{self.active} kept, dashed. Shift+B removes it")
        self._dirty = True

    def _remove_reference(self) -> None:
        self.reference = None
        self._dirty = True

    # ------------------------------------------------------------------ drawing
    def _render_if_dirty(self) -> None:
        if self._dirty:
            self._dirty = False
            self._render()

    def _paused(self) -> dict | None:
        """{"by", "since", ...} while another program has paused the device on insthub, else None."""
        return (self._status or {}).get("paused")

    def _offline(self) -> bool:
        return bool((self._bus_error and not self.hosted) or self._paused() or self.state.get("link_error"))

    def _connected(self) -> bool:
        return bool(self.state.get("model")) and not self._offline()

    def _trace_x(self, c: int, f) -> np.ndarray:
        key = (f.seq, f.meta.get("t0"), f.meta.get("dt"), len(f.data))
        cached = self._xcache.get(c)
        if cached is None or cached[0] != key:
            x = f.meta["t0"] + f.meta["dt"] * np.arange(len(f.data))
            self._xcache[c] = (key, x)
            return x
        return cached[1]

    def _render(self) -> None:
        if not self.settings:
            return
        h_divs, v_divs = self._screen()
        tb = self._target_timebase()
        if "scale" not in tb:
            return
        hs, pos = float(tb["scale"]), float(tb["position"])
        left, right = pos - h_divs / 2 * hs, pos + h_divs / 2 * hs
        self._apply_view(left, right, hs, h_divs, v_divs)
        offline = self._offline()
        for c in CHANNELS:
            curve, f, ch = self.curves[c], self.frames.get(c), self._target_channel(c)
            g = self.ground[c]
            if not ch.get("display") or "scale" not in ch:
                curve.setData([], [])
                g.hide()
                continue
            y0 = ch["offset"] / ch["scale"]
            edge = v_divs / 2
            g.setText(f"{c}▶" if abs(y0) <= edge else (f"{c}▲" if y0 > 0 else f"{c}▼"))
            g.setPos(left, max(-edge + 0.25, min(edge - 0.25, y0)))
            g.show()
            if f is None:
                curve.setData([], [])
                continue
            m = f.meta
            stale = offline or not all(_close(m.get(k), want, 1e-6) for k, want in
                                       (("scale", ch["scale"]), ("offset", ch["offset"]),
                                        ("h_scale", hs), ("h_position", pos)))
            colour = QColor(self._colour(c))
            if stale:
                colour.setAlpha(STALE_ALPHA)
            curve.setPen(pg.mkPen(colour, width=PLOT_PEN))
            y = analysis.to_divisions(f.data, ch["scale"], ch["offset"])
            curve.setData(self._trace_x(c, f), y)
        if self.reference is not None:
            ch = self._target_channel(self.reference["channel"])
            if "scale" in ch:
                self.c_ref.setData(self.reference["t"], analysis.to_divisions(self.reference["v"], ch["scale"],
                                                                              ch["offset"]))
        else:
            self.c_ref.setData([], [])
        self._render_trigger(left, right, v_divs)
        self._update_badges()
        self._update_annotations()

    def _render_trigger(self, left: float, right: float, v_divs: int) -> None:
        tr = self._target_trigger()
        c = common.source_channel(tr.get("source"))
        ch = self._target_channel(c) if c else {}
        if c is None or "scale" not in ch or tr.get("level") is None:
            self.trig_line.hide()
            self.trig_label.hide()
        else:
            y = (tr["level"] + ch["offset"]) / ch["scale"]
            if not self._trig_dragging:
                self.trig_line.blockSignals(True)
                self.trig_line.setValue(y)
                self.trig_line.blockSignals(False)
                self._place_trigger_label(y)
            self.trig_line.show()
            self.trig_label.show()
        edge = v_divs / 2
        if left <= 0 <= right:
            self.trig_time.setText("▼")
            self.trig_time.setAnchor((0.5, 0))
            self.trig_time.setPos(0, edge)
        elif 0 < left:
            self.trig_time.setText("◀T")
            self.trig_time.setAnchor((0, 0))
            self.trig_time.setPos(left, edge)
        else:
            self.trig_time.setText("T▶")
            self.trig_time.setAnchor((1, 0))
            self.trig_time.setPos(right, edge)

    def _place_trigger_label(self, y: float) -> None:
        h_divs, v_divs = self._screen()
        tb = self._target_timebase()
        right = tb.get("position", 0) + h_divs / 2 * tb.get("scale", 1)
        edge = v_divs / 2
        self.trig_label.setText("◀T" if abs(y) <= edge else ("▲T" if y > 0 else "▼T"))
        self.trig_label.setPos(right, max(-edge + 0.25, min(edge - 0.25, y)))

    def _apply_view(self, left: float, right: float, hs: float, h_divs: int, v_divs: int) -> None:
        ch = self._target_channel(self.active)
        key = (left, right, h_divs, v_divs, self.m.zoom, self.active, ch.get("scale"), ch.get("offset"), theme.NAME,
               self.family)
        if key == self._last_view:
            return
        self._last_view = key
        pad_x = (right - left) * 0.003
        self.vb.setRange(xRange=(left - pad_x, right + pad_x), yRange=(-v_divs / 2 - 0.12, v_divs / 2 + 0.12),
                         padding=0)
        # graticule: every division, and the centre lines with ticks every fifth of a division
        xs = [left + i * hs for i in range(h_divs + 1)]
        ys = [-v_divs / 2 + j for j in range(v_divs + 1)]
        gx, gy = [], []
        for x in xs:
            gx += [x, x]
            gy += [-v_divs / 2, v_divs / 2]
        for y in ys:
            gx += [left, right]
            gy += [y, y]
        self.grid.setData(np.array(gx), np.array(gy))
        mid_x = (left + right) / 2
        mx, my = [left, right, mid_x, mid_x], [0, 0, -v_divs / 2, v_divs / 2]
        for i in range(h_divs * 5 + 1):
            x = left + i * hs / 5
            mx += [x, x]
            my += [-0.07, 0.07]
        for j in range(v_divs * 5 + 1):
            y = -v_divs / 2 + j / 5
            mx += [mid_x - 0.07 * hs, mid_x + 0.07 * hs]
            my += [y, y]
        self.grid_major.setData(np.array(mx), np.array(my))
        pi = self.plot.getPlotItem()
        scale = units.prefix_for(max(abs(left), abs(right)))
        every = 2 if h_divs > 10 else 1
        pi.getAxis("bottom").setTicks([[(x, units.format_si(x, "s", 4, scale) if i % every == 0 else "")
                                        for i, x in enumerate(xs)], []])
        pi.getAxis("bottom").setLabel("Time from the trigger", color=theme.SUBTEXT,
                                      **{"font-size": f"{self.m.font(12)}px"})
        if "scale" in ch:
            vscale = units.prefix_for(max(abs(analysis.from_divisions(v_divs / 2, ch["scale"], ch["offset"])),
                                          abs(analysis.from_divisions(-v_divs / 2, ch["scale"], ch["offset"]))))
            ticks = [(y, units.format_si(analysis.from_divisions(y, ch["scale"], ch["offset"]), "V", 4, vscale))
                     for y in ys]
            ax = pi.getAxis("left")
            ax.setTicks([ticks, []])
            colour = self._colour(self.active)
            ax.setTextPen(pg.mkPen(colour))
            ax.setLabel(f"CH{self.active}", color=colour, **{"font-size": f"{self.m.font(12)}px"})

    def _update_badges(self) -> None:
        """Above the plot: each shown channel's settings, as its trace was taken (from the frame)."""
        n = self._n_channels()
        for c, b in self.badges.items():
            ch = self._target_channel(c)
            if c > n or not ch.get("display"):
                b.hide()
                continue
            f = self.frames.get(c)
            src = f.meta if f is not None else ch
            col = self._colour(c)
            parts = [f"<b>CH{c}</b>", f"{units.format_si(src.get('scale'), 'V')}/div",
                     f"offset {units.format_volts(src.get('offset'))}", str(src.get("coupling") or ch.get("coupling"))]
            if src.get("bwlimit") or ch.get("bwlimit"):
                parts.append("BW 20M")
            probe = src.get("probe") or ch.get("probe")
            if probe and probe != 1:
                parts.append(f"{probe:g}×")
            b.setText("&nbsp;&nbsp;".join(parts))
            selected = c == self.active
            b.setStyleSheet(f"color: {col}; background: {theme.SURFACE_2 if selected else 'transparent'};"
                            f"border: 1px solid {col if selected else 'transparent'};")
            b.show()

    def _newest_frame(self):
        f = self.frames.get(self.active)
        if f is not None:
            return f
        frames = [fr for c, fr in self.frames.items() if self._target_channel(c).get("display")]
        return max(frames, key=lambda fr: fr.time, default=None)

    def _update_annotations(self) -> None:
        sub = theme.SUBTEXT

        def kv(k, v):
            return f"<span style='color:{sub}'>{k}</span>&nbsp;{v}"

        f = self._newest_frame()
        m = f.meta if f is not None else {}
        s = self.settings
        tb, tr, acq = s.get("timebase", {}), s.get("trigger", {}), s.get("acquisition", {})
        hs = m.get("h_scale", tb.get("scale"))
        pos = m.get("h_position", tb.get("position"))
        self.annot_h.setText("&nbsp;&nbsp;&nbsp;".join([kv("Time", f"{units.format_si(hs, 's')}/div"),
                                                        kv("Position", units.format_time(pos))]))
        rate = m.get("sample_rate", acq.get("sample_rate"))
        n = len(f.data) if f is not None else None
        mem = m.get("memory_depth", acq.get("memory_depth"))
        pts = units.format_points(n) + (f" of {units.format_points(mem)}" if n and mem and mem != n else "")
        self.annot_acq.setText("&nbsp;&nbsp;&nbsp;".join([kv("Sampling", units.format_rate(rate)),
                                                          kv("Record", pts if n else "—")]))
        src = m.get("trigger_source", tr.get("source")) or "—"
        slope = SLOPE_TEXT.get(m.get("trigger_slope", tr.get("slope")), "")
        sweep = m.get("trigger_sweep", tr.get("sweep")) or "—"
        c = common.source_channel(src)
        src_html = f"<span style='color:{self._colour(c)}'>{src}</span>" if c else src
        self.annot_trig.setText(kv("Trigger", f"{src_html} {slope} {units.format_volts(m.get('trigger_level', tr.get('level')))}"
                                              f"&nbsp;&nbsp;{sweep}"))

    # ------------------------------------------------------------------ the tick: readouts, status, health
    def _on_tick(self) -> None:
        self._keep_open()
        self.toasts.reposition()
        self._update_measurements()
        self._update_cursors()
        self._update_status()
        self._update_health()
        self._update_enabled()

    def _keep_open(self) -> None:
        """A server with lazy = true opens the scope only when asked, and so does one whose scope was
        off when it started.  Until the scope has answered once, ask every few seconds (a settings read
        opens it); its state then says it is there, or why not."""
        if self._ever_connected or self._opening or self._closing or self._paused() \
                or (self._bus_error and not self.hosted):
            return
        if time.monotonic() - self._open_t < OPEN_RETRY_S:
            return
        self._opening = True

        def done(_result=None):
            self._opening, self._open_t = False, time.monotonic()

        qt.deliver(self.dev.settings.future(), self._safe(done), self._safe(done))

    def _update_measurements(self) -> None:
        notes = []
        for c in CHANNELS:
            f = self.frames.get(c)
            shown = self._target_channel(c).get("display")
            if f is None or not shown:
                for k in self.meas_rows:
                    self.meas_cells[(k, c)].setText("—" if shown else "")
                continue
            if self._meas_seq.get(c) != f.seq:
                self._meas_seq[c] = f.seq
                self.meas[c] = analysis.measure(f.data, f.meta["dt"])
            r = self.meas[c]
            clip = f.meta.get("clipped")
            for k in self.meas_rows:
                cell = self.meas_cells[(k, c)]
                value = r.get(k)
                if k in ("freq",):
                    text = units.format_freq(value, 4)
                elif k == "period":
                    text = units.format_time(value, 4)
                else:
                    text = units.format_volts(value, 4)
                bound = ""
                if clip and k in ("vpp", "rms") or (k == "vmax" and clip in ("high", "both")):
                    bound = "≥ "
                elif k == "vmin" and clip in ("low", "both"):
                    bound = "≤ "
                warn = bool(clip) and k in ("vpp", "vmax", "vmin", "mean", "rms")
                cell.setText(bound + text)
                W.styled(cell, "valueWarn" if warn else "value")
                W.repolish(cell)
                cell.setToolTip("The trace is clipped at the ADC limit: the true value is beyond this one"
                                if warn else ("Fewer than two rising edges on screen" if k in ("freq", "period")
                                              and not r.get("cycles") else ""))
            if clip:
                notes.append(f"CH{c} is clipped")
        f = self._newest_frame()
        what = (f"{units.format_points(len(f.data))} per trace, as received; the scope's own measurements use its "
                "full memory") if f is not None else ""
        self.meas_note.setText(" · ".join([*notes, what]) if notes else what)

    def _update_cursors(self) -> None:
        if self.cursor_t is None or not self.actions["cursors"].isChecked():
            self.readout.setText("")
            return
        t1, t2 = self.cursor_t
        dt = t2 - t1
        self.cur_vals["t1"].setText(units.format_time(t1))
        self.cur_vals["t2"].setText(units.format_time(t2))
        self.cur_vals["dt"].setText(units.format_time(dt, sign=True))
        self.cur_vals["inv"].setText(units.format_freq(1 / abs(dt), 4) if dt else "—")
        parts = [f"<span style='color:{theme.SUBTEXT}'>Δt</span>&nbsp;{units.format_time(dt, sign=True)}"]
        for c, lab in self.cur_ch.items():
            f = self.frames.get(c)
            if f is None or not self._target_channel(c).get("display"):
                lab.setText("—")
                continue
            v1 = analysis.value_at(f.meta["t0"], f.meta["dt"], f.data, t1)
            v2 = analysis.value_at(f.meta["t0"], f.meta["dt"], f.data, t2)
            lab.setText(f"{units.format_volts(v1)} → {units.format_volts(v2)}  (Δ {units.format_volts(v2 - v1, sign=True)})")
            if c == self.active:
                parts.append(f"<span style='color:{self._colour(c)}'>CH{c} ΔV</span>&nbsp;"
                             f"{units.format_volts(v2 - v1, sign=True)}")
        self.readout.setText("&nbsp;&nbsp;&nbsp;".join(parts))

    def _update_title(self) -> None:
        st = self.state
        name = self._model_name()
        title = f"{name} oscilloscope" + (" (simulated)" if st.get("simulated") else "") + f" · insthub {self.bus_name}"
        if self.windowTitle() != title:
            self.setWindowTitle(title)

    def _model_name(self) -> str:
        st = self.state
        vendor = (st.get("vendor") or "").split()[0].capitalize() if st.get("vendor") else ""
        model = st.get("model") or "Oscilloscope"
        return f"{vendor} {model}".strip()

    def _update_status(self) -> None:
        st = self.state
        offline = self._offline()
        status = st.get("status")
        paused = self._paused()
        if not st.get("model"):
            dot = theme.WARN if not st.get("link_error") else theme.BAD
        elif paused:
            dot = theme.WARN
        elif offline:
            dot = theme.BAD
        else:
            dot = theme.GOOD if status in ("triggered", "auto", "running") else theme.WARN if status == "waiting" \
                else theme.MUTED
        self.status.dot.set_colour(dot)
        self.status.name.setText(self._model_name())
        self.status.sub.setText(st.get("address", ""))
        self.chip_sim.show_as("Simulated scope" if st.get("simulated") else None, "warn",
                              "No hardware: test signals from scopes/drivers/simulated.py. Not a measurement.")
        clipped = [f"CH{c}" for c, f in sorted(self.frames.items())
                   if f.meta.get("clipped") and self._target_channel(c).get("display")]
        self.chip_clip.show_as(f"{', '.join(clipped)} clipped · V/div or offset" if clipped else None, "warn",
                               "Part of the trace is at the limit of the scope's ADC: the signal goes beyond. "
                               "Raise the V/div (↓) or move the trace (Shift+↑ ↓).")
        self.chip_bus.show_as(f"insthub {self.bus_name}", "neutral",
                              f"Scripts can use the scope meanwhile: insthub call {self.bus_name} settings, "
                              f"insthub.device('{self.bus_name}')")
        self.chip_ref.show_as(f"Reference CH{self.reference['channel']}" if self.reference else None, "accent")
        if paused:
            self.chip_mode.show_as(f"Paused by {paused.get('by') or 'another program'}", "warn",
                                   f"Paused on insthub. insthub resume {self.bus_name} continues.")
        elif offline and self._ever_connected:
            self.chip_mode.show_as("Disconnected", "bad")
        elif status in STATUS_TEXT:
            text, variant = STATUS_TEXT[status]
            self.chip_mode.show_as(text, variant)
        else:
            self.chip_mode.show_as(None)
        running = status not in ("stopped", None)
        a = self.actions["run_stop"]
        if a.isChecked() != running:
            a.blockSignals(True)
            a.setChecked(running)
            a.blockSignals(False)
        self.v_status.setText("— (not connected)" if offline else STATUS_TEXT.get(status, (status or "—", ""))[0])
        rate = st.get("rate")
        self.status.rate.setText("" if offline or rate is None else f"{rate:g} traces/s")
        hosted = "hosted by this window" if self.hosted else "served by another program"
        self.info["model"].setText(f"{self._model_name()}" + ("  (simulated)" if st.get("simulated") else ""))
        self.info["firmware"].setText(st.get("firmware") or "—")
        self.info["address"].setText(st.get("address") or "—")
        self.info["bus"].setText(f"'{self.bus_name}', {hosted}")
        self.info["rate"].setText("—" if rate is None else f"{rate:g} per second per channel")

    def _update_health(self) -> None:
        st = self.state
        anchor = self.plot              # over the graticule, never over the labels that describe the data
        offline = self._offline()
        if offline != self._was_offline:          # dim (or undim) the traces now, not at the next frame
            self._was_offline = offline
            self._dirty = True
        addr = st.get("address") or "its address"
        who = ("The simulated scope" if st.get("simulated")
               else f"The {self._model_name() if st.get('model') else 'oscilloscope'} at {addr}")
        if self._bus_error and not self.hosted:
            self.banner.show_message(
                f"Lost the bus server for '{self.bus_name}'",
                "The window reconnects by itself when the server is back. The last traces are dimmed.",
                f"Is the scopes server still running? Check with: insthub list   ({self._bus_error})", anchor)
            self.pill.hide()
            return
        paused = self._paused()
        if paused:
            since = time.strftime("%H:%M", time.localtime(paused.get("since") or time.time()))
            self.banner.show_message(
                f"Paused by {paused.get('by') or 'another program'} since {since}",
                "The scope is closed and free for other software (EasyScopeX, the vendor's web page). Nothing "
                "is sent to it until the pause ends. The last traces are dimmed.",
                f"To continue: insthub resume {self.bus_name}, or Resume on its page in insthub gui.", anchor, "warn")
            self.pill.hide()
            return
        err = st.get("link_error")
        if err:
            if self._ever_connected:
                title = f"{who} is not responding"
                body = "insthub retries every few seconds; the scope keeps its settings. The last traces are dimmed."
            else:
                title = f"Could not open {who[0].lower() + who[1:]}"
                body = "insthub retries every few seconds."
            if st.get("simulated"):
                hint = "The simulated scope was unplugged (sim_model.unplugged = True)."
            elif self.family == "siglent":
                hint = ("Check that it is on and its LAN cable is in. The Siglent takes ONE LAN client: close "
                        "EasyScopeX and other programs. If it refuses everything, switch its LAN off and on "
                        "(Utility > IO) or power-cycle it.")
            else:
                hint = "Check that it is switched on and its LAN cable is in, then wait."
            self.banner.show_message(title, body, f"{hint}\n({err})", anchor)
            self.pill.hide()
            self._dirty = True
            return
        if st.get("model") and not st.get("common", True):
            self.banner.show_message(f"{who} has no common settings interface",
                                     "Its driver has no settings()/configure() in the words of scopes.common, so "
                                     "this window cannot show or change its settings.",
                                     "Add them to the driver (see docs/gui.md, Adding a scope).", anchor, "warn")
            self.pill.hide()
            return
        self.banner.hide()
        if not st.get("model"):
            self.pill.show_text(f"Connecting to the scope at {addr}…", anchor)
        elif self._inflight is not None or self._pending:
            names = ", ".join(label_of(k) for k in (self._inflight or self._pending))
            self.pill.show_text(f"Setting {names}…", anchor)
        elif self._trig_dragging:
            pass
        elif not any(self._target_channel(c).get("display") for c in range(1, self._n_channels() + 1)):
            self.pill.show_text("No channel is shown · 1-4 shows one", anchor)
        elif not self.frames and st.get("status") == "waiting":
            self.pill.show_text("Waiting for the first trigger · F forces one", anchor)
        elif not self.frames and st.get("note"):
            self.pill.show_text(st["note"].split(". ")[0], anchor)
        else:
            self.pill.hide()

    def _update_enabled(self) -> None:
        connected = self._connected()
        have = bool(self.frames)
        for n in ("run_stop", "single", "force", "scale_down", "scale_up", "offset_up", "offset_down", "tscale_down",
                  "tscale_up", "pos_earlier", "pos_later", "pos_zero", "slope", "trig50",
                  *[f"sel{c}" for c in CHANNELS], *[f"show{c}" for c in CHANNELS]):
            self.actions[n].setEnabled(connected)
        self.actions["undo"].setEnabled(connected and bool(self.undo_stack))
        for n in ("save", "copy", "reference"):
            self.actions[n].setEnabled(have)
        self.actions["reference_off"].setEnabled(self.reference is not None)
        for w in (self.f_tscale, self.f_pos, self.f_level, self.seg_sweep, self.seg_src, self.seg_slope):
            w.setEnabled(connected)
        for row in self.ch_rows.values():
            for k in ("show", "scale", "offset", "coupling", "bw"):
                row[k].setEnabled(connected)
        self.trig_line.setMovable(connected)

    # ------------------------------------------------------------------ output
    def _save(self, base: Path | None = None) -> None:
        frames = {c: f for c, f in sorted(self.frames.items()) if self._target_channel(c).get("display")}
        if not frames:
            self.toast("Nothing to save yet: no trace has arrived", "warn")
            return
        st = self.state
        sim = bool(st.get("simulated"))
        stamp = datetime.now()
        if base is None:
            base = DATA_DIR / f"scope_{self.bus_name}_{stamp:%Y%m%d-%H%M%S}"
        base.parent.mkdir(parents=True, exist_ok=True)
        about = {"saved": stamp.isoformat(timespec="seconds"), "by": "scopes_gui", "device": self.bus_name,
                 "model": self._model_name(), "idn": st.get("idn"), "address": st.get("address"),
                 "simulated": sim, "settings": self.settings,
                 "frames": {f"ch{c}": {**f.meta, "seq": f.seq, "time": f.time} for c, f in frames.items()}}
        arrays = {}
        for c, f in frames.items():
            arrays[f"ch{c}_volts"] = np.asarray(f.data, dtype=np.float32)
            arrays[f"ch{c}_t0"] = np.float64(f.meta["t0"])
            arrays[f"ch{c}_dt"] = np.float64(f.meta["dt"])
        np.savez(base.with_suffix(".npz"), meta_json=json.dumps(about, default=str), **arrays)
        saved = [".npz"]
        if max(len(f.data) for f in frames.values()) <= CSV_MAX_POINTS:
            self._write_csv(base.with_suffix(".csv"), frames, about)
            saved.append(".csv")
        self.plot_frame.grab().save(str(base.with_suffix(".png")))
        saved.append(".png")
        self.toast(f"Saved {base.name} ({', '.join(saved)}) in {base.parent}" + (" · SIMULATED" if sim else ""), "good")

    def _write_csv(self, path: Path, frames: dict, about: dict) -> None:
        same = len({(f.meta["t0"], f.meta["dt"], len(f.data)) for f in frames.values()}) == 1
        with open(path, "w", newline="") as fh:
            fh.write(f"# oscilloscope traces, saved {about['saved']} by scopes_gui (insthub device {self.bus_name})\n")
            fh.write(f"# scope: {about['model']} at {about['address']}"
                     f"{' (SIMULATED, not a measurement)' if about['simulated'] else ''}\n")
            for k, v in common.flatten(self.settings).items():
                fh.write(f"# {k}: {v}\n")
            for c, f in frames.items():
                m = f.meta
                fh.write(f"# ch{c}: {len(f.data)} points, t0 {m['t0']!r} s, dt {m['dt']!r} s, scale {m.get('scale')} "
                         f"V/div, offset {m.get('offset')} V, coupling {m.get('coupling')}, clipped {m.get('clipped')}, "
                         f"status {m.get('status')}\n")
            w = csv.writer(fh)
            if same:
                f0 = next(iter(frames.values()))
                t = f0.meta["t0"] + f0.meta["dt"] * np.arange(len(f0.data))
                w.writerow(["time_s"] + [f"ch{c}_V" for c in frames])
                cols = [np.asarray(f.data) for f in frames.values()]
                for i in range(len(t)):
                    w.writerow([f"{t[i]:.9g}"] + [f"{col[i]:.6g}" for col in cols])
            else:
                w.writerow([name for c in frames for name in (f"ch{c}_time_s", f"ch{c}_V")])
                cols = []
                for f in frames.values():
                    cols.append((f.meta["t0"] + f.meta["dt"] * np.arange(len(f.data)), np.asarray(f.data)))
                for i in range(max(len(v) for _t, v in cols)):
                    row = []
                    for t, v in cols:
                        row += [f"{t[i]:.9g}", f"{v[i]:.6g}"] if i < len(v) else ["", ""]
                    w.writerow(row)

    def _save_as(self) -> None:
        start = self.cfg.get("save_dir") or str(DATA_DIR)
        name, _ = QFileDialog.getSaveFileName(self, "Save traces (CSV, NPZ and PNG)",
                                              str(Path(start) / f"scope_{self.bus_name}_{datetime.now():%Y%m%d-%H%M%S}.csv"),
                                              "Traces (*.csv)")
        if name:
            base = Path(name).with_suffix("")
            self.cfg["save_dir"] = str(base.parent)
            self._save(base)

    def _copy(self) -> None:
        if not self.frames:
            self.toast("Nothing to copy yet", "warn")
            return
        QGuiApplication.clipboard().setPixmap(self.plot_frame.grab())
        self.toast("Plot copied to the clipboard")

    # ------------------------------------------------------------------ panels, help, escape
    def _toggle_panel(self) -> None:
        on = self.actions["panel"].isChecked()
        self.side.setVisible(on)
        self.cfg["panel"] = on

    def _toggle_help(self) -> None:
        if self.help.isVisible():
            self.help.hide()
        else:
            self.help.show_over(self.central)

    def _escape(self) -> None:
        if self.help.isVisible():
            self.help.hide()
        elif self.focusWidget() is not None and isinstance(self.focusWidget(), W.ValueField):
            self.focusWidget().revert()
            self.focusWidget().clearFocus()
        elif self.actions["cursors"].isChecked():
            self.actions["cursors"].setChecked(False)
            self._toggle_cursors()

    def toast(self, text: str, level: str = "info") -> None:
        self.toasts.show_message(text, level)

    # ------------------------------------------------------------------ window events
    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if hasattr(self, "toasts"):
            self.toasts.reposition()
            if self.help.isVisible():
                self.help.show_over(self.central)

    def closeEvent(self, ev):
        g = self.geometry()
        self.cfg["geometry"] = [g.x(), g.y(), g.width(), g.height()]
        config.save(self.cfg, self.cfg_path)
        super().closeEvent(ev)

    def shutdown(self) -> None:
        """Stop reading, and hand the scope back as it was found: the live task as it was (when another
        program serves the scope), or the server stopped (when this window hosted it)."""
        if self._closing:
            return
        self._closing = True
        self._stop.set()
        for t in (self.tick, self.render_timer):
            t.stop()
        for w in (*self.watchers, self.w_state):
            try:
                w.stop()
            except Exception:
                pass
        try:
            if not self.hosted and self._ever_connected and not self._paused() and self._initial_live is not None:
                was_live, interval = self._initial_live
                if was_live:
                    self.dev.live.future(True, interval or 0.2).result(5)
                else:
                    self.dev.live.future(False).result(5)
        except Exception as e:
            log.warning("could not hand the scope back: %s", e)
        if self.server is not None:
            self.server.stop()
