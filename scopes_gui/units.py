"""Numbers with units: formatting and parsing for V, s, Hz and Sa/s.  No Qt.

Formatting picks an SI prefix so that 1 <= |mantissa| < 1000 and uses a real minus sign
(−) so columns line up.  Parsing takes what people type into a field:

    "200m", "200 mV", "0.2", "0.2V", "-640us", "−640 µs", "1.5k", "2 ms/div"

A bare number is in the unit the field shows (`scale`, from display_scale): with
"200 mV" shown, typing "500" means 500 mV.  Prefixes are case sensitive (m milli,
M mega), since an oscilloscope field never means megavolts by "m".
"""
from __future__ import annotations

import math
import re

from scopes.common import MINUS, PREFIXES, format_si, prefix_for  # noqa: F401  (one implementation, shared with the device)

_IN = {"G": 1e9, "M": 1e6, "k": 1e3, "K": 1e3, "": 1.0, "m": 1e-3, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "n": 1e-9,
       "p": 1e-12}
_NUM = re.compile(r"^\s*([-+−]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*([GMkKmuµμnp]?)\s*([A-Za-z/%]*)\s*$")
UNITS = ("V", "s", "Hz", "Sa/s", "V/div", "s/div", "div", "pts")


class ParseError(ValueError):
    pass


def format_volts(v: float | None, digits: int = 4, sign: bool = False) -> str:
    return format_si(v, "V", digits, sign=sign)


def format_time(t: float | None, digits: int = 4, sign: bool = False) -> str:
    return format_si(t, "s", digits, sign=sign)


def format_freq(f: float | None, digits: int = 5) -> str:
    return format_si(f, "Hz", digits)


def format_rate(r: float | None) -> str:
    return format_si(r, "Sa/s", 4)


def format_points(n: float | None) -> str:
    if n is None:
        return "—"
    n = float(n)
    if n >= 1e6:
        return f"{n / 1e6:g} Mpts"
    if n >= 1e3:
        return f"{n / 1e3:g} kpts"
    return f"{n:g} pts"


def display_scale(shown: str) -> float:
    """The multiplier of the prefix in a shown value ("200 mV" -> 1e-3); 1 if none."""
    m = _NUM.match(shown.replace(MINUS, "-")) if shown else None
    return _IN.get(m.group(2), 1.0) if m else 1.0


def parse(text: str, unit: str, scale: float = 1.0) -> float:
    """A number typed into a field whose unit is `unit` (V, s, V/div, s/div, Hz).  A bare number
    is multiplied by `scale` (the prefix the field shows).  ParseError says what is expected."""
    raw = text.strip().replace(MINUS, "-").replace(",", "")
    m = _NUM.match(raw)
    base = unit.split("/")[0]
    if not m:
        raise ParseError(f"Not a number: {text!r}. Type a number and a unit, like 200m or 200 mV")
    number, prefix, written = m.groups()
    allowed = {"", unit, base, f"{base}/div", "/div", "div"} if unit.endswith("/div") else {"", unit}
    if written not in allowed:
        raise ParseError(f"{text!r}: the unit here is {unit}, not {written}")
    value = float(number)
    if prefix:
        value *= _IN[prefix]
    elif not written:
        value *= scale
    return value
