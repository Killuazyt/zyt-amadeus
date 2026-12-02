"""Shared appearance for the desktop control surfaces, scoped to each window."""

from __future__ import annotations

from PySide6.QtCore import QObject, Qt, Slot
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QWidget

INK = "#22303a"
CANVAS = "#faf9f7"
ACCENT = "#a34335"


def high_contrast() -> bool:
    # QAccessibilityHints was added after the oldest supported Qt 6.8.
    accessibility = getattr(QApplication.styleHints(), "accessibility", None)
    return bool(
        accessibility and accessibility().contrastPreference() == Qt.ContrastPreference.HighContrast
    )


_CONTROLS = """
QWidget[amadeusSurface="true"] { background-color: #faf9f7; }
QLabel { background: transparent; }
QLabel[uiRole="pageTitle"] { color: #192632; font-size: 24px; font-weight: 650; }
QLabel[uiRole="description"], QLabel[uiRole="status"] { color: #586773; }
QLabel[uiRole="sectionTitle"] { color: #263540; font-size: 16px; font-weight: 600; }
QLabel[uiRole="error"], QLabel[error="true"] { color: #a22c27; }
QGroupBox {
    background: #ffffff; border: 1px solid #dbdfde; border-radius: 8px;
    margin: 0; padding: 24px 9px 7px 9px;
}
QGroupBox::title {
    subcontrol-origin: border; subcontrol-position: top left;
    top: 9px; left: 15px; color: #33434d; font-weight: 600;
}
QPushButton, QToolButton {
    background: #ffffff; color: #263540; border: 1px solid #c9cece;
    border-radius: 5px; padding: 4px 9px; min-height: 19px;
}
QPushButton:hover, QToolButton:hover { background: #f3f0ec; border-color: #959f9f; }
QPushButton:pressed, QToolButton:pressed,
QPushButton:checked, QToolButton:checked { background: #f2e4de; border-color: #a96b60; }
QPushButton[variant="primary"] {
    background: #a34335; color: white; border-color: #a34335; font-weight: 600;
}
QPushButton[variant="primary"]:hover { background: #8d392e; border-color: #8d392e; }
QPushButton[variant="primary"]:pressed { background: #763026; }
QPushButton[variant="danger"] { color: #9e352c; border-color: #d9b9b2; }
QPushButton[variant="danger"]:hover { background: #fae9e5; }
QPushButton:focus, QToolButton:focus, QPushButton[variant="danger"]:focus,
QPushButton[variant="primary"]:focus { border: 2px solid #305e79; padding: 3px 8px; }
QPushButton:disabled, QToolButton:disabled, QPushButton[variant="primary"]:disabled,
QPushButton[variant="danger"]:disabled {
    background: #eeefed; color: #717b80; border: 1px solid #dadeda;
}
QLineEdit, QComboBox, QAbstractSpinBox, QTextEdit, QPlainTextEdit {
    background: white; color: #22303a; border: 1px solid #bfc7c8; border-radius: 5px;
    padding: 4px 6px; selection-background-color: #954233; selection-color: white;
}
QLineEdit:focus, QComboBox:focus, QAbstractSpinBox:focus,
QTextEdit:focus, QPlainTextEdit:focus { border-color: #366982; }
QLineEdit:disabled, QComboBox:disabled, QAbstractSpinBox:disabled,
QPlainTextEdit:disabled, QTextEdit:disabled { color: #717b80; background: #eff0ee; }
QComboBox { padding-right: 22px; }
QComboBox::drop-down {
    subcontrol-origin: border; subcontrol-position: center right;
    width: 21px; border: none; background: transparent;
}
QComboBox::down-arrow {
    image: url(:/qt-project.org/styles/commonstyle/images/arrow-down-16.png);
    width: 10px; height: 10px;
}
QTableView, QTreeView, QListWidget {
    background: white; alternate-background-color: #f6f7f5; color: #25343e;
    border: 1px solid #d6dbd9; border-radius: 6px; gridline-color: #e8ebe8;
    selection-background-color: #f4dfd7; selection-color: #542b25;
}
QTableView::item:selected, QTreeView::item:selected, QListWidget::item:selected {
    background: #f4dfd7; color: #542b25;
}
QHeaderView::section {
    background: #f0f2ef; color: #465661; border: none;
    border-bottom: 1px solid #d5dbd8; padding: 5px 7px; font-weight: 600;
}
QTableCornerButton::section { background: #f0f2ef; border: none; }
QTabWidget::pane { border: 1px solid #d8ddda; background: white; }
QTabBar::tab { background: #eeefed; padding: 5px 10px; color: #51626c; }
QTabBar::tab:selected { background: white; border-bottom: 2px solid #a34335; color: #263540; }
QMenu { background: white; color: #23313a; border: 1px solid #c8cfcc; padding: 4px; }
QMenu::item { padding: 6px 20px; border-radius: 4px; }
QMenu::item:selected { background: #f4e6df; color: #542b25; }
QMenu::item:disabled { color: #778082; }
QMenu::separator { height: 1px; background: #dbe0dd; margin: 3px 8px; }
QFrame#settingsRail, QWidget#settingsRail { background: #192632; }
QLabel#settingsBrand { color: #fffaf6; font-size: 21px; font-weight: 600; }
QListWidget#settingsNavigation {
    background: transparent; color: #dbe3e8; border: none; outline: none;
}
QListWidget#settingsNavigation::item {
    padding: 1px 8px; border-radius: 6px; border: 1px solid transparent;
}
QListWidget#settingsNavigation::item:hover { background: #263845; color: white; }
QListWidget#settingsNavigation::item:selected {
    background: #354753; color: #ffffff; border-left: 3px solid #edab96; padding-left: 6px;
}
QListWidget#settingsNavigation::item:selected:active { background: #354753; color: #ffffff; }
QListWidget#settingsNavigation::item:focus { border: 1px solid #e5a08b; }
QWidget#settingsWorkspace { background: #faf9f7; }
QWidget#settingsFooter { border-top: 1px solid #dde1dc; background: #f6f6f3; }
"""


class _SurfaceAppearance(QObject):
    def __init__(self, widget: QWidget, extra: str) -> None:
        super().__init__(widget)
        self.widget = widget
        self.styles = _CONTROLS + extra
        widget.setProperty("amadeusSurface", True)
        font = widget.font()
        font.setFamilies(["Segoe UI", "Microsoft YaHei UI", *font.families()])
        widget.setFont(font)
        self.refresh()
        accessibility = getattr(QApplication.styleHints(), "accessibility", None)
        if accessibility:
            accessibility().contrastPreferenceChanged.connect(self.refresh)

    @Slot()
    def refresh(self) -> None:
        if high_contrast():
            self.widget.setStyleSheet("")
            self.widget.setPalette(QPalette())
            return
        palette = QPalette(QApplication.palette())
        role = QPalette.ColorRole
        for key, color in (
            (role.Window, CANVAS),
            (role.WindowText, INK),
            (role.Base, "#ffffff"),
            (role.AlternateBase, "#f6f7f5"),
            (role.Text, INK),
            (role.Button, "#ffffff"),
            (role.ButtonText, INK),
            (role.Highlight, ACCENT),
            (role.HighlightedText, "#ffffff"),
            (role.Link, "#8c3e33"),
            (role.PlaceholderText, "#68747b"),
        ):
            palette.setColor(key, QColor(color))
        for key in (role.WindowText, role.Text, role.ButtonText):
            palette.setColor(QPalette.ColorGroup.Disabled, key, QColor("#717b80"))
        self.widget.setPalette(palette)
        self.widget.setStyleSheet(self.styles)


def apply_surface_theme(widget: QWidget, extra_stylesheet: str = "") -> None:
    """Style a window and its children while leaving the transparent pet untouched."""
    _SurfaceAppearance(widget, extra_stylesheet)
