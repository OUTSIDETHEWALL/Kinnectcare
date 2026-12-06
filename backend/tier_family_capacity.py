"""Transaction-only candidate capacity enforcement; no provider calls.

The opt-in runtime uses population/require_growth inside existing member and
join transactions. Its resolver reads freshly authorized family grants without
provider I/O. The standalone candidate create_dependent remains a test seam;
production routes retain their established family_write_fence entry point.
"""
import copy

from fastapi import HTTPException

import family_write_fence as fw
from tier_billing_policy import Capacity, CapacityExceeded, require_permitted_growth


def _transaction(tx, family_id):
    if not isinstance(tx, fw.SessionDatabase) or family_id not in tx.families:
        raise RuntimeError("Capacity requires the existing transaction and acquired family fence")


async def population(tx, family_id):
    """Count accounts AND dependent people, including a missing owner self row.

    A linked account/self profile is one person, not two. Userless profiles are
    individual dependents. No user or history record is created or repaired here.
    """
    from billing_read_snapshot import Snapshot
    if not isinstance(tx, Snapshot) or family_id not in tx.read_families:
        _transaction(tx, family_id)
    people = set()
    async for user in tx.users.find({"family_group_id": family_id}, {"id": 1}):
        if not user.get("id"):
            raise HTTPException(409, "Family membership needs review before adding someone.")
        people.add(("user", user["id"]))
    async for member in tx.members.find({"family_group_id": family_id}, {"id": 1, "user_id": 1}):
        if member.get("user_id"):
            people.add(("user", member["user_id"]))
        elif member.get("id"):
            people.add(("dependent", member["id"]))
        else:
            raise HTTPException(409, "Family membership needs review before adding someone.")
    return people


async def require_growth(tx, family_id, resolve_capacity, before, after):
    _transaction(tx, family_id)
    # Resolver contract: transaction-local database work only, never SDK/REST.
    capacity = await resolve_capacity(tx, family_id)
    if not isinstance(capacity, Capacity):
        raise RuntimeError("The server capacity resolver must return a Capacity")
    try:
        require_permitted_growth(capacity, before, after)
    except CapacityExceeded as error:
        raise HTTPException(402, detail=error.detail) from error


async def create_dependent(db, document, actor_id, resolve_capacity):
    """Fresh owner authorization, count and insertion share one family fence."""
    row = copy.deepcopy(document)
    family_id, member_id = row.get("family_group_id"), row.get("id")
    if (
        not family_id or not member_id or row.get("user_id")
        or row.get("owner_id") != actor_id
    ):
        raise HTTPException(409, "A current owner and dependent identity are required.")

    async def action(tx):
        await fw.actor_in_family(tx, actor_id, family_id, owner=True)
        existing = await tx.members.find_one({"id": member_id})
        if existing:
            # Retry only this exact identity, never overwrite somebody else's row.
            if (existing.get("family_group_id") == family_id
                    and existing.get("owner_id") == actor_id
                    and not existing.get("user_id")):
                return member_id
            raise HTTPException(409, "That member identity is already in use.")
        people = await population(tx, family_id)
        await require_growth(tx, family_id, resolve_capacity, len(people), len(people) + 1)
        await tx.members.insert_one(copy.deepcopy(row))
        return member_id

    return await fw.run(db, [family_id], action)
