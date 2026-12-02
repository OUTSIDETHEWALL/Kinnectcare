"""Removal deadline regressions on synthetic, loopback-only MongoDB data."""
import asyncio
import time
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI, Request
from motor.motor_asyncio import AsyncIOMotorClient

from test_email_links_mongo_integration import (
    APP_NAME, fg, local_replica, scenario, snapshot, pytestmark,
)
from test_family_transfer_deadline_mongo import TransferLatency
from test_invitation_removal_mongo import alternate_join, remove
import family_write_fence as fw


async def complete_snapshot(db):
    result = await snapshot(db)
    for name in ("families", "medication_occurrences", "med_notifications"):
        result[name] = await db[name].find({}, {"_id": 0}).sort("id", 1).to_list(100)
    return result


@asynccontextmanager
async def delayed_removal(s, uri):
    assert uri.startswith("mongodb://127.0.0.1:")
    latency = TransferLatency()
    client = AsyncIOMotorClient(
        uri, appname=APP_NAME, event_listeners=[latency],
        serverSelectionTimeoutMS=5000,
    )
    db = client[s.db.name]

    async def actor(request: Request):
        return await db.users.find_one({"id": "owner"})

    app = FastAPI()
    app.include_router(fg.build_router(db, actor), prefix="/api")
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="https://test.invalid",
        ) as http:
            yield http, latency
    finally:
        client.close()


@pytest.mark.asyncio
async def test_removal_survives_accumulated_latency_and_repeat_is_read_only(
    scenario, local_replica,
):
    s = scenario
    await alternate_join(s)
    before = await complete_snapshot(s.db)
    async with delayed_removal(s, local_replica) as (http, latency):
        started = time.monotonic()
        response = await http.post("/api/family-group/remove-member", json={"user_id": "invitee"})
        elapsed = time.monotonic() - started
    assert response.status_code == 200, response.text
    assert elapsed > 1.0  # The former whole-transaction deadline.
    assert latency.commands.count("commitTransaction") == 1
    user = await s.db.users.find_one({"id": "invitee"})
    destination = user["family_group_id"]
    assert destination not in ("solo", "target", "unrelated")
    assert user["family_group_role"] == "owner"
    assert user["location_sharing_enabled"] is False
    assert await s.db.family_groups.count_documents({"id": destination, "owner_user_id": "invitee"}) == 1
    member = await s.db.members.find_one({"id": "self"})
    assert member["family_group_id"] == destination
    assert member["location_sharing_enabled"] is False
    assert member["latitude"] is None and member["longitude"] is None
    assert (await s.db.family_invites.find_one({"id": "invitation"}))["status"] == "revoked"
    after = await complete_snapshot(s.db)
    for collection in fg.DATA_COLLECTIONS:
        assert len(after[collection]) == len(before[collection])
        for record in after[collection]:
            if record.get("owner_id") == "invitee":
                assert record["family_group_id"] == destination
    assert (await s.db.users.find_one({"id": "owner"}))["family_group_id"] == "target"
    assert (await remove(s)).status_code == 404
    assert await complete_snapshot(s.db) == after  # No extra solo group or relationship.


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["exception", "timeout", "cancel_request"])
async def test_removal_rolls_back_all_partial_transfer_writes(scenario, monkeypatch, failure):
    s = scenario
    await alternate_join(s)
    await s.db.medication_occurrences.insert_one({
        "id": "dose", "member_id": "self", "reminder_id": "reminders",
        "family_group_id": "target", "family_state": "pending",
    })
    await s.db.med_notifications.insert_one({
        "id": "notification", "member_id": "self", "reminder_id": "reminders",
        "family_group_id": "target",
    })
    before = await complete_snapshot(s.db)
    original = fg.sh.move_verified_self_records
    entered = asyncio.Event()

    async def fail_after_move(tx, *args):
        await original(tx, *args)
        moved = await tx.users.find_one({"id": "invitee"})
        assert moved["family_group_id"] != "target"
        assert await tx.family_groups.find_one({"id": moved["family_group_id"]})
        assert (await tx.family_invites.find_one({"id": "invitation"}))["status"] == "revoked"
        assert (await tx.medication_occurrences.find_one({"id": "dose"}))["family_group_id"] == moved["family_group_id"]
        entered.set()
        if failure == "exception":
            raise RuntimeError("Synthetic failure after partial removal writes")
        await asyncio.Event().wait()

    monkeypatch.setattr(fg.sh, "move_verified_self_records", fail_after_move)
    started = time.monotonic()
    request = asyncio.create_task(remove(s))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        if failure == "cancel_request":
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
        else:
            response = await asyncio.wait_for(request, 15)
            assert response.status_code == (503 if failure == "timeout" else 500)
            if failure == "timeout":
                assert response.json()["detail"] == "Transfer timed out; check your family before retrying."
                assert 9 <= time.monotonic() - started < 15
    finally:
        if not request.done():
            request.cancel()
            await asyncio.gather(request, return_exceptions=True)
    assert await complete_snapshot(s.db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("actor,target,status", [
    ("invitee", "owner", 403),
    ("owner", "owner", 400),
    ("owner", "missing", 404),
])
async def test_removal_authorization_failures_do_not_change_records(
    scenario, actor, target, status,
):
    s = scenario
    await alternate_join(s)
    before = await complete_snapshot(s.db)
    response = await s.http.post(
        "/api/family-group/remove-member", headers={"x-test-actor": actor},
        json={"user_id": target},
    )
    assert response.status_code == status
    assert await complete_snapshot(s.db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("commit_case", ["slow_command", "unknown_result"])
async def test_removal_handles_delayed_or_uncertain_commit(scenario, monkeypatch, commit_case):
    s = scenario
    await alternate_join(s)
    calls = []
    original = fg.sh.move_verified_self_records

    async def counted(*args):
        calls.append("move")
        return await original(*args)

    monkeypatch.setattr(fg.sh, "move_verified_self_records", counted)
    failure = ({"blockConnection": True, "blockTimeMS": 1200} if commit_case == "slow_command"
               else {"errorCode": 64, "errorLabels": ["UnknownTransactionCommitResult"]})
    await s.mongo.admin.command({
        "configureFailPoint": "failCommand", "mode": {"times": 1},
        "data": {"failCommands": ["commitTransaction"], "appName": APP_NAME, **failure},
    })
    try:
        response = await remove(s)
        assert response.status_code == 200, response.text
        assert calls == ["move"]  # Retry commit, never duplicate the domain transfer.
        user = await s.db.users.find_one({"id": "invitee"})
        assert user["family_group_id"] != "target"
        assert await s.db.family_groups.count_documents({"owner_user_id": "invitee"}) == 1
        assert (await s.db.family_invites.find_one({"id": "invitation"}))["status"] == "revoked"
    finally:
        await s.mongo.admin.command({"configureFailPoint": "failCommand", "mode": "off"})


@pytest.mark.asyncio
async def test_driver_and_local_server_support_transfer_budget(scenario):
    client = scenario.mongo
    assert client.options.timeout is None
    assert client.options.pool_options.socket_timeout is None
    limits = await client.admin.command({"getParameter": 1, "transactionLifetimeLimitSeconds": 1})
    assert limits["transactionLifetimeLimitSeconds"] > fw.FAMILY_TRANSFER_TIMEOUT_SECONDS
    assert fw.FAMILY_TRANSFER_TIMEOUT_SECONDS == 10.0
    assert fw.transaction.__kwdefaults__["timeout"] == 1.0
    assert fw.run.__kwdefaults__["timeout"] == 2.0  # Shared/SOS budgets unchanged.
