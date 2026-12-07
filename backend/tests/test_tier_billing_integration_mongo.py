"""Actual route/worker/admission integration on owned disposable Mongo only."""
import asyncio
import copy
import pathlib
import sys
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from fastapi import FastAPI, HTTPException, Request
import httpx
import pytest
import pytest_asyncio

import billing
import email_links
import google_billing as google
import google_billing_routes
import tier_billing_runtime as tiers
from test_google_billing import config
from test_tier_family_capacity_mongo import db, local_replica, pytestmark, row


@pytest_asyncio.fixture
async def setup(db, config, monkeypatch):
    at = google.now()
    monkeypatch.setenv("SILVER_GOLD_BILLING_ENABLED", "true")
    monkeypatch.setenv("GOOGLE_BILLING_TEST_USER_IDS", "owner")
    monkeypatch.setenv("GOOGLE_BILLING_TEST_FAMILY_IDS", "family")
    products = [
        {"tier": tier, "period": period, "store_identifier": f"synthetic_{tier}:{period}",
         "entitlement_id": f"synthetic_ent_{tier}", "package_id": f"{tier}_{period}"}
        for tier in ("silver", "gold") for period in ("month", "year")
    ]
    await db.billing_policy_state.insert_one({
        "id": "silver_gold_v1", "state": "active", "revision": 1,
        "activation_at": at - timedelta(hours=1), "environment": "production",
        "family_ids": ["family"], "products": products, "offering_id": "synthetic_tiers",
    })
    await db.users.update_one({"id": "owner"}, {"$set": {
        "google_billing_id": "rc-owner", "created_at": at - timedelta(days=10),
        "email": "owner@example.invalid", "full_name": "Synthetic Owner",
        "family_group_role": "owner",
    }})
    await db.family_groups.update_one({"id": "family"}, {"$set": {
        "invite_code": "KINN-TEST01", "name": "Synthetic family",
    }})
    async def authenticate(request: Request):
        account = request.headers.get("x-synthetic-account")
        user = await db.users.find_one({"id": account}) if account else None
        if not user:
            raise HTTPException(401, "Synthetic authentication required")
        return user
    app = FastAPI()
    app.include_router(google_billing_routes.router(db, authenticate), prefix="/api")
    return SimpleNamespace(db=db, app=app, auth=authenticate, at=at, monkeypatch=monkeypatch)


def snapshot(setup, tier="silver", period="month", *, grace=False, cancel=False, ends=None):
    end = ends or (setup.at + timedelta(days=30))
    sub = {
        "id": "synthetic-sub", "customer_id": "rc-owner", "original_customer_id": "rc-owner",
        "store": "play_store", "environment": "production", "product_id": "synthetic-product",
        "store_subscription_identifier": "GPA.synthetic-owner..1", "ownership": "purchased",
        "gives_access": True, "status": "in_grace_period" if grace else "active",
        "ends_at": (setup.at - timedelta(minutes=1) if grace else end).timestamp() * 1000,
        "current_period_ends_at": end.timestamp() * 1000,
        "auto_renewal_status": "will_not_renew" if cancel else "will_renew",
        "entitlements": {"items": [{"id": f"synthetic_ent_{tier}"}]},
    }
    return ([sub], [{"entitlement_id": f"synthetic_ent_{tier}", "expires_at": end.timestamp() * 1000}],
            {"synthetic-product": {"app_id": "app_test", "store_identifier": f"synthetic_{tier}:{period}"}})


def provider(setup, evidence):
    client = SimpleNamespace(snapshot=AsyncMock(return_value=evidence))
    setup.monkeypatch.setattr(google, "RevenueCat", lambda config: client)
    return client


async def expired_legacy(setup, *, account_id="owner"):
    await setup.db.users.update_one({"id": account_id}, {"$set": {
        "google_billing_id": "legacy-" + account_id,
        "google_subscription": {
            "verified": True, "has_purchase": True, "environment": "production",
            "product_identifier": "family_plan:monthly",
            "access_until": setup.at - timedelta(seconds=1),
            "checked_at": setup.at - timedelta(minutes=1),
        },
    }})


@pytest.mark.asyncio
@pytest.mark.parametrize("payer", ["owner", "other-payer"])
async def test_tier_enabled_legacy_renewal_preserves_unlimited_family_capacity(setup, payer):
    from test_google_billing import snapshot as legacy_snapshot
    if payer != "owner":
        await setup.db.users.insert_one({"id": payer, "family_group_id": "family"})
    await expired_legacy(setup, account_id=payer)
    client = provider(setup, legacy_snapshot(purchaser="legacy-" + payer))
    state = await tiers.status(setup.db, "owner")
    assert state["tier"] == "legacy_family_plan"
    assert state["member_limit"] is None
    assert client.snapshot.await_count == 1


@pytest.mark.asyncio
async def test_tier_enabled_legacy_boundary_outage_is_not_a_free_result(setup):
    await expired_legacy(setup)
    client = provider(setup, ([], [], {}))
    client.snapshot.side_effect = TimeoutError()
    with pytest.raises(HTTPException) as error:
        await tiers.status(setup.db, "owner")
    assert error.value.status_code == 503
    saved = await setup.db.users.find_one({"id": "owner"})
    assert saved["google_subscription"]["product_identifier"] == "family_plan:monthly"


@pytest.mark.asyncio
async def test_structural_legacy_boundary_waits_for_verification_instead_of_false_free(setup):
    await expired_legacy(setup)
    async def action(tx):
        result = await tiers.resolve(tx, "family")
        assert result["needs_verification"] is True
        before = await tiers.begin_growth(tx, "family")
        await tx.members.insert_one(row("synthetic-addition"))
        await tiers.finish_growth(tx, "family", before)
    import family_write_fence as fw
    with pytest.raises(HTTPException) as error:
        await fw.run(setup.db, ["family"], action)
    assert error.value.status_code == 503
    assert await setup.db.members.count_documents({"id": "synthetic-addition"}) == 0


async def confirmed_expiration(setup, *, trial=False):
    """Successful real Mongo projection, not a hand-written entitlement mirror."""
    for n in range(2):
        await setup.db.users.insert_one({"id": f"relative-{n}", "family_group_id": "family"})
    data = snapshot(setup)
    end = setup.at + timedelta(minutes=2)
    data[0][0]["ends_at"] = end.timestamp() * 1000
    data[0][0]["current_period_ends_at"] = end.timestamp() * 1000
    data[1][0]["expires_at"] = end.timestamp() * 1000
    data[0][0]["status"] = "trialing" if trial else "active"
    client = provider(setup, data)
    await google.reconcile(setup.db, "owner")
    data[0][0].update(status="expired", gives_access=False)
    data[1].clear()
    setup.monkeypatch.setattr(google, "now", lambda: end)
    setup.monkeypatch.setattr(tiers, "now", lambda: end)
    await google.reconcile(setup.db, "owner")
    return end, client


@pytest.mark.asyncio
async def test_confirmed_expiration_stages_gate_services_and_preserve_family_and_safety_records(setup):
    import billing_expiration as expiry
    end, _ = await confirmed_expiration(setup)
    await setup.db.alerts.insert_one({"id": "untouched", "type": "sos", "resolved": False,
                                     "family_group_id": "family", "owner_id": "owner", "member_id": "owner"})
    await setup.db.reminders.insert_one({"id": "kept-medication", "family_group_id": "family"})
    state = await tiers.status(setup.db, "owner")
    assert state["member_limit"] == 3 and state["financial_state"] == "courtesy"
    assert state["billing_access"]["full_access"]
    at = end + timedelta(days=7)
    setup.monkeypatch.setattr(tiers, "now", lambda: at)
    assert (await expiry.require_service(setup.db, "family", "new_sos"))["stage"] == "sos_only"
    with pytest.raises(HTTPException) as error:
        await expiry.require_service(setup.db, "family", "medication")
    assert error.value.status_code == 402
    at = end + timedelta(days=14)
    setup.monkeypatch.setattr(tiers, "now", lambda: at)
    with pytest.raises(HTTPException):
        await expiry.require_service(setup.db, "family", "new_sos")
    await expiry.require_service(setup.db, "family", "incident_location", active_sos=True)
    assert await setup.db.users.count_documents({"family_group_id": "family"}) == 3
    assert await setup.db.alerts.count_documents({"id": "untouched", "resolved": False}) == 1
    assert await setup.db.reminders.count_documents({"id": "kept-medication"}) == 1


@pytest.mark.asyncio
async def test_stage_notices_are_deduplicated_and_old_stage_or_departed_recipient_is_suppressed(setup):
    import billing_access_notifications as notices
    end, _ = await confirmed_expiration(setup)
    assert await notices.prepare(setup.db, "family", at=end) == 3
    assert await notices.prepare(setup.db, "family", at=end) == 0
    rows = await setup.db.billing_access_notices.find({}).to_list(10)
    await setup.db.users.update_one({"id": "relative-0"}, {"$set": {"family_group_id": "other"}})
    at = end + timedelta(days=8)
    setup.monkeypatch.setattr(tiers, "now", lambda: at)
    setup.monkeypatch.setattr(notices, "datetime", SimpleNamespace(now=lambda tz: at))
    push = AsyncMock(return_value=1)
    for row in rows:
        await notices.deliver(setup.db, row, push)
    push.assert_not_awaited()
    assert await setup.db.billing_access_notices.count_documents({"push_state": "suppressed"}) == 3


@pytest.mark.asyncio
async def test_paid_restoration_resumes_forward_only_and_trial_has_no_full_courtesy(setup):
    import billing_expiration as expiry
    end, client = await confirmed_expiration(setup, trial=True)
    assert (await expiry.family_access(setup.db, "family"))["stage"] == "sos_only"
    at = end + timedelta(days=8)
    setup.monkeypatch.setattr(tiers, "now", lambda: at)
    setup.monkeypatch.setattr(google, "now", lambda: at)
    data = snapshot(setup)
    client.snapshot.return_value = data
    await google.reconcile(setup.db, "owner")
    assert (await expiry.family_access(setup.db, "family"))["stage"] == "paid"
    assert not await expiry.occurrence_allowed(setup.db, "family", end)
    assert await expiry.occurrence_allowed(setup.db, "family", at)


@pytest.mark.asyncio
async def test_expired_sponsor_evidence_cannot_follow_a_changed_family_revision(setup):
    import billing_expiration as expiry
    await confirmed_expiration(setup)
    await setup.db.family_groups.update_one({"id": "family"}, {"$set": {
        "billing_sponsor_v1": {"owner_id": "owner", "sponsor_id": "owner", "revision": 1},
    }})
    access = await expiry.family_access(setup.db, "family")
    assert access["full_access"] is False
    assert access["stage"] != "courtesy"


@pytest.mark.asyncio
async def test_access_reads_are_snapshot_only_and_cannot_mutate_or_contend_on_family_fence(setup):
    import billing_expiration as expiry
    import billing_read_snapshot as reader
    await confirmed_expiration(setup)
    before = await setup.db.family_groups.find_one({"id": "family"})
    assert (await expiry.family_access(setup.db, "family"))["stage"] == "courtesy"
    after = await setup.db.family_groups.find_one({"id": "family"})
    assert after == before
    async def forbidden(tx):
        await tx.users.update_one({"id": "owner"}, {"$set": {"unsafe": True}})
    with pytest.raises(RuntimeError, match="cannot write"):
        await reader.run(setup.db, ["family"], forbidden)


@pytest.mark.asyncio
async def test_actual_authenticated_request_dependency_preserves_recovery_and_existing_sos_actions(setup):
    from starlette.requests import Request
    from test_location_consent_write_race import server as S
    end, _ = await confirmed_expiration(setup)
    current = await setup.db.users.find_one({"id": "owner"})
    setup.monkeypatch.setattr(S, "db", setup.db)
    setup.monkeypatch.setattr(S, "get_authenticated_user", AsyncMock(return_value=current))
    at = end + timedelta(days=7)
    setup.monkeypatch.setattr(tiers, "now", lambda: at)
    def request(path, method="POST"):
        return Request({"type": "http", "path": "/api" + path, "method": method,
                        "headers": [], "query_string": b""})
    await S.get_current_user(request("/sos"))
    with pytest.raises(HTTPException) as blocked:
        await S.get_current_user(request("/reminders"))
    assert blocked.value.status_code == 402
    at = end + timedelta(days=14)
    setup.monkeypatch.setattr(tiers, "now", lambda: at)
    with pytest.raises(HTTPException):
        await S.get_current_user(request("/sos"))
    for path in ("/billing/tiers/reconcile", "/alerts/existing/resolve",
                 "/alerts/existing/location-snapshot", "/family/leave", "/me/preferences"):
        await S.get_current_user(request(path))
    await S.get_current_user(request("/reminders", "GET"))


@pytest.mark.asyncio
async def test_legacy_stripe_expiration_is_not_migrated_into_new_silver_gold_restrictions(setup):
    import billing_expiration as expiry
    for n in range(2):
        await setup.db.users.insert_one({"id": f"legacy-relative-{n}", "family_group_id": "family"})
    legacy = {"stripe_subscription_id": "synthetic-legacy", "status": "canceled",
              "plan": "family_plan", "current_period_end": setup.at - timedelta(days=20)}
    await setup.db.users.update_one({"id": "owner"}, {"$set": {"subscription": legacy}})
    original = await setup.db.users.find_one({"id": "owner"})
    assert (await expiry.family_access(setup.db, "family"))["stage"] == "legacy"
    saved = await setup.db.users.find_one({"id": "owner"})
    assert saved["subscription"] == original["subscription"]


@pytest.mark.asyncio
async def test_real_medication_worker_pauses_without_deletion_and_resumes_only_future_slots(setup):
    import med_scheduler
    end, client = await confirmed_expiration(setup)
    await setup.db.members.update_one({"id": "owner-profile"}, {"$set": {
        "owner_id": "owner", "name": "Synthetic patient",
    }})
    await setup.db.users.update_one({"id": "owner"}, {"$set": {"timezone": "UTC"}})
    at = end + timedelta(days=7)
    await setup.db.reminders.insert_one({
        "id": "retained-dose", "member_id": "owner-profile", "owner_id": "owner",
        "family_group_id": "family", "category": "medication", "title": "Synthetic dose",
        "times": [{"time": at.strftime("%H:%M")}],
    })
    await med_scheduler.ensure_indexes(setup.db)
    push = AsyncMock(return_value=1)
    async def tick(when):
        setup.monkeypatch.setattr(tiers, "now", lambda: when)
        return await med_scheduler.process_pending_notifications(
            setup.db, now_utc=when, push_to_user=push, push_to_family_group=push,
        )
    await tick(at)
    push.assert_not_awaited()
    assert await setup.db.reminders.count_documents({"id": "retained-dose"}) == 1
    at = end + timedelta(days=8)
    setup.monkeypatch.setattr(google, "now", lambda: at)
    setup.monkeypatch.setattr(tiers, "now", lambda: at)
    client.snapshot.return_value = snapshot(setup)
    await google.reconcile(setup.db, "owner")
    await tick(at)
    push.assert_not_awaited()
    future = at + timedelta(minutes=1)
    await setup.db.reminders.update_one({"id": "retained-dose"}, {"$set": {
        "times": [{"time": future.strftime("%H:%M")}],
    }})
    await tick(future)
    assert push.await_count == 1


@pytest.mark.asyncio
async def test_dashboard_access_endpoint_is_authenticated_read_only_and_never_calls_provider(setup):
    end, provider_client = await confirmed_expiration(setup)
    before_calls = provider_client.snapshot.await_count
    before = await setup.db.users.find_one({"id": "owner"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup.app),
                                base_url="http://synthetic.invalid") as client:
        denied = await client.get("/api/billing/tiers/access")
        assert denied.status_code == 401
        result = await client.get("/api/billing/tiers/access", headers={"x-synthetic-account": "owner"})
    assert result.status_code == 200
    assert result.json()["account_id"] == "owner"
    assert result.json()["stage"] == "courtesy"
    assert provider_client.snapshot.await_count == before_calls
    assert await setup.db.users.find_one({"id": "owner"}) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["active", "trialing"])
async def test_replacement_requires_explicit_policy_and_verified_original_sponsor(setup, status):
    evidence = snapshot(setup)
    evidence[0][0]["status"] = status
    provider(setup, evidence)
    await google.reconcile(setup.db, "owner")
    state = await tiers.status(setup.db, "owner")
    assert state["can_replace"] is False and state["can_purchase"] is False
    await setup.db.billing_policy_state.update_one(
        {"id": "silver_gold_v1"}, {"$set": {"replacements_enabled": True}})
    state = await tiers.status(setup.db, "owner")
    assert state["can_replace"] is True
    assert state["replacement_source"]["provider_status"] == status
    assert state["replacement_source"]["store_identifier"] == "synthetic_silver:month"
    identity = await request(setup, "POST", "/billing/google/identity", body={})
    assert identity.status_code == 200
    assert identity.json()["can_purchase"] is False  # legacy clients cannot buy a second plan
    assert identity.json()["silver_gold"]["can_replace"] is True
    assert identity.json()["silver_gold"]["replacement_source"]["current_period_end"].endswith(("Z", "+00:00"))
    await setup.db.users.insert_one({"id": "beneficiary", "family_group_id": "family"})
    assert (await tiers.status(setup.db, "beneficiary"))["can_replace"] is False


@pytest.mark.asyncio
async def test_old_grant_without_new_provider_status_keeps_access_but_requires_refresh_to_replace(setup):
    await setup.db.billing_policy_state.update_one(
        {"id": "silver_gold_v1"}, {"$set": {"replacements_enabled": True}})
    provider(setup, snapshot(setup))
    await google.reconcile(setup.db, "owner")
    await setup.db.users.update_one({"id": "owner"}, {"$unset": {
        "tier_billing_v1.production.grants.0.provider_status": "",
        "tier_billing_v1.production.grants.0.has_pending_change": "",
    }})
    state = await tiers.status(setup.db, "owner")
    assert state["member_limit"] == 3 and state["can_replace"] is False
    assert state["replacement_source"]["provider_status"] == "unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"pending_changes": {"status": "active"}},
    {"pending_payment": True},
    {"auto_renewal_status": "will_change_product"},
    {"status": "in_grace_period"},
])
async def test_pending_or_grace_subscription_cannot_start_another_replacement(setup, change):
    await setup.db.billing_policy_state.update_one(
        {"id": "silver_gold_v1"}, {"$set": {"replacements_enabled": True}})
    evidence = snapshot(setup)
    evidence[0][0].update(change)
    provider(setup, evidence)
    await google.reconcile(setup.db, "owner")
    state = await tiers.status(setup.db, "owner")
    assert state["can_replace"] is False and state["can_purchase"] is False
    assert state["member_limit"] == 3  # existing rights were not revoked


@pytest.mark.asyncio
async def test_deferred_downgrade_keeps_gold_then_restricts_growth_without_deleting_records(setup):
    await setup.db.billing_policy_state.update_one(
        {"id": "silver_gold_v1"}, {"$set": {"replacements_enabled": True}})
    for i in range(4):
        await setup.db.users.insert_one({"id": f"kept-{i}", "family_group_id": "family"})
    await setup.db.alerts.insert_one({"id": "kept-sos", "type": "sos", "status": "active", "family_group_id": "family"})
    await setup.db.medication_occurrences.insert_one({"id": "kept-dose", "user_id": "owner"})
    evidence = snapshot(setup, tier="gold")
    evidence[0][0]["auto_renewal_status"] = "will_change_product"
    future = copy.deepcopy(evidence[0][0])
    future.update(id="future-silver", product_id="future-product", status="active",
                  starts_at=(setup.at + timedelta(days=30)).timestamp() * 1000,
                  ends_at=(setup.at + timedelta(days=60)).timestamp() * 1000,
                  current_period_ends_at=(setup.at + timedelta(days=60)).timestamp() * 1000,
                  auto_renewal_status="will_renew",
                  entitlements={"items": [{"id": "synthetic_ent_silver"}]})
    evidence[0].append(future)
    evidence[1].append({"entitlement_id": "synthetic_ent_silver", "expires_at": future["ends_at"]})
    evidence[2]["future-product"] = {"app_id": "app_test", "store_identifier": "synthetic_silver:month"}
    client = provider(setup, evidence)
    await google.reconcile(setup.db, "owner")
    before = await tiers.status(setup.db, "owner")
    assert before["member_limit"] == 9 and before["can_replace"] is False
    assert before["replacement_source"]["has_pending_change"] is True
    later = setup.at + timedelta(days=31)
    setup.monkeypatch.setattr(google, "now", lambda: later)
    setup.monkeypatch.setattr(tiers, "now", lambda: later)
    evidence[0][0]["gives_access"] = False
    client.snapshot.return_value = evidence
    await google.reconcile(setup.db, "owner")
    after = await tiers.status(setup.db, "owner")
    assert after["member_limit"] == 3 and after["over_capacity"] is True
    assert after["member_count"] == before["member_count"]
    assert await setup.db.alerts.count_documents({"id": "kept-sos", "status": "active"}) == 1
    assert await setup.db.medication_occurrences.count_documents({"id": "kept-dose"}) == 1
    assert (await setup.db.users.find_one({"id": "owner"}))["billing_grandfather_v1"]["eligible"] is True


async def request(setup, method, path, *, account="owner", body=None):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup.app), base_url="http://synthetic") as client:
        headers = {"x-synthetic-account": account} if account else {}
        return await client.request(method, "/api" + path, headers=headers, json=body)


@pytest.mark.asyncio
async def test_disabled_rollout_preserves_legacy_identity_and_does_not_award(setup):
    setup.monkeypatch.delenv("SILVER_GOLD_BILLING_ENABLED")
    result = await request(setup, "GET", "/billing/tiers/status")
    assert result.status_code == 404
    identity = await request(setup, "POST", "/billing/google/identity", body={})
    assert identity.status_code == 200 and "silver_gold" not in identity.json()
    assert "billing_grandfather_v1" not in await setup.db.users.find_one({"id": "owner"})


@pytest.mark.asyncio
async def test_authentication_and_no_client_receipt_or_identity_claims(setup):
    assert (await request(setup, "GET", "/billing/tiers/status", account=None)).status_code == 401
    result = await request(setup, "POST", "/billing/tiers/reconcile", body={"customer_id": "another"})
    assert result.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("tier,period,limit", [
    ("silver", "month", 3), ("silver", "year", 3), ("gold", "month", 9), ("gold", "year", 9),
])
async def test_real_reconcile_endpoint_projects_correct_tier_and_grandfather_award(setup, tier, period, limit):
    client = provider(setup, snapshot(setup, tier, period))
    result = await request(setup, "POST", "/billing/google/reconcile", body={})
    assert result.status_code == 200, result.text
    payload = result.json()
    assert payload["plan"] == "family_plan"
    assert payload["interval"] == period and payload["status"] == "active"
    assert payload["member_limit"] == limit and payload["silver_gold"]["tier"] == tier
    user = await setup.db.users.find_one({"id": "owner"})
    assert user["billing_grandfather_v1"]["account_id"] == "owner"
    assert len(user["tier_billing_v1"]["production"]["grants"]) == 1
    assert client.snapshot.await_count == 1
    assert await setup.db.google_purchase_owners.count_documents({}) == 2


@pytest.mark.asyncio
async def test_worker_renewal_and_cancellation_reconcile_without_webhooks(setup):
    initial = snapshot(setup, cancel=True)
    client = provider(setup, initial)
    await google.sweep(setup.db)
    first = await tiers.status(setup.db, "owner")
    assert first["cancel_at_period_end"] and first["financial_state"] == "verified_paid"
    renewed = copy.deepcopy(initial)
    renewed[0][0]["ends_at"] += timedelta(days=30).total_seconds() * 1000
    renewed[0][0]["current_period_ends_at"] = renewed[0][0]["ends_at"]
    renewed[1][0]["expires_at"] = renewed[0][0]["ends_at"]
    renewed[0][0]["auto_renewal_status"] = "will_renew"
    client.snapshot.return_value = renewed
    await setup.db.users.update_one({"id": "owner"}, {"$unset": {"google_billing_next_check": ""}})
    await google.sweep(setup.db)
    after = await tiers.status(setup.db, "owner")
    assert after["paid_through"] > first["paid_through"] and not after["cancel_at_period_end"]
    assert await setup.db.google_purchase_owners.count_documents({}) == 2
    assert len((await setup.db.users.find_one({"id": "owner"}))["tier_billing_v1"]["production"]["grants"]) == 1


@pytest.mark.asyncio
async def test_provider_grace_requires_live_provider_evidence_not_seven_day_extension(setup):
    provider(setup, snapshot(setup, grace=True))
    await google.reconcile(setup.db, "owner")
    state = await tiers.status(setup.db, "owner")
    assert state["financial_state"] == "provider_grace"
    assert setup.at < state["verification_valid_until"] <= google.now() + timedelta(minutes=5)
    assert state["application_grace_enabled"] is True
    assert state["billing_access"]["stage"] == "paid"
    setup.monkeypatch.setattr(tiers, "now", lambda: setup.at + timedelta(minutes=6))
    after = await tiers.status(setup.db, "owner", refresh_expired=False)
    assert after["financial_state"] == "no_verified_paid_access"
    assert after["member_limit"] == 2


@pytest.mark.asyncio
async def test_cancellation_retains_paid_capacity_until_exact_expiry_no_unlimited_extension(setup):
    provider(setup, snapshot(setup, cancel=True))
    await google.reconcile(setup.db, "owner")
    before = await tiers.status(setup.db, "owner")
    setup.monkeypatch.setattr(tiers, "now", lambda: before["paid_through"])
    after = await tiers.status(setup.db, "owner", refresh_expired=False)
    assert after["financial_state"] == "no_verified_paid_access" and after["member_limit"] == 2
    assert after["safety_restrictions_enabled"] is True
    assert after["protected_access"] == ["account_management", "billing_recovery", "existing_records", "active_sos"]


@pytest.mark.asyncio
async def test_provider_outage_does_not_write_empty_or_extended_grants(setup):
    client = provider(setup, snapshot(setup))
    await google.reconcile(setup.db, "owner")
    original = (await setup.db.users.find_one({"id": "owner"}))["tier_billing_v1"]
    client.snapshot.side_effect = TimeoutError()
    with pytest.raises(HTTPException) as error:
        await google.reconcile(setup.db, "owner")
    assert error.value.status_code == 503
    assert (await setup.db.users.find_one({"id": "owner"}))["tier_billing_v1"] == original


@pytest.mark.asyncio
async def test_legacy_non_owner_stripe_preserved_and_flagged_without_provider_wait(setup):
    stripe = {"id": "legacy", "family_group_id": "family",
              "subscription": {"plan": "family_plan", "status": "active", "stripe_subscription_id": "synthetic-stripe"}}
    await setup.db.users.insert_one(stripe)
    before = await setup.db.users.find_one({"id": "legacy"})
    state = await tiers.status(setup.db, "owner")
    assert state["tier"] == "legacy_family_plan" and state["member_limit"] is None
    assert state["legacy_migration_review"] and not state["can_purchase"]
    assert await setup.db.users.find_one({"id": "legacy"}) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("limit,tier", [(3, "silver"), (9, "gold")])
async def test_existing_member_endpoint_serializes_final_slot(setup, limit, tier):
    setup.monkeypatch.setenv("MONGO_URL", "mongodb://127.0.0.1:1")
    setup.monkeypatch.setenv("DB_NAME", "synthetic_import_only")
    with patch("motor.motor_asyncio.AsyncIOMotorClient", MagicMock()):
        import server
    provider(setup, snapshot(setup, tier))
    await google.reconcile(setup.db, "owner")
    setup.monkeypatch.setattr(server, "db", setup.db)
    setup.app.dependency_overrides[server.get_current_user] = setup.auth
    setup.app.post("/api/members")(server.create_member)
    for i in range(limit - 2):
        await setup.db.members.insert_one(row(f"existing-{i}"))
    body = {"name": "Synthetic dependent", "age": 70, "phone": "", "gender": ""}
    responses = await asyncio.gather(*(request(setup, "POST", "/members", body=body) for _ in range(2)))
    assert sorted(r.status_code for r in responses) == [200, 402], [r.text for r in responses]
    assert await setup.db.members.count_documents({"family_group_id": "family"}) == limit


async def invitee(setup, account="invitee"):
    group = {"id": "solo-" + account, "owner_user_id": account}
    user = {"id": account, "family_group_id": group["id"], "full_name": "Synthetic invitee",
            "email": account + "@example.invalid", "created_at": setup.at - timedelta(days=1)}
    await setup.db.family_groups.insert_one(group)
    await setup.db.users.insert_one(user)
    await setup.db.members.insert_one({
        "id": "self-" + account, "user_id": account, "owner_id": account,
        "family_group_id": group["id"], "location_sharing_enabled": False,
    })
    return user


@pytest.mark.asyncio
async def test_full_family_invitation_rolls_back_membership_invite_and_history(setup):
    provider(setup, snapshot(setup))
    await google.reconcile(setup.db, "owner")
    for i in range(2):
        await setup.db.members.insert_one(row(f"existing-{i}"))
    user = await invitee(setup)
    inv = {"id": "inv", "token": "INV-TEST01", "family_group_id": "family", "status": "pending",
           "invitee_email": user["email"], "invited_by_user_id": "owner", "expires_at": setup.at + timedelta(days=1)}
    await setup.db.family_invites.insert_one(inv)
    await setup.db.reminders.insert_one({"id": "history", "family_group_id": user["family_group_id"],
                                      "member_id": "self-invitee", "owner_id": user["id"]})
    with pytest.raises(HTTPException) as error:
        await email_links.accept_legacy_invitation(setup.db, inv["token"], user_id=user["id"])
    assert error.value.status_code == 402
    assert (await setup.db.users.find_one({"id": user["id"]}))["family_group_id"] == user["family_group_id"]
    assert (await setup.db.family_invites.find_one({"id": "inv"}))["status"] == "pending"
    assert (await setup.db.reminders.find_one({"id": "history"}))["family_group_id"] == user["family_group_id"]


@pytest.mark.asyncio
async def test_existing_family_code_join_and_dependent_compete_for_same_slot(setup):
    provider(setup, snapshot(setup))
    await google.reconcile(setup.db, "owner")
    await setup.db.members.insert_one(row("existing"))
    user = await invitee(setup)
    import family_write_fence as fw
    results = await asyncio.gather(
        email_links.join_family_code(setup.db, user["id"], "KINN-TEST01"),
        fw.create_dependent(setup.db, row("new-dependent"), "owner"),
        return_exceptions=True,
    )
    assert sum(isinstance(x, HTTPException) and x.status_code == 402 for x in results) == 1, results
    state = await tiers.status(setup.db, "owner")
    assert state["member_count"] == 3


@pytest.mark.asyncio
async def test_new_legacy_account_already_tagged_destination_cannot_bypass_limit(setup):
    provider(setup, snapshot(setup))
    await google.reconcile(setup.db, "owner")
    for i in range(2):
        await setup.db.members.insert_one(row(f"existing-{i}"))
    newcomer = {"id": "new-account", "family_group_id": "family", "full_name": "New",
                "email": "new@example.invalid"}
    with pytest.raises(HTTPException) as error:
        await email_links.join_family_code(
            setup.db, newcomer["id"], "KINN-TEST01", new_user=newcomer,
        )
    assert error.value.status_code == 402
    assert await setup.db.users.find_one({"id": newcomer["id"]}) is None


@pytest.mark.asyncio
async def test_expiration_does_not_modify_sos_medications_checkins_or_members(setup):
    provider(setup, snapshot(setup))
    await google.reconcile(setup.db, "owner")
    collections = ("members", "alerts", "reminders", "checkins")
    for collection in collections[1:]:
        await setup.db[collection].insert_one({"id": "preserved", "family_group_id": "family", "resolved": False})
    before = {name: await setup.db[name].find({}).to_list(None) for name in collections}
    setup.monkeypatch.setattr(tiers, "now", lambda: setup.at + timedelta(days=31))
    assert (await tiers.status(setup.db, "owner", refresh_expired=False))["financial_state"] == "no_verified_paid_access"
    after = {name: await setup.db[name].find({}).to_list(None) for name in collections}
    assert before == after


@pytest.mark.asyncio
async def test_boundary_status_verifies_actual_renewal_outside_transaction(setup):
    initial = snapshot(setup)
    initial[0][0]["ends_at"] = (setup.at + timedelta(seconds=3)).timestamp() * 1000
    initial[1][0]["expires_at"] = initial[0][0]["ends_at"]
    client = provider(setup, initial)
    await google.reconcile(setup.db, "owner")
    future = setup.at + timedelta(seconds=4)
    renewed = snapshot(setup)
    client.snapshot.return_value = renewed
    setup.monkeypatch.setattr(google, "now", lambda: future)
    setup.monkeypatch.setattr(tiers, "now", lambda: future)
    result = await tiers.status(setup.db, "owner")
    assert result["financial_state"] == "verified_paid" and result["member_limit"] == 3
    assert client.snapshot.await_count == 2


@pytest.mark.asyncio
async def test_policy_change_during_provider_fetch_cannot_publish_stale_entitlement(setup):
    async def changed(_):
        await setup.db.billing_policy_state.update_one(
            {"id": "silver_gold_v1"}, {"$inc": {"revision": 1}},
        )
        return snapshot(setup)
    client = provider(setup, snapshot(setup))
    client.snapshot.side_effect = changed
    with pytest.raises(HTTPException) as error:
        await google.reconcile(setup.db, "owner")
    assert error.value.status_code == 409
    user = await setup.db.users.find_one({"id": "owner"})
    assert "tier_billing_v1" not in user and "google_subscription" not in user


@pytest.mark.asyncio
async def test_sponsorship_routes_require_owner_and_target_confirmation(setup):
    await setup.db.users.insert_one({"id": "target", "family_group_id": "family"})
    bad = await request(setup, "POST", "/billing/tiers/sponsorship", account="target",
                        body={"target_id": "owner", "revision": 0, "confirmed": True})
    assert bad.status_code == 403
    pending = await request(setup, "POST", "/billing/tiers/sponsorship",
                            body={"target_id": "target", "revision": 0, "confirmed": True})
    assert pending.status_code == 200, pending.text
    confirmed = await request(setup, "POST",
        f"/billing/tiers/sponsorship/{pending.json()['id']}/confirm", account="target", body={})
    assert confirmed.status_code == 200 and confirmed.json()["completed"]
    assert "tier_billing_v1" not in await setup.db.users.find_one({"id": "target"})


@pytest.mark.asyncio
async def test_missing_provider_row_preserves_known_dates_and_google_management_ownership(setup):
    client = provider(setup, snapshot(setup))
    await google.reconcile(setup.db, "owner")
    client.snapshot.return_value = ([], [], {})
    await google.reconcile(setup.db, "owner")
    user = await setup.db.users.find_one({"id": "owner"})
    assert google.owns_purchase(user)
    assert not google.needs_access_check(user)  # Never spin the legacy verifier.
    status = await billing.build_status_payload(user, setup.db)
    assert status["plan"] == "family_plan" and status["member_limit"] == 3
    assert status["application_access_only"] is True
    assert status["billing_provider"] == "google_play" and status["is_billing_owner"]
    assert status["silver_gold"]["financial_state"] == "verification_pending"


@pytest.mark.asyncio
async def test_changed_owner_blocks_stale_tier_but_not_purchasers_billing_recovery(setup):
    provider(setup, snapshot(setup))
    await google.reconcile(setup.db, "owner")
    await setup.db.users.insert_one({"id": "target", "family_group_id": "family",
                                    "created_at": setup.at - timedelta(days=1)})
    await setup.db.family_groups.update_one({"id": "family"}, {"$set": {
        "billing_sponsor_v1": {"owner_id":"previous-owner","sponsor_id":"owner","revision":1},
        "owner_user_id":"target",
    }})
    user = await setup.db.users.find_one({"id":"owner"})
    result = await billing.build_status_payload(user, setup.db)
    assert result["billing_provider"] == "google_play" and result["is_billing_owner"]
    assert result["silver_gold"]["financial_state"] == "sponsorship_review"
    assert result["silver_gold"]["requires_review"] and not result["silver_gold"]["can_purchase"]
    assert result["member_limit"] == 2


@pytest.mark.asyncio
async def test_normal_renewal_after_period_boundary_produces_no_false_restoration_notice(setup):
    import billing_access_notifications as notices
    client = provider(setup, snapshot(setup))
    await google.reconcile(setup.db, "owner")
    # Normal auto-renewal verified 40s after previous current_period_end, with
    # no expiration episode and no verification_pending notice ever issued.
    renew_at = setup.at + timedelta(days=30, seconds=40)
    setup.monkeypatch.setattr(tiers, "now", lambda: renew_at)
    setup.monkeypatch.setattr(google, "now", lambda: renew_at)
    client.snapshot.return_value = snapshot(setup, ends=renew_at + timedelta(days=30))
    await google.reconcile(setup.db, "owner")
    assert await notices.prepare(setup.db, "family", at=renew_at) == 0
    assert await setup.db.billing_access_notices.count_documents({}) == 0


@pytest.mark.asyncio
async def test_genuine_expiration_and_notified_pending_interruption_still_emit_restored_notice(setup):
    import billing_access_notifications as notices
    # 1. Genuine confirmed expiration -> sos_only -> renewed grant -> emits restored notice.
    end, client = await confirmed_expiration(setup, trial=True)
    recover_at = end + timedelta(days=2)
    setup.monkeypatch.setattr(tiers, "now", lambda: recover_at)
    setup.monkeypatch.setattr(google, "now", lambda: recover_at)
    client.snapshot.return_value = snapshot(setup, ends=recover_at + timedelta(days=30))
    await google.reconcile(setup.db, "owner")
    assert await notices.prepare(setup.db, "family", at=recover_at) == 3
    restored_rows = await setup.db.billing_access_notices.find({"stage": "restored"}).to_list(10)
    assert len(restored_rows) == 3

    # 2. Genuine verification_pending notice issued during outage -> renewed grant -> emits restored notice.
    outage_at = recover_at + timedelta(days=30, hours=2)
    setup.monkeypatch.setattr(tiers, "now", lambda: outage_at)
    setup.monkeypatch.setattr(google, "now", lambda: outage_at)
    assert await notices.prepare(setup.db, "family", at=outage_at) == 3
    pending_rows = await setup.db.billing_access_notices.find({"stage": "verification_pending"}).to_list(10)
    assert len(pending_rows) == 3
    after_outage = outage_at + timedelta(hours=1)
    setup.monkeypatch.setattr(tiers, "now", lambda: after_outage)
    setup.monkeypatch.setattr(google, "now", lambda: after_outage)
    client.snapshot.return_value = snapshot(setup, ends=after_outage + timedelta(days=30))
    await google.reconcile(setup.db, "owner")
    assert await notices.prepare(setup.db, "family", at=after_outage) == 3
    assert await setup.db.billing_access_notices.count_documents({"stage": "restored"}) == 6


@pytest.mark.asyncio
async def test_build_status_payload_and_identity_deduplicate_group_is_paid(setup):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    import google_billing_routes

    provider(setup, snapshot(setup))
    await google.reconcile(setup.db, "owner")
    calls = 0
    original = billing.group_is_paid

    async def counted(db, fgid):
        nonlocal calls
        calls += 1
        return await original(db, fgid)

    setup.monkeypatch.setattr(billing, "group_is_paid", counted)
    user = await setup.db.users.find_one({"id": "owner"})
    payload = await billing.build_status_payload(user, setup.db)
    assert payload["plan"] == "family_plan"
    assert payload["member_limit"] == 3
    assert payload["silver_gold"]["available"] is True
    assert calls == 1

    calls = 0
    app = FastAPI()
    app.include_router(google_billing_routes.router(setup.db, lambda: user), prefix="/api")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        res = await http.post("/api/billing/google/identity", json={})
    assert res.status_code == 200
    assert res.json()["silver_gold"]["available"] is True
    assert calls == 1
