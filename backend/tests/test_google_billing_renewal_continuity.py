"""Focused acceptance: real disposable Mongo, synthetic provider/Stripe only.

Run with KINNSHIP_RUN_LOCAL_MONGO_TESTS=1; no production URI is used.
"""
import asyncio
import copy
import hashlib
import hmac
import json
import math
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
import httpx
from fastapi import FastAPI, HTTPException

from test_google_billing import (
    RUN_MONGO, billing, config, db, google, local_replica, signed, snapshot,
)
# The fixture module selects backend/ before imports: the repository also
# retains a legacy root billing.py. Keep isolated test collection on backend.
import google_billing_routes
from test_sos_optional_location import sos, server


@pytest.fixture
def clock(monkeypatch):
    value = [google.now()]
    monkeypatch.setattr(google, "now", lambda: value[0])
    return value


@pytest_asyncio.fixture
async def provider(monkeypatch, db):
    # The second synthetic identity has no event in these scenarios. Keep its
    # independent periodic poll out of per-purchaser traffic assertions.
    await db.users.update_one({"id": "other"}, {"$set": {
        "google_billing_next_check": google.now() + timedelta(days=1),
    }})
    result = AsyncMock(return_value=snapshot())
    monkeypatch.setattr(google.RevenueCat, "snapshot", result)
    return result


async def stored_user(db):
    return await db.users.find_one({"id": "buyer"})


async def expired_mirror(db):
    grant, _ = google.projection(google.settings(), "opaque-id", *snapshot())
    grant.update(
        access_until=google.now() - timedelta(seconds=30),
        current_period_end=google.now() - timedelta(seconds=30),
        checked_at=google.now() - timedelta(minutes=3),
    )
    await db.users.update_one({"id": "buyer"}, {"$set": {"google_subscription": grant}})
    # BSON dates have millisecond precision; compare persisted records.
    return (await stored_user(db))["google_subscription"]


@RUN_MONGO
class TestRenewalContinuity:
    @pytest.mark.asyncio
    async def test_lookup_started_before_expiry_cannot_cache_free_after_boundary(
        self, db, config, provider, clock,
    ):
        first = snapshot()
        expiry = google.now() + timedelta(seconds=1)
        for key in ("ends_at", "current_period_ends_at"):
            first[0][0][key] = expiry.timestamp() * 1000
        first[1][0]["expires_at"] = expiry.timestamp() * 1000
        grant, _ = google.projection(google.settings(), "opaque-id", *first)
        await db.users.update_one({"id": "buyer"}, {"$set": {"google_subscription": grant}})
        # Subscription and entitlement reads precede expiry; the final product
        # request returns afterward. RevenueCat then exposes the renewed period.
        async def straddled(_):
            clock[0] = expiry + timedelta(seconds=1)
            return first
        provider.side_effect = straddled
        await google.reconcile(db, "buyer")
        stored = (await stored_user(db))["google_subscription"]
        assert google.utc(stored["checked_at"]) < expiry
        assert google.utc(stored["access_until"]) <= google.now()
        provider.side_effect = None
        provider.return_value = snapshot()
        assert (await billing.build_status_payload(await stored_user(db), db))["plan"] == "family_plan"
        assert provider.await_count == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failure", [False, True])
    async def test_intervening_process_result_fences_stale_lease_acquisition(
        self, db, config, provider, monkeypatch, failure,
    ):
        await expired_mirror(db)
        entered, release = asyncio.Event(), asyncio.Event()
        original = google.reconcile
        async def paused(*args, **kwargs):
            if kwargs.get("access_observation") is not None:
                entered.set()
                await release.wait()
            return await original(*args, **kwargs)
        monkeypatch.setattr(google, "reconcile", paused)
        pending = asyncio.create_task(google.refresh_for_access(db, await stored_user(db)))
        await entered.wait()
        if failure:
            provider.side_effect = HTTPException(503, "Synthetic outage")
            with pytest.raises(HTTPException):
                await original(db, "buyer")
        else:
            await original(db, "buyer")
        release.set()
        if failure:
            with pytest.raises(HTTPException) as exc:
                await pending
            assert exc.value.status_code == 503
        else:
            assert google.google_access(await pending)
        assert provider.await_count == 1
        assert not (await stored_user(db)).get("google_billing_lock")

    @pytest.mark.asyncio
    async def test_expired_lease_takeover_cannot_be_overwritten_by_old_worker(
        self, db, config, provider, clock,
    ):
        await expired_mirror(db)
        entered, release = asyncio.Event(), asyncio.Event()
        async def blocked(_):
            entered.set()
            await release.wait()
            return snapshot(access=False, status="expired")
        stale = asyncio.create_task(google.reconcile(
            db, "buyer", SimpleNamespace(snapshot=blocked),
        ))
        await entered.wait()
        clock[0] += timedelta(minutes=3)
        await google.reconcile(db, "buyer")
        newest = copy.deepcopy((await stored_user(db))["google_subscription"])
        release.set()
        with pytest.raises(HTTPException) as exc:
            await stale
        assert exc.value.status_code == 409
        assert (await stored_user(db))["google_subscription"] == newest
        assert google.google_access(await stored_user(db))
        assert not (await stored_user(db)).get("google_billing_retry_after")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["/api/billing/status", "/api/billing/google/reconcile"])
    @pytest.mark.parametrize("error", [asyncio.TimeoutError, ValueError, httpx.ConnectError])
    async def test_provider_failure_returns_http_503_not_free_or_internal_error(
        self, db, config, provider, monkeypatch, path, error,
    ):
        await expired_mirror(db)
        old = (await stored_user(db))["google_subscription"]
        provider.side_effect = error("Synthetic unavailable provider")
        monkeypatch.setattr(server, "db", db)
        async def current():
            return await stored_user(db)
        app = FastAPI()
        app.include_router(google_billing_routes.router(db, current), prefix="/api")
        route = next(r for r in server.app.routes if r.path == "/api/billing/status")
        app.add_api_route(route.path, route.endpoint, methods=["GET"])
        app.dependency_overrides[server.get_current_user] = current
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://test.invalid") as http:
            response = await (http.get(path) if path.endswith("/status") else http.post(path, json={}))
        assert response.status_code == 503, response.text
        assert (await stored_user(db))["google_subscription"] == old
        assert "Synthetic" not in response.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("members", [0, 1, 2, 3])
    async def test_member_creation_within_free_allowance_never_needs_billing(
        self, db, config, provider, monkeypatch, members,
    ):
        await expired_mirror(db)
        if members:
            await db.members.insert_many([
                {"id": f"member-{i}", "family_group_id": "family"} for i in range(members)
            ])
        monkeypatch.setattr(server, "db", db)
        monkeypatch.setattr(server, "require_family_owner", AsyncMock())
        create = AsyncMock()
        monkeypatch.setattr(server.fw, "create_dependent", create)
        provider.side_effect = HTTPException(503, "Synthetic outage")
        async def current():
            return await stored_user(db)
        app = FastAPI()
        route = next(r for r in server.app.routes if r.path == "/api/members" and "POST" in r.methods)
        app.add_api_route(route.path, route.endpoint, methods=["POST"])
        app.dependency_overrides[server.get_current_user] = current
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://test.invalid") as http:
            response = await http.post("/api/members", json={
                "name": "Synthetic member", "age": 70, "phone": "", "gender": "other",
            })
        if members < billing.FREE_LIMIT_DEFAULT:
            assert response.status_code == 200, response.text
            create.assert_awaited_once()
            provider.assert_not_awaited()
        else:
            assert response.status_code == 503, response.text
            create.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_poison_events_cannot_starve_later_due_webhooks(
        self, db, config, provider, clock,
    ):
        await db.users.update_one({"id": "buyer"}, {"$set": {
            "google_billing_next_check": google.now() + timedelta(days=1),
        }})
        for i in range(26):
            await db.google_billing_events.insert_one({
                "_id": f"event-{i:02}", "app_user_id": "unknown" if i < 25 else "opaque-id",
                "done": False, "next_attempt": google.now(), "attempts": 0,
            })
        await google.sweep(db)
        provider.assert_not_awaited()
        clock[0] += timedelta(seconds=31)
        await google.sweep(db)
        assert provider.await_count == 1
        assert (await db.google_billing_events.find_one({"_id": "event-25"}))["done"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payer", ["google", "stripe", "free"])
    async def test_over_baseline_member_creation_preserves_paid_and_free_rules(
        self, db, config, provider, monkeypatch, payer,
    ):
        await expired_mirror(db)
        await db.members.insert_many([
            {"id": f"member-{i}", "family_group_id": "family"}
            for i in range(billing.FREE_LIMIT_DEFAULT)
        ])
        if payer == "stripe":
            await db.users.update_one({"id": "buyer"}, {"$set": {
                "subscription": {"plan": "family_plan", "status": "active"},
            }})
            provider.side_effect = AssertionError("Stripe must not wait for Google")
        elif payer == "free":
            provider.return_value = snapshot(status="expired", access=False)
        monkeypatch.setattr(server, "db", db)
        monkeypatch.setattr(server, "require_family_owner", AsyncMock())
        create = AsyncMock()
        monkeypatch.setattr(server.fw, "create_dependent", create)
        data = server.FamilyMemberCreate(name="Synthetic", age=70, phone="", gender="other")
        if payer == "free":
            with pytest.raises(HTTPException) as exc:
                await server.create_member(data, await stored_user(db))
            assert exc.value.status_code == 402
            create.assert_not_awaited()
        else:
            assert (await server.create_member(data, await stored_user(db))).name == "Synthetic"
            create.assert_awaited_once()
        if payer == "stripe":
            provider.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_actual_status_route_never_returns_free_for_confirmed_renewal(
        self, db, config, provider, monkeypatch,
    ):
        await expired_mirror(db)
        stale = await stored_user(db)
        monkeypatch.setattr(server, "db", db)
        app = FastAPI()
        route = next(r for r in server.app.routes if r.path == "/api/billing/status")
        app.add_api_route(route.path, route.endpoint, methods=["GET"])
        async def current():
            return stale
        app.dependency_overrides[server.get_current_user] = current
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://test.invalid") as http:
            response = await http.get("/api/billing/status")
        assert response.status_code == 200, response.text
        assert response.json()["plan"] == "family_plan"
        assert provider.await_count == 1

    @pytest.mark.asyncio
    async def test_exact_live_gap_rechecks_before_any_free_response(self, db, config, provider):
        """Nov 29: local period expired; authoritative renewed period active."""
        await expired_mirror(db)
        stale = await stored_user(db)
        assert billing.plan_for_user(stale) == "free"
        result = await billing.build_status_payload(stale, db)
        assert result["plan"] == "family_plan"
        assert await billing.get_member_limit_for_group(db, stale) == math.inf
        assert await billing.group_is_paid(db, "family")
        assert google.google_access(await stored_user(db))
        assert provider.await_count == 1
        assert await db.google_purchase_owners.count_documents({}) == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize("interval", ["month", "year"])
    async def test_initial_activation_and_renewal_before_expiry(self, db, config, provider, interval):
        provider.return_value = snapshot(interval=interval)
        await google.reconcile(db, "buyer")
        original = copy.deepcopy((await stored_user(db))["google_subscription"])
        subs, ent, products = snapshot(interval=interval)
        subs[0]["ends_at"] += 300000
        subs[0]["current_period_ends_at"] += 300000
        ent[0]["expires_at"] += 300000
        provider.return_value = subs, ent, products
        await google.reconcile(db, "buyer")
        updated = await stored_user(db)
        assert google.google_access(updated)
        assert updated["google_subscription"]["interval"] == interval
        assert updated["google_subscription"]["access_until"] > original["access_until"]

    @pytest.mark.asyncio
    async def test_one_snapshot_for_one_hundred_simultaneous_family_checks(self, db, config, provider):
        await expired_mirror(db)
        async def slow(_):
            await asyncio.sleep(0.08)
            return snapshot()
        provider.side_effect = slow
        results = await asyncio.gather(*(billing.group_is_paid(db, "family") for _ in range(100)))
        assert all(results)
        assert provider.await_count == 1
        # A request with an old auth/user snapshot also joins persisted truth.
        assert (await billing.build_status_payload(await stored_user(db), db))["plan"] == "family_plan"
        assert provider.await_count == 1

    @pytest.mark.asyncio
    async def test_boundary_read_joins_worker_mongo_lease(self, db, config, provider):
        await expired_mirror(db)
        entered, release = asyncio.Event(), asyncio.Event()
        async def blocked(_):
            entered.set()
            await release.wait()
            return snapshot()
        provider.side_effect = blocked
        worker = asyncio.create_task(google.reconcile(db, "buyer"))
        await entered.wait()
        check = asyncio.create_task(billing.group_is_paid(db, "family"))
        await asyncio.sleep(0.04)
        assert not check.done()
        release.set()
        await worker
        assert await check is True
        assert provider.await_count == 1

    @pytest.mark.asyncio
    async def test_missing_webhook_and_stale_auth_document_recover(self, db, config, provider):
        await expired_mirror(db)
        stale = await stored_user(db)
        result = await billing.build_status_payload(stale, db)
        assert result["plan"] == "family_plan"
        assert await db.google_billing_events.count_documents({}) == 0
        assert provider.await_count == 1

    @pytest.mark.asyncio
    async def test_timeout_preserves_expiry_returns_unavailable_and_caches_failure(
        self, db, config, provider, monkeypatch, clock,
    ):
        old = await expired_mirror(db)
        async def hanging(_):
            await asyncio.Event().wait()
        provider.side_effect = hanging
        monkeypatch.setattr(google, "VERIFY_TIMEOUT_SECONDS", 0.03)
        for _ in range(10):
            with pytest.raises(HTTPException) as exc:
                await billing.build_status_payload(await stored_user(db), db)
            assert exc.value.status_code == 503
        assert provider.await_count == 1
        assert (await stored_user(db))["google_subscription"] == old
        assert not google.google_access(await stored_user(db))
        clock[0] += timedelta(seconds=google.RETRY_SECONDS + 1)
        provider.side_effect = None
        provider.return_value = snapshot()
        assert (await billing.build_status_payload(await stored_user(db), db))["plan"] == "family_plan"
        assert provider.await_count == 2

    @pytest.mark.asyncio
    async def test_valid_grant_survives_provider_outage_without_any_extension(
        self, db, config, provider,
    ):
        await google.reconcile(db, "buyer")
        before = (await stored_user(db))["google_subscription"]
        provider.side_effect = HTTPException(503, "Synthetic outage")
        with pytest.raises(HTTPException):
            await google.reconcile(db, "buyer")
        assert (await stored_user(db))["google_subscription"] == before
        assert (await billing.build_status_payload(await stored_user(db), db))["plan"] == "family_plan"
        assert provider.await_count == 2

    @pytest.mark.asyncio
    async def test_invalid_provider_data_is_unavailable_not_a_free_result(self, db, config, provider):
        old = await expired_mirror(db)
        provider.side_effect = ValueError("Synthetic malformed provider JSON")
        with pytest.raises(HTTPException) as exc:
            await billing.build_status_payload(await stored_user(db), db)
        assert exc.value.status_code == 503
        assert (await stored_user(db))["google_subscription"] == old

    @pytest.mark.asyncio
    async def test_unrelated_free_family_cannot_refresh_or_inherit_test_purchase(self, db, config, provider):
        await expired_mirror(db)
        other = await db.users.find_one({"id": "other"})
        result = await billing.build_status_payload(other, db)
        assert result["plan"] == "free"
        assert await billing.get_member_limit_for_group(db, other) == billing.FREE_LIMIT_DEFAULT
        assert not (await db.users.find_one({"id": "other"})).get("google_subscription")
        provider.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cancelled_client_does_not_cancel_shared_verification(self, db, config, provider):
        await expired_mirror(db)
        entered, release = asyncio.Event(), asyncio.Event()
        async def blocked(_):
            entered.set()
            await release.wait()
            return snapshot()
        provider.side_effect = blocked
        first = asyncio.create_task(google.refresh_for_access(db, await stored_user(db)))
        await entered.wait()
        second = asyncio.create_task(google.refresh_for_access(db, await stored_user(db)))
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        release.set()
        assert google.google_access(await second)
        assert provider.await_count == 1
        assert not (await stored_user(db)).get("google_billing_lock")

    @pytest.mark.asyncio
    async def test_cancel_preserves_remaining_period_then_expiration_is_cached(
        self, db, config, provider, clock,
    ):
        subs, ent, products = snapshot()
        subs[0]["auto_renewal_status"] = "will_not_renew"
        provider.return_value = subs, ent, products
        await google.reconcile(db, "buyer")
        user = await stored_user(db)
        assert user["google_subscription"]["cancel_at_period_end"]
        assert (await billing.build_status_payload(user, db))["plan"] == "family_plan"
        clock[0] = user["google_subscription"]["access_until"] + timedelta(seconds=1)
        provider.return_value = snapshot(status="expired", access=False)
        for _ in range(10):
            assert (await billing.build_status_payload(await stored_user(db), db))["plan"] == "free"
        assert provider.await_count == 2
        assert not google.google_access(await stored_user(db))

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", ["expired", "revoked"])
    async def test_refund_or_revocation_uses_rest_not_event_claims(
        self, db, config, provider, monkeypatch, status,
    ):
        await google.reconcile(db, "buyer")
        monkeypatch.setattr(google.time, "time", lambda: 2000000000)
        raw, auth, signature = signed()
        await google.receive_webhook(db, raw, auth, signature)
        provider.return_value = snapshot(status=status, access=False)
        await google.sweep(db)
        assert not google.google_access(await stored_user(db))
        assert await db.google_billing_events.count_documents({"done": True}) == 1

    @pytest.mark.asyncio
    async def test_duplicate_out_of_order_events_coalesce_to_one_authoritative_snapshot(
        self, db, config, provider, monkeypatch,
    ):
        monkeypatch.setattr(google.time, "time", lambda: 2000000000)
        for number, kind in enumerate(["EXPIRATION", "RENEWAL", "CANCELLATION"]):
            event = {"id": f"evt-{number}", "app_id": "app_test", "app_user_id": "opaque-id",
                     "environment": "PRODUCTION", "type": kind, "event_timestamp_ms": 1}
            raw, auth, signature = signed(event)
            await google.receive_webhook(db, raw, auth, signature)
            await google.receive_webhook(db, raw, auth, signature)
        await google.sweep(db)
        assert provider.await_count == 1
        assert google.google_access(await stored_user(db))
        assert await db.google_billing_events.count_documents({"done": True}) == 3
        assert await db.google_purchase_owners.count_documents({}) == 2

    @pytest.mark.asyncio
    async def test_failure_cannot_corrupt_grant_and_worker_recovers(
        self, db, config, provider, clock,
    ):
        old = await expired_mirror(db)
        await db.users.update_one({"id": "buyer"}, {"$set": {"google_billing_next_check": google.now()}})
        provider.side_effect = HTTPException(503, "Synthetic provider outage")
        await google.sweep(db)
        assert (await stored_user(db))["google_subscription"] == old
        assert (await stored_user(db))["google_billing_next_check"] <= google.now() + timedelta(seconds=30)
        clock[0] += timedelta(seconds=31)
        provider.side_effect = None
        provider.return_value = snapshot()
        await google.sweep(db)
        assert google.google_access(await stored_user(db))
        assert provider.await_count == 2

    @pytest.mark.asyncio
    async def test_wrong_purchaser_cannot_replace_existing_verified_mirror(self, db, config, provider):
        old = await expired_mirror(db)
        provider.return_value = snapshot(purchaser="other-opaque")
        with pytest.raises(HTTPException) as exc:
            await google.refresh_for_access(db, await stored_user(db))
        assert exc.value.status_code == 409 or exc.value.status_code == 503
        assert (await stored_user(db))["google_subscription"] == old
        assert not (await db.users.find_one({"id": "other"})).get("google_subscription")

    @pytest.mark.asyncio
    async def test_family_change_during_verification_fences_publication(self, db, config, provider):
        await expired_mirror(db)
        before = copy.deepcopy(await stored_user(db))
        async def move(_):
            await db.users.update_one({"id": "buyer"}, {"$set": {"family_group_id": "other-family"}})
            return snapshot()
        provider.side_effect = move
        with pytest.raises(HTTPException):
            await google.refresh_for_access(db, before)
        assert (await stored_user(db))["google_subscription"] == before["google_subscription"]
        assert not await billing.group_is_paid(db, "family")

    @pytest.mark.asyncio
    async def test_sandbox_needs_both_allowlists_even_at_expired_boundary(
        self, db, config, provider, monkeypatch,
    ):
        monkeypatch.setenv("GOOGLE_BILLING_ENVIRONMENT", "sandbox")
        monkeypatch.setenv("GOOGLE_BILLING_TEST_USER_IDS", "buyer")
        monkeypatch.setenv("GOOGLE_BILLING_TEST_FAMILY_IDS", "not-this-family")
        await expired_mirror(db)
        assert not await billing.group_is_paid(db, "family")
        provider.assert_not_awaited()
        assert not google.purchases_enabled(await stored_user(db))

    @pytest.mark.asyncio
    async def test_stripe_family_never_waits_on_google_and_stripe_fields_never_change(
        self, db, config, provider,
    ):
        await expired_mirror(db)
        stripe = {"plan": "family_plan", "status": "active",
                  "stripe_customer_id": "synthetic-customer", "stripe_subscription_id": "synthetic-sub",
                  "cancel_at_period_end": False}
        await db.users.update_one({"id": "other"}, {"$set": {
            "family_group_id": "family", "subscription": stripe,
        }})
        provider.side_effect = AssertionError("Stripe family must not need Google")
        assert await billing.group_is_paid(db, "family")
        assert await billing.get_member_limit_for_group(db, await stored_user(db)) == math.inf
        assert (await billing.build_status_payload(await stored_user(db), db))["plan"] == "family_plan"
        assert (await db.users.find_one({"id": "other"}))["subscription"] == stripe
        provider.assert_not_awaited()
        assert not (await db.users.find_one({"id": "other"})).get("google_subscription")

    @pytest.mark.asyncio
    async def test_inbox_outage_coalesces_and_retries_without_duplicate_requests(
        self, db, config, provider, clock,
    ):
        for i in range(20):
            await db.google_billing_events.insert_one({
                "_id": f"event-{i}", "app_user_id": "opaque-id", "done": False,
                "next_attempt": google.now(), "attempts": 0,
            })
        provider.side_effect = HTTPException(503, "Synthetic outage")
        await google.sweep(db)
        assert provider.await_count == 1
        assert await db.google_billing_events.count_documents({"done": False, "attempts": 1}) == 20
        clock[0] += timedelta(seconds=31)
        provider.side_effect = None
        provider.return_value = snapshot()
        await google.sweep(db)
        assert provider.await_count == 2
        assert await db.google_billing_events.count_documents({"done": True}) == 20


@pytest.mark.parametrize("seconds", [1, 10, 30, 60, 300, 86400])
def test_worker_scheduling_tracks_expiry_without_busy_loop(config, seconds):
    at = google.now()
    due = google.next_check({"access_until": at + timedelta(seconds=seconds)}, at)
    assert at + timedelta(seconds=5) <= due <= at + timedelta(minutes=5)
    assert due <= at + timedelta(seconds=seconds + 4)


@pytest.mark.parametrize("corruption", ["authorization", "body", "old", "future", "duplicate", "nonhex"])
def test_webhook_rejects_bad_auth_tamper_replay_and_malformed_signatures(config, corruption):
    raw, auth, signature = signed()
    if corruption == "authorization":
        auth = "Bearer wrong"
    elif corruption == "body":
        raw += b" "
    elif corruption == "old":
        raw, auth, signature = signed(stamp=1999999600)
    elif corruption == "future":
        raw, auth, signature = signed(stamp=2000000400)
    elif corruption == "duplicate":
        signature += ",t=2000000000"
    else:
        signature = "t=2000000000,v1=" + "x" * 64
    with pytest.raises(HTTPException) as exc:
        google.verify_webhook(raw, auth, signature, timestamp=2000000000)
    assert exc.value.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("event", [None, [], "invalid", {"id": []},
                                    {"id": "evt", "app_id": "app_test", "environment": []}])
async def test_authenticated_malformed_events_never_touch_db(config, monkeypatch, event):
    monkeypatch.setattr(google.time, "time", lambda: 2000000000)
    raw = json.dumps({"event": event}).encode()
    digest = hmac.new(b"synthetic-hook-signing", b"2000000000." + raw, hashlib.sha256).hexdigest()
    with pytest.raises(HTTPException) as exc:
        await google.receive_webhook(SimpleNamespace(), raw, "Bearer synthetic-hook-auth",
                                     f"t=2000000000,v1={digest}")
    assert exc.value.status_code == 400


def test_webhook_allows_standard_signature_whitespace(config):
    raw, auth, signature = signed()
    google.verify_webhook(raw, auth, signature.replace(",", ", "), timestamp=2000000000)


def test_all_external_plan_decisions_use_async_billing_boundaries():
    """Pure helpers cannot do network IO; no server endpoint calls them directly."""
    import ast
    from pathlib import Path
    tree = ast.parse((Path(google.__file__).parent / "server.py").read_text())
    calls = [n.func.attr for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and isinstance(n.func.value, ast.Name) and n.func.value.id == "billing"]
    assert not {"is_paid", "plan_for_user", "google_access", "get_member_limit"} & set(calls)


@pytest.mark.asyncio
async def test_real_sos_handler_does_not_wait_for_billing(sos, config, monkeypatch):
    """Actual SOS handler, mocked DB/fanout; no SOS is sent to a device."""
    unavailable = AsyncMock(side_effect=AssertionError("SOS must never consult billing"))
    monkeypatch.setattr(google.RevenueCat, "snapshot", unavailable)
    monkeypatch.setattr(billing, "get_member_limit_for_group", unavailable)
    monkeypatch.setattr(google, "refresh_for_access", unavailable)
    result = await asyncio.wait_for(
        server.trigger_sos(server.SOSRequest(), sos.current), timeout=1,
    )
    await asyncio.gather(*list(server._BG_TASKS))
    assert result["ok"] is True
    assert sos.push.await_count == 2
    unavailable.assert_not_awaited()
