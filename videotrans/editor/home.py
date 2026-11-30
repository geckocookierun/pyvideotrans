"""Home screen: projects, their episodes, recent videos and setting templates."""
from pathlib import Path
from typing import Callable, Dict, List, Optional

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
                               QVBoxLayout, QWidget)

from videotrans.configure.config import tr
from videotrans.editor import project_store as store
from videotrans.editor import theme
from videotrans.editor.strings import trf
from videotrans.editor.theme import style_widget
from videotrans.util import project_glossary as pg

STATE_TEXT = {
    'new': 'Not processed',
    'captions': 'Captions ready',
    'translated': 'Translated',
    'dubbed': 'Dubbed',
    'done': 'Finished',
}
STATE_COLOR = {'new': theme.MUTED, 'captions': '#3b82c4', 'translated': theme.ACCENT, 'dubbed': '#d9822b',
               'done': '#4fd17a'}


def state_label(state: str) -> str:
    return tr(STATE_TEXT.get(state, state))


class HomePage(QWidget):
    openVideo = Signal(str)
    importVideos = Signal()
    manageProjects = Signal()
    projectChosen = Signal(str)          # '' = no project
    applyTemplate = Signal(str)
    saveTemplate = Signal()
    deleteTemplate = Signal(str)
    saveProjectSettings = Signal()
    applyProjectSettings = Signal()

    def __init__(self, files_for: Callable[[str], Dict[str, str]], parent=None):
        super().__init__(parent)
        self.setObjectName('HomePage')
        self.files_for = files_for

        title = QLabel('pyVideoTrans')
        title.setStyleSheet(f'font-size:26px; font-weight:800; color:{theme.TEXT}; background:transparent;')
        sub = QLabel(tr('Translate, dub and edit a video.'))
        style_widget(sub, muted=True)
        self.new_btn = QPushButton(tr('Open a video'))
        style_widget(self.new_btn, accent=True)
        self.new_btn.setMinimumHeight(40)
        self.new_btn.clicked.connect(self.importVideos)
        self.manage_btn = QPushButton(tr('Projects && glossary...'))
        self.manage_btn.setMinimumHeight(40)
        self.manage_btn.clicked.connect(self.manageProjects)
        head = QHBoxLayout()
        col = QVBoxLayout()
        col.addWidget(title)
        col.addWidget(sub)
        head.addLayout(col, 1)
        head.addWidget(self.manage_btn)
        head.addWidget(self.new_btn)

        # projects
        self.projects = QListWidget()
        self.projects.setMaximumWidth(260)
        self.projects.currentItemChanged.connect(self._project_clicked)
        left = QVBoxLayout()
        left.addWidget(self._heading(tr('Projects')))
        left.addWidget(self.projects, 1)
        self.proj_settings_save = QPushButton(tr('Save current settings to project'))
        self.proj_settings_load = QPushButton(tr('Use the project settings'))
        self.proj_settings_save.clicked.connect(self.saveProjectSettings)
        self.proj_settings_load.clicked.connect(self.applyProjectSettings)
        left.addWidget(self.proj_settings_save)
        left.addWidget(self.proj_settings_load)

        # episodes / recent
        self.episodes_title = self._heading(tr('Recent videos'))
        self.episodes = QListWidget()
        self.episodes.setIconSize(QSize(8, 8))
        self.episodes.itemDoubleClicked.connect(self._open_item)
        self.episodes.itemActivated.connect(self._open_item)
        self.empty = QLabel(tr('No videos yet. Open a video to start.'))
        style_widget(self.empty, muted=True)
        mid = QVBoxLayout()
        mid.addWidget(self.episodes_title)
        mid.addWidget(self.episodes, 1)
        mid.addWidget(self.empty)

        # templates
        self.templates = QListWidget()
        self.templates.setMaximumWidth(260)
        self.templates.itemDoubleClicked.connect(lambda it: self.applyTemplate.emit(it.data(Qt.UserRole)))
        right = QVBoxLayout()
        right.addWidget(self._heading(tr('Templates')))
        right.addWidget(self.templates, 1)
        self.tpl_apply = QPushButton(tr('Apply'))
        self.tpl_apply.clicked.connect(self._apply_tpl)
        self.tpl_save = QPushButton(tr('Save current settings as template'))
        self.tpl_save.clicked.connect(self.saveTemplate)
        self.tpl_del = QPushButton(tr('Delete'))
        style_widget(self.tpl_del, danger=True)
        self.tpl_del.clicked.connect(self._del_tpl)
        row = QHBoxLayout()
        row.addWidget(self.tpl_apply)
        row.addWidget(self.tpl_del)
        right.addLayout(row)
        right.addWidget(self.tpl_save)

        body = QHBoxLayout()
        body.setSpacing(20)
        body.addLayout(left)
        body.addLayout(mid, 1)
        body.addLayout(right)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(40, 30, 40, 24)
        lay.setSpacing(18)
        lay.addLayout(head)
        lay.addLayout(body, 1)
        self._project = ''

    @staticmethod
    def _heading(text: str) -> QLabel:
        lb = QLabel(text.upper())
        style_widget(lb, section=True)
        return lb

    # ------------------------------------------------------------------ content
    def refresh(self, active_project: str = ''):
        self._project = active_project or ''
        self.projects.blockSignals(True)
        self.projects.clear()
        none = QListWidgetItem(tr('(no project)'))
        none.setData(Qt.UserRole, '')
        self.projects.addItem(none)
        row = 0
        for i, name in enumerate(pg.list_projects(), start=1):
            n = len(store.project_episodes(name))
            it = QListWidgetItem(f'{name}   ·   {trf("{} episodes", n)}')
            it.setData(Qt.UserRole, name)
            self.projects.addItem(it)
            if name == self._project:
                row = i
        self.projects.setCurrentRow(row)
        self.projects.blockSignals(False)
        self.refresh_episodes()
        self.refresh_templates()
        has_project = bool(self._project)
        self.proj_settings_save.setEnabled(has_project)
        self.proj_settings_load.setEnabled(has_project and bool(store.load_project_settings(self._project)))

    def refresh_episodes(self):
        self.episodes.clear()
        if self._project:
            self.episodes_title.setText(trf('Episodes of "{}"', self._project).upper())
            rows = store.project_episodes(self._project)
        else:
            self.episodes_title.setText(tr('Recent videos').upper())
            rows = store.recent()
        shown = 0
        for r in rows:
            path = r['path']
            files = self.files_for(path)
            state = store.episode_state(files) if files else 'new'
            exists = Path(path).is_file()
            it = QListWidgetItem(f'{Path(path).name}\n{state_label(state)}   ·   {path}')
            it.setData(Qt.UserRole, path)
            it.setSizeHint(QSize(100, 48))
            it.setForeground(Qt.white if exists else Qt.gray)
            if not exists:
                it.setToolTip(tr('The file is missing'))
            self.episodes.addItem(it)
            shown += 1
        self.empty.setVisible(shown == 0)

    def refresh_templates(self):
        self.templates.clear()
        for name in store.list_templates():
            it = QListWidgetItem(name)
            it.setData(Qt.UserRole, name)
            self.templates.addItem(it)

    # ------------------------------------------------------------------ events
    def _project_clicked(self, cur, _prev):
        if cur is not None:
            self._project = cur.data(Qt.UserRole) or ''
            self.projectChosen.emit(self._project)
            self.refresh_episodes()
            self.proj_settings_save.setEnabled(bool(self._project))
            self.proj_settings_load.setEnabled(bool(self._project) and bool(store.load_project_settings(self._project)))

    def _open_item(self, item):
        path = item.data(Qt.UserRole)
        if path and Path(path).is_file():
            self.openVideo.emit(path)

    def _apply_tpl(self):
        it = self.templates.currentItem()
        if it:
            self.applyTemplate.emit(it.data(Qt.UserRole))

    def _del_tpl(self):
        it = self.templates.currentItem()
        if it:
            self.deleteTemplate.emit(it.data(Qt.UserRole))
