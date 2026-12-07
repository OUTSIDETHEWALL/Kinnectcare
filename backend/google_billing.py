"""Google-only RevenueCat adapter. No Stripe writes, receipts, or family data.

Disabled until explicitly configured. RevenueCat verifies/acknowledges Play
purchases; only authenticated server reads can update Kinnship's access mirror.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import httpx
import billing_environment as environments
from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import BulkWriteError, DuplicateKeyError

log = logging.getLogger(__name__)

# Total provider budget, not a separate budget for every page/product.
VERIFY_TIMEOUT_SECONDS = 5
ACCESS_TIMEOUT_SECONDS = 6
RETRY_SECONDS = 15
_access_checks = {}
LIFECYCLE_EVENTS = frozenset({
    "INITIAL_PURCHASE", "RENEWAL", "CANCELLATION", "UNCANCELLATION",
    "EXPIRATION", "BILLING_ISSUE", "PRODUCT_CHANGE", "SUBSCRIPTION_PAUSED",
    "SUBSCRIPTION_EXTENDED", "REFUND", "TEMPORARY_ENTITLEMENT_GRANT",
})


def utc(value):
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
    return None


def next_check(grant, at):
    """Poll near the actual boundary; a future renewal is NOT assumed paid."""
    interval = 60 if grant.get("verification_mode") == "subscription_grace_lease" else 300
    due = at + timedelta(seconds=interval)
    expiry = utc(grant.get("access_until"))
    if expiry and expiry > at:
        boundary = expiry - timedelta(seconds=30)
        if boundary <= at:
            boundary = expiry + timedelta(seconds=1)
        due = min(due, max(at + timedelta(seconds=5), boundary))
    return due


def now():
    return datetime.now(timezone.utc)


def enabled():
    return os.getenv("GOOGLE_BILLING_ENABLED") == "true"


def reconciliation_enabled():
    return enabled() and os.getenv("GOOGLE_BILLING_RECONCILIATION_ENABLED") == "true"


def emergency_access_disabled():
    # This is the ONLY operational switch that revokes an existing Google grant.
    # It never affects Stripe access.
    return os.getenv("GOOGLE_BILLING_EMERGENCY_ACCESS_DISABLED") == "true"


def approved_test_account(user):
    """New checkout requires BOTH approvals, even if environment is mis-set."""
    return environments.approved(user)


def purchases_enabled(user=None, *, public=False):
    public_approved = (
        public and os.getenv("SILVER_GOLD_PUBLIC_PURCHASES_ENABLED") == "true"
        and os.getenv("SILVER_GOLD_BILLING_ENABLED") == "true"
        and environments.select(user) == "production"
    )
    if (public and not public_approved) or (not public and not approved_test_account(user)):
        return False
    if not reconciliation_enabled() or emergency_access_disabled():
        return False
    if os.getenv("GOOGLE_BILLING_PURCHASES_ENABLED") != "true":
        return False
    try:
        settings(user=user)
        return True
    except HTTPException:
        return False


def controls(user=None):
    return {
        "purchases_enabled": purchases_enabled(user),
        "reconciliation_enabled": reconciliation_enabled(),
        "emergency_access_disabled": emergency_access_disabled(),
    }


def settings(require_reconciliation=True, *, user=None, environment=None):
    """Configuration is explicit; no test-store or unverified catalog fallback."""
    values = {k: os.getenv(k, "").strip() for k in (
        "REVENUECAT_PROJECT_ID", "REVENUECAT_GOOGLE_APP_ID",
        "REVENUECAT_SECRET_API_KEY", "REVENUECAT_ENTITLEMENT_ID",
        "GOOGLE_MONTHLY_PRODUCT", "GOOGLE_ANNUAL_PRODUCT",
    )}
    if not enabled() or not all(values.values()) or (require_reconciliation and not reconciliation_enabled()):
        raise HTTPException(503, "Google billing is not enabled and configured")
    if os.getenv("GOOGLE_BILLING_ORIGINAL_OWNER_CONFIRMED") != "true":
        raise HTTPException(503, "Original-purchaser restoration must be confirmed before activation")
    selected = environments.select(user)
    values["environment"] = selected if environment is None else environment
    if values["environment"] not in ("sandbox", "production"):
        raise HTTPException(503, "Invalid Google billing environment")
    if environment is not None:
        if not environments.isolated() and environment != selected:
            raise HTTPException(403, "Billing environment is not enabled")
        if environment == "sandbox" and not approved_test_account(user):
            raise HTTPException(403, "Sandbox billing is restricted to approved test accounts and families")
    return values


def allowed_account(user, environment):
    if environment != "sandbox":
        return True
    return approved_test_account(user)


def millis(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(value / 1000, timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def google_access(user, at=None):
    if emergency_access_disabled():
        return False
    user = user or {}
    candidates = [user.get("google_subscription") or {}]
    candidates.extend((user.get("google_subscriptions_v1") or {}).values())
    return any(
        isinstance(sub, dict) and environments.usable(user, sub)
        and sub.get("verified") is True and utc(sub.get("access_until")) is not None
        and utc(sub["access_until"]) > (at or now()) for sub in candidates
    )


def owns_purchase(user):
    user = user or {}
    sub = environments.management_subscription(user)
    # An empty successful lookup is NOT ownership. product_identifier supports
    # mirrors written by the first draft without inventing a second purchaser.
    legacy = sub.get("verified") is True and bool(sub.get("has_purchase") or sub.get("product_identifier"))
    mirrors = (user or {}).get("tier_billing_v1") or {}
    production = environments.subscription(user, "production")
    return legacy or bool(production.get("verified") and (
        production.get("has_purchase") or production.get("product_identifier")
    )) or any(isinstance(m, dict) and m.get("has_purchase") is True
              and allowed_account(user, env) for env, m in mirrors.items())


async def identity(db, user_id):
    # Existing account must still exist at the atomic write; never upsert users.
    doc = await db.users.find_one_and_update(
        {"id": user_id, "google_billing_id": {"$exists": False}},
        {"$set": {"google_billing_id": str(uuid.uuid4())}},
        return_document=ReturnDocument.AFTER,
    )
    if not doc:
        doc = await db.users.find_one({"id": user_id})
    if not doc or not doc.get("google_billing_id"):
        raise HTTPException(401, "Account unavailable")
    return doc["google_billing_id"]


class RevenueCat:
    """Server-side API v2 client. Secrets never leave this process."""
    def __init__(self, config):
        self.config = config
        self.project = quote(config["REVENUECAT_PROJECT_ID"], safe="")

    async def get(self, path, missing_empty=False):
        if not path.startswith(f"/v2/projects/{self.project}/"):
            raise HTTPException(502, "Invalid billing pagination")
        async with httpx.AsyncClient(timeout=4.5, follow_redirects=False) as client:
            response = await client.get(
                "https://api.revenuecat.com" + path,
                headers={"Authorization": "Bearer " + self.config["REVENUECAT_SECRET_API_KEY"]},
            )
        # Do not log responses/errors: they may contain purchaser identifiers.
        if response.status_code == 404 and missing_empty:
            return {"items": []}
        if response.status_code != 200:
            raise HTTPException(503, "Subscription verification temporarily unavailable")
        return response.json()

    async def listing(self, path):
        items = []
        for page in range(20):
            data = await self.get(path, missing_empty=page == 0)
            if not isinstance(data.get("items"), list):
                raise HTTPException(502, "Invalid subscription verification response")
            items.extend(data["items"])
            path = data.get("next_page")
            if not path:
                return items
        raise HTTPException(503, "Subscription history requires further reconciliation")

    async def snapshot(self, app_user_id):
        base = f"/v2/projects/{self.project}/customers/{quote(app_user_id, safe='')}"
        subs = await self.listing(base + "/subscriptions?limit=100")
        entitlements = await self.listing(base + "/active_entitlements?limit=100")
        products = {}
        for sub in subs:
            if sub.get("store") == "play_store" and sub.get("environment") == self.config["environment"]:
                product_id = sub.get("product_id")
                if not isinstance(product_id, str):
                    raise HTTPException(502, "Invalid verified product")
                if product_id not in products:
                    products[product_id] = await self.get(
                        f"/v2/projects/{self.project}/products/{quote(product_id, safe='')}"
                    )
        return subs, entitlements, products


def projection(config, app_user_id, subs, entitlements, products, at=None):
    """Fail closed on ownership mismatch; never use a client entitlement claim."""
    at = at or now()
    grant = {"verified": True, "has_purchase": False, "status": "expired", "access_until": at,
             "checked_at": at, "environment": config["environment"]}
    chains = set()
    allowed = {config["GOOGLE_MONTHLY_PRODUCT"]: "month", config["GOOGLE_ANNUAL_PRODUCT"]: "year"}
    entitlement_expiry = max(
        (millis(e.get("expires_at")) or at for e in entitlements
         if e.get("entitlement_id") == config["REVENUECAT_ENTITLEMENT_ID"]),
        default=at,
    )
    for sub in subs:
        if sub.get("store") != "play_store" or sub.get("environment") != config["environment"]:
            continue
        product = products.get(sub.get("product_id"), {})
        identifier = product.get("store_identifier")
        if product.get("app_id") != config["REVENUECAT_GOOGLE_APP_ID"] or identifier not in allowed:
            continue
        if sub.get("customer_id") != app_user_id or sub.get("original_customer_id") != app_user_id:
            raise HTTPException(409, "Purchase belongs to another Kinnship account")
        if sub.get("ownership") != "purchased":
            raise HTTPException(409, "Only the original purchaser can restore this subscription")
        if grant["access_until"] <= at:
            grant["status"] = sub.get("status", "unknown")
            grant["interval"] = allowed[identifier]
            grant["current_period_end"] = millis(sub.get("current_period_ends_at"))
        # Google renewal Order IDs append '..N'; retain ownership of the root.
        order = sub.get("store_subscription_identifier")
        if not isinstance(order, str) or not order or not sub.get("id"):
            raise HTTPException(502, "Verified purchase identity is missing")
        chains.add("order:" + order.split("..", 1)[0])
        chains.add("subscription:" + sub["id"])
        grant["has_purchase"] = True
        linked = {e.get("id") for e in (sub.get("entitlements") or {}).get("items", [])}
        if config["REVENUECAT_ENTITLEMENT_ID"] not in linked:
            continue
        # API v2 exposes gives_access on this exact subscription, but does not
        # expose its grace end. Never borrow another product/environment's
        # customer-wide expiry. Grace gets a short, renewable verification lease.
        grace = sub.get("status") == "in_grace_period"
        expiry = at + timedelta(minutes=5) if grace else min(
            entitlement_expiry, millis(sub.get("ends_at")) or at,
        )
        if sub.get("gives_access") is True and expiry > grant["access_until"]:
            grant.update(
                access_until=expiry, status=sub.get("status", "unknown"),
                interval=allowed[identifier], product_identifier=identifier,
                current_period_end=millis(sub.get("current_period_ends_at")),
                cancel_at_period_end=sub.get("auto_renewal_status") == "will_not_renew",
                subscription_id=sub["id"],
                verification_mode="subscription_grace_lease" if grace else "paid_period",
            )
    return grant, chains


async def reconcile(db, user_id, client=None, access_observation=None, *, environment=None):
    user = await db.users.find_one({"id": user_id})
    if not user:
        raise HTTPException(401, "Account unavailable")
    config = settings(user=user, environment=environment)
    environment = config["environment"]
    paths = environments.paths(environment)
    if not allowed_account(user, config["environment"]):
        raise HTTPException(403, "Sandbox billing is restricted to approved test accounts and families")
    app_user_id = await identity(db, user_id)
    import tier_billing_runtime as tiers
    token = str(uuid.uuid4())
    at = now()
    lease_filter = {"id": user_id, "google_billing_id": app_user_id, "$or": [
            {paths["lock"] + ".until": {"$lt": at}},
            {paths["lock"]: {"$exists": False}},
        ]}
    if access_observation is not None:
        # Another process may publish/unlock after the boundary caller's read.
        # Compare the exact observed mirror/cooldown atomically with acquisition;
        # a newer result must be reread, not followed by another provider call.
        if environments.isolated():
            lease_filter[paths["mirror"]] = (
                access_observation.get("google_subscriptions_v1") or {}).get(environment)
        else:
            lease_filter["google_subscription"] = access_observation.get("google_subscription")
        lease_filter[paths["retry"]] = environments.state(access_observation, environment, "retry")
    lease = await db.users.find_one_and_update(
        lease_filter,
        {"$set": {paths["lock"]: {"token": token, "until": at + timedelta(minutes=2)}}},
        return_document=ReturnDocument.AFTER,
    )
    if not lease:
        raise HTTPException(409, "Subscription verification already in progress; retry shortly")
    stage = "family_context"
    try:
        # The initial identity lookup can wait behind another completed
        # verification. Only the lease-winning document is current authority.
        user = lease
        if settings(user=user, environment=environment) != config or not allowed_account(user, environment):
            raise HTTPException(409, "Billing configuration changed during verification")
        tier_context = await tiers.verification_context(db, user, environment=environment)
        observed_at = now()
        stage = "provider_snapshot"
        snapshot = await asyncio.wait_for(
            (client or RevenueCat(config)).snapshot(app_user_id), VERIFY_TIMEOUT_SECONDS,
        )
        # A lookup begun before expiration is not post-expiration evidence.
        # Keep its observation time even if REST pagination finishes later.
        stage = "projection"
        grant, chains = projection(config, app_user_id, *snapshot, at=observed_at)
        settings(user=user, environment=environment)
        async def persist(database):
            fresh = await database.users.find_one({"id": user_id})
            if not fresh or fresh.get("family_group_id") != user.get("family_group_id"):
                raise HTTPException(409, "Account changed during verification; retry")
            if settings(user=fresh, environment=environment) != config:
                raise HTTPException(409, "Billing configuration changed during verification")
            tier_grants = ()
            purchase_chains = set(chains)
            if tier_context is not None:
                # Re-read/project in the committing transaction on every retry.
                # Never overwrite paid/trial/restoration history derived from
                # an earlier account snapshot, even while holding the lease.
                tier_grants, tier_chains = tiers.project(
                    tier_context, fresh, snapshot, config, at=observed_at,
                )
                purchase_chains.update(tier_chains)
                tier_context["has_purchase"] = bool(tier_chains)
            if purchase_chains:
                prefix = config["REVENUECAT_GOOGLE_APP_ID"] + ":" + environment + ":"
                keys = [
                    hashlib.sha256((prefix + chain).encode()).hexdigest()
                    for chain in sorted(purchase_chains)
                ]
                existing = {
                    doc["_id"]: doc.get("user_id")
                    async for doc in database.google_purchase_owners.find(
                        {"_id": {"$in": keys}}, {"_id": 1, "user_id": 1},
                    )
                }
                if any(existing[key] != user_id for key in keys if key in existing):
                    raise HTTPException(409, "Purchase is already bound to another account")
                missing = [key for key in keys if key not in existing]
                if missing:
                    created = now()
                    docs = [
                        {"_id": key, "user_id": user_id, "created_at": created, "environment": environment}
                        for key in missing
                    ]
                    try:
                        await database.google_purchase_owners.insert_many(docs, ordered=True)
                    except DuplicateKeyError as exc:
                        if exc.has_error_label("TransientTransactionError"):
                            raise
                        raise HTTPException(409, "Purchase is already bound to another account") from None
                    except BulkWriteError as exc:
                        if exc.has_error_label("TransientTransactionError"):
                            raise
                        errors = (exc.details or {}).get("writeErrors") or []
                        if errors and all(err.get("code") == 11000 for err in errors):
                            raise HTTPException(409, "Purchase is already bound to another account") from None
                        raise
            if tier_context is not None:
                await tiers.persist_verification(
                    database, fresh, tier_context, tier_grants, config, at=observed_at,
                )
            checks = [next_check(grant, now())]
            checks.extend(next_check(asdict(g), now()) for g in tier_grants)
            if environments.isolated():
                grant.update(account_id=user_id, family_id=user.get("family_group_id"))
            changes = {paths["mirror"]: grant, paths["next"]: min(checks)}
            # Older clients/readers still see the PRODUCTION mirror only.
            if environments.isolated() and environment == "production":
                changes["google_subscription"] = grant
            result = await database.users.update_one(
                {"id": user_id, "google_billing_id": app_user_id,
                 "family_group_id": user.get("family_group_id"),
                 paths["lock"] + ".token": token, paths["lock"] + ".until": {"$gt": now()}},
                {"$set": changes, "$unset": {paths["retry"]: ""}},
            )
            if result.matched_count != 1:
                raise HTTPException(409, "Account changed during verification; retry")
        stage = "family_commit"
        if tier_context is None and not (environments.isolated() and user.get("family_group_id")):
            await persist(db)
        else:
            import family_write_fence as fw
            from dataclasses import asdict
            await fw.run(db, [user["family_group_id"]], persist)
        log.info("Google billing verification completed access=%s", grant["access_until"] > now())
        return grant
    except Exception as exc:
        # Preserve the last verified grant; never turn an outage into an empty
        # successful provider response. This shared cooldown also fences other
        # processes' access-boundary requests after a failed verification.
        await db.users.update_one(
            {"id": user_id, paths["lock"] + ".token": token},
            {"$set": {paths["retry"]: now() + timedelta(seconds=RETRY_SECONDS)}},
        )
        # Never include exception text, provider bodies, URLs or purchaser IDs.
        # HTTPException class alone hid the actual failing stage in production.
        status = exc.status_code if isinstance(exc, HTTPException) else 0
        reason = (
            "family_transaction_timeout" if isinstance(exc, HTTPException)
            and exc.detail == "Family operation timed out; check its status before retrying."
            else "deadline" if isinstance(exc, TimeoutError)
            else "http_rejection" if isinstance(exc, HTTPException)
            else "transport" if isinstance(exc, httpx.HTTPError)
            else "internal"
        )
        exception = next((label for cls, label in (
            (HTTPException, "HTTPException"), (TimeoutError, "TimeoutError"),
            (httpx.HTTPError, "HTTPError"), (KeyError, "KeyError"),
            (TypeError, "TypeError"), (ValueError, "ValueError"),
            (AttributeError, "AttributeError"), (RuntimeError, "RuntimeError"),
        ) if isinstance(exc, cls)), "Other")
        log.warning("Google billing verification deferred stage=%s status=%s reason=%s exception=%s",
                    stage, status, reason, exception)
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(503, "Subscription verification temporarily unavailable; retry shortly") from None
    finally:
        await db.users.update_one(
            {"id": user_id, paths["lock"] + ".token": token}, {"$unset": {paths["lock"]: ""}},
        )


def needs_access_check(user):
    """Only previously verified purchasers can trigger boundary reads."""
    sub = environments.subscription(user)
    return (reconciliation_enabled() and not emergency_access_disabled()
            and allowed_account(user, sub.get("environment"))
            # Tier access has its own bounded mirror/boundary verification;
            # management ownership alone must not make legacy polling loop.
            and sub.get("verified") is True
            and bool(sub.get("has_purchase") or sub.get("product_identifier"))
            and not google_access(user))


async def _refresh_expired(db, user_id, family_id):
    deadline = time.monotonic() + VERIFY_TIMEOUT_SECONDS + 0.5
    while True:
        if time.monotonic() >= deadline:
            raise HTTPException(503, "Subscription verification in progress; retry shortly")
        fresh = await db.users.find_one({"id": user_id})
        if not fresh or fresh.get("family_group_id") != family_id:
            raise HTTPException(409, "Account changed during verification; retry")
        if not needs_access_check(fresh):
            return fresh
        at = now()
        environment = environments.select(fresh)
        sub = environments.subscription(fresh, environment)
        checked, expiry = utc(sub.get("checked_at")), utc(sub.get("access_until"))
        # A recent authoritative negative result is cacheable; a check just
        # BEFORE expiry must not hide a renewal just AFTER that boundary.
        if checked and expiry and checked >= expiry and at - checked < timedelta(seconds=RETRY_SECONDS):
            return fresh
        retry = utc(environments.state(fresh, environment, "retry"))
        if retry and retry > at:
            raise HTTPException(503, "Subscription verification temporarily unavailable; retry shortly")
        lock_until = utc((environments.state(fresh, environment, "lock") or {}).get("until"))
        if lock_until and lock_until > at:
            await asyncio.sleep(0.1)
            continue
        try:
            await reconcile(db, user_id, access_observation=fresh)
            # Re-read membership and the persisted result, not a stale caller.
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            # A worker/another process may own the shared Mongo lease. Join its
            # result instead of returning Free or starting duplicate API calls.
            if time.monotonic() >= deadline:
                raise HTTPException(503, "Subscription verification in progress; retry shortly")
            await asyncio.sleep(0.1)
        except (httpx.HTTPError, asyncio.TimeoutError):
            raise HTTPException(503, "Subscription verification temporarily unavailable; retry shortly")
        except Exception:
            # Malformed upstream data/storage failures are not an authoritative
            # Free result either. Details stay out of responses and logs.
            raise HTTPException(503, "Subscription verification temporarily unavailable; retry shortly")


async def refresh_for_access(db, user):
    """Async billing boundaries only. Never called from auth, SOS or tracking.

    No provider-outage grace is granted. Unknown verification returns 503
    instead of representing an unconfirmed renewal as a Free subscription.
    """
    if not needs_access_check(user):
        return user
    key = (id(db), user["id"], user.get("family_group_id"), environments.select(user))
    task = _access_checks.get(key)
    if task is None:
        task = asyncio.create_task(_refresh_expired(db, user["id"], user.get("family_group_id")))
        _access_checks[key] = task

        def finished(done):
            if _access_checks.get(key) is done:
                _access_checks.pop(key, None)
            # Consume failures even if all requesting clients disconnected.
            if not done.cancelled():
                done.exception()

        task.add_done_callback(finished)
    try:
        return await asyncio.wait_for(asyncio.shield(task), ACCESS_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        raise HTTPException(503, "Subscription verification timed out; retry shortly")


def verify_webhook(raw, authorization, signature, timestamp=None):
    expected = os.getenv("REVENUECAT_WEBHOOK_AUTH", "")
    secret = os.getenv("REVENUECAT_WEBHOOK_SIGNING_SECRET", "")
    if not expected or not secret:
        raise HTTPException(503, "Subscription webhook is not configured")
    if not isinstance(authorization, str) or not hmac.compare_digest(authorization.encode(), expected.encode()):
        raise HTTPException(401, "Invalid webhook authorization")
    try:
        if not isinstance(signature, str) or len(signature) > 512:
            raise ValueError()
        entries = [part.strip().split("=", 1) for part in signature.split(",")]
        parts = dict(entries)
        if len(entries) != 2 or set(parts) != {"t", "v1"} or not re.fullmatch(r"[0-9a-f]{64}", parts["v1"]):
            raise ValueError()
        stamp = int(parts["t"])
        digest = hmac.new(secret.encode(), str(stamp).encode() + b"." + raw, hashlib.sha256).hexdigest()
        valid = abs((time.time() if timestamp is None else timestamp) - stamp) <= 300 and hmac.compare_digest(digest, parts["v1"])
    except (KeyError, ValueError):
        valid = False
    if not valid:
        raise HTTPException(401, "Invalid webhook signature")


async def receive_webhook(db, raw, authorization, signature):
    # Pausing processing does not discard incoming lifecycle evidence.
    config = settings(require_reconciliation=False)
    verify_webhook(raw, authorization, signature)
    try:
        if len(raw) > 262144:
            raise ValueError()
        event = json.loads(raw)["event"]
        if not isinstance(event, dict):
            raise ValueError()
        event_id, app_user_id = event["id"], event.get("app_user_id")
    except (ValueError, KeyError, TypeError):
        raise HTTPException(400, "Invalid webhook event")
    if not isinstance(event_id, str) or not 0 < len(event_id) <= 255:
        raise HTTPException(400, "Invalid webhook event ID")
    if event.get("app_id") != config["REVENUECAT_GOOGLE_APP_ID"]:
        raise HTTPException(400, "Unexpected webhook app")
    event_environment = event.get("environment")
    accepted_environments = {"sandbox", "production"} if environments.isolated() else {config["environment"]}
    if not isinstance(event_environment, str) or event_environment.lower() not in accepted_environments:
        raise HTTPException(400, "Unexpected webhook environment")
    event_environment = event_environment.lower()
    # Do not store the full webhook (attributes can contain arbitrary PII).
    if not isinstance(app_user_id, str) or not 0 < len(app_user_id) <= 1500:
        raise HTTPException(400, "Missing purchaser identity")
    if not isinstance(event.get("type"), str):
        raise HTTPException(400, "Missing webhook event type")
    if event["type"] not in LIFECYCLE_EVENTS:
        return {"accepted": True, "ignored": True}
    if environments.isolated() and event_environment == "sandbox":
        purchaser = await db.users.find_one({"google_billing_id": app_user_id})
        if not approved_test_account(purchaser):
            raise HTTPException(403, "Sandbox webhook is outside the approved cohort")
    event_key = event_id
    if environments.isolated():
        event_key = hashlib.sha256(
            (config["REVENUECAT_GOOGLE_APP_ID"] + ":" + event_environment + ":" + event_id).encode()
        ).hexdigest()
    try:
        await db.google_billing_events.insert_one({
            "_id": event_key, "app_user_id": app_user_id, "received_at": now(),
            "event_id": event_id, "environment": event_environment,
            "event_type": str(event.get("type", "UNKNOWN"))[:80],
            "done": False, "next_attempt": now(), "attempts": 0,
        })
    except DuplicateKeyError:
        pass
    return {"accepted": True}


async def sweep(db):
    """Durable inbox + periodic reconciliation, bounded batches, no raw payloads."""
    processed = {}
    async for event in db.google_billing_events.find(
        {"done": False, "next_attempt": {"$lte": now()}}
    ).sort([("next_attempt", 1), ("_id", 1)]).limit(25):
        user = await db.users.find_one({"google_billing_id": event["app_user_id"]})
        try:
            if user:
                environment = event.get("environment")
                if environment is None and not environments.isolated():
                    environment = settings(user=user)["environment"]
                if environment not in ("sandbox", "production"):
                    raise HTTPException(409, "Legacy webhook environment requires review")
                key = (user["id"], environment)
                if key not in processed:
                    try:
                        await reconcile(db, user["id"], environment=environment)
                        processed[key] = True
                    except Exception:
                        processed[key] = False
                        raise
                if not processed[key]:
                    raise HTTPException(503, "Verification deferred")
            # Unknown IDs never grant access; keep retrying for binding races.
            else:
                raise HTTPException(409, "Purchaser identity not yet bound")
            await db.google_billing_events.update_one({"_id": event["_id"]}, {"$set": {"done": True}})
        except Exception:
            await db.google_billing_events.update_one(
                {"_id": event["_id"]}, {"$inc": {"attempts": 1},
                 "$set": {"next_attempt": now() + timedelta(seconds=30)}},
            )
            log.warning("Google billing inbox reconciliation deferred")
    cycles = ("production", "sandbox") if environments.isolated() else (settings()["environment"],)
    for environment in cycles:
        paths = environments.paths(environment)
        query = {"google_billing_id": {"$exists": True}, "$or": [
            {paths["next"]: {"$lte": now()}}, {paths["next"]: {"$exists": False}},
        ]}
        if environments.isolated() and environment == "sandbox":
            users, families = environments.cohort()
            query.update({"id": {"$in": sorted(users)}, "family_group_id": {"$in": sorted(families)}})
        async for user in db.users.find(query).limit(25):
            if (user["id"], environment) in processed:
                continue
            try:
                await reconcile(db, user["id"], environment=environment)
            except Exception:
                log.warning("Google billing periodic reconciliation deferred")
                await db.users.update_one({"id": user["id"]}, {"$set": {
                    paths["next"]: now() + timedelta(seconds=30),
                }})


async def worker(db):
    initialized = False
    while True:
        try:
            settings()
            if not initialized:
                await db.users.create_index("google_billing_id", unique=True, sparse=True)
                await db.users.create_index("google_billing_next_check")
                await db.google_billing_events.create_index([("done", 1), ("next_attempt", 1)])
                initialized = True
            await sweep(db)
        except Exception:
            log.warning("Google billing reconciliation cycle failed")
        await asyncio.sleep(30)
