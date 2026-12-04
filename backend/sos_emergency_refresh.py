"""Active-SOS refresh admission; no GPS acquisition or snapshot writes."""
from datetime import datetime, timedelta, timezone
import uuid

from fastapi import HTTPException

import family_write_fence as fw
import sos_location_snapshot as snapshots

COOLDOWN = timedelta(seconds=30)


async def subject(tx, actor_id, family_id, alert_id, member_id):
    await fw.actor_in_family(tx, actor_id, family_id)
    alert = await tx.alerts.find_one({
        "id": alert_id, "family_group_id": family_id, "type": "sos",
    })
    if not alert or not await tx.users.find_one({
        "id": alert["owner_id"], "family_group_id": family_id,
    }):
        raise HTTPException(404, "Emergency unavailable")
    if alert.get("resolved", False) is not False:
        return None
    profile = await snapshots.subject_profile(tx, alert)
    generation = (profile or {}).get("location_consent_generation", 0)
    if not snapshots.sharing_matches(
        profile, member_id, (profile or {}).get("user_id"), generation,
    ):
        raise HTTPException(409, "Emergency location authority changed")
    account = await tx.users.find_one({
        "id": profile["user_id"], "family_group_id": family_id,
        "location_sharing_enabled": True,
    })
    if not account or account.get("location_sharing_enabled") is not True:
        raise HTTPException(409, "Emergency location authority changed")
    return profile


def selector(profile, family_id):
    return {
        "id": profile["id"], "family_group_id": family_id,
        "user_id": profile["user_id"], "location_sharing_enabled": True,
        # Legacy absence represents generation zero, never a wildcard.
        "location_consent_generation": profile.get(
            "location_consent_generation", {"$exists": False},
        ),
    }


async def reserve(db, actor_id, family_id, alert_id, member_id):
    """One durable per-subject cooldown across caregivers, replicas and SOS IDs."""
    async def action(tx):
        profile = await subject(tx, actor_id, family_id, alert_id, member_id)
        if profile is None:
            return {"skipped": "emergency_resolved"}
        now = datetime.now(timezone.utc)
        after = snapshots.instant(profile.get("_sos_refresh_not_before"))
        if after and after > now:
            return {"skipped": "emergency_throttled",
                    "retry_in_s": max(1, int((after - now).total_seconds()) + 1)}
        claim = uuid.uuid4().hex
        until = now + COOLDOWN
        result = await tx.members.update_one(selector(profile, family_id), {"$set": {
            "_sos_refresh_claim_id": claim, "_sos_refresh_not_before": until,
        }})
        if result.matched_count != 1:
            raise HTTPException(409, "Emergency location authority changed")
        return {
            "alert_id": alert_id, "member_id": member_id, "claim_id": claim,
            "user_id": profile["user_id"],
            "generation": profile.get("location_consent_generation", 0),
            "expires_at": until,
        }
    return await fw.run(db, [family_id], action)


async def validate(db, actor_id, family_id, reservation):
    """Revalidate immediately before transport; never revive a stale grant.

    The family fence coordinates resolution/moves, and the conditional member
    write conflicts with consent changes. An external push already in flight
    cannot be revoked; GPS publication and snapshot saving retain their own
    independent consent, identity and resolution guards.
    """
    async def action(tx):
        profile = await subject(
            tx, actor_id, family_id, reservation["alert_id"], reservation["member_id"],
        )
        if (profile is None or datetime.now(timezone.utc) >= reservation["expires_at"]
                or not snapshots.sharing_matches(
                    profile, reservation["member_id"], reservation["user_id"],
                    reservation["generation"],
                )):
            return False
        query = selector(profile, family_id)
        query["_sos_refresh_claim_id"] = reservation["claim_id"]
        result = await tx.members.update_one(query, {"$inc": {"_sos_refresh_epoch": 1}})
        return result.matched_count == 1
    return await fw.run(db, [family_id], action)
