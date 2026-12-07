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


def _multi_subscription_snapshot(setup, count, *, start_index=0):
    base_subs, base_ents, base_prods = snapshot(setup)
    subs = []
    for idx in range(start_index, start_index + count):
        row = copy.deepcopy(base_subs[0])
        row["id"] = f"sub_hist_{idx}"
        row["store_subscription_identifier"] = f"GPA.hist-{idx:04d}..1"
        if idx < count - 1:
            row["status"] = "expired"
            row["gives_access"] = False
            row["ends_at"] = (setup.at - timedelta(days=5 + idx)).timestamp() * 1000
        subs.append(row)
    return subs, base_ents, base_prods


class _PinnedCollectionDB:
    """Pin one Motor collection instance so spies intercept SessionDatabase calls."""

    def __init__(self, db, name, collection):
        self._db, self._name, self._collection = db, name, collection

    def __getitem__(self, name):
        return self._collection if name == self._name else self._db[name]

    def __getattr__(self, name):
        if name == self._name:
            return self._collection
        return getattr(self._db, name)


@pytest.mark.asyncio
async def test_purchase_owner_batch_reuses_existing_and_inserts_only_missing(setup):
    from unittest.mock import patch

    # Seed 4 historical subscriptions (8 ownership keys).
    initial = _multi_subscription_snapshot(setup, 4)
    await google.reconcile(setup.db, "owner", SimpleNamespace(snapshot=AsyncMock(return_value=initial)))
    seeded = await setup.db.google_purchase_owners.find({}).sort("_id").to_list(20)
    assert len(seeded) == 8

    # Re-reconcile all 4 existing subscriptions: 1 bulk find, 0 writes, rows unchanged.
    col = setup.db.google_purchase_owners
    pinned = _PinnedCollectionDB(setup.db, "google_purchase_owners", col)
    with (
        patch.object(col, "find", wraps=col.find) as find_spy,
        patch.object(col, "insert_many", wraps=col.insert_many) as insert_spy,
        patch.object(col, "update_one", wraps=col.update_one) as update_spy,
        patch.object(col, "find_one", wraps=col.find_one) as find_one_spy,
    ):
        await google.reconcile(pinned, "owner", SimpleNamespace(snapshot=AsyncMock(return_value=initial)))
        assert find_spy.call_count == 1
        assert insert_spy.call_count == 0
        assert update_spy.call_count == 0
        assert find_one_spy.call_count == 0
    assert await setup.db.google_purchase_owners.find({}).sort("_id").to_list(20) == seeded

    # Add 1 new subscription (2 missing keys alongside the 8 existing keys):
    # 1 bulk find + 1 batched insert_many of only the 2 missing keys.
    expanded = _multi_subscription_snapshot(setup, 5)
    with (
        patch.object(col, "find", wraps=col.find) as find_spy,
        patch.object(col, "insert_many", wraps=col.insert_many) as insert_spy,
    ):
        await google.reconcile(pinned, "owner", SimpleNamespace(snapshot=AsyncMock(return_value=expanded)))
        assert find_spy.call_count == 1
        assert insert_spy.call_count == 1
        inserted_docs = insert_spy.call_args.args[0]
        assert len(inserted_docs) == 2
        assert all(doc["user_id"] == "owner" and doc["environment"] == "production" for doc in inserted_docs)
    assert await setup.db.google_purchase_owners.count_documents({"user_id": "owner"}) == 10


@pytest.mark.asyncio
async def test_purchase_owner_batch_rejects_cross_account_conflict_without_partial_writes(setup):
    import hashlib
    from pymongo.errors import BulkWriteError
    from unittest.mock import patch

    data = _multi_subscription_snapshot(setup, 2)
    # Pre-bind one chain to another account.
    conflict_key = hashlib.sha256(b"app_test:production:subscription:sub_hist_0").hexdigest()
    await setup.db.google_purchase_owners.insert_one({
        "_id": conflict_key, "user_id": "other-user", "created_at": setup.at, "environment": "production",
    })
    before_user = await setup.db.users.find_one({"id": "owner"})

    with pytest.raises(HTTPException) as conflict:
        await google.reconcile(setup.db, "owner", SimpleNamespace(snapshot=AsyncMock(return_value=data)))
    assert conflict.value.status_code == 409
    assert "another account" in conflict.value.detail
    # None of the other missing chains were inserted and no billing mirror was written.
    rows = await setup.db.google_purchase_owners.find({}).to_list(20)
    assert [row["_id"] for row in rows] == [conflict_key]
    after_user = await setup.db.users.find_one({"id": "owner"})
    assert after_user.get("tier_billing_v1") == before_user.get("tier_billing_v1")

    # Concurrent duplicate-key race during insert_many also maps cleanly to HTTP 409.
    await setup.db.google_purchase_owners.delete_many({})
    await setup.db.users.update_one({"id": "owner"}, {"$unset": {
        google.environments.paths("production")["retry"]: "",
    }})
    col = setup.db.google_purchase_owners
    pinned = _PinnedCollectionDB(setup.db, "google_purchase_owners", col)
    dup_error = BulkWriteError({"writeErrors": [{"index": 0, "code": 11000, "errmsg": "E11000 duplicate key"}]})
    with patch.object(col, "insert_many", AsyncMock(side_effect=dup_error)):
        with pytest.raises(HTTPException) as race_conflict:
            await google.reconcile(pinned, "owner", SimpleNamespace(snapshot=AsyncMock(return_value=data)))
    assert race_conflict.value.status_code == 409
    assert "another account" in race_conflict.value.detail
    assert await setup.db.google_purchase_owners.count_documents({}) == 0


@pytest.mark.asyncio
async def test_purchase_owner_batch_rolls_back_atomically_when_family_commit_aborts(setup):
    data = _multi_subscription_snapshot(setup, 3)
    before_user = await setup.db.users.find_one({"id": "owner"})
    setup.monkeypatch.setattr(
        tiers, "persist_verification",
        AsyncMock(side_effect=HTTPException(409, "Simulated abort after batched owner insert")),
    )

    with pytest.raises(HTTPException) as aborted:
        await google.reconcile(setup.db, "owner", SimpleNamespace(snapshot=AsyncMock(return_value=data)))
    assert aborted.value.status_code == 409
    # All 6 batched owner inserts inside the transaction must roll back cleanly.
    assert await setup.db.google_purchase_owners.count_documents({}) == 0
    after_user = await setup.db.users.find_one({"id": "owner"})
    assert after_user.get("tier_billing_v1") == before_user.get("tier_billing_v1")
    assert after_user.get("google_subscription") == before_user.get("google_subscription")


@pytest.mark.asyncio
async def test_expired_sandbox_silver_with_empty_rc_entitlements_allows_repurchase(isolated):
    import billing_expiration as expiry
    await activate(isolated)
    # Step 1: Active Silver sandbox subscription verified.
    active_data = evidence(isolated)
    await google.reconcile(
        isolated.db, "owner",
        SimpleNamespace(snapshot=AsyncMock(return_value=active_data)),
        environment="sandbox",
    )
    active_status = await tiers.status(isolated.db, "owner", refresh_expired=False)
    assert active_status["tier"] == "silver"
    assert active_status["can_purchase"] is False

    # Step 2: Subscription expires in RevenueCat v2 (entitlements.items == []).
    expired_at = isolated.at + timedelta(days=30)
    isolated.monkeypatch.setattr(tiers, "now", lambda: expired_at + timedelta(minutes=5))
    isolated.monkeypatch.setattr(google, "now", lambda: expired_at + timedelta(minutes=5))
    expired_data = evidence(isolated)
    expired_data[0][0].update(
        status="expired",
        gives_access=False,
        ends_at=expired_at.timestamp() * 1000,
        entitlements={"items": []},
    )
    expired_data[1].clear()
    await google.reconcile(
        isolated.db, "owner",
        SimpleNamespace(snapshot=AsyncMock(return_value=expired_data)),
        environment="sandbox",
    )
    saved = await isolated.db.users.find_one({"id": "owner"})
    mirror = saved["tier_billing_v1"]["sandbox"]
    assert mirror["grants"] == []
    assert mirror["expiration"]["episode"] is not None
    assert mirror["expiration"]["episode"]["paid_courtesy"] is True

    # Step 3: Family enters 7-day courtesy and owner can repurchase in-app.
    status_after = await tiers.status(isolated.db, "owner", refresh_expired=False)
    assert status_after["financial_state"] == "courtesy"
    assert status_after["can_purchase"] is True
    access = await expiry.family_access(
        isolated.db, saved["family_group_id"], at=expired_at + timedelta(minutes=5),
    )
    assert access["stage"] == "courtesy" and access["full_access"] is True and access["new_sos"] is True
