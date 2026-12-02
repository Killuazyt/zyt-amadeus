"""Focusable, pet-attached chat panel for the P4 conversation flow."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QDate,
    QDateTime,
    QEvent,
    QRect,
    QSignalBlocker,
    QSize,
    Qt,
    QTime,
    QTimer,
    QTimeZone,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QCloseEvent,
    QDragEnterEvent,
    QDropEvent,
    QHideEvent,
    QImage,
    QImageReader,
    QKeyEvent,
    QKeySequence,
    QPainter,
    QPaintEvent,
    QPixmap,
    QResizeEvent,
    QShortcut,
    QShowEvent,
    QTextOption,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QStyleOption,
    QTextEdit,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from amadeus_desktop.chat_geometry import compact_panel_size
from amadeus_desktop.chat_models import AttachmentKind, AttachmentSnapshot, AttachmentSource
from amadeus_desktop.focus_mode import FOCUS_STATUS_TOOLTIP
from amadeus_desktop.storage_models import (
    TemporalCommitment,
    TemporalCommitmentKind,
    TemporalCommitmentStatus,
)
from amadeus_desktop.temporal_commitments import TemporalDraftSpec
from amadeus_desktop.temporal_parser import resolve_system_wall_time
from amadeus_desktop.ui.conversation_time import conversation_time
from amadeus_desktop.ui.theme import apply_surface_theme
from amadeus_desktop.ui.tray import create_app_icon

_ACTIVE_STATES = {"sending", "waiting_first_chunk", "streaming"}
_STATE_PRESENTATION = {
    "idle": ("就绪", "neutral"),
    "sending": ("正在发送…", "working"),
    "waiting_first_chunk": ("正在等待回复…", "working"),
    "streaming": ("正在回复…", "working"),
    "completed": ("回复完成", "success"),
    "stopped": ("已停止，已保留收到的内容", "neutral"),
    "failed": ("回复失败，可重试本轮对话", "error"),
}
_STATUS_PRESENTATION = {
    "pending": "等待中",
    "sending": "正在发送",
    "streaming": "正在回复",
    "completed": "已完成",
    "stopped": "用户已停止",
    "cancelled": "用户已停止",
    "canceled": "用户已停止",
    "user_stopped": "用户已停止",
    "failed": "回复失败",
    "error": "回复失败",
}


class ReminderConfirmationCard(QFrame):
    """Persisted, editable confirmation boundary for one local time commitment."""

    save_requested = Signal(str, object)
    cancel_requested = Signal(str)
    open_requested = Signal(str)

    def __init__(self, commitment: TemporalCommitment) -> None:
        super().__init__()
        self.commitment_id = commitment.commitment_id
        version = commitment.current_version
        terminal = commitment.status in {
            TemporalCommitmentStatus.COMPLETED,
            TemporalCommitmentStatus.CANCELLED,
        }
        self.setObjectName("reminderConfirmationCard")

        self.kind = QComboBox()
        self.kind.setAccessibleName("提醒类型")
        self.kind.addItem("精确提醒", TemporalCommitmentKind.REMINDER.value)
        self.kind.addItem("定时跟进", TemporalCommitmentKind.SCHEDULED_FOLLOWUP.value)
        self.kind.setCurrentIndex(max(0, self.kind.findData(version.kind.value)))
        self.content = QPlainTextEdit(version.content)
        self.content.setObjectName("reminderCardContent")
        self.content.setMaximumHeight(74)
        self.content.setPlaceholderText("提醒内容，最多 500 字")
        self.due = QDateTimeEdit()
        self.due.setAccessibleName("提醒日期")
        self.due.setTimeZone(QTimeZone.utc())
        self.due.setCalendarPopup(True)
        self.due.setDisplayFormat("yyyy-MM-dd")
        self._version = version
        self._displayed_wall: datetime | None = None
        if version.due_at_utc is None:
            current = QDateTime.currentDateTime()
            self.due.setMinimumDateTime(QDateTime(current.date(), current.time(), QTimeZone.utc()))
            self.due.setSpecialValueText("请选择时间")
            self.due.setDateTime(self.due.minimumDateTime())
        else:
            local = version.due_at_utc.astimezone()
            self._displayed_wall = local.replace(tzinfo=None, microsecond=0)
            self.due.setDateTime(
                QDateTime(
                    QDate(local.year, local.month, local.day),
                    QTime(local.hour, local.minute, local.second),
                    QTimeZone.utc(),
                )
            )
        self.time = QTimeEdit(self.due.time())
        self.time.setAccessibleName("提醒的本地时间")
        self.time.setDisplayFormat("HH:mm:ss")
        self.due.timeChanged.connect(self.time.setTime)
        self.time.timeChanged.connect(self._set_wall_time)
        self.show_content = QCheckBox("仅此条通知显示正文")
        self.show_content.setToolTip("仅允许当前提醒在系统通知中显示正文")
        self.show_content.setChecked(version.show_content)
        self.timezone = QLabel(_temporal_timezone_text(commitment))
        self.timezone.setObjectName("reminderCardTimezone")
        self.timezone.setWordWrap(True)
        self.state = QLabel(f"状态：{_temporal_status_text(commitment.status)}")
        self.state.setObjectName("reminderCardState")
        self.state.setWordWrap(True)

        self.save_button = QPushButton(
            "确认并安排"
            if commitment.status is TemporalCommitmentStatus.DRAFT
            else "保存并重新安排"
        )
        self.save_button.setProperty("variant", "primary")
        self.cancel_button = QPushButton("取消")
        self.open_button = QPushButton("打开提醒页")
        self.save_button.clicked.connect(self._save)
        self.cancel_button.clicked.connect(lambda: self.cancel_requested.emit(self.commitment_id))
        self.open_button.clicked.connect(lambda: self.open_requested.emit(self.commitment_id))

        editable = not terminal
        for control in (self.kind, self.content, self.due, self.time, self.show_content):
            control.setEnabled(editable)
        self.save_button.setEnabled(editable)
        self.cancel_button.setEnabled(editable)

        schedule = QFormLayout()
        schedule.setContentsMargins(0, 0, 0, 0)
        schedule.setHorizontalSpacing(5)
        schedule.setVerticalSpacing(4)
        schedule.addRow("类型", self.kind)
        schedule.addRow("日期", self.due)
        schedule.addRow("时间", self.time)
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.addWidget(self.cancel_button)
        actions.addWidget(self.open_button)
        actions.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(5)
        layout.addLayout(schedule)
        layout.addWidget(self.content)
        layout.addWidget(self.show_content)
        layout.addWidget(self.timezone)
        layout.addWidget(self.state)
        layout.addWidget(self.save_button)
        layout.addLayout(actions)

    def _set_wall_time(self, value: QTime) -> None:
        self.due.setTime(value)
        # The date control may clamp a time on the earliest selectable day.
        with QSignalBlocker(self.time):
            self.time.setTime(self.due.time())

    def _save(self) -> None:
        content = self.content.toPlainText().strip()
        if not content or len(content) > 500:
            self.state.setText("状态：内容须为 1–500 字。")
            return
        qvalue = self.due.dateTime()
        if self._version.due_at_utc is None and qvalue == self.due.minimumDateTime():
            self.state.setText("状态：请选择具体的未来时间。")
            return
        wall = datetime(
            qvalue.date().year(),
            qvalue.date().month(),
            qvalue.date().day(),
            qvalue.time().hour(),
            qvalue.time().minute(),
            qvalue.time().second(),
        )
        if self._displayed_wall == wall and self._version.due_at_utc is not None:
            due = self._version.due_at_utc
            original = self._version.original_local_time
            name = self._version.timezone_name
            offset = self._version.utc_offset_minutes
        else:
            local_due = resolve_system_wall_time(wall)
            if local_due is None:
                self.state.setText("状态：这个本地时间无法唯一确定，请重新选择。")
                return
            due = local_due.astimezone(UTC)
            original = local_due.isoformat(timespec="seconds")
            name = getattr(local_due.tzinfo, "key", None) or local_due.tzname() or "local"
            offset = round(local_due.utcoffset().total_seconds() / 60)
        if due <= datetime.now(UTC):
            self.state.setText("状态：请选择未来时间。")
            return
        spec = TemporalDraftSpec(
            TemporalCommitmentKind(str(self.kind.currentData())),
            content,
            due,
            original,
            name,
            offset,
            self.show_content.isChecked(),
        )
        self.save_requested.emit(self.commitment_id, spec)


class ChatInput(QPlainTextEdit):
    """Multiline editor whose unmodified Enter key requests a send."""

    send_key_pressed = Signal()
    image_paste_requested = Signal(object)
    files_paste_requested = Signal(object)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt API name
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                super().keyPressEvent(event)
            else:
                self.send_key_pressed.emit()
                event.accept()
            return
        super().keyPressEvent(event)

    def insertFromMimeData(self, source) -> None:  # noqa: N802 - Qt API name
        if source.hasImage():
            image = source.imageData()
            if isinstance(image, QImage) and not image.isNull():
                self.image_paste_requested.emit(image)
                return
        if source.hasUrls():
            paths = tuple(url.toLocalFile() for url in source.urls() if url.isLocalFile())
            if paths:
                self.files_paste_requested.emit(paths)
                return
        super().insertFromMimeData(source)


class MessageBubble(QFrame):
    """One selectable message plus its terminal status and retry action."""

    retry_clicked = Signal(str)
    companion_cue_clicked = Signal(str)
    temporal_save_requested = Signal(str, object)
    temporal_cancel_requested = Signal(str)
    temporal_open_requested = Signal(str)

    def __init__(
        self,
        message_id: str,
        role: str,
        text: str,
        *,
        status: str | None = None,
        retryable: bool = False,
        retry_id: str | None = None,
        attachments: tuple[AttachmentSnapshot, ...] = (),
        attachment_root: Path | None = None,
        input_modality: object = "text",
        companion_cue_id: str | None = None,
        companion_source_label: str | None = None,
        temporal_commitment: TemporalCommitment | None = None,
    ) -> None:
        super().__init__()
        self.message_id = message_id
        self.role = role
        self.retry_id = retry_id or message_id
        self._text = text
        self._available_width = 0
        self._retryable = retryable
        self._attachments = tuple(attachments)
        self._attachment_root = attachment_root
        self.companion_cue_id = companion_cue_id
        self.temporal_commitment = temporal_commitment

        self.setObjectName("userBubble" if role == "user" else "assistantBubble")
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum)

        modality = _enum_text(input_modality).lower()
        role_label = QLabel(
            ("你 · 语音转写" if modality == "voice" else "你") if role == "user" else "Amadeus"
        )
        role_label.setObjectName("messageRole")

        self.text_view = QTextEdit()
        self.text_view.setObjectName("messageText")
        self.text_view.setReadOnly(True)
        self.text_view.setUndoRedoEnabled(False)
        self.text_view.setFrameShape(QFrame.Shape.NoFrame)
        self.text_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.text_view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.text_view.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self.text_view.setWordWrapMode(QTextOption.WrapMode.WrapAnywhere)
        self.text_view.document().setDocumentMargin(0)

        self.status_label = QLabel()
        self.status_label.setObjectName("messageStatus")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.status_label.setWordWrap(True)
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)

        self.attachment_container = QWidget()
        self.attachment_container.setObjectName("messageAttachments")
        self.attachment_layout = QVBoxLayout(self.attachment_container)
        self.attachment_layout.setContentsMargins(0, 0, 0, 0)
        self.attachment_layout.setSpacing(4)

        self.retry_button = QPushButton("重试")
        self.retry_button.setObjectName("retryButton")
        self.retry_button.setAutoDefault(False)
        self.retry_button.clicked.connect(self._emit_retry)
        self.source_button = QPushButton(
            f"基于：{companion_source_label}" if companion_source_label else ""
        )
        self.source_button.setObjectName("companionCueSource")
        self.source_button.setAutoDefault(False)
        self.source_button.setVisible(
            bool(companion_cue_id and companion_source_label and role == "assistant")
        )
        self.source_button.clicked.connect(self._emit_companion_cue)

        self.message_actions = QWidget()
        footer = QHBoxLayout(self.message_actions)
        footer.setContentsMargins(0, 0, 0, 0)
        footer.addWidget(self.source_button, 0)
        footer.addWidget(self.retry_button, 0)
        footer.addStretch(1)

        heading = QHBoxLayout()
        heading.addWidget(role_label)
        heading.addStretch(1)
        heading.addWidget(self.status_label)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(5)
        layout.addLayout(heading)
        layout.addWidget(self.attachment_container)
        layout.addWidget(self.text_view)
        self.temporal_card: ReminderConfirmationCard | None = None
        if temporal_commitment is not None and role == "assistant":
            self.temporal_card = ReminderConfirmationCard(temporal_commitment)
            self.temporal_card.save_requested.connect(self.temporal_save_requested.emit)
            self.temporal_card.cancel_requested.connect(self.temporal_cancel_requested.emit)
            self.temporal_card.open_requested.connect(self.temporal_open_requested.emit)
            layout.addWidget(self.temporal_card)
        layout.addWidget(self.message_actions)

        self.set_attachments(self._attachments)
        self.set_message(text, status=status, retryable=retryable)

    @property
    def text(self) -> str:
        return self._text

    def set_message(
        self,
        text: str,
        *,
        status: str | None = None,
        retryable: bool = False,
        retry_id: str | None = None,
    ) -> None:
        self._text = text
        if retry_id is not None:
            self.retry_id = retry_id
        self.text_view.setPlainText(text or "…")
        presentation = _status_text(status)
        self.status_label.setText(presentation)
        self.status_label.setVisible(presentation not in {"", "已完成", "回复完成"})
        self._retryable = retryable
        self.retry_button.setVisible(retryable)
        self.message_actions.setVisible(retryable or not self.source_button.isHidden())
        self.set_bubble_width(self._available_width)

    def set_retry_enabled(self, enabled: bool) -> None:
        self.retry_button.setEnabled(self._retryable and enabled)

    def set_attachments(self, attachments: tuple[AttachmentSnapshot, ...]) -> None:
        self._attachments = tuple(attachments)
        while self.attachment_layout.count():
            item = self.attachment_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        for attachment in self._attachments:
            row = QWidget()
            row.setObjectName("messageAttachmentRow")
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(6)
            if attachment.kind is AttachmentKind.IMAGE:
                preview = QLabel()
                preview.setObjectName("attachmentThumbnail")
                preview.setFixedSize(72, 54)
                preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
                pixmap = self._attachment_pixmap(attachment)
                if pixmap is None:
                    preview.setText("图片")
                else:
                    preview.setPixmap(
                        pixmap.scaled(
                            preview.size(),
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation,
                        )
                    )
                row_layout.addWidget(preview)
            label = QLabel(
                f"{attachment.display_name}\n"
                f"{_format_bytes(attachment.size_bytes)} · "
                f"{_attachment_source_text(attachment.source)}"
                " · 已就绪"
                f"{' · 已截断' if attachment.text_truncated else ''}"
            )
            label.setObjectName("attachmentMetadata")
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            row_layout.addWidget(label, 1)
            self.attachment_layout.addWidget(row)
        self.attachment_container.setVisible(bool(self._attachments))
        self.set_bubble_width(self._available_width)

    def _attachment_pixmap(self, attachment: AttachmentSnapshot) -> QPixmap | None:
        if self._attachment_root is None:
            return None
        parts = attachment.relative_path.split("/")
        if any(part in {"", ".", ".."} for part in parts):
            return None
        try:
            root = self._attachment_root.resolve(strict=False)
            target = root.joinpath(*parts).resolve(strict=True)
            target.relative_to(root)
        except (OSError, ValueError):
            return None
        reader = QImageReader(str(target))
        reader.setAutoTransform(True)
        source_size = reader.size()
        if source_size.isValid():
            source_size.scale(QSize(144, 108), Qt.AspectRatioMode.KeepAspectRatio)
            reader.setScaledSize(source_size)
        image = reader.read()
        if image.isNull():
            return None
        return QPixmap.fromImage(image)

    def set_bubble_width(self, width: int) -> None:
        self._available_width = width
        if self.temporal_card is None:
            width -= 18
        if (
            self.role == "user"
            and not self._attachments
            and self.status_label.isHidden()
            and len(self._text) <= 64
        ):
            lines = self._text.splitlines() or [""]
            metrics = self.text_view.fontMetrics()
            content_width = max(metrics.horizontalAdvance(line) for line in lines)
            width = min(width, content_width + 28)
        self.setFixedWidth(max(120, width))
        self._update_text_height()

    def _update_text_height(self) -> None:
        available = max(20, self.width() - 24)
        self.text_view.setFixedWidth(available)
        self.text_view.document().setTextWidth(max(1, available - 2))
        document_height = math.ceil(self.text_view.document().size().height())
        self.text_view.setFixedHeight(max(22, document_height + 2))
        self.updateGeometry()

    def _emit_retry(self) -> None:
        self.retry_clicked.emit(self.retry_id)

    def _emit_companion_cue(self) -> None:
        if self.companion_cue_id:
            self.companion_cue_clicked.emit(self.companion_cue_id)


class ChatPanel(QWidget):
    """Compact independent tool window driven only by application-layer events."""

    send_requested = Signal(str)
    send_with_attachments_requested = Signal(str, object)
    attachment_paths_requested = Signal(object, object)
    attachment_image_requested = Signal(object, str, object)
    push_to_talk_pressed = Signal()
    push_to_talk_released = Signal()
    hands_free_requested = Signal(bool)
    voice_stop_requested = Signal()
    region_screenshot_requested = Signal()
    visual_source_requested = Signal(str)
    visual_stop_requested = Signal()
    privacy_mode_requested = Signal(bool)
    stop_requested = Signal()
    retry_requested = Signal(str)
    hide_requested = Signal()
    configure_requested = Signal()
    conversation_switch_requested = Signal(str)
    new_conversation_requested = Signal()
    history_requested = Signal()
    load_older_requested = Signal()
    companion_cue_requested = Signal(str)
    temporal_save_requested = Signal(str, object)
    temporal_cancel_requested = Signal(str)
    temporal_open_requested = Signal(str)
    visibility_changed = Signal(bool)

    def __init__(self, *, always_on_top: bool = True) -> None:
        self._always_on_top = bool(always_on_top)
        super().__init__(None, self._window_flags())
        self._conversation_active = False
        self._turn_locked = False
        self._stop_pending = False
        self._send_pending = False
        self._pending_send_text: str | None = None
        self._pending_send_attachments: tuple[AttachmentSnapshot, ...] = ()
        self._draft_attachments: list[AttachmentSnapshot] = []
        self._attachment_busy = False
        self._attachment_root: Path | None = None
        self._voice_available = False
        self._hands_free_available = False
        self._voice_state = "off"
        self._voice_notice = False
        self._visual_active = False
        self._privacy_mode = False
        self._messages: dict[str, MessageBubble] = {}
        self._message_order: list[str] = []
        self._following_latest = True
        self._bubble_resize_scheduled = False
        self._chat_enabled = True
        self._storage_ready = True
        self._provider_mode = "mock"
        self._has_older_messages = False
        self._loading_older_messages = False
        self._history_ready = False
        self._current_conversation_id: str | None = None
        self._conversation_switch_pending = False
        self._conversation_drafts: dict[str, str] = {}
        self._conversation_attachment_drafts: dict[str, tuple[AttachmentSnapshot, ...]] = {}

        self.setObjectName("chatPanel")
        self.setWindowTitle("Amadeus 对话")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAcceptDrops(True)
        self.resize(380, 560)
        apply_surface_theme(self, _PANEL_STYLESHEET)

        header_frame = QFrame()
        header_frame.setObjectName("chatHeader")
        portrait = QLabel()
        portrait.setObjectName("chatPortrait")
        icon = self.windowIcon()
        if icon.isNull():
            icon = create_app_icon()
        portrait.setPixmap(icon.pixmap(QSize(38, 38), self.devicePixelRatioF()))
        portrait.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title = QLabel("Amadeus")
        title.setObjectName("panelTitle")
        self.configure_button = QPushButton("模型")
        self.configure_button.setObjectName("configureButton")
        self.configure_button.setAccessibleName("打开对话模型设置")
        self.configure_button.setAutoDefault(False)
        self.configure_button.clicked.connect(self.configure_requested.emit)
        self.close_button = QPushButton("×")
        self.close_button.setObjectName("closeButton")
        self.close_button.setAccessibleName("收起聊天面板")
        self.close_button.setAutoDefault(False)
        self.close_button.clicked.connect(self._request_hide)

        self.provider_banner = QLabel("本地模拟模式 · 离线")
        self.provider_banner.setObjectName("providerBanner")
        self.provider_banner.setProperty("mode", "mock")
        self.provider_banner.setTextFormat(Qt.TextFormat.PlainText)
        self.provider_banner.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        # Kept as a compatibility alias for the P3 UI checks.
        self.mock_banner = self.provider_banner

        identity = QVBoxLayout()
        identity.setSpacing(1)
        identity.addWidget(title)
        identity.addWidget(self.provider_banner)
        header = QHBoxLayout(header_frame)
        header.setContentsMargins(14, 10, 10, 10)
        header.setSpacing(8)
        header.addWidget(portrait)
        header.addLayout(identity, 1)
        header.addWidget(self.configure_button)
        header.addWidget(self.close_button)

        self.conversation_combo = QComboBox()
        self.conversation_combo.setObjectName("conversationSelector")
        self.conversation_combo.setAccessibleName("切换当前会话")
        self.conversation_combo.setToolTip("选择要继续的聊天记录")
        self.conversation_combo.setMaxVisibleItems(12)
        self.conversation_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.conversation_combo.setMinimumContentsLength(6)
        self.conversation_combo.setPlaceholderText("当前会话")
        self.new_conversation_button = QPushButton("新会话")
        self.new_conversation_button.setObjectName("newConversationButton")
        self.new_conversation_button.setAccessibleName("新建会话")
        self.new_conversation_button.setAutoDefault(False)
        self.manage_history_button = QPushButton("历史")
        self.manage_history_button.setObjectName("manageHistoryButton")
        self.manage_history_button.setAccessibleName("管理全部聊天历史")
        self.manage_history_button.setAutoDefault(False)

        session_bar = QFrame()
        session_bar.setObjectName("chatSessionBar")
        conversation_bar = QHBoxLayout(session_bar)
        conversation_bar.setContentsMargins(12, 5, 12, 5)
        conversation_bar.setSpacing(6)
        conversation_bar.addWidget(self.conversation_combo, 1)
        conversation_bar.addWidget(self.new_conversation_button)
        conversation_bar.addWidget(self.manage_history_button)

        self.scroll_area = QScrollArea()
        self.scroll_area.setObjectName("messageScroll")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.viewport().installEventFilter(self)

        self.message_container = QWidget()
        self.message_container.setObjectName("messageContainer")
        self.message_layout = QVBoxLayout(self.message_container)
        self.message_layout.setContentsMargins(12, 12, 12, 12)
        self.message_layout.setSpacing(10)

        self.empty_state = QLabel("开始一段对话\n可以先在本地试聊。")
        self.empty_state.setObjectName("emptyState")
        self.empty_state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_state.setWordWrap(True)
        self.message_layout.addWidget(self.empty_state, 1)
        self.scroll_area.setWidget(self.message_container)

        self.latest_button = QPushButton("回到最新消息")
        self.latest_button.setAutoDefault(False)
        self.latest_button.hide()
        self.latest_button.clicked.connect(self._jump_to_latest)
        scroll_bar = self.scroll_area.verticalScrollBar()
        scroll_bar.valueChanged.connect(self._on_scroll_value_changed)
        scroll_bar.rangeChanged.connect(self._on_scroll_range_changed)

        self.status_label = QLabel("就绪")
        self.status_label.setObjectName("conversationStatus")
        self.status_label.setProperty("kind", "neutral")
        self.status_label.setAccessibleName("对话状态")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        self.status_label.hide()

        self.input = ChatInput()
        self.input.setObjectName("chatInput")
        self.input.setAccessibleName("聊天输入")
        self.input.setPlaceholderText("输入消息，Enter 发送，Shift+Enter 换行")
        self.input.setFixedHeight(66)
        self.input.send_key_pressed.connect(self._request_send)
        self.input.textChanged.connect(self._sync_action_enabled)
        self.input.image_paste_requested.connect(self._request_pasted_image)
        self.input.files_paste_requested.connect(
            lambda paths: self._request_attachment_paths(paths, AttachmentSource.CLIPBOARD)
        )

        self.attach_button = QPushButton("附件")
        self.attach_button.setObjectName("attachButton")
        self.attach_button.setAccessibleName("添加图片或文档附件")
        self.attach_button.setAutoDefault(False)
        self.attach_button.clicked.connect(self._choose_attachments)
        self.attachment_status = QLabel()
        self.attachment_status.setObjectName("attachmentStatus")
        self.attachment_status.setWordWrap(True)
        self.attachment_status.hide()
        self.attachment_list = QWidget()
        self.attachment_list.setObjectName("draftAttachments")
        self.attachment_list_layout = QVBoxLayout(self.attachment_list)
        self.attachment_list_layout.setContentsMargins(0, 0, 0, 0)
        self.attachment_list_layout.setSpacing(4)
        self.attachment_scroll = QScrollArea()
        self.attachment_scroll.setObjectName("draftScroll")
        self.attachment_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.attachment_scroll.setWidgetResizable(True)
        self.attachment_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.attachment_scroll.setWidget(self.attachment_list)
        self.attachment_scroll.hide()

        self.push_to_talk_button = QPushButton("按住说话")
        self.push_to_talk_button.setObjectName("pushToTalkButton")
        self.push_to_talk_button.setAccessibleName("按住说话，松开发送")
        self.push_to_talk_button.setAutoDefault(False)
        self.push_to_talk_button.pressed.connect(self.push_to_talk_pressed.emit)
        self.push_to_talk_button.released.connect(self.push_to_talk_released.emit)
        self.hands_free_button = QPushButton("免提")
        self.hands_free_button.setObjectName("handsFreeButton")
        self.hands_free_button.setCheckable(True)
        self.hands_free_button.setAutoDefault(False)
        self.hands_free_button.toggled.connect(self.hands_free_requested.emit)
        self.voice_stop_button = QPushButton("停止语音")
        self.voice_stop_button.setObjectName("voiceStopButton")
        self.voice_stop_button.setAutoDefault(False)
        self.voice_stop_button.clicked.connect(self.voice_stop_requested.emit)
        self.voice_status = QLabel("语音未配置")
        self.voice_status.setObjectName("voiceStatus")
        self.voice_status.setTextFormat(Qt.TextFormat.PlainText)
        self.voice_status.setWordWrap(True)
        voice_toolbar = QHBoxLayout()
        voice_toolbar.setContentsMargins(0, 0, 0, 0)
        voice_toolbar.setSpacing(5)
        voice_toolbar.addWidget(self.push_to_talk_button)
        voice_toolbar.addWidget(self.hands_free_button)
        voice_toolbar.addStretch(1)

        self.screenshot_button = QPushButton("截图")
        self.screenshot_button.setObjectName("screenshotButton")
        self.screenshot_button.setAutoDefault(False)
        self.screenshot_button.clicked.connect(self.region_screenshot_requested.emit)
        self.visual_source_combo = QComboBox()
        self.visual_source_combo.setObjectName("visualSourceCombo")
        self.visual_source_combo.addItem("共享屏幕", "screen")
        self.visual_source_combo.addItem("共享窗口", "window")
        self.visual_source_combo.addItem("共享相机", "camera")
        self.visual_start_button = QPushButton("开始共享")
        self.visual_start_button.setObjectName("visualStartButton")
        self.visual_start_button.setAutoDefault(False)
        self.visual_start_button.clicked.connect(
            lambda: self.visual_source_requested.emit(str(self.visual_source_combo.currentData()))
        )
        self.visual_stop_button = QPushButton("停止共享")
        self.visual_stop_button.setObjectName("visualStopButton")
        self.visual_stop_button.setAutoDefault(False)
        self.visual_stop_button.clicked.connect(self.visual_stop_requested.emit)
        self.privacy_button = QPushButton("隐私")
        self.privacy_button.setObjectName("privacyButton")
        self.privacy_button.setCheckable(True)
        self.privacy_button.setAccessibleName("隐私模式")
        self.privacy_button.setToolTip("暂停语音和视觉采集")
        self.privacy_button.setAutoDefault(False)
        self.privacy_button.toggled.connect(self.privacy_mode_requested.emit)
        self.visual_status = QLabel("视觉已关闭")
        self.visual_status.setObjectName("visualStatus")
        self.visual_status.setWordWrap(True)
        self.visual_status.setTextFormat(Qt.TextFormat.PlainText)
        visual_toolbar = QHBoxLayout()
        visual_toolbar.setContentsMargins(0, 0, 0, 0)
        visual_toolbar.setSpacing(5)
        visual_toolbar.addWidget(self.screenshot_button)
        visual_toolbar.addWidget(self.visual_source_combo, 1)
        visual_toolbar.addWidget(self.visual_start_button)

        self.media_tools = QFrame()
        self.media_tools.setObjectName("mediaTools")
        tools_layout = QVBoxLayout(self.media_tools)
        tools_layout.setContentsMargins(8, 6, 8, 6)
        tools_layout.setSpacing(4)
        tools_layout.addLayout(voice_toolbar)
        tools_layout.addLayout(visual_toolbar)
        self.media_tools_button = QPushButton("语音与共享")
        self.media_tools_button.setObjectName("mediaToolsButton")
        self.media_tools_button.setIconSize(QSize(12, 12))
        self.media_tools_button.setCheckable(True)
        self.media_tools_button.setAutoDefault(False)
        self.media_tools_button.setAccessibleName("展开或收起语音、截图与共享工具")
        self.media_tools_button.setToolTip("按住说话、免提、截图与实时共享")
        self.media_tools_button.toggled.connect(self._sync_media_presentation)

        self.action_button = QPushButton("发送")
        self.action_button.setObjectName("actionButton")
        self.action_button.setAutoDefault(False)
        self.action_button.clicked.connect(self._on_action_clicked)

        actions = QHBoxLayout()
        actions.setSpacing(4)
        actions.addWidget(self.attach_button)
        actions.addWidget(self.media_tools_button)
        actions.addWidget(self.privacy_button)
        actions.addStretch(1)
        actions.addWidget(self.action_button)

        composer_frame = QFrame()
        composer_frame.setObjectName("chatComposer")
        composer = QVBoxLayout(composer_frame)
        composer.setContentsMargins(12, 8, 12, 10)
        composer.setSpacing(5)
        composer.addWidget(self.status_label)
        composer.addWidget(self.media_tools)
        for indicator, stop in (
            (self.voice_status, self.voice_stop_button),
            (self.visual_status, self.visual_stop_button),
        ):
            activity = QHBoxLayout()
            activity.addWidget(indicator, 1)
            activity.addWidget(stop)
            composer.addLayout(activity)
        composer.addWidget(self.attachment_status)
        composer.addWidget(self.attachment_scroll)
        composer.addWidget(self.input)
        composer.addLayout(actions)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)
        layout.addWidget(header_frame)
        layout.addWidget(session_bar)
        layout.addWidget(self.scroll_area, 1)
        layout.addWidget(self.latest_button, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(composer_frame)

        self._escape_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._escape_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._escape_shortcut.activated.connect(self._request_hide)
        self.conversation_combo.activated.connect(self._request_conversation_switch)
        self.new_conversation_button.clicked.connect(self._request_new_conversation)
        self.manage_history_button.clicked.connect(self.history_requested.emit)
        self._sync_conversation_controls()
        self._sync_action_enabled()
        self.set_voice_available(False)
        self.set_visual_state(False, "", "")

    @property
    def conversation_active(self) -> bool:
        return self._conversation_active

    @property
    def always_on_top(self) -> bool:
        return self._always_on_top

    def set_always_on_top(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._always_on_top:
            return
        visible = self.isVisible()
        position = self.pos()
        self._always_on_top = enabled
        self.setWindowFlags(self._window_flags())
        self.move(position)
        if visible:
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self.show()
            self.raise_()
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)

    def _window_flags(self) -> Qt.WindowType:
        flags = Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
        if self._always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        return flags

    @property
    def message_ids(self) -> tuple[str, ...]:
        return tuple(self._message_order)

    def message_widget(self, message_id: str) -> MessageBubble | None:
        return self._messages.get(message_id)

    @property
    def draft_attachments(self) -> tuple[AttachmentSnapshot, ...]:
        return tuple(self._draft_attachments)

    def draft_attachment_paths(
        self,
        *,
        excluding_conversation_ids: tuple[str, ...] = (),
    ) -> tuple[str, ...]:
        excluded = set(excluding_conversation_ids)
        grouped = dict(self._conversation_attachment_drafts)
        if self._current_conversation_id is not None:
            grouped[self._current_conversation_id] = tuple(self._draft_attachments)
        return tuple(
            dict.fromkeys(
                attachment.relative_path
                for conversation_id, attachments in grouped.items()
                if conversation_id not in excluded
                for attachment in attachments
            )
        )

    def set_attachment_root(self, root: str | Path) -> None:
        self._attachment_root = Path(root)

    def discard_conversation_drafts(self, conversation_id: str | None = None) -> None:
        """Forget drafts after the backing conversations have been deleted or replaced."""
        if conversation_id is None:
            self._conversation_drafts.clear()
            self._conversation_attachment_drafts.clear()
        else:
            self._conversation_drafts.pop(conversation_id, None)
            self._conversation_attachment_drafts.pop(conversation_id, None)
        if conversation_id is None or conversation_id == self._current_conversation_id:
            self.input.clear()
            self.clear_draft_attachments()

    def set_attachment_processing(self, busy: bool) -> None:
        self._attachment_busy = bool(busy)
        self.attachment_status.setText("正在后台处理附件…" if busy else "")
        self.attachment_status.setVisible(busy)
        self._sync_action_enabled()
        self._sync_conversation_controls()

    def set_voice_available(
        self,
        available: bool,
        *,
        hands_free_available: bool = True,
    ) -> None:
        self._voice_available = bool(available)
        self._hands_free_available = bool(available and hands_free_available)
        self.push_to_talk_button.setEnabled(self._voice_available and not self._privacy_mode)
        self.hands_free_button.setEnabled(self._hands_free_available and not self._privacy_mode)
        if not self._voice_available:
            self.voice_status.setText("语音未配置")
            self._voice_notice = False
        elif self._voice_state == "off" and not self._voice_notice:
            self.voice_status.setText("语音已关闭")
        self._sync_media_presentation()

    def set_voice_state(self, state_object: object) -> None:
        state = str(getattr(state_object, "value", state_object))
        labels = {
            "off": "语音已关闭",
            "listening": "正在聆听",
            "capturing": "正在收音",
            "transcribing": "正在转写",
            "thinking": "正在思考",
            "speaking": "正在播音",
        }
        if state not in labels:
            return
        self._voice_state = state
        self._voice_notice = False
        self.voice_status.setText(labels[state])
        self.voice_status.setProperty("error", False)
        self.voice_status.setProperty("state", state)
        self.voice_status.style().unpolish(self.voice_status)
        self.voice_status.style().polish(self.voice_status)
        self.push_to_talk_button.setText("松开发送" if state == "capturing" else "按住说话")
        self._sync_media_presentation()

    def set_voice_status(self, message: str, error: bool = False) -> None:
        self._voice_notice = bool(message)
        self.voice_status.setText(str(message))
        self.voice_status.setProperty("error", bool(error))
        self.voice_status.style().unpolish(self.voice_status)
        self.voice_status.style().polish(self.voice_status)
        self._sync_media_presentation()

    def set_hands_free_checked(self, enabled: bool) -> None:
        blocked = self.hands_free_button.blockSignals(True)
        self.hands_free_button.setChecked(bool(enabled))
        self.hands_free_button.blockSignals(blocked)
        self._sync_media_presentation()

    def set_visual_state(self, active: bool, _kind: str, source_name: str) -> None:
        self._visual_active = bool(active)
        if active:
            self.visual_status.setText(f"正在共享 · {source_name}")
        else:
            self.visual_status.setText(
                "隐私模式：实时采集已停止" if self._privacy_mode else "视觉已关闭"
            )
        self.visual_status.setProperty("active", bool(active))
        self.visual_status.style().unpolish(self.visual_status)
        self.visual_status.style().polish(self.visual_status)
        self.visual_start_button.setEnabled(not active and not self._privacy_mode)
        self.visual_source_combo.setEnabled(not active and not self._privacy_mode)
        self.visual_stop_button.setEnabled(active)
        self._sync_media_presentation()

    def set_privacy_mode(self, enabled: bool) -> None:
        self._privacy_mode = bool(enabled)
        blocked = self.privacy_button.blockSignals(True)
        self.privacy_button.setChecked(self._privacy_mode)
        self.privacy_button.blockSignals(blocked)
        self.visual_start_button.setEnabled(not self._visual_active and not self._privacy_mode)
        self.visual_source_combo.setEnabled(not self._visual_active and not self._privacy_mode)
        self.screenshot_button.setEnabled(not self._privacy_mode)
        self.push_to_talk_button.setEnabled(self._voice_available and not self._privacy_mode)
        self.hands_free_button.setEnabled(self._hands_free_available and not self._privacy_mode)
        if not self._visual_active:
            self.visual_status.setText("隐私模式：实时采集已停止" if enabled else "视觉已关闭")
        self._sync_media_presentation()

    def _sync_media_presentation(self) -> None:
        expanded = self.media_tools_button.isChecked()
        arrow = QStyle.StandardPixmap.SP_ArrowUp if expanded else QStyle.StandardPixmap.SP_ArrowDown
        self.media_tools_button.setIcon(self.style().standardIcon(arrow))
        self.media_tools.setVisible(expanded)
        voice_active = self._voice_state != "off" or self.hands_free_button.isChecked()
        self.voice_status.setVisible(expanded or voice_active or self._voice_notice)
        self.voice_stop_button.setVisible(voice_active)
        self.voice_stop_button.setEnabled(self._voice_available and voice_active)
        self.visual_status.setVisible(self._visual_active or self._privacy_mode)
        self.visual_stop_button.setVisible(self._visual_active)

    def add_draft_attachment(self, attachment: AttachmentSnapshot) -> bool:
        if attachment.attachment_id in {
            existing.attachment_id for existing in self._draft_attachments
        }:
            return False
        candidates = (*self._draft_attachments, attachment)
        if len(candidates) > 5 or sum(item.size_bytes for item in candidates) > 50 * 1024**2:
            self.set_status("附件总数或总大小超过限制。", kind="error")
            return False
        self._draft_attachments.append(attachment)
        self._render_draft_attachments()
        self._sync_action_enabled()
        return True

    def clear_draft_attachments(self) -> None:
        self._draft_attachments.clear()
        self._render_draft_attachments()
        self._sync_action_enabled()

    def _remove_draft_attachment(self, attachment_id: str) -> None:
        self._draft_attachments = [
            attachment
            for attachment in self._draft_attachments
            if attachment.attachment_id != attachment_id
        ]
        self._render_draft_attachments()
        self._sync_action_enabled()

    def _render_draft_attachments(self) -> None:
        while self.attachment_list_layout.count():
            item = self.attachment_list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        for attachment in self._draft_attachments:
            row = QWidget()
            row.setObjectName("draftAttachmentRow")
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(6, 3, 6, 3)
            label = QLabel(
                f"{attachment.display_name} · {_format_bytes(attachment.size_bytes)}"
                f"{' · 文本已截断' if attachment.text_truncated else ''}"
            )
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            remove = QPushButton("移除")
            remove.setAutoDefault(False)
            remove.setAccessibleName(f"移除附件 {attachment.display_name}")
            remove.clicked.connect(
                lambda _checked=False, identifier=attachment.attachment_id: (
                    self._remove_draft_attachment(identifier)
                )
            )
            row_layout.addWidget(label, 1)
            row_layout.addWidget(remove)
            self.attachment_list_layout.addWidget(row)
        self.attachment_list_layout.activate()
        preview_height = self.attachment_list_layout.sizeHint().height()
        self.attachment_scroll.setFixedHeight(min(72, preview_height + 2))
        self.attachment_scroll.setVisible(bool(self._draft_attachments))

    @property
    def provider_mode(self) -> str:
        return self._provider_mode

    def set_provider_mode(self, mode: str, *, provider_name: str | None = None) -> None:
        """Present explicit mock, configured provider, or unconfigured modes."""

        if mode not in {"mock", "provider", "unconfigured"}:
            raise ValueError(f"Unsupported chat provider mode: {mode}")
        self._provider_mode = mode
        # Text input remains available for deterministic local reminder commands
        # even when no model profile exists.  The controller still rejects every
        # non-reminder request at the provider boundary.
        self._chat_enabled = True
        if mode == "mock":
            banner = "本地模拟模式 · 离线"
            empty = "开始一段对话\n可以先在本地试聊。"
            placeholder = "输入消息，Enter 发送，Shift+Enter 换行"
        elif mode == "provider":
            banner = f"真实模型 · {provider_name or '已配置供应商'}"
            empty = "开始一段对话\n今天想聊些什么？"
            placeholder = "输入消息，Enter 发送，Shift+Enter 换行"
        else:
            banner = "模型尚未配置 · 本地提醒仍可使用"
            empty = "创建本地提醒\n试试输入“明天下午三点提醒我交报告”。"
            placeholder = "可输入本地提醒；普通聊天需先配置模型"
        self.provider_banner.setText(banner)
        self.provider_banner.setToolTip(banner)
        self.provider_banner.setProperty("mode", mode)
        self.provider_banner.style().unpolish(self.provider_banner)
        self.provider_banner.style().polish(self.provider_banner)
        self.empty_state.setText(empty)
        self.input.setPlaceholderText(placeholder)
        self.input.setEnabled(
            self._chat_enabled and self._storage_ready and not self._conversation_switch_pending
        )
        self._sync_retry_enabled()
        self._sync_action_enabled()

    def set_storage_availability(self, ready: bool, *, read_only: bool = False) -> None:
        """Allow queued startup input, but disable writes after fail-closed opening."""

        self._storage_ready = not read_only
        self.input.setEnabled(
            self._chat_enabled and self._storage_ready and not self._conversation_switch_pending
        )
        if read_only:
            self.set_status("本地数据库处于只读保护状态，无法发送新消息。", kind="error")
        elif not ready:
            self.set_status("正在初始化本地聊天数据…", kind="working")
        self._sync_retry_enabled()
        self._sync_conversation_controls()
        self._sync_action_enabled()

    def set_conversations(
        self,
        conversations: Iterable[object],
        selected_id: str | None = None,
    ) -> None:
        """Refresh the compact switcher without initiating a conversation change."""

        previous_id = self._current_conversation_id
        rows = [_conversation_spec(conversation) for conversation in conversations]
        with QSignalBlocker(self.conversation_combo):
            self.conversation_combo.clear()
            selected_index = -1
            for index, (conversation_id, label, tooltip) in enumerate(rows):
                self.conversation_combo.addItem(label, conversation_id)
                self.conversation_combo.setItemData(index, tooltip, Qt.ItemDataRole.ToolTipRole)
                if conversation_id == selected_id:
                    selected_index = index
            if selected_index >= 0:
                self.conversation_combo.setCurrentIndex(selected_index)
            elif self.conversation_combo.count():
                self.conversation_combo.setCurrentIndex(0)

        current_data = self.conversation_combo.currentData()
        next_id = None if current_data is None else str(current_data)
        if self._history_ready and previous_id != next_id:
            self._remember_current_draft()
            self.input.setPlainText(self._conversation_drafts.get(next_id or "", ""))
            self._draft_attachments = list(
                self._conversation_attachment_drafts.get(next_id or "", ())
            )
            self._render_draft_attachments()
            self._sync_action_enabled()
        self._current_conversation_id = next_id
        self._history_ready = True
        self._sync_conversation_controls()

    def set_conversation_switch_pending(self, pending: bool) -> None:
        self._conversation_switch_pending = bool(pending)
        self.input.setEnabled(
            self._chat_enabled and self._storage_ready and not self._conversation_switch_pending
        )
        self._sync_retry_enabled()
        self._sync_conversation_controls()
        self._sync_action_enabled()

    def show_and_focus(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()
        QTimer.singleShot(0, self.input, self.input.setFocus)

    def resize_for_work_area(self, work_area: QRect) -> None:
        self.setFixedSize(compact_panel_size(work_area))
        self._resize_bubbles()

    @Slot(object)
    def set_conversation_state(
        self,
        state: object,
        detail: str | None = None,
        *,
        focus_mode: bool = False,
    ) -> None:
        state_name = _enum_text(state).lower()
        self._conversation_active = state_name in _ACTIVE_STATES
        self._turn_locked = state_name != "idle"
        self._stop_pending = False
        if (
            self._conversation_active
            and self._pending_send_text is not None
            and self.input.toPlainText() == self._pending_send_text
        ):
            self.input.clear()
            self.clear_draft_attachments()
            if self._current_conversation_id is not None:
                self._conversation_drafts.pop(self._current_conversation_id, None)
                self._conversation_attachment_drafts.pop(
                    self._current_conversation_id,
                    None,
                )
        self._send_pending = False
        self._pending_send_text = None
        self._pending_send_attachments = ()
        status, kind = _STATE_PRESENTATION.get(state_name, (state_name, "neutral"))
        focus_active = focus_mode and state_name in {"sending", "waiting_first_chunk"}
        if focus_active:
            kind = "focus"
            self.status_label.setToolTip(FOCUS_STATUS_TOOLTIP)
            self.status_label.setAccessibleDescription(FOCUS_STATUS_TOOLTIP)
        else:
            self.status_label.setToolTip("")
            self.status_label.setAccessibleDescription("")
        self.set_status(detail or status, kind=kind)
        self.action_button.setText("停止" if self._conversation_active else "发送")
        self.action_button.setProperty("active", self._conversation_active)
        self.action_button.style().unpolish(self.action_button)
        self.action_button.style().polish(self.action_button)
        self._sync_retry_enabled()
        self._sync_conversation_controls()
        self._sync_action_enabled()

    def set_foreground_preparing(self, preparing: bool) -> None:
        """Lock duplicate send/retry actions while the provider lane is preempted."""

        if preparing:
            self._turn_locked = True
        elif not self._conversation_active:
            self._turn_locked = False
            self._send_pending = False
            self._pending_send_text = None
            self._pending_send_attachments = ()
        self._sync_retry_enabled()
        self._sync_conversation_controls()
        self._sync_action_enabled()

    def accept_local_submission(self) -> None:
        """Clear a composer submission accepted by a provider-free local action."""

        if (
            self._pending_send_text is not None
            and self.input.toPlainText() == self._pending_send_text
        ):
            self.input.clear()
            self.clear_draft_attachments()
            if self._current_conversation_id is not None:
                self._conversation_drafts.pop(self._current_conversation_id, None)
                self._conversation_attachment_drafts.pop(self._current_conversation_id, None)
        self._send_pending = False
        self._pending_send_text = None
        self._pending_send_attachments = ()
        self._sync_action_enabled()

    def set_status(self, text: str, *, kind: str = "neutral") -> None:
        self.status_label.setText(text)
        self.status_label.setVisible(bool(text) and (kind != "neutral" or text != "就绪"))
        self.status_label.setProperty("kind", kind)
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)

    def set_message_pagination(self, *, has_older: bool, loading: bool = False) -> None:
        """Advertise whether reaching the top should request another 40 rows."""

        self._has_older_messages = has_older
        self._loading_older_messages = loading
        if has_older and not loading:
            QTimer.singleShot(0, self, self._load_older_at_top)

    @Slot()
    def _jump_to_latest(self) -> None:
        self._following_latest = True
        self.latest_button.hide()
        bar = self.scroll_area.verticalScrollBar()
        bar.setValue(bar.maximum())

    @Slot(int, int)
    def _on_scroll_range_changed(self, _minimum: int, maximum: int) -> None:
        if self._following_latest or self.scroll_area.verticalScrollBar().value() >= maximum:
            self._jump_to_latest()

    @Slot(int)
    def _on_scroll_value_changed(self, value: int) -> None:
        bar = self.scroll_area.verticalScrollBar()
        self._following_latest = bar.maximum() - value <= 24
        self.latest_button.setVisible(bool(self._messages) and not self._following_latest)
        self._load_older_at_top()

    def _load_older_at_top(self) -> None:
        bar = self.scroll_area.verticalScrollBar()
        if bar.value() > 0 or not self._has_older_messages or self._loading_older_messages:
            return
        self._loading_older_messages = True
        self.load_older_requested.emit()

    def append_message(
        self,
        message_id: str,
        role: object,
        text: str,
        *,
        status: object | None = None,
        retryable: bool = False,
        retry_id: str | None = None,
        attachments: tuple[AttachmentSnapshot, ...] = (),
        input_modality: object = "text",
        companion_cue_id: str | None = None,
        companion_source_label: str | None = None,
        temporal_commitment: TemporalCommitment | None = None,
    ) -> MessageBubble:
        if message_id in self._messages:
            raise ValueError(f"A chat message with id {message_id!r} already exists.")
        bubble = self._create_bubble(
            message_id,
            _normalise_role(role),
            text,
            status=status,
            retryable=retryable,
            retry_id=retry_id,
            attachments=attachments,
            input_modality=input_modality,
            companion_cue_id=companion_cue_id,
            companion_source_label=companion_source_label,
            temporal_commitment=temporal_commitment,
        )
        self._message_order.append(message_id)
        self.message_layout.addWidget(bubble, 0, _bubble_alignment(bubble.role))
        self._after_message_change()
        return bubble

    def update_message(
        self,
        message_id: str,
        *,
        text: str | None = None,
        status: object | None = None,
        retryable: bool | None = None,
        retry_id: str | None = None,
        attachments: tuple[AttachmentSnapshot, ...] | None = None,
    ) -> MessageBubble:
        bubble = self._messages[message_id]
        bubble.set_message(
            bubble.text if text is None else text,
            status=status,
            retryable=bubble.retry_button.isVisible() if retryable is None else retryable,
            retry_id=retry_id,
        )
        bubble.set_retry_enabled(not self._turn_locked)
        if attachments is not None:
            bubble.set_attachments(attachments)
        return bubble

    def prepend_messages(self, messages: Iterable[object]) -> None:
        specs = [_message_spec(message) for message in messages]
        specs = [spec for spec in specs if spec[0] not in self._messages]
        if not specs:
            return

        scroll_bar = self.scroll_area.verticalScrollBar()
        old_value = scroll_bar.value()
        # Preserve the first existing message's offset. The bottom can move
        # independently if the last reply streams while this page is laid out.
        anchor = self._messages[self._message_order[0]] if self._message_order else None
        old_y = anchor.y() if anchor is not None else 0
        for index, (
            message_id,
            role,
            text,
            status,
            retryable,
            retry_id,
            attachments,
            input_modality,
            companion_cue_id,
            companion_source_label,
            temporal_commitment,
        ) in enumerate(specs):
            bubble = self._create_bubble(
                message_id,
                role,
                text,
                status=status,
                retryable=retryable,
                retry_id=retry_id,
                attachments=attachments,
                input_modality=input_modality,
                companion_cue_id=companion_cue_id,
                companion_source_label=companion_source_label,
                temporal_commitment=temporal_commitment,
            )
            self._message_order.insert(index, message_id)
            self.message_layout.insertWidget(index + 1, bubble, 0, _bubble_alignment(role))
        self._after_message_change()

        def preserve_viewport() -> None:
            if (
                anchor is not None
                and self._messages.get(anchor.message_id) is anchor
                and not self._following_latest
                and scroll_bar.value() == old_value
            ):
                scroll_bar.setValue(old_value + anchor.y() - old_y)

        QTimer.singleShot(0, self.scroll_area, preserve_viewport)

    @Slot(object)
    def render_turn(self, turn: object) -> None:
        """Append or incrementally update a duck-typed ConversationTurn snapshot."""

        turn_id = str(_member(turn, "turn_id", "id"))
        user_message = _member(turn, "user_message", default=None)
        assistant_message = _member(turn, "assistant_message", default=None)
        if user_message is not None:
            self._render_turn_message(turn_id, user_message, retryable=False)
        if assistant_message is not None:
            terminal = _member(turn, "terminal_reason", "reason", default=None)
            error = _member(turn, "error", default=None)
            status_text = _member(turn, "status_text", default=None)
            terminal_text = _enum_text(terminal).lower() if terminal is not None else ""
            retryable = bool(error) or any(
                marker in terminal_text for marker in ("failed", "error", "timeout")
            )
            status: object | None = _member(assistant_message, "status", default=None)
            if status_text:
                status = status_text
            elif error:
                status = str(error)
            elif status is None and terminal is not None:
                status = terminal
            self._render_turn_message(
                turn_id,
                assistant_message,
                status=status,
                retryable=retryable,
            )

    add_turn = render_turn
    update_turn = render_turn

    def prepend_turns(self, turns: Iterable[object]) -> None:
        specs: list[dict[str, object]] = []
        for turn in turns:
            turn_id = str(_member(turn, "turn_id", "id"))
            for attribute in ("user_message", "assistant_message"):
                message = _member(turn, attribute, default=None)
                if message is None:
                    continue
                message_id = str(
                    _member(message, "message_id", "id", default=f"{turn_id}:{attribute}")
                )
                default_role = "user" if attribute == "user_message" else "assistant"
                role = _member(message, "role", default=default_role)
                specs.append(
                    {
                        "message_id": message_id,
                        "role": role,
                        "text": _member(message, "content", "text", default=""),
                        "status": _member(message, "status", default=None),
                        "retryable": False,
                        "retry_id": turn_id,
                        "attachments": tuple(_member(message, "attachments", default=())),
                        "companion_cue_id": _member(message, "companion_cue_id", default=None),
                        "companion_source_label": _member(
                            message, "companion_source_label", default=None
                        ),
                        "temporal_commitment": _member(
                            message, "temporal_commitment", default=None
                        ),
                    }
                )
        self.prepend_messages(specs)

    def clear_messages(self) -> None:
        self._has_older_messages = False
        self._loading_older_messages = False
        self._following_latest = True
        self.latest_button.hide()
        for bubble in self._messages.values():
            self.message_layout.removeWidget(bubble)
            bubble.deleteLater()
        self._messages.clear()
        self._message_order.clear()
        self._after_message_change()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt API name
        self._request_hide()
        event.ignore()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 - Qt API name
        super().showEvent(event)
        self.visibility_changed.emit(True)
        QTimer.singleShot(0, self.input, self.input.setFocus)
        self._schedule_bubble_resize()

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802 - Qt API name
        super().hideEvent(event)
        self.visibility_changed.emit(False)

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 - Qt API name
        super().resizeEvent(event)
        self._schedule_bubble_resize()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802 - Qt API name
        if event.mimeData().hasUrls() and any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()
            return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802 - Qt API name
        paths = tuple(url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile())
        if not paths:
            event.ignore()
            return
        self._request_attachment_paths(paths, AttachmentSource.DROP)
        event.acceptProposedAction()

    def eventFilter(self, watched: object, event: QEvent) -> bool:  # noqa: N802 - Qt API name
        if watched is self.scroll_area.viewport() and event.type() is QEvent.Type.Resize:
            self._schedule_bubble_resize()
        return super().eventFilter(watched, event)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt API name
        del event
        option = QStyleOption()
        option.initFrom(self)
        painter = QPainter(self)
        if not self.styleSheet():
            painter.fillRect(self.rect(), self.palette().window())
        self.style().drawPrimitive(QStyle.PrimitiveElement.PE_Widget, option, painter, self)

    def _request_hide(self) -> None:
        self.hide_requested.emit()
        self.hide()

    @Slot(int)
    def _request_conversation_switch(self, index: int) -> None:
        value = self.conversation_combo.itemData(index)
        if value is None:
            return
        conversation_id = str(value)
        if conversation_id == self._current_conversation_id:
            return
        current_index = self.conversation_combo.findData(self._current_conversation_id)
        with QSignalBlocker(self.conversation_combo):
            self.conversation_combo.setCurrentIndex(current_index)
        self.set_conversation_switch_pending(True)
        self.conversation_switch_requested.emit(conversation_id)

    def _request_new_conversation(self) -> None:
        if not self.new_conversation_button.isEnabled():
            return
        self.set_conversation_switch_pending(True)
        self.new_conversation_requested.emit()

    def _choose_attachments(self) -> None:
        paths, _selected_filter = QFileDialog.getOpenFileNames(
            self,
            "选择图片或文档",
            "",
            "支持的附件 (*.png *.jpg *.jpeg *.webp *.pdf *.txt *.md *.docx);;"
            "图片 (*.png *.jpg *.jpeg *.webp);;文档 (*.pdf *.txt *.md *.docx)",
        )
        if paths:
            self._request_attachment_paths(tuple(paths), AttachmentSource.FILE_PICKER)

    def _request_attachment_paths(
        self,
        paths: tuple[str, ...],
        source: AttachmentSource,
    ) -> None:
        if self._attachment_busy or self._turn_locked:
            return
        self.attachment_paths_requested.emit(paths, source)

    def _request_pasted_image(self, image: QImage) -> None:
        if self._attachment_busy or self._turn_locked or image.isNull():
            return
        self.attachment_image_requested.emit(
            image.copy(),
            "clipboard-image.png",
            AttachmentSource.CLIPBOARD,
        )

    def _request_send(self) -> None:
        if (
            not self._chat_enabled
            or not self._storage_ready
            or self._turn_locked
            or self._send_pending
            or self._attachment_busy
        ):
            return
        text = self.input.toPlainText()
        attachments = tuple(self._draft_attachments)
        if not text.strip() and not attachments:
            return
        self._send_pending = True
        self._pending_send_text = text
        self._pending_send_attachments = attachments
        self._sync_action_enabled()
        if attachments:
            self.send_with_attachments_requested.emit(text, attachments)
        else:
            self.send_requested.emit(text)

        def release_unaccepted_send() -> None:
            if not self._turn_locked:
                self._send_pending = False
                self._pending_send_text = None
                self._pending_send_attachments = ()
                self._sync_action_enabled()

        QTimer.singleShot(0, self, release_unaccepted_send)

    def _on_action_clicked(self) -> None:
        if self._conversation_active:
            if self._stop_pending:
                return
            self._stop_pending = True
            self.action_button.setEnabled(False)
            self.action_button.setText("正在停止…")
            self.stop_requested.emit()
        else:
            self._request_send()

    def _sync_action_enabled(self) -> None:
        if hasattr(self, "attach_button"):
            self.attach_button.setEnabled(
                self._chat_enabled
                and self._storage_ready
                and not self._conversation_switch_pending
                and not self._turn_locked
                and not self._attachment_busy
                and len(self._draft_attachments) < 5
            )
        if not self._chat_enabled or not self._storage_ready or self._conversation_switch_pending:
            self.action_button.setEnabled(False)
            return
        if self._conversation_active:
            self.action_button.setEnabled(not self._stop_pending)
        elif self._turn_locked:
            self.action_button.setEnabled(False)
        else:
            self.action_button.setEnabled(
                not self._send_pending
                and not self._attachment_busy
                and bool(self.input.toPlainText().strip() or self._draft_attachments)
            )

    def _sync_retry_enabled(self) -> None:
        for bubble in self._messages.values():
            bubble.set_retry_enabled(
                self._chat_enabled
                and self._storage_ready
                and not self._turn_locked
                and not self._conversation_switch_pending
            )

    def _sync_conversation_controls(self) -> None:
        changing = self._conversation_switch_pending or self._turn_locked or self._attachment_busy
        self.conversation_combo.setEnabled(
            self._history_ready and self.conversation_combo.count() > 1 and not changing
        )
        self.new_conversation_button.setEnabled(
            self._history_ready and self._storage_ready and not changing
        )

    def _remember_current_draft(self) -> None:
        conversation_id = self._current_conversation_id
        if conversation_id is None:
            return
        draft = self.input.toPlainText()
        if draft:
            self._conversation_drafts[conversation_id] = draft
        else:
            self._conversation_drafts.pop(conversation_id, None)
        if self._draft_attachments:
            self._conversation_attachment_drafts[conversation_id] = tuple(self._draft_attachments)
        else:
            self._conversation_attachment_drafts.pop(conversation_id, None)

    def _create_bubble(
        self,
        message_id: str,
        role: str,
        text: str,
        *,
        status: object | None,
        retryable: bool,
        retry_id: str | None,
        attachments: tuple[AttachmentSnapshot, ...] = (),
        input_modality: object = "text",
        companion_cue_id: str | None = None,
        companion_source_label: str | None = None,
        temporal_commitment: TemporalCommitment | None = None,
    ) -> MessageBubble:
        bubble = MessageBubble(
            message_id,
            role,
            text,
            status=_enum_text(status) if status is not None else None,
            retryable=retryable,
            retry_id=retry_id,
            attachments=attachments,
            attachment_root=self._attachment_root,
            input_modality=input_modality,
            companion_cue_id=companion_cue_id,
            companion_source_label=companion_source_label,
            temporal_commitment=temporal_commitment,
        )
        bubble.retry_clicked.connect(self.retry_requested.emit)
        bubble.companion_cue_clicked.connect(self.companion_cue_requested.emit)
        bubble.temporal_save_requested.connect(self.temporal_save_requested.emit)
        bubble.temporal_cancel_requested.connect(self.temporal_cancel_requested.emit)
        bubble.temporal_open_requested.connect(self.temporal_open_requested.emit)
        bubble.set_bubble_width(self._bubble_width())
        bubble.set_retry_enabled(not self._turn_locked)
        self._messages[message_id] = bubble
        return bubble

    def _render_turn_message(
        self,
        turn_id: str,
        message: object,
        *,
        status: object | None = None,
        retryable: bool,
    ) -> None:
        role = _member(message, "role", default="assistant")
        message_id = str(_member(message, "message_id", "id", default=f"{turn_id}:{role}"))
        text = str(_member(message, "content", "text", default=""))
        attachments = tuple(_member(message, "attachments", default=()))
        input_modality = _member(message, "input_modality", default="text")
        companion_cue_id = _member(message, "companion_cue_id", default=None)
        companion_source_label = _member(
            message,
            "companion_source_label",
            default=None,
        )
        temporal_commitment = _member(message, "temporal_commitment", default=None)
        if status is None:
            status = _member(message, "status", default=None)
        if message_id in self._messages:
            self.update_message(
                message_id,
                text=text,
                status=status,
                retryable=retryable,
                retry_id=turn_id,
                attachments=attachments,
            )
        else:
            self.append_message(
                message_id,
                role,
                text,
                status=status,
                retryable=retryable,
                retry_id=turn_id,
                attachments=attachments,
                input_modality=input_modality,
                companion_cue_id=(None if companion_cue_id is None else str(companion_cue_id)),
                companion_source_label=(
                    None if companion_source_label is None else str(companion_source_label)
                ),
                temporal_commitment=(
                    temporal_commitment
                    if isinstance(temporal_commitment, TemporalCommitment)
                    else None
                ),
            )

    def _after_message_change(self) -> None:
        self.empty_state.setVisible(not self._message_order)
        self.message_layout.setAlignment(
            Qt.AlignmentFlag.AlignTop if self._message_order else Qt.AlignmentFlag(0)
        )
        self._resize_bubbles()
        self._schedule_bubble_resize()
        self.message_container.adjustSize()

    def _bubble_width(self) -> int:
        viewport_width = self.scroll_area.viewport().width()
        if viewport_width <= 0:
            viewport_width = max(160, self.width() - 40)
        return max(120, viewport_width - 24)

    def _resize_bubbles(self) -> None:
        if not hasattr(self, "scroll_area"):
            return
        width = self._bubble_width()
        for bubble in self._messages.values():
            bubble.set_bubble_width(width)

    def _schedule_bubble_resize(self) -> None:
        if not hasattr(self, "scroll_area") or self._bubble_resize_scheduled:
            return
        self._bubble_resize_scheduled = True
        QTimer.singleShot(0, self.scroll_area, self._apply_scheduled_bubble_resize)

    def _apply_scheduled_bubble_resize(self) -> None:
        self._bubble_resize_scheduled = False
        self._resize_bubbles()


def _member(value: object, *names: str, default: Any = ...) -> Any:
    for name in names:
        if isinstance(value, Mapping) and name in value:
            return value[name]
        if hasattr(value, name):
            return getattr(value, name)
    if default is not ...:
        return default
    joined = ", ".join(names)
    raise ValueError(f"Chat view data is missing one of these fields: {joined}")


def _message_spec(
    message: object,
) -> tuple[
    str,
    str,
    str,
    object | None,
    bool,
    str | None,
    tuple[AttachmentSnapshot, ...],
    object,
    str | None,
    str | None,
    TemporalCommitment | None,
]:
    message_id = str(_member(message, "message_id", "id"))
    role = _normalise_role(_member(message, "role"))
    text = str(_member(message, "content", "text", default=""))
    status = _member(message, "status", default=None)
    retryable = bool(_member(message, "retryable", default=False))
    retry_id = _member(message, "retry_id", "turn_id", default=None)
    attachments = tuple(_member(message, "attachments", default=()))
    input_modality = _member(message, "input_modality", default="text")
    companion_cue_id = _member(message, "companion_cue_id", default=None)
    companion_source_label = _member(message, "companion_source_label", default=None)
    temporal_commitment = _member(message, "temporal_commitment", default=None)
    return (
        message_id,
        role,
        text,
        status,
        retryable,
        None if retry_id is None else str(retry_id),
        attachments,
        input_modality,
        None if companion_cue_id is None else str(companion_cue_id),
        None if companion_source_label is None else str(companion_source_label),
        temporal_commitment if isinstance(temporal_commitment, TemporalCommitment) else None,
    )


def _conversation_spec(conversation: object) -> tuple[str, str, str]:
    conversation_id = str(_member(conversation, "conversation_id", "id"))
    title = str(_member(conversation, "title", "name", default="新对话")).strip() or "新对话"
    timestamp = _member(
        conversation,
        "last_activity_at",
        "updated_at",
        "created_at",
        default="",
    )
    updated = conversation_time(timestamp, compact=True)
    label = title if not updated else f"{title} · {updated}"
    tooltip = title if not updated else f"{title}\n最后活动：{conversation_time(timestamp)}"
    return conversation_id, label, tooltip


def _normalise_role(role: object) -> str:
    value = _enum_text(role).lower()
    return "user" if value == "user" else "assistant"


def _enum_text(value: object) -> str:
    raw = getattr(value, "value", value)
    return str(raw)


def _status_text(status: object | None) -> str:
    if status is None:
        return ""
    raw = _enum_text(status)
    return _STATUS_PRESENTATION.get(raw.lower(), raw)


def _bubble_alignment(role: str) -> Qt.AlignmentFlag:
    return Qt.AlignmentFlag.AlignRight if role == "user" else Qt.AlignmentFlag.AlignLeft


def _format_bytes(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024**2:
        return f"{size / 1024:.1f} KiB"
    return f"{size / 1024**2:.1f} MiB"


def _attachment_source_text(source: AttachmentSource) -> str:
    return {
        AttachmentSource.FILE_PICKER: "文件选择",
        AttachmentSource.DROP: "拖放",
        AttachmentSource.CLIPBOARD: "剪贴板",
        AttachmentSource.SCREENSHOT: "截图",
        AttachmentSource.SCREEN: "屏幕",
        AttachmentSource.WINDOW: "窗口",
        AttachmentSource.CAMERA: "相机",
    }[AttachmentSource(source)]


def _temporal_status_text(status: TemporalCommitmentStatus) -> str:
    return {
        TemporalCommitmentStatus.DRAFT: "待确认（不会触发）",
        TemporalCommitmentStatus.SCHEDULED: "已安排",
        TemporalCommitmentStatus.DUE: "已到期",
        TemporalCommitmentStatus.SURFACED: "待处理",
        TemporalCommitmentStatus.COMPLETED: "已完成",
        TemporalCommitmentStatus.CANCELLED: "已取消",
    }[status]


def _temporal_timezone_text(commitment: TemporalCommitment) -> str:
    version = commitment.current_version
    if version.original_local_time is None:
        return "时间尚不明确，请编辑后确认。"
    offset = version.utc_offset_minutes
    if offset is None:
        offset_text = "UTC?"
    else:
        sign = "+" if offset >= 0 else "-"
        absolute = abs(offset)
        offset_text = f"UTC{sign}{absolute // 60:02d}:{absolute % 60:02d}"
    current = ""
    if version.due_at_utc is not None:
        current = f"；当前时区换算：{version.due_at_utc.astimezone():%Y-%m-%d %H:%M}"
    return (
        f"原确认：{version.original_local_time} · "
        f"{version.timezone_name or 'local'} ({offset_text}){current}"
    )


_PANEL_STYLESHEET = """
QWidget#chatPanel { background: #faf9f7; border: 1px solid #bcc3c2; border-radius: 14px; }
QFrame#chatHeader {
    background: #192632; border: none; border-top-left-radius: 13px;
    border-top-right-radius: 13px;
}
QLabel#panelTitle { color: #fffaf6; font-size: 20px; font-weight: 650; }
QLabel#providerBanner { color: #c2d2d7; font-size: 12px; }
QLabel#providerBanner[mode="unconfigured"] { color: #f3b6a3; }
QPushButton#configureButton, QPushButton#closeButton {
    color: #eef0ef; background: transparent; border: 1px solid #53616a;
    border-radius: 6px; padding: 2px 7px; min-height: 22px;
}
QPushButton#closeButton { font-size: 18px; border-color: transparent; }
QPushButton#configureButton:hover, QPushButton#closeButton:hover { background: #364652; }
QPushButton#configureButton:focus, QPushButton#closeButton:focus { border-color: #edab96; }
QFrame#chatSessionBar { background: #fff; border-bottom: 1px solid #dce0dd; }
QComboBox#conversationSelector {
    background: #f5f5f2; color: #263540; border: 1px solid #e1e4df;
    border-radius: 5px; padding: 3px 7px;
}
QComboBox#conversationSelector:focus { border-color: #366982; }
QPushButton#newConversationButton, QPushButton#manageHistoryButton {
    background: transparent; color: #475660; border: 1px solid transparent; padding: 3px 7px;
}
QPushButton#newConversationButton:hover, QPushButton#manageHistoryButton:hover {
    background: #f5efeb;
}
QPushButton#newConversationButton:focus, QPushButton#manageHistoryButton:focus {
    border-color: #366982;
}
QPushButton#newConversationButton:disabled, QPushButton#manageHistoryButton:disabled {
    color: #737c80;
}
QScrollArea#messageScroll, QWidget#messageContainer { background: #faf9f7; border: none; }
QLabel#emptyState { color: #586773; font-size: 15px; padding: 18px 8px; }
QFrame#userBubble {
    background: #f9eae5; border: 1px solid #ead4cc; border-radius: 12px;
    border-top-right-radius: 3px;
}
QFrame#assistantBubble {
    background: white; border: 1px solid #dbe0db; border-radius: 12px;
    border-top-left-radius: 3px;
}
QLabel#messageRole { color: #455864; font-size: 12px; font-weight: 600; }
QFrame#userBubble QLabel#messageRole { color: #8b4034; }
QTextEdit#messageText { background: transparent; color: #22303a; border: none; padding: 0; }
QLabel#messageStatus, QLabel#attachmentMetadata, QLabel#reminderCardTimezone,
QLabel#reminderCardState { color: #586773; font-size: 12px; }
QFrame#reminderConfirmationCard {
    background: #f7f6f1; border: 1px solid #d8dcd6; border-radius: 7px;
}
QFrame#reminderConfirmationCard QPushButton { padding: 3px 5px; }
QLabel#attachmentThumbnail, QWidget#draftAttachmentRow {
    background: #f3f4f1; border: 1px solid #dce0da; border-radius: 5px;
}
QFrame#chatComposer {
    background: white; border-top: 1px solid #dce0dd; border-bottom-left-radius: 13px;
    border-bottom-right-radius: 13px;
}
QFrame#mediaTools { background: #f5f5f2; border: 1px solid #dadfda; border-radius: 7px; }
QWidget#draftAttachments, QScrollArea#draftScroll { background: white; border: none; }
QLabel#conversationStatus, QLabel#voiceStatus, QLabel#visualStatus, QLabel#attachmentStatus {
    color: #50616c; font-size: 12px;
}
QLabel#voiceStatus[state="listening"], QLabel#voiceStatus[state="capturing"],
QLabel#visualStatus[active="true"] { color: #8c382c; font-weight: 600; }
QLabel#conversationStatus[kind="error"], QLabel#voiceStatus[error="true"] { color: #982a25; }
QLabel#conversationStatus[kind="focus"] { color: #6c4975; font-weight: 600; }
QLabel#conversationStatus[kind="success"] { color: #3c6656; }
QPushButton#attachButton, QPushButton#mediaToolsButton, QPushButton#privacyButton {
    border-color: #dbe0db; padding: 3px 7px;
}
QPushButton#mediaToolsButton:checked, QPushButton#privacyButton:checked {
    background: #f9eae5; color: #873a30; border-color: #bc8274;
}
QPushButton#attachButton:focus, QPushButton#mediaToolsButton:focus,
QPushButton#privacyButton:focus { border-color: #366982; }
QPlainTextEdit#chatInput { border-radius: 8px; padding: 6px 8px; }
QPushButton#actionButton {
    background: #a34335; color: #ffffff; border: 1px solid #a34335;
    border-radius: 6px; min-width: 44px; padding: 3px 9px; font-weight: 600;
}
QPushButton#actionButton:hover { background: #89392d; }
QPushButton#actionButton[active="true"] { background: #31444e; border-color: #31444e; }
QPushButton#actionButton:focus { border: 2px solid #243e50; padding: 2px 8px; }
QPushButton#actionButton:disabled {
    background: #ede6e2; border-color: #ede6e2; color: #756b68;
}
"""
