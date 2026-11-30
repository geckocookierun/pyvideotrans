"""The CapCut-style main window.

``Ui_EditorWindow`` first lets the legacy ``Ui_MainWindow`` create every control (so each
attribute name and signal the pipeline code relies on still exists), then re-homes those
very widgets into the new shell: top bar, tool rail, panels, player, properties and timeline.
"""
import sys
from typing import List

import shiboken6
from PySide6 import QtWidgets
from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (QButtonGroup, QHBoxLayout, QLabel, QLayout, QProgressBar, QPushButton, QSplitter,
                               QStackedWidget, QToolButton, QVBoxLayout, QWidget)

from videotrans.configure.config import tr
from videotrans.editor import theme
from videotrans.editor.dialogs import ExportDialog, SettingsDialog
from videotrans.editor.home import HomePage
from videotrans.editor.icons import ACTIVE, NORMAL, icon
from videotrans.editor.inspector import Inspector
from videotrans.editor.panels import (AudioPanel, CaptionsPanel, EffectsPanel, MediaPanel, TextPanel, ToolsPanel,
                                      muted)
from videotrans.editor.player import EditorPlayer
from videotrans.editor.theme import style_widget
from videotrans.editor.timeline_model import TimelineModel
from videotrans.editor.timeline_panel import TimelinePanel
from videotrans.ui.en import Ui_MainWindow
from videotrans.ui.menu_list import MENU_CFG_PANEL, MENU_CFG_TOOLS

RAIL = [
    ('media', 'Media', 'media'),
    ('captions', 'Captions', 'captions'),
    ('audio', 'Audio', 'audio'),
    ('text', 'Text', 'text'),
    ('effects', 'Effects', 'effects'),
    ('tools', 'Tools', 'tools'),
]


def _dismantle(layout: QLayout):
    """Take every item out of a legacy layout (recursively) without deleting the widgets."""
    while layout.count():
        item = layout.takeAt(0)
        sub = item.layout() if item is not None else None
        if sub is not None:
            _dismantle(sub)


def _widgets_in(layout: QLayout) -> List[QWidget]:
    out = []
    for i in range(layout.count()):
        item = layout.itemAt(i)
        if item.widget():
            out.append(item.widget())
        elif item.layout():
            out.extend(_widgets_in(item.layout()))
    return out


class ReviewBar(QWidget):
    """Shown while the pipeline is paused waiting for the captions to be checked."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('ReviewBar')
        self.label = QLabel('')
        self.label.setWordWrap(True)
        self.continue_btn = QPushButton(tr('Continue'))
        style_widget(self.continue_btn, accent=True)
        self.skip_btn = QPushButton(tr('Continue without saving'))
        self.ai_copy_btn = QPushButton(tr('Copy for AI'))
        self.ai_copy_btn.setToolTip(tr('Copy the captions with a ready prompt to paste into Gemini / ChatGPT'))
        self.ai_paste_btn = QPushButton(tr('Paste AI result'))
        self.ai_paste_btn.setToolTip(tr('Paste the corrected captions back from the clipboard'))
        self.advanced_btn = QPushButton(tr('Full editor...'))
        self.stop_btn = QPushButton(tr('Stop'))
        style_widget(self.stop_btn, danger=True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 8, 12, 8)
        outer.setSpacing(6)
        outer.addWidget(self.label)
        ai_row = QHBoxLayout()
        ai_row.setSpacing(6)
        ai_row.addWidget(self.ai_copy_btn)
        ai_row.addWidget(self.ai_paste_btn)
        ai_row.addWidget(self.advanced_btn)
        ai_row.addStretch(1)
        outer.addLayout(ai_row)
        lay = QHBoxLayout()
        lay.setSpacing(6)
        lay.addStretch(1)
        lay.addWidget(self.skip_btn)
        lay.addWidget(self.continue_btn)
        lay.addWidget(self.stop_btn)
        outer.addLayout(lay)
        for b in (self.ai_copy_btn, self.ai_paste_btn, self.advanced_btn, self.skip_btn, self.continue_btn, self.stop_btn):
            b.setMinimumWidth(b.fontMetrics().horizontalAdvance(b.text()) + 40)
        self.hide()


class StageBar(QWidget):
    """Progress of the step that is running (recognise, translate, voice-over, export)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('ReviewBar')
        self.label = QLabel('')
        self.label.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        self.stop_btn = QPushButton(tr('Stop'))
        style_widget(self.stop_btn, danger=True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(6)
        row = QHBoxLayout()
        row.addWidget(self.label, 1)
        row.addWidget(self.stop_btn)
        lay.addLayout(row)
        lay.addWidget(self.bar)
        self.hide()

    def begin(self, title: str):
        self.label.setText(title)
        self.bar.setRange(0, 0)
        self.stop_btn.setEnabled(True)
        self.show()

    def log(self, text: str):
        if text:
            self.label.setText(text)

    def percent(self, value: float):
        self.bar.setRange(0, 100)
        self.bar.setValue(int(max(0, min(100, value))))


class Ui_EditorWindow(Ui_MainWindow):
    def setupUi(self, MainWindow):
        super().setupUi(MainWindow)          # builds every legacy control + actions
        legacy = MainWindow.takeCentralWidget()
        legacy.setParent(MainWindow)
        legacy.hide()
        self._legacy_holder = legacy

        # widgets that the old "More settings" toggle used to show; still shown the same way
        self._adv_widgets = []
        for name in ('dubb_thread_layout', 'bgm_layout', 'cover_layout', 'brand_layout', 'float_layout'):
            lay = getattr(self, name, None)
            if lay is not None:
                self._adv_widgets.extend(_widgets_in(lay))
        _dismantle(self.verticalLayout_3)
        _dismantle(self.subtitle_layout)
        _dismantle(self.horizontalLayout_3)
        for name in ('adv_layout_outer', 'dubb_thread_layout', 'bgm_layout', 'cover_layout', 'brand_layout',
                     'float_layout'):
            lay = getattr(self, name, None)
            if lay is not None:
                _dismantle(lay)

        self._build_shell(MainWindow)
        self.show_advanced_widgets()
        from videotrans.editor.controller import EditorController
        self.editor = EditorController(self)

        # no stray top-level widgets: park whatever is not shown in the hidden holder
        for name, value in list(vars(self).items()):
            if not isinstance(value, QWidget) or not shiboken6.isValid(value):
                continue
            if value.parent() is None and value is not MainWindow:
                value.setParent(legacy)
        MainWindow.setStyleSheet(theme.FULL_QSS)

    # ------------------------------------------------------------------ helpers
    def show_advanced_widgets(self):
        for w in self._adv_widgets:
            w.show()

    # -------------------------------------------------------------------- shell
    def _build_shell(self, MainWindow):
        # the old tool column and (non-mac) menu bar are replaced by the rail / settings dialog
        MainWindow.removeToolBar(self.toolBar)
        self.toolBar.hide()
        for act in (self.action_biaozhun, self.action_tiquzimu):
            act.setCheckable(True)
        self.action_biaozhun.setChecked(True)
        if sys.platform != 'darwin':
            self.menuBar.setVisible(False)

        root = QWidget()
        root.setObjectName('EditorRoot')
        self.editor_root = root
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.model = TimelineModel(root)
        self.player = EditorPlayer()
        self.timeline = TimelinePanel(self.model)
        self.inspector = Inspector(self.model)
        self.review_bar = ReviewBar()
        self.stage_bar = StageBar()

        outer.addWidget(self._build_top_bar())

        self.pages = QStackedWidget()
        outer.addWidget(self.pages, 1)
        self.home = HomePage(lambda p: {})
        self.pages.addWidget(self.home)                     # 0
        self.pages.addWidget(self._build_editor_page())     # 1
        self.pages.setCurrentIndex(1)
        MainWindow.setCentralWidget(root)

    def _build_top_bar(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName('TopBar')
        bar.setFixedHeight(52)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(10, 6, 12, 6)
        lay.setSpacing(8)

        self.home_btn = QPushButton(tr('Home'))
        self.home_btn.setIcon(icon('home', theme.TEXT, size=20))
        self.home_btn.setIconSize(QSize(20, 20))
        style_widget(self.home_btn, ghost=True)
        self.home_btn.setCheckable(True)
        lay.addWidget(self.home_btn)

        self.project_btn.setStyleSheet('')
        self.project_btn.setMinimumWidth(160)
        self.project_btn.setMaximumWidth(280)
        style_widget(self.project_btn, ghost=False)
        lay.addWidget(self.project_btn)

        self.mode_dub = QPushButton(tr('Translate && dub'))
        self.mode_caps = QPushButton(tr('Captions only'))
        group = QButtonGroup(bar)
        group.setExclusive(True)
        for b, act in ((self.mode_dub, self.action_biaozhun), (self.mode_caps, self.action_tiquzimu)):
            b.setCheckable(True)
            b.setToolTip(act.toolTip() or act.text())
            group.addButton(b)
            lay.addWidget(b)
        self.mode_dub.setChecked(True)
        self.mode_group = group

        lay.addStretch(1)
        self.settings_btn = QPushButton(tr('Settings'))
        self.settings_btn.setIcon(icon('settings', theme.TEXT, size=18))
        style_widget(self.settings_btn, ghost=True)
        # kept for the legacy wiring; the export dialog now carries the output settings
        self.output_btn = QPushButton(tr('Output'))
        self.output_btn.hide()
        lay.addWidget(self.settings_btn)
        self.retrybtn.hide()
        self.startbtn.setText(tr('Export'))
        self.startbtn.setIcon(icon('export', '#04211f', size=18))
        self.startbtn.setMinimumSize(QSize(120, 36))
        style_widget(self.startbtn, accent=True)
        lay.addWidget(self.startbtn)

        self.settings_dialog = SettingsDialog(self, self._main_window_ref())
        self.export_dialog = ExportDialog(self, self._main_window_ref())
        return bar

    def _main_window_ref(self):
        return self if isinstance(self, QtWidgets.QMainWindow) else None

    def _build_editor_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.show_tips.setStyleSheet('')
        self.show_tips.setObjectName('TipsBar')
        self.show_tips.setWordWrap(False)
        self.show_tips.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
        lay.addWidget(self.show_tips)

        # --- tool panels ------------------------------------------------------
        self.media_panel = MediaPanel(self)
        self.captions_panel = CaptionsPanel(self)
        self.audio_panel = AudioPanel(self)
        self.text_panel = TextPanel(self)
        self.effects_panel = EffectsPanel(self)
        tools = [(k, t) for k, t, _i in MENU_CFG_TOOLS if k != 'setini'] + \
                [(k, t) for k, t, _i in MENU_CFG_PANEL if k.startswith('fn_')]
        self.tools_panel = ToolsPanel(self, tools)
        panels = [self.media_panel, self.captions_panel, self.audio_panel, self.text_panel, self.effects_panel,
                  self.tools_panel]
        self.panel_stack = QStackedWidget()
        self.panel_stack.setObjectName('SidePanel')
        for p in panels:
            self.panel_stack.addWidget(p)
        self.panel_stack.setMinimumWidth(320)

        self.rail = QWidget()
        self.rail.setObjectName('Rail')
        self.rail.setFixedWidth(76)
        rl = QVBoxLayout(self.rail)
        rl.setContentsMargins(0, 8, 0, 8)
        rl.setSpacing(0)
        self.rail_group = QButtonGroup(self.rail)
        self.rail_group.setExclusive(True)
        self.rail_buttons = {}
        for i, (key, label, ic) in enumerate(RAIL):
            b = QToolButton()
            b.setText(tr(label))
            b.setIcon(icon(ic, NORMAL, ACTIVE, 24))
            b.setIconSize(QSize(24, 24))
            b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            self.rail_group.addButton(b, i)
            self.rail_buttons[key] = b
            rl.addWidget(b)
        rl.addStretch(1)
        self.rail_buttons['media'].setChecked(True)

        # --- player column ----------------------------------------------------
        center = QWidget()
        center.setObjectName('PlayerBox')
        cl = QVBoxLayout(center)
        cl.setContentsMargins(10, 8, 10, 0)
        cl.setSpacing(6)
        cl.addWidget(self.review_bar)
        cl.addWidget(self.stage_bar)
        cl.addWidget(self.player, 1)

        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self.panel_stack)
        self.splitter.addWidget(center)
        self.splitter.addWidget(self.inspector)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setStretchFactor(2, 0)
        self.splitter.setSizes([340, 700, 300])

        top = QWidget()
        tl = QHBoxLayout(top)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(0)
        tl.addWidget(self.rail)
        tl.addWidget(self.splitter, 1)

        self.vsplit = QSplitter(Qt.Vertical)
        self.vsplit.setChildrenCollapsible(False)
        self.vsplit.addWidget(top)
        self.vsplit.addWidget(self.timeline)
        self.vsplit.setStretchFactor(0, 1)
        self.vsplit.setStretchFactor(1, 0)
        self.vsplit.setSizes([430, 300])
        lay.addWidget(self.vsplit, 1)
        return page
