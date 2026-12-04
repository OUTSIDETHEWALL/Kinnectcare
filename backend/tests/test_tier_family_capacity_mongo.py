"""Candidate helper integration, NOT acceptance of existing endpoint wiring.

Owned disposable loopback replica only; imports the established safety fixture.
"""
import asyncio
import uuid

from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient
import pytest
import pytest_asyncio

from test_email_links_mongo_integration import local_replica, pytestmark
import family_write_fence as fw
import tier_family_capacity as capacity
from tier_billing_policy import Capacity


@pytest_asyncio.fixture
async def db(local_replica):
    assert local_replica.startswith("mongodb://127.0.0.1:")
    client = AsyncIOMotorClient(local_replica, tz_aware=True)
    name = "disposable_tier_capacity_" + uuid.uuid4().hex
    database = client[name]
    await database.family_groups.insert_one({"id": "family", "owner_user_id": "owner"})
    await database.users.insert_one({"id": "owner", "family_group_id": "family"})
    await database.members.insert_one({"id": "owner-profile", "user_id": "owner", "family_group_id": "family"})
    try:
        yield database
    finally:
        await client.drop_database(name)
        client.close()


def row(member_id="dependent"):
    return {"id": member_id, "family_group_id": "family", "owner_id": "owner", "name": "Synthetic dependent"}


def resolver(limit=3):
    async def resolve(tx, family_id):
        assert isinstance(tx, fw.SessionDatabase)
        assert family_id in tx.families
        return Capacity("test", limit)
    return resolve


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [2, 3, 9])
async def test_concurrent_dependents_cannot_use_same_final_slot(db, limit):
    for i in range(limit - 2):
        await db.members.insert_one(row(f"existing-{i}"))
    results = await asyncio.gather(
        *(capacity.create_dependent(db, row(f"candidate-{i}"), "owner", resolver(limit)) for i in range(2)),
        return_exceptions=True,
    )
    assert sum(isinstance(x, str) for x in results) == 1
    failures = [x for x in results if isinstance(x, HTTPException)]
    assert len(failures) == 1 and failures[0].status_code == 402, results
    assert await db.members.count_documents({"family_group_id": "family"}) == limit


@pytest.mark.asyncio
async def test_missing_owner_profile_still_counts_account_holder(db):
    await db.members.delete_one({"id": "owner-profile"})
    await capacity.create_dependent(db, row("one"), "owner", resolver(2))
    with pytest.raises(HTTPException) as error:
        await capacity.create_dependent(db, row("two"), "owner", resolver(2))
    assert error.value.status_code == 402
    assert await db.members.count_documents({}) == 1  # owner exists in users, not repaired


@pytest.mark.asyncio
async def test_repeated_identity_does_not_duplicate_or_overwrite_member(db):
    assert await capacity.create_dependent(db, row(), "owner", resolver(2)) == "dependent"
    changed = {**row(), "name": "Must not overwrite"}
    assert await capacity.create_dependent(db, changed, "owner", resolver(2)) == "dependent"
    assert await db.members.count_documents({}) == 2
    assert (await db.members.find_one({"id": "dependent"}))["name"] == "Synthetic dependent"


@pytest.mark.asyncio
@pytest.mark.parametrize("case,code", [("not_owner", 403), ("moved", 409), ("deleted", 401)])
async def test_fresh_transaction_authority_is_required(db, case, code):
    if case == "not_owner":
        await db.family_groups.update_one({"id": "family"}, {"$set": {"owner_user_id": "another"}})
    elif case == "moved":
        await db.users.update_one({"id": "owner"}, {"$set": {"family_group_id": "another"}})
    else:
        await db.users.delete_one({"id": "owner"})
    with pytest.raises(HTTPException) as error:
        await capacity.create_dependent(db, row(), "owner", resolver())
    assert error.value.status_code == code
    assert await db.members.count_documents({"id": "dependent"}) == 0


@pytest.mark.asyncio
async def test_failure_after_insert_rolls_back_member_and_fence(db, monkeypatch):
    real = fw.run
    async def abort_after_write(database, families, action):
        async def fail(tx):
            await action(tx)
            raise HTTPException(409, "Synthetic late failure")
        return await real(database, families, fail)
    monkeypatch.setattr(fw, "run", abort_after_write)
    with pytest.raises(HTTPException):
        await capacity.create_dependent(db, row(), "owner", resolver())
    assert await db.members.count_documents({"id": "dependent"}) == 0
    assert "family_write_epoch" not in await db.family_groups.find_one({"id": "family"})


@pytest.mark.asyncio
async def test_timeout_aborts_callback_writes_without_partial_member(db, monkeypatch):
    real = fw.run
    async def short(database, families, action):
        return await real(database, families, action, timeout=0.1)
    async def blocked(tx, family_id):
        await tx.capacity_attempts.insert_one({"id": "must-rollback"})
        await asyncio.Event().wait()
    monkeypatch.setattr(fw, "run", short)
    with pytest.raises(HTTPException) as error:
        await capacity.create_dependent(db, row(), "owner", blocked)
    assert error.value.status_code == 503
    assert await db.members.count_documents({"id": "dependent"}) == 0
    assert await db.capacity_attempts.count_documents({}) == 0


@pytest.mark.asyncio
async def test_resolver_failure_is_not_free_or_unlimited_fallback(db):
    async def unavailable(tx, family_id):
        raise HTTPException(503, "Synthetic verification unavailable")
    with pytest.raises(HTTPException) as error:
        await capacity.create_dependent(db, row(), "owner", unavailable)
    assert error.value.status_code == 503
    assert not await db.members.find_one({"id": "dependent"})


@pytest.mark.asyncio
async def test_over_capacity_denial_does_not_touch_active_sos_or_existing_people(db):
    await db.alerts.insert_one({"id": "active-sos", "type": "sos", "resolved": False,
                                "family_group_id": "family"})
    original = await db.alerts.find_one({"id": "active-sos"})
    for i in range(3):
        await db.members.insert_one(row(f"existing-{i}"))
    with pytest.raises(HTTPException) as error:
        await capacity.create_dependent(db, row(), "owner", resolver(2))
    assert error.value.status_code == 402
    assert error.value.detail["over_capacity"] is True
    assert await db.members.count_documents({}) == 4
    assert await db.alerts.find_one({"id": "active-sos"}) == original


@pytest.mark.asyncio
async def test_capacity_cannot_run_outside_existing_family_fence(db):
    with pytest.raises(RuntimeError):
        await capacity.population(db, "family")
