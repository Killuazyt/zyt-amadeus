from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from amadeus_desktop.conversation_store import BackgroundJobStore, ConversationStore
from amadeus_desktop.database import SQLiteDatabase
from amadeus_desktop.storage_models import (
    BackgroundJobStatus,
    StorageConflictError,
    StorageNotFoundError,
    StorageValidationError,
    StoredAttachment,
    StoredAttachmentKind,
    StoredAttachmentSource,
    StoredMessageOrigin,
    StoredMessageStatus,
)


@pytest.fixture
def stores(tmp_path):
    database = SQLiteDatabase(tmp_path / "amadeus.sqlite3").open()
    conversations = ConversationStore(database)
    jobs = BackgroundJobStore(database)
    try:
        yield database, conversations, jobs
    finally:
        database.close()


def test_conversation_create_restore_rename_archive_and_clear(stores) -> None:
    _database, store, _jobs = stores
    first = store.get_or_create_active_conversation()
    assert store.get_or_create_active_conversation().conversation_id == first.conversation_id

    renamed = store.rename_conversation(first.conversation_id, "长期计划")
    assert renamed.title == "长期计划"
    assert store.set_conversation_archived(first.conversation_id, True).status == "archived"

    second = store.get_or_create_active_conversation()
    assert second.conversation_id != first.conversation_id
    assert [item.conversation_id for item in store.list_conversations()] == [second.conversation_id]
    assert len(store.list_conversations(include_archived=True)) == 2
    assert store.clear_conversations() == 2
    assert store.list_conversations(include_archived=True) == ()


def test_conversation_delete_scrubs_message_body_from_database_and_wal(tmp_path) -> None:
    database_path = tmp_path / "amadeus.sqlite3"
    marker = "P5A_DELETED_CHAT_BODY_CANARY_7N4M2K9Q"
    database = SQLiteDatabase(database_path).open()
    store = ConversationStore(database)
    try:
        conversation = store.create_conversation()
        store.save_user_message(
            conversation.conversation_id,
            "turn-delete",
            "user-delete",
            marker,
        )
        store.create_assistant_placeholder(
            conversation.conversation_id,
            "turn-delete",
            "assistant-delete",
        )
        store.finalize_assistant(
            "assistant-delete",
            marker,
            status="completed",
            terminal_reason="completed",
            attempt=1,
        )

        assert store.delete_conversation(conversation.conversation_id)
    finally:
        database.close()

    encoded = marker.encode("utf-8")
    sqlite_files = (
        database_path,
        database_path.with_name(f"{database_path.name}-wal"),
        database_path.with_name(f"{database_path.name}-shm"),
    )
    assert all(encoded not in path.read_bytes() for path in sqlite_files if path.exists())


def test_title_search_pages_duplicate_literal_names_in_stable_order(stores) -> None:
    database, _, _ = stores
    now = datetime(2026, 2, 3, tzinfo=UTC)
    store = ConversationStore(database, clock=lambda: now)
    for identifier in ["a", "b", "c", "d", "e"]:
        store.create_conversation("周末 100%_OFF", conversation_id=identifier)
    store.create_conversation("周末 1000-OFF", conversation_id="other")
    archived = store.create_conversation("周末 100%_OFF")
    store.set_conversation_archived(archived.conversation_id, True)
    profile = store.create_profile("另一用户")
    store.create_conversation("周末 100%_OFF", profile_id=profile.profile_id)

    before = None
    seen: list[str] = []
    for expected_page in (["e", "d"], ["c", "b"], ["a"], []):
        page = store.list_conversations(title_query="100%_off", before=before, limit=2)
        assert [row.conversation_id for row in page] == expected_page
        seen.extend(expected_page)
        if page:
            before = (page[-1].last_activity_at, page[-1].conversation_id)
    assert len(set(seen)) == 5
    assert not store.list_conversations(title_query="' OR 1=1 --")


def test_message_search_matches_visible_bodies_and_returns_original_snippets(stores) -> None:
    _database, store, _jobs = stores
    first = store.create_conversation()
    second = store.create_conversation()
    phrase = "周末🙂100%_OFF"
    query = "周末🙂100%_off"
    user = store.save_user_message(
        first.conversation_id, "a", "user-a", "甲" * 80 + phrase + "乙" * 80
    )
    store.save_turn(second.conversation_id, "b", "user-b", "周末🙂1005XOFF", "assistant-b")
    assistant = store.finalize_assistant(
        "assistant-b", phrase, status="stopped", terminal_reason="user_stopped", attempt=1
    )
    store.create_conversation(query)
    hidden = store.create_conversation()
    store.save_user_message(hidden.conversation_id, "c", "user-c", phrase)
    store.set_conversation_archived(hidden.conversation_id, True)
    profile = store.create_profile("另一个人")
    other = store.create_conversation(profile_id=profile.profile_id)
    store.save_user_message(other.conversation_id, "d", "user-d", phrase)

    hits, cursor = store.search_message_batch(query)
    assert cursor is None
    assert [(hit.message_id, hit.conversation_id, hit.role) for hit in hits] == [
        (assistant.message_id, second.conversation_id, assistant.role),
        (user.message_id, first.conversation_id, user.role),
    ]
    assert hits[0].conversation_title == hits[1].conversation_title == first.title
    assert hits[1].created_at == user.created_at
    assert hits[0].snippet == phrase
    assert hits[1].snippet == "…" + "甲" * 32 + phrase + "乙" * 48 + "…"
    assert store.search_message_batch("  ") == ((), None)
    assert store.search_message_batch("' OR 1=1 --") == ((), None)
    store.delete_conversation(first.conversation_id)
    remaining, _ = store.search_message_batch(query)
    assert [hit.message_id for hit in remaining] == [assistant.message_id]


def test_message_search_continues_through_empty_batches_and_concurrent_writes(stores) -> None:
    _database, store, _jobs = stores
    chat = store.create_conversation()
    old = store.save_user_message(chat.conversation_id, "old", "old-m", "共同短语")
    for index in range(5):
        store.save_user_message(chat.conversation_id, f"t-{index}", f"m-{index}", "隔开的行")
    recent = store.save_user_message(chat.conversation_id, "recent", "recent-m", "共同短语")

    hits, before = store.search_message_batch("共同", batch_size=2)
    assert [hit.message_id for hit in hits] == [recent.message_id]
    store.save_user_message(chat.conversation_id, "new", "new-m", "共同短语")
    counts = []
    ids = []
    while before is not None:
        hits, before = store.search_message_batch("共同", before_sequence=before, batch_size=2)
        counts.append(len(hits))
        ids.extend(hit.message_id for hit in hits)
    assert counts == [0, 0, 1]
    assert ids == [old.message_id]


def test_user_commit_checkpoint_terminal_and_retry_reuse_stable_ids(stores) -> None:
    _database, store, _jobs = stores
    conversation = store.create_conversation()
    user = store.save_user_message(
        conversation.conversation_id,
        "turn-1",
        "user-1",
        "先持久化",
        participates_in_memory=False,
    )
    assert user.status is StoredMessageStatus.COMPLETED
    assert user.origin is StoredMessageOrigin.CONVERSATION
    assert not user.participates_in_memory

    assistant = store.create_assistant_placeholder(
        conversation.conversation_id, "turn-1", "assistant-1"
    )
    assert assistant.content == ""
    assert assistant.origin is StoredMessageOrigin.CONVERSATION
    assert assistant.status is StoredMessageStatus.PENDING
    checkpoint = store.checkpoint_assistant("assistant-1", "部分", attempt=1)
    assert checkpoint.content == "部分"
    assert checkpoint.status is StoredMessageStatus.STREAMING
    failed = store.finalize_assistant(
        "assistant-1",
        "部分回答",
        status="failed",
        terminal_reason="provider_error",
        attempt=1,
        failure_code="protocol",
    )
    assert failed.failure_code == "protocol"

    retried = store.begin_assistant_attempt("assistant-1", 2)
    assert retried.message_id == "assistant-1"
    assert retried.content == ""
    assert retried.attempt == 2
    completed = store.finalize_assistant(
        "assistant-1",
        "重试完成",
        status="completed",
        terminal_reason="completed",
        attempt=2,
        provider_name="fake",
        model_name="fake-model",
    )
    assert completed.content == "重试完成"
    assert completed.attempt == 2
    assert len(store.load_recent_messages(conversation.conversation_id)) == 2


def test_attachment_survives_retry_and_shared_reference_then_becomes_orphan(stores) -> None:
    _database, store, _jobs = stores
    created_at = datetime.now(UTC)
    attachment = StoredAttachment(
        attachment_id="attachment-1",
        kind=StoredAttachmentKind.IMAGE,
        source=StoredAttachmentSource.FILE_PICKER,
        display_name="view.png",
        mime_type="image/png",
        size_bytes=123,
        sha256="a" * 64,
        relative_path="objects/aa/asset.png",
        status="ready",
        extracted_text="",
        text_truncated=False,
        created_at=created_at,
    )
    first = store.create_conversation()
    second = store.create_conversation()
    store.save_turn(
        first.conversation_id,
        "turn-1",
        "user-1",
        "看这里",
        "assistant-1",
        attachments=(attachment,),
    )
    store.finalize_assistant(
        "assistant-1",
        "第一次失败",
        status="failed",
        terminal_reason="provider_error",
        attempt=1,
    )
    store.begin_assistant_attempt("assistant-1", 2)
    persisted = store.get_message("user-1").attachments
    assert len(persisted) == 1
    assert persisted[0].attachment_id == attachment.attachment_id
    assert persisted[0].relative_path == attachment.relative_path
    store.save_user_message(
        second.conversation_id,
        "turn-2",
        "user-2",
        "同一原件",
        attachments=(attachment,),
    )

    assert store.delete_conversation(first.conversation_id)
    assert store.pop_orphan_attachment_paths() == ()
    assert store.referenced_attachment_paths() == (attachment.relative_path,)

    assert store.delete_conversation(second.conversation_id)
    assert store.pop_orphan_attachment_paths() == (attachment.relative_path,)
    assert store.referenced_attachment_paths() == ()


def test_save_turn_is_atomic_if_placeholder_insert_conflicts(stores) -> None:
    _database, store, _jobs = stores
    first = store.create_conversation()
    store.save_user_message(first.conversation_id, "existing-turn", "taken-id", "已有")
    second = store.create_conversation()

    with pytest.raises(StorageConflictError):
        store.save_turn(
            second.conversation_id,
            "new-turn",
            "new-user-id",
            "不能留下半轮",
            "taken-id",
        )

    with pytest.raises(StorageNotFoundError, match="message does not exist"):
        store.get_message("new-user-id")
    assert store.load_message_page(second.conversation_id).items == ()


def test_recent_valid_messages_filters_before_applying_limit(stores) -> None:
    _database, store, _jobs = stores
    conversation = store.create_conversation()
    for index in range(12):
        store.save_user_message(
            conversation.conversation_id,
            f"valid-turn-{index}",
            f"valid-user-{index}",
            f"有效 {index}",
        )
    store.create_assistant_placeholder(
        conversation.conversation_id,
        "pending-turn",
        "pending-assistant",
    )
    valid = store.load_recent_valid_messages(conversation.conversation_id, limit=10)
    assert len(valid) == 10
    assert [message.message_id for message in valid] == [
        f"valid-user-{index}" for index in range(2, 12)
    ]


def test_pagination_is_stable_and_context_page_contains_source(stores) -> None:
    _database, store, _jobs = stores
    conversation = store.create_conversation()
    for index in range(85):
        store.save_user_message(
            conversation.conversation_id,
            f"turn-{index}",
            f"message-{index}",
            f"内容 {index}",
        )

    first = store.load_message_page(conversation.conversation_id)
    second = store.load_message_page(
        conversation.conversation_id, before_sequence=first.next_before_sequence
    )
    third = store.load_message_page(
        conversation.conversation_id, before_sequence=second.next_before_sequence
    )
    assert [len(first.items), len(second.items), len(third.items)] == [40, 40, 5]
    assert first.next_before_sequence is not None
    assert second.next_before_sequence is not None
    assert third.next_before_sequence is None
    all_ids = {item.message_id for page in (first, second, third) for item in page.items}
    assert len(all_ids) == 85
    assert all(
        list(page.items) == sorted(page.items, key=lambda message: message.sequence)
        for page in (first, second, third)
    )

    context = store.load_message_context(conversation.conversation_id, "message-44", limit=40)
    assert context.items[-1].message_id == "message-44"
    assert len(context.items) == 40
    cursor = context.next_before_sequence
    assert cursor == context.items[0].sequence
    earlier = store.load_message_context(
        conversation.conversation_id, "message-44", before_sequence=cursor
    )
    assert [item.message_id for item in earlier.items] == [f"message-{i}" for i in range(5)]
    assert earlier.next_before_sequence is None

    with pytest.raises(StorageValidationError):
        store.load_message_context(
            conversation.conversation_id,
            "message-44",
            before_sequence=context.items[-1].sequence + 1,
        )
    other = store.create_conversation()
    with pytest.raises(StorageNotFoundError):
        store.load_message_context(other.conversation_id, "message-44", before_sequence=cursor)
    store.delete_conversation(conversation.conversation_id)
    with pytest.raises(StorageNotFoundError):
        store.load_message_context(
            conversation.conversation_id, "message-44", before_sequence=cursor
        )


def test_summary_progress_excludes_empty_stop_and_loads_increment(stores) -> None:
    _database, store, _jobs = stores
    conversation = store.create_conversation()
    user = store.save_user_message(conversation.conversation_id, "turn-1", "user-1", "一二三")
    store.create_assistant_placeholder(conversation.conversation_id, "turn-1", "assistant-1")
    store.finalize_assistant(
        "assistant-1",
        "",
        status="stopped",
        terminal_reason="user_stopped",
        attempt=1,
    )
    progress = store.summary_progress(conversation.conversation_id)
    assert progress.message_count == 1
    assert progress.character_count == 3
    incremental = store.load_messages_after(conversation.conversation_id)
    assert [item.message_id for item in incremental] == ["user-1"]

    summary = store.save_summary(
        conversation.conversation_id,
        "已有摘要",
        user.sequence,
        message_count=1,
        character_count=3,
    )
    assert store.latest_summary(conversation.conversation_id) == summary
    assert store.summary_progress(conversation.conversation_id).message_count == 0


def test_recover_interrupted_assistant_messages_is_idempotent(stores) -> None:
    _database, store, _jobs = stores
    conversation = store.create_conversation()
    store.save_user_message(conversation.conversation_id, "turn-1", "user-1", "问题")
    store.create_assistant_placeholder(conversation.conversation_id, "turn-1", "assistant-1")
    store.checkpoint_assistant("assistant-1", "检查点", attempt=1)

    assert store.recover_interrupted_messages() == 1
    recovered = store.get_message("assistant-1")
    assert recovered.status is StoredMessageStatus.STOPPED
    assert recovered.terminal_reason == "shutdown"
    assert recovered.content == "检查点"
    assert recovered.attempt == 1
    assert store.recover_interrupted_messages() == 0


def test_jobs_are_idempotent_filterable_recoverable_and_manually_retryable(stores) -> None:
    _database, _conversations, jobs = stores
    now = datetime.now(UTC)
    extraction = jobs.enqueue("memory_extraction", "extract:1", run_after=now)
    assert jobs.enqueue("memory_extraction", "extract:1", run_after=now) == extraction
    summary = jobs.enqueue("summary", "summary:1", run_after=now)

    claimed_summary = jobs.claim_ready(kinds=("summary",))
    assert [job.job_id for job in claimed_summary] == [summary.job_id]
    assert claimed_summary[0].attempt_count == 1
    jobs.mark_completed(summary.job_id)

    claimed_extraction = jobs.claim_ready(kinds=("memory_extraction",))
    assert [job.job_id for job in claimed_extraction] == [extraction.job_id]
    failed = jobs.mark_failed(extraction.job_id, error_code="invalid-json")
    assert failed.status is BackgroundJobStatus.FAILED
    retried = jobs.retry_failed(
        extraction.job_id,
        run_after=now - timedelta(seconds=1),
    )
    assert retried.status is BackgroundJobStatus.RETRY
    assert retried.attempt_count == 0
    assert jobs.claim_ready(kinds=()) == ()
    running = jobs.claim_ready(kinds=("memory_extraction",))[0]
    assert running.attempt_count == 1
    assert jobs.recover_interrupted() == 1
    assert jobs.recover_interrupted() == 0

    with pytest.raises(StorageConflictError):
        jobs.retry_failed(extraction.job_id)


def test_deep_cycle_coalesces_true_idle_deadline_turn_trigger_and_crash_recovery(
    tmp_path,
) -> None:
    current = [datetime(2026, 8, 11, tzinfo=UTC)]

    def clock() -> datetime:
        return current[0]

    database = SQLiteDatabase(tmp_path / "deep-schedule.sqlite3").open()
    ConversationStore(database, clock=clock).ensure_default_profile()
    jobs = BackgroundJobStore(database, clock=clock)
    try:
        first = jobs.schedule_deep_memory_cycle(
            completed_turn_count=1,
            source_message_ids=("user-1",),
            profile_id="default",
            conversation_id=None,
            message_id=None,
            run_after=current[0] + timedelta(minutes=5),
            trigger="idle",
        )
        current[0] += timedelta(minutes=4)
        coalesced = jobs.schedule_deep_memory_cycle(
            completed_turn_count=2,
            source_message_ids=("user-2",),
            profile_id="default",
            conversation_id=None,
            message_id=None,
            run_after=current[0] + timedelta(minutes=5),
            trigger="idle",
        )
        assert coalesced.job_id == first.job_id
        assert coalesced.run_after == current[0] + timedelta(minutes=5)
        assert coalesced.payload == {
            "source_message_ids": ["user-1", "user-2"],
            "trigger": "idle",
        }

        current[0] += timedelta(minutes=1)
        assert jobs.claim_ready(kinds=("deep_memory_cycle",)) == ()
        current[0] += timedelta(minutes=4)
        running = jobs.claim_ready(kinds=("deep_memory_cycle",))[0]
        assert running.job_id == first.job_id
        assert jobs.recover_interrupted() == 1
        recovered = jobs.claim_ready(kinds=("deep_memory_cycle",))[0]
        assert recovered.job_id == first.job_id
        assert recovered.attempt_count == 2
        jobs.mark_completed(recovered.job_id)

        followup = jobs.enqueue(
            "deep_memory_cycle",
            "deep-synthesis:separate-followup",
            payload={"source_message_ids": [], "trigger": "evidence_followup"},
            profile_id="default",
            run_after=current[0] + timedelta(minutes=10),
        )
        pending = jobs.schedule_deep_memory_cycle(
            completed_turn_count=9,
            source_message_ids=("user-9",),
            profile_id="default",
            conversation_id=None,
            message_id=None,
            run_after=current[0] + timedelta(minutes=5),
            trigger="idle",
        )
        assert pending.job_id != followup.job_id
        immediate = jobs.schedule_deep_memory_cycle(
            completed_turn_count=10,
            source_message_ids=("user-10",),
            profile_id="default",
            conversation_id=None,
            message_id=None,
            run_after=current[0],
            trigger="turn",
        )
        assert immediate.job_id == pending.job_id
        assert immediate.payload["trigger"] == "turn"
        assert jobs.claim_ready(kinds=("deep_memory_cycle",))[0].job_id == pending.job_id
    finally:
        database.close()
