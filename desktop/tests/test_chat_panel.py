from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage, QTextOption
from PySide6.QtWidgets import QWidget

from amadeus_desktop.chat_models import AttachmentKind, AttachmentSnapshot, AttachmentSource
from amadeus_desktop.focus_mode import FOCUS_STATUS_TEXT
from amadeus_desktop.ui.chat_panel import ChatPanel


class State(StrEnum):
    IDLE = "idle"
    SENDING = "sending"
    WAITING_FIRST_CHUNK = "waiting_first_chunk"
    STREAMING = "streaming"
    FAILED = "failed"


@dataclass(frozen=True)
class Message:
    message_id: str
    role: str
    content: str
    status: str


@dataclass(frozen=True)
class Turn:
    turn_id: str
    user_message: Message
    assistant_message: Message
    terminal_reason: str | None = None
    status_text: str | None = None
    error: str | None = None


@pytest.fixture
def panel(qtbot) -> ChatPanel:
    widget = ChatPanel()
    qtbot.addWidget(widget)
    return widget


def test_panel_is_focusable_tool_window_with_independent_mock_banner(panel) -> None:
    flags = panel.windowFlags()

    assert flags & Qt.WindowType.Tool
    assert flags & Qt.WindowType.FramelessWindowHint
    assert flags & Qt.WindowType.WindowStaysOnTopHint
    assert flags & Qt.WindowType.WindowType_Mask == Qt.WindowType.Tool
    assert not flags & Qt.WindowType.WindowDoesNotAcceptFocus
    assert panel.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    assert "本地模拟模式" in panel.mock_banner.text()

    panel.set_conversation_state(State.FAILED, "模拟中断")

    assert panel.status_label.text() == "模拟中断"
    assert "本地模拟模式" in panel.mock_banner.text()


def test_focus_status_is_distinct_and_clears_when_streaming_starts(panel) -> None:
    panel.set_conversation_state(
        State.WAITING_FIRST_CHUNK,
        FOCUS_STATUS_TEXT,
        focus_mode=True,
    )

    assert panel.status_label.text() == FOCUS_STATUS_TEXT
    assert panel.status_label.property("kind") == "focus"
    assert "不会展示" in panel.status_label.toolTip()
    assert "思维链" in panel.status_label.toolTip()

    panel.set_conversation_state(State.STREAMING)

    assert panel.status_label.text() == "正在回复…"
    assert panel.status_label.property("kind") == "working"
    assert panel.status_label.toolTip() == ""


def test_unconfigured_panel_accepts_reminder_commands_and_offers_setup(panel, qtbot) -> None:
    sent: list[str] = []
    opened: list[bool] = []
    panel.send_requested.connect(sent.append)
    panel.configure_requested.connect(lambda: opened.append(True))

    panel.set_provider_mode("unconfigured")
    panel.input.setPlainText("明天下午三点提醒我交报告")
    qtbot.keyClick(panel.input, Qt.Key.Key_Return)

    assert panel.provider_mode == "unconfigured"
    assert "尚未配置" in panel.provider_banner.text()
    assert panel.input.isEnabled()
    assert sent == ["明天下午三点提醒我交报告"]
    qtbot.mouseClick(panel.configure_button, Qt.MouseButton.LeftButton)
    assert opened == [True]

    panel.set_provider_mode("provider", provider_name="DeepSeek · example-model")
    assert panel.input.isEnabled()
    assert "DeepSeek" in panel.provider_banner.text()

    panel.set_provider_mode("mock")
    assert "本地模拟模式" in panel.provider_banner.text()


def test_collapsing_media_tools_keeps_active_capture_visible_and_stoppable(panel, qtbot) -> None:
    panel.show()
    assert not panel.push_to_talk_button.isVisible()
    assert panel.privacy_button.isVisible()
    qtbot.mouseClick(panel.media_tools_button, Qt.MouseButton.LeftButton)
    assert panel.push_to_talk_button.isVisible()
    assert panel.screenshot_button.isVisible()

    panel.set_voice_available(True)
    panel.set_voice_state("capturing")
    panel.set_visual_state(True, "window", "测试窗口")
    qtbot.mouseClick(panel.media_tools_button, Qt.MouseButton.LeftButton)

    assert not panel.screenshot_button.isVisible()
    assert panel.voice_status.isVisible() and panel.voice_status.text() == "正在收音"
    assert panel.visual_status.isVisible() and "测试窗口" in panel.visual_status.text()
    with qtbot.waitSignal(panel.voice_stop_requested):
        qtbot.mouseClick(panel.voice_stop_button, Qt.MouseButton.LeftButton)
    with qtbot.waitSignal(panel.visual_stop_requested):
        qtbot.mouseClick(panel.visual_stop_button, Qt.MouseButton.LeftButton)
    panel.set_voice_state("off")
    panel.set_visual_state(False, "", "")
    assert not panel.voice_stop_button.isVisible()
    assert not panel.visual_stop_button.isVisible()

    panel.set_privacy_mode(True)
    assert panel.visual_status.isVisible() and "隐私模式" in panel.visual_status.text()
    panel.set_voice_status("麦克风不可用", error=True)
    assert panel.voice_status.isVisible()


def test_panel_paints_an_opaque_styled_background(panel, qtbot) -> None:
    panel.show()
    qtbot.waitUntil(panel.isVisible)

    image = panel.grab().toImage()

    assert image.pixelColor(5, panel.height() // 2).alpha() > 0


def test_high_contrast_panel_paints_the_system_window_color(qtbot, monkeypatch) -> None:
    monkeypatch.setattr("amadeus_desktop.ui.theme.high_contrast", lambda: True)
    panel = ChatPanel()
    qtbot.addWidget(panel)
    panel.show()
    qtbot.waitUntil(panel.isVisible)

    assert not panel.styleSheet()
    image = panel.grab().toImage()
    assert image.pixelColor(0, image.height() // 2) == panel.palette().window().color()


def test_show_reconciles_bubble_width_after_native_viewport_settles(panel, qtbot) -> None:
    bubble = panel.append_message("pre-show", "assistant", "高 DPI 宽度回归")
    bubble.set_bubble_width(600)

    panel.show()

    qtbot.waitUntil(lambda: bubble.width() <= panel.scroll_area.viewport().width())


def test_show_focuses_input_and_escape_hides_without_destroying(panel, qtbot) -> None:
    hidden: list[bool] = []
    panel.hide_requested.connect(lambda: hidden.append(True))
    panel.show_and_focus()
    qtbot.waitUntil(panel.isVisible)
    qtbot.waitUntil(panel.input.hasFocus)

    qtbot.keyClick(panel.input, Qt.Key.Key_Escape)

    qtbot.waitUntil(lambda: not panel.isVisible())
    assert hidden == [True]
    assert panel.input is not None


def test_outside_focus_change_does_not_hide_panel(panel, qtbot) -> None:
    other = QWidget()
    qtbot.addWidget(other)
    panel.show_and_focus()
    other.show()
    qtbot.waitUntil(panel.isVisible)

    other.activateWindow()
    other.setFocus()
    qtbot.wait(20)

    assert panel.isVisible()


def test_enter_sends_original_text_and_shift_enter_inserts_newline(panel, qtbot) -> None:
    sent: list[str] = []

    def accept_send(text: str) -> None:
        sent.append(text)
        panel.set_conversation_state(State.SENDING)

    panel.send_requested.connect(accept_send)
    panel.show_and_focus()
    panel.input.setPlainText("  保留两侧空格  ")

    qtbot.keyClick(panel.input, Qt.Key.Key_Return)

    assert sent == ["  保留两侧空格  "]
    assert panel.input.toPlainText() == ""
    assert panel.conversation_active

    panel.set_conversation_state(State.IDLE)
    panel.input.setPlainText("第一行")
    panel.input.moveCursor(panel.input.textCursor().MoveOperation.End)
    qtbot.keyClick(panel.input, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    qtbot.keyClicks(panel.input, "second")

    assert panel.input.toPlainText() == "第一行\nsecond"
    assert len(sent) == 1


def test_clipboard_image_is_forwarded_as_qimage_for_background_encoding(panel) -> None:
    captured: list[tuple[object, str, object]] = []
    panel.attachment_image_requested.connect(
        lambda image, name, source: captured.append((image, name, source))
    )
    image = QImage(64, 48, QImage.Format.Format_RGBA8888)
    image.fill(0x80FF0000)

    panel._request_pasted_image(image)

    assert len(captured) == 1
    forwarded, name, _source = captured[0]
    assert isinstance(forwarded, QImage)
    assert forwarded.size() == image.size()
    assert name == "clipboard-image.png"


def test_privacy_mode_blocks_new_voice_and_visual_capture_controls(panel) -> None:
    panel.set_voice_available(True, hands_free_available=True)
    assert panel.push_to_talk_button.isEnabled()
    assert panel.hands_free_button.isEnabled()
    assert panel.screenshot_button.isEnabled()

    panel.set_privacy_mode(True)

    assert not panel.push_to_talk_button.isEnabled()
    assert not panel.hands_free_button.isEnabled()
    assert not panel.screenshot_button.isEnabled()
    assert not panel.visual_start_button.isEnabled()

    panel.set_privacy_mode(False)
    assert panel.push_to_talk_button.isEnabled()
    assert panel.hands_free_button.isEnabled()
    assert panel.screenshot_button.isEnabled()


def test_whitespace_and_rejected_send_are_safe(panel, qtbot) -> None:
    sent: list[str] = []
    panel.send_requested.connect(sent.append)
    panel.show_and_focus()

    panel.input.setPlainText(" \n\t ")
    qtbot.keyClick(panel.input, Qt.Key.Key_Return)
    assert sent == []

    panel.input.setPlainText("保留这条未接受的输入")
    qtbot.keyClick(panel.input, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: panel.action_button.isEnabled())

    assert sent == ["保留这条未接受的输入"]
    assert panel.input.toPlainText() == "保留这条未接受的输入"
    assert not panel.conversation_active


def test_active_enter_does_not_send_or_stop_and_button_stops_once(panel, qtbot) -> None:
    sent: list[str] = []
    stopped: list[bool] = []
    panel.send_requested.connect(sent.append)
    panel.stop_requested.connect(lambda: stopped.append(True))
    panel.show_and_focus()
    panel.input.setPlainText("下一条草稿")
    panel.set_conversation_state(State.STREAMING)

    qtbot.keyClick(panel.input, Qt.Key.Key_Return)
    assert sent == []
    assert stopped == []

    qtbot.mouseClick(panel.action_button, Qt.MouseButton.LeftButton)
    qtbot.mouseClick(panel.action_button, Qt.MouseButton.LeftButton)

    assert stopped == [True]
    assert panel.action_button.text() == "正在停止…"
    assert not panel.action_button.isEnabled()


def test_message_apis_update_prepend_and_reject_duplicate_ids(panel, qtbot) -> None:
    panel.append_message("m2", "assistant", "第二条")
    panel.update_message("m2", text="第二条增量", status="streaming")
    panel.prepend_messages(
        [
            {"message_id": "m0", "role": "user", "content": "更早的第一条"},
            {"message_id": "m1", "role": "assistant", "content": "更早的第二条"},
        ]
    )
    qtbot.wait(10)

    assert panel.message_ids == ("m0", "m1", "m2")
    assert panel.message_widget("m2").text == "第二条增量"
    assert panel.message_widget("m2").status_label.text() == "正在回复"
    assert not panel.empty_state.isVisible()
    with pytest.raises(ValueError):
        panel.append_message("m2", "assistant", "重复")

    panel.clear_messages()
    assert panel.message_ids == ()
    assert not panel.empty_state.isHidden()


def test_companion_source_label_is_visible_only_in_chat_and_opens_exact_cue(
    panel,
    qtbot,
) -> None:
    requested: list[str] = []
    panel.companion_cue_requested.connect(requested.append)
    assistant = panel.append_message(
        "cue-message",
        "assistant",
        "你确认过的待续原文。",
        companion_cue_id="cue-1",
        companion_source_label="待续话题",
    )
    user = panel.append_message(
        "cue-user",
        "user",
        "不会显示来源按钮",
        companion_cue_id="cue-2",
        companion_source_label="已授权记忆",
    )

    assert not assistant.source_button.isHidden()
    assert assistant.source_button.text() == "基于：待续话题"
    assert user.source_button.isHidden()
    qtbot.mouseClick(assistant.source_button, Qt.MouseButton.LeftButton)
    assert requested == ["cue-1"]


def test_render_turn_is_idempotent_and_retry_emits_turn_id(panel, qtbot) -> None:
    panel.show()
    qtbot.waitUntil(panel.isVisible)
    initial = Turn(
        "turn-7",
        Message("user-7", "user", "问题", "completed"),
        Message("assistant-7", "assistant", "部分", "streaming"),
    )
    failed = Turn(
        "turn-7",
        initial.user_message,
        Message("assistant-7", "assistant", "部分回答", "failed"),
        terminal_reason="stream_timeout",
        status_text="模拟流中停滞超时",
        error="internal detail is not rendered",
    )

    panel.render_turn(initial)
    panel.render_turn(failed)

    assert panel.message_ids == ("user-7", "assistant-7")
    assistant = panel.message_widget("assistant-7")
    assert assistant.text == "部分回答"
    assert assistant.status_label.text() == "模拟流中停滞超时"
    qtbot.waitUntil(assistant.retry_button.isVisible)

    retried: list[str] = []
    panel.retry_requested.connect(retried.append)
    qtbot.mouseClick(assistant.retry_button, Qt.MouseButton.LeftButton)
    assert retried == ["turn-7"]

    panel.set_conversation_state(State.STREAMING)
    assert not assistant.retry_button.isEnabled()
    qtbot.mouseClick(assistant.retry_button, Qt.MouseButton.LeftButton)
    assert retried == ["turn-7"]

    panel.set_conversation_state(State.IDLE)
    assert assistant.retry_button.isEnabled()


@pytest.mark.parametrize(
    "text",
    [
        "很长的中文消息" * 100,
        "This is a long English sentence. " * 80,
        "中文 mixed English 12345 " * 80,
        "X" * 1200,
        "第一行\n\n\n第五行\n" + "继续" * 200,
    ],
)
def test_long_selectable_text_wraps_anywhere_without_horizontal_overflow(
    panel,
    qtbot,
    text: str,
) -> None:
    panel.resize_for_work_area(QRect(0, 0, 1920, 1040))
    panel.show()
    bubble = panel.append_message("message", "assistant", text)
    qtbot.wait(10)

    assert bubble.width() <= panel.scroll_area.viewport().width()
    assert bubble.text_view.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse
    assert bubble.text_view.wordWrapMode() == QTextOption.WrapMode.WrapAnywhere
    assert bubble.text_view.horizontalScrollBar().maximum() == 0
    assert bubble.text_view.toPlainText() == text


def test_incremental_updates_follow_tail_only_when_user_is_near_bottom(panel, qtbot) -> None:
    panel.resize_for_work_area(QRect(0, 0, 1000, 520))
    panel.show()
    for index in range(24):
        panel.append_message(f"m{index}", "assistant", f"消息 {index}\n" * 3)
    qtbot.wait(30)
    scroll_bar = panel.scroll_area.verticalScrollBar()
    assert scroll_bar.maximum() > 0

    scroll_bar.setValue(0)
    panel.update_message("m23", text="末尾增量" * 100)
    qtbot.wait(20)
    assert scroll_bar.value() == 0

    scroll_bar.setValue(scroll_bar.maximum())
    panel.update_message("m23", text="继续增量" * 200)
    qtbot.wait(20)
    assert scroll_bar.value() == scroll_bar.maximum()


def test_jump_to_latest_resumes_following_and_respects_subsequent_scroll(panel, qtbot) -> None:
    panel.resize_for_work_area(QRect(0, 0, 312, 458))
    panel.show()
    assert panel.latest_button.isHidden()
    panel.append_message("reply", "assistant", "一行消息\n" * 50)
    bar = panel.scroll_area.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 100 and bar.value() == bar.maximum())
    assert panel.latest_button.isHidden()

    panel.update_message("reply", text="继续回复\n" * 70)
    bar.setValue(10)
    qtbot.waitUntil(panel.latest_button.isVisible)
    qtbot.wait(20)
    assert bar.value() == 10
    assert panel.input.isVisible() and panel.privacy_button.isVisible()
    qtbot.mouseClick(panel.latest_button, Qt.MouseButton.LeftButton)
    panel.update_message("reply", text="最后一段\n" * 100)
    qtbot.waitUntil(lambda: bar.value() == bar.maximum() and panel.latest_button.isHidden())


def test_switching_discards_pending_prepend_scroll(panel, qtbot) -> None:
    panel.show()
    panel.append_message("old", "assistant", "原会话\n" * 100)
    bar = panel.scroll_area.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 100)
    bar.setValue(12)
    panel.prepend_messages([{"id": "older", "role": "user", "content": "历史\n" * 40}])
    panel.clear_messages()
    assert panel.latest_button.isHidden()
    panel.append_message("new", "assistant", "新会话\n" * 80)
    qtbot.waitUntil(lambda: bar.maximum() > 100 and bar.value() == bar.maximum())
    assert panel.latest_button.isHidden()


def test_text_and_attachment_drafts_survive_recent_list_refresh_until_deleted(panel) -> None:
    old = {"id": "old", "title": "较早的会话"}
    recent = {"id": "recent", "title": "最近的会话"}
    attachment = AttachmentSnapshot(
        attachment_id="old-file",
        kind=AttachmentKind.DOCUMENT,
        source=AttachmentSource.FILE_PICKER,
        display_name="note.txt",
        mime_type="text/plain",
        size_bytes=1,
        sha256="a" * 64,
        relative_path="attachments/note.txt",
    )
    panel.set_conversations([old, recent], "old")
    panel.input.setPlainText("未发送的草稿")
    panel.add_draft_attachment(attachment)
    panel.set_conversations([recent], "recent")
    assert panel.input.toPlainText() == ""
    assert panel.draft_attachments == ()
    assert panel.draft_attachment_paths() == (attachment.relative_path,)
    assert not panel.draft_attachment_paths(excluding_conversation_ids=("old",))
    panel.input.setPlainText("另一段草稿")
    panel.set_conversations([recent, old], "old")
    assert panel.input.toPlainText() == "未发送的草稿"
    assert panel.draft_attachments == (attachment,)
    panel.input.clear()
    panel.set_conversations([])
    assert not panel.action_button.isEnabled()
    panel.set_conversations([old], "old")
    assert panel.action_button.isEnabled() and panel.draft_attachments == (attachment,)

    panel.discard_conversation_drafts("old")
    assert not panel.draft_attachment_paths()
    panel.set_conversations([recent], "recent")
    assert panel.input.toPlainText() == "另一段草稿"
    panel.discard_conversation_drafts()
    panel.set_conversations([old], "old")
    assert panel.input.toPlainText() == ""
    panel.set_conversations([recent], "recent")
    assert panel.input.toPlainText() == ""


def test_prepend_preserves_existing_viewport(panel, qtbot) -> None:
    panel.resize_for_work_area(QRect(0, 0, 1000, 520))
    panel.show()
    for index in range(12):
        panel.append_message(f"m{index}", "assistant", f"现有消息 {index}\n" * 3)
    qtbot.wait(30)
    scroll_bar = panel.scroll_area.verticalScrollBar()
    scroll_bar.setValue(scroll_bar.maximum() // 2)
    qtbot.waitUntil(panel.latest_button.isVisible)
    old_value = scroll_bar.value()
    anchor = panel.message_widget("m6")
    viewport_offset = anchor.y() - old_value

    panel.prepend_messages(
        [
            {"message_id": f"old{index}", "role": "user", "content": "更早消息\n" * 3}
            for index in range(5)
        ]
    )
    panel.update_message("m11", text="末尾同时增长\n" * 45)
    qtbot.wait(30)

    assert scroll_bar.value() > old_value
    assert anchor.y() - scroll_bar.value() == viewport_offset
    assert panel.message_ids[:5] == tuple(f"old{index}" for index in range(5))
