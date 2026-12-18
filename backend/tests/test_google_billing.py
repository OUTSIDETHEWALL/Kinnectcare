"""Synthetic billing tests. Store reads mocked; integration uses owned loopback Mongo."""
import asyncio
import copy
import hashlib
import hmac
import json
import os
import pathlib
import sys
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException, Request
from motor.motor_asyncio import AsyncIOMotorClient

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import billing
import google_billing as google
import google_billing_routes
from test_email_links_mongo_integration import local_replica


@pytest.fixture(autouse=True)
def config(monkeypatch):
    assert pathlib.Path(billing.__file__).resolve().parent == pathlib.Path(google.__file__).resolve().parent
    for key, value in {
        "GOOGLE_BILLING_ENABLED": "true",
        "GOOGLE_BILLING_RECONCILIATION_ENABLED": "true",
        "GOOGLE_BILLING_PURCHASES_ENABLED": "true",
        "GOOGLE_BILLING_ORIGINAL_OWNER_CONFIRMED": "true",
        "REVENUECAT_PROJECT_ID": "proj_test",
        "REVENUECAT_GOOGLE_APP_ID": "app_test",
        "REVENUECAT_SECRET_API_KEY": "synthetic-not-a-credential",
        "REVENUECAT_ENTITLEMENT_ID": "ent_test",
        "GOOGLE_MONTHLY_PRODUCT": "family_plan:monthly",
        "GOOGLE_ANNUAL_PRODUCT": "family_plan:annual",
        "GOOGLE_BILLING_ENVIRONMENT": "production",
        "REVENUECAT_WEBHOOK_AUTH": "Bearer synthetic-hook-auth",
        "REVENUECAT_WEBHOOK_SIGNING_SECRET": "synthetic-hook-signing",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("GOOGLE_BILLING_EMERGENCY_ACCESS_DISABLED", raising=False)
    monkeypatch.delenv("GOOGLE_BILLING_TEST_USER_IDS", raising=False)
    monkeypatch.delenv("GOOGLE_BILLING_TEST_FAMILY_IDS", raising=False)
    monkeypatch.setattr(billing, "is_configured", lambda: False)
    return google.settings()


def snapshot(purchaser="opaque-id", status="active", access=True, interval="month", environment="production"):
    at = google.now()
    sub = {
        "id": "sub_test", "customer_id": purchaser, "original_customer_id": purchaser,
        "store": "play_store", "environment": environment, "product_id": "prod_test",
        "store_subscription_identifier": "GPA.0000-1111-2222-33333..2",
        "ownership": "purchased", "gives_access": access, "status": status,
        "pending_payment": status in ("incomplete", "in_grace_period"),
        "ends_at": (at + timedelta(days=30)).timestamp() * 1000,
        "current_period_ends_at": (at + timedelta(days=30)).timestamp() * 1000,
        "auto_renewal_status": "will_renew",
        "entitlements": {"items": [{"id": "ent_test"}]},
    }
    ent = {"entitlement_id": "ent_test", "expires_at": (at + timedelta(days=30)).timestamp() * 1000}
    prod = {"app_id": "app_test", "store_identifier": "family_plan:" + ("monthly" if interval == "month" else "annual")}
    return [sub], [ent], {"prod_test": prod}


@pytest.mark.parametrize("interval", ["month", "year"])
def test_verified_google_entitlement(config, interval):
    grant, chains = google.projection(config, "opaque-id", *snapshot(interval=interval))
    assert google.google_access({"google_subscription": grant})
    assert grant["interval"] == interval
    assert "order:GPA.0000-1111-2222-33333" in chains


@pytest.mark.parametrize("status", ["incomplete", "in_billing_retry", "paused", "expired"])
def test_non_access_lifecycle_never_grants(config, status):
    grant, _ = google.projection(config, "opaque-id", *snapshot(status=status, access=False))
    assert not google.google_access({"google_subscription": grant})
    assert grant["status"] == status


def test_grace_uses_subscription_specific_short_verification_lease(config):
    at = google.now()
    subs, ent, products = snapshot(status="in_grace_period")
    subs[0]["ends_at"] = (google.now() - timedelta(minutes=1)).timestamp() * 1000
    ent[0]["expires_at"] = (google.now() + timedelta(days=2)).timestamp() * 1000
    grant, _ = google.projection(config, "opaque-id", subs, ent, products, at=at)
    assert google.google_access({"google_subscription": grant})
    assert grant["access_until"] == at + timedelta(minutes=5)
    assert grant["subscription_id"] == subs[0]["id"]
    assert grant["verification_mode"] == "subscription_grace_lease"
    assert not google.google_access({"google_subscription": grant}, grant["access_until"])


@pytest.mark.parametrize("extra_expiry_days", [0, 365, 3650])
def test_other_entitlements_cannot_shorten_or_extend_google_grace(config, extra_expiry_days):
    at = google.now()
    subs, ent, products = snapshot(status="in_grace_period")
    subs[0]["ends_at"] = (at - timedelta(hours=1)).timestamp() * 1000
    ent[0]["expires_at"] = (at + timedelta(days=extra_expiry_days)).timestamp() * 1000
    grant, _ = google.projection(config, "opaque-id", subs, ent, products, at=at)
    assert grant["access_until"] == at + timedelta(minutes=5)
    subs[0]["gives_access"] = False
    revoked, _ = google.projection(config, "opaque-id", subs, ent, products, at=at)
    assert not google.google_access({"google_subscription": revoked})


def test_switches_preserve_verified_google_and_stripe_until_emergency_revocation(config, monkeypatch):
    grant, _ = google.projection(config, "opaque-id", *snapshot())
    user = {"id": "buyer", "family_group_id": "family", "google_subscription": grant}
    monkeypatch.setenv("GOOGLE_BILLING_TEST_USER_IDS", "buyer")
    monkeypatch.setenv("GOOGLE_BILLING_TEST_FAMILY_IDS", "family")
    assert google.purchases_enabled(user)
    for switch in ("GOOGLE_BILLING_PURCHASES_ENABLED", "GOOGLE_BILLING_RECONCILIATION_ENABLED", "GOOGLE_BILLING_ENABLED"):
        monkeypatch.setenv(switch, "false")
        assert not google.purchases_enabled(user)
        assert google.google_access(user)
        assert billing.plan_for_user(user) == "family_plan"
    monkeypatch.setenv("GOOGLE_BILLING_EMERGENCY_ACCESS_DISABLED", "true")
    assert not google.google_access(user)
    assert billing.plan_for_user(user) == "free"
    user["subscription"] = {"plan": "family_plan", "status": "active"}
    assert billing.plan_for_user(user) == "family_plan"


def test_empty_verified_lookup_is_not_purchase_ownership(config):
    grant, _ = google.projection(config, "opaque-id", [], [], {})
    assert not google.owns_purchase({"google_subscription": grant})


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["cancel", "resume"])
@pytest.mark.parametrize("account,provider,status", [
    ("google", None, 409), ("google", "google_play", 409), ("google", "stripe", 409),
    ("stripe", None, 200), ("stripe", "stripe", 200),
    ("dual", None, 409), ("dual", "google_play", 409), ("dual", "stripe", 200),
])
async def test_real_management_routes_are_provider_aware(config, monkeypatch, route, account, provider, status):
    # Mount actual legacy routes; mock only authentication, DB and Stripe I/O.
    import server
    grant, _ = google.projection(config, "opaque-id", *snapshot())
    user = {"id": "buyer"}
    if account in ("google", "dual"):
        user["google_subscription"] = grant
    if account in ("stripe", "dual"):
        user["subscription"] = {"plan": "family_plan", "status": "active", "stripe_subscription_id": "stripe-owned"}
    db = SimpleNamespace(users=SimpleNamespace(find_one=AsyncMock(return_value=user), update_one=AsyncMock()))
    monkeypatch.setattr(server, "db", db)
    monkeypatch.setattr(billing, "is_configured", lambda: True)
    modify = MagicMock(return_value={"status": "active", "current_period_end": 2000000000})
    monkeypatch.setattr(billing.stripe.Subscription, "modify", modify)
    monkeypatch.setattr(billing, "build_status_payload", AsyncMock(return_value={"plan": "family_plan"}))
    app = FastAPI()
    for candidate in server.app.routes:
        if candidate.path == f"/api/billing/{route}":
            app.add_api_route(candidate.path, candidate.endpoint, methods=["POST"])
    assert app.router.routes[-1].path == f"/api/billing/{route}"
    async def current():
        return user
    app.dependency_overrides[server.get_current_user] = current
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test.invalid") as http:
        result = await http.post(f"/api/billing/{route}", json={} if provider is None else {"provider": provider})
    assert result.status_code == status, result.text
    if status != 200:
        modify.assert_not_called()
        db.users.update_one.assert_not_awaited()
        assert "Google Play" in result.json()["detail"]
    else:
        modify.assert_called_once_with("stripe-owned", cancel_at_period_end=route == "cancel")
        result_key = "cancelled" if route == "cancel" else "resumed"
        assert result.json()[result_key] is True
        for call in db.users.update_one.await_args_list:
            assert all(k.startswith("subscription.") for k in call.args[1]["$set"])
        if account == "dual":
            assert google.google_access(user)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", [billing.cancel_subscription_at_period_end, billing.resume_subscription])
async def test_unavailable_stripe_never_claims_success_or_rewrites_access(config, action):
    db = SimpleNamespace(users=SimpleNamespace(update_one=AsyncMock()))
    user = {"id": "buyer", "subscription": {"stripe_subscription_id": "owned"}}
    with pytest.raises(HTTPException) as exc:
        await action(db, user)
    assert exc.value.status_code == 503
    db.users.update_one.assert_not_awaited()


def test_cancellation_preserves_paid_period(config):
    subs, ent, products = snapshot()
    subs[0]["auto_renewal_status"] = "will_not_renew"
    grant, _ = google.projection(config, "opaque-id", subs, ent, products)
    assert grant["cancel_at_period_end"] is True
    assert google.google_access({"google_subscription": grant})


@pytest.mark.parametrize("field,value", [
    ("customer_id", "attacker"), ("original_customer_id", "attacker"), ("ownership", "family_shared"),
])
def test_cross_account_and_store_sharing_rejected(config, field, value):
    subs, ent, products = snapshot()
    subs[0][field] = value
    with pytest.raises(HTTPException) as exc:
        google.projection(config, "opaque-id", subs, ent, products)
    assert exc.value.status_code == 409


@pytest.mark.parametrize("change", ["wrong_app", "unknown_product", "other_store", "sandbox", "missing_entitlement"])
def test_wrong_source_cannot_grant(config, change):
    subs, ent, products = snapshot()
    if change == "wrong_app":
        products["prod_test"]["app_id"] = "another_app"
    elif change == "unknown_product":
        products["prod_test"]["store_identifier"] = "unapproved"
    elif change == "other_store":
        subs[0]["store"] = "stripe"
    elif change == "sandbox":
        subs[0]["environment"] = "sandbox"
    else:
        subs[0]["entitlements"] = {"items": []}
    grant, _ = google.projection(config, "opaque-id", subs, ent, products)
    assert not google.google_access({"google_subscription": grant})


def test_sandbox_requires_both_approved_user_and_family(config, monkeypatch):
    grant, _ = google.projection(config, "opaque-id", *snapshot())
    grant["environment"] = "sandbox"
    user = {"id": "tester", "family_group_id": "test-family", "google_subscription": grant}
    assert not google.google_access(user)
    monkeypatch.setenv("GOOGLE_BILLING_TEST_USER_IDS", "tester")
    assert not google.google_access(user)
    monkeypatch.setenv("GOOGLE_BILLING_TEST_FAMILY_IDS", "test-family")
    assert google.google_access(user)
    user["family_group_id"] = "real-family"
    assert not google.google_access(user)


@pytest.mark.parametrize("environment", ["sandbox", "production"])
@pytest.mark.parametrize("users,families,expected", [
    ("", "", False),
    ("buyer", "", False),
    ("", "family", False),
    ("other", "family", False),
    ("buyer", "other-family", False),
    ("buyer", "family", True),
    (" other, buyer, ", " other-family, family, ", True),
])
def test_checkout_requires_both_test_allowlists_in_every_environment(
    config, monkeypatch, environment, users, families, expected,
):
    monkeypatch.setenv("GOOGLE_BILLING_ENVIRONMENT", environment)
    monkeypatch.setenv("GOOGLE_BILLING_TEST_USER_IDS", users)
    monkeypatch.setenv("GOOGLE_BILLING_TEST_FAMILY_IDS", families)
    user = {"id": "buyer", "family_group_id": "family"}
    assert google.purchases_enabled(user) is expected
    assert google.controls(user)["purchases_enabled"] is expected
    # Missing authentication context is never global purchase authorization.
    assert google.controls()["purchases_enabled"] is False
    assert google.purchases_enabled({"id": "buyer"}) is False
    assert google.purchases_enabled({"family_group_id": "family"}) is False
    assert google.purchases_enabled({"id": "", "family_group_id": ""}) is False


def test_checkout_approval_does_not_revoke_existing_production_grants(config, monkeypatch):
    grant, _ = google.projection(config, "opaque-id", *snapshot())
    user = {"id": "buyer", "family_group_id": "family", "google_subscription": grant}
    assert not google.controls(user)["purchases_enabled"]
    assert google.google_access(user)
    assert billing.plan_for_user(user) == "family_plan"
    user["subscription"] = {"plan": "family_plan", "status": "active"}
    user.pop("google_subscription")
    assert billing.plan_for_user(user) == "family_plan"


def test_activation_and_restore_confirmation_fail_closed(config, monkeypatch):
    monkeypatch.delenv("GOOGLE_BILLING_ENABLED")
    with pytest.raises(HTTPException):
        google.settings()
    monkeypatch.setenv("GOOGLE_BILLING_ENABLED", "true")
    monkeypatch.delenv("GOOGLE_BILLING_ORIGINAL_OWNER_CONFIRMED")
    with pytest.raises(HTTPException):
        google.settings()


def signed(event=None, stamp=2000000000):
    event = event or {"id": "event-test", "app_id": "app_test", "app_user_id": "opaque-id",
                      "environment": "PRODUCTION", "type": "RENEWAL"}
    raw = json.dumps({"event": event}).encode()
    digest = hmac.new(b"synthetic-hook-signing", str(stamp).encode() + b"." + raw, hashlib.sha256).hexdigest()
    return raw, "Bearer synthetic-hook-auth", f"t={stamp},v1={digest}"


def test_hmac_accepts_raw_signed_body_and_rejects_tamper(config):
    raw, auth, signature = signed()
    google.verify_webhook(raw, auth, signature, timestamp=2000000000)
    for body, header, sig, stamp in [
        (raw + b" ", auth, signature, 2000000000),
        (raw, "wrong", signature, 2000000000),
        (raw, auth, signature, 2000000400),
        (raw, auth, "broken", 2000000000),
    ]:
        with pytest.raises(HTTPException) as exc:
            google.verify_webhook(body, header, sig, timestamp=stamp)
        assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_api_unknown_customer_is_empty_but_auth_failure_never_revokes(config, monkeypatch):
    class FakeClient:
        status = 404
        def __init__(self, **kwargs):
            assert kwargs["follow_redirects"] is False
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def get(self, url, headers):
            assert url.startswith("https://api.revenuecat.com/v2/projects/proj_test/")
            assert headers["Authorization"] == "Bearer synthetic-not-a-credential"
            return type("Response", (), {"status_code": self.status})()
    monkeypatch.setattr(google.httpx, "AsyncClient", FakeClient)
    client = google.RevenueCat(config)
    assert await client.snapshot("opaque-id") == ([], [], {})
    FakeClient.status = 401
    with pytest.raises(HTTPException) as exc:
        await client.snapshot("opaque-id")
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_provider_pagination_cannot_redirect_secrets(config):
    with pytest.raises(HTTPException):
        await google.RevenueCat(config).get("https://attacker.invalid/steal")


@pytest.mark.asyncio
async def test_optional_worker_retries_initialization_failure_without_running_sweep(config, monkeypatch):
    users = SimpleNamespace(create_index=AsyncMock(side_effect=RuntimeError("Synthetic index failure")))
    fake_db = SimpleNamespace(users=users)
    sweep = AsyncMock()
    sleep = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(google, "sweep", sweep)
    monkeypatch.setattr(google.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await google.worker(fake_db)
    users.create_index.assert_awaited_once()
    sweep.assert_not_awaited()
    sleep.assert_awaited_once_with(30)


RUN_MONGO = pytest.mark.skipif(os.getenv("KINNSHIP_RUN_LOCAL_MONGO_TESTS") != "1",
                               reason="Explicit opt-in for disposable Mongo integration")


@pytest_asyncio.fixture
async def db(local_replica):
    client = AsyncIOMotorClient(local_replica, tz_aware=True)
    name = "disposable_google_" + google.uuid.uuid4().hex
    database = client[name]
    await database.users.insert_many([
        {"id": "buyer", "family_group_id": "family", "google_billing_id": "opaque-id"},
        {"id": "other", "family_group_id": "other-family", "google_billing_id": "other-opaque"},
    ])
    await database.users.create_index("google_billing_id", unique=True, sparse=True)
    try:
        yield database
    finally:
        await client.drop_database(name)
        client.close()


@RUN_MONGO
class TestMongoBilling:
    @pytest.mark.asyncio
    async def test_status_and_identity_agree_on_tester_scoped_checkout(self, db, config, monkeypatch):
        monkeypatch.setenv("GOOGLE_BILLING_TEST_USER_IDS", "buyer")
        monkeypatch.setenv("GOOGLE_BILLING_TEST_FAMILY_IDS", "family")
        app = FastAPI()

        async def current(request: Request):
            user = await db.users.find_one({"id": request.headers.get("x-test-user")})
            if not user:
                raise HTTPException(401, "Sign in")
            return user

        app.include_router(google_billing_routes.router(db, current), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test.invalid") as http:
            for user_id, expected in [("buyer", True), ("other", False)]:
                user = await db.users.find_one({"id": user_id})
                status = await billing.build_status_payload(user, db)
                assert status["google_billing"]["purchases_enabled"] is expected
                response = await http.post("/api/billing/google/identity", json={},
                                           headers={"x-test-user": user_id})
                assert response.status_code == 200
                assert response.json()["purchases_enabled"] is expected
                assert response.json()["can_purchase"] is expected
            # Moving out of the approved family fences the next identity check.
            await db.users.update_one({"id": "buyer"}, {"$set": {"family_group_id": "other-family"}})
            response = await http.post("/api/billing/google/identity", json={},
                                       headers={"x-test-user": "buyer"})
            assert response.json()["can_purchase"] is False
            # A live Stripe grant is neither modified nor made purchasable.
            stripe = {"plan": "family_plan", "status": "active", "stripe_subscription_id": "sub_synthetic"}
            await db.users.update_one({"id": "buyer"}, {"$set": {
                "family_group_id": "family", "subscription": stripe,
            }})
            response = await http.post("/api/billing/google/identity", json={},
                                       headers={"x-test-user": "buyer"})
            assert response.json()["can_purchase"] is False
            status = await billing.build_status_payload(await db.users.find_one({"id": "buyer"}), db)
            assert status["plan"] == "family_plan"
            assert status["billing_provider"] == "stripe"
            assert (await db.users.find_one({"id": "buyer"}))["subscription"] == stripe

    @pytest.mark.asyncio
    async def test_reconcile_and_revoke_do_not_modify_stripe(self, db, config):
        stripe = {"plan": "family_plan", "status": "active", "stripe_subscription_id": "sub_stripe"}
        await db.users.update_one({"id": "buyer"}, {"$set": {"subscription": stripe}})
        client = type("Fake", (), {"snapshot": AsyncMock(return_value=snapshot())})()
        await google.reconcile(db, "buyer", client)
        user = await db.users.find_one({"id": "buyer"})
        assert user["subscription"] == stripe
        assert billing.plan_for_user(user) == "family_plan"
        assert await billing.group_is_paid(db, "family")
        client.snapshot.return_value = snapshot(status="expired", access=False)
        await google.reconcile(db, "buyer", client)
        user = await db.users.find_one({"id": "buyer"})
        assert user["subscription"] == stripe
        assert not google.google_access(user)
        assert billing.plan_for_user(user) == "family_plan"

    @pytest.mark.asyncio
    async def test_stripe_event_updates_cannot_erase_google_grant(self, db, config):
        client = type("Fake", (), {"snapshot": AsyncMock(return_value=snapshot())})()
        await google.reconcile(db, "buyer", client)
        await billing.apply_subscription_to_user(db, "buyer", "cus_test", {
            "id": "sub_stripe", "status": "canceled",
        })
        assert billing.plan_for_user(await db.users.find_one({"id": "buyer"})) == "family_plan"
        await billing.revert_user_to_free_by_customer(db, "cus_test")
        assert billing.plan_for_user(await db.users.find_one({"id": "buyer"})) == "family_plan"

    @pytest.mark.asyncio
    async def test_immutable_ownership_blocks_even_changed_provider_claim(self, db, config):
        client = type("Fake", (), {"snapshot": AsyncMock(return_value=snapshot())})()
        await google.reconcile(db, "buyer", client)
        client.snapshot.return_value = snapshot(purchaser="other-opaque")
        with pytest.raises(HTTPException) as exc:
            await google.reconcile(db, "other", client)
        assert exc.value.status_code == 409
        assert not (await db.users.find_one({"id": "other"})).get("google_subscription")
        assert not (await db.users.find_one({"id": "other"})).get("google_billing_lock")

    @pytest.mark.asyncio
    async def test_concurrent_reconciles_are_serialized_and_stale_lease_cannot_publish(self, db, config):
        entered, release = asyncio.Event(), asyncio.Event()
        async def blocked(_):
            entered.set()
            await release.wait()
            return snapshot()
        client = type("Fake", (), {"snapshot": staticmethod(blocked)})()
        pending = asyncio.create_task(google.reconcile(db, "buyer", client))
        await entered.wait()
        with pytest.raises(HTTPException) as exc:
            await google.reconcile(db, "buyer", client)
        assert exc.value.status_code == 409
        await db.users.update_one({"id": "buyer"}, {"$set": {
            "google_billing_lock": {"token": "new-owner", "until": google.now() + timedelta(minutes=2)},
        }})
        release.set()
        with pytest.raises(HTTPException):
            await pending
        user = await db.users.find_one({"id": "buyer"})
        assert "google_subscription" not in user
        assert user["google_billing_lock"]["token"] == "new-owner"

    @pytest.mark.asyncio
    async def test_group_paid_query_does_not_stop_at_fifty(self, db, config):
        await db.users.insert_many([{"id": f"old-{i}", "family_group_id": "large",
                                    "subscription": {"plan": "family_plan", "status": "canceled"}}
                                   for i in range(55)])
        grant, _ = google.projection(config, "opaque-id", *snapshot())
        await db.users.insert_one({"id": "last", "family_group_id": "large", "google_subscription": grant})
        assert await billing.group_is_paid(db, "large")

    @pytest.mark.asyncio
    async def test_routes_reject_spoofing_and_duplicate_purchase(self, db, config, monkeypatch):
        app = FastAPI()
        async def current(request: Request):
            user = await db.users.find_one({"id": request.headers.get("x-test-user")})
            if not user:
                raise HTTPException(401, "Sign in")
            return user
        app.include_router(google_billing_routes.router(db, current), prefix="/api")
        grant, _ = google.projection(config, "opaque-id", *snapshot())
        await db.users.update_one({"id": "buyer"}, {"$set": {"google_subscription": grant}})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test.invalid") as http:
            response = await http.post("/api/billing/google/identity", json={})
            assert response.status_code == 401
            response = await http.post("/api/billing/google/identity", json={}, headers={"x-test-user": "buyer"})
            assert response.json()["can_purchase"] is False
            for route in ("identity", "reconcile"):
                response = await http.post("/api/billing/google/" + route,
                                           json={"app_user_id": "opaque-id", "user_id": "buyer"},
                                           headers={"x-test-user": "other"})
                assert response.status_code == 422
            # A family beneficiary must not be offered another subscription.
            await db.users.update_one({"id": "other"}, {"$set": {"family_group_id": "family"}})
            response = await http.post("/api/billing/google/identity", json={}, headers={"x-test-user": "other"})
            assert response.json()["can_purchase"] is False

    @pytest.mark.asyncio
    async def test_purchase_pause_still_allows_identity_bound_recovery_and_retains_existing_access(self, db, config, monkeypatch):
        monkeypatch.setenv("GOOGLE_BILLING_PURCHASES_ENABLED", "false")
        client = type("Fake", (), {"snapshot": AsyncMock(return_value=snapshot())})()
        monkeypatch.setattr(google, "RevenueCat", lambda config: client)
        app = FastAPI()
        async def current():
            return await db.users.find_one({"id": "buyer"})
        app.include_router(google_billing_routes.router(db, current), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test.invalid") as http:
            binding = await http.post("/api/billing/google/identity", json={})
            assert binding.status_code == 200
            assert binding.json()["can_purchase"] is False
            assert binding.json()["purchases_enabled"] is False
            restored = await http.post("/api/billing/google/reconcile", json={})
            assert restored.status_code == 200
            assert restored.json()["plan"] == "family_plan"
            assert restored.json()["google_billing"]["purchases_enabled"] is False
            mirror = (await db.users.find_one({"id": "buyer"}))["google_subscription"]
            monkeypatch.setenv("GOOGLE_BILLING_RECONCILIATION_ENABLED", "false")
            stopped = await http.post("/api/billing/google/reconcile", json={})
            assert stopped.status_code == 503
            assert (await db.users.find_one({"id": "buyer"}))["google_subscription"] == mirror
            assert await billing.group_is_paid(db, "family")

    @pytest.mark.asyncio
    async def test_paused_reconciliation_still_queues_authenticated_lifecycle_events(self, db, config, monkeypatch):
        monkeypatch.setenv("GOOGLE_BILLING_RECONCILIATION_ENABLED", "false")
        monkeypatch.setattr(google.time, "time", lambda: 2000000000)
        raw, auth, signature = signed()
        await google.receive_webhook(db, raw, auth, signature)
        assert await db.google_billing_events.count_documents({"done": False}) == 1
        assert not (await db.users.find_one({"id": "buyer"})).get("google_subscription")

    @pytest.mark.asyncio
    async def test_webhook_inbox_deduplicates_and_does_not_persist_attributes(self, db, config, monkeypatch):
        monkeypatch.setattr(google.time, "time", lambda: 2000000000)
        event = {"id": "evt", "app_id": "app_test", "app_user_id": "opaque-id",
                 "environment": "PRODUCTION", "type": "RENEWAL",
                 "subscriber_attributes": {"sensitive": "must-not-store"}}
        raw, auth, signature = signed(event)
        await google.receive_webhook(db, raw, auth, signature)
        await google.receive_webhook(db, raw, auth, signature)
        assert await db.google_billing_events.count_documents({}) == 1
        record = await db.google_billing_events.find_one({})
        assert "subscriber_attributes" not in record
        assert "must-not-store" not in str(record)
        assert not (await db.users.find_one({"id": "buyer"})).get("google_subscription")
        assert record["done"] is False

    @pytest.mark.asyncio
    async def test_inbox_retries_after_failure_and_reconciles_latest_state(self, db, config, monkeypatch):
        await db.google_billing_events.insert_one({
            "_id": "evt", "app_user_id": "opaque-id", "done": False,
            "next_attempt": google.now(), "attempts": 0,
        })
        mock = AsyncMock(side_effect=HTTPException(503, "Store down"))
        monkeypatch.setattr(google, "reconcile", mock)
        await google.sweep(db)
        event = await db.google_billing_events.find_one({})
        assert event["done"] is False and event["attempts"] == 1
        mock.side_effect = None
        await db.google_billing_events.update_one({}, {"$set": {"next_attempt": google.now()}})
        await google.sweep(db)
        assert (await db.google_billing_events.find_one({}))["done"] is True

    @pytest.mark.asyncio
    async def test_provider_failure_preserves_last_verified_state(self, db, config):
        grant, _ = google.projection(config, "opaque-id", *snapshot())
        await db.users.update_one({"id": "buyer"}, {"$set": {"google_subscription": grant}})
        client = type("Fake", (), {"snapshot": AsyncMock(side_effect=HTTPException(503, "Unavailable"))})()
        with pytest.raises(HTTPException):
            await google.reconcile(db, "buyer", client)
        assert google.google_access(await db.users.find_one({"id": "buyer"}))

    @pytest.mark.asyncio
    async def test_google_status_overlays_canceled_stripe_without_changing_storage(self, db, config):
        grant, _ = google.projection(config, "opaque-id", *snapshot())
        stripe = {"plan": "free", "status": "canceled", "stripe_subscription_id": "old_stripe"}
        await db.users.update_one({"id": "buyer"}, {"$set": {
            "subscription": stripe, "google_subscription": grant,
        }})
        user = await db.users.find_one({"id": "buyer"})
        payload = await billing.build_status_payload(user, db)
        assert payload["plan"] == "family_plan"
        assert payload["billing_provider"] == "google_play"
        assert payload["billing_providers"] == ["stripe", "google_play"]
        assert payload["paid_plan"] is None  # no invented localized Google price
        assert (await db.users.find_one({"id": "buyer"}))["subscription"] == stripe

    @pytest.mark.asyncio
    async def test_google_tier_status_clears_paid_plan_and_hides_canceled_stripe(self, db, config, monkeypatch):
        grant, _ = google.projection(config, "opaque-id", *snapshot())
        stripe = {"plan": "free", "status": "canceled", "stripe_subscription_id": "old_stripe"}
        await db.users.update_one({"id": "buyer"}, {"$set": {
            "subscription": stripe, "google_subscription": grant,
        }})
        user = await db.users.find_one({"id": "buyer"})
        tier_payload = {
            "available": True,
            "tier": "gold",
            "member_limit": 9,
            "member_count": 2,
            "over_capacity": False,
            "requires_review": False,
            "financial_state": "verified_paid",
            "is_sponsor": True,
            "can_purchase": False,
            "can_replace": True,
            "current_period_end": "2027-01-01T00:00:00+00:00",
            "paid_through": "2027-01-01T00:00:00+00:00",
            "cancel_at_period_end": False,
            "interval": "month",
            "owns_subscription": True,
            "billing_access": {"stage": "paid", "full_access": True},
        }
        import tier_billing_runtime as tiers
        monkeypatch.setattr(tiers, "status", AsyncMock(return_value=tier_payload))
        payload = await billing.build_status_payload(user, db)
        assert payload["plan"] == "family_plan"
        assert payload["plan_label"] == "Gold"
        assert payload["interval"] == "month"
        assert payload["billing_provider"] == "google_play"
        assert payload["billing_providers"] == ["google_play"]
        assert payload["paid_plan"] is None
        assert (await db.users.find_one({"id": "buyer"}))["subscription"] == stripe


@pytest.mark.asyncio
async def test_build_status_payload_google_tier_clears_paid_plan_and_hides_canceled_stripe(monkeypatch):
    """Always-running unit check: Google Play Silver/Gold tier overlay clears legacy paid_plan ($11.99)
    and omits canceled historical Stripe from billing_providers without mutating stored Stripe data."""
    class _FakeMembers:
        async def count_documents(self, _query):
            return 2

    class _FakeUsers:
        async def find_one(self, _query, *_args, **_kwargs):
            return None

    class _FakeDB:
        members = _FakeMembers()
        users = _FakeUsers()

    stripe_history = {"plan": "free", "status": "canceled", "stripe_subscription_id": "sub_canceled_test"}
    user_doc = {
        "id": "buyer-unit",
        "family_group_id": "fam-unit",
        "subscription": dict(stripe_history),
    }
    tier_payload = {
        "available": True,
        "tier": "gold",
        "member_limit": 9,
        "member_count": 2,
        "over_capacity": False,
        "requires_review": False,
        "financial_state": "verified_paid",
        "is_sponsor": True,
        "can_purchase": False,
        "can_replace": True,
        "current_period_end": "2027-01-01T00:00:00+00:00",
        "paid_through": "2027-01-01T00:00:00+00:00",
        "cancel_at_period_end": False,
        "interval": "month",
        "owns_subscription": True,
        "billing_access": {"stage": "paid", "full_access": True},
    }
    import tier_billing_runtime as tiers
    monkeypatch.setattr(billing, "group_is_paid", AsyncMock(return_value=False))
    monkeypatch.setattr(billing, "refresh_for_access", AsyncMock(return_value=user_doc))
    monkeypatch.setattr(google, "owns_purchase", lambda _u: True)
    monkeypatch.setattr(google.environments, "management_subscription", lambda _u: {"status": "expired"})
    monkeypatch.setattr(tiers, "status", AsyncMock(return_value=tier_payload))

    payload = await billing.build_status_payload(user_doc, _FakeDB())

    assert payload["plan"] == "family_plan"
    assert payload["plan_label"] == "Gold"
    assert payload["interval"] == "month"
    assert payload["billing_provider"] == "google_play"
    assert payload["billing_providers"] == ["google_play"]
    assert payload["paid_plan"] is None
    assert user_doc["subscription"] == stripe_history
