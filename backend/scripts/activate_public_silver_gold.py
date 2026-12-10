"""One-time, digest-gated Railway pre-deploy activation for silver_gold_v1.

Disabled by default: exits 0 immediately without connecting to MongoDB unless
SILVER_GOLD_PUBLIC_ACTIVATION_DIGEST is set to the exact 64-char SHA-256
preview digest produced by tier_public_activation.preview().

Safety invariants:
- No HTTP endpoint; runs only inside Railway's authenticated pre-deploy step.
- Never prints or exports database credentials or secrets.
- Refuses to apply if ready_to_apply is False (e.g. public flag disabled).
- Refuses to apply if the live preview digest does not match verbatim.
- Idempotent on re-run with the same applied digest; refuses to overwrite or
  create a second activation if silver_gold_v1 already exists with another
  digest, preserving the original immutable grandfathering cutoff.
"""
import asyncio
import json
import os
import re
import sys
from pathlib import Path

from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import tier_public_activation as tpa  # noqa: E402

DIGEST_ENV = "SILVER_GOLD_PUBLIC_ACTIVATION_DIGEST"
SANDBOX_POLICY_ID = "silver_gold_sandbox_v1"
HEX_64_RE = re.compile(r"^[0-9a-f]{64}$")


async def run_activation(db, configured_digest: str) -> int:
    existing = await db.billing_policy_state.find_one({"id": tpa.POLICY_ID})
    if existing is not None:
        if existing.get("plan_digest") == configured_digest:
            print(json.dumps({
                "event": "billing_activation_already_applied",
                "policy_id": tpa.POLICY_ID,
                "revision": existing.get("revision"),
                "activation_at": str(existing.get("activation_at")),
                "activation_epoch": existing.get("activation_epoch"),
            }))
            return 0
        print(
            "[billing-activation] REFUSED: silver_gold_v1 already exists with a "
            f"different digest (revision={existing.get('revision')}, "
            f"activation_at={existing.get('activation_at')}). "
            "This one-time script will not overwrite or create a second activation.",
            file=sys.stderr,
        )
        return 1

    sandbox = await db.billing_policy_state.find_one({"id": SANDBOX_POLICY_ID})
    if not sandbox or not sandbox.get("offering_id") or not sandbox.get("products"):
        print(
            "[billing-activation] REFUSED: silver_gold_sandbox_v1 catalog source is missing.",
            file=sys.stderr,
        )
        return 1

    payload = {
        "expected_revision": 0,
        "offering_id": sandbox["offering_id"],
        "state": "active",
        "products": sandbox["products"],
    }

    try:
        plan = await tpa.preview(db, payload)
    except HTTPException as exc:
        print(
            f"[billing-activation] REFUSED: preview failed ({exc.status_code}): {exc.detail}",
            file=sys.stderr,
        )
        return 1

    if not plan.get("ready_to_apply"):
        print(
            "[billing-activation] REFUSED: preview reports ready_to_apply=False "
            "(ensure SILVER_GOLD_PUBLIC_PURCHASES_ENABLED=true and all production billing flags are set).",
            file=sys.stderr,
        )
        return 1

    if plan.get("digest") != configured_digest:
        print(
            "[billing-activation] REFUSED: preview digest mismatch. "
            f"expected={configured_digest} actual={plan.get('digest')}",
            file=sys.stderr,
        )
        return 1

    try:
        result = await tpa.apply(db, payload, confirmed_digest=configured_digest)
    except HTTPException as exc:
        print(
            f"[billing-activation] REFUSED: apply failed ({exc.status_code}): {exc.detail}",
            file=sys.stderr,
        )
        return 1

    print(json.dumps({
        "event": "billing_activation_applied",
        "policy_id": tpa.POLICY_ID,
        "already_applied": result.get("already_applied"),
        "revision": result.get("revision"),
        "activation_at": str(result.get("activation_at")),
    }))
    return 0


async def _run_from_env() -> int:
    configured_digest = os.getenv(DIGEST_ENV, "").strip()
    if not configured_digest:
        print(f"[billing-activation] {DIGEST_ENV} not set; skipping.")
        return 0

    if not HEX_64_RE.fullmatch(configured_digest):
        print(
            f"[billing-activation] REFUSED: {DIGEST_ENV} must be a 64-character lowercase hex SHA-256 digest.",
            file=sys.stderr,
        )
        return 1

    mongo_url = os.getenv("MONGO_URL", "").strip()
    db_name = os.getenv("DB_NAME", "").strip()
    if not mongo_url or not db_name:
        print(
            "[billing-activation] REFUSED: MONGO_URL and DB_NAME must be configured in the runtime environment.",
            file=sys.stderr,
        )
        return 1

    client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=15000)
    try:
        db = client[db_name]
        return await run_activation(db, configured_digest)
    finally:
        client.close()


def main() -> int:
    return asyncio.run(_run_from_env())


if __name__ == "__main__":
    raise SystemExit(main())
