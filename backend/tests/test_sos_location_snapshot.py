"""Incident GPS history, real owned loopback transactions; never production."""
import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from fastapi import HTTPException

from test_email_links_mongo_integration import local_replica, scenario, pytestmark
from test_location_consent_write_race import server
import family_write_fence as fw
import sos_history
import sos_location_snapshot as snapshots


@pytest_asyncio.fixture
async def incident(scenario, monkeypatch):
    db = scenario.db
    now = datetime.now(timezone.utc)
    now = now.replace(microsecond=now.microsecond // 1000 * 1000)
    await db.members.update_one({"id": "self"}, {"$set": {
        "location_sharing_enabled": True, "location_consent_generation": 3,
        "latitude": 12.5, "longitude": 24.5, "coordinate_captured_at": now,
    }})
    await db.alerts.insert_one({
        "id": "emergency", "owner_id": "invitee", "family_group_id": "solo",
        "member_id": "invitee", "member_name": "Synthetic Person",
        "type": "sos", "severity": "critical", "title": "Synthetic SOS",
        "message": "Synthetic SOS", "resolved": False, "acknowledged": False,
        "latitude": None, "longitude": None,
        "created_at": now - timedelta(seconds=10),
    })
    monkeypatch.setattr(server, "db", db)
    monkeypatch.setattr(server, "push_to_family_group", AsyncMock())
    return db, now


async def save(incident, **overrides):
    db, captured = incident
    args = dict(actor_id="invitee", family_id="solo", alert_id="emergency",
                member_id="self", captured_at=captured, generation=3)
    args.update(overrides)
    return await snapshots.save(db, **args)


async def stored(db):
    return await db.alerts.find_one({"id": "emergency"}, {"_id": 0})


@pytest.mark.asyncio
async def test_capture_resolution_reload_and_later_movement_keep_exact_incident(incident):
    db, captured = incident
    assert await save(incident)
    original = (await stored(db))[snapshots.PRIVATE_FIELD]
    assert await save(incident) is False
    actor = await db.users.find_one({"id": "invitee"})
    response = await server.resolve_alert("emergency", actor)
    assert response["alert"]["emergency_location"]["latitude"] == 12.5
    assert snapshots.instant(response["alert"]["emergency_location"]["captured_at"]) == captured.replace(microsecond=captured.microsecond // 1000 * 1000)
    resolution = (await stored(db))["resolved_at"]
    await db.members.update_one({"id": "self"}, {"$set": {
        "latitude": 60, "longitude": 70,
        "coordinate_captured_at": captured + timedelta(minutes=1),
    }})
    result = await sos_history.read_family_alerts(db, "invitee", "solo")
    visible = next(row for row in result if row["id"] == "emergency")
    assert visible["emergency_location"]["latitude"] == 12.5
    assert snapshots.PRIVATE_FIELD not in visible
    assert await save(incident) is False
    assert (await stored(db))[snapshots.PRIVATE_FIELD] == original
    retry = await server.resolve_alert("emergency", actor)
    assert retry["already_resolved"] is True
    assert (await stored(db))["resolved_at"] == resolution


@pytest.mark.asyncio
async def test_pre_sos_snapshot_round_trip_resolution_and_history_serialize_utc(incident):
    db, now = incident
    captured = now - timedelta(seconds=20)
    await db.members.update_one({"id": "self"}, {"$set": {
        "coordinate_captured_at": captured, "location_consent_generation": 0,
    }})
    await db.alerts.update_one({"id": "emergency"}, {"$set": {
        "created_at": captured + timedelta(milliseconds=6617),
    }})
    assert await save(incident, captured_at=captured, generation=0)
    original = (await stored(db))[snapshots.PRIVATE_FIELD]
    assert original["captured_at"].tzinfo is None
    actor = await db.users.find_one({"id": "invitee"})
    resolved = await server.resolve_alert("emergency", actor)
    history = await sos_history.read_family_alerts(db, "invitee", "solo")
    historical = server.Alert(**next(r for r in history if r["id"] == "emergency")).model_dump(mode="json")
    for payload in (resolved["alert"], historical):
        wire = payload["emergency_location"]["captured_at"]
        assert wire.endswith(("+00:00", "Z"))
        assert datetime.fromisoformat(wire.replace("Z", "+00:00")) == captured
        assert payload["emergency_location"]["latitude"] == original["latitude"]
        assert payload["emergency_location"]["longitude"] == original["longitude"]
    assert (await stored(db))[snapshots.PRIVATE_FIELD] == original


@pytest.mark.asyncio
async def test_post_resolution_snapshot_is_still_hidden_without_rewriting_history(incident):
    db, captured = incident
    assert await save(incident)
    original = (await stored(db))[snapshots.PRIVATE_FIELD]
    # Invalid retained evidence predating the current read, not a future clock.
    await db.alerts.update_one({"id": "emergency"}, {"$set": {
        "resolved": True, "resolved_at": captured - timedelta(seconds=1),
    }})
    projected = await snapshots.expose(db, await stored(db))
    assert "emergency_location" not in projected
    assert projected["has_saved_emergency_location"] is True
    assert (await stored(db))[snapshots.PRIVATE_FIELD] == original


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["pre-incident", "future", "undated", "invalid GPS",
                                  "sharing off", "generation", "wrong member", "wrong family",
                                  "wrong incident", "unrelated actor", "ambiguous subject"])
async def test_rejects_unassociated_or_unauthorized_location(incident, change):
    db, captured = incident
    overrides = {}
    update = {}
    if change == "pre-incident":
        update["coordinate_captured_at"] = captured - timedelta(seconds=71)
        overrides["captured_at"] = update["coordinate_captured_at"]
    if change == "future":
        update["coordinate_captured_at"] = captured + timedelta(days=1)
        overrides["captured_at"] = update["coordinate_captured_at"]
    if change == "undated": update["coordinate_captured_at"] = None
    if change == "invalid GPS": update["latitude"] = 99
    if change == "sharing off": update["location_sharing_enabled"] = False
    if change == "generation": overrides["generation"] = 2
    if change == "wrong member": overrides["member_id"] = "other"
    if change == "wrong family": overrides["family_id"] = "target"
    if change == "wrong incident": overrides["alert_id"] = "other"
    if change == "unrelated actor": overrides["actor_id"] = "owner"
    if update: await db.members.update_one({"id": "self"}, {"$set": update})
    if change == "ambiguous subject":
        await db.members.insert_one({"id": "duplicate", "user_id": "invitee", "family_group_id": "solo"})
    with pytest.raises(HTTPException):
        await save(incident, **overrides)
    assert snapshots.PRIVATE_FIELD not in await stored(db)


@pytest.mark.asyncio
async def test_newer_saved_fix_wins_and_no_existing_coordinates_are_overwritten(incident):
    db, captured = incident
    await db.alerts.update_one({"id": "emergency"}, {"$set": {"latitude": 1, "longitude": 2}})
    assert await save(incident)
    # Use a past, valid instant without sleeping in the test.
    await db.members.update_one({"id": "self"}, {"$set": {
        "coordinate_captured_at": captured - timedelta(seconds=1), "latitude": 13,
    }})
    assert await save(incident, captured_at=captured - timedelta(seconds=1)) is False
    row = await stored(db)
    assert row[snapshots.PRIVATE_FIELD]["latitude"] == 12.5
    assert (row["latitude"], row["longitude"]) == (1, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["off", "generation", "relinked", "moved", "owner left"])
async def test_history_withdrawal_redacts_but_does_not_delete_snapshot(incident, change):
    db, captured = incident
    await save(incident)
    original = (await stored(db))[snapshots.PRIVATE_FIELD]
    if change == "owner left":
        await db.users.update_one({"id": "invitee"}, {"$set": {"family_group_id": "target"}})
    else:
        field, value = {
            "off": ("location_sharing_enabled", False),
            "generation": ("location_consent_generation", 4),
            "relinked": ("user_id", "owner"),
            "moved": ("family_group_id", "target"),
        }[change]
        await db.members.update_one({"id": "self"}, {"$set": {field: value}})
    view = await snapshots.expose(db, await stored(db))
    assert "emergency_location" not in view
    assert view["has_saved_emergency_location"] is True
    assert snapshots.PRIVATE_FIELD not in view
    assert (await stored(db))[snapshots.PRIVATE_FIELD] == original


@pytest.mark.asyncio
async def test_concurrent_withdrawal_cannot_publish_old_generation(incident, monkeypatch):
    db, captured = incident
    read, resume = asyncio.Event(), asyncio.Event()
    original = snapshots.subject_profile
    first = True
    async def pause(*args):
        nonlocal first
        result = await original(*args)
        if first:
            first = False
            read.set()
            await resume.wait()
        return result
    monkeypatch.setattr(snapshots, "subject_profile", pause)
    task = asyncio.create_task(save(incident))
    await asyncio.wait_for(read.wait(), 3)
    await db.members.update_one({"id": "self"}, {"$set": {"location_sharing_enabled": False},
                                               "$inc": {"location_consent_generation": 1}})
    resume.set()
    with pytest.raises(HTTPException):
        await task
    assert snapshots.PRIVATE_FIELD not in await stored(db)


@pytest.mark.asyncio
async def test_failure_after_member_fence_rolls_back_every_write(incident, monkeypatch):
    db, captured = incident
    before_member = await db.members.find_one({"id": "self"})
    before_alert = await stored(db)
    async def update(collection, query, mutation, **kwargs):
        if collection.collection.name == "alerts" and snapshots.PRIVATE_FIELD in mutation.get("$set", {}):
            raise RuntimeError("Synthetic transaction failure")
        return await collection.collection.update_one(query, mutation, session=collection.session, **kwargs)
    monkeypatch.setattr(fw.SessionCollection, "update_one", update, raising=False)
    with pytest.raises(RuntimeError, match="Synthetic"):
        await save(incident)
    assert await db.members.find_one({"id": "self"}) == before_member
    assert await stored(db) == before_alert


@pytest.mark.asyncio
async def test_upload_capture_works_without_a_detail_screen_and_skips_ambiguity(incident):
    db, captured = incident
    await snapshots.capture_upload(db, "invitee", "solo", "self", "invitee", captured, 3)
    assert (await stored(db))[snapshots.PRIVATE_FIELD]["latitude"] == 12.5
    await db.alerts.update_one({"id": "emergency"}, {"$unset": {snapshots.PRIVATE_FIELD: ""}})
    copy = {**await stored(db), "id": "second-emergency"}
    await db.alerts.insert_one(copy)
    await snapshots.capture_upload(db, "invitee", "solo", "self", "invitee", captured, 3)
    assert snapshots.PRIVATE_FIELD not in await stored(db)


@pytest.mark.asyncio
async def test_http_requires_authentication_and_ignores_client_coordinate_claims(incident):
    db, captured = incident
    previous = dict(server.app.dependency_overrides)
    try:
        server.app.dependency_overrides.clear()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="https://test.invalid") as client:
            path = "/api/alerts/emergency/location-snapshot"
            payload = {"member_id": "self", "captured_at": captured.isoformat(), "consent_generation": 3}
            assert (await client.post(path, json=payload)).status_code in (401, 403)
            async def actor():
                return await db.users.find_one({"id": "invitee"})
            server.app.dependency_overrides[server.get_current_user] = actor
            assert (await client.post(path, json={**payload, "consent_generation": True})).status_code == 422
            response = await client.post(path, json={**payload, "latitude": 88, "longitude": 99})
            assert response.status_code == 200 and response.json()["saved"] is True
            assert (await stored(db))[snapshots.PRIVATE_FIELD]["latitude"] == 12.5
    finally:
        server.app.dependency_overrides.clear()
        server.app.dependency_overrides.update(previous)


@pytest.mark.asyncio
async def test_capture_and_resolution_serialize_without_a_post_resolution_backfill(incident):
    db, captured = incident
    actor = await db.users.find_one({"id": "invitee"})
    saved, response = await asyncio.gather(save(incident), server.resolve_alert("emergency", actor))
    row = await stored(db)
    assert row["resolved"] is True and response["ok"] is True
    if saved:
        assert snapshots.instant(row[snapshots.PRIVATE_FIELD]["captured_at"]) <= snapshots.instant(row["resolved_at"])
    else:
        assert snapshots.PRIVATE_FIELD not in row
    assert await save(incident) is False


@pytest.mark.asyncio
async def test_optional_upload_capture_has_a_bounded_failure_budget(incident, monkeypatch):
    db, captured = incident
    async def blocked(*args, **kwargs):
        await asyncio.Event().wait()
    monkeypatch.setattr(snapshots, "save", blocked)
    started = asyncio.get_running_loop().time()
    await snapshots.capture_upload(db, "invitee", "solo", "self", "invitee", captured, 3)
    assert asyncio.get_running_loop().time() - started < 1.5
    assert snapshots.PRIVATE_FIELD not in await stored(db)


@pytest.mark.asyncio
async def test_december_3_stationary_incident_retains_11_second_legacy_fix_without_screen(incident):
    db, created = incident
    captured = created - timedelta(seconds=11, milliseconds=248)
    await db.alerts.update_one({"id": "emergency"}, {"$set": {"created_at": created}})
    await db.members.update_one({"id": "self"}, {
        "$set": {"coordinate_captured_at": captured},
        "$unset": {"location_consent_generation": ""},
    })
    await snapshots.capture_incident(db, "invitee", "solo", "emergency")
    row = await stored(db)
    assert snapshots.instant(row[snapshots.PRIVATE_FIELD]["captured_at"]) == captured
    assert row[snapshots.PRIVATE_FIELD]["consent_generation"] == 0
    assert "location_consent_generation" not in await db.members.find_one({"id": "self"})
    actor = await db.users.find_one({"id": "invitee"})
    result = await server.resolve_alert("emergency", actor)
    assert result["alert"]["emergency_location"]["latitude"] == 12.5
    await db.members.update_one({"id": "self"}, {"$set": {"latitude": 70, "longitude": 80}})
    history = await sos_history.read_family_alerts(db, "invitee", "solo")
    saved = next(r for r in history if r["id"] == "emergency")["emergency_location"]
    assert snapshots.instant(saved["captured_at"]) == captured and saved["latitude"] == 12.5
    assert await save(incident, generation=0, captured_at=captured) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("age_ms,eligible", [(0, True), (11000, True), (60000, True), (60001, False)])
async def test_recent_fix_window_is_inclusive_and_shared_by_save_and_projection(incident, age_ms, eligible):
    db, created = incident
    captured = created - timedelta(milliseconds=age_ms)
    await db.alerts.update_one({"id": "emergency"}, {"$set": {"created_at": created}})
    await db.members.update_one({"id": "self"}, {"$set": {"coordinate_captured_at": captured}})
    if eligible:
        assert await save(incident, captured_at=captured)
        assert (await snapshots.expose(db, await stored(db)))["emergency_location"]["latitude"] == 12.5
    else:
        with pytest.raises(HTTPException):
            await save(incident, captured_at=captured)
        # Invalid retained evidence is hidden, not deleted or relabeled as valid.
        await db.alerts.update_one({"id": "emergency"}, {"$set": {snapshots.PRIVATE_FIELD: {
            "incident_id": "emergency", "family_group_id": "solo", "member_id": "self",
            "user_id": "invitee", "consent_generation": 3, "captured_at": captured,
            "latitude": 12.5, "longitude": 24.5,
        }}})
        assert "emergency_location" not in await snapshots.expose(db, await stored(db))
        assert snapshots.PRIVATE_FIELD in await stored(db)


@pytest.mark.asyncio
async def test_late_accepted_recent_upload_can_capture_an_active_incident(incident):
    db, created = incident
    captured = created - timedelta(seconds=11)
    await db.alerts.update_one({"id": "emergency"}, {"$set": {"created_at": created}})
    await db.members.update_one({"id": "self"}, {"$set": {"coordinate_captured_at": captured}})
    await snapshots.capture_upload(db, "invitee", "solo", "self", "invitee", captured, 3)
    assert snapshots.PRIVATE_FIELD in await stored(db)


@pytest.mark.asyncio
@pytest.mark.parametrize("reenable", [False, True])
async def test_missing_generation_cas_rejects_concurrent_consent_transition(incident, monkeypatch, reenable):
    db, captured = incident
    await db.members.update_one({"id": "self"}, {"$unset": {"location_consent_generation": ""}})
    read, resume = asyncio.Event(), asyncio.Event()
    original = snapshots.subject_profile
    first = True
    async def pause(*args):
        nonlocal first
        profile = await original(*args)
        if first:
            first = False
            read.set()
            await resume.wait()
        return profile
    monkeypatch.setattr(snapshots, "subject_profile", pause)
    pending = asyncio.create_task(save(incident, generation=0))
    await asyncio.wait_for(read.wait(), 3)
    await db.members.update_one({"id": "self"}, {"$set": {
        "location_consent_generation": 1, "location_sharing_enabled": reenable,
    }})
    resume.set()
    with pytest.raises(HTTPException):
        await pending
    assert snapshots.PRIVATE_FIELD not in await stored(db)


@pytest.mark.asyncio
async def test_recent_capture_never_backfills_a_previously_resolved_incident(incident):
    db, captured = incident
    await db.alerts.update_one({"id": "emergency"}, {"$set": {
        "resolved": True, "resolved_at": captured,
    }})
    await snapshots.capture_incident(db, "invitee", "solo", "emergency")
    await snapshots.capture_upload(db, "invitee", "solo", "self", "invitee", captured, 3)
    assert snapshots.PRIVATE_FIELD not in await stored(db)


@pytest.mark.asyncio
async def test_real_sos_endpoint_returns_and_pushes_when_snapshot_work_is_blocked(incident, monkeypatch):
    from test_family_write_fence_mongo import sos_endpoint
    from types import SimpleNamespace
    db, _ = incident
    entered = asyncio.Event()
    async def blocked(*args):
        entered.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(snapshots, "save", blocked)
    endpoint, pushes, _, jobs = sos_endpoint(db)
    actor = await db.users.find_one({"id": "invitee"})
    result = await asyncio.wait_for(endpoint(
        SimpleNamespace(member_id=None, latitude=None, longitude=None), actor,
    ), timeout=0.4)
    assert result["ok"] is True
    await asyncio.wait_for(asyncio.gather(*list(jobs)), timeout=0.4)
    await asyncio.wait_for(entered.wait(), 0.4)
    assert pushes.await_count == 2
    await asyncio.wait_for(asyncio.gather(*list(snapshots._pending_captures)), timeout=1.5)
