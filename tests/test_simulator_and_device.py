"""The simulated scope, and the bus device (scopes.bus.Scope) on it, in-process."""
import subprocess
import sys
import time
import tomllib

import insthub
import numpy as np
import pytest
from conftest import ROOT, wait_for

from scopes import bus, common
from scopes.bus import Scope
from scopes.drivers.simulated import Model, SimulatedScope

_n = 0


def _name(prefix):
    global _n
    _n += 1
    return f"{prefix}-{_n}"


# --- the simulated scope as a driver -----------------------------------------------------------------
def test_the_simulator_rounds_and_clamps_like_an_instrument():
    s = SimulatedScope(speed=100)
    out = s.configure(ch1_scale=0.15, ch1_offset=100.0, timebase_scale=3e-4)
    assert out["channels"]["1"]["scale"] == pytest.approx(0.2)
    assert out["channels"]["1"]["offset"] == pytest.approx(4.0)        # +-max(1 V, 20 div)
    assert out["timebase"]["scale"] == pytest.approx(2e-4)


def test_normal_sweep_waits_when_the_level_is_outside_the_signal_and_auto_runs_untriggered():
    s = SimulatedScope(speed=100)
    s.configure(trigger_level=1.8)                                     # CH1 is a 1 V sine
    s.get_waveform(1)
    time.sleep(0.03)
    assert s.trigger_status() == "auto"
    s.configure(trigger_sweep="normal")
    time.sleep(0.03)
    assert s.trigger_status() == "waiting"


def test_single_stops_after_one_trigger():
    s = SimulatedScope(speed=100)
    s.set_running("single")
    s.get_waveform(1)
    assert s.trigger_status() == "stopped"


def test_the_siglent_family_has_an_empty_memory_until_the_first_trigger_and_refuses_hidden_channels():
    s = SimulatedScope(family="siglent", speed=100)
    s.configure(trigger_sweep="normal", trigger_level=1.8)
    s.set_running("single")
    with pytest.raises(Exception, match="memory is empty"):
        s.get_waveform(1)
    with pytest.raises(Exception, match="not displayed"):
        s.get_waveform(4)
    s.configure(trigger_level=0.0)
    wf = s.get_waveform(1)
    assert wf.n == 7000 and s.settings()["screen"]["h_divs"] == 14


def test_a_clipped_trace_says_so():
    s = SimulatedScope(speed=100)
    s.configure(ch1_scale=0.05)                                        # a 1 V sine at 50 mV/div: far off the ADC
    assert s.get_waveform(1).meta["clipped"] == "both"


def test_an_unplugged_simulator_fails_like_a_dead_link():
    m = Model()
    s = SimulatedScope(sim_model=m, speed=100)
    m.unplugged = True
    with pytest.raises(OSError):
        s.get_waveform(1)


# --- the bus device ------------------------------------------------------------------------------------
@pytest.fixture
def served():
    name = _name("scope")
    dev = Scope(name, "simulated", speed=10)
    srv = insthub.Server(name, [dev], ipc=False).start()
    p = srv.device(name)
    wait_for(lambda: "model" in p.state())
    yield dev, p
    srv.stop()


def test_the_device_says_what_it_is_for_the_gui_insthub_and_agents(served):
    _dev, p = served
    d = p.bus.describe()
    assert d["extension"] == "scopes" and d["simulated"] is True and d["address"] == "simulator"
    assert {n for n, c in d["commands"].items() if c.get("dangerous")} == {"scpi_query", "scpi_write",
                                                                           "scpi_query_block"}
    cfg = d["commands"]["configure"]
    for key in common.FLAT_KEYS:
        assert key in cfg["signature"]
    assert cfg["params"]["ch1_scale"]["unit"] == "V/div" and cfg["params"]["trigger_level"]["unit"] == "V"


def test_every_live_frame_carries_the_settings_it_was_taken_with(served):
    _dev, p = served
    p.live(True, 0.02)
    with p.subscribe("ch1") as sub:
        f = sub.get(timeout=3)
        for key in ("t0", "dt", "scale", "offset", "coupling", "h_scale", "h_position", "h_divs", "v_divs",
                    "trigger_source", "trigger_level", "status", "clipped", "sample_rate", "simulated"):
            assert key in f.meta, key
        p.configure(ch1_scale=0.1)
        wait_for(lambda: sub.get(timeout=3).meta["scale"] == pytest.approx(0.1))


def test_configure_returns_all_settings_with_the_changed_ones_read_back(served):
    _dev, p = served
    s = p.configure(ch2_scale=0.7, timebase_position=1e-4)
    assert s["channels"]["2"]["scale"] == pytest.approx(0.5) and s["timebase"]["position"] == pytest.approx(1e-4)
    assert set(s["channels"]) == {"1", "2", "3", "4"} and "trigger" in s
    assert p.state()["settings"]["channels"]["2"]["scale"] == pytest.approx(0.5)


def test_a_change_made_on_the_instrument_reaches_the_state_within_seconds(served):
    dev, p = served
    p.live(True, 0.02)
    with p.subscribe("ch1"):
        dev.sim_model.channels["3"]["scale"] = 2.0                     # as if turned on the front panel
        wait_for(lambda: p.state()["settings"]["channels"]["3"]["scale"] == 2.0, seconds=8)


def test_run_stop_and_single_report_the_status(served):
    _dev, p = served
    assert p.stop() == "stopped"
    assert p.run() in ("triggered", "auto")
    assert p.state()["status"] in ("triggered", "auto")


def test_an_unplugged_scope_shows_a_link_error_and_comes_back(served):
    dev, p = served
    p.live(True, 0.02)
    with p.subscribe("ch1") as sub:
        sub.get(timeout=3)
        dev.sim_model.unplugged = True
        wait_for(lambda: p.state().get("link_error"), seconds=5)
        dev.sim_model.unplugged = False
        wait_for(lambda: not p.state().get("link_error"), seconds=8)
        sub.get(timeout=3)


def test_a_second_server_refuses_a_scope_that_another_server_already_holds(monkeypatch):
    monkeypatch.setattr(bus, "other_holder", lambda resource: "'rigol' on the server 'scopes' (pid 1)")
    dev = Scope(_name("dup"), "rigol_dho800", "TCPIP0::10.0.0.1::INSTR")
    with pytest.raises(RuntimeError, match="already holds TCPIP0::10.0.0.1::INSTR"):
        dev.open()


def test_another_process_holding_the_address_is_found():
    """A real second process: the guard asks every insthub server on this computer."""
    name = _name("held")
    resource = f"TCPIP0::192.0.2.{_n}::INSTR"
    code = (f"import insthub; from scopes.bus import Scope; "
            f"insthub.serve(Scope({name!r}, 'simulated', {resource!r}))")
    proc = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    try:
        wait_for(lambda: any(name in s.get("devices", []) for s in insthub.discover()), seconds=15, step=0.1)
        assert name in (bus.other_holder(resource) or "")
        assert bus.other_holder("TCPIP0::192.0.2.250::INSTR") is None
    finally:
        proc.terminate()
        proc.wait(5)


def test_instruments_toml_makes_scope_devices_that_say_what_they_are():
    from insthub import config

    _server, devices = config.load(ROOT / "instruments.toml")
    assert {d.name for d in devices} >= {"siglent", "rigol"}
    for d in devices:
        assert d.extension == "scopes" and d.simulated is False


def test_the_extension_manifest_fits_the_code():
    with open(ROOT / "insthub-extension.toml", "rb") as f:
        man = tomllib.load(f)
    assert man["extension"]["id"] == Scope.extension
    for name, spec in man["devices"].items():
        from insthub import config

        d = config.build_device(name, {k: v for k, v in spec.items() if k != "doc"})
        assert d.extension == "scopes"
    for ui in man["ui"].values():
        assert ui["run"][:2] == ["-m", "scopes_gui"]


def test_simulated_frames_are_marked_simulated(served):
    _dev, p = served
    p.live(True, 0.02)
    with p.subscribe("ch2") as sub:
        f = sub.get(timeout=3)
    assert f.meta["simulated"] is True and np.asarray(f.data).dtype == np.float32


def test_a_tile_without_a_trace_shows_what_the_scope_is_doing(served):
    """insthub's window shows the first six plain values of the state on a device's tile until the
    device publishes a trace: they must say status, model, timebase, trigger, channels and address."""
    _dev, p = served
    plain = [(k, v) for k, v in p.state().items() if isinstance(v, (bool, int, float, str)) and len(str(v)) <= 40]
    assert [k for k, _ in plain[:6]] == ["status", "model", "timebase", "trigger", "channels", "address"]
    assert dict(plain)["timebase"] == "200 µs/div at 0 s" and dict(plain)["channels"] == "CH1 CH2 CH3"
    p.configure(ch4_display=True, timebase_scale=1e-3)
    assert p.state()["channels"] == "CH1 CH2 CH3 CH4" and p.state()["timebase"].startswith("1 ms/div")
