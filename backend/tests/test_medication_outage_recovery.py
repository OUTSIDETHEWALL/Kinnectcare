"""Offline API integration checks for the Build 83 manual-miss correction.

Real FastAPI routes/helpers; isolated collections and family-fence unit seams.
No live MongoDB, push provider, production credentials, or network requests.
"""
import asyncio
from datetime import datetime, timezone

import httpx
import pytest

from test_medication_occurrence_reliability import (
    DB, server, med_scheduler, isolate_family_persistence,
)


def run(scenario):
    with asyncio.Runner(loop_factory=asyncio.new_event_loop) as runner:
        runner.run(scenario())


@pytest.fixture
def setup(monkeypatch):
    db = DB()
    db.users.rows.append({"id": "owner", "timezone": "UTC"})
    db.members.rows.append({
        "id": "m1", "family_group_id": "g1", "user_id": "senior", "name": "Synthetic",
    })
    db.reminders.rows.append({
        "id": "r1", "owner_id": "owner", "family_group_id": "g1",
        "member_id": "m1", "member_name": "Synthetic", "category": "medication",
        "title": "Synthetic", "times": [{"time": "14:00"}, {"time": "20:00"}],
        "time": "14:00", "status": "pending", "taken": False,
    })
    now = datetime(2026, 9, 12, 14, 16, tzinfo=timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(server, "db", db)
    monkeypatch.setattr(server, "datetime", Clock)
    monkeypatch.setattr(server, "_med_scheduler_ready", True)
    pushes = []

    async def push(*args, **kwargs):
        pushes.append((args, kwargs))
        return 1

    monkeypatch.setattr(server, "push_to_family_group", push)
    user = {"id": "senior", "family_group_id": "g1", "timezone": "UTC"}
    return db, user, pushes


def test_old_build_status_only_miss_concurrent_retry_clear_and_next_dose(setup):
    db, user, pushes = setup

    async def scenario():
        body = server.ReminderMark(status="missed")
        await asyncio.gather(*(server.mark_reminder("r1", body, user) for _ in range(3)))
        occurrence = med_scheduler.build_occurrence_id("r1", "m1", "14:00", "2026-09-12")
        assert len(db.medication_logs.rows) == 1
        assert db.medication_logs.rows[0]["occurrence_id"] == occurrence
        assert len(db.alerts.rows) == len(pushes) == 1
        payload = pushes[0][0][3]
        assert payload["subtype"] == "family_alert"
        assert payload["alert_id"] == db.alerts.rows[0]["id"]
        assert payload["occurrence_id"] == occurrence
        await server.acknowledge_alert(db.alerts.rows[0]["id"], user)
        await server.clear_all_alerts(user)
        assert db.alerts.rows == []
        await server.mark_reminder("r1", body, user)
        # Durable delivery evidence, not the cleared alert, owns deduplication.
        assert len(pushes) == len(db.medication_logs.rows) == 1
        assert db.alerts.rows == []
        with pytest.raises(server.HTTPException) as error:
            await server.mark_reminder("r1", server.ReminderMark(status="taken"), user)
        assert error.value.status_code == 409
        # A genuinely different scheduled occurrence must not be suppressed.
        await server.mark_reminder("r1", server.ReminderMark(
            status="missed", member_id="m1", slot_time="20:00", local_date="2026-09-12",
        ), user)
        assert len(pushes) == len(db.medication_logs.rows) == 2

    run(scenario)


def test_taken_cannot_be_overwritten_by_legacy_miss(setup):
    db, user, pushes = setup

    async def scenario():
        await server.mark_reminder("r1", server.ReminderMark(status="taken"), user)
        before = [dict(r) for r in db.medication_logs.rows]
        with pytest.raises(server.HTTPException) as error:
            await server.mark_reminder("r1", server.ReminderMark(status="missed"), user)
        assert error.value.status_code == 409
        assert db.medication_logs.rows == before
        assert db.reminders.rows[0]["status"] == "taken"
        assert not pushes

    run(scenario)


def test_permission_and_unscheduled_failure_are_nonmutating(setup):
    db, user, pushes = setup

    async def scenario():
        with pytest.raises(server.HTTPException) as error:
            await server.mark_reminder("r1", server.ReminderMark(status="missed"),
                                       {**user, "id": "caregiver"})
        assert error.value.status_code == 403
        db.reminders.rows[0].update(times=[], time="")
        with pytest.raises(server.HTTPException) as error:
            await server.mark_reminder("r1", server.ReminderMark(status="missed"), user)
        assert error.value.status_code == 409
        assert not db.medication_logs.rows and not db.alerts.rows and not pushes

    run(scenario)


def test_read_view_freezes_owner_timezone_occurrence_without_writing(setup):
    db, user, _ = setup

    async def scenario():
        view = await server._reminder_action_view(db.reminders.rows[0], user)
        assert view.action_occurrence["slot_time"] == "14:00"
        assert view.action_occurrence["local_date"] == "2026-09-12"
        assert "action_occurrence" not in db.reminders.rows[0]
        assert not db.medication_logs.rows

    run(scenario)


def test_http_response_loss_retry_and_readiness_recovery(setup, monkeypatch):
    db, user, pushes = setup

    class LoseCommittedResponse(httpx.ASGITransport):
        lost = False

        async def handle_async_request(self, request):
            response = await super().handle_async_request(request)
            if request.url.path.endswith("/mark") and response.status_code == 200 and not self.lost:
                self.lost = True
                raise httpx.ReadError("Simulated connection loss after commit")
            return response

    async def scenario():
        server.app.dependency_overrides[server.get_current_user] = lambda: user
        try:
            async with httpx.AsyncClient(
                transport=LoseCommittedResponse(app=server.app), base_url="http://isolated"
            ) as client:
                monkeypatch.setattr(server, "_med_scheduler_ready", False)
                response = await client.post("/api/reminders/r1/mark", json={"status": "missed"})
                assert response.status_code == 503
                assert not db.medication_logs.rows and not pushes
                monkeypatch.setattr(server, "_med_scheduler_ready", True)
                with pytest.raises(httpx.ReadError):
                    await client.post("/api/reminders/r1/mark", json={"status": "missed"})
                response = await client.post("/api/reminders/r1/mark", json={"status": "missed"})
                assert response.status_code == 200
                assert len(db.medication_logs.rows) == len(db.alerts.rows) == len(pushes) == 1
        finally:
            server.app.dependency_overrides.pop(server.get_current_user, None)

    run(scenario)
