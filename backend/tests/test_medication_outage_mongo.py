"""Real transactions/indexes and HTTP routes on an owned loopback replica."""
import asyncio
import uuid
from datetime import datetime, timezone

import httpx
import pytest
import pytest_asyncio
from motor.motor_asyncio import AsyncIOMotorClient

from test_email_links_mongo_integration import local_replica, pytestmark
from test_medication_occurrence_reliability import server, med_scheduler


@pytest_asyncio.fixture
async def isolated(local_replica, monkeypatch):
    assert local_replica.startswith("mongodb://127.0.0.1:")
    client = AsyncIOMotorClient(local_replica, tz_aware=True)
    db = client["disposable_medication_outage_" + uuid.uuid4().hex]
    user = {"id": "senior", "family_group_id": "g1", "timezone": "UTC"}
    try:
        await db.family_groups.insert_one({"id": "g1", "owner_user_id": "owner"})
        await db.users.insert_many([
            {**user, "family_group_role": "member"},
            {"id": "owner", "family_group_id": "g1", "timezone": "UTC"},
        ])
        await db.members.insert_one({
            "id": "m1", "family_group_id": "g1", "owner_id": "owner",
            "user_id": "senior", "name": "Synthetic",
        })
        await db.reminders.insert_one({
            "id": "r1", "owner_id": "owner", "family_group_id": "g1",
            "member_id": "m1", "member_name": "Synthetic", "category": "medication",
            "title": "Synthetic", "times": [{"time": "14:00"}], "status": "pending",
        })
        await med_scheduler.ensure_indexes(db)
        monkeypatch.setattr(server, "db", db)
        monkeypatch.setattr(server, "_med_scheduler_ready", True)
        pushes = []

        async def push(*args, **kwargs):
            pushes.append(args)
            await asyncio.sleep(0.02)
            return {"outcome": "accepted", "accepted_ticket_ids": ["synthetic-only"]}

        monkeypatch.setattr(server, "push_to_family_group", push)
        server.app.dependency_overrides[server.get_current_user] = lambda: user
        yield db, user, pushes
    finally:
        server.app.dependency_overrides.pop(server.get_current_user, None)
        await client.drop_database(db.name)
        client.close()


@pytest.mark.asyncio
async def test_concurrent_http_misses_clear_retry_and_other_family_isolation(isolated):
    db, user, pushes = isolated
    await db.alerts.insert_many([
        {"id": "active-sos", "family_group_id": "g1", "owner_id": "owner",
         "member_id": "m1", "type": "sos", "resolved": False},
        {"id": "other", "family_group_id": "g2", "owner_id": "other", "type": "medication"},
    ])
    body = {"status": "missed", "member_id": "m1", "slot_time": "14:00",
            "local_date": "2026-11-30"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=server.app), base_url="http://isolated"
    ) as api:
        responses = await asyncio.gather(*(
            api.post("/api/reminders/r1/mark", json=body) for _ in range(3)
        ))
        assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
        assert await db.medication_logs.count_documents({}) == 1
        assert await db.alerts.count_documents({"type": "medication_escalation"}) == 1
        assert len(pushes) == 1
        assert pushes[0][3]["subtype"] == "family_alert"
        # Retrying the committed request models a lost response / reconnect.
        assert (await api.post("/api/reminders/r1/mark", json=body)).status_code == 200
        assert (await api.delete("/api/alerts")).status_code == 200
        assert (await api.post("/api/reminders/r1/mark", json=body)).status_code == 200
        async def unexpected_push(*args, **kwargs):
            pytest.fail("A cleared, already-delivered dose was sent again")
        await med_scheduler.process_pending_notifications(
            db, now_utc=datetime(2026, 11, 30, 14, 16, tzinfo=timezone.utc),
            push_to_user=unexpected_push, push_to_family_group=unexpected_push,
        )
        assert await db.alerts.count_documents({"type": "medication_escalation"}) == 0
        assert await db.medication_logs.count_documents({}) == len(pushes) == 1
        assert await db.alerts.find_one({"id": "active-sos", "resolved": False})
        assert await db.alerts.find_one({"id": "other"})
        # A caregiver must still be unable to assert a member's dose state.
        user["id"] = "owner"
        assert (await api.post("/api/reminders/r1/mark", json=body)).status_code == 403
        assert await db.medication_logs.count_documents({}) == 1
