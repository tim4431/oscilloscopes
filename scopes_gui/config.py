"""Interface preferences, kept apart from the scope's settings (which live in the scope).

~/.config/scopes-gui.json (or $SCOPES_GUI_CONFIG).  Loading forgives: an unknown key is
ignored and a bad value is logged and replaced by its default, field by field.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

log = logging.getLogger("scopes_gui")

DEFAULTS = {
    "zoom": 1.0,             # interface zoom, 0.5-2.5
    "geometry": None,        # [x, y, w, h]
    "panel": True,           # side panel shown
    "save_dir": None,        # last folder used by Save As
    "theme": "system",       # system (follow the desktop), dark or light
}
_CHECKS = {
    "zoom": lambda v: isinstance(v, (int, float)) and 0.5 <= v <= 2.5,
    "geometry": lambda v: v is None or (isinstance(v, list) and len(v) == 4 and all(isinstance(x, int) for x in v)),
    "panel": lambda v: isinstance(v, bool),
    "save_dir": lambda v: v is None or isinstance(v, str),
    "theme": lambda v: v in ("system", "dark", "light"),
}


def path() -> Path:
    return Path(os.environ.get("SCOPES_GUI_CONFIG", "~/.config/scopes-gui.json")).expanduser()


def load(p: Path | None = None) -> dict:
    p = p or path()
    cfg = dict(DEFAULTS)
    try:
        raw = json.loads(p.read_text())
    except FileNotFoundError:
        return cfg
    except (OSError, ValueError) as e:
        log.warning("ignoring %s: %s", p, e)
        return cfg
    if not isinstance(raw, dict):
        log.warning("ignoring %s: not a JSON object", p)
        return cfg
    for key, value in raw.items():
        if key not in DEFAULTS:
            continue
        if _CHECKS[key](value):
            cfg[key] = value
        else:
            log.warning("%s: bad value for %s: %r (using %r)", p, key, value, DEFAULTS[key])
    return cfg


def save(cfg: dict, p: Path | None = None) -> None:
    p = p or path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({k: cfg.get(k, v) for k, v in DEFAULTS.items()}, indent=2) + "\n")
        tmp.replace(p)
    except OSError as e:
        log.warning("could not save %s: %s", p, e)
