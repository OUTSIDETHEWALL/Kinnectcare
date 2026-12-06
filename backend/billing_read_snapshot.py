"""Read-only billing snapshots, without contending with SOS family fences."""
import asyncio

from fastapi import HTTPException
from pymongo.read_concern import ReadConcern

import family_write_fence as fw


class Collection:
    def __init__(self, collection, session):
        self.collection, self.session = collection, session

    def __getattr__(self, name):
        if name not in ("find", "find_one", "count_documents", "distinct"):
            raise RuntimeError("A billing read snapshot cannot write")
        method = getattr(self.collection, name)
        return lambda *args, **kwargs: method(*args, **kwargs, session=self.session)


class Snapshot:
    def __init__(self, db, session, families):
        self.db, self.session = db, session
        self.read_families = frozenset(families)

    def __getattr__(self, name):
        return Collection(self.db[name], self.session)


async def run(db, families, action):
    if isinstance(db, fw.SessionDatabase):
        if not set(families) <= db.families:
            raise RuntimeError("Read scope is outside the caller's family transaction")
        return await action(db)
    if isinstance(db, Snapshot):
        if not set(families) <= db.read_families:
            raise RuntimeError("Read scope changed")
        return await action(db)
    try:
        async with asyncio.timeout(2):
            async with await db.client.start_session() as session:
                async with session.start_transaction(read_concern=ReadConcern("snapshot")):
                    return await action(Snapshot(db, session, families))
    except TimeoutError as error:
        raise HTTPException(503, "Billing access verification timed out") from error
