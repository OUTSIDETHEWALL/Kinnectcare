import asyncio
import copy

import pytest
from fastapi import HTTPException

import family_write_fence as fw
import tier_public_activation as public
from test_tier_billing_integration_mongo import setup
from test_google_billing import config
from test_tier_family_capacity_mongo import db, local_replica, pytestmark


async def configure(setup):
    setup.monkeypatch.setenv("GOOGLE_BILLING_ISOLATED_SANDBOX_ENABLED", "true")
    setup.monkeypatch.setenv("SILVER_GOLD_PUBLIC_PURCHASES_ENABLED", "true")
    old = await setup.db.billing_policy_state.find_one({"id": "silver_gold_v1"})
    await setup.db.billing_policy_state.delete_many({"id": "silver_gold_v1"})
    return {
        "expected_revision": 0, "state": "active", "offering_id": "synthetic-reviewed",
        "products": copy.deepcopy(old["products"]),
    }


@pytest.mark.asyncio
async def test_public_preview_does_not_write_and_apply_is_idempotent_with_immutable_cutoff(setup):
    value = await configure(setup)
    plan = await public.preview(setup.db, value)
    assert await setup.db.billing_policy_state.count_documents({"id": public.POLICY_ID}) == 0
    result = await public.apply(setup.db, value, confirmed_digest=plan["digest"])
    repeated = await public.apply(setup.db, value, confirmed_digest=plan["digest"])
    assert repeated["already_applied"] and result["activation_at"] == repeated["activation_at"]
    value.update(expected_revision=1, state="paused")
    plan = await public.preview(setup.db, value)
    paused = await public.apply(setup.db, value, confirmed_digest=plan["digest"])
    assert paused["activation_at"] == result["activation_at"]
    assert await setup.db.billing_grandfather_v1.count_documents({}) == 0


@pytest.mark.asyncio
async def test_public_preview_rejects_wrong_digest_and_sandbox_default(setup):
    value = await configure(setup)
    with pytest.raises(HTTPException):
        await public.apply(setup.db, value, confirmed_digest="0" * 64)
    setup.monkeypatch.setenv("GOOGLE_BILLING_ENVIRONMENT", "sandbox")
    with pytest.raises(HTTPException):
        await public.preview(setup.db, value)
    assert await setup.db.billing_policy_state.count_documents({}) == 0


@pytest.mark.asyncio
async def test_public_purchase_lock_can_be_previewed_but_cannot_establish_cutoff(setup):
    value = await configure(setup)
    setup.monkeypatch.delenv("SILVER_GOLD_PUBLIC_PURCHASES_ENABLED")
    plan = await public.preview(setup.db, value)
    assert plan["ready_to_apply"] is False
    with pytest.raises(HTTPException) as error:
        await public.apply(setup.db, value, confirmed_digest=plan["digest"])
    assert error.value.status_code == 503
    assert await setup.db.billing_policy_state.count_documents({}) == 0


@pytest.mark.asyncio
async def test_registration_and_public_cutoff_share_transaction_fence(setup):
    value = await configure(setup)
    plan = await public.preview(setup.db, value)
    entered, release = asyncio.Event(), asyncio.Event()
    user = {"id": "newly-registered"}
    attempts = []
    async def register(tx):
        await public.registration_stamp(tx, user)
        assert tx.session.in_transaction
        attempts.append(user["billing_registration_epoch"])
        entered.set()
        await release.wait()
        await tx.users.insert_one(user)
    pending_registration = asyncio.create_task(fw.run(setup.db, [], register))
    await entered.wait()
    assert await setup.db.billing_activation_clock.count_documents({}) == 0
    activation = asyncio.create_task(public.apply(setup.db, value, confirmed_digest=plan["digest"]))
    await asyncio.sleep(.05)
    activated_first = activation.done()
    release.set()
    await pending_registration
    result = await activation
    saved = await setup.db.users.find_one({"id": user["id"]})
    policy = await setup.db.billing_policy_state.find_one({"id": public.POLICY_ID})
    if activated_first:
        assert len(attempts) >= 2
        assert saved["billing_registration_epoch"] > policy["activation_epoch"]
        assert saved["created_at"] >= result["activation_at"]
    else:
        assert saved["billing_registration_epoch"] < policy["activation_epoch"]
