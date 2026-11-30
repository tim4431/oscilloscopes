"""Render the GUI screenshots in docs/images, headlessly.

    .venv/bin/python tools/gui_screenshots.py                # from the simulator
    .venv/bin/python tools/gui_screenshots.py --real rigol   # the real scope, through the running server

--real only attaches to a server that already runs (insthub serve instruments.toml) and only
reads: the window switches the live traces on and hands them back on closing; no setting of
the scope is changed.
"""
import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["SCOPES_GUI_CONFIG"] = str(Path(tempfile.mkdtemp()) / "gui.json")   # leave the user's config alone
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import insthub
from insthub import qt

from scopes.bus import Scope
from scopes_gui.__main__ import _Style, check
from scopes_gui.window import MainWindow

OUT = ROOT / "docs" / "images"


def pump(app, seconds):
    t = time.time()
    while time.time() - t < seconds:
        app.processEvents()
        time.sleep(0.01)


def light(win, app):
    win.theme_mode = "light"
    win._restyle()
    pump(app, 1)


def simulator(app):
    for family in ("rigol", "siglent"):
        name = f"shots-{family}"
        dev = Scope(name, "simulated", family=family, speed=2)
        srv = insthub.Server(name, [dev], ipc=False).start()
        win = MainWindow(srv.device(name), server=srv, hosted=True, name=name)
        win.resize(1500, 900)
        win.show()
        pump(app, 3)
        if family == "rigol":
            win._configure(ch2_offset=-1.0, trigger_level=0.2)
            pump(app, 1.5)
            win.act("cursors")
            win.cursor_lines[0].setValue(-0.25e-3)
            win.cursor_lines[1].setValue(0.75e-3)
            pump(app, 1)
            win.grab().save(str(OUT / "gui-sim.png"))
            light(win, app)
            win.grab().save(str(OUT / "gui-sim-light.png"))
            win.theme_mode = "dark"
            win._restyle()
            win.act("help")
            pump(app, 0.5)
            win.grab().save(str(OUT / "gui-help.png"))
            win.act("help")
            dev.sim_model.unplugged = True
            pump(app, 3)
            win.grab().save(str(OUT / "gui-offline.png"))
            dev.sim_model.unplugged = False
            pump(app, 3)
            win.dev.bus.pause(by="insthub gui")
            pump(app, 2)
            win.grab().save(str(OUT / "gui-paused.png"))
            win.dev.bus.resume()
            pump(app, 2)
        else:
            win.grab().save(str(OUT / "gui-sim-siglent.png"))
        win.shutdown()
        win.close()
    print(f"wrote gui-sim.png, gui-sim-light.png, gui-help.png, gui-offline.png, gui-paused.png, "
          f"gui-sim-siglent.png in {OUT}")


def real(app, name):
    dev = insthub.device(name)
    check(dev, name)
    win = MainWindow(dev, server=None, hosted=False, name=name)
    win.resize(1500, 900)
    win.show()
    pump(app, 5)
    win.grab().save(str(OUT / f"gui-{name}.png"))
    light(win, app)
    win.grab().save(str(OUT / f"gui-{name}-light.png"))
    win.shutdown()
    print(f"wrote gui-{name}.png, gui-{name}-light.png in {OUT}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--real", metavar="NAME", help="capture this scope through the running server (read-only)")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    app = qt.application()
    app.setStyle(_Style("Fusion"))
    if args.real:
        real(app, args.real)
    else:
        simulator(app)


if __name__ == "__main__":
    main()
