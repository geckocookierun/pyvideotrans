"""Quick add text: pick a video, drop timed horizontal/vertical texts on it, export."""
import subprocess
import tempfile
from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import QPointF, QRectF, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QFontMetricsF, QPainter, QPainterPath,
                           QPen, QPixmap)
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFileDialog, QFontComboBox, QHBoxLayout,
    QLabel, QListWidget, QPlainTextEdit, QPushButton, QSlider, QSpinBox, QVBoxLayout, QWidget,
)

from videotrans.configure import config
from videotrans.configure.config import tr, params, HOME_DIR, logger
from videotrans.configure.constants import VIDEO_EXTS
from videotrans.util.quick_text import (MAX_SIZE, MIN_SIZE, TextOverlay, render_video, text_lines,
                                        valid_overlays)

RESULT_DIR = HOME_DIR + '/quicktext'
_HANDLE = 12
_metric_cache = {}


def _fmt_time(sec: float) -> str:
    m, s = divmod(max(0.0, sec), 60)
    return f'{int(m)}:{s:04.1f}'


def _pixel_size_for(family: str, bold: bool, cell_height: float) -> float:
    """Qt pixel size whose line height equals ``cell_height``.

    libass sizes text so the font's ascent+descent equals ``\\fs``; matching that here
    keeps the preview the same size as the exported video for any font.
    """
    key = (family, bold)
    if key not in _metric_cache:
        probe = QFont(family)
        probe.setBold(bold)
        probe.setPixelSize(100)
        _metric_cache[key] = QFontMetricsF(probe).height() / 100.0
    return max(3.0, cell_height / (_metric_cache[key] or 1.15))


class _Canvas(QWidget):
    """Frame preview. Drag a text to move it, drag its corner (or wheel) to resize."""

    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self.owner = owner
        self._pix = QPixmap()
        self._drag = None
        self._grab = QPointF()
        self._start = None
        self.setMinimumSize(560, 315)
        self.setMouseTracking(True)

    def set_frame(self, pix: QPixmap) -> None:
        self._pix = pix
        self.update()

    def frame_rect(self) -> QRectF:
        avail = QRectF(self.rect()).adjusted(8, 8, -8, -8)
        ratio = self.owner.video_w / self.owner.video_h if self.owner.video_h else 16 / 9
        w, h = avail.width(), avail.width() / ratio
        if h > avail.height():
            h, w = avail.height(), avail.height() * ratio
        return QRectF(avail.x() + (avail.width() - w) / 2, avail.y() + (avail.height() - h) / 2, max(w, 1), max(h, 1))

    def _font_for(self, o: TextOverlay, frame: QRectF):
        fs = o.size * frame.height()
        font = QFont(o.font or 'Arial')
        font.setBold(o.bold)
        font.setPixelSize(max(3, int(round(_pixel_size_for(o.font or 'Arial', o.bold, fs)))))
        return font, fs

    def text_rect(self, o: TextOverlay, frame: Optional[QRectF] = None) -> QRectF:
        frame = frame or self.frame_rect()
        font, fs = self._font_for(o, frame)
        fm = QFontMetricsF(font)
        lines = text_lines(o) or ['']
        w = max((fm.horizontalAdvance(x) for x in lines), default=0)
        return QRectF(frame.x() + o.x * frame.width(), frame.y() + o.y * frame.height(),
                      max(w, fs * 0.5), max(fm.height() * len(lines), fs))

    def _visible(self, i: int, o: TextOverlay) -> bool:
        return i == self.owner.cur or o.start <= self.owner.now <= o.end

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.fillRect(self.rect(), QColor('#1e1e1e'))
        frame = self.frame_rect()
        if self._pix.isNull():
            p.fillRect(frame, QColor('#2a2a2a'))
            p.setPen(QColor('#888'))
            p.drawText(frame, Qt.AlignCenter, tr('Select a video to start'))
        else:
            p.drawPixmap(frame.toRect(), self._pix)
        p.setClipRect(frame)
        for i, o in enumerate(self.owner.items):
            if not self._visible(i, o) or not text_lines(o):
                continue
            font, fs = self._font_for(o, frame)
            fm = QFontMetricsF(font)
            rect = self.text_rect(o, frame)
            y = rect.top() + fm.ascent()
            path = QPainterPath()
            for line in text_lines(o):
                path.addText(rect.left(), y, font, line)
                y += fm.height()
            if o.outline:
                pen = QPen(QColor(0, 0, 0), max(1.0, fs * 0.06) * 2)
                pen.setJoinStyle(Qt.RoundJoin)
                p.strokePath(path, pen)
            p.fillPath(path, QColor(o.color))
            if i == self.owner.cur:
                p.setPen(QPen(QColor('#ffcc00'), 1.5, Qt.DashLine))
                p.setBrush(Qt.NoBrush)
                p.drawRect(rect)
                p.setBrush(QColor('#ffcc00'))
                p.setPen(Qt.NoPen)
                p.drawRect(self._handle_rect(rect))
        p.end()

    @staticmethod
    def _handle_rect(rect: QRectF) -> QRectF:
        return QRectF(rect.right() - _HANDLE / 2, rect.bottom() - _HANDLE / 2, _HANDLE, _HANDLE)

    def _hit(self, pos: QPointF):
        """(index, 'resize'|'move') of the topmost text under the cursor."""
        frame = self.frame_rect()
        cur = self.owner.cur
        if 0 <= cur < len(self.owner.items):
            r = self.text_rect(self.owner.items[cur], frame)
            if self._handle_rect(r).adjusted(-4, -4, 4, 4).contains(pos):
                return cur, 'resize'
        for i in range(len(self.owner.items) - 1, -1, -1):
            o = self.owner.items[i]
            if self._visible(i, o) and text_lines(o) and self.text_rect(o, frame).adjusted(-4, -4, 4, 4).contains(pos):
                return i, 'move'
        return None, ''

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        pos = e.position()
        idx, kind = self._hit(pos)
        if idx is None:
            return
        if idx != self.owner.cur:
            self.owner.select(idx)
        o = self.owner.items[idx]
        self._drag, self._grab = kind, pos
        self._start = (o.x, o.y, o.size, self.text_rect(o))

    def mouseMoveEvent(self, e):
        pos = e.position()
        if not self._drag:
            _i, kind = self._hit(pos)
            self.setCursor({'resize': Qt.SizeFDiagCursor, 'move': Qt.SizeAllCursor}.get(kind, Qt.ArrowCursor))
            return
        o = self.owner.items[self.owner.cur]
        frame = self.frame_rect()
        x0, y0, size0, rect0 = self._start
        if self._drag == 'move':
            o.x = min(max(0.0, x0 + (pos.x() - self._grab.x()) / frame.width()), 0.98)
            o.y = min(max(0.0, y0 + (pos.y() - self._grab.y()) / frame.height()), 0.98)
        else:
            # scale by how far the corner moved from the box's top-left, relative to where it started
            ox, oy = rect0.left(), rect0.top()
            start_d = max(1.0, ((rect0.right() - ox) ** 2 + (rect0.bottom() - oy) ** 2) ** 0.5)
            new_d = max(1.0, ((pos.x() - ox) ** 2 + (pos.y() - oy) ** 2) ** 0.5)
            o.size = min(MAX_SIZE, max(MIN_SIZE, size0 * new_d / start_d))
        self.owner.item_changed_from_canvas()
        self.update()

    def mouseReleaseEvent(self, _e):
        self._drag = None

    def wheelEvent(self, e):
        idx, _k = self._hit(e.position())
        if idx is None:
            return
        if idx != self.owner.cur:
            self.owner.select(idx)
        o = self.owner.items[idx]
        o.size = min(MAX_SIZE, max(MIN_SIZE, o.size * (1.06 if e.angleDelta().y() > 0 else 1 / 1.06)))
        self.owner.item_changed_from_canvas()
        self.update()


class _RenderThread(QThread):
    done = Signal(str)
    failed = Signal(str)

    def __init__(self, video, items, w, h, parent=None):
        super().__init__(parent)
        self.video, self.items, self.w, self.h = video, items, w, h

    def run(self):
        try:
            self.done.emit(render_video(self.video, self.items, self.w, self.h, RESULT_DIR, config.TEMP_DIR))
        except Exception as e:
            logger.exception(e, exc_info=True)
            self.failed.emit(str(e))


class QUICKTEXT(QWidget):
    """Main window of the tool."""

    def __init__(self):
        super().__init__()
        from videotrans.configure.config import ROOT_DIR
        from PySide6.QtGui import QIcon
        self.setWindowIcon(QIcon(f'{ROOT_DIR}/videotrans/styles/icon.ico'))
        self.setWindowTitle(tr('Quick add text to video'))
        self.resize(1080, 720)
        self.video = ''
        self.video_w, self.video_h, self.duration = 1920, 1080, 0.0
        self.items: List[TextOverlay] = []
        self.cur = -1
        self.now = 0.0
        self._sync = False
        self._frame_file = ''
        self._thread = None

        root = QHBoxLayout(self)
        left = QVBoxLayout()
        self.canvas = _Canvas(self)
        left.addWidget(self.canvas, 1)
        row = QHBoxLayout()
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 1000)
        self.slider.setEnabled(False)
        self.time_label = QLabel('0:00.0 / 0:00.0')
        row.addWidget(self.slider, 1)
        row.addWidget(self.time_label)
        left.addLayout(row)
        hint = QLabel(tr('Drag a text to move it. Drag the yellow corner (or use the mouse wheel) to make it bigger or smaller.'))
        hint.setWordWrap(True)
        hint.setStyleSheet('color:#999')
        left.addWidget(hint)
        root.addLayout(left, 1)

        side = QVBoxLayout()
        side.setSpacing(6)
        vrow = QHBoxLayout()
        self.btn_video = QPushButton(tr('Select video'))
        self.video_label = QLabel(tr('No video selected'))
        self.video_label.setWordWrap(True)
        vrow.addWidget(self.btn_video)
        vrow.addWidget(self.video_label, 1)
        side.addLayout(vrow)

        side.addWidget(QLabel(tr('Texts')))
        self.list = QListWidget()
        self.list.setMaximumHeight(110)
        side.addWidget(self.list)
        brow = QHBoxLayout()
        self.btn_add = QPushButton(tr('Add text'))
        self.btn_del = QPushButton(tr('Remove'))
        brow.addWidget(self.btn_add)
        brow.addWidget(self.btn_del)
        side.addLayout(brow)

        self.edit = QPlainTextEdit()
        self.edit.setPlaceholderText(tr('Type the text here'))
        self.edit.setMaximumHeight(90)
        side.addWidget(self.edit)

        orow = QHBoxLayout()
        orow.addWidget(QLabel(tr('Direction')))
        self.direction = QComboBox()
        self.direction.addItem(tr('Horizontal'), False)
        self.direction.addItem(tr('Vertical (top to bottom)'), True)
        orow.addWidget(self.direction, 1)
        side.addLayout(orow)

        trow = QHBoxLayout()
        self.start = QDoubleSpinBox()
        self.end = QDoubleSpinBox()
        for s in (self.start, self.end):
            s.setDecimals(1)
            s.setSingleStep(0.1)
            s.setSuffix(' s')
            s.setRange(0, 0)
        self.btn_start = QPushButton('◀ ' + tr('now'))
        self.btn_end = QPushButton(tr('now') + ' ▶')
        trow.addWidget(QLabel(tr('Show from')))
        trow.addWidget(self.start)
        trow.addWidget(self.btn_start)
        side.addLayout(trow)
        trow2 = QHBoxLayout()
        trow2.addWidget(QLabel(tr('until')))
        trow2.addWidget(self.end)
        trow2.addWidget(self.btn_end)
        side.addLayout(trow2)
        self.dur_label = QLabel()
        self.dur_label.setStyleSheet('color:#999')
        side.addWidget(self.dur_label)

        self.font = QFontComboBox()
        side.addWidget(self.font)
        frow = QHBoxLayout()
        frow.addWidget(QLabel(tr('Font size')))
        self.size = QSpinBox()
        self.size.setSuffix(' px')
        self.size.setRange(4, 2000)
        frow.addWidget(self.size)
        self.btn_color = QPushButton()
        self.btn_color.setFixedWidth(46)
        frow.addWidget(self.btn_color)
        side.addLayout(frow)
        crow = QHBoxLayout()
        self.bold = QCheckBox(tr('Bold'))
        self.outline = QCheckBox(tr('Outline'))
        crow.addWidget(self.bold)
        crow.addWidget(self.outline)
        crow.addStretch()
        side.addLayout(crow)

        side.addStretch()
        self.btn_export = QPushButton(tr('Add text to video'))
        self.btn_export.setMinimumHeight(38)
        side.addWidget(self.btn_export)
        self.result = QLabel()
        self.result.setWordWrap(True)
        self.result.setStyleSheet('color:#148cd2')
        side.addWidget(self.result)
        self.btn_open = QPushButton(tr('Open the results catalog'))
        self.btn_open.setStyleSheet('background-color:transparent')
        side.addWidget(self.btn_open)
        panel = QWidget()
        panel.setLayout(side)
        panel.setFixedWidth(330)
        root.addWidget(panel)

        self._seek_timer = QTimer(self)
        self._seek_timer.setSingleShot(True)
        self._seek_timer.setInterval(120)
        self._seek_timer.timeout.connect(self._grab_frame)
        self._bind()
        self._enable_panel()

    # ---- wiring -----------------------------------------------------------
    def _bind(self) -> None:
        self.btn_video.clicked.connect(self.choose_video)
        self.btn_add.clicked.connect(self.add_text)
        self.btn_del.clicked.connect(self.remove_text)
        self.list.currentRowChanged.connect(self._on_row)
        self.slider.valueChanged.connect(self._on_slider)
        self.edit.textChanged.connect(self._on_edit)
        self.direction.currentIndexChanged.connect(self._on_edit)
        self.start.valueChanged.connect(self._on_edit)
        self.end.valueChanged.connect(self._on_edit)
        self.font.currentFontChanged.connect(self._on_edit)
        self.size.valueChanged.connect(self._on_edit)
        self.bold.toggled.connect(self._on_edit)
        self.outline.toggled.connect(self._on_edit)
        self.btn_color.clicked.connect(self.choose_color)
        self.btn_start.clicked.connect(lambda: self.start.setValue(self.now))
        self.btn_end.clicked.connect(lambda: self.end.setValue(self.now))
        self.btn_export.clicked.connect(self.export)
        self.btn_open.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(RESULT_DIR)))

    def _enable_panel(self) -> None:
        has_item = 0 <= self.cur < len(self.items)
        for w in (self.edit, self.direction, self.start, self.end, self.btn_start, self.btn_end, self.font,
                  self.size, self.btn_color, self.bold, self.outline, self.btn_del):
            w.setEnabled(has_item)
        self.btn_add.setEnabled(bool(self.video))
        self.btn_export.setEnabled(bool(self.video))

    # ---- video ------------------------------------------------------------
    def choose_video(self) -> None:
        exts = ' '.join('*.' + e for e in VIDEO_EXTS)
        fname, _ = QFileDialog.getOpenFileName(self, tr('Select video'), params.get('last_opendir', ''),
                                               f'Video files({exts})')
        if fname:
            self.load_video(fname)

    def load_video(self, path: str) -> None:
        from videotrans.util._ffprobe import get_video_info
        try:
            info = get_video_info(path)
        except Exception as e:
            self.result.setText(str(e))
            return
        self.video = Path(path).as_posix()
        self.video_w, self.video_h = int(info['width'] or 1920), int(info['height'] or 1080)
        self.duration = (info['time'] or 0) / 1000.0
        self.video_label.setText(Path(path).name)
        self.items.clear()
        self.list.clear()
        self.cur = -1
        for s in (self.start, self.end):
            s.setRange(0, max(self.duration, 0.1))
        self.slider.setEnabled(self.duration > 0.5)
        self.slider.blockSignals(True)
        self.slider.setValue(0)
        self.slider.blockSignals(False)
        self.now = 0.0
        self.result.clear()
        self._enable_panel()
        self._grab_frame()
        self.add_text()

    def _on_slider(self, value) -> None:
        self.now = value / 1000.0 * self.duration
        self.time_label.setText(f'{_fmt_time(self.now)} / {_fmt_time(self.duration)}')
        self._seek_timer.start()

    def _grab_frame(self) -> None:
        self.time_label.setText(f'{_fmt_time(self.now)} / {_fmt_time(self.duration)}')
        if not self.video:
            return
        dest = Path(tempfile.gettempdir()) / f'quicktext-preview-{id(self)}.jpg'
        self._frame_file = dest.as_posix()
        try:
            subprocess.run(
                ['ffmpeg', '-hide_banner', '-nostdin', '-y', '-ss', f'{max(0.0, self.now):.3f}', '-i', self.video,
                 '-frames:v', '1', '-vf', "scale='min(1280,iw)':-2", '-q:v', '3', self._frame_file],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
            pix = QPixmap(self._frame_file)
            if not pix.isNull():
                self.canvas.set_frame(pix)
        except Exception as e:
            logger.exception(e, exc_info=True)
        self.canvas.update()

    # ---- items ------------------------------------------------------------
    def add_text(self) -> None:
        start = min(self.now, max(0.0, self.duration - 0.5))
        o = TextOverlay(text='', start=round(start, 1), end=round(min(self.duration, start + 3.0), 1),
                        x=0.08, y=0.08)
        o.vertical = False
        self.items.append(o)
        self.list.addItem('')
        self._refresh_label(len(self.items) - 1)
        self.list.setCurrentRow(len(self.items) - 1)
        self.edit.setFocus()

    def remove_text(self) -> None:
        if not (0 <= self.cur < len(self.items)):
            return
        row = self.cur
        del self.items[row]
        self.list.takeItem(row)  # Qt re-selects a neighbour and calls _on_row
        if not self.items:
            self.cur = -1
            self._enable_panel()
        elif not (0 <= self.list.currentRow() < len(self.items)):
            self.list.setCurrentRow(min(row, len(self.items) - 1))
        self.canvas.update()

    def select(self, idx: int) -> None:
        self.list.setCurrentRow(idx)

    def _on_row(self, row: int) -> None:
        self.cur = row
        self._enable_panel()
        if not (0 <= row < len(self.items)):
            self.canvas.update()
            return
        o = self.items[row]
        self._sync = True
        self.edit.setPlainText(o.text)
        self.direction.setCurrentIndex(1 if o.vertical else 0)
        self.start.setValue(o.start)
        self.end.setValue(o.end)
        self.font.setCurrentFont(QFont(o.font))
        self.size.setValue(self._px(o))
        self.bold.setChecked(o.bold)
        self.outline.setChecked(o.outline)
        self._paint_color(o.color)
        self._sync = False
        self._update_duration()
        self.canvas.update()

    def _px(self, o: TextOverlay) -> int:
        return int(round(o.size * self.video_h))

    def _paint_color(self, color: str) -> None:
        self.btn_color.setStyleSheet(f'background-color:{color};border:1px solid #888')

    def _refresh_label(self, i: int) -> None:
        o = self.items[i]
        label = (o.text.strip().replace('\n', ' ')[:18] or tr('(empty)'))
        self.list.item(i).setText(f'{i + 1}. {label}   [{_fmt_time(o.start)} – {_fmt_time(o.end)}]')

    def _update_duration(self) -> None:
        if 0 <= self.cur < len(self.items):
            o = self.items[self.cur]
            self.dur_label.setText(tr('Displayed for {} seconds', f'{max(0.0, o.end - o.start):.1f}'))

    def _on_edit(self, *_a) -> None:
        if self._sync or not (0 <= self.cur < len(self.items)):
            return
        o = self.items[self.cur]
        o.text = self.edit.toPlainText()
        o.vertical = bool(self.direction.currentData())
        o.start = self.start.value()
        o.end = self.end.value()
        if o.end <= o.start:
            o.end = min(self.duration, o.start + 0.1)
            self._sync = True
            self.end.setValue(o.end)
            self._sync = False
        o.font = self.font.currentFont().family()
        o.size = min(MAX_SIZE, max(MIN_SIZE, self.size.value() / max(1, self.video_h)))
        o.bold = self.bold.isChecked()
        o.outline = self.outline.isChecked()
        self._refresh_label(self.cur)
        self._update_duration()
        self.canvas.update()

    def item_changed_from_canvas(self) -> None:
        """Size changed by dragging: mirror it into the spin box."""
        if 0 <= self.cur < len(self.items):
            self._sync = True
            self.size.setValue(self._px(self.items[self.cur]))
            self._sync = False

    def choose_color(self) -> None:
        if not (0 <= self.cur < len(self.items)):
            return
        c = QColorDialog.getColor(QColor(self.items[self.cur].color), self, tr('Text color'))
        if c.isValid():
            self.items[self.cur].color = c.name()
            self._paint_color(c.name())
            self.canvas.update()

    # ---- export -----------------------------------------------------------
    def export(self) -> None:
        items = valid_overlays(self.items)
        if not items:
            self.result.setText(tr('Add at least one text with a display time'))
            return
        self.btn_export.setEnabled(False)
        self.btn_export.setText(tr('In Progress...'))
        self.result.clear()
        self._thread = _RenderThread(self.video, [TextOverlay(**o.to_dict()) for o in items],
                                     self.video_w, self.video_h, self)
        self._thread.done.connect(self._on_done)
        self._thread.failed.connect(self._on_failed)
        self._thread.start()

    def _finish_ui(self) -> None:
        self.btn_export.setEnabled(True)
        self.btn_export.setText(tr('Add text to video'))

    def _on_done(self, path: str) -> None:
        self._finish_ui()
        self.result.setText(f'{tr("Ended")}: {path}')

    def _on_failed(self, msg: str) -> None:
        self._finish_ui()
        self.result.setText(f'{tr("Error")}: {msg}')

    def closeEvent(self, e):
        if self._frame_file:
            Path(self._frame_file).unlink(missing_ok=True)
        super().closeEvent(e)
