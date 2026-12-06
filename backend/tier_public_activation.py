"""Explicit operator-only public activation, separate from Sandbox activation.

No startup hook or public HTTP route invokes these functions. The immutable
cutoff is selected at APPLY, never at preview. Registration shares its write
fence so a concurrent signup cannot acquire a backdated permanent allowance.
"""
import copy
from datetime import datetime, timezone

from fastapi import HTTPException

import billing_environment as environments
import family_write_fence as fw
from tier_billing_activation import digest, proposal as sandbox_proposal
from tier_billing_policy import utc

POLICY_ID = "silver_gold_v1"
CLOCK_ID = "silver_gold_public_activation"


async def registration_stamp(tx, user):
    import tier_billing_runtime as tiers
    if not tiers.enabled():
        return
    if not isinstance(tx, fw.SessionDatabase):
        raise RuntimeError("Registration must share its transaction with activation")
    await tx.billing_activation_clock.update_one(
        {"_id": CLOCK_ID}, {"$inc": {"epoch": 1}}, upsert=True,
    )
    # Assigned after the shared write fence, including on transaction retry.
    value = datetime.now(timezone.utc)
    user["created_at"] = value.replace(microsecond=value.microsecond // 1000 * 1000)
    clock = await tx.billing_activation_clock.find_one({"_id": CLOCK_ID})
    user["billing_registration_epoch"] = clock["epoch"]


def request(value):
    keys = {"expected_revision", "offering_id", "products", "state"}
    if not isinstance(value, dict) or set(value) != keys:
        raise HTTPException(400, "Only the explicit public activation fields are permitted")
    # Reuse exact four-product validation, not a second relaxed catalog parser.
    parsed = sandbox_proposal({**copy.deepcopy(value),
                               "family_ids": ["validation-only"], "user_ids": ["validation-only"]})
    return {k: parsed[k] for k in keys}


async def preview(db, value):
    value = request(value)
    import tier_billing_runtime as tiers
    if not tiers.enabled() or not environments.isolated() or environments.select() != "production":
        raise HTTPException(503, "Production-default isolation and tier code must be configured first")
    rows = [r async for r in db.billing_policy_state.find({"id": POLICY_ID}).limit(2)]
    if len(rows) > 1 or (rows and rows[0].get("_id") != POLICY_ID):
        raise HTTPException(409, "Existing public policy requires review")
    previous = rows[0] if rows else None
    if (previous or {}).get("revision", 0) != value["expected_revision"]:
        raise HTTPException(409, "Public policy revision changed; prepare a new preview")
    if previous and (previous.get("admission") != "public" or utc(previous.get("activation_at")) is None
                     or type(previous.get("activation_epoch")) is not int or previous["activation_epoch"] < 1):
        raise HTTPException(409, "A legacy or ambiguous public cutoff must not be replaced")
    import google_billing
    purchase_ready = google_billing.purchases_enabled(public=True)
    snapshot = {"previous": previous, "production_default": environments.select(),
                "public_purchase_gate_ready": purchase_ready,
                "isolation": environments.isolated(), "tier_enabled": tiers.enabled()}
    return {
        "digest": digest({"request": value, "snapshot": snapshot}), "request": value,
        "public_scope": "all_current_and_future_families",
        "cutoff": "server_recorded_at_first_apply" if previous is None else previous["activation_at"],
        "existing_awards_preserved": True, "provider_actions": False,
        "purchase_flag_change": False, "writes": False,
        "ready_to_apply": purchase_ready,
        "external_release_checks": "Explicit approval must also verify live catalog and public client availability",
    }


async def apply(db, value, *, confirmed_digest):
    value = request(value)
    if not isinstance(confirmed_digest, str) or len(confirmed_digest) != 64:
        raise HTTPException(400, "The exact reviewed public preview digest is required")
    old = await db.billing_policy_state.find_one({"id": POLICY_ID})
    if old and old.get("plan_digest") == confirmed_digest and old.get("request_digest") == digest(value):
        return {"already_applied": True, "revision": old["revision"], "activation_at": old["activation_at"]}
    reviewed = await preview(db, value)
    if not reviewed["ready_to_apply"]:
        raise HTTPException(503, "Public purchasing must be prepared before recording its activation cutoff")
    if reviewed["digest"] != confirmed_digest:
        raise HTTPException(409, "Public activation state changed; review a new preview")
    async def commit(tx):
        await tx.billing_activation_clock.update_one(
            {"_id": CLOCK_ID}, {"$inc": {"epoch": 1}}, upsert=True,
        )
        fresh = await preview(tx, value)
        if not fresh["ready_to_apply"]:
            raise HTTPException(503, "Public purchase readiness changed")
        if fresh["digest"] != confirmed_digest:
            raise HTTPException(409, "Public activation changed during its transaction")
        previous = await tx.billing_policy_state.find_one({"id": POLICY_ID})
        value_now = datetime.now(timezone.utc)
        cutoff = (previous or {}).get("activation_at") or value_now.replace(
            microsecond=value_now.microsecond // 1000 * 1000)
        clock = await tx.billing_activation_clock.find_one({"_id": CLOCK_ID})
        row = {
            "_id": POLICY_ID, "id": POLICY_ID, "admission": "public",
            "environment": "production", "state": value["state"],
            "revision": value["expected_revision"] + 1, "activation_at": cutoff,
            "activation_epoch": (previous or {}).get("activation_epoch") or clock["epoch"],
            "offering_id": value["offering_id"], "products": value["products"],
            "replacements_enabled": False, "family_ids": [],
            "plan_digest": confirmed_digest, "request_digest": digest(value),
        }
        if previous is None:
            await tx.billing_policy_state.insert_one(row)
        else:
            changed = await tx.billing_policy_state.replace_one(
                {"_id": POLICY_ID, "revision": value["expected_revision"]}, row,
            )
            if changed.matched_count != 1:
                raise HTTPException(409, "Public policy changed concurrently")
        return {"already_applied": False, "revision": row["revision"], "activation_at": cutoff}
    return await fw.run(db, [], commit)
