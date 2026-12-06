"""Inactive Silver/Gold policy foundation; not wired to deployed billing routes.

All inputs are server-owned evidence, never request/customer-info claims.
No provider calls, database writes, feature gates or activation side effects.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Literal

Tier = Literal["silver", "gold"]
Period = Literal["month", "year"]


@dataclass(frozen=True)
class Plan:
    tier: Tier
    member_limit: int
    monthly_cents: int
    annual_cents: int

    @property
    def annual_savings_cents(self):
        return self.monthly_cents * 12 - self.annual_cents


# Commercial policy/reference USD amounts, NOT a client checkout price source.
# Both plans contain the same features: intentionally no per-tier feature flags.
PLANS = MappingProxyType({
    "silver": Plan("silver", 3, 499, 4999),
    "gold": Plan("gold", 9, 999, 9999),
})
GRANDFATHER_LIMIT = 2
STANDARD_TRIAL_DAYS = 14


def utc(value):
    """BSON UTC-naive datetimes are valid; strings/numbers need explicit review."""
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


@dataclass(frozen=True)
class GrandfatherDecision:
    state: Literal["not_activated", "eligible", "ineligible", "review"]
    member_limit: int
    reason: str


def grandfather_eligibility(user, activation_at, *, at, activation_epoch=None):
    """Dry-run only: does not establish a cutoff or persist a lifetime award.

    Existing server-issued awards remain attached to the account, independent
    of family, subscriptions or devices. Invalid awards go to review, not loss.
    """
    current = utc(at)
    if current is None:
        raise ValueError("A server observation datetime is required")
    award = user.get("billing_grandfather_v1")
    if award is not None:
        if (
            isinstance(award, dict)
            and user.get("id")
            and award.get("account_id") == user["id"]
            and award.get("eligible") is True
            and utc(award.get("activation_at")) is not None
            and utc(award["activation_at"]) <= current
            and utc(award.get("awarded_at")) is not None
            and utc(award["activation_at"]) <= utc(award["awarded_at"]) <= current
        ):
            return GrandfatherDecision("eligible", GRANDFATHER_LIMIT, "permanent_account_award")
        return GrandfatherDecision("review", GRANDFATHER_LIMIT, "invalid_or_ambiguous_award")

    if activation_at is None:
        return GrandfatherDecision("not_activated", GRANDFATHER_LIMIT, "legacy_policy_preserved")
    cutoff = utc(activation_at)
    if cutoff is None or cutoff > current:
        raise ValueError("Activation must be an actual server-recorded timestamp, not a proposed future cutoff")
    created = utc(user.get("created_at"))
    if not user.get("id") or created is None or created > current:
        return GrandfatherDecision("review", GRANDFATHER_LIMIT, "registration_requires_review")
    registration_epoch = user.get("billing_registration_epoch")
    if registration_epoch is not None and activation_epoch is not None:
        if (type(registration_epoch) is not int or type(activation_epoch) is not int
                or min(registration_epoch, activation_epoch) < 1):
            return GrandfatherDecision("review", GRANDFATHER_LIMIT, "invalid_registration_epoch")
        before = registration_epoch < activation_epoch
    else:
        before = created < cutoff
    if before:
        return GrandfatherDecision("eligible", GRANDFATHER_LIMIT, "registered_before_activation")
    return GrandfatherDecision("ineligible", 0, "registered_at_or_after_activation")


@dataclass(frozen=True)
class Capacity:
    tier: str
    member_limit: int | None  # None is reserved for still-valid legacy rights.
    requires_review: bool = False

    def status(self, members):
        if type(members) is not int or members < 0:
            raise ValueError("Member count must be a nonnegative integer")
        over = self.member_limit is not None and members > self.member_limit
        return {
            "tier": self.tier,
            "member_limit": self.member_limit,
            "member_count": members,
            "over_capacity": over,
            "can_add_member": self.member_limit is None or members < self.member_limit,
            "requires_review": self.requires_review,
            "action_required": "renew_upgrade_or_reduce" if over else None,
        }


class CapacityExceeded(ValueError):
    def __init__(self, capacity, before, after):
        self.detail = {
            "code": "family_capacity_exceeded", **capacity.status(before),
            "requested_member_count": after,
        }
        super().__init__("This change would exceed your family's permitted size")


def require_permitted_growth(capacity, before, after):
    """Never remove members: decreases/no-ops are allowed even above capacity."""
    capacity.status(before)
    capacity.status(after)
    if after > before and capacity.member_limit is not None and after > capacity.member_limit:
        raise CapacityExceeded(capacity, before, after)
