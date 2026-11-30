"""Toolbar icons drawn in code: line icons on a 24-unit grid with a 2-unit stroke, rendered
fresh for each size and device pixel ratio, so they stay crisp at any interface zoom and
the package ships no image files."""
from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

from . import theme


def _poly(p: QPainterPath, *pts, close=False):
    p.moveTo(*pts[0])
    for pt in pts[1:]:
        p.lineTo(*pt)
    if close:
        p.closeSubpath()


def _path(name: str) -> QPainterPath:
    p = QPainterPath()
    if name == "play":
        _poly(p, (7, 4.5), (19, 12), (7, 19.5), close=True)
    elif name == "stop":
        p.addRoundedRect(QRectF(6, 6, 12, 12), 1.5, 1.5)
    elif name == "single":
        _poly(p, (5, 5), (14, 12), (5, 19), close=True)
        _poly(p, (18.5, 5), (18.5, 19))
    elif name == "force":                      # a lightning bolt
        _poly(p, (13.5, 2.5), (5.5, 13.5), (11.5, 13.5), (10.5, 21.5), (18.5, 10.5), (12.5, 10.5), close=True)
    elif name == "trigger50":                  # a sine with the trigger level through its middle
        p.moveTo(2.5, 12)
        p.cubicTo(5.5, 2.5, 8.5, 2.5, 11.5, 12)
        p.cubicTo(14.5, 21.5, 17.5, 21.5, 21.5, 12)
        _poly(p, (2, 12), (5, 12))
        _poly(p, (19, 12), (22, 12))
    elif name == "cursors":
        _poly(p, (8, 3), (8, 21))
        _poly(p, (16, 3), (16, 21))
        _poly(p, (10.5, 12), (13.5, 12))
        _poly(p, (10.5, 12), (11.8, 10.7))
        _poly(p, (10.5, 12), (11.8, 13.3))
        _poly(p, (13.5, 12), (12.2, 10.7))
        _poly(p, (13.5, 12), (12.2, 13.3))
    elif name == "reference":
        _poly(p, (3, 10), (8, 6), (12, 9.5), (16, 5), (21, 8))
        _poly(p, (3, 19), (8, 15), (12, 18.5), (16, 14), (21, 17))
    elif name == "undo":
        _poly(p, (9, 14), (4, 9), (9, 4))
        p.moveTo(4, 9)
        p.lineTo(15, 9)
        p.arcTo(QRectF(10, 9, 10, 10), 90, -180)
        p.lineTo(11, 19)
    elif name == "save":
        _poly(p, (4, 3), (17, 3), (21, 7), (21, 21), (4, 21), close=True)
        _poly(p, (8, 3), (8, 8), (15, 8), (15, 3))
        _poly(p, (7.5, 21), (7.5, 14), (17.5, 14), (17.5, 21))
    elif name == "copy":
        p.addRoundedRect(QRectF(8.5, 8.5, 12.5, 12.5), 2, 2)
        _poly(p, (5, 15.5), (3.5, 15.5), (3.5, 3.5), (15.5, 3.5), (15.5, 5))
    elif name == "panel":
        p.addRoundedRect(QRectF(3, 4, 18, 16), 2, 2)
        _poly(p, (15, 4), (15, 20))
    elif name == "help":
        p.addEllipse(QPointF(12, 12), 9.5, 9.5)
        p.moveTo(9.2, 9.3)
        p.cubicTo(9.4, 6.4, 14.8, 6.2, 14.8, 9.4)
        p.cubicTo(14.8, 11.6, 12, 11.8, 12, 14)
        p.addEllipse(QPointF(12, 17.3), 0.4, 0.4)
    elif name == "theme":                       # a crescent moon
        disc = QPainterPath()
        disc.addEllipse(QPointF(12, 12), 8.5, 8.5)
        bite = QPainterPath()
        bite.addEllipse(QPointF(16.5, 8), 7, 7)
        p = disc.subtracted(bite)
    elif name == "scope":                       # the app: a screen with a trace
        p.addRoundedRect(QRectF(2.5, 4, 19, 16), 2.5, 2.5)
        p.moveTo(5, 13)
        p.cubicTo(7.5, 5.5, 9.5, 5.5, 12, 12)
        p.cubicTo(14.5, 18.5, 16.5, 18.5, 19, 11)
    else:
        raise KeyError(name)
    return p


def pixmap(name: str, size: int, colour: str, dpr: float = 1.0) -> QPixmap:
    pm = QPixmap(round(size * dpr), round(size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 24, size / 24)
    pen = QPen(QColor(colour), 2.0)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(_path(name))
    painter.end()
    return pm


def icon(name: str, size: int, dpr: float = 1.0) -> QIcon:
    """TEXT colour normally, white when checked (on the accent fill), MUTED when disabled."""
    ic = QIcon()
    ic.addPixmap(pixmap(name, size, theme.TEXT, dpr), QIcon.Mode.Normal, QIcon.State.Off)
    ic.addPixmap(pixmap(name, size, "#ffffff", dpr), QIcon.Mode.Normal, QIcon.State.On)
    ic.addPixmap(pixmap(name, size, theme.MUTED, dpr), QIcon.Mode.Disabled, QIcon.State.Off)
    ic.addPixmap(pixmap(name, size, theme.MUTED, dpr), QIcon.Mode.Disabled, QIcon.State.On)
    return ic


def app_icon() -> QIcon:
    """The window icon (title bar, Alt-Tab), drawn at several sizes on the accent colour."""
    ic = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#1e3a5f"))
        painter.drawRoundedRect(QRectF(0, 0, size, size), size * 0.22, size * 0.22)
        painter.scale(size / 24, size / 24)
        pen = QPen(QColor("#f5d90a"), 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        trace = QPainterPath()
        trace.moveTo(4, 13)
        trace.cubicTo(7, 4, 9.5, 4, 12, 12)
        trace.cubicTo(14.5, 20, 17, 20, 20, 11)
        painter.drawPath(trace)
        painter.end()
        ic.addPixmap(pm)
    return ic


NAMES = ("play", "stop", "single", "force", "trigger50", "cursors", "reference", "undo", "save", "copy", "panel",
         "help", "theme", "scope")
