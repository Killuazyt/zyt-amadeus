from datetime import timedelta
from unittest.mock import Mock

import pytest

from amadeus_desktop.data_runtime import SerialDataThread
from amadeus_desktop.local_data_service import LocalDataService, create_local_data_stores
from amadeus_desktop.presence import PresenceProbe, PresenceSnapshot
from amadeus_desktop.reminder_scheduler import ReminderScheduler
from amadeus_desktop.storage_models import TemporalCommitmentKind, utc_now
from amadeus_desktop.temporal_commitments import TemporalDraftSpec


@pytest.fixture
def data(qtbot, tmp_path):
    runtime = SerialDataThread(
        lambda: create_local_data_stores(tmp_path / "reminders.sqlite3", tmp_path / "backups"),
        resource_close=lambda stores: stores.close(),
    )
    service = LocalDataService(runtime, memory_enabled=False)
    service.start()
    try:
        qtbot.waitUntil(lambda: service.is_writable)
        yield service
    finally:
        assert service.shutdown()


@pytest.fixture
def delivery(data):
    probe = Mock(spec=PresenceProbe)
    probe.snapshot.return_value = PresenceSnapshot(0.0, False, False)
    handlers = Mock()
    handlers.notify.return_value = True
    handlers.followup_safe.return_value = True
    handlers.show_followup.return_value = True
    handlers.show_notice_bubble.return_value = True
    handlers.clock.side_effect = utc_now
    scheduler = ReminderScheduler(
        data,
        presence_probe=probe,
        notify=handlers.notify,
        followup_safe=handlers.followup_safe,
        show_followup=handlers.show_followup,
        show_notice_bubble=handlers.show_notice_bubble,
        clock=handlers.clock,
    )
    try:
        yield scheduler, handlers, probe
    finally:
        scheduler.stop()


def _create(data, qtbot, due, *, followup=False, confirm=True):
    spec = TemporalDraftSpec(
        TemporalCommitmentKind.SCHEDULED_FOLLOWUP if followup else TemporalCommitmentKind.REMINDER,
        "私密的测试约定",
        due,
        due.isoformat(),
        "UTC",
        0,
    )
    with qtbot.waitSignal(data.temporal_commitment_changed) as result:
        assert data.create_manual_temporal_draft(spec)
    identifier = result.args[0].commitment_id
    if confirm:
        with qtbot.waitSignal(data.temporal_commitment_changed):
            assert data.confirm_temporal_commitment(identifier, spec)
    return identifier


def test_nearest_deadline_uses_real_qt_timer_and_data_worker(data, delivery, qtbot):
    scheduler, handlers, _probe = delivery
    due = utc_now() + timedelta(seconds=1)
    _create(data, qtbot, due)
    submitted_at = []
    handlers.notify.side_effect = lambda *_args: submitted_at.append(utc_now()) is None
    scheduler.start()
    qtbot.waitUntil(lambda: bool(submitted_at), timeout=3_500)
    assert 0 <= (submitted_at[0] - due).total_seconds() <= 2


def test_missed_reminders_aggregate_once_across_twenty_restarts_and_wakes(data, delivery, qtbot):
    scheduler, handlers, probe = delivery
    due = utc_now() + timedelta(hours=1)
    _create(data, qtbot, due)
    _create(data, qtbot, due, followup=True)
    _create(data, qtbot, due, confirm=False)
    handlers.clock.side_effect = None
    handlers.clock.return_value = due - timedelta(seconds=7)
    with qtbot.waitSignal(data.temporal_due_scanned):
        scheduler.start()
    assert scheduler._nearest_timer.interval() == 7_000
    handlers.notify.assert_not_called()

    handlers.clock.return_value = due + timedelta(hours=2)
    probe.snapshot.return_value = PresenceSnapshot(0.0, True, False)
    with qtbot.waitSignal(data.temporal_due_scanned):
        scheduler.wake()
    handlers.notify.assert_not_called()
    probe.snapshot.return_value = PresenceSnapshot(0.0, False, False)
    for _ in range(20):
        scheduler.stop()
        with qtbot.waitSignal(data.temporal_due_scanned):
            scheduler.start()
        with qtbot.waitSignal(data.temporal_due_scanned):
            scheduler.wake()
    handlers.notify.assert_called_once_with(
        "Amadeus 提醒", "有 2 个提醒或约定已到期", {"kind": "aggregate"}
    )
    handlers.show_followup.assert_not_called()


def test_quiet_followups_do_not_enter_mixed_or_followup_only_notifications(data, delivery, qtbot):
    scheduler, handlers, _probe = delivery
    due = utc_now() + timedelta(hours=1)
    exact = _create(data, qtbot, due)
    _create(data, qtbot, due, followup=True)
    _create(data, qtbot, due, followup=True)
    handlers.clock.side_effect = None
    handlers.clock.return_value = due
    handlers.followup_safe.return_value = False
    with qtbot.waitSignal(data.temporal_due_scanned):
        scheduler.start()
    with qtbot.waitSignal(data.temporal_due_scanned):
        scheduler.wake()
    handlers.notify.assert_called_once_with(
        "Amadeus 提醒", "有件事到时间了，点击查看", {"kind": "single", "commitment_id": exact}
    )
    handlers.show_followup.assert_not_called()
    handlers.followup_safe.return_value = True
    scheduler.wake()
    qtbot.waitUntil(lambda: handlers.notify.call_count == 2)
    assert handlers.notify.call_args.args[2] == {"kind": "aggregate"}


def test_failed_scan_rearms_and_failed_write_retries_only_the_ack(
    data, delivery, qtbot, monkeypatch
):
    scheduler, handlers, _probe = delivery
    due = utc_now() + timedelta(minutes=1)
    exact = _create(data, qtbot, due)
    handlers.clock.side_effect = None
    handlers.clock.return_value = due
    handlers.notify.return_value = False
    with monkeypatch.context() as patch:
        patch.setattr(data, "scan_due_temporal_commitments", lambda **kwargs: True)
        scheduler.start()
        data.operation_failed.emit("scan_reminders", "TemporaryError")
    with monkeypatch.context() as patch:
        patch.setattr(data, "mark_temporal_commitments_surfaced", lambda *args, **kwargs: True)
        with qtbot.waitSignal(data.temporal_due_scanned):
            scheduler.wake()
        data.operation_failed.emit("surface_reminders", "TemporaryError")
    with qtbot.waitSignal(data.temporal_commitment_changed) as changed:
        scheduler.wake()
    assert changed.args[0].status.value == "surfaced"
    handlers.notify.assert_called_once()
    handlers.show_notice_bubble.assert_called_once_with(
        "有件事到时间了，点击查看", {"kind": "single", "commitment_id": exact}
    )
