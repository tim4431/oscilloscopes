"""The common vocabulary, numbers with units, and measurements on arrays (no Qt, no scope)."""
import math

import numpy as np
import pytest

from scopes import common
from scopes_gui import analysis, units


# --- scopes.common -------------------------------------------------------------------------------
def test_vendor_words_become_the_common_ones():
    assert common.norm_sweep("NORM") == "normal" and common.norm_sweep("SINGLE") == "single"
    assert common.norm_sweep("STOP") is None          # a stopped Siglent does not say its sweep
    assert common.norm_slope("POS") == "rise" and common.norm_slope("RFAL") == "either"
    assert common.norm_status("TD") == "triggered" and common.norm_status("Trig'd") == "triggered"
    assert common.norm_status("Ready") == "waiting" and common.norm_status("STOP") == "stopped"
    assert common.norm_acq_type("AVERAGE,4") == "average" and common.norm_acq_type("SAMPLING") == "normal"
    for s in (1, "1", "C1", "CH1", "CHAN1", "chan1"):
        assert common.norm_source(s) == "CH1"
    assert common.norm_source("EX") == "EXT" and common.source_channel("EXT") is None


def test_configure_keys_split_into_channels_timebase_and_trigger_and_unknown_ones_are_refused():
    ch, tb, tr = common.split_flat({"ch2_scale": 0.1, "ch2_offset": None, "timebase_position": 1e-3,
                                    "trigger_level": 0.5})
    assert ch == {2: {"scale": 0.1}} and tb == {"position": 1e-3} and tr == {"level": 0.5}
    with pytest.raises(TypeError, match="unknown settings"):
        common.split_flat({"ch1_volts": 1})


def test_one_two_five_steps():
    assert common.step_125(0.2, +1) == pytest.approx(0.5)
    assert common.step_125(0.2, -1) == pytest.approx(0.1)
    assert common.step_125(1e-3, -1) == pytest.approx(5e-4)
    assert common.step_125(0.3, +1) == pytest.approx(0.5)      # between two steps: the neighbour that way
    assert common.step_125(0.3, -1) == pytest.approx(0.2)
    assert common.nearest_125(0.15) == pytest.approx(0.2) and common.nearest_125(7e-6) == pytest.approx(5e-6)


def test_flatten_and_merge_are_inverse_views_of_the_settings():
    s = {"channels": {"1": {"display": True, "scale": 0.2, "offset": 1.0, "coupling": "DC", "bwlimit": False,
                            "probe": 10.0}},
         "timebase": {"scale": 1e-3, "position": 0.0}, "trigger": {"source": "CH1", "level": 0.1, "slope": "rise",
                                                                    "sweep": "auto", "status": "auto"}}
    flat = common.flatten(s)
    assert flat["ch1_scale"] == 0.2 and flat["timebase_position"] == 0.0 and "trigger_status" not in flat
    merged = common.merge(s, {"channels": {"2": {"display": False}}})
    assert set(merged["channels"]) == {"1", "2"} and merged["channels"]["1"]["scale"] == 0.2


# --- units ----------------------------------------------------------------------------------------
def test_numbers_are_shown_with_an_si_prefix_and_a_real_minus_sign():
    assert units.format_volts(0.2) == "200 mV"
    assert units.format_volts(2.112) == "2.112 V"
    assert units.format_time(-6.4e-4) == "−640 µs"
    assert units.format_rate(5e5) == "500 kSa/s"
    assert units.format_points(10000) == "10 kpts"
    assert units.format_volts(float("nan")) == "—"
    assert units.format_time(7e-4, sign=True) == "+700 µs"


def test_typed_values_take_prefixes_units_and_the_fields_own_unit():
    assert units.parse("200m", "V/div") == pytest.approx(0.2)
    assert units.parse("200 mV", "V/div") == pytest.approx(0.2)
    assert units.parse("0.2 V/div", "V/div") == pytest.approx(0.2)
    assert units.parse("−640 µs", "s") == pytest.approx(-6.4e-4)
    assert units.parse("-640us", "s") == pytest.approx(-6.4e-4)
    assert units.parse("500", "V/div", units.display_scale("200 mV/div")) == pytest.approx(0.5)
    with pytest.raises(units.ParseError, match="unit here is V"):
        units.parse("3 s", "V")
    with pytest.raises(units.ParseError, match="Not a number"):
        units.parse("lots", "V")


# --- analysis -------------------------------------------------------------------------------------
def test_a_sine_is_measured_right():
    dt = 1e-6
    t = np.arange(10_000) * dt
    v = 0.5 + 1.0 * np.sin(2 * np.pi * 1e3 * t)
    r = analysis.measure(v, dt)
    assert r["vpp"] == pytest.approx(2.0, rel=1e-3) and r["mean"] == pytest.approx(0.5, abs=1e-3)
    assert r["ac_rms"] == pytest.approx(1 / math.sqrt(2), rel=1e-3)
    assert r["freq"] == pytest.approx(1e3, rel=1e-4) and r["cycles"] == 8   # edge at sample 0 cannot be located


def test_noise_on_a_square_wave_does_not_make_extra_edges():
    rng = np.random.default_rng(0)
    dt = 1e-6
    t = np.arange(20_000) * dt
    v = 3.3 * (np.sin(2 * np.pi * 2e3 * t) > 0) + rng.normal(0, 0.05, t.size)
    assert analysis.measure(v, dt)["freq"] == pytest.approx(2e3, rel=1e-3)


def test_a_flat_trace_has_no_frequency():
    r = analysis.measure(np.full(100, -0.59), 1e-5)
    assert math.isnan(r["freq"]) and r["vpp"] == 0


def test_values_at_a_time_are_interpolated_and_nan_outside_the_record():
    v = np.array([0.0, 1.0, 2.0])
    assert analysis.value_at(-1.0, 1.0, v, -0.5) == pytest.approx(0.5)
    assert math.isnan(analysis.value_at(-1.0, 1.0, v, 5.0))


def test_divisions_follow_the_scopes_own_convention():
    # (V + offset) / scale: CH1 at 0.2 V/div with offset 2.112 V puts -2.112 V on the centre line
    assert analysis.to_divisions(np.array([-2.112]), 0.2, 2.112)[0] == pytest.approx(0)
    assert analysis.from_divisions(4, 0.2, 2.112) == pytest.approx(-1.312)
    assert analysis.level_50(np.array([-1.0, 3.0])) == 1.0
