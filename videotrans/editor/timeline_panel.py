"""Timeline toolbar + view, wired to the model and the player."""
import math

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSlider, QToolButton, QVBoxLayout, QWidget

from videotrans.configure.config import tr
from videotrans.editor import theme
from videotrans.editor.icons import icon
from videotrans.editor.player import fmt_time
from videotrans.editor.strings import trf
from videotrans.editor.timeline_model import EDITABLE, TimelineModel
from videotrans.editor.timeline_view import TimelineView

DEFAULT_CAPTION_MS = 2000
DEFAULT_TEXT_MS = 3000


def _tool(name: str, tip: str, checkable: bool = False) -> QToolButton:
    b = QToolButton()
    b.setIcon(icon(name, theme.TEXT, theme.ACCENT, 20))
    b.setIconSize(QSize(20, 20))
    b.setToolTip(tip)
    b.setCheckable(checkable)
    b.setCursor(Qt.PointingHandCursor)
    b.setFixedSize(32, 30)
    return b


class TimelinePanel(QWidget):
    """Owns undo/redo/split/merge/delete semantics so the keyboard, menu and toolbar agree."""

    seekRequested = Signal(int)
    playToggleRequested = Signal()
    status = Signal(str)
    addTextRequested = Signal(int)          # at ms
    saveRequested = Signal()
    audioRequested = Signal(str)            # audio_extract / audio_merge / audio_separate

    def __init__(self, model: TimelineModel, parent=None):
        super().__init__(parent)
        self.setObjectName('TimelinePanel')
        self.model = model
        self.view = TimelineView(model, self)

        self.save_btn = _tool('save', tr('Save captions to the SRT files') + '  (Ctrl+S)')
        self.undo_btn = _tool('undo', tr('Undo') + '  (Ctrl+Z)')
        self.redo_btn = _tool('redo', tr('Redo') + '  (Ctrl+Shift+Z)')
        self.split_btn = _tool('split', tr('Split at the playhead: the selected clip, or every caption/text if nothing is selected') + '  (S)')
        self.merge_btn = _tool('merge', tr('Merge with next'))
        self.del_btn = _tool('delete', tr('Delete') + '  (Del)')
        self.add_cap_btn = _tool('captions', tr('Add caption at playhead'))
        self.add_text_btn = _tool('text', tr('Add text at playhead'))
        self.link_btn = _tool('link', tr('Edit source and translated captions together'), checkable=True)
        self.link_btn.setChecked(model.linked)
        self.fit_btn = _tool('fit', tr('Fit to window'))
        self.zoom = QSlider(Qt.Horizontal)
        self.zoom.setRange(0, 100)
        self.zoom.setFixedWidth(120)
        self.zoom.setToolTip(tr('Zoom') + '  (Ctrl + wheel)')
        self.time_label = QLabel('00:00.0')
        self.time_label.setProperty('muted', 'true')
        self.hint = QLabel('')
        self.hint.setProperty('muted', 'true')

        bar = QHBoxLayout()
        bar.setContentsMargins(8, 4, 8, 2)
        bar.setSpacing(2)
        for w in (self.save_btn, self.undo_btn, self.redo_btn):
            bar.addWidget(w)
        bar.addSpacing(10)
        for w in (self.split_btn, self.merge_btn, self.del_btn):
            bar.addWidget(w)
        bar.addSpacing(10)
        for w in (self.add_cap_btn, self.add_text_btn, self.link_btn):
            bar.addWidget(w)
        bar.addSpacing(14)
        bar.addWidget(self.hint)
        bar.addStretch(1)
        bar.addWidget(self.time_label)
        bar.addSpacing(12)
        bar.addWidget(self.fit_btn)
        bar.addWidget(self.zoom)
        bar_w = QWidget()
        bar_w.setObjectName('TimelineBar')
        bar_w.setLayout(bar)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(bar_w)
        lay.addWidget(self.view, 1)

        v = self.view
        v.seekRequested.connect(self.seekRequested)
        v.togglePlay.connect(self.playToggleRequested)
        v.menuAction.connect(self.run_action)
        v.zoomChanged.connect(self._sync_zoom)
        self.save_btn.clicked.connect(self.saveRequested)
        self.undo_btn.clicked.connect(self.model.undo)
        self.redo_btn.clicked.connect(self.model.redo)
        self.split_btn.clicked.connect(lambda: self.run_action('split'))
        self.merge_btn.clicked.connect(lambda: self.run_action('merge'))
        self.del_btn.clicked.connect(lambda: self.run_action('delete'))
        self.add_cap_btn.clicked.connect(lambda: (setattr(self.view, 'menu_track', 'cap_tgt'), self.run_action('add_caption')))
        self.add_text_btn.clicked.connect(lambda: self.run_action('add_text'))
        self.link_btn.toggled.connect(self._set_linked)
        self.fit_btn.clicked.connect(v.fit)
        self.zoom.valueChanged.connect(self._on_zoom_slider)
        model.undoChanged.connect(self.refresh_buttons)
        model.selectionChanged.connect(lambda _c: self.refresh_buttons())
        model.changed.connect(self.refresh_buttons)
        self._sync_zoom(v.pps)
        self.refresh_buttons()

    # -- zoom --------------------------------------------------------------
    @staticmethod
    def _pps_from_slider(v: int) -> float:
        return 2.0 * math.pow(300.0, v / 100.0)          # 2 .. 600 px/s

    def _on_zoom_slider(self, v: int):
        if self.zoom.signalsBlocked():
            return
        self.view.set_zoom(self._pps_from_slider(v))

    def _sync_zoom(self, pps: float):
        self.zoom.blockSignals(True)
        self.zoom.setValue(int(round(100 * math.log(max(2.0, pps) / 2.0, 300.0))))
        self.zoom.blockSignals(False)

    def _set_linked(self, on: bool):
        self.model.linked = on
        self.status.emit(tr('Source and translated captions move together') if on
                         else tr('Source and translated captions are edited separately'))

    # -- state -------------------------------------------------------------
    def set_playhead(self, ms: int, follow: bool = False):
        self.view.set_playhead(ms, follow)
        self.time_label.setText(fmt_time(ms))

    def refresh_buttons(self, *_a):
        m = self.model
        self.save_btn.setEnabled(m.dirty)
        self.undo_btn.setEnabled(m.can_undo())
        self.redo_btn.setEnabled(m.can_redo())
        c = m.resolve(m.selected) if m.selected else None
        editable = bool(c and c.track in EDITABLE)
        self.split_btn.setEnabled(True)
        self.merge_btn.setEnabled(bool(editable and c.track != 'text'))
        self.del_btn.setEnabled(editable)

    def _target_clip(self):
        """Selected clip, or the caption/text under the playhead."""
        m = self.model
        c = m.resolve(m.selected) if m.selected else None
        if c and c.track in EDITABLE:
            return c
        at = self.view.playhead
        for k in ('text', 'cap_tgt', 'cap_src'):
            hit = m.clip_at(k, at)
            if hit:
                return hit
        return None

    # -- actions -----------------------------------------------------------
    caret_provider = None           # callable -> (clip id, caret index) set by the window

    def _caret_for(self, clip):
        """Caret position the user placed inside the text box of this clip, if any."""
        if not callable(self.caret_provider):
            return None
        got = self.caret_provider()
        if got and got[0] == clip.id and 0 < got[1] < len(clip.text):
            return got[1]
        return None

    def run_action(self, name: str):
        m, at = self.model, self.view.playhead
        if name.startswith('audio_'):
            self.audioRequested.emit(name)
            return
        if name == 'split':
            # CapCut rules: a selected clip is cut at the playhead; with nothing selected every track is cut
            sel = m.resolve(m.selected) if m.selected else None
            m.checkpoint()
            if sel is not None:
                if sel.track not in EDITABLE:
                    m.drop_checkpoint_if_unchanged()
                    self.status.emit(tr('Video and audio are single clips here. Select a caption or text to cut it, '
                                        'or click an empty spot to cut every caption at the playhead.'))
                elif not (sel.start < at < sel.end):
                    m.drop_checkpoint_if_unchanged()
                    self.status.emit(tr('The playhead is outside the selected clip. Move it inside the clip, '
                                        'or click an empty spot to cut every track.'))
                elif not m.split(sel.id, at, self._caret_for(sel)):
                    m.drop_checkpoint_if_unchanged()
                    self.status.emit(tr('Move the playhead away from the clip edge to split'))
            else:
                n = m.split_all(at)
                if not n:
                    m.drop_checkpoint_if_unchanged()
                    self.status.emit(tr('Nothing under the playhead to cut'))
                else:
                    self.status.emit(trf('Cut {} clip(s) at the playhead', n))
        elif name == 'merge':
            c = m.resolve(m.selected) if m.selected else None
            if not c:
                return
            m.checkpoint()
            if not m.merge_next(c.id):
                m.drop_checkpoint_if_unchanged()
                self.status.emit(tr('No next caption to merge with'))
        elif name == 'delete':
            c = m.resolve(m.selected) if m.selected else None
            if not c or c.track not in EDITABLE:
                return
            m.checkpoint()
            m.delete(c.id)
        elif name == 'add_caption':
            track = self.view.menu_track if self.view.menu_track in ('cap_tgt', 'cap_src') else 'cap_tgt'
            m.checkpoint()
            cid = m.add_caption(track, at, DEFAULT_CAPTION_MS, tr('New caption'))
            if cid:
                m.select(cid)
            else:
                m.drop_checkpoint_if_unchanged()
                self.status.emit(tr('No room for a caption here'))
        elif name == 'add_text':
            self.addTextRequested.emit(at)
        self.view.setFocus()
