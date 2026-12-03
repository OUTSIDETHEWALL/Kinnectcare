"""Incident-bound GPS evidence; never acquires GPS or changes notification delivery."""
from datetime import datetime, timedelta, timezone
import asyncio
import logging
import math

from fastapi import HTTPException
import family_write_fence as fw

PRIVATE_FIELD = "_sos_location_snapshot"
PRE_SOS_WINDOW = timedelta(seconds=60)
_pending_captures = set()
logger = logging.getLogger(__name__)


def instant(value):
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if not isinstance(value, datetime):
            return None
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def coordinates(latitude, longitude):
    return all(type(v) in (int, float) and math.isfinite(v) and abs(v) <= bound
               for v, bound in ((latitude, 90), (longitude, 180)))


async def subject_profile(db, alert):
    """Match the same unambiguous linked subject as the existing active map."""
    if not alert.get("member_id") or not alert.get("owner_id"):
        return None
    selector = {"family_group_id": alert["family_group_id"]}
    if alert["member_id"] == alert["owner_id"]:
        selector["user_id"] = alert["owner_id"]
    else:
        selector["id"] = alert["member_id"]
    profiles = await db.members.find(selector).to_list(2)
    if len(profiles) != 1 or not profiles[0].get("user_id"):
        return None
    profile = profiles[0]
    if not await db.users.find_one({
        "id": profile["user_id"], "family_group_id": alert["family_group_id"],
    }, {"_id": 1}):
        return None
    return profile


def sharing_matches(profile, member_id, user_id, generation):
    return bool(profile and profile.get("id") == member_id
                and profile.get("user_id") == user_id
                and profile.get("location_sharing_enabled") is True
                and type(generation) is int and generation >= 0
                and type(profile.get("location_consent_generation", 0)) is int
                and profile.get("location_consent_generation", 0) == generation)


async def save(db, actor_id, family_id, alert_id, member_id, captured_at, generation):
    """Copy only the exact, server-held fix observed by an active incident view.

    The family fence serializes resolution/transfers. The conditional member
    write also conflicts with consent changes and GPS updates, which deliberately
    do not take the family fence. No client-supplied coordinates are accepted.
    """
    async def action(tx):
        await fw.actor_in_family(tx, actor_id, family_id)
        alert = await tx.alerts.find_one({
            "id": alert_id, "family_group_id": family_id, "type": "sos",
        })
        if not alert or not await tx.users.find_one({
            "id": alert["owner_id"], "family_group_id": family_id,
        }, {"_id": 1}):
            raise HTTPException(404, "Emergency unavailable")
        if alert.get("resolved", False) is not False:
            return False
        profile = await subject_profile(tx, alert)
        if not sharing_matches(profile, member_id, (profile or {}).get("user_id"), generation):
            raise HTTPException(409, "Emergency location authority changed")
        captured = instant(profile.get("coordinate_captured_at"))
        created = instant(alert.get("created_at"))
        if (not captured or captured != instant(captured_at) or not created
                or not created - PRE_SOS_WINDOW <= captured <= datetime.now(timezone.utc)
                or not coordinates(profile.get("latitude"), profile.get("longitude"))):
            raise HTTPException(409, "No matching incident-time GPS fix")
        previous = instant((alert.get(PRIVATE_FIELD) or {}).get("captured_at"))
        if previous and previous >= captured:
            return False
        result = await tx.members.update_one({
            "id": member_id, "family_group_id": family_id,
            "user_id": profile["user_id"], "location_sharing_enabled": True,
            # CAS the observed representation: legacy absence means zero but
            # must not match a concurrent consent-generation replacement.
            "location_consent_generation": (
                generation if "location_consent_generation" in profile else {"$exists": False}
            ),
            "coordinate_captured_at": profile["coordinate_captured_at"],
            "latitude": profile["latitude"], "longitude": profile["longitude"],
        }, {"$inc": {"_sos_snapshot_epoch": 1}})
        if result.matched_count != 1:
            raise HTTPException(409, "Emergency location changed")
        snapshot = {
            "incident_id": alert_id, "family_group_id": family_id,
            "member_id": member_id, "user_id": profile["user_id"],
            "consent_generation": generation,
            "latitude": profile["latitude"], "longitude": profile["longitude"],
            "captured_at": captured,
        }
        result = await tx.alerts.update_one({
            "id": alert_id, "family_group_id": family_id, "resolved": {"$ne": True},
        }, {"$set": {PRIVATE_FIELD: snapshot}})
        if result.matched_count != 1:
            raise HTTPException(409, "Emergency changed")
        return True
    return await fw.run(db, [family_id], action)


async def expose(db, alert):
    """Response-only projection; retained evidence never grants sharing authority."""
    view = dict(alert)
    view.pop("emergency_location", None)
    view.pop("has_saved_emergency_location", None)
    snapshot = view.pop(PRIVATE_FIELD, None)
    if not isinstance(snapshot, dict) or alert.get("type") != "sos":
        return view
    view["has_saved_emergency_location"] = True
    captured, created = instant(snapshot.get("captured_at")), instant(alert.get("created_at"))
    end = instant(alert.get("resolved_at")) if alert.get("resolved") is True else datetime.now(timezone.utc)
    if (snapshot.get("incident_id") != alert.get("id")
            or snapshot.get("family_group_id") != alert.get("family_group_id")
            or not captured or not created or not end or not created - PRE_SOS_WINDOW <= captured <= end
            or not coordinates(snapshot.get("latitude"), snapshot.get("longitude"))):
        return view
    if not await db.users.find_one({
        "id": alert.get("owner_id"), "family_group_id": alert.get("family_group_id"),
    }, {"_id": 1}):
        return view
    profile = await subject_profile(db, alert)
    if sharing_matches(profile, snapshot.get("member_id"), snapshot.get("user_id"),
                       snapshot.get("consent_generation")):
        view["emergency_location"] = snapshot
    return view


async def capture_incident(db, actor_id, family_id, alert_id):
    """Bounded best effort using existing server GPS; never acquires location."""
    try:
        async with asyncio.timeout(0.5):
            alert = await db.alerts.find_one({
                "id": alert_id, "family_group_id": family_id,
                "type": "sos", "resolved": False,
            })
            if not alert:
                return
            profile = await subject_profile(db, alert)
            if profile:
                await save(db, actor_id, family_id, alert_id, profile["id"],
                           profile.get("coordinate_captured_at"),
                           profile.get("location_consent_generation", 0))
    except (TimeoutError, HTTPException):
        logger.info("SOS location snapshot deferred: incident or authority changed, or budget elapsed")
    except Exception:
        logger.warning("SOS location snapshot unavailable; SOS delivery preserved")


def schedule_incident_capture(db, actor_id, family_id, alert_id):
    """Independent task: a blocked snapshot must not gate SOS delivery."""
    task = asyncio.create_task(capture_incident(db, actor_id, family_id, alert_id))
    _pending_captures.add(task)
    task.add_done_callback(_pending_captures.discard)


async def capture_upload(db, actor_id, family_id, member_id, user_id, captured_at, generation):
    """Enrich one unambiguous active incident, even if no detail screen is open.

    This is optional history work AFTER normal GPS admission. Its bounded failure
    must not reject an otherwise accepted location upload or affect SOS delivery.
    Multiple concurrent incidents require the explicit incident-ID view path.
    """
    try:
        async with asyncio.timeout(0.5):
            rows = await db.alerts.find({
                "family_group_id": family_id, "type": "sos", "resolved": {"$ne": True},
                "member_id": {"$in": [member_id, user_id]},
                "created_at": {"$lte": captured_at + PRE_SOS_WINDOW},
            }).to_list(2)
            if len(rows) == 1:
                await save(db, actor_id, family_id, rows[0]["id"],
                           member_id, captured_at, generation)
    except (TimeoutError, HTTPException):
        logger.info("SOS location snapshot deferred: incident or authority changed, or budget elapsed")
    except Exception:
        # No coordinates, customer identity, or credentials in diagnostic output.
        logger.warning("SOS location snapshot unavailable; accepted GPS upload preserved")
