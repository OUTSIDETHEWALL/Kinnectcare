"""Real routes/transactions on the owned loopback replica; no provider calls."""
import asyncio
import copy
import hashlib
import hmac
import json
import pathlib
import sys
import time
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from fastapi import HTTPException

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import billing
import billing_environment as environments
import google_billing as google
import tier_billing_activation as activation
import tier_billing_runtime as tiers
from test_google_billing import snapshot as legacy_snapshot
from test_tier_billing_integration_mongo import (
    config, db, local_replica, pytestmark, setup, snapshot as tier_snapshot,
)


@pytest_asyncio.fixture
async def isolated(setup):
    setup.monkeypatch.setenv("GOOGLE_BILLING_ISOLATED_SANDBOX_ENABLED", "true")
    old = await setup.db.billing_policy_state.find_one({"id": "silver_gold_v1"})
    setup.request = {
        "expected_revision": 0, "state": "active", "family_ids": ["family"],
        "user_ids": ["owner"], "offering_id": old["offering_id"], "products": old["products"],
    }
    await setup.db.billing_policy_state.delete_many({})
    await setup.db.billing_policy_state.insert_one({
        "id": "silver_gold_v1", "state": "draft", "revision": 7,
    })
    return setup


async def activate(case):
    plan = await activation.preview(case.db, case.request)
    await activation.apply(case.db, case.request, confirmed_digest=plan["digest"])
    return plan


def evidence(case, environment="sandbox"):
    result = copy.deepcopy(tier_snapshot(case))
    result[0][0]["environment"] = environment
    return result


def signed_event(environment, event_id="same-event", event_type="RENEWAL", purchaser="rc-owner"):
    raw = json.dumps({"event": {
        "id": event_id, "type": event_type, "environment": environment,
        "app_id": "app_test", "app_user_id": purchaser,
    }}).encode()
    stamp = str(int(time.time()))
    signature = hmac.new(b"synthetic-hook-signing", stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return raw, "Bearer synthetic-hook-auth", f"t={stamp},v1={signature}"


async def documents(database):
    return {name: [row async for row in database[name].find({}).sort("_id", 1)]
            for name in await database.list_collection_names()}


@pytest.mark.asyncio
async def test_dry_run_is_read_only_and_sandbox_activation_never_sets_public_cutoff(isolated):
    before = await documents(isolated.db)
    first = await activation.preview(isolated.db, isolated.request)
    second = await activation.preview(isolated.db, isolated.request)
    assert first == second
    assert before == await documents(isolated.db)  # Includes family write epochs.
    result = await activation.apply(isolated.db, isolated.request, confirmed_digest=first["digest"])
    assert result == {"applied": True, "already_applied": False, "revision": 1}
    active = await isolated.db.billing_policy_state.find_one({"id": activation.POLICY_ID})
    assert active["environment"] == "sandbox" and "activation_at" not in active
    assert active["sandbox_activated_at"] <= google.now()
    assert active["replacements_enabled"] is False
    assert (await isolated.db.users.find_one({"id": "owner"})).get("billing_grandfather_v1") is None
    assert await isolated.db.billing_policy_state.find_one({"id": "silver_gold_v1"}) == before["billing_policy_state"][0]
    again_before = await documents(isolated.db)
    again = await activation.apply(isolated.db, isolated.request, confirmed_digest=first["digest"])
    assert again["already_applied"] is True and await documents(isolated.db) == again_before


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["membership", "dependent", "owner", "approval", "public_policy", "proposal"])
async def test_reviewed_plan_rejects_changed_scope_without_partial_activation(isolated, mutation):
    plan = await activation.preview(isolated.db, isolated.request)
    if mutation == "membership":
        await isolated.db.users.update_one({"id": "owner"}, {"$set": {"family_group_id": "elsewhere"}})
    elif mutation == "dependent":
        await isolated.db.members.insert_one({"id": "new-dependent", "family_group_id": "family"})
    elif mutation == "owner":
        await isolated.db.family_groups.update_one({"id": "family"}, {"$set": {"owner_user_id": "other"}})
    elif mutation == "approval":
        isolated.monkeypatch.setenv("GOOGLE_BILLING_TEST_USER_IDS", "")
    elif mutation == "public_policy":
        await isolated.db.billing_policy_state.update_one({"id": "silver_gold_v1"}, {"$inc": {"revision": 1}})
    else:
        isolated.request["offering_id"] = "unreviewed"
    before = await documents(isolated.db)
    with pytest.raises(HTTPException):
        await activation.apply(isolated.db, isolated.request, confirmed_digest=plan["digest"])
    assert before == await documents(isolated.db)


@pytest.mark.asyncio
async def test_transaction_failure_rolls_back_activation_and_family_fence(isolated):
    plan = await activation.preview(isolated.db, isolated.request)
    before = await documents(isolated.db)
    import family_write_fence as fw
    original = fw.run
    async def failing(db, families, action):
        async def fail_after_insert(tx):
            await action(tx)
            raise RuntimeError("synthetic transaction failure")
        return await original(db, families, fail_after_insert)
    isolated.monkeypatch.setattr(fw, "run", failing)
    with pytest.raises(RuntimeError):
        await activation.apply(isolated.db, isolated.request, confirmed_digest=plan["digest"])
    assert before == await documents(isolated.db)


@pytest.mark.asyncio
async def test_activation_and_checkout_pause_preserve_safety_records_and_permanent_awards(isolated):
    award = {
        "account_id": "owner", "eligible": True,
        "activation_at": isolated.at - timedelta(days=2),
        "awarded_at": isolated.at - timedelta(days=1),
    }
    await isolated.db.users.update_one({"id": "owner"}, {"$set": {"billing_grandfather_v1": award}})
    for collection in ("alerts", "medications", "medication_logs", "check_ins", "location_history"):
        await isolated.db[collection].insert_one({
            "id": "preserved", "family_group_id": "family", "user_id": "owner",
            "status": "active", "created_at": isolated.at,
        })
    before = await documents(isolated.db)
    await activate(isolated)
    request = {**isolated.request, "expected_revision": 1, "state": "paused"}
    plan = await activation.preview(isolated.db, request)
    await activation.apply(isolated.db, request, confirmed_digest=plan["digest"])
    after = await documents(isolated.db)
    for name in ("users", "members", "alerts", "medications", "medication_logs", "check_ins", "location_history"):
        assert after[name] == before[name]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["stripe", "google", "production_tier"])
async def test_activator_refuses_existing_paid_family_without_modification(isolated, kind):
    if kind == "stripe":
        saved = {"subscription": {"plan": "family_plan", "status": "active"}}
    elif kind == "google":
        grant, _ = google.projection(google.settings(), "rc-owner", *legacy_snapshot("rc-owner"))
        saved = {"google_subscription": grant}
    else:
        saved = {"tier_billing_v1": {"production": {"has_purchase": True}}}
    await isolated.db.users.update_one({"id": "owner"}, {"$set": saved})
    before = await documents(isolated.db)
    with pytest.raises(HTTPException, match="409"):
        await activation.preview(isolated.db, isolated.request)
    assert before == await documents(isolated.db)


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [
    ("activation_at", "a-forbidden-public-cutoff"), ("expected_revision", True),
    ("family_ids", []), ("user_ids", ["owner", "owner"]), ("products", []),
])
async def test_invalid_activation_proposals_are_rejected(isolated, field, value):
    request = {**isolated.request, field: value}
    before = await documents(isolated.db)
    with pytest.raises(HTTPException):
        await activation.preview(isolated.db, request)
    assert before == await documents(isolated.db)


@pytest.mark.asyncio
async def test_pause_requires_fresh_digest_and_retains_entitlements_and_records(isolated):
    await activate(isolated)
    await google.reconcile(isolated.db, "owner", SimpleNamespace(snapshot=AsyncMock(return_value=evidence(isolated))))
    await isolated.db.medications.insert_one({"id": "medication", "family_group_id": "family"})
    before_user = await isolated.db.users.find_one({"id": "owner"})
    request = {**isolated.request, "expected_revision": 1, "state": "paused"}
    plan = await activation.preview(isolated.db, request)
    await activation.apply(isolated.db, request, confirmed_digest=plan["digest"])
    assert (await tiers.policy(isolated.db, "family"))["state"] == "paused"
    state = await tiers.status(isolated.db, "owner")
    assert state["tier"] == "silver" and state["member_limit"] == 3
    assert not state["can_purchase"] and not state["can_replace"]
    assert await isolated.db.users.find_one({"id": "owner"}) == before_user
    assert await isolated.db.medications.count_documents({}) == 1


@pytest.mark.asyncio
async def test_paused_cohort_blocks_new_checkout_but_remains_available_for_recovery(isolated):
    await activate(isolated)
    assert (await tiers.status(isolated.db, "owner"))["can_purchase"] is True
    request = {**isolated.request, "expected_revision": 1, "state": "paused"}
    plan = await activation.preview(isolated.db, request)
    await activation.apply(isolated.db, request, confirmed_digest=plan["digest"])
    state = await tiers.status(isolated.db, "owner")
    assert state["available"] is True and state["can_purchase"] is False
    # Pausing checkout does not prevent later reconciliation/restoration.
    await google.reconcile(isolated.db, "owner", SimpleNamespace(snapshot=AsyncMock(return_value=evidence(isolated))))
    assert (await tiers.status(isolated.db, "owner"))["member_limit"] == 3


@pytest.mark.asyncio
async def test_identity_routes_select_sandbox_only_for_approved_account_and_family(isolated):
    await activate(isolated)
    await isolated.db.users.insert_one({"id": "outsider", "family_group_id": "outside"})
    await isolated.db.family_groups.insert_one({"id": "outside", "owner_user_id": "outsider"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=isolated.app), base_url="https://test.invalid") as http:
        for user, environment in (("owner", "sandbox"), ("outsider", "production")):
            result = await http.post("/api/billing/google/identity", json={}, headers={"x-synthetic-account": user})
            assert result.status_code == 200, result.text
            assert result.json()["billing_environment"] == environment
            assert result.json()["purchases_enabled"] is (user == "owner")
        spoof = await http.post("/api/billing/google/reconcile", json={"environment": "sandbox"},
                                headers={"x-synthetic-account": "outsider"})
        assert spoof.status_code == 422


@pytest.mark.asyncio
async def test_sandbox_and_production_results_locks_and_entitlements_are_separate(isolated):
    await activate(isolated)
    prod = legacy_snapshot("rc-owner")
    await google.reconcile(isolated.db, "owner", SimpleNamespace(snapshot=AsyncMock(return_value=prod)),
                           environment="production")
    before = await isolated.db.users.find_one({"id": "owner"})
    await google.reconcile(isolated.db, "owner", SimpleNamespace(snapshot=AsyncMock(return_value=evidence(isolated))))
    saved = await isolated.db.users.find_one({"id": "owner"})
    assert saved["google_subscription"] == before["google_subscription"]
    assert saved["google_subscriptions_v1"]["production"] == before["google_subscriptions_v1"]["production"]
    assert saved["google_subscriptions_v1"]["sandbox"]["environment"] == "sandbox"
    assert saved["google_billing_state_v1"]["production"] == before["google_billing_state_v1"]["production"]
    assert saved["tier_billing_v1"]["sandbox"]["grants"][0]["tier"] == "silver"
    assert "production" not in saved["tier_billing_v1"]
    assert "billing_grandfather_v1" not in saved
    assert google.google_access(saved)  # Real production rights were not revoked.
    assert (await tiers.status(isolated.db, "owner"))["tier"] == "legacy_family_plan"


@pytest.mark.asyncio
async def test_real_sandbox_tier_capacity_and_public_grandfather_state_are_preserved(isolated):
    await activate(isolated)
    await google.reconcile(isolated.db, "owner", SimpleNamespace(snapshot=AsyncMock(return_value=evidence(isolated))))
    state = await tiers.status(isolated.db, "owner", persist=True)
    assert state["tier"] == "silver" and state["member_limit"] == 3
    assert state["application_grace_enabled"] is True and state["safety_restrictions_enabled"] is True
    assert state["billing_access"]["stage"] == "paid"
    assert "billing_grandfather_v1" not in await isolated.db.users.find_one({"id": "owner"})
    public = await isolated.db.billing_policy_state.find_one({"id": "silver_gold_v1"})
    assert public["state"] == "draft" and "activation_at" not in public


@pytest.mark.asyncio
async def test_sandbox_failure_cannot_block_production_reconciliation(isolated):
    await activate(isolated)
    failing = SimpleNamespace(snapshot=AsyncMock(side_effect=RuntimeError("synthetic provider failure")))
    with pytest.raises(HTTPException):
        await google.reconcile(isolated.db, "owner", failing)
    user = await isolated.db.users.find_one({"id": "owner"})
    sandbox_retry = user["google_billing_state_v1"]["sandbox"]["retry_after"]
    prod = SimpleNamespace(snapshot=AsyncMock(return_value=legacy_snapshot("rc-owner")))
    await google.reconcile(isolated.db, "owner", prod, environment="production")
    user = await isolated.db.users.find_one({"id": "owner"})
    assert user["google_billing_state_v1"]["sandbox"]["retry_after"] == sandbox_retry
    assert google.google_access(user)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["move", "remove_approval", "pause_policy"])
async def test_delayed_sandbox_response_cannot_cross_new_authority(isolated, change):
    await activate(isolated)
    async def delayed(_):
        if change == "move":
            await isolated.db.users.update_one({"id": "owner"}, {"$set": {"family_group_id": "moved"}})
        elif change == "remove_approval":
            isolated.monkeypatch.setenv("GOOGLE_BILLING_TEST_USER_IDS", "")
        else:
            await isolated.db.billing_policy_state.update_one(
                {"id": activation.POLICY_ID}, {"$set": {"state": "paused"}})
        return evidence(isolated)
    with pytest.raises(HTTPException):
        await google.reconcile(isolated.db, "owner", SimpleNamespace(snapshot=delayed))
    user = await isolated.db.users.find_one({"id": "owner"})
    assert "google_subscriptions_v1" not in user and "tier_billing_v1" not in user
    assert await isolated.db.google_purchase_owners.count_documents({}) == 0


@pytest.mark.asyncio
async def test_signed_webhooks_are_namespaced_deduplicated_and_worker_routes_each_environment(isolated):
    await activate(isolated)
    for environment in ("SANDBOX", "PRODUCTION", "SANDBOX"):
        assert await google.receive_webhook(isolated.db, *signed_event(environment)) == {"accepted": True}
    assert await isolated.db.google_billing_events.count_documents({}) == 2
    seen = []
    class Provider:
        def __init__(self, cfg):
            self.cfg = cfg
        async def snapshot(self, purchaser):
            seen.append(self.cfg["environment"])
            return evidence(isolated) if self.cfg["environment"] == "sandbox" else legacy_snapshot("rc-owner")
    isolated.monkeypatch.setattr(google, "RevenueCat", Provider)
    await google.sweep(isolated.db)
    assert sorted(seen) == ["production", "sandbox"]
    assert await isolated.db.google_billing_events.count_documents({"done": True}) == 2
    assert await isolated.db.google_purchase_owners.count_documents({"environment": "sandbox"}) == 2
    assert await isolated.db.google_purchase_owners.count_documents({"environment": "production"}) == 2


@pytest.mark.asyncio
async def test_sandbox_webhook_requires_current_cohort_and_test_is_no_database_access(isolated):
    for environment in ("SANDBOX", "PRODUCTION"):
        class NoDatabase:
            def __getattr__(self, name):
                raise AssertionError("TEST must never touch the database")
        assert await google.receive_webhook(NoDatabase(), *signed_event(environment, event_type="TEST")) == {
            "accepted": True, "ignored": True,
        }
    with pytest.raises(HTTPException) as rejected:
        await google.receive_webhook(isolated.db, *signed_event("SANDBOX", purchaser="unapproved"))
    assert rejected.value.status_code == 403
    assert await isolated.db.google_billing_events.count_documents({}) == 0
    for auth, signature in (("bad", "bad"), ("Bearer synthetic-hook-auth", "bad")):
        with pytest.raises(HTTPException) as denied:
            await google.receive_webhook(NoDatabase(), b"{}", auth, signature)
        assert denied.value.status_code == 401


@pytest.mark.asyncio
async def test_legacy_unlabelled_inbox_is_retained_not_guessed(isolated):
    await isolated.db.google_billing_events.insert_one({
        "_id": "legacy", "app_user_id": "rc-owner", "done": False,
        "next_attempt": google.now() - timedelta(seconds=1), "attempts": 0,
    })
    client = SimpleNamespace(snapshot=AsyncMock(return_value=([], [], {})))
    isolated.monkeypatch.setattr(google, "RevenueCat", lambda cfg: client)
    await google.sweep(isolated.db)
    item = await isolated.db.google_billing_events.find_one({"_id": "legacy"})
    assert item["done"] is False and item["attempts"] == 1 and "environment" not in item


def test_global_sandbox_default_is_not_silently_repurposed(config, monkeypatch):
    monkeypatch.setenv("GOOGLE_BILLING_ISOLATED_SANDBOX_ENABLED", "true")
    monkeypatch.setenv("GOOGLE_BILLING_ENVIRONMENT", "sandbox")
    with pytest.raises(HTTPException) as error:
        google.settings()
    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_concurrent_activation_has_only_one_revision(isolated):
    plan = await activation.preview(isolated.db, isolated.request)
    outcomes = await asyncio.gather(*(
        activation.apply(isolated.db, isolated.request, confirmed_digest=plan["digest"])
        for _ in range(2)
    ), return_exceptions=True)
    assert any(isinstance(outcome, dict) and outcome["applied"] for outcome in outcomes)
    assert all(isinstance(o, dict) or isinstance(o, HTTPException) for o in outcomes), outcomes
    assert await isolated.db.billing_policy_state.count_documents({"id": activation.POLICY_ID}) == 1
    assert (await isolated.db.billing_policy_state.find_one({"id": activation.POLICY_ID}))["revision"] == 1


@pytest.mark.asyncio
async def test_activation_timeout_rolls_back_the_entire_transaction(isolated):
    plan = await activation.preview(isolated.db, isolated.request)
    before = await documents(isolated.db)
    import family_write_fence as fw
    original = fw.run
    async def timed(db, families, action):
        async def block_after_insert(tx):
            await action(tx)
            await asyncio.sleep(1)
        return await original(db, families, block_after_insert, timeout=0.1)
    isolated.monkeypatch.setattr(fw, "run", timed)
    with pytest.raises(HTTPException) as error:
        await activation.apply(isolated.db, isolated.request, confirmed_digest=plan["digest"])
    assert error.value.status_code == 503
    assert before == await documents(isolated.db)


@pytest.mark.asyncio
async def test_concurrent_environment_verification_does_not_share_a_lease(isolated):
    await activate(isolated)
    both_entered = asyncio.Event()
    entered = set()
    class Provider:
        def __init__(self, environment):
            self.environment = environment
        async def snapshot(self, _):
            entered.add(self.environment)
            if len(entered) == 2:
                both_entered.set()
            await asyncio.wait_for(both_entered.wait(), 1)
            return evidence(isolated) if self.environment == "sandbox" else legacy_snapshot("rc-owner")
    await asyncio.gather(
        google.reconcile(isolated.db, "owner", Provider("production"), environment="production"),
        google.reconcile(isolated.db, "owner", Provider("sandbox"), environment="sandbox"),
    )
    user = await isolated.db.users.find_one({"id": "owner"})
    assert set(user["google_subscriptions_v1"]) == {"sandbox", "production"}
    assert all("lock" not in state for state in user["google_billing_state_v1"].values())


@pytest.mark.asyncio
async def test_environment_filter_does_not_let_a_sandbox_snapshot_grant_production_access(isolated):
    await activate(isolated)
    await google.reconcile(isolated.db, "owner", SimpleNamespace(snapshot=AsyncMock(return_value=evidence(isolated))),
                           environment="production")
    user = await isolated.db.users.find_one({"id": "owner"})
    assert not google.google_access(user)
    assert not user["google_subscriptions_v1"]["production"]["has_purchase"]
    assert "sandbox" not in user["google_subscriptions_v1"] and "tier_billing_v1" not in user
    assert await isolated.db.google_purchase_owners.count_documents({}) == 0


@pytest.mark.asyncio
async def test_test_grant_cannot_follow_a_family_move_or_an_approval_removal(isolated):
    # A real legacy-product Sandbox grant must also be bound to the test family,
    # not just tier mirrors. Turning isolation off must not erase that binding.
    sample = legacy_snapshot("rc-owner", environment="sandbox")
    await google.reconcile(isolated.db, "owner", SimpleNamespace(snapshot=AsyncMock(return_value=sample)))
    user = await isolated.db.users.find_one({"id": "owner"})
    assert google.google_access(user)
    user["family_group_id"] = "other-approved-family"
    isolated.monkeypatch.setenv("GOOGLE_BILLING_TEST_FAMILY_IDS", "family,other-approved-family")
    assert not google.google_access(user)
    isolated.monkeypatch.setenv("GOOGLE_BILLING_ISOLATED_SANDBOX_ENABLED", "false")
    assert not google.google_access(user)
    user["family_group_id"] = "family"
    isolated.monkeypatch.setenv("GOOGLE_BILLING_TEST_USER_IDS", "")
    assert not google.google_access(user)


@pytest.mark.asyncio
async def test_signed_lifecycle_endpoint_rejects_wrong_app_without_database_writes(isolated):
    raw, auth, signature = signed_event("SANDBOX")
    payload = json.loads(raw)
    payload["event"]["app_id"] = "another-app"
    raw = json.dumps(payload).encode()
    stamp = str(int(time.time()))
    mac = hmac.new(b"synthetic-hook-signing", stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    before = await documents(isolated.db)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=isolated.app), base_url="https://test.invalid") as http:
        result = await http.post("/api/billing/google/webhook", content=raw, headers={
            "Authorization": auth, "X-RevenueCat-Webhook-Signature": f"t={stamp},v1={mac}",
        })
    assert result.status_code == 400
    assert before == await documents(isolated.db)
