"""CapCut-like dark theme: near-black surfaces and a teal accent."""

BG = '#121214'          # window
PANEL = '#1b1b1f'       # side panels
SURFACE = '#25252b'     # inputs, cards
SURFACE_HI = '#2f2f37'
BORDER = '#303038'
TEXT = '#ececf0'
MUTED = '#8c8c97'
ACCENT = '#19d3c5'
ACCENT_DIM = '#0f8f86'
DANGER = '#ff5c6c'
WARN = '#ffc857'

# timeline clip colours
TRACK_COLOR = {
    'text': '#8f6ff0',
    'cap_tgt': '#1fb5a8',
    'cap_src': '#3b82c4',
    'video': '#3a4260',
    'voice': '#d9822b',
    'orig': '#4d8f5a',
    'vocal': '#3f8f86',
    'music': '#7a6fc0',
    'bgm': '#9a5fb0',
}

QSS = f"""
#EditorRoot, #EditorRoot QWidget {{ background-color: {BG}; color: {TEXT}; }}
#EditorRoot QLabel {{ background: transparent; color: {TEXT}; }}
#EditorRoot QLabel[muted="true"] {{ color: {MUTED}; }}
#EditorRoot QLabel[section="true"] {{ color: {MUTED}; font-size: 11px; font-weight: 600;
    letter-spacing: 1px; padding: 10px 0 2px 0; }}

#TopBar {{ background-color: {BG}; border-bottom: 1px solid {BORDER}; }}
#TopBar QWidget {{ background-color: transparent; }}
#Rail {{ background-color: {BG}; border-right: 1px solid {BORDER}; }}
#Rail QToolButton {{ background: transparent; color: {MUTED}; border: none; border-radius: 8px;
    padding: 8px 2px 4px 2px; margin: 3px 6px; font-size: 11px; min-width: 56px; }}
#Rail QToolButton:hover {{ background-color: {SURFACE}; color: {TEXT}; }}
#Rail QToolButton:checked {{ background-color: {SURFACE}; color: {ACCENT}; }}

#SidePanel, #SidePanel QWidget {{ background-color: {PANEL}; }}
#PanelTitle {{ color: {TEXT}; font-size: 15px; font-weight: 700; padding: 14px 14px 6px 14px;
    background-color: {PANEL}; }}
#Inspector, #Inspector QWidget {{ background-color: {PANEL}; }}
#Inspector {{ border-left: 1px solid {BORDER}; }}
#PlayerBox, #PlayerBox QWidget {{ background-color: {BG}; }}
#TimelinePanel {{ background-color: {BG}; border-top: 1px solid {BORDER}; }}
#TimelineBar QWidget {{ background-color: {BG}; }}
#ReviewBar {{ background-color: #10312f; border: 1px solid {ACCENT_DIM}; border-radius: 8px; }}
#ReviewBar QLabel {{ background: transparent; color: {TEXT}; }}
#TipsBar {{ background-color: {BG}; color: {MUTED}; font-size: 12px; padding: 2px 10px; }}

#EditorRoot QPushButton {{ background-color: {SURFACE}; color: {TEXT}; border: 1px solid {BORDER};
    border-radius: 7px; padding: 6px 12px; min-height: 18px; }}
#EditorRoot QPushButton:hover {{ background-color: {SURFACE_HI}; border-color: {ACCENT_DIM}; }}
#EditorRoot QPushButton:pressed {{ background-color: {BORDER}; }}
#EditorRoot QPushButton:checked {{ background-color: {SURFACE_HI}; border: 1px solid {ACCENT}; color: {ACCENT}; }}
#EditorRoot QPushButton:disabled {{ color: #5b5b64; background-color: {PANEL}; border-color: {BORDER}; }}
#EditorRoot QPushButton[accent="true"] {{ background-color: {ACCENT}; color: #04211f; border: none;
    font-weight: 700; padding: 8px 22px; }}
#EditorRoot QPushButton[accent="true"]:hover {{ background-color: #43e6d9; }}
#EditorRoot QPushButton[accent="true"]:disabled {{ background-color: {ACCENT_DIM}; color: #0b3a36; }}
#EditorRoot QPushButton[ghost="true"] {{ background: transparent; border: 1px solid transparent; color: {TEXT}; }}
#EditorRoot QPushButton[ghost="true"]:hover {{ background-color: {SURFACE}; border-color: {BORDER}; }}
#EditorRoot QPushButton[flabel="true"] {{ background: transparent; border: none; color: {MUTED}; text-align: left;
    padding: 0; font-size: 12px; min-height: 14px; }}
#EditorRoot QPushButton[flabel="true"]:hover {{ background: transparent; color: {TEXT}; }}
#EditorRoot QPushButton[danger="true"] {{ color: {DANGER}; }}
#EditorRoot QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 6px;
    padding: 4px; color: {TEXT}; }}
#EditorRoot QToolButton:hover {{ background-color: {SURFACE}; }}
#EditorRoot QToolButton:checked {{ background-color: {SURFACE_HI}; border-color: {ACCENT_DIM}; }}
#EditorRoot QToolButton:disabled {{ color: #55555c; }}

#EditorRoot QLineEdit, #EditorRoot QComboBox, #EditorRoot QSpinBox, #EditorRoot QDoubleSpinBox,
#EditorRoot QPlainTextEdit, #EditorRoot QTextEdit {{ background-color: {SURFACE}; color: {TEXT};
    border: 1px solid {BORDER}; border-radius: 6px; padding: 4px 8px; selection-background-color: {ACCENT_DIM}; }}
#EditorRoot QLineEdit:hover, #EditorRoot QComboBox:hover, #EditorRoot QSpinBox:hover {{ border-color: {ACCENT_DIM}; }}
#EditorRoot QLineEdit:focus, #EditorRoot QComboBox:focus, #EditorRoot QSpinBox:focus,
#EditorRoot QPlainTextEdit:focus {{ border-color: {ACCENT}; }}
#EditorRoot QLineEdit:disabled, #EditorRoot QComboBox:disabled {{ color: #5b5b64; background-color: {PANEL}; }}
#EditorRoot QComboBox QAbstractItemView {{ background-color: {SURFACE}; selection-background-color: {ACCENT_DIM};
    border: 1px solid {BORDER}; }}
#EditorRoot QPlainTextEdit:read-only {{ color: {MUTED}; }}

#EditorRoot QCheckBox {{ background: transparent; spacing: 8px; padding: 3px 0; }}
#EditorRoot QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px; border: 1px solid #4a4a54;
    background: {SURFACE}; image: none; }}
#EditorRoot QCheckBox::indicator:hover {{ border-color: {ACCENT}; }}
#EditorRoot QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; image: none; }}

#EditorRoot QSlider::groove:horizontal {{ height: 4px; background: {BORDER}; border-radius: 2px; }}
#EditorRoot QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
#EditorRoot QSlider::handle:horizontal {{ background: {TEXT}; width: 12px; height: 12px; margin: -4px 0;
    border-radius: 6px; }}

#EditorRoot QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; border: none; }}
#EditorRoot QScrollBar::handle:vertical {{ background: #3a3a43; border-radius: 5px; min-height: 30px; border: none; }}
#EditorRoot QScrollBar::handle:vertical:hover {{ background: #50505b; }}
#EditorRoot QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; border: none; }}
#EditorRoot QScrollBar::handle:horizontal {{ background: #3a3a43; border-radius: 5px; min-width: 30px; border: none; }}
#EditorRoot QScrollBar::handle:horizontal:hover {{ background: #50505b; }}
#EditorRoot QScrollBar::add-line, #EditorRoot QScrollBar::sub-line {{ width: 0; height: 0; border: none; }}
#EditorRoot QScrollBar::add-page, #EditorRoot QScrollBar::sub-page {{ background: transparent; }}

#EditorRoot QSplitter::handle {{ background-color: {BORDER}; }}
#EditorRoot QSplitter::handle:horizontal {{ width: 1px; image: none; }}
#EditorRoot QSplitter::handle:vertical {{ height: 1px; image: none; }}
#EditorRoot QSplitter::handle:hover {{ background-color: {ACCENT_DIM}; }}

#EditorRoot QToolTip {{ background-color: {SURFACE_HI}; color: {TEXT}; border: 1px solid {BORDER}; padding: 4px; }}
#EditorRoot QMenu {{ background-color: {SURFACE}; border: 1px solid {BORDER}; padding: 4px; }}
#EditorRoot QMenu::item {{ padding: 6px 22px; border-radius: 4px; background: transparent; }}
#EditorRoot QMenu::item:selected {{ background-color: {ACCENT_DIM}; }}
#EditorRoot QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 8px; }}
#EditorRoot QProgressBar {{ background: {SURFACE}; border: none; border-radius: 6px; text-align: center; }}
#EditorRoot QProgressBar::chunk {{ background: {ACCENT}; border-radius: 6px; }}
#EditorRoot QListWidget {{ background-color: {PANEL}; border: 1px solid {BORDER}; border-radius: 8px; outline: 0; }}
#EditorRoot QListWidget::item {{ padding: 6px 8px; border-radius: 6px; }}
#EditorRoot QListWidget::item:selected {{ background-color: {SURFACE_HI}; color: {ACCENT}; }}
#EditorRoot QListWidget::item:hover {{ background-color: {SURFACE}; }}
#EditorRoot QTableWidget {{ background-color: {PANEL}; gridline-color: {BORDER}; border: 1px solid {BORDER}; }}
#EditorRoot QHeaderView::section {{ background-color: {SURFACE}; color: {MUTED}; border: none; padding: 4px; }}
#EditorRoot QTabBar::tab {{ background: {PANEL}; color: {MUTED}; padding: 7px 14px; border: none;
    border-bottom: 2px solid transparent; }}
#EditorRoot QTabBar::tab:selected {{ color: {ACCENT}; border-bottom: 2px solid {ACCENT}; }}
#EditorRoot QTabWidget::pane {{ border: none; }}

QDialog#EditorDialog, QDialog#EditorDialog QWidget {{ background-color: {PANEL}; color: {TEXT}; }}
QStatusBar {{ background-color: {BG}; border-top: 1px solid {BORDER}; color: {MUTED}; }}
QStatusBar QWidget {{ background-color: {BG}; }}
QStatusBar QPushButton, QStatusBar QToolBar {{ background: transparent; border: none; color: {MUTED}; padding: 2px 8px; }}
"""

# dialogs are parented to the window, not to the root widget, so give them the same rules
_DIALOG = QSS.split('QDialog#EditorDialog', 1)[0].replace('#EditorRoot', 'QDialog#EditorDialog')
FULL_QSS = QSS + _DIALOG


def style_widget(w, **props):
    """Set dynamic properties used by the QSS above (accent / ghost / danger / muted / section)."""
    for k, v in props.items():
        w.setProperty(k, 'true' if v is True else v)
    st = w.style()
    st.unpolish(w)
    st.polish(w)
