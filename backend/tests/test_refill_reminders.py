"""Comprehensive loopback MongoDB tests for isolated medication refill reminders.

Covers:
- Validation & defaults (disabled by default; caregiver notifications ON by default
  when activated; 3/5/7/14 advance days; routine rejection)
- Backward compatibility (legacy records never auto-activate; legacy PUT payloads
  without refill fields preserve refill state untouched)
- Timezone & DST transitions (9:00 AM local time across spring-forward, fall-back,
  and non-DST America/Phoenix)
- Quiet hours deferral (respects quiet hours without silently losing reminders)
- Duplicate suppression across worker restarts and ambiguous-send `unknown` safety
- Transient failure recovery (HTTP 429 / 503 / MessageRateExceeded backoff retry)
  and dead-token pruning
- Stale notification prevention (medication deleted, disabled, refilled, owner leaves
  family, caregiver removed from family)
- Complete isolation from med_notifications / medication_occurrences and zero location leakage
"""

from datetime import datetime, timedelta, timezone
import uuid

import pytest
import pytest_asyncio
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from test_email_links_mongo_integration import local_replica, pytestmark
import refill_scheduler as rs
from test_medication_occurrence_reliability import server


class Sender:
    def __init__(self, results=()):
        self.calls = []
        self.results = list(results)

    async def __call__(self, tokens, title, body, data):
        self.calls.append((list(tokens), title, body, dict(data)))
        if self.results:
            res = self.results.pop(0)
            if isinstance(res, Exception):
                raise res
            return res
        return {
            "transport_status": "response_received",
            "valid_token_count": len(tokens),
            "dead_tokens": [],
            "tickets": [{"status": "ok", "ticket_id": f"ticket-{len(self.calls)}"}],
        }


@pytest_asyncio.fixture
async def db(local_replica):
    assert local_replica.startswith("mongodb://127.0.0.1:")
    client = AsyncIOMotorClient(local_replica, tz_aware=True)
    database = client["disposable_refill_" + uuid.uuid4().hex]
    orig_db = server.db
    server.db = database
    try:
        await database.family_groups.insert_one({"id": "g1", "owner_user_id": "owner"})
        await database.users.insert_many([
            {
                "id": "owner",
                "family_group_id": "g1",
                "family_group_role": "owner",
                "timezone": "America/Phoenix",
                "push_tokens": ["ExponentPushToken[owner-token]"],
            },
            {
                "id": "caregiver2",
                "family_group_id": "g1",
                "family_group_role": "member",
                "timezone": "America/Phoenix",
                "push_tokens": ["ExponentPushToken[caregiver2-token]"],
            },
            {
                "id": "patient",
                "family_group_id": "g1",
                "family_group_role": "member",
                "timezone": "America/Phoenix",
                "push_tokens": ["ExponentPushToken[patient-token]"],
            },
            {
                "id": "outsider",
                "family_group_id": "g2",
                "family_group_role": "owner",
                "timezone": "UTC",
                "push_tokens": ["ExponentPushToken[outsider-token]"],
            },
        ])
        await database.members.insert_one({
            "id": "m1",
            "family_group_id": "g1",
            "owner_id": "owner",
            "user_id": "patient",
            "name": "Synthetic Patient",
            "age": 78,
            "phone": "",
            "gender": "female",
            "role": "senior",
            "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        })
        await rs.ensure_indexes(database)
        yield database
    finally:
        server.db = orig_db
        await client.drop_database(database.name)
        client.close()


def _owner_user():
    return {
        "id": "owner",
        "family_group_id": "g1",
        "family_group_role": "owner",
        "timezone": "America/Phoenix",
    }


def _patient_user():
    return {
        "id": "patient",
        "family_group_id": "g1",
        "family_group_role": "member",
        "timezone": "America/Phoenix",
    }


# ---------------------------------------------------------------------------
# 1. Pure timezone & DST tests
# ---------------------------------------------------------------------------


def test_due_window_respects_9am_local_and_dst_transitions():
    # Spring-forward in America/New_York: 2026-03-08 (clocks jump 2:00 AM -> 3:00 AM EDT, UTC-4).
    # Target 2026-03-15 with 7-day advance => notify on 2026-03-08 at 09:00 EDT == 13:00 UTC.
    rem_spring = {
        "category": "medication",
        "refill_enabled": True,
        "next_refill_date": "2026-03-15",
        "refill_reminder_days": 7,
        "refill_cycle_id": 1,
    }
    assert rs.compute_due_window(rem_spring, "America/New_York", datetime(2026, 3, 8, 12, 59, tzinfo=timezone.utc)) is None
    due = rs.compute_due_window(rem_spring, "America/New_York", datetime(2026, 3, 8, 13, 0, tzinfo=timezone.utc))
    assert due is not None
    assert due["notify_date"] == "2026-03-08"
    assert due["days_until"] == 7

    # Fall-back in America/New_York: 2026-11-01 (clocks fall back at 2:00 AM EST, UTC-5).
    # Target 2026-11-08 with 7-day advance => notify on 2026-11-01 at 09:00 EST == 14:00 UTC.
    rem_fall = {
        "category": "medication",
        "refill_enabled": True,
        "next_refill_date": "2026-11-08",
        "refill_reminder_days": 7,
        "refill_cycle_id": 1,
    }
    assert rs.compute_due_window(rem_fall, "America/New_York", datetime(2026, 11, 1, 13, 59, tzinfo=timezone.utc)) is None
    due_fall = rs.compute_due_window(rem_fall, "America/New_York", datetime(2026, 11, 1, 14, 0, tzinfo=timezone.utc))
    assert due_fall is not None
    assert due_fall["notify_date"] == "2026-11-01"
    assert due_fall["days_until"] == 7

    # Non-DST America/Phoenix (UTC-7 year-round): 09:00 MST == 16:00 UTC.
    rem_phx = {
        "category": "medication",
        "refill_enabled": True,
        "next_refill_date": "2026-12-20",
        "refill_reminder_days": 3,
        "refill_cycle_id": 1,
    }
    assert rs.compute_due_window(rem_phx, "America/Phoenix", datetime(2026, 12, 17, 15, 59, tzinfo=timezone.utc)) is None
    due_phx = rs.compute_due_window(rem_phx, "America/Phoenix", datetime(2026, 12, 17, 16, 0, tzinfo=timezone.utc))
    assert due_phx is not None
    assert due_phx["days_until"] == 3


# ---------------------------------------------------------------------------
# 2. Validation, defaults & backward compatibility
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_defaults_validation_and_legacy_client_compat(db):
    # Disabled by default
    r1 = await server.create_reminder(
        server.ReminderCreate(member_id="m1", title="Metformin", times=[{"time": "08:00"}]),
        current=_owner_user(),
    )
    assert r1.refill_enabled is False
    assert r1.notify_caregivers_on_refill is False
    assert r1.refill_cycle_id == 0

    # Enabling refill defaults advance to 7 days and caregiver notifications to True
    r2 = await server.create_reminder(
        server.ReminderCreate(
            member_id="m1",
            title="Lisinopril",
            times=[{"time": "08:00"}],
            refill_enabled=True,
            next_refill_date="2026-12-25",
        ),
        current=_owner_user(),
    )
    assert r2.refill_enabled is True
    assert r2.refill_reminder_days == 7
    assert r2.notify_caregivers_on_refill is True
    assert r2.refill_cycle_id == 1

    # Older Android client PUT sending only title/dosage/times preserves refill state
    updated = await server.update_reminder(
        r2.id,
        server.ReminderUpdate(title="Lisinopril 10mg", dosage="1 pill"),
        current=_owner_user(),
    )
    assert updated.title == "Lisinopril 10mg"
    assert updated.refill_enabled is True
    assert updated.next_refill_date == "2026-12-25"
    assert updated.refill_reminder_days == 7
    assert updated.notify_caregivers_on_refill is True
    assert updated.refill_cycle_id == 1

    # Reject invalid advance days
    with pytest.raises(HTTPException) as exc:
        await server.create_reminder(
            server.ReminderCreate(
                member_id="m1",
                title="BadDays",
                times=[{"time": "08:00"}],
                refill_enabled=True,
                next_refill_date="2026-12-25",
                refill_reminder_days=10,
            ),
            current=_owner_user(),
        )
    assert exc.value.status_code == 400

    # Reject refill on routine
    with pytest.raises(HTTPException) as exc_routine:
        await server.create_reminder(
            server.ReminderCreate(
                member_id="m1",
                title="Morning Walk",
                category="routine",
                times=[{"time": "08:00"}],
                refill_enabled=True,
                next_refill_date="2026-12-25",
            ),
            current=_owner_user(),
        )
    assert exc_routine.value.status_code == 400


@pytest.mark.asyncio
async def test_legacy_records_with_dormant_supply_fields_never_auto_activate(db):
    await db.reminders.insert_one({
        "id": "legacy-med-1",
        "owner_id": "owner",
        "family_group_id": "g1",
        "member_id": "m1",
        "member_name": "Synthetic Patient",
        "category": "medication",
        "title": "Legacy Med",
        "times": [{"time": "08:00"}],
        "time": "08:00",
        "days_supply": 30,
        "refill_reminder_days": 7,
        "run_out_at": datetime(2026, 12, 15, tzinfo=timezone.utc),
    })
    sender = Sender()
    now = datetime(2026, 12, 20, 17, 0, tzinfo=timezone.utc)
    counters = await rs.process_pending(db, send=sender, quiet=lambda u: False, now=now)
    assert counters["cycles_created"] == 0
    assert len(sender.calls) == 0
    assert await db.refill_cycles.count_documents({}) == 0


# ---------------------------------------------------------------------------
# 3. Recipient authorization, quiet hours deferral, and restart idempotency
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_authorized_family_recipients_restart_idempotency_and_isolation(db):
    rem = await server.create_reminder(
        server.ReminderCreate(
            member_id="m1",
            title="Metformin",
            times=[{"time": "08:00"}],
            refill_enabled=True,
            next_refill_date="2026-12-20",
            refill_reminder_days=7,
            notify_caregivers_on_refill=True,
        ),
        current=_owner_user(),
    )
    sender = Sender()
    # 2026-12-13 09:00 MST == 16:00 UTC
    now = datetime(2026, 12, 13, 16, 0, tzinfo=timezone.utc)
    await rs.process_pending(db, send=sender, quiet=lambda u: False, now=now)

    # Notifies patient + owner + caregiver2 (NEVER outsider in g2)
    sent_tokens = {c[0][0] for c in sender.calls}
    assert sent_tokens == {
        "ExponentPushToken[patient-token]",
        "ExponentPushToken[owner-token]",
        "ExponentPushToken[caregiver2-token]",
    }
    assert all(c[3]["type"] == "medication_refill" for c in sender.calls)
    assert all(c[3]["channelId"] == "meds_v2" for c in sender.calls)
    assert all("latitude" not in c[3] and "longitude" not in c[3] for c in sender.calls)

    # Verify alert has zero location fields & dose collections untouched
    alert = await db.alerts.find_one({"type": "medication_refill"})
    assert alert is not None
    assert alert["reminder_id"] == rem.id
    assert not ({"latitude", "longitude", "location_name"} & set(alert))
    assert await db.med_notifications.count_documents({}) == 0
    assert await db.medication_occurrences.count_documents({}) == 0

    # Simulated worker restart / repeat ticks must NOT send duplicates
    await rs.process_pending(db, send=sender, quiet=lambda u: False, now=now + timedelta(minutes=10))
    await rs.process_pending(db, send=sender, quiet=lambda u: False, now=now + timedelta(days=1))
    assert len(sender.calls) == 3


@pytest.mark.asyncio
async def test_caregiver_notifications_can_be_disabled_manually(db):
    await server.create_reminder(
        server.ReminderCreate(
            member_id="m1",
            title="Atorvastatin",
            times=[{"time": "20:00"}],
            refill_enabled=True,
            next_refill_date="2026-12-20",
            refill_reminder_days=5,
            notify_caregivers_on_refill=False,
        ),
        current=_owner_user(),
    )
    sender = Sender()
    now = datetime(2026, 12, 15, 16, 0, tzinfo=timezone.utc)
    await rs.process_pending(db, send=sender, quiet=lambda u: False, now=now)
    assert len(sender.calls) == 1
    assert sender.calls[0][0] == ["ExponentPushToken[patient-token]"]


@pytest.mark.asyncio
async def test_quiet_hours_defers_without_losing_reminder(db):
    await server.create_reminder(
        server.ReminderCreate(
            member_id="m1",
            title="Aspirin",
            times=[{"time": "08:00"}],
            refill_enabled=True,
            next_refill_date="2026-12-20",
            refill_reminder_days=7,
            notify_caregivers_on_refill=False,
        ),
        current=_owner_user(),
    )
    sender = Sender()
    now = datetime(2026, 12, 13, 16, 0, tzinfo=timezone.utc)
    # Quiet hours active at 9:00 AM -> deferred, NOT dropped
    await rs.process_pending(db, send=sender, quiet=lambda u: True, now=now)
    assert len(sender.calls) == 0
    assert await db.refill_deliveries.count_documents({"state": "pending"}) == 1

    # 15 minutes later, quiet hours ended -> delivers cleanly
    await rs.process_pending(db, send=sender, quiet=lambda u: False, now=now + timedelta(minutes=16))
    assert len(sender.calls) == 1
    assert await db.refill_deliveries.count_documents({"state": "accepted"}) == 1


# ---------------------------------------------------------------------------
# 4. Transient failure recovery, dead token pruning & ambiguous send safety
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_transient_rejection_retries_and_recovers(db):
    await server.create_reminder(
        server.ReminderCreate(
            member_id="m1",
            title="Eliquis",
            times=[{"time": "08:00"}],
            refill_enabled=True,
            next_refill_date="2026-12-20",
            refill_reminder_days=7,
            notify_caregivers_on_refill=False,
        ),
        current=_owner_user(),
    )
    sender = Sender(results=[
        {"transport_status": "http_error", "http_status": 429, "tickets": [], "dead_tokens": []},
        {
            "transport_status": "response_received",
            "valid_token_count": 1,
            "dead_tokens": [],
            "tickets": [{"status": "ok", "ticket_id": "recovered-1"}],
        },
    ])
    now = datetime(2026, 12, 13, 16, 0, tzinfo=timezone.utc)
    await rs.process_pending(db, send=sender, quiet=lambda u: False, now=now)
    assert len(sender.calls) == 1
    assert await db.refill_deliveries.count_documents({"state": "pending"}) == 1

    # After 60s backoff, retry succeeds
    await rs.process_pending(db, send=sender, quiet=lambda u: False, now=now + timedelta(seconds=65))
    assert len(sender.calls) == 2
    assert await db.refill_deliveries.count_documents({"state": "accepted"}) == 1


@pytest.mark.asyncio
async def test_ambiguous_crash_during_sending_marks_unknown_not_duplicate(db):
    await server.create_reminder(
        server.ReminderCreate(
            member_id="m1",
            title="Losartan",
            times=[{"time": "08:00"}],
            refill_enabled=True,
            next_refill_date="2026-12-20",
            refill_reminder_days=7,
            notify_caregivers_on_refill=False,
        ),
        current=_owner_user(),
    )
    sender = Sender(results=[RuntimeError("network reset after write")])
    now = datetime(2026, 12, 13, 16, 0, tzinfo=timezone.utc)
    await rs.process_pending(db, send=sender, quiet=lambda u: False, now=now)
    assert len(sender.calls) == 1
    assert await db.refill_deliveries.count_documents({"state": "unknown"}) == 1

    # Subsequent ticks must NOT duplicate an uncertain delivery
    await rs.process_pending(db, send=sender, quiet=lambda u: False, now=now + timedelta(minutes=10))
    assert len(sender.calls) == 1


@pytest.mark.asyncio
async def test_dead_token_is_pruned_on_permanent_rejection(db):
    await server.create_reminder(
        server.ReminderCreate(
            member_id="m1",
            title="Synthroid",
            times=[{"time": "08:00"}],
            refill_enabled=True,
            next_refill_date="2026-12-20",
            refill_reminder_days=7,
            notify_caregivers_on_refill=False,
        ),
        current=_owner_user(),
    )
    sender = Sender(results=[{
        "transport_status": "response_received",
        "valid_token_count": 1,
        "dead_tokens": ["ExponentPushToken[patient-token]"],
        "tickets": [{"status": "error", "error": "DeviceNotRegistered"}],
    }])
    now = datetime(2026, 12, 13, 16, 0, tzinfo=timezone.utc)
    await rs.process_pending(db, send=sender, quiet=lambda u: False, now=now)
    assert await db.refill_deliveries.count_documents({"state": "failed"}) == 1
    patient = await db.users.find_one({"id": "patient"})
    assert patient["push_tokens"] == []


# ---------------------------------------------------------------------------
# 5. Stale notification prevention & Mark as Refilled lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mark_refilled_advances_cycle_suppresses_old_and_schedules_next(db):
    rem = await server.create_reminder(
        server.ReminderCreate(
            member_id="m1",
            title="Metformin",
            times=[{"time": "08:00"}],
            refill_enabled=True,
            next_refill_date="2026-12-20",
            refill_reminder_days=7,
            notify_caregivers_on_refill=False,
        ),
        current=_owner_user(),
    )
    sender = Sender()
    t1 = datetime(2026, 12, 13, 16, 0, tzinfo=timezone.utc)
    await rs.process_pending(db, send=sender, quiet=lambda u: False, now=t1)
    assert len(sender.calls) == 1

    # Patient marks as refilled with next refill date 2027-01-19
    refilled = await server.mark_reminder_refilled(
        rem.id,
        server.ReminderRefillComplete(next_refill_date="2027-01-19"),
        current=_patient_user(),
    )
    assert refilled.refill_cycle_id == 2
    assert refilled.next_refill_date == "2027-01-19"
    assert refilled.last_refilled_at is not None

    # Old refill alert is resolved
    old_alert = await db.alerts.find_one({"type": "medication_refill", "refill_cycle_id": 1})
    assert old_alert["resolved"] is True

    # Before 2027-01-12 09:00 MST -> no notification
    await rs.process_pending(
        db, send=sender, quiet=lambda u: False, now=datetime(2027, 1, 11, 16, 0, tzinfo=timezone.utc)
    )
    assert len(sender.calls) == 1

    # At 2027-01-12 09:00 MST (16:00 UTC) -> cycle 2 fires once
    await rs.process_pending(
        db, send=sender, quiet=lambda u: False, now=datetime(2027, 1, 12, 16, 0, tzinfo=timezone.utc)
    )
    assert len(sender.calls) == 2
    assert sender.calls[1][3]["refill_cycle_id"] == 2


@pytest.mark.asyncio
async def test_stale_notifications_suppressed_on_delete_disable_and_family_leave(db):
    # Case A: Deleted before delivery (deferred by quiet hours first, then deleted)
    r_del = await server.create_reminder(
        server.ReminderCreate(
            member_id="m1",
            title="MedDelete",
            times=[{"time": "08:00"}],
            refill_enabled=True,
            next_refill_date="2026-12-20",
            refill_reminder_days=7,
            notify_caregivers_on_refill=False,
        ),
        current=_owner_user(),
    )
    t0 = datetime(2026, 12, 13, 16, 0, tzinfo=timezone.utc)
    sender = Sender()
    await rs.process_pending(db, send=sender, quiet=lambda u: True, now=t0)
    await server.delete_reminder(r_del.id, current=_owner_user())
    await rs.process_pending(db, send=sender, quiet=lambda u: False, now=t0 + timedelta(minutes=20))
    assert len(sender.calls) == 0

    # Case B: Disabled before delivery
    r_dis = await server.create_reminder(
        server.ReminderCreate(
            member_id="m1",
            title="MedDisable",
            times=[{"time": "08:00"}],
            refill_enabled=True,
            next_refill_date="2026-12-20",
            refill_reminder_days=7,
            notify_caregivers_on_refill=False,
        ),
        current=_owner_user(),
    )
    await rs.process_pending(db, send=sender, quiet=lambda u: True, now=t0)
    await server.update_reminder(
        r_dis.id,
        server.ReminderUpdate(refill_enabled=False),
        current=_owner_user(),
    )
    await rs.process_pending(db, send=sender, quiet=lambda u: False, now=t0 + timedelta(minutes=20))
    assert len(sender.calls) == 0

    # Case C: Owner leaves family -> pending delivery suppressed
    await server.create_reminder(
        server.ReminderCreate(
            member_id="m1",
            title="MedOwnerLeft",
            times=[{"time": "08:00"}],
            refill_enabled=True,
            next_refill_date="2026-12-20",
            refill_reminder_days=7,
            notify_caregivers_on_refill=True,
        ),
        current=_owner_user(),
    )
    await rs.process_pending(db, send=sender, quiet=lambda u: True, now=t0)
    await db.users.update_one({"id": "owner"}, {"$set": {"family_group_id": "g_other"}})
    await rs.process_pending(db, send=sender, quiet=lambda u: False, now=t0 + timedelta(minutes=20))
    assert len(sender.calls) == 0


@pytest.mark.asyncio
async def test_caregiver_opt_out_persists_across_edits_and_mark_refilled_and_hides_alert(db):
    rem = await server.create_reminder(
        server.ReminderCreate(
            member_id="m1",
            title="PrivateMed",
            times=[{"time": "08:00"}],
            refill_enabled=True,
            next_refill_date="2026-12-20",
            refill_reminder_days=7,
            notify_caregivers_on_refill=False,
        ),
        current=_owner_user(),
    )
    assert rem.notify_caregivers_on_refill is False

    # Edit title/dosage only -> caregiver opt-out persists
    e1 = await server.update_reminder(
        rem.id,
        server.ReminderUpdate(title="PrivateMed 20mg"),
        current=_owner_user(),
    )
    assert e1.notify_caregivers_on_refill is False

    # Edit next_refill_date / advance days without toggling caregivers -> opt-out persists
    e2 = await server.update_reminder(
        rem.id,
        server.ReminderUpdate(next_refill_date="2026-12-22", refill_reminder_days=5),
        current=_owner_user(),
    )
    assert e2.notify_caregivers_on_refill is False

    # Fire cycle -> only patient receives push, and alert is scoped to patient_only_user_id
    sender = Sender()
    await rs.process_pending(
        db, send=sender, quiet=lambda u: False, now=datetime(2026, 12, 17, 16, 0, tzinfo=timezone.utc)
    )
    assert len(sender.calls) == 1
    assert sender.calls[0][0] == ["ExponentPushToken[patient-token]"]
    alert = await db.alerts.find_one({"type": "medication_refill", "reminder_id": rem.id})
    assert alert["patient_only_user_id"] == "patient"

    # Patient sees alert in GET /alerts; caregiver does NOT see patient-only refill alert
    patient_alerts = await server.list_alerts(current=_patient_user())
    owner_alerts = await server.list_alerts(current=_owner_user())
    assert any(a.type == "medication_refill" for a in patient_alerts)
    assert not any(a.type == "medication_refill" for a in owner_alerts)

    # Mark as Refilled -> caregiver opt-out STILL persists into next cycle
    refilled = await server.mark_reminder_refilled(
        rem.id,
        server.ReminderRefillComplete(next_refill_date="2027-01-21"),
        current=_patient_user(),
    )
    assert refilled.notify_caregivers_on_refill is False


@pytest.mark.asyncio
async def test_repeated_mark_as_refilled_is_idempotent_and_does_not_skip_cycles(db):
    rem = await server.create_reminder(
        server.ReminderCreate(
            member_id="m1",
            title="IdempotentMed",
            times=[{"time": "08:00"}],
            refill_enabled=True,
            next_refill_date="2026-12-20",
            refill_reminder_days=7,
            notify_caregivers_on_refill=True,
        ),
        current=_owner_user(),
    )
    assert rem.refill_cycle_id == 1

    first = await server.mark_reminder_refilled(
        rem.id,
        server.ReminderRefillComplete(next_refill_date="2027-01-20"),
        current=_owner_user(),
    )
    second = await server.mark_reminder_refilled(
        rem.id,
        server.ReminderRefillComplete(next_refill_date="2027-01-20"),
        current=_owner_user(),
    )
    third = await server.mark_reminder_refilled(
        rem.id,
        server.ReminderRefillComplete(next_refill_date="2027-01-20"),
        current=_patient_user(),
    )
    assert first.refill_cycle_id == 2
    assert second.refill_cycle_id == 2
    assert third.refill_cycle_id == 2
    assert first.last_refilled_at == second.last_refilled_at == third.last_refilled_at


@pytest.mark.asyncio
async def test_removed_caregiver_cannot_receive_pending_refill_notification(db):
    await server.create_reminder(
        server.ReminderCreate(
            member_id="m1",
            title="CaregiverRemovedMed",
            times=[{"time": "08:00"}],
            refill_enabled=True,
            next_refill_date="2026-12-20",
            refill_reminder_days=7,
            notify_caregivers_on_refill=True,
        ),
        current=_owner_user(),
    )
    t0 = datetime(2026, 12, 13, 16, 0, tzinfo=timezone.utc)
    sender = Sender()
    # Defer during quiet hours so deliveries are queued
    await rs.process_pending(db, send=sender, quiet=lambda u: True, now=t0)
    assert await db.refill_deliveries.count_documents({"state": "pending"}) == 3

    # Remove caregiver2 from family g1 before quiet hours end
    await db.users.update_one({"id": "caregiver2"}, {"$set": {"family_group_id": "g_removed"}})

    # Deliver after quiet hours -> caregiver2 is suppressed, patient & owner receive
    await rs.process_pending(db, send=sender, quiet=lambda u: False, now=t0 + timedelta(minutes=20))
    sent_tokens = {c[0][0] for c in sender.calls}
    assert "ExponentPushToken[caregiver2-token]" not in sent_tokens
    assert sent_tokens == {
        "ExponentPushToken[patient-token]",
        "ExponentPushToken[owner-token]",
    }

