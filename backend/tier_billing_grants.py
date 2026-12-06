"""Pure projection for server-fetched RevenueCat tier evidence.

Connected through the opt-in tier runtime; legacy projection remains separate.
Product mappings must be supplied from reviewed server config;
there are deliberately no guessed store product or entitlement identifiers.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Mapping

from tier_billing_policy import Capacity, GrandfatherDecision, PLANS, utc


class InvalidBillingEvidence(ValueError):
    pass


@dataclass(frozen=True)
class ProductRule:
    store_identifier: str
    tier: str
    period: str
    entitlement_id: str

    def __post_init__(self):
        if (
            not isinstance(self.store_identifier, str) or not self.store_identifier
            or not isinstance(self.entitlement_id, str) or not self.entitlement_id
            or self.tier not in PLANS or self.period not in ("month", "year")
        ):
            raise ValueError("An explicit supported tier/period/store mapping is required")


@dataclass(frozen=True)
class TierGrant:
    account_id: str
    family_id: str
    billing_id: str
    tier: str
    period: str
    product_identifier: str
    subscription_id: str
    access_until: datetime
    checked_at: datetime
    environment: str
    cancel_at_period_end: bool
    verification_mode: str = "paid_period"
    current_period_end: datetime | None = None
    provider_status: str = "unknown"
    has_pending_change: bool = False


def _millis(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def project_google_tiers(
    purchaser, subscriptions, entitlements, products, rules: Iterable[ProductRule],
    *, app_id, environment, at,
):
    """Do not turn client claims, another app or another environment into access.

    Subscription expiry bounds its exact linked entitlement. No borrowing
    customer-wide expiry to extend a shorter subscription, or automatic outage
    grace. Exact provider-confirmed grace uses the existing bounded lease model.
    """
    current = utc(at)
    identity = [purchaser.get(k) for k in ("id", "family_group_id", "google_billing_id")]
    if not all(isinstance(x, str) and x for x in identity) or current is None or not app_id:
        raise InvalidBillingEvidence("A current purchaser, family and server identity are required")
    if environment not in ("production", "sandbox"):
        raise InvalidBillingEvidence("Unsupported verification environment")
    rules = tuple(rules)
    by_product = {r.store_identifier: r for r in rules}
    if len(by_product) != len(rules):
        raise InvalidBillingEvidence("Duplicate product mappings require review")
    expiries = {}
    for entitlement in entitlements:
        expires = _millis(entitlement.get("expires_at"))
        key = entitlement.get("entitlement_id")
        if expires is not None and isinstance(key, str):
            expiries[key] = max(expiries.get(key, expires), expires)
    grants = {}
    for sub in subscriptions:
        if sub.get("store") != "play_store" or sub.get("environment") != environment:
            continue
        starts = _millis(sub.get("starts_at"))
        if starts is not None and starts > current:
            continue  # A deferred replacement is not current paid capacity.
        product = products.get(sub.get("product_id"), {})
        rule = by_product.get(product.get("store_identifier"))
        if rule is None or product.get("app_id") != app_id:
            continue
        if (
            sub.get("customer_id") != identity[2]
            or sub.get("original_customer_id") != identity[2]
            or sub.get("ownership") != "purchased"
        ):
            raise InvalidBillingEvidence("The original purchaser does not match this account")
        linked = {e.get("id") for e in (sub.get("entitlements") or {}).get("items", [])}
        end = _millis(sub.get("ends_at"))
        entitlement_end = expiries.get(rule.entitlement_id)
        if sub.get("gives_access") is not True or rule.entitlement_id not in linked:
            continue
        grace = sub.get("status") == "in_grace_period"
        if entitlement_end is None or (end is None and not grace):
            raise InvalidBillingEvidence("A bounded subscription and entitlement expiry are required")
        # Same bounded, renewable verification lease as the legacy adapter.
        # Only this exact linked, gives_access=True subscription in provider
        # grace can receive it. No application-level 7-day extension exists.
        if grace:
            end = current + timedelta(minutes=5)
            provider_end = _millis(sub.get("grace_period_ends_at"))
            if provider_end is not None:
                end = min(end, provider_end)
        else:
            end = min(end, entitlement_end)
        if end <= current:
            continue
        subscription_id = sub.get("id")
        if not isinstance(subscription_id, str) or not subscription_id:
            raise InvalidBillingEvidence("A verified subscription identity is required")
        grant = TierGrant(
            *identity, rule.tier, rule.period, rule.store_identifier,
            subscription_id, end, current, environment,
            sub.get("auto_renewal_status") == "will_not_renew",
            "subscription_grace_lease" if grace else "paid_period",
            _millis(sub.get("current_period_ends_at")),
            sub.get("status") if isinstance(sub.get("status"), str) else "unknown",
            bool(sub.get("pending_changes") or sub.get("pending_payment")
                 or sub.get("auto_renewal_status") in ("will_change_product", "has_already_renewed")),
        )
        if subscription_id in grants and grants[subscription_id] != grant:
            raise InvalidBillingEvidence("Conflicting subscription evidence")
        grants[subscription_id] = grant
    return tuple(grants.values())


def family_capacity(
    family_id, sponsors: Mapping[str, dict], grants: Iterable[TierGrant],
    baseline: GrandfatherDecision, *, at, environment,
):
    """Sponsors must be explicitly authorized by the server's family policy.

    This does NOT choose who may sponsor. The integration must read current
    purchaser/family authorization transactionally, after provider verification.
    """
    current = utc(at)
    if current is None or not family_id or environment not in ("sandbox", "production"):
        raise InvalidBillingEvidence("Current family, environment and time are required")
    baseline_tier = {
        "eligible": "grandfathered", "not_activated": "legacy_free",
        "review": "review_required", "ineligible": "unsubscribed",
    }[baseline.state]
    best = Capacity(baseline_tier, baseline.member_limit, baseline.state == "review")
    for grant in grants:
        sponsor = sponsors.get(grant.account_id) or {}
        until, checked = utc(grant.access_until), utc(grant.checked_at)
        if (
            sponsor.get("id") != grant.account_id
            or sponsor.get("family_group_id") != family_id
            or sponsor.get("google_billing_id") != grant.billing_id
            or grant.family_id != family_id or grant.environment != environment
            or checked is None or checked > current or until is None or until <= current
            or grant.tier not in PLANS
        ):
            continue
        limit = PLANS[grant.tier].member_limit
        if limit > best.member_limit:
            best = Capacity(grant.tier, limit, baseline.state == "review")
    return best
