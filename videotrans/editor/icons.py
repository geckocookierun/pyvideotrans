"""Small vector icons drawn with QPainter (no image files, crisp at any DPI)."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF

NORMAL = '#9a9aa3'
ACTIVE = '#19d3c5'


def _pen(color, w=1.8):
    p = QPen(QColor(color), w)
    p.setCapStyle(Qt.RoundCap)
    p.setJoinStyle(Qt.RoundJoin)
    return p


def _draw(name: str, p: QPainter, color: str):
    p.setPen(_pen(color))
    p.setBrush(Qt.NoBrush)
    if name == 'media':
        p.drawRoundedRect(QRectF(3, 5, 18, 14), 2.5, 2.5)
        p.setBrush(QColor(color))
        p.drawPolygon(QPolygonF([QPointF(10, 9), QPointF(10, 15), QPointF(15.5, 12)]))
    elif name == 'captions':
        p.drawRoundedRect(QRectF(3, 5, 18, 14), 3, 3)
        p.drawLine(QPointF(7, 10.5), QPointF(12, 10.5))
        p.drawLine(QPointF(14, 10.5), QPointF(17, 10.5))
        p.drawLine(QPointF(7, 14), QPointF(10, 14))
        p.drawLine(QPointF(12, 14), QPointF(17, 14))
    elif name == 'audio':
        p.drawLine(QPointF(9, 17), QPointF(9, 6))
        p.drawLine(QPointF(9, 6), QPointF(18, 4))
        p.drawLine(QPointF(18, 4), QPointF(18, 15))
        p.setBrush(QColor(color))
        p.drawEllipse(QPointF(7, 17), 2.4, 2.4)
        p.drawEllipse(QPointF(16, 15), 2.4, 2.4)
    elif name == 'text':
        p.drawLine(QPointF(5, 6), QPointF(19, 6))
        p.drawLine(QPointF(12, 6), QPointF(12, 19))
        p.drawLine(QPointF(9, 19), QPointF(15, 19))
    elif name == 'effects':
        path = QPainterPath()
        path.moveTo(12, 3)
        path.lineTo(14.2, 9.8)
        path.lineTo(21, 12)
        path.lineTo(14.2, 14.2)
        path.lineTo(12, 21)
        path.lineTo(9.8, 14.2)
        path.lineTo(3, 12)
        path.lineTo(9.8, 9.8)
        path.closeSubpath()
        p.drawPath(path)
    elif name == 'tools':
        for r in range(2):
            for c in range(2):
                p.drawRoundedRect(QRectF(4 + c * 9, 4 + r * 9, 7, 7), 1.8, 1.8)
    elif name == 'home':
        p.drawPolyline(QPolygonF([QPointF(3.5, 12), QPointF(12, 4), QPointF(20.5, 12)]))
        p.drawPolyline(QPolygonF([QPointF(6, 10.5), QPointF(6, 20), QPointF(18, 20), QPointF(18, 10.5)]))
    elif name == 'settings':
        for i, x in enumerate((7, 12, 17)):
            p.drawLine(QPointF(x, 4), QPointF(x, 20))
            p.setBrush(QColor(color))
            p.drawEllipse(QPointF(x, (8, 15, 10)[i]), 2.3, 2.3)
            p.setBrush(Qt.NoBrush)
    elif name == 'export':
        p.drawLine(QPointF(12, 15), QPointF(12, 4))
        p.drawPolyline(QPolygonF([QPointF(7.5, 8.5), QPointF(12, 4), QPointF(16.5, 8.5)]))
        p.drawPolyline(QPolygonF([QPointF(5, 13), QPointF(5, 20), QPointF(19, 20), QPointF(19, 13)]))
    elif name == 'play':
        p.setBrush(QColor(color))
        p.drawPolygon(QPolygonF([QPointF(8, 5), QPointF(8, 19), QPointF(19, 12)]))
    elif name == 'pause':
        p.setBrush(QColor(color))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(QRectF(7, 5, 3.6, 14), 1, 1)
        p.drawRoundedRect(QRectF(13.4, 5, 3.6, 14), 1, 1)
    elif name == 'undo' or name == 'redo':
        if name == 'redo':
            p.translate(24, 0)
            p.scale(-1, 1)
        path = QPainterPath()
        path.moveTo(8, 8)
        path.cubicTo(14, 6, 20, 10, 18, 16)
        p.drawPath(path)
        p.drawPolyline(QPolygonF([QPointF(11.5, 4), QPointF(7.5, 8), QPointF(11.5, 12)]))
    elif name == 'split':
        p.drawLine(QPointF(12, 3), QPointF(12, 21))
        p.drawLine(QPointF(5, 8), QPointF(9, 8))
        p.drawLine(QPointF(15, 8), QPointF(19, 8))
        p.drawLine(QPointF(5, 16), QPointF(9, 16))
        p.drawLine(QPointF(15, 16), QPointF(19, 16))
    elif name == 'delete':
        p.drawLine(QPointF(5, 7), QPointF(19, 7))
        p.drawPolyline(QPolygonF([QPointF(9, 7), QPointF(9, 4.5), QPointF(15, 4.5), QPointF(15, 7)]))
        p.drawPolyline(QPolygonF([QPointF(7, 7), QPointF(8, 20), QPointF(16, 20), QPointF(17, 7)]))
    elif name == 'merge':
        p.drawLine(QPointF(3, 12), QPointF(10, 12))
        p.drawLine(QPointF(21, 12), QPointF(14, 12))
        p.drawPolyline(QPolygonF([QPointF(7, 8.5), QPointF(10.5, 12), QPointF(7, 15.5)]))
        p.drawPolyline(QPolygonF([QPointF(17, 8.5), QPointF(13.5, 12), QPointF(17, 15.5)]))
    elif name == 'plus':
        p.drawLine(QPointF(12, 5), QPointF(12, 19))
        p.drawLine(QPointF(5, 12), QPointF(19, 12))
    elif name == 'link':
        p.drawRoundedRect(QRectF(3.5, 9, 10, 6), 3, 3)
        p.drawRoundedRect(QRectF(10.5, 9, 10, 6), 3, 3)
    elif name == 'fit':
        p.drawPolyline(QPolygonF([QPointF(4, 9), QPointF(4, 4), QPointF(9, 4)]))
        p.drawPolyline(QPolygonF([QPointF(15, 4), QPointF(20, 4), QPointF(20, 9)]))
        p.drawPolyline(QPolygonF([QPointF(20, 15), QPointF(20, 20), QPointF(15, 20)]))
        p.drawPolyline(QPolygonF([QPointF(9, 20), QPointF(4, 20), QPointF(4, 15)]))
    elif name == 'volume':
        p.setBrush(QColor(color))
        p.drawPolygon(QPolygonF([QPointF(4, 10), QPointF(8, 10), QPointF(13, 6), QPointF(13, 18), QPointF(8, 14), QPointF(4, 14)]))
        p.setBrush(Qt.NoBrush)
        p.drawArc(QRectF(12, 8, 6, 8), -60 * 16, 120 * 16)
    elif name == 'mute':
        p.setBrush(QColor(color))
        p.drawPolygon(QPolygonF([QPointF(4, 10), QPointF(8, 10), QPointF(13, 6), QPointF(13, 18), QPointF(8, 14), QPointF(4, 14)]))
        p.setBrush(Qt.NoBrush)
        p.drawLine(QPointF(16, 9), QPointF(21, 15))
        p.drawLine(QPointF(21, 9), QPointF(16, 15))
    elif name == 'save':
        p.drawPolygon(QPolygonF([QPointF(5, 4), QPointF(16.5, 4), QPointF(20, 7.5), QPointF(20, 20), QPointF(5, 20)]))
        p.drawRect(QRectF(8, 4, 7, 5))
        p.drawRect(QRectF(8, 13, 8, 7))
    elif name == 'home_big':
        _draw('home', p, color)
    else:
        p.drawRect(QRectF(5, 5, 14, 14))


_cache = {}


def icon(name: str, color: str = NORMAL, active: str = None, size: int = 24) -> QIcon:
    key = (name, color, active, size)
    if key in _cache:
        return _cache[key]
    ic = QIcon()
    for mode_color, mode, state in ((color, QIcon.Normal, QIcon.Off), (active or color, QIcon.Normal, QIcon.On),
                                    (active or color, QIcon.Active, QIcon.Off), ('#55555c', QIcon.Disabled, QIcon.Off)):
        scale = 2
        pm = QPixmap(size * scale, size * scale)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(size * scale / 24.0, size * scale / 24.0)
        _draw(name, p, mode_color)
        p.end()
        pm.setDevicePixelRatio(scale)
        ic.addPixmap(pm, mode, state)
    _cache[key] = ic
    return ic
