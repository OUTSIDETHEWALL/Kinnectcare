"""Focused diagnostics regressions. No production connections or store writes."""
import asyncio
import logging
import pathlib
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import geocoding
import google_billing as google
import tier_billing_runtime as tiers
from test_google_billing import config, db, RUN_MONGO, snapshot, local_replica


def test_transport_redacts_geocoding_url(caplog):
    with caplog.at_level(logging.INFO, logger="httpx"):
        logging.getLogger("httpx").info(
            'HTTP Request: GET %s "HTTP/1.1 200 OK"',
            "https://maps.googleapis.com/maps/api/geocode/json?latlng=12.345,67.890&key=synthetic-secret",
        )
    assert "HTTP/1.1 200 OK" in caplog.text
    assert "URL redacted" in caplog.text
    assert "synthetic-secret" not in caplog.text
    assert "12.345" not in caplog.text


@pytest.mark.asyncio
async def test_geocoding_exception_does_not_log_request_secrets(monkeypatch, caplog):
    monkeypatch.setattr(geocoding, "_GOOGLE_KEY", "synthetic-secret")
    request = httpx.Request("GET", "https://maps.googleapis.com/?key=synthetic-secret")
    class Client:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def get(self, url):
            raise httpx.ConnectError("private-coordinate synthetic-secret", request=request)
    monkeypatch.setattr(geocoding.httpx, "AsyncClient", lambda **kwargs: Client())
    result, _ = await geocoding._call_google(12.345, 67.890)
    assert result is None
    assert "ConnectError" in caplog.text
    assert "synthetic-secret" not in caplog.text
    assert "private-coordinate" not in caplog.text


@RUN_MONGO
@pytest.mark.asyncio
@pytest.mark.parametrize("failure_stage", ["family_context", "provider_snapshot"])
async def test_reconciliation_logs_stage_without_weakening_failure(
    db, config, monkeypatch, caplog, failure_stage,
):
    grant, _ = google.projection(config, "opaque-id", *snapshot())
    stripe = {"status": "active", "stripe_subscription_id": "synthetic-legacy"}
    await db.users.update_one({"id": "buyer"}, {"$set": {
        "google_subscription": grant, "subscription": stripe,
    }})
    before = await db.users.find_one({"id": "buyer"})
    timeout = HTTPException(503, "Family operation timed out; check its status before retrying.")
    context = AsyncMock(side_effect=timeout if failure_stage == "family_context" else None,
                        return_value=None)
    monkeypatch.setattr(tiers, "verification_context", context)
    provider = SimpleNamespace(snapshot=AsyncMock(side_effect=TimeoutError("secret user@example.invalid")))
    with caplog.at_level(logging.WARNING), pytest.raises(HTTPException) as error:
        await google.reconcile(db, "buyer", provider)
    assert error.value.status_code == 503
    assert f"stage={failure_stage}" in caplog.text
    assert ("reason=family_transaction_timeout" if failure_stage == "family_context"
            else "reason=deadline") in caplog.text
    assert "secret" not in caplog.text and "user@" not in caplog.text
    saved = await db.users.find_one({"id": "buyer"})
    assert saved["google_subscription"] == before["google_subscription"]
    assert saved["subscription"] == stripe
    assert not saved.get("google_billing_lock")
    assert saved["google_billing_retry_after"] > google.now()
    if failure_stage == "family_context":
        provider.snapshot.assert_not_called()


@RUN_MONGO
@pytest.mark.asyncio
async def test_real_transaction_timeout_is_reported_and_aborted(db, caplog):
    import family_write_fence as fw
    await db.family_groups.insert_one({"id": "family"})
    async def blocked(tx):
        await tx.users.update_one({"id": "buyer"}, {"$set": {"must_not_commit": True}})
        await asyncio.sleep(1)
    blocked.__module__ = "tier_billing_runtime"
    with caplog.at_level(logging.WARNING), pytest.raises(HTTPException) as error:
        await fw.run(db, ["family"], blocked, timeout=0.05)
    assert error.value.status_code == 503
    assert error.value.detail == "Family operation timed out; check its status before retrying."
    assert "billing_family_transaction_timeout caller=tier_billing_runtime deadline_ms=50" in caplog.text
    assert "must_not_commit" not in await db.users.find_one({"id": "buyer"})
    assert "family_write_epoch" not in await db.family_groups.find_one({"id": "family"})
