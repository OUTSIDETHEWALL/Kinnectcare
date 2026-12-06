"""Authenticated tier endpoints; inactive until separately approved rollout."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

import family_write_fence as fw
import tier_billing_repository as repository
import tier_billing_runtime as tiers


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Handoff(Empty):
    target_id: str = Field(min_length=1, max_length=128)
    revision: int = Field(ge=0, strict=True)
    confirmed: bool


def router(db, get_current_user):
    routes = APIRouter()

    async def require_policy(account_id):
        status = await tiers.status(db, account_id)
        if status is None:
            raise HTTPException(404, "Tier billing is not active for this family.")
        return status

    @routes.get("/billing/tiers/status")
    async def status(current=Depends(get_current_user)):
        return await require_policy(current["id"])

    @routes.get("/billing/tiers/access")
    async def access(current=Depends(get_current_user)):
        # Dashboard notice only: no provider I/O or mutation/startup gate.
        import billing_expiration
        fresh = await db.users.find_one({"id": current["id"]})
        if not fresh or not fresh.get("family_group_id"):
            raise HTTPException(401, "Account unavailable")
        result = await billing_expiration.family_access(db, fresh["family_group_id"])
        return {**result, "account_id": fresh["id"]}

    @routes.get("/billing/tiers/notices")
    async def notices(current=Depends(get_current_user)):
        fresh = await db.users.find_one({"id": current["id"]})
        if not fresh:
            raise HTTPException(401, "Account unavailable")
        return await db.billing_access_notices.find(
            {"user_id": fresh["id"], "family_id": fresh.get("family_group_id")},
            {"_id": 0, "text": 1, "stage": 1, "access": 1, "created_at": 1},
        ).sort("created_at", -1).limit(50).to_list(50)

    @routes.post("/billing/tiers/reconcile")
    async def reconcile(payload: Empty, current=Depends(get_current_user)):
        state = await require_policy(current["id"])
        # Beneficiaries may read family status, never restore or rebind someone
        # else's purchaser identity through this endpoint.
        if not state["is_sponsor"]:
            raise HTTPException(403, "Only the designated subscriber can reconcile this purchase.")
        import google_billing
        await google_billing.reconcile(db, current["id"])
        return await tiers.status(db, current["id"], persist=True)

    @routes.post("/billing/tiers/grandfather")
    async def grandfather(payload: Empty, current=Depends(get_current_user)):
        await require_policy(current["id"])
        return await tiers.status(db, current["id"], persist=True)

    @routes.post("/billing/tiers/sponsorship")
    async def handoff(payload: Handoff, current=Depends(get_current_user)):
        await require_policy(current["id"])
        if payload.confirmed is not True:
            raise HTTPException(400, "Explicitly confirm the subscription sponsorship change.")
        fresh = await db.users.find_one({"id": current["id"]})
        gid = (fresh or {}).get("family_group_id")
        async def action(tx):
            if await tiers.policy(tx, gid) is None:
                raise HTTPException(409, "Billing policy changed.")
            proposal = await repository.request_handoff(
                tx, gid, current["id"], payload.target_id,
                revision=payload.revision, at=tiers.now(),
            )
            return {"id": proposal["id"], "expires_at": proposal["expires_at"],
                    "completed": False}
        return await fw.run(db, [gid], action)

    @routes.post("/billing/tiers/sponsorship/{proposal_id}/confirm")
    async def confirm(proposal_id: str, payload: Empty, current=Depends(get_current_user)):
        await require_policy(current["id"])
        fresh = await db.users.find_one({"id": current["id"]})
        gid = (fresh or {}).get("family_group_id")
        async def action(tx):
            if await tiers.policy(tx, gid) is None:
                raise HTTPException(409, "Billing policy changed.")
            return await repository.approve_handoff(
                tx, gid, current["id"], proposal_id, at=tiers.now(),
            )
        return await fw.run(db, [gid], action)
    return routes
