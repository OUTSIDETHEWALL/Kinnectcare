"""No live provider/DB: enforce checkout retirement, not subscriber retirement."""
import ast
import asyncio
import copy
import os
from pathlib import Path
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import Depends, FastAPI, HTTPException, Request

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "kinnship_test")
os.environ.setdefault("JWT_SECRET", "isolated-checkout-retirement-test-secret")
with patch("motor.motor_asyncio.AsyncIOMotorClient", MagicMock()):
    import server


@pytest.fixture
def retired_app(monkeypatch):
    assert Path(server.__file__).resolve() == BACKEND / "server.py"
    create = AsyncMock(side_effect=AssertionError("Checkout must never be created"))
    reconcile = AsyncMock(side_effect=AssertionError("No entitlement write on checkout denial"))
    monkeypatch.setattr(server.billing, "create_checkout_session", create)
    monkeypatch.setattr(server.billing, "get_member_limit_for_group", reconcile)
    monkeypatch.setattr(server, "_billing_required", MagicMock(side_effect=AssertionError("No Stripe setup needed")))
    monkeypatch.setattr(server, "db", MagicMock())
    app = FastAPI()
    route = next(r for r in server.api_router.routes if r.path.endswith("/billing/checkout-session"))
    # Rebind the real endpoint to this isolated app so its auth dependency
    # override belongs to this app, not the production router's provider.
    app.add_api_route(route.path, server.billing_checkout_session, methods=["POST"])
    account = {
        "id": "synthetic-owner", "family_group_id": "synthetic-family",
        "subscription": {"plan": "free"}, "billing_grandfather_v1": {"eligible": True},
    }

    async def auth(request: Request):
        if request.headers.get("authorization") != "Bearer synthetic-only":
            raise HTTPException(401, "Unauthorized")
        return account

    app.dependency_overrides[server.get_current_user] = auth
    yield app, route.path, account, create, reconcile
    create.assert_not_awaited()
    reconcile.assert_not_awaited()
    assert server.db.mock_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("interval", ["month", "year"])
@pytest.mark.parametrize("claimed_platform", ["android", "web", "ios", ""])
async def test_valid_direct_requests_cannot_bypass_retirement(retired_app, interval, claimed_platform):
    app, path, account, create, reconcile = retired_app
    before = copy.deepcopy(account)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://synthetic") as client:
        response = await client.post(
            path, headers={"authorization": "Bearer synthetic-only", "x-platform": claimed_platform},
            json={"interval": interval, "success_url": "kinnship://upgrade", "platform": claimed_platform},
        )
    assert response.status_code == 410
    assert isinstance(response.json()["detail"], str)
    assert "Existing subscriptions" in response.json()["detail"]
    assert "checkout_url" not in response.json()
    assert account == before
    create.assert_not_awaited()
    reconcile.assert_not_awaited()


@pytest.mark.asyncio
async def test_concurrent_retries_never_create_billing_state(retired_app):
    app, path, account, create, reconcile = retired_app
    account["subscription"] = {
        "plan": "family_plan", "status": "active", "cancel_at_period_end": True,
        "current_period_end": "2026-12-11T00:00:00Z",
    }
    before = copy.deepcopy(account)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://synthetic") as client:
        replies = await asyncio.gather(*[
            client.post(path, headers={"authorization": "Bearer synthetic-only"}, json={"interval": "month"})
            for _ in range(12)
        ])
    assert all(r.status_code == 410 for r in replies)
    assert account == before
    create.assert_not_awaited()
    reconcile.assert_not_awaited()


@pytest.mark.asyncio
async def test_retired_route_preserves_authentication(retired_app):
    app, path, _, create, _ = retired_app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://synthetic") as client:
        response = await client.post(path, json={"interval": "month"})
    assert response.status_code == 401
    create.assert_not_awaited()


@pytest.mark.asyncio
async def test_alternate_entrypoint_has_identical_authenticated_denial():
    source = ast.parse((BACKEND.parent / "server.py").read_text())
    node = next(n for n in source.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "billing_checkout_session")
    assert any(
        isinstance(default, ast.Call) and isinstance(default.func, ast.Name)
        and default.func.id == "Depends"
        and any(isinstance(arg, ast.Name) and arg.id == "get_current_user" for arg in default.args)
        for default in node.args.defaults
    )
    # Execute the actual alternate handler alone: no import of stale DB/provider
    # globals can mask an accidental call to checkout/entitlement machinery.
    module = ast.Module(body=[node], type_ignores=[])
    node.decorator_list = []
    namespace = {
        "Depends": Depends, "get_current_user": lambda: None,
        "HTTPException": HTTPException, "CheckoutRequest": object,
    }
    exec(compile(ast.fix_missing_locations(module), "legacy-retired-checkout", "exec"), namespace)
    with pytest.raises(HTTPException) as error:
        await namespace["billing_checkout_session"](object(), {})
    assert error.value.status_code == 410
    assert isinstance(error.value.detail, str)
