"""Real disposable Mongo transactions; no production/provider requests."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
import pytest

import family_write_fence as fw
import tier_billing_repository as repository
from tier_billing_grants import TierGrant
from test_tier_family_capacity_mongo import db, local_replica, pytestmark


NOW = datetime(2030, 4, 1, tzinfo=timezone.utc)  # Synthetic, not an activation date.


async def run(db, action):
    return await fw.run(db, ["family"], action)


async def add_user(db, account_id, family_id="family"):
    await db.users.insert_one({
        "id": account_id, "family_group_id": family_id,
        "google_billing_id": "rc-" + account_id,
    })


async def proposal(db, target="next", *, at=NOW, revision=0):
    return await run(db, lambda tx: repository.request_handoff(
        tx, "family", "owner", target, revision=revision, at=at,
    ))


async def approve(db, account, pending, *, at=NOW):
    return await run(db, lambda tx: repository.approve_handoff(
        tx, "family", account, pending["id"], at=at,
    ))


def grant(**updates):
    original = TierGrant(
        "owner", "family", "rc-owner", "gold", "month", "synthetic_gold_month",
        "synthetic-sub", NOW + timedelta(days=30), NOW, "sandbox", False,
    )
    return replace(original, **updates)


async def reconcile(db, grants=None, *, at=NOW, account="owner", revision=0,
                    environment="sandbox"):
    return await run(db, lambda tx: repository.reconcile_verified_grants(
        tx, "family", account, [grant()] if grants is None else grants,
        sponsor_revision=revision, environment=environment, at=at,
    ))


@pytest.mark.asyncio
async def test_initial_sponsor_is_current_owner_not_any_paid_member(db):
    await add_user(db, "paid-member")
    await db.users.update_one({"id": "paid-member"}, {"$set": {
        "subscription": {"plan": "family_plan", "status": "active"},
    }})
    result = await run(db, lambda tx: repository.sponsor_state(tx, "family"))
    assert result == {"owner_id": "owner", "sponsor_id": "owner", "revision": 0}
    assert (await db.users.find_one({"id": "paid-member"}))["subscription"]["status"] == "active"


@pytest.mark.asyncio
async def test_handoff_needs_target_consent_and_never_copies_purchase(db):
    await add_user(db, "next")
    pending = await proposal(db)
    assert (await run(db, lambda tx: repository.sponsor_state(tx, "family")))["sponsor_id"] == "owner"
    result = await approve(db, "next", pending)
    assert result == {"completed": True, "revision": 1}
    state = await run(db, lambda tx: repository.sponsor_state(tx, "family"))
    assert state["sponsor_id"] == "next"
    assert "tier_billing_v1" not in await db.users.find_one({"id": "next"})
    assert "billing_sponsor_pending_v1" not in await db.family_groups.find_one({"id": "family"})
    # A lost success response / double tap cannot perform a second handoff.
    assert await approve(db, "next", pending) == result
    assert (await run(db, lambda tx: repository.sponsor_state(tx, "family")))["revision"] == 1


@pytest.mark.asyncio
async def test_later_handoff_needs_existing_sponsor_and_target_and_owner(db):
    await add_user(db, "next")
    await add_user(db, "third")
    await approve(db, "next", await proposal(db))
    pending = await proposal(db, "third", revision=1)
    assert await approve(db, "third", pending) == {"completed": False, "revision": 1}
    assert (await run(db, lambda tx: repository.sponsor_state(tx, "family")))["sponsor_id"] == "next"
    assert await approve(db, "next", pending) == {"completed": True, "revision": 2}


@pytest.mark.asyncio
@pytest.mark.parametrize("change,actor,code", [
    ("expired", "next", 409), ("target_moved", "owner", 409),
    ("owner_changed", "next", 409), ("outsider", "other", 403),
    ("replaced", "next", 409),
])
async def test_stale_or_unauthorized_handoffs_do_not_change_sponsor(db, change, actor, code):
    await add_user(db, "next")
    await add_user(db, "other")
    pending = await proposal(db)
    at = NOW
    if change == "expired":
        at += timedelta(minutes=15)
    elif change == "target_moved":
        await db.users.update_one({"id": "next"}, {"$set": {"family_group_id": "elsewhere"}})
    elif change == "owner_changed":
        await db.family_groups.update_one({"id": "family"}, {"$set": {"owner_user_id": "other"}})
    elif change == "replaced":
        await proposal(db, "other")
    with pytest.raises(HTTPException) as error:
        await approve(db, actor, pending, at=at)
    assert error.value.status_code == code
    assert "billing_sponsor_v1" not in await db.family_groups.find_one({"id": "family"})


@pytest.mark.asyncio
async def test_non_owner_cannot_propose_even_if_existing_sponsor(db):
    await add_user(db, "next")
    await add_user(db, "third")
    await approve(db, "next", await proposal(db))
    with pytest.raises(HTTPException) as error:
        await run(db, lambda tx: repository.request_handoff(
            tx, "family", "next", "third", revision=1, at=NOW,
        ))
    assert error.value.status_code == 403


@pytest.mark.asyncio
async def test_ownership_change_or_departed_sponsor_requires_review(db):
    await add_user(db, "next")
    await approve(db, "next", await proposal(db))
    await db.users.update_one({"id": "next"}, {"$set": {"family_group_id": "elsewhere"}})
    with pytest.raises(HTTPException) as error:
        await run(db, lambda tx: repository.sponsor_state(tx, "family"))
    assert error.value.status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("activated,created,expected", [
    (False, NOW - timedelta(days=1), "not_activated"),
    (True, NOW - timedelta(days=1), "eligible"),
    (True, NOW, "ineligible"),
    (True, None, "review"),
    (True, "unknown", "review"),
])
async def test_grandfather_award_uses_actual_activation_and_account_registration(
    db, activated, created, expected,
):
    if activated:
        await db.billing_policy_state.insert_one({
            "id": "silver_gold_v1", "state": "active", "activation_at": NOW,
        })
    await db.users.update_one({"id": "owner"}, {"$set": {"created_at": created}})
    decision = await run(db, lambda tx: repository.persist_grandfather(
        tx, "family", "owner", at=NOW,
    ))
    assert decision.state == expected
    saved = await db.users.find_one({"id": "owner"})
    assert ("billing_grandfather_v1" in saved) == (expected == "eligible")


@pytest.mark.asyncio
async def test_permanent_award_survives_retry_and_family_and_subscription_changes(db):
    await db.users.update_one({"id": "owner"}, {"$set": {
        "created_at": NOW - timedelta(days=1),
    }})
    await db.billing_policy_state.insert_one({
        "id": "silver_gold_v1", "state": "active", "activation_at": NOW,
    })
    await run(db, lambda tx: repository.persist_grandfather(tx, "family", "owner", at=NOW))
    original = (await db.users.find_one({"id": "owner"}))["billing_grandfather_v1"]
    await db.family_groups.insert_one({"id": "new-family", "owner_user_id": "owner"})
    await db.users.update_one({"id": "owner"}, {"$set": {
        "family_group_id": "new-family", "subscription": {"status": "canceled"},
    }})
    decision = await fw.run(db, ["new-family"], lambda tx: repository.persist_grandfather(
        tx, "new-family", "owner", at=NOW + timedelta(days=60),
    ))
    assert decision.state == "eligible"
    assert (await db.users.find_one({"id": "owner"}))["billing_grandfather_v1"] == original


@pytest.mark.asyncio
async def test_grandfather_write_rolls_back_with_surrounding_transaction(db):
    await db.users.update_one({"id": "owner"}, {"$set": {
        "created_at": NOW - timedelta(days=1),
    }})
    await db.billing_policy_state.insert_one({
        "id": "silver_gold_v1", "state": "active", "activation_at": NOW,
    })
    async def action(tx):
        await repository.persist_grandfather(tx, "family", "owner", at=NOW)
        raise HTTPException(409, "Synthetic rollback")
    with pytest.raises(HTTPException):
        await run(db, action)
    assert "billing_grandfather_v1" not in await db.users.find_one({"id": "owner"})


@pytest.mark.asyncio
@pytest.mark.parametrize("activation", [None, "unknown", NOW + timedelta(seconds=1)])
async def test_invalid_activation_never_creates_a_guessed_award(db, activation):
    await db.users.update_one({"id": "owner"}, {"$set": {
        "created_at": NOW - timedelta(days=1),
    }})
    await db.billing_policy_state.insert_one({
        "id": "silver_gold_v1", "state": "active", "activation_at": activation,
    })
    with pytest.raises(HTTPException) as error:
        await run(db, lambda tx: repository.persist_grandfather(tx, "family", "owner", at=NOW))
    assert error.value.status_code == 503
    assert "billing_grandfather_v1" not in await db.users.find_one({"id": "owner"})


@pytest.mark.asyncio
async def test_ambiguous_existing_award_is_preserved_for_review(db):
    await db.users.update_one({"id": "owner"}, {"$set": {"billing_grandfather_v1": None}})
    result = await run(db, lambda tx: repository.persist_grandfather(
        tx, "family", "owner", at=NOW,
    ))
    assert result.state == "review" and result.member_limit == 2
    assert (await db.users.find_one({"id": "owner"}))["billing_grandfather_v1"] is None


@pytest.mark.asyncio
async def test_reconciliation_is_idempotent_and_preserves_legacy_and_history(db):
    await db.users.update_one({"id": "owner"}, {"$set": {
        "google_billing_id": "rc-owner",
        "subscription": {"plan": "family_plan", "status": "active"},
        "google_subscription": {"legacy": "untouched"},
        "billing_grandfather_v1": {"existing": "untouched"},
    }})
    before = await db.users.find_one({"id": "owner"})
    assert await reconcile(db) == await reconcile(db)
    after = await db.users.find_one({"id": "owner"})
    for key in ("subscription", "google_subscription", "billing_grandfather_v1"):
        assert after[key] == before[key]
    assert len(after["tier_billing_v1"]["sandbox"]["grants"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [
    {"account_id": "other"}, {"family_id": "elsewhere"}, {"billing_id": "other"},
    {"environment": "production"}, {"checked_at": NOW - timedelta(seconds=1)},
    {"access_until": NOW}, {"tier": "platinum"}, {"period": "other"},
])
async def test_reconciliation_rejects_mismatched_or_expired_evidence(db, changes):
    await db.users.update_one({"id": "owner"}, {"$set": {"google_billing_id": "rc-owner"}})
    with pytest.raises(HTTPException) as error:
        await reconcile(db, [grant(**changes)])
    assert error.value.status_code == 409
    assert "tier_billing_v1" not in await db.users.find_one({"id": "owner"})


@pytest.mark.asyncio
async def test_delayed_response_cannot_replace_newer_verification(db):
    await db.users.update_one({"id": "owner"}, {"$set": {"google_billing_id": "rc-owner"}})
    later = NOW + timedelta(minutes=1)
    await reconcile(db, [grant(checked_at=later)], at=later)
    with pytest.raises(HTTPException):
        await reconcile(db, [])
    assert len((await db.users.find_one({"id": "owner"}))["tier_billing_v1"]["sandbox"]["grants"]) == 1


@pytest.mark.asyncio
async def test_cancel_at_period_end_retains_grant_and_expiration_does_not_delete_people(db):
    await db.users.update_one({"id": "owner"}, {"$set": {"google_billing_id": "rc-owner"}})
    await db.alerts.insert_one({"id": "sos", "resolved": False, "family_group_id": "family"})
    await reconcile(db, [grant(cancel_at_period_end=True)])
    before = await db.users.find_one({"id": "owner"})
    assert before["tier_billing_v1"]["sandbox"]["grants"][0]["cancel_at_period_end"] is True
    await reconcile(db, [], at=NOW + timedelta(days=31))
    assert (await db.users.find_one({"id": "owner"}))["tier_billing_v1"]["sandbox"]["grants"] == []
    assert await db.members.count_documents({}) == 1
    assert await db.users.count_documents({}) == 1
    assert await db.alerts.find_one({"id": "sos", "resolved": False})


@pytest.mark.asyncio
async def test_old_sponsor_response_cannot_reconcile_after_handoff(db):
    await add_user(db, "next")
    await db.users.update_one({"id": "owner"}, {"$set": {"google_billing_id": "rc-owner"}})
    await approve(db, "next", await proposal(db))
    with pytest.raises(HTTPException) as error:
        await reconcile(db)
    assert error.value.status_code == 409
    assert "tier_billing_v1" not in await db.users.find_one({"id": "owner"})


@pytest.mark.asyncio
async def test_sandbox_and_production_mirrors_do_not_overwrite_each_other(db):
    await db.users.update_one({"id": "owner"}, {"$set": {"google_billing_id": "rc-owner"}})
    await reconcile(db)
    await reconcile(db, [grant(environment="production")], environment="production")
    mirror = (await db.users.find_one({"id": "owner"}))["tier_billing_v1"]
    assert set(mirror) == {"sandbox", "production"}
    assert mirror["sandbox"]["grants"][0]["environment"] == "sandbox"
    assert mirror["production"]["grants"][0]["environment"] == "production"


@pytest.mark.asyncio
async def test_capacity_reads_enforce_expiry_without_worker_or_webhook(db):
    await db.users.update_one({"id": "owner"}, {"$set": {"google_billing_id": "rc-owner"}})
    await reconcile(db, [grant(cancel_at_period_end=True)])
    async def read(at):
        return await run(db, lambda tx: repository.authorized_tier_grants(
            tx, "family", environment="sandbox", at=at,
        ))
    assert len(await read(NOW)) == 1
    assert await read(NOW + timedelta(days=30)) == ()
    # Expiry filtering is a read, not data deletion or a webhook simulation.
    assert len((await db.users.find_one({"id": "owner"}))["tier_billing_v1"]["sandbox"]["grants"]) == 1


@pytest.mark.asyncio
async def test_handoff_requires_new_sponsors_own_verified_subscription(db):
    await db.users.update_one({"id": "owner"}, {"$set": {"google_billing_id": "rc-owner"}})
    await reconcile(db)
    await add_user(db, "next")
    await approve(db, "next", await proposal(db))
    result = await run(db, lambda tx: repository.authorized_tier_grants(
        tx, "family", environment="sandbox", at=NOW,
    ))
    assert result == ()


@pytest.mark.asyncio
async def test_non_owner_legacy_review_does_not_revoke_or_rewrite_billing(db):
    await add_user(db, "legacy-paid")
    await add_user(db, "unpaid")
    await db.users.update_one({"id": "legacy-paid"}, {"$set": {
        "subscription": {"plan": "family_plan", "status": "active", "id": "synthetic-stripe"},
    }})
    original = await db.users.find_one({"id": "legacy-paid"})
    result = await run(db, lambda tx: repository.legacy_migration_cases(
        tx, "family",
        legacy_is_paid=lambda user: (user.get("subscription") or {}).get("status") == "active",
    ))
    assert result == [{"account_id": "legacy-paid", "reason": "legitimate_non_owner_legacy"}]
    assert await db.users.find_one({"id": "legacy-paid"}) == original


@pytest.mark.asyncio
async def test_handoff_completion_and_authorization_roll_back_together(db):
    await add_user(db, "next")
    pending = await proposal(db)
    before = await db.family_groups.find_one({"id": "family"})
    async def fail(tx):
        await repository.approve_handoff(tx, "family", "next", pending["id"], at=NOW)
        raise HTTPException(409, "Synthetic late failure")
    with pytest.raises(HTTPException):
        await run(db, fail)
    assert await db.family_groups.find_one({"id": "family"}) == before
