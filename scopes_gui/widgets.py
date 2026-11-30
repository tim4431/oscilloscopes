"""Building blocks of the window: chips, status bar, cards, value fields, segmented choices,
the tool dock, toasts, the banner, the progress pill and the help card.  Colours come from
theme.py, sizes from one Metrics object (the interface zoom).

They follow the HP 8562A GUI's widgets (~/Code/hp_8562a_gpib/hp8562a_gui/widgets.py), so the
lab's instrument programs look and behave alike."""
from __future__ import annotations

import time

from PyQt6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import icons, theme, units

QWIDGETSIZE_MAX = (1 << 24) - 1     # Qt's "no maximum" for a widget size


def styled(widget, cls: str):
    widget.setProperty("cls", cls)
    return widget


def label(text: str = "", cls: str = "value") -> QLabel:
    return styled(QLabel(text), cls)


def repolish(widget) -> None:
    widget.style().unpolish(widget)
    widget.style().polish(widget)


# --- status bar --------------------------------------------------------------------------
class Dot(QWidget):
    """The live / offline dot."""

    def __init__(self, m: theme.Metrics):
        super().__init__()
        self.m = m
        self.colour = theme.MUTED
        self.setFixedSize(m.px(14), m.px(14))

    def set_colour(self, colour: str) -> None:
        if colour != self.colour:
            self.colour = colour
            self.update()

    def rescale(self) -> None:
        self.setFixedSize(self.m.px(14), self.m.px(14))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QColor(self.colour)
        halo = QColor(c)
        halo.setAlpha(60)
        r = self.width() / 2
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QPointF(r, r), r, r)
        p.setBrush(c)
        p.drawEllipse(QPointF(r, r), r * 0.58, r * 0.58)


class Chip(QLabel):
    """A state chip: neutral, accent, good, warn or bad."""

    def __init__(self, text: str = "", variant: str = "neutral"):
        super().__init__(text)
        styled(self, "chip")
        self.variant = None
        self.set_variant(variant)

    def set_variant(self, variant: str) -> None:
        if variant != self.variant:
            self.variant = variant
            bg, fg = theme.STATE_COLOURS[variant]
            self.setStyleSheet(f"background: {bg}; color: {fg};")

    def refresh(self) -> None:
        """Re-apply the colours after a palette change."""
        v, self.variant = self.variant, None
        self.set_variant(v or "neutral")

    def show_as(self, text: str | None, variant: str = "neutral", tip: str = "") -> None:
        if not text:
            self.hide()
            return
        self.setText(text)
        self.set_variant(variant)
        self.setToolTip(tip)
        self.show()


class StatusBar(QFrame):
    def __init__(self, m: theme.Metrics):
        super().__init__()
        self.setObjectName("statusBar")
        self.m = m
        lay = QHBoxLayout(self)
        self.lay = lay
        self.dot = Dot(m)
        self.name = QLabel("Oscilloscope")
        self.name.setObjectName("deviceName")
        self.sub = QLabel("")
        self.sub.setObjectName("deviceSub")
        lay.addWidget(self.dot)
        lay.addWidget(self.name)
        lay.addWidget(self.sub)
        self.left = QHBoxLayout()
        lay.addLayout(self.left)
        lay.addStretch(1)
        self.right = QHBoxLayout()
        lay.addLayout(self.right)
        self.rate = QLabel("")
        self.rate.setObjectName("rate")
        lay.addWidget(self.rate)
        self.rescale()

    def chip(self, side: str = "left") -> Chip:
        c = Chip()
        c.hide()
        (self.left if side == "left" else self.right).addWidget(c)
        return c

    def rescale(self) -> None:
        px = self.m.px
        self.lay.setContentsMargins(px(14), px(7), px(14), px(7))
        self.lay.setSpacing(px(8))
        self.left.setSpacing(px(6))
        self.right.setSpacing(px(6))
        self.dot.rescale()


# --- cards ---------------------------------------------------------------------------------
class Card(QFrame):
    """A titled card with a grid of rows."""

    def __init__(self, title: str, m: theme.Metrics, sub: str = ""):
        super().__init__()
        styled(self, "card")
        self.m = m
        self.outer = QVBoxLayout(self)
        head = QHBoxLayout()
        self.title = label(title, "cardTitle")
        self.sub = label(sub, "cardSub")
        head.addWidget(self.title)
        head.addStretch(1)
        head.addWidget(self.sub)
        self.outer.addLayout(head)
        self.grid = QGridLayout()
        self.grid.setColumnStretch(1, 1)
        self.outer.addLayout(self.grid)
        self.rows = 0
        self.rescale()

    def add_row(self, name: str, *widgets, tip: str = "") -> QLabel:
        lab = label(name, "fieldLabel")
        if tip:
            lab.setToolTip(tip)
        self.grid.addWidget(lab, self.rows, 0)
        for col, w in enumerate(widgets, start=1):
            self.grid.addWidget(w, self.rows, col)
        self.rows += 1
        return lab

    def add_wide(self, widget) -> None:
        self.grid.addWidget(widget, self.rows, 0, 1, 3)
        self.rows += 1

    def rescale(self) -> None:
        px = self.m.px
        self.outer.setContentsMargins(px(12), px(10), px(12), px(12))
        self.outer.setSpacing(px(8))
        self.grid.setHorizontalSpacing(px(8))
        self.grid.setVerticalSpacing(px(6))


class ValueField(QLineEdit):
    """A field that shows the scope's value and takes a new one.

    Enter applies, Esc (or leaving the field) puts the scope's value back, Up/Down and
    PgUp/PgDn step it (Shift: finer).  While a change is on its way the text is amber;
    a value that cannot be read turns the field red and says why.  The wheel does
    nothing: it scrolls the panel (see window.py, "No continuous controls")."""

    committed = pyqtSignal(object)
    stepped = pyqtSignal(int, bool)
    invalid = pyqtSignal(str)

    def __init__(self, unit: str, tip: str = ""):
        super().__init__()
        self.unit = unit            # "V", "V/div", "s", "s/div": what the field takes
        self.shown = ""
        self.editing = False
        self.setToolTip(tip)
        self.textEdited.connect(self._edited)
        self.returnPressed.connect(self.commit)
        self.setMinimumWidth(80)

    def _edited(self, _):
        self.editing = True
        self.set_state("")

    def show_value(self, text: str, force: bool = False) -> None:
        """Show the scope's value, unless the user is typing in this field."""
        self.shown = text
        if force or not (self.editing and self.hasFocus()):
            self.editing = False
            if self.text() != text:
                self.setText(text)
                self.setCursorPosition(0)

    def set_state(self, state: str) -> None:
        if self.property("state") != state:
            self.setProperty("state", state)
            repolish(self)

    def commit(self) -> None:
        try:
            value = units.parse(self.text(), self.unit, units.display_scale(self.shown))
        except units.ParseError as e:
            self.set_state("error")
            self.invalid.emit(str(e))
            return
        self.editing = False
        self.set_state("pending")
        self.committed.emit(value)
        self.clearFocus()

    def revert(self) -> None:
        self.editing = False
        if self.property("state") == "error":
            self.set_state("")
        self.setText(self.shown)

    def event(self, ev):
        if ev.type() == QEvent.Type.ShortcutOverride and ev.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Up,
                                                                       Qt.Key.Key_Down, Qt.Key.Key_PageUp,
                                                                       Qt.Key.Key_PageDown):
            ev.accept()   # these keys belong to the field while it has focus
            return True
        return super().event(ev)

    def keyPressEvent(self, ev):
        k = ev.key()
        fine = bool(ev.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if k == Qt.Key.Key_Escape:
            self.revert()
            self.clearFocus()
        elif k in (Qt.Key.Key_Up, Qt.Key.Key_PageUp):
            self.stepped.emit(+1, fine)
        elif k in (Qt.Key.Key_Down, Qt.Key.Key_PageDown):
            self.stepped.emit(-1, fine)
        else:
            super().keyPressEvent(ev)

    def wheelEvent(self, ev):
        ev.ignore()      # the wheel scrolls the panel: each step would cost a settings change and a read-back

    def focusInEvent(self, ev):
        super().focusInEvent(ev)
        QTimer.singleShot(0, self.selectAll)

    def focusOutEvent(self, ev):
        super().focusOutEvent(ev)
        if self.editing:
            self.revert()


# --- tool dock -------------------------------------------------------------------------------
class ToolDock(QFrame):
    """The icon dock along the bottom: groups of actions, separated by thin lines."""

    def __init__(self, groups, m: theme.Metrics):
        super().__init__()
        self.setObjectName("toolDock")
        self.m = m
        self.lay = QHBoxLayout(self)
        self.buttons: list[QToolButton] = []
        self.seps: list[QFrame] = []
        for gi, group in enumerate(groups):
            if gi:
                sep = QFrame()
                sep.setObjectName("dockSep")
                self.lay.addWidget(sep)
                self.seps.append(sep)
            for action in group:
                b = QToolButton()
                b.setDefaultAction(action)
                b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                b.setAutoRaise(True)
                self.lay.addWidget(b)
                self.buttons.append(b)
        self.rescale()

    def rescale(self) -> None:
        px = self.m.px
        self.lay.setContentsMargins(px(8), px(6), px(8), px(6))
        self.lay.setSpacing(px(4))
        for b in self.buttons:
            b.setIconSize(QSize(px(22), px(22)))
        for s in self.seps:
            s.setFixedSize(1, px(24))


# --- overlays --------------------------------------------------------------------------------
class Toasts(QWidget):
    """Brief messages, bottom right, newest at the bottom; 6 s each, at most 4."""

    LIFE = 6.0
    MAX = 4

    def __init__(self, parent, m: theme.Metrics):
        super().__init__(parent)
        self.m = m
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.addStretch(1)
        self.items: list[tuple[QFrame, float, QGraphicsOpacityEffect]] = []
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(50)
        self.log: list[tuple[float, str, str]] = []   # every message, for tests and the log

    def show_message(self, text: str, level: str = "info") -> None:
        self.log.append((time.time(), level, text))
        frame = styled(QFrame(), "toast")
        frame.setProperty("level", level)
        lay = QHBoxLayout(frame)
        px = self.m.px
        lay.setContentsMargins(px(12), px(8), px(14), px(8))
        msg = QLabel(text)
        width = min(msg.sizeHint().width(), px(400))
        msg.setWordWrap(True)
        msg.setFixedWidth(width)                     # a fixed width lets the height follow the wrapping
        msg.setFixedHeight(msg.heightForWidth(width))
        lay.addWidget(msg)
        eff = QGraphicsOpacityEffect(frame)
        eff.setOpacity(1.0)
        frame.setGraphicsEffect(eff)
        self.lay.addWidget(frame, 0, Qt.AlignmentFlag.AlignRight)
        self.items.append((frame, time.monotonic(), eff))
        while len(self.items) > self.MAX:
            self._drop(self.items[0])
        self.adjustSize()
        self.reposition()
        self.raise_()

    def _drop(self, item) -> None:
        self.items.remove(item)
        item[0].deleteLater()

    def _tick(self) -> None:
        now = time.monotonic()
        for item in list(self.items):
            age = now - item[1]
            if age > self.LIFE:
                self._drop(item)
            elif age > self.LIFE - 1:
                item[2].setOpacity(max(0.0, self.LIFE - age))

    anchor: QWidget | None = None     # toasts sit in the bottom right corner of this widget

    def reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        px = self.m.px
        a = self.anchor or parent
        r = a.geometry() if a is not parent else parent.rect()
        if a is not parent and a.parentWidget() is not parent:
            top_left = a.mapTo(parent, a.rect().topLeft())
            r.moveTopLeft(top_left)
        w = min(px(460), r.width() - px(24))
        geo = (r.right() - w - px(12), r.top() + px(40), w, max(r.height() - px(110), 10))   # above the axis
        if self.geometry().getRect() != geo:
            self.setGeometry(*geo)


class Spinner(QWidget):
    def __init__(self, m: theme.Metrics):
        super().__init__()
        self.m = m
        self.angle = 0
        self.setFixedSize(m.px(16), m.px(16))
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._spin)
        self.timer.start(40)

    def _spin(self):
        if self.isVisible():
            self.angle = (self.angle + 24) % 360
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        pen = QPen(QColor(theme.WARN), max(2, w / 8))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        r = QRectF(w * 0.15, w * 0.15, w * 0.7, w * 0.7)
        p.drawArc(r, -self.angle * 16, 270 * 16)


class Pill(QFrame):
    """Something in progress, with a spinner; the picture stays visible."""

    def __init__(self, parent, m: theme.Metrics):
        super().__init__(parent)
        self.setObjectName("pill")
        self.m = m
        lay = QHBoxLayout(self)
        self.lay = lay
        self.spinner = Spinner(m)
        self.text = QLabel("")
        lay.addWidget(self.spinner)
        lay.addWidget(self.text)
        self.hide()
        self.rescale()

    def rescale(self):
        px = self.m.px
        self.lay.setContentsMargins(px(12), px(6), px(14), px(6))
        self.lay.setSpacing(px(8))
        self.spinner.setFixedSize(px(16), px(16))

    def show_text(self, text: str | None, anchor: QWidget | None = None) -> None:
        if not text:
            self.hide()
            return
        if self.text.text() != text:
            self.text.setText(text)
            self.adjustSize()
        if anchor is not None:
            pos = anchor.mapTo(self.parentWidget(), anchor.rect().topLeft())
            self.move(pos.x() + (anchor.width() - self.width()) // 2, pos.y() + self.m.px(12))
        self.show()
        self.raise_()


class Banner(QFrame):
    """A problem that blocks the measurement: what happened, what the app is doing, what you can do."""

    def __init__(self, parent, m: theme.Metrics):
        super().__init__(parent)
        self.setObjectName("banner")
        self.m = m
        lay = QVBoxLayout(self)
        self.lay = lay
        self.title = QLabel("")
        self.title.setObjectName("bannerTitle")
        self.body = QLabel("")
        self.body.setObjectName("bannerBody")
        self.hint = QLabel("")
        self.hint.setObjectName("bannerHint")
        for w in (self.title, self.body, self.hint):
            w.setWordWrap(True)
            w.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lay.addWidget(w)
        self.hide()
        self.rescale()

    def rescale(self):
        px = self.m.px
        self.lay.setContentsMargins(px(22), px(16), px(22), px(18))
        self.lay.setSpacing(px(6))
        self.setFixedWidth(px(560))

    def show_message(self, title, body, hint, anchor: QWidget, variant: str = "bad") -> None:
        """variant "bad": the measurement is broken (red); "warn": it is on hold on purpose (amber)."""
        if self.property("variant") != variant:
            self.setProperty("variant", variant)
            repolish(self)
            for w in (self.title, self.body, self.hint):
                repolish(w)
        if (self.title.text(), self.body.text(), self.hint.text()) != (title, body, hint):
            self.title.setText(title)
            self.body.setText(body)
            self.hint.setText(hint)
            m = self.lay.contentsMargins()
            inner = self.width() - m.left() - m.right()
            for w in (self.title, self.body, self.hint):   # wrapped labels: height from the width
                w.setMinimumHeight(0)                       # (Qt measures no less than the old fixed height)
                w.setMaximumHeight(QWIDGETSIZE_MAX)
                w.setFixedHeight(w.heightForWidth(inner))
            self.adjustSize()
        pos = anchor.mapTo(self.parentWidget(), anchor.rect().topLeft())
        self.move(pos.x() + (anchor.width() - self.width()) // 2,
                  pos.y() + (anchor.height() - self.height()) // 2)
        self.show()
        self.raise_()


class HelpCard(QFrame):
    """Every shortcut, grouped; built from the action table.  Esc or a click closes it."""

    closed = pyqtSignal()

    def __init__(self, parent, m: theme.Metrics):
        super().__init__(parent)
        self.setObjectName("help")
        self.m = m
        self.hide()

    def build(self, groups: list[tuple[str, list[tuple[str, str]]]]) -> None:
        old = self.layout()
        if old is not None:
            QWidget().setLayout(old)   # discard the old layout and its children
        px = self.m.px
        outer = QVBoxLayout(self)
        outer.setContentsMargins(px(24), px(18), px(24), px(20))
        outer.setSpacing(px(12))
        title = QLabel("Keys and mouse")
        title.setObjectName("helpTitle")
        outer.addWidget(title)
        cols = QHBoxLayout()
        cols.setSpacing(px(28))
        outer.addLayout(cols)
        per_col = (len(groups) + 2) // 3
        for c in range(3):
            col = QVBoxLayout()
            col.setSpacing(px(4))
            for name, rows in groups[c * per_col:(c + 1) * per_col]:
                col.addWidget(label(name, "helpGroup"))
                grid = QGridLayout()
                grid.setHorizontalSpacing(px(10))
                grid.setVerticalSpacing(px(3))
                for r, (key, text) in enumerate(rows):
                    cap = label(key, "keycap")
                    cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    grid.addWidget(cap, r, 0, Qt.AlignmentFlag.AlignLeft)
                    grid.addWidget(label(text, "fieldLabel"), r, 1)
                col.addLayout(grid)
                col.addSpacing(px(8))
            col.addStretch(1)
            cols.addLayout(col)
        foot = label("Esc or a click closes this card · every action is also a command on insthub", "hint")
        outer.addWidget(foot)
        self.adjustSize()

    def show_over(self, anchor: QWidget) -> None:
        self.adjustSize()
        w = min(self.sizeHint().width(), anchor.width() - self.m.px(40))
        h = min(self.sizeHint().height(), anchor.height() - self.m.px(40))
        self.resize(w, h)
        self.move((anchor.width() - w) // 2, (anchor.height() - h) // 2)
        self.show()
        self.raise_()

    def mousePressEvent(self, ev):
        self.hide()
        self.closed.emit()


class ClickLabel(QLabel):
    clicked = pyqtSignal()

    def mousePressEvent(self, ev):
        self.clicked.emit()


class Segmented(QWidget):
    """A row of exclusive choices (DC | AC | GND).  `picked(value)` fires on a click only,
    never when set_value() shows the scope's value."""

    picked = pyqtSignal(object)

    def __init__(self, options, tip: str = ""):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict = {}
        n = len(options)
        for i, (value, text) in enumerate(options):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            styled(b, "seg")
            b.setProperty("pos", "only" if n == 1 else "first" if i == 0 else "last" if i == n - 1 else "mid")
            if tip:
                b.setToolTip(tip)
            b.clicked.connect(lambda _c=False, v=value: self.picked.emit(v))
            self.group.addButton(b)
            lay.addWidget(b)
            self.buttons[value] = b
        self.value = None

    def set_value(self, value) -> None:
        """Show `value` as chosen (None: nothing chosen), without emitting picked."""
        self.value = value
        b = self.buttons.get(value)
        if b is None:
            self.group.setExclusive(False)
            for x in self.buttons.values():
                x.setChecked(False)
            self.group.setExclusive(True)
        elif not b.isChecked():
            b.setChecked(True)

    def set_pending(self, pending: bool) -> None:
        for b in self.buttons.values():
            b.setProperty("state", "pending" if pending else "")
            repolish(b)


def spacer() -> QWidget:
    w = QWidget()
    w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    return w


def icon_for(name: str, m: theme.Metrics, dpr: float = 2.0):
    return icons.icon(name, m.px(22), dpr)
