"""Kinnship Family Group module.

A Family Group lets multiple Kinnship user accounts share the same set of
members, reminders, alerts, and check-ins. Every user belongs to exactly one
family group at a time. The user who created the group is its owner; only the
owner can regenerate the invite code, rename the group, or remove other members
from the group.

Schema (db.family_groups):
    {
        id: str (uuid),
        name: str,
        owner_user_id: str,
        invite_code: str (e.g. "KINN-A3B7Q9", unique),
        created_at: datetime,
    }

User document gets two fields:
    family_group_id: str
    family_group_role: "owner" | "member"

All data collections (members, reminders, alerts, checkins, medication_logs)
get a `family_group_id` field for fast group-scoped queries.

Schema (db.family_invites) — per-recipient invites sent by email.  Distinct
from `family_groups.invite_code` (which is the group's shareable wall code).
A per-invite token is single-use, expires after 7 days, and can be revoked
without affecting other pending invites.

    {
        id: str (uuid),
        token: str (e.g. "INV-X3K9P2", unique),
        family_group_id: str,
        invited_by_user_id: str,
        inviter_name: str,         # cached for display in the email
        invitee_name: str,
        invitee_email: str,        # lower-cased
        status: "pending"|"accepted"|"expired"|"revoked",
        created_at: datetime,
        expires_at: datetime,      # created_at + 7 days
        accepted_by_user_id: Optional[str],
        accepted_at: Optional[datetime],
    }
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, List, Optional, Tuple

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, EmailStr
from pymongo.errors import DuplicateKeyError

import invitation_presentation
import sos_history as sh
import family_write_fence as fw

logger = logging.getLogger(__name__)

INVITE_CODE_PREFIX = "KINN"
PER_INVITE_PREFIX = "INV"
# Avoid visually ambiguous chars (0/O, 1/I/L)
INVITE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
INVITE_LEN = 6
INVITE_TTL_DAYS = 7

DATA_COLLECTIONS = (
    "members",
    "reminders",
    "alerts",
    "checkins",
    "medication_logs",
)


# ---------- Models ----------
class FamilyGroupRename(BaseModel):
    name: str


class FamilyGroupJoin(BaseModel):
    invite_code: str


class FamilyGroupMemberRemove(BaseModel):
    user_id: str


class FamilyInviteCreate(BaseModel):
    name: str
    email: EmailStr
    # Build #59 — optional metadata so the invite email can be
    # personalized ("Charles has invited you as a family member")
    # and so the accepted-invite flow can auto-fill the joiner's
    # role / relationship instead of asking again on their end.
    relationship: Optional[str] = None  # e.g. "Mom", "Dad", "Aunt", "Spouse"
    role: Optional[str] = None          # "senior" | "family" | None


# ---------- Helpers ----------
def generate_invite_code() -> str:
    code = "".join(secrets.choice(INVITE_ALPHABET) for _ in range(INVITE_LEN))
    return f"{INVITE_CODE_PREFIX}-{code}"


def normalize_invite_code(code: str) -> str:
    if not code:
        return ""
    return code.strip().upper().replace(" ", "")


async def _generate_unique_invite_code(db) -> str:
    for _ in range(8):
        c = generate_invite_code()
        if not await db.family_groups.find_one({"invite_code": c}):
            return c
    # Extreme fallback
    return f"{INVITE_CODE_PREFIX}-{uuid.uuid4().hex[:8].upper()}"


def generate_invite_token() -> str:
    code = secrets.token_hex(32).upper()
    return f"{PER_INVITE_PREFIX}-{code}"


async def _generate_unique_invite_token(db) -> str:
    for _ in range(8):
        c = generate_invite_token()
        if not await db.family_invites.find_one({"token": c}):
            return c
    return f"{PER_INVITE_PREFIX}-{uuid.uuid4().hex[:8].upper()}"


async def resolve_invite_code(
    db, code: str
) -> Tuple[Optional[dict], Optional[dict]]:
    """Resolve any invite code (family-wide OR per-recipient token).

    Returns (group, invite) where exactly one path is taken:
      • per-invite token (`INV-XXXXXX`) → returns (group, invite_doc)
      • family-wide code (`KINN-XXXXXX`) → returns (group, None)
      • unknown / expired / revoked / accepted → returns (None, None)

    Expired pending invites are auto-transitioned to `expired` on read so
    they never come back from the dead even if expires_at is later bumped.
    """
    code = normalize_invite_code(code)
    if not code:
        return None, None

    if code.startswith(PER_INVITE_PREFIX + "-"):
        invite = await db.family_invites.find_one({"token": code}, {"_id": 0})
        if not invite or invite.get("status") != "pending":
            return None, None
        # Expiry check — Motor returns datetimes from MongoDB as TZ-naive
        # (BSON has no timezone), so coerce to UTC-aware before comparing.
        exp = invite.get("expires_at")
        if isinstance(exp, datetime):
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > exp:
                try:
                    await db.family_invites.update_one(
                        {"id": invite["id"]}, {"$set": {"status": "expired"}}
                    )
                except Exception:
                    pass
                return None, None
        group = await db.family_groups.find_one(
            {"id": invite["family_group_id"]}, {"_id": 0}
        )
        if not group:
            return None, None
        return group, invite

    # Fall back to family-wide code lookup.
    group = await get_group_by_code(db, code)
    return group, None


async def accept_invite(db, invite_id: str, accepted_by_user_id: str) -> dict:
    """Mark a pending invite as accepted and verify the transition."""
    result = await db.family_invites.update_one(
        {"id": invite_id, "status": "pending"},
        {"$set": {
            "status": "accepted",
            "accepted_by_user_id": accepted_by_user_id,
            "accepted_at": datetime.now(timezone.utc),
        }},
    )
    if result.modified_count == 1:
        accepted = await db.family_invites.find_one({"id": invite_id}, {"_id": 0})
        logger.info(
            "[invite-accept] invite_marked_accepted invite=%s user=%s",
            invite_id[:8],
            accepted_by_user_id[:8],
        )
        return accepted or {}

    accepted = await db.family_invites.find_one({"id": invite_id}, {"_id": 0})
    if (
        accepted
        and accepted.get("status") == "accepted"
        and accepted.get("accepted_by_user_id") == accepted_by_user_id
    ):
        logger.info(
            "[invite-accept] invite_already_accepted invite=%s user=%s",
            invite_id[:8],
            accepted_by_user_id[:8],
        )
        return accepted
    raise RuntimeError("Invite acceptance transition did not modify the pending invite")


async def ensure_self_member_row(
    db,
    user: dict,
    group_id: str,
    invite_doc: Optional[dict] = None,
    *,
    caller: str = "unknown",
) -> dict:
    """Build #59 hotfix — guarantee a self-member row exists for ``user``
    in ``group_id``.  Idempotent, safe to call multiple times.

    Root cause this closes:
      The invitation acceptance path (both ``POST /family-group/join``
      for existing users and the ``verify-otp`` signup path for new
      users) previously assumed a ``members`` row already existed for
      the joiner — either because they'd used Kinnship in a solo group
      before joining (Path A), or because the caregiver had pre-created
      a placeholder members row for them via the old
      "Add Family Member" form which was later name-matched and bound
      to their ``user_id`` (Path B).  Build #59 rewired
      ``add-member.tsx`` to ONLY send an invitation without any
      pre-created row, so Path B's auto-bind heuristic now always
      finds zero candidates.  Result: after accepting an invite, the
      joiner had no member row anywhere and was invisible on both
      dashboards even though ``users.family_group_id`` was set
      correctly and ``family_invites.status`` was ``accepted``.

    Behaviour:
      1. If a row already exists in ``group_id`` with
         ``user_id == user.id``, do nothing and return it — the row
         may have been created by a name-match auto-bind on signup or
         by an earlier call to this helper, and we must never
         clobber caregiver-filled fields like age / phone.
      2. Otherwise atomically create a minimal row keyed to the joiner with
         schema-compatible sentinels for demographic fields
         (age=0, phone="", gender="") that the joiner can fill in
         later via the Me tab.  Pull ``role`` and ``relationship``
         from the invite when available so the caregiver's intent
         (e.g. "Mom" / "senior") is preserved end-to-end. New rows start
         location-disabled at generation zero; only a current explicit
         preference operation may enable them.

    Returns the members document (either pre-existing or freshly
    inserted).  The response is a plain ``dict`` (no ``_id``) matching
    the shape the ``/members`` endpoint returns to clients.

    Args:
      caller: short label identifying the call site, e.g. "login_heal",
              "signup_invite", "join".  Included in the INFO log that is
              emitted only when a row is actually created — never on the
              no-op path — so we can track whether missing rows are a
              one-time historical issue or something that recurs.
    """
    if not user or not group_id:
        return {}
    uid = user.get("id")
    if not uid:
        return {}

    # Idempotency: return the existing row unchanged.
    existing = await db.members.find_one(
        {"family_group_id": group_id, "user_id": uid},
        {"_id": 0},
    )
    if existing:
        logger.debug(
            f"[member-row] no-op (row exists) — "
            f"user={uid[:8]} group={group_id[:8]} caller={caller}"
        )
        return existing

    role = None
    relationship = None
    if invite_doc:
        role = (invite_doc.get("role") or "").strip().lower() or None
        if role not in ("senior", "family"):
            role = None
        relationship = (invite_doc.get("relationship") or "").strip() or None
    if not role:
        # Sensible default when the invite didn't specify — most
        # invitees are adult family members / caregivers, not seniors.
        role = "family"

    display_name = (user.get("full_name") or "").strip() or "Family member"

    doc = {
        "id": str(uuid.uuid4()),
        "user_id": uid,
        "owner_id": uid,  # joiner owns their own row
        "family_group_id": group_id,
        "name": display_name,
        # Placeholder demographics — the joiner fills these in later
        # via the Me tab.  Schema-compatible with the FamilyMember
        # response model so /members serves this row unchanged.
        "age": 0,
        "phone": "",
        "gender": "",
        "role": role,
        "relationship": relationship,
        "status": "healthy",
        "location_name": "Location Sharing Off",
        "latitude": None,
        "longitude": None,
        "coordinate_captured_at": None,
        "last_seen": datetime.now(timezone.utc),
        # Neither a caller snapshot nor another users read can safely authorize
        # a row absent during withdrawal's member-first update. Fail closed.
        # The real preference endpoint enables existing rows and advances their
        # consent generation; maintenance must never manufacture ON authority.
        "location_sharing_enabled": False,
        "location_consent_generation": 0,
        # Default check-in cadence for seniors so the caregiver's
        # dashboard shows *something* to nudge for a first check-in.
        "daily_checkin_time": "09:00" if role == "senior" else None,
        "created_at": datetime.now(timezone.utc),
    }
    # Mongo's built-in unique _id makes concurrent helper calls converge without
    # an index migration. This key is deduplication, not consent authority.
    # Keep the public id random per insertion: deletion/recreation must not let
    # an old publication request match a new row's reused generation.
    creation_key = str(uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"kinnship:self-member:{len(group_id)}:{group_id}:{uid}",
    ))
    if not isinstance(db, fw.SessionDatabase):
        async def create_self(tx):
            fresh = await fw.actor_in_family(tx, uid, group_id)
            return await ensure_self_member_row(tx, fresh, group_id, invite_doc, caller=caller)
        return await fw.run(db, [group_id], create_self)
    await fw.acquire(db, [group_id])
    try:
        await db.members.update_one(
            {"_id": creation_key}, {"$setOnInsert": doc}, upsert=True,
        )
    except DuplicateKeyError:
        # A concurrent upsert can lose the unique-key insertion race. Read the
        # winner, never replace it or replay an initial consent state over it.
        pass
    persisted = await db.members.find_one(
        {"_id": creation_key, "family_group_id": group_id, "user_id": uid},
        {"_id": 0},
    )
    if persisted is None:
        raise RuntimeError("Self-member creation did not leave the expected row")
    logger.info(
        f"[member-row] ensured self row — "
        f"user={uid[:8]} group={group_id[:8]} "
        f"caller={caller} role={role} relationship={relationship!r}"
    )
    return persisted


def _invite_email_body(
    *, inviter_name: str, group_name: str, token: str, invitee_name: str,
    expires_at: datetime, relationship: Optional[str] = None,
) -> Tuple[str, str, str]:
    """Build invitation email content using the shared presentation helper."""
    return invitation_presentation.invite_email_body(
        inviter_name=inviter_name,
        group_name=group_name,
        token=token,
        invitee_name=invitee_name,
        expires_at=expires_at,
        relationship=relationship,
    )


def _default_group_name(user: dict) -> str:
    name = (user.get("full_name") or "Family").strip()
    first = name.split()[0] if name else "Family"
    return f"{first}'s Family"


async def create_group_for_user(db, user: dict) -> dict:
    """Create a brand-new family group with this user as owner."""
    if not isinstance(db, fw.SessionDatabase):
        old_gid = user.get("family_group_id")
        locks = [old_gid] if old_gid and await get_group(db, old_gid) else []
        async def create(tx):
            fresh = await tx.users.find_one({"id": user["id"]})
            if not fresh or fresh.get("family_group_id") != old_gid:
                raise HTTPException(409, "Your family changed; reopen setup.")
            return await create_group_for_user(tx, fresh)
        group = await fw.run(db, locks, create)
        user.update(family_group_id=group["id"], family_group_role="owner")
        return group
    code = await _generate_unique_invite_code(db)
    group = {
        "id": str(uuid.uuid4()),
        "name": _default_group_name(user),
        "owner_user_id": user["id"],
        "invite_code": code,
        "created_at": datetime.now(timezone.utc),
    }
    await db.family_groups.insert_one(group)
    db.families.add(group["id"])
    # `insert_one` mutates `group` to add a Mongo `_id` (ObjectId).  Strip
    # it before returning so callers that pass the dict straight into a
    # JSON response don't hit ObjectId-serialisation crashes.
    group.pop("_id", None)
    update_result = await db.users.update_one(
        {"id": user["id"]},
        {"$set": {
            "family_group_id": group["id"],
            "family_group_role": "owner",
        }},
    )
    if (
        getattr(update_result, "matched_count", 0) != 1
        or getattr(update_result, "modified_count", 0) != 1
    ):
        # Never leave an orphan solo group behind or report a successful
        # family removal when the authoritative users row did not move.
        try:
            await db.family_groups.delete_one({"id": group["id"]})
        except Exception:
            logger.exception(
                "Failed to clean up solo family group after user move failed: "
                "user=%s group=%s",
                user.get("id"),
                group["id"],
            )
        raise RuntimeError(
            f"Could not move user {user['id']} into solo family group"
        )
    user["family_group_id"] = group["id"]
    user["family_group_role"] = "owner"
    return group


async def get_group(db, group_id: Optional[str]) -> Optional[dict]:
    if not group_id:
        return None
    return await db.family_groups.find_one({"id": group_id}, {"_id": 0})


async def require_group_owner(db, current: dict) -> dict:
    """Return the caller's group only when its authoritative owner matches.

    ``users.family_group_role`` is a convenience/cache field and can be stale
    after membership changes.  Administrative permissions must always derive
    from ``family_groups.owner_user_id``.
    """
    gid = await ensure_family_group(db, current)
    group = await get_group(db, gid)
    if not group:
        raise HTTPException(404, "Family group not found")
    if group.get("owner_user_id") != current.get("id"):
        raise HTTPException(403, "Only the group owner can perform this action")
    return group


async def get_group_by_code(db, code: str) -> Optional[dict]:
    code = normalize_invite_code(code)
    if not code:
        return None
    return await db.family_groups.find_one({"invite_code": code}, {"_id": 0})


async def list_group_users(db, group_id: str) -> List[dict]:
    if not group_id:
        return []
    cursor = db.users.find(
        {"family_group_id": group_id},
        {"_id": 0, "hashed_password": 0, "push_tokens": 0},
    )
    return await cursor.to_list(200)


async def list_group_user_ids(db, group_id: str) -> List[str]:
    if not group_id:
        return []
    cursor = db.users.find({"family_group_id": group_id}, {"_id": 0, "id": 1})
    docs = await cursor.to_list(200)
    return [d["id"] for d in docs if d.get("id")]


async def ensure_family_group(db, user: dict) -> str:
    """Make sure the user has a valid family_group_id; lazy-create solo group.

    Also backfills `family_group_id` on the user's existing owned data so legacy
    accounts seamlessly join the group-scoped query model.
    """
    gid = user.get("family_group_id")
    if gid:
        g = await db.family_groups.find_one({"id": gid}, {"_id": 0, "id": 1})
        if g:
            return gid
    if not isinstance(db, fw.SessionDatabase):
        async def recover(tx):
            fresh = await tx.users.find_one({"id": user["id"]})
            if not fresh or fresh.get("family_group_id") != gid:
                raise HTTPException(409, "Your family changed; reopen setup.")
            return await ensure_family_group(tx, fresh)
        result = await fw.run(db, [], recover, timeout=1.0)
        user.update(family_group_id=result, family_group_role="owner")
        return result
    # Need a new solo group.
    group = await create_group_for_user(db, user)
    gid = group["id"]
    user["family_group_id"] = gid
    user["family_group_role"] = "owner"
    # Backfill family_group_id on this user's existing owned data.
    for coll in DATA_COLLECTIONS:
        query = {"owner_id": user["id"], "family_group_id": {"$exists": False}}
        if coll == "alerts":
            # Ownership alone does not prove the original family of an SOS.
            query["type"] = {"$ne": "sos"}
        await db[coll].update_many(
            query,
            {"$set": {"family_group_id": gid}},
        )
    return gid


def public_group(group: dict) -> dict:
    if not group:
        return {}
    return {
        "id": group["id"],
        "name": group.get("name") or "Family",
        "owner_user_id": group.get("owner_user_id"),
        "invite_code": group.get("invite_code"),
        "created_at": (
            group["created_at"].isoformat()
            if isinstance(group.get("created_at"), datetime)
            else group.get("created_at")
        ),
    }


def public_member_row(u: dict, owner_user_id: Optional[str]) -> dict:
    return {
        "user_id": u.get("id"),
        "full_name": u.get("full_name") or "",
        "email": u.get("email") or "",
        "role": "owner" if (owner_user_id and u.get("id") == owner_user_id) else "member",
        "joined_at": (
            u["created_at"].isoformat()
            if isinstance(u.get("created_at"), datetime) else u.get("created_at")
        ),
    }


async def notify_family_join(db, user, group, invite, push_to_user):
    """Retain legacy join notifications, after transactional acceptance commits."""
    if push_to_user is None:
        return
    inviter_id = invite.get("invited_by_user_id")
    name = user.get("full_name") or "A new family member"
    try:
        for uid in await list_group_user_ids(db, group["id"]):
            if uid not in (user["id"], inviter_id):
                await push_to_user(
                    uid, "👋 New family member joined",
                    f"{name} just joined your Kinnship family.",
                    {"type": "family_join", "user_id": user["id"]},
                )
    except Exception:
        logger.warning("join push notify failed")
    if inviter_id and inviter_id != user["id"]:
        try:
            await push_to_user(
                inviter_id, "✅ Family invite accepted",
                f"{name} just joined your Kinnship family.",
                {"type": "family_join", "user_id": user["id"], "invite_id": invite["id"]},
            )
        except Exception:
            logger.warning("inviter push failed")


# ---------- Routes (registered on /api/family-group) ----------
def build_router(
    db,
    get_current_user,
    push_to_user=None,
    send_email: Optional[Callable[[str, str, str], Awaitable[bool]]] = None,
    get_rotation_user=None,
):
    """Build the family-group APIRouter wired against the provided db and auth dep.

    `send_email(to_email, subject, body) -> bool` is an OPTIONAL coroutine that
    delivers an outgoing email (e.g. via Resend).  When provided, the
    /invite endpoint will call it after creating the invite record; when
    None the invite is still recorded (useful in tests) but no email goes
    out.
    """
    router = APIRouter(prefix="/family-group", tags=["family-group"])

    @router.get("")
    async def get_my_family_group(current=Depends(get_current_user)):
        gid = await ensure_family_group(db, current)
        group = await get_group(db, gid)
        users = await list_group_users(db, gid)
        owner_id = group.get("owner_user_id") if group else None
        members = [public_member_row(u, owner_id) for u in users]
        # Sort: owner first, then by name
        members.sort(key=lambda r: (0 if r["role"] == "owner" else 1, r["full_name"].lower()))
        return {
            "group": public_group(group),
            "members": members,
            "my_role": "owner" if current.get("id") == owner_id else "member",
            "member_count": len(members),
        }

    @router.put("")
    async def rename_family_group(
        data: FamilyGroupRename,
        current=Depends(get_current_user),
    ):
        group = await require_group_owner(db, current)
        gid = group["id"]
        new_name = (data.name or "").strip()
        if not new_name or len(new_name) > 80:
            raise HTTPException(400, "Name must be 1-80 characters")
        await db.family_groups.update_one(
            {"id": gid}, {"$set": {"name": new_name}}
        )
        group["name"] = new_name
        return {"ok": True, "group": public_group(group)}

    @router.get("/verify-invite/{code}")
    async def verify_invite_public(code: str):
        """Public (NO AUTH) preview of an invite code.

        Powers the pre-account "Join a Family" onboarding flow — a brand
        new user types in their INV-XXXXXX (or KINN-XXXXXX) code BEFORE
        creating an account, so we need to validate without a JWT.

        Returns ONLY the public metadata required to render the
        "you're joining the SMITH family — looks good?" confirmation
        screen.  We DO NOT leak member emails, phones, or alerts.

        Response shape:
            {
              "valid": true,
              "family_name": "Smith Family",
              "inviter_name": "Family Member", # null for KINN- codes
              "invitee_email": "char@x.com",  # null for KINN- codes
              "code_type": "per-invite" | "family-wide",
            }
        Or {"valid": false, "reason": "..."} on miss/expired/revoked.
        """
        normalized = normalize_invite_code(code)
        if not normalized:
            return {"valid": False, "reason": "Invalid code format"}
        group, invite = await resolve_invite_code(db, normalized)
        if not group:
            logger.warning("[invite-accept] token_validation_failed")
            return {
                "valid": False,
                "reason": "Code not found, expired, or already used",
            }
        # Look up inviter's display name for the friendly confirmation
        # screen.  Best-effort — if the inviter has been removed, fall
        # back to a generic label.
        inviter_name: Optional[str] = None
        if invite and invite.get("invited_by_user_id"):
            try:
                inviter = await db.users.find_one(
                    {"id": invite["invited_by_user_id"]},
                    {"_id": 0, "full_name": 1},
                )
                if inviter:
                    inviter_name = inviter.get("full_name")
            except Exception:
                pass
        logger.info(
            "[invite-accept] token_validated invite=%s group=%s",
            (invite.get("id", "")[:8] if invite else "family-code"),
            group.get("id", "")[:8],
        )
        return {
            "valid": True,
            "family_name": group.get("name") or "Family",
            "inviter_name": inviter_name,
            "invitee_email": invite.get("invitee_email") if invite else None,
            "code_type": "per-invite" if invite else "family-wide",
        }

    @router.post("/regenerate-code")
    async def regenerate_invite_code(current=Depends(get_rotation_user or get_current_user)):
        # Rotation must not create a family or trust a cached role/scope.
        actor = await db.users.find_one({"id": current["id"]}, {"family_group_id": 1})
        if not actor:
            raise HTTPException(401, "Please sign in again.")
        gid = actor.get("family_group_id")
        if not gid:
            raise HTTPException(409, "Complete family setup before rotating its code.")

        async def rotate(tx):
            # Share admission's fence so an old code cannot win against a
            # completed rotation, and recheck authority after waiting/retry.
            await fw.actor_in_family(tx, current["id"], gid, owner=True)
            group = await get_group(tx, gid)
            new_code = await _generate_unique_invite_code(tx)
            result = await tx.family_groups.update_one(
                {"id": gid, "owner_user_id": current["id"]},
                {"$set": {"invite_code": new_code}},
            )
            if result.matched_count != 1:
                raise HTTPException(409, "Your family changed; reopen this action.")
            group["invite_code"] = new_code
            # Per-recipient INV tokens are independent of the wall code.
            return {"ok": True, "invite_code": new_code, "group": public_group(group)}

        return await fw.run(db, [gid], rotate)

    @router.post("/join")
    async def join_family_group(
        data: FamilyGroupJoin,
        current=Depends(get_current_user),
    ):
        """Join an existing family group via invite code.

        Behavior:
          - If the user is the OWNER of a multi-user group, joining is rejected (they
            would orphan other members). They must transfer ownership first.
          - If the user is in a solo group, that group is deleted after they leave.
          - The user's data (members/reminders/alerts/etc.) is re-tagged to the new
            target group so the family sees a merged dashboard immediately.
        """
        code = normalize_invite_code(data.invite_code)
        logger.info(
            "[invite-accept] user_authenticated user=%s",
            current.get("id", "")[:8],
        )
        if code.startswith(PER_INVITE_PREFIX + "-"):
            # Old installed clients must not bypass transactional acceptance or
            # restore membership from a token read before the owner removed it.
            from email_links import accept_legacy_invitation
            result = await accept_legacy_invitation(db, code, user_id=current["id"])
            if not result["already_member"]:
                await notify_family_join(
                    db, result["user"], result["group"],
                    result["invitation"], push_to_user,
                )
            return {"ok": True, "already_member": result["already_member"],
                    "group": public_group(result["group"])}
        # Accept BOTH the family-wide KINN- code AND a per-recipient
        # INV- token (issued via POST /family-group/invite).  The
        # resolver returns (group, invite_doc) — invite_doc is None
        # for family-wide codes.  Without this fork, existing
        # signed-in users typing an INV- token from their email got
        # "Invite code not found" because the original implementation
        # only checked db.family_groups.invite_code.
        target, accepted_invite = await resolve_invite_code(db, code)
        if not target:
            prior = await db.family_invites.find_one(
                {
                    "token": code,
                    "status": "accepted",
                    "accepted_by_user_id": current["id"],
                },
                {"_id": 0},
            )
            if prior:
                target = await get_group(db, prior["family_group_id"])
                if target and current.get("family_group_id") == target["id"]:
                    logger.info(
                        "[invite-accept] invite_already_completed invite=%s user=%s",
                        prior.get("id", "")[:8],
                        current.get("id", "")[:8],
                    )
                    return {
                        "ok": True,
                        "already_member": True,
                        "group": public_group(target),
                    }
            logger.warning(
                "[invite-accept] invite_lookup_failed user=%s",
                current.get("id", "")[:8],
            )
            raise HTTPException(404, "Invite code not found")
        logger.info(
            "[invite-accept] invite_located invite=%s group=%s user=%s",
            (accepted_invite.get("id", "")[:8] if accepted_invite else "family-code"),
            target.get("id", "")[:8],
            current.get("id", "")[:8],
        )
        old_gid = current.get("family_group_id")
        if accepted_invite and (current.get("email") or "").strip().lower() != accepted_invite["invitee_email"].strip().lower():
            raise HTTPException(403, "This invitation is for a different email address.")
        if target["id"] == old_gid:
            await ensure_self_member_row(
                db, current, target["id"], accepted_invite, caller="join_already_member"
            )
            logger.info(
                "[invite-accept] membership_refreshed user=%s group=%s",
                current.get("id", "")[:8],
                target.get("id", "")[:8],
            )
            if accepted_invite:
                await accept_invite(db, accepted_invite["id"], current["id"])
            return {"ok": True, "already_member": True, "group": public_group(target)}

        # Retained family-wide clients use the same guard and fence, not the
        # old independent bulk-retagging path. Delivery remains after commit.
        from email_links import join_family_code
        current, target = await join_family_code(db, current["id"], code)

        # Ghost-notification sprint — one event, one recipient, one notification.
        #
        # When a join was via a per-recipient INV- token, the inviter will
        # receive a targeted "Invite accepted" push below.  Sending them the
        # generic "New family member joined" push AS WELL produces two
        # notifications describing the same event.  We confirmed this in
        # production: the caregiver received both pushes on each of the member's
        # successful joins (10 notifications for 5 events).
        #
        # Fix: resolve the inviter_id before the generic loop runs and
        # exclude that user from the loop.  Non-invite joins (KINN- codes)
        # set inviter_id_for_exclusion to None, so the loop is unchanged.
        inviter_id_for_exclusion = (
            accepted_invite.get("invited_by_user_id") if accepted_invite else None
        )

        # Notify other group members via push that someone joined
        if push_to_user is not None:
            try:
                other_ids = await list_group_user_ids(db, target["id"])
                joiner_name = current.get("full_name") or "A new family member"
                for uid in other_ids:
                    if uid == current["id"]:
                        continue
                    # Skip the inviter — they receive the more personal
                    # "Invite accepted" push below (one notification per event).
                    if inviter_id_for_exclusion and uid == inviter_id_for_exclusion:
                        continue
                    await push_to_user(
                        uid,
                        "👋 New family member joined",
                        f"{joiner_name} just joined your Kinnship family.",
                        {"type": "family_join", "user_id": current["id"]},
                    )
            except Exception as e:
                logger.warning(f"join push notify failed: {e}")

        # If this join consumed a per-recipient INV- token, mark it
        # accepted (locks the token from re-use) and send a targeted
        # "your invite was accepted" push to whoever sent the invite.
        # Best-effort — never fail the join just because the
        # bookkeeping push misfires.
        if accepted_invite:
            await accept_invite(db, accepted_invite["id"], current["id"])
            inviter_id = inviter_id_for_exclusion
            if push_to_user is not None and inviter_id and inviter_id != current["id"]:
                try:
                    joiner_name = current.get("full_name") or "Your invited family member"
                    await push_to_user(
                        inviter_id,
                        "✅ Family invite accepted",
                        f"{joiner_name} just joined your Kinnship family.",
                        {
                            "type": "family_join",
                            "user_id": current["id"],
                            "invite_id": accepted_invite["id"],
                        },
                    )
                except Exception as e:
                    logger.warning(f"inviter push failed: {e}")

        return {"ok": True, "group": public_group(target)}

    @router.post("/leave")
    async def leave_family_group(current=Depends(get_current_user)):
        gid = current.get("family_group_id")
        if not gid:
            raise HTTPException(400, "You are not in a family group")
        async def leave(tx):
            fresh = await fw.actor_in_family(tx, current["id"], gid)
            self_ids = await sh.verify_departure(tx, fresh["id"], gid, DATA_COLLECTIONS)
            new_group = await create_group_for_user(tx, fresh)
            await sh.move_verified_self_records(
                tx, fresh["id"], gid, new_group["id"], self_ids, DATA_COLLECTIONS,
            )
            import appointment_scheduler as appt_sched
            await appt_sched.suppress_member_appointments(tx, gid, self_ids, reason="member_left_family")
            await appt_sched.suppress_recipient_deliveries(tx, gid, fresh["id"], reason="member_left_family")
            # Leave starts a new location-consent lifetime just like a join.
            await tx.members.update_many(
                {"user_id": fresh["id"], "family_group_id": new_group["id"]},
                {"$set": {"location_sharing_enabled": False, "latitude": None, "longitude": None,
                          "coordinate_captured_at": None, "location_name": "Location Sharing Off"},
                 "$inc": {"location_consent_generation": 1}},
            )
            await tx.users.update_one({"id": fresh["id"]}, {"$set": {"location_sharing_enabled": False}})
            if not await tx.users.count_documents({"family_group_id": gid}):
                for collection in DATA_COLLECTIONS:
                    if await tx[collection].find_one({"family_group_id": gid}, {"_id": 1}):
                        break
                else:
                    await tx.family_groups.delete_one({"id": gid})
            return new_group
        new_group = await fw.run(db, [gid], leave, timeout=fw.FAMILY_TRANSFER_TIMEOUT_SECONDS, sos_priority=True)
        return {"ok": True, "new_group": public_group(new_group)}

    @router.post("/remove-member")
    async def remove_member(
        data: FamilyGroupMemberRemove,
        current=Depends(get_current_user),
    ):
        if data.user_id == current["id"]:
            raise HTTPException(400, "Cannot remove yourself; use leave instead")
        from email_links import SessionDatabase

        async def transaction(session):
            tx = SessionDatabase(db, session)
            owner = await tx.users.find_one({"id": current["id"]})
            if not owner:
                raise HTTPException(401, "Please sign in again.")
            group = await require_group_owner(tx, owner)
            await fw.acquire(tx, [group["id"]])
            owner = await fw.actor_in_family(tx, owner["id"], group["id"], owner=True)
            target_user = await tx.users.find_one(
                {"id": data.user_id, "family_group_id": group["id"]}, {"_id": 0},
            )
            if not target_user:
                raise HTTPException(404, "User is not in your family group")
            self_ids = await sh.verify_departure(tx, data.user_id, group["id"], DATA_COLLECTIONS)
            # Both acceptance and removal write this user's membership and the
            # invitation inside a transaction. A stale acceptance must retry
            # against the revoked token, never commit after a successful removal.
            email = (target_user.get("email") or "").strip()
            if email:
                await tx.family_invites.update_many({
                    "family_group_id": group["id"], "status": "pending",
                    "invitee_email": re.compile(r"^" + re.escape(email) + r"$", re.IGNORECASE),
                }, {"$set": {"status": "revoked"}})
            solo = await create_group_for_user(tx, target_user)
            await sh.move_verified_self_records(
                tx, data.user_id, group["id"], solo["id"], self_ids, DATA_COLLECTIONS,
            )
            import appointment_scheduler as appt_sched
            await appt_sched.suppress_member_appointments(tx, group["id"], self_ids, reason="member_removed")
            await appt_sched.suppress_recipient_deliveries(tx, group["id"], data.user_id, reason="member_removed")
            await tx.members.update_many(
                {"user_id": data.user_id, "family_group_id": solo["id"]},
                {"$set": {"location_sharing_enabled": False, "latitude": None, "longitude": None,
                          "coordinate_captured_at": None, "location_name": "Location Sharing Off"},
                 "$inc": {"location_consent_generation": 1}},
            )
            await tx.users.update_one({"id": data.user_id}, {"$set": {"location_sharing_enabled": False}})
            return {"ok": True, "removed_user_id": data.user_id}

        return await fw.transaction(db, transaction, timeout=fw.FAMILY_TRANSFER_TIMEOUT_SECONDS)

    # ----- Email invitations (per-recipient tokens) -----
    async def deliver_invitation(inv, group):
        if send_email is None:
            return False
        try:
            subject, text_body, html_body = _invite_email_body(
                inviter_name=inv["inviter_name"],
                group_name=group.get("name") or "Family",
                token=inv["token"],
                invitee_name=inv["invitee_name"],
                expires_at=inv["expires_at"],
                relationship=inv.get("relationship"),
            )
            import deletion_delivery as dd
            async def valid(tx):
                await fw.acquire(tx, [inv["family_group_id"]])
                fresh = await tx.family_invites.find_one({
                    "id": inv["id"], "token": inv["token"], "status": "pending",
                    "expires_at": {"$gt": datetime.now(timezone.utc)},
                })
                owner = await tx.users.find_one({
                    "id": inv["invited_by_user_id"], "family_group_id": inv["family_group_id"],
                })
                family = await tx.family_groups.find_one({
                    "id": inv["family_group_id"], "owner_user_id": inv["invited_by_user_id"],
                })
                return bool(fresh and owner and family)
            return bool(await dd.run(
                db, lambda: send_email(
                    inv["invitee_email"], subject, text_body, html=html_body,
                    from_override=os.environ.get("RESEND_INVITE_FROM") or os.environ.get("RESEND_FROM"),
                ),
                user_ids=[inv["invited_by_user_id"]], email=inv["invitee_email"], validate=valid,
                suppressed=False, operation_key=f"invitation:{inv['id']}:{inv.get('last_email_attempt_at')}",
            ))
        except Exception:
            logger.warning("family invitation email delivery failed")
            return False

    @router.post("/invite")
    async def send_invite(
        data: FamilyInviteCreate,
        current=Depends(get_current_user),
    ):
        """Email a single-use invite token to a prospective family member.

        Only the authoritative family-group owner can create invitations.
        """
        group = await require_group_owner(db, current)
        gid = group["id"]

        name = (data.name or "").strip()
        email = (data.email or "").strip().lower()
        relationship = (data.relationship or "").strip() or None
        role = (data.role or "").strip().lower() or None
        if role not in (None, "senior", "family"):
            role = None
        if not name or len(name) > 80:
            raise HTTPException(400, "Name must be 1-80 characters")
        if not email or "@" not in email:
            raise HTTPException(400, "Valid email required")
        import deletion_delivery as dd
        identity = await db.email_link_identities.find_one({"_id": dd.email_key(email)}) or {}

        # Soft cap: refuse if there are already 50 pending invites for
        # this group (abuse-prevention; tweak later if needed).
        pending = await db.family_invites.count_documents(
            {"family_group_id": gid, "status": "pending"}
        )
        if pending >= 50:
            raise HTTPException(
                429, "Too many pending invites. Revoke old ones first."
            )

        # Duplicate guard 1 — invitee is already a member of this family.
        # Return a structured 409 so the client can show a friendly
        # "This person is already part of your family" prompt rather than a
        # generic error.
        existing_member = await db.users.find_one(
            {"family_group_id": gid, "email": email},
            {"_id": 0, "id": 1, "full_name": 1},
        )
        if existing_member:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "already_member",
                    "message": f"{name} is already part of your family.",
                    "member_name": existing_member.get("full_name") or name,
                },
            )

        # Duplicate guard 2 — a valid pending invite already exists for
        # this email in this group.  Return a structured 409 so the
        # client can offer "Resend Invitation" using the SAME valid link,
        # rather than silently creating a second pending token.
        now_check = datetime.now(timezone.utc)
        existing_invite = await db.family_invites.find_one(
            {
                "family_group_id": gid,
                "invitee_email": email,
                "status": "pending",
                "expires_at": {"$gt": now_check},
            },
            {"_id": 0, "id": 1, "token": 1},
        )
        if existing_invite:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "pending_invite_exists",
                    "message": f"{name} already has a pending invitation.",
                    "invite_id": existing_invite["id"],
                },
            )

        token = await _generate_unique_invite_token(db)
        now = datetime.now(timezone.utc)
        expires = now + timedelta(days=INVITE_TTL_DAYS)
        inviter_name = (current.get("full_name") or "A Kinnship user").strip()

        invite_doc = {
            "id": str(uuid.uuid4()),
            "token": token,
            "family_group_id": gid,
            "invited_by_user_id": current["id"],
            "inviter_name": inviter_name,
            "invitee_name": name,
            "invitee_email": email,
            # Build #59 — optional per-invite metadata carried through
            # to acceptance so the joiner never has to re-type it.
            "relationship": relationship,
            "role": role,
            "status": "pending",
            "created_at": now,
            "expires_at": expires,
            "accepted_by_user_id": None,
            "accepted_at": None,
            "last_email_attempt_at": now,
        }
        async def persist(tx):
            # Both the owner lifetime and recipient deletion lifetime are
            # checked after acquiring the same write barriers as deletion.
            fresh_owner = await fw.actor_in_family(tx, current["id"], gid)
            await require_group_owner(tx, fresh_owner)
            await tx.email_link_identities.update_one(
                {"_id": dd.email_key(email)}, {"$inc": {"generation": 1}}, upsert=True,
            )
            fresh_identity = await tx.email_link_identities.find_one({"_id": dd.email_key(email)})
            if fresh_identity.get("deletion_generation", 0) != identity.get("deletion_generation", 0):
                raise HTTPException(410, "The recipient account changed; send a new invitation.")
            if await tx.users.find_one({"family_group_id": gid, "email": email}):
                raise HTTPException(409, detail={"code": "already_member", "message": f"{name} is already part of your family."})
            if await tx.family_invites.find_one({
                "family_group_id": gid, "invitee_email": email,
                "status": "pending", "expires_at": {"$gt": datetime.now(timezone.utc)},
            }):
                raise HTTPException(409, detail={"code": "pending_invite_exists", "message": f"{name} already has a pending invitation."})
            if await tx.family_invites.count_documents({"family_group_id": gid, "status": "pending"}) >= 50:
                raise HTTPException(429, "Too many pending invites. Revoke old ones first.")
            await tx.family_invites.insert_one(dict(invite_doc))
        await fw.run(db, [gid], persist)

        # Delivery failure is explicit and retryable, never a manual-entry flow.
        delivered = await deliver_invitation(invite_doc, group)
        return {
            "ok": True,
            "delivered": delivered,
            "invite": _public_invite(invite_doc),
        }

    @router.post("/invites/{invite_id}/resend")
    async def resend_invite(invite_id: str, current=Depends(get_current_user)):
        """Resend the original invitation without invalidating earlier emails."""
        group = await require_group_owner(db, current)
        now = datetime.now(timezone.utc)
        query = {
            "id": invite_id, "family_group_id": group["id"],
            "invited_by_user_id": current["id"],
            "status": "pending", "expires_at": {"$gt": now},
        }
        inv = await db.family_invites.find_one(query, {"_id": 0})
        if not inv:
            raise HTTPException(410, "This invitation is no longer active. Send a new invitation.")
        # Claim one mail attempt, not membership. Concurrent taps cannot spam.
        async def claim(tx):
            fresh_owner = await fw.actor_in_family(tx, current["id"], group["id"])
            await require_group_owner(tx, fresh_owner)
            return await tx.family_invites.update_one({
                **query,
                "$or": [
                    {"last_email_attempt_at": {"$exists": False}},
                    {"last_email_attempt_at": {"$lt": now - timedelta(seconds=60)}},
                ],
            }, {"$set": {"last_email_attempt_at": now}})
        claimed = await fw.run(db, [group["id"]], claim)
        if claimed.modified_count != 1:
            raise HTTPException(429, "Please wait one minute before resending this invitation.")
        delivered = await deliver_invitation(inv, group)
        return {"ok": True, "delivered": delivered, "invite": _public_invite(inv)}

    @router.get("/invites")
    async def list_invites(current=Depends(get_current_user)):
        """List all invites for the current user's family group.

        Build #62 — GET endpoint is now a pure read except for the
        time-based expiry transition (Case 1 below), which is strictly
        correct: an invite whose ``expires_at`` has passed is expired
        by definition regardless of any other state.

        The Build #61 member-email ghost heal has been removed from
        this path.  It caused a regression where opening the invites
        screen immediately consumed a brand-new invite sent to someone
        who was already a family member — before the recipient could
        ever enter the code.  The ghost heal now runs exactly once at
        backend startup as a sentinel-guarded migration
        (``_migrate_invite_ghost_heal_v62`` in server.py), scoped to
        invites older than 24 hours so newly created invites are never
        touched.

        Build #61 context: the ghost-pending bug arose because some
        pre-Build-59 join paths reached ``ensure_self_member_row`` but
        not ``accept_invite``.  All current join paths call both in
        sequence; new ghost invites are no longer created.
        """
        group = await require_group_owner(db, current)
        gid = group["id"]
        cursor = db.family_invites.find(
            {"family_group_id": gid}, {"_id": 0}
        ).sort("created_at", -1)
        rows = await cursor.to_list(200)

        now = datetime.now(timezone.utc)
        cleaned = []
        for r in rows:
            status = r.get("status")
            exp = r.get("expires_at")
            if isinstance(exp, datetime) and exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)

            # Case 1 — pending but past expires_at.  Strictly time-based:
            # no member-state lookup, no risk of consuming a live invite.
            if (
                status == "pending"
                and isinstance(exp, datetime)
                and now > exp
            ):
                try:
                    await db.family_invites.update_one(
                        {"id": r["id"]}, {"$set": {"status": "expired"}}
                    )
                except Exception:
                    pass
                r["status"] = "expired"

            cleaned.append(_public_invite(r))
        return {"invites": cleaned, "count": len(cleaned)}

    @router.delete("/invites/{invite_id}")
    async def revoke_invite(
        invite_id: str,
        current=Depends(get_current_user),
    ):
        """Revoke a still-pending invite. No-op if already
        accepted/expired/revoked."""
        group = await require_group_owner(db, current)
        gid = group["id"]
        inv = await db.family_invites.find_one(
            {"id": invite_id, "family_group_id": gid}, {"_id": 0}
        )
        if not inv:
            raise HTTPException(404, "Invite not found")
        if inv.get("status") != "pending":
            return {"ok": True, "status": inv.get("status")}
        await db.family_invites.update_one(
            {"id": invite_id, "status": "pending"}, {"$set": {"status": "revoked"}}
        )
        saved = await db.family_invites.find_one({"id": invite_id}, {"_id": 0, "status": 1})
        return {"ok": True, "status": (saved or {}).get("status", "revoked")}

    return router


def _public_invite(inv: dict) -> dict:
    """Serialise an invite row for API consumers (no internal ObjectIDs,
    safe ISO datetimes)."""
    def _iso(v):
        return v.isoformat() if isinstance(v, datetime) else v
    return {
        "id": inv.get("id"),
        "token": inv.get("token"),
        "invitee_name": inv.get("invitee_name"),
        "invitee_email": inv.get("invitee_email"),
        "inviter_name": inv.get("inviter_name"),
        "relationship": inv.get("relationship"),
        "role": inv.get("role"),
        "status": inv.get("status"),
        "created_at": _iso(inv.get("created_at")),
        "expires_at": _iso(inv.get("expires_at")),
        "accepted_at": _iso(inv.get("accepted_at")),
        "accepted_by_user_id": inv.get("accepted_by_user_id"),
    }
