"""Fallback ordinary control window used when the system tray is unavailable."""

from __future__ import annotations

from PySide6.QtCore import QSize, Signal
from PySide6.QtGui import QCloseEvent, QHideEvent, QShowEvent
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from amadeus_desktop.ui.theme import apply_surface_theme
from amadeus_desktop.ui.tray import create_app_icon


class ControlWindow(QWidget):
    exit_requested = Signal()
    model_settings_requested = Signal()
    visibility_changed = Signal(bool)

    def __init__(self, *, tray_available: bool, status_message: str | None = None) -> None:
        super().__init__()
        self._tray_available = tray_available
        self._allow_close = False

        self.setWindowTitle("Amadeus")
        self.setMinimumSize(360, 180)

        mark = QLabel()
        icon = self.windowIcon()
        if icon.isNull():
            icon = create_app_icon()
        mark.setPixmap(icon.pixmap(QSize(40, 40), self.devicePixelRatioF()))
        title = QLabel("桌宠控制")
        title.setProperty("uiRole", "pageTitle")
        header = QHBoxLayout()
        header.setSpacing(12)
        header.addWidget(mark)
        header.addWidget(title, 1)

        status = QLabel(
            status_message
            or (
                "可从系统托盘重新打开桌宠。"
                if tray_available
                else "系统托盘不可用，可在此设置对话模型或退出。"
            )
        )
        status.setProperty("uiRole", "description")
        status.setWordWrap(True)

        self.model_settings_button = QPushButton("对话模型设置")
        self.model_settings_button.setProperty("variant", "primary")
        self.model_settings_button.clicked.connect(self.model_settings_requested.emit)

        self.hide_button = QPushButton("隐藏窗口")
        self.hide_button.setVisible(tray_available)
        self.hide_button.clicked.connect(self.hide)

        self.exit_button = QPushButton("退出 Amadeus")
        self.exit_button.clicked.connect(self.exit_requested.emit)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)
        layout.addLayout(header)
        layout.addWidget(status)
        layout.addStretch(1)
        actions = QHBoxLayout()
        actions.addWidget(self.model_settings_button)
        actions.addStretch(1)
        actions.addWidget(self.hide_button)
        actions.addWidget(self.exit_button)
        layout.addLayout(actions)
        apply_surface_theme(self)

    def show_and_activate(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def prepare_to_exit(self) -> None:
        self._allow_close = True

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt API name
        if self._allow_close:
            event.accept()
        elif self._tray_available:
            self.hide()
            event.ignore()
        else:
            self.exit_requested.emit()
            event.accept()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 - Qt API name
        super().showEvent(event)
        self.visibility_changed.emit(True)

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802 - Qt API name
        super().hideEvent(event)
        self.visibility_changed.emit(False)
