---
name: SOS historical last-known location policy
description: Owner-approved 60-second pre-SOS evidence window and release acceptance boundary.
---

Authorized subject-specific GPS captured up to 60 seconds before SOS creation
may be retained as historical emergency evidence. Preserve its actual capture
time and label pre-SOS evidence **Last known location**, not an exact
emergency-time fix. Apply the same window and authority checks at submission,
storage, projection and rendering. Never backfill resolved history from current
GPS or delay SOS delivery for GPS.

**Why:** The owner explicitly approved this bounded policy after physical
acceptance exposed a short stationary SOS with only a recent pre-trigger fix.

**How to apply:** Test the real short-incident/legacy-generation scenario and
both window boundaries, concurrent withdrawal and resolved-record protection.
Do not declare acceptance from passing unit tests; backend release, compatible
OTA and physical-phone acceptance remain separately authorized steps.
