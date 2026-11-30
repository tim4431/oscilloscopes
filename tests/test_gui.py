"""The window, headless, on the simulated scope."""
import json
import time

import numpy as np
import pytest

pytest.importorskip("PyQt6")
pytest.importorskip("pyqtgraph")

import insthub
from insthub import qt

from scopes.bus import Scope
from scopes_gui import theme, window
from scopes_gui.__main__ import NotAScope, check, connect
from scopes_gui.window import ACTIONS, DOCK, MainWindow

_n = 0


def _pump(app, seconds):
    t = time.time()
    while time.time() - t < seconds:
        app.processEvents()
        time.sleep(0.005)


def _pump_until(app, cond, seconds):
    t = time.time()
    while not cond():
        assert time.time() - t < seconds, "timed out"
        app.processEvents()
        time.sleep(0.005)


def _window(tmp_path, monkeypatch, family="rigol", hosted=True, server_live=False):
    global _n
    _n += 1
    name = f"scope-gui-{_n}"
    monkeypatch.setattr(window, "DATA_DIR", tmp_path / "data")
    app = qt.application()
    app.setStyleSheet(theme.stylesheet(theme.Metrics(1.0)))
    dev = Scope(name, "simulated", family=family, speed=5)
    srv = insthub.Server(name, [dev], ipc=False).start()
    proxy = srv.device(name)
    if server_live:
        _pump_until(app, lambda: "model" in proxy.state(), 5)
    w = MainWindow(proxy, server=srv if hosted else None, hosted=hosted, name=name, cfg_path=tmp_path / "gui.json")
    w.resize(1400, 860)
    w.show()
    w.sim = dev.sim_model
    w.srv = srv
    w.pump = lambda s: _pump(app, s)
    w.pump_until = lambda cond, s=5: _pump_until(app, cond, s)
    w.pump_until(lambda: len(w.frames) >= 3)
    return w


@pytest.fixture
def win(tmp_path, monkeypatch):
    w = _window(tmp_path, monkeypatch)
    yield w
    w.shutdown()
    w.close()


def test_the_window_shows_the_simulated_scope_live_and_says_it_is_simulated(win):
    assert sorted(win.frames) == [1, 2, 3]                    # the three channels the simulator shows
    assert win.frames[1].data.shape == (1000,)
    assert win.chip_sim.isVisible() and "simulated" in win.windowTitle()
    assert win.state.get("live") is True
    assert win.chip_mode.text().startswith("Running")


def test_every_toolbar_button_and_key_comes_from_the_one_action_table(win):
    names = [a[0] for a in ACTIONS]
    for group in DOCK:
        for n in group:
            assert n in names
            assert win.action_meta[n][1][0] in win.actions[n].toolTip()     # the key is in the tooltip
    help_text = " ".join(lbl.text() for lbl in win.help.findChildren(window.QLabel))
    for name, text, keys, *_ in ACTIONS:
        if name[:3] in ("sel", "sho") and name[-1] in "234":
            continue                                         # 1-4 are one line on the card
        assert (text if name[:3] not in ("sel", "sho") else text[:-2]) in help_text, text


def test_arrow_presses_step_the_selected_channel_through_1_2_5_and_are_merged_into_few_commands(win):
    sent = []
    real = win.dev.configure.future

    def spy(**kw):
        sent.append(kw)
        return real(**kw)

    win.dev.configure.future = spy
    win.act("sel2")
    for _ in range(3):
        win.act("scale_down")                              # 1 V/div -> 500, 200, 100 mV/div
    win.pump_until(lambda: win._inflight is None and not win._pending)
    assert win.settings["channels"]["2"]["scale"] == pytest.approx(0.1)
    assert len(sent) < 3                                   # one in flight, the rest merged
    assert sent[-1] == {"ch2_scale": pytest.approx(0.1)}


def test_a_change_shows_at_once_and_the_old_trace_is_dimmed_until_a_new_one_arrives(win):
    win.sim.f = {**win.sim.f, "latency": 0.2}               # a slow scope: the reply takes a while
    win._configure(ch1_scale=0.2)
    win.pump(0.06)
    assert win._target_channel(1)["scale"] == 0.2          # drawn in the new mapping already
    y = win.curves[1].getData()[1]
    v = np.asarray(win.frames[1].data)
    assert np.allclose(y, (v + win.frames[1].meta["offset"]) / 0.2)
    assert win.curves[1].opts["pen"].color().alpha() == window.STALE_ALPHA
    assert win.f_level.property("state") in ("", None) and win.ch_rows[1]["scale"].property("state") == "pending"
    win.pump_until(lambda: win.frames[1].meta["scale"] == pytest.approx(0.2) and not win._inflight, 8)
    win.pump(0.1)
    assert win.curves[1].opts["pen"].color().alpha() == 255


def test_a_value_the_scope_rounded_is_announced(win):
    win._configure(ch1_scale=0.3)
    win.pump_until(lambda: any("nearest" in t[2] for t in win.toasts.log))
    msg = next(t for t in win.toasts.log if "nearest" in t[2])
    assert msg[1] == "warn" and "200 mV/div" in msg[2] and "300 mV/div" in msg[2]


def test_a_change_made_on_the_instrument_is_announced_and_shown(win):
    win.sim.channels["3"]["scale"] = 0.5                     # turned on the front panel
    win.pump_until(lambda: win.settings["channels"]["3"]["scale"] == 0.5, 8)
    win.pump(0.2)
    assert any("CH3 V/div changed on the scope" in t[2] for t in win.toasts.log)
    assert win.ch_rows[3]["scale"].text() == "500 mV/div"


def test_dragging_the_trigger_line_previews_and_sets_the_level_once_on_release(win):
    sent = []
    real = win.dev.configure.future
    win.dev.configure.future = lambda **kw: sent.append(kw) or real(**kw)
    ch = win._target_channel(1)                              # CH1 is the trigger source
    win.trig_line.setValue(1.0)                              # one division up
    win.trig_line.sigDragged.emit(win.trig_line)
    assert "release to set" in win.pill.text.text() and sent == []
    win.trig_line.sigPositionChangeFinished.emit(win.trig_line)
    win.pump_until(lambda: win._inflight is None)
    assert sent == [{"trigger_level": pytest.approx(1.0 * ch["scale"] - ch["offset"])}]


def test_cursors_are_times_and_stay_put_when_the_timebase_changes(win):
    win.act("cursors")
    t1, t2 = win.cursor_t
    assert t1 < t2 and win.card_cur.isVisible()
    win.act("tscale_down")
    win.pump_until(lambda: win._inflight is None and not win._pending)
    win.pump(0.3)
    assert win.cursor_t == [t1, t2]
    assert "Δt" in win.readout.text()
    win.act("escape")
    assert not win.actions["cursors"].isChecked()


def test_trigger_to_50_percent_uses_the_source_trace(win):
    win.act("trig50")
    win.pump_until(lambda: win._inflight is None and not win._pending)
    v = np.asarray(win.frames[1].data)
    assert win.settings["trigger"]["level"] == pytest.approx((v.max() + v.min()) / 2, abs=0.05)


def test_undo_puts_the_previous_value_back(win):
    win.act("sel1")
    win.act("scale_up")
    win.pump_until(lambda: win._inflight is None and not win._pending)
    assert win.settings["channels"]["1"]["scale"] == pytest.approx(1.0)
    win.act("undo")
    win.pump_until(lambda: win._inflight is None and not win._pending)
    assert win.settings["channels"]["1"]["scale"] == pytest.approx(0.5)


def test_save_writes_the_traces_with_their_settings_and_the_picture_and_says_simulated(win):
    win.act("save")
    files = sorted((win.srv and window.DATA_DIR).glob("scope_*"))
    assert {f.suffix for f in files} == {".csv", ".npz", ".png"}
    csv_text = next(f for f in files if f.suffix == ".csv").read_text()
    assert "SIMULATED, not a measurement" in csv_text and "time_s,ch1_V,ch2_V,ch3_V" in csv_text
    z = np.load(next(f for f in files if f.suffix == ".npz"))
    meta = json.loads(str(z["meta_json"]))
    assert meta["simulated"] is True and z["ch1_volts"].shape == (1000,)
    assert meta["frames"]["ch1"]["scale"] == win.frames[1].meta["scale"]


def test_an_unplugged_scope_gets_a_red_banner_over_dimmed_traces_and_comes_back(win):
    win.sim.unplugged = True
    win.pump_until(lambda: win.banner.isVisible(), 6)
    assert "not responding" in win.banner.title.text() and win.banner.property("variant") == "bad"
    assert not win.actions["run_stop"].isEnabled()
    win.pump(0.1)
    assert win.curves[1].opts["pen"].color().alpha() == window.STALE_ALPHA
    win.sim.unplugged = False
    win.pump_until(lambda: not win.banner.isVisible(), 10)
    assert win.actions["run_stop"].isEnabled()


def test_a_pause_by_another_program_is_amber_not_red(win):
    win.dev.bus.pause(by="the test")
    win.pump_until(lambda: win.banner.isVisible(), 5)
    assert win.banner.property("variant") == "warn" and "Paused by the test" in win.banner.title.text()
    assert win.chip_mode.variant == "warn"
    win.dev.bus.resume()
    win.pump_until(lambda: not win.banner.isVisible(), 8)


def test_run_stop_and_single_drive_the_scope(win):
    win.act("run_stop")
    win.pump_until(lambda: win.state.get("status") == "stopped")
    assert not win.actions["run_stop"].isChecked() and win.chip_mode.text() == "Stopped"
    win.act("single")
    win.pump_until(lambda: win.state.get("status") == "stopped" and win.sim.acq_seq > 0)
    win.act("run_stop")
    win.pump_until(lambda: win.state.get("status") in ("triggered", "auto"))


def test_the_wheel_does_nothing_because_each_step_would_be_a_settings_change(win):
    sent = []
    win.dev.configure.future = lambda **kw: sent.append(kw)
    before = win.vb.viewRange()
    ev = type("Wheel", (), {"accept": lambda self: None})()
    win.vb.wheelEvent(ev)
    win.pump(0.2)
    assert sent == [] and win.vb.viewRange() == before


def test_every_plot_line_is_one_pixel_wide_so_repaints_stay_fast(win):
    """A wider antialiased pen made a repaint take 1.1 s in the HP 8562A GUI (see window.py)."""
    win.act("reference")
    win.act("cursors")
    win.pump(0.2)
    for curve in (*win.curves.values(), win.c_ref, win.grid, win.grid_major):
        assert window.pg.mkPen(curve.opts["pen"]).widthF() <= 1.0, curve
    for line in (win.trig_line, *win.cursor_lines):
        assert line.pen.widthF() <= 1.0


def test_light_and_dark_restyle_the_whole_window_with_their_own_channel_colours(win):
    win.theme_mode = "dark"
    win._restyle()
    dark_bg = win.plot.backgroundBrush().color().name()
    dark_ch1 = theme.channel(1, "rigol")
    win.theme_mode = "light"
    win._restyle()
    assert win.plot.backgroundBrush().color().name() != dark_bg
    assert theme.NAME == "light" and theme.channel(1, "rigol") != dark_ch1


def test_a_siglent_gets_its_own_divisions_and_channel_colours(tmp_path, monkeypatch):
    w = _window(tmp_path, monkeypatch, family="siglent")
    try:
        assert w._screen() == (14, 8) and w.family == "siglent"
        assert w.frames[1].data.shape == (7000,)
        assert theme.channel(2, "siglent") != theme.channel(2, "rigol")
        lo, hi = w.vb.viewRange()[0]
        hs = w.settings["timebase"]["scale"]
        assert (hi - lo) == pytest.approx(14 * hs, rel=0.01)
    finally:
        w.shutdown()
        w.close()


def test_closing_hands_the_live_task_back_as_it_was_found(tmp_path, monkeypatch):
    w = _window(tmp_path, monkeypatch, hosted=False, server_live=True)
    try:
        assert w.state.get("live") is True                 # the window switched it on
        w.shutdown()
        w.pump_until(lambda: w.dev.state().get("live") is False)
    finally:
        w.close()
        w.srv.stop()


def test_a_device_that_is_not_a_scope_is_refused_with_a_reason():
    class Thermometer(insthub.Device):
        @insthub.command
        def read(self) -> float:
            return 293.0

    srv = insthub.Server("not-a-scope", [Thermometer("thermo-x")], ipc=False).start()
    try:
        with pytest.raises(NotAScope, match="not an oscilloscope"):
            check(srv.device("thermo-x"), "thermo-x")
    finally:
        srv.stop()


def test_sim_mode_hosts_a_simulated_scope_when_none_runs():
    dev, server, hosted, name = connect(None, None, "siglent", window.APP_DIR / "instruments.toml")
    try:
        assert hosted and name == "scope-sim-siglent"
        t = time.time()
        while "model" not in dev.state():
            assert time.time() - t < 5
            time.sleep(0.02)
        assert dev.state()["family"] == "siglent"
    finally:
        server.stop()
