"""Tests need no scope, no network and no display: the simulated scope and the SCPI fakes stand
in for the instruments, Qt runs offscreen, and the GUI's config file is a temporary one."""
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def _isolated_config(tmp_path, monkeypatch):
    """Never read or write the user's ~/.config/scopes-gui.json."""
    monkeypatch.setenv("SCOPES_GUI_CONFIG", str(tmp_path / "gui.json"))


def wait_for(cond, seconds: float = 5.0, step: float = 0.01):
    t = time.time()
    while not cond():
        assert time.time() - t < seconds, "timed out"
        time.sleep(step)
