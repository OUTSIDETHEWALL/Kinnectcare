"""Isolated date-based medication refill reminder scheduler and helpers.

Completely separate from `med_scheduler.py` (dose scheduling and missed-dose
escalation) and `med_notifications`.

Design guarantees:
- Additive opt-in only: reminders with `refill_enabled != True` are ignored.
  Legacy `days_supply` / `run_out_at` fields are never auto-activated.
- Default notification time is 9:00 AM in the member's local timezone
  (evaluated with `ZoneInfo` and `fold=0` for DST consistency).
- Quiet hours are respected by deferring delivery until quiet hours end
  rather than silently dropping the refill reminder.
- One advance notification per recipient per `refill_cycle_id`.
- Durable outbox (`refill_cycles` + `refill_deliveries`) with conditional
  atomic send ownership (`pending` -> `sending` -> `accepted` / `failed` /
  `unknown` / `suppressed`). External push calls never run inside a retryable
  MongoDB transaction.
- Confirmed transient rejections (HTTP 429/5xx, `MessageRateExceeded`) retry
  with bounded exponential backoff; ambiguous/uncertain sends transition to
  terminal `unknown` instead of risking duplicate delivery.
- Before claiming any send, current family membership, reminder active state,
  cycle identity, and caregiver opt-in are revalidated inside a family fence.
"""

import asyncio
import hashlib
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

import family_write_fence as fw

logger = logging.getLogger(__name__)

ALLOWED_ADVANCE_DAYS = frozenset({3, 5, 7, 14})
DEFAULT_ADVANCE_DAYS = 7
DEFAULT_NOTIFY_HOUR = 9
DEFAULT_NOTIFY_MINUTE = 0

CADENCE_SECONDS = 300  # 5-minute polling cadence
SEND_TIMEOUT_SECONDS = 20
QUIET_HOURS_DEFER_SECONDS = 900  # Re-check every 15 minutes during quiet hours
MAX_RETRY_ATTEMPTS = 5
RETRY_BACKOFF_SECONDS = (60, 300, 900, 1800, 3600)


def as_utc(value: Any) -> Optional[datetime]:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def parse_iso_date(value: Any) -> Optional[date]:
    if not isinstance(value, str) or len(value) != 10:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def resolve_zoneinfo(tz_name: Optional[str]) -> ZoneInfo:
    if isinstance(tz_name, str) and tz_name.strip():
        try:
            return ZoneInfo(tz_name.strip())
        except ZoneInfoNotFoundError:
            pass
    return ZoneInfo("UTC")


def token_fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def validate_refill_config(
    *,
    category: str,
    refill_enabled: bool,
    next_refill_date: Optional[str],
    refill_reminder_days: Optional[int],
    notify_caregivers_on_refill: Optional[bool],
) -> Dict[str, Any]:
    """Validate and normalize refill fields for create/update endpoints."""
    if not refill_enabled:
        return {
            "refill_enabled": False,
            "next_refill_date": None if next_refill_date in (None, "") else _require_valid_date(next_refill_date),
            "refill_reminder_days": _validate_optional_days(refill_reminder_days),
            "notify_caregivers_on_refill": bool(notify_caregivers_on_refill) if notify_caregivers_on_refill is not None else False,
        }

    if category != "medication":
        raise HTTPException(
            status_code=400,
            detail="Refill reminders are only supported for medications.",
        )

    valid_date = _require_valid_date(next_refill_date)
    days = DEFAULT_ADVANCE_DAYS if refill_reminder_days is None else refill_reminder_days
    if days not in ALLOWED_ADVANCE_DAYS:
        raise HTTPException(
            status_code=400,
            detail="refill_reminder_days must be one of 3, 5, 7, or 14.",
        )

    # When enabling a refill reminder without explicitly passing caregiver
    # preference, caregiver notifications default to enabled per approved spec.
    notify_caregivers = True if notify_caregivers_on_refill is None else bool(notify_caregivers_on_refill)
    return {
        "refill_enabled": True,
        "next_refill_date": valid_date,
        "refill_reminder_days": int(days),
        "notify_caregivers_on_refill": notify_caregivers,
    }


def _require_valid_date(value: Optional[str]) -> str:
    parsed = parse_iso_date(value)
    if parsed is None:
        raise HTTPException(
            status_code=400,
            detail="next_refill_date must be a valid YYYY-MM-DD date.",
        )
    return parsed.isoformat()


def _validate_optional_days(value: Optional[int]) -> Optional[int]:
    if value is None:
        return None
    if value not in ALLOWED_ADVANCE_DAYS:
        raise HTTPException(
            status_code=400,
            detail="refill_reminder_days must be one of 3, 5, 7, or 14.",
        )
    return int(value)


def compute_due_window(
    reminder: Dict[str, Any],
    tz_name: Optional[str],
    now_utc: datetime,
) -> Optional[Dict[str, Any]]:
    """Return due metadata when a medication refill reminder has reached 9:00 AM
    local time on or after `(next_refill_date - refill_reminder_days)`.

    Returns None if refill reminders are disabled, invalid, or not yet due.
    """
    if reminder.get("category") != "medication":
        return None
    if reminder.get("refill_enabled") is not True:
        return None

    target_date = parse_iso_date(reminder.get("next_refill_date"))
    advance_days = reminder.get("refill_reminder_days")
    if target_date is None or advance_days not in ALLOWED_ADVANCE_DAYS:
        return None

    tz = resolve_zoneinfo(tz_name)
    notify_date = target_date - timedelta(days=int(advance_days))
    notify_local = datetime(
        notify_date.year,
        notify_date.month,
        notify_date.day,
        DEFAULT_NOTIFY_HOUR,
        DEFAULT_NOTIFY_MINUTE,
        0,
        tzinfo=tz,
        fold=0,
    )
    notify_utc = notify_local.astimezone(timezone.utc)
    if now_utc < notify_utc:
        return None

    local_today = now_utc.astimezone(tz).date()
    days_until = (target_date - local_today).days
    return {
        "target_date": target_date.isoformat(),
        "notify_date": notify_date.isoformat(),
        "notify_at_utc": notify_utc,
        "days_until": days_until,
        "timezone": tz.key,
        "advance_days": int(advance_days),
        "cycle_id": int(reminder.get("refill_cycle_id") or 0),
    }


def _format_refill_copy(member_name: str, med_title: str, days_until: int, target_date: str) -> Tuple[str, str]:
    title = f"💊 Refill reminder: {med_title}"
    if days_until < 0:
        overdue = abs(days_until)
        day_word = "day" if overdue == 1 else "days"
        body = f"{member_name}'s {med_title} refill is overdue by {overdue} {day_word} (due {target_date})."
    elif days_until == 0:
        body = f"{member_name}'s {med_title} refill is due today ({target_date})."
    elif days_until == 1:
        body = f"{member_name}'s {med_title} refill is due tomorrow ({target_date})."
    else:
        body = f"{member_name}'s {med_title} refill is due in {days_until} days ({target_date})."
    return title, body


async def ensure_indexes(db) -> None:
    """Create durability and lookup indexes for refill scheduling.

    Must succeed before the refill worker starts.
    """
    await db.refill_cycles.create_index(
        [("family_group_id", 1), ("reminder_id", 1), ("refill_cycle_id", 1)],
        unique=True,
        name="uniq_refill_cycle",
    )
    await db.refill_deliveries.create_index(
        [("state", 1), ("retry_at", 1)],
        name="refill_delivery_ready",
    )
    await db.refill_deliveries.create_index(
        [("reminder_id", 1), ("refill_cycle_id", 1)],
        name="refill_delivery_reminder_cycle",
    )


async def _authorized_recipients(
    tx,
    *,
    gid: str,
    member: Dict[str, Any],
    notify_caregivers: bool,
) -> List[Dict[str, Any]]:
    """Return authorized users in `gid` for this refill reminder.

    - Patient (`member.user_id`, if currently in `gid`) is always eligible.
    - Other users currently in `gid` (authorized caregivers) are included
      only when `notify_caregivers` is True.
    """
    patient_user_id = member.get("user_id")
    if notify_caregivers:
        users = await tx.users.find({"family_group_id": gid}, {"_id": 0}).to_list(200)
        return users
    if not patient_user_id:
        return []
    patient = await tx.users.find_one({"id": patient_user_id, "family_group_id": gid}, {"_id": 0})
    return [patient] if patient else []


async def _resolve_member_timezone(tx, gid: str, member: Dict[str, Any]) -> str:
    if member.get("user_id"):
        patient = await tx.users.find_one(
            {"id": member["user_id"], "family_group_id": gid},
            {"_id": 0, "timezone": 1},
        )
        if patient and patient.get("timezone"):
            return patient["timezone"]
    owner = await tx.users.find_one(
        {"id": member.get("owner_id"), "family_group_id": gid},
        {"_id": 0, "timezone": 1},
    )
    if owner and owner.get("timezone"):
        return owner["timezone"]
    return "UTC"


async def record_due_refill(db, reminder_id: str, gid: str, now: datetime) -> int:
    """Create the durable cycle record, alert, and per-device delivery outbox rows
    for a due refill reminder inside a family-fenced transaction.
    """
    async def record(tx):
        rem = await tx.reminders.find_one(
            {"id": reminder_id, "family_group_id": gid, "category": "medication", "refill_enabled": True},
            {"_id": 0},
        )
        if not rem:
            return 0
        member = await tx.members.find_one(
            {"id": rem["member_id"], "family_group_id": gid},
            {"_id": 0},
        )
        if not member:
            return 0
        # Ensure reminder owner is still in the family group (prevents stale
        # reminders after owner departure).
        owner = await tx.users.find_one(
            {"id": rem.get("owner_id"), "family_group_id": gid},
            {"_id": 0, "id": 1},
        )
        if not owner:
            return 0

        tz_name = await _resolve_member_timezone(tx, gid, member)
        due = compute_due_window(rem, tz_name, now)
        if due is None:
            return 0

        cycle_selector = {
            "family_group_id": gid,
            "reminder_id": reminder_id,
            "refill_cycle_id": due["cycle_id"],
        }
        if await tx.refill_cycles.find_one(cycle_selector, {"_id": 1}):
            return 0

        notify_caregivers = bool(rem.get("notify_caregivers_on_refill"))
        recipients = await _authorized_recipients(
            tx,
            gid=gid,
            member=member,
            notify_caregivers=notify_caregivers,
        )

        cycle_record_id = str(uuid4())
        alert_id = str(uuid4())
        title, body = _format_refill_copy(
            member["name"],
            rem["title"],
            due["days_until"],
            due["target_date"],
        )

        await tx.refill_cycles.insert_one({
            "_id": cycle_record_id,
            **cycle_selector,
            "member_id": member["id"],
            "alert_id": alert_id,
            "next_refill_date": due["target_date"],
            "refill_reminder_days": due["advance_days"],
            "notify_caregivers_on_refill": notify_caregivers,
            "created_at": now,
        })

        # Create a single alert with zero location data. When caregiver
        # notifications are disabled, scope alert visibility to the patient.
        await tx.alerts.insert_one({
            "id": alert_id,
            "owner_id": rem["owner_id"],
            "family_group_id": gid,
            "member_id": member["id"],
            "member_name": member["name"],
            "type": "medication_refill",
            "severity": "warning",
            "title": title,
            "message": body,
            "reminder_id": reminder_id,
            "refill_cycle_id": due["cycle_id"],
            "next_refill_date": due["target_date"],
            "patient_only_user_id": None if notify_caregivers else member.get("user_id"),
            "acknowledged": False,
            "resolved": False,
            "created_at": now,
        })

        seen_tokens = set()
        for user in recipients:
            for token in sorted(set(user.get("push_tokens") or [])):
                digest = token_fingerprint(token)
                if digest in seen_tokens:
                    continue
                seen_tokens.add(digest)
                await tx.refill_deliveries.insert_one({
                    "_id": f"{cycle_record_id}:{user['id']}:{digest}",
                    "cycle_record_id": cycle_record_id,
                    "alert_id": alert_id,
                    "family_group_id": gid,
                    "member_id": member["id"],
                    "reminder_id": reminder_id,
                    "refill_cycle_id": due["cycle_id"],
                    "next_refill_date": due["target_date"],
                    "refill_reminder_days": due["advance_days"],
                    "user_id": user["id"],
                    "token_hash": digest,
                    "state": "pending",
                    "retry_at": now,
                    "attempts": 0,
                    "created_at": now,
                })
        return 1

    try:
        return await fw.run(db, [gid], record)
    except DuplicateKeyError:
        return 0


async def suppress_reminder_deliveries(
    tx,
    *,
    gid: str,
    reminder_id: str,
    now: datetime,
    reason: str,
) -> None:
    """Suppress any pending refill deliveries and resolve open refill alerts
    for a medication when it is refilled, disabled, edited, or deleted.
    """
    await tx.refill_deliveries.update_many(
        {"family_group_id": gid, "reminder_id": reminder_id, "state": "pending"},
        {"$set": {"state": "suppressed", "suppressed_reason": reason, "completed_at": now}},
    )
    await tx.alerts.update_many(
        {
            "family_group_id": gid,
            "reminder_id": reminder_id,
            "type": "medication_refill",
            "resolved": {"$ne": True},
        },
        {"$set": {"resolved": True, "acknowledged": True, "resolved_at": now}},
    )


async def deliver_one(db, row: Dict[str, Any], *, now: datetime, send, quiet) -> None:
    """Conditionally claim and deliver a single refill push row.

    - Revalidates reminder, cycle, member, owner, and recipient inside a family
      fence before claiming `pending` -> `sending`.
    - Defers cleanly when recipient is in quiet hours (does not drop).
    - Never executes the external HTTP push inside a MongoDB transaction.
    - Retries confirmed transient rejections with backoff; marks uncertain
      outcomes terminal `unknown` so no duplicate push is sent.
    """
    gid = row["family_group_id"]
    attempt_id = str(uuid4())

    async def reserve(tx):
        saved = await tx.refill_deliveries.find_one({"_id": row["_id"]})
        if not saved or saved.get("state") != "pending":
            return None
        retry_at = as_utc(saved.get("retry_at"))
        if retry_at and retry_at > now:
            return None

        rem = await tx.reminders.find_one(
            {"id": row["reminder_id"], "family_group_id": gid, "category": "medication"},
            {"_id": 0},
        )
        member = await tx.members.find_one(
            {"id": row["member_id"], "family_group_id": gid},
            {"_id": 0},
        )
        owner = (
            await tx.users.find_one({"id": rem.get("owner_id"), "family_group_id": gid}, {"_id": 0, "id": 1})
            if rem
            else None
        )
        user = await tx.users.find_one(
            {"id": row["user_id"], "family_group_id": gid},
            {"_id": 0},
        )

        # Verify reminder is still active on the exact same cycle & schedule.
        stale = (
            not rem
            or not member
            or not owner
            or not user
            or rem.get("refill_enabled") is not True
            or int(rem.get("refill_cycle_id") or 0) != int(row.get("refill_cycle_id") or 0)
            or rem.get("next_refill_date") != row.get("next_refill_date")
            or rem.get("refill_reminder_days") != row.get("refill_reminder_days")
        )

        # Revalidate recipient authorization: must be the patient OR caregiver
        # notifications must still be enabled.
        if not stale:
            is_patient = member.get("user_id") == user["id"]
            if not is_patient and not bool(rem.get("notify_caregivers_on_refill")):
                stale = True

        matching_tokens = [] if (stale or not user) else [
            t for t in (user.get("push_tokens") or [])
            if token_fingerprint(t) == row["token_hash"]
        ]

        if stale or not matching_tokens:
            await tx.refill_deliveries.update_one(
                {"_id": row["_id"], "state": "pending"},
                {"$set": {"state": "suppressed", "completed_at": now}},
            )
            return None

        # Respect recipient quiet hours by deferring instead of dropping.
        if quiet(user):
            await tx.refill_deliveries.update_one(
                {"_id": row["_id"], "state": "pending"},
                {"$set": {"retry_at": now + timedelta(seconds=QUIET_HOURS_DEFER_SECONDS)}},
            )
            return None

        won = await tx.refill_deliveries.update_one(
            {"_id": row["_id"], "state": "pending", "retry_at": {"$lte": now}},
            {
                "$set": {"state": "sending", "attempt_id": attempt_id, "attempted_at": now},
                "$inc": {"attempts": 1},
            },
        )
        if not won.modified_count:
            return None

        tz_name = await _resolve_member_timezone(tx, gid, member)
        due = compute_due_window(rem, tz_name, now)
        days_until = due["days_until"] if due else 0
        title, body = _format_refill_copy(
            member["name"],
            rem["title"],
            days_until,
            row["next_refill_date"],
        )
        next_attempt = int(saved.get("attempts") or 0) + 1
        return matching_tokens[0], title, body, next_attempt

    try:
        reserved = await fw.run(db, [gid], reserve)
    except HTTPException as error:
        if error.status_code not in (401, 403, 409):
            raise
        await db.refill_deliveries.update_one(
            {"_id": row["_id"], "state": "pending"},
            {"$set": {"state": "suppressed", "completed_at": now}},
        )
        return

    if reserved is None:
        return

    token, title, body, attempt_num = reserved
    data = {
        "type": "medication_refill",
        "channelId": "meds_v2",
        "reminder_id": row["reminder_id"],
        "member_id": row["member_id"],
        "alert_id": row["alert_id"],
        "refill_cycle_id": row["refill_cycle_id"],
        "next_refill_date": row["next_refill_date"],
        "_source_tag": "medication:refill",
    }

    try:
        async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
            import deletion_delivery as dd

            result = await dd.run(
                db,
                lambda: send([token], title, body, data),
                user_ids=[row["user_id"]],
                data=data,
                suppressed={"transport_status": "no_valid_tokens"},
                operation_key=f"refill:{row['_id']}",
            )
    except Exception as error:
        logger.warning("Refill notification send uncertain: %s", type(error).__name__)
        result = {}

    state = "unknown"
    ticket_id = None
    dead_tokens = result.get("dead_tokens") or []
    tickets = result.get("tickets") or []
    transport = result.get("transport_status")
    http_status = result.get("http_status")

    if transport == "response_received" and len(tickets) == 1:
        ticket = tickets[0]
        if ticket.get("status") == "ok" and ticket.get("ticket_id"):
            state, ticket_id = "accepted", ticket["ticket_id"]
        elif ticket.get("status") == "error":
            if ticket.get("error") == "MessageRateExceeded" and attempt_num < MAX_RETRY_ATTEMPTS:
                state = "pending"
            else:
                state = "failed"
    elif transport == "http_error" and http_status in (429, 500, 502, 503, 504):
        state = "pending" if attempt_num < MAX_RETRY_ATTEMPTS else "failed"
    elif transport in ("no_valid_tokens", "blank_push_dropped"):
        state = "failed"

    if dead_tokens:
        try:
            await db.users.update_one(
                {"id": row["user_id"]},
                {"$pull": {"push_tokens": {"$in": dead_tokens}}},
            )
        except Exception as e:
            logger.warning("Failed to prune dead push token on refill send: %s", type(e).__name__)

    backoff_idx = min(max(attempt_num - 1, 0), len(RETRY_BACKOFF_SECONDS) - 1)
    next_retry = now + timedelta(seconds=RETRY_BACKOFF_SECONDS[backoff_idx])

    await db.refill_deliveries.update_one(
        {"_id": row["_id"], "state": "sending", "attempt_id": attempt_id},
        {
            "$set": {
                "state": state,
                "retry_at": next_retry,
                "ticket_id": ticket_id,
                "completed_at": now if state != "pending" else None,
            }
        },
    )


async def process_pending(db, *, send, quiet, now: Optional[datetime] = None) -> Dict[str, int]:
    """Scan enabled medication refill reminders and deliver pending outbox rows."""
    fixed_now = now
    now = now or datetime.now(timezone.utc)
    counters = {"cycles_created": 0, "deliveries_processed": 0}

    async for rem in db.reminders.find(
        {"category": "medication", "refill_enabled": True},
        {"id": 1, "family_group_id": 1},
    ).batch_size(100):
        gid = rem.get("family_group_id")
        if not gid:
            continue
        try:
            counters["cycles_created"] += await record_due_refill(
                db, rem["id"], gid, fixed_now or datetime.now(timezone.utc)
            )
        except Exception as error:
            logger.warning("Refill cycle detection deferred: %s", type(error).__name__)

    # A crash after ownership crossed the external boundary is ambiguous.
    # Mark stale `sending` rows as terminal `unknown` instead of risking duplicates.
    await db.refill_deliveries.update_many(
        {"state": "sending", "attempted_at": {"$lt": now - timedelta(minutes=2)}},
        {"$set": {"state": "unknown", "completed_at": now}},
    )

    rows = (
        await db.refill_deliveries.find({"state": "pending", "retry_at": {"$lte": now}})
        .sort("retry_at", 1)
        .limit(500)
        .to_list(500)
    )
    for row in rows:
        try:
            await deliver_one(
                db,
                row,
                now=fixed_now or datetime.now(timezone.utc),
                send=send,
                quiet=quiet,
            )
            counters["deliveries_processed"] += 1
        except Exception as error:
            logger.warning("Refill delivery deferred: %s", type(error).__name__)
            await db.refill_deliveries.update_one(
                {"_id": row["_id"], "state": "pending"},
                {"$set": {"retry_at": now + timedelta(seconds=60)}},
            )

    return counters


class RefillScheduler:
    """In-process asyncio worker for medication refill reminders."""

    def __init__(self, db, *, send, quiet, cadence_seconds: int = CADENCE_SECONDS):
        self.db = db
        self.send = send
        self.quiet = quiet
        self.cadence_seconds = cadence_seconds
        self.task: Optional[asyncio.Task] = None
        self.stop_event = asyncio.Event()

    async def _loop(self):
        while not self.stop_event.is_set():
            try:
                await process_pending(self.db, send=self.send, quiet=self.quiet)
            except Exception as error:
                logger.error("Refill scheduler worker failed: %s", type(error).__name__)
            try:
                await asyncio.wait_for(self.stop_event.wait(), self.cadence_seconds)
            except asyncio.TimeoutError:
                pass

    def start(self):
        if self.task is None or self.task.done():
            self.stop_event.clear()
            self.task = asyncio.create_task(self._loop())

    async def stop(self):
        self.stop_event.set()
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            self.task = None
