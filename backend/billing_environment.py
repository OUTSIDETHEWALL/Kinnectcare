"""Explicit, opt-in billing isolation. No database or provider operations."""
import os

from fastapi import HTTPException


def isolated():
    return os.getenv("GOOGLE_BILLING_ISOLATED_SANDBOX_ENABLED") == "true"


def cohort():
    def values(key):
        return {v.strip() for v in os.getenv(key, "").split(",") if v.strip()}
    return values("GOOGLE_BILLING_TEST_USER_IDS"), values("GOOGLE_BILLING_TEST_FAMILY_IDS")


def approved(user):
    users, families = cohort()
    return bool(user and user.get("id") in users and user.get("family_group_id") in families)


def select(user=None):
    default = os.getenv("GOOGLE_BILLING_ENVIRONMENT", "production")
    if default not in ("sandbox", "production"):
        raise HTTPException(503, "Invalid Google billing environment")
    if isolated():
        if default != "production":
            raise HTTPException(503, "Isolated billing requires a production default")
        return "sandbox" if approved(user) else "production"
    return default


def subscription(user, environment=None):
    user = user or {}
    environment = environment or select(user)
    saved = (user.get("google_subscriptions_v1") or {}).get(environment)
    if saved is None:
        saved = user.get("google_subscription") or {}
    return saved if saved.get("environment") == environment else {}


def paths(environment):
    if isolated():
        root = f"google_billing_state_v1.{environment}"
        return {
            "mirror": f"google_subscriptions_v1.{environment}", "lock": root + ".lock",
            "retry": root + ".retry_after", "next": root + ".next_check",
        }
    return {"mirror": "google_subscription", "lock": "google_billing_lock",
            "retry": "google_billing_retry_after", "next": "google_billing_next_check"}


def state(user, environment, key):
    if isolated():
        return (((user or {}).get("google_billing_state_v1") or {}).get(environment) or {}).get(
            {"retry": "retry_after", "next": "next_check", "lock": "lock"}[key])
    return (user or {}).get(paths(environment)[key])


def usable(user, grant):
    environment = grant.get("environment")
    if environment == "production":
        return True
    if environment != "sandbox" or not approved(user):
        return False
    return (not isolated() and "account_id" not in grant and "family_id" not in grant) or (
        grant.get("account_id") == user.get("id")
        and grant.get("family_id") == user.get("family_group_id")
    )


def management_subscription(user):
    """Existing production management never depends on test rollout readiness."""
    production = subscription(user, "production")
    if production.get("has_purchase") or production.get("product_identifier"):
        return production
    sandbox = subscription(user, "sandbox")
    return sandbox if usable(user or {}, sandbox) else {}
