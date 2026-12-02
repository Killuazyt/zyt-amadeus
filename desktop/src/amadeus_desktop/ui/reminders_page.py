"""Settings page for local one-shot reminders and scheduled follow-ups."""

from __future__ import annotations

from datetime import UTC, datetime

from PySide6.QtCore import QDate, QDateTime, QSignalBlocker, Qt, QTime, QTimeZone, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from amadeus_desktop.local_data_service import ReminderListSnapshot
from amadeus_desktop.storage_models import (
    TemporalCommitment,
    TemporalCommitmentKind,
    TemporalCommitmentStatus,
    TemporalCommitmentVersion,
)
from amadeus_desktop.temporal_commitments import TemporalDraftSpec
from amadeus_desktop.temporal_parser import resolve_system_wall_time

_STATUS_LABELS = {
    TemporalCommitmentStatus.DRAFT: "待确认",
    TemporalCommitmentStatus.SCHEDULED: "已安排",
    TemporalCommitmentStatus.DUE: "已到期",
    TemporalCommitmentStatus.SURFACED: "待处理",
    TemporalCommitmentStatus.COMPLETED: "已完成",
    TemporalCommitmentStatus.CANCELLED: "已取消",
}
_KIND_LABELS = {
    TemporalCommitmentKind.REMINDER: "精确提醒",
    TemporalCommitmentKind.SCHEDULED_FOLLOWUP: "定时跟进",
}


class RemindersPage(QWidget):
    refresh_requested = Signal(str, str)
    create_requested = Signal()
    save_requested = Signal(str, object)
    complete_requested = Signal(str)
    cancel_requested = Signal(str)
    snooze_requested = Signal(str, int)
    delete_requested = Signal(str)
    source_requested = Signal(str, str)
    export_requested = Signal()
    version_history_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: dict[str, TemporalCommitment] = {}
        self._selected_id: str | None = None
        self._writable = False
        self._displayed_due_wall: datetime | None = None

        title = QLabel("提醒")
        title.setProperty("uiRole", "pageTitle")
        description = QLabel(
            "一次性提醒和定时跟进完全在本地确认与调度。应用退出期间不会后台运行，"
            "错过的项目会在下次启动时聚合提示。"
        )
        description.setWordWrap(True)
        description.setProperty("uiRole", "description")

        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索提醒正文")
        self.search.setAccessibleName("搜索提醒正文")
        self.search.setClearButtonEnabled(True)
        self.filter = QComboBox()
        self.filter.setAccessibleName("按提醒状态筛选")
        for label, value in (
            ("全部", ""),
            ("待确认", "draft"),
            ("已安排", "scheduled"),
            ("已到期 / 待处理", "outstanding"),
            ("已完成", "completed"),
            ("已取消", "cancelled"),
        ):
            self.filter.addItem(label, value)
        self.refresh_button = QPushButton("刷新")
        self.new_button = QPushButton("新建提醒")
        self.new_button.setProperty("variant", "primary")
        self.export_button = QPushButton("导出 JSON…")
        header = QHBoxLayout()
        header.addWidget(title, 1)
        header.addWidget(self.export_button)
        header.addWidget(self.new_button)
        toolbar = QHBoxLayout()
        toolbar.addWidget(self.search, 1)
        toolbar.addWidget(self.filter)
        toolbar.addWidget(self.refresh_button)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(("类型", "状态", "内容", "时间", "来源", "更新时间"))
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAccessibleName("提醒列表")
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.verticalHeader().hide()
        table_header = self.table.horizontalHeader()
        table_header.setMinimumSectionSize(60)
        table_header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)

        self.kind = QComboBox()
        self.kind.addItem("精确提醒", TemporalCommitmentKind.REMINDER.value)
        self.kind.addItem("定时跟进", TemporalCommitmentKind.SCHEDULED_FOLLOWUP.value)
        self.content = QTextEdit()
        self.content.setAcceptRichText(False)
        self.content.setPlaceholderText("最多 500 字")
        self.content.setMaximumHeight(110)
        self.due = QDateTimeEdit()
        # Edit wall-clock components independently of Qt's DST normalization.
        # The selected local time zone is applied when the user saves.
        self.due.setTimeZone(QTimeZone.utc())
        self.due.setCalendarPopup(True)
        self.due.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.show_content = QCheckBox("允许单项系统通知显示正文")
        self.original_time = QLabel("—")
        self.original_time.setWordWrap(True)
        self.source = QLabel("—")
        self.source.setWordWrap(True)

        form = QFormLayout()
        form.addRow("内容", self.content)
        form.addRow("类型", self.kind)
        form.addRow("本地时间", self.due)
        form.addRow("隐私", self.show_content)
        self.history_button = QPushButton("版本历史…")
        version_row = QHBoxLayout()
        version_row.addWidget(self.original_time, 1)
        version_row.addWidget(self.history_button)
        form.addRow("原确认时间", version_row)

        self.save_button = QPushButton("确认并安排")
        self.save_button.setProperty("variant", "primary")
        self.complete_button = QPushButton("标记完成")
        self.snooze_button = QPushButton("稍后 10 分钟")
        self.cancel_button = QPushButton("取消")
        self.source_button = QPushButton("跳转来源")
        source_row = QHBoxLayout()
        source_row.addWidget(self.source, 1)
        source_row.addWidget(self.source_button)
        form.addRow("来源", source_row)
        self.delete_button = QPushButton("永久删除")
        self.delete_button.setProperty("variant", "danger")
        actions = QHBoxLayout()
        for button in (
            self.save_button,
            self.complete_button,
            self.snooze_button,
            self.cancel_button,
        ):
            actions.addWidget(button)
        actions.addStretch(1)
        actions.addWidget(self.delete_button)

        detail = QGroupBox("提醒详情")
        fields = QWidget()
        fields.setLayout(form)

        detail_scroll = QScrollArea()
        detail_scroll.setWidgetResizable(True)
        detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        detail_scroll.setWidget(fields)
        detail_layout = QVBoxLayout(detail)
        detail_layout.addWidget(detail_scroll, 1)
        detail_layout.addLayout(actions)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self.table)
        splitter.addWidget(detail)
        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 4)

        self.empty_state = QLabel()
        self.empty_state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_state.setWordWrap(True)
        self.empty_state.setProperty("uiRole", "description")
        self.results = QStackedWidget()
        self.results.addWidget(splitter)
        self.results.addWidget(self.empty_state)

        self.status = QLabel("提醒数据正在初始化…")
        self.status.setWordWrap(True)
        self.status.setProperty("uiRole", "status")

        layout = QVBoxLayout(self)
        layout.addLayout(header)
        layout.addWidget(description)
        layout.addLayout(toolbar)
        layout.addWidget(self.results, 1)
        layout.addWidget(self.status)

        self.refresh_button.clicked.connect(self._request_refresh)
        self.search.returnPressed.connect(self._request_refresh)
        self.filter.currentIndexChanged.connect(self._request_refresh)
        self.new_button.clicked.connect(self.create_requested.emit)
        self.export_button.clicked.connect(self.export_requested.emit)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.save_button.clicked.connect(self._save)
        self.complete_button.clicked.connect(self._complete)
        self.snooze_button.clicked.connect(self._snooze)
        self.cancel_button.clicked.connect(self._cancel)
        self.history_button.clicked.connect(self._request_versions)
        self.source_button.clicked.connect(self._open_source)
        self.delete_button.clicked.connect(self._delete)
        self._sync_controls()

    @property
    def selected_id(self) -> str | None:
        return self._selected_id

    def set_writable(self, writable: bool) -> None:
        self._writable = bool(writable)
        self.new_button.setEnabled(self._writable)
        self._sync_controls()

    def set_snapshot(self, value: object) -> None:
        if not isinstance(value, ReminderListSnapshot):
            self.set_status("提醒数据格式无效。", error=True)
            return
        previous = self._selected_id
        old = self._rows.get(previous or "")
        self._rows = {item.commitment_id: item for item in value.commitments}
        with QSignalBlocker(self.table):
            self.table.setRowCount(0)
            for commitment in value.commitments:
                row = self.table.rowCount()
                self.table.insertRow(row)
                version = commitment.current_version
                due = (
                    "待编辑"
                    if version.due_at_utc is None
                    else version.due_at_utc.astimezone().strftime("%Y-%m-%d %H:%M")
                )
                source = "手动创建"
                if commitment.source_kind.value == "chat":
                    source = "原聊天已删除" if commitment.source_deleted else "聊天命令"
                values = (
                    _KIND_LABELS[version.kind],
                    _STATUS_LABELS[commitment.status],
                    version.content,
                    due,
                    source,
                    commitment.updated_at.astimezone().strftime("%Y-%m-%d %H:%M"),
                )
                for column, text in enumerate(values):
                    item = QTableWidgetItem(text)
                    item.setData(Qt.ItemDataRole.UserRole, commitment.commitment_id)
                    self.table.setItem(row, column, item)
                if commitment.commitment_id == previous:
                    self.table.selectRow(row)
            if self.table.currentRow() < 0 and self.table.rowCount():
                self.table.selectRow(0)
        if not self.table.rowCount():
            self._selected_id = None
            self._clear_detail()
            self.empty_state.setText(
                "没有匹配的提醒。可以更改筛选条件或搜索词。"
                if value.query or value.status
                else "还没有提醒。点击“新建提醒”安排第一项。"
            )
            self.results.setCurrentWidget(self.empty_state)
        else:
            self.results.setCurrentIndex(0)
            self._selection_changed(previous=old)
        self.set_status(
            f"共 {len(value.commitments)} 项；其中 {value.outstanding_count} 项已到期待处理。"
        )

    def select_commitment(self, commitment_id: str) -> bool:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == commitment_id:
                self.table.selectRow(row)
                self.table.scrollToItem(item)
                return True
        return False

    def show_outstanding(self) -> None:
        self._show_filter("outstanding")

    def show_all(self) -> None:
        self._show_filter("")

    def _show_filter(self, status: str) -> None:
        had_query = bool(self.search.text())
        self.search.clear()
        index = self.filter.findData(status)
        if self.filter.currentIndex() != index:
            self.filter.setCurrentIndex(index)
        elif had_query:
            self._request_refresh()

    def set_status(self, text: str, *, error: bool = False) -> None:
        self.status.setText(str(text))
        if self.status.property("error") != error:
            self.status.setProperty("error", error)
            self.status.style().unpolish(self.status)
            self.status.style().polish(self.status)

    def _request_refresh(self, *_args: object) -> None:
        self.refresh_requested.emit(self.search.text(), str(self.filter.currentData() or ""))

    def _selection_changed(self, *, previous: TemporalCommitment | None = None) -> None:
        row = self.table.currentRow()
        item = None if row < 0 else self.table.item(row, 0)
        identifier = None if item is None else item.data(Qt.ItemDataRole.UserRole)
        commitment = self._rows.get(str(identifier)) if identifier is not None else None
        if commitment is None:
            self._selected_id = None
            self._clear_detail()
            return
        self._selected_id = commitment.commitment_id
        version = commitment.current_version
        # Scheduler refreshes may change another row (or only this row's
        # status). Do not erase an in-progress edit of this same version.
        if previous is None or previous.current_version != version:
            self.kind.setCurrentIndex(max(0, self.kind.findData(version.kind.value)))
            self.content.setPlainText(version.content)
            instant = version.due_at_utc
            local = (instant or datetime.now(UTC)).astimezone()
            wall = QDateTime(
                QDate(local.year, local.month, local.day),
                QTime(local.hour, local.minute, local.second),
                QTimeZone.utc(),
            )
            if instant is None:
                self._displayed_due_wall = None
                self.due.setMinimumDateTime(wall)
                self.due.setSpecialValueText("请选择时间")
            else:
                self._displayed_due_wall = local.replace(tzinfo=None, microsecond=0)
                self.due.setSpecialValueText("")
                self.due.clearMinimumDateTime()
            self.due.setDateTime(wall)
            self.show_content.setChecked(version.show_content)
        self.original_time.setText(
            "尚未确定"
            if version.original_local_time is None
            else f"{version.original_local_time} · {version.timezone_name} "
            f"(UTC{_offset_label(version.utc_offset_minutes)})"
        )
        if commitment.source_kind.value == "manual":
            self.source.setText("手动创建")
        elif commitment.source_deleted:
            self.source.setText("聊天来源已删除；提醒独立保留")
        else:
            self.source.setText("聊天命令，可跳转到原消息")
        self._sync_controls()

    def _current_spec(self) -> TemporalDraftSpec | None:
        qvalue = self.due.dateTime()
        wall = datetime(
            qvalue.date().year(),
            qvalue.date().month(),
            qvalue.date().day(),
            qvalue.time().hour(),
            qvalue.time().minute(),
            qvalue.time().second(),
        )
        version = self._rows[self._selected_id].current_version
        due = version.due_at_utc
        if due is not None and self._displayed_due_wall == wall:
            # Preserve the exact instant and original zone across edits in a
            # different zone, including an unmodified time in a repeated hour.
            original, name, offset = (
                version.original_local_time,
                version.timezone_name,
                version.utc_offset_minutes,
            )
        else:
            local = resolve_system_wall_time(wall)
            if local is None:
                return None
            due = local.astimezone(UTC)
            original = local.isoformat(timespec="seconds")
            name = getattr(local.tzinfo, "key", None) or local.tzname() or "local"
            offset = round(local.utcoffset().total_seconds() / 60)
        return TemporalDraftSpec(
            TemporalCommitmentKind(str(self.kind.currentData())),
            self.content.toPlainText().strip(),
            due,
            original,
            name,
            offset,
            self.show_content.isChecked(),
        )

    def _save(self) -> None:
        if self._selected_id is None:
            return
        if not self.content.toPlainText().strip():
            self.set_status("提醒内容不能为空。", error=True)
            return
        if len(self.content.toPlainText().strip()) > 500:
            self.set_status("提醒内容不能超过 500 字。", error=True)
            return
        if self.due.specialValueText() and self.due.dateTime() == self.due.minimumDateTime():
            self.set_status("请为待确认的提醒选择具体时间。", error=True)
            return
        spec = self._current_spec()
        if spec is None:
            self.set_status("该本地时间不存在或有两个对应时刻，请重新选择。", error=True)
            return
        if spec.due_at_utc is None or spec.due_at_utc <= datetime.now(UTC):
            self.set_status("请选择未来时间。", error=True)
            return
        self.save_requested.emit(self._selected_id, spec)

    def _complete(self) -> None:
        if self._selected_id is not None:
            self.complete_requested.emit(self._selected_id)

    def _snooze(self) -> None:
        if self._selected_id is not None:
            self.snooze_requested.emit(self._selected_id, 10)

    def _cancel(self) -> None:
        if self._selected_id is not None:
            self.cancel_requested.emit(self._selected_id)

    def _delete(self) -> None:
        if self._selected_id is not None:
            self.delete_requested.emit(self._selected_id)

    def _request_versions(self) -> None:
        if self._selected_id is not None:
            self.version_history_requested.emit(self._selected_id)

    def show_version_history(
        self, commitment_id: str, versions: tuple[TemporalCommitmentVersion, ...]
    ) -> None:
        if self._selected_id != commitment_id:
            return
        dialog = QDialog(self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle("提醒版本历史")
        history = QTextEdit(dialog)
        history.setReadOnly(True)
        entries = []
        for version in versions:
            privacy = "通知可显示正文" if version.show_content else "通知隐藏正文"
            timestamp = version.created_at.astimezone().strftime("%Y-%m-%d %H:%M:%S")
            due = version.original_local_time or "未指定"
            zone = version.timezone_name or ""
            entries.append(
                f"版本 {version.version_number} · {timestamp} · {_KIND_LABELS[version.kind]}\n"
                f"约定时间 {due} {zone} · {privacy}\n{version.content}"
            )
        history.setPlainText("\n\n".join(entries))
        layout = QVBoxLayout(dialog)
        layout.addWidget(history)
        dialog.resize(480, 320)
        dialog.open()

    def _open_source(self) -> None:
        commitment = self._rows.get(self._selected_id or "")
        if (
            commitment is not None
            and commitment.live_source_conversation_id
            and commitment.live_source_message_id
        ):
            self.source_requested.emit(
                commitment.live_source_conversation_id,
                commitment.live_source_message_id,
            )

    def _clear_detail(self) -> None:
        self.content.clear()
        self.original_time.setText("—")
        self.source.setText("—")
        self._sync_controls()

    def _sync_controls(self) -> None:
        commitment = self._rows.get(self._selected_id or "")
        present = commitment is not None
        terminal = bool(
            commitment
            and commitment.status
            in {TemporalCommitmentStatus.COMPLETED, TemporalCommitmentStatus.CANCELLED}
        )
        editable = self._writable and present and not terminal
        for widget in (self.kind, self.content, self.due, self.show_content):
            widget.setEnabled(editable)
        self.save_button.setEnabled(editable)
        self.save_button.setText(
            "确认并安排"
            if commitment is None or commitment.status is TemporalCommitmentStatus.DRAFT
            else "保存并重新安排"
        )
        self.complete_button.setEnabled(
            bool(
                editable
                and commitment
                and commitment.status
                in {
                    TemporalCommitmentStatus.SCHEDULED,
                    TemporalCommitmentStatus.DUE,
                    TemporalCommitmentStatus.SURFACED,
                }
            )
        )
        self.cancel_button.setEnabled(editable)
        self.snooze_button.setEnabled(
            bool(
                editable
                and commitment
                and commitment.status
                in {
                    TemporalCommitmentStatus.SCHEDULED,
                    TemporalCommitmentStatus.DUE,
                    TemporalCommitmentStatus.SURFACED,
                }
            )
        )
        self.history_button.setEnabled(present)
        self.delete_button.setEnabled(self._writable and present)
        self.source_button.setEnabled(
            bool(
                commitment
                and commitment.live_source_conversation_id
                and commitment.live_source_message_id
            )
        )


def _offset_label(value: int | None) -> str:
    if value is None:
        return "?"
    sign = "+" if value >= 0 else "-"
    absolute = abs(value)
    return f"{sign}{absolute // 60:02d}:{absolute % 60:02d}"
