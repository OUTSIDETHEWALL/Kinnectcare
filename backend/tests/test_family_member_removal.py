"""Regression coverage for account removal followed by reinvitation."""

import asyncio
import os
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException


sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import family_group as fg  # noqa: E402
from test_email_links import Collection as TransactionCollection, Database as TransactionDatabase


OWNER_ID = "owner-user"
MEMBER_ID = "member-user"
ORIGINAL_GROUP_ID = "family-original"
MEMBER_EMAIL = "member@example.com"


def _matches(document: dict, query: dict) -> bool:
    for key, expected in query.items():
        actual = document.get(key)
        if isinstance(expected, dict):
            if "$gt" in expected and not (actual is not None and actual > expected["$gt"]):
                return False
            if "$ne" in expected and actual == expected["$ne"]:
                return False
            continue
        if actual != expected:
            return False
    return True


class FakeCollection(TransactionCollection):
    def __init__(self, documents=None):
        super().__init__()
        self.rows = [dict(document) for document in (documents or [])]

    @property
    def documents(self):
        return self.rows

    @documents.setter
    def documents(self, value):
        self.rows = value


class FakeDatabase(TransactionDatabase):
    def __init__(self):
        super().__init__()
        self.users = FakeCollection([
            {
                "id": OWNER_ID,
                "full_name": "Owner",
                "email": "owner@example.com",
                "family_group_id": ORIGINAL_GROUP_ID,
                "family_group_role": "owner",
            },
            {
                "id": MEMBER_ID,
                "full_name": "Family Member",
                "email": MEMBER_EMAIL,
                "family_group_id": ORIGINAL_GROUP_ID,
                "family_group_role": "member",
            },
        ])
        self.family_groups = FakeCollection([
            {
                "id": ORIGINAL_GROUP_ID,
                "name": "Owner's Family",
                "owner_user_id": OWNER_ID,
                "invite_code": "KINN-ABC234",
                "created_at": datetime.now(timezone.utc),
            }
        ])
        self.family_invites = FakeCollection()
        self.members = FakeCollection()
        self.reminders = FakeCollection()
        self.alerts = FakeCollection()
        self.checkins = FakeCollection()
        self.medication_logs = FakeCollection()
        # Reuse the existing rollback-capable, session-aware offline adapter.
        # Real Mongo conflict semantics remain covered by the integration suite.
        self.collections.update({
            name: value for name, value in vars(self).items()
            if isinstance(value, TransactionCollection)
        })


def _endpoint(router, path: str, method: str | None = None):
    return next(
        route.endpoint
        for route in router.routes
        if route.path == path and (method is None or method in route.methods)
    )


def test_remove_account_then_reinvite_same_email():
    database = FakeDatabase()
    owner = database.users.documents[0]
    router = fg.build_router(database, lambda: owner)
    remove_member = _endpoint(router, "/family-group/remove-member")
    send_invite = _endpoint(router, "/family-group/invite")

    async def scenario():
        with pytest.raises(HTTPException) as duplicate:
            await send_invite(
                fg.FamilyInviteCreate(name="Family Member", email=MEMBER_EMAIL),
                current=owner,
            )
        assert duplicate.value.status_code == 409
        assert duplicate.value.detail["code"] == "already_member"

        result = await remove_member(
            fg.FamilyGroupMemberRemove(user_id=MEMBER_ID),
            current=owner,
        )
        assert result == {"ok": True, "removed_user_id": MEMBER_ID}

        moved_user = await database.users.find_one({"id": MEMBER_ID})
        assert moved_user["family_group_id"] != ORIGINAL_GROUP_ID
        assert moved_user["family_group_role"] == "owner"
        solo_group = await database.family_groups.find_one({
            "id": moved_user["family_group_id"],
            "owner_user_id": MEMBER_ID,
        })
        assert solo_group is not None

        reinvite = await send_invite(
            fg.FamilyInviteCreate(name="Family Member", email=MEMBER_EMAIL),
            current=owner,
        )
        assert reinvite["ok"] is True
        assert reinvite["invite"]["status"] == "pending"
        assert reinvite["invite"]["invitee_email"] == MEMBER_EMAIL

    asyncio.run(scenario())


def test_solo_group_creation_fails_if_user_was_not_moved(monkeypatch):
    database = FakeDatabase()
    current = dict(database.users.documents[1])
    update = database.users.update_one
    async def fail_move(query, mutation, **kwargs):
        # Keep the identity present for fresh authorization, then reproduce a
        # failed authoritative movement write. Do not fail at the earlier guard.
        if query == {"id": MEMBER_ID} and "family_group_id" in mutation.get("$set", {}):
            return SimpleNamespace(matched_count=0, modified_count=0)
        return await update(query, mutation, **kwargs)
    monkeypatch.setattr(database.users, "update_one", fail_move)
    original_group_count = len(database.family_groups.documents)

    with pytest.raises(RuntimeError, match="Could not move user"):
        asyncio.run(fg.create_group_for_user(
            database,
            current,
        ))

    assert len(database.family_groups.documents) == original_group_count
    assert next(u for u in database.users.documents if u["id"] == MEMBER_ID)["family_group_id"] == ORIGINAL_GROUP_ID


def test_family_administration_ignores_stale_user_role():
    """Invite, rename, and removal use family_groups.owner_user_id, not role."""
    database = FakeDatabase()
    stale_member = dict(database.users.documents[1])
    stale_member["family_group_role"] = "owner"
    router = fg.build_router(database, lambda: stale_member)
    rename = _endpoint(router, "/family-group", "PUT")
    remove_member = _endpoint(router, "/family-group/remove-member")
    send_invite = _endpoint(router, "/family-group/invite")

    async def scenario():
        operations = (
            lambda: rename(fg.FamilyGroupRename(name="Hijacked"), current=stale_member),
            lambda: remove_member(
                fg.FamilyGroupMemberRemove(user_id=OWNER_ID), current=stale_member
            ),
            lambda: send_invite(
                fg.FamilyInviteCreate(name="New Person", email="new@example.com"),
                current=stale_member,
            ),
        )
        for operation in operations:
            with pytest.raises(HTTPException) as denied:
                await operation()
            assert denied.value.status_code == 403

    asyncio.run(scenario())