"""Focused unit tests for the one-time Railway pre-deploy Silver/Gold activation script."""
import copy
import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

import sys
BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import tier_public_activation as tpa
from scripts import activate_public_silver_gold as script


SAMPLE_PRODUCTS = [
    {"tier": "gold", "period": "month", "store_identifier": "kinnship_gold:monthly",
     "entitlement_id": "entle98c63e0fc", "package_id": "gold_monthly"},
    {"tier": "gold", "period": "year", "store_identifier": "kinnship_gold:annual",
     "entitlement_id": "entle98c63e0fc", "package_id": "gold_annual"},
    {"tier": "silver", "period": "month", "store_identifier": "kinnship_silver:monthly",
     "entitlement_id": "entl7d6115f2fd", "package_id": "silver_monthly"},
    {"tier": "silver", "period": "year", "store_identifier": "kinnship_silver:annual",
     "entitlement_id": "entl7d6115f2fd", "package_id": "silver_annual"},
]


class _FakeCursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def limit(self, n):
        return _FakeCursor(self._docs[:n])

    def __aiter__(self):
        self._iter = iter(self._docs)
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration:
            raise StopAsyncIteration


class _FakeCollection:
    def __init__(self, initial=None):
        self.docs = [copy.deepcopy(d) for d in (initial or [])]

    def _matches(self, doc, filt):
        return all(doc.get(k) == v for k, v in filt.items())

    async def find_one(self, filt):
        for d in self.docs:
            if self._matches(d, filt):
                return copy.deepcopy(d)
        return None

    def find(self, filt):
        return _FakeCursor([copy.deepcopy(d) for d in self.docs if self._matches(d, filt)])

    async def insert_one(self, doc):
        self.docs.append(copy.deepcopy(doc))

    async def update_one(self, filt, update, upsert=False):
        for d in self.docs:
            if self._matches(d, filt):
                for k, v in (update.get("$inc") or {}).items():
                    d[k] = d.get(k, 0) + v
                return
        if upsert:
            doc = dict(filt)
            for k, v in (update.get("$inc") or {}).items():
                doc[k] = v
            self.docs.append(doc)


class _FakeDB:
    def __init__(self, policies=None, clock_epoch=4):
        self.billing_policy_state = _FakeCollection(policies)
        self.billing_activation_clock = _FakeCollection([{"_id": tpa.CLOCK_ID, "epoch": clock_epoch}])


def _sandbox_doc():
    return {
        "_id": "silver_gold_sandbox_v1",
        "id": "silver_gold_sandbox_v1",
        "environment": "sandbox",
        "revision": 1,
        "state": "active",
        "offering_id": "silver_gold_v1",
        "products": copy.deepcopy(SAMPLE_PRODUCTS),
    }


def _configure_prod_env(monkeypatch, *, public_enabled=True):
    monkeypatch.setenv("GOOGLE_BILLING_ISOLATED_SANDBOX_ENABLED", "true")
    monkeypatch.setenv("GOOGLE_BILLING_ENVIRONMENT", "production")
    monkeypatch.setenv("SILVER_GOLD_BILLING_ENABLED", "true")
    monkeypatch.setenv("GOOGLE_BILLING_ENABLED", "true")
    monkeypatch.setenv("GOOGLE_BILLING_PURCHASES_ENABLED", "true")
    monkeypatch.setenv("GOOGLE_BILLING_RECONCILIATION_ENABLED", "true")
    monkeypatch.setenv("GOOGLE_BILLING_ORIGINAL_OWNER_CONFIRMED", "true")
    monkeypatch.setenv("SILVER_GOLD_PUBLIC_PURCHASES_ENABLED", "true" if public_enabled else "false")
    for k in (
        "REVENUECAT_PROJECT_ID", "REVENUECAT_GOOGLE_APP_ID",
        "REVENUECAT_SECRET_API_KEY", "REVENUECAT_ENTITLEMENT_ID",
        "GOOGLE_MONTHLY_PRODUCT", "GOOGLE_ANNUAL_PRODUCT",
    ):
        monkeypatch.setenv(k, "test-configured")


def test_railway_json_wires_predeploy_command():
    cfg = json.loads((BACKEND_DIR / "railway.json").read_text())
    assert cfg["deploy"]["preDeployCommand"] == "python3 scripts/activate_public_silver_gold.py"


@pytest.mark.asyncio
async def test_noop_when_digest_unset_never_connects_to_mongo(monkeypatch):
    monkeypatch.delenv(script.DIGEST_ENV, raising=False)
    monkeypatch.delenv("MONGO_URL", raising=False)
    monkeypatch.delenv("DB_NAME", raising=False)
    called = False

    def _boom(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("Should not connect to MongoDB when digest is unset")

    monkeypatch.setattr(script, "AsyncIOMotorClient", _boom)
    assert await script._run_from_env() == 0
    assert called is False


@pytest.mark.asyncio
async def test_fails_safely_on_malformed_digest(monkeypatch):
    monkeypatch.setenv(script.DIGEST_ENV, "not-a-valid-sha256")
    assert await script._run_from_env() == 1


@pytest.mark.asyncio
async def test_fails_safely_when_public_purchases_flag_disabled(monkeypatch):
    _configure_prod_env(monkeypatch, public_enabled=False)
    db = _FakeDB(policies=[_sandbox_doc()])
    payload = {
        "expected_revision": 0,
        "offering_id": "silver_gold_v1",
        "state": "active",
        "products": copy.deepcopy(SAMPLE_PRODUCTS),
    }
    plan = await tpa.preview(db, payload)
    assert plan["ready_to_apply"] is False

    rc = await script.run_activation(db, plan["digest"])
    assert rc == 1
    assert await db.billing_policy_state.find_one({"id": tpa.POLICY_ID}) is None


@pytest.mark.asyncio
async def test_fails_safely_on_digest_mismatch(monkeypatch):
    _configure_prod_env(monkeypatch, public_enabled=True)
    db = _FakeDB(policies=[_sandbox_doc()])

    rc = await script.run_activation(db, "0" * 64)
    assert rc == 1
    assert await db.billing_policy_state.find_one({"id": tpa.POLICY_ID}) is None


@pytest.mark.asyncio
async def test_applies_once_and_is_idempotent_preserving_original_cutoff(monkeypatch):
    _configure_prod_env(monkeypatch, public_enabled=True)
    db = _FakeDB(policies=[_sandbox_doc()], clock_epoch=4)

    # Stub family_write_fence.run to execute the transactional callback directly against FakeDB
    async def _fake_run(_db, _fids, fn):
        return await fn(_db)

    monkeypatch.setattr(tpa.fw, "run", _fake_run)

    payload = {
        "expected_revision": 0,
        "offering_id": "silver_gold_v1",
        "state": "active",
        "products": copy.deepcopy(SAMPLE_PRODUCTS),
    }
    plan = await tpa.preview(db, payload)
    assert plan["ready_to_apply"] is True

    # First run applies silver_gold_v1
    rc1 = await script.run_activation(db, plan["digest"])
    assert rc1 == 0
    saved = await db.billing_policy_state.find_one({"id": tpa.POLICY_ID})
    assert saved is not None
    assert saved["revision"] == 1
    assert saved["admission"] == "public"
    assert saved["environment"] == "production"
    assert saved["state"] == "active"
    assert saved["activation_epoch"] == 5
    original_cutoff = saved["activation_at"]

    # Second run with the same digest is an idempotent no-op and preserves the original cutoff
    apply_spy = AsyncMock(wraps=tpa.apply)
    monkeypatch.setattr(tpa, "apply", apply_spy)
    rc2 = await script.run_activation(db, plan["digest"])
    assert rc2 == 0
    apply_spy.assert_not_called()
    saved_after = await db.billing_policy_state.find_one({"id": tpa.POLICY_ID})
    assert saved_after["activation_at"] == original_cutoff
    assert saved_after["activation_epoch"] == 5
    assert saved_after["revision"] == 1


@pytest.mark.asyncio
async def test_refuses_second_activation_with_different_digest(monkeypatch):
    _configure_prod_env(monkeypatch, public_enabled=True)
    existing_cutoff = datetime(2026, 12, 10, 18, 0, 0, tzinfo=timezone.utc)
    existing_public = {
        "_id": tpa.POLICY_ID,
        "id": tpa.POLICY_ID,
        "admission": "public",
        "environment": "production",
        "state": "active",
        "revision": 1,
        "activation_at": existing_cutoff,
        "activation_epoch": 5,
        "offering_id": "silver_gold_v1",
        "products": copy.deepcopy(SAMPLE_PRODUCTS),
        "plan_digest": "a" * 64,
        "request_digest": "b" * 64,
    }
    db = _FakeDB(policies=[_sandbox_doc(), existing_public], clock_epoch=5)

    rc = await script.run_activation(db, "c" * 64)
    assert rc == 1
    still = await db.billing_policy_state.find_one({"id": tpa.POLICY_ID})
    assert still["plan_digest"] == "a" * 64
    assert still["activation_at"] == existing_cutoff
    assert still["revision"] == 1
