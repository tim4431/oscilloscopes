"""The real Rigol and Siglent drivers against small SCPI fakes: what the common interface
(settings, configure, set_running) sends and how it reads the replies.

The fakes answer the commands these methods use, in each instrument's reply format
(Rigol: bare values joined with ';'; Siglent: an echo header, 'C1:VDIV 2.00E-01V'), and
snap V/div to 1-2-5 as the instruments do, so a read-back differs from what was asked.
The reply formats are the ones recorded from the instruments on 2026-11-24/25."""
import pytest

from scopes import common
from scopes.drivers.rigol_dho800 import RigolDHO800
from scopes.drivers.siglent_sds1000xe import SiglentSDS1000XE


class FakeVisa:
    """A VISA resource: write() records and queues replies; query/read/read_raw pop them."""

    def __init__(self, handle):
        self.handle = handle
        self.sent: list[str] = []
        self.out: list[str] = []
        self.timeout = 10_000
        self.encoding = "ascii"

    def write(self, cmd):
        self.sent.append(cmd)
        reply = self.handle(cmd)
        if reply is not None:
            self.out.append(reply)

    def read(self):
        return self.out.pop(0)

    def query(self, cmd):
        self.write(cmd)
        return self.read()

    def read_raw(self):
        return (self.out.pop(0) + "\n").encode("latin-1")

    def close(self):
        pass


def _snap(text: str) -> str:
    return f"{common.nearest_125(float(text.rstrip('Vv'))):.6E}"


# --- Rigol ------------------------------------------------------------------------------------------
class FakeRigol:
    def __init__(self):
        self.s = {":TIM:MAIN:SCAL": "2.000000E-3", ":TIM:MAIN:OFFS": "-6.400000E-4", ":TIM:MODE": "MAIN",
                  ":ACQ:SRAT": "5.000000E+5", ":ACQ:MDEP": "1.0000E+04", ":ACQ:TYPE": "NORM", ":ACQ:AVER": "2",
                  ":TRIG:STAT": "AUTO", ":TRIG:SWE": "AUTO", ":TRIG:MODE": "EDGE", ":TRIG:EDGE:SOUR": "CHAN1",
                  ":TRIG:EDGE:LEV": "-1.212000E0", ":TRIG:EDGE:SLOP": "POS",
                  "*IDN": "RIGOL TECHNOLOGIES,DHO814,FAKE,00.01.05"}
        for c in (1, 2, 3, 4):
            self.s.update({f":CHAN{c}:DISP": "1" if c == 1 else "0", f":CHAN{c}:SCAL": "2.000000E-01",
                           f":CHAN{c}:OFFS": "2.112000E+00" if c == 1 else "0.000000E+00",
                           f":CHAN{c}:COUP": "DC", f":CHAN{c}:PROB": "1", f":CHAN{c}:BWL": "OFF"})

    def handle(self, cmd):
        replies = []
        for part in cmd.split(";"):
            part = part.strip()
            if part.endswith("?"):
                replies.append(self.s[part[:-1].upper()])
            else:
                head, _, value = part.partition(" ")
                head = head.upper()
                if head in (":RUN", ":STOP", ":SING"):
                    continue
                if head.endswith(":SCAL") and head.startswith(":CHAN"):
                    value = _snap(value)
                self.s[head] = {"ON": "1", "OFF": "0"}.get(value, value) if head.endswith(":DISP") else value
        return ";".join(replies) if replies else None


def rigol():
    fake = FakeRigol()
    drv = RigolDHO800("rigol", "TCPIP0::fake::INSTR")
    drv._res = FakeVisa(fake.handle)
    drv.idn_string = "RIGOL TECHNOLOGIES,DHO814,FAKE,00.01.05"
    return drv, fake


def test_rigol_settings_in_the_common_words():
    drv, _ = rigol()
    s = drv.settings()
    assert s["screen"] == {"h_divs": 10, "v_divs": 8}
    assert s["timebase"] == {"scale": 2e-3, "position": -6.4e-4}
    assert s["trigger"] == {"type": "edge", "source": "CH1", "level": -1.212, "slope": "rise", "sweep": "auto",
                            "status": "auto"}
    assert s["channels"]["1"] == {"display": True, "scale": 0.2, "offset": 2.112, "coupling": "DC", "probe": 1.0,
                                  "bwlimit": False}
    assert s["acquisition"]["memory_depth"] == 10000 and s["acquisition"]["type"] == "normal"


def test_rigol_configure_sends_its_own_commands_and_returns_what_the_scope_chose():
    drv, _ = rigol()
    drv._res.sent.clear()
    out = drv.configure(ch1_scale=0.15, ch1_bwlimit=True, timebase_position=1e-3, trigger_source="CH2",
                        trigger_slope="fall", trigger_sweep="normal", trigger_level=0.25)
    writes = [c for c in drv._res.sent if "?" not in c]
    assert any(":CHAN1:SCAL 1.500000E-01" in w and ":CHAN1:BWL 20M" in w for w in writes)
    assert any(":TIM:MAIN:OFFS 1.000000E-03" in w for w in writes)
    assert any(":TRIG:SWE NORM" in w and ":TRIG:EDGE:SOUR CHAN2" in w and ":TRIG:EDGE:SLOP NEG" in w for w in writes)
    assert out["channels"]["1"]["scale"] == pytest.approx(0.2)        # snapped by the scope: read back
    assert out["channels"]["1"]["bwlimit"] is True
    assert out["trigger"]["source"] == "CH2" and out["trigger"]["slope"] == "fall"
    assert set(out) == {"channels", "timebase", "acquisition", "trigger"}   # only what it changed, read back


def test_rigol_run_states():
    drv, _ = rigol()
    for state, cmd in (("run", ":RUN"), ("stop", ":STOP"), ("single", ":SING")):
        drv.set_running(state)
        assert drv._res.sent[-1] == cmd


# --- Siglent ----------------------------------------------------------------------------------------
class FakeSiglent:
    def __init__(self):
        self.s = {"CHDR": "SHORT", "TDIV": "5.00E-04S", "TRDL": "-1.00E-04S", "SARA": "1.00E+06Sa",
                  "SANU": "7.00E+04pts", "MSIZ": "70K", "ACQW": "SAMPLING", "AVGA": "4", "TRMD": "STOP",
                  "SAST": "Stop", "TRSE": "EDGE,SR,C1,HT,OFF", "BWL": "C1,OFF,C2,OFF,C3,OFF,C4,OFF"}
        for c in (1, 2, 3, 4):
            self.s.update({f"C{c}:TRA": "ON" if c in (1, 4) else "OFF", f"C{c}:VDIV": "5.00E+00V",
                           f"C{c}:OFST": "-4.60E+00V" if c == 1 else "0.00E+00V", f"C{c}:CPL": "D1M",
                           f"C{c}:ATTN": "1", f"C{c}:TRLV": "-8.00E-01V", f"C{c}:TRSL": "POS", f"C{c}:TRCP": "DC"})

    def handle(self, cmd):
        if "?" in cmd:
            head = cmd.split("?")[0].strip().upper()
            return f"{head} {self.s[head]}"
        head, value = cmd.split(" ", 1)
        head = head.upper()
        if head == "BWL":
            ch, on = value.split(",")
            items = self.s["BWL"].split(",")
            items[items.index(ch) + 1] = on
            self.s["BWL"] = ",".join(items)
        elif head.endswith(":VDIV"):
            self.s[head] = f"{float(_snap(value)):.2E}V"
        else:
            self.s[head] = value
        return None


def siglent():
    fake = FakeSiglent()
    drv = SiglentSDS1000XE("siglent", "TCPIP0::fake::5025::SOCKET")
    drv._res = FakeVisa(fake.handle)
    drv.idn_string = "Siglent Technologies,SDS1104X-E,FAKE,8.3.6.1.37R10"
    return drv, fake


def test_siglent_settings_in_the_common_words():
    drv, _ = siglent()
    s = drv.settings()
    assert s["screen"] == {"h_divs": 14, "v_divs": 8}
    assert s["timebase"]["position"] == pytest.approx(1e-4)          # the screen centre is at -TRDL
    assert s["trigger"]["status"] == "stopped" and s["trigger"]["sweep"] is None   # stopped: it does not say
    assert s["trigger"]["source"] == "CH1" and s["trigger"]["slope"] == "rise"
    assert s["channels"]["1"]["coupling"] == "DC" and s["channels"]["1"]["offset"] == pytest.approx(-4.6)
    assert s["channels"]["2"]["display"] is False and s["acquisition"]["memory_depth"] == 70000


def test_siglent_position_is_sent_as_trdl_with_the_opposite_sign():
    drv, _ = siglent()
    out = drv.configure(timebase_position=2e-4)
    assert "TRDL -2.00E-04S" in drv._res.sent
    assert out["timebase"]["position"] == pytest.approx(2e-4)


def test_a_sweep_asked_of_a_stopped_siglent_is_remembered_not_sent_because_sending_it_would_start_the_scope():
    drv, fake = siglent()
    out = drv.configure(trigger_sweep="normal")
    assert not any(c.startswith("TRMD ") for c in drv._res.sent)
    assert fake.s["TRMD"] == "STOP" and out["trigger"]["sweep"] == "normal"
    drv.set_running("run")
    assert drv._res.sent[-1] == "TRMD NORM"


def test_siglent_trigger_source_slope_and_scale_use_its_legacy_commands():
    drv, _ = siglent()
    out = drv.configure(trigger_source="CH4", trigger_slope="fall", ch4_scale=3.0, ch4_bwlimit=True)
    assert "TRSE EDGE,SR,C4,HT,OFF" in drv._res.sent and "C4:TRSL NEG" in drv._res.sent
    assert "BWL C4,ON" in drv._res.sent
    assert out["channels"]["4"]["scale"] == pytest.approx(2.0) and out["channels"]["4"]["bwlimit"] is True
    with pytest.raises(ValueError, match="rise, fall and window"):
        drv.configure(trigger_slope="either")


def test_rigol_configure_reads_each_changed_section_once_because_each_query_costs_21_ms():
    drv, _ = rigol()
    drv._res.sent.clear()
    drv.configure(ch1_scale=0.5)
    assert sum(c.count("?") for c in drv._res.sent) == 6        # :CHAN1:DISP? ... :CHAN1:BWL?, once
    drv._res.sent.clear()
    drv.configure(timebase_scale=1e-3)
    assert sum(c.count("?") for c in drv._res.sent) == 3 + 4    # the timebase, then the acquisition it changes


def test_a_stale_reply_on_a_new_rigol_connection_is_read_past_not_taken_for_the_idn():
    """Seen on the DHO814: a new link's *IDN? was answered with another link's timebase reply."""
    drv, _ = rigol()
    drv._res.out.append("2.000000E-3;-6.400000E-4;MAIN")          # left in the scope's reply buffer
    drv.idn_string = drv._query("*IDN?")                          # what connect() does
    drv.on_connect()
    assert drv.idn_string.startswith("RIGOL TECHNOLOGIES,DHO814")
    assert drv.settings("timebase")["timebase"]["scale"] == 2e-3   # and the stream is in step again


def test_a_rigol_reply_out_of_step_is_a_link_error_so_the_session_reconnects():
    from scopes.base import LINK_ERRORS

    drv, _ = rigol()
    drv._res.out.append("1")                                       # a stray reply ahead of ours
    with pytest.raises(LINK_ERRORS, match="out of step"):
        drv.get_timebase()
    assert drv._res is None                                        # dropped: the next call reconnects
