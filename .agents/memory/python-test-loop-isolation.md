---
name: Python test loop isolation
description: Preserve ambient loops and distinguish offline checks from live database integration tests.
---

New async scenario tests must own and close their loop without clearing the
process's ambient event loop.

**Why:** On Python 3.12, asyncio.run() clears the selected default loop. Tests
that pass alone can then break unchanged legacy synchronous tests that use
get_event_loop(), purely because they execute earlier in the full suite.

**How to apply:** Use asyncio.Runner with an explicit new_event_loop factory
for new synchronous wrappers around async scenarios. Verify both focused and
full-suite execution; do not refactor unrelated legacy tests to hide new test
isolation failures.

## Offline versus live verification

Inspect a legacy suite's fixtures and resource setup before adding it to an
offline release check. A temporary database name does not make a test offline
or authorize database writes/drop operations.

**Why:** Expanding a focused check with a historical integration suite can
silently introduce real database connections and teardown writes, then stall
verification when the service is unavailable.

**How to apply:** Keep mocked endpoint/helper checks separate from explicitly
authorized live integration acceptance. Report unavailable integration checks
as unverified, not as passing and not as a product regression.

Apply a non-loopback socket prohibition before collection when assembling a
new test batch, not merely inside selected test fixtures. Inspect each added
suite's setup first: historical SOS HTTP suites can submit real requests using
embedded credentials even when their names look like offline regressions.
An unauthorized response is an incident to disclose, not valid test evidence.

## Repairing obsolete safety fixtures

Repair permission-test fixtures at the storage/session boundary, not by bypassing
the application's transaction or fresh-authorization helpers. Supply authoritative
account/family records and preserve the original safety assertions.

**Why:** Older fixtures could fail before their intended assertions because they
modeled members but not current accounts, or lacked rollback-capable sessions.
An earlier authorization guard can also require moving failure injection to the
actual conditional write the test intends to exercise.

**How to apply:** Reuse the existing offline transaction adapter for logical
assertions, explicitly model the failed write, and keep real-Mongo conflict/race
coverage separate. A transaction fake is not evidence of database isolation.
