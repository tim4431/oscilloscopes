"""The palettes and the Qt style sheet.  Nothing else in the GUI defines a colour.

Two palettes, dark and light, with the same token names; `use()` switches the module's
tokens, and the window re-applies everything that holds a colour.  Chrome colours follow
the lab's interface guide (~/Code/inst_gui_design): one accent means "on"; green, amber
and red mean good, warning and error, and nothing else.

Channel colours are measurement graphics, kept apart from the chrome.  They follow each
make's own front panel (Rigol: yellow, cyan, magenta, blue; Siglent: yellow, magenta,
cyan, green), so a trace on this screen has the colour of the ring on its probe and of
the trace on the instrument.  They appear on traces, channel labels and channel
controls only, never on a status chip, so a green CH4 never reads as "good".  The light
palette has darker variants of each (yellow on white cannot be read).
"""
from __future__ import annotations

PALETTES = {
    "dark": dict(
        BG="#111318", SURFACE="#1a1d24", SURFACE_2="#232733", BORDER="#2b303b",
        TEXT="#e8ebf0", SUBTEXT="#9aa3b2", MUTED="#6b7383",
        ACCENT="#3b82f6", ACCENT_TEXT="#93c5fd",
        GOOD="#22c55e", GOOD_TEXT="#86efac", WARN="#f59e0b", WARN_TEXT="#fcd34d", BAD="#ef4444", BAD_TEXT="#fca5a5",
        PLOT_BG="#0c0e12", GRID="#2a2f3a", GRID_MAJOR="#3a4150", REFERENCE="#94a3b8", CURSOR="#e2e8f0",
        STATE_COLOURS={"neutral": ("#232733", "#9aa3b2"), "accent": ("#1e3a5f", "#93c5fd"),
                       "good": ("#14321f", "#86efac"), "warn": ("#3a2a0c", "#fcd34d"), "bad": ("#3b1414", "#fca5a5")},
    ),
    "light": dict(
        BG="#f3f4f6", SURFACE="#ffffff", SURFACE_2="#eceff3", BORDER="#d5dae2",
        TEXT="#151922", SUBTEXT="#4a5263", MUTED="#8a92a0",
        ACCENT="#2563eb", ACCENT_TEXT="#1d4ed8",
        GOOD="#16a34a", GOOD_TEXT="#15803d", WARN="#d97706", WARN_TEXT="#92400e", BAD="#dc2626", BAD_TEXT="#b91c1c",
        PLOT_BG="#ffffff", GRID="#e3e6ec", GRID_MAJOR="#c3c9d3", REFERENCE="#64748b", CURSOR="#334155",
        STATE_COLOURS={"neutral": ("#eceff3", "#4a5263"), "accent": ("#dbeafe", "#1d4ed8"),
                       "good": ("#dcfce7", "#15803d"), "warn": ("#fef3c7", "#92400e"), "bad": ("#fee2e2", "#b91c1c")},
    ),
}
#: Channel colours per make and palette (see the module doc).  Unknown makes use "rigol".
CHANNELS = {
    "rigol": {"dark": {1: "#f5d90a", 2: "#22d3ee", 3: "#e879f9", 4: "#60a5fa"},
              "light": {1: "#a16207", 2: "#0e7490", 3: "#a21caf", 4: "#1d4ed8"}},
    "siglent": {"dark": {1: "#f5d90a", 2: "#f472b6", 3: "#22d3ee", 4: "#4ade80"},
                "light": {1: "#a16207", 2: "#be185d", 3: "#0e7490", 4: "#15803d"}},
}
MODES = ("system", "dark", "light")   # "system" follows the desktop's colour scheme

# The tokens, set by use().  Listed here so that readers (and linters) see every name.
NAME = "dark"
BG = SURFACE = SURFACE_2 = BORDER = TEXT = SUBTEXT = MUTED = ACCENT = ACCENT_TEXT = ""
GOOD = GOOD_TEXT = WARN = WARN_TEXT = BAD = BAD_TEXT = ""
PLOT_BG = GRID = GRID_MAJOR = REFERENCE = CURSOR = ""
STATE_COLOURS: dict = {}


def use(name: str) -> None:
    """Make `name` ("dark" or "light") the current palette."""
    global NAME
    NAME = name
    globals().update(PALETTES[name])


def channel(c: int, family: str | None = None) -> str:
    """The colour of channel c for a make ("rigol", "siglent"; others use rigol's) in the current palette."""
    table = CHANNELS.get(family or "rigol", CHANNELS["rigol"])[NAME]
    return table.get(int(c), TEXT)


def resolve(mode: str) -> str:
    """"dark" or "light" for a mode; "system" asks Qt for the desktop's scheme (dark if unknown)."""
    if mode in PALETTES:
        return mode
    try:
        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QGuiApplication

        return "light" if QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Light else "dark"
    except Exception:
        return "dark"


def qpalette():
    """A QPalette from the tokens, so Qt's own dialogs (Save As) match the window."""
    from PyQt6.QtGui import QColor, QPalette

    pal = QPalette()
    R, G = QPalette.ColorRole, QPalette.ColorGroup
    for role, colour in ((R.Window, BG), (R.WindowText, TEXT), (R.Base, SURFACE), (R.AlternateBase, SURFACE_2),
                         (R.Text, TEXT), (R.Button, SURFACE_2), (R.ButtonText, TEXT), (R.Highlight, ACCENT),
                         (R.HighlightedText, "#ffffff"), (R.ToolTipBase, SURFACE), (R.ToolTipText, TEXT),
                         (R.PlaceholderText, MUTED), (R.Link, ACCENT), (R.Mid, BORDER), (R.Midlight, SURFACE_2),
                         (R.Dark, BORDER), (R.Light, SURFACE)):
        pal.setColor(role, QColor(colour))
    for role in (R.WindowText, R.Text, R.ButtonText):
        pal.setColor(G.Disabled, role, QColor(MUTED))
    return pal


use("dark")


def rgba(hex_colour: str, alpha: float) -> str:
    h = hex_colour.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return f"rgba({r}, {g}, {b}, {alpha:.3f})"


class Metrics:
    """Every size in the GUI goes through one interface zoom (50-250 %)."""

    def __init__(self, zoom: float = 1.0):
        self.zoom = zoom

    def px(self, n: float) -> int:
        return max(1, round(n * self.zoom))

    def font(self, n: float) -> int:
        return max(6, round(n * self.zoom))


def stylesheet(m: Metrics) -> str:
    px, f = m.px, m.font
    return f"""
* {{ color: {TEXT}; font-size: {f(13)}px; }}
QMainWindow, #central {{ background: {BG}; }}
QToolTip {{ background: {SURFACE}; color: {TEXT}; border: 1px solid {BORDER}; padding: {px(6)}px {px(8)}px;
            border-radius: {px(6)}px; font-size: {f(12)}px; }}

#statusBar {{ background: {SURFACE}; border-bottom: 1px solid {BORDER}; }}
#deviceName {{ font-weight: 600; font-size: {f(15)}px; }}
#deviceSub {{ color: {SUBTEXT}; font-size: {f(12)}px; }}
#rate {{ color: {SUBTEXT}; font-size: {f(12)}px; }}
*[cls="chip"] {{ border-radius: {px(11)}px; padding: {px(3)}px {px(10)}px; font-size: {f(12)}px; }}

#plotFrame {{ background: {PLOT_BG}; border: 1px solid {BORDER}; border-radius: {px(10)}px; }}
*[cls="annot"] {{ color: {SUBTEXT}; font-size: {f(12)}px; }}
*[cls="badge"] {{ font-size: {f(12)}px; padding: {px(2)}px {px(6)}px; border-radius: {px(5)}px; }}

#sidePanel {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: {px(8)}px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {BORDER}; border-radius: {px(4)}px; min-height: {px(30)}px; }}
QScrollBar::handle:vertical:hover {{ background: {MUTED}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
*[cls="card"] {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: {px(10)}px; }}
*[cls="cardTitle"] {{ font-weight: 600; font-size: {f(13)}px; }}
*[cls="cardSub"] {{ color: {MUTED}; font-size: {f(11)}px; }}
*[cls="fieldLabel"] {{ color: {SUBTEXT}; font-size: {f(12)}px; }}
*[cls="hint"] {{ color: {MUTED}; font-size: {f(11)}px; }}
*[cls="value"] {{ color: {TEXT}; font-size: {f(13)}px; }}
*[cls="valueWarn"] {{ color: {WARN_TEXT}; font-size: {f(13)}px; }}
*[cls="colHead"] {{ font-weight: 600; font-size: {f(12)}px; }}

QLineEdit {{ background: {BG}; border: 1px solid {BORDER}; border-radius: {px(6)}px; padding: {px(4)}px {px(8)}px;
             selection-background-color: {ACCENT}; font-size: {f(13)}px; }}
QLineEdit:focus {{ border: 1px solid {ACCENT}; }}
QLineEdit:disabled {{ color: {MUTED}; }}
QLineEdit[state="pending"] {{ color: {WARN_TEXT}; border: 1px solid {WARN}; }}
QLineEdit[state="error"] {{ color: {BAD_TEXT}; border: 1px solid {BAD}; }}

QPushButton {{ background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: {px(6)}px;
               padding: {px(4)}px {px(9)}px; font-size: {f(12)}px; }}
QPushButton:hover {{ border: 1px solid {MUTED}; }}
QPushButton:pressed {{ background: {BORDER}; }}
QPushButton:checked {{ background: {ACCENT}; border: 1px solid {ACCENT}; color: white; }}
QPushButton:disabled {{ color: {MUTED}; background: {SURFACE}; }}
QPushButton[cls="seg"] {{ border-radius: 0; padding: {px(3)}px {px(8)}px; font-size: {f(12)}px; }}
QPushButton[cls="seg"][pos="first"] {{ border-top-left-radius: {px(6)}px; border-bottom-left-radius: {px(6)}px; }}
QPushButton[cls="seg"][pos="last"] {{ border-top-right-radius: {px(6)}px; border-bottom-right-radius: {px(6)}px; }}
QPushButton[cls="seg"][pos="only"] {{ border-radius: {px(6)}px; }}

#toolDock {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: {px(12)}px; }}
#toolDock QToolButton {{ background: transparent; border: none; border-radius: {px(8)}px; padding: {px(5)}px; }}
#toolDock QToolButton:hover {{ background: {SURFACE_2}; }}
#toolDock QToolButton:checked {{ background: {ACCENT}; }}
#toolDock QToolButton:disabled {{ background: transparent; }}
QToolButton[cls="textAction"] {{ background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: {px(6)}px;
                                  padding: {px(3)}px {px(8)}px; font-size: {f(12)}px; }}
QToolButton[cls="textAction"]:hover {{ border: 1px solid {MUTED}; }}
QToolButton[cls="textAction"]:checked {{ background: {ACCENT}; border: 1px solid {ACCENT}; color: white; }}
QToolButton[cls="textAction"]:disabled {{ color: {MUTED}; background: {SURFACE}; }}
#dockSep {{ background: {BORDER}; }}

*[cls="toast"] {{ background: {SURFACE}; border: 1px solid {BORDER}; border-left: {px(3)}px solid {ACCENT};
          border-radius: {px(8)}px; }}
*[cls="toast"][level="good"] {{ border-left-color: {GOOD}; }}
*[cls="toast"][level="warn"] {{ border-left-color: {WARN}; }}
*[cls="toast"][level="bad"] {{ border-left-color: {BAD}; }}
#banner {{ background: {rgba(SURFACE, 0.96)}; border: 1px solid {BAD}; border-radius: {px(12)}px; }}
#bannerTitle {{ font-weight: 600; font-size: {f(16)}px; color: {BAD_TEXT}; }}
#banner[variant="warn"] {{ border-color: {WARN}; }}
#banner[variant="warn"] #bannerTitle {{ color: {WARN_TEXT}; }}
#bannerBody {{ color: {TEXT}; font-size: {f(13)}px; }}
#bannerHint {{ color: {SUBTEXT}; font-size: {f(12)}px; }}
#pill {{ background: {rgba(SURFACE, 0.94)}; border: 1px solid {BORDER}; border-radius: {px(14)}px; }}
#help {{ background: {rgba(SURFACE, 0.97)}; border: 1px solid {BORDER}; border-radius: {px(14)}px; }}
#helpTitle {{ font-weight: 600; font-size: {f(16)}px; }}
*[cls="helpGroup"] {{ color: {ACCENT_TEXT}; font-weight: 600; font-size: {f(12)}px; }}
*[cls="keycap"] {{ background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: {px(4)}px; padding: {px(1)}px {px(6)}px;
           font-size: {f(11)}px; color: {TEXT}; }}
"""


def keycap_html(key: str) -> str:
    """A keycap for rich-text tooltips (Qt rich text has no borders: a filled box instead)."""
    return f"<span style='background-color:{SURFACE_2}; color:{TEXT};'>&nbsp;{key}&nbsp;</span>"
