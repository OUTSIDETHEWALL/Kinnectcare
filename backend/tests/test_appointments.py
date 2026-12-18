"""Comprehensive unit & API tests for Kinnship Appointment Reminders MVP."""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError

import appointment_routes
import appointment_scheduler as sched
import family_write_fence as fw


# ---------------------------------------------------------------------------
# Minimal in-memory async Mongo collection/DB double (no external Mongo needed)
# ---------------------------------------------------------------------------
def _match(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    for key, expected in query.items():
        if key == "$or":
            if not any(_match(doc, sub) for sub in expected):
                return False
            continue
        actual = doc.get(key)
        if isinstance(expected, dict):
            for op, val in expected.items():
                if op == "$in":
                    if actual not in val:
                        return False
                elif op == "$ne":
                    if actual == val:
                        return False
                elif op == "$lt":
                    if actual is None or not (actual < val):
                        return False
                elif op == "$lte":
                    if actual is None or not (actual <= val):
                        return False
                elif op == "$gte":
                    if actual is None or not (actual >= val):
                        return False
                else:
                    raise AssertionError(f"Unsupported operator {op}")
        else:
            if actual != expected:
                return False
    return True


class _FakeCursor:
    def __init__(self, rows: List[Dict[str, Any]]):
        self._rows = list(rows)

    def sort(self, field: str, direction: int):
        self._rows.sort(key=lambda d: d.get(field), reverse=(direction < 0))
        return self

    def limit(self, n: int):
        self._rows = self._rows[:n]
        return self

    def __aiter__(self):
        self._iter = iter(self._rows)
        return self

    async def __anext__(self):
        try:
            return dict(next(self._iter))
        except StopIteration:
            raise StopAsyncIteration


class _FakeCollection:
    def __init__(self, unique_fields: tuple[tuple[str, ...], ...] = ()):
        self.rows: List[Dict[str, Any]] = []
        self.unique_fields = unique_fields

    async def create_index(self, *_args, **_kwargs):
        return "ok"

    def _check_unique(self, doc: Dict[str, Any]):
        for cols in self.unique_fields:
            key = tuple(doc.get(c) for c in cols)
            for existing in self.rows:
                if tuple(existing.get(c) for c in cols) == key:
                    raise DuplicateKeyError(f"Duplicate key on {cols}: {key}")

    async def insert_one(self, doc: Dict[str, Any]):
        self._check_unique(doc)
        self.rows.append(dict(doc))

    async def insert_many(self, docs: List[Dict[str, Any]]):
        for d in docs:
            await self.insert_one(d)

    async def find_one(self, query: Dict[str, Any], _proj=None):
        for d in self.rows:
            if _match(d, query):
                return dict(d)
        return None

    def find(self, query: Dict[str, Any], _proj=None):
        return _FakeCursor([d for d in self.rows if _match(d, query)])

    async def update_one(self, query: Dict[str, Any], update: Dict[str, Any]):
        for d in self.rows:
            if _match(d, query):
                if "$set" in update:
                    d.update(update["$set"])
                if "$inc" in update:
                    for k, v in update["$inc"].items():
                        d[k] = (d.get(k) or 0) + v
                return type("Res", (), {"modified_count": 1})()
        return type("Res", (), {"modified_count": 0})()

    async def update_many(self, query: Dict[str, Any], update: Dict[str, Any]):
        cnt = 0
        for d in self.rows:
            if _match(d, query):
                if "$set" in update:
                    d.update(update["$set"])
                cnt += 1
        return type("Res", (), {"modified_count": cnt})()

    async def find_one_and_update(self, query: Dict[str, Any], update: Dict[str, Any]):
        for d in self.rows:
            if _match(d, query):
                before = dict(d)
                if "$set" in update:
                    d.update(update["$set"])
                if "$inc" in update:
                    for k, v in update["$inc"].items():
                        d[k] = (d.get(k) or 0) + v
                return before
        return None

    async def delete_one(self, query: Dict[str, Any]):
        for i, d in enumerate(self.rows):
            if _match(d, query):
                self.rows.pop(i)
                return type("Res", (), {"deleted_count": 1})()
        return type("Res", (), {"deleted_count": 0})()

    async def delete_many(self, query: Dict[str, Any]):
        kept = [d for d in self.rows if not _match(d, query)]
        removed = len(self.rows) - len(kept)
        self.rows = kept
        return type("Res", (), {"deleted_count": removed})()


class _FakeDB:
    def __init__(self):
        self.users = _FakeCollection((("id",),))
        self.family_groups = _FakeCollection((("id",),))
        self.members = _FakeCollection((("id",),))
        self.appointments = _FakeCollection((("id",),))
        self.appointment_reminders = _FakeCollection((("appointment_id", "revision", "advance_minutes"),))
        self.appointment_deliveries = _FakeCollection((("delivery_key",),))


@pytest.fixture
def fake_db(monkeypatch):
    db = _FakeDB()

    async def _fake_fw_run(_db, _gids, fn, **_kwargs):
        return await fn(db)

    monkeypatch.setattr(fw, "run", _fake_fw_run)

    # Seed family with owner (caregiver), senior member, and a second non-owner member
    db.family_groups.rows.append({"id": "fam-1", "owner_user_id": "owner-1", "name": "Test Family"})
    db.users.rows.extend([
        {"id": "owner-1", "family_group_id": "fam-1", "timezone": "America/Phoenix", "expo_push_tokens": ["ExponentPushToken[owner]"], "push_notifications_enabled": True},
        {"id": "senior-1", "family_group_id": "fam-1", "timezone": "America/Phoenix", "expo_push_tokens": ["ExponentPushToken[senior]"], "push_notifications_enabled": True},
        {"id": "sibling-1", "family_group_id": "fam-1", "timezone": "America/Phoenix", "expo_push_tokens": ["ExponentPushToken[sibling]"], "push_notifications_enabled": True},
    ])
    db.members.rows.extend([
        {"id": "mem-owner", "family_group_id": "fam-1", "user_id": "owner-1", "name": "Charles", "timezone": "America/Phoenix"},
        {"id": "mem-senior", "family_group_id": "fam-1", "user_id": "senior-1", "name": "Mom", "timezone": "America/Phoenix"},
        {"id": "mem-sibling", "family_group_id": "fam-1", "user_id": "sibling-1", "name": "Eric", "timezone": "America/Phoenix"},
    ])
    return db


def _make_client(db, actor_id: str) -> TestClient:
    app = FastAPI()
    actor = next(u for u in db.users.rows if u["id"] == actor_id)

    async def _get_current_user():
        return actor

    app.include_router(appointment_routes.build_router(db, _get_current_user), prefix="/api")
    return TestClient(app)


# ---------------------------------------------------------------------------
# 1. DST & Timezone Resolution Tests
# ---------------------------------------------------------------------------
def test_dst_nonexistent_spring_forward_time_rejected():
    # 2026-03-08 02:30 does not exist in America/New_York (spring forward)
    with pytest.raises(HTTPException) as exc:
        sched.resolve_local_appointment_time("2026-03-08", "02:30", "America/New_York")
    assert exc.value.status_code == 422
    assert "daylight saving" in exc.value.detail.lower()


def test_dst_ambiguous_fall_back_time_uses_fold_zero():
    # 2026-11-01 01:30 occurs twice in America/New_York; fold=0 is EDT (UTC-4 -> 05:30 UTC)
    utc_dt, tz_key = sched.resolve_local_appointment_time("2026-11-01", "01:30", "America/New_York")
    assert tz_key == "America/New_York"
    assert utc_dt == datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# 2. Default Advance Reminders & Escalation Compatibility Validation
# ---------------------------------------------------------------------------
def test_default_advance_reminders_exclude_already_passed():
    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    # Appointment starts in 2 hours -> 24h (1440m) is in the past; 1h (60m) remains
    starts = now + timedelta(hours=2)
    active = sched.normalize_advance_minutes(None, starts, now)
    assert active == [60]

    # Appointment starts in 45 minutes -> both default 24h and 1h are in the past -> []
    starts_soon = now + timedelta(minutes=45)
    assert sched.normalize_advance_minutes(None, starts_soon, now) == []


def test_escalation_validation_rejects_incompatible_delay():
    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    starts = now + timedelta(hours=3)
    # 15m advance reminder with 15m escalation delay cannot fire before start
    with pytest.raises(HTTPException) as exc:
        sched.validate_escalation_config(
            notify_caregivers=True,
            escalate_if_unacked=True,
            escalation_delay_minutes=15,
            active_advance_minutes=[15],
            starts_at_utc=starts,
        )
    assert exc.value.status_code == 422

    # Disabled caregiver notifications + escalation -> 422
    with pytest.raises(HTTPException) as exc2:
        sched.validate_escalation_config(
            notify_caregivers=False,
            escalate_if_unacked=True,
            escalation_delay_minutes=15,
            active_advance_minutes=[60],
            starts_at_utc=starts,
        )
    assert exc2.value.status_code == 422

    # Valid: 60m reminder + 15m delay -> designated 60m
    delay, designated = sched.validate_escalation_config(
        notify_caregivers=True,
        escalate_if_unacked=True,
        escalation_delay_minutes=15,
        active_advance_minutes=[1440, 60],
        starts_at_utc=starts,
    )
    assert delay == 15
    assert designated == 60


# ---------------------------------------------------------------------------
# 3. Privacy-Safe Copy & Quiet-Hours Rules
# ---------------------------------------------------------------------------
def test_push_copy_is_privacy_safe_and_never_says_missed_appointment():
    for kind in ("member_reminder", "caregiver_reminder", "caregiver_escalation"):
        title, body = sched.format_push_copy(kind=kind, member_name="Mom", advance_minutes=60)
        combined = f"{title} {body}".lower()
        assert "missed appointment" not in combined
        assert "oncology" not in combined
        assert "dr." not in combined
    t_rem, _ = sched.format_push_copy(kind="caregiver_reminder", member_name="Mom", advance_minutes=60)
    t_esc, _ = sched.format_push_copy(kind="caregiver_escalation", member_name="Mom", advance_minutes=60)
    assert t_rem != t_esc


def test_quiet_hours_never_defers_short_lead_reminders():
    now = datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc)
    always_quiet = lambda _u: True
    # 1h reminder -> never deferred
    assert sched._should_defer_for_quiet_hours(
        quiet_fn=always_quiet, recipient={}, advance_minutes=60,
        starts_at_utc=now + timedelta(hours=1), now=now,
    ) is False
    # 24h reminder with plenty of time -> deferred
    assert sched._should_defer_for_quiet_hours(
        quiet_fn=always_quiet, recipient={}, advance_minutes=1440,
        starts_at_utc=now + timedelta(hours=24), now=now,
    ) is True
    # 24h reminder that is now within 2h of start -> never deferred
    assert sched._should_defer_for_quiet_hours(
        quiet_fn=always_quiet, recipient={}, advance_minutes=1440,
        starts_at_utc=now + timedelta(hours=1, minutes=30), now=now,
    ) is False


# ---------------------------------------------------------------------------
# 4. API Authorization, CRUD, Acknowledgment, Completion, Reschedule & Summary
# ---------------------------------------------------------------------------
def test_api_full_lifecycle_and_authorization(fake_db):
    owner_client = _make_client(fake_db, "owner-1")
    senior_client = _make_client(fake_db, "senior-1")
    sibling_client = _make_client(fake_db, "sibling-1")

    future_day = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d")

    # Caregiver owner creates appointment for Mom with defaults (24h + 1h)
    res = owner_client.post(
        "/api/members/mem-senior/appointments",
        json={
            "title": "Cardiology Follow-Up",
            "local_date": future_day,
            "local_time": "14:30",
            "timezone": "America/Phoenix",
            "provider_name": "Dr. Patel",
            "location_address": "123 Medical Center Dr, Phoenix, AZ",
            "notes": "Bring medication list",
            "notify_caregivers": True,
            "escalate_if_unacked": True,
            "escalation_delay_minutes": 15,
        },
    )
    assert res.status_code == 201, res.text
    appt = res.json()
    appt_id = appt["id"]
    assert appt["status"] == "scheduled"
    assert appt["revision"] == 1
    assert len(appt["reminders"]) >= 1

    # Unauthorized non-owner sibling cannot view or modify Mom's appointments
    assert sibling_client.get("/api/members/mem-senior/appointments").status_code == 403
    assert sibling_client.post(f"/api/appointments/{appt_id}/cancel").status_code == 403

    # Upcoming 48h summary: owner & senior see Mom's appointment; sibling does NOT
    assert "mem-senior" in owner_client.get("/api/appointments/upcoming-summary").json()["by_member"]
    assert "mem-senior" in senior_client.get("/api/appointments/upcoming-summary").json()["by_member"]
    assert "mem-senior" not in sibling_client.get("/api/appointments/upcoming-summary").json()["by_member"]

    # Senior acknowledges reminder -> appointment stays scheduled (NEVER auto-completed!)
    rem_id = appt["reminders"][0]["id"]
    ack_res = senior_client.post(f"/api/appointments/{appt_id}/acknowledge", json={"reminder_id": rem_id})
    assert ack_res.status_code == 200
    acked = ack_res.json()
    assert acked["status"] == "scheduled"
    assert any(r["id"] == rem_id and r["acknowledged_at"] is not None for r in acked["reminders"])

    # Owner reschedules -> revision bumps to 2, old reminders suppressed
    later_day = (datetime.now(timezone.utc) + timedelta(days=3)).strftime("%Y-%m-%d")
    patch_res = owner_client.patch(
        f"/api/appointments/{appt_id}",
        json={"local_date": later_day, "local_time": "10:00", "advance_minutes": [1440, 60]},
    )
    assert patch_res.status_code == 200
    patched = patch_res.json()
    assert patched["revision"] == 2
    old_rems = [r for r in fake_db.appointment_reminders.rows if r["appointment_id"] == appt_id and r["revision"] == 1]
    assert all(r["status"] in ("suppressed", "acknowledged") for r in old_rems)

    # Explicit Mark Completed -> moves to history, suppresses pending reminders
    comp_res = owner_client.post(f"/api/appointments/{appt_id}/complete")
    assert comp_res.status_code == 200
    assert comp_res.json()["status"] == "completed"
    listed = owner_client.get("/api/members/mem-senior/appointments").json()
    assert listed["upcoming"] == []
    assert len(listed["history"]) == 1
    assert listed["history"][0]["status"] == "completed"


# ---------------------------------------------------------------------------
# 5. End-to-End Scheduler Tick: Reminders, Deduplication, Escalation & Expiry
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_scheduler_enqueues_deduplicates_escalates_and_respects_ack(fake_db):
    sent_batches: List[List[Dict[str, Any]]] = []

    async def fake_send(messages):
        sent_batches.append(messages)

    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    starts = now + timedelta(hours=1)
    appt_id = "appt-1"
    fake_db.appointments.rows.append({
        "id": appt_id,
        "family_group_id": "fam-1",
        "member_id": "mem-senior",
        "title": "Secret Oncology Visit",
        "starts_at_utc": starts,
        "timezone": "America/Phoenix",
        "local_date": "2026-12-20",
        "local_time": "06:00",
        "provider_name": "Dr. Secret",
        "location_address": "999 Private St",
        "notes": "Sensitive clinical notes",
        "advance_minutes": [60],
        "notify_caregivers": True,
        "escalate_if_unacked": True,
        "escalation_delay_minutes": 15,
        "status": "scheduled",
        "revision": 1,
    })
    rem_rows = sched.build_reminder_rows(
        appointment_id=appt_id,
        family_group_id="fam-1",
        member_id="mem-senior",
        revision=1,
        starts_at_utc=starts,
        active_advance_minutes=[60],
        designated_escalation_advance=60,
        escalation_delay_minutes=15,
        now=now - timedelta(hours=1),
    )
    fake_db.appointment_reminders.rows.extend(rem_rows)

    worker = sched.AppointmentScheduler(fake_db, send=fake_send)

    # Tick 1 at T-60m: fires member + authorized caregiver owner reminders once (never unauthorized sibling)
    r1 = await worker.tick(now=now)
    assert r1["enqueued_reminders"] == 2  # senior + owner only
    assert r1["sent"] == 2
    sent_tokens = {m["to"] for batch in sent_batches for m in batch}
    assert "ExponentPushToken[sibling]" not in sent_tokens

    # Verify zero sensitive details leaked in any push payload
    for batch in sent_batches:
        for msg in batch:
            blob = f"{msg['title']} {msg['body']} {msg['data']}".lower()
            assert "oncology" not in blob
            assert "dr. secret" not in blob
            assert "999 private" not in blob
            assert "sensitive" not in blob
            assert msg["channelId"] == "appointments"

    # Tick 2 at T-55m (duplicate guard): zero new deliveries
    r2 = await worker.tick(now=now + timedelta(minutes=5))
    assert r2["sent"] == 0

    # Tick 3 at T-45m (escalation due, still unacked): fires escalation once to authorized owner only
    r3 = await worker.tick(now=now + timedelta(minutes=16))
    assert r3["enqueued_escalations"] == 1  # owner only (not senior or unauthorized sibling)
    assert r3["sent"] == 1

    # Tick 4 at T-40m: escalation never fires a second time
    r4 = await worker.tick(now=now + timedelta(minutes=20))
    assert r4["enqueued_escalations"] == 0
    assert r4["sent"] == 0


@pytest.mark.asyncio
async def test_scheduler_suppresses_stale_deliveries_past_start(fake_db):
    sent = AsyncMock()
    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    starts = now - timedelta(minutes=5)  # already started
    fake_db.appointments.rows.append({
        "id": "appt-expired",
        "family_group_id": "fam-1",
        "member_id": "mem-senior",
        "title": "Past Visit",
        "starts_at_utc": starts,
        "timezone": "America/Phoenix",
        "local_date": "2026-12-20",
        "local_time": "04:55",
        "advance_minutes": [60],
        "notify_caregivers": True,
        "escalate_if_unacked": False,
        "status": "scheduled",
        "revision": 1,
    })
    fake_db.appointment_reminders.rows.append({
        "id": "rem-expired",
        "appointment_id": "appt-expired",
        "family_group_id": "fam-1",
        "member_id": "mem-senior",
        "revision": 1,
        "advance_minutes": 60,
        "fire_at_utc": starts - timedelta(hours=1),
        "status": "pending",
        "is_escalation_target": False,
        "escalation_at_utc": None,
        "escalated_at": None,
        "acknowledged_at": None,
    })

    worker = sched.AppointmentScheduler(fake_db, send=sent)
    res = await worker.tick(now=now)
    assert res["sent"] == 0
    sent.assert_not_called()
    assert fake_db.appointment_reminders.rows[0]["status"] == "suppressed"
