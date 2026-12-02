from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QInputDialog

from amadeus_desktop.storage_models import MessageSearchHit, StoredMessageRole
from amadeus_desktop.ui.history_page import HistoryPage


@dataclass(frozen=True)
class ConversationView:
    conversation_id: str
    title: str
    updated_at: str
    message_count: int


def make_page(qtbot) -> HistoryPage:
    page = HistoryPage()
    qtbot.addWidget(page)
    return page


def test_refresh_is_signal_safe_and_duck_typed_messages_prepend_idempotently(qtbot) -> None:
    page = make_page(qtbot)
    selected: list[str] = []
    page.conversation_selected.connect(selected.append)

    page.set_conversations(
        [
            ConversationView("c1", "咖啡", "2026-08-01 10:00", 2),
            {"id": "c2", "name": "工作", "last_activity_at": "2026-08-01 11:00"},
        ]
    )

    assert selected == []
    assert page.current_conversation_id == "c1"
    assert "咖啡" in page.conversation_list.item(0).text()

    page.set_messages(
        "c1",
        [{"id": "m2", "role": "assistant", "text": "第二条", "status": "completed"}],
        has_older=True,
    )
    page.set_messages(
        "c1",
        [
            {"message_id": "m0", "role": "user", "content": "更早第一条"},
            {"message_id": "m1", "role": "assistant", "content": "更早第二条"},
            {"message_id": "m2", "role": "assistant", "content": "重复"},
        ],
        prepend=True,
        has_older=False,
    )

    assert page.message_ids == ("m0", "m1", "m2")
    assert page.focus_message("m1")
    assert not page.focus_message("missing")
    assert page.message_view.currentItem().text(3) == "更早第二条"
    assert page.load_older_button.isHidden()


def test_user_selection_and_non_destructive_toolbar_actions_emit_stable_ids(qtbot) -> None:
    page = make_page(qtbot)
    page.set_conversations(
        [
            {"conversation_id": "c1", "title": "第一段"},
            {"conversation_id": "c2", "title": "第二段"},
        ]
    )
    selected: list[str] = []
    refreshed: list[bool] = []
    created: list[bool] = []
    older: list[str] = []
    exports: list[bool] = []
    page.conversation_selected.connect(selected.append)
    page.refresh_requested.connect(lambda: refreshed.append(True))
    page.new_conversation_requested.connect(lambda: created.append(True))
    page.load_older_messages_requested.connect(older.append)
    page.export_requested.connect(lambda: exports.append(True))

    page.conversation_list.setCurrentRow(1)
    page.refresh_button.click()
    page.new_button.click()
    page.set_messages("c2", [], has_older=True)
    page.load_older_button.click()
    page.export_button.click()

    assert selected == ["c2"]
    assert refreshed == [True]
    assert created == [True]
    assert older == ["c2"]
    assert exports == [True]


def test_shutdown_recovery_is_not_labeled_as_user_stop(qtbot) -> None:
    page = make_page(qtbot)
    page.set_conversations([{"id": "c1", "title": "恢复会话"}])
    page.set_messages(
        "c1",
        [
            {
                "id": "assistant-shutdown",
                "role": "assistant",
                "content": "应用退出前的部分回复",
                "status": "stopped",
                "terminal_reason": "shutdown",
            }
        ],
    )

    assert page.message_view.topLevelItem(0).text(2) == "应用退出时已停止"


def test_source_preview_paging_keeps_selection_and_visible_row(qtbot) -> None:
    page = make_page(qtbot)
    page.resize(680, 440)
    page.show()
    page.set_conversations([{"id": "source", "title": "一段旧会话"}])
    messages = [{"id": f"m{i}", "content": f"合成消息 {i}"} for i in range(80)]
    page.set_messages("source", messages[40:], has_older=True, source_preview=True)
    assert page.focus_message("m79")
    view = page.message_view
    selected = view.currentItem()
    bar = view.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 100)
    bar.setValue(bar.maximum() // 2 + 3)
    anchor = view.itemAt(0, 0)
    assert anchor is not None and anchor is not selected
    old_y = view.visualItemRect(anchor).top()

    earlier = []
    opened = []
    page.load_older_messages_requested.connect(earlier.append)
    page.open_source_conversation_requested.connect(opened.append)
    page.load_older_button.click()
    page.load_older_button.click()
    assert earlier == ["source"]
    assert not page.load_older_button.isEnabled()
    assert page.open_source_button.isEnabled()
    page.set_source_page_loading(False)
    page.load_older_button.click()
    assert earlier == ["source", "source"]
    page.set_messages("source", messages[:41], prepend=True, source_preview=True)
    assert page.message_ids == tuple(f"m{i}" for i in range(80))
    assert view.currentItem() is selected
    assert view.itemAt(0, 0) is anchor
    assert view.visualItemRect(anchor).top() == old_y
    assert page.load_older_button.isHidden()
    assert opened == []
    page.open_source_button.click()
    assert opened == ["source"]


def test_switching_to_regular_history_discards_late_source_rows(qtbot) -> None:
    page = make_page(qtbot)
    page.set_conversations([{"id": "source", "title": "来源"}, {"id": "chat", "title": "聊天"}])
    page.set_messages("source", [{"id": "m1"}], has_older=True, source_preview=True)
    page.load_older_button.click()
    page.set_messages("chat", [{"id": "m2"}], has_older=True)
    page.set_messages("source", [{"id": "m0"}], prepend=True, source_preview=True)
    assert page.current_conversation_id == "chat"
    assert page.message_ids == ("m2",)
    assert page.open_source_button.isHidden()
    assert not page.load_older_button.isHidden()
    assert page.load_older_button.isEnabled()


def test_rename_trims_title_and_ignores_cancel_or_unchanged(monkeypatch, qtbot) -> None:
    page = make_page(qtbot)
    page.set_conversations([{"id": "c1", "title": "旧名称"}])
    renamed: list[tuple[str, str]] = []
    page.rename_conversation_requested.connect(
        lambda conversation_id, title: renamed.append((conversation_id, title))
    )

    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("  新名称  ", True))
    qtbot.mouseClick(page.rename_button, Qt.MouseButton.LeftButton)
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("旧名称", True))
    page.rename_button.click()
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("取消", False))
    page.rename_button.click()

    assert renamed == [("c1", "新名称")]


def test_delete_and_clear_delegate_confirmation_to_controller(qtbot) -> None:
    page = make_page(qtbot)
    page.set_conversations([{"id": "c1", "title": "私人会话"}])
    deleted: list[str] = []
    cleared: list[bool] = []
    page.delete_conversation_requested.connect(deleted.append)
    page.clear_history_requested.connect(lambda: cleared.append(True))

    page.delete_button.click()
    page.clear_button.click()

    assert deleted == ["c1"]
    assert cleared == [True]


def test_search_keeps_the_open_conversation_until_a_result_is_activated(qtbot) -> None:
    page = make_page(qtbot)
    page.show()
    recent = {"id": "recent", "title": "最近会话"}
    older = {"id": "old", "title": "一年前的菜谱"}
    page.set_conversations([recent])
    page.set_messages("recent", [{"id": "m1", "content": "最近的消息"}])
    selected = []
    page.conversation_selected.connect(selected.append)
    with qtbot.waitSignal(page.search_requested) as request:
        page.search_edit.setText("菜谱")
    assert request.args == ["菜谱"]
    page.set_search_results("菜谱", [older], has_more=True)
    assert "已显示 1 个匹配" in page.search_notice.text()
    assert page.search_more_button.isVisible()
    assert page.current_conversation_id == "recent"
    assert page.message_ids == ("m1",)
    assert page.conversation_list.currentRow() == -1
    page.conversation_list.setCurrentRow(0)
    assert not selected
    assert not page.delete_button.isEnabled()
    assert not page.clear_button.isEnabled()

    page.conversation_list.setFocus()
    qtbot.waitUntil(page.conversation_list.hasFocus)
    qtbot.keyClick(page.conversation_list, Qt.Key.Key_Return)
    assert selected == ["old"]
    assert page.current_conversation_id == "recent"
    page.set_conversations([recent, older], "old")
    page.set_messages("old", [{"id": "m2", "content": "较早的消息"}])
    assert page.conversation_list.count() == 1
    assert page.delete_button.isEnabled()
    assert page.current_title_label.text() == "一年前的菜谱"
    page.clear_search()
    assert page.conversation_list.currentRow() == 1
    assert page.message_ids == ("m2",)
    assert page.clear_button.isEnabled()
    assert selected == ["old"]


def test_search_drops_late_rows_and_errors_after_edits_or_clear(qtbot) -> None:
    page = make_page(qtbot)
    page.set_conversations([{"id": "current", "title": "当前会话"}])
    first = {"id": "old", "title": "旧会话"}
    requests = []
    page.search_requested.connect(requests.append)
    page.search_edit.setText("旧")
    qtbot.keyClick(page.search_edit, Qt.Key.Key_Return)
    revision = page.search_revision
    page.search_edit.setText("无匹配")
    page.set_search_results("旧", [first])
    page.set_search_error("旧")
    assert page.conversation_list.count() == 0
    assert "正在查找" in page.search_notice.text()
    qtbot.keyClick(page.search_edit, Qt.Key.Key_Return)
    page.set_search_results("无匹配", [])
    assert "没有匹配" in page.search_notice.text()
    page.set_search_error("无匹配")
    assert "回车重试" in page.search_notice.text()
    qtbot.keyClick(page.search_edit, Qt.Key.Key_Return)
    assert requests == ["旧", "无匹配", "无匹配"]
    page.clear_search()
    page.search_edit.setText("旧")
    assert page.search_revision > revision
    page.set_search_results("旧", [first])
    assert page.conversation_list.count() == 0
    page.clear_search()
    page.set_search_results("无匹配", [])
    assert page.search_notice.isHidden()
    assert page.conversation_list.count() == 1
    assert page.current_conversation_id == "current"


def test_find_shortcut_and_result_click_open_only_the_clicked_id(qtbot) -> None:
    page = make_page(qtbot)
    page.show()
    page.set_conversations([{"id": "active", "title": "今天"}])
    page.refresh_button.setFocus()
    qtbot.waitUntil(page.refresh_button.hasFocus)
    qtbot.keyClick(page.refresh_button, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    assert page.search_edit.hasFocus()
    page.search_edit.setText("旅行")
    qtbot.keyClick(page.search_edit, Qt.Key.Key_Return)
    results = [{"id": "same1", "title": "旅行"}, {"id": "same2", "title": "旅行"}]
    page.set_search_results("旅行", results)
    selected = []
    page.conversation_selected.connect(selected.append)
    second = page.conversation_list.visualItemRect(page.conversation_list.item(1)).center()
    qtbot.mouseClick(page.conversation_list.viewport(), Qt.MouseButton.LeftButton, pos=second)
    assert selected == ["same2"]
    assert page.current_conversation_id == "active"


def test_paging_keeps_scroll_and_selection_across_retries_and_drops_stale_append(qtbot) -> None:
    page = make_page(qtbot)
    page.resize(680, 460)
    page.show()
    page.set_conversations([{"id": "active", "title": "当前会话"}])
    page.search_edit.setText("新对话")
    qtbot.keyClick(page.search_edit, Qt.Key.Key_Return)
    rows = [{"id": f"same{i}", "title": "新对话"} for i in range(61)]
    page.set_search_results("新对话", rows[:40], has_more=True)
    page.conversation_list.setCurrentRow(25)
    scroll = page.conversation_list.verticalScrollBar()
    qtbot.waitUntil(lambda: scroll.maximum() > 5)
    scroll.setValue(10)
    position = scroll.value()
    selected_item = page.conversation_list.currentItem()
    requested = []
    page.search_more_requested.connect(requested.append)
    page.search_more_button.setFocus()
    qtbot.waitUntil(page.search_more_button.hasFocus)
    qtbot.keyClick(page.search_more_button, Qt.Key.Key_Space)
    page.search_more_button.click()
    assert requested == ["新对话"]
    assert not page.search_more_button.isEnabled()
    page.set_search_error("新对话", append=True)
    assert page.conversation_list.count() == 40
    page.search_more_button.click()
    assert requested == ["新对话", "新对话"]
    page.set_search_results("新对话", rows[39:60], has_more=True, append=True)
    assert page.conversation_list.count() == 60
    assert page.conversation_list.currentItem() is selected_item
    assert scroll.value() == position
    page.search_more_button.click()
    page.set_search_results("新对话", rows[60:], append=True)
    assert page.conversation_list.count() == 61
    assert page.search_more_button.isHidden()
    page.search_edit.setText("新词")
    qtbot.keyClick(page.search_edit, Qt.Key.Key_Return)
    page.set_search_results("新对话", rows[60:], append=True)
    page.set_search_error("新对话", append=True)
    assert page.search_more_button.isHidden()
    assert page.conversation_list.count() == 0


def test_message_search_opens_exact_hit_and_keeps_list_through_preview_and_paging(qtbot) -> None:
    page = make_page(qtbot)
    page.resize(680, 520)
    page.show()
    old_chat = {"conversation_id": "old", "title": "新对话"}
    page.set_conversations([old_chat])
    page.set_messages("old", [{"id": "active", "content": "当前聊天"}])
    page.search_mode_combo.setCurrentIndex(1)
    searches, previews, switches = [], [], []
    page.search_requested.connect(searches.append)
    page.message_hit_requested.connect(
        lambda conversation, message: previews.append((conversation, message))
    )
    page.conversation_selected.connect(switches.append)
    with qtbot.assertNotEmitted(page.search_requested, wait=250):
        page.search_edit.setText("A  B")
    assert page.submitted_search_query == ""
    qtbot.keyClick(page.search_edit, Qt.Key.Key_Return)
    assert searches == ["A  B"]
    stamp = datetime(2026, 12, 2, 10, 5, tzinfo=UTC)
    hits = [
        MessageSearchHit("old", "新对话", f"m{i}", 10 - i, role, stamp, f"第{i}条 A  B\n<img> 原文")
        for i, role in enumerate([StoredMessageRole.USER, StoredMessageRole.ASSISTANT] * 2)
    ]
    page.set_message_search_results("A  B", hits[:2], has_more=True)
    assert page.conversation_list.count() == 2
    second = page.conversation_list.item(1)
    assert "新对话" in second.text() and "Amadeus" in second.text()
    assert stamp.astimezone().strftime("%Y-%m-%d %H:%M") in second.text()
    assert "A  B <img> 原文" in second.text()
    assert "A  B\n&lt;img&gt; 原文" in second.toolTip()
    assert "<img>" not in second.toolTip()
    page.conversation_list.setCurrentRow(1)
    assert previews == []
    page.conversation_list.setFocus()
    qtbot.waitUntil(page.conversation_list.hasFocus)
    qtbot.keyClick(page.conversation_list, Qt.Key.Key_Return)
    assert previews == [("old", "m1")]
    page.clear_source_preview()
    page.set_conversations([old_chat], "old")
    page.set_messages("old", [{"id": "m1", "content": "A  B"}], source_preview=True)
    assert page.focus_message("m1")
    assert page.conversation_list.currentItem() is second
    assert page.current_title_label.text() == "新对话"
    assert not page.delete_button.isEnabled()
    assert not page.rename_button.isEnabled()
    assert not page.clear_button.isEnabled()
    assert page.search_query == "A  B"
    with qtbot.waitSignal(page.search_more_requested) as more:
        page.search_more_button.click()
    assert more.args == ["A  B"]
    page.set_message_search_results("A  B", hits[1:], append=True)
    assert page.conversation_list.count() == 4
    assert page.conversation_list.currentItem() is second
    assert page.search_more_button.isHidden()
    page.conversation_list.scrollToTop()
    first = page.conversation_list.visualItemRect(page.conversation_list.item(0)).center()
    qtbot.mouseClick(page.conversation_list.viewport(), Qt.MouseButton.LeftButton, pos=first)
    assert previews[-1] == ("old", "m0")
    assert switches == []


def test_changing_scope_ignores_results_for_other_scope_with_same_keyword(qtbot) -> None:
    page = make_page(qtbot)
    page.set_conversations([{"id": "recent", "title": "最近会话"}])
    page.search_edit.setText("同词")
    qtbot.keyClick(page.search_edit, Qt.Key.Key_Return)
    page.search_mode_combo.setCurrentIndex(1)
    assert page.search_query == "同词"
    assert page.submitted_search_query == ""
    qtbot.keyClick(page.search_edit, Qt.Key.Key_Return)
    page.set_search_results("同词", [{"id": "wrong", "title": "同词"}])
    assert page.conversation_list.count() == 0
    page.set_message_search_results("同词", [])
    assert "没有匹配的消息" in page.search_notice.text()
    page.search_mode_combo.setCurrentIndex(0)
    qtbot.keyClick(page.search_edit, Qt.Key.Key_Return)
    page.set_search_results("同词", [{"id": "found", "title": "同词"}])
    page.set_message_search_results("同词", [])
    assert page.conversation_list.count() == 1
    assert page.conversation_list.item(0).data(Qt.ItemDataRole.UserRole) == "found"
