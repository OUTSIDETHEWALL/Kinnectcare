"""Alert a family when a member's location is stale but the phone is still in contact.

Mode comes from LOCATION_ALERT_MODE: "off" (default, worker never starts),
"observe" (record what would have been sent; send nothing) or "on".

One open incident per member. Each recipient gets at most one "stale" and one
"recovered" message per incident; delivery ids make that durable. Consent,
membership and entitlement are rechecked inside the family fence before every
send. An uncertain send is never repeated. A phone that stops all contact is
deliberately not covered here.
"""
import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

import billing_expiration
import family_write_fence as fw
from checkin_scheduler import as_utc

logger = logging.getLogger(__name__)

CADENCE_SECONDS = 60
REFRESH_AFTER = timedelta(minutes=45)
ALERT_AFTER = timedelta(minutes=60)
CONTACT_WINDOW = timedelta(minutes=45)
COOLDOWN = timedelta(hours=2)
RETRY = timedelta(minutes=5)
PENDING_LIFETIME = timedelta(hours=12)
RETENTION_SECONDS = 30 * 24 * 60 * 60
SEND_TIMEOUT_SECONDS = 20


def mode():
    value = (os.environ.get("LOCATION_ALERT_MODE") or "off").strip().lower()
    return value if value in ("observe", "on") else "off"


async def ensure_indexes(db):
    await db.location_alert_incidents.create_index(
        "member_id", unique=True, partialFilterExpression={"state": "open"},
        name="one_open_location_incident",
    )
    await db.location_alert_incidents.create_index(
        "closed_at", expireAfterSeconds=RETENTION_SECONDS, name="location_incident_retention",
    )
    await db.location_alert_deliveries.create_index(
        "created_at", expireAfterSeconds=RETENTION_SECONDS, name="location_delivery_retention",
    )
    await db.location_alert_deliveries.create_index(
        [("state", 1), ("retry_at", 1)], name="location_delivery_due",
    )


async def eligible(tx, member_id, gid, now):
    """Return (member, user) only while routine location may be discussed."""
    member = await tx.members.find_one({"id": member_id, "family_group_id": gid})
    if not member or not member.get("user_id") or member.get("location_sharing_enabled") is not True:
        return None
    user = await tx.users.find_one({"id": member["user_id"], "family_group_id": gid})
    if not user or user.get("location_sharing_enabled") is not True:
        return None
    access = await billing_expiration.family_access(tx, gid, at=now)
    return (member, user) if access["full_access"] else None


def fix_time(member):
    # Only fixes that moved the map pin count; delayed replays advance
    # captured_at without giving the family a current location.
    return as_utc(member.get("coordinate_captured_at"))


def in_contact(member, now):
    seen = as_utc(member.get("device_presence_at"))
    return bool(seen and now - seen <= CONTACT_WINDOW)


async def _close(tx, incident, now, reason):
    await tx.location_alert_incidents.update_one(
        {"_id": incident["_id"], "state": "open"},
        {"$set": {"state": "closed", "close_reason": reason, "closed_at": now}},
    )
    await tx.location_alert_deliveries.update_many(
        {"incident_id": incident["_id"], "state": "pending"},
        {"$set": {"state": "suppressed", "completed_at": now}},
    )


async def _recipients(tx, gid):
    return await tx.users.find(
        {"family_group_id": gid, "push_tokens.0": {"$exists": True}}, {"id": 1},
    ).to_list(200)


async def _queue(tx, incident, kind, user_id, now):
    await tx.location_alert_deliveries.insert_one({
        "_id": f"{incident['_id']}:{kind}:{user_id}", "incident_id": incident["_id"],
        "family_group_id": incident["family_group_id"], "member_id": incident["member_id"],
        "user_id": user_id, "kind": kind, "state": "pending",
        "created_at": now, "retry_at": now,
    })


async def evaluate_member(db, member_id, gid, now, *, live):
    """Advance one member's incident. Returns "refresh" when a wake is owed."""
    async def action(tx):
        incident = await tx.location_alert_incidents.find_one({"member_id": member_id, "state": "open"})
        current = await eligible(tx, member_id, gid, now)
        if incident and (incident["family_group_id"] != gid or not current
                         or incident["subject_user_id"] != current[1]["id"]):
            await _close(tx, incident, now, "not_eligible")
            return None
        if not current:
            return None
        member, user = current
        captured = fix_time(member)
        if captured is None:
            return None
        if incident and live and incident["observe"]:
            await _close(tx, incident, now, "mode_changed")
            return None
        age = now - captured
        if incident and age < REFRESH_AFTER and captured > as_utc(incident["stale_since"]):
            await _close(tx, incident, now, "recovered")
            if live:
                told = await tx.location_alert_deliveries.find(
                    {"incident_id": incident["_id"], "kind": "stale",
                     "state": {"$in": ["accepted", "unknown", "sending"]}},
                ).to_list(200)
                for row in told:
                    await _queue(tx, incident, "recovered", row["user_id"], now)
            return None
        if age < REFRESH_AFTER or not in_contact(member, now):
            return None
        wake = None
        if incident is None:
            incident = {
                "_id": str(uuid4()), "family_group_id": gid, "member_id": member_id,
                "subject_user_id": user["id"], "state": "open", "observe": not live,
                "stale_since": captured, "opened_at": now,
            }
            await tx.location_alert_incidents.insert_one(incident)
            # A recovery message still waiting out quiet hours is now wrong.
            await tx.location_alert_deliveries.update_many(
                {"member_id": member_id, "kind": "recovered", "state": "pending"},
                {"$set": {"state": "suppressed", "completed_at": now}},
            )
            wake = "refresh" if live else None
        if age >= ALERT_AFTER and not incident.get("alerted_at"):
            if await tx.location_alert_incidents.find_one({
                "member_id": member_id, "observe": False, "alerted_at": {"$gt": now - COOLDOWN},
                "_id": {"$ne": incident["_id"]},
            }):
                return wake
            await tx.location_alert_incidents.update_one(
                {"_id": incident["_id"]}, {"$set": {"alerted_at": now}},
            )
            if live:
                for recipient in await _recipients(tx, gid):
                    await _queue(tx, incident, "stale", recipient["id"], now)
            else:
                logger.info("location-alert observe: would alert incident=%s age_min=%d",
                            incident["_id"], int(age.total_seconds() // 60))
        return wake

    try:
        return await fw.run(db, [gid], action)
    except DuplicateKeyError:
        return None


def message(kind, member, is_self):
    name = member.get("name") or "A family member"
    services_off = member.get("location_services_enabled") is False
    if kind == "recovered":
        return "Location updates have resumed", (
            "Your family can see new location updates again." if is_self
            else f"{name}'s location is updating again."
        )
    if is_self:
        if services_off:
            return "Turn on Location Services", "Your family hasn't received a location update in over an hour."
        return "Open Kinnship to resume location sharing", "Your location hasn't updated in over an hour."
    return f"{name}'s location hasn't updated", (
        "No new location in over an hour. Location Services appear to be off on their phone."
        if services_off else "No new location in over an hour. Their phone is still connected."
    )


async def deliver_one(db, row, *, now, send, quiet):
    gid = row["family_group_id"]

    async def settle(tx, state):
        await tx.location_alert_deliveries.update_one(
            {"_id": row["_id"], "state": "pending"},
            {"$set": {"state": state, "completed_at": now}},
        )

    async def defer(tx):
        await tx.location_alert_deliveries.update_one(
            {"_id": row["_id"], "state": "pending"}, {"$set": {"retry_at": now + RETRY}},
        )

    async def reserve(tx):
        saved = await tx.location_alert_deliveries.find_one({"_id": row["_id"], "state": "pending"})
        if not saved or as_utc(saved["retry_at"]) > now:
            return None
        if now - as_utc(saved["created_at"]) > PENDING_LIFETIME:
            return await settle(tx, "suppressed")
        current = await eligible(tx, row["member_id"], gid, now)
        user = await tx.users.find_one({"id": row["user_id"], "family_group_id": gid})
        incident = await tx.location_alert_incidents.find_one({"_id": row["incident_id"]})
        if not current or not user or not incident or not user.get("push_tokens"):
            return await settle(tx, "suppressed")
        member, subject = current
        if incident["subject_user_id"] != subject["id"]:
            return await settle(tx, "suppressed")
        captured = fix_time(member)
        if row["kind"] == "stale":
            if incident["state"] != "open" or captured is None:
                return await settle(tx, "suppressed")
            # "Still connected" must be true when the message is sent.
            if now - captured < ALERT_AFTER or not in_contact(member, now):
                return await defer(tx)
        elif captured is None or now - captured >= ALERT_AFTER:
            return await settle(tx, "suppressed")
        if quiet(user):
            return await defer(tx)
        await tx.location_alert_deliveries.update_one(
            {"_id": row["_id"], "state": "pending"},
            {"$set": {"state": "sending", "attempted_at": now}},
        )
        is_self = user["id"] == subject["id"]
        title, body = message(row["kind"], member, is_self)
        return list(user["push_tokens"]), title, body, subject["id"], {
            "type": "location_stale" if row["kind"] == "stale" else "location_resumed",
            "member_id": row["member_id"], "audience": "self" if is_self else "family",
            "_source_tag": f"family:location_{row['kind']}",
        }

    reserved = await fw.run(db, [gid], reserve)
    if reserved is None:
        return
    tokens, title, body, subject_id, data = reserved
    data = await billing_expiration.prepare_push(db, gid, data)
    result = {"transport_status": "no_valid_tokens"}
    if data is not None:
        try:
            async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
                import deletion_delivery as dd
                result = await dd.run(
                    db, lambda: send(tokens, title, body, data),
                    user_ids=[row["user_id"], subject_id], data=data,
                    suppressed={"transport_status": "no_valid_tokens"},
                    operation_key=f"location:{row['_id']}",
                )
        except Exception as error:
            logger.warning("Location alert send uncertain: %s", type(error).__name__)
            result = {}
    state = "unknown"
    tickets = result.get("tickets") or []
    if result.get("transport_status") == "response_received" and tickets:
        state = "accepted" if any(t.get("status") == "ok" for t in tickets) else "failed"
    elif result.get("transport_status") == "http_error" and result.get("http_status") == 429:
        state = "pending"
    elif result.get("transport_status") in ("no_valid_tokens", "blank_push_dropped"):
        state = "failed"
    await db.location_alert_deliveries.update_one(
        {"_id": row["_id"], "state": "sending"},
        {"$set": {"state": state, "retry_at": now + RETRY,
                  "completed_at": None if state == "pending" else now}},
    )


async def process_pending(db, *, send, quiet, refresh, live, now=None):
    fixed_now = now
    now = now or datetime.now(timezone.utc)
    # Cheap read-only filter: healthy members never touch the family fence.
    candidates = {}
    async for member in db.members.find(
        {"location_sharing_enabled": True, "user_id": {"$nin": [None, ""]},
         "coordinate_captured_at": {"$lt": now - REFRESH_AFTER}},
        {"id": 1, "family_group_id": 1},
    ):
        candidates[member["id"]] = member.get("family_group_id")
    async for incident in db.location_alert_incidents.find(
        {"state": "open"}, {"member_id": 1, "family_group_id": 1},
    ):
        candidates[incident["member_id"]] = incident["family_group_id"]
    for member_id, gid in candidates.items():
        if not gid:
            continue
        try:
            wake = await evaluate_member(db, member_id, gid, fixed_now or datetime.now(timezone.utc), live=live)
            if wake:
                await refresh(member_id, gid)
        except Exception as error:
            logger.warning("Location health check deferred: %s", type(error).__name__)
    if not live:
        return
    await db.location_alert_deliveries.update_many(
        {"state": "sending", "attempted_at": {"$lt": now - timedelta(minutes=2)}},
        {"$set": {"state": "unknown", "completed_at": now}},
    )
    rows = await db.location_alert_deliveries.find(
        {"state": "pending", "retry_at": {"$lte": now}},
    ).sort("retry_at", 1).limit(500).to_list(500)
    for row in rows:
        try:
            await deliver_one(db, row, now=fixed_now or datetime.now(timezone.utc), send=send, quiet=quiet)
        except HTTPException as error:
            logger.warning("Location alert delivery deferred: %s", error.status_code)
        except Exception as error:
            logger.warning("Location alert delivery deferred: %s", type(error).__name__)


async def request_refresh(db, member_id, gid, *, send, now=None):
    """One silent wake per incident, using the payload Build 86 already handles."""
    now = now or datetime.now(timezone.utc)
    current = await eligible(db, member_id, gid, now)
    if not current:
        return
    _, user = current
    tokens = user.get("push_tokens") or []
    if not tokens:
        return
    data = await billing_expiration.prepare_push(db, gid, {
        "type": "request_location_refresh", "member_id": member_id,
        "_contentAvailable": True, "channelId": "silent_v2",
        "_sentAt": now.isoformat(), "_requestId": str(uuid4()),
        "_source_tag": "location_stale_refresh",
    })
    if data is None:
        return
    import deletion_delivery as dd
    async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
        await dd.run(
            db, lambda: send(tokens, "", "", data, sound="", priority="high"),
            user_ids=[user["id"]], data={"member_id": member_id},
        )


class LocationHealthScheduler:
    """Same in-process asyncio scheduling pattern as the check-in worker."""
    def __init__(self, db, *, send, send_refresh, quiet, live):
        self.db, self.send, self.send_refresh = db, send, send_refresh
        self.quiet, self.live = quiet, live
        self.task = None

    async def _refresh(self, member_id, gid):
        await request_refresh(self.db, member_id, gid, send=self.send_refresh)

    async def _loop(self):
        while True:
            try:
                await process_pending(
                    self.db, send=self.send, quiet=self.quiet,
                    refresh=self._refresh, live=self.live,
                )
            except Exception as error:
                logger.error("Location health worker failed: %s", type(error).__name__)
            await asyncio.sleep(CADENCE_SECONDS)

    def start(self):
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._loop())

    async def stop(self):
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
