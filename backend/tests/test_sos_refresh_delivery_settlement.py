"""Actual emergency route and deletion barrier; disposable loopback Mongo only."""
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

import deletion_delivery as dd
import expo_push
from account_deletion_support import account_client, delete
from test_sos_emergency_refresh import (
    emergency, refresh, incident, scenario, local_replica, pytestmark, server,
)


def after_delivery_reserve(monkeypatch, change):
    """Pause after the REAL barrier has committed, not before its reservation."""
    original = dd.reserve

    async def reserved(*args, **kwargs):
        attempt = await original(*args, **kwargs)
        assert attempt
        await change()
        return attempt

    monkeypatch.setattr(dd, "reserve", reserved)


async def settled(db):
    rows = await db.deletion_deliveries.find({}).to_list(10)
    assert len(rows) == 1
    assert rows[0]["state"] == "completed"
    assert rows[0].get("completed_at")
    await dd.assert_idle(db, "invitee", "invitee@example.com")


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    "authorization", "member_moved", "owner_moved", "consent_withdrawn",
    "generation_changed", "resolved", "exception", "timeout",
    "validation_exception", "cancelled_before_transport",
])
async def test_proved_unsent_rechecks_settle_real_delivery_and_allow_idle(
    refresh, monkeypatch, change,
):
    db, actor, sender = refresh
    assert Path(dd.__file__).resolve().parent == Path(server.__file__).resolve().parent

    async def mutate():
        if change == "member_moved":
            await db.members.update_one({"id": "self"}, {"$set": {"family_group_id": "target"}})
        elif change == "owner_moved":
            await db.users.update_one({"id": "invitee"}, {"$set": {"family_group_id": "target"}})
        elif change == "consent_withdrawn":
            await db.members.update_one({"id": "self"}, {"$set": {"location_sharing_enabled": False}})
        elif change == "generation_changed":
            await db.members.update_one({"id": "self"}, {"$inc": {"location_consent_generation": 1}})
        elif change == "resolved":
            await db.alerts.update_one({"id": "emergency"}, {"$set": {"resolved": True}})
        elif change == "timeout":
            async def blocked(*args):
                await asyncio.Event().wait()  # Exercise the actual five-second bound.
            monkeypatch.setattr(server, "_refresh_authority", blocked)
        elif change == "cancelled_before_transport":
            async def cancelled(*args):
                asyncio.current_task().cancel()
                await asyncio.sleep(0)
            monkeypatch.setattr(server, "_refresh_authority", cancelled)
        elif change == "validation_exception":
            monkeypatch.setattr(
                server.sos_emergency_refresh, "validate",
                AsyncMock(side_effect=RuntimeError("Synthetic validation failure")),
            )
        else:
            error = (HTTPException(404, "Synthetic authority change")
                     if change == "authorization" else RuntimeError("Synthetic read failure"))
            monkeypatch.setattr(server, "_refresh_authority", AsyncMock(side_effect=error))

    after_delivery_reserve(monkeypatch, mutate)
    try:
        result = await emergency(actor)
    except asyncio.CancelledError:
        result = {"cancelled": True}
    assert result.get("sent_to") == 0, result
    sender.assert_not_awaited()
    await settled(db)


@pytest.mark.asyncio
async def test_actual_account_deletion_after_proved_unsent_refresh(refresh, scenario, monkeypatch):
    db, actor, sender = refresh

    async def fail():
        monkeypatch.setattr(
            server, "_refresh_authority",
            AsyncMock(side_effect=RuntimeError("Synthetic revalidation failure")),
        )

    after_delivery_reserve(monkeypatch, fail)
    assert (await emergency(actor))["sent_to"] == 0
    sender.assert_not_awaited()
    await settled(db)
    # Resolve the synthetic incident normally; do not weaken SOS deletion guards.
    await server.resolve_alert("emergency", actor)
    # Existing test-only handoff attestation, never production enablement.
    async with account_client(scenario) as client:
        response = await delete(client.http)
    assert response.status_code == 200, response.text
    assert await db.users.find_one({"id": actor["id"]}) is None
    assert await db.users.find_one({"id": "owner"}) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["exception", "timeout", "cancellation"])
async def test_interrupted_provider_retains_barrier_and_blocks_deletion(
    refresh, scenario, monkeypatch, kind,
):
    db, actor, sender = refresh
    errors = {
        "exception": RuntimeError("Synthetic unknown submission"),
        "timeout": TimeoutError("Synthetic unknown provider outcome"),
        "cancellation": asyncio.CancelledError(),
    }
    sender.side_effect = errors[kind]
    try:
        result = await emergency(actor)
        assert result["sent_to"] == 0
    except asyncio.CancelledError:
        assert kind == "cancellation"
    sender.assert_awaited_once()
    assert await db.deletion_deliveries.count_documents({"state": "active"}) == 1
    with pytest.raises(HTTPException) as error:
        await dd.assert_idle(db, actor["id"], "invitee@example.com")
    assert error.value.status_code == 409
    async with account_client(scenario) as client:
        response = await delete(client.http)
    assert response.status_code == 409
    assert "delivery review" in response.text
    assert await db.users.find_one({"id": actor["id"]}) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement,expected", [
    ([], 0),
    (["not-an-expo-token"], 0),
    (["ExponentPushToken[fresh-device]", "not-an-expo-token"], 1),
    (["ExponentPushToken[fresh-one]", "ExponentPushToken[fresh-two]"], 2),
])
async def test_sent_to_counts_refreshed_filtered_attempts_not_provider_acceptance(
    refresh, monkeypatch, replacement, expected,
):
    db, actor, unused_sender = refresh

    class Relay:
        post = AsyncMock(return_value=httpx.Response(200, json={
            "data": [{"status": "error", "details": {"error": "MessageTooBig"}}] * expected,
        }))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    relay = Relay()
    monkeypatch.setattr(expo_push.httpx, "AsyncClient", lambda **kwargs: relay)
    sender = AsyncMock(wraps=expo_push.send_expo_push_with_tickets)
    monkeypatch.setattr(server, "send_expo_push_with_tickets", sender)

    async def replace():
        await db.users.update_one({"id": actor["id"]}, {"$set": {"push_tokens": replacement}})

    after_delivery_reserve(monkeypatch, replace)
    response = await emergency(actor)
    assert response["sent_to"] == expected, response
    await settled(db)
    if expected:
        relay.post.assert_awaited_once()
        messages = relay.post.await_args.kwargs["json"]
        assert len(messages) == expected
        assert {m["to"] for m in messages} == {t for t in replacement if t.startswith("ExponentPushToken[")}
        assert all(not any(k in m for k in ("title", "body", "sound", "channelId")) for m in messages)
    else:
        relay.post.assert_not_awaited()
    evidence = await db.recovery_push_evidence.find_one({"request_id": response["request_id"]})
    assert evidence["attempted_token_count"] == expected
    assert evidence["tickets"] == [] or all(t["status"] == "error" for t in evidence["tickets"])
    assert evidence["receipt_status"] == "not_available"  # Attempts are not acceptance/receipt.


@pytest.mark.asyncio
async def test_relay_setup_failure_is_not_reported_as_an_attempt(refresh, monkeypatch):
    db, actor, sender = refresh

    class NoTransport:
        async def __aenter__(self):
            raise RuntimeError("Synthetic client setup failure before POST")

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(expo_push.httpx, "AsyncClient", lambda **kwargs: NoTransport())
    monkeypatch.setattr(server, "send_expo_push_with_tickets", expo_push.send_expo_push_with_tickets)
    response = await emergency(actor)
    assert response["sent_to"] == 0
    await settled(db)  # The sender returned; no application provider task can continue.


@pytest.mark.asyncio
async def test_concurrent_unsent_requests_settle_once_without_bypassing_cooldown(refresh, monkeypatch):
    db, actor, sender = refresh
    caregiver = {"id": "caregiver", "family_group_id": "solo"}
    await db.users.insert_one(caregiver.copy())
    monkeypatch.setattr(
        server.sos_emergency_refresh, "validate",
        AsyncMock(side_effect=RuntimeError("Synthetic final verification failure")),
    )
    responses = await asyncio.gather(*(emergency(a) for a in (actor, caregiver, actor, caregiver)))
    assert sum(r.get("sent_to") == 0 for r in responses) == 1
    assert sum(r.get("skipped") == "emergency_throttled" for r in responses) == 3
    sender.assert_not_awaited()
    await settled(db)
    await dd.assert_idle(db, caregiver["id"], None)
    server._REFRESH_PUSH_THROTTLE.clear()  # A different process cannot bypass it.
    assert (await emergency(actor))["skipped"] == "emergency_throttled"
    assert await db.deletion_deliveries.count_documents({}) == 1
