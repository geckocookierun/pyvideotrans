"""Settings (all API / model configuration in one searchable place) and Export dialogs."""
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QPlainTextEdit, QCheckBox, QComboBox, QDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QPushButton, QVBoxLayout)

from videotrans.configure.config import tr
from videotrans.editor.theme import style_widget
from videotrans.ui.menu_list import MENU_CFG_HELP, MENU_CFG_STT, MENU_CFG_TOOLS, MENU_CFG_TRANS, MENU_CFG_TTS

CATEGORIES = [
    ('trans', 'Translation services', MENU_CFG_TRANS),
    ('tts', 'Voice-over (TTS) services', MENU_CFG_TTS),
    ('stt', 'Speech recognition services', MENU_CFG_STT),
    ('help', 'Help & about', MENU_CFG_HELP),
]


def settings_entries():
    """[(category_key, category_title, key, title)] for every configurable service."""
    out = []
    for ck, ct, items in CATEGORIES:
        for key, title, _inst in items:
            out.append((ck, ct, key, title))
    return out


def filter_entries(entries, query: str, category: str = ''):
    q = (query or '').strip().lower()
    res = []
    for ck, ct, key, title in entries:
        if q:
            if q in title.lower() or q in key.lower():
                res.append((ck, ct, key, title))
        elif not category or ck == category:
            res.append((ck, ct, key, title))
    return res


class SettingsDialog(QDialog):
    """One list of every service dialog, searchable. Each entry triggers the existing config window."""

    def __init__(self, ui, parent=None):
        super().__init__(parent)
        self.setObjectName('EditorDialog')
        self.ui = ui
        self.setWindowTitle(tr('Settings'))
        self.resize(560, 620)
        self.entries = settings_entries()

        self.search = QLineEdit()
        self.search.setPlaceholderText(tr('Search a service, e.g. gemini, openai, whisper...'))
        self.search.setClearButtonEnabled(True)
        self.cats = QListWidget()
        self.cats.setMaximumWidth(190)
        self.cats.addItem(QListWidgetItem(tr('All services')))
        self.cats.item(0).setData(Qt.UserRole, '')
        for ck, ct, _items in CATEGORIES:
            it = QListWidgetItem(tr(ct))
            it.setData(Qt.UserRole, ck)
            self.cats.addItem(it)
        self.cats.setCurrentRow(0)
        self.list = QListWidget()
        self.list.setAlternatingRowColors(False)

        row = QHBoxLayout()
        row.addWidget(self.cats)
        row.addWidget(self.list, 1)
        bottom = QHBoxLayout()
        self.options_btn = QPushButton(tr('General options...'))
        self.options_btn.clicked.connect(lambda: self._trigger('setini'))
        close = QPushButton(tr('Close'))
        close.clicked.connect(self.accept)
        bottom.addWidget(self.options_btn)
        bottom.addStretch(1)
        bottom.addWidget(close)
        lay = QVBoxLayout(self)
        lay.addWidget(self.search)
        lay.addLayout(row, 1)
        lay.addWidget(QLabel(tr('Double-click a service to open its settings.')))
        lay.itemAt(lay.count() - 1).widget().setProperty('muted', 'true')
        lay.addLayout(bottom)

        self.search.textChanged.connect(self.refill)
        self.cats.currentRowChanged.connect(lambda _r: self.refill())
        self.list.itemActivated.connect(self._open_item)
        self.list.itemDoubleClicked.connect(self._open_item)
        self.refill()

    def current_category(self) -> str:
        it = self.cats.currentItem()
        return it.data(Qt.UserRole) if it else ''

    def refill(self, *_a):
        self.list.clear()
        searching = bool(self.search.text().strip())
        for ck, ct, key, title in filter_entries(self.entries, self.search.text(), self.current_category()):
            label = title if not (searching or not self.current_category()) else f'{title}    ·    {tr(ct)}'
            it = QListWidgetItem(label)
            it.setData(Qt.UserRole, key)
            self.list.addItem(it)
        if self.list.count():
            self.list.setCurrentRow(0)

    def _open_item(self, item):
        self._trigger(item.data(Qt.UserRole))

    def _trigger(self, key: str):
        action = getattr(self.ui, key, None)
        if action is not None:
            action.trigger()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and self.list.currentItem():
            self._open_item(self.list.currentItem())
            return
        super().keyPressEvent(e)


class ExportDialog(QDialog):
    """CapCut-style export: everything on the timeline is gathered into one video (and optionally sound / SRT)."""

    def __init__(self, ui, parent=None):
        super().__init__(parent)
        self.setObjectName('EditorDialog')
        self.setWindowTitle(tr('Export'))
        self.resize(560, 640)
        self.ui = ui
        for w in (ui.btn_save_dir, ui.output_dir):
            w.setStyleSheet('')
        ui.btn_save_dir.setMinimumHeight(32)
        ui.output_dir.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        style_widget(ui.output_dir, muted=True)

        self.name = QLineEdit()
        self.summary = QLabel('')
        self.summary.setWordWrap(True)
        style_widget(self.summary, muted=True)

        self.video_check = QCheckBox(tr('Video'))
        self.video_check.setChecked(True)
        self.resolution = QComboBox()
        for key, label in (('source', tr('Same as the video')), ('2160p', '2160p (4K)'), ('1440p', '1440p'),
                           ('1080p', '1080p'), ('720p', '720p'), ('480p', '480p')):
            self.resolution.addItem(label, key)
        self.fps = QComboBox()
        self.fps.addItem(tr('Same as the video'), 0)
        for v in (24, 25, 30, 50, 60):
            self.fps.addItem(f'{v} fps', v)
        self.quality = QComboBox()
        for key, label in (('recommended', tr('Recommended')), ('high', tr('Higher quality (bigger file)')),
                           ('small', tr('Smaller file'))):
            self.quality.addItem(label, key)
        self.format = QComboBox()
        for v in ('mp4', 'mov'):
            self.format.addItem(v, v)
        self.captions = QComboBox()
        self._fill_captions()
        self.burn_text = QCheckBox(tr('Burn the Text-track overlays into the video'))
        self.burn_text.setChecked(True)

        self.audio_check = QCheckBox(tr('Audio'))
        self.audio_format = QComboBox()
        for v in ('m4a', 'mp3', 'wav'):
            self.audio_format.addItem(v, v)
        self.srt_check = QCheckBox(tr('Captions file (SRT)'))
        self.srt_source = QCheckBox(tr('Original'))
        self.srt_target = QCheckBox(tr('Translated'))
        self.srt_target.setChecked(True)

        self.open_btn = QPushButton(tr('Open output folder'))
        cancel = QPushButton(tr('Cancel'))
        self.export_btn = QPushButton(tr('Export'))
        style_widget(self.export_btn, accent=True)
        self.export_btn.setMinimumWidth(120)
        cancel.clicked.connect(self.reject)
        self.export_btn.clicked.connect(self.accept)

        lay = QVBoxLayout(self)
        lay.setSpacing(6)
        lay.addWidget(QLabel(tr('Name')))
        lay.addWidget(self.name)
        lay.addWidget(QLabel(tr('Export to')))
        lay.addWidget(ui.btn_save_dir)
        lay.addWidget(ui.output_dir)
        lay.addSpacing(6)

        lay.addWidget(self.video_check)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        for r, (cap, w) in enumerate(((tr('Resolution'), self.resolution), (tr('Frame rate'), self.fps),
                                      (tr('Quality'), self.quality), (tr('Format'), self.format),
                                      (tr('Captions on the video'), self.captions))):
            grid.addWidget(QLabel(cap), r, 0)
            grid.addWidget(w, r, 1)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        lay.addWidget(self.burn_text)
        lay.addSpacing(6)

        arow = QHBoxLayout()
        arow.addWidget(self.audio_check)
        arow.addWidget(self.audio_format)
        arow.addStretch(1)
        lay.addLayout(arow)
        srow = QHBoxLayout()
        srow.addWidget(self.srt_check)
        srow.addWidget(self.srt_source)
        srow.addWidget(self.srt_target)
        srow.addStretch(1)
        lay.addLayout(srow)
        lay.addSpacing(6)
        lay.addWidget(QLabel(tr('From the timeline')))
        lay.addWidget(self.summary)
        lay.addStretch(1)
        bottom = QHBoxLayout()
        bottom.addWidget(self.open_btn)
        bottom.addStretch(1)
        bottom.addWidget(cancel)
        bottom.addWidget(self.export_btn)
        lay.addLayout(bottom)

        self.video_check.toggled.connect(self._sync)
        self.srt_check.toggled.connect(self._sync)
        self._sync()

    def _sync(self, *_a):
        for w in (self.resolution, self.fps, self.quality, self.format, self.captions, self.burn_text):
            w.setEnabled(self.video_check.isChecked())
        for w in (self.srt_source, self.srt_target):
            w.setEnabled(self.srt_check.isChecked())

    def _fill_captions(self):
        """The subtitle types of the main window (they are added after the window is built)."""
        src = self.ui.subtitle_type
        if self.captions.count() != src.count() or any(
                self.captions.itemText(i) != src.itemText(i) for i in range(src.count())):
            self.captions.clear()
            for i in range(src.count()):
                self.captions.addItem(src.itemText(i), i)
        self.captions.setCurrentIndex(max(0, src.currentIndex()))

    def prepare(self, name: str, summary: str):
        """Defaults for the video that is open."""
        self.name.setText(name)
        self.summary.setText(summary)
        self._fill_captions()

    def options(self) -> dict:
        return {
            'name': self.name.text().strip(),
            'export_video': self.video_check.isChecked(),
            'resolution': self.resolution.currentData(),
            'fps': self.fps.currentData(),
            'quality': self.quality.currentData(),
            'format': self.format.currentData(),
            'subtitle_type': self.captions.currentData(),
            'burn_text': self.burn_text.isChecked(),
            'audio_format': self.audio_format.currentData() if self.audio_check.isChecked() else '',
            'srt_source': self.srt_check.isChecked() and self.srt_source.isChecked(),
            'srt_target': self.srt_check.isChecked() and self.srt_target.isChecked(),
        }


class PasteAIDialog(QDialog):
    """Box to paste the answer of the external AI into (prefilled from the clipboard)."""

    def __init__(self, parent=None, text: str = '', *, title: str = '', label: str = '', placeholder: str = '',
                 any_text: bool = False):
        super().__init__(parent)
        self.setWindowTitle(title or tr('Paste AI result'))
        self.resize(620, 460)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(label or tr('Paste the AI answer here (lines like "1|corrected text"):')))
        self.box = QPlainTextEdit()
        self.box.setPlaceholderText(placeholder or '1|...\n2|...\n3|...')
        self.box.setPlainText(text if (any_text or '|' in text) else '')
        lay.addWidget(self.box, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton(tr('Cancel'))
        ok = QPushButton(tr('Check changes'))
        style_widget(ok, accent=True)
        cancel.clicked.connect(self.reject)
        ok.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(ok)
        lay.addLayout(row)

    def reply(self) -> str:
        return self.box.toPlainText()
