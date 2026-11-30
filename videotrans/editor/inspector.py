"""Properties panel: edits whichever clip is selected on the timeline."""
from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFontComboBox, QFormLayout,
                               QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QSlider, QStackedWidget,
                               QVBoxLayout, QWidget)

from videotrans.configure.config import tr
from videotrans.editor import theme
from videotrans.editor.strings import trf
from videotrans.editor.theme import style_widget
from videotrans.editor.timeline_model import EDITABLE, MIN_CLIP_MS, TimelineModel
from videotrans.editor.timeline_view import HIGH_CPS, track_title
from videotrans.util.quick_text import MAX_SIZE, MIN_SIZE

TARGET_CPS = 18


def _section(text: str) -> QLabel:
    lb = QLabel(text.upper())
    style_widget(lb, section=True)
    return lb


def _spin(maximum=36000.0) -> QDoubleSpinBox:
    s = QDoubleSpinBox()
    s.setDecimals(3)
    s.setSingleStep(0.1)
    s.setRange(0.0, maximum)
    s.setSuffix(' s')
    s.setKeyboardTracking(False)
    return s


class _Debounced:
    """Takes an undo checkpoint at the start of each burst of edits (typing, dragging a spinner)."""

    def __init__(self, model: TimelineModel, ms: int = 700):
        self.model = model
        self.timer = QTimer()
        self.timer.setSingleShot(True)
        self.timer.setInterval(ms)

    def touch(self):
        if not self.timer.isActive():
            self.model.checkpoint()
        self.timer.start()


class Inspector(QWidget):
    playRange = Signal(int, int)
    action = Signal(str)                 # split / merge / delete
    trackVolume = Signal(str, float)     # kind, volume 0..2
    gotoCaption = Signal(int)
    listenCaption = Signal(str)          # text to speak with the current dubbing voice
    redubLine = Signal()                 # re-synthesise the selected voice-over / translated caption
    audioAction = Signal(str)            # audio_extract / audio_merge / audio_separate

    def __init__(self, model: TimelineModel, parent=None):
        super().__init__(parent)
        self.setObjectName('Inspector')
        self.model = model
        self._loading = False
        self._burst = _Debounced(model)
        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_empty())       # 0
        self.stack.addWidget(self._build_caption())     # 1
        self.stack.addWidget(self._build_voice())       # 2
        self.stack.addWidget(self._build_text())        # 3
        self.stack.addWidget(self._build_media())       # 4
        self.title = QLabel(tr('Properties'))
        self.title.setObjectName('PanelTitle')
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.title)
        body = QVBoxLayout()
        body.setContentsMargins(14, 0, 14, 12)
        body.addWidget(self.stack, 1)
        lay.addLayout(body, 1)
        self.setMinimumWidth(260)
        model.selectionChanged.connect(lambda _c: self.refresh())
        model.changed.connect(self._on_model_changed)
        self.refresh()

    # ------------------------------------------------------------------ pages
    def _build_empty(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(_section(tr('Timeline')))
        self.empty_info = QLabel(tr('Click a clip on the timeline to edit it here.'))
        self.empty_info.setWordWrap(True)
        style_widget(self.empty_info, muted=True)
        lay.addWidget(self.empty_info)
        lay.addWidget(_section(tr('Shortcuts')))
        keys = QLabel('Space  –  ' + tr('play / pause') + '\nS  –  ' + tr('split at playhead') +
                      '\nDel  –  ' + tr('delete clip') + '\nCtrl+Z / Ctrl+Shift+Z  –  ' + tr('undo / redo') +
                      '\nCtrl + ' + tr('wheel') + '  –  ' + tr('zoom') + '\n← →  –  ' + tr('step playhead'))
        style_widget(keys, muted=True)
        keys.setWordWrap(True)
        lay.addWidget(keys)
        lay.addWidget(_section(tr('Shift a whole caption track')))
        row = QHBoxLayout()
        self.shift_track = QComboBox()
        self.shift_track.addItem(tr('Captions'), 'cap_tgt')
        self.shift_track.addItem(tr('Source captions'), 'cap_src')
        self.shift_spin = _spin(600)
        self.shift_spin.setRange(-600.0, 600.0)
        self.shift_spin.setValue(0.0)
        self.shift_btn = QPushButton(tr('Apply'))
        self.shift_btn.clicked.connect(self._shift_all)
        row.addWidget(self.shift_track, 1)
        row.addWidget(self.shift_spin)
        row.addWidget(self.shift_btn)
        lay.addLayout(row)
        lay.addStretch(1)
        return w

    def _build_caption(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        self.cap_kind = QLabel('')
        style_widget(self.cap_kind, muted=True)
        lay.addWidget(self.cap_kind)
        lay.addWidget(_section(tr('Text')))
        self.cap_text = QPlainTextEdit()
        self.cap_text.setMinimumHeight(110)
        self.cap_text.textChanged.connect(self._cap_text_changed)
        lay.addWidget(self.cap_text)
        self.cap_cps = QLabel('')
        lay.addWidget(self.cap_cps)
        tip = QLabel(tr('To cut a caption exactly: click in the text where the sentence should break, '
                        'put the playhead at the same moment, then press Split.'))
        tip.setWordWrap(True)
        style_widget(tip, muted=True)
        lay.addWidget(tip)
        lay.addWidget(_section(tr('Timing')))
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        self.cap_start, self.cap_end = _spin(), _spin()
        self.cap_dur = QLabel('')
        style_widget(self.cap_dur, muted=True)
        form.addRow(tr('Start'), self.cap_start)
        form.addRow(tr('End'), self.cap_end)
        form.addRow(tr('Duration'), self.cap_dur)
        lay.addLayout(form)
        self.cap_start.valueChanged.connect(lambda _v: self._cap_time_changed())
        self.cap_end.valueChanged.connect(lambda _v: self._cap_time_changed())
        self.cap_play = QPushButton(tr('Play this clip'))
        self.cap_play.clicked.connect(self._play_current)
        lay.addWidget(self.cap_play)
        self.cap_listen = QPushButton(tr('Hear this caption in the dubbing voice'))
        self.cap_listen.setToolTip(tr('Speaks the text with the voice chosen in the Audio tab, '
                                      'so you can check it before running the dubbing.'))
        self.cap_listen.clicked.connect(lambda: self.listenCaption.emit(self.cap_text.toPlainText()))
        lay.addWidget(self.cap_listen)
        self.cap_redub = QPushButton(tr('Re-dub this line'))
        style_widget(self.cap_redub, accent=True)
        self.cap_redub.setToolTip(tr('Synthesises only this caption and replaces that part of the voice-over.'))
        self.cap_redub.clicked.connect(self.redubLine.emit)
        lay.addWidget(self.cap_redub)
        row = QHBoxLayout()
        for label, act, danger in ((tr('Split'), 'split', False), (tr('Merge next'), 'merge', False),
                                   (tr('Delete'), 'delete', True)):
            b = QPushButton(label)
            if danger:
                style_widget(b, danger=True)
            b.clicked.connect(lambda _c=False, a=act: self.action.emit(a))
            row.addWidget(b)
        lay.addLayout(row)
        lay.addStretch(1)
        return w

    def _build_voice(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(_section(tr('Dubbed line')))
        self.voice_text = QPlainTextEdit()
        self.voice_text.setMinimumHeight(80)
        self.voice_text.setPlaceholderText(tr('Edit the text, then re-dub this line.'))
        lay.addWidget(self.voice_text)
        self.voice_info = QLabel('')
        style_widget(self.voice_info, muted=True)
        self.voice_info.setWordWrap(True)
        lay.addWidget(self.voice_info)
        self.voice_redub = QPushButton(tr('Re-dub this line'))
        style_widget(self.voice_redub, accent=True)
        self.voice_redub.setToolTip(tr('Synthesises only this line and replaces that part of the voice-over.'))
        self.voice_redub.clicked.connect(self.redubLine.emit)
        lay.addWidget(self.voice_redub)
        self.voice_play = QPushButton(tr('Play this line'))
        self.voice_play.setToolTip(tr('Plays only this line: the video and the voice-over stay inside this segment.'))
        self.voice_play.clicked.connect(self._play_current)
        lay.addWidget(self.voice_play)
        tip = QLabel(tr('Only this line is spoken again. The rest of the voice-over stays as it is.'))
        tip.setWordWrap(True)
        style_widget(tip, muted=True)
        lay.addWidget(tip)
        lay.addWidget(_section(tr('Volume')))
        self.voice_vol = QSlider(Qt.Horizontal)
        self.voice_vol.setRange(0, 200)
        self.voice_vol.valueChanged.connect(lambda v: self.trackVolume.emit('voice', v / 100.0))
        self.voice_vol_label = QLabel('100%')
        r = QHBoxLayout()
        r.addWidget(self.voice_vol, 1)
        r.addWidget(self.voice_vol_label)
        lay.addLayout(r)
        self.voice_vol.valueChanged.connect(lambda v: self.voice_vol_label.setText(f'{v}%'))
        b = QPushButton(tr('Edit the caption timing'))
        b.clicked.connect(self._goto_caption)
        lay.addWidget(b)
        lay.addStretch(1)
        return w

    def _build_text(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(_section(tr('Text')))
        self.txt_edit = QPlainTextEdit()
        self.txt_edit.setMinimumHeight(80)
        self.txt_edit.textChanged.connect(self._txt_text_changed)
        lay.addWidget(self.txt_edit)
        self.txt_vertical = QCheckBox(tr('Vertical text'))
        self.txt_vertical.toggled.connect(lambda on: self._txt_data(vertical=on))
        lay.addWidget(self.txt_vertical)
        lay.addWidget(_section(tr('Style')))
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        self.txt_font = QFontComboBox()
        self.txt_font.currentFontChanged.connect(lambda f: self._txt_data(font=f.family()))
        self.txt_size = QDoubleSpinBox()
        self.txt_size.setRange(MIN_SIZE * 100, MAX_SIZE * 100)
        self.txt_size.setSuffix(' %')
        self.txt_size.setDecimals(1)
        self.txt_size.valueChanged.connect(lambda v: self._txt_data(size=v / 100.0))
        self.txt_color = QPushButton()
        self.txt_color.clicked.connect(self._pick_color)
        self.txt_bold = QCheckBox(tr('Bold'))
        self.txt_bold.toggled.connect(lambda on: self._txt_data(bold=on))
        self.txt_outline = QCheckBox(tr('Outline'))
        self.txt_outline.toggled.connect(lambda on: self._txt_data(outline=on))
        form.addRow(tr('Font'), self.txt_font)
        form.addRow(tr('Size'), self.txt_size)
        form.addRow(tr('Color'), self.txt_color)
        lay.addLayout(form)
        r = QHBoxLayout()
        r.addWidget(self.txt_bold)
        r.addWidget(self.txt_outline)
        lay.addLayout(r)
        lay.addWidget(_section(tr('Timing')))
        form2 = QFormLayout()
        form2.setContentsMargins(0, 0, 0, 0)
        self.txt_start, self.txt_end = _spin(), _spin()
        form2.addRow(tr('Start'), self.txt_start)
        form2.addRow(tr('End'), self.txt_end)
        lay.addLayout(form2)
        self.txt_start.valueChanged.connect(lambda _v: self._txt_time_changed())
        self.txt_end.valueChanged.connect(lambda _v: self._txt_time_changed())
        hint = QLabel(tr('Drag the text on the video to move it; drag its corner or use the wheel to resize.'))
        hint.setWordWrap(True)
        style_widget(hint, muted=True)
        lay.addWidget(hint)
        d = QPushButton(tr('Delete'))
        style_widget(d, danger=True)
        d.clicked.connect(lambda: self.action.emit('delete'))
        lay.addWidget(d)
        lay.addStretch(1)
        return w

    def _build_media(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        self.media_name = QLabel('')
        self.media_name.setWordWrap(True)
        lay.addWidget(self.media_name)
        lay.addWidget(_section(tr('Volume')))
        self.media_vol = QSlider(Qt.Horizontal)
        self.media_vol.setRange(0, 200)
        self.media_vol_label = QLabel('100%')
        r = QHBoxLayout()
        r.addWidget(self.media_vol, 1)
        r.addWidget(self.media_vol_label)
        lay.addLayout(r)
        self.media_vol.valueChanged.connect(self._media_volume)
        self.media_mute = QCheckBox(tr('Mute this track'))
        self.media_mute.toggled.connect(self._media_mute)
        lay.addWidget(self.media_mute)
        self.media_note = QLabel('')
        self.media_note.setWordWrap(True)
        style_widget(self.media_note, muted=True)
        lay.addWidget(self.media_note)
        self.media_extract = QPushButton(tr('Extract audio'))
        style_widget(self.media_extract, accent=True)
        self.media_separate = QPushButton(tr('Separate vocals and music'))
        self.media_merge = QPushButton(tr('Put the sound back into the video'))
        for b, name in ((self.media_extract, 'audio_extract'), (self.media_separate, 'audio_separate'),
                        (self.media_merge, 'audio_merge')):
            b.clicked.connect(lambda _=False, n=name: self.audioAction.emit(n))
            lay.addWidget(b)
        lay.addStretch(1)
        return w

    # ------------------------------------------------------------------ state
    def caret_index(self):
        """(clip id, caret index) of the caption text box, or None when it is not the active page."""
        c = self.model.resolve(self.model.selected) if self.model.selected else None
        if c is None or c.track not in ('cap_tgt', 'cap_src'):
            return None
        return c.id, self.cap_text.textCursor().position()

    def _current(self):
        m = self.model
        return m.clip(m.selected) if m.selected else None

    def _on_model_changed(self):
        # keep numbers in sync while dragging on the timeline, but never fight the user's typing
        if self.stack.currentIndex() in (1, 3) and not (self.cap_text.hasFocus() or self.txt_edit.hasFocus()):
            self.refresh()
        elif self.stack.currentIndex() == 2 and not self.voice_text.hasFocus():
            self.refresh()

    def refresh(self):
        c = self._current()
        self._loading = True
        try:
            if c is None:
                self.title.setText(tr('Properties'))
                self.stack.setCurrentIndex(0)
            elif c.track in ('cap_src', 'cap_tgt'):
                self._load_caption(c)
            elif c.track == 'voice':
                self._load_voice(c)
            elif c.track == 'text':
                self._load_text(c)
            else:
                self._load_media(c)
        finally:
            self._loading = False

    def _load_caption(self, c):
        self.title.setText(track_title(c.track))
        self.stack.setCurrentIndex(1)
        self.cap_kind.setText(f'{track_title(c.track)} · #{self.model.tracks[c.track].clips.index(c) + 1}')
        if self.cap_text.toPlainText() != c.text:
            self.cap_text.setPlainText(c.text)
        self.cap_start.setValue(c.start / 1000.0)
        self.cap_end.setValue(c.end / 1000.0)
        self.cap_dur.setText(f'{c.duration / 1000.0:.2f} s')
        self.cap_listen.setVisible(c.track == 'cap_tgt')
        self.cap_redub.setVisible(c.track == 'cap_tgt')
        self._update_cps(c)

    def _update_cps(self, c):
        cps = TimelineModel.chars_per_second(c)
        if cps > HIGH_CPS:
            self.cap_cps.setText(trf('{} characters / second: too fast to read or dub', f'{cps:.0f}'))
            self.cap_cps.setStyleSheet(f'color:{theme.WARN}')
        else:
            self.cap_cps.setText(trf('{} characters / second', f'{cps:.0f}'))
            self.cap_cps.setStyleSheet(f'color:{theme.MUTED}')

    def _load_voice(self, c):
        cap = self.model.resolve(c.id)
        self.title.setText(tr('Voice-over'))
        self.stack.setCurrentIndex(2)
        text = cap.text if cap else ''
        if self.voice_text.toPlainText() != text:
            self.voice_text.setPlainText(text)
        self.voice_info.setText(f'{c.start / 1000:.2f}s – {c.end / 1000:.2f}s')
        v = int(round(self.model.tracks['voice'].volume * 100))
        self.voice_vol.setValue(v)

    def _load_text(self, c):
        self.title.setText(tr('Text'))
        self.stack.setCurrentIndex(3)
        d = c.data
        if self.txt_edit.toPlainText() != c.text:
            self.txt_edit.setPlainText(c.text)
        self.txt_vertical.setChecked(bool(d.get('vertical')))
        self.txt_font.setCurrentFont(QFont(d.get('font', 'Arial')))
        self.txt_size.setValue(float(d.get('size', 0.07)) * 100)
        self._paint_color(d.get('color', '#FFFFFF'))
        self.txt_bold.setChecked(bool(d.get('bold', True)))
        self.txt_outline.setChecked(bool(d.get('outline', True)))
        self.txt_start.setValue(c.start / 1000.0)
        self.txt_end.setValue(c.end / 1000.0)

    def _load_media(self, c):
        t = self.model.tracks[c.track]
        state = self.model.audio_state
        self.title.setText(track_title(c.track))
        self.stack.setCurrentIndex(4)
        self.media_name.setText(f'{track_title(c.track)}\n{c.text}')
        self.media_vol.setValue(int(round(t.volume * 100)))
        self.media_mute.setChecked(t.muted)
        # the video's own sound is only the video's to control while it has not been extracted
        locked = c.track == 'video' and state != 'video'
        self.media_vol.setEnabled(not locked)
        self.media_mute.setEnabled(not locked)
        self.media_note.setText({
            'video': tr('The picture, with its own sound. Extract the sound to work on it separately.')
            if state == 'video' else tr('The picture. Its sound is on its own track below.'),
            'orig': tr('The sound of the video, on its own track. 100% is exactly as it was.'),
            'vocal': tr('The voices of the video, separated from the music.'),
            'music': tr('The music and effects of the video, separated from the voices.'),
            'bgm': tr('Music you added. It is mixed into the final video.'),
        }.get(c.track, ''))
        on_sound = c.track in ('video', 'orig', 'vocal', 'music')
        self.media_extract.setVisible(c.track in ('video', 'orig') and state == 'video')
        self.media_separate.setVisible(on_sound)
        self.media_separate.setText(tr('Separate again') if state == 'separated' else tr('Separate vocals and music'))
        self.media_merge.setVisible(c.track in ('video', 'orig', 'vocal', 'music') and state != 'video')

    # ------------------------------------------------------------------ edits
    def _cap_text_changed(self):
        if self._loading:
            return
        c = self._current()
        if not c or c.track not in ('cap_src', 'cap_tgt'):
            return
        self._burst.touch()
        self.model.set_text(c.id, self.cap_text.toPlainText())
        self._update_cps(c)

    def _cap_time_changed(self):
        if self._loading:
            return
        c = self._current()
        if not c:
            return
        s, e = int(round(self.cap_start.value() * 1000)), int(round(self.cap_end.value() * 1000))
        self._burst.touch()
        if not self.model.set_range(c.id, s, max(e, s + MIN_CLIP_MS)):
            self.refresh()

    def _txt_text_changed(self):
        if self._loading:
            return
        c = self._current()
        if c and c.track == 'text':
            self._burst.touch()
            self.model.set_text(c.id, self.txt_edit.toPlainText())

    def _txt_data(self, **kw):
        if self._loading:
            return
        c = self._current()
        if c and c.track == 'text':
            self._burst.touch()
            self.model.set_data(c.id, **kw)

    def _txt_time_changed(self):
        if self._loading:
            return
        c = self._current()
        if c and c.track == 'text':
            s, e = int(round(self.txt_start.value() * 1000)), int(round(self.txt_end.value() * 1000))
            self._burst.touch()
            if not self.model.set_range(c.id, s, max(e, s + MIN_CLIP_MS)):
                self.refresh()

    def _paint_color(self, color: str):
        col = QColor(color)
        fg = '#000000' if col.lightness() > 140 else '#ffffff'
        self.txt_color.setText(col.name().upper())
        self.txt_color.setStyleSheet(f'background-color:{col.name()}; color:{fg}; border:1px solid {theme.BORDER}')

    def _pick_color(self):
        c = self._current()
        if not c:
            return
        col = QColorDialog.getColor(QColor(c.data.get('color', '#FFFFFF')), self)
        if col.isValid():
            self._paint_color(col.name())
            self._txt_data(color=col.name().upper())

    def _play_current(self):
        c = self._current()
        if c:
            self.playRange.emit(c.start, c.end)

    def _goto_caption(self):
        c = self._current()
        cap = self.model.resolve(c.id) if c else None
        if cap:
            self.gotoCaption.emit(cap.id)

    def _media_volume(self, v: int):
        c = self._current()
        self.media_vol_label.setText(f'{v}%')
        if self._loading or not c:
            return
        self.model.tracks[c.track].volume = v / 100.0
        self.trackVolume.emit(c.track, v / 100.0)

    def _media_mute(self, on: bool):
        c = self._current()
        if self._loading or not c:
            return
        self.model.tracks[c.track].muted = on
        self.trackVolume.emit(c.track, self.model.tracks[c.track].volume)

    def _shift_all(self):
        kind = self.shift_track.currentData()
        delta = int(round(self.shift_spin.value() * 1000))
        if not delta:
            return
        self.model.checkpoint()
        if not self.model.shift_all(kind, delta):
            self.model.drop_checkpoint_if_unchanged()
        self.shift_spin.setValue(0.0)

    def set_info(self, text: str):
        self.empty_info.setText(text)
