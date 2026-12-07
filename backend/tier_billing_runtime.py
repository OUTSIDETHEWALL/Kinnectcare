"""Opt-in integration. No provider setup or safety paywall.

Two independent guards are required: the server switch and an already active,
reviewed DB policy with an explicit family cohort. Missing guard => legacy path.
"""
from datetime import datetime, timedelta, timezone
import os
import billing_environment as environments

from fastapi import HTTPException

import family_write_fence as fw
import tier_billing_repository as repository
import tier_family_capacity as membership
from tier_billing_grants import ProductRule, family_capacity, project_google_tiers
from tier_billing_policy import Capacity, PLANS, grandfather_eligibility, utc


def now():
    return datetime.now(timezone.utc)


def enabled():
    return os.getenv("SILVER_GOLD_BILLING_ENABLED") == "true"


async def policy(db, family_id, *, at=None, environment=None):
    if not enabled():
        return None
    row = None
    if environments.isolated() and environment != "production":
        sandbox = await db.billing_policy_state.find_one({"id": "silver_gold_sandbox_v1"})
        if sandbox and sandbox.get("state") in ("active", "paused") and family_id in sandbox.get("family_ids", []):
            users, families = environments.cohort()
            if (family_id not in families or not sandbox.get("user_ids")
                    or not set(sandbox["user_ids"]) <= users):
                raise HTTPException(403, "Sandbox policy approval changed")
            row = sandbox
    if row is None:
        if environments.isolated() and environment == "sandbox":
            return None
        if environments.isolated() and family_id in environments.cohort()[1]:
            return None
        row = await db.billing_policy_state.find_one({"id": "silver_gold_v1"})
    if not row or row.get("state") not in ("active", "paused"):
        return None
    public = (row.get("id") == "silver_gold_v1" and row.get("admission") == "public"
              and row.get("_id") == "silver_gold_v1" and row.get("environment") == "production")
    if public and (type(row.get("activation_epoch")) is not int or row["activation_epoch"] < 1):
        raise HTTPException(503, "Public activation registration ordering requires review.")
    cohort = row.get("family_ids")
    if not public and (not isinstance(cohort, list) or not cohort):
        raise HTTPException(503, "An explicit billing rollout cohort is required.")
    if not public and family_id not in cohort:
        return None
    current = at or now()
    sandbox_policy = row.get("id") == "silver_gold_sandbox_v1"
    activated = row.get("sandbox_activated_at") if sandbox_policy else row.get("activation_at")
    if (
        utc(activated) is None or utc(activated) > current
        or type(row.get("revision")) is not int or row["revision"] < 1
        or row.get("environment") not in ("sandbox", "production")
        or (sandbox_policy and (row.get("environment") != "sandbox" or "activation_at" in row))
        or not isinstance(row.get("offering_id"), str) or not row["offering_id"]
    ):
        raise HTTPException(503, "Tier billing configuration needs review.")
    try:
        products = row["products"]
        rules = [ProductRule(p["store_identifier"], p["tier"], p["period"],
                             p["entitlement_id"]) for p in products]
        if (
            len(rules) != 4
            or {(r.tier, r.period) for r in rules}
            != {("silver", "month"), ("silver", "year"), ("gold", "month"), ("gold", "year")}
            or len({r.store_identifier for r in rules}) != 4
            or len({p["package_id"] for p in products}) != 4
            or any(not isinstance(p["package_id"], str) or not p["package_id"] for p in products)
        ):
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise HTTPException(503, "Four explicitly reviewed tier product mappings are required.") from None
    return row


async def resolve(tx, family_id, *, at=None, persist=False):
    """Transaction-local capacity, legacy preservation and financial state.

    Does not authorize stopping medications, check-ins, GPS, or SOS.
    """
    repository.transaction(tx, family_id, read=not persist)
    current = at or now()
    config = await policy(tx, family_id, at=current)
    if config is None:
        return None
    import billing
    import google_billing as google

    users = [u async for u in tx.users.find({"family_group_id": family_id})]
    group = await tx.family_groups.find_one({"id": family_id})
    owner_id = (group or {}).get("owner_user_id")
    owner = next((u for u in users if u.get("id") == owner_id), None)
    if not owner:
        raise HTTPException(409, "Family ownership needs review.")
    # Preserve valid legacy grants BEFORE new sponsorship filtering. Never
    # silently revoke an existing paid non-owner during a tier migration.
    legacy = [u for u in users if billing.is_paid(u)]
    review = any(u["id"] != owner_id for u in legacy)
    baseline = grandfather_eligibility(owner, config.get("activation_at"), at=current,
                                       activation_epoch=config.get("activation_epoch"))
    if persist and config.get("id") != "silver_gold_sandbox_v1":
        for user in users:
            await repository.persist_grandfather(tx, family_id, user["id"], at=current)
    if legacy:
        return {
            "capacity": Capacity("legacy_family_plan", None, review),
            "grants": (), "sponsor_id": None, "sponsor_revision": None,
            "financial_state": "legacy_paid", "legacy_migration_review": review,
            "policy": config, "needs_verification": False,
        }
    try:
        state = await repository.sponsor_state(tx, family_id)
    except HTTPException as error:
        if error.status_code != 409:
            raise
        # Stale ownership never grants a tier, but must not block the payer's
        # recovery/manage screen or access to preserved existing records.
        return {
            "capacity": Capacity("review_required", baseline.member_limit, True),
            "grants": (), "sponsor_id": None, "sponsor_revision": None,
            "financial_state": "sponsorship_review", "legacy_migration_review": True,
            "policy": config, "needs_verification": False,
        }
    sponsor = next((u for u in users if u["id"] == state["sponsor_id"]), None)
    if (not sponsor or not google.allowed_account(sponsor, config["environment"])
            or (config.get("id") == "silver_gold_sandbox_v1"
                and sponsor["id"] not in config["user_ids"])):
        raise HTTPException(403, "Tier billing is restricted to the approved billing cohort.")
    grants = () if google.emergency_access_disabled() else await repository.authorized_tier_grants(
        tx, family_id, environment=config["environment"], at=current,
    )
    capacity = family_capacity(
        family_id, {sponsor["id"]: sponsor}, grants, baseline,
        at=current, environment=config["environment"],
    )
    # A qualified non-owner's permanent rights must not silently disappear
    # during migration. Preserve the existing two-person baseline for review;
    # do not manufacture a permanent award for a different account.
    if capacity.member_limit == 0 and any(
        grandfather_eligibility(u, config.get("activation_at"), at=current,
                                 activation_epoch=config.get("activation_epoch")).member_limit == 2
        for u in users if u["id"] != owner_id
    ):
        capacity = Capacity("review_required", 2, True)
    state_name = "verified_paid" if grants else "no_verified_paid_access"
    if any(g.verification_mode == "subscription_grace_lease" for g in grants):
        state_name = "provider_grace"
    mirror = (sponsor.get("tier_billing_v1") or {}).get(config["environment"]) or {}
    has_account_purchase_history = bool(mirror.get("has_purchase") or mirror.get("grants"))
    if (mirror.get("family_id") != family_id or mirror.get("sponsor_revision") != state["revision"]
            or mirror.get("environment") != config["environment"]):
        mirror = {}
    import billing_expiration
    access = billing_expiration.phase(mirror.get("expiration"), at=current) if not grants else {"stage": "paid"}
    if not grants and access["stage"] == "courtesy":
        tier = mirror["expiration"]["episode"]["tier"]
        capacity = Capacity("courtesy_" + tier, PLANS[tier].member_limit, capacity.requires_review)
        state_name = "courtesy"
    elif not grants and access.get("full_access"):
        capacity = Capacity(access["tier"], PLANS[access["tier"]].member_limit, capacity.requires_review)
        state_name = "verification_pending"
    # A legacy renewal boundary is not authoritative evidence of nonpayment.
    # Structural writers cannot perform provider I/O inside their transaction;
    # return verification-pending rather than falsely enforcing Free capacity.
    legacy_pending = any(legacy_boundary_pending(u, current) for u in users)
    needs_verification = bool(legacy_pending or (
        not google.emergency_access_disabled() and not grants and mirror.get("grants")
        and mirror.get("family_id") == family_id
        and mirror.get("sponsor_revision") == state["revision"]
    ))
    return {
        "capacity": capacity, "grants": grants, "sponsor_id": sponsor["id"],
        "sponsor_revision": state["revision"], "financial_state": state_name,
        "legacy_migration_review": False, "policy": config,
        "needs_verification": needs_verification,
        "new_purchase_verified": not needs_verification and (
            not has_account_purchase_history or bool((mirror.get("expiration") or {}).get("episode"))
        ),
    }


async def begin_growth(tx, family_id):
    if not enabled():
        return None
    config = await policy(tx, family_id)
    if config is None:
        return None
    repository.transaction(tx, family_id)
    return len(await membership.population(tx, family_id))


async def finish_growth(tx, family_id, before):
    if before is None:
        return
    after = len(await membership.population(tx, family_id))
    if after <= before:
        return  # Leaving, repeated acceptance and repair must remain available.
    result = await resolve(tx, family_id, persist=True)
    if result is None:
        raise HTTPException(409, "Billing policy changed; retry this family operation.")
    if result["needs_verification"]:
        raise HTTPException(503, "Subscription renewal needs provider verification. No family changes were saved.")
    async def capacity(_tx, _gid):
        return result["capacity"]
    await membership.require_growth(tx, family_id, capacity, before, after)


async def status(db, user_id, *, persist=False, refresh_expired=True, refresh_legacy_group=True):
    if not enabled():
        return None
    user = await db.users.find_one({"id": user_id})
    if not user:
        raise HTTPException(401, "Account unavailable.")
    gid = user.get("family_group_id")
    if not gid or await policy(db, gid) is None:
        return None
    if refresh_expired and refresh_legacy_group:
        # Reuse the existing bounded, deduplicated legacy verification path.
        # This is outside all family transactions and refreshes legitimate
        # non-owner payers too. Provider failure remains 503, never Free.
        import billing
        await billing.group_is_paid(db, gid)
    async def action(tx):
        fresh = await fw.actor_in_family(tx, user_id, gid)
        result = await resolve(tx, gid, persist=persist)
        if result is None:
            return None
        count = len(await membership.population(tx, gid))
        import google_billing as google
        capacity = result["capacity"]
        grants = result["grants"]
        best = max(grants, key=lambda g: ({"silver": 3, "gold": 9}[g.tier], g.access_until),
                   default=None)
        replacement = bool(
            result["policy"].get("replacements_enabled") is True
            and result["policy"]["state"] == "active"
            and result["sponsor_id"] == user_id and len(grants) == 1
            and best.provider_status in ("active", "trialing")
            and best.verification_mode == "paid_period" and not best.has_pending_change
            and not capacity.requires_review and google.purchases_enabled(
                fresh, public=result["policy"].get("admission") == "public")
            and google.owns_purchase(fresh)
        )
        payload = {
            "available": True, **capacity.status(count),
            "financial_state": result["financial_state"],
            "legacy_migration_review": result["legacy_migration_review"],
            "is_sponsor": result["sponsor_id"] == user_id,
            "sponsor_revision": result["sponsor_revision"],
            # New purchases and explicitly enabled replacements are separate.
            "can_purchase": bool(result["sponsor_id"] == user_id and not grants
                                 and result.get("new_purchase_verified", False)
                                 and result["policy"]["state"] == "active"
                                 and capacity.member_limit is not None
                                 and google.purchases_enabled(
                                     fresh, public=result["policy"].get("admission") == "public")),
            "can_replace": replacement,
            "replacement_source": {
                "store_identifier": best.product_identifier, "tier": best.tier,
                "period": best.period, "provider_status": best.provider_status,
                "has_pending_change": best.has_pending_change,
                "current_period_end": utc(best.current_period_end) or utc(best.access_until),
                "family_id": gid, "sponsor_revision": result["sponsor_revision"],
            } if best and len(grants) == 1 else None,
            "offering_id": result["policy"]["offering_id"],
            "products": [{k: p[k] for k in ("tier", "period", "store_identifier", "package_id")}
                         for p in result["policy"]["products"]],
            "paid_through": (best.current_period_end if best.verification_mode == "subscription_grace_lease"
                             else best.access_until) if best else None,
            "verification_valid_until": best.access_until if best else None,
            "current_period_end": best.current_period_end if best else None,
            "cancel_at_period_end": best.cancel_at_period_end if best else False,
            "interval": best.period if best else None,
            "owns_subscription": google.owns_purchase(fresh),
            "application_grace_enabled": True,
            "safety_restrictions_enabled": True,
            "protected_access": ["account_management", "billing_recovery", "existing_records", "active_sos"],
        }
        return payload, result["sponsor_id"], result["needs_verification"]
    if persist:
        # Grandfather awards and every other mutation retain the family fence.
        result = await fw.run(db, [gid], action)
    else:
        # Status is advisory, read-only data. A write to family_write_epoch here
        # serializes polling with other status requests and real family/SOS
        # changes. Keep fresh authorization and all reads in the existing
        # bounded snapshot transaction; purchase/membership writes stay fenced.
        import billing_read_snapshot
        result = await billing_read_snapshot.run(db, [gid], action)
    if result is None:
        return None
    payload, sponsor_id, needs_verification = result
    if needs_verification and refresh_expired:
        # REST is strictly OUTSIDE the family transaction. Existing shared
        # verification lease/cooldown protects concurrent boundary requests.
        sponsor = await db.users.find_one({"id": sponsor_id, "family_group_id": gid})
        retry = utc(environments.state(
            sponsor, environments.select(sponsor), "retry"))
        if not sponsor or (retry is not None and retry > now()):
            raise HTTPException(503, "Subscription verification is temporarily unavailable.")
        import google_billing as google
        await google.reconcile(db, sponsor_id)
        return await status(db, user_id, persist=persist, refresh_expired=False)
    import billing_expiration
    payload["billing_access"] = await billing_expiration.family_access(db, gid)
    return payload


def legacy_boundary_pending(user, at):
    import google_billing as google
    if not google.needs_access_check(user):
        return False
    sub = environments.subscription(user)
    checked, expiry = utc(sub.get("checked_at")), utc(sub.get("access_until"))
    return not (checked and expiry and checked >= expiry
                and at - checked < timedelta(seconds=google.RETRY_SECONDS))


async def verification_context(db, user, *, environment=None):
    """Snapshot sponsor revision before the provider fetch, inside its lease."""
    if not enabled() or not user.get("family_group_id"):
        return None
    gid = user["family_group_id"]
    config = await policy(db, gid, environment=environment)
    if config is None or (environment is not None and config["environment"] != environment):
        return None
    async def action(tx):
        await fw.actor_in_family(tx, user["id"], gid)
        state = await repository.sponsor_state(tx, gid)
        if (config.get("id") == "silver_gold_sandbox_v1"
                and user["id"] not in config["user_ids"]):
            return None
        return {"policy": config, "revision": state["revision"]} if state["sponsor_id"] == user["id"] else None
    return await fw.run(db, [gid], action)


def project(context, user, snapshot, google_config, *, at):
    config = context["policy"]
    if config["environment"] != google_config["environment"]:
        raise HTTPException(503, "Tier verification environment mismatch.")
    rules = [ProductRule(p["store_identifier"], p["tier"], p["period"], p["entitlement_id"])
             for p in config["products"]]
    try:
        grants = project_google_tiers(
            user, *snapshot, rules, app_id=google_config["REVENUECAT_GOOGLE_APP_ID"],
            environment=config["environment"], at=at,
        )
        import billing_expiration
        previous = ((user.get("tier_billing_v1") or {}).get(config["environment"]) or {})
        context["expiration"] = billing_expiration.project(
            previous.get("expiration"), grants, snapshot, rules,
            account_id=user["google_billing_id"], app_id=google_config["REVENUECAT_GOOGLE_APP_ID"],
            environment=config["environment"], at=at,
        )
    except ValueError:
        raise HTTPException(409, "Tier purchase evidence needs review.") from None
    identifiers = {r.store_identifier for r in rules}
    chains = set()
    for sub in snapshot[0]:
        product = snapshot[2].get(sub.get("product_id"), {})
        if (
            sub.get("store") == "play_store" and sub.get("environment") == config["environment"]
            and product.get("app_id") == google_config["REVENUECAT_GOOGLE_APP_ID"]
            and product.get("store_identifier") in identifiers
        ):
            order = sub.get("store_subscription_identifier")
            if not isinstance(order, str) or not order or not isinstance(sub.get("id"), str):
                raise HTTPException(502, "Verified tier purchase identity is missing.")
            chains.update({"order:" + order.split("..", 1)[0], "subscription:" + sub["id"]})
    return grants, chains


async def persist_verification(tx, user, context, grants, google_config, *, at):
    config = await policy(tx, user["family_group_id"], environment=google_config["environment"])
    if config != context["policy"]:
        raise HTTPException(409, "Tier billing policy changed during verification.")
    import google_billing as google
    fresh = await fw.actor_in_family(tx, user["id"], user["family_group_id"])
    if not google.allowed_account(fresh, google_config["environment"]):
        raise HTTPException(403, "Billing approval changed during verification.")
    await repository.reconcile_verified_grants(
        tx, user["family_group_id"], user["id"], grants,
        sponsor_revision=context["revision"], environment=google_config["environment"], at=at,
        has_purchase=context.get("has_purchase", False),
        expiration=context.get("expiration"),
    )
    if config.get("id") != "silver_gold_sandbox_v1":
        await repository.persist_grandfather(tx, user["family_group_id"], user["id"], at=at)
