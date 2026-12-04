"""Emergency refresh admission, disposable loopback Mongo only."""
import asyncio
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

from fastapi import HTTPException
import httpx
import jwt
import pytest
import pytest_asyncio

from test_sos_location_snapshot import incident, scenario, local_replica, pytestmark
from test_location_consent_write_race import server
import sos_location_snapshot as snapshots


@pytest_asyncio.fixture
async def refresh(incident, monkeypatch):
    db, captured = incident
    await db.users.update_one({"id": "invitee"}, {"$set": {
        "location_sharing_enabled": True,
        "push_tokens": ["ExponentPushToken[synthetic-emergency-subject]"],
    }})
    sender = AsyncMock(return_value={
        "valid_token_count": 1, "attempted_token_count": 1, "http_status": 200,
        "transport_status": "response_received", "tickets": [],
    })
    monkeypatch.setattr(server, "send_expo_push_with_tickets", sender)
    server._REFRESH_PUSH_THROTTLE.clear()
    server._REFRESH_TRACE_LOG.clear()
    actor = await db.users.find_one({"id": "invitee"})
    yield db, actor, sender
    server._REFRESH_PUSH_THROTTLE.clear()
    server._REFRESH_TRACE_LOG.clear()


async def emergency(actor, **kwargs):
    return await server.request_location_refresh(
        "self", actor, sos_alert_id=kwargs.get("alert_id", "emergency"),
    )


@pytest.mark.asyncio
async def test_sos_subject_refresh_bypasses_recent_normal_refresh_without_resetting_it(refresh):
    db, actor, sender = refresh
    ordinary = time.time()
    server._REFRESH_PUSH_THROTTLE["self"] = ordinary
    result = await emergency(actor)
    assert result["sent_to"] == 1
    assert server._REFRESH_PUSH_THROTTLE["self"] == ordinary
    sender.assert_awaited_once()
    assert sender.await_args.kwargs["tokens"] == [
        "ExponentPushToken[synthetic-emergency-subject]",
    ]
    assert (await emergency(actor))["skipped"] == "emergency_throttled"
    assert (await server.request_location_refresh("self", actor))["skipped"] == "throttled"
    server._REFRESH_PUSH_THROTTLE.clear()  # A new process must still respect the durable gate.
    assert (await emergency(actor))["skipped"] == "emergency_throttled"
    sender.assert_awaited_once()


@pytest.mark.asyncio
async def test_concurrent_caregiver_refreshes_share_one_emergency_reservation(refresh):
    db, actor, sender = refresh
    caregiver = {"id": "caregiver", "family_group_id": "solo"}
    await db.users.insert_one(caregiver.copy())
    results = await asyncio.gather(*(emergency(a) for a in [actor, caregiver, actor, caregiver]))
    assert sum(r.get("sent_to") == 1 for r in results) == 1
    assert sum(r.get("skipped") == "emergency_throttled" for r in results) == 3
    sender.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    "resolved", "missing", "foreign_alert", "wrong_subject", "ordinary_alert",
    "consent_off", "account_off", "member_moved", "actor_moved",
])
async def test_ineligible_emergencies_cannot_gain_priority_or_send(refresh, change):
    db, actor, sender = refresh
    if change == "resolved":
        await db.alerts.update_one({"id": "emergency"}, {"$set": {"resolved": True}})
    elif change == "missing":
        await db.alerts.delete_one({"id": "emergency"})
    elif change == "foreign_alert":
        await db.alerts.update_one({"id": "emergency"}, {"$set": {"family_group_id": "target"}})
    elif change == "wrong_subject":
        await db.alerts.update_one({"id": "emergency"}, {"$set": {"member_id": "someone-else"}})
    elif change == "ordinary_alert":
        await db.alerts.update_one({"id": "emergency"}, {"$set": {"type": "routine"}})
    elif change == "consent_off":
        await db.members.update_one({"id": "self"}, {"$set": {"location_sharing_enabled": False}})
    elif change == "account_off":
        await db.users.update_one({"id": "invitee"}, {"$set": {"location_sharing_enabled": False}})
    elif change == "member_moved":
        await db.members.update_one({"id": "self"}, {"$set": {"family_group_id": "target"}})
    elif change == "actor_moved":
        await db.users.update_one({"id": "invitee"}, {"$set": {"family_group_id": "target"}})
    try:
        result = await emergency(actor)
        assert result.get("skipped") or result.get("sent_to") == 0
    except HTTPException as exc:
        assert exc.status_code in (404, 409)
    sender.assert_not_awaited()


@pytest.mark.asyncio
async def test_emergency_context_is_an_authenticated_http_query(refresh):
    db, actor, sender = refresh
    server._REFRESH_PUSH_THROTTLE["self"] = time.time()
    bearer = jwt.encode({"sub": actor["id"]}, server.SECRET_KEY, algorithm=server.ALGORITHM)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=server.app), base_url="http://offline",
    ) as api:
        denied = await api.post("/api/members/self/request-location-refresh?sos_alert_id=emergency")
        assert denied.status_code in (401, 403)
        response = await api.post(
            "/api/members/self/request-location-refresh?sos_alert_id=emergency",
            headers={"Authorization": f"Bearer {bearer}"},
        )
    assert response.status_code == 200, response.text
    assert response.json().get("sent_to") == 1, response.text
    sender.assert_awaited_once()
    assert sender.await_args.kwargs["data"]["_source_tag"] == "sos_gps_refresh"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    "resolved", "consent_withdrawn", "consent_generation_changed",
    "member_moved", "owner_moved", "link_replaced", "claim_expired",
])
async def test_changes_after_reservation_are_rejected_before_transport(refresh, monkeypatch, change):
    db, actor, sender = refresh
    real_reserve = server.sos_emergency_refresh.reserve

    async def paused(*args):
        reservation = await real_reserve(*args)
        if change == "resolved":
            await db.alerts.update_one({"id": "emergency"}, {"$set": {
                "resolved": True, "resolved_at": datetime.now(timezone.utc),
            }})
        elif change == "consent_withdrawn":
            await db.members.update_one({"id": "self"}, {"$set": {"location_sharing_enabled": False}})
        elif change == "consent_generation_changed":
            await db.members.update_one({"id": "self"}, {"$inc": {"location_consent_generation": 1}})
        elif change == "member_moved":
            await db.members.update_one({"id": "self"}, {"$set": {"family_group_id": "target"}})
        elif change == "owner_moved":
            await db.users.update_one({"id": "invitee"}, {"$set": {"family_group_id": "target"}})
        elif change == "link_replaced":
            await db.members.update_one({"id": "self"}, {"$set": {"user_id": "owner"}})
        elif change == "claim_expired":
            reservation["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
        return reservation
    monkeypatch.setattr(server.sos_emergency_refresh, "reserve", paused)
    try:
        result = await emergency(actor)
        assert result["sent_to"] == 0
    except HTTPException as exc:
        assert exc.status_code in (404, 409, 503)
    sender.assert_not_awaited()


@pytest.mark.asyncio
async def test_cooldown_is_shared_across_incidents_and_recovers_after_expiry(refresh):
    db, actor, sender = refresh
    assert (await emergency(actor))["sent_to"] == 1
    original = await db.alerts.find_one({"id": "emergency"}, {"_id": 0})
    await db.alerts.insert_one({**original, "id": "another-emergency"})
    assert (await emergency(actor, alert_id="another-emergency"))["skipped"] == "emergency_throttled"
    await db.members.update_one({"id": "self"}, {"$set": {
        "_sos_refresh_not_before": datetime.now(timezone.utc) - timedelta(seconds=1),
    }})
    assert (await emergency(actor, alert_id="another-emergency"))["sent_to"] == 1
    assert sender.await_count == 2


@pytest.mark.asyncio
async def test_priority_refresh_never_substitutes_or_backfills_a_snapshot(refresh):
    db, actor, sender = refresh
    assert (await emergency(actor))["sent_to"] == 1
    # No GPS was acquired merely because the push provider accepted the send.
    assert snapshots.PRIVATE_FIELD not in await db.alerts.find_one({"id": "emergency"})
    await db.alerts.update_one({"id": "emergency"}, {"$set": {
        "resolved": True, "resolved_at": datetime.now(timezone.utc),
    }})
    captured = datetime.now(timezone.utc) + timedelta(seconds=1)
    await db.members.update_one({"id": "self"}, {"$set": {
        "coordinate_captured_at": captured, "latitude": 12.5, "longitude": 24.5,
    }})
    assert await snapshots.save(db, actor["id"], "solo", "emergency", "self", captured, 3) is False
    assert snapshots.PRIVATE_FIELD not in await db.alerts.find_one({"id": "emergency"})


@pytest.mark.asyncio
async def test_fresh_subject_evidence_uses_existing_snapshot_and_utc_response_guards(refresh):
    db, actor, sender = refresh
    server._REFRESH_PUSH_THROTTLE["self"] = time.time()
    assert (await emergency(actor))["sent_to"] == 1
    # Simulate an accepted subject upload, not coordinates from a push payload.
    captured = datetime.now(timezone.utc) - timedelta(seconds=1)
    captured = captured.replace(microsecond=captured.microsecond // 1000 * 1000)
    await db.members.update_one({"id": "self"}, {"$set": {
        "coordinate_captured_at": captured, "latitude": 12.5, "longitude": 24.5,
    }})
    result = await server.save_emergency_location(
        "emergency", server.EmergencyLocationRequest(
            member_id="self", captured_at=captured, consent_generation=3,
        ), actor,
    )
    assert result["saved"] is True
    wire = (await server.resolve_alert("emergency", actor))["alert"]["emergency_location"]
    assert snapshots.instant(wire["captured_at"]) == captured
    assert wire["captured_at"].endswith("+00:00")
    assert (wire["member_id"], wire["user_id"], wire["consent_generation"]) == ("self", "invitee", 3)
    assert (wire["latitude"], wire["longitude"]) == (12.5, 24.5)
