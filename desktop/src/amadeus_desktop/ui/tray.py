"""P7I system tray menu, reminder notifications, and state synchronization."""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum
from pathlib import Path

from PySide6.QtCore import QObject, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from amadeus_desktop.ui.theme import apply_surface_theme


class NotificationSubmissionResult(StrEnum):
    SUBMITTED = "submitted"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"


def create_app_icon() -> QIcon:
    """Load the pinned Kurisu application icon, with a safe generic fallback."""

    try:
        payload = (
            Path(__file__).resolve().parents[1] / "resources" / "app_icon" / "amadeus-kurisu.png"
        ).read_bytes()
    except OSError:
        return _create_fallback_icon()

    pixmap = QPixmap()
    if pixmap.loadFromData(payload):
        return QIcon(pixmap)
    return _create_fallback_icon()


def _create_fallback_icon() -> QIcon:
    """Keep lifecycle controls usable if the packaged icon is unavailable."""

    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor("#111827"))
    painter.setPen(QColor("#22d3ee"))
    painter.drawEllipse(4, 4, 56, 56)
    font = QFont()
    font.setBold(True)
    font.setPixelSize(34)
    painter.setFont(font)
    painter.setPen(QColor("#67e8f9"))
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "A")
    painter.end()
    return QIcon(pixmap)


class TrayController(QObject):
    """Own the P7I tray menu and expose intent-only signals."""

    toggle_requested = Signal()
    open_chat_requested = Signal()
    memory_requested = Signal()
    reminders_requested = Signal()
    settings_requested = Signal()
    always_on_top_changed = Signal(bool)
    pause_proactive_today_changed = Signal(bool)
    launch_at_login_changed = Signal(bool)
    exit_requested = Signal()
    notification_clicked = Signal(object)

    # Transitional P5 signal names remain available until controller composition is
    # switched atomically to the P6 entry points.
    show_requested = Signal()
    model_settings_requested = Signal()

    def __init__(
        self,
        *,
        system_tray_factory: Callable[[QIcon, QObject], QSystemTrayIcon] = QSystemTrayIcon,
    ) -> None:
        super().__init__()
        self._closed = False
        self._notification_payload: object | None = None
        self._menu = QMenu()
        apply_surface_theme(self._menu)

        # Product order is intentionally exact; do not insert separators or placeholders.
        self.toggle_action = self._menu.addAction("隐藏宠物")
        self.open_chat_action = self._menu.addAction("打开对话")
        self.memory_action = self._menu.addAction("记忆管理…")
        self.reminders_action = self._menu.addAction("提醒…")
        self.settings_action = self._menu.addAction("设置…")
        self.always_on_top_action = self._checkable_action("始终置顶")
        self.pause_proactive_today_action = self._checkable_action("今天暂停主动互动")
        self.launch_at_login_action = self._checkable_action("开机启动")
        self.exit_action = self._menu.addAction("退出")

        # The old action attribute is retained as a strict alias, not a tenth item.
        self.model_settings_action = self.settings_action

        self._tray = system_tray_factory(create_app_icon(), self)
        self._tray.setToolTip("Amadeus")
        self._tray.setContextMenu(self._menu)

        self.toggle_action.triggered.connect(self.toggle_requested.emit)
        self.open_chat_action.triggered.connect(self.open_chat_requested.emit)
        self.memory_action.triggered.connect(self.memory_requested.emit)
        self.reminders_action.triggered.connect(self.reminders_requested.emit)
        self.settings_action.triggered.connect(self._request_settings)
        self.always_on_top_action.toggled.connect(self.always_on_top_changed.emit)
        self.pause_proactive_today_action.toggled.connect(self.pause_proactive_today_changed.emit)
        self.launch_at_login_action.toggled.connect(self.launch_at_login_changed.emit)
        self.exit_action.triggered.connect(self.exit_requested.emit)
        self._tray.activated.connect(self._on_activated)
        self._tray.messageClicked.connect(self._on_notification_clicked)

    @property
    def is_visible(self) -> bool:
        return self._tray.isVisible()

    @property
    def actions(self) -> tuple[QAction, ...]:
        return tuple(self._menu.actions())

    def show(self) -> None:
        self._tray.show()

    def hide(self) -> None:
        self._tray.hide()

    def close(self) -> None:
        """Detach native tray/menu resources in a deterministic order."""

        if self._closed:
            return
        self._closed = True
        self._tray.hide()
        self._tray.setContextMenu(None)
        self._menu.close()

    def set_pet_visible(self, visible: bool) -> None:
        self.toggle_action.setText("隐藏宠物" if visible else "显示宠物")

    def set_always_on_top(self, enabled: bool) -> None:
        _set_checked(self.always_on_top_action, enabled)

    def set_proactive_paused_today(self, paused: bool) -> None:
        _set_checked(self.pause_proactive_today_action, paused)

    def set_launch_at_login(self, enabled: bool) -> None:
        _set_checked(self.launch_at_login_action, enabled)

    def set_reminder_outstanding_count(self, count: int) -> None:
        normalized = max(0, int(count))
        self.reminders_action.setText(f"提醒（{normalized}）…" if normalized else "提醒…")

    def notify_reminder(
        self,
        title: str,
        body: str,
        payload: object,
    ) -> NotificationSubmissionResult:
        """Submit one privacy-safe tray notification and retain its click target."""

        if self._closed or not self._tray.isVisible():
            return NotificationSubmissionResult.UNAVAILABLE
        try:
            self._notification_payload = payload
            self._tray.showMessage(
                str(title),
                str(body),
                QSystemTrayIcon.MessageIcon.Information,
                10_000,
            )
        except (RuntimeError, TypeError):
            self._notification_payload = None
            return NotificationSubmissionResult.FAILED
        return NotificationSubmissionResult.SUBMITTED

    def apply_state(
        self,
        *,
        pet_visible: bool,
        always_on_top: bool,
        proactive_paused_today: bool,
        launch_at_login: bool,
    ) -> None:
        """Synchronize all check states without reporting them as user input."""

        self.set_pet_visible(pet_visible)
        self.set_always_on_top(always_on_top)
        self.set_proactive_paused_today(proactive_paused_today)
        self.set_launch_at_login(launch_at_login)

    def _checkable_action(self, text: str) -> QAction:
        action = self._menu.addAction(text)
        action.setCheckable(True)
        return action

    def _request_settings(self) -> None:
        self.settings_requested.emit()
        self.model_settings_requested.emit()

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.open_chat_requested.emit()
            self.show_requested.emit()

    def _on_notification_clicked(self) -> None:
        payload = self._notification_payload
        self._notification_payload = None
        if payload is not None:
            self.notification_clicked.emit(payload)


def _set_checked(action: QAction, checked: bool) -> None:
    with QSignalBlocker(action):
        action.setChecked(bool(checked))
