from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import AsyncIterator
from copy import deepcopy
from pathlib import Path

import pytest
from PySide6.QtCore import QObject, Qt, QTimer, Signal

import amadeus_desktop.controller as controller_module
from amadeus_desktop.chat_models import (
    AttachmentKind,
    AttachmentSnapshot,
    AttachmentSource,
    ChatMessage,
    ChatRequest,
    ConversationState,
    ConversationTurn,
    MessageRole,
    MessageStatus,
    TurnTerminalReason,
)
from amadeus_desktop.chat_provider import (
    CancellationToken,
    ScriptedChatProvider,
    ScriptedScenario,
)
from amadeus_desktop.controller import ApplicationController
from amadeus_desktop.conversation_store import ConversationStore
from amadeus_desktop.credential_store import InMemoryCredentialStore
from amadeus_desktop.data_runtime import DataPriority, SerialDataThread
from amadeus_desktop.database import SCHEMA_VERSION
from amadeus_desktop.local_data_service import (
    ConversationSnapshot,
    LocalDataService,
    OlderMessagesSnapshot,
    create_local_data_stores,
)
from amadeus_desktop.paths import AppPaths
from amadeus_desktop.prompt_context import DefaultPromptContextService
from amadeus_desktop.settings import DEFAULT_SETTINGS, SettingsRepository
from amadeus_desktop.storage_models import MessagePage, TemporalCommitmentKind
from amadeus_desktop.temporal_commitments import TemporalDraftSpec


class FakeInstanceGuard(QObject):
    activation_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.closed = False

    def close(self) -> None:
        self.closed = True


class PersistedFirstProvider:
    """Inspect SQLite from the provider thread before producing any output."""

    def __init__(self, database_path: Path, expected_user_text: str) -> None:
        self._database_path = database_path
        self._expected_user_text = expected_user_text
        self.observations: list[tuple[int, str, int]] = []

    async def stream(
        self,
        request: ChatRequest,
        cancellation: CancellationToken,
    ) -> AsyncIterator[str]:
        del request
        cancellation.raise_if_cancelled()
        uri = f"{self._database_path.as_uri()}?mode=ro"
        with sqlite3.connect(uri, uri=True) as connection:
            user_count = int(
                connection.execute(
                    "SELECT COUNT(*) FROM messages WHERE role = 'user' AND content = ?",
                    (self._expected_user_text,),
                ).fetchone()[0]
            )
            assistant_status = str(
                connection.execute(
                    """
                    SELECT status FROM messages
                    WHERE role = 'assistant'
                    ORDER BY sequence DESC LIMIT 1
                    """
                ).fetchone()[0]
            )
        self.observations.append((user_count, assistant_status, threading.get_ident()))
        yield "合成回复"


class FailingPromptContextService:
    def build(self, _context):
        raise RuntimeError("synthetic prompt failure with private detail")


def _logger() -> logging.Logger:
    logger = logging.getLogger("amadeus.test.p5a-production-integration")
    logger.handlers = [logging.NullHandler()]
    logger.propagate = False
    return logger


def _make_controller(
    qapp,
    local_app_data: Path,
    provider: object,
    *,
    memory_enabled: bool = False,
    background_jobs_enabled: bool | None = None,
    follow_user_language: bool = True,
) -> ApplicationController:
    paths = AppPaths.for_current_user(local_app_data)
    paths.initialize()
    repository = SettingsRepository(paths.settings_file)
    settings = deepcopy(DEFAULT_SETTINGS)
    settings["memory"]["enabled"] = memory_enabled
    settings["persona"]["follow_user_language"] = follow_user_language
    repository.save(settings)
    return ApplicationController(
        qapp,
        FakeInstanceGuard(),  # type: ignore[arg-type]
        _logger(),
        paths=paths,
        settings_repository=repository,
        settings=settings,
        tray_available=False,
        chat_provider=provider,  # type: ignore[arg-type]
        credential_store=InMemoryCredentialStore(),
        first_chunk_timeout_ms=1_000,
        stream_idle_timeout_ms=1_000,
        background_jobs_enabled=background_jobs_enabled,
    )


def _wait_ready(qtbot, controller: ApplicationController) -> None:
    qtbot.waitUntil(
        lambda: controller._data_initialized and controller._data_writable,
        timeout=3_000,
    )


def _wait_idle(qtbot, controller: ApplicationController) -> None:
    qtbot.waitUntil(
        lambda: (
            controller.conversation.state is ConversationState.IDLE
            and not controller.conversation.has_running_worker
        ),
        timeout=3_000,
    )


def _shutdown_controller(controller: ApplicationController) -> None:
    assert controller._shutdown_background_tasks(timeout_ms=3_000)
    controller._exiting = True
    if controller.tray is not None:
        controller.tray.close()
    controller.settings_window.close()
    controller.chat_panel.close()
    controller.pet_window.close()
    controller.window.close()
    controller.instance_guard.close()


def _scalar(database_path: Path, sql: str, params: tuple[object, ...] = ()) -> object:
    with sqlite3.connect(database_path) as connection:
        row = connection.execute(sql, params).fetchone()
    assert row is not None
    return row[0]


def _wait_for_scalar(
    qtbot,
    database_path: Path,
    sql: str,
    expected: object,
    params: tuple[object, ...] = (),
) -> None:
    def matches() -> bool:
        try:
            return _scalar(database_path, sql, params) == expected
        except sqlite3.Error:
            return False

    qtbot.waitUntil(matches, timeout=3_000)


def test_provider_is_called_only_after_user_turn_is_committed(qapp, qtbot, tmp_path) -> None:
    paths = AppPaths.for_current_user(tmp_path)
    user_text = "合成先存后发消息"
    provider = PersistedFirstProvider(paths.database_file, user_text)
    controller = _make_controller(qapp, tmp_path, provider)
    try:
        _wait_ready(qtbot, controller)
        ui_thread_id = threading.get_ident()

        controller._send_chat_message(user_text)
        _wait_idle(qtbot, controller)
        _wait_for_scalar(
            qtbot,
            paths.database_file,
            "SELECT status FROM messages WHERE role = 'assistant'",
            "completed",
        )

        assert len(provider.observations) == 1
        user_count, assistant_status, provider_thread_id = provider.observations[0]
        assert user_count == 1
        assert assistant_status == "pending"
        assert provider_thread_id != ui_thread_id
        assert len(controller.conversation.turns) == 1
        assert controller.conversation.turns[0].assistant_message.status is MessageStatus.COMPLETED
        assert not controller.background_generation.is_paused
    finally:
        _shutdown_controller(controller)


@pytest.mark.parametrize(
    ("follow_user_language", "expected_instruction", "excluded_instruction"),
    (
        (
            True,
            "默认使用用户当前消息的主要语言回答；用户切换语言时跟随切换。",
            "默认使用简体中文回答，除非用户明确要求切换语言。",
        ),
        (
            False,
            "默认使用简体中文回答，除非用户明确要求切换语言。",
            "默认使用用户当前消息的主要语言回答；用户切换语言时跟随切换。",
        ),
    ),
)
def test_follow_user_language_reaches_final_provider_system_prompt(
    qapp,
    qtbot,
    tmp_path,
    follow_user_language: bool,
    expected_instruction: str,
    excluded_instruction: str,
) -> None:
    provider = ScriptedChatProvider(chunks=("合成回复",), first_delay_ms=0)
    controller = _make_controller(
        qapp,
        tmp_path,
        provider,
        follow_user_language=follow_user_language,
    )
    try:
        _wait_ready(qtbot, controller)
        controller._send_chat_message("Please answer this synthetic request.")
        _wait_idle(qtbot, controller)

        assert provider.call_count == 1
        system_prompt = "".join(
            message.content
            for message in provider.requests[0].messages
            if message.role.value == "system"
        )
        assert expected_instruction in system_prompt
        assert excluded_instruction not in system_prompt
    finally:
        _shutdown_controller(controller)


def test_stop_persists_one_stable_turn_without_duplicate_user(qapp, qtbot, tmp_path) -> None:
    provider = ScriptedChatProvider(ScriptedScenario.NEVER)
    controller = _make_controller(qapp, tmp_path, provider)
    database_path = AppPaths.for_current_user(tmp_path).database_file
    try:
        _wait_ready(qtbot, controller)
        controller._send_chat_message("合成停止消息")
        qtbot.waitUntil(lambda: provider.call_count == 1 and controller.conversation.is_active)
        original = controller.conversation.turns[0]

        assert controller.conversation.stop()
        _wait_idle(qtbot, controller)
        _wait_for_scalar(
            qtbot,
            database_path,
            "SELECT status FROM messages WHERE id = ?",
            "stopped",
            (original.assistant_message.message_id,),
        )

        restored = controller.conversation.turns[0]
        assert restored.turn_id == original.turn_id
        assert restored.user_message.message_id == original.user_message.message_id
        assert restored.assistant_message.message_id == original.assistant_message.message_id
        assert restored.terminal_reason is TurnTerminalReason.USER_STOPPED
        assert (
            _scalar(
                database_path,
                "SELECT COUNT(*) FROM messages WHERE turn_id = ? AND role = 'user'",
                (original.turn_id,),
            )
            == 1
        )
    finally:
        _shutdown_controller(controller)


def test_failed_retry_reuses_stable_ids_and_only_increments_attempt(
    qapp,
    qtbot,
    tmp_path,
) -> None:
    provider = ScriptedChatProvider(
        ScriptedScenario.PARTIAL_ERROR,
        chunks=("部分",),
        first_delay_ms=0,
        chunk_delay_ms=0,
    )
    controller = _make_controller(qapp, tmp_path, provider)
    database_path = AppPaths.for_current_user(tmp_path).database_file
    try:
        _wait_ready(qtbot, controller)
        controller._send_chat_message("合成重试消息")
        _wait_idle(qtbot, controller)
        failed = controller.conversation.turns[0]
        assert failed.assistant_message.status is MessageStatus.FAILED
        _wait_for_scalar(
            qtbot,
            database_path,
            "SELECT status FROM messages WHERE id = ?",
            "failed",
            (failed.assistant_message.message_id,),
        )

        provider.scenario = ScriptedScenario.NORMAL
        controller._retry_chat_turn(failed.turn_id)
        qtbot.waitUntil(lambda: provider.call_count == 2, timeout=3_000)
        _wait_idle(qtbot, controller)
        completed = controller.conversation.turns[0]
        _wait_for_scalar(
            qtbot,
            database_path,
            "SELECT attempt FROM messages WHERE id = ?",
            2,
            (completed.assistant_message.message_id,),
        )

        assert completed.user_message.message_id == failed.user_message.message_id
        assert completed.assistant_message.message_id == failed.assistant_message.message_id
        assert completed.attempt == 2
        assert completed.assistant_message.status is MessageStatus.COMPLETED
        assert (
            _scalar(
                database_path,
                "SELECT COUNT(*) FROM messages WHERE turn_id = ? AND role = 'user'",
                (completed.turn_id,),
            )
            == 1
        )
        assert (
            _scalar(
                database_path,
                "SELECT COUNT(*) FROM messages WHERE turn_id = ?",
                (completed.turn_id,),
            )
            == 2
        )
    finally:
        _shutdown_controller(controller)


def test_source_open_discards_superseded_completions(qapp, monkeypatch) -> None:
    runtime = SerialDataThread(lambda: None)
    service = LocalDataService(runtime)
    callbacks = []

    def defer(_operation, *, priority, on_success, on_failure):
        callbacks.append((on_success, on_failure))
        return str(len(callbacks))

    monkeypatch.setattr(runtime, "submit", defer)
    opened = []
    failures = []
    service.source_context_loaded.connect(lambda _snapshot, message_id: opened.append(message_id))
    service.operation_failed.connect(
        lambda operation, category: failures.append((operation, category))
    )

    snapshot = ConversationSnapshot(None, (), (), (), None, True)
    service.load_source_context("a", "original")
    service.load_source_context("b", "other")
    service.load_source_context("a", "original")
    callbacks[2][0](snapshot)
    callbacks[1][1]("StorageNotFoundError")
    callbacks[0][0](snapshot)
    assert opened == ["original"]
    assert failures == []

    service.load_source_context("a", "original")
    service.invalidate_source_context()
    callbacks[3][0](snapshot)
    assert opened == ["original"]
    assert service.current_conversation_id is None


def test_sparse_body_search_yields_to_chat_and_stops_after_query_changes(
    qapp, qtbot, tmp_path, monkeypatch
):
    paths = AppPaths.for_current_user(tmp_path)
    stores = create_local_data_stores(paths.database_file, paths.migration_backup_directory)
    try:
        conversation_id = stores.conversations.create_conversation().conversation_id
        for index in range(270):
            text = "较早的关键词" if index == 0 else "普通消息"
            stores.conversations.save_user_message(
                conversation_id, f"turn-{index}", f"m-{index}", text
            )
    finally:
        stores.close()
    controller = _make_controller(qapp, tmp_path, ScriptedChatProvider())
    started = threading.Event()
    release = threading.Event()
    events = []
    search_batch = ConversationStore.search_message_batch

    def observed_batch(store, *args, **kwargs):
        events.append("batch")
        if kwargs.get("before_sequence") is None:
            started.set()
            assert release.wait(3)
        return search_batch(store, *args, **kwargs)

    def write(stores):
        stores.conversations.save_user_message(conversation_id, "new-turn", "new-msg", "新关键词")
        events.append("write")

    try:
        _wait_ready(qtbot, controller)
        monkeypatch.setattr(ConversationStore, "search_message_batch", observed_batch)
        data = controller.data_service
        results = []
        errors = []
        current = True

        def search():
            data.search_history_messages(
                "关键词",
                lambda rows, more: results.append((rows, more)),
                errors.append,
                is_current=lambda: current,
            )

        search()
        qtbot.waitUntil(started.is_set)
        controller.data_runtime.submit(write, priority=DataPriority.FOREGROUND)
        release.set()
        qtbot.waitUntil(lambda: bool(results))
        hits, more = results.pop()
        assert events == ["batch", "write", "batch"]
        assert [hit.message_id for hit in hits] == ["m-0"]
        assert not more and not errors

        events.clear()
        started.clear()
        release.clear()
        search()
        qtbot.waitUntil(started.is_set)
        current = False
        release.set()
        drained = []
        controller.data_runtime.submit(lambda _: True, on_success=drained.append)
        qtbot.waitUntil(lambda: bool(drained))
        assert events == ["batch"]
        assert not results and not errors
    finally:
        release.set()
        _shutdown_controller(controller)


def test_background_startup_restores_most_recent_conversation_and_pages_by_40(
    qtbot,
    tmp_path,
) -> None:
    paths = AppPaths.for_current_user(tmp_path)
    stores = create_local_data_stores(
        paths.database_file,
        paths.migration_backup_directory,
    )
    try:
        stores.conversations.ensure_default_profile()
        older = stores.conversations.create_conversation("较早会话", conversation_id="older")
        stores.conversations.save_turn(
            older.conversation_id,
            "older-turn",
            "older-user",
            "较早合成消息",
            "older-assistant",
        )
        stores.conversations.finalize_assistant(
            "older-assistant",
            "较早合成回复",
            status="completed",
            terminal_reason="completed",
            attempt=1,
        )
        recent = stores.conversations.create_conversation("最近会话", conversation_id="recent")
        for index in range(25):
            stores.conversations.save_turn(
                recent.conversation_id,
                f"turn-{index:02d}",
                f"user-{index:02d}",
                f"合成消息 {index:02d}",
                f"assistant-{index:02d}",
            )
            stores.conversations.finalize_assistant(
                f"assistant-{index:02d}",
                f"合成回复 {index:02d}",
                status="completed",
                terminal_reason="completed",
                attempt=1,
            )
    finally:
        stores.close()

    runtime = SerialDataThread(
        lambda: create_local_data_stores(
            paths.database_file,
            paths.migration_backup_directory,
        ),
        resource_close=lambda value: value.close(),
    )
    service = LocalDataService(runtime, memory_enabled=False)
    startup: list[ConversationSnapshot] = []
    older_pages: list[OlderMessagesSnapshot] = []
    service.startup_loaded.connect(startup.append)
    service.older_messages_loaded.connect(older_pages.append)
    try:
        service.start()
        qtbot.waitUntil(lambda: bool(startup), timeout=3_000)

        snapshot = startup[0]
        assert snapshot.conversation is not None
        assert snapshot.conversation.conversation_id == "recent"
        assert len(snapshot.messages) == 40
        assert len(snapshot.turns) == 20
        assert snapshot.next_before_sequence is not None

        service.load_older_messages()
        qtbot.waitUntil(lambda: bool(older_pages), timeout=3_000)
        page = older_pages[0]
        assert page.conversation_id == "recent"
        assert len(page.messages) == 10
        assert len(page.turns) == 5
        assert page.next_before_sequence is None
    finally:
        assert service.shutdown(3_000)


def test_memory_disabled_still_persists_chat_without_recall_or_extraction(
    qapp,
    qtbot,
    tmp_path,
) -> None:
    marker = "禁用时不得召回的合成记忆标记"
    provider = ScriptedChatProvider(chunks=("合成回复",), first_delay_ms=0)
    controller = _make_controller(qapp, tmp_path, provider, memory_enabled=False)
    database_path = AppPaths.for_current_user(tmp_path).database_file
    seeded: list[object] = []
    try:
        _wait_ready(qtbot, controller)
        controller.data_runtime.submit(
            lambda stores: stores.memories.create_memory(
                "preference",
                "synthetic-marker",
                marker,
                origin="manual",
            ),
            on_success=seeded.append,
        )
        qtbot.waitUntil(lambda: bool(seeded), timeout=3_000)

        controller._send_chat_message("合成禁用记忆消息")
        _wait_idle(qtbot, controller)
        _wait_for_scalar(
            qtbot,
            database_path,
            "SELECT status FROM messages WHERE role = 'assistant'",
            "completed",
        )

        assert provider.call_count == 1
        assert all(marker not in message.content for message in provider.requests[0].messages)
        assert (
            _scalar(
                database_path,
                "SELECT participates_in_memory FROM messages WHERE role = 'user'",
            )
            == 0
        )
        assert (
            _scalar(
                database_path,
                "SELECT COUNT(*) FROM background_jobs WHERE kind = 'memory_extraction'",
            )
            == 0
        )
    finally:
        _shutdown_controller(controller)


def test_controller_rejects_history_mutations_during_active_request(
    qapp,
    qtbot,
    tmp_path,
    monkeypatch,
) -> None:
    provider = ScriptedChatProvider(ScriptedScenario.NEVER)
    controller = _make_controller(qapp, tmp_path, provider)
    mutations: list[str] = []
    try:
        _wait_ready(qtbot, controller)
        controller._send_chat_message("合成活动请求")
        qtbot.waitUntil(lambda: controller.conversation.is_active)

        monkeypatch.setattr(
            controller.data_service,
            "switch_conversation",
            lambda _conversation_id: mutations.append("switch"),
        )
        monkeypatch.setattr(
            controller.data_service,
            "create_conversation",
            lambda: mutations.append("create"),
        )
        monkeypatch.setattr(
            controller.data_service,
            "delete_conversation",
            lambda _conversation_id: mutations.append("delete"),
        )
        monkeypatch.setattr(
            controller.data_service,
            "clear_conversations",
            lambda: mutations.append("clear"),
        )

        controller._request_conversation_switch("synthetic-other")
        controller._request_new_conversation()
        controller._request_delete_conversation("synthetic-other")
        controller._request_clear_history()

        assert mutations == []
        assert "当前回复" in controller.history_page.status_label.text()
        assert controller.conversation.stop()
        _wait_idle(qtbot, controller)
    finally:
        _shutdown_controller(controller)


def test_stale_older_page_is_not_applied_to_the_current_conversation(
    qapp,
    qtbot,
    tmp_path,
) -> None:
    controller = _make_controller(qapp, tmp_path, ScriptedChatProvider())
    stale_turn = ConversationTurn(
        turn_id="stale-turn",
        user_message=ChatMessage(
            "stale-user",
            MessageRole.USER,
            "合成过期消息",
            MessageStatus.COMPLETED,
        ),
        assistant_message=ChatMessage(
            "stale-assistant",
            MessageRole.ASSISTANT,
            "合成过期回复",
            MessageStatus.COMPLETED,
        ),
        terminal_reason=TurnTerminalReason.COMPLETED,
    )
    try:
        _wait_ready(qtbot, controller)
        assert controller.data_service.current_conversation_id is not None
        assert controller.data_service.current_conversation_id != "stale-conversation"

        controller._on_older_messages_loaded(
            OlderMessagesSnapshot(
                "stale-conversation",
                (),
                (stale_turn,),
                None,
            )
        )
        qtbot.wait(20)

        assert "stale-user" not in controller.chat_panel.message_ids
        assert "stale-assistant" not in controller.chat_panel.message_ids
    finally:
        _shutdown_controller(controller)


def test_slow_database_operation_keeps_qt_heartbeat_responsive(
    qapp,
    qtbot,
    tmp_path,
) -> None:
    controller = _make_controller(qapp, tmp_path, ScriptedChatProvider())
    completed: list[bool] = []
    heartbeats = 0
    heartbeats_during_operation = 0
    operation_started = threading.Event()
    operation_finished = threading.Event()
    timer = QTimer()
    timer.setTimerType(Qt.TimerType.PreciseTimer)
    timer.setInterval(2)

    def heartbeat() -> None:
        nonlocal heartbeats, heartbeats_during_operation
        heartbeats += 1
        if operation_started.is_set() and not operation_finished.is_set():
            heartbeats_during_operation += 1

    def slow_operation(_stores) -> bool:
        operation_started.set()
        try:
            time.sleep(0.18)
            return True
        finally:
            operation_finished.set()

    timer.timeout.connect(heartbeat)
    try:
        _wait_ready(qtbot, controller)
        timer.start()
        controller.data_runtime.submit(slow_operation, on_success=completed.append)
        qtbot.waitUntil(lambda: completed == [True], timeout=3_000)

        assert heartbeats >= 3
        assert heartbeats_during_operation >= 3
    finally:
        timer.stop()
        _shutdown_controller(controller)


def test_history_search_ignores_stale_first_and_later_pages(qapp, qtbot, tmp_path, monkeypatch):
    controller = _make_controller(qapp, tmp_path, ScriptedChatProvider())
    calls = []

    def capture(query, success, failure, *, before):
        calls.append((query, before, success, failure))

    try:
        _wait_ready(qtbot, controller)
        monkeypatch.setattr(controller.data_service, "search_history_titles", capture)
        page = controller.history_page
        active = controller.data_service.current_conversation_id
        rows = []
        controller.data_runtime.submit(
            lambda stores: stores.conversations.get_conversation(active),
            on_success=rows.append,
        )
        qtbot.waitUntil(lambda: len(rows) == 1)
        row = rows[0]
        page.search_edit.setText(row.title)
        qtbot.keyClick(page.search_edit, Qt.Key.Key_Return)
        calls[-1][2]((row,), True)
        page.search_more_requested.emit(row.title)
        assert calls[-1][1] == (row.last_activity_at, active)
        stale_next_page = calls[-1]

        page.search_edit.setText("筛选甲")
        qtbot.keyClick(page.search_edit, Qt.Key.Key_Return)
        stale_first_page = calls[-1]
        page.search_edit.setText(row.title)
        qtbot.keyClick(page.search_edit, Qt.Key.Key_Return)
        calls[-1][2]((row,), False)
        stale_first_page[3]("SyntheticFailure")
        stale_next_page[3]("SyntheticFailure")
        stale_next_page[2]((row,), True)
        assert page.search_notice.text() == "找到 1 个会话"
        assert page.conversation_list.count() == 1
        assert controller.data_service.current_conversation_id == active
        assert controller.chat_panel.conversation_combo.currentData() == active
    finally:
        _shutdown_controller(controller)


@pytest.mark.parametrize("origin", ["memory", "reminder", "body_search"])
def test_source_preview_pages_without_changing_active_chat(qapp, qtbot, tmp_path, origin):
    paths = AppPaths.for_current_user(tmp_path)
    stores = create_local_data_stores(paths.database_file, paths.migration_backup_directory)
    source_ids = tuple(f"source-{i}" for i in range(91))
    try:
        source = stores.conversations.create_conversation("来源", conversation_id="source")
        for index, message_id in enumerate(source_ids[:-1]):
            stores.conversations.save_user_message(
                source.conversation_id, f"source-turn-{index}", message_id, "合成上下文"
            )
        if origin == "reminder":
            stores.temporal_commitments.create_chat_draft(
                source.conversation_id,
                "提醒我浇花",
                TemporalDraftSpec(TemporalCommitmentKind.REMINDER, "浇花"),
                user_message_id=source_ids[-1],
                commitment_id="source-reminder",
            )
        else:
            stores.conversations.save_user_message(
                source.conversation_id, "source-turn", source_ids[-1], "偏好温茶"
            )
        if origin == "memory":
            stores.memories.create_memory(
                "preference", "饮品", "偏好温茶", source_message_ids=[source_ids[-1]]
            )
        stores.conversations.save_user_message(
            source.conversation_id, "later-turn", "later-message", "来源之后的合成消息"
        )
        if origin == "body_search":
            duplicate = stores.conversations.create_conversation(source.title)
            for index in range(100):
                stores.conversations.save_user_message(
                    duplicate.conversation_id, f"duplicate-{index}", f"hit-{index}", "同样偏好温茶"
                )
            for _ in range(200):
                stores.conversations.create_conversation()
        active = stores.conversations.create_conversation("当前聊天", conversation_id="zz-active")
        for index in range(44):
            stores.conversations.save_user_message(
                active.conversation_id, f"active-turn-{index}", f"active-{index}", "合成聊天"
            )
    finally:
        stores.close()

    controller = _make_controller(qapp, tmp_path, ScriptedChatProvider())
    try:
        _wait_ready(qtbot, controller)
        data = controller.data_service
        panel = controller.chat_panel
        page = controller.history_page
        assert data.current_conversation_id == active.conversation_id
        panel.input.setPlainText("只属于当前聊天的草稿")
        attachment = AttachmentSnapshot(
            attachment_id="draft-file",
            kind=AttachmentKind.DOCUMENT,
            source=AttachmentSource.FILE_PICKER,
            display_name="note.txt",
            mime_type="text/plain",
            size_bytes=1,
            sha256="a" * 64,
            relative_path="attachments/note.txt",
        )
        assert panel.add_draft_attachment(attachment)
        page.search_edit.setText("无关会话")
        if origin == "body_search":
            controller.show_history_settings()
            assert panel.conversation_combo.findData(source.conversation_id) == -1
            page.search_mode_combo.setCurrentIndex(page.search_mode_combo.findData("body"))
            page.search_edit.setText("温茶")
            qtbot.keyClick(page.search_edit, Qt.Key.Key_Return)
            qtbot.waitUntil(lambda: page.conversation_list.count() == 100)
            page.search_more_button.click()
            qtbot.waitUntil(lambda: page.conversation_list.count() == 101)
            target = page.conversation_list.item(100)
            assert target.data(Qt.ItemDataRole.UserRole + 1) == source_ids[-1]
            page.conversation_list.scrollToItem(target)
            qtbot.mouseClick(
                page.conversation_list.viewport(),
                Qt.MouseButton.LeftButton,
                pos=page.conversation_list.visualItemRect(target).center(),
            )
        else:
            if origin == "memory":
                controller.show_memory_settings()
                source_button = controller.memory_page.open_source_button
            else:
                controller.show_reminders_settings("source-reminder")
                source_button = controller.reminders_page.source_button
            qtbot.waitUntil(source_button.isEnabled)
            source_button.click()
        qtbot.waitUntil(lambda: page.message_ids == source_ids[-40:])
        assert page.search_query == ("温茶" if origin == "body_search" else "")
        active_cursor = data._next_before_sequence
        active_messages = panel.message_ids
        with qtbot.waitSignal(data.history_loaded):
            data.refresh_history()

        for count in (80, 91):
            page.load_older_button.click()
            qtbot.waitUntil(lambda count=count: page.message_ids == source_ids[-count:])
            assert page.current_conversation_id == source.conversation_id
            selected = page.message_view.currentItem()
            assert selected.data(0, Qt.ItemDataRole.UserRole) == source_ids[-1]
            assert data.current_conversation_id == active.conversation_id
            assert data._next_before_sequence == active_cursor
            assert panel.conversation_combo.currentData() == active.conversation_id
            assert panel.message_ids == active_messages
            assert panel.input.toPlainText() == "只属于当前聊天的草稿"
            assert panel.draft_attachments == (attachment,)
            if origin == "body_search":
                assert page.conversation_list.count() == 101
                assert (
                    page.conversation_list.currentItem().data(Qt.ItemDataRole.UserRole + 1)
                    == (source_ids[-1])
                )
        assert page.load_older_button.isHidden()
        page.open_source_button.click()
        qtbot.waitUntil(lambda: panel.conversation_combo.currentData() == source.conversation_id)
        assert data.current_conversation_id == source.conversation_id
        assert page.message_ids[-1] == "later-message"
        assert page.open_source_button.isHidden()
        assert not page.load_older_button.isHidden()
        assert not panel.input.toPlainText() and not panel.draft_attachments
        page.load_older_button.click()
        qtbot.waitUntil(lambda: len(page.message_ids) == 80)
        assert page.message_ids[-1] == "later-message"
        panel.conversation_combo.activated.emit(
            panel.conversation_combo.findData(active.conversation_id)
        )
        qtbot.waitUntil(lambda: panel.conversation_combo.currentData() == active.conversation_id)
        assert panel.input.toPlainText() == "只属于当前聊天的草稿"
        assert panel.draft_attachments == (attachment,)
    finally:
        _shutdown_controller(controller)


def test_editing_query_discards_pending_hit_preview(qapp, qtbot, tmp_path):
    paths = AppPaths.for_current_user(tmp_path)
    stores = create_local_data_stores(paths.database_file, paths.migration_backup_directory)
    try:
        source = stores.conversations.create_conversation(conversation_id="source")
        for i in range(2):
            stores.conversations.save_user_message(
                source.conversation_id, f"t-{i}", f"m-{i}", "原话"
            )
        active = stores.conversations.create_conversation(conversation_id="zz-active")
    finally:
        stores.close()

    controller = _make_controller(qapp, tmp_path, ScriptedChatProvider())
    release = threading.Event()
    try:
        _wait_ready(qtbot, controller)
        controller.show_history_settings()
        page = controller.history_page
        page.search_mode_combo.setCurrentIndex(page.search_mode_combo.findData("body"))
        page.search_edit.setText("原话")
        qtbot.keyClick(page.search_edit, Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: page.conversation_list.count() == 2)
        controller.data_runtime.submit(lambda _: release.wait(3))
        for row in (0, 1):
            hit = page.conversation_list.item(row)
            qtbot.mouseClick(
                page.conversation_list.viewport(),
                Qt.MouseButton.LeftButton,
                pos=page.conversation_list.visualItemRect(hit).center(),
            )
        qtbot.mouseClick(page.search_edit, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(page.search_edit.hasFocus)
        page.search_edit.setText("另一句")
        qtbot.keyClick(page.search_edit, Qt.Key.Key_Return)
        assert page.submitted_search_query == "另一句"
        release.set()
        qtbot.waitUntil(lambda: "没有匹配" in page.search_notice.text())
        assert page.search_query == "另一句"
        assert page.open_source_button.isHidden()
        assert not page.message_ids
        assert controller.data_service.current_conversation_id == active.conversation_id
    finally:
        release.set()
        _shutdown_controller(controller)


def test_deleted_message_search_hit_refreshes_results_and_preserves_draft(qapp, qtbot, tmp_path):
    controller = _make_controller(qapp, tmp_path, ScriptedChatProvider())

    def seed(stores):
        source = stores.conversations.create_conversation("旧会话")
        stores.conversations.save_user_message(
            source.conversation_id, "source-turn", "source-message", "寻找这条记录"
        )
        return source.conversation_id

    try:
        _wait_ready(qtbot, controller)
        active = controller.data_service.current_conversation_id
        controller.chat_panel.input.setPlainText("保留我的草稿")
        source_ids = []
        controller.data_runtime.submit(seed, on_success=source_ids.append)
        qtbot.waitUntil(lambda: bool(source_ids))
        page = controller.history_page
        controller.show_history_settings()
        page.search_mode_combo.setCurrentIndex(page.search_mode_combo.findData("body"))
        page.search_edit.setText("寻找这条记录")
        qtbot.keyClick(page.search_edit, Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: page.conversation_list.count() == 1)
        deleted = []
        controller.data_runtime.submit(
            lambda stores: stores.conversations.delete_conversation(source_ids[0]),
            on_success=deleted.append,
        )
        qtbot.waitUntil(lambda: deleted == [True])
        hit = page.conversation_list.item(0)
        qtbot.mouseClick(
            page.conversation_list.viewport(),
            Qt.MouseButton.LeftButton,
            pos=page.conversation_list.visualItemRect(hit).center(),
        )
        qtbot.waitUntil(lambda: page.conversation_list.count() == 0)
        assert page.search_query == "寻找这条记录"
        assert "source-message" not in page.message_ids
        assert page.open_source_button.isHidden()
        assert controller.data_service.current_conversation_id == active
        assert controller.chat_panel.input.toPlainText() == "保留我的草稿"
    finally:
        _shutdown_controller(controller)


def test_source_paging_discards_late_results_and_retries_current_cursor(
    qapp, qtbot, tmp_path, monkeypatch
):
    controller = _make_controller(qapp, tmp_path, ScriptedChatProvider())
    requests = []

    def seed(stores):
        source = stores.conversations.create_conversation("两条来源在同一会话")
        for index in range(46):
            stores.conversations.save_user_message(
                source.conversation_id, f"turn-{index}", f"msg-{index}", "合成原文"
            )
        return source.conversation_id

    def hold(conversation_id, message_id, before_sequence, on_success, on_failure):
        requests.append((conversation_id, message_id, before_sequence, on_success, on_failure))

    try:
        _wait_ready(qtbot, controller)
        ids = []
        controller.data_runtime.submit(seed, on_success=ids.append)
        qtbot.waitUntil(lambda: len(ids) == 1)
        data = controller.data_service
        page = controller.history_page
        active = data.current_conversation_id
        monkeypatch.setattr(data, "load_older_source_messages", hold)

        for index, message_id in enumerate(("msg-42", "msg-45"), start=1):
            data.load_source_context(ids[0], message_id)
            qtbot.waitUntil(lambda target=message_id: page.message_ids[-1:] == (target,))
            page.load_older_button.click()
            page.load_older_button.click()
            assert len(requests) == index
            assert requests[-1][:2] == (ids[0], message_id)
            assert not page.load_older_button.isEnabled()

        old, current = requests
        old[3](MessagePage((), None))
        old[4]("StorageNotFoundError")
        assert page.message_ids[-1] == "msg-45"
        assert not page.load_older_button.isEnabled()
        current[4]("StorageError")
        assert page.load_older_button.isEnabled()
        page.load_older_button.click()
        assert len(requests) == 3 and requests[-1][:3] == current[:3]
        requests[-1][4]("StorageNotFoundError")
        assert page.message_ids == ()
        assert page.open_source_button.isHidden()
        assert data.current_conversation_id == active
    finally:
        _shutdown_controller(controller)


def test_data_initialization_failure_is_visible_and_never_calls_provider(
    qapp,
    qtbot,
    tmp_path,
    monkeypatch,
) -> None:
    provider = ScriptedChatProvider()

    def fail_initialization(*_args, **_kwargs):
        raise RuntimeError("synthetic private initialization detail")

    monkeypatch.setattr(
        controller_module,
        "create_local_data_stores",
        fail_initialization,
    )
    controller = _make_controller(qapp, tmp_path, provider)
    try:
        qtbot.waitUntil(lambda: controller._data_initialized, timeout=3_000)
        assert not controller._data_writable

        controller._send_chat_message("不得发送的合成消息")

        assert provider.call_count == 0
        assert controller.conversation.turns == ()
        assert "无法安全写入" in controller.chat_panel.status_label.text()
    finally:
        _shutdown_controller(controller)


def test_stopped_data_thread_rejects_turn_visibly_before_network(
    qapp,
    qtbot,
    tmp_path,
) -> None:
    provider = ScriptedChatProvider()
    controller = _make_controller(qapp, tmp_path, provider)
    try:
        _wait_ready(qtbot, controller)
        assert controller.data_runtime.shutdown(1_000)
        # Model the small window in which a caller still sees the last writable
        # snapshot although the serialized queue has already stopped accepting.
        controller._data_writable = True
        controller.data_service._writable = True

        controller._send_chat_message("终态队列拒绝的合成消息")
        _wait_idle(qtbot, controller)

        assert provider.call_count == 0
        assert len(controller.conversation.turns) == 1
        failed = controller.conversation.turns[0]
        assert failed.terminal_reason is TurnTerminalReason.LOCAL_PERSISTENCE_ERROR
        bubble = controller.chat_panel.message_widget(failed.assistant_message.message_id)
        assert bubble is not None
        assert "本地数据" in bubble.status_label.text()
    finally:
        _shutdown_controller(controller)


def test_prompt_failure_persists_failed_placeholder_and_stable_retry_recovers(
    qapp,
    qtbot,
    tmp_path,
) -> None:
    provider = ScriptedChatProvider(chunks=("合成恢复回复",), first_delay_ms=0)
    controller = _make_controller(qapp, tmp_path, provider)
    database_path = AppPaths.for_current_user(tmp_path).database_file
    try:
        _wait_ready(qtbot, controller)
        controller.data_service._prompt_service = FailingPromptContextService()  # type: ignore[assignment]
        controller._send_chat_message("合成提示组装失败消息")
        _wait_idle(qtbot, controller)
        failed = controller.conversation.turns[0]
        _wait_for_scalar(
            qtbot,
            database_path,
            "SELECT status FROM messages WHERE id = ?",
            "failed",
            (failed.assistant_message.message_id,),
        )

        assert provider.call_count == 0
        assert failed.terminal_reason is TurnTerminalReason.LOCAL_PERSISTENCE_ERROR
        assert (
            _scalar(
                database_path,
                "SELECT COUNT(*) FROM messages WHERE turn_id = ?",
                (failed.turn_id,),
            )
            == 2
        )

        controller.data_service._prompt_service = DefaultPromptContextService()
        controller._retry_chat_turn(failed.turn_id)
        _wait_idle(qtbot, controller)
        completed = controller.conversation.turns[0]
        _wait_for_scalar(
            qtbot,
            database_path,
            "SELECT attempt FROM messages WHERE id = ?",
            2,
            (completed.assistant_message.message_id,),
        )
        assert provider.call_count == 1
        assert completed.user_message.message_id == failed.user_message.message_id
        assert completed.assistant_message.message_id == failed.assistant_message.message_id
        assert completed.assistant_message.status is MessageStatus.COMPLETED
    finally:
        _shutdown_controller(controller)


def test_terminal_persistence_failure_never_reports_durable_completion_and_recovers(
    qapp,
    qtbot,
    tmp_path,
) -> None:
    provider = ScriptedChatProvider(chunks=("已生成但终态写入失败",), first_delay_ms=0)
    controller = _make_controller(
        qapp,
        tmp_path,
        provider,
        background_jobs_enabled=True,
    )
    database_path = AppPaths.for_current_user(tmp_path).database_file
    installed: list[bool] = []
    finished_states: list[ConversationState] = []
    controller.conversation.request_finished.connect(
        lambda _request_id, _turn, state: finished_states.append(state)
    )
    try:
        _wait_ready(qtbot, controller)
        assert controller.memory_jobs.is_accepting

        def install_failure(stores) -> bool:
            def fail_finalize(*_args, **_kwargs):
                raise sqlite3.OperationalError("synthetic terminal write failure")

            stores.conversations.finalize_assistant = fail_finalize
            return True

        controller.data_runtime.submit(install_failure, on_success=installed.append)
        qtbot.waitUntil(lambda: installed == [True], timeout=3_000)

        controller._send_chat_message("合成终态失败消息")
        _wait_idle(qtbot, controller)
        turn = controller.conversation.turns[0]

        assert finished_states == [ConversationState.FAILED]
        assert turn.terminal_reason is TurnTerminalReason.LOCAL_PERSISTENCE_ERROR
        assert turn.assistant_message.status is MessageStatus.FAILED
        assert turn.assistant_message.content == "已生成但终态写入失败"
        assert not controller._data_writable
        assert not controller.memory_jobs.is_accepting
        assert _scalar(
            database_path,
            "SELECT status FROM messages WHERE id = ?",
            (turn.assistant_message.message_id,),
        ) in {"pending", "streaming"}
    finally:
        _shutdown_controller(controller)

    restarted = _make_controller(qapp, tmp_path, ScriptedChatProvider())
    try:
        _wait_ready(qtbot, restarted)
        restored = restarted.conversation.turns[0]
        assert restored.assistant_message.message_id == turn.assistant_message.message_id
        assert restored.assistant_message.status is MessageStatus.STOPPED
        assert restored.terminal_reason is TurnTerminalReason.SHUTDOWN
    finally:
        _shutdown_controller(restarted)


def test_newer_database_opens_application_read_only_without_calling_provider(
    qapp,
    qtbot,
    tmp_path,
) -> None:
    paths = AppPaths.for_current_user(tmp_path)
    stores = create_local_data_stores(paths.database_file, paths.migration_backup_directory)
    try:
        stores.conversations.get_or_create_active_conversation()
        stores.database.connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    finally:
        stores.close()

    provider = ScriptedChatProvider()
    controller = _make_controller(qapp, tmp_path, provider)
    try:
        qtbot.waitUntil(lambda: controller._data_initialized, timeout=3_000)
        assert not controller._data_writable
        assert not controller.memory_jobs.is_started
        assert not controller.memory_jobs.is_accepting
        assert controller.pet_window is not None
        controller.show_model_settings()
        assert controller.settings_window.isVisible()

        controller._send_chat_message("只读模式不得发送的合成消息")
        assert provider.call_count == 0
        assert controller.conversation.turns == ()
        assert "无法安全写入" in controller.chat_panel.status_label.text()
    finally:
        _shutdown_controller(controller)
