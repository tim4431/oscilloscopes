"""Start the oscilloscope window.

    .venv/bin/python -m scopes_gui                  # the scope on the bus (asks which if there are several)
    .venv/bin/python -m scopes_gui --name rigol     # that scope: a running server's, or hosted here
    .venv/bin/python -m scopes_gui --sim            # a simulated scope (Rigol-like); --sim siglent
    .venv/bin/python -m scopes_gui --address ipc:///run/user/1000/insthub/scopes.sock --name rigol

If an insthub server has the scope (`insthub serve instruments.toml`, or the service), the
window uses it.  Otherwise it hosts that one scope itself, from instruments.toml, so scripts
can still reach it while the window is open (`insthub.device("rigol")`).  With --address it
only attaches to the server there and never hosts one; that is how insthub's window starts
it for a device (insthub-extension.toml).

The window checks that the device it found is an oscilloscope of this package (it says
`extension = "scopes"`), and stops with a message otherwise.
"""
from __future__ import annotations

import argparse
import logging
import sys
import tomllib
from pathlib import Path

import insthub
from insthub import qt
from PyQt6.QtWidgets import QProxyStyle, QStyle

from . import config, icons, theme
from .window import MainWindow

log = logging.getLogger("scopes_gui")
EXTENSION = "scopes"                       # what scopes.bus.Scope says it is
APP_ID = "scopes-gui"                      # = APP_ID in setup.sh: the launcher, StartupWMClass and the windows
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "instruments.toml"
OLD_SCOPE_COMMANDS = {"get_waveform", "get_settings", "live", "screenshot"}   # a scopes server from before "extension"


class _Style(QProxyStyle):
    """Tooltips after 0.3 s instead of Qt's 0.7 s."""

    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.StyleHint.SH_ToolTip_WakeUpDelay:
            return 300
        return super().styleHint(hint, option, widget, returnData)


class NotAScope(RuntimeError):
    pass


def is_scope(d: dict) -> bool:
    """Whether a device's describe() is an oscilloscope of this package."""
    return d.get("extension") == EXTENSION


def check(dev, name: str) -> None:
    try:
        d = dev.bus.with_timeout(3).describe()
    except Exception as e:
        raise NotAScope(f"The insthub device '{name}' does not answer ({type(e).__name__}: {e}).") from e
    if is_scope(d):
        return
    if "extension" not in d and OLD_SCOPE_COMMANDS <= set(d.get("commands", {})):
        raise NotAScope(f"The insthub device '{name}' is served by an older version of the scopes package, without "
                        "the common settings this window needs. Restart its server (insthub serve instruments.toml, "
                        "or insthub service restart scopes).")
    what = d.get("extension") or d.get("type", "?")
    raise NotAScope(f"The insthub device '{name}' is not an oscilloscope of this package ({what}, another "
                    "program's device). Start with --name to choose another name.")


def running_scopes() -> list[str]:
    """Names of the scope devices that running servers on this computer offer."""
    names = []
    for srv in insthub.discover():
        for dev in srv.get("devices", []):
            try:
                if is_scope(insthub.device(dev).bus.with_timeout(2).describe()):
                    names.append(dev)
            except Exception:
                continue
    return names


def configured_scopes(path: Path) -> dict[str, dict]:
    """The [devices.x] tables of a server file whose driver is scopes.bus:Scope."""
    try:
        with open(path, "rb") as f:
            devices = tomllib.load(f).get("devices", {})
    except FileNotFoundError:
        return {}
    return {name: spec for name, spec in devices.items() if spec.get("driver") == "scopes.bus:Scope"}


def choose(names: list[str], what: str, describe=lambda n: n) -> str | None:
    """One of `names`: the only one, or the one the user picks."""
    if len(names) == 1:
        return names[0]
    from PyQt6.QtWidgets import QInputDialog

    items = [describe(n) for n in names]
    item, ok = QInputDialog.getItem(None, "Oscilloscope", f"Which scope ({what})?", items, 0, False)
    return names[items.index(item)] if ok else None


def host(name: str, spec: dict):
    """A server in this process for one scope, from its [devices.x] table."""
    from insthub import config as insthub_config

    dev = insthub_config.build_device(name, spec)
    server = insthub.Server(name, [dev]).start()
    log.info("hosting '%s' on the bus (%s)", name, spec.get("resource", "?"))
    return server.device(name), server


def connect(name: str | None, address: str | None, sim: str | None, config_path: Path):
    """(device proxy, server or None, hosted, name).  NotAScope with the reason if there is none."""
    if address is not None:
        if not name:
            raise NotAScope("--address needs --name: which device of that server")
        dev = insthub.device(name, address)
        check(dev, name)
        return dev, None, False, name
    if sim is not None:
        name = name or f"scope-sim-{sim}"
        try:
            insthub.locate(name)
        except insthub.DeviceNotFound:
            dev, server = host(name, {"driver": "scopes.bus:Scope", "model": "simulated", "family": sim})
            return dev, server, True, name
        dev = insthub.device(name)
        check(dev, name)
        return dev, None, False, name
    if name is None:
        found = running_scopes()
        if found:
            name = choose(found, "running on the bus")
            if name is None:
                raise NotAScope("No scope chosen.")
    if name is not None:
        try:
            insthub.locate(name)
        except insthub.DeviceNotFound:
            pass
        else:
            dev = insthub.device(name)
            check(dev, name)
            log.info("using the running server for '%s'", name)
            return dev, None, False, name
    specs = configured_scopes(config_path)
    if name is None:
        if not specs:
            raise NotAScope(f"No scope is running on insthub and {config_path} lists none. "
                            "For a demo without hardware: python -m scopes_gui --sim")
        name = choose(sorted(specs), f"from {config_path.name}",
                      lambda n: f"{n}: {specs[n].get('description', '')} ({specs[n].get('resource', '?')})")
        if name is None:
            raise NotAScope("No scope chosen.")
    if name not in specs:
        raise NotAScope(f"No running server has a device '{name}', and {config_path} does not list it "
                        f"(it lists {', '.join(sorted(specs)) or 'none'}).")
    dev, server = host(name, specs[name])
    return dev, server, True, name


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m scopes_gui", description="Oscilloscope window (Rigol, Siglent, ...)")
    ap.add_argument("--name", help="insthub device name of the scope (default: the one running, or ask)")
    ap.add_argument("--address", help="only attach to the server at this insthub address (tcp://host:port, "
                                      "ipc:///path); never host one")
    ap.add_argument("--sim", nargs="?", const="rigol", choices=["rigol", "siglent"],
                    help="a simulated scope, no hardware (default: Rigol-like)")
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG,
                    help=f"server file to host a scope from when none runs (default: {DEFAULT_CONFIG.name})")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    from PyQt6.QtWidgets import QApplication

    if QApplication.instance() is None:   # WM_CLASS from argv[0], so the dock matches the launcher (setup.sh)
        QApplication([APP_ID, *sys.argv[1:]])
    app = qt.application()
    app.setStyle(_Style("Fusion"))
    app.setApplicationName("Oscilloscope")
    app.setDesktopFileName(APP_ID)
    app.setWindowIcon(icons.app_icon())
    cfg = config.load()
    theme.use(theme.resolve(cfg["theme"]))
    app.setPalette(theme.qpalette())
    app.setStyleSheet(theme.stylesheet(theme.Metrics(cfg["zoom"])))
    try:
        dev, server, hosted, name = connect(args.name, args.address, args.sim, args.config)
    except NotAScope as e:
        from PyQt6.QtWidgets import QMessageBox

        log.error("%s", e)
        QMessageBox.critical(None, "Oscilloscope", str(e))
        return 2
    win = MainWindow(dev, server=server, hosted=hosted, name=name, cfg=cfg)
    win.show()
    try:
        return qt.run(app)
    finally:
        win.shutdown()


if __name__ == "__main__":
    sys.exit(main())
