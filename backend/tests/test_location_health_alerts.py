"""Disposable loopback Mongo; synthetic family; no live sends."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from motor.motor_asyncio import AsyncIOMotorClient

from test_email_links_mongo_integration import local_replica, pytestmark
import location_health_alerts as alerts

NOW = datetime(2026, 11, 19, 18, 0, tzinfo=timezone.utc)
MINUTE = timedelta(minutes=1)


@pytest_asyncio.fixture
async def db(local_replica):
    assert local_replica.startswith("mongodb://127.0.0.1:")
    client = AsyncIOMotorClient(local_replica, tz_aware=True)
    database = client["disposable_location_" + uuid.uuid4().hex]
    try:
        await database.family_groups.insert_one({"id": "g1", "owner_user_id": "owner"})
        await database.users.insert_many([
            {"id": "owner", "family_group_id": "g1", "push_tokens": ["owner-token"]},
            {"id": "patient", "family_group_id": "g1", "push_tokens": ["patient-token"],
             "location_sharing_enabled": True},
            {"id": "outsider", "family_group_id": "g2", "push_tokens": ["outsider-token"]},
        ])
        await database.members.insert_one({
            "id": "m1", "family_group_id": "g1", "user_id": "patient", "name": "Synthetic",
            "location_sharing_enabled": True, "latitude": 1.0, "longitude": 2.0,
            "coordinate_captured_at": NOW - 61 * MINUTE, "device_presence_at": NOW - 5 * MINUTE,
        })
        await alerts.ensure_indexes(database)
        yield database
    finally:
        await client.drop_database(database.name)
        client.close()


class Phone:
    def __init__(self):
        self.sent, self.wakes, self.result = [], [], None

    async def send(self, tokens, title, body, data):
        self.sent.append((tokens[0], data["type"], title, body))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result or {"transport_status": "response_received",
                               "tickets": [{"status": "ok", "ticket_id": "t"}]}

    async def refresh(self, member_id, gid):
        self.wakes.append(member_id)


async def tick(db, phone, at=NOW, *, live=True, quiet=lambda user: False):
    await alerts.process_pending(db, send=phone.send, quiet=quiet, refresh=phone.refresh, live=live, now=at)


async def set_member(db, **values):
    await db.members.update_one({"id": "m1"}, {"$set": values})


async def healthy_again(db, at):
    await set_member(db, coordinate_captured_at=at - MINUTE, device_presence_at=at)


@pytest.mark.asyncio
async def test_alerts_each_family_member_once_then_recovers_once(db):
    phone = Phone()
    for minute in range(4):
        await set_member(db, device_presence_at=NOW + minute * MINUTE)
        await tick(db, phone, NOW + minute * MINUTE)
    assert sorted((s[0], s[1]) for s in phone.sent) == [
        ("owner-token", "location_stale"), ("patient-token", "location_stale")]
    assert phone.wakes == ["m1"]
    assert dict((s[0], s[2]) for s in phone.sent) == {
        "owner-token": "Synthetic's location hasn't updated",
        "patient-token": "Open Kinnship to resume location sharing"}
    later = NOW + 30 * MINUTE
    await healthy_again(db, later)
    for _ in range(3):
        await tick(db, phone, later)
    assert [s[1] for s in phone.sent].count("location_resumed") == 2
    assert len(phone.sent) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("values", [
    {"coordinate_captured_at": NOW - 44 * MINUTE},
    {"coordinate_captured_at": None},
    {"device_presence_at": NOW - 46 * MINUTE},
    {"device_presence_at": None},
    {"location_sharing_enabled": False},
    {"user_id": None},
])
async def test_no_alert_without_stale_fix_contact_and_consent(db, values):
    await set_member(db, **values)
    phone = Phone()
    await tick(db, phone)
    assert not phone.sent and not phone.wakes
    assert await db.location_alert_incidents.count_documents({}) == 0


@pytest.mark.asyncio
async def test_account_sharing_off_blocks_alert(db):
    await db.users.update_one({"id": "patient"}, {"$set": {"location_sharing_enabled": False}})
    phone = Phone()
    await tick(db, phone)
    assert not phone.sent and not phone.wakes


@pytest.mark.asyncio
async def test_wake_at_45_minutes_alert_at_60(db):
    await set_member(db, coordinate_captured_at=NOW - 46 * MINUTE)
    phone = Phone()
    await tick(db, phone)
    assert phone.wakes == ["m1"] and not phone.sent
    await set_member(db, device_presence_at=NOW + 15 * MINUTE)
    await tick(db, phone, NOW + 15 * MINUTE)
    assert phone.wakes == ["m1"] and len(phone.sent) == 2


@pytest.mark.asyncio
async def test_quiet_hours_defer_then_deliver_and_only_told_people_hear_recovery(db):
    phone = Phone()
    quiet = lambda user: user["id"] == "owner"
    await tick(db, phone, quiet=quiet)
    assert [s[0] for s in phone.sent] == ["patient-token"]
    later = NOW + 10 * MINUTE
    await set_member(db, device_presence_at=later)
    await tick(db, phone, later)
    assert [s[0] for s in phone.sent] == ["patient-token", "owner-token"]


@pytest.mark.asyncio
async def test_recovery_during_quiet_hours_drops_unsent_stale_alert(db):
    phone = Phone()
    quiet = lambda user: user["id"] == "owner"
    await tick(db, phone, quiet=quiet)
    later = NOW + 20 * MINUTE
    await healthy_again(db, later)
    await tick(db, phone, later, quiet=quiet)
    assert [(s[0], s[1]) for s in phone.sent] == [
        ("patient-token", "location_stale"), ("patient-token", "location_resumed")]


@pytest.mark.asyncio
async def test_cooldown_delays_a_second_alert_for_two_hours(db):
    phone = Phone()
    await tick(db, phone)
    await healthy_again(db, NOW + 5 * MINUTE)
    await tick(db, phone, NOW + 5 * MINUTE)
    again = NOW + 80 * MINUTE
    await set_member(db, device_presence_at=again)
    await tick(db, phone, again)
    assert [s[1] for s in phone.sent].count("location_stale") == 2
    after = NOW + 121 * MINUTE
    await set_member(db, device_presence_at=after)
    await tick(db, phone, after)
    assert [s[1] for s in phone.sent].count("location_stale") == 4


@pytest.mark.asyncio
async def test_old_replayed_fix_is_not_recovery(db):
    phone = Phone()
    await tick(db, phone)
    later = NOW + 5 * MINUTE
    await set_member(db, coordinate_captured_at=NOW - 55 * MINUTE, captured_at=later,
                     device_presence_at=later)
    await tick(db, phone, later)
    assert [s[1] for s in phone.sent] == ["location_stale", "location_stale"]


@pytest.mark.asyncio
async def test_sharing_off_closes_silently(db):
    phone = Phone()
    await tick(db, phone)
    await set_member(db, location_sharing_enabled=False, coordinate_captured_at=None)
    await tick(db, phone, NOW + MINUTE)
    assert len(phone.sent) == 2
    assert await db.location_alert_incidents.count_documents({"state": "open"}) == 0


@pytest.mark.asyncio
async def test_observe_mode_records_without_sending_and_switching_on_alerts(db):
    phone = Phone()
    await tick(db, phone, live=False)
    assert not phone.sent and not phone.wakes
    assert (await db.location_alert_incidents.find_one({}))["alerted_at"] == NOW
    assert await db.location_alert_deliveries.count_documents({}) == 0
    await tick(db, phone, NOW + MINUTE)
    await tick(db, phone, NOW + 2 * MINUTE)
    assert len(phone.sent) == 2


@pytest.mark.asyncio
async def test_uncertain_send_is_never_repeated(db):
    phone = Phone()
    phone.result = TimeoutError()
    await tick(db, phone)
    await tick(db, phone, NOW + 10 * MINUTE)
    assert len(phone.sent) == 2
    assert await db.location_alert_deliveries.count_documents({"state": "unknown"}) == 2


@pytest.mark.asyncio
async def test_removed_member_never_receives_queued_alert(db):
    phone = Phone()
    await tick(db, phone, quiet=lambda user: True)
    await db.users.update_one({"id": "patient"}, {"$set": {"family_group_id": "g2"}})
    later = NOW + 10 * MINUTE
    await tick(db, phone, later)
    assert not phone.sent


def test_mode_defaults_off(monkeypatch):
    monkeypatch.delenv("LOCATION_ALERT_MODE", raising=False)
    assert alerts.mode() == "off"
    monkeypatch.setenv("LOCATION_ALERT_MODE", "yes")
    assert alerts.mode() == "off"
    monkeypatch.setenv("LOCATION_ALERT_MODE", "Observe")
    assert alerts.mode() == "observe"


@pytest.mark.asyncio
async def test_silent_wake_is_data_only_and_matches_the_shipped_phone_handler(db):
    calls = []

    async def send(tokens, title, body, data, **options):
        calls.append((tokens, title, body, data, options))
        return {}

    await alerts.request_refresh(db, "m1", "g1", send=send, now=NOW)
    tokens, title, body, data, options = calls[0]
    assert (tokens, title, body) == (["patient-token"], "", "")
    assert data["type"] == "request_location_refresh" and data["channelId"] == "silent_v2"
    assert options == {"sound": "", "priority": "high"}
    await db.users.update_one({"id": "patient"}, {"$set": {"location_sharing_enabled": False}})
    await alerts.request_refresh(db, "m1", "g1", send=send, now=NOW)
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("setting, live", [(None, None), ("observe", False), ("on", True)])
async def test_server_starts_worker_only_when_switched_on(db, monkeypatch, setting, live):
    from test_medication_occurrence_reliability import server
    if setting is None:
        monkeypatch.delenv("LOCATION_ALERT_MODE", raising=False)
    else:
        monkeypatch.setenv("LOCATION_ALERT_MODE", setting)
    monkeypatch.setattr(server, "db", db)
    started = []
    monkeypatch.setattr(alerts.LocationHealthScheduler, "start", lambda self: started.append(self.live))
    await server._start_location_health_scheduler()
    assert started == ([] if live is None else [live])


def test_recovery_replaces_the_stale_notification_in_the_tray():
    from expo_push import _collapse_id
    stale = _collapse_id({"type": "location_stale", "member_id": "m1"})
    assert stale == _collapse_id({"type": "location_resumed", "member_id": "m1"}) == "loc_m1"
