"""Conversation history page backed by application-layer view data and signals."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from html import escape
from typing import Any

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from amadeus_desktop.storage_models import MessageSearchHit
from amadeus_desktop.ui.conversation_time import conversation_time

_MISSING = object()
_ROLE_LABELS = {"user": "你", "assistant": "Amadeus", "system": "系统"}
_STATUS_LABELS = {
    "pending": "等待中",
    "streaming": "生成中",
    "completed": "已完成",
    "user_stopped": "用户已停止",
    "stopped": "用户已停止",
    "shutdown": "应用退出时已停止",
    "failed": "失败",
}


class HistoryPage(QWidget):
    """Inspect and manage conversations without depending on a storage implementation."""

    refresh_requested = Signal()
    search_requested = Signal(str)
    search_more_requested = Signal(str)
    search_edited = Signal()
    message_hit_requested = Signal(str, str)
    conversation_selected = Signal(str)
    new_conversation_requested = Signal()
    rename_conversation_requested = Signal(str, str)
    delete_conversation_requested = Signal(str)
    clear_history_requested = Signal()
    load_older_messages_requested = Signal(str)
    open_source_conversation_requested = Signal(str)
    export_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("historyPage")
        self._recent_rows: list[dict[str, str]] = []
        self._listed_row_ids: set[str] = set()
        self._requested_query = ""
        self._search_revision = 0
        self._conversation_id: str | None = None
        self._message_rows: list[dict[str, str]] = []
        self._source_page_loading = False

        heading = QLabel("聊天历史")
        heading.setObjectName("settingsPageHeading")
        heading.setProperty("uiRole", "pageTitle")
        explanation = QLabel(
            "聊天正文保存在本机。删除聊天不会删除长期记忆；记忆来源会显示为已删除。"
        )
        explanation.setWordWrap(True)
        explanation.setProperty("uiRole", "description")

        self.refresh_button = QPushButton("刷新")
        self.new_button = QPushButton("新建会话")
        self.new_button.setProperty("variant", "primary")
        self.rename_button = QPushButton("重命名")
        self.delete_button = QPushButton("删除会话")
        self.delete_button.setProperty("variant", "danger")
        self.clear_button = QPushButton("清空全部聊天")
        self.clear_button.setProperty("variant", "danger")
        self.export_button = QPushButton("导出聊天 JSON…")
        self.export_button.setObjectName("exportChatHistory")

        header = QHBoxLayout()
        header.addWidget(heading, 1)
        header.addWidget(self.export_button)
        header.addWidget(self.new_button)
        toolbar = QHBoxLayout()
        toolbar.addWidget(self.refresh_button)
        toolbar.addWidget(self.rename_button)
        toolbar.addWidget(self.delete_button)
        toolbar.addStretch(1)
        toolbar.addWidget(self.clear_button)

        self.conversation_list = QListWidget()
        self.conversation_list.setObjectName("conversationList")
        self.conversation_list.setAccessibleName("会话列表")
        self.conversation_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.conversation_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.conversation_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.conversation_list.setMinimumWidth(148)
        self.search_mode_combo = QComboBox()
        self.search_mode_combo.setObjectName("historySearchMode")
        self.search_mode_combo.setAccessibleName("搜索范围")
        self.search_mode_combo.addItem("会话名称", "title")
        self.search_mode_combo.addItem("消息正文", "body")
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("historyTitleSearch")
        self.search_edit.setPlaceholderText("按会话名称搜索")
        self.search_edit.setAccessibleName("按会话名称搜索")
        self.search_edit.setClearButtonEnabled(True)
        self.search_notice = QLabel()
        self.search_notice.setWordWrap(True)
        self.search_notice.setProperty("uiRole", "description")
        self.search_notice.hide()
        self.search_more_button = QPushButton("加载更多匹配会话")
        self.search_more_button.setObjectName("historySearchMore")
        self.search_more_button.hide()
        self.search_more_button.clicked.connect(self._request_more_results)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(200)
        self._search_timer.timeout.connect(self._submit_search)
        self.search_edit.textChanged.connect(self._on_search_changed)
        self.search_edit.returnPressed.connect(self._submit_search)
        self.search_mode_combo.currentIndexChanged.connect(self._on_search_mode_changed)
        find = QShortcut(QKeySequence.StandardKey.Find, self)
        find.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        find.activated.connect(self._focus_search)

        conversation_column = QWidget()
        conversation_layout = QVBoxLayout(conversation_column)
        conversation_layout.setContentsMargins(0, 0, 0, 0)
        conversation_layout.addWidget(self.search_mode_combo)
        conversation_layout.addWidget(self.search_edit)
        conversation_layout.addWidget(self.search_notice)
        conversation_layout.addWidget(self.conversation_list, 1)
        conversation_layout.addWidget(self.search_more_button)

        self.current_title_label = QLabel("请选择会话")
        self.current_title_label.setObjectName("historyConversationTitle")
        self.current_title_label.setTextFormat(Qt.TextFormat.PlainText)
        self.current_title_label.setWordWrap(True)
        self.current_title_label.setProperty("uiRole", "sectionTitle")
        self.load_older_button = QPushButton("加载更早的 40 条")
        self.load_older_button.setVisible(False)
        self.open_source_button = QPushButton("打开完整会话")
        self.open_source_button.setToolTip("切换到来源消息所在的聊天")
        self.open_source_button.hide()

        message_actions = QHBoxLayout()
        message_actions.addWidget(self.load_older_button)
        message_actions.addWidget(self.open_source_button)
        message_actions.addStretch(1)

        self.message_view = QTreeWidget()
        self.message_view.setObjectName("historyMessageView")
        self.message_view.setAccessibleName("会话消息")
        self.message_view.setHeaderLabels(["角色", "时间", "状态", "内容"])
        self.message_view.setRootIsDecorated(False)
        self.message_view.setAlternatingRowColors(True)
        self.message_view.setWordWrap(True)
        self.message_view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.message_view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.message_view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.message_view.setUniformRowHeights(False)
        self.message_view.header().setStretchLastSection(True)

        self.message_empty_label = QLabel("选择会话后可查看消息。")
        self.message_empty_label.setObjectName("historyEmptyState")
        self.message_empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message_empty_label.setWordWrap(True)
        self.message_empty_label.setProperty("uiRole", "description")

        message_column = QWidget()
        message_layout = QVBoxLayout(message_column)
        message_layout.setContentsMargins(0, 0, 0, 0)
        message_layout.addWidget(self.current_title_label)
        message_layout.addLayout(message_actions)
        message_layout.addWidget(self.message_view, 1)
        message_layout.addWidget(self.message_empty_label)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setObjectName("historySplitter")
        splitter.addWidget(conversation_column)
        splitter.addWidget(message_column)
        splitter.setSizes([200, 480])
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)

        self.status_label = QLabel()
        self.status_label.setObjectName("historyStatus")
        self.status_label.setWordWrap(True)
        self.status_label.setProperty("uiRole", "status")

        layout = QVBoxLayout(self)
        layout.addLayout(header)
        layout.addWidget(explanation)
        layout.addLayout(toolbar)
        layout.addWidget(splitter, 1)
        layout.addWidget(self.status_label)

        self.refresh_button.clicked.connect(self.refresh_requested.emit)
        self.new_button.clicked.connect(self.new_conversation_requested.emit)
        self.rename_button.clicked.connect(self._request_rename)
        self.delete_button.clicked.connect(self._request_delete)
        self.clear_button.clicked.connect(self._request_clear)
        self.export_button.clicked.connect(self.export_requested.emit)
        self.load_older_button.clicked.connect(self._request_older_messages)
        self.open_source_button.clicked.connect(self._request_open_source_conversation)
        self.conversation_list.currentItemChanged.connect(self._on_conversation_changed)
        self.conversation_list.itemClicked.connect(self._open_search_result)
        open_result = QShortcut(self.conversation_list)
        open_result.setKeys([QKeySequence(Qt.Key.Key_Return), QKeySequence(Qt.Key.Key_Enter)])
        open_result.setContext(Qt.ShortcutContext.WidgetShortcut)
        open_result.activated.connect(
            lambda: self._open_search_result(self.conversation_list.currentItem())
        )
        self._sync_actions()
        self._render_messages()

    @property
    def current_conversation_id(self) -> str | None:
        return self._conversation_id

    @property
    def message_ids(self) -> tuple[str, ...]:
        return tuple(row["message_id"] for row in self._message_rows)

    @property
    def search_query(self) -> str:
        return self.search_edit.text().strip()

    @property
    def search_mode(self) -> str:
        return self.search_mode_combo.currentData()

    @property
    def submitted_search_query(self) -> str:
        return self._requested_query

    @property
    def _showing_message_hits(self) -> bool:
        return self.search_mode == "body" and bool(self.search_query)

    @property
    def search_revision(self) -> int:
        return self._search_revision

    def clear_search(self) -> None:
        self.search_edit.clear()

    def _focus_search(self) -> None:
        self.search_edit.setFocus()
        self.search_edit.selectAll()

    def _on_search_mode_changed(self) -> None:
        body = self.search_mode == "body"
        prompt = "输入原话，回车搜索" if body else "按会话名称搜索"
        self.search_edit.setPlaceholderText(prompt)
        self.search_edit.setAccessibleName(prompt)
        self.search_more_button.setText("加载更多匹配消息" if body else "加载更多匹配会话")
        self._on_search_changed()
        self._focus_search()

    def _on_search_changed(self) -> None:
        self._search_timer.stop()
        self._search_revision += 1
        self._requested_query = ""
        searching = bool(self.search_query)
        self.search_notice.setVisible(searching)
        self.search_more_button.hide()
        self.conversation_list.setWordWrap(self._showing_message_hits)
        list_name = "匹配消息" if self._showing_message_hits else "会话列表"
        self.conversation_list.setAccessibleName(list_name)
        if searching:
            self._show_rows([])
            if self.search_mode == "body":
                self.search_notice.setText("按回车搜索消息正文。")
            else:
                self.search_notice.setText("正在查找会话…")
                self._search_timer.start()
        else:
            self._show_rows(self._recent_rows)
        self._sync_actions()
        self.search_edited.emit()

    def _submit_search(self) -> None:
        self._search_timer.stop()
        if self.search_query:
            self._requested_query = self.search_query
            self.search_more_button.hide()
            self.search_notice.setText(
                "正在查找消息…" if self.search_mode == "body" else "正在查找会话…"
            )
            self.search_requested.emit(self.search_query)

    def _request_more_results(self) -> None:
        if self.search_query and self.search_more_button.isEnabled():
            self.search_more_button.setEnabled(False)
            self.search_notice.setText("正在加载更多结果…")
            self.search_more_requested.emit(self.search_query)

    def set_search_results(
        self,
        query: str,
        conversations: Iterable[object],
        has_more: bool = False,
        *,
        append: bool = False,
    ) -> None:
        if self.search_mode != "title" or not query or query != self._requested_query:
            return
        rows = [_conversation_row(conversation) for conversation in conversations]
        self._show_rows(rows, append=append)
        self._update_search_count(has_more, "个", "会话")

    def set_message_search_results(
        self,
        query: str,
        hits: Iterable[MessageSearchHit],
        has_more: bool = False,
        *,
        append: bool = False,
    ) -> None:
        if self.search_mode != "body" or not query or query != self._requested_query:
            return
        with QSignalBlocker(self.conversation_list):
            if not append:
                self.conversation_list.clear()
                self._listed_row_ids.clear()
            for hit in hits:
                if hit.message_id in self._listed_row_ids:
                    continue
                self._listed_row_ids.add(hit.message_id)
                role = _ROLE_LABELS[hit.role]
                stamp = hit.created_at.astimezone().strftime("%Y-%m-%d %H:%M")
                heading = f"{hit.conversation_title}\n{role} · {stamp}\n"
                snippet = " ".join(hit.snippet.splitlines())
                item = QListWidgetItem(heading + snippet)
                item.setData(Qt.ItemDataRole.UserRole, hit.conversation_id)
                item.setData(Qt.ItemDataRole.UserRole + 1, hit.message_id)
                item.setToolTip(
                    f'<p style="white-space: pre-wrap">{escape(heading + hit.snippet)}</p>'
                )
                self.conversation_list.addItem(item)
        self._update_search_count(has_more, "条", "消息")

    def _update_search_count(self, has_more: bool, unit: str, label: str) -> None:
        count = self.conversation_list.count()
        self.search_more_button.setVisible(has_more)
        self.search_more_button.setEnabled(has_more)
        if has_more:
            self.search_notice.setText(f"已显示 {count} {unit}匹配{label}")
        elif count:
            self.search_notice.setText(f"找到 {count} {unit}{label}")
        else:
            self.search_notice.setText(f"没有匹配的{label}，可更换关键词。")
        self._sync_actions()

    def set_search_error(self, query: str, *, append: bool = False) -> None:
        if query and query == self.search_query == self._requested_query:
            if append:
                self.search_notice.setText("加载失败，可再次点击加载更多。")
                self.search_more_button.show()
                self.search_more_button.setEnabled(True)
            else:
                self._show_rows([])
                self.search_notice.setText("搜索失败，按回车重试。")
                self.search_more_button.hide()
            self._sync_actions()

    def _open_search_result(self, item: QListWidgetItem | None) -> None:
        conversation_id = _item_id(item)
        if not self.search_query or conversation_id is None or item is None:
            return
        if self.search_mode == "body":
            message_id = item.data(Qt.ItemDataRole.UserRole + 1)
            if message_id:
                self.message_hit_requested.emit(conversation_id, message_id)
        else:
            self.conversation_selected.emit(conversation_id)

    def set_conversations(
        self,
        conversations: Iterable[object],
        selected_id: str | None = None,
    ) -> None:
        """Replace the conversation list without treating the refresh as user input."""

        previous_id = selected_id or self.current_conversation_id
        rows = [_conversation_row(conversation) for conversation in conversations]
        self._recent_rows = rows
        selected_row = next((row for row in rows if row["conversation_id"] == previous_id), None)
        if selected_row is None and rows:
            selected_row = rows[0]
        active_id = selected_row["conversation_id"] if selected_row else None
        if active_id != self._conversation_id:
            self._message_rows = []
            self.load_older_button.hide()
            self.open_source_button.hide()
            self.set_source_page_loading(False)
            self._conversation_id = active_id
            self._render_messages()
        self.current_title_label.setText(selected_row["title"] if selected_row else "请选择会话")
        if not self.search_query:
            self._show_rows(rows)
        elif not self._showing_message_hits:
            self._highlight_conversation(active_id)
        self._sync_actions()

    def _show_rows(self, rows: list[dict[str, str]], *, append: bool = False) -> None:
        with QSignalBlocker(self.conversation_list):
            if not append:
                self.conversation_list.clear()
                self._listed_row_ids.clear()
            for row in rows:
                if row["conversation_id"] in self._listed_row_ids:
                    continue
                self._listed_row_ids.add(row["conversation_id"])
                item = QListWidgetItem(_conversation_item_text(row))
                item.setData(Qt.ItemDataRole.UserRole, row["conversation_id"])
                item.setToolTip(row["title"])
                self.conversation_list.addItem(item)
                if not append and row["conversation_id"] == self._conversation_id:
                    self.conversation_list.setCurrentItem(item)

    def _highlight_conversation(self, conversation_id: str | None) -> None:
        with QSignalBlocker(self.conversation_list):
            for index in range(self.conversation_list.count()):
                if _item_id(self.conversation_list.item(index)) == conversation_id:
                    self.conversation_list.setCurrentRow(index)
                    return
            self.conversation_list.setCurrentRow(-1)

    def select_conversation(self, conversation_id: str, *, emit: bool = False) -> bool:
        if self._showing_message_hits:
            return False
        for index in range(self.conversation_list.count()):
            item = self.conversation_list.item(index)
            if _item_id(item) != conversation_id:
                continue
            if emit:
                self.conversation_list.setCurrentItem(item)
                if self.search_query:
                    self._open_search_result(item)
            else:
                with QSignalBlocker(self.conversation_list):
                    self.conversation_list.setCurrentItem(item)
                self._conversation_id = conversation_id
                self.current_title_label.setText(item.toolTip())
                self._sync_actions()
            return True
        return False

    def set_messages(
        self,
        conversation_id: str,
        messages: Iterable[object],
        *,
        prepend: bool = False,
        has_older: bool = False,
        source_preview: bool = False,
    ) -> None:
        """Render one page of messages; prepending is idempotent by stable message ID."""

        rows = [_message_row(message) for message in messages]
        if prepend:
            if conversation_id != self._conversation_id:
                return
            existing_ids = {row["message_id"] for row in self._message_rows}
            rows = [row for row in rows if row["message_id"] not in existing_ids]
            self._message_rows = rows + self._message_rows
        else:
            self._conversation_id = conversation_id
            self._message_rows = rows
            self.select_conversation(conversation_id)
        self.load_older_button.setVisible(has_older)
        self.open_source_button.setVisible(source_preview)
        self.set_source_page_loading(False)
        self._render_messages(prepended=rows if prepend else None)

    def set_source_page_loading(self, loading: bool) -> None:
        self._source_page_loading = loading
        self.load_older_button.setText("正在加载…" if loading else "加载更早的 40 条")
        self._sync_actions()

    def clear_source_preview(self) -> None:
        """Drop obsolete source content while keeping the conversation list usable."""
        self._conversation_id = None
        self._message_rows = []
        if not self._showing_message_hits:
            self._highlight_conversation(None)
        self.current_title_label.setText("请选择会话")
        self.load_older_button.hide()
        self.open_source_button.hide()
        self.set_source_page_loading(False)
        self._render_messages()

    def focus_message(self, message_id: str) -> bool:
        for index in range(self.message_view.topLevelItemCount()):
            item = self.message_view.topLevelItem(index)
            if str(item.data(0, Qt.ItemDataRole.UserRole)) != message_id:
                continue
            self.message_view.setCurrentItem(item)
            self.message_view.scrollToItem(item)
            return True
        return False

    def set_status(self, text: str, *, error: bool = False) -> None:
        self.status_label.setText(text)
        self.status_label.setProperty("error", error)
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)

    @Slot(QListWidgetItem, QListWidgetItem)
    def _on_conversation_changed(
        self,
        current: QListWidgetItem | None,
        previous: QListWidgetItem | None,
    ) -> None:
        del previous
        if self.search_query:
            self._sync_actions()
            return
        conversation_id = _item_id(current)
        if not self.open_source_button.isHidden():
            # A streaming chat can decline a switch. Keep the preview until the
            # controller confirms which conversation actually opened.
            self._sync_actions()
            if conversation_id is not None and conversation_id != self._conversation_id:
                self.conversation_selected.emit(conversation_id)
            return
        self._conversation_id = conversation_id
        self._message_rows = []
        self.load_older_button.setVisible(False)
        self.open_source_button.hide()
        self.set_source_page_loading(False)
        self.current_title_label.setText(current.toolTip() if current else "请选择会话")
        self._render_messages()
        self._sync_actions()
        if conversation_id is not None:
            self.conversation_selected.emit(conversation_id)

    @Slot()
    def _request_rename(self) -> None:
        conversation_id = self.current_conversation_id
        if conversation_id is None:
            return
        current_title = self.current_title_label.text()
        title, accepted = QInputDialog.getText(
            self,
            "重命名会话",
            "会话名称：",
            text=current_title,
        )
        title = title.strip()
        if accepted and title and title != current_title:
            self.rename_conversation_requested.emit(conversation_id, title)

    @Slot()
    def _request_delete(self) -> None:
        conversation_id = self.current_conversation_id
        if conversation_id is None:
            return
        self.delete_conversation_requested.emit(conversation_id)

    @Slot()
    def _request_clear(self) -> None:
        self.clear_history_requested.emit()

    @Slot()
    def _request_older_messages(self) -> None:
        if self.current_conversation_id is not None:
            if not self.open_source_button.isHidden():
                self.set_source_page_loading(True)
            self.load_older_messages_requested.emit(self.current_conversation_id)

    @Slot()
    def _request_open_source_conversation(self) -> None:
        if self.current_conversation_id is not None:
            self.open_source_conversation_requested.emit(self.current_conversation_id)

    def _render_messages(self, *, prepended: list[dict[str, str]] | None = None) -> None:
        anchor = self.message_view.itemAt(0, 0) if prepended else None
        old_y = self.message_view.visualItemRect(anchor).top() if anchor is not None else 0
        with QSignalBlocker(self.message_view):
            if prepended is None:
                self.message_view.clear()
            items = []
            rows = self._message_rows if prepended is None else prepended
            for row in rows:
                item = QTreeWidgetItem(
                    [row["role"], row["created_at"], row["status"], row["content"]]
                )
                item.setData(0, Qt.ItemDataRole.UserRole, row["message_id"])
                item.setToolTip(3, row["content"])
                items.append(item)
            self.message_view.insertTopLevelItems(0, items)
        has_messages = bool(self._message_rows)
        self.message_view.setVisible(has_messages)
        if has_messages:
            self.message_empty_label.hide()
        else:
            self.message_empty_label.setText(
                "此会话还没有消息。" if self._conversation_id else "选择会话后可查看消息。"
            )
            self.message_empty_label.show()
        for column in range(3):
            self.message_view.resizeColumnToContents(column)
        if anchor is not None:
            self.message_view.doItemsLayout()
            # Keep the first visible row at the same pixel, including a partially visible row.
            bar = self.message_view.verticalScrollBar()
            bar.setValue(bar.value() + self.message_view.visualItemRect(anchor).top() - old_y)

    def _sync_actions(self) -> None:
        selected = (
            not self._showing_message_hits
            and self.current_conversation_id is not None
            and self.current_conversation_id == _item_id(self.conversation_list.currentItem())
        )
        self.rename_button.setEnabled(selected)
        self.delete_button.setEnabled(selected)
        self.load_older_button.setEnabled(
            self._conversation_id is not None and not self._source_page_loading
        )
        self.clear_button.setEnabled(bool(self._recent_rows) and not self.search_query)


def _conversation_row(value: object) -> dict[str, str]:
    conversation_id = str(_member(value, "conversation_id", "id"))
    title = str(_member(value, "title", "name", default="未命名会话")).strip()
    updated_at = conversation_time(
        _member(value, "last_activity_at", "updated_at", "created_at", default="")
    )
    count = _member(value, "message_count", "count", default="")
    return {
        "conversation_id": conversation_id,
        "title": title or "未命名会话",
        "updated_at": updated_at,
        "message_count": "" if count in (None, "") else str(count),
    }


def _conversation_item_text(row: Mapping[str, str]) -> str:
    details = [value for value in (row["updated_at"], row["message_count"]) if value]
    if row["message_count"]:
        details[-1] = f"{row['message_count']} 条消息"
    return row["title"] if not details else f"{row['title']}\n{' · '.join(details)}"


def _message_row(value: object) -> dict[str, str]:
    role = _enum_text(_member(value, "role", default="assistant")).lower()
    status = _enum_text(_member(value, "status", default="")).lower()
    terminal_reason = _enum_text(_member(value, "terminal_reason", default="")).lower()
    status_key = "shutdown" if status == "stopped" and terminal_reason == "shutdown" else status
    return {
        "message_id": str(_member(value, "message_id", "id")),
        "role": _ROLE_LABELS.get(role, role or "未知"),
        "created_at": conversation_time(_member(value, "created_at", "timestamp", default="")),
        "status": _STATUS_LABELS.get(status_key, status_key),
        "content": str(_member(value, "content", "text", default="")),
    }


def _item_id(item: QListWidgetItem | None) -> str | None:
    if item is None:
        return None
    value = item.data(Qt.ItemDataRole.UserRole)
    return None if value is None else str(value)


def _enum_text(value: object) -> str:
    return str(getattr(value, "value", value))


def _member(value: object, *names: str, default: Any = _MISSING) -> Any:
    if isinstance(value, Mapping):
        for name in names:
            if name in value:
                return value[name]
    else:
        for name in names:
            if hasattr(value, name):
                return getattr(value, name)
    if default is not _MISSING:
        return default
    joined = ", ".join(names)
    raise ValueError(f"History view data is missing one of these fields: {joined}")
