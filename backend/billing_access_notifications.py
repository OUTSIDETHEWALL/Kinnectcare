"""Durable stage notices. No purchase or entitlement mutation.

One in-app notice per stage and current family recipient. Push uses a durable
at-most-one attempt reservation: an uncertain transport result is not blindly
resent. Notices remain readable even when device delivery is unavailable.
"""
import asyncio
import hashlib
import logging
from datetime import datetime, timedelta, timezone

import billing_expiration as expiry
import family_write_fence as fw
import tier_billing_runtime as tiers

log = logging.getLogger(__name__)


def stage_notice(evidence, at):
    episode = (evidence or {}).get("episode")
    if episode:
        access = expiry.phase(evidence, at=at)
        stage = access["stage"]
        boundary = expiry.instant(access["courtesy_until"] if stage == "courtesy" else access["sos_until"])
        warning = stage in ("courtesy", "sos_only") and boundary - timedelta(days=1) <= at < boundary
        key = stage + ("_ending" if warning else "")
        messages = {
            "courtesy": "Your paid access has ended. All plan features continue through your seven-day courtesy period.",
            "courtesy_ending": "Full courtesy access ends within one day. Unless your permanent two-person allowance independently covers your family, routine GPS sharing, medication/routine alerts and check-in automation will pause. SOS protection continues until the stated safety deadline.",
            "sos_only": "SOS-only protection is active. Routine GPS sharing, medication/routine alerts and check-in automation are paused. Use another care arrangement for those services.",
            "sos_only_ending": "SOS-only protection ends within one day. Resubscribe to restore normal coverage. An existing active SOS will not be interrupted.",
            "restricted": "Your plan's safety extension has ended. New paid services and new SOS requests are unavailable. Existing active SOS, your account and saved records are preserved. Resubscribe to restore coverage.",
        }
        deadlines = ""
        if stage == "courtesy":
            deadlines = f" Full access ends {access['courtesy_until']}; SOS-only protection ends {access['sos_until']}."
        elif stage == "sos_only":
            deadlines = f" New SOS protection ends {access['sos_until']}."
        return episode["id"], key, messages[key] + deadlines, access
    pending = expiry.phase(evidence, at=at)
    if pending.get("pending_id"):
        return pending["pending_id"], "verification_pending", (
            "Your payment status could not be verified after the last known coverage date. "
            "Routine GPS sharing, medication/routine alerts and check-in automation are paused; "
            "use another care arrangement and verify or restore your purchase. "
            + (f"New SOS remains available until {pending['sos_until']}."
               if pending["new_sos"] else "New SOS coverage can no longer be verified; an existing active SOS is protected.")
        ), pending
    restored = (evidence or {}).get("restored_episode")
    if restored:
        return restored, "restored", "Your subscription was verified again. Normal access is restored; old paused care occurrences will not be replayed.", {}
    return None


async def _resolve_notice(tx, family_id, environment, evidence, at):
    notice = stage_notice(evidence, at)
    if notice:
        return notice
    pending_restored = (evidence or {}).get("restored_pending_id")
    if pending_restored:
        prior = await tx.billing_access_notices.find_one({
            "family_id": family_id, "environment": environment,
            "episode": pending_restored, "stage": "verification_pending",
        })
        if prior:
            return (
                pending_restored, "restored",
                "Your subscription was verified again. Normal access is restored; old paused care occurrences will not be replayed.",
                {},
            )
    return None


async def prepare(db, family_id, *, at=None):
    """Family-fenced current-stage notices; never enqueue obsolete stages."""
    current = at or datetime.now(timezone.utc)
    if not tiers.enabled():
        return 0
    async def reserve(tx):
        policy = await tiers.policy(tx, family_id, at=current)
        if policy is None:
            return 0
        state = await tiers.repository.sponsor_state(tx, family_id)
        sponsor = await fw.actor_in_family(tx, state["sponsor_id"], family_id)
        mirror = (sponsor.get("tier_billing_v1") or {}).get(policy["environment"]) or {}
        if mirror.get("family_id") != family_id or mirror.get("sponsor_revision") != state["revision"]:
            return 0
        notice = await _resolve_notice(tx, family_id, policy["environment"], mirror.get("expiration"), current)
        if not notice:
            return 0
        episode, stage, text, access = notice
        effective = await expiry.family_access(tx, family_id, at=current)
        if stage != "restored" and stage.removesuffix("_ending") != effective["stage"]:
            return 0  # Paid/grandfathered rights override an old expiry notice.
        count = 0
        async for recipient in tx.users.find({"family_group_id": family_id}):
            key = hashlib.sha256(
                f"{family_id}:{policy['environment']}:{episode}:{stage}:{recipient['id']}".encode()
            ).hexdigest()
            result = await tx.billing_access_notices.update_one(
                {"_id": key}, {"$setOnInsert": {
                    "family_id": family_id, "user_id": recipient["id"],
                    "environment": policy["environment"], "episode": episode, "stage": stage,
                    "text": text, "access": access, "created_at": current,
                    "push_state": "pending",
                }}, upsert=True,
            )
            count += bool(result.upserted_id)
        return count
    return await fw.run(db, [family_id], reserve)


async def deliver(db, row, push):
    """Revalidate current membership and stage immediately before dispatch."""
    gid = row["family_id"]
    async def reserve(tx):
        saved = await tx.billing_access_notices.find_one({"_id": row["_id"], "push_state": "pending"})
        if not saved:
            return None
        policy = await tiers.policy(tx, gid)
        recipient = await tx.users.find_one({"id": saved["user_id"], "family_group_id": gid})
        current_notice = None
        if policy:
            sponsor = await tiers.repository.sponsor_state(tx, gid)
            owner = await fw.actor_in_family(tx, sponsor["sponsor_id"], gid)
            mirror = (owner.get("tier_billing_v1") or {}).get(policy["environment"]) or {}
            if mirror.get("family_id") == gid and mirror.get("sponsor_revision") == sponsor["revision"]:
                current_notice = await _resolve_notice(
                    tx, gid, policy["environment"], mirror.get("expiration"), datetime.now(timezone.utc),
                )
                effective = await expiry.family_access(tx, gid)
                if (current_notice and current_notice[1] != "restored"
                        and current_notice[1].removesuffix("_ending") != effective["stage"]):
                    current_notice = None
        valid = (
            recipient is not None and policy and policy["environment"] == saved["environment"]
            and current_notice and current_notice[:2] == (saved["episode"], saved["stage"])
        )
        won = await tx.billing_access_notices.update_one(
            {"_id": row["_id"], "push_state": "pending"}, {"$set": {
                "push_state": "sending" if valid else "suppressed",
                "attempted_at": datetime.now(timezone.utc),
            }},
        )
        return saved if valid and won.modified_count == 1 else None
    claimed = await fw.run(db, [gid], reserve)
    if not claimed:
        return
    outcome = "unknown"
    try:
        async with asyncio.timeout(10):
            accepted = await push(claimed["user_id"], "Kinnship plan coverage",
                                  claimed["text"], {"type": "billing_access", "notice_id": row["_id"],
                                                     "family_group_id": gid, "screen": "/upgrade"})
        outcome = "attempted" if accepted else "unavailable"
    finally:
        await db.billing_access_notices.update_one(
            {"_id": row["_id"], "push_state": "sending"}, {"$set": {"push_state": outcome}},
        )


async def sweep(db, push):
    if not tiers.enabled():
        return
    seen = set()
    async for user in db.users.find(
        {"tier_billing_v1": {"$exists": True}}, {"family_group_id": 1},
    ).batch_size(100):
        gid = user.get("family_group_id")
        if gid and gid not in seen:
            seen.add(gid)
            await prepare(db, gid)
    async for row in db.billing_access_notices.find({"push_state": "pending"}).limit(100):
        await deliver(db, row, push)


async def worker(db, push):
    while True:
        try:
            await sweep(db, push)
        except Exception as error:
            log.warning("Billing access notices deferred: %s", type(error).__name__)
        await asyncio.sleep(30)
