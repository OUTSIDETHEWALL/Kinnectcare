"""Billing status must not queue behind unrelated family write transactions."""
import asyncio
import copy

from fastapi import HTTPException
import pytest

import family_write_fence as fw
import tier_billing_runtime as tiers
from test_tier_billing_integration_mongo import setup, config, db, local_replica, pytestmark


@pytest.mark.asyncio
@pytest.mark.parametrize("persist", [False, True])
async def test_status_read_does_not_contend_but_persistence_stays_fenced(setup, persist):
    acquired, release = asyncio.Event(), asyncio.Event()
    before = await setup.db.family_groups.find_one({"id": "family"})

    async def hold(tx):
        acquired.set()
        await release.wait()

    writer = asyncio.create_task(fw.run(setup.db, ["family"], hold, timeout=5))
    try:
        await asyncio.wait_for(acquired.wait(), 1)
        if persist:
            with pytest.raises(HTTPException) as error:
                await tiers.status(setup.db, "owner", persist=True, refresh_expired=False)
            assert error.value.status_code == 503
            assert "Family operation timed out" in error.value.detail
        else:
            result = await asyncio.wait_for(
                tiers.status(setup.db, "owner", refresh_expired=False), 1,
            )
            assert result["available"] is True
            assert result["is_sponsor"] is True
    finally:
        release.set()
        await writer
    after = await setup.db.family_groups.find_one({"id": "family"})
    assert after["family_write_epoch"] == before.get("family_write_epoch", 0) + 1
    assert "billing_grandfather_v1" not in await setup.db.users.find_one({"id": "owner"})


@pytest.mark.asyncio
async def test_status_deadline_aborts_grandfather_and_fence_writes(setup, monkeypatch):
    await setup.db.alerts.insert_one({
        "id": "preserved-sos", "family_group_id": "family", "resolved": False,
    })
    before = {
        name: copy.deepcopy(await setup.db[name].find({}).sort("_id", 1).to_list(100))
        for name in ("users", "family_groups", "alerts", "billing_policy_state")
    }
    saw_uncommitted_award = False

    async def slow_population(tx, family_id):
        nonlocal saw_uncommitted_award
        user = await tx.users.find_one({"id": "owner"})
        saw_uncommitted_award = bool(user.get("billing_grandfather_v1"))
        await asyncio.sleep(3)

    monkeypatch.setattr(tiers.membership, "population", slow_population)
    with pytest.raises(HTTPException) as error:
        await tiers.status(setup.db, "owner", persist=True, refresh_expired=False)
    assert error.value.status_code == 503
    assert saw_uncommitted_award, "Exercise real provisional writes, not an early rejection"
    for name, rows in before.items():
        assert await setup.db[name].find({}).sort("_id", 1).to_list(100) == rows


@pytest.mark.asyncio
async def test_read_only_status_cannot_write_or_extend_its_deadline(setup, monkeypatch):
    original = tiers.resolve

    async def forbidden(tx, family_id, **kwargs):
        await tx.users.update_one({"id": "owner"}, {"$set": {"unexpected": True}})

    monkeypatch.setattr(tiers, "resolve", forbidden)
    with pytest.raises(RuntimeError, match="snapshot cannot write"):
        await tiers.status(setup.db, "owner", refresh_expired=False)
    assert "unexpected" not in await setup.db.users.find_one({"id": "owner"})

    async def stalled(tx, family_id, **kwargs):
        await original(tx, family_id, **kwargs)
        await asyncio.sleep(3)

    monkeypatch.setattr(tiers, "resolve", stalled)
    with pytest.raises(HTTPException) as error:
        await asyncio.wait_for(tiers.status(setup.db, "owner", refresh_expired=False), 2.8)
    assert error.value.status_code == 503
    assert "Billing access verification timed out" in error.value.detail
    assert "family_write_epoch" not in await setup.db.family_groups.find_one({"id": "family"})


@pytest.mark.asyncio
async def test_status_rechecks_membership_inside_the_snapshot(setup, monkeypatch):
    original = fw.actor_in_family

    async def membership_changed(tx, actor_id, family_id, **kwargs):
        # The request's initial user/policy reads have completed. Revoke the
        # family association before the snapshot's first authorization read.
        await setup.db.users.update_one({"id": actor_id}, {"$set": {"family_group_id": "other"}})
        return await original(tx, actor_id, family_id, **kwargs)

    monkeypatch.setattr(fw, "actor_in_family", membership_changed)
    with pytest.raises(HTTPException) as error:
        await tiers.status(setup.db, "owner", refresh_expired=False)
    assert error.value.status_code == 409
    assert error.value.detail == "Your family changed; reopen this action."
    assert "family_write_epoch" not in await setup.db.family_groups.find_one({"id": "family"})
