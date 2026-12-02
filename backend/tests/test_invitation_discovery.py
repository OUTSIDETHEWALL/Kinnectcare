"""Synthetic-only coverage for the opt-in verified-mailbox invitation flow."""
import copy
from datetime import datetime, timedelta, timezone

import pytest

from test_email_links import setup, request, verify, VERIFIER


async def discover(client, token, **kwargs):
    return await verify(client, token, discover_invitations=True, **kwargs)


def confirmation(inv, previous=None):
    return {
        "selected_invite_token": inv["token"], "expected_family_id": inv["family_group_id"],
        "previous_family_id": previous, "confirmed": True,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("existing", [False, True])
async def test_discovery_without_original_link_never_joins_until_confirmation(existing):
    db, send, inv, user, client = setup()
    if existing:
        db.users.rows.append(copy.deepcopy(user))
        db.family_groups.rows.append({"id": "solo", "name": "Previous family", "owner_user_id": user["id"]})
    async with client:
        token = await request(client, send, email=inv["invitee_email"], create_family=True)
        response = await discover(client, token)
        preview = response.json()
        assert response.status_code == 200, response.text
        assert preview["needs_invitation_confirmation"]
        assert preview["invitations"][0]["token"] == inv["token"]
        assert preview["needs_profile"] is not existing
        assert "access_token" not in preview
        assert inv["status"] == "pending"
        assert len(db.users.rows) == (2 if existing else 1)
        assert not db.email_links.rows[0]["used"]
        assert not db.members.rows
        joined = await discover(client, token, full_name="Invited Person",
                                **confirmation(inv, "solo" if existing else None))
    assert joined.status_code == 200, joined.text
    assert joined.json()["user"]["family_group_id"] == "family"
    assert joined.json()["invite_pending"] is False
    assert db.family_invites.rows[0]["status"] == "accepted"
    assert len(db.family_groups.rows) == 1  # Existing empty solo scope is safely cleaned up.
    assert db.members.rows[0]["location_sharing_enabled"] is False


@pytest.mark.asyncio
async def test_verified_proof_required_before_any_invitation_disclosure():
    db, send, inv, _, client = setup()
    async with client:
        token = await request(client, send, email=inv["invitee_email"])
        response = await client.post("/api/auth/email-link/verify", json={
            "token": token, "verifier": "f" * 64, "discover_invitations": True,
        })
    assert response.status_code == 403
    assert "invitations" not in response.json()
    assert not db.email_links.rows[0]["used"]


@pytest.mark.asyncio
async def test_wrong_account_cannot_discover_or_confirm_someone_elses_invitation():
    db, send, inv, _, client = setup()
    async with client:
        token = await request(client, send, email="outsider@example.com")
        result = await discover(client, token)
        assert result.json() == {"needs_profile": True, "invited": False}
        result = await discover(client, token, full_name="Outsider", **confirmation(inv))
    assert result.status_code == 403
    assert len(db.users.rows) == 1
    assert inv["status"] == "pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["revoked", "expired", "owner_left", "owner_replaced"])
async def test_inactive_or_unauthorized_invitations_are_excluded_and_cannot_join(change):
    db, send, inv, _, client = setup()
    async with client:
        token = await request(client, send, email=inv["invitee_email"])
        assert (await discover(client, token)).json()["needs_invitation_confirmation"]
        if change == "revoked":
            inv["status"] = "revoked"
        elif change == "expired":
            inv["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
        elif change == "owner_left":
            db.users.rows[0]["family_group_id"] = "elsewhere"
        else:
            db.family_groups.rows[0]["owner_user_id"] = "someone-else"
        preview = await discover(client, token)
        assert preview.json() == {"needs_profile": True, "invited": False}
        result = await discover(client, token, full_name="Invited", **confirmation(inv))
    assert result.status_code == 410
    assert len(db.users.rows) == 1
    assert not db.email_links.rows[0]["used"]


@pytest.mark.asyncio
async def test_multiple_invites_require_explicit_choice_and_only_selected_one_is_accepted():
    db, send, inv, _, client = setup()
    db.users.rows.append({"id": "other-owner", "family_group_id": "other-family"})
    db.family_groups.rows.append({"id": "other-family", "name": "Other Family", "owner_user_id": "other-owner"})
    other = {**copy.deepcopy(inv), "id": "second", "token": "INV-" + "B" * 64,
             "family_group_id": "other-family", "invited_by_user_id": "other-owner"}
    db.family_invites.rows.append(other)
    async with client:
        token = await request(client, send, email=inv["invitee_email"])
        first = await discover(client, token)
        second = await discover(client, token)  # Interrupted UI may resume safely.
        assert first.json() == second.json()
        assert len(first.json()["invitations"]) == 2
        assert all(row["status"] == "pending" for row in db.family_invites.rows)
        result = await discover(client, token, full_name="Invited", **confirmation(other))
    assert result.status_code == 200, result.text
    assert db.family_invites.rows[0]["status"] == "pending"
    assert db.family_invites.rows[1]["status"] == "accepted"
    assert len(db.members.rows) == 1
    assert db.members.rows[0]["family_group_id"] == "other-family"


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value,status", [
    ("confirmed", False, 400), ("expected_family_id", "wrong-family", 409),
    ("previous_family_id", "stale-family", 409),
])
async def test_confirmation_checks_fail_without_partial_account_or_membership(field, value, status):
    db, send, inv, _, client = setup()
    args = confirmation(inv)
    args[field] = value
    async with client:
        token = await request(client, send, email=inv["invitee_email"])
        result = await discover(client, token, full_name="Invited", **args)
    assert result.status_code == status
    assert len(db.users.rows) == 1
    assert not db.members.rows
    assert inv["status"] == "pending"
    assert not db.email_links.rows[0]["used"]


@pytest.mark.asyncio
async def test_existing_account_may_defer_without_membership_or_billing_changes():
    db, send, inv, user, client = setup()
    user["subscription_provider"] = "stripe"
    db.users.rows.append(copy.deepcopy(user))
    before = copy.deepcopy(db.users.rows)
    async with client:
        token = await request(client, send, email=inv["invitee_email"])
        result = await discover(client, token, defer_invitations=True)
    assert result.status_code == 200, result.text
    assert result.json()["access_token"]
    assert result.json()["invite_token"] is None
    assert db.users.rows == before
    assert inv["status"] == "pending"


@pytest.mark.asyncio
async def test_join_failure_rolls_back_new_account_and_keeps_link_retryable(monkeypatch):
    import email_links
    db, send, inv, _, client = setup()
    original = email_links.join_verified

    async def fail_after_writes(*args, **kwargs):
        await original(*args, **kwargs)
        raise RuntimeError("simulated lost transaction")

    monkeypatch.setattr(email_links, "join_verified", fail_after_writes)
    async with client:
        token = await request(client, send, email=inv["invitee_email"])
        result = await discover(client, token, full_name="Invited", **confirmation(inv))
        assert result.status_code == 500
        assert len(db.users.rows) == 1
        assert not db.members.rows
        assert db.family_invites.rows[0]["status"] == "pending"
        assert not db.email_links.rows[0]["used"]
        monkeypatch.setattr(email_links, "join_verified", original)
        retry = await discover(client, token, full_name="Invited", **confirmation(inv))
    assert retry.status_code == 200, retry.text
    assert len(db.members.rows) == 1


@pytest.mark.asyncio
async def test_consumed_link_cannot_repeat_a_confirmed_join():
    db, send, inv, _, client = setup()
    async with client:
        token = await request(client, send, email=inv["invitee_email"])
        assert (await discover(client, token, full_name="Invited", **confirmation(inv))).status_code == 200
        repeat = await discover(client, token, full_name="Invited", **confirmation(inv))
    assert repeat.status_code == 410
    assert len(db.members.rows) == 1


@pytest.mark.asyncio
async def test_discovered_invitation_cannot_bypass_owner_care_obligations():
    from test_email_links import stored_rows
    db, send, inv, user, client = setup()
    db.users.rows.append(copy.deepcopy(user))
    db.family_groups.rows.append({"id": "solo", "owner_user_id": user["id"]})
    db.members.rows.extend([
        {"id": "self", "user_id": user["id"], "owner_id": user["id"], "family_group_id": "solo"},
        {"id": "dependent", "owner_id": user["id"], "family_group_id": "solo"},
    ])
    db.reminders.rows.append({"id": "med", "member_id": "dependent", "owner_id": user["id"], "family_group_id": "solo"})
    async with client:
        token = await request(client, send, email=inv["invitee_email"])
        before = stored_rows(db)
        response = await discover(client, token, **confirmation(inv, "solo"))
    assert response.status_code == 409, response.text
    assert stored_rows(db) == before


@pytest.mark.asyncio
async def test_authentication_expiry_during_confirmation_cannot_join():
    db, send, inv, _, client = setup()
    async with client:
        token = await request(client, send, email=inv["invitee_email"])
        assert (await discover(client, token)).json()["needs_invitation_confirmation"]
        db.email_links.rows[0]["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
        result = await discover(client, token, full_name="Invited", **confirmation(inv))
    assert result.status_code == 410
    assert len(db.users.rows) == 1
    assert not db.members.rows
