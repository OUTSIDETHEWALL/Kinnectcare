"""Inactive transaction-local persistence for the approved billing policy.

No provider requests, activation writes, background jobs or route registration.
Callers must acquire the existing family fence. All identities are re-read.
"""
from dataclasses import asdict
from datetime import timedelta
import uuid

from fastapi import HTTPException

import family_write_fence as fw
from tier_billing_grants import TierGrant
from tier_billing_policy import GrandfatherDecision, PLANS, grandfather_eligibility, utc


def transaction(tx, family_id, *, read=False):
    from billing_read_snapshot import Snapshot
    if read and isinstance(tx, Snapshot) and family_id in tx.read_families:
        return
    if not isinstance(tx, fw.SessionDatabase) or family_id not in tx.families:
        raise RuntimeError("Billing changes require the existing family transaction fence")


def observed(at):
    result = utc(at)
    if result is None:
        raise ValueError("A server observation datetime is required")
    return result


async def sponsor_state(tx, family_id):
    """Owner initially; explicit handoff only. Never infer from a purchase.

    Ownership changes invalidate the previous authorization until reviewed.
    Legacy entitlement preservation is separate and must not use this filter
    to revoke an existing non-owner subscriber.
    """
    transaction(tx, family_id, read=True)
    group = await tx.family_groups.find_one({"id": family_id})
    if not group:
        raise HTTPException(409, "Family is no longer available.")
    owner = group.get("owner_user_id")
    owner_doc = await tx.users.find_one({"id": owner, "family_group_id": family_id})
    if not owner_doc:
        raise HTTPException(409, "Family ownership needs review.")
    saved = group.get("billing_sponsor_v1")
    if saved is None:
        return {"owner_id": owner, "sponsor_id": owner, "revision": 0}
    if (
        not isinstance(saved, dict)
        or saved.get("owner_id") != owner
        or type(saved.get("revision")) is not int
        or saved["revision"] < 1
        or not isinstance(saved.get("sponsor_id"), str)
    ):
        raise HTTPException(409, "Billing sponsorship needs explicit review.")
    sponsor = await tx.users.find_one(
        {"id": saved["sponsor_id"], "family_group_id": family_id}
    )
    if not sponsor:
        raise HTTPException(409, "The billing sponsor is no longer in this family.")
    return {key: saved[key] for key in ("owner_id", "sponsor_id", "revision")}


async def request_handoff(tx, family_id, actor_id, target_id, *, revision, at):
    """Owner proposes; current sponsor AND proposed sponsor must consent.

    A proposal is not an entitlement or a provider subscription transfer.
    Ownership is not changed. The 15-minute validity is only a confirmation
    timeout, not a billing grace period.
    """
    transaction(tx, family_id)
    current = observed(at)
    await fw.actor_in_family(tx, actor_id, family_id, owner=True)
    state = await sponsor_state(tx, family_id)
    if type(revision) is not int or revision != state["revision"]:
        raise HTTPException(409, "Billing sponsorship changed; reopen this action.")
    if not isinstance(target_id, str) or not target_id:
        raise HTTPException(409, "A current family account is required.")
    await fw.actor_in_family(tx, target_id, family_id)
    if target_id == state["sponsor_id"]:
        raise HTTPException(409, "That account is already the billing sponsor.")
    proposal = {
        "id": str(uuid.uuid4()), **state, "target_id": target_id,
        "requested_by": actor_id, "created_at": current,
        "expires_at": current + timedelta(minutes=15),
        "approved_by": [actor_id],
    }
    await tx.family_groups.update_one(
        {"id": family_id}, {"$set": {"billing_sponsor_pending_v1": proposal}}
    )
    return proposal


async def approve_handoff(tx, family_id, actor_id, proposal_id, *, at):
    transaction(tx, family_id)
    current = observed(at)
    await fw.actor_in_family(tx, actor_id, family_id)
    state = await sponsor_state(tx, family_id)
    group = await tx.family_groups.find_one({"id": family_id})
    completed = group.get("billing_sponsor_v1") or {}
    if completed.get("handoff_id") == proposal_id:
        if actor_id not in completed.get("approved_by", []):
            raise HTTPException(403, "Only the affected account holders can confirm.")
        return {"completed": True, "revision": state["revision"]}
    proposal = group.get("billing_sponsor_pending_v1") or {}
    if (
        proposal.get("id") != proposal_id
        or any(proposal.get(key) != value for key, value in state.items())
        or utc(proposal.get("expires_at")) is None
        or utc(proposal["expires_at"]) <= current
        or proposal.get("requested_by") != state["owner_id"]
    ):
        raise HTTPException(409, "This sponsorship confirmation is no longer valid.")
    target_id = proposal["target_id"]
    await fw.actor_in_family(tx, target_id, family_id)
    required = {state["owner_id"], state["sponsor_id"], target_id}
    if actor_id not in required:
        raise HTTPException(403, "Only the affected account holders can confirm.")
    approved = set(proposal.get("approved_by") or []) | {actor_id}
    if not required <= approved:
        await tx.family_groups.update_one(
            {"id": family_id},
            {"$set": {"billing_sponsor_pending_v1.approved_by": sorted(approved)}},
        )
        return {"completed": False, "revision": state["revision"]}
    result = {
        "owner_id": state["owner_id"], "sponsor_id": target_id,
        "revision": state["revision"] + 1, "authorized_at": current,
        "approved_by": sorted(required), "handoff_id": proposal_id,
    }
    await tx.family_groups.update_one(
        {"id": family_id},
        {"$set": {"billing_sponsor_v1": result},
         "$unset": {"billing_sponsor_pending_v1": ""}},
    )
    # No access mirror is copied: target needs its OWN verified purchase.
    return {"completed": True, "revision": result["revision"]}


async def persist_grandfather(tx, family_id, account_id, *, at):
    """Idempotent account award from an already activated immutable policy.

    This function cannot activate billing or choose a cutoff. Ambiguous dates
    preserve review status, never create a guessed award or remove old access.
    """
    transaction(tx, family_id)
    current = observed(at)
    user = await fw.actor_in_family(tx, account_id, family_id)
    if "billing_grandfather_v1" in user:
        if user["billing_grandfather_v1"] is None:
            return GrandfatherDecision("review", 2, "invalid_or_ambiguous_award")
        # Permanent awards do not depend on later activation-record edits.
        return grandfather_eligibility(user, None, at=current)
    policy = await tx.billing_policy_state.find_one({"id": "silver_gold_v1"})
    activation = None
    if policy and policy.get("state") in ("active", "paused"):
        activation = policy.get("activation_at")
        if utc(activation) is None or utc(activation) > current:
            raise HTTPException(503, "The billing activation record needs review.")
    decision = grandfather_eligibility(user, activation, at=current,
                                       activation_epoch=(policy or {}).get("activation_epoch"))
    if decision.state == "eligible" and user.get("billing_grandfather_v1") is None:
        award = {
            "account_id": account_id, "eligible": True,
            "activation_at": utc(activation), "awarded_at": current,
        }
        # The transaction provides conflict detection against account moves or
        # concurrent awards. Never replace a malformed/pre-existing award.
        result = await tx.users.update_one(
            {"id": account_id, "family_group_id": family_id,
             "billing_grandfather_v1": {"$exists": False}},
            {"$set": {"billing_grandfather_v1": award}},
        )
        if result.matched_count != 1:
            raise HTTPException(409, "Account eligibility changed; retry verification.")
    return decision


async def reconcile_verified_grants(
    tx, family_id, account_id, grants, *, sponsor_revision, environment, at, has_purchase=False,
    expiration=None,
):
    """Persist ONLY output of the server's verified provider projection.

    This is an access mirror, not a product catalog. Call provider outside the
    transaction, then supply the sponsorship revision observed before fetch.
    A late response cannot overwrite a later mirror or cross an account move.
    Never expose this function as a client-supplied CustomerInfo endpoint.
    """
    transaction(tx, family_id)
    current = observed(at)
    if environment not in ("sandbox", "production"):
        raise ValueError("An explicit verified environment is required")
    if type(has_purchase) is not bool:
        raise ValueError("Purchase ownership must come from verified server evidence")
    user = await fw.actor_in_family(tx, account_id, family_id)
    state = await sponsor_state(tx, family_id)
    if (
        state["sponsor_id"] != account_id
        or type(sponsor_revision) is not int
        or state["revision"] != sponsor_revision
    ):
        raise HTTPException(409, "Sponsorship changed during billing verification.")
    billing_id = user.get("google_billing_id")
    if not isinstance(billing_id, str) or not billing_id:
        raise HTTPException(409, "A verified billing account binding is required.")
    serialized = {}
    for grant in grants:
        if (
            not isinstance(grant, TierGrant)
            or grant.account_id != account_id or grant.family_id != family_id
            or grant.billing_id != billing_id or grant.environment != environment
            or utc(grant.checked_at) != current
            or utc(grant.access_until) is None or utc(grant.access_until) <= current
            or grant.tier not in PLANS or grant.period not in ("month", "year")
            or grant.verification_mode not in ("paid_period", "subscription_grace_lease")
            or (grant.verification_mode == "subscription_grace_lease"
                and utc(grant.access_until) > current + timedelta(minutes=5))
            or not grant.subscription_id or not grant.product_identifier
            or type(grant.cancel_at_period_end) is not bool
        ):
            raise HTTPException(409, "Billing evidence does not match the current account.")
        value = asdict(grant)
        # Normalize values so BSON UTC decoding does not change idempotency.
        value["checked_at"] = current
        value["access_until"] = utc(grant.access_until)
        value["current_period_end"] = utc(grant.current_period_end)
        if grant.subscription_id in serialized and serialized[grant.subscription_id] != value:
            raise HTTPException(409, "Conflicting verified subscription evidence.")
        serialized[grant.subscription_id] = value
    previous = (user.get("tier_billing_v1") or {}).get(environment)
    mirror = {
        "family_id": family_id, "sponsor_revision": sponsor_revision,
        "environment": environment, "checked_at": current,
        "grants": [serialized[key] for key in sorted(serialized)],
        "has_purchase": bool(serialized) or has_purchase
        or bool((previous or {}).get("has_purchase") or (previous or {}).get("grants")),
    }
    if expiration is not None:
        mirror["expiration"] = expiration
    if previous:
        checked = utc(previous.get("checked_at"))
        if checked is None or checked > current:
            raise HTTPException(409, "Newer billing verification must be preserved.")
        if checked == current:
            normalized = {**previous, "checked_at": checked}
            normalized["grants"] = [
                {**g, "checked_at": utc(g.get("checked_at")),
                 "access_until": utc(g.get("access_until"))}
                for g in previous.get("grants", [])
            ]
            for value in normalized["grants"]:
                value["current_period_end"] = utc(value.get("current_period_end"))
            if normalized != mirror:
                raise HTTPException(409, "Conflicting verification at the same observation time.")
            return mirror
    await tx.users.update_one(
        {"id": account_id, "family_group_id": family_id, "google_billing_id": billing_id},
        {"$set": {f"tier_billing_v1.{environment}": mirror}},
    )
    # Legacy Stripe/Google mirrors and permanent awards are never overwritten.
    return mirror


async def authorized_tier_grants(tx, family_id, *, environment, at):
    """Fresh scope + expiry filtering for the eventual capacity resolver.

    An old mirror never grants a departed sponsor's access to a new family.
    Expiry is enforced even when no webhook or worker has run. This is NOT a
    substitute for the separate legacy-entitlement preservation path.
    """
    transaction(tx, family_id, read=True)
    current = observed(at)
    if environment not in ("sandbox", "production"):
        raise ValueError("An explicit verified environment is required")
    state = await sponsor_state(tx, family_id)
    user = await fw.actor_in_family(tx, state["sponsor_id"], family_id)
    mirror = (user.get("tier_billing_v1") or {}).get(environment)
    if mirror is None:
        return ()
    if (
        mirror.get("family_id") != family_id
        or mirror.get("sponsor_revision") != state["revision"]
        or mirror.get("environment") != environment
    ):
        return ()
    checked = utc(mirror.get("checked_at"))
    if checked is None or checked > current:
        raise HTTPException(503, "Billing verification needs review.")
    result = []
    for row in mirror.get("grants", []):
        try:
            grant = TierGrant(**row)
        except (TypeError, ValueError) as error:
            raise HTTPException(503, "Billing verification needs review.") from error
        until = utc(grant.access_until)
        if (
            grant.account_id != user["id"] or grant.family_id != family_id
            or grant.billing_id != user.get("google_billing_id")
            or grant.environment != environment
            or utc(grant.checked_at) != checked or until is None
            or grant.tier not in PLANS or grant.period not in ("month", "year")
        ):
            raise HTTPException(503, "Billing verification needs review.")
        if until > current:
            result.append(grant)
    return tuple(result)


async def legacy_migration_cases(tx, family_id, *, legacy_is_paid):
    """Review inventory only: never revoke a legitimate non-owner legacy grant.

    The callback must be the existing synchronous, DB-document access checker,
    not a provider request or a client-provided entitlement assertion.
    """
    transaction(tx, family_id)
    group = await tx.family_groups.find_one({"id": family_id})
    if not group or not group.get("owner_user_id"):
        raise HTTPException(409, "Family ownership needs review.")
    cases = []
    async for user in tx.users.find({"family_group_id": family_id}):
        if user.get("id") == group["owner_user_id"]:
            continue
        paid = legacy_is_paid(user)
        if type(paid) is not bool:
            raise RuntimeError("Legacy review requires a synchronous verified-access checker")
        if paid:
            cases.append({"account_id": user["id"], "reason": "legitimate_non_owner_legacy"})
    return cases
