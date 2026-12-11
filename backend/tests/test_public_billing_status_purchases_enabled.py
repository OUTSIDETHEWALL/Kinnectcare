"""Regression tests for public Silver/Gold purchases_enabled in /api/billing/status.

Verifies that billing.build_status_payload aligns payload["google_billing"]["purchases_enabled"]
with public Silver/Gold eligibility (matching /billing/google/identity), while keeping
disabled/ineligible accounts blocked and preserving grandfathered limits and legacy Stripe state.
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import billing  # noqa: E402
import tier_billing_runtime as tiers  # noqa: E402


class _FakeCollection:
    def __init__(self, docs=None):
        self._docs = list(docs or [])

    async def find_one(self, query=None, projection=None):
        return self._docs[0] if self._docs else None

    async def count_documents(self, query=None):
        return len(self._docs)


class _FakeDB:
    def __init__(self, *, member_count=2, user_doc=None):
        self.users = _FakeCollection([user_doc] if user_doc else [])
        self.members = _FakeCollection([{"id": f"m{i}"} for i in range(member_count)])
        self.family_groups = _FakeCollection([])


def _base_user(*, stripe_active=False):
    sub = {
        "plan": "family_plan" if stripe_active else "free",
        "status": "active" if stripe_active else "canceled",
        "stripe_customer_id": "cus_test_123",
        "stripe_subscription_id": "sub_test_123",
        "cancel_at_period_end": False,
        "current_period_end": datetime.now(timezone.utc) + (
            timedelta(days=15) if stripe_active else timedelta(minutes=-20)
        ),
        "interval": "month",
    }
    return {
        "id": "prod-user-1",
        "email": "owner@example.com",
        "family_group_id": "fam-1",
        "family_group_role": "owner",
        "subscription": sub,
        "billing_grandfather_v1": {
            "account_id": "prod-user-1",
            "eligible": True,
        },
    }


def _tier_status(*, can_purchase=False, can_replace=False, financial_state="grandfathered"):
    return {
        "available": True,
        "tier": "grandfathered",
        "member_limit": 2,
        "member_count": 2,
        "over_capacity": False,
        "requires_review": False,
        "financial_state": financial_state,
        "legacy_migration_review": False,
        "is_sponsor": True,
        "sponsor_revision": 0,
        "can_purchase": can_purchase,
        "can_replace": can_replace,
        "replacement_source": None,
        "offering_id": "silver_gold_v1",
        "products": [],
        "paid_through": None,
        "verification_valid_until": None,
        "current_period_end": None,
        "cancel_at_period_end": False,
        "interval": None,
        "owns_subscription": False,
        "application_grace_enabled": True,
        "safety_restrictions_enabled": True,
        "protected_access": ["account_management", "billing_recovery", "existing_records", "active_sos"],
    }


async def _run_build_status(user_doc, tier_payload, *, controls_purchases_enabled=False, group_paid=False):
    db = _FakeDB(member_count=2, user_doc=user_doc)
    controls_value = {
        "purchases_enabled": controls_purchases_enabled,
        "reconciliation_enabled": True,
        "emergency_access_disabled": False,
    }
    with patch.object(billing.google_billing, "controls", return_value=controls_value), \
         patch.object(billing.google_billing, "owns_purchase", return_value=False), \
         patch.object(billing.google_billing.environments, "management_subscription", return_value={}), \
         patch.object(billing, "group_is_paid", new=AsyncMock(return_value=group_paid)), \
         patch.object(tiers, "status", new=AsyncMock(return_value=tier_payload)):
        return await billing.build_status_payload(user_doc, db, include_portal_url=False)


@pytest.mark.asyncio
async def test_public_grandfathered_user_can_purchase_sets_google_purchases_enabled():
    user = _base_user(stripe_active=False)
    payload = await _run_build_status(user, _tier_status(can_purchase=True, can_replace=False))

    assert payload["google_billing"]["purchases_enabled"] is True
    assert payload["silver_gold"]["can_purchase"] is True
    # Grandfathered 2-member protection remains intact
    assert payload["member_limit"] == 2
    assert payload["member_count"] == 2
    assert payload["members_remaining"] == 0


@pytest.mark.asyncio
async def test_public_user_with_can_replace_sets_google_purchases_enabled():
    user = _base_user(stripe_active=False)
    payload = await _run_build_status(user, _tier_status(can_purchase=False, can_replace=True))

    assert payload["google_billing"]["purchases_enabled"] is True
    assert payload["silver_gold"]["can_replace"] is True


@pytest.mark.asyncio
async def test_ineligible_or_disabled_public_user_remains_blocked():
    user = _base_user(stripe_active=False)
    payload = await _run_build_status(user, _tier_status(can_purchase=False, can_replace=False))

    assert payload["google_billing"]["purchases_enabled"] is False
    assert payload["silver_gold"]["can_purchase"] is False


@pytest.mark.asyncio
async def test_active_legacy_stripe_subscriber_remains_blocked_and_stripe_intact():
    user = _base_user(stripe_active=True)
    payload = await _run_build_status(
        user,
        _tier_status(can_purchase=False, can_replace=False, financial_state="legacy_paid"),
        group_paid=True,
    )

    assert payload["google_billing"]["purchases_enabled"] is False
    assert payload["billing_provider"] == "stripe"
    assert payload["is_billing_owner"] is True
    assert payload["plan"] == "family_plan"


@pytest.mark.asyncio
async def test_no_tier_policy_keeps_non_test_user_blocked():
    user = _base_user(stripe_active=False)
    payload = await _run_build_status(user, None)

    assert payload["google_billing"]["purchases_enabled"] is False
    assert "silver_gold" not in payload
