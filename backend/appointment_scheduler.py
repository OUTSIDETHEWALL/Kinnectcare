"""Isolated Appointment Reminders scheduler, validation, and durable outbox.

Completely separate from `med_scheduler.py`, `refill_scheduler.py`, and the
`reminders` collection so appointment scheduling cannot regress medication
doses, refills, daily check-ins, SOS, or GPS tracking.

Design guarantees:
- Dedicated collections: `appointments`, `appointment_reminders`,
  `appointment_deliveries`.
- Timezone-aware local scheduling via `ZoneInfo` with `fold=0` for ambiguous
  fall-back times and explicit 422 rejection of nonexistent spring-forward
  local times (never silently shifts an appointment by an hour).
- Allowed advance reminders: 15m, 30m, 1h, 2h, 4h, 24h; defaults 24h + 1h
  with already-passed fire times automatically excluded.
- Optional single-reminder caregiver escalation (OFF by default) validated so
  escalation can always occur strictly before `starts_at_utc`.
- Quiet-hours policy: never silently defers time-sensitive reminders (<= 4h)
  or defers any reminder past a safe window before `starts_at_utc`.
- Stale-delivery expiration: unsent reminders/deliveries past `starts_at_utc`
  transition to `suppressed` rather than firing late.
- Privacy-safe push copy: lock-screen notifications never include appointment
  titles, provider names, addresses, or notes; opening the notification
  revalidates live status and family authorization via authenticated API.
- Durable outbox (`pending` -> `sending` -> `accepted` / `failed` / `unknown`
  / `suppressed`) with unique `delivery_key` and `family_write_fence`
  revalidation before every send.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

import family_write_fence as fw

logger = logging.getLogger(__name__)

ALLOWED_ADVANCE_MINUTES = frozenset({15, 30, 60, 120, 240, 1440})
DEFAULT_ADVANCE_MINUTES: Tuple[int, ...] = (1440, 60)
DEFAULT_ESCALATION_DELAY_MINUTES = 15
MIN_ESCALATION_DELAY_MINUTES = 5
MAX_ESCALATION_DELAY_MINUTES = 60

CADENCE_SECONDS = 60  # 1-minute polling cadence for 15m/30m reminders
SEND_TIMEOUT_SECONDS = 20
QUIET_HOURS_DEFER_SECONDS = 900  # 15-minute recheck for 24h reminders
QUIET_HOURS_MIN_LEAD_BEFORE_START = timedelta(hours=2)
MAX_RETRY_ATTEMPTS = 5
RETRY_BACKOFF_SECONDS = (60, 180, 300, 600, 900)
ANDROID_CHANNEL_ID = "appointments"


def as_utc(value: Any) -> Optional[datetime]:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def resolve_zoneinfo(tz_name: Optional[str]) -> ZoneInfo:
    if isinstance(tz_name, str) and tz_name.strip():
        try:
            return ZoneInfo(tz_name.strip())
        except ZoneInfoNotFoundError:
            raise HTTPException(status_code=422, detail=f"Invalid timezone: {tz_name}")
    return ZoneInfo("UTC")


def resolve_local_appointment_time(
    local_date: str,
    local_time: str,
    tz_name: Optional[str],
) -> Tuple[datetime, str]:
    """Resolve (YYYY-MM-DD, HH:MM, IANA tz) to a UTC datetime.

    - Ambiguous fall-back wall times resolve deterministically with fold=0.
    - Nonexistent spring-forward wall times raise 422 so appointments are
      never silently shifted to a different clock hour.
    """
    if not isinstance(local_date, str) or len(local_date) != 10:
        raise HTTPException(status_code=422, detail="Appointment date must be YYYY-MM-DD.")
    if not isinstance(local_time, str) or len(local_time) != 5 or local_time[2] != ":":
        raise HTTPException(status_code=422, detail="Appointment time must be HH:MM (24-hour).")
    try:
        parsed_date = date.fromisoformat(local_date)
        hour = int(local_time[:2])
        minute = int(local_time[3:])
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError("out of range")
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid appointment date or time.")

    tz = resolve_zoneinfo(tz_name)
    tz_key = getattr(tz, "key", None) or (tz_name.strip() if isinstance(tz_name, str) and tz_name.strip() else "UTC")

    local_dt = datetime(
        parsed_date.year, parsed_date.month, parsed_date.day,
        hour, minute, 0, 0, tzinfo=tz, fold=0,
    )
    utc_dt = local_dt.astimezone(timezone.utc)
    roundtrip = utc_dt.astimezone(tz)
    if (
        roundtrip.year != parsed_date.year
        or roundtrip.month != parsed_date.month
        or roundtrip.day != parsed_date.day
        or roundtrip.hour != hour
        or roundtrip.minute != minute
    ):
        raise HTTPException(
            status_code=422,
            detail="Selected local time does not exist on this date due to a daylight saving time transition. Please choose another time.",
        )
    return utc_dt, tz_key


def normalize_advance_minutes(
    requested: Optional[Iterable[int]],
    starts_at_utc: datetime,
    now: datetime,
) -> List[int]:
    """Validate advance reminder intervals and drop those already in the past."""
    if requested is None:
        raw = list(DEFAULT_ADVANCE_MINUTES)
    else:
        raw = []
        for item in requested:
            if isinstance(item, bool) or not isinstance(item, int) or item not in ALLOWED_ADVANCE_MINUTES:
                raise HTTPException(
                    status_code=422,
                    detail="Advance reminders must be chosen from 15, 30, 60, 120, 240, or 1440 minutes.",
                )
            if item not in raw:
                raw.append(item)

    # Sort descending (24h, 4h, ..., 15m) and exclude already-passed fire times.
    active = [
        m for m in sorted(raw, reverse=True)
        if (starts_at_utc - timedelta(minutes=m)) > now
    ]
    return active


def validate_escalation_config(
    *,
    notify_caregivers: bool,
    escalate_if_unacked: bool,
    escalation_delay_minutes: Optional[int],
    active_advance_minutes: List[int],
    starts_at_utc: datetime,
) -> Tuple[int, Optional[int]]:
    """Validate caregiver escalation compatibility with the designated reminder.

    Returns `(effective_delay_minutes, designated_advance_minutes_or_none)`.
    Never silently allows an escalation that cannot fire before `starts_at_utc`.
    """
    delay = DEFAULT_ESCALATION_DELAY_MINUTES if escalation_delay_minutes is None else escalation_delay_minutes
    if isinstance(delay, bool) or not isinstance(delay, int) or not (
        MIN_ESCALATION_DELAY_MINUTES <= delay <= MAX_ESCALATION_DELAY_MINUTES
    ):
        raise HTTPException(
            status_code=422,
            detail=f"Escalation delay must be between {MIN_ESCALATION_DELAY_MINUTES} and {MAX_ESCALATION_DELAY_MINUTES} minutes.",
        )

    if not escalate_if_unacked:
        return delay, None

    if not notify_caregivers:
        raise HTTPException(
            status_code=422,
            detail="Caregiver notifications must be enabled to turn on caregiver escalation.",
        )

    if not active_advance_minutes:
        raise HTTPException(
            status_code=422,
            detail="Caregiver escalation requires at least one upcoming reminder before the appointment starts.",
        )

    # Designate the closest upcoming reminder before the appointment start.
    designated = min(active_advance_minutes)
    fire_at = starts_at_utc - timedelta(minutes=designated)
    escalation_at = fire_at + timedelta(minutes=delay)
    if designated <= delay or escalation_at >= starts_at_utc:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Caregiver escalation ({delay} min delay) cannot occur before the appointment starts "
                f"with a {designated}-minute reminder. Choose a reminder at least {delay + 15} minutes "
                f"before the appointment or turn off escalation."
            ),
        )
    return delay, designated


def build_reminder_rows(
    *,
    appointment_id: str,
    family_group_id: str,
    member_id: str,
    revision: int,
    starts_at_utc: datetime,
    active_advance_minutes: List[int],
    designated_escalation_advance: Optional[int],
    escalation_delay_minutes: int,
    now: datetime,
) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for adv in active_advance_minutes:
        fire_at = starts_at_utc - timedelta(minutes=adv)
        is_target = designated_escalation_advance is not None and adv == designated_escalation_advance
        esc_at = (fire_at + timedelta(minutes=escalation_delay_minutes)) if is_target else None
        rows.append({
            "id": str(uuid4()),
            "appointment_id": appointment_id,
            "family_group_id": family_group_id,
            "member_id": member_id,
            "revision": revision,
            "advance_minutes": adv,
            "fire_at_utc": fire_at,
            "status": "pending",
            "sent_at": None,
            "acknowledged_at": None,
            "acknowledged_by_user_id": None,
            "is_escalation_target": is_target,
            "escalation_at_utc": esc_at,
            "escalated_at": None,
            "created_at": now,
            "updated_at": now,
        })
    return rows


def human_advance_label(minutes: int) -> str:
    if minutes >= 1440:
        days = minutes // 1440
        return "24 hours" if days == 1 else f"{days} days"
    if minutes >= 60:
        hrs = minutes // 60
        return "1 hour" if hrs == 1 else f"{hrs} hours"
    return f"{minutes} minutes"


def format_push_copy(
    *,
    kind: str,
    member_name: str,
    advance_minutes: int,
) -> Tuple[str, str]:
    """Privacy-safe push notification copy.

    Never exposes appointment title, doctor/provider name, address, or notes
    on the lock screen or in push payloads.
    """
    lead = human_advance_label(advance_minutes)
    safe_name = (member_name or "Your family member").strip() or "Your family member"
    if kind == "member_reminder":
        return (
            "📅 Upcoming appointment",
            f"You have an appointment in {lead}. Open Kinnship to view details and confirm.",
        )
    if kind == "caregiver_escalation":
        return (
            "⏰ Appointment reminder not yet confirmed",
            f"{safe_name} has not yet confirmed their upcoming appointment reminder. Open Kinnship to check in.",
        )
    return (
        "📅 Family appointment reminder",
        f"{safe_name} has an upcoming appointment in {lead}. Open Kinnship for details.",
    )


def delivery_key(
    appointment_id: str,
    revision: int,
    advance_minutes: int,
    recipient_user_id: str,
    kind: str,
) -> str:
    return f"{appointment_id}:{revision}:{advance_minutes}:{recipient_user_id}:{kind}"


def token_fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def ensure_indexes(db) -> None:
    await db.appointments.create_index([("id", 1)], unique=True)
    await db.appointments.create_index(
        [("family_group_id", 1), ("member_id", 1), ("status", 1), ("starts_at_utc", 1)]
    )
    await db.appointment_reminders.create_index(
        [("appointment_id", 1), ("revision", 1), ("advance_minutes", 1)],
        unique=True,
    )
    await db.appointment_reminders.create_index([("status", 1), ("fire_at_utc", 1)])
    await db.appointment_reminders.create_index(
        [("status", 1), ("is_escalation_target", 1), ("escalation_at_utc", 1)]
    )
    await db.appointment_reminders.create_index([("family_group_id", 1), ("member_id", 1)])
    await db.appointment_deliveries.create_index([("delivery_key", 1)], unique=True)
    await db.appointment_deliveries.create_index([("state", 1), ("next_attempt_at", 1)])
    await db.appointment_deliveries.create_index([("appointment_id", 1), ("state", 1)])
    await db.appointment_deliveries.create_index(
        [("family_group_id", 1), ("member_id", 1), ("state", 1)]
    )


async def suppress_appointment_pending(
    store,
    appointment_id: str,
    *,
    reason: str,
    now: Optional[datetime] = None,
    below_revision: Optional[int] = None,
) -> None:
    """Suppress pending reminders and deliveries for an appointment.

    Safe inside a MongoDB transaction (`store = tx`) or directly against `db`.
    """
    ts = now or datetime.now(timezone.utc)
    rem_filter: Dict[str, Any] = {
        "appointment_id": appointment_id,
        "status": {"$in": ["pending", "sent"]},
    }
    del_filter: Dict[str, Any] = {
        "appointment_id": appointment_id,
        "state": "pending",
    }
    if below_revision is not None:
        rem_filter["revision"] = {"$lt": below_revision}
        del_filter["revision"] = {"$lt": below_revision}
    await store.appointment_reminders.update_many(
        rem_filter,
        {"$set": {"status": "suppressed", "updated_at": ts}},
    )
    await store.appointment_deliveries.update_many(
        del_filter,
        {"$set": {"state": "suppressed", "last_error": reason, "updated_at": ts}},
    )


async def suppress_member_appointments(
    store,
    family_group_id: str,
    member_ids: List[str],
    *,
    reason: str,
    now: Optional[datetime] = None,
) -> None:
    """Suppress all pending reminders/deliveries for removed or deleted members."""
    if not member_ids:
        return
    ts = now or datetime.now(timezone.utc)
    await store.appointment_reminders.update_many(
        {
            "family_group_id": family_group_id,
            "member_id": {"$in": member_ids},
            "status": {"$in": ["pending", "sent"]},
        },
        {"$set": {"status": "suppressed", "updated_at": ts}},
    )
    await store.appointment_deliveries.update_many(
        {
            "family_group_id": family_group_id,
            "member_id": {"$in": member_ids},
            "state": "pending",
        },
        {"$set": {"state": "suppressed", "last_error": reason, "updated_at": ts}},
    )


async def suppress_recipient_deliveries(
    store,
    family_group_id: str,
    recipient_user_id: str,
    *,
    reason: str,
    now: Optional[datetime] = None,
) -> None:
    """Suppress pending deliveries targeted at a user leaving/removed from a family."""
    ts = now or datetime.now(timezone.utc)
    await store.appointment_deliveries.update_many(
        {
            "family_group_id": family_group_id,
            "recipient_user_id": recipient_user_id,
            "state": "pending",
        },
        {"$set": {"state": "suppressed", "last_error": reason, "updated_at": ts}},
    )


def _should_defer_for_quiet_hours(
    *,
    quiet_fn,
    recipient: dict,
    advance_minutes: int,
    starts_at_utc: datetime,
    now: datetime,
) -> bool:
    """Never defer time-sensitive reminders (<= 4h) or defer past safe lead time."""
    if not quiet_fn:
        return False
    if advance_minutes < 1440:
        return False
    if (now + timedelta(seconds=QUIET_HOURS_DEFER_SECONDS) + QUIET_HOURS_MIN_LEAD_BEFORE_START) >= starts_at_utc:
        return False
    try:
        return bool(quiet_fn(recipient))
    except Exception:
        return False


def _is_transient_send_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(tok in msg for tok in ("429", "500", "502", "503", "504", "messagerateexceeded", "timeout", "temporarily"))


class AppointmentScheduler:
    """Background worker that materializes due appointment reminders & escalations
    into durable `appointment_deliveries` and dispatches them via Expo Push."""

    def __init__(self, db, *, send, quiet=None, cadence_seconds: int = CADENCE_SECONDS):
        self.db = db
        self.send = send
        self.quiet = quiet
        self.cadence_seconds = cadence_seconds
        self.task: Optional[asyncio.Task] = None
        self._stop = asyncio.Event()

    def start(self) -> None:
        if self.task is None or self.task.done():
            self._stop.clear()
            self.task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop.set()
        if self.task is not None and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(f"[appointments] scheduler tick error: {exc}")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.cadence_seconds)
            except asyncio.TimeoutError:
                pass

    async def tick(self, now: Optional[datetime] = None) -> Dict[str, int]:
        ts = now or datetime.now(timezone.utc)
        enqueued_reminders = await self._enqueue_due_reminders(ts)
        enqueued_escalations = await self._enqueue_due_escalations(ts)
        sent = await self._dispatch_pending_deliveries(ts)
        return {
            "enqueued_reminders": enqueued_reminders,
            "enqueued_escalations": enqueued_escalations,
            "sent": sent,
        }

    async def _enqueue_due_reminders(self, now: datetime) -> int:
        due = [
            r async for r in self.db.appointment_reminders.find(
                {"status": "pending", "fire_at_utc": {"$lte": now}},
                {"_id": 0},
            ).limit(100)
        ]
        count = 0
        for rem in due:
            appt = await self.db.appointments.find_one({"id": rem["appointment_id"]}, {"_id": 0})
            if not appt or appt.get("status") != "scheduled" or appt.get("revision") != rem.get("revision"):
                await self.db.appointment_reminders.update_one(
                    {"id": rem["id"], "status": "pending"},
                    {"$set": {"status": "suppressed", "updated_at": now}},
                )
                continue
            starts_at = as_utc(appt.get("starts_at_utc"))
            if starts_at is None or now >= starts_at:
                # Stale-delivery expiration: appointment already started.
                await self.db.appointment_reminders.update_one(
                    {"id": rem["id"], "status": "pending"},
                    {"$set": {"status": "suppressed", "updated_at": now}},
                )
                continue

            member = await self.db.members.find_one(
                {"id": appt["member_id"], "family_group_id": appt["family_group_id"]},
                {"_id": 0},
            )
            if not member:
                await self.db.appointment_reminders.update_one(
                    {"id": rem["id"], "status": "pending"},
                    {"$set": {"status": "suppressed", "updated_at": now}},
                )
                continue

            recipients: List[Tuple[str, str]] = []
            member_uid = member.get("user_id")
            if member_uid:
                recipients.append((member_uid, "member_reminder"))

            if appt.get("notify_caregivers", True):
                fg = await self.db.family_groups.find_one(
                    {"id": appt["family_group_id"]},
                    {"_id": 0, "owner_user_id": 1},
                )
                owner_uid = fg.get("owner_user_id") if fg else None
                if owner_uid and owner_uid != member_uid:
                    owner_doc = await self.db.users.find_one(
                        {"id": owner_uid, "family_group_id": appt["family_group_id"]},
                        {"_id": 0, "id": 1, "push_notifications_enabled": 1},
                    )
                    if owner_doc and owner_doc.get("push_notifications_enabled") is not False:
                        recipients.append((owner_uid, "caregiver_reminder"))

            for uid, kind in recipients:
                key = delivery_key(
                    appt["id"], appt["revision"], rem["advance_minutes"], uid, kind
                )
                doc = {
                    "id": str(uuid4()),
                    "delivery_key": key,
                    "appointment_id": appt["id"],
                    "reminder_id": rem["id"],
                    "family_group_id": appt["family_group_id"],
                    "member_id": appt["member_id"],
                    "revision": appt["revision"],
                    "advance_minutes": rem["advance_minutes"],
                    "recipient_user_id": uid,
                    "kind": kind,
                    "state": "pending",
                    "attempts": 0,
                    "next_attempt_at": now,
                    "last_error": None,
                    "created_at": now,
                    "updated_at": now,
                }
                try:
                    await self.db.appointment_deliveries.insert_one(doc)
                    count += 1
                except DuplicateKeyError:
                    pass

            await self.db.appointment_reminders.update_one(
                {"id": rem["id"], "status": "pending"},
                {"$set": {"status": "sent", "sent_at": now, "updated_at": now}},
            )
        return count

    async def _enqueue_due_escalations(self, now: datetime) -> int:
        due = [
            r async for r in self.db.appointment_reminders.find(
                {
                    "status": "sent",
                    "is_escalation_target": True,
                    "acknowledged_at": None,
                    "escalated_at": None,
                    "escalation_at_utc": {"$ne": None, "$lte": now},
                },
                {"_id": 0},
            ).limit(100)
        ]
        count = 0
        for rem in due:
            appt = await self.db.appointments.find_one({"id": rem["appointment_id"]}, {"_id": 0})
            if (
                not appt
                or appt.get("status") != "scheduled"
                or appt.get("revision") != rem.get("revision")
                or not appt.get("escalate_if_unacked")
                or not appt.get("notify_caregivers", True)
            ):
                continue
            starts_at = as_utc(appt.get("starts_at_utc"))
            if starts_at is None or now >= starts_at:
                # Never escalate after appointment has already started.
                await self.db.appointment_reminders.update_one(
                    {"id": rem["id"], "escalated_at": None},
                    {"$set": {"escalated_at": now, "updated_at": now}},
                )
                continue

            # Atomically claim single escalation for this reminder.
            claimed = await self.db.appointment_reminders.find_one_and_update(
                {
                    "id": rem["id"],
                    "status": "sent",
                    "acknowledged_at": None,
                    "escalated_at": None,
                },
                {"$set": {"escalated_at": now, "updated_at": now}},
            )
            if not claimed:
                continue

            member = await self.db.members.find_one(
                {"id": appt["member_id"], "family_group_id": appt["family_group_id"]},
                {"_id": 0, "user_id": 1, "name": 1},
            )
            if not member:
                continue
            member_uid = member.get("user_id")
            fg = await self.db.family_groups.find_one(
                {"id": appt["family_group_id"]},
                {"_id": 0, "owner_user_id": 1},
            )
            owner_uid = fg.get("owner_user_id") if fg else None
            caregivers = []
            if owner_uid and owner_uid != member_uid:
                owner_doc = await self.db.users.find_one(
                    {"id": owner_uid, "family_group_id": appt["family_group_id"]},
                    {"_id": 0, "id": 1, "push_notifications_enabled": 1},
                )
                if owner_doc:
                    caregivers = [owner_doc]
            for cg in caregivers:
                cg_id = cg.get("id")
                if not cg_id or cg_id == member_uid:
                    continue
                if cg.get("push_notifications_enabled") is False:
                    continue
                key = delivery_key(
                    appt["id"], appt["revision"], rem["advance_minutes"], cg_id, "caregiver_escalation"
                )
                doc = {
                    "id": str(uuid4()),
                    "delivery_key": key,
                    "appointment_id": appt["id"],
                    "reminder_id": rem["id"],
                    "family_group_id": appt["family_group_id"],
                    "member_id": appt["member_id"],
                    "revision": appt["revision"],
                    "advance_minutes": rem["advance_minutes"],
                    "recipient_user_id": cg_id,
                    "kind": "caregiver_escalation",
                    "state": "pending",
                    "attempts": 0,
                    "next_attempt_at": now,
                    "last_error": None,
                    "created_at": now,
                    "updated_at": now,
                }
                try:
                    await self.db.appointment_deliveries.insert_one(doc)
                    count += 1
                except DuplicateKeyError:
                    pass
        return count

    async def _dispatch_pending_deliveries(self, now: datetime) -> int:
        pending = [
            d async for d in self.db.appointment_deliveries.find(
                {"state": "pending", "next_attempt_at": {"$lte": now}},
                {"_id": 0},
            ).limit(100)
        ]
        sent_count = 0
        for row in pending:
            # Revalidate current appointment, reminder, and family membership
            # before claiming send ownership.
            appt = await self.db.appointments.find_one({"id": row["appointment_id"]}, {"_id": 0})
            rem = await self.db.appointment_reminders.find_one({"id": row["reminder_id"]}, {"_id": 0})
            if (
                not appt
                or appt.get("status") != "scheduled"
                or appt.get("revision") != row.get("revision")
                or not rem
                or rem.get("status") == "suppressed"
            ):
                await self.db.appointment_deliveries.update_one(
                    {"id": row["id"], "state": "pending"},
                    {"$set": {"state": "suppressed", "last_error": "stale_or_inactive", "updated_at": now}},
                )
                continue

            if row["kind"] == "caregiver_escalation" and rem.get("acknowledged_at") is not None:
                await self.db.appointment_deliveries.update_one(
                    {"id": row["id"], "state": "pending"},
                    {"$set": {"state": "suppressed", "last_error": "acknowledged_before_send", "updated_at": now}},
                )
                continue

            starts_at = as_utc(appt.get("starts_at_utc"))
            if starts_at is None or now >= starts_at:
                await self.db.appointment_deliveries.update_one(
                    {"id": row["id"], "state": "pending"},
                    {"$set": {"state": "suppressed", "last_error": "expired_after_appointment_start", "updated_at": now}},
                )
                continue

            recipient = await self.db.users.find_one(
                {"id": row["recipient_user_id"], "family_group_id": row["family_group_id"]},
                {"_id": 0},
            )
            member = await self.db.members.find_one(
                {"id": row["member_id"], "family_group_id": row["family_group_id"]},
                {"_id": 0, "id": 1, "name": 1, "user_id": 1},
            )
            if not recipient or not member:
                await self.db.appointment_deliveries.update_one(
                    {"id": row["id"], "state": "pending"},
                    {"$set": {"state": "suppressed", "last_error": "membership_changed", "updated_at": now}},
                )
                continue

            if row["kind"] != "member_reminder" and (
                not appt.get("notify_caregivers", True)
                or recipient.get("push_notifications_enabled") is False
            ):
                await self.db.appointment_deliveries.update_one(
                    {"id": row["id"], "state": "pending"},
                    {"$set": {"state": "suppressed", "last_error": "caregiver_notifications_disabled", "updated_at": now}},
                )
                continue

            if _should_defer_for_quiet_hours(
                quiet_fn=self.quiet,
                recipient=recipient,
                advance_minutes=row["advance_minutes"],
                starts_at_utc=starts_at,
                now=now,
            ):
                await self.db.appointment_deliveries.update_one(
                    {"id": row["id"], "state": "pending"},
                    {"$set": {
                        "next_attempt_at": now + timedelta(seconds=QUIET_HOURS_DEFER_SECONDS),
                        "updated_at": now,
                    }},
                )
                continue

            tokens = [
                t for t in (recipient.get("expo_push_tokens") or [])
                if isinstance(t, str) and t.strip()
            ]
            if not tokens and isinstance(recipient.get("expo_push_token"), str) and recipient["expo_push_token"].strip():
                tokens = [recipient["expo_push_token"].strip()]
            if not tokens:
                await self.db.appointment_deliveries.update_one(
                    {"id": row["id"], "state": "pending"},
                    {"$set": {"state": "suppressed", "last_error": "no_push_tokens", "updated_at": now}},
                )
                continue

            claimed = await self.db.appointment_deliveries.find_one_and_update(
                {"id": row["id"], "state": "pending"},
                {"$set": {"state": "sending", "updated_at": now}, "$inc": {"attempts": 1}},
            )
            if not claimed:
                continue

            title, body = format_push_copy(
                kind=row["kind"],
                member_name=member.get("name") or "",
                advance_minutes=row["advance_minutes"],
            )
            remaining_sec = max(60, int((starts_at - now).total_seconds()))
            data = {
                "type": "appointment_escalation" if row["kind"] == "caregiver_escalation" else "appointment_reminder",
                "appointment_id": appt["id"],
                "member_id": appt["member_id"],
                "reminder_id": rem["id"],
                "revision": appt["revision"],
            }
            messages = [
                {
                    "to": tok,
                    "title": title,
                    "body": body,
                    "sound": "default",
                    "channelId": ANDROID_CHANNEL_ID,
                    "ttl": remaining_sec,
                    "data": data,
                }
                for tok in tokens
            ]

            try:
                await asyncio.wait_for(self.send(messages), timeout=SEND_TIMEOUT_SECONDS)
                await self.db.appointment_deliveries.update_one(
                    {"id": row["id"], "state": "sending"},
                    {"$set": {
                        "state": "accepted",
                        "sent_at": datetime.now(timezone.utc),
                        "token_fingerprints": [token_fingerprint(t) for t in tokens],
                        "last_error": None,
                        "updated_at": datetime.now(timezone.utc),
                    }},
                )
                sent_count += 1
            except asyncio.TimeoutError:
                # Uncertain outcome: never risk duplicate notification.
                await self.db.appointment_deliveries.update_one(
                    {"id": row["id"], "state": "sending"},
                    {"$set": {
                        "state": "unknown",
                        "last_error": "send_timeout",
                        "updated_at": datetime.now(timezone.utc),
                    }},
                )
            except Exception as exc:
                attempts = int(claimed.get("attempts") or 0) + 1
                if _is_transient_send_error(exc) and attempts < MAX_RETRY_ATTEMPTS:
                    backoff = RETRY_BACKOFF_SECONDS[min(attempts - 1, len(RETRY_BACKOFF_SECONDS) - 1)]
                    next_at = datetime.now(timezone.utc) + timedelta(seconds=backoff)
                    if next_at < starts_at:
                        await self.db.appointment_deliveries.update_one(
                            {"id": row["id"], "state": "sending"},
                            {"$set": {
                                "state": "pending",
                                "next_attempt_at": next_at,
                                "last_error": str(exc)[:240],
                                "updated_at": datetime.now(timezone.utc),
                            }},
                        )
                        continue
                await self.db.appointment_deliveries.update_one(
                    {"id": row["id"], "state": "sending"},
                    {"$set": {
                        "state": "failed",
                        "last_error": str(exc)[:240],
                        "updated_at": datetime.now(timezone.utc),
                    }},
                )
        return sent_count
