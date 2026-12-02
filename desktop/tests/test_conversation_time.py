from datetime import UTC, datetime, timedelta, timezone

import pytest
from PySide6.QtCore import Qt

from amadeus_desktop.ui.chat_panel import ChatPanel
from amadeus_desktop.ui.conversation_time import conversation_time
from amadeus_desktop.ui.history_page import HistoryPage


def test_selector_and_history_show_the_same_local_instant(qtbot) -> None:
    instant = datetime(2026, 12, 1, 23, 42, 5, tzinfo=UTC)
    local = instant.astimezone()
    # Pick an offset different from the host's, including on UTC CI machines.
    other_offset = timedelta(hours=14 if local.utcoffset() == timedelta(hours=-11) else -11)
    stored = instant.astimezone(timezone(other_offset))
    conversation = {"id": "c1", "title": "周末", "last_activity_at": stored}
    panel = ChatPanel()
    history = HistoryPage()
    qtbot.addWidget(panel)
    qtbot.addWidget(history)
    panel.set_conversations([conversation], "c1")
    history.set_conversations([conversation], "c1")
    history.set_messages("c1", [{"id": "m", "created_at": "2026-12-01T23:42:05Z"}])

    full = local.isoformat(sep=" ", timespec="seconds")
    assert panel.conversation_combo.currentText() == f"周末 · {local:%m-%d %H:%M}"
    assert full in panel.conversation_combo.itemData(0, Qt.ItemDataRole.ToolTipRole)
    assert full in history.conversation_list.item(0).text()
    assert history.message_view.topLevelItem(0).text(1) == full


@pytest.mark.parametrize("value", [None, "", "2026-12-01 16:00", "未知"])
def test_existing_wall_clock_labels_and_missing_values(value) -> None:
    assert conversation_time(value, compact=True) == (value or "")
    assert conversation_time(value) == (value or "")
