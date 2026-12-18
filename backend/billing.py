"""Stripe billing helpers for Kinnship.

Plans:
  - free: up to FREE_MEMBER_LIMIT family members (default 2).
  - family_plan: $11.99/mo (configurable), unlimited members + premium features.

The price is auto-created on first use if STRIPE_PRICE_ID is not set in env.
The resolved price id is cached in the `billing_config` Mongo collection so subsequent
boots don't recreate it.

Public surface:
  - init_stripe(): configure stripe SDK from env (idempotent).
  - get_or_create_price(db): return cached/resolved Stripe price id.
  - plan_for_user(user_doc): returns ('free'|'family_plan').
  - is_paid(user_doc): bool.
  - get_member_limit(user_doc, free_limit): int (math.inf for paid).
  - build_status_payload(user_doc, db): dict for GET /api/billing/status.
  - create_checkout_session(db, user_doc, success_url, cancel_url): hosted Checkout URL.
  - apply_subscription_to_user(db, user_id, customer_id, subscription_obj): writes plan.
  - revert_user_to_free(db, customer_id): on cancellation.
"""
from __future__ import annotations

import logging
import asyncio
import math
import os
from datetime import datetime, timezone
from typing import Optional

import stripe
from google_billing import google_access, refresh_for_access
import google_billing
from fastapi import HTTPException

logger = logging.getLogger(__name__)

FREE_LIMIT_DEFAULT = int(os.getenv("FREE_MEMBER_LIMIT", "2"))
PAID_AMOUNT_CENTS = int(os.getenv("PAID_PLAN_AMOUNT_CENTS", "1199"))
PAID_INTERVAL = os.getenv("PAID_PLAN_INTERVAL", "month")
PAID_PRODUCT_NAME = os.getenv("PAID_PLAN_PRODUCT_NAME", "Kinnship Family Plan")
PAID_CURRENCY = os.getenv("PAID_PLAN_CURRENCY", "usd")
PAID_ANNUAL_AMOUNT_CENTS = int(os.getenv("PAID_PLAN_ANNUAL_AMOUNT_CENTS", "9999"))

# Per-interval config used by /billing/status and /billing/checkout-session
PLAN_INTERVALS = {
    "month": {
        "amount_cents": PAID_AMOUNT_CENTS,
        "label": "Monthly",
        "currency": PAID_CURRENCY,
    },
    "year": {
        "amount_cents": PAID_ANNUAL_AMOUNT_CENTS,
        "label": "Annual",
        "currency": PAID_CURRENCY,
    },
}


def normalize_interval(value: Optional[str]) -> str:
    """Sanitize an interval string. Defaults to monthly when unknown/empty."""
    if not value:
        return "month"
    v = str(value).strip().lower()
    if v in ("year", "yearly", "annual", "annually"):
        return "year"
    return "month"


def annual_savings_cents() -> int:
    """Cents saved by paying annually vs 12 months. Never negative."""
    return max(0, PAID_AMOUNT_CENTS * 12 - PAID_ANNUAL_AMOUNT_CENTS)


def init_stripe() -> bool:
    """Configure stripe SDK from env. Returns True if a secret key was found."""
    key = os.getenv("STRIPE_SECRET_KEY", "").strip()
    if not key:
        logger.warning("STRIPE_SECRET_KEY not set; billing endpoints will return 503.")
        return False
    stripe.api_key = key
    stripe.api_version = "2024-04-10"
    return True


def is_configured() -> bool:
    return bool(os.getenv("STRIPE_SECRET_KEY", "").strip())


async def get_or_create_price(db, interval: str = "month") -> str:
    """Return a Stripe Price ID for the family plan at the requested interval.

    On first use for an interval the function creates the underlying Stripe
    Product (shared across intervals) and a Price for that interval, then caches
    the price id under the doc key f"price_{interval}" in db.billing_config.

    interval: 'month' or 'year'.
    """
    interval = normalize_interval(interval)

    # Env override (one key per interval).
    env_key = "STRIPE_PRICE_ID_ANNUAL" if interval == "year" else "STRIPE_PRICE_ID"
    env_price = (os.getenv(env_key) or "").strip()
    if env_price:
        return env_price

    cache_key = f"price_{interval}"
    cached = await db.billing_config.find_one({"key": cache_key}, {"_id": 0})
    if cached and cached.get("price_id"):
        return cached["price_id"]

    # Re-use existing product across intervals.
    existing_product_id: Optional[str] = None
    any_cached = await db.billing_config.find_one(
        {"product_id": {"$exists": True}}, {"_id": 0}
    )
    if any_cached and any_cached.get("product_id"):
        existing_product_id = any_cached["product_id"]
    else:
        # Legacy doc (key="price") used to store product_id at top level.
        legacy = await db.billing_config.find_one({"key": "price"}, {"_id": 0})
        if legacy and legacy.get("product_id"):
            existing_product_id = legacy["product_id"]

    if existing_product_id:
        product_id = existing_product_id
    else:
        product = stripe.Product.create(
            name=PAID_PRODUCT_NAME,
            description="Unlimited family members and premium Kinnship features.",
        )
        product_id = product.id

    amount = PLAN_INTERVALS[interval]["amount_cents"]
    price = stripe.Price.create(
        product=product_id,
        unit_amount=amount,
        currency=PAID_CURRENCY,
        recurring={"interval": interval, "interval_count": 1},
        nickname=f"Kinnship Family Plan – {PLAN_INTERVALS[interval]['label']}",
    )
    await db.billing_config.update_one(
        {"key": cache_key},
        {"$set": {
            "key": cache_key,
            "product_id": product_id,
            "price_id": price.id,
            "amount_cents": amount,
            "currency": PAID_CURRENCY,
            "interval": interval,
            "created_at": datetime.now(timezone.utc),
        }},
        upsert=True,
    )
    logger.info(f"Auto-created Stripe price ({interval})={price.id} on product={product_id}")
    return price.id


def plan_for_user(user_doc: dict) -> str:
    sub = (user_doc or {}).get("subscription") or {}
    plan = sub.get("plan") or "free"
    status = sub.get("status")
    # Treat paid plan as active only if Stripe reports it active or trialing.
    if plan == "family_plan" and status in ("active", "trialing", "past_due"):
        return "family_plan"
    if google_access(user_doc):
        return "family_plan"
    return "free"


async def group_is_paid(db, family_group_id: Optional[str]) -> bool:
    """A family group is on Family Plan if ANY user in it has an active paid sub."""
    if not family_group_id:
        return False
    cursor = db.users.find(
        {"family_group_id": family_group_id, "$or": [
            {"subscription.plan": "family_plan"}, {"google_subscription.verified": True},
            {"google_subscriptions_v1.production.verified": True},
            {"google_subscriptions_v1.sandbox.verified": True},
        ]},
        {"_id": 0, "id": 1, "family_group_id": 1, "subscription": 1, "google_subscription": 1,
         "google_subscriptions_v1": 1, "google_billing_state_v1": 1},
    )
    candidates = [d async for d in cursor]
    # A valid Stripe or Google grant avoids all provider waits for this family.
    for d in candidates:
        if plan_for_user(d) == "family_plan":
            return True
    # Concurrent owners share the same bounded wall-clock budget. A provider
    # error for one owner must not hide another owner's confirmed paid grant.
    refreshed = await asyncio.gather(
        *(refresh_for_access(db, d) for d in candidates), return_exceptions=True,
    )
    if any(isinstance(d, dict) and plan_for_user(d) == "family_plan" for d in refreshed):
        return True
    for result in refreshed:
        if isinstance(result, BaseException):
            raise result
    return False


async def get_member_limit_for_group(
    db, user_doc: dict, free_limit: int = FREE_LIMIT_DEFAULT, *, group_paid: Optional[bool] = None
):
    """Returns int member limit for the user's family group (math.inf for paid)."""
    if is_paid(user_doc):
        return math.inf
    fgid = user_doc.get("family_group_id")
    if fgid and (group_paid is True or (group_paid is None and await group_is_paid(db, fgid))):
        return math.inf
    if not fgid and is_paid(await refresh_for_access(db, user_doc)):
        return math.inf
    return free_limit


def is_paid(user_doc: dict) -> bool:
    return plan_for_user(user_doc) == "family_plan"


def get_member_limit(user_doc: dict, free_limit: int = FREE_LIMIT_DEFAULT):
    """Returns int member limit (math.inf for paid). Synchronous; only checks
    this user's own subscription. For full group-level check, use
    get_member_limit_for_group."""
    return math.inf if is_paid(user_doc) else free_limit


async def _ensure_stripe_customer(db, user_doc: dict) -> str:
    """Return user's Stripe customer id, creating one if missing."""
    sub = user_doc.get("subscription") or {}
    cust_id = sub.get("stripe_customer_id")
    if cust_id:
        return cust_id
    customer = stripe.Customer.create(
        email=user_doc["email"],
        name=user_doc.get("full_name"),
        # `kinnship_user_id` is the canonical key going forward; `kinnect_user_id`
        # is kept for backwards-compat with older Stripe customers.
        metadata={
            "kinnship_user_id": user_doc["id"],
            "kinnect_user_id": user_doc["id"],
        },
    )
    await db.users.update_one(
        {"id": user_doc["id"]},
        {"$set": {"subscription.stripe_customer_id": customer.id}},
    )
    return customer.id


async def create_checkout_session(
    db,
    user_doc: dict,
    success_url: str,
    cancel_url: str,
    interval: str = "month",
):
    """Create a Stripe Checkout subscription session and return its URL + id."""
    interval = normalize_interval(interval)
    price_id = await get_or_create_price(db, interval)
    customer_id = await _ensure_stripe_customer(db, user_doc)
    session = stripe.checkout.Session.create(
        customer=customer_id,
        mode="subscription",
        payment_method_types=["card"],
        line_items=[{"price": price_id, "quantity": 1}],
        success_url=success_url,
        cancel_url=cancel_url,
        allow_promotion_codes=True,
        metadata={
            "kinnship_user_id": user_doc["id"],
            "kinnect_user_id": user_doc["id"],
            "interval": interval,
        },
        subscription_data={
            "metadata": {
                "kinnship_user_id": user_doc["id"],
                "kinnect_user_id": user_doc["id"],
                "interval": interval,
            },
        },
    )
    return session.url, session.id


def _ts_to_dt(ts: Optional[int]) -> Optional[datetime]:
    if ts is None:
        return None
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc)
    except Exception:
        return None


def _extract_interval_from_subscription(sub_obj: dict) -> Optional[str]:
    """Extract recurring interval from a Stripe Subscription dict, or None."""
    try:
        items = (sub_obj.get("items") or {}).get("data") or []
        if items:
            price = items[0].get("price") or {}
            rec = price.get("recurring") or {}
            iv = rec.get("interval")
            if iv:
                return normalize_interval(iv)
    except Exception:
        pass
    # Fallback: stripe metadata we set on the subscription/checkout
    meta = sub_obj.get("metadata") or {}
    if isinstance(meta, dict) and meta.get("interval"):
        return normalize_interval(meta.get("interval"))
    return None


async def apply_subscription_to_user(db, user_id: str, customer_id: str, subscription) -> None:
    """Persist subscription state on the user document."""
    if isinstance(subscription, dict):
        sub_obj = subscription
    else:
        try:
            sub_obj = subscription.to_dict()
        except Exception:
            sub_obj = subscription._to_dict_recursive()
    interval = _extract_interval_from_subscription(sub_obj)
    update = {
        "subscription.plan": "family_plan" if sub_obj.get("status") in (
            "active", "trialing", "past_due"
        ) else "free",
        "subscription.stripe_customer_id": customer_id,
        "subscription.stripe_subscription_id": sub_obj.get("id"),
        "subscription.status": sub_obj.get("status"),
        "subscription.cancel_at_period_end": bool(sub_obj.get("cancel_at_period_end")),
        "subscription.updated_at": datetime.now(timezone.utc),
    }
    if interval:
        update["subscription.interval"] = interval
    cps = _ts_to_dt(sub_obj.get("current_period_start"))
    cpe = _ts_to_dt(sub_obj.get("current_period_end"))
    if cps:
        update["subscription.current_period_start"] = cps
    if cpe:
        update["subscription.current_period_end"] = cpe
    result = await db.users.update_one({"id": user_id}, {"$set": update})
    if result.matched_count != 1:
        raise RuntimeError("Stripe subscription could not be matched to a Kinnship user")


async def revert_user_to_free_by_customer(db, customer_id: str) -> None:
    result = await db.users.update_one(
        {"subscription.stripe_customer_id": customer_id},
        {"$set": {
            "subscription.plan": "free",
            "subscription.status": "canceled",
            "subscription.cancel_at_period_end": False,
            "subscription.updated_at": datetime.now(timezone.utc),
        }},
    )
    if result.matched_count != 1:
        raise RuntimeError("Stripe customer could not be matched to a Kinnship user")


def require_stripe_management(user_doc: dict, provider=None):
    """Protect legacy clients as well as current UI; never infer a dual payer."""
    stripe_owned = bool((user_doc.get("subscription") or {}).get("stripe_subscription_id"))
    google_owned = google_billing.owns_purchase(user_doc)
    if provider not in (None, "stripe", "google_play"):
        raise HTTPException(422, "Unknown billing provider")
    if provider == "google_play" or (google_owned and not stripe_owned):
        raise HTTPException(409, "Google Play manages this subscription. Open Google Play > Payments & subscriptions to cancel or resume renewal.")
    if google_owned and stripe_owned and provider is None:
        raise HTTPException(409, "You have separate Stripe and Google Play subscriptions. Select the provider to manage; Google Play renewal must be managed in Google Play.")
    if not stripe_owned:
        raise HTTPException(409, "No Stripe subscription is available to manage.")
    if not is_configured():
        raise HTTPException(503, "Stripe management is temporarily unavailable. No subscription change was made.")


async def cancel_subscription_at_period_end(db, user_doc: dict, provider=None) -> dict:
    """Mark the user's subscription to NOT renew at the end of the current
    period. User keeps Family Plan access until `current_period_end`.

    Idempotent — calling on an already-cancelling subscription is a no-op.
    Returns the updated sub state to surface to the caller.
    """
    require_stripe_management(user_doc, provider)
    sub = user_doc.get("subscription") or {}
    sub_id = sub.get("stripe_subscription_id")

    # Tell Stripe to cancel at period end. The user keeps access until
    # current_period_end; the customer.subscription.updated webhook will
    # later reconcile our local state.
    updated = stripe.Subscription.modify(sub_id, cancel_at_period_end=True)
    cpe = _ts_to_dt(updated.get("current_period_end") if isinstance(updated, dict) else updated.current_period_end)
    await db.users.update_one(
        {"id": user_doc["id"]},
        {"$set": {
            "subscription.cancel_at_period_end": True,
            "subscription.status": (updated.get("status") if isinstance(updated, dict) else updated.status) or sub.get("status"),
            **({"subscription.current_period_end": cpe} if cpe else {}),
            "subscription.updated_at": datetime.now(timezone.utc),
        }},
    )
    return {
        "cancelled": True,
        "immediate": False,
        "current_period_end": cpe.isoformat() if cpe else None,
    }


async def resume_subscription(db, user_doc: dict, provider=None) -> dict:
    """Undo a pending cancel — keep the subscription auto-renewing."""
    require_stripe_management(user_doc, provider)
    sub = user_doc.get("subscription") or {}
    sub_id = sub.get("stripe_subscription_id")
    stripe.Subscription.modify(sub_id, cancel_at_period_end=False)
    await db.users.update_one(
        {"id": user_doc["id"]},
        {"$set": {
            "subscription.cancel_at_period_end": False,
            "subscription.updated_at": datetime.now(timezone.utc),
        }},
    )
    return {"resumed": True}


async def build_status_payload(user_doc: dict, db, free_limit: int = FREE_LIMIT_DEFAULT, include_portal_url: bool = False) -> dict:
    # Resolve a formerly paid Google user's expired mirror BEFORE constructing
    # the response. This does not run in authentication or SOS handlers.
    group_paid: Optional[bool] = None
    if not is_paid(user_doc):
        fgid = user_doc.get("family_group_id")
        if fgid:
            group_paid = await group_is_paid(db, fgid)
        if fgid and group_paid:
            # The family may already have a valid independent Stripe grant.
            # Do not require Google to respond in that case. If this call
            # refreshed the Google purchaser, use its persisted new period.
            fresh = await db.users.find_one({"id": user_doc["id"], "family_group_id": fgid})
            if not fresh:
                raise HTTPException(409, "Account changed during verification; retry")
            user_doc = fresh
        else:
            user_doc = await refresh_for_access(db, user_doc)
    sub = user_doc.get("subscription") or {}
    plan = plan_for_user(user_doc)

    # Build #59 — Stripe live-refresh fallback for renewal date.
    #
    # Symptom Charles caught during device QA: the "Renews" date in
    # Me → Plan was displaying an OLD current_period_end (e.g. "June
    # 29" instead of the correct "July 29" after a monthly renewal).
    #
    # Root cause: the webhook endpoint on Stripe was misconfigured
    # (see the outstanding "Stripe Webhook 404" blocker) so the
    # `customer.subscription.updated` event never landed and our
    # local mirror of `current_period_end` was frozen at the value
    # from the ORIGINAL checkout.
    #
    # Fix: if we have a Stripe subscription id AND the stored
    # `current_period_end` is either missing OR in the past OR older
    # than 24h since last update, fetch fresh from Stripe live before
    # returning the status.  This is a belt-and-suspenders defence:
    # even when the webhook is broken, the app will always show the
    # right renewal date on the next status poll.
    if is_paid(user_doc) and is_configured() and sub.get("stripe_subscription_id"):
        try:
            stored_cpe = sub.get("current_period_end")
            if isinstance(stored_cpe, datetime) and stored_cpe.tzinfo is None:
                stored_cpe = stored_cpe.replace(tzinfo=timezone.utc)
            now = datetime.now(timezone.utc)
            is_stale = (
                not stored_cpe
                or (isinstance(stored_cpe, datetime) and stored_cpe < now)
            )
            if is_stale:
                live_sub = stripe.Subscription.retrieve(
                    sub["stripe_subscription_id"]
                )
                live_cpe = _ts_to_dt(
                    live_sub.get("current_period_end")
                    if isinstance(live_sub, dict)
                    else live_sub.current_period_end
                )
                live_status = (
                    live_sub.get("status")
                    if isinstance(live_sub, dict)
                    else live_sub.status
                )
                if live_cpe:
                    await db.users.update_one(
                        {"id": user_doc["id"]},
                        {"$set": {
                            "subscription.current_period_end": live_cpe,
                            "subscription.status": live_status or sub.get("status"),
                            "subscription.updated_at": now,
                        }},
                    )
                    # Reflect on the local `sub` dict so the payload
                    # we build immediately below returns the fresh
                    # value without a re-query.
                    sub["current_period_end"] = live_cpe
                    if live_status:
                        sub["status"] = live_status
                    logger.info(
                        f"[billing] live-refreshed current_period_end "
                        f"for user={user_doc['id']}: {live_cpe.isoformat()}"
                    )
        except Exception as e:
            logger.warning(
                f"[billing] Stripe live-refresh failed for "
                f"user={user_doc.get('id')}: {e}"
            )

    fgid = user_doc.get("family_group_id")
    # Count members for the user's family group (the user's own data is also
    # tagged with this group id).
    if fgid:
        member_count = await db.members.count_documents({"family_group_id": fgid})
    else:
        member_count = await db.members.count_documents({"owner_id": user_doc["id"]})
    limit = await get_member_limit_for_group(db, user_doc, free_limit, group_paid=group_paid)
    # If the group is paid (someone else paid), reflect that.
    if plan == "free" and fgid:
        if group_paid is None:
            group_paid = await group_is_paid(db, fgid)
        if group_paid:
            plan = "family_plan"
    members_remaining: Optional[int]
    if limit == math.inf:
        members_remaining = None
    else:
        members_remaining = max(0, int(limit) - int(member_count))

    # Pricing for BOTH plans (offered on the upgrade screen).
    paid_plans = [
        {
            "interval": "month",
            "label": "Monthly",
            "amount_cents": PAID_AMOUNT_CENTS,
            "currency": PAID_CURRENCY,
            "product_name": PAID_PRODUCT_NAME,
            "is_recommended": False,
            "savings_cents": 0,
        },
        {
            "interval": "year",
            "label": "Annual",
            "amount_cents": PAID_ANNUAL_AMOUNT_CENTS,
            "currency": PAID_CURRENCY,
            "product_name": PAID_PRODUCT_NAME,
            "is_recommended": True,
            "savings_cents": annual_savings_cents(),
        },
    ]

    # Resolve the user's current subscription interval (if paid).
    sub_interval = normalize_interval(sub.get("interval")) if sub.get("interval") else None
    if plan == "family_plan" and not sub_interval:
        # Fallback: legacy users without recorded interval are assumed monthly.
        sub_interval = "month"
    plan_label: Optional[str] = None
    if plan == "family_plan":
        plan_label = "Annual Plan" if sub_interval == "year" else "Monthly Plan"

    payload = {
        "plan": plan,
        "plan_label": plan_label,
        "status": sub.get("status"),
        "interval": sub_interval,
        "member_limit": None if limit == math.inf else int(limit),
        "member_count": member_count,
        "members_remaining": members_remaining,
        "current_period_end": (
            sub.get("current_period_end").isoformat()
            if isinstance(sub.get("current_period_end"), datetime) else sub.get("current_period_end")
        ),
        "cancel_at_period_end": bool(sub.get("cancel_at_period_end")),
        "stripe_customer_id": sub.get("stripe_customer_id"),
        # Legacy single-plan field (kept for backward compatibility with any
        # callers that read paid_plan.amount_cents/.interval directly).
        "paid_plan": {
            "amount_cents": (
                PAID_ANNUAL_AMOUNT_CENTS if sub_interval == "year" else PAID_AMOUNT_CENTS
            ),
            "currency": PAID_CURRENCY,
            "interval": sub_interval or "month",
            "product_name": PAID_PRODUCT_NAME,
        },
        # NEW: full pricing menu rendered by the upgrade screen.
        "paid_plans": paid_plans,
        "annual_savings_cents": annual_savings_cents(),
    }
    # Best-effort billing portal link (paid users only). This is gated by an
    # explicit `include_portal_url` flag because the Stripe portal endpoint is
    # slow (~300-600ms) and rate-limited. We skip it for the general
    # /billing/status endpoint and only mint it on-demand from the Manage
    # Subscription screen via /billing/status?portal=1.
    if include_portal_url and is_paid(user_doc) and sub.get("stripe_customer_id") and is_configured():
        try:
            portal = stripe.billing_portal.Session.create(
                customer=sub["stripe_customer_id"],
            )
            payload["manage_url"] = portal.url
        except Exception as e:
            logger.warning(f"billing portal session failed: {e}")
            payload["manage_url"] = None
    else:
        payload["manage_url"] = None
    # Keep legacy Stripe fields untouched in storage; overlay only the display
    # for Google purchasers. Family beneficiaries cannot manage another payer.
    stripe_owned = bool(sub.get("stripe_subscription_id"))
    stripe_eligible = sub.get("plan") == "family_plan" and sub.get("status") in ("active", "trialing", "past_due")
    google_sub = google_billing.environments.management_subscription(user_doc)
    google_owned = google_billing.owns_purchase(user_doc)
    payload["google_billing"] = google_billing.controls(user_doc)
    payload["billing_providers"] = (
        (["stripe"] if stripe_owned else []) + (["google_play"] if google_owned else [])
    )
    payload["billing_provider"] = "stripe" if stripe_owned else ("google_play" if google_owned else None)
    payload["is_billing_owner"] = stripe_owned or google_owned
    payload["stripe_manage_url"] = payload.get("manage_url")
    if google_owned and (not stripe_owned or (google_access(user_doc) and not stripe_eligible)):
        payload["billing_provider"] = "google_play"
        payload.update(
            status=google_sub.get("status"), interval=google_sub.get("interval"),
            current_period_end=google_sub.get("current_period_end"),
            cancel_at_period_end=google_sub.get("cancel_at_period_end", False),
            paid_plan=None, manage_url="https://play.google.com/store/account/subscriptions",
            plan_label="Annual Plan" if google_sub.get("interval") == "year" else "Monthly Plan",
        )
    import tier_billing_runtime as tiers
    tier_status = await tiers.status(db, user_doc["id"], refresh_legacy_group=group_paid is None)
    if tier_status is not None:
        payload["silver_gold"] = tier_status
        if tier_status["can_purchase"] or tier_status["can_replace"]:
            payload["google_billing"]["purchases_enabled"] = True
        limit = tier_status["member_limit"]
        payload.update(
            member_limit=limit, member_count=tier_status["member_count"],
            members_remaining=None if limit is None else max(0, limit - tier_status["member_count"]),
        )
        if tier_status["owns_subscription"] and not stripe_eligible:
            payload.update(billing_provider="google_play", is_billing_owner=True,
                           manage_url="https://play.google.com/store/account/subscriptions")
            payload["billing_providers"] = ["google_play"]
        application_only = (
            tier_status["financial_state"] in ("courtesy", "verification_pending")
            and tier_status.get("billing_access", {}).get("full_access") is True
        )
        if tier_status["financial_state"] in ("verified_paid", "provider_grace") or application_only:
            payload.update(
                plan="family_plan", plan_label=tier_status["tier"].removeprefix("courtesy_").title(),
                interval=tier_status["interval"],
                status="in_grace_period" if tier_status["financial_state"] == "provider_grace" else "active",
                billing_provider="google_play", current_period_end=tier_status["current_period_end"]
                or tier_status["paid_through"],
                cancel_at_period_end=tier_status["cancel_at_period_end"],
                paid_plan=None,
                manage_url="https://play.google.com/store/account/subscriptions",
                is_billing_owner=tier_status["is_sponsor"],
            )
            if application_only:
                # Build 83 reads this as application access. The financial
                # state/paid dates remain separate; no provider grant is forged.
                payload["application_access_only"] = True
                payload["application_access_stage"] = tier_status["financial_state"]
    return payload
