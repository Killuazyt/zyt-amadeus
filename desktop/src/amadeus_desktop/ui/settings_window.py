"""Single-instance settings center for model profiles, voice, and visual controls."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, QRect, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QCursor,
    QFont,
    QFontDatabase,
    QHideEvent,
    QIcon,
    QIconEngine,
    QKeyEvent,
    QPainter,
    QPalette,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from amadeus_desktop.ui.diagnostics_page import DiagnosticsPage
from amadeus_desktop.ui.general_page import GeneralSettingsPage
from amadeus_desktop.ui.history_page import HistoryPage
from amadeus_desktop.ui.memory_page import MemoryPage
from amadeus_desktop.ui.persona_page import PersonaPage
from amadeus_desktop.ui.pet_settings_page import PetSettingsPage
from amadeus_desktop.ui.proactive_page import ProactivePage
from amadeus_desktop.ui.reminders_page import RemindersPage
from amadeus_desktop.ui.theme import apply_surface_theme, high_contrast
from amadeus_desktop.ui.tray import create_app_icon

_PAGE_SPECS = (
    ("general", "常规", "\ue713"),  # Setting
    ("pet", "桌宠", "\ue76e"),  # Emoji2
    ("model", "模型提供商", "\ue71b"),  # Link
    ("voice", "语音", "\ue720"),  # Microphone
    ("visual", "屏幕与相机", "\ue722"),  # Camera
    ("persona", "角色", "\ue77b"),  # Contact
    ("history", "聊天历史", "\ue81c"),  # History
    ("memory", "长期记忆", "\ue8f1"),  # Library
    ("reminders", "提醒", "\uea8f"),  # Ringer
    ("proactive", "主动互动", "\ue8f2"),  # ChatBubbles
    ("diagnostics", "诊断", "\ue9d9"),  # Diagnostic
)
_PAGE_NAMES = tuple(name for name, _label, _glyph in _PAGE_SPECS)
_PAGE_INDEX = {name: index for index, name in enumerate(_PAGE_NAMES)}
_WINDOW_FLAGS = (
    Qt.WindowType.Window
    | Qt.WindowType.WindowTitleHint
    | Qt.WindowType.WindowSystemMenuHint
    | Qt.WindowType.WindowMinimizeButtonHint
    | Qt.WindowType.WindowMaximizeButtonHint
    | Qt.WindowType.WindowCloseButtonHint
)


class _NavigationIcon(QIconEngine):
    """Draw the installed Windows symbol font directly at the requested icon size."""

    def __init__(self, family: str, glyph: str) -> None:
        super().__init__()
        self.family = family
        self.glyph = glyph

    def clone(self) -> QIconEngine:
        return _NavigationIcon(self.family, self.glyph)

    def paint(self, painter: QPainter, rect: QRect, mode: QIcon.Mode, state: QIcon.State) -> None:
        selected = mode == QIcon.Mode.Selected
        if high_contrast():
            role = QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text
            color = QApplication.palette().color(role)
        else:
            color = QColor("#ffffff" if selected else "#c6d4dd")
        font = QFont(self.family)
        font.setPixelSize(min(rect.width(), rect.height()))
        painter.save()
        painter.setFont(font)
        painter.setPen(color)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.glyph)
        painter.restore()


class _CurrentPageStack(QStackedWidget):
    """Size the shell from the visible page instead of every hidden page."""

    def __init__(self) -> None:
        super().__init__()
        self.setContentsMargins(13, 11, 13, 5)
        self.currentChanged.connect(self._refresh_size_hint)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API name
        current = self.currentWidget()
        if current is None:
            return super().sizeHint()
        hint = current.sizeHint()
        return self._with_margins(hint) if hint.isValid() else super().sizeHint()

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt API name
        current = self.currentWidget()
        if current is None:
            return super().minimumSizeHint()
        hint = current.minimumSizeHint()
        return self._with_margins(hint) if hint.isValid() else super().minimumSizeHint()

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt API name
        # Wrapped labels inside scrolled pages can report the entire document height.
        # The native frame may use that hint as its minimum height during a resize.
        return False

    def heightForWidth(self, _width: int) -> int:  # noqa: N802 - Qt API name
        return -1

    def _with_margins(self, page_size: QSize) -> QSize:
        edges = self.contentsMargins()
        return page_size + QSize(edges.left() + edges.right(), edges.top() + edges.bottom())

    @Slot(int)
    def _refresh_size_hint(self, _index: int) -> None:
        self.updateGeometry()


class SettingsWindow(QDialog):
    """Reusable non-modal settings center; its owner retains the single instance."""

    page_changed = Signal(str)
    visibility_changed = Signal(bool)

    def __init__(
        self,
        model_page: QWidget,
        *,
        voice_page: QWidget | None = None,
        visual_page: QWidget | None = None,
        general_page: GeneralSettingsPage | None = None,
        pet_page: PetSettingsPage | None = None,
        persona_page: PersonaPage | None = None,
        history_page: HistoryPage | None = None,
        memory_page: MemoryPage | None = None,
        reminders_page: RemindersPage | None = None,
        proactive_page: ProactivePage | None = None,
        diagnostics_page: DiagnosticsPage | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("settingsWindow")
        self.setWindowTitle("Amadeus 设置")
        # Keep this as an ordinary taskbar window with explicit native controls;
        # QDialog's platform-default hints do not include that complete contract.
        self.setWindowFlags(_WINDOW_FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setModal(False)
        self.resize(1080, 760)
        self.setMinimumSize(680, 440)
        self._activation_generation = 0

        self.general_page = general_page or GeneralSettingsPage()
        self.pet_page = pet_page or PetSettingsPage()
        self.model_page = model_page
        self.voice_page = voice_page or QWidget()
        self.visual_page = visual_page or QWidget()
        self.persona_page = persona_page or PersonaPage()
        self.history_page = history_page or HistoryPage()
        self.memory_page = memory_page or MemoryPage()
        self.reminders_page = reminders_page or RemindersPage()
        self.proactive_page = proactive_page or ProactivePage()
        self.diagnostics_page = diagnostics_page or DiagnosticsPage()
        self._pages: tuple[QWidget, ...] = (
            self.general_page,
            self.pet_page,
            self.model_page,
            self.voice_page,
            self.visual_page,
            self.persona_page,
            self.history_page,
            self.memory_page,
            self.reminders_page,
            self.proactive_page,
            self.diagnostics_page,
        )
        for page in self._pages:
            self._prepare_embedded_page(page)

        rail = QWidget()
        rail.setObjectName("settingsRail")
        rail.setFixedWidth(178)
        mark = QLabel()
        mark.setObjectName("settingsBrandMark")
        mark.setFixedSize(38, 38)
        icon = QApplication.windowIcon()
        if icon.isNull():
            icon = create_app_icon()
        mark.setPixmap(icon.pixmap(mark.size(), 3.0))
        brand = QLabel("Amadeus")
        brand.setObjectName("settingsBrand")
        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(6, 0, 0, 0)
        brand_row.setSpacing(10)
        brand_row.addWidget(mark)
        brand_row.addWidget(brand, 1)

        self.navigation = QListWidget()
        self.navigation.setObjectName("settingsNavigation")
        self.navigation.setAccessibleName("设置页面")
        self.navigation.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.navigation.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.navigation.setIconSize(QSize(17, 17))
        self.navigation.setSpacing(2)
        families = QFontDatabase.families()
        symbol_font = next(
            (
                family
                for family in ("Segoe Fluent Icons", "Segoe MDL2 Assets")
                if family in families
            ),
            None,
        )
        for name, label, glyph in _PAGE_SPECS:
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, name)
            item.setSizeHint(QSize(0, 36))
            if symbol_font is not None:
                item.setIcon(QIcon(_NavigationIcon(symbol_font, glyph)))
            self.navigation.addItem(item)
        rail_layout = QVBoxLayout(rail)
        rail_layout.setContentsMargins(10, 22, 10, 12)
        rail_layout.setSpacing(20)
        rail_layout.addLayout(brand_row)
        rail_layout.addWidget(self.navigation, 1)

        self.stack = _CurrentPageStack()
        self.stack.setObjectName("settingsPages")
        for page in self._pages:
            self.stack.addWidget(page)

        self.close_button = QPushButton("关闭")
        self.close_button.setObjectName("settingsClose")
        self.close_button.clicked.connect(self.close)
        footer_panel = QWidget()
        footer_panel.setObjectName("settingsFooter")
        footer = QHBoxLayout(footer_panel)
        footer.setContentsMargins(22, 8, 22, 8)
        footer.addStretch(1)
        footer.addWidget(self.close_button)

        workspace = QWidget()
        workspace.setObjectName("settingsWorkspace")
        content = QVBoxLayout(workspace)
        content.setSpacing(0)
        content.setContentsMargins(0, 0, 0, 0)
        content.addWidget(self.stack, 1)
        content.addWidget(footer_panel)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(rail)
        layout.addWidget(workspace, 1)
        apply_surface_theme(self)

        embedded_close = getattr(self.model_page, "close_button", None)
        if isinstance(embedded_close, QWidget):
            embedded_close.hide()

        self.navigation.currentRowChanged.connect(self._on_page_changed)
        self.navigation.setCurrentRow(0)
        for child in self.findChildren(QWidget):
            child.installEventFilter(self)

    @property
    def current_page(self) -> str:
        index = self.stack.currentIndex()
        return _PAGE_NAMES[index] if 0 <= index < len(_PAGE_NAMES) else "general"

    @property
    def page_names(self) -> tuple[str, ...]:
        return _PAGE_NAMES

    def page(self, name: str) -> QWidget:
        try:
            return self._pages[_PAGE_INDEX[name]]
        except KeyError:
            raise ValueError(f"Unsupported settings page: {name!r}") from None

    def show_page(self, page: str) -> None:
        try:
            index = _PAGE_INDEX[page]
        except KeyError:
            raise ValueError(f"Unsupported settings page: {page!r}") from None
        self.navigation.setCurrentRow(index)
        self.stack.setCurrentIndex(index)

    def show_and_activate(self, page: str | None = None) -> None:
        if page is not None:
            self.show_page(page)
        normal_geometry = self.normalGeometry()
        if (
            self.isMinimized() or self.isMaximized() or self.isFullScreen()
        ) and normal_geometry.isValid():
            preferred_size = QSize(normal_geometry.size())
        else:
            preferred_size = QSize(self.size())
        current_widget = self.stack.currentWidget()
        if current_widget is not None:
            current_widget.ensurePolished()
            current_widget.show()
        self.ensurePolished()
        layout = self.layout()
        if layout is not None:
            layout.activate()
        self._activation_generation += 1
        generation = self._activation_generation
        self.showNormal()
        self._finish_activation(generation, preferred_size)
        QTimer.singleShot(
            0,
            self,
            lambda: self._finish_activation(generation, preferred_size),
        )

    def shutdown(self, wait_ms: int = 2_000) -> bool:
        """Cancel optional embedded background work before application shutdown."""

        clean = True
        for page in self._pages:
            callback = getattr(page, "shutdown", None)
            if not callable(callback):
                continue
            clean = _call_shutdown(callback, wait_ms) and clean
        self.hide()
        return clean

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt API name
        self._cancel_embedded_transient_work()
        self.hide()
        event.ignore()

    def reject(self) -> None:
        """Escape and close hide rather than destroy the shared settings instance."""

        self._cancel_embedded_transient_work()
        self.hide()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 - Qt API name
        super().showEvent(event)
        self.visibility_changed.emit(True)

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802 - Qt API name
        super().hideEvent(event)
        self.visibility_changed.emit(False)

    def eventFilter(self, watched: object, event: QEvent) -> bool:  # noqa: N802 - Qt API name
        if (
            event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and event.key() == Qt.Key.Key_Escape
        ):
            self.reject()
            event.accept()
            return True
        return super().eventFilter(watched, event)

    @Slot(int)
    def _on_page_changed(self, index: int) -> None:
        if not 0 <= index < len(_PAGE_NAMES):
            return
        self.stack.setCurrentIndex(index)
        self.page_changed.emit(_PAGE_NAMES[index])

    def _cancel_embedded_transient_work(self) -> None:
        cancel = getattr(self.model_page, "cancel_test", None)
        if callable(cancel):
            cancel()
        for page in self._pages:
            cancel_transient = getattr(page, "cancel_transient_work", None)
            if callable(cancel_transient):
                cancel_transient()

    @staticmethod
    def _prepare_embedded_page(page: QWidget) -> None:
        page.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout = page.layout()
        if layout is not None and 0 < layout.spacing() < 9:
            layout.setSpacing(9)

    def _finish_activation(self, generation: int, preferred_size: QSize) -> None:
        """Reconcile the native frame after Qt's deferred first layout pass."""

        if generation != self._activation_generation or not self.isVisible():
            return
        self._fit_to_available_screen(preferred_size)
        current_widget = self.stack.currentWidget()
        if current_widget is not None:
            current_widget.show()
            current_widget.update()
        self.stack.show()
        self.stack.update()
        self.update()
        self.raise_()
        self.activateWindow()

    def _fit_to_available_screen(self, preferred_size: QSize | None = None) -> None:
        """Keep the complete native frame reachable on the active work area."""

        screen = QApplication.screenAt(QCursor.pos()) or self.screen()
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is None:
            return

        available = screen.availableGeometry()
        if available.isEmpty():
            return

        target_size = QSize(preferred_size or self.size())
        frame = self.frameGeometry()
        frame_extra_width = max(0, frame.width() - self.width())
        frame_extra_height = max(0, frame.height() - self.height())
        maximum_client_width = max(1, available.width() - frame_extra_width)
        maximum_client_height = max(1, available.height() - frame_extra_height)
        self.resize(
            min(target_size.width(), maximum_client_width),
            min(target_size.height(), maximum_client_height),
        )
        frame = self.frameGeometry()
        if not frame.intersects(available):
            target_x = available.x() + max(0, (available.width() - frame.width()) // 2)
            target_y = available.y() + max(0, (available.height() - frame.height()) // 2)
        else:
            target_x = min(
                max(frame.x(), available.x()),
                available.x() + max(0, available.width() - frame.width()),
            )
            target_y = min(
                max(frame.y(), available.y()),
                available.y() + max(0, available.height() - frame.height()),
            )
        self.move(
            self.x() + target_x - frame.x(),
            self.y() + target_y - frame.y(),
        )


def _call_shutdown(callback: Callable[..., object], wait_ms: int) -> bool:
    try:
        result = callback(wait_ms=wait_ms)
    except TypeError:
        result = callback()
    return result is not False
