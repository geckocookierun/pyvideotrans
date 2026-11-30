"""Shared preview player: video frame + live captions / text / cover / logo overlays.

Frames are pulled through a QVideoSink and painted by ``VideoCanvas`` together with the
overlays, so what is shown here is drawn exactly the same way for every platform and can
be hit-tested (drag a text to move it, drag its corner to resize).
"""
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath, QPen, QPixmap)
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSlider, QVBoxLayout, QWidget

from videotrans.configure.config import tr
from videotrans.editor import theme
from videotrans.editor.icons import icon
from videotrans.util.quick_text import MAX_SIZE, MIN_SIZE, TextOverlay, text_lines

_HANDLE = 12
_metric_cache = {}


def fmt_time(ms: float, with_tenths: bool = True) -> str:
    ms = max(0, int(ms))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, rem = divmod(rem, 1000)
    base = f'{m:02d}:{s:02d}'
    if h:
        base = f'{h}:{base}'
    return f'{base}.{rem // 100}' if with_tenths else base


def pixel_size_for(family: str, bold: bool, cell_height: float) -> float:
    """Qt pixel size whose line height equals ``cell_height`` (matches libass sizing)."""
    key = (family, bold)
    if key not in _metric_cache:
        probe = QFont(family)
        probe.setBold(bold)
        probe.setPixelSize(100)
        _metric_cache[key] = QFontMetricsF(probe).height() / 100.0
    return max(3.0, cell_height / (_metric_cache[key] or 1.15))


def overlay_from_dict(d: dict) -> TextOverlay:
    fields = TextOverlay.__dataclass_fields__
    return TextOverlay(**{k: v for k, v in d.items() if k in fields})


class VideoCanvas(QWidget):
    """Letter-boxed frame with overlays. Texts can be moved / resized with the mouse."""

    textSelected = Signal(int)                  # clip id
    textDragStarted = Signal()
    textChanged = Signal(int, float, float, float)   # clip id, x, y, size
    textDragFinished = Signal()
    clicked = Signal()
    captionMoved = Signal(float, float, bool)   # x offset (fraction of width), bottom gap (fraction of height), final

    def __init__(self, parent=None):
        super().__init__(parent)
        self._caption_rect = QRectF()
        self._image = QImage()
        self.video_w = 1920
        self.video_h = 1080
        self.caption = ''
        self.caption_style = {'size': 0.052, 'bottom': 0.07, 'xoff': 0.0}
        self.texts: List[Tuple[int, TextOverlay]] = []
        self.now_ms = 0
        self.sel_text = 0
        self.cover: Optional[Tuple[float, float, float, float]] = None   # x, y, w, h fractions
        self.logo: Optional[dict] = None       # pixmap, pos, w, h (video px), margin
        self.hint = ''
        self._drag = None
        self._grab = QPointF()
        self._start = None
        self.setMinimumSize(320, 180)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    # -- state -------------------------------------------------------------
    def set_image(self, img: QImage):
        self._image = img
        if not img.isNull():
            self.video_w, self.video_h = img.width(), img.height()
        self.update()

    def set_video_size(self, w: int, h: int):
        if w > 0 and h > 0:
            self.video_w, self.video_h = w, h
        self.update()

    def set_state(self, *, caption=None, texts=None, now_ms=None, sel_text=None):
        if caption is not None:
            self.caption = caption
        if texts is not None:
            self.texts = texts
        if now_ms is not None:
            self.now_ms = now_ms
        if sel_text is not None:
            self.sel_text = sel_text
        self.update()

    # -- geometry ----------------------------------------------------------
    def frame_rect(self) -> QRectF:
        avail = QRectF(self.rect()).adjusted(6, 6, -6, -6)
        ratio = self.video_w / self.video_h if self.video_h else 16 / 9
        w, h = avail.width(), avail.width() / ratio
        if h > avail.height():
            h, w = avail.height(), avail.height() * ratio
        return QRectF(avail.x() + (avail.width() - w) / 2, avail.y() + (avail.height() - h) / 2, max(w, 1), max(h, 1))

    def _font_for(self, o: TextOverlay, frame: QRectF):
        fs = o.size * frame.height()
        font = QFont(o.font or 'Arial')
        font.setBold(o.bold)
        font.setPixelSize(max(3, int(round(pixel_size_for(o.font or 'Arial', o.bold, fs)))))
        return font, fs

    def text_rect(self, o: TextOverlay, frame: Optional[QRectF] = None) -> QRectF:
        frame = frame or self.frame_rect()
        font, fs = self._font_for(o, frame)
        fm = QFontMetricsF(font)
        lines = text_lines(o) or ['']
        w = max((fm.horizontalAdvance(x) for x in lines), default=0)
        return QRectF(frame.x() + o.x * frame.width(), frame.y() + o.y * frame.height(),
                      max(w, fs * 0.5), max(fm.height() * len(lines), fs))

    def _text_visible(self, cid: int, o: TextOverlay) -> bool:
        return cid == self.sel_text or o.start <= self.now_ms / 1000.0 <= o.end

    # -- painting ----------------------------------------------------------
    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.fillRect(self.rect(), QColor(theme.BG))
        frame = self.frame_rect()
        if self._image.isNull():
            p.fillRect(frame, QColor('#0b0b0d'))
            p.setPen(QColor(theme.MUTED))
            p.drawText(frame, Qt.AlignCenter, self.hint or tr('Import a video to start'))
        else:
            p.drawImage(frame, self._image)
        p.save()
        p.setClipRect(frame)
        self._paint_cover(p, frame)
        self._paint_logo(p, frame)
        self._paint_caption(p, frame)
        self._paint_texts(p, frame)
        p.restore()
        p.setPen(QPen(QColor(theme.BORDER), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRect(frame)
        p.end()

    def _paint_cover(self, p: QPainter, frame: QRectF):
        if not self.cover:
            return
        x, y, w, h = self.cover
        r = QRectF(frame.x() + x * frame.width(), frame.y() + y * frame.height(), w * frame.width(), h * frame.height())
        p.fillRect(r, QColor(20, 20, 24, 150))
        p.setPen(QPen(QColor(theme.WARN), 1, Qt.DashLine))
        p.drawRect(r)

    def _paint_logo(self, p: QPainter, frame: QRectF):
        lg = self.logo
        if not lg or lg.get('pixmap') is None or lg['pixmap'].isNull():
            return
        sx = frame.width() / max(1, self.video_w)
        w, h = lg['w'] * sx, lg['h'] * sx
        m = lg.get('margin', 10) * sx
        pos = lg.get('pos', 0)
        x = frame.x() + (m if pos in (0, 3) else frame.width() - w - m)
        y = frame.y() + (m if pos in (0, 1) else frame.height() - h - m)
        if pos == 4:
            x, y = frame.center().x() - w / 2, frame.center().y() - h / 2
        p.drawPixmap(QRectF(x, y, w, h).toRect(), lg['pixmap'])

    def _paint_caption(self, p: QPainter, frame: QRectF):
        text = (self.caption or '').strip()
        self._caption_rect = QRectF()
        if not text:
            return
        font = QFont('Arial')
        font.setBold(self.caption_style.get('bold', True))
        fs = self.caption_style['size'] * frame.height()
        font.setPixelSize(max(8, int(fs)))
        fm = QFontMetricsF(font)
        max_w = frame.width() * 0.9
        lines: List[str] = []
        for raw in text.split('\n'):
            cur = ''
            tokens = raw.split(' ') if ' ' in raw else list(raw)
            sep = ' ' if ' ' in raw else ''
            for tok in tokens:
                trial = (cur + sep + tok) if cur else tok
                if fm.horizontalAdvance(trial) <= max_w or not cur:
                    cur = trial
                else:
                    lines.append(cur)
                    cur = tok
            lines.append(cur)
        lines = lines[-3:]
        total_h = fm.height() * len(lines)
        cx = frame.center().x() + self.caption_style.get('xoff', 0.0) * frame.width()
        y = frame.bottom() - self.caption_style['bottom'] * frame.height() - total_h + fm.ascent()
        box = self.caption_style.get('box')
        if box:
            # same idea as the burned-in "opaque background": one padded box per line
            col = QColor(box['color'])
            col.setAlphaF(max(0.0, min(1.0, box['opacity'])))
            pad = box['padding'] / 288.0 * frame.height()
            by = y - fm.ascent()
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            for line in lines:
                w = fm.horizontalAdvance(line)
                p.drawRect(QRectF(cx - w / 2 - pad, by - pad / 2, w + 2 * pad, fm.height() + pad))
                by += fm.height()
        path = QPainterPath()
        for line in lines:
            w = fm.horizontalAdvance(line)
            path.addText(cx - w / 2, y, font, line)
            y += fm.height()
        max_line = max(fm.horizontalAdvance(ln) for ln in lines)
        pad_r = (box['padding'] / 288.0 * frame.height()) if box else 4.0
        top = frame.bottom() - self.caption_style['bottom'] * frame.height() - total_h
        self._caption_rect = QRectF(cx - max_line / 2 - pad_r, top - pad_r / 2, max_line + 2 * pad_r,
                                    total_h + pad_r)
        if self._drag == 'caption':
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(theme.ACCENT), 1, Qt.DashLine))
            p.drawRect(self._caption_rect.adjusted(-3, -3, 3, 3))
        if not box:
            pen = QPen(QColor(0, 0, 0), max(2.0, fs * 0.12))
            pen.setJoinStyle(Qt.RoundJoin)
            p.strokePath(path, pen)
        p.fillPath(path, QColor('#ffffff'))

    def _paint_texts(self, p: QPainter, frame: QRectF):
        for cid, o in self.texts:
            if not self._text_visible(cid, o) or not text_lines(o):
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
            if cid == self.sel_text:
                p.setPen(QPen(QColor(theme.ACCENT), 1.5, Qt.DashLine))
                p.setBrush(Qt.NoBrush)
                p.drawRect(rect)
                p.setBrush(QColor(theme.ACCENT))
                p.setPen(Qt.NoPen)
                p.drawRect(self._handle_rect(rect))

    @staticmethod
    def _handle_rect(rect: QRectF) -> QRectF:
        return QRectF(rect.right() - _HANDLE / 2, rect.bottom() - _HANDLE / 2, _HANDLE, _HANDLE)

    # -- interaction -------------------------------------------------------
    def _hit(self, pos: QPointF):
        frame = self.frame_rect()
        by_id = {cid: o for cid, o in self.texts}
        if self.sel_text in by_id:
            r = self.text_rect(by_id[self.sel_text], frame)
            if self._handle_rect(r).adjusted(-4, -4, 4, 4).contains(pos):
                return self.sel_text, 'resize'
        for cid, o in reversed(self.texts):
            if self._text_visible(cid, o) and text_lines(o) and self.text_rect(o, frame).adjusted(-4, -4, 4, 4).contains(pos):
                return cid, 'move'
        return 0, ''

    def _hit_caption(self, pos: QPointF) -> bool:
        return (not self._caption_rect.isNull()
                and self._caption_rect.adjusted(-6, -6, 6, 6).contains(pos))

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        pos = e.position()
        cid, kind = self._hit(pos)
        if not cid:
            if self._hit_caption(pos):
                self._drag, self._grab = 'caption', pos
                self._start = (self.caption_style.get('xoff', 0.0), self.caption_style['bottom'])
                self.setCursor(Qt.ClosedHandCursor)
                self.update()
                return
            self.clicked.emit()
            return
        if cid != self.sel_text:
            self.textSelected.emit(cid)
            self.sel_text = cid
        o = dict(self.texts)[cid]
        self._drag, self._grab = kind, pos
        self._start = (o.x, o.y, o.size, self.text_rect(o))
        self.textDragStarted.emit()

    def mouseMoveEvent(self, e):
        pos = e.position()
        if not self._drag:
            _c, kind = self._hit(pos)
            if not kind and self._hit_caption(pos):
                self.setToolTip(tr('Drag to move all subtitles'))
                self.setCursor(Qt.OpenHandCursor)
                return
            self.setCursor({'resize': Qt.SizeFDiagCursor, 'move': Qt.SizeAllCursor}.get(kind, Qt.ArrowCursor))
            return
        if self._drag == 'caption':
            frame = self.frame_rect()
            x0, bottom0 = self._start
            xoff = min(0.4, max(-0.4, x0 + (pos.x() - self._grab.x()) / frame.width()))
            bottom = min(0.95, max(0.0, bottom0 - (pos.y() - self._grab.y()) / frame.height()))
            self.caption_style['xoff'], self.caption_style['bottom'] = xoff, bottom
            self.captionMoved.emit(xoff, bottom, False)
            self.update()
            return
        o = dict(self.texts).get(self.sel_text)
        if o is None:
            return
        frame = self.frame_rect()
        x0, y0, size0, rect0 = self._start
        if self._drag == 'move':
            x = min(max(0.0, x0 + (pos.x() - self._grab.x()) / frame.width()), 0.98)
            y = min(max(0.0, y0 + (pos.y() - self._grab.y()) / frame.height()), 0.98)
            size = o.size
        else:
            ox, oy = rect0.left(), rect0.top()
            start_d = max(1.0, ((rect0.right() - ox) ** 2 + (rect0.bottom() - oy) ** 2) ** 0.5)
            new_d = max(1.0, ((pos.x() - ox) ** 2 + (pos.y() - oy) ** 2) ** 0.5)
            x, y = o.x, o.y
            size = min(MAX_SIZE, max(MIN_SIZE, size0 * new_d / start_d))
        o.x, o.y, o.size = x, y, size
        self.textChanged.emit(self.sel_text, x, y, size)
        self.update()

    def mouseReleaseEvent(self, _e):
        if self._drag == 'caption':
            self._drag = None
            self.setCursor(Qt.OpenHandCursor)
            self.captionMoved.emit(self.caption_style.get('xoff', 0.0), self.caption_style['bottom'], True)
            self.update()
        elif self._drag:
            self._drag = None
            self.textDragFinished.emit()

    def wheelEvent(self, e):
        cid, _k = self._hit(e.position())
        if not cid:
            return
        if cid != self.sel_text:
            self.textSelected.emit(cid)
            self.sel_text = cid
        o = dict(self.texts)[cid]
        self.textDragStarted.emit()
        o.size = min(MAX_SIZE, max(MIN_SIZE, o.size * (1.06 if e.angleDelta().y() > 0 else 1 / 1.06)))
        self.textChanged.emit(cid, o.x, o.y, o.size)
        self.textDragFinished.emit()
        self.update()


class EditorPlayer(QWidget):
    """Canvas + transport bar. Emits position in milliseconds."""

    positionChanged = Signal(int)
    durationChanged = Signal(int)
    playingChanged = Signal(bool)
    loaded = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('PlayerBox')
        self.canvas = VideoCanvas(self)
        self._path = ''
        self._duration = 0
        self._end_ms = -1                     # stop at this position (segment playback)
        # extra sounds played in step with the video: 'dub', 'vocal', 'music', 'bgm' -> (player, output)
        self._aux: Dict[str, Tuple[QMediaPlayer, QAudioOutput]] = {}
        self._volumes: Dict[str, float] = {}
        self._orig_volume = 1.0

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.sink = QVideoSink(self)
        self.player.setVideoSink(self.sink)
        self.sink.videoFrameChanged.connect(self._on_frame)
        self.player.durationChanged.connect(self._on_duration)
        self.player.playbackStateChanged.connect(self._on_state)
        self.player.mediaStatusChanged.connect(self._on_status)
        self.player.errorOccurred.connect(lambda *_: None)

        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self._tick)

        self.play_btn = QPushButton()
        self.play_btn.setIcon(icon('play', theme.TEXT))
        self.play_btn.setIconSize(QSize(18, 18))
        self.play_btn.setFixedSize(36, 30)
        self.play_btn.setProperty('ghost', 'true')
        self.play_btn.setToolTip(tr('Play / pause') + '  (Space)')
        self.play_btn.clicked.connect(self.toggle)
        self.time_label = QLabel('00:00.0 / 00:00.0')
        self.time_label.setProperty('muted', 'true')
        self.seek = QSlider(Qt.Horizontal)
        self.seek.setRange(0, 0)
        self.seek.sliderMoved.connect(self.seek_to)
        self.seek.setToolTip(tr('Seek'))

        bar = QHBoxLayout()
        bar.setContentsMargins(8, 0, 8, 0)
        bar.addWidget(self.play_btn)
        bar.addWidget(self.seek, 1)
        bar.addWidget(self.time_label)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 4)
        lay.setSpacing(2)
        lay.addWidget(self.canvas, 1)
        lay.addLayout(bar)

    # -- media -------------------------------------------------------------
    def load(self, path: str):
        self._path = path or ''
        self._end_ms = -1
        self.player.stop()
        self.canvas.set_image(QImage())
        if not path or not Path(path).is_file():
            self.player.setSource(QUrl())
            self._duration = 0
            self._update_time(0)
            self.canvas.hint = ''
            return
        self.player.setSource(QUrl.fromLocalFile(path))
        self.player.pause()
        self.loaded.emit(path)

    def set_layer(self, kind: str, path: str):
        """An extra sound kept in sync with the video ('dub', 'vocal', 'music', 'bgm'); empty path removes it.

        Always clears the previous source first: Qt caches by path, so re-dubbing the same ``.m4a``
        would otherwise keep playing the old take.
        """
        pair = self._aux.get(kind)
        if pair is None:
            if not path:
                return
            pl = QMediaPlayer(self)
            out = QAudioOutput(self)
            pl.setAudioOutput(out)
            pair = self._aux[kind] = (pl, out)
        pl, _out = pair
        pl.stop()
        pl.setSource(QUrl())
        if path and Path(path).is_file():
            pl.setSource(QUrl.fromLocalFile(path))
            pl.setPosition(self.position())
            if self.is_playing():
                pl.play()
        self.apply_volumes()

    def has_layer(self, kind: str) -> bool:
        pair = self._aux.get(kind)
        return bool(pair and not pair[0].source().isEmpty())

    def _active(self):
        return [pl for pl, _o in self._aux.values() if not pl.source().isEmpty()]

    # the dubbed track is one of those layers
    def set_dub(self, path: str):
        self.set_layer('dub', path)

    def has_dub(self) -> bool:
        return self.has_layer('dub')

    def set_volumes(self, orig: float = None, dub: float = None, **layers: float):
        """``orig``: the video's own sound; ``dub`` and any of vocal / music / bgm: the extra layers."""
        if orig is not None:
            self._orig_volume = max(0.0, orig)
        if dub is not None:
            self._volumes['dub'] = max(0.0, dub)
        for kind, v in layers.items():
            self._volumes[kind] = max(0.0, v)
        self.apply_volumes()

    def apply_volumes(self):
        # Qt tops out at 100%; values above that are only applied when exporting
        self.audio.setVolume(min(1.0, max(0.0, self._orig_volume)))
        for kind, (_pl, out) in self._aux.items():
            out.setVolume(min(1.0, max(0.0, self._volumes.get(kind, 1.0))))

    @property
    def path(self) -> str:
        return self._path

    @property
    def duration(self) -> int:
        return self._duration

    def position(self) -> int:
        return int(self.player.position())

    def is_playing(self) -> bool:
        return self.player.playbackState() == QMediaPlayer.PlayingState

    # -- transport ---------------------------------------------------------
    def play(self, end_ms: int = -1):
        if not self._path:
            return
        self._end_ms = end_ms
        if self._duration and self.position() >= self._duration - 50:
            self.seek_to(0)
        self.player.play()
        for pl in self._active():
            pl.setPosition(self.position())
            pl.play()

    def pause(self):
        self.player.pause()
        for pl in self._active():
            pl.pause()
        self._end_ms = -1

    def toggle(self):
        self.pause() if self.is_playing() else self.play()

    def play_range(self, start_ms: int, end_ms: int):
        self.seek_to(start_ms)
        self.play(end_ms)

    def seek_to(self, ms: int):
        ms = max(0, int(ms))
        if self._duration:
            ms = min(ms, self._duration)
        self.player.setPosition(ms)
        for pl in self._active():
            pl.setPosition(ms)
        self._update_time(ms)
        self.positionChanged.emit(ms)

    # -- internals ---------------------------------------------------------
    def _on_frame(self, frame):
        if not frame.isValid():
            return
        img = frame.toImage()
        if not img.isNull():
            self.canvas.set_image(img)

    def _on_duration(self, ms: int):
        self._duration = int(ms)
        self.seek.setRange(0, self._duration)
        self.durationChanged.emit(self._duration)
        self._update_time(self.position())

    def _on_status(self, status):
        if status == QMediaPlayer.EndOfMedia:
            self.timer.stop()
            self._update_time(self._duration)
            self.positionChanged.emit(self._duration)

    def _on_state(self, state):
        playing = state == QMediaPlayer.PlayingState
        self.play_btn.setIcon(icon('pause' if playing else 'play', theme.TEXT))
        if playing:
            self.timer.start()
        else:
            self.timer.stop()
            self._tick()
        self.playingChanged.emit(playing)

    def _tick(self):
        pos = self.position()
        if 0 < self._end_ms <= pos:
            self.pause()
            pos = self._end_ms
        # do not seek the extra audio players here: rewinding them every few frames
        # makes the picture stutter like a scratched disc. They are aligned on play / seek only.
        self._update_time(pos)
        self.positionChanged.emit(pos)

    def _update_time(self, pos: int):
        self.time_label.setText(f'{fmt_time(pos)} / {fmt_time(self._duration)}')
        if not self.seek.isSliderDown():
            self.seek.blockSignals(True)
            self.seek.setValue(min(pos, self.seek.maximum()))
            self.seek.blockSignals(False)

    def release(self):
        """Free file handles (needed before the pipeline rewrites files on Windows)."""
        self.player.stop()
        self.player.setSource(QUrl())
        for pl, _o in self._aux.values():
            pl.stop()
            pl.setSource(QUrl())
        self._path = ''
