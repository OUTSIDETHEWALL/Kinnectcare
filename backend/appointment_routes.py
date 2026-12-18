"""Isolated FastAPI routes for Kinnship Appointment Reminders MVP.

Authorization model (matches existing Kinnship family permissions):
- A user may view and manage appointments for a member if and only if:
    1. The member belongs to the user's `family_group_id`, AND
    2. Either the member represents the user themselves (`member.user_id == current.id`),
       OR the user is the family group owner (`family_groups.owner_user_id == current.id`).
- Unauthorized family members (e.g. a non-owner member viewing another member's
  appointments) receive 403 and never see private appointment titles, providers,
  addresses, or notes — including via `/appointments/upcoming-summary`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import appointment_scheduler as sched
import family_write_fence as fw


class AppointmentCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=160)
    local_date: str = Field(..., description="YYYY-MM-DD in appointment timezone")
    local_time: str = Field(..., description="HH:MM (24-hour) in appointment timezone")
    timezone: Optional[str] = Field(None, max_length=80)
    provider_name: Optional[str] = Field(None, max_length=120)
    location_address: Optional[str] = Field(None, max_length=240)
    notes: Optional[str] = Field(None, max_length=1000)
    advance_minutes: Optional[List[int]] = None
    notify_caregivers: bool = True
    escalate_if_unacked: bool = False
    escalation_delay_minutes: Optional[int] = None


class AppointmentUpdate(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=160)
    local_date: Optional[str] = None
    local_time: Optional[str] = None
    timezone: Optional[str] = Field(None, max_length=80)
    provider_name: Optional[str] = Field(None, max_length=120)
    location_address: Optional[str] = Field(None, max_length=240)
    notes: Optional[str] = Field(None, max_length=1000)
    advance_minutes: Optional[List[int]] = None
    notify_caregivers: Optional[bool] = None
    escalate_if_unacked: Optional[bool] = None
    escalation_delay_minutes: Optional[int] = None


class AppointmentAcknowledge(BaseModel):
    reminder_id: Optional[str] = None


def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
        return dt.isoformat()
    return str(value)


def _clean_opt_str(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    trimmed = value.strip()
    return trimmed if trimmed else None


def _serialize_reminder(rem: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": rem["id"],
        "appointment_id": rem["appointment_id"],
        "revision": rem["revision"],
        "advance_minutes": rem["advance_minutes"],
        "fire_at_utc": _iso(rem.get("fire_at_utc")),
        "status": rem.get("status", "pending"),
        "sent_at": _iso(rem.get("sent_at")),
        "acknowledged_at": _iso(rem.get("acknowledged_at")),
        "acknowledged_by_user_id": rem.get("acknowledged_by_user_id"),
        "is_escalation_target": bool(rem.get("is_escalation_target")),
        "escalation_at_utc": _iso(rem.get("escalation_at_utc")),
        "escalated_at": _iso(rem.get("escalated_at")),
    }


def _serialize_appointment(
    appt: Dict[str, Any],
    reminders: List[Dict[str, Any]],
) -> Dict[str, Any]:
    active_rems = sorted(
        [r for r in reminders if r.get("revision") == appt.get("revision")],
        key=lambda r: r.get("advance_minutes", 0),
        reverse=True,
    )
    return {
        "id": appt["id"],
        "family_group_id": appt["family_group_id"],
        "member_id": appt["member_id"],
        "created_by_user_id": appt.get("created_by_user_id"),
        "title": appt["title"],
        "starts_at_utc": _iso(appt.get("starts_at_utc")),
        "timezone": appt.get("timezone", "UTC"),
        "local_date": appt["local_date"],
        "local_time": appt["local_time"],
        "provider_name": appt.get("provider_name"),
        "location_address": appt.get("location_address"),
        "notes": appt.get("notes"),
        "advance_minutes": list(appt.get("advance_minutes") or []),
        "notify_caregivers": bool(appt.get("notify_caregivers", True)),
        "escalate_if_unacked": bool(appt.get("escalate_if_unacked", False)),
        "escalation_delay_minutes": appt.get("escalation_delay_minutes", sched.DEFAULT_ESCALATION_DELAY_MINUTES),
        "status": appt.get("status", "scheduled"),
        "revision": appt.get("revision", 1),
        "completed_at": _iso(appt.get("completed_at")),
        "canceled_at": _iso(appt.get("canceled_at")),
        "created_at": _iso(appt.get("created_at")),
        "updated_at": _iso(appt.get("updated_at")),
        "reminders": [_serialize_reminder(r) for r in active_rems],
    }


def build_router(db, get_current_user) -> APIRouter:
    router = APIRouter()

    async def _is_family_owner(store, current: dict) -> bool:
        gid = current.get("family_group_id")
        if not gid:
            return False
        group = await store.family_groups.find_one(
            {"id": gid, "owner_user_id": current.get("id")},
            {"_id": 0, "id": 1},
        )
        return group is not None

    async def _authorize_member(store, member_id: str, current: dict) -> dict:
        gid = current.get("family_group_id")
        if not gid:
            raise HTTPException(status_code=403, detail="Family membership required.")
        member = await store.members.find_one(
            {"id": member_id, "family_group_id": gid},
            {"_id": 0},
        )
        if not member:
            raise HTTPException(status_code=404, detail="Member not found.")
        if member.get("user_id") == current.get("id"):
            return member
        if await _is_family_owner(store, current):
            return member
        raise HTTPException(
            status_code=403,
            detail="Only the family member or an authorized caregiver can access these appointments.",
        )

    async def _authorize_appointment(store, appointment_id: str, current: dict) -> tuple[dict, dict]:
        gid = current.get("family_group_id")
        if not gid:
            raise HTTPException(status_code=403, detail="Family membership required.")
        appt = await store.appointments.find_one(
            {"id": appointment_id, "family_group_id": gid},
            {"_id": 0},
        )
        if not appt:
            raise HTTPException(status_code=404, detail="Appointment not found.")
        member = await _authorize_member(store, appt["member_id"], current)
        return appt, member

    @router.get("/appointments/upcoming-summary")
    async def upcoming_summary(current=Depends(get_current_user)):
        """Return next appointment within 48 hours per authorized member (for Family Dashboard)."""
        gid = current.get("family_group_id")
        if not gid:
            return {"by_member": {}, "server_time": _iso(datetime.now(timezone.utc))}

        is_owner = await _is_family_owner(db, current)
        if is_owner:
            member_rows = [
                m async for m in db.members.find({"family_group_id": gid}, {"_id": 0, "id": 1})
            ]
        else:
            member_rows = [
                m async for m in db.members.find(
                    {"family_group_id": gid, "user_id": current.get("id")},
                    {"_id": 0, "id": 1},
                )
            ]
        allowed_ids = [m["id"] for m in member_rows]
        now = datetime.now(timezone.utc)
        if not allowed_ids:
            return {"by_member": {}, "server_time": _iso(now)}

        horizon = now + timedelta(hours=48)
        cursor = db.appointments.find(
            {
                "family_group_id": gid,
                "member_id": {"$in": allowed_ids},
                "status": "scheduled",
                "starts_at_utc": {"$gte": now, "$lte": horizon},
            },
            {"_id": 0},
        ).sort("starts_at_utc", 1)

        by_member: Dict[str, Dict[str, Any]] = {}
        async for doc in cursor:
            mid = doc["member_id"]
            if mid not in by_member:
                by_member[mid] = {
                    "id": doc["id"],
                    "member_id": mid,
                    "title": doc["title"],
                    "starts_at_utc": _iso(doc.get("starts_at_utc")),
                    "local_date": doc["local_date"],
                    "local_time": doc["local_time"],
                    "timezone": doc.get("timezone", "UTC"),
                    "provider_name": doc.get("provider_name"),
                }
        return {"by_member": by_member, "server_time": _iso(now)}

    @router.get("/members/{member_id}/appointments")
    async def list_member_appointments(member_id: str, current=Depends(get_current_user)):
        await _authorize_member(db, member_id, current)
        gid = current["family_group_id"]
        now = datetime.now(timezone.utc)
        docs = [
            d async for d in db.appointments.find(
                {"family_group_id": gid, "member_id": member_id},
                {"_id": 0},
            )
        ]
        appt_ids = [d["id"] for d in docs]
        rems_by_appt: Dict[str, List[Dict[str, Any]]] = {}
        if appt_ids:
            async for r in db.appointment_reminders.find(
                {"appointment_id": {"$in": appt_ids}},
                {"_id": 0},
            ):
                rems_by_appt.setdefault(r["appointment_id"], []).append(r)

        upcoming: List[Dict[str, Any]] = []
        history: List[Dict[str, Any]] = []
        for d in docs:
            serialized = _serialize_appointment(d, rems_by_appt.get(d["id"], []))
            starts_at = sched.as_utc(d.get("starts_at_utc"))
            if d.get("status") == "scheduled" and starts_at is not None and starts_at >= now:
                upcoming.append(serialized)
            else:
                history.append(serialized)

        upcoming.sort(key=lambda a: a["starts_at_utc"] or "")
        history.sort(key=lambda a: a["starts_at_utc"] or "", reverse=True)
        return {
            "upcoming": upcoming,
            "history": history,
            "server_time": _iso(now),
        }

    @router.get("/appointments/{appointment_id}")
    async def get_appointment(appointment_id: str, current=Depends(get_current_user)):
        appt, _ = await _authorize_appointment(db, appointment_id, current)
        rems = [
            r async for r in db.appointment_reminders.find(
                {"appointment_id": appt["id"], "revision": appt["revision"]},
                {"_id": 0},
            )
        ]
        return _serialize_appointment(appt, rems)

    @router.post("/members/{member_id}/appointments", status_code=201)
    async def create_appointment(
        member_id: str,
        data: AppointmentCreate,
        current=Depends(get_current_user),
    ):
        title = data.title.strip()
        if not title:
            raise HTTPException(status_code=422, detail="Appointment title is required.")
        member = await _authorize_member(db, member_id, current)
        gid = current["family_group_id"]
        now = datetime.now(timezone.utc)

        tz_name = _clean_opt_str(data.timezone) or member.get("timezone") or current.get("timezone") or "UTC"
        starts_at_utc, resolved_tz = sched.resolve_local_appointment_time(
            data.local_date.strip(), data.local_time.strip(), tz_name
        )
        if starts_at_utc <= now:
            raise HTTPException(status_code=422, detail="Appointment date and time must be in the future.")

        active_adv = sched.normalize_advance_minutes(data.advance_minutes, starts_at_utc, now)
        delay, designated = sched.validate_escalation_config(
            notify_caregivers=data.notify_caregivers,
            escalate_if_unacked=data.escalate_if_unacked,
            escalation_delay_minutes=data.escalation_delay_minutes,
            active_advance_minutes=active_adv,
            starts_at_utc=starts_at_utc,
        )

        appt_id = str(uuid4())
        appt_doc = {
            "id": appt_id,
            "family_group_id": gid,
            "member_id": member_id,
            "created_by_user_id": current["id"],
            "title": title,
            "starts_at_utc": starts_at_utc,
            "timezone": resolved_tz,
            "local_date": data.local_date.strip(),
            "local_time": data.local_time.strip(),
            "provider_name": _clean_opt_str(data.provider_name),
            "location_address": _clean_opt_str(data.location_address),
            "notes": _clean_opt_str(data.notes),
            "advance_minutes": active_adv,
            "notify_caregivers": bool(data.notify_caregivers),
            "escalate_if_unacked": bool(data.escalate_if_unacked),
            "escalation_delay_minutes": delay,
            "status": "scheduled",
            "revision": 1,
            "completed_at": None,
            "canceled_at": None,
            "created_at": now,
            "updated_at": now,
        }
        rem_rows = sched.build_reminder_rows(
            appointment_id=appt_id,
            family_group_id=gid,
            member_id=member_id,
            revision=1,
            starts_at_utc=starts_at_utc,
            active_advance_minutes=active_adv,
            designated_escalation_advance=designated,
            escalation_delay_minutes=delay,
            now=now,
        )

        async def _write(tx):
            await _authorize_member(tx, member_id, current)
            await tx.appointments.insert_one(appt_doc)
            if rem_rows:
                await tx.appointment_reminders.insert_many(rem_rows)

        await fw.run(db, [gid], _write)
        return _serialize_appointment(appt_doc, rem_rows)

    @router.patch("/appointments/{appointment_id}")
    async def update_appointment(
        appointment_id: str,
        data: AppointmentUpdate,
        current=Depends(get_current_user),
    ):
        gid = current.get("family_group_id")
        if not gid:
            raise HTTPException(status_code=403, detail="Family membership required.")
        now = datetime.now(timezone.utc)

        async def _write(tx):
            appt, member = await _authorize_appointment(tx, appointment_id, current)
            if appt.get("status") != "scheduled":
                raise HTTPException(
                    status_code=409,
                    detail="Only scheduled appointments can be edited or rescheduled.",
                )

            title = data.title.strip() if data.title is not None else appt["title"]
            if not title:
                raise HTTPException(status_code=422, detail="Appointment title is required.")

            local_date = data.local_date.strip() if data.local_date is not None else appt["local_date"]
            local_time = data.local_time.strip() if data.local_time is not None else appt["local_time"]
            tz_name = (
                _clean_opt_str(data.timezone)
                if "timezone" in data.model_fields_set
                else appt.get("timezone")
            ) or member.get("timezone") or current.get("timezone") or "UTC"

            starts_at_utc, resolved_tz = sched.resolve_local_appointment_time(local_date, local_time, tz_name)
            if starts_at_utc <= now:
                raise HTTPException(status_code=422, detail="Rescheduled date and time must be in the future.")

            req_adv = (
                data.advance_minutes
                if "advance_minutes" in data.model_fields_set
                else appt.get("advance_minutes")
            )
            active_adv = sched.normalize_advance_minutes(req_adv, starts_at_utc, now)
            notify_cg = (
                bool(data.notify_caregivers)
                if data.notify_caregivers is not None
                else bool(appt.get("notify_caregivers", True))
            )
            escalate = (
                bool(data.escalate_if_unacked)
                if data.escalate_if_unacked is not None
                else bool(appt.get("escalate_if_unacked", False))
            )
            esc_delay = (
                data.escalation_delay_minutes
                if data.escalation_delay_minutes is not None
                else appt.get("escalation_delay_minutes", sched.DEFAULT_ESCALATION_DELAY_MINUTES)
            )
            delay, designated = sched.validate_escalation_config(
                notify_caregivers=notify_cg,
                escalate_if_unacked=escalate,
                escalation_delay_minutes=esc_delay,
                active_advance_minutes=active_adv,
                starts_at_utc=starts_at_utc,
            )

            new_rev = int(appt.get("revision", 1)) + 1
            updated = {
                **appt,
                "title": title,
                "starts_at_utc": starts_at_utc,
                "timezone": resolved_tz,
                "local_date": local_date,
                "local_time": local_time,
                "provider_name": (
                    _clean_opt_str(data.provider_name)
                    if "provider_name" in data.model_fields_set
                    else appt.get("provider_name")
                ),
                "location_address": (
                    _clean_opt_str(data.location_address)
                    if "location_address" in data.model_fields_set
                    else appt.get("location_address")
                ),
                "notes": (
                    _clean_opt_str(data.notes)
                    if "notes" in data.model_fields_set
                    else appt.get("notes")
                ),
                "advance_minutes": active_adv,
                "notify_caregivers": notify_cg,
                "escalate_if_unacked": escalate,
                "escalation_delay_minutes": delay,
                "revision": new_rev,
                "updated_at": now,
            }

            await tx.appointments.update_one(
                {"id": appointment_id, "family_group_id": gid},
                {"$set": updated},
            )
            await sched.suppress_appointment_pending(
                tx, appointment_id, reason="rescheduled", now=now, below_revision=new_rev
            )
            rem_rows = sched.build_reminder_rows(
                appointment_id=appointment_id,
                family_group_id=gid,
                member_id=appt["member_id"],
                revision=new_rev,
                starts_at_utc=starts_at_utc,
                active_advance_minutes=active_adv,
                designated_escalation_advance=designated,
                escalation_delay_minutes=delay,
                now=now,
            )
            if rem_rows:
                await tx.appointment_reminders.insert_many(rem_rows)
            return updated, rem_rows

        updated_doc, rem_rows = await fw.run(db, [gid], _write)
        return _serialize_appointment(updated_doc, rem_rows)

    @router.post("/appointments/{appointment_id}/acknowledge")
    async def acknowledge_appointment_reminder(
        appointment_id: str,
        body: Optional[AppointmentAcknowledge] = None,
        current=Depends(get_current_user),
    ):
        """Acknowledge an individual appointment reminder.

        NEVER marks the appointment completed — completion is always explicit.
        Suppresses any pending caregiver escalation for the acknowledged reminder.
        """
        gid = current.get("family_group_id")
        if not gid:
            raise HTTPException(status_code=403, detail="Family membership required.")
        now = datetime.now(timezone.utc)
        req_rem_id = body.reminder_id if body else None

        async def _write(tx):
            appt, _ = await _authorize_appointment(tx, appointment_id, current)
            if appt.get("status") != "scheduled":
                raise HTTPException(status_code=409, detail="This appointment is no longer scheduled.")

            rems = [
                r async for r in tx.appointment_reminders.find(
                    {"appointment_id": appointment_id, "revision": appt["revision"]},
                    {"_id": 0},
                )
            ]
            target = None
            if req_rem_id:
                target = next((r for r in rems if r["id"] == req_rem_id), None)
                if not target:
                    raise HTTPException(status_code=404, detail="Reminder not found for current appointment revision.")
            else:
                sent_unacked = [
                    r for r in rems
                    if r.get("status") == "sent" and r.get("acknowledged_at") is None
                ]
                if sent_unacked:
                    target = min(sent_unacked, key=lambda r: r["advance_minutes"])
                else:
                    pending = [r for r in rems if r.get("status") == "pending"]
                    if pending:
                        target = max(pending, key=lambda r: r["advance_minutes"])

            if target and target.get("acknowledged_at") is None:
                await tx.appointment_reminders.update_one(
                    {"id": target["id"]},
                    {"$set": {
                        "status": "acknowledged",
                        "acknowledged_at": now,
                        "acknowledged_by_user_id": current["id"],
                        "updated_at": now,
                    }},
                )
                # Suppress any pending escalation for this reminder.
                await tx.appointment_deliveries.update_many(
                    {
                        "reminder_id": target["id"],
                        "kind": "caregiver_escalation",
                        "state": "pending",
                    },
                    {"$set": {
                        "state": "suppressed",
                        "last_error": "reminder_acknowledged",
                        "updated_at": now,
                    }},
                )

            fresh_rems = [
                r async for r in tx.appointment_reminders.find(
                    {"appointment_id": appointment_id, "revision": appt["revision"]},
                    {"_id": 0},
                )
            ]
            return appt, fresh_rems

        appt_doc, fresh_rems = await fw.run(db, [gid], _write)
        return _serialize_appointment(appt_doc, fresh_rems)

    @router.post("/appointments/{appointment_id}/complete")
    async def complete_appointment(appointment_id: str, current=Depends(get_current_user)):
        """Explicitly mark an appointment completed and suppress remaining reminders."""
        gid = current.get("family_group_id")
        if not gid:
            raise HTTPException(status_code=403, detail="Family membership required.")
        now = datetime.now(timezone.utc)

        async def _write(tx):
            appt, _ = await _authorize_appointment(tx, appointment_id, current)
            if appt.get("status") == "canceled":
                raise HTTPException(status_code=409, detail="Canceled appointments cannot be marked completed.")
            if appt.get("status") != "completed":
                await tx.appointments.update_one(
                    {"id": appointment_id, "family_group_id": gid},
                    {"$set": {"status": "completed", "completed_at": now, "updated_at": now}},
                )
                appt = {**appt, "status": "completed", "completed_at": now, "updated_at": now}
            await sched.suppress_appointment_pending(tx, appointment_id, reason="completed", now=now)
            rems = [
                r async for r in tx.appointment_reminders.find(
                    {"appointment_id": appointment_id, "revision": appt["revision"]},
                    {"_id": 0},
                )
            ]
            return appt, rems

        appt_doc, rems = await fw.run(db, [gid], _write)
        return _serialize_appointment(appt_doc, rems)

    @router.post("/appointments/{appointment_id}/cancel")
    async def cancel_appointment(appointment_id: str, current=Depends(get_current_user)):
        """Cancel an appointment and suppress all pending reminders and deliveries."""
        gid = current.get("family_group_id")
        if not gid:
            raise HTTPException(status_code=403, detail="Family membership required.")
        now = datetime.now(timezone.utc)

        async def _write(tx):
            appt, _ = await _authorize_appointment(tx, appointment_id, current)
            if appt.get("status") == "completed":
                raise HTTPException(status_code=409, detail="Completed appointments cannot be canceled.")
            if appt.get("status") != "canceled":
                await tx.appointments.update_one(
                    {"id": appointment_id, "family_group_id": gid},
                    {"$set": {"status": "canceled", "canceled_at": now, "updated_at": now}},
                )
                appt = {**appt, "status": "canceled", "canceled_at": now, "updated_at": now}
            await sched.suppress_appointment_pending(tx, appointment_id, reason="canceled", now=now)
            rems = [
                r async for r in tx.appointment_reminders.find(
                    {"appointment_id": appointment_id, "revision": appt["revision"]},
                    {"_id": 0},
                )
            ]
            return appt, rems

        appt_doc, rems = await fw.run(db, [gid], _write)
        return _serialize_appointment(appt_doc, rems)

    @router.delete("/appointments/{appointment_id}")
    async def delete_appointment(appointment_id: str, current=Depends(get_current_user)):
        """Delete an appointment and clean up its reminders and pending deliveries."""
        gid = current.get("family_group_id")
        if not gid:
            raise HTTPException(status_code=403, detail="Family membership required.")
        now = datetime.now(timezone.utc)

        async def _write(tx):
            await _authorize_appointment(tx, appointment_id, current)
            await sched.suppress_appointment_pending(tx, appointment_id, reason="deleted", now=now)
            await tx.appointment_reminders.delete_many({"appointment_id": appointment_id})
            await tx.appointments.delete_one({"id": appointment_id, "family_group_id": gid})

        await fw.run(db, [gid], _write)
        return {"deleted": True, "id": appointment_id}

    return router
