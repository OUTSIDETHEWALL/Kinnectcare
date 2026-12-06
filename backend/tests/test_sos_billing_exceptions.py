"""Emergency exceptions use real disposable Mongo; providers remain synthetic."""
import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
import httpx
from fastapi import HTTPException

import billing_expiration as expiry
import family_write_fence as fw
from test_billing_safety_regressions import setup, confirmed_expiration, tiers
from test_tier_billing_integration_mongo import config, db, local_replica, pytestmark
from test_location_consent_write_race import server


async def emergency(setup, elapsed=7):
    end, _ = await confirmed_expiration(setup)
    setup.monkeypatch.setattr(tiers, "now", lambda: end + timedelta(days=elapsed))
    setup.monkeypatch.setattr(server, "db", setup.db)
    setup.monkeypatch.setattr(server, "stamp_device_presence", AsyncMock())
    setup.monkeypatch.setattr(server, "_trace_record_gps", MagicMock())
    setup.monkeypatch.setattr(server.geocoding, "GEOCODE_BACKEND_ENABLED", False)
    setup.monkeypatch.setattr(server, "send_expo_push", AsyncMock(return_value=[]))
    await setup.db.users.update_one({"id": "owner"}, {"$set": {
        "location_sharing_enabled": True, "location_consent_generation": 0,
        "push_tokens": ["ExponentPushToken[synthetic-owner]"],
    }})
    await setup.db.users.update_one({"id": "relative-0"}, {"$set": {
        "push_tokens": ["ExponentPushToken[synthetic-relative]"],
    }})
    await setup.db.members.update_one({"id": "owner-profile"}, {"$set": {
        "name": "Synthetic subject", "owner_id": "owner", "age": 70,
        "phone": "", "gender": "", "role": "senior", "status": "healthy",
        "location_sharing_enabled": True, "location_consent_generation": 0,
        "latitude": 1.0, "longitude": 2.0, "captured_at": None,
        "coordinate_captured_at": None,
    }})
    await setup.db.alerts.insert_one({
        "id": "incident", "type": "sos", "resolved": False,
        "family_group_id": "family", "owner_id": "relative-0",
        "member_id": "owner-profile", "sos_subject_kind": "member",
    })
    return await setup.db.users.find_one({"id": "owner"})


def wake(**changes):
    return {
        "type": "request_location_refresh", "_source_tag": "sos_gps_refresh",
        "alert_id": "incident", "sos_subject_id": "owner-profile",
        "_contentAvailable": True, "channelId": "silent_v2", **changes,
    }


def location():
    return server.LocationUpdate(
        latitude=9.0, longitude=10.0, consent_generation=0,
        timestamp=server.datetime.now(server.timezone.utc).isoformat(),
    )


@pytest.mark.asyncio
async def test_authenticated_http_location_survives_billing_outage_but_not_resolution(setup):
    await emergency(setup)
    setup.monkeypatch.setattr(server, "SECRET_KEY", "synthetic-offline-sos-authentication-key")
    setup.monkeypatch.setattr(expiry, "family_access",
        AsyncMock(side_effect=HTTPException(503, "synthetic billing outage")))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=server.app), base_url="http://test",
    ) as client:
        payload = location().model_dump(mode="json")
        path = "/api/members/owner-profile/location"
        missing_auth = await client.put(path, json=payload)
        assert missing_auth.status_code in (401, 403)
        headers = {"Authorization": "Bearer " + server.create_access_token("owner")}
        accepted = await client.put(path, json=payload, headers=headers)
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["location_write_accepted"] is True
        await fw.change_sos_resolution(
            setup.db, "family", "incident", "relative-0", {"resolved": True},
        )
        rejected = await client.put(path, json={**payload, "latitude": 11}, headers=headers)
        assert rejected.status_code == 503, rejected.text
        saved = await setup.db.members.find_one({"id": "owner-profile"})
        assert (saved["latitude"], saved["longitude"]) == (9.0, 10.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("elapsed", [7, 14])
@pytest.mark.parametrize("fault", [HTTPException(503, "synthetic billing outage"),
                                  TimeoutError("synthetic billing timeout"),
                                  RuntimeError("synthetic billing-only failure")])
async def test_active_subject_upload_survives_billing_503(setup, elapsed, fault):
    current = await emergency(setup, elapsed)
    failure = AsyncMock(side_effect=fault)
    setup.monkeypatch.setattr(expiry, "family_access", failure)
    result = await server.update_member_location("owner-profile", location(), current)
    assert result.location_write_accepted
    saved = await setup.db.members.find_one({"id": "owner-profile"})
    assert (saved["latitude"], saved["longitude"]) == (9.0, 10.0)
    failure.assert_not_awaited()


@pytest.mark.asyncio
async def test_prevalidated_active_sos_guard_does_not_read_billing(setup):
    await emergency(setup)
    failure = AsyncMock(side_effect=HTTPException(503, "synthetic billing outage"))
    setup.monkeypatch.setattr(expiry, "family_access", failure)
    await expiry.require_service(setup.db, "family", "incident_location", active_sos=True)
    failure.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("elapsed", [7, 14])
async def test_emergency_family_wake_reaches_only_linked_subject(setup, elapsed):
    await emergency(setup, elapsed)
    assert await server.push_to_family_group("family", "", "", wake()) == 1
    server.send_expo_push.assert_awaited_once()
    assert server.send_expo_push.await_args.args[0] == ["ExponentPushToken[synthetic-owner]"]
    assert server.send_expo_push.await_args.args[3]["alert_id"] == "incident"


@pytest.mark.asyncio
async def test_emergency_wake_survives_billing_outage(setup):
    await emergency(setup)
    setup.monkeypatch.setattr(expiry, "family_access",
        AsyncMock(side_effect=HTTPException(503, "synthetic billing outage")))
    assert await server.push_to_family_group("family", "", "", wake()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    "resolved", "withdraw_user", "withdraw_profile", "generation", "moved",
    "foreign_incident", "foreign_subject", "missing_incident", "actor_moved", "invalid_kind",
    "missing_account_consent",
])
async def test_invalid_or_withdrawn_emergency_wakes_never_send(setup, change):
    await emergency(setup)
    data = wake()
    if change == "resolved":
        await setup.db.alerts.update_one({"id": "incident"}, {"$set": {"resolved": True}})
    elif change == "withdraw_user":
        await setup.db.users.update_one({"id": "owner"}, {"$set": {"location_sharing_enabled": False}})
    elif change == "withdraw_profile":
        await setup.db.members.update_one({"id": "owner-profile"}, {"$set": {"location_sharing_enabled": False}})
    elif change == "generation":
        await setup.db.users.update_one({"id": "owner"}, {"$set": {"location_consent_generation": 1}})
    elif change == "moved":
        await setup.db.users.update_one({"id": "owner"}, {"$set": {"family_group_id": "elsewhere"}})
    elif change == "foreign_incident":
        await setup.db.alerts.update_one({"id": "incident"}, {"$set": {"family_group_id": "elsewhere"}})
    elif change == "foreign_subject":
        data["sos_subject_id"] = "relative-0"
    elif change == "actor_moved":
        await setup.db.users.update_one({"id": "relative-0"}, {"$set": {"family_group_id": "elsewhere"}})
    elif change == "invalid_kind":
        await setup.db.alerts.update_one({"id": "incident"}, {"$set": {"sos_subject_kind": "invalid"}})
    elif change == "missing_account_consent":
        await setup.db.users.update_one({"id": "owner"}, {"$unset": {"location_sharing_enabled": ""}})
    else:
        data.pop("alert_id")
    assert await server.push_to_family_group("family", "", "", data) == 0
    server.send_expo_push.assert_not_awaited()


@pytest.mark.asyncio
async def test_explicit_member_namespace_collision_never_authorizes_another_profile(setup):
    await emergency(setup)
    await setup.db.members.insert_one({
        "id": "owner", "user_id": "owner", "family_group_id": "family",
        "location_sharing_enabled": True, "location_consent_generation": 0,
    })
    await setup.db.alerts.update_one({"id": "incident"}, {"$set": {
        "owner_id": "owner", "member_id": "owner", "sos_subject_kind": "member",
    }})
    assert await expiry.active_incident_for_subject(
        setup.db, "family", "owner", "owner-profile",
    ) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["resolved", "consent", "membership"])
async def test_wake_is_revalidated_after_recipient_selection(setup, change):
    await emergency(setup)
    import deletion_delivery as dd
    reserve = dd.reserve
    async def resolve_before_reservation(*args, **kwargs):
        if change == "resolved":
            await fw.change_sos_resolution(setup.db, "family", "incident", "relative-0",
                                          {"resolved": True})
        else:
            await setup.db.users.update_one({"id": "owner"}, {"$set": {
                "location_sharing_enabled" if change == "consent" else "family_group_id":
                False if change == "consent" else "elsewhere",
            }})
        return await reserve(*args, **kwargs)
    setup.monkeypatch.setattr(dd, "reserve", resolve_before_reservation)
    assert await server.push_to_family_group("family", "", "", wake()) == 0
    server.send_expo_push.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("elapsed", [7, 14])
async def test_routine_and_spoofed_recipient_wakes_remain_restricted(setup, elapsed):
    await emergency(setup, elapsed)
    assert await server.push_to_family_group("family", "", "", {
        "type": "request_location_refresh", "_source_tag": "routine",
    }) == 0
    # Payload identity cannot substitute the actual target account.
    assert await server.push_to_user("relative-0", "", "", wake(recipient_id="owner")) == 0
    server.send_expo_push.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_user_subject_and_legacy_zero_generation_wakes(setup, legacy):
    await emergency(setup)
    change = {"owner_id": "owner", "member_id": "owner", "sos_subject_kind": "user"}
    await setup.db.alerts.update_one({"id": "incident"}, {"$set": change})
    if legacy:
        await setup.db.alerts.update_one({"id": "incident"}, {"$unset": {"sos_subject_kind": ""}})
        await setup.db.users.update_one({"id": "owner"}, {"$unset": {"location_consent_generation": ""}})
        await setup.db.members.update_one({"id": "owner-profile"}, {"$unset": {"location_consent_generation": ""}})
    assert await server.push_to_user("owner", "", "", wake(sos_subject_id="owner")) == 1
    server.send_expo_push.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["resolved", "unrelated", "moved", "consent"])
async def test_billing_outage_never_reopens_unauthorized_routine_gps(setup, change):
    current = await emergency(setup)
    if change == "resolved":
        await fw.change_sos_resolution(setup.db, "family", "incident", "relative-0", {"resolved": True})
    elif change == "unrelated":
        await setup.db.alerts.update_one({"id": "incident"}, {"$set": {"member_id": "relative-0"}})
    elif change == "moved":
        await setup.db.users.update_one({"id": "owner"}, {"$set": {"family_group_id": "elsewhere"}})
    else:
        await setup.db.users.update_one({"id": "owner"}, {"$set": {"location_sharing_enabled": False}})
    setup.monkeypatch.setattr(expiry, "family_access",
        AsyncMock(side_effect=HTTPException(503, "synthetic billing outage")))
    try:
        result = await server.update_member_location("owner-profile", location(), current)
        assert not result.location_write_accepted
    except HTTPException as denied:
        assert denied.status_code in (403, 409, 503)
    saved = await setup.db.members.find_one({"id": "owner-profile"})
    assert (saved["latitude"], saved["longitude"]) == (1.0, 2.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["resolution", "user_consent", "profile_consent", "membership", "generation"])
async def test_resolution_wins_location_fence_during_billing_outage(setup, change):
    current = await emergency(setup)
    entered, release = asyncio.Event(), asyncio.Event()
    lookup = expiry.active_incident_for_subject
    first = True
    async def paused_lookup(*args, **kwargs):
        nonlocal first
        result = await lookup(*args, **kwargs)
        if first:
            first = False
            entered.set()
            await asyncio.wait_for(release.wait(), 5)
        return result
    # Pause the preliminary lookup, then resolve before the write fence.
    setup.monkeypatch.setattr(expiry, "active_incident_for_subject", paused_lookup)
    setup.monkeypatch.setattr(expiry, "family_access",
        AsyncMock(side_effect=HTTPException(503, "synthetic billing outage")))
    pending = asyncio.create_task(server.update_member_location("owner-profile", location(), current))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        if change == "resolution":
            await fw.change_sos_resolution(setup.db, "family", "incident", "relative-0", {"resolved": True})
        elif change == "profile_consent":
            await setup.db.members.update_one({"id": "owner-profile"}, {"$set": {"location_sharing_enabled": False}})
        else:
            values = {
                "user_consent": {"location_sharing_enabled": False},
                "membership": {"family_group_id": "elsewhere"},
                "generation": {"location_consent_generation": 1},
            }
            await setup.db.users.update_one({"id": "owner"}, {"$set": values[change]})
        release.set()
        with pytest.raises(HTTPException):
            await asyncio.wait_for(pending, 5)
        saved = await setup.db.members.find_one({"id": "owner-profile"})
        assert (saved["latitude"], saved["longitude"]) == (1.0, 2.0)
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_emergency_location_commits_before_waiting_resolution(setup):
    current = await emergency(setup)
    entered, release = asyncio.Event(), asyncio.Event()
    lookup = expiry.active_incident_for_subject
    async def inside_fence(database, *args):
        found = await lookup(database, *args)
        if isinstance(database, fw.SessionDatabase):
            entered.set()
            await asyncio.wait_for(release.wait(), 5)
        return found
    setup.monkeypatch.setattr(expiry, "active_incident_for_subject", inside_fence)
    setup.monkeypatch.setattr(expiry, "family_access",
        AsyncMock(side_effect=HTTPException(503, "synthetic billing outage")))
    upload = asyncio.create_task(server.update_member_location("owner-profile", location(), current))
    resolution = None
    try:
        await asyncio.wait_for(entered.wait(), 5)
        resolution = asyncio.create_task(fw.change_sos_resolution(
            setup.db, "family", "incident", "relative-0", {"resolved": True},
        ))
        await asyncio.sleep(.03)
        assert not resolution.done()
        release.set()
        assert (await asyncio.wait_for(upload, 5)).location_write_accepted
        await asyncio.wait_for(resolution, 5)
        assert (await setup.db.alerts.find_one({"id": "incident"}))["resolved"] is True
        with pytest.raises(HTTPException):
            await server.update_member_location("owner-profile", location(), current)
    finally:
        release.set()
        await asyncio.gather(upload, *([resolution] if resolution else []), return_exceptions=True)
