"""Synthetic final-spec policy tests; no provider or database connections."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from tier_billing_policy import (
    PLANS, Capacity, CapacityExceeded, grandfather_eligibility, require_permitted_growth,
)
from tier_billing_grants import (
    InvalidBillingEvidence, ProductRule, family_capacity, project_google_tiers,
)

AT = datetime(2030, 1, 10, tzinfo=timezone.utc)
CUTOFF = AT - timedelta(days=1)  # synthetic only, never an activation setting


def user(**changes):
    return {
        "id": "buyer", "family_group_id": "family", "google_billing_id": "opaque",
        "created_at": CUTOFF - timedelta(days=1), **changes,
    }


@pytest.mark.parametrize("tier,limit,monthly,annual,savings", [
    ("silver", 3, 499, 4999, 989), ("gold", 9, 999, 9999, 1989),
])
def test_locked_commercial_policy(tier, limit, monthly, annual, savings):
    plan = PLANS[tier]
    assert (plan.member_limit, plan.monthly_cents, plan.annual_cents) == (limit, monthly, annual)
    assert plan.annual_savings_cents == savings
    assert not hasattr(plan, "features")  # No tier-specific safety feature gate.
    with pytest.raises(TypeError):
        PLANS[tier] = plan


def test_exactly_two_paid_tiers():
    assert set(PLANS) == {"silver", "gold"}


@pytest.mark.parametrize("offset,state,limit", [
    (-1, "eligible", 2), (0, "ineligible", 0), (1, "ineligible", 0),
])
def test_actual_activation_boundary(offset, state, limit):
    result = grandfather_eligibility(
        user(created_at=CUTOFF + timedelta(microseconds=offset)), CUTOFF, at=AT,
    )
    assert (result.state, result.member_limit) == (state, limit)


def test_bson_naive_utc_registration_is_valid():
    result = grandfather_eligibility(
        user(created_at=(CUTOFF - timedelta(seconds=1)).replace(tzinfo=None)), CUTOFF, at=AT,
    )
    assert result.state == "eligible"


@pytest.mark.parametrize("date", [None, "", "2030-01-01", 0, False, AT + timedelta(days=1)])
def test_ambiguous_registration_keeps_existing_allowance_for_review(date):
    result = grandfather_eligibility(user(created_at=date), CUTOFF, at=AT)
    assert result.state == "review" and result.member_limit == 2


def test_pre_activation_does_not_award_or_strip_free_access():
    account = user(created_at=AT)
    result = grandfather_eligibility(account, None, at=AT)
    assert (result.state, result.member_limit) == ("not_activated", 2)
    assert "billing_grandfather_v1" not in account
    capacity = family_capacity("family", {}, [], result, at=AT, environment="production")
    assert capacity.tier == "legacy_free"  # Not a permanent award before activation.


@pytest.mark.parametrize("cutoff", [AT + timedelta(seconds=1), "today", False])
def test_cannot_use_proposed_future_or_arbitrary_cutoff(cutoff):
    with pytest.raises(ValueError):
        grandfather_eligibility(user(), cutoff, at=AT)


def test_permanent_award_survives_subscription_family_and_cutoff_changes():
    account = user(
        created_at=None, family_group_id="new-family", subscription={"status": "canceled"},
        billing_grandfather_v1={
            "account_id": "buyer", "eligible": True, "activation_at": CUTOFF,
            "awarded_at": AT - timedelta(hours=1),
        },
    )
    result = grandfather_eligibility(account, AT + timedelta(days=1), at=AT)
    assert (result.state, result.member_limit) == ("eligible", 2)


@pytest.mark.parametrize("change", [
    {"account_id": "someone-else"}, {"eligible": False}, {"eligible": "true"},
    {"activation_at": None}, {"awarded_at": AT + timedelta(days=1)},
    {"awarded_at": CUTOFF - timedelta(seconds=1)},
])
def test_invalid_awards_require_review_instead_of_silent_loss(change):
    award = {"account_id": "buyer", "eligible": True, "activation_at": CUTOFF,
             "awarded_at": AT, **change}
    result = grandfather_eligibility(user(billing_grandfather_v1=award), CUTOFF, at=AT)
    assert (result.state, result.member_limit) == ("review", 2)


@pytest.mark.parametrize("limit", [0, 2, 3, 9])
def test_expiration_and_over_capacity_never_removes_members(limit):
    capacity = Capacity("test", limit)
    assert capacity.status(limit + 2)["over_capacity"]
    assert capacity.status(limit + 2)["action_required"] == "renew_upgrade_or_reduce"
    require_permitted_growth(capacity, limit + 2, limit + 1)
    require_permitted_growth(capacity, limit + 2, limit + 2)
    with pytest.raises(CapacityExceeded):
        require_permitted_growth(capacity, limit + 2, limit + 3)
    with pytest.raises(CapacityExceeded):
        require_permitted_growth(capacity, limit, limit + 1)


@pytest.mark.parametrize("count", [-1, True, 1.5])
def test_invalid_member_counts_rejected(count):
    with pytest.raises(ValueError):
        Capacity("silver", 3).status(count)


def evidence(tier="silver", period="month"):
    identifier = f"synthetic_{tier}:{period}"
    rule = ProductRule(identifier, tier, period, f"ent_{tier}")
    end = (AT + timedelta(days=30)).timestamp() * 1000
    sub = {
        "id": "sub", "customer_id": "opaque", "original_customer_id": "opaque",
        "ownership": "purchased", "store": "play_store", "environment": "production",
        "product_id": "product", "gives_access": True, "status": "active",
        "ends_at": end, "entitlements": {"items": [{"id": rule.entitlement_id}]},
        "auto_renewal_status": "will_renew",
    }
    entitlements = [{"entitlement_id": rule.entitlement_id, "expires_at": end}]
    products = {"product": {"store_identifier": identifier, "app_id": "app"}}
    return [sub], entitlements, products, [rule]


def project(data=None, **options):
    return project_google_tiers(
        user(), *(data or evidence()), app_id="app", environment="production", at=AT, **options,
    )


@pytest.mark.parametrize("tier", ["silver", "gold"])
@pytest.mark.parametrize("period", ["month", "year"])
def test_four_verified_purchase_option_projections(tier, period):
    grant, = project(evidence(tier, period))
    assert (grant.tier, grant.period, grant.account_id, grant.family_id) == (tier, period, "buyer", "family")


@pytest.mark.parametrize("cancel", ["will_renew", "will_not_renew"])
def test_canceling_renewal_preserves_access_to_paid_end(cancel):
    data = evidence()
    data[0][0]["auto_renewal_status"] = cancel
    grant, = project(data)
    assert grant.access_until > AT
    assert grant.cancel_at_period_end == (cancel == "will_not_renew")


@pytest.mark.parametrize("field,value", [
    ("customer_id", "other"), ("original_customer_id", "other"),
    ("ownership", "family_shared"),
])
def test_original_purchase_ownership_is_required(field, value):
    data = evidence()
    data[0][0][field] = value
    with pytest.raises(InvalidBillingEvidence):
        project(data)


@pytest.mark.parametrize("field,value", [
    ("environment", "sandbox"), ("store", "app_store"), ("gives_access", False),
    ("gives_access", "true"), ("ends_at", AT.timestamp() * 1000),
])
def test_invalid_or_expired_subscriptions_never_grant(field, value):
    data = evidence()
    data[0][0][field] = value
    assert project(data) == ()


def test_wrong_app_or_unknown_product_cannot_grant():
    for field, value in [("app_id", "other-app"), ("store_identifier", "unknown")]:
        data = evidence()
        data[2]["product"][field] = value
        assert project(data) == ()


@pytest.mark.parametrize("expiry", [None, "invalid", float("nan"), True])
def test_malformed_bounded_expiry_never_grants(expiry):
    data = evidence()
    data[0][0]["ends_at"] = expiry
    with pytest.raises(InvalidBillingEvidence):
        project(data)


def test_unrelated_entitlement_cannot_extend_subscription():
    data = evidence()
    data[1][0]["expires_at"] = (AT + timedelta(days=500)).timestamp() * 1000
    data[1].append({"entitlement_id": "different", "expires_at": (AT + timedelta(days=999)).timestamp() * 1000})
    grant, = project(data)
    assert grant.access_until == AT + timedelta(days=30)


def test_missing_subscription_link_cannot_borrow_an_entitlement():
    data = evidence()
    data[0][0]["entitlements"] = {"items": [{"id": "different"}]}
    assert project(data) == ()


def test_duplicate_delivery_projection_is_idempotent_and_conflicts_fail_closed():
    data = evidence()
    data[0].append(dict(data[0][0]))
    assert len(project(data)) == 1
    data[0][1]["ends_at"] += 1000
    data[1][0]["expires_at"] += 1000
    with pytest.raises(InvalidBillingEvidence):
        project(data)


def test_duplicate_server_product_mappings_are_rejected():
    data = evidence()
    data[3].append(data[3][0])
    with pytest.raises(InvalidBillingEvidence):
        project(data)


@pytest.mark.parametrize("tier,limit", [("silver", 3), ("gold", 9)])
def test_only_current_authorized_family_sponsors_grant_capacity(tier, limit):
    grant, = project(evidence(tier))
    baseline = grandfather_eligibility(user(), CUTOFF, at=AT)
    def capacity(sponsors, grants=(grant,), at=AT, environment="production"):
        return family_capacity("family", sponsors, grants, baseline, at=at, environment=environment)
    assert capacity({"buyer": user()}).member_limit == limit
    assert capacity({}).member_limit == 2
    assert capacity({"buyer": user(family_group_id="different")}).member_limit == 2
    assert capacity({"buyer": user(google_billing_id="replaced")}).member_limit == 2
    assert capacity({"buyer": user()}, environment="sandbox").member_limit == 2
    assert capacity({"buyer": user()}, at=AT + timedelta(days=31)).member_limit == 2
    assert capacity({"buyer": user()}, grants=(replace(grant, checked_at=AT + timedelta(seconds=1)),)).member_limit == 2


def test_higher_valid_tier_wins_without_stacking_capacity():
    silver, = project(evidence("silver"))
    gold, = project(evidence("gold"))
    baseline = grandfather_eligibility(user(), CUTOFF, at=AT)
    capacity = family_capacity("family", {"buyer": user()}, [silver, gold], baseline,
                               at=AT, environment="production")
    assert capacity.member_limit == 9


def test_paid_expiration_restores_account_grandfather_allowance():
    grant, = project(evidence("gold"))
    baseline = grandfather_eligibility(user(), CUTOFF, at=AT)
    capacity = family_capacity("family", {"buyer": user()}, [grant], baseline,
                               at=AT + timedelta(days=31), environment="production")
    assert capacity.member_limit == 2
