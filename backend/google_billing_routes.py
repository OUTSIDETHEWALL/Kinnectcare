"""Authenticated Google billing routes; no caller-controlled customer identity."""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

import billing
import google_billing as google


class EmptyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


def router(db, get_current_user):
    routes = APIRouter()
    import tier_billing_routes
    routes.include_router(tier_billing_routes.router(db, get_current_user))

    @routes.post("/billing/google/identity")
    async def get_identity(payload: EmptyBody, current=Depends(get_current_user)):
        fresh = await db.users.find_one({"id": current["id"]})
        if not fresh:
            raise HTTPException(401, "Account unavailable")
        config = google.settings(user=fresh)
        if not google.allowed_account(fresh, config["environment"]):
            raise HTTPException(403, "Sandbox billing is restricted to approved test accounts and families")
        # Renewal/restoration must remain available; only purchase is blocked.
        app_user_id = await google.identity(db, current["id"])
        fgid = fresh.get("family_group_id")
        group_paid = await billing.group_is_paid(db, fgid) if (fgid and not billing.is_paid(fresh)) else None
        paid = await billing.get_member_limit_for_group(db, fresh, group_paid=group_paid) == float("inf")
        purchase_available = google.purchases_enabled(fresh)
        import tier_billing_runtime as tiers
        tier_status = await tiers.status(db, current["id"], refresh_legacy_group=group_paid is None)
        purchase_available = purchase_available or bool(
            tier_status and (tier_status["can_purchase"] or tier_status["can_replace"])
        )
        return {
            "user_id": current["id"], "app_user_id": app_user_id,
            "can_purchase": purchase_available and not paid and tier_status is None,
            "purchases_enabled": purchase_available,
            "billing_environment": config["environment"],
            "products": {"month": config["GOOGLE_MONTHLY_PRODUCT"],
                         "year": config["GOOGLE_ANNUAL_PRODUCT"]},
            **({"silver_gold": tier_status} if tier_status is not None else {}),
        }

    @routes.post("/billing/google/reconcile")
    async def sync(payload: EmptyBody, current=Depends(get_current_user)):
        await google.reconcile(db, current["id"])
        fresh = await db.users.find_one({"id": current["id"]})
        return await billing.build_status_payload(fresh, db)

    @routes.post("/billing/google/webhook")
    async def webhook(request: Request):
        # Bound streamed input even if Content-Length is absent or dishonest.
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > 262144:
                raise HTTPException(413, "Webhook too large")
        return await google.receive_webhook(
            db, bytes(data), request.headers.get("authorization"),
            request.headers.get("x-revenuecat-webhook-signature"),
        )

    return routes
