"""Project + glossary manager for the Translation V/A screen."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QHBoxLayout, QHeaderView, QInputDialog,
    QLabel, QLineEdit, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from videotrans.configure.config import tr
from videotrans.util import project_glossary as pg

_COL_SOURCE = 0
_COL_FIRST_LEVEL = 1


def project_button_text(name: str) -> str:
    label = name if len(name) <= 14 else name[:13] + '…'
    return f"{tr('Project')}: {label or tr('none')}"


def refresh_project_button(window) -> None:
    btn = getattr(window, 'project_btn', None)
    if btn is None:
        return
    name = pg.get_active()
    btn.setText(project_button_text(name))
    btn.setToolTip(f'{tr("Active project")}: {name}' if name
                   else tr('Create a project to keep one glossary across all episodes'))


class ProjectDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr('Project glossary'))
        self.setMinimumSize(900, 560)
        self._loading = False
        self._dirty = False
        self._levels = pg.MIN_LEVELS
        self._project = ''

        root = QVBoxLayout(self)

        top = QHBoxLayout()
        top.addWidget(QLabel(tr('Project') + ':'))
        self.combo = QComboBox()
        self.combo.setMinimumWidth(240)
        top.addWidget(self.combo)
        self.btn_new = QPushButton(tr('New project'))
        self.btn_rename = QPushButton(tr('Rename'))
        self.btn_delete = QPushButton(tr('Delete project'))
        for b in (self.btn_new, self.btn_rename, self.btn_delete):
            top.addWidget(b)
        top.addStretch()
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr('Filter terms...'))
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(200)
        top.addWidget(self.search)
        root.addLayout(top)

        self.info = QLabel()
        self.info.setWordWrap(True)
        root.addWidget(self.info)

        self.table = QTableWidget(0, 0)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setAlternatingRowColors(True)
        # the app-wide theme gives alternate rows a light background with pale text: force readable colours
        self.table.setStyleSheet(
            'QTableWidget { background-color: #1b1b1f; alternate-background-color: #25252b; color: #f2f2f5; '
            'gridline-color: #3a3a42; }'
            'QTableWidget::item { color: #f2f2f5; padding: 2px 4px; }'
            'QTableWidget::item:selected { background-color: #19766f; color: #ffffff; }'
            'QLineEdit { background-color: #2d2d34; color: #ffffff; }')
        root.addWidget(self.table, 1)

        hint = QLabel(tr(
            'Level 1 is the best rendering. Levels 2, 3... are shorter stand-ins the translator uses only when a '
            'line is too long. Editing a row locks it, so automatic extraction never overwrites it.'))
        hint.setWordWrap(True)
        root.addWidget(hint)

        bottom = QHBoxLayout()
        self.btn_add = QPushButton(tr('Add term'))
        self.btn_del = QPushButton(tr('Delete selected'))
        self.btn_save = QPushButton(tr('Save'))
        self.btn_close = QPushButton(tr('Close'))
        bottom.addWidget(self.btn_add)
        bottom.addWidget(self.btn_del)
        bottom.addStretch()
        bottom.addWidget(self.btn_save)
        bottom.addWidget(self.btn_close)
        root.addLayout(bottom)

        self._fill_combo(pg.get_active())
        self.combo.currentIndexChanged.connect(self._on_combo)
        self.btn_new.clicked.connect(self._new_project)
        self.btn_rename.clicked.connect(self._rename_project)
        self.btn_delete.clicked.connect(self._delete_project)
        self.btn_add.clicked.connect(self._add_row)
        self.btn_del.clicked.connect(self._delete_rows)
        self.btn_save.clicked.connect(self._save)
        self.btn_close.clicked.connect(self.close)
        self.search.textChanged.connect(self._apply_filter)
        self.table.itemChanged.connect(self._on_item_changed)
        self._load_table(self.combo.currentData() or '')

    # ---- project list -----------------------------------------------------
    def _fill_combo(self, select: str = '') -> None:
        self.combo.blockSignals(True)
        self.combo.clear()
        self.combo.addItem(tr('(no project)'), '')
        for name in pg.list_projects():
            self.combo.addItem(name, name)
        idx = self.combo.findData(select)
        self.combo.setCurrentIndex(max(idx, 0))
        self.combo.blockSignals(False)

    def _on_combo(self, _idx) -> None:
        if not self._confirm_discard_or_save():
            self._fill_combo(self._project)
            return
        name = self.combo.currentData() or ''
        pg.set_active(name)
        self._load_table(name)

    def _new_project(self) -> None:
        if not self._confirm_discard_or_save():
            return
        text, ok = QInputDialog.getText(self, tr('New project'), tr('Project name (e.g. the series title)'))
        if not ok or not text.strip():
            return
        try:
            name = pg.create_project(text)
        except FileExistsError:
            QMessageBox.warning(self, tr('New project'), tr('A project with this name already exists'))
            return
        pg.set_active(name)
        self._fill_combo(name)
        self._load_table(name)

    def _rename_project(self) -> None:
        if not self._project:
            return
        text, ok = QInputDialog.getText(self, tr('Rename'), tr('Project name (e.g. the series title)'),
                                        text=self._project)
        if not ok or not text.strip() or text.strip() == self._project:
            return
        if not self._confirm_discard_or_save():
            return
        try:
            name = pg.rename_project(self._project, text)
        except FileExistsError:
            QMessageBox.warning(self, tr('Rename'), tr('A project with this name already exists'))
            return
        self._fill_combo(name)
        self._load_table(name)

    def _delete_project(self) -> None:
        if not self._project:
            return
        if QMessageBox.question(
                self, tr('Delete project'),
                tr('Delete project "{}" and its glossary?', self._project)) != QMessageBox.Yes:
            return
        pg.delete_project(self._project)
        self._dirty = False
        self._fill_combo('')
        self._load_table('')

    # ---- table ------------------------------------------------------------
    def _headers(self):
        names = [tr('Level 1 (best)'), tr('Level 2 (shorter)'), tr('Level 3 (shortest)')]
        names += [f"{tr('Level')} {i}" for i in range(4, self._levels + 1)]
        return [tr('Source term')] + names[:self._levels] + [tr('Episodes'), tr('Locked')]

    def _load_table(self, name: str) -> None:
        self._project = name
        self._loading = True
        self.table.setRowCount(0)
        enabled = bool(name)
        for w in (self.btn_rename, self.btn_delete, self.btn_add, self.btn_del, self.btn_save, self.table,
                  self.search):
            w.setEnabled(enabled)
        if not enabled:
            self.table.setColumnCount(0)
            self.info.setText(tr('No project selected: the global glossary only is used.'))
            self._loading = False
            self._dirty = False
            return
        data = pg.load_project(name)
        self._levels = max(pg.MIN_LEVELS, max((len(t['targets']) for t in data['terms']), default=0))
        self.table.setColumnCount(len(self._headers()))
        self.table.setHorizontalHeaderLabels(self._headers())
        for t in data['terms']:
            self._append_row(t)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.Interactive)
        for c in range(self.table.columnCount()):
            hdr.resizeSection(c, 150)
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(self._episodes_col(), QHeaderView.Stretch)
        self.info.setText(tr('{} terms, {} episodes imported', len(data['terms']), len(data['episodes'])) + (
            ': ' + ', '.join(list(data['episodes'])[-6:]) + (' …' if len(data['episodes']) > 6 else '')
            if data['episodes'] else ''))
        self._loading = False
        self._dirty = False
        self._apply_filter()

    def _episodes_col(self) -> int:
        return _COL_FIRST_LEVEL + self._levels

    def _lock_col(self) -> int:
        return self._episodes_col() + 1

    def _append_row(self, term=None) -> None:
        term = term or {'source': '', 'targets': [], 'locked': False, 'episodes': []}
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setItem(row, _COL_SOURCE, QTableWidgetItem(term['source']))
        for i in range(self._levels):
            text = term['targets'][i] if i < len(term['targets']) else ''
            self.table.setItem(row, _COL_FIRST_LEVEL + i, QTableWidgetItem(text))
        ep = QTableWidgetItem(', '.join(term['episodes']))
        ep.setData(Qt.UserRole, list(term['episodes']))
        ep.setFlags(ep.flags() & ~Qt.ItemIsEditable)
        self.table.setItem(row, self._episodes_col(), ep)
        lock = QTableWidgetItem()
        lock.setFlags((lock.flags() | Qt.ItemIsUserCheckable) & ~Qt.ItemIsEditable)
        lock.setCheckState(Qt.Checked if term['locked'] else Qt.Unchecked)
        self.table.setItem(row, self._lock_col(), lock)

    def _on_item_changed(self, item) -> None:
        if self._loading:
            return
        self._dirty = True
        if item.column() < self._episodes_col():
            # a human edited this row: protect it
            lock = self.table.item(item.row(), self._lock_col())
            if lock is not None and lock.checkState() != Qt.Checked:
                self._loading = True
                lock.setCheckState(Qt.Checked)
                self._loading = False

    def _add_row(self) -> None:
        self._loading = True
        self._append_row({'source': '', 'targets': [], 'locked': True, 'episodes': []})
        self._loading = False
        row = self.table.rowCount() - 1
        self.table.setRowHidden(row, False)
        self.table.scrollToBottom()
        self.table.setCurrentCell(row, _COL_SOURCE)
        self.table.editItem(self.table.item(row, _COL_SOURCE))
        self._dirty = True

    def _delete_rows(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.table.removeRow(r)
        if rows:
            self._dirty = True

    def _apply_filter(self) -> None:
        needle = self.search.text().strip().casefold()
        for r in range(self.table.rowCount()):
            hit = not needle or any(
                needle in (self.table.item(r, c).text().casefold() if self.table.item(r, c) else '')
                for c in range(_COL_FIRST_LEVEL + self._levels))
            self.table.setRowHidden(r, not hit)

    # ---- persistence ------------------------------------------------------
    def _collect_terms(self):
        terms = {}
        for r in range(self.table.rowCount()):
            cell = lambda c: (self.table.item(r, c).text().strip() if self.table.item(r, c) else '')
            source = cell(_COL_SOURCE)
            targets = [cell(_COL_FIRST_LEVEL + i) for i in range(self._levels)]
            targets = [t for t in targets if t]
            if not source or not targets:
                continue
            lock = self.table.item(r, self._lock_col())
            eps = self.table.item(r, self._episodes_col()).data(Qt.UserRole) or []
            terms[source.casefold()] = {
                'source': source, 'targets': targets,
                'locked': bool(lock and lock.checkState() == Qt.Checked), 'episodes': eps}
        return list(terms.values())

    def _save(self) -> bool:
        if not self._project:
            return True
        data = pg.load_project(self._project)
        data['terms'] = self._collect_terms()
        pg.save_project(self._project, data)
        self._dirty = False
        self._load_table(self._project)
        return True

    def _confirm_discard_or_save(self) -> bool:
        """True when it is fine to leave the current table."""
        if not (self._dirty and self._project):
            return True
        answer = QMessageBox.question(
            self, tr('Project glossary'), tr('Save changes to the glossary?'),
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if answer == QMessageBox.Cancel:
            return False
        if answer == QMessageBox.Save:
            self._save()
        else:
            self._dirty = False
        return True

    def closeEvent(self, event) -> None:
        if self._confirm_discard_or_save():
            event.accept()
        else:
            event.ignore()


def open_project_dialog(window) -> None:
    dlg = ProjectDialog(window)
    dlg.setWindowModality(Qt.WindowModality.ApplicationModal)
    dlg.exec()
    refresh_project_button(window)
    editor = getattr(window, 'editor', None)
    if editor is not None:
        editor.on_projects_changed()
