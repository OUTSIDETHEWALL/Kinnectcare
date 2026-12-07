import copy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import billing_expiration as expiry
from tier_billing_grants import ProductRule

AT = datetime(2026, 12, 1, tzinfo=timezone.utc)
RULES = [ProductRule("synthetic:monthly", "silver", "month", "ent_silver")]


def evidence(**changes):
    row = {
        "id": "sub", "product_id": "product", "store": "play_store", "environment": "production",
        "customer_id": "opaque-owner", "original_customer_id": "opaque-owner", "ownership": "purchased",
        "status": "expired", "gives_access": False, "ends_at": AT.timestamp() * 1000,
        "entitlements": {"items": [{"id": "ent_silver"}]},
    }
    row.update(changes)
    return [row], [], {"product": {"app_id": "app", "store_identifier": "synthetic:monthly"}}


def project(previous=None, grants=(), snapshot=None, at=AT):
    return expiry.project(previous, grants, snapshot or evidence(), RULES,
                          account_id="opaque-owner", app_id="app", environment="production", at=at)


def paid():
    return project(grants=[SimpleNamespace(
        subscription_id="sub", tier="silver", provider_status="active",
        verification_mode="paid_period", access_until=AT,
    )])


@pytest.mark.parametrize("elapsed,stage", [(0, "courtesy"), (6.999, "courtesy"), (7, "sos_only"),
                                         (13.999, "sos_only"), (14, "restricted"), (90, "restricted")])
def test_confirmed_paid_expiration_exact_half_open_boundaries(elapsed, stage):
    state = project(paid())
    assert expiry.phase(state, at=AT + timedelta(days=elapsed))["stage"] == stage


def test_repeated_negative_evidence_never_restarts_expiration():
    state = project(paid())
    later = project(state, snapshot=evidence(ends_at=(AT + timedelta(days=5)).timestamp() * 1000),
                    at=AT + timedelta(days=20))
    assert later["episode"] == state["episode"]
    assert expiry.phase(later, at=AT + timedelta(days=20))["stage"] == "restricted"


def test_unpaid_trial_has_no_full_courtesy_and_no_repeat_trial_application_extension():
    trial = project()
    assert expiry.phase(trial, at=AT)["stage"] == "sos_only"
    later = evidence(id="second-trial", ends_at=(AT + timedelta(days=20)).timestamp() * 1000)
    renewed = project(trial, snapshot=later, at=AT + timedelta(days=20))
    assert expiry.phase(renewed, at=AT + timedelta(days=20))["stage"] == "restricted"


@pytest.mark.parametrize("changes", [
    {"status": "active", "gives_access": True}, {"status": "in_grace_period", "gives_access": True},
    {"status": "canceled"}, {"environment": "sandbox"}, {"ownership": "family_shared"},
    {"customer_id": "another-person"}, {"original_customer_id": "another-person"},
    {"ends_at": None}, {"ends_at": (AT + timedelta(days=1)).timestamp() * 1000},
    {"grace_period_ends_at": (AT + timedelta(days=1)).timestamp() * 1000},
])
def test_cancellation_provider_grace_wrong_owner_or_invalid_evidence_cannot_confirm_expiry(changes):
    assert project(paid(), snapshot=evidence(**changes))["episode"] is None


def test_empty_provider_snapshot_does_not_confirm_expiration():
    assert project(paid(), snapshot=([], [], {}))["episode"] is None


def test_missing_provider_cannot_establish_an_unconfirmed_trial_extension():
    trial = SimpleNamespace(
        subscription_id="sub", tier="silver", provider_status="trialing",
        verification_mode="paid_period", access_until=AT,
    )
    state = project(grants=[trial], at=AT - timedelta(days=1))
    state = project(state, snapshot=([], [], {}), at=AT + timedelta(seconds=1))
    assert state["episode"] is None
    assert not expiry.phase(state, at=AT + timedelta(seconds=1))["new_sos"]
    confirmed = project(state, at=AT + timedelta(seconds=2))
    assert expiry.phase(confirmed, at=AT + timedelta(seconds=2))["new_sos"]


@pytest.mark.parametrize("delay", [0, 1, 30])
def test_consumed_trial_window_cannot_reopen_on_empty_or_delayed_verification(delay):
    first = project()
    consumed = first["first_trial_expired_at"]
    later_end = AT + timedelta(days=30)
    second_trial = SimpleNamespace(
        subscription_id="second-trial", tier="silver", provider_status="trialing",
        verification_mode="paid_period", access_until=later_end,
    )
    restored = project(first, grants=[second_trial], at=later_end - timedelta(days=1))
    # Verified provider access is honored, even after an application window was used.
    assert expiry.phase(restored, at=later_end - timedelta(seconds=1))["full_access"]
    for _ in range(3):
        restored = project(restored, snapshot=([], [], {}),
                           at=later_end + timedelta(days=delay))
        assert restored["first_trial_expired_at"] == consumed
        assert not expiry.phase(restored, at=later_end + timedelta(days=delay))["new_sos"]
    expired = project(restored, snapshot=evidence(
        id="second-trial", ends_at=later_end.timestamp() * 1000),
        at=later_end + timedelta(days=delay))
    assert not expiry.phase(expired, at=later_end + timedelta(days=delay))["new_sos"]


def test_verified_renewal_restores_without_replaying_paused_occurrences():
    state = project(paid())
    grant = SimpleNamespace(subscription_id="sub", tier="silver", provider_status="active",
                            verification_mode="paid_period", access_until=AT + timedelta(days=60))
    restored = project(state, grants=[grant], at=AT + timedelta(days=10))
    assert restored["episode"] is None
    assert expiry.instant(restored["resume_at"]) == AT + timedelta(days=10)
    assert restored["restored_episode"] == state["episode"]["id"]
    assert restored["restored_pending_id"] is None


def test_normal_renewal_shortly_after_period_end_does_not_set_confirmed_restored_episode():
    first_grant = SimpleNamespace(
        subscription_id="sub", tier="silver", provider_status="active",
        verification_mode="paid_period", access_until=AT,
    )
    active = project(None, grants=[first_grant], at=AT - timedelta(minutes=5))
    assert active["episode"] is None
    renewed_grant = SimpleNamespace(
        subscription_id="sub", tier="silver", provider_status="active",
        verification_mode="paid_period", access_until=AT + timedelta(days=30),
    )
    renewed = project(active, grants=[renewed_grant], at=AT + timedelta(seconds=40))
    assert renewed["episode"] is None
    assert renewed["restored_episode"] is None
    assert renewed["restored_pending_id"] is not None
    assert expiry.instant(renewed["resume_at"]) == AT + timedelta(seconds=40)


def test_provider_grace_end_defines_actual_expiration_not_original_paid_end():
    state = project(paid(), snapshot=evidence(
        grace_period_ends_at=(AT + timedelta(days=3)).timestamp() * 1000),
        at=AT + timedelta(days=3))
    assert expiry.instant(state["episode"]["expired_at"]) == AT + timedelta(days=3)


def test_unspecified_grace_end_cannot_backdate_or_restart_application_courtesy():
    grace = SimpleNamespace(subscription_id="sub", tier="silver", provider_status="in_grace_period",
                            verification_mode="subscription_grace_lease", access_until=AT + timedelta(days=3))
    evidence_state = project(paid(), grants=[grace], at=AT + timedelta(days=2))
    expired = project(evidence_state, at=AT + timedelta(days=3))
    assert expiry.instant(expired["episode"]["expired_at"]) == AT + timedelta(days=3)
    assert project(expired, at=AT + timedelta(days=8))["episode"] == expired["episode"]


def test_corrupt_or_future_expiration_evidence_requires_review():
    state = project(paid())
    invalid = copy.deepcopy(state)
    invalid["episode"]["sos_until"] = expiry.wire(AT - timedelta(days=1))
    with pytest.raises(HTTPException):
        expiry.phase(invalid, at=AT)
    with pytest.raises(HTTPException):
        expiry.phase(state, at=AT - timedelta(seconds=1))


def test_millisecond_registration_ties_use_serialized_public_activation_order():
    from tier_billing_policy import grandfather_eligibility
    user = {"id": "account", "created_at": AT, "billing_registration_epoch": 1}
    assert grandfather_eligibility(user, AT, at=AT, activation_epoch=2).member_limit == 2
    user["billing_registration_epoch"] = 3
    assert grandfather_eligibility(user, AT, at=AT, activation_epoch=2).member_limit == 0


def test_unconfirmed_provider_result_does_not_shorten_paid_dates_or_extend_them_forever():
    grant = SimpleNamespace(subscription_id="sub", tier="silver", provider_status="active",
                            verification_mode="paid_period", access_until=AT + timedelta(days=1))
    known = project(grants=[grant])
    unknown = project(known, snapshot=([], [], {}), at=AT)
    assert unknown["episode"] is None
    assert expiry.phase(unknown, at=AT)["full_access"] is True
    pending = expiry.phase(unknown, at=AT + timedelta(days=2))
    assert not pending["full_access"] and pending["new_sos"]
    assert not expiry.phase(unknown, at=AT + timedelta(days=15))["new_sos"]


def test_real_revenuecat_v2_expired_payload_with_empty_entitlements_establishes_courtesy_episode():
    # Live RevenueCat API v2 returns entitlements.items == [] once expired.
    rc_v2_expired = evidence(
        auto_renewal_status="will_not_renew",
        current_period_ends_at=AT.timestamp() * 1000,
        entitlements={"items": []},
    )
    state = project(paid(), snapshot=rc_v2_expired, at=AT + timedelta(minutes=5))
    ep = state["episode"]
    assert ep is not None
    assert ep["subscription_id"] == "sub"
    assert ep["tier"] == "silver"
    assert ep["paid_courtesy"] is True
    assert expiry.instant(ep["courtesy_until"]) == AT + timedelta(days=7)
    assert expiry.instant(ep["sos_until"]) == AT + timedelta(days=14)
    assert expiry.phase(state, at=AT + timedelta(days=6))["stage"] == "courtesy"
    assert expiry.phase(state, at=AT + timedelta(days=10))["stage"] == "sos_only"
    assert expiry.phase(state, at=AT + timedelta(days=15))["stage"] == "restricted"


@pytest.mark.parametrize("changes", [
    {"entitlements": {"items": [{"id": "ent_wrong"}]}},
    {"entitlements": {"items": ["not-a-dict"]}},
    {"entitlements": {"items": "not-a-list"}},
    {"status": "active", "gives_access": True, "entitlements": {"items": []}},
    {"status": "canceled", "entitlements": {"items": []}},
    {"environment": "sandbox", "entitlements": {"items": []}},
    {"ownership": "family_shared", "entitlements": {"items": []}},
    {"customer_id": "another-person", "entitlements": {"items": []}},
    {"original_customer_id": "another-person", "entitlements": {"items": []}},
    {"ends_at": (AT + timedelta(days=1)).timestamp() * 1000, "entitlements": {"items": []}},
    {"grace_period_ends_at": (AT + timedelta(days=1)).timestamp() * 1000, "entitlements": {"items": []}},
])
def test_empty_or_mismatched_entitlements_still_enforce_all_expiration_security_checks(changes):
    assert project(paid(), snapshot=evidence(**changes))["episode"] is None


def test_wrong_product_or_app_with_empty_entitlements_cannot_create_episode():
    subs, ents, products = evidence(entitlements={"items": []})
    wrong_app = (subs, ents, {"product": {"app_id": "wrong-app", "store_identifier": "synthetic:monthly"}})
    wrong_product = (subs, ents, {"product": {"app_id": "app", "store_identifier": "unreviewed:monthly"}})
    assert project(paid(), snapshot=wrong_app)["episode"] is None
    assert project(paid(), snapshot=wrong_product)["episode"] is None


def test_active_tier_grants_still_require_linked_entitlement_and_never_grant_on_expired():
    from tier_billing_grants import project_google_tiers
    purchaser = {"id": "u1", "family_group_id": "f1", "google_billing_id": "opaque-owner"}
    # Active subscription missing entitlement link still yields zero grants.
    active_empty_ent = evidence(
        status="active", gives_access=True,
        ends_at=(AT + timedelta(days=30)).timestamp() * 1000,
        entitlements={"items": []},
    )
    assert project_google_tiers(
        purchaser, active_empty_ent[0],
        [{"entitlement_id": "ent_silver", "expires_at": (AT + timedelta(days=30)).timestamp() * 1000}],
        active_empty_ent[2], RULES, app_id="app", environment="production", at=AT,
    ) == ()
    # Expired subscription with empty entitlements never yields paid grants.
    expired_empty_ent = evidence(entitlements={"items": []})
    assert project_google_tiers(
        purchaser, expired_empty_ent[0], [], expired_empty_ent[2], RULES,
        app_id="app", environment="production", at=AT,
    ) == ()
