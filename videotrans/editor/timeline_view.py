"""Multi-track timeline widget: select clips, drag them or their edges, scrub, zoom."""
import math
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (QColor, QCursor, QFont, QFontMetrics, QLinearGradient, QPainter, QPen, QPixmap,
                           QPolygonF)
from PySide6.QtWidgets import QMenu, QScrollBar, QWidget

from videotrans.configure.config import tr
from videotrans.editor import theme
from videotrans.editor.player import fmt_time
from videotrans.editor.timeline_model import EDITABLE, TRACK_ORDER, Clip, TimelineModel

HEADER_W = 128
RULER_H = 26
EDGE_PX = 7
SNAP_PX = 8
DRAG_THRESHOLD = 4
SCROLL_H = 12
TRACK_H = {'text': 26, 'cap_tgt': 30, 'cap_src': 30, 'video': 42, 'voice': 28, 'orig': 28, 'vocal': 28, 'music': 28,
           'bgm': 28}
ALWAYS_VISIBLE = ('text', 'cap_tgt', 'video')
MUTABLE = ('video', 'voice', 'orig', 'vocal', 'music', 'bgm')
WAVE_TRACKS = ('orig', 'vocal', 'music', 'bgm', 'voice')
MEDIA_TRACKS = ('orig', 'vocal', 'music', 'bgm', 'video')
STEPS = [0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800, 3600]
HIGH_CPS = 20.0


def track_title(kind: str) -> str:
    return {
        'text': tr('Text'), 'cap_tgt': tr('Captions'), 'cap_src': tr('Source captions'),
        'video': tr('Video'), 'voice': tr('Voice-over'), 'orig': tr('Original audio'), 'vocal': tr('Vocals'),
        'music': tr('Music'), 'bgm': tr('Added music'),
    }.get(kind, kind)


class TimelineView(QWidget):
    seekRequested = Signal(int)
    clipSelected = Signal(int)
    clipActivated = Signal(int)
    togglePlay = Signal()
    trackChanged = Signal(str)          # mute / volume changed
    menuAction = Signal(str)            # split / merge / delete / add_caption / add_text
    editStarted = Signal()
    editFinished = Signal()
    zoomChanged = Signal(float)

    def __init__(self, model: TimelineModel, parent=None):
        super().__init__(parent)
        self.model = model
        self.pps = 40.0                  # pixels per second
        self.scroll = 0.0
        self.playhead = 0
        self.peaks: Dict[str, Tuple[List[float], int]] = {}
        self.thumbs: List[Tuple[int, QPixmap]] = []
        self.flagged: set = set()        # clip ids changed by the AI review / on-screen caption check (green)
        self.review: set = set()         # clip ids the on-screen caption check could not settle (amber)
        self.thumb_w = 80
        self.playing = False
        self._drag = None
        self._press = None
        self._snap_ms: Optional[int] = None
        self._hover: Optional[Tuple[int, str]] = None
        self.menu_track = 'cap_tgt'

        self.hbar = QScrollBar(Qt.Horizontal, self)
        self.hbar.valueChanged.connect(self._on_hbar)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumHeight(self.content_height())
        self.model.changed.connect(self._on_model)
        self.model.selectionChanged.connect(lambda _c: self.update())
        self._update_scrollbar()

    # ---------------------------------------------------------------- geometry
    def visible_tracks(self) -> List[str]:
        out = []
        for k in TRACK_ORDER:
            if k in ALWAYS_VISIBLE or self.model.tracks[k].clips:
                out.append(k)
        return out

    def track_rect(self, kind: str) -> Optional[QRectF]:
        y = RULER_H
        for k in self.visible_tracks():
            h = TRACK_H[k]
            if k == kind:
                return QRectF(0, y, self.width(), h)
            y += h + 2
        return None

    def content_height(self) -> int:
        return RULER_H + sum(TRACK_H[k] + 2 for k in self.visible_tracks()) + SCROLL_H + 4

    def track_at(self, y: float) -> Optional[str]:
        for k in self.visible_tracks():
            r = self.track_rect(k)
            if r and r.top() <= y < r.bottom():
                return k
        return None

    def x_of(self, ms: float) -> float:
        return HEADER_W + ms / 1000.0 * self.pps - self.scroll

    def ms_of(self, x: float) -> int:
        return int(max(0, (x - HEADER_W + self.scroll) / self.pps * 1000.0))

    def viewport_w(self) -> int:
        return max(1, self.width() - HEADER_W)

    def _total_px(self) -> float:
        return self.model.duration / 1000.0 * self.pps + 120

    # ------------------------------------------------------------------ scroll
    def _update_scrollbar(self):
        self.hbar.setGeometry(HEADER_W, self.height() - SCROLL_H, self.viewport_w(), SCROLL_H)
        total = self._total_px()
        mx = int(max(0, total - self.viewport_w()))
        self.hbar.blockSignals(True)
        self.hbar.setRange(0, mx)
        self.hbar.setPageStep(self.viewport_w())
        self.hbar.setValue(int(min(self.scroll, mx)))
        self.hbar.blockSignals(False)
        self.scroll = float(self.hbar.value())

    def _on_hbar(self, v: int):
        self.scroll = float(v)
        self.update()

    def resizeEvent(self, e):
        self._update_scrollbar()
        super().resizeEvent(e)

    def _on_model(self):
        self.setMinimumHeight(self.content_height())
        self._update_scrollbar()
        self.update()

    def set_zoom(self, pps: float, anchor_x: Optional[float] = None):
        pps = max(2.0, min(600.0, pps))
        anchor_x = HEADER_W + self.viewport_w() / 2 if anchor_x is None else anchor_x
        anchor_ms = self.ms_of(anchor_x)
        self.pps = pps
        self.scroll = max(0.0, anchor_ms / 1000.0 * pps - (anchor_x - HEADER_W))
        self._update_scrollbar()
        self.update()
        self.zoomChanged.emit(self.pps)

    def fit(self):
        dur = max(1.0, self.model.duration / 1000.0)
        self.scroll = 0
        self.set_zoom((self.viewport_w() - 40) / dur, HEADER_W)
        self.scroll = 0
        self._update_scrollbar()
        self.update()

    def set_playhead(self, ms: int, follow: bool = False):
        self.playhead = max(0, int(ms))
        if follow:
            x = self.x_of(self.playhead)
            if x > self.width() - 30 or x < HEADER_W:
                self.scroll = max(0.0, self.playhead / 1000.0 * self.pps - self.viewport_w() * 0.2)
                self._update_scrollbar()
        self.update()

    def ensure_visible(self, ms: int):
        x = self.x_of(ms)
        if x < HEADER_W + 10 or x > self.width() - 40:
            self.scroll = max(0.0, ms / 1000.0 * self.pps - self.viewport_w() * 0.3)
            self._update_scrollbar()
            self.update()

    # ---------------------------------------------------------------- painting
    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(theme.BG))
        self._paint_tracks(p)
        self._paint_ruler(p)
        self._paint_headers(p)
        self._paint_playhead(p)
        if self._snap_ms is not None:
            x = self.x_of(self._snap_ms)
            p.setPen(QPen(QColor(theme.WARN), 1, Qt.DashLine))
            p.drawLine(QPointF(x, RULER_H), QPointF(x, self.height() - SCROLL_H))
        p.end()

    def _paint_ruler(self, p: QPainter):
        p.fillRect(QRectF(0, 0, self.width(), RULER_H), QColor(theme.BG))
        p.setPen(QPen(QColor(theme.BORDER), 1))
        p.drawLine(0, RULER_H - 1, self.width(), RULER_H - 1)
        step = next((s for s in STEPS if s * self.pps >= 90), STEPS[-1])
        font = QFont()
        font.setPixelSize(10)
        p.setFont(font)
        first = int(self.scroll / self.pps // step)
        n = first
        while True:
            t = n * step
            x = self.x_of(t * 1000)
            if x > self.width():
                break
            if x >= HEADER_W - 1:
                p.setPen(QColor('#5d5d68'))
                p.drawLine(QPointF(x, RULER_H - 9), QPointF(x, RULER_H - 1))
                p.setPen(QColor(theme.MUTED))
                p.drawText(QPointF(x + 4, RULER_H - 11), fmt_time(t * 1000, with_tenths=step < 1)[:8])
            for i in range(1, 5):
                mx = self.x_of((t + step * i / 5) * 1000)
                if HEADER_W <= mx <= self.width():
                    p.setPen(QColor('#3a3a43'))
                    p.drawLine(QPointF(mx, RULER_H - 4), QPointF(mx, RULER_H - 1))
            n += 1

    def _paint_headers(self, p: QPainter):
        p.fillRect(QRectF(0, RULER_H, HEADER_W, self.height()), QColor(theme.BG))
        p.setPen(QPen(QColor(theme.BORDER), 1))
        p.drawLine(HEADER_W, 0, HEADER_W, self.height())
        font = QFont()
        font.setPixelSize(11)
        p.setFont(font)
        for k in self.visible_tracks():
            r = self.track_rect(k)
            track = self.model.tracks[k]
            silent = self.model.is_silent(k)
            p.setPen(QColor(theme.MUTED if not silent else '#55555c'))
            p.drawText(QRectF(12, r.top(), HEADER_W - 44, r.height()), Qt.AlignVCenter | Qt.AlignLeft,
                       track_title(k))
            p.setBrush(QColor(theme.TRACK_COLOR[k]))
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(QRectF(3, r.top() + 6, 3, r.height() - 12), 1.5, 1.5)
            if k in MUTABLE:
                self._paint_mute(p, r, silent)

    def _mute_rect(self, r: QRectF) -> QRectF:
        return QRectF(HEADER_W - 28, r.top() + (r.height() - 18) / 2, 18, 18)

    def _paint_mute(self, p: QPainter, r: QRectF, muted: bool):
        from videotrans.editor.icons import icon
        ic = icon('mute' if muted else 'volume', '#ff7b86' if muted else theme.MUTED, size=18)
        ic.paint(p, self._mute_rect(r).toRect())

    def _paint_tracks(self, p: QPainter):
        view = QRectF(HEADER_W, RULER_H, self.viewport_w(), self.height())
        p.save()
        p.setClipRect(view)
        sel = self.model.selected
        sel_clip = self.model.clip(sel) if sel else None
        sel_link = sel_clip.link if sel_clip else 0
        sel_of = sel_clip.data.get('of') if sel_clip and sel_clip.track == 'voice' else None
        for k in self.visible_tracks():
            r = self.track_rect(k)
            track = self.model.tracks[k]
            p.fillRect(QRectF(HEADER_W, r.top(), self.viewport_w(), r.height()), QColor('#17171a'))
            for c in track.clips:
                x1, x2 = self.x_of(c.start), self.x_of(c.end)
                if x2 < HEADER_W - 2 or x1 > self.width() + 2:
                    continue
                is_sel = c.id == sel or (sel_of is not None and (c.id == sel_of or c.data.get('of') == sel_of))
                is_pair = (not is_sel) and sel_link and c.link == sel_link and k in ('cap_src', 'cap_tgt', 'voice')
                self._paint_clip(p, c, QRectF(x1, r.top() + 2, max(2.0, x2 - x1), r.height() - 4),
                                 is_sel, bool(is_pair), self.model.is_silent(k) if k != 'video' else False)
        p.restore()

    def _paint_clip(self, p: QPainter, c: Clip, rect: QRectF, selected: bool, pair: bool, muted: bool):
        base = QColor(theme.TRACK_COLOR[c.track])
        if muted:
            base = QColor('#34343b')
        fill = base.lighter(125) if selected else (base.lighter(112) if pair else base)
        p.setPen(Qt.NoPen)
        p.setBrush(fill)
        p.drawRoundedRect(rect, 5, 5)
        vis = rect.intersected(QRectF(HEADER_W, 0, self.viewport_w(), self.height()))
        if c.track == 'video' and self.thumbs:
            self._paint_thumbs(p, c, rect)
        elif c.track in WAVE_TRACKS:
            self._paint_wave(p, c, rect, muted)
        if rect.width() > 12 and c.text and c.track not in MEDIA_TRACKS:
            font = QFont()
            font.setPixelSize(11)
            p.setFont(font)
            fm = QFontMetrics(font)
            warn = c.track == 'cap_tgt' and TimelineModel.chars_per_second(c) > HIGH_CPS
            p.setPen(QColor('#ffe3a3') if warn else QColor('#ffffff'))
            tr_rect = vis.adjusted(6, 0, -6, 0)
            if tr_rect.width() > 8:
                p.drawText(tr_rect, Qt.AlignVCenter | Qt.AlignLeft,
                           fm.elidedText(c.text.replace('\n', ' '), Qt.ElideRight, int(tr_rect.width())))
        elif rect.width() > 12 and c.track in MEDIA_TRACKS and c.text and not (c.track == 'video' and self.thumbs):
            font = QFont()
            font.setPixelSize(11)
            p.setFont(font)
            p.setPen(QColor('#ffffffcc'))
            p.drawText(vis.adjusted(8, 0, -6, 0), Qt.AlignVCenter | Qt.AlignLeft, c.text)
        if (c.id in self.flagged or c.id in self.review) and rect.width() > 6:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor('#ffb454') if c.id in self.review else QColor('#6dff9a'))
            p.drawRoundedRect(QRectF(rect.left() + 2, rect.top() + 1, max(4.0, rect.width() - 4), 3), 1.5, 1.5)
        if selected:
            p.setPen(QPen(QColor(theme.ACCENT), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 5, 5)
            if c.track in EDITABLE:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor('#ffffff'))
                for ex in (rect.left() + 2, rect.right() - 5):
                    p.drawRoundedRect(QRectF(ex, rect.center().y() - 7, 3, 14), 1.5, 1.5)

    def _paint_thumbs(self, p: QPainter, c: Clip, rect: QRectF):
        p.save()
        p.setClipRect(rect)
        h = rect.height()
        for ms, pm in self.thumbs:
            x = self.x_of(ms)
            w = max(8.0, self.thumb_w * h / 46.0)
            if x + w < rect.left() or x > rect.right():
                continue
            p.drawPixmap(QRectF(x, rect.top(), w, h), pm, QRectF(pm.rect()))
        grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        grad.setColorAt(0, QColor(0, 0, 0, 0))
        grad.setColorAt(1, QColor(0, 0, 0, 90))
        p.fillRect(rect, grad)
        p.restore()

    def _paint_wave(self, p: QPainter, c: Clip, rect: QRectF, muted: bool):
        key = c.track
        data = self.peaks.get(key)
        if not data or c.track == 'voice':
            if c.track == 'voice':
                mid = rect.center().y()
                p.setPen(QPen(QColor(255, 255, 255, 60), 1))
                p.drawLine(QPointF(rect.left() + 3, mid), QPointF(rect.right() - 3, mid))
            return
        vals, dur = data
        if not vals or dur <= 0:
            return
        mid, amp = rect.center().y(), rect.height() / 2 - 4
        p.setPen(QPen(QColor(255, 255, 255, 40 if muted else 120), 1))
        left = max(rect.left(), HEADER_W)
        right = min(rect.right(), self.width())
        x = left
        while x < right:
            ms = self.ms_of(x)
            i = min(len(vals) - 1, int(ms / dur * len(vals)))
            v = vals[i] if i >= 0 else 0
            h = max(0.5, v * amp)
            p.drawLine(QPointF(x, mid - h), QPointF(x, mid + h))
            x += 2

    def _paint_playhead(self, p: QPainter):
        x = self.x_of(self.playhead)
        if x < HEADER_W - 1 or x > self.width():
            return
        p.setPen(QPen(QColor('#ffffff'), 1.5))
        p.drawLine(QPointF(x, RULER_H - 2), QPointF(x, self.height() - SCROLL_H))
        p.setBrush(QColor('#ffffff'))
        p.setPen(Qt.NoPen)
        p.drawPolygon(QPolygonF([QPointF(x - 6, 3), QPointF(x + 6, 3), QPointF(x + 6, 12),
                                 QPointF(x, 19), QPointF(x - 6, 12)]))

    # ------------------------------------------------------------- hit testing
    def clip_at_pos(self, pos: QPointF) -> Tuple[Optional[Clip], str]:
        """(clip, zone) where zone is 'l', 'r' or 'body'."""
        k = self.track_at(pos.y())
        if not k or pos.x() < HEADER_W:
            return None, ''
        best = None
        for c in reversed(self.model.tracks[k].clips):
            x1, x2 = self.x_of(c.start), self.x_of(c.end)
            if x1 - 3 <= pos.x() <= x2 + 3:
                best = c
                break
        if best is None:
            return None, ''
        x1, x2 = self.x_of(best.start), self.x_of(best.end)
        if best.track in EDITABLE:
            edge = min(EDGE_PX, max(3.0, (x2 - x1) / 3))
            if pos.x() <= x1 + edge:
                return best, 'l'
            if pos.x() >= x2 - edge:
                return best, 'r'
        return best, 'body'

    def _snap(self, ms: int, ignore: Tuple[int, ...] = ()) -> int:
        self._snap_ms = None
        thresh = SNAP_PX / self.pps * 1000.0
        best, best_d = None, thresh
        cands = [0, self.playhead, self.model.duration]
        for k in ('cap_tgt', 'cap_src', 'text'):
            for c in self.model.tracks[k].clips:
                if c.id in ignore:
                    continue
                cands += [c.start, c.end]
        for t in cands:
            d = abs(t - ms)
            if d < best_d:
                best, best_d = t, d
        if best is not None:
            self._snap_ms = best
            return best
        return ms

    # ------------------------------------------------------------------ events
    def mousePressEvent(self, e):
        self.setFocus()
        pos = e.position()
        if e.button() == Qt.RightButton:
            self._context_menu(e)
            return
        if e.button() != Qt.LeftButton:
            return
        if pos.y() < RULER_H and pos.x() >= HEADER_W:
            self._drag = ('scrub',)
            self.seekRequested.emit(self.ms_of(pos.x()))
            return
        if pos.x() < HEADER_W:
            k = self.track_at(pos.y())
            if k in MUTABLE and self._mute_rect(self.track_rect(k)).adjusted(-4, -4, 4, 4).contains(pos):
                if k == 'video' and self.model.audio_state != 'video':
                    # the sound already left the video: its own track is the one to mute
                    self.trackChanged.emit(k)
                    return
                t = self.model.tracks[k]
                t.muted = not t.muted
                self.trackChanged.emit(k)
                self.update()
            return
        clip, zone = self.clip_at_pos(pos)
        if clip is None:
            self.model.select(0)
            self.clipSelected.emit(0)
            self._drag = ('scrub',)
            self.seekRequested.emit(self.ms_of(pos.x()))
            return
        self.model.select(clip.id)
        self.clipSelected.emit(clip.id)
        real = self.model.resolve(clip.id)
        editable = clip.track in EDITABLE and real is not None
        if zone in ('l', 'r') and editable:
            self.model.checkpoint()
            self.editStarted.emit()
            self._drag = ('edge', clip.id, zone)
        else:
            self.seekRequested.emit(self.ms_of(pos.x()))
            if editable:
                self._press = (clip.id, pos.x(), self.ms_of(pos.x()) - clip.start)
        self.update()

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self._press and (e.buttons() & Qt.LeftButton) and not self._drag:
            cid, x0, _off = self._press
            if abs(pos.x() - x0) >= DRAG_THRESHOLD:
                self.model.checkpoint()
                self.editStarted.emit()
                self._drag = ('move', cid, _off)
        if self._drag:
            kind = self._drag[0]
            if kind == 'scrub':
                self.seekRequested.emit(self.ms_of(pos.x()))
            elif kind == 'move':
                _k, cid, off = self._drag
                c = self.model.clip(cid)
                if c:
                    want = self.ms_of(pos.x()) - off
                    snapped_start = self._snap(want, (cid,))
                    if self._snap_ms is None:
                        end_snap = self._snap(want + c.duration, (cid,))
                        if self._snap_ms is not None:
                            snapped_start = end_snap - c.duration
                    self.model.move_clip(cid, snapped_start)
            elif kind == 'edge':
                _k, cid, side = self._drag
                ms = self._snap(self.ms_of(pos.x()), (cid,))
                self.model.resize_edge(cid, side, ms)
            self._auto_scroll(pos.x())
            return
        clip, zone = self.clip_at_pos(pos)
        if clip and zone in ('l', 'r'):
            self.setCursor(Qt.SizeHorCursor)
        elif clip and clip.track in EDITABLE:
            self.setCursor(Qt.OpenHandCursor)
        else:
            self.setCursor(Qt.ArrowCursor)

    def _auto_scroll(self, x: float):
        if x > self.width() - 20:
            self.hbar.setValue(self.hbar.value() + 20)
        elif x < HEADER_W + 20:
            self.hbar.setValue(self.hbar.value() - 20)

    def mouseReleaseEvent(self, e):
        if self._drag and self._drag[0] in ('move', 'edge'):
            self.model.drop_checkpoint_if_unchanged()
            self.editFinished.emit()
        self._drag = None
        self._press = None
        self._snap_ms = None
        self.update()

    def mouseDoubleClickEvent(self, e):
        clip, _z = self.clip_at_pos(e.position())
        if clip:
            self.clipActivated.emit(clip.id)

    def wheelEvent(self, e):
        dy = e.angleDelta().y() or e.angleDelta().x()
        if e.modifiers() & Qt.ControlModifier or e.modifiers() & Qt.MetaModifier:
            self.set_zoom(self.pps * (1.15 if dy > 0 else 1 / 1.15), e.position().x())
        else:
            self.hbar.setValue(self.hbar.value() - int(dy / 2))
        e.accept()

    def keyPressEvent(self, e):
        key, mods = e.key(), e.modifiers()
        ctrl = bool(mods & (Qt.ControlModifier | Qt.MetaModifier))
        if key == Qt.Key_Space:
            self.togglePlay.emit()
        elif key in (Qt.Key_Delete, Qt.Key_Backspace):
            self.menuAction.emit('delete')
        elif key == Qt.Key_S and not ctrl:
            self.menuAction.emit('split')
        elif key == Qt.Key_Z and ctrl and (mods & Qt.ShiftModifier):
            self.model.redo()
        elif key == Qt.Key_Z and ctrl:
            self.model.undo()
        elif key == Qt.Key_Y and ctrl:
            self.model.redo()
        elif key == Qt.Key_Left:
            self.seekRequested.emit(max(0, self.playhead - (1000 if ctrl else 40)))
        elif key == Qt.Key_Right:
            self.seekRequested.emit(self.playhead + (1000 if ctrl else 40))
        elif key in (Qt.Key_Plus, Qt.Key_Equal) and ctrl:
            self.set_zoom(self.pps * 1.3)
        elif key == Qt.Key_Minus and ctrl:
            self.set_zoom(self.pps / 1.3)
        else:
            super().keyPressEvent(e)
            return
        e.accept()

    def _context_menu(self, e):
        pos = e.position()
        clip, _z = self.clip_at_pos(pos)
        if clip:
            self.model.select(clip.id)
            self.clipSelected.emit(clip.id)
        menu = QMenu(self)
        if clip and clip.track in EDITABLE or (clip and clip.track == 'voice'):
            menu.addAction(tr('Split at playhead') + '  (S)', lambda: self.menuAction.emit('split'))
            if clip.track != 'text':
                menu.addAction(tr('Merge with next'), lambda: self.menuAction.emit('merge'))
            menu.addAction(tr('Delete') + '  (Del)', lambda: self.menuAction.emit('delete'))
            menu.addSeparator()
        k = self.track_at(pos.y())
        ms = self.ms_of(pos.x())
        if clip and clip.track in ('video', 'orig'):
            if self.model.audio_state == 'video':
                menu.addAction(tr('Extract audio'), lambda: self.menuAction.emit('audio_extract'))
            else:
                menu.addAction(tr('Put the sound back into the video'), lambda: self.menuAction.emit('audio_merge'))
            if self.model.audio_state != 'separated':
                menu.addAction(tr('Separate vocals and music'), lambda: self.menuAction.emit('audio_separate'))
            menu.addSeparator()
        self.menu_track = k if k in ('cap_tgt', 'cap_src') else 'cap_tgt'
        if k in ('cap_tgt', 'cap_src'):
            menu.addAction(tr('Add caption here'), lambda: (self.seekRequested.emit(ms), self.menuAction.emit('add_caption')))
        if k == 'text':
            menu.addAction(tr('Add text here'), lambda: (self.seekRequested.emit(ms), self.menuAction.emit('add_text')))
        menu.addAction(tr('Fit to window'), self.fit)
        menu.exec(QCursor.pos())
