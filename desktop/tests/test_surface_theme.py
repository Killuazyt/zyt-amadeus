from types import SimpleNamespace

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QApplication, QWidget

from amadeus_desktop.ui.theme import ACCENT, apply_surface_theme


class ContrastHints(QObject):
    contrastPreferenceChanged = Signal(Qt.ContrastPreference)

    def __init__(self):
        super().__init__()
        self.preference = Qt.ContrastPreference.NoPreference

    def contrastPreference(self):
        return self.preference

    def change(self, preference):
        self.preference = preference
        self.contrastPreferenceChanged.emit(preference)


def test_window_follows_contrast_changes_without_styling_other_windows(qtbot, monkeypatch):
    hints = ContrastHints()
    monkeypatch.setattr(
        QApplication, "styleHints", lambda: SimpleNamespace(accessibility=lambda: hints)
    )
    panel = QWidget()
    other_window = QWidget()
    qtbot.addWidget(panel)
    qtbot.addWidget(other_window)
    original_palette = other_window.palette()
    apply_surface_theme(panel)
    highlight = QPalette.ColorRole.Highlight
    assert panel.palette().color(highlight).name() == ACCENT

    hints.change(Qt.ContrastPreference.HighContrast)
    assert panel.styleSheet() == ""
    assert panel.palette().color(highlight) == QApplication.palette().color(highlight)

    hints.change(Qt.ContrastPreference.NoPreference)
    assert panel.palette().color(highlight).name() == ACCENT
    assert panel.styleSheet()
    assert other_window.styleSheet() == ""
    assert other_window.palette() == original_palette
