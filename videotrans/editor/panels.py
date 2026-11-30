"""Left-hand tool panels. Every control here is an *existing* widget of the main window
(same attribute, same signals), only re-arranged, so the pipeline code keeps working.
"""
from typing import Dict, List

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QComboBox, QLineEdit, QCheckBox, QColorDialog, QFrame, QSlider, QSpinBox, QGridLayout, QHBoxLayout, QLabel, QLayout, QListWidget, QListWidgetItem,
                               QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from videotrans.configure.config import tr
from videotrans.editor.theme import style_widget

UNLIMITED = 16777215


def section(text: str) -> QLabel:
    lb = QLabel(text.upper())
    style_widget(lb, section=True)
    return lb


def muted(text: str, wrap: bool = True) -> QLabel:
    lb = QLabel(text)
    lb.setWordWrap(wrap)
    style_widget(lb, muted=True)
    return lb


def as_field_label(w):
    """Legacy 'labels' that are push-buttons (language, role, proxy) become quiet captions."""
    if isinstance(w, QPushButton):
        w.setStyleSheet('')
        w.setFlat(True)
        style_widget(w, flabel=True)
        w.setCursor(Qt.ArrowCursor)
    elif isinstance(w, QLabel):
        w.setStyleSheet('')
        style_widget(w, muted=True)
    return w


def relax(*widgets):
    """Drop the fixed widths the old wide form used."""
    for w in widgets:
        w.setMinimumWidth(0)
        w.setMaximumWidth(UNLIMITED)
        w.setSizePolicy(QSizePolicy.Expanding, w.sizePolicy().verticalPolicy())


def field(caption, widget, *more) -> QVBoxLayout:
    """Caption above a control (or a row of controls), the way CapCut stacks properties."""
    col = QVBoxLayout()
    col.setSpacing(3)
    col.setContentsMargins(0, 2, 0, 4)
    if caption is not None:
        col.addWidget(as_field_label(caption) if not isinstance(caption, str) else muted(caption, False))
    if more:
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(widget, 1)
        for w in more:
            row.addWidget(w)
        col.addLayout(row)
    else:
        col.addWidget(widget)
    return col


def trio(items: List[tuple]) -> QGridLayout:
    """[(caption_widget, control), ...] side by side, captions above."""
    g = QGridLayout()
    g.setHorizontalSpacing(8)
    g.setVerticalSpacing(3)
    for i, (cap, ctl) in enumerate(items):
        g.addWidget(as_field_label(cap) if not isinstance(cap, str) else muted(cap, False), 0, i)
        g.addWidget(ctl, 1, i)
        g.setColumnStretch(i, 1)
    return g


class _PanelBody(QWidget):
    """The scrolled content. It never asks the panel to be wider than the column it lives in:
    a long combo item or line edit shrinks (or is elided) instead of pushing the right edge of
    every label and button out of view."""

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        return QSize(0, hint.height())


class SidePanel(QWidget):
    """Title + scrollable body."""

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setObjectName('SidePanelPage')
        self.title = QLabel(title)
        self.title.setObjectName('PanelTitle')
        self.body = QVBoxLayout()
        self.body.setContentsMargins(14, 0, 14, 16)
        self.body.setSpacing(4)
        holder = _PanelBody()
        holder.setObjectName('PanelBody')
        holder.setLayout(self.body)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setWidget(holder)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.title)
        lay.addWidget(self.scroll, 1)

    def add(self, item):
        if isinstance(item, QLayout):
            self.body.addLayout(item)
        else:
            self.body.addWidget(item)

    def done(self):
        self.body.addStretch(1)
        self._make_shrinkable()

    def showEvent(self, event):
        super().showEvent(event)
        self._make_shrinkable()        # the main window fills its combo boxes after the panels are built

    def _make_shrinkable(self):
        for combo in self.scroll.widget().findChildren(QComboBox):
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(6)
            combo.setMinimumWidth(0)


# --------------------------------------------------------------------------- panels
class MediaPanel(SidePanel):
    """Imported videos + subtitle import + task progress."""

    def __init__(self, ui, parent=None):
        super().__init__(tr('Media'), parent)
        for b in (ui.btn_get_video,):
            b.setMinimumSize(0, 34)
        style_widget(ui.btn_get_video, accent=True)
        ui.btn_get_video.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        row = QHBoxLayout()
        row.addWidget(ui.btn_get_video, 1)
        row.addWidget(ui.select_file_type)
        self.add(row)
        self.pool = QListWidget()
        self.pool.setIconSize(QSize(64, 36))
        self.pool.setMinimumHeight(120)
        self.pool.setToolTip(tr('Double-click a video to open it in the editor'))
        self.add(self.pool)
        self.pool_hint = muted(tr('Drop video or audio files anywhere in this window to import them.'))
        self.add(self.pool_hint)
        self.open_video_folder_btn = QPushButton(tr('Open video folder'))
        self.open_video_folder_btn.setToolTip(tr('Opens the folder that contains the video currently open in the editor.'))
        self.open_results_folder_btn = QPushButton(tr('Open results folder'))
        self.open_results_folder_btn.setToolTip(tr('Opens the output folder of this video (captions, voice-over, stems).'))
        row_fold = QHBoxLayout()
        row_fold.addWidget(self.open_video_folder_btn, 1)
        row_fold.addWidget(self.open_results_folder_btn, 1)
        self.add(row_fold)
        self.batch = None  # created by the controller
        self.batch_slot = QVBoxLayout()
        self.add(self.batch_slot)

        self.add(section(tr('Subtitles')))
        self.add(muted(tr('To replace the translated captions of the open video, use Captions → '
                          '"Replace translated SRT...".')))

        self.add(section(tr('Progress')))
        ui.scroll_area.setStyleSheet('')
        ui.scroll_area.setMinimumHeight(150)
        ui.scroll_area.setFrameShape(QFrame.NoFrame)
        self.add(ui.scroll_area)
        self.done()


class CaptionsPanel(SidePanel):
    copyForAI = Signal()
    pasteFromAI = Signal()
    revertAI = Signal()
    fusionLineActivated = Signal(int)      # start ms of the chosen line
    runRecognize = Signal()
    runOcr = Signal()
    runTranslate = Signal()
    replaceTargetSrt = Signal()            # pick an SRT file and replace the translated captions
    copySourceForAI = Signal()
    pasteSourceFromAI = Signal()
    copyReferencePrompt = Signal()
    pasteReference = Signal()

    def __init__(self, ui, parent=None):
        super().__init__(tr('Captions'), parent)
        relax(ui.recogn_type, ui.model_name, ui.translate_type, ui.source_language, ui.target_language,
              ui.narration_mode, ui.proxy)
        self.add(section(tr('Speech recognition')))
        self.add(field(ui.reglabel, ui.recogn_type))
        self.add(field(ui.model_name_help, ui.model_name))
        self.add(ui.rephrase)
        self.add(ui.recogn2pass)
        self.add(ui.remove_noise)
        self.add(field(tr('Punctuation'), ui.fix_punc))
        self.add(field(None, ui.enable_diariz, ui.nums_diariz))
        self.add(ui.enable_cuda)
        self.run_recognize_btn = QPushButton(tr('Recognize speech'))
        style_widget(self.run_recognize_btn, accent=True)
        self.run_recognize_btn.clicked.connect(self.runRecognize)
        self.add(self.run_recognize_btn)
        self.add(muted(tr('Runs only this step. The result appears on the "Source captions" track of the timeline.')))

        self.add(section(tr('Reference captions (Gemini)')))
        self.add(muted(tr('Most accurate words: give Gemini the video and this prompt, paste its text back. '
                          'The words come from Gemini, the timing from the recognised speech.')))
        self.ref_copy_btn = QPushButton(tr('Copy prompt for Gemini'))
        self.ref_paste_btn = QPushButton(tr('Paste Gemini text'))
        style_widget(self.ref_paste_btn, accent=True)
        self.ref_copy_btn.clicked.connect(self.copyReferencePrompt)
        self.ref_paste_btn.clicked.connect(self.pasteReference)
        row_ref = QHBoxLayout()
        row_ref.addWidget(self.ref_copy_btn)
        row_ref.addWidget(self.ref_paste_btn)
        self.add(row_ref)

        self.add(section(tr('On-screen caption check')))
        self.run_ocr_btn = QPushButton(tr('Check with on-screen captions'))
        style_widget(self.run_ocr_btn, accent=True)
        self.run_ocr_btn.clicked.connect(self.runOcr)
        self.add(self.run_ocr_btn)
        self.add(muted(tr('Reads the hard subtitles of the video (macOS, on device) and lets the AI decide, line by line, '
                          'whether speech recognition or the on-screen text is right. Run it after "Recognize speech".')))
        self.ocr_check = QCheckBox(tr('Also run it after recognition'))
        self.ocr_check.setToolTip(tr('Runs the on-screen caption check automatically right after "Recognize speech".'))
        self.add(self.ocr_check)
        self.ocr_judge = QCheckBox(tr('Auto re-check with a stronger AI'))
        self.ocr_judge.setToolTip(tr('Asks a stronger model through OpenRouter about the doubtful lines. '
                                     'Optional. Confident answers are applied; others are only suggested. '
                                     'It also deletes leftover scraps of a cut word (one or two characters already written in the next line). '
                                     'Or use the copy / paste buttons below to verify with Gemini yourself.'))
        self.add(self.ocr_judge)
        self.ocr_judge_model = QLineEdit()
        self.ocr_judge_model.setPlaceholderText('~anthropic/claude-opus-latest')
        self.add(field(tr('Model'), self.ocr_judge_model))
        self.ocr_note = muted('')
        self.ocr_note.hide()
        self.add(self.ocr_note)
        self.ocr_list = QListWidget()
        self.ocr_list.setMinimumHeight(140)
        self.ocr_list.setWordWrap(True)
        self.ocr_list.itemActivated.connect(lambda it: self.fusionLineActivated.emit(int(it.data(Qt.UserRole))))
        self.ocr_list.itemClicked.connect(lambda it: self.fusionLineActivated.emit(int(it.data(Qt.UserRole))))
        self.ocr_list.hide()
        self.add(self.ocr_list)
        self.add(muted(tr('Verify the doubtful lines with Gemini / ChatGPT: copy a ready prompt (the whole script as '
                          'context, the doubtful lines with what was heard and what was seen), paste the answer back.')))
        self.ocr_copy_btn = QPushButton(tr('Copy doubtful lines'))
        self.ocr_paste_btn = QPushButton(tr('Paste AI answer'))
        self.ocr_copy_btn.clicked.connect(self.copySourceForAI)
        self.ocr_paste_btn.clicked.connect(self.pasteSourceFromAI)
        row_ocr = QHBoxLayout()
        row_ocr.addWidget(self.ocr_copy_btn)
        row_ocr.addWidget(self.ocr_paste_btn)
        self.add(row_ocr)

        self.add(section(tr('Translation')))
        self.add(field(ui.label_9, ui.translate_type))
        self.add(trio([(ui.label_2, ui.source_language), (ui.label_3, ui.target_language)]))
        self.add(ui.aisendsrt)
        self.add(field(None, ui.narration_mode))
        self.add(ui.glossary)
        self.run_translate_btn = QPushButton(tr('Translate captions'))
        style_widget(self.run_translate_btn, accent=True)
        self.run_translate_btn.clicked.connect(self.runTranslate)
        self.add(self.run_translate_btn)
        self.add(muted(tr('Runs only this step. The result appears on the "Captions" track of the timeline.')))
        self.replace_tgt_btn = QPushButton(tr('Replace translated SRT...'))
        style_widget(self.replace_tgt_btn, accent=True)
        self.replace_tgt_btn.setToolTip(tr('Choose an .srt file to replace the translated captions of this video '
                                           '(saved as the target-language file next to the results).'))
        self.replace_tgt_btn.clicked.connect(self.replaceTargetSrt)
        self.add(self.replace_tgt_btn)
        self.add(muted(tr('Picks any .srt and installs it as the Vietnamese / target captions on the timeline.')))

        self.add(section(tr('Verify translation with AI')))
        self.add(muted(tr('1. Copy the captions (with the project glossary) and paste them into Gemini or ChatGPT.  '
                          '2. Copy the AI answer.  3. Paste it back here: only the text changes, never the timing.')))
        self.ai_copy_btn = QPushButton(tr('Copy for AI review'))
        style_widget(self.ai_copy_btn, accent=True)
        self.ai_paste_btn = QPushButton(tr('Paste AI result'))
        self.ai_revert_btn = QPushButton(tr('Undo AI changes'))
        self.ai_revert_btn.setEnabled(False)
        self.ai_copy_btn.clicked.connect(self.copyForAI)
        self.ai_paste_btn.clicked.connect(self.pasteFromAI)
        self.ai_revert_btn.clicked.connect(self.revertAI)
        self.add(self.ai_copy_btn)
        row2 = QHBoxLayout()
        row2.addWidget(self.ai_paste_btn)
        row2.addWidget(self.ai_revert_btn)
        self.add(row2)

        self.add(section(tr('Proxy')))
        self.add(field(ui.label, ui.proxy))

        self.add(section(tr('Live transcript')))
        ui.subtitle_area.setMinimumHeight(140)
        ui.subtitle_area.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.add(ui.subtitle_area)
        self.done()


class _MixRow(QWidget):
    """One line of the mixer: mute, name, volume slider, percentage (like CapCut's volume slider)."""
    volumeChanged = Signal(str, float)
    muteToggled = Signal(str, bool)

    def __init__(self, kind: str, title: str, parent=None):
        super().__init__(parent)
        from videotrans.editor import theme
        from videotrans.editor.icons import icon
        self.kind = kind
        self._icons = (icon('volume', theme.MUTED, size=18), icon('mute', '#ff7b86', size=18))
        self.mute = QPushButton()
        self.mute.setCheckable(True)
        self.mute.setFlat(True)
        self.mute.setFixedSize(26, 26)
        self.mute.setCursor(Qt.PointingHandCursor)
        self.mute.setToolTip(tr('Mute / unmute this sound'))
        self.mute.setIcon(self._icons[0])
        self.name = QLabel(title)
        self.name.setMinimumWidth(0)
        self.name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 200)
        self.slider.setValue(100)
        self.slider.setToolTip(tr('100% = exactly as the original. Drag to make it louder or quieter.'))
        self.pct = QLabel('100%')
        self.pct.setFixedWidth(40)
        self.pct.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        style_widget(self.pct, muted=True)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(4)
        top.addWidget(self.mute)
        top.addWidget(self.name, 1)
        top.addWidget(self.pct)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 4)
        lay.setSpacing(0)
        lay.addLayout(top)
        lay.addWidget(self.slider)
        self.slider.valueChanged.connect(self._moved)
        self.mute.toggled.connect(self._muted)

    def _moved(self, v: int):
        self.pct.setText(f'{v}%')
        self.volumeChanged.emit(self.kind, v / 100.0)

    def _muted(self, on: bool):
        self.mute.setIcon(self._icons[1 if on else 0])
        self.slider.setEnabled(not on)
        self.muteToggled.emit(self.kind, on)

    def show_state(self, volume: float, muted: bool, locked: bool = False):
        """Show values without telling anyone (the model is already right)."""
        for w in (self.slider, self.mute):
            w.blockSignals(True)
        self.slider.setValue(int(round(volume * 100)))
        self.pct.setText(f'{self.slider.value()}%')
        self.mute.setChecked(muted)
        self.mute.setIcon(self._icons[1 if muted else 0])
        self.slider.setEnabled(not muted and not locked)
        self.mute.setEnabled(not locked)
        for w in (self.slider, self.mute):
            w.blockSignals(False)


class AudioPanel(SidePanel):
    """Sound, the CapCut way: the video starts with its own sound; "Extract audio" gives it a track."""
    runVoice = Signal()
    extractAudio = Signal()
    mergeAudio = Signal()
    separateAudio = Signal()
    addMusic = Signal()
    removeMusic = Signal()
    musicLoopChanged = Signal(bool)
    volumeChanged = Signal(str, float)      # kind, 0..2
    muteToggled = Signal(str, bool)

    MIX_ROWS = (('video', 'Video sound'), ('orig', 'Original audio'), ('vocal', 'Vocals'), ('music', 'Music'),
                ('bgm', 'Added music'), ('voice', 'Voice-over'))

    def __init__(self, ui, parent=None):
        super().__init__(tr('Audio'), parent)
        relax(ui.tts_type, ui.voice_role, ui.subtitle_type)

        # ---- the sound of the video
        self.add(section(tr('Sound of the video')))
        self.sound_info = muted('')
        self.add(self.sound_info)
        self.extract_btn = QPushButton(tr('Extract audio'))
        style_widget(self.extract_btn, accent=True)
        self.extract_btn.setToolTip(tr('Gives the sound of the video its own track on the timeline. '
                                       'The volume stays the same; the video itself becomes silent.'))
        self.separate_btn = QPushButton(tr('Separate vocals and music'))
        self.separate_btn.setToolTip(tr('Splits the sound into the voices and the music with AI, each on its own track. '
                                        'Uses the UVR model from Advanced settings. Run again to replace an old result.'))
        self.merge_btn = QPushButton(tr('Put the sound back into the video'))
        self.merge_btn.setFlat(True)
        self.extract_btn.clicked.connect(self.extractAudio)
        self.separate_btn.clicked.connect(self.separateAudio)
        self.merge_btn.clicked.connect(self.mergeAudio)
        self.add(self.extract_btn)
        self.add(self.separate_btn)
        self.add(self.merge_btn)

        # ---- volumes of everything that exists on the timeline
        self.add(section(tr('Volume')))
        self.mix_note = muted(tr('Everything starts at 100%, exactly as in the video. Only what you drag changes. '
                                 'Preview stops at 100%; above that is used when you export.'))
        self.add(self.mix_note)
        self.mix_rows: Dict[str, _MixRow] = {}
        for kind, title in self.MIX_ROWS:
            r = _MixRow(kind, tr(title))
            r.volumeChanged.connect(self.volumeChanged)
            r.muteToggled.connect(self.muteToggled)
            self.mix_rows[kind] = r
            self.add(r)

        # ---- music added by the user
        self.add(section(tr('Music')))
        self.music_name = muted(tr('No music added.'))
        self.add(self.music_name)
        self.add_music_btn = QPushButton(tr('Add music...'))
        self.remove_music_btn = QPushButton(tr('Remove'))
        self.add_music_btn.clicked.connect(self.addMusic)
        self.remove_music_btn.clicked.connect(self.removeMusic)
        row_m = QHBoxLayout()
        row_m.addWidget(self.add_music_btn, 1)
        row_m.addWidget(self.remove_music_btn)
        self.add(row_m)
        self.music_loop = QCheckBox(tr('Repeat the music until the video ends'))
        self.music_loop.toggled.connect(self.musicLoopChanged)
        self.add(self.music_loop)

        # ---- voice-over
        self.add(section(tr('Voice-over')))
        self.add(field(ui.tts_text, ui.tts_type))
        self.add(field(ui.label_4, ui.voice_role))
        ui.listen_btn.setStyleSheet('')
        self.add(ui.listen_btn)
        relax(ui.voice_rate, ui.volume_rate, ui.pitch_rate)
        self.add(trio([(ui.label_6, ui.voice_rate), (ui.volume_label, ui.volume_rate),
                       (ui.pitch_label, ui.pitch_rate)]))
        self.run_voice_btn = QPushButton(tr('Generate voice-over'))
        style_widget(self.run_voice_btn, accent=True)
        self.run_voice_btn.clicked.connect(self.runVoice)
        self.add(self.run_voice_btn)
        self.add(muted(tr('Speaks the translated captions and fits them to the picture. '
                          'The result appears on the "Voice-over" track of the timeline.')))

        self.add(section(tr('Timing')))
        ui.align_btn.setStyleSheet('')
        self.add(ui.voice_autorate)
        self.add(ui.video_autorate)
        self.add(ui.remove_silent_mid)
        self.add(ui.align_sub_audio)
        self.done()

    # ------------------------------------------------------------------ state
    SOUND_TEXT = {
        'video': 'The sound is still part of the video. Extract it to work on it on its own track.',
        'extracted': 'The sound is on its own track and the video itself is silent.',
        'separated': 'The vocals and the music are on their own tracks.',
    }

    def sync(self, model, has_audio: bool, voice_ready: bool, music_name: str, music_loop: bool):
        """Show the model: which rows exist, their volume, which buttons make sense."""
        state = model.audio_state
        self.sound_info.setText(tr(self.SOUND_TEXT[state]) if has_audio else tr('This video has no sound.'))
        # extract first, then (optionally) separate; "put back" undoes either; "Separate again" replaces stems
        self.extract_btn.setVisible(state == 'video')
        self.separate_btn.setVisible(has_audio)
        self.separate_btn.setText(tr('Separate again') if state == 'separated' else tr('Separate vocals and music'))
        self.merge_btn.setVisible(state != 'video')
        self.extract_btn.setEnabled(has_audio)
        self.separate_btn.setEnabled(has_audio)
        present = {
            'video': has_audio and state == 'video',
            'orig': state == 'extracted',
            'vocal': state == 'separated',
            'music': state == 'separated',
            'bgm': bool(model.tracks['bgm'].clips),
            'voice': voice_ready,
        }
        for kind, row in self.mix_rows.items():
            row.setVisible(present[kind])
            t = model.tracks[kind]
            row.show_state(t.volume, t.muted)
        self.mix_note.setVisible(any(present.values()))
        self.music_name.setText(music_name or tr('No music added.'))
        self.remove_music_btn.setEnabled(bool(music_name))
        self.music_loop.blockSignals(True)
        self.music_loop.setChecked(music_loop)
        self.music_loop.blockSignals(False)


class TextPanel(SidePanel):
    addTextClicked = Signal()
    openQuickText = Signal()
    captionBoxChanged = Signal(bool, str, float, int)    # enabled, colour, opacity 0..1, padding
    resetCaptionPosition = Signal()

    def __init__(self, ui, parent=None):
        super().__init__(tr('Text'), parent)
        self.add(section(tr('Subtitles on the video')))
        self.add(field(tr('Subtitle type'), ui.subtitle_type))
        relax(ui.output_srt)
        self.add(muted(tr('Subtitle style is edited in the dialog below.')))
        self.add(ui.set_ass)

        self.add(muted(tr('Drag the subtitle on the video to move all subtitles at once.')))
        reset_pos = QPushButton(tr('Reset subtitle position'))
        reset_pos.clicked.connect(self.resetCaptionPosition)
        self.add(reset_pos)

        self.add(section(tr('Subtitle background')))
        self.box_check = QCheckBox(tr('Solid box behind the subtitles'))
        self.box_check.setToolTip(tr('Covers the old burned-in subtitles under the new ones. '
                                     'Used when subtitles are burned into the video.'))
        self.add(self.box_check)
        self.box_opacity = QSlider(Qt.Horizontal)
        self.box_opacity.setRange(10, 100)
        self.box_opacity.setValue(80)
        self.box_opacity_label = muted('80%', False)
        self.box_pad = QSpinBox()
        self.box_pad.setRange(1, 30)
        self.box_pad.setValue(5)
        self.box_color_btn = QPushButton('#000000')
        self._box_color = '#000000'
        self._paint_box_color()
        row = QHBoxLayout()
        row.addWidget(self.box_opacity, 1)
        row.addWidget(self.box_opacity_label)
        self.add(muted(tr('Opacity'), False))
        self.add(row)
        self.add(trio([(tr('Padding'), self.box_pad), (tr('Colour'), self.box_color_btn)]))
        self.add(muted(tr('100% hides the old text completely; lower values let the video show through.')))
        for sig in (self.box_check.toggled, self.box_opacity.valueChanged, self.box_pad.valueChanged):
            sig.connect(self._emit_box)
        self.box_opacity.valueChanged.connect(lambda v: self.box_opacity_label.setText(f'{v}%'))
        self.box_color_btn.clicked.connect(self._pick_box_color)

        self.add(section(tr('Free text')))
        self.add_text_btn = QPushButton(tr('Add text at playhead'))
        style_widget(self.add_text_btn, accent=True)
        self.add_text_btn.clicked.connect(self.addTextClicked)
        self.add(self.add_text_btn)
        self.add(muted(tr('Horizontal or vertical text with its own start and end time. '
                          'Select it on the timeline to edit, drag it on the video to move it.')))
        quick = QPushButton(tr('Open the Quick text tool'))
        quick.clicked.connect(self.openQuickText)
        self.add(quick)

        self.add(section(tr('Channel name')))
        relax(ui.channel_name)
        self.add(ui.floating_channel)
        self.add(field(None, ui.channel_name))
        self.done()

    # -- subtitle background ------------------------------------------------
    def _paint_box_color(self):
        self.box_color_btn.setText(self._box_color.upper())
        self.box_color_btn.setStyleSheet(
            f'background-color:{self._box_color}; color:{_text_color_for(self._box_color)};')

    def _pick_box_color(self):
        col = QColorDialog.getColor(QColor(self._box_color), self)
        if col.isValid():
            self._box_color = col.name().upper()
            self._paint_box_color()
            self._emit_box()

    def _emit_box(self, *_a):
        self.captionBoxChanged.emit(self.box_check.isChecked(), self._box_color,
                                    self.box_opacity.value() / 100.0, self.box_pad.value())

    def set_box(self, box: dict):
        """Show the stored style without re-emitting changes."""
        widgets = (self.box_check, self.box_opacity, self.box_pad)
        for w in widgets:
            w.blockSignals(True)
        self.box_check.setChecked(bool(box.get('enabled')))
        self.box_opacity.setValue(int(round(float(box.get('opacity', 0.8)) * 100)))
        self.box_opacity_label.setText(f'{self.box_opacity.value()}%')
        self.box_pad.setValue(int(box.get('padding', 5)))
        self._box_color = str(box.get('color', '#000000')).upper()
        self._paint_box_color()
        for w in widgets:
            w.blockSignals(False)


def _text_color_for(hex_color: str) -> str:
    c = QColor(hex_color)
    return '#000000' if (c.red() * 299 + c.green() * 587 + c.blue() * 114) / 1000 > 140 else '#ffffff'


class EffectsPanel(SidePanel):
    def __init__(self, ui, parent=None):
        super().__init__(tr('Effects'), parent)
        self.add(section(tr('Cover source subtitles')))
        self.add(ui.cover_source_hardsub)
        relax(ui.cover_hardsub_pos_btn)
        self.add(ui.cover_hardsub_pos_btn)
        self.add(muted(tr('Blurs the old burned-in subtitles before the new ones are drawn.')))

        self.add(section(tr('Logo / watermark')))
        relax(ui.logo_path, ui.logo_size, ui.logo_margin, ui.logo_pos)
        self.add(ui.embed_logo)
        self.add(field(None, ui.logo_path, ui.logobtn))
        self.add(field(tr('Position'), ui.logo_pos))
        self.add(trio([(tr('Size'), ui.logo_size), (tr('Margin'), ui.logo_margin)]))
        self.done()


class ToolsPanel(SidePanel):
    """One card per standalone tool (they used to live in menus)."""

    def __init__(self, ui, tools: List[tuple], parent=None):
        super().__init__(tr('Tools'), parent)
        grid = QGridLayout()
        grid.setSpacing(8)
        for i, (key, title) in enumerate(tools):
            action = getattr(ui, key, None)
            if action is None:
                continue
            b = QPushButton(title)
            b.setMinimumHeight(54)
            b.setToolTip(title)
            b.setStyleSheet('text-align:left; padding:8px 10px;')
            b.clicked.connect(lambda _c=False, a=action: a.trigger())
            grid.addWidget(b, i // 2, i % 2)
            grid.setColumnStretch(i % 2, 1)
        self.add(grid)
        self.done()
