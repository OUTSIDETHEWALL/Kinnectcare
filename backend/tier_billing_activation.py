"""Operator-only Sandbox policy preparation. Never registers an HTTP route.

preview() performs reads only. apply() requires that exact reviewed digest and
revalidates under the existing family fences. Neither path can activate public
billing, establish a grandfather cutoff, or modify a customer/subscription.
"""
import copy
import hashlib
import json
from datetime import datetime, timezone

from fastapi import HTTPException

import billing_environment as environments
import family_write_fence as fw
from tier_billing_grants import ProductRule

POLICY_ID = "silver_gold_sandbox_v1"


def digest(value):
    def encode(item):
        if isinstance(item, datetime):
            return item.replace(tzinfo=timezone.utc).isoformat() if item.tzinfo is None else item.isoformat()
        return str(item)
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), default=encode,
    ).encode()).hexdigest()


def proposal(value):
    keys = {"expected_revision", "family_ids", "user_ids", "offering_id", "products", "state"}
    if not isinstance(value, dict) or set(value) != keys:
        raise HTTPException(400, "Only the explicit Sandbox proposal fields are permitted")
    result = copy.deepcopy(value)
    if type(result["expected_revision"]) is not int or result["expected_revision"] < 0:
        raise HTTPException(400, "An expected policy revision is required")
    if result["state"] not in ("active", "paused"):
        raise HTTPException(400, "Sandbox state must be active or paused")
    for key, maximum in (("family_ids", 10), ("user_ids", 50)):
        ids = result[key]
        if (not isinstance(ids, list) or not 0 < len(ids) <= maximum
                or any(not isinstance(i, str) or not i or len(i) > 150 for i in ids)
                or len(set(ids)) != len(ids)):
            raise HTTPException(400, "A bounded, explicit, unique test cohort is required")
        result[key] = sorted(ids)
    if not isinstance(result["offering_id"], str) or not result["offering_id"]:
        raise HTTPException(400, "A reviewed offering is required")
    try:
        products = result["products"]
        if not isinstance(products, list) or len(products) != 4:
            raise ValueError()
        fields = {"tier", "period", "store_identifier", "entitlement_id", "package_id"}
        if any(not isinstance(p, dict) or set(p) != fields
               or any(not isinstance(v, str) or not v for v in p.values()) for p in products):
            raise ValueError()
        rules = [ProductRule(p["store_identifier"], p["tier"], p["period"], p["entitlement_id"])
                 for p in products]
        if ({(p.tier, p.period) for p in rules}
                != {("silver", "month"), ("silver", "year"), ("gold", "month"), ("gold", "year")}
                or len({p.store_identifier for p in rules}) != 4
                or len({p["package_id"] for p in products}) != 4):
            raise ValueError()
        result["products"] = sorted(products, key=lambda p: (p["tier"], p["period"]))
    except (KeyError, TypeError, ValueError):
        raise HTTPException(400, "Four distinct reviewed tier mappings are required") from None
    return result


async def preview(db, request):
    """No writes, transaction fences, indexes, awards or provider requests."""
    request = proposal(request)
    if not environments.isolated() or environments.select() != "production":
        raise HTTPException(503, "Sandbox isolation must be configured before activation")
    approved_users, approved_families = environments.cohort()
    if (not set(request["user_ids"]) <= approved_users
            or not set(request["family_ids"]) <= approved_families):
        raise HTTPException(403, "Proposal exceeds the approved account/family cohort")
    previous = await db.billing_policy_state.find_one({"id": POLICY_ID})
    if previous and previous.get("_id") != POLICY_ID:
        raise HTTPException(409, "Noncanonical Sandbox policy needs review")
    if (previous or {}).get("revision", 0) != request["expected_revision"]:
        raise HTTPException(409, "Sandbox policy revision changed; prepare a new dry run")
    # Include the old cohort when shrinking/pausing, so all affected families
    # share the same membership fences at apply time.
    affected = sorted(set(request["family_ids"]) | set((previous or {}).get("family_ids", [])))
    groups, users = [], []
    import billing
    for gid in affected:
        group = await db.family_groups.find_one({"id": gid})
        if not group:
            raise HTTPException(409, "A test family is no longer available")
        group_users = [u async for u in db.users.find({"family_group_id": gid})]
        ids = {u["id"] for u in group_users}
        selected = set(request["user_ids"]) & ids
        if gid in request["family_ids"] and (
            group.get("owner_user_id") not in selected
            or not environments.approved(next(
                (u for u in group_users if u["id"] == group.get("owner_user_id")), None))
        ):
            raise HTTPException(403, "Every test family requires its approved current owner")
        if request["state"] == "active" and gid in request["family_ids"] and any(
            billing.is_paid(u)
            or bool(((u.get("tier_billing_v1") or {}).get("production") or {}).get("has_purchase"))
            or bool(((u.get("tier_billing_v1") or {}).get("production") or {}).get("grants"))
            for u in group_users
        ):
            raise HTTPException(409, "Use dedicated test families without existing legacy paid access")
        groups.append({k: group.get(k) for k in ("id", "owner_user_id", "billing_sponsor_v1")})
        users.extend({k: u.get(k) for k in (
            "id", "family_group_id", "created_at", "google_billing_id", "subscription",
            "google_subscription", "google_subscriptions_v1", "tier_billing_v1", "billing_grandfather_v1",
        )} for u in group_users)
    by_id = {u["id"]: u for u in users}
    if any(uid not in by_id or by_id[uid]["family_group_id"] not in request["family_ids"]
           for uid in request["user_ids"]):
        raise HTTPException(409, "A proposed test account moved or is unavailable")
    public = await db.billing_policy_state.find_one({"id": "silver_gold_v1"})
    members = [m async for m in db.members.find(
        {"family_group_id": {"$in": affected}},
        {"_id": 0, "id": 1, "user_id": 1, "owner_id": 1, "family_group_id": 1},
    )]
    snapshot = {
        "previous": previous, "public": public, "groups": sorted(groups, key=lambda g: g["id"]),
        "users": sorted(users, key=lambda u: u["id"]),
        "members": sorted(members, key=lambda m: (m.get("family_group_id", ""), m.get("id", ""))),
        "approval": [sorted(approved_users), sorted(approved_families)],
    }
    return {
        "digest": digest({"proposal": request, "snapshot": snapshot}),
        "proposal": request, "affected_family_ids": affected,
        "next_revision": request["expected_revision"] + 1,
        "public_activation_changed": False, "permanent_awards_changed": False,
        "provider_actions": False,
    }


async def apply(db, request, *, confirmed_digest):
    """Explicit operator action only; never called by app startup or a worker."""
    request = proposal(request)
    if not isinstance(confirmed_digest, str) or len(confirmed_digest) != 64:
        raise HTTPException(400, "The reviewed dry-run digest is required")
    # Retrying an uncertain successful commit must not create another revision.
    existing = await db.billing_policy_state.find_one({"id": POLICY_ID})
    if (existing and existing.get("plan_digest") == confirmed_digest
            and existing.get("request_digest") == digest(request)):
        return {"applied": True, "already_applied": True, "revision": existing["revision"]}
    reviewed = await preview(db, request)
    if reviewed["digest"] != confirmed_digest:
        raise HTTPException(409, "Dry-run state changed; prepare and review a new plan")

    async def action(tx):
        fresh = await preview(tx, request)
        if fresh["digest"] != confirmed_digest:
            raise HTTPException(409, "Dry-run state changed inside the family transaction")
        old = await tx.billing_policy_state.find_one({"id": POLICY_ID})
        record = {
            "_id": POLICY_ID, "id": POLICY_ID, "environment": "sandbox",
            "revision": fresh["next_revision"], "state": request["state"],
            "sandbox_activated_at": (old or {}).get("sandbox_activated_at") or datetime.now(timezone.utc),
            "family_ids": request["family_ids"], "user_ids": request["user_ids"],
            "offering_id": request["offering_id"], "products": request["products"],
            "replacements_enabled": False, "plan_digest": confirmed_digest,
            "request_digest": digest(request),
        }
        if old is None:
            await tx.billing_policy_state.insert_one(record)
        else:
            result = await tx.billing_policy_state.replace_one(
                {"_id": POLICY_ID, "revision": request["expected_revision"]}, record)
            if result.matched_count != 1:
                raise HTTPException(409, "Sandbox activation changed concurrently")
        return {"applied": True, "already_applied": False, "revision": record["revision"]}
    return await fw.run(db, reviewed["affected_family_ids"], action)
