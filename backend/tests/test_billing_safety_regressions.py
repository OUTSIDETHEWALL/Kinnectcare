"""Reviewed billing defects: synthetic providers and owned loopback Mongo only."""
import asyncio
import copy
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

import google_billing as google
import tier_billing_runtime as tiers
from test_tier_billing_integration_mongo import (
    config, db, local_replica, pytestmark, setup, snapshot, confirmed_expiration,
)
from test_billing_environment_isolation import isolated, activate, evidence


@pytest.mark.asyncio
@pytest.mark.parametrize("history", ["paid", "trial", "restoration"])
async def test_verification_lease_protects_latest_paid_trial_and_restoration_history(setup, history):
    if history == "restoration":
        await confirmed_expiration(setup)
        setup.monkeypatch.setattr(google, "now", lambda: setup.at + timedelta(days=10))
        setup.monkeypatch.setattr(tiers, "now", lambda: setup.at + timedelta(days=10))
    entered, release = asyncio.Event(), asyncio.Event()
    identity = google.identity
    first = True

    async def pause_before_lease(database, user_id):
        nonlocal first
        result = await identity(database, user_id)
        if first:
            first = False
            entered.set()
            await release.wait()
        return result

    setup.monkeypatch.setattr(google, "identity", pause_before_lease)
    empty = SimpleNamespace(snapshot=AsyncMock(return_value=([], [], {})))
    pending = asyncio.create_task(google.reconcile(setup.db, "owner", empty))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        data = snapshot(setup)
        if history == "trial":
            data[0][0].update(status="expired", gives_access=False,
                              ends_at=(setup.at - timedelta(days=8)).timestamp() * 1000)
            data[1].clear()
        await google.reconcile(setup.db, "owner",
                               SimpleNamespace(snapshot=AsyncMock(return_value=data)))
        winner = await setup.db.users.find_one({"id": "owner"})
        expected = copy.deepcopy(winner["tier_billing_v1"]["production"]["expiration"])
        if history == "paid":
            assert expected["paid_periods"]
        elif history == "trial":
            assert expected["first_trial_expired_at"]
        else:
            assert expected["resume_at"] and expected["episode"] is None
        release.set()
        await pending
        saved = await setup.db.users.find_one({"id": "owner"})
        assert saved["tier_billing_v1"]["production"]["expiration"] == expected
        assert google.environments.paths("production")["lock"] not in saved
    finally:
        release.set()
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_lost_verification_lease_rolls_back_history_and_purchase_ownership(setup):
    started, release = asyncio.Event(), asyncio.Event()
    data = snapshot(setup)
    data[0][0]["store_subscription_identifier"] = "GPA.stale-only..1"

    async def delayed_snapshot(_):
        started.set()
        await release.wait()
        return data

    pending = asyncio.create_task(google.reconcile(
        setup.db, "owner", SimpleNamespace(snapshot=delayed_snapshot),
    ))
    lock = google.environments.paths("production")["lock"]
    try:
        await asyncio.wait_for(started.wait(), 3)
        contender = SimpleNamespace(snapshot=AsyncMock(return_value=snapshot(setup)))
        with pytest.raises(HTTPException) as busy:
            await google.reconcile(setup.db, "owner", contender)
        assert busy.value.status_code == 409
        contender.snapshot.assert_not_awaited()
        # Simulate expiry of the first worker's lease, then a successful winner.
        await setup.db.users.update_one({"id": "owner"}, {"$set": {
            lock + ".until": google.now() - timedelta(seconds=1),
        }})
        await google.reconcile(setup.db, "owner", contender)
        winner = await setup.db.users.find_one({"id": "owner"})
        owners = await setup.db.google_purchase_owners.find({}).sort("_id").to_list(20)
        release.set()
        with pytest.raises(HTTPException) as stale:
            await pending
        assert stale.value.status_code == 409
        saved = await setup.db.users.find_one({"id": "owner"})
        assert saved["tier_billing_v1"] == winner["tier_billing_v1"]
        assert saved["google_subscription"] == winner["google_subscription"]
        assert await setup.db.google_purchase_owners.find({}).sort("_id").to_list(20) == owners
        assert lock not in saved
    finally:
        release.set()
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_trial_consumption_is_environment_scoped_and_preserves_legacy_stripe(isolated):
    import billing_expiration as expiry
    await activate(isolated)
    production = {"expiration": {
        "first_trial_expired_at": expiry.wire(isolated.at - timedelta(days=100)),
    }}
    stripe = {"plan": "family_plan", "status": "active", "stripe_subscription_id": "synthetic-kept"}
    await isolated.db.users.update_one({"id": "owner"}, {"$set": {
        "tier_billing_v1.production": production, "subscription": stripe,
    }})
    data = evidence(isolated)
    data[0][0].update(status="expired", gives_access=False,
                      ends_at=isolated.at.timestamp() * 1000)
    data[1].clear()
    await google.reconcile(isolated.db, "owner",
        SimpleNamespace(snapshot=AsyncMock(return_value=data)), environment="sandbox")
    saved = await isolated.db.users.find_one({"id": "owner"})
    assert saved["tier_billing_v1"]["production"] == production
    assert saved["subscription"] == stripe
    sandbox = saved["tier_billing_v1"]["sandbox"]["expiration"]
    assert expiry.instant(sandbox["first_trial_expired_at"]) >= isolated.at - timedelta(seconds=1)
    assert expiry.phase(sandbox, at=google.now())["new_sos"]
    assert await isolated.db.billing_activation_clock.count_documents({}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("elapsed", [7, 14])
@pytest.mark.parametrize("active_sos", [False, True])
async def test_restricted_welfare_ack_succeeds_without_publishing_routine_gps(setup, elapsed, active_sos):
    from test_location_consent_write_race import server
    end, _ = await confirmed_expiration(setup)
    setup.monkeypatch.setattr(tiers, "now", lambda: end + timedelta(days=elapsed))
    setup.monkeypatch.setattr(server, "db", setup.db)
    setup.monkeypatch.setattr(server, "push_to_family_group", AsyncMock())
    setup.monkeypatch.setattr(server, "deliver_welfare_response_notification", AsyncMock())
    # A profile mirror alone cannot grant current account consent for SOS.
    await setup.db.users.update_one({"id": "owner"}, {"$set": {
        "location_sharing_enabled": True, "location_consent_generation": 0,
    }})
    await setup.db.members.update_one({"id": "owner-profile"}, {"$set": {
        "name": "Synthetic Owner", "location_sharing_enabled": True,
        "owner_id": "owner", "age": 70, "phone": "", "gender": "", "role": "senior",
        "status": "healthy",
        "location_consent_generation": 0, "latitude": 1.0, "longitude": 2.0,
        "coordinate_captured_at": None, "captured_at": None, "location_name": "Old",
    }})
    if active_sos:
        await setup.db.alerts.insert_one({
            "id": "ongoing", "type": "sos", "resolved": False,
            "family_group_id": "family", "owner_id": "owner", "member_id": "owner-profile",
        })
    else:
        await setup.db.alerts.insert_one({
            "id": "unrelated", "type": "sos", "resolved": False,
            "family_group_id": "family", "owner_id": "relative-0", "member_id": "relative-0",
        })
    await setup.db.checkin_requests.insert_one({
        "id": "request", "family_group_id": "family", "member_id": "owner-profile",
        "member_name": "Synthetic Owner", "requester_id": "relative-0",
        "target_user_id": "owner", "status": "pending",
    })
    current = await setup.db.users.find_one({"id": "owner"})
    result = await server.respond_to_member_welfare_check(
        "owner-profile", server.WelfareCheckResponseCreate(
            request_id="request", latitude=3.0, longitude=4.0, location_name="New",
        ), current,
    )
    assert result.latitude is None and result.longitude is None
    saved = await setup.db.members.find_one({"id": "owner-profile"})
    assert (saved["latitude"], saved["longitude"], saved["location_name"]) == (1.0, 2.0, "Old")
    request = await setup.db.checkin_requests.find_one({"id": "request"})
    assert request["status"] == "responded"
    assert await setup.db.checkins.count_documents({}) == 1
    setup.monkeypatch.setattr(server, "stamp_device_presence", AsyncMock())
    setup.monkeypatch.setattr(server, "_trace_record_gps", MagicMock())
    setup.monkeypatch.setattr(server.geocoding, "GEOCODE_BACKEND_ENABLED", False)
    location = server.LocationUpdate(
        latitude=9.0, longitude=10.0, consent_generation=0,
        timestamp=server.datetime.now(server.timezone.utc).isoformat(),
    )
    if active_sos:
        assert await setup.db.alerts.count_documents({"id": "ongoing", "resolved": False}) == 1
        # The incident-authorized path remains available, even after day 14.
        response = await server.update_member_location("owner-profile", location, current)
        assert response.location_write_accepted
        located = await setup.db.members.find_one({"id": "owner-profile"})
        assert (located["latitude"], located["longitude"]) == (9.0, 10.0)
        # An active SOS does not override affirmative ordinary-sharing consent.
        await setup.db.users.update_one({"id": "owner"}, {"$set": {"location_sharing_enabled": False}})
        denied = await server.update_member_location("owner-profile", location, current)
        assert not denied.location_write_accepted
    else:
        with pytest.raises(HTTPException) as denied:
            await server.update_member_location("owner-profile", location, current)
        assert denied.value.status_code == 402
