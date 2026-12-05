"""Local-only rehearsal CLI. No production connection option is provided.

python backend/prepare_billing_cohort.py --uri mongodb://127.0.0.1:PORT/?replicaSet=rs0 \
    --database disposable_billing_review --proposal reviewed-proposal.json

Default is READ-ONLY preview. --apply additionally requires --confirm DIGEST.
Production execution requires a separately authorized operational procedure.
"""
import argparse
import asyncio
import json
from urllib.parse import urlsplit

from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

import tier_billing_activation as activation


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uri", required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--proposal", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm")
    args = parser.parse_args()
    address = urlsplit(args.uri)
    if (address.scheme != "mongodb" or address.hostname != "127.0.0.1"
            or address.username or address.password or "," in address.netloc
            or not args.database.startswith("disposable_")):
        parser.error("Only credential-free loopback MongoDB and disposable_ databases are permitted")
    with open(args.proposal, encoding="utf-8") as source:
        request = json.load(source)
    client = AsyncIOMotorClient(args.uri, tz_aware=True, serverSelectionTimeoutMS=3000)
    try:
        if args.apply:
            result = await activation.apply(client[args.database], request, confirmed_digest=args.confirm)
        else:
            result = await activation.preview(client[args.database], request)
        print(json.dumps(result, sort_keys=True))
    except HTTPException as error:
        print(json.dumps({"status": error.status_code, "detail": error.detail}))
        raise SystemExit(1) from None
    finally:
        client.close()


if __name__ == "__main__":
    asyncio.run(main())
