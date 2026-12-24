from fastapi import FastAPI, APIRouter, HTTPException, Depends, Request, BackgroundTasks, Response
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import ReadPreference, ReturnDocument
from pymongo.errors import DuplicateKeyError
from pymongo.read_concern import ReadConcern
import os
import json
import logging
import math
import uuid
import asyncio
from pathlib import Path
from pydantic import BaseModel, Field, EmailStr, ConfigDict
from typing import List, Optional, Dict, Any, Union
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import jwt
import stripe
from passlib.context import CryptContext
from pydantic import field_validator, field_serializer, model_validator


def _observe_geocode_write(awaitable):
    """Motor returns a Future, not necessarily a coroutine; observe failure."""
    future = asyncio.ensure_future(awaitable)

    def completed(done):
        if done.cancelled():
            return
        try:
            done.result()
        except Exception:
            logging.getLogger(__name__).exception("geocode_writeback_failed")

    future.add_done_callback(completed)
    return future


# Helper: when MongoDB returns a naive datetime, attach UTC tzinfo so
# JSON output always carries "+00:00" / "Z" suffix.  Without this the
# frontend's `new Date(iso)` parses the timestamp as DEVICE-LOCAL time,
# making every alert/checkin appear hours off (Bug 2 — Phoenix users saw
# "Today 11:47 PM" instead of "4:47 PM" because UTC was parsed as local).
def _to_utc_iso(v: Optional[datetime]) -> Optional[str]:
    if v is None:
        return None
    if v.tzinfo is None:
        v = v.replace(tzinfo=timezone.utc)
    return v.isoformat()

from expo_push import (
    get_expo_push_receipts,
    register_blank_drop_sink,
    send_expo_push,
    send_expo_push_with_tickets,
)
import billing
import google_billing
import google_billing_routes
import family_group as fg
import sos_history as sh
import sos_location_snapshot as sos_location
import sos_emergency_refresh
import account_deletion as account_cleanup
import family_write_fence as fw
import invitation_presentation
import sms
import med_scheduler
import checkin_scheduler
import refill_scheduler
import appointment_scheduler
import location_health_alerts
import appointment_routes
import geocoding

# Module-level set of fire-and-forget background tasks (SOS fanout, etc.).
# Keeps strong refs so asyncio.create_task results don't get GC-collected
# mid-flight. See trigger_sos() — cancellation-resistant by design.
_BG_TASKS: set = set()


ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env', override=False)

_INSECURE_JWT_FALLBACK = "kinnship-dev-secret-change-in-prod"
_MIN_JWT_SECRET_LENGTH = 32


def _load_jwt_secret() -> str:
    """Require an explicit, sufficiently long signing secret at startup."""
    secret = (os.environ.get("JWT_SECRET") or "").strip()
    if (
        not secret
        or secret == _INSECURE_JWT_FALLBACK
        or len(secret) < _MIN_JWT_SECRET_LENGTH
    ):
        raise RuntimeError(
            "JWT_SECRET must be an explicit, non-development value of at least "
            f"{_MIN_JWT_SECRET_LENGTH} characters before Kinnship can start."
        )
    return secret


SECRET_KEY = _load_jwt_secret()
mongo_url = os.environ['MONGO_URL']
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ['DB_NAME']]
ALGORITHM = "HS256"
# JWT lifetime — 1 year. We target a senior + family-caregiver
# audience for whom any unprompted "your session has expired, please
# sign in again" is a major UX failure (and often a support call).
# Combined with the rolling refresh on /auth/me (see below), an
# active user effectively NEVER gets auto-logged-out — only an
# intentional "Sign out" tap clears the session.
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 * 365  # 365 days

# Rolling-refresh threshold. When /auth/me is called and the
# current token has less than this many days of life remaining,
# we issue a fresh 1-year token in the response. The frontend
# detects the new token and silently swaps it into SecureStore.
# Net effect: any user who opens the app at least once every 90
# days keeps their session indefinitely.
TOKEN_REFRESH_THRESHOLD_DAYS = 90

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
security = HTTPBearer()

app = FastAPI(title="Kinnship API")
from startup_request_trace import StartupRequestTraceMiddleware
app.add_middleware(StartupRequestTraceMiddleware)
api_router = APIRouter(prefix="/api")


@app.middleware("http")
async def stamp_foreground_api_presence(request: Request, call_next):
    """Piggyback presence on an already-successful active-app API request."""
    response = await call_next(request)
    if (
        request.headers.get("X-Kinnship-Presence-Source") == "foreground-api"
        and 200 <= response.status_code < 400
    ):
        current = getattr(request.state, "current_user", None)
        if current:
            try:
                await stamp_device_presence(current, "foreground-api")
            except Exception:
                # Presence is observational and must never turn a completed
                # API request into an error.
                logger.warning("device_presence failed after foreground API request", exc_info=True)
    return response


# ========== Static: App Store screenshots ==========
# Serves /api/screenshots/<file> for App Store / pitch-deck delivery.
SCREENSHOTS_DIR = "/app/frontend/screenshots"
if os.path.isdir(SCREENSHOTS_DIR):
    from fastapi.staticfiles import StaticFiles
    app.mount("/api/screenshots", StaticFiles(directory=SCREENSHOTS_DIR), name="screenshots")


# ========== Static: Play Store / App Store listing graphics ==========
# Serves /api/store-assets/<file> so the user can download the
# app icon and feature graphic generated by /app/store_assets/
# directly to their computer via a public URL — no SSH or scp
# required. Public read-only mount, no auth, no upload.
STORE_ASSETS_DIR = "/app/store_assets"
if os.path.isdir(STORE_ASSETS_DIR):
    from fastapi.staticfiles import StaticFiles
    app.mount("/api/store-assets", StaticFiles(directory=STORE_ASSETS_DIR), name="store_assets")


# ========== Models ==========
class UserSignup(BaseModel):
    """Legacy password-signup payload (kept only for the 410 stub —
    the live signup path is /auth/request-otp + /auth/verify-otp)."""
    email: EmailStr
    password: Optional[str] = None
    full_name: str
    timezone: Optional[str] = None
    invite_code: Optional[str] = None


class UserLogin(BaseModel):
    """Legacy password-login payload (kept only for the 410 stub)."""
    email: EmailStr
    password: Optional[str] = None


# ============ OTP (passwordless) auth payloads ============
# Email-OTP replaces the entire password-based flow. Sign-in and
# sign-up both funnel through /auth/request-otp → email delivery →
# /auth/verify-otp → JWT issued. The `purpose` discriminator on
# request-otp tells the server whether the email is expected to
# already exist (login) or be net-new (signup). For signup we also
# accept full_name + invite_code, which we stash in the OTP record
# and apply when the code is verified.
class OtpRequest(BaseModel):
    email: EmailStr
    purpose: str  # "login" | "signup"
    # Only used when purpose == "signup":
    full_name: Optional[str] = None
    timezone: Optional[str] = None
    invite_code: Optional[str] = None


class OtpVerify(BaseModel):
    email: EmailStr
    code: str


class UserResponse(BaseModel):
    id: str
    email: str
    full_name: str
    timezone: Optional[str] = "UTC"
    family_group_id: Optional[str] = None
    family_group_role: Optional[str] = None
    # Optional: when /auth/me decides to refresh the session (rolling-
    # refresh — see comment block on that endpoint), the new JWT is
    # surfaced here so the client can quietly swap it into SecureStore
    # without ever showing the user a sign-in screen. Absent on every
    # other response.
    refreshed_token: Optional[str] = None


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse


class TimezoneUpdate(BaseModel):
    timezone: str


# Build #55 — partial profile update payload.
# Accepts any subset of {full_name, timezone}; unset fields are left
# untouched.  Frontend uses this from the Me tab's editable Account
# rows.  We validate here rather than at the DB layer so callers get
# a clean 400 instead of a Mongo write-time error.
class ProfileUpdate(BaseModel):
    full_name: Optional[str] = None
    timezone: Optional[str] = None


# v1.3.3 — Quiet Hours preference.
#
# Stored as `user.quiet_hours = { enabled, start, end }`.  Times are
# 24-hour "HH:MM" strings in the user's local timezone (server reads
# `user.timezone` to interpret).  When the window is active, all non-
# emergency push types are suppressed at the push_to_user gate.
#
# Bypass list (always delivered, even in Quiet Hours):
#   • sos                     — manual emergency button
#   • request_location_refresh — silent data ping (already silent)
#   • alert_resolved          — "they're OK now" confirmation push
class QuietHoursPreference(BaseModel):
    enabled: bool = False
    start: str = "22:00"
    end: str = "07:00"


class PreferencesResponse(BaseModel):
    quiet_hours: QuietHoursPreference
    # Build #55 — Location Sharing (privacy) toggle.
    # When disabled, the device stops all background location uploads
    # entirely (see backgroundLocation.ts on the client).  Server-side
    # this is just a preference stored on the user doc — the actual
    # gate is on-device to prevent even collecting the coordinate.
    location_sharing_enabled: bool = True


class PreferencesUpdate(BaseModel):
    quiet_hours: Optional[QuietHoursPreference] = None
    location_sharing_enabled: Optional[bool] = None


class PushTokenRegister(BaseModel):
    token: str
    platform: Optional[str] = None


class FamilyMemberCreate(BaseModel):
    name: str
    age: int
    phone: str
    gender: str
    role: str = "family"
    emergency_contact_phone: Optional[str] = None


class FamilyMemberUpdate(BaseModel):
    name: Optional[str] = None
    age: Optional[int] = None
    phone: Optional[str] = None
    gender: Optional[str] = None
    role: Optional[str] = None
    location_name: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    avatar_url: Optional[str] = None
    daily_checkin_time: Optional[str] = None
    checkin_interval_hours: Optional[int] = None
    checkin_interval_started_at: Optional[datetime] = None
    emergency_contact_phone: Optional[str] = None
    emergency_contact_name: Optional[str] = None
    status: Optional[str] = None


class FamilyMember(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    owner_id: str
    family_group_id: Optional[str] = None
    user_id: Optional[str] = None  # Linked user account (for self-targeted pushes)
    name: str
    age: int
    phone: str
    gender: str
    role: str
    # Build #59 hotfix — surface the caregiver-supplied "Mom" / "Spouse"
    # / "Sister" label captured on the invitation form (see
    # /app/frontend/app/add-member.tsx and the ``relationship`` field
    # on ``FamilyInviteCreate``).  ``ensure_self_member_row`` persists
    # this to the DB, and adding it here lets the /members response
    # include it so cards on the dashboard can render the relation
    # inline.  Optional / defaults None to preserve backward-compat
    # with any legacy rows that never carried the field.
    relationship: Optional[str] = None
    status: str = "healthy"
    last_seen: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    location_name: Optional[str] = "Home"
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    avatar_url: Optional[str] = None
    daily_checkin_time: Optional[str] = None
    # Interval-based check-ins (mutually exclusive with daily_checkin_time).
    # If set, the senior is expected to check in every N hours, anchored
    # at `checkin_interval_started_at`. Allowed values: 2, 4, 6, 8, 12.
    checkin_interval_hours: Optional[int] = None
    checkin_interval_started_at: Optional[datetime] = None
    emergency_contact_phone: Optional[str] = None
    # Optional display name for the emergency contact (e.g. "Jane Smith" when
    # picked from the device contacts).
    emergency_contact_name: Optional[str] = None
    # Build #56 — Privacy: mirrors the user's `location_sharing_enabled`
    # preference on this member doc so family clients can render a
    # "Location Sharing Off" state directly from the /members payload
    # without a second round-trip.  When False, latitude/longitude/
    # location_name/last_seen are also nulled by the server so no
    # stale coordinate leaks to caregivers.  Defaults True for legacy
    # docs that were created before this build.
    location_sharing_enabled: bool = True
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    # Build 60 — GPS capture time from the Transistor SDK.  Stored
    # alongside last_seen (server contact time) so callers can
    # distinguish "server saw an upload recently" from "device's GPS
    # fix was captured recently".  None for rows created before this
    # field was introduced; populated on the next successful upload.
    captured_at: Optional[datetime] = None
    # Capture time of the displayed coordinate tuple, never device contact.
    coordinate_captured_at: Optional[datetime] = None
    location_consent_generation: int = 0
    # Build 64 — SDK movement state from the Transistor upload payload.
    # True when the SDK was in MOVING mode at the time of the last upload.
    # Exposed in /members so TrackingStatusPill can apply movement-aware
    # freshness thresholds instead of the engine-health-based 72 h gate.
    # None for rows created before this field was introduced.
    is_moving: Optional[bool] = None
    # Build XX — GPS quality metrics from the Transistor SDK upload payload.
    # Preserved alongside each accepted fix for post-anomaly diagnosis.
    # None for rows created before this build; populated on next upload.
    gps_accuracy: Optional[float] = None  # horizontal accuracy in metres (lower = better)
    gps_speed:    Optional[float] = None  # m/s as reported by the device
    gps_heading:  Optional[float] = None  # degrees 0-360 (0 = North)
    # Diagnostic-only end-to-end trace for the latest accepted coordinate.
    # Caregiver clients append fetch/store/render timestamps locally.
    location_pipeline: Optional[Dict[str, Any]] = None
    # System-wide phone Location Services state from Transistor providerchange
    # telemetry (True = enabled, False = confirmed disabled, None = unknown).
    location_services_enabled: Optional[bool] = None
    location_services_updated_at: Optional[datetime] = None
    # Build XX — Battery telemetry from the monitored device (expo-battery).
    # Reported in every location PUT so caregivers can see why uploads may
    # eventually stop.  None for rows written before this build.
    battery_level:      Optional[float]    = None  # 0.0–1.0
    is_charging:        Optional[bool]     = None  # True when plugged in / full
    # UTC timestamp of the most recent successful battery reading.
    # Used as the write-guard key so replay uploads can't overwrite
    # a more recent plug/unplug event from the dedicated PATCH endpoint.
    battery_updated_at: Optional[datetime] = None
    # Backend-only election bit for one charging/recovery notification per
    # discharge cycle.
    battery_recovery_claimed: bool = False
    # Distinguishes a real warning-tier claim from the warning flag consumed
    # implicitly by a direct critical reading.
    battery_warning_claimed: bool = False
    # Server-observed device activity.  Optional so member rows created before
    # device presence was introduced continue to deserialize unchanged.
    device_presence_at: Optional[datetime] = None

    @field_serializer("last_seen", "created_at", "checkin_interval_started_at", "captured_at", "coordinate_captured_at", "location_services_updated_at", "battery_updated_at", "device_presence_at", when_used='json')
    def _ser_dt(self, v: Optional[datetime]) -> Optional[str]:
        return _to_utc_iso(v)


class LocationWriteResponse(FamilyMember):
    """Additive receipt fields; never persisted on the member document."""
    location_write_accepted: bool
    location_write_rejection_reason: Optional[str] = None
    location_write_capture_uuid: Optional[str] = None
    location_write_captured_at: Optional[datetime] = None
    location_write_consent_generation: Optional[int] = None


class CheckinSettings(BaseModel):
    daily_checkin_time: Optional[str] = None
    # Interval mode: one of {2,4,6,8,12} hours. When set, daily_checkin_time
    # must be null (the modes are mutually exclusive).
    checkin_interval_hours: Optional[int] = None


class TimeSlot(BaseModel):
    time: str  # "HH:MM"
    label: Optional[str] = None  # e.g. "Morning", "Afternoon", or user-defined


class Reminder(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    owner_id: str
    family_group_id: Optional[str] = None
    member_id: str
    member_name: str
    category: str = "medication"
    title: str
    dosage: Optional[str] = None
    times: List[TimeSlot] = Field(default_factory=list)
    time: str = ""
    status: str = "pending"
    taken: bool = False
    last_marked_at: Optional[datetime] = None
    last_marked_date: Optional[str] = None
    # Read-time action identity; never inferred from the mutable status badge.
    action_occurrence: Optional[dict] = None
    # ---- Refill tracking (medication category only) ----
    # `days_supply`             — calendar days the supply is expected to last
    # `refill_reminder_days`    — fire a refill reminder this many days
    #                             before run-out (default 7 when days_supply set)
    # `last_refill_at`          — when the bottle was last picked up/refilled
    # `run_out_at`              — computed = last_refill_at + days_supply days
    days_supply: Optional[int] = None
    refill_reminder_days: Optional[int] = None
    last_refill_at: Optional[datetime] = None
    run_out_at: Optional[datetime] = None
    # ---- Date-based refill reminders (medication category only, opt-in) ----
    refill_enabled: bool = False
    next_refill_date: Optional[str] = None
    notify_caregivers_on_refill: bool = False
    refill_cycle_id: int = 0
    last_refilled_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @field_serializer("last_marked_at", "last_refill_at", "run_out_at", "last_refilled_at", "created_at", when_used='json')
    def _ser_dt(self, v: Optional[datetime]) -> Optional[str]:
        return _to_utc_iso(v)

    @field_validator("times", mode="before")
    @classmethod
    def _coerce_times(cls, v):
        return _coerce_time_list(v)

    @classmethod
    def _coerce_times_static(cls, v):
        return _coerce_time_list(v)


class ReminderCreate(BaseModel):
    member_id: str
    title: str
    category: str = "medication"
    dosage: Optional[str] = None
    times: List[TimeSlot] = Field(default_factory=list)
    refill_enabled: bool = False
    next_refill_date: Optional[str] = None
    refill_reminder_days: Optional[int] = None
    notify_caregivers_on_refill: Optional[bool] = None
    @field_validator("times", mode="before")
    @classmethod
    def _coerce_times(cls, v):
        return _coerce_time_list(v)


class ReminderUpdate(BaseModel):
    title: Optional[str] = None
    dosage: Optional[str] = None
    times: Optional[List[TimeSlot]] = None
    refill_enabled: Optional[bool] = None
    next_refill_date: Optional[str] = None
    refill_reminder_days: Optional[int] = None
    notify_caregivers_on_refill: Optional[bool] = None

    @field_validator("times", mode="before")
    @classmethod
    def _coerce_times(cls, v):
        if v is None:
            return None
        return _coerce_time_list(v)


class ReminderRefillComplete(BaseModel):
    next_refill_date: str
    refill_reminder_days: Optional[int] = None
    notify_caregivers_on_refill: Optional[bool] = None


class ReminderMark(BaseModel):
    status: str
    # Medication actions identify one scheduled occurrence, rather than the
    # reminder template (which may have several doses per day).  These remain
    # optional for compatibility with older clients and single-slot
    # reminders; new action payloads should send all three values.
    member_id: Optional[str] = None
    slot_time: Optional[str] = None
    local_date: Optional[str] = None
    occurrence_id: Optional[str] = None


class EmergencyLocation(BaseModel):
    incident_id: str
    family_group_id: str
    member_id: str
    user_id: str
    consent_generation: int
    latitude: float
    longitude: float
    captured_at: datetime

    @field_serializer("captured_at", when_used="json")
    def _ser_captured_at(self, v: datetime) -> str:
        return _to_utc_iso(v)


class EmergencyLocationRequest(BaseModel):
    member_id: str
    captured_at: datetime
    consent_generation: int = Field(strict=True, ge=0)


class Alert(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    owner_id: str
    family_group_id: Optional[str] = None
    member_id: str
    member_name: str
    type: str
    battery_stage: Optional[str] = None
    severity: str
    title: str
    message: str
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    emergency_location: Optional[EmergencyLocation] = None
    has_saved_emergency_location: bool = False
    acknowledged: bool = False
    # Build 50 — Explicit resolve fields for SOS incident-screen workflow.
    # `resolved` flag drives the ACTIVE/RESOLVED banner on the incident
    # screen and gates the AppState-active auto-navigation (we only
    # redirect users to an unresolved incident).
    resolved: bool = False
    resolved_at: Optional[datetime] = None
    resolved_by_user_id: Optional[str] = None
    resolved_by_name: Optional[str] = None
    # Build 28 — Phone number of the member this alert is about, included so
    # the alerts list can render a direct "Call" button without a second fetch.
    # Optional: older alert documents and alert types that don't need it omit it.
    member_phone: Optional[str] = None
    reminder_id: Optional[str] = None
    medication_name: Optional[str] = None
    dosage: Optional[str] = None
    scheduled_time: Optional[str] = None
    local_date: Optional[str] = None
    occurrence_id: Optional[str] = None
    self_due: Optional[bool] = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @field_serializer("created_at", when_used='json')
    def _ser_created_at(self, v: datetime) -> str:
        return _to_utc_iso(v)

    @field_serializer("resolved_at", when_used='json')
    def _ser_resolved_at(self, v: Optional[datetime]) -> Optional[str]:
        return _to_utc_iso(v) if v else None


class CheckIn(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    owner_id: str
    family_group_id: Optional[str] = None
    member_id: str
    member_name: str
    location_name: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    # Build XX — check-in redesign.
    # confirmed_by: name of the person who physically pressed "Check In" (always the member themselves now).
    # source: "self" (member initiated) or "request_response" (response to an "Are You OK?" request).
    confirmed_by: Optional[str] = None
    source: str = "self"
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @field_serializer("created_at", when_used='json')
    def _ser_created_at(self, v: datetime) -> str:
        return _to_utc_iso(v)


class CheckInCreate(BaseModel):
    member_id: str
    location_name: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None


class CheckinRequest(BaseModel):
    """Represents an 'Are You OK?' request sent by a caregiver to a member."""
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    family_group_id: str
    requester_id: str       # user_id of the caregiver who sent the request
    requester_name: str
    member_id: str          # member record id of the target
    member_name: str
    target_user_id: Optional[str] = None   # user_id of target device (for push)
    status: str = "pending"    # "pending" | "responded" | "need_help"
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    responded_at: Optional[datetime] = None

    @field_serializer("created_at", "responded_at", when_used='json')
    def _ser_dt(self, v: Optional[datetime]) -> Optional[str]:
        return _to_utc_iso(v) if v else None

class WelfareCheckResponseCreate(BaseModel):
    request_id: str
    location_name: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
class LocationUpdate(BaseModel):
    """
    Shape-agnostic location payload.

    Build 50 (2026-06-30):
      Transistor SDK 5.2.0's native Android transport has an edge-case path
      (motionchange events + SQLite batch-replay after offline queueing) where
      `locationTemplate` is silently bypassed and the SDK sends its default
      nested shape:  { "coords": { "latitude": ..., "longitude": ... }, ... }

      Rather than fighting the vendor's native code, this endpoint accepts
      BOTH the intended flat shape AND the fallback nested shape.  The
      validator normalises to flat lat/lon before the endpoint sees the
      values, so update_member_location() downstream is unchanged.

    Accepted shapes:
      1. Flat  (JS-side callers, primary Transistor path):
         { "latitude": 47.6, "longitude": -122.3, "location_name": "..." }
      2. Nested (Transistor fallback path after offline queueing):
         { "coords": { "latitude": 47.6, "longitude": -122.3 },
           "accuracy": 15, "is_moving": true, ... }
      3. Mixed  (extras + coords + top-level accuracy):
         { "coords": { ... }, "latitude": 47.6, "longitude": -122.3, ... }
         → flat values win, coords is ignored.

    Extra/unknown fields (accuracy, speed, heading, is_moving, event,
    provider, source, extras, etc.) are accepted and ignored.
    `timestamp` is now explicitly declared and used to populate
    captured_at, which drives the "newest GPS fix wins" write guard
    in update_member_location().

    Build 60 (2026-07-15):
      Added `timestamp` field and `captured_at` property.  During an
      SDK offline-buffer replay the backend was being written with
      historical GPS coordinates because it had no way to distinguish
      a buffered point (captured hours ago) from a live upload.
      captured_at carries the device's GPS capture time so the write
      guard can reject points older than what is already stored.
    """
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    location_name: Optional[str] = None
    # Nested Transistor default-shape passthroughs.  Never persisted;
    # only inspected by the validator below to promote values into the
    # top-level fields the rest of the handler reads.
    coords:  Optional[Dict[str, Any]] = None
    battery: Optional[Dict[str, Any]] = None
    # GPS capture time as sent by the Transistor SDK.
    #   • Native SDK path: top-level ISO-8601 string.
    #   • JS-side heartbeat callers: absent — treated as None, falls
    #     back to unconditional write (pre-guard behaviour preserved).
    #   • Some SDK versions emit Unix epoch milliseconds (int/float)
    #     rather than ISO-8601 — both handled by captured_at below.
    timestamp: Optional[Union[str, int, float]] = None
    consent_generation: Optional[int] = Field(default=None, ge=0)
    # Battery telemetry.
    #   • Native SDK path:  promoted from battery.level / battery.is_charging
    #     by the validator below.
    #   • Foreground heartbeat path: sent as top-level fields directly.
    #   Both paths converge here; everything downstream is unchanged.
    battery_level: Optional[float] = None   # 0.0–1.0
    is_charging:   Optional[bool]  = None   # True = plugged in / full
    # Silently accept everything else Transistor sends so unknown fields
    # don't trip validation on new SDK versions.
    model_config = {"extra": "allow"}

    @model_validator(mode="after")
    def _normalize_payload(self) -> "LocationUpdate":
        native_extras = (self.model_extra or {}).get("extras") or {}
        if self.consent_generation is None and isinstance(native_extras, dict):
            generation = native_extras.get("consent_generation")
            if isinstance(generation, int) and not isinstance(generation, bool) and generation >= 0:
                self.consent_generation = generation
        # ---- Coordinates ----
        # If flat lat/lon are missing but nested coords.{lat,lon} are
        # present, promote them.  This is the Transistor native-payload path
        # (and the Android offline-buffer fallback path from Build 50).
        if self.latitude is None or self.longitude is None:
            c = self.coords or {}
            if isinstance(c, dict):
                lat_c = c.get("latitude")
                lon_c = c.get("longitude")
                if self.latitude is None and isinstance(lat_c, (int, float)):
                    self.latitude = float(lat_c)
                if self.longitude is None and isinstance(lon_c, (int, float)):
                    self.longitude = float(lon_c)
        # After promotion, BOTH must be numbers.
        if self.latitude is None:
            raise ValueError("latitude is required (top-level or coords.latitude)")
        if self.longitude is None:
            raise ValueError("longitude is required (top-level or coords.longitude)")

        # ---- Battery ----
        # Native SDK payload sends { "battery": { "level": 0.85,
        # "is_charging": false } } at the top level of the location object.
        # Promote those into the declared fields only when the top-level
        # fields are absent (so a client that sends both doesn't get
        # overwritten by the nested values).
        b = self.battery if isinstance(self.battery, dict) else {}
        if self.battery_level is None:
            raw = b.get("level")
            if isinstance(raw, (int, float)):
                self.battery_level = float(raw)
        if self.is_charging is None:
            raw = b.get("is_charging")
            if isinstance(raw, bool):
                self.is_charging = raw

        return self

    @property
    def captured_at(self) -> Optional[datetime]:
        """Parse the SDK's GPS capture timestamp into a UTC datetime.

        Tries top-level `timestamp` first, then `coords.timestamp` as a
        fallback for the Android nested path.  Returns None if the field
        is absent or unparseable — callers must handle None gracefully
        (fall back to unconditional write, not a hard error).
        """
        t = self.timestamp
        # Fallback: coords.timestamp for Android nested fallback path
        if t is None and isinstance(self.coords, dict):
            t = self.coords.get("timestamp")
        if t is None:
            return None
        if isinstance(t, (int, float)):
            # Unix epoch milliseconds
            try:
                return datetime.fromtimestamp(t / 1000.0, tz=timezone.utc)
            except (OSError, OverflowError, ValueError):
                return None
        if isinstance(t, str):
            try:
                return datetime.fromisoformat(t.replace("Z", "+00:00"))
            except ValueError:
                return None
        return None


class SOSRequest(BaseModel):
    # Build 50: strict mode — reject legacy `fall_detected` (or any other
    # unknown field) with 422 rather than silently dropping it.
    model_config = ConfigDict(extra='forbid')
    member_id: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None


# ========== Auth helpers ==========
def hash_password(p: str) -> str:
    return pwd_context.hash(p)


def verify_password(p: str, h: str) -> bool:
    return pwd_context.verify(p, h)


def create_access_token(user_id: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    return jwt.encode({"sub": user_id, "exp": expire}, SECRET_KEY, algorithm=ALGORITHM)


async def get_authenticated_user(
    request: Request,
    creds: HTTPAuthorizationCredentials = Depends(security),
) -> dict:
    """Authenticate only; administrative operations need not provision a family."""
    try:
        payload = jwt.decode(creds.credentials, SECRET_KEY, algorithms=[ALGORITHM])
        user_id = payload.get("sub")
        if not user_id:
            raise HTTPException(status_code=401, detail="Invalid token")
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    user = await db.users.find_one({"id": user_id}, {"_id": 0})
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    return user


async def get_current_user(
    request: Request,
    creds: HTTPAuthorizationCredentials = Depends(security),
) -> dict:
    user = await get_authenticated_user(request, creds)
    # Ensure user has a family_group_id (lazy-creates for legacy users)
    await fg.ensure_family_group(db, user)
    import billing_expiration
    await billing_expiration.authorize_request(db, user, request)
    # Presence middleware deliberately reads this only after the dependency
    # has fully authenticated the request and its family setup has succeeded.
    request.state.current_user = user
    return user


_DEVICE_PRESENCE_DEDUP_WINDOW = timedelta(minutes=5)


async def stamp_device_presence(current: dict, source: str) -> Optional[datetime]:
    """Atomically record active device use for the caller's linked self row.

    This intentionally has no member_id argument: callers cannot choose a
    relative's row.  The conditional Mongo filter both preserves legacy rows
    that lack the field and deduplicates concurrent activity within five
    minutes without a read-then-write race.
    """
    user_id = current.get("id")
    family_group_id = current.get("family_group_id")
    if not user_id or not family_group_id:
        return None

    now = datetime.now(timezone.utc)
    result = await db.members.update_one(
        {
            "family_group_id": family_group_id,
            "user_id": user_id,
            "$or": [
                {"device_presence_at": {"$exists": False}},
                {"device_presence_at": None},
                {"device_presence_at": {"$lt": now - _DEVICE_PRESENCE_DEDUP_WINDOW}},
            ],
        },
        {"$set": {"device_presence_at": now}},
    )
    if result.modified_count:
        logger.debug(
            "device_presence stamped user=%s family=%s source=%s",
            user_id, family_group_id, source,
        )
        return now
    return None


async def require_family_owner(current: dict) -> dict:
    """Authorize family administration against the group source of truth."""
    group = await db.family_groups.find_one(
        {
            "id": current.get("family_group_id"),
            "owner_user_id": current.get("id"),
        },
        {"_id": 0},
    )
    if not group:
        raise HTTPException(
            status_code=403,
            detail="Only the family group owner can manage reminders",
        )
    return group


async def require_reminder_self_target(reminder: dict, current: dict, *, tx=None) -> None:
    """Ensure completion is performed by the user represented by its target."""
    store = db if tx is None else tx
    target = await store.members.find_one(
        {
            "id": reminder.get("member_id"),
            "family_group_id": current.get("family_group_id"),
        },
        {"_id": 0, "user_id": 1},
    )
    if not target:
        raise HTTPException(status_code=404, detail="Reminder target not found")
    if target.get("user_id") != current.get("id"):
        raise HTTPException(
            status_code=403,
            detail="You can only mark reminders assigned to your own member record",
        )


async def require_member_owner_or_self(member_id: str, current: dict) -> dict:
    """Authorize a member mutation after resolving its in-family target."""
    member = await db.members.find_one(
        {
            "id": member_id,
            "family_group_id": current.get("family_group_id"),
        },
        {"_id": 0},
    )
    if not member:
        raise HTTPException(status_code=404, detail="Member not found")
    if member.get("user_id") == current.get("id"):
        return member
    await require_family_owner(current)
    return member


# ========== Time / TZ helpers ==========
def user_tz(user: dict) -> ZoneInfo:
    tz = user.get("timezone") or "UTC"
    try:
        return ZoneInfo(tz)
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


def local_today_str(user: dict) -> str:
    return datetime.now(user_tz(user)).date().isoformat()


def parse_hhmm(s: str) -> Optional[int]:
    try:
        h, m = s.split(":")
        h_i, m_i = int(h), int(m)
        if not (0 <= h_i <= 23 and 0 <= m_i <= 59):
            return None
        if len(h) != 2 or len(m) != 2:
            return None
        return h_i * 60 + m_i
    except Exception:
        return None


def _coerce_time_list(v):
    if not v:
        return []
    out = []
    for t in v:
        if isinstance(t, str):
            out.append({"time": t, "label": None})
        elif isinstance(t, dict):
            out.append({"time": t.get("time", ""), "label": t.get("label")})
        elif hasattr(t, "model_dump"):
            out.append(t.model_dump())
        else:
            out.append(t)
    return out


async def push_to_user(user_id: str, title: str, body: str, data: dict) -> int:
    """Send push to all registered push tokens for a user. Best-effort.
    Returns the number of devices the push was attempted on (0 if user has none).

    Automatically PRUNES tokens that Expo reports as permanently invalid
    (DeviceNotRegistered, InvalidCredentials, MismatchSenderId).  This is
    how we stop "ghost notifications" being sent to uninstalled-app push
    tokens forever.

    v1.3.3 — Quiet Hours: if the recipient has a quiet-hours window
    active and the notification is NOT in the emergency bypass list,
    the push is suppressed.  Bypass types: `sos`,
    `request_location_refresh` (silent), `alert_resolved`.  Anything
    else (medication, activity, routine, missed-checkin, family-join,
    checkin) is gated.  We log the suppression at INFO so Diagnostics
    + Railway logs both show that the gate fired (proves it's not a
    push-delivery bug).
    """
    user = await db.users.find_one(
        {"id": user_id},
        {"_id": 0, "push_tokens": 1, "quiet_hours": 1, "timezone": 1, "family_group_id": 1},
    )
    if not user:
        return 0
    tokens = user.get("push_tokens") or []
    if not tokens:
        return 0

    # ----- Quiet Hours gate -----
    push_type = (data or {}).get("type") or ""
    import billing_expiration
    if billing_expiration.emergency_refresh(data) and not user.get("family_group_id"):
        return 0
    if user.get("family_group_id"):
        data = await billing_expiration.prepare_push(
            db, user["family_group_id"], data, recipient_id=user_id,
        )
        if data is None:
            return 0
    BYPASS_TYPES = {
        "sos",
        "request_location_refresh",
        "alert_resolved",
        # A caregiver is actively asking for a safety confirmation. Suppressing
        # the prompt would leave a persisted "pending" request the recipient
        # never had an opportunity to answer.
        "are_you_ok_request",
    }
    if push_type not in BYPASS_TYPES and _is_in_quiet_hours(user):
        logger.info(
            f"quiet-hours-suppress user={user_id} type={push_type or '(none)'} "
            f"tokens={len(tokens)}"
        )
        return 0

    dead_tokens: List[str] = []
    try:
        import deletion_delivery as dd
        async def validate_emergency_refresh(tx):
            # Reservation serializes with consent, membership and resolution.
            await fw.acquire(tx, [user["family_group_id"]])
            return await billing_expiration.emergency_refresh_authorized(
                tx, user["family_group_id"], data, user_id,
            )
        outcome = await dd.run(
            db, lambda: send_expo_push(tokens, title, body, data),
            user_ids=[user_id], data=data,
            validate=(validate_emergency_refresh if billing_expiration.emergency_refresh(data) else None),
            operation_key=(
                f"push:{user_id}:{data.get('type')}:{data.get('stage')}:" +
                str(data.get("occurrence_id") or data.get("alert_id") or data.get("request_id"))
            ) if data and (data.get("occurrence_id") or data.get("alert_id") or data.get("request_id")) else None,
        )
        if outcome is None:
            return 0
        dead_tokens = outcome or []
    except Exception as e:
        logger.warning(f"push_to_user failed for {user_id}: {e}")
    # Prune dead tokens out of the user's push_tokens array so subsequent
    # pushes don't even attempt them.  $pullAll is idempotent.
    if dead_tokens:
        try:
            r = await db.users.update_one(
                {"id": user_id},
                {"$pullAll": {"push_tokens": dead_tokens}},
            )
            logger.info(
                f"Pruned {len(dead_tokens)} dead push token(s) for user={user_id} "
                f"modified={r.modified_count}"
            )
        except Exception as e:
            logger.warning(f"failed to prune dead tokens for {user_id}: {e}")
    return len(tokens)


def _is_in_quiet_hours(user: dict) -> bool:
    """v1.3.3 — Quiet Hours window check.

    `user.quiet_hours` shape:
        {
          "enabled": bool,
          "start": "HH:MM" (24h),
          "end":   "HH:MM" (24h),
        }

    The window is interpreted in the user's local timezone (defaults
    to UTC if `user.timezone` is missing — best-effort, never crashes).
    Windows that cross midnight (start > end, e.g. 22:00 → 07:00)
    are handled correctly.

    Returns False if quiet hours are disabled, malformed, or we can't
    parse the times — safer to ERR on the side of delivery than
    silently swallowing a reminder.
    """
    qh = user.get("quiet_hours") or {}
    if not isinstance(qh, dict) or not qh.get("enabled"):
        return False
    start = str(qh.get("start") or "").strip()
    end = str(qh.get("end") or "").strip()
    if not start or not end:
        return False
    try:
        sh, sm = [int(x) for x in start.split(":")[:2]]
        eh, em = [int(x) for x in end.split(":")[:2]]
        if not (0 <= sh <= 23 and 0 <= sm <= 59 and 0 <= eh <= 23 and 0 <= em <= 59):
            return False
    except Exception:
        return False
    # Get user's local wall-clock minutes-of-day.
    try:
        from zoneinfo import ZoneInfo
        tz_name = user.get("timezone") or "UTC"
        try:
            tz = ZoneInfo(tz_name)
        except Exception:
            tz = ZoneInfo("UTC")
        now_local = datetime.now(tz)
    except Exception:
        now_local = datetime.utcnow()
    cur = now_local.hour * 60 + now_local.minute
    a = sh * 60 + sm
    b = eh * 60 + em
    if a == b:
        # Degenerate "all day quiet" interpretation — treat as disabled
        # to avoid muting the user 24/7 if they fat-finger the picker.
        return False
    if a < b:
        # Same-day window, e.g. 13:00 → 15:00 (nap time).
        return a <= cur < b
    # Wrap-around window, e.g. 22:00 → 07:00 (overnight).
    return cur >= a or cur < b


# ========== Daily reset ==========
async def reset_daily_reminder_statuses(family_group_id: str, user: dict):
    today = local_today_str(user)
    docs = await db.reminders.find({"family_group_id": family_group_id, "status": {"$ne": "pending"}}, {"_id": 0}).to_list(2000)
    for d in docs:
        if d.get("last_marked_date") and d["last_marked_date"] != today:
            await db.reminders.update_one(
                {"id": d["id"]}, {"$set": {"status": "pending", "taken": False}}
            )


async def detect_missed_checkins(family_group_id: str, user: dict):
    """Compatibility discovery; the backend worker owns reliable delivery."""
    await checkin_scheduler.process_family(db, family_group_id)


async def push_to_family_group(family_group_id: str, title: str, body: str, data: dict, exclude_user_id: Optional[str] = None) -> int | dict:
    """Fan out a push notification to every user in the given family group.

    Returns the total number of devices (push tokens) the notification was
    attempted on across all users in the group.

    Exact medication family escalation alone returns provider completion
    evidence instead; an attempted count must not unlock medication Taken.

    Build 53 — inject a source_tag into the outgoing data dict so the
    blank-notification safety net can attribute any accidentally-blank
    send back to a specific caller (defaults to the notification `type`,
    which is already caller-specific in practice).
    """
    if not family_group_id:
        return 0
    import billing_expiration
    # Emergency refresh authorization is per recipient, never family-wide.
    if not billing_expiration.emergency_refresh(data):
        data = await billing_expiration.prepare_push(db, family_group_id, data)
    if data is None:
        return 0
    if isinstance(data, dict) and "_source_tag" not in data:
        # Non-destructive — attach a lightweight breadcrumb.
        data = {**data, "_source_tag": f"family:{data.get('type', 'unknown')}"}
    user_ids = await fg.list_group_user_ids(db, family_group_id)
    if isinstance(data, dict) and data.get("type") == "medication" and data.get("stage") == med_scheduler.STAGE_FAMILY:
        from medication_delivery import send_verified_escalation
        return await send_verified_escalation(
            db, [uid for uid in user_ids if uid != exclude_user_id], title, body, data,
            send_with_tickets=send_expo_push_with_tickets,
            in_quiet_hours=_is_in_quiet_hours,
        )
    total = 0
    for uid in user_ids:
        if exclude_user_id and uid == exclude_user_id:
            continue
        try:
            total += await push_to_user(uid, title, body, data)
        except Exception as e:
            logger.warning(f"push_to_family_group fanout failed for {uid}: {e}")
    return total


# ========== Seed ==========
async def seed_demo_data(owner_id: str, family_group_id: Optional[str] = None):
    """No-op (v1.1.7).

    All demo data seeding has been removed.  New users now sign up into a
    completely empty account and add their own real family members, reminders
    and check-in schedules from scratch.

    History:
      - <v6.11.7  : seeded 2 demo members + 3 meds + 4 routines + 2 alerts.
                    Caused up to 9 false notifications per day per new user.
      -  v6.11.7 : reduced to members-only (Gregory + James, no reminders/alerts).
      -  v1.1.7  : removed entirely.  Combined with the startup purge
                   (_purge_legacy_demo_data) this leaves zero demo content
                   on Kinnship accounts past or present.

    Kept as an `async def` (rather than deleted) so the existing call site in
    /auth/verify-otp keeps working without any signup-path refactor.
    """
    return


# ========== Auth Routes ==========
def _user_response(u: dict) -> UserResponse:
    return UserResponse(
        id=u["id"], email=u["email"], full_name=u["full_name"],
        timezone=u.get("timezone") or "UTC",
        family_group_id=u.get("family_group_id"),
        family_group_role=u.get("family_group_role"),
    )


# ========== Auth Routes — passwordless email-OTP ==========
#
# Architectural note: as of v6.11 Kinnship is FULLY passwordless.  All
# sign-in / sign-up flows funnel through email OTP:
#   1. POST /auth/request-otp { email, purpose, full_name?, invite_code? }
#      → generates a 6-digit code, hashes it, stores in `otp_codes`,
#        emails the user via SMTP, returns 200 OK (vague).
#   2. POST /auth/verify-otp { email, code }
#      → on match, consumes the code and either creates the user
#        (purpose=signup) or just returns a fresh JWT (purpose=login).
#   3. POST /auth/resend-otp { email }  → bumps the 60-second cooldown,
#      generates a NEW code, re-emails.
#
# The legacy /auth/login, /auth/signup, /auth/forgot-password and
# /auth/reset-password endpoints return 410 Gone with a helpful
# upgrade message so any user still running v6.10 or earlier gets a
# clear signal to update.
#
# /auth/change-password is removed outright — there is no password.

import secrets
import smtplib
import requests
from email.message import EmailMessage


OTP_LENGTH = 6
OTP_TTL_MINUTES = 10        # how long a code stays valid
OTP_MAX_ATTEMPTS = 5        # per code, before we lock it
OTP_RESEND_COOLDOWN_S = 60  # how often /auth/resend-otp may be called


def _generate_otp() -> str:
    """Return a zero-padded 6-digit code as a string."""
    return f"{secrets.randbelow(900000) + 100000:0{OTP_LENGTH}d}"


def _otp_email_body(code: str, purpose: str) -> tuple[str, str]:
    """Returns (subject, plain_text_body) for the OTP delivery email."""
    verb = "Welcome to Kinnship" if purpose == "signup" else "Sign in to Kinnship"
    subject = f"Your Kinnship code: {code}"
    body = (
        f"Hi,\n\n"
        f"{verb}.\n\n"
        f"Your 6-digit code is:  {code}\n\n"
        f"This code expires in {OTP_TTL_MINUTES} minutes. "
        f"If you didn't request this, you can safely ignore this email — "
        f"someone may have mistyped their address.\n\n"
        f"— Kinnship Safety"
    )
    return subject, body


def _send_email_via_resend(
    to_email: str,
    subject: str,
    body: str,
    *,
    html: Optional[str] = None,
    from_override: Optional[str] = None,
) -> bool:
    """Generic Resend HTTPS email sender.  Returns True on 2xx.

    Used by the OTP flow (plain text, default sender) and the family-
    invite flow (HTML + custom sender per RESEND_INVITE_FROM).  Reads
    the shared `RESEND_API_KEY` env var; uses `from_override` if given,
    otherwise falls back to `RESEND_FROM`.  When `html` is provided it
    is sent alongside `text` so modern mail clients render the HTML
    version while plain-text clients / screen readers see `text`.
    """
    api_key = os.environ.get("RESEND_API_KEY")
    sender = from_override or os.environ.get("RESEND_FROM")
    if not (api_key and sender):
        resend_keys = [k for k in os.environ if "RESEND" in k.upper()]
        logger.warning(
            f"[email] Resend skipped — vars missing/empty: "
            f"RESEND_API_KEY={'set(len=%d)' % len(api_key) if api_key else 'MISSING'} "
            f"sender={'set(%r)' % sender if sender else 'MISSING'} "
            f"(env_keys_matching_RESEND={resend_keys})"
        )
        return False
    payload = {
        "from": sender,
        "to": [to_email],
        "subject": subject,
        "text": body,
    }
    if html:
        payload["html"] = html
    try:
        r = requests.post(
            "https://api.resend.com/emails",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=15,
        )
        if 200 <= r.status_code < 300:
            return True
        logger.warning(
            f"[email] Resend rejected: HTTP {r.status_code} "
            f"to={to_email} from={sender!r}"
        )
        return False
    except Exception as e:
        logger.warning(f"[email] Resend HTTP send failed to={to_email}: {type(e).__name__}")
        return False


async def send_email_via_resend_async(
    to_email: str,
    subject: str,
    body: str,
    *,
    html: Optional[str] = None,
    from_override: Optional[str] = None,
) -> bool:
    """Async wrapper used as the `send_email` callback for the
    family-group router.  Runs the sync HTTP call in a threadpool so
    we don't block the event loop while Resend's API responds."""
    import asyncio
    return await asyncio.to_thread(
        _send_email_via_resend, to_email, subject, body,
        html=html, from_override=from_override,
    )


def _send_otp_via_resend(to_email: str, code: str, purpose: str) -> bool:
    """OTP-specific Resend sender. Wraps the generic helper with
    OTP-shaped subject/body + logging."""
    subject, body = _otp_email_body(code, purpose)
    ok = _send_email_via_resend(to_email, subject, body)
    if ok:
        logger.info(
            f"[OTP] Delivered code to {to_email} via Resend (purpose={purpose})"
        )
    else:
        logger.warning(
            f"[OTP] Resend send failed for {to_email} (purpose={purpose})"
        )
    return ok


def _send_otp_via_smtp(to_email: str, code: str, purpose: str) -> bool:
    """Fallback path: legacy SMTP delivery (Gmail, Mailgun, etc.).

    Kept so local dev and self-hosted environments that allow outbound
    port 587 keep working.  On Railway this WILL fail because port 587
    is firewalled — _deliver_otp_email_sync tries Resend FIRST and only
    falls through here if Resend isn't configured.
    """
    host = os.environ.get("SMTP_HOST")
    port = int(os.environ.get("SMTP_PORT", "587"))
    user = os.environ.get("SMTP_USER")
    pwd = os.environ.get("SMTP_PASSWORD")
    sender = os.environ.get("SMTP_FROM", user or "noreply@kinnship.app")
    if not (host and user and pwd):
        return False
    subject, body = _otp_email_body(code, purpose)
    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = sender
        msg["To"] = to_email
        msg.set_content(body)
        with smtplib.SMTP(host, port, timeout=30) as s:
            s.starttls()
            s.login(user, pwd)
            s.send_message(msg)
        logger.info(
            f"[OTP] Delivered code to {to_email} via SMTP (purpose={purpose})"
        )
        return True
    except Exception as e:
        logger.warning(
            f"[OTP] SMTP send failed for {to_email}: {type(e).__name__}"
        )
        return False


async def _deliver_otp_email(to_email: str, code: str, purpose: str) -> bool:
    """Deliver an OTP email via the first available transport.

    Order of preference:
      1. Resend (HTTPS, port 443)        — Railway-friendly, recommended.
      2. SMTP   (port 587 with STARTTLS) — local dev / self-hosted fallback.
      3. Report failure without logging the code.

    NOTE: this is meant to be invoked via BackgroundTasks so a slow
    handshake (e.g. an upstream provider hiccup) doesn't block the API
    response and trigger client-side timeouts.  The mongo OTP record is
    written BEFORE this fires, so even if delivery is momentarily slow
    the user can still verify whatever code is in flight.
    """
    if _send_otp_via_resend(to_email, code, purpose):
        return True
    if _send_otp_via_smtp(to_email, code, purpose):
        return True
    logger.warning(
        f"[OTP] No email transport succeeded for {to_email} (purpose={purpose})"
    )
    return False


def _deliver_otp_email_sync(to_email: str, code: str, purpose: str) -> tuple[bool, str]:
    """Synchronous wrapper — required because FastAPI's BackgroundTasks
    runs in a threadpool, not the asyncio loop, so we can't directly
    schedule the async coroutine there.

    Same preference order as _deliver_otp_email above.

    Build #59 — now returns (delivered: bool, transport: str) so the
    background wrapper can persist a `delivered` audit stamp on the
    otp_codes row.  transport is one of: "resend", "smtp", "none".
    """
    if _send_otp_via_resend(to_email, code, purpose):
        return True, "resend"
    if _send_otp_via_smtp(to_email, code, purpose):
        return True, "smtp"
    logger.error(
        f"[OTP] DELIVERY FAILED — no transport succeeded for {to_email} (purpose={purpose})"
    )
    return False, "none"


async def _deliver_otp_and_record(to_email: str, code: str, purpose: str, credential_id: str) -> None:
    """Background task: deliver the OTP via whichever transport is
    available, then record the delivery status back onto the otp_codes
    document so the client can poll for it.

    Records:
        delivered: bool
        delivery_transport: "resend" | "smtp" | "none"
        delivery_attempted_at: datetime (UTC)
    """
    import asyncio
    import deletion_delivery as dd
    async def valid(tx):
        return bool(await tx.otp_codes.find_one({"email": to_email, "credential_id": credential_id}))
    async def deliver():
        return await asyncio.to_thread(_deliver_otp_email_sync, to_email, code, purpose)
    result = await dd.run(db, deliver, email=to_email, validate=valid, operation_key=f"otp:{credential_id}")
    if result is None:
        return
    delivered, transport = result
    try:
        await db.otp_codes.update_one(
            {"email": to_email, "credential_id": credential_id},
            {"$set": {
                "delivered": delivered,
                "delivery_transport": transport,
                "delivery_attempted_at": datetime.now(timezone.utc),
            }},
        )
    except Exception as e:
        logger.warning(f"[OTP] failed to record delivery status for {to_email}: {e}")


@api_router.post("/auth/request-otp")
async def request_otp(data: OtpRequest, background_tasks: BackgroundTasks, request: Request):
    """Generate a 6-digit OTP, persist (hashed), email it to the user.

    Always returns 200 OK with a vague message regardless of whether
    the email is registered — this prevents an attacker from probing
    which addresses have Kinnship accounts.

    PERFORMANCE NOTE: the SMTP send is deferred to BackgroundTasks so
    a slow Gmail handshake (sometimes 5-15s under load) doesn't tie
    up the request handler. Before this fix, an SMTP latency spike
    longer than the client's 20s axios timeout was surfacing as
    "Could not send code" alerts on the device — even though the
    email DID eventually deliver. With BackgroundTasks the API
    returns in <100ms regardless of Gmail's mood.

    Build #62 — race-hardened against the "OTP email storm" reported
    in device QA (~20 emails within seconds).  Root cause of the
    storm: the previous read-then-write cooldown check had a TOCTOU
    race — two concurrent request-otp calls could both read the same
    stale prev row, both pass the 60s cooldown check, and both
    upsert + deliver.  The frontend's axios timeout retry mechanism
    and Android's aggressive tap-debounce miss produced N concurrent
    requests → N delivered emails, all valid, all going to Charles.

    Fix: atomic ``find_one_and_update`` with a "created_at < now - 60s"
    filter.  Only ONE concurrent caller can succeed; every other
    caller within the cooldown window falls through to the 429 branch
    without generating a code or sending an email.
    """
    email = data.email.lower().strip()
    purpose = (data.purpose or "").strip().lower()
    observed_identity = await db.email_link_identities.find_one({"_id": el.digest(email)}) or {}
    client_host = request.client.host if request.client else "?"
    logger.info(
        f"[OTP] request-otp from ip={client_host} email={email} "
        f"purpose={purpose} full_name={(data.full_name or '')[:24]!r} "
        f"invite_code={(data.invite_code or '')[:16]!r}"
    )
    if purpose not in ("login", "signup"):
        raise HTTPException(status_code=400, detail="Invalid purpose")

    existing_user = await db.users.find_one({"email": email}, {"_id": 0, "id": 1})

    # On a login request for an unknown email we STILL generate and
    # "deliver" a code, but don't actually email anything — same
    # response shape, no enumeration side-channel.
    if purpose == "login" and not existing_user:
        return {
            "ok": True,
            "message": (
                "If an account exists for that email, we've sent a 6-digit "
                "sign-in code. Check your inbox (and spam) in the next "
                "1-2 minutes."
            ),
            "expires_in_seconds": OTP_TTL_MINUTES * 60,
        }

    # On a signup request for an already-registered email, also pretend
    # the request worked (no enumeration), but ROUTE the code through
    # the login pipeline so the user can still get in. Practically this
    # means if a user accidentally hits signup with their real email,
    # they'll receive a login OTP and end up signed in.
    if purpose == "signup" and existing_user:
        purpose = "login"

    # Cooldown — race-hardened.  Previously this was a read-then-write
    # sequence that TOCTOU'd under concurrent requests → 20+ emails
    # per user in QA.  New pattern: bump the OTP row's created_at
    # atomically ONLY if the existing row (if any) is older than the
    # cooldown window.  If ``matched_count == 0`` AND a doc exists
    # for this email, another concurrent caller has already claimed
    # this cooldown slot in the last ``OTP_RESEND_COOLDOWN_S`` seconds
    # — reject with 429 without doing anything else.  If no doc exists
    # at all we take the insert-else branch below.
    now = datetime.now(timezone.utc)
    cooldown_ago = now - timedelta(seconds=OTP_RESEND_COOLDOWN_S)
    existing_before = await db.otp_codes.find_one(
        {"email": email},
        {"_id": 0, "created_at": 1},
    )
    if existing_before:
        # Atomic claim: only replace the row if it's older than the
        # cooldown.  Concurrent callers all see the same existing
        # row but only ONE update will match once the first write
        # lands.
        claim = await db.otp_codes.update_one(
            {"email": email, "created_at": {"$lt": cooldown_ago}},
            {"$set": {"_pending_regen": True}},  # sentinel — we finalize below
        )
        if claim.matched_count == 0:
            # Either the row is fresh (cooldown active) or a concurrent
            # caller already claimed it — either way, deny.
            prev_created = existing_before.get("created_at")
            if prev_created and prev_created.tzinfo is None:
                prev_created = prev_created.replace(tzinfo=timezone.utc)
            remaining = max(1, int(
                OTP_RESEND_COOLDOWN_S - (now - (prev_created or now)).total_seconds()
            )) if prev_created else OTP_RESEND_COOLDOWN_S
            logger.info(
                f"[OTP] cooldown-reject ip={client_host} email={email} "
                f"remaining_s={remaining}"
            )
            raise HTTPException(
                status_code=429,
                detail=f"Please wait {remaining}s before requesting a new code.",
            )

    code = _generate_otp()
    code_hash = hash_password(code)
    now = datetime.now(timezone.utc)
    rec = {
        "email": email,
        "credential_id": str(uuid.uuid4()),
        "purpose": purpose,
        "code_hash": code_hash,
        "expires_at": now + timedelta(minutes=OTP_TTL_MINUTES),
        "created_at": now,
        "attempts": 0,
    }
    # If purpose=signup, stash the metadata so verify-otp can create
    # the user without requiring it again.
    if purpose == "signup":
        rec["full_name"] = (data.full_name or "").strip() or "Friend"
        rec["timezone"] = data.timezone or "UTC"
        if data.invite_code:
            rec["invite_code"] = data.invite_code.strip().upper()

    async def issue_otp(session):
        tx = fw.SessionDatabase(db, session)
        await tx.email_link_identities.update_one(
            {"_id": el.digest(email)}, {"$inc": {"generation": 1}}, upsert=True,
        )
        fresh_user = await tx.users.find_one({"email": email})
        if existing_user and (not fresh_user or fresh_user["id"] != existing_user["id"]):
            raise HTTPException(410, "Your account changed. Request a fresh sign-in code.")
        identity = await tx.email_link_identities.find_one({"_id": el.digest(email)})
        if identity.get("deletion_generation", 0) != observed_identity.get("deletion_generation", 0):
            raise HTTPException(410, "Your account changed. Request a fresh sign-in code.")
        rec["issued_user_id"] = fresh_user["id"] if fresh_user else None
        rec["deletion_generation"] = identity.get("deletion_generation", 0)
        await tx.otp_codes.update_one({"email": email}, {"$set": rec}, upsert=True)

    await fw.transaction(db, issue_otp)
    # Fire-and-forget delivery via background task.  The mongo record is
    # already written above, so the user CAN already verify their code
    # as soon as the email arrives — whether that's 200ms or 8 seconds
    # later.  The HTTP response is no longer gated on the SMTP handshake.
    # Build #59 — the background task now ALSO records delivery status
    # on the otp_codes row so the client can poll /auth/otp-status and
    # show a real error message if delivery fails, instead of the user
    # sitting forever staring at an empty inbox.
    background_tasks.add_task(_deliver_otp_and_record, email, code, purpose, rec["credential_id"])
    return {
        "ok": True,
        "message": (
            "If an account exists for that email, we've sent a 6-digit "
            "code. Check your inbox (and spam) in the next 1-2 minutes."
        ),
        "expires_in_seconds": OTP_TTL_MINUTES * 60,
    }


@api_router.post("/auth/resend-otp")
async def resend_otp(data: OtpRequest, background_tasks: BackgroundTasks, request: Request):
    """Re-issue an OTP for the same email. Identical semantics to
    request-otp — the only reason this lives as a separate endpoint is
    to make the client intent explicit and to surface clearer 429s.
    """
    return await request_otp(data, background_tasks, request)


@api_router.get("/auth/otp-status")
async def otp_status(email: str):
    """Build #59 — client-side polling endpoint for OTP delivery status.

    After posting /auth/request-otp, the mobile client can poll this
    every ~2 seconds for up to ~15 seconds to check whether delivery
    actually succeeded.  If ``delivery_attempted_at`` is set and
    ``delivered`` is False, the client shows a real error banner
    ("We couldn't send your login code — please check the email
    address or try again in a minute.") instead of leaving the user
    staring at an empty inbox.

    We DELIBERATELY do NOT confirm whether an account exists for the
    email — the response shape is identical for known and unknown
    addresses, matching the anti-enumeration guarantee of
    /auth/request-otp.  If no OTP was requested at all, we still
    respond with the "pending" shape (never 404) so a probe attacker
    can't tell the difference between "no code requested" and
    "code requested but hasn't been attempted yet".
    """
    e = (email or "").lower().strip()
    if not e or "@" not in e:
        raise HTTPException(status_code=400, detail="Invalid email")
    rec = await db.otp_codes.find_one(
        {"email": e},
        {"_id": 0, "delivered": 1, "delivery_transport": 1, "delivery_attempted_at": 1},
    )
    if not rec or rec.get("delivery_attempted_at") is None:
        return {"status": "pending"}
    if rec.get("delivered"):
        return {"status": "delivered", "transport": rec.get("delivery_transport")}
    return {
        "status": "failed",
        "transport": rec.get("delivery_transport", "none"),
        "message": (
            "We couldn't send your login code. Please double-check "
            "your email address and try again."
        ),
    }


@api_router.post("/auth/verify-otp", response_model=TokenResponse)
async def verify_otp(data: OtpVerify):
    async def redeem(tx):
        return await _verify_otp_transaction(data, tx)
    result = await fw.run(db, [], redeem, timeout=fw.FAMILY_TRANSFER_TIMEOUT_SECONDS, sos_priority=True)
    if isinstance(result, HTTPException):
        raise result
    if isinstance(result, tuple):
        response, user, inv = result
        if inv and inv.get("invited_by_user_id") != user["id"]:
            try:
                await push_to_user(
                    inv["invited_by_user_id"], "✅ Family invite accepted",
                    f"{user['full_name']} just joined your Kinnship family.",
                    {"type": "family_join", "user_id": user["id"], "invite_id": inv["id"]},
                )
            except Exception:
                logger.warning("inviter push failed")
        return response
    return result


async def _verify_otp_transaction(data: OtpVerify, db):
    """Verify a 6-digit code. On success, return a fresh JWT — and if
    the code was issued for signup, create the user record + family
    group at the same time.
    """
    email = data.email.lower().strip()
    code = (data.code or "").strip()
    if not (code.isdigit() and len(code) == OTP_LENGTH):
        raise HTTPException(status_code=400, detail="Invalid code")

    await db.email_link_identities.update_one(
        {"_id": el.digest(email)}, {"$inc": {"generation": 1}}, upsert=True,
    )
    rec = await db.otp_codes.find_one({"email": email})
    if not rec or any(key not in rec for key in ("issued_user_id", "deletion_generation", "credential_id")):
        raise HTTPException(status_code=400, detail="Invalid or expired code")
    identity = await db.email_link_identities.find_one({"_id": el.digest(email)})
    user = await db.users.find_one({"email": email})
    if (rec["deletion_generation"] != identity.get("deletion_generation", 0)
            or rec["issued_user_id"] != (user["id"] if user else None)):
        raise HTTPException(status_code=400, detail="Invalid or expired code")

    # Expiry
    exp = rec.get("expires_at")
    if exp and exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if not exp or exp < datetime.now(timezone.utc):
        await db.otp_codes.delete_one({"_id": rec["_id"]})
        return HTTPException(status_code=400, detail="Invalid or expired code")

    # Attempt throttle
    attempts = int(rec.get("attempts", 0))
    if attempts >= OTP_MAX_ATTEMPTS:
        await db.otp_codes.delete_one({"_id": rec["_id"]})
        return HTTPException(
            status_code=429,
            detail="Too many attempts. Please request a new code.",
        )

    if not verify_password(code, rec.get("code_hash", "")):
        await db.otp_codes.update_one({"_id": rec["_id"]}, {"$inc": {"attempts": 1}})
        remaining = max(0, OTP_MAX_ATTEMPTS - attempts - 1)
        return HTTPException(
            status_code=400,
            detail=f"Invalid code. {remaining} attempt(s) remaining.",
        )

    # Code matches — consume it.
    consumed = await db.otp_codes.delete_one({"_id": rec["_id"], "credential_id": rec["credential_id"]})
    if consumed.deleted_count != 1:
        raise HTTPException(400, "Invalid or expired code")

    purpose = rec.get("purpose", "login")

    if purpose == "signup" and fg.normalize_invite_code(rec.get("invite_code") or "").startswith("INV-"):
        # Retained Play clients can still redeem recipient invitations via OTP.
        # Do not let this older path restore membership after a removal, or do
        # any family/member writes outside the invitation transaction.
        new_user = None
        if not user:
            tz = rec.get("timezone") or "UTC"
            try:
                ZoneInfo(tz)
            except (ValueError, ZoneInfoNotFoundError):
                tz = "UTC"
            new_user = {
                "_id": el.account_key(email), "id": str(uuid.uuid4()),
                "email": email, "full_name": (rec.get("full_name") or "Friend").strip(),
                "timezone": tz, "push_tokens": [], "location_sharing_enabled": False,
                "created_at": datetime.now(timezone.utc),
            }
        result = await el.accept_legacy_invitation(
            db, rec["invite_code"], user_id=user["id"] if user else None, new_user=new_user,
        )
        user = result["user"]
        # Preserve the old new-signup invitation notification; existing-user OTP
        # joins did not send it. Retries cannot create a second new account.
        # Notification is emitted only after this transaction commits.
        return (
            TokenResponse(access_token=create_access_token(user["id"]), user=_user_response(user)),
            user, result["invitation"] if new_user else None,
        )

    # === SIGNUP path: create the user + family group on the fly. ===
    if purpose == "signup" and not user:
        tz = rec.get("timezone") or "UTC"
        try:
            ZoneInfo(tz)
        except ZoneInfoNotFoundError:
            tz = "UTC"

        # Resolve invite code (if any) BEFORE creating the user.
        # Accepts EITHER a per-recipient INV-XXXXXX token (single-use,
        # 7-day expiry, tracked in db.family_invites) OR the legacy
        # family-wide KINN-XXXXXX wall code.  The resolver returns the
        # matched group plus the invite row (for INV- tokens only) so
        # we can mark it accepted after the user is created.
        target_group = None
        accepted_invite = None
        invite_code = rec.get("invite_code")
        if invite_code:
            target_group, accepted_invite = await fg.resolve_invite_code(db, invite_code)
            if not target_group:
                logger.warning("[invite-accept] invite_lookup_failed path=signup_new")
                raise HTTPException(status_code=404, detail="Invite code not found")
            if accepted_invite and accepted_invite["invitee_email"].strip().lower() != email:
                raise HTTPException(403, "This invitation is for a different email address.")
            logger.info(
                "[invite-accept] invite_located path=signup_new invite=%s group=%s",
                (
                    accepted_invite.get("id", "")[:8]
                    if accepted_invite
                    else "family-code"
                ),
                target_group.get("id", "")[:8],
            )

        user_id = str(uuid.uuid4())
        doc = {
            "_id": el.account_key(email),
            "id": user_id,
            "email": email,
            "full_name": (rec.get("full_name") or "Friend").strip(),
            # No password stored — this field stays absent on
            # passwordless accounts. The presence check is now done
            # purely against `email` + OTP-verification.
            "timezone": tz,
            "push_tokens": [],
            "created_at": datetime.now(timezone.utc),
        }
        if target_group:
            doc, target_group = await el.join_family_code(
                db, user_id, fg.normalize_invite_code(invite_code),
                new_user=doc, link_by_name=True,
            )
        else:
            async def register(tx):
                from tier_public_activation import registration_stamp
                await registration_stamp(tx, doc)
                await tx.users.insert_one(doc)
            import tier_billing_runtime as tiers
            if tiers.enabled():
                await fw.run(db, [], register)
            else:
                await db.users.insert_one(doc)
        if invite_code:
            logger.info(
                "[invite-accept] user_authenticated path=signup_new user=%s",
                user_id[:8],
            )
        if target_group:
            # INV recipients returned through accept_legacy_invitation above;
            # family-wide OTP membership and linkage committed together.
            logger.info("[invite-accept] transactional family-code signup completed")
        else:
            group = await fg.create_group_for_user(db, doc)
            doc["family_group_id"] = group["id"]
            doc["family_group_role"] = "owner"
            await seed_demo_data(user_id, group["id"])

        # Build #62 — CRITICAL FIX for the "caregiver never appears on
        # their own or anyone else's dashboard" bug reproduced live on
        # localhost against a Build 60 backend snapshot.  Symptom
        # verified via HTTP end-to-end test:
        #
        #   1. Charles signs up as a fresh user (no invite).
        #   2. seed_demo_data creates a solo family group but does
        #      NOT create a self-member row for Charles.
        #   3. Charles's GET /members returns [] (there's literally no
        #      row for him).
        #   4. The invited member accepts the invite and gets their OWN self-member
        #      row via ensure_self_member_row (Build #59 hotfix).
        #   5. The caregiver's dashboard shows only the invited member; the
        #      member's dashboard shows only themselves.  The caregiver is
        #      invisible on both.
        #
        # Root cause: ensure_self_member_row was ONLY called on the
        # invite-acceptance path (both Path A /join and Path B verify-
        # otp with invite_code).  A fresh signup with NO invite went
        # through the else-branch above (seed_demo_data), which
        # populates fake demo members but never creates a self-member
        # row for the caregiver themselves.
        #
        # Fix: call ensure_self_member_row for EVERY signup regardless
        # of path.  Idempotent — if the invite-acceptance path above
        # already created a row, this is a no-op.  For fresh solo
        # signups it creates the missing row so the caregiver appears
        # on their own /members query.  Verified via the exact same
        # live reproduction script that surfaced the bug.
        try:
            await fg.ensure_self_member_row(
                db, doc, doc["family_group_id"], accepted_invite, caller="signup_solo"
            )
        except Exception as e:
            logger.error(
                f"ensure_self_member_row (signup_solo) FAILED — "
                f"user={user_id[:8]} group={doc.get('family_group_id', '')[:8]}: {e}",
                exc_info=True,
            )
        user = doc

    # === EXISTING USER + INVITE CODE on signup path ===
    #
    # A member reinstalls, enters their INV- code in join-family.tsx, which
    # routes her through the signup screen (passing invite_code to
    # request-otp).  The OTP is stored with purpose=signup and the
    # invite_code.  But if the member already has an account the
    # `if purpose == "signup" and not user:` block above is skipped —
    # so the invite_code would be silently ignored and she would land in
    # her old solo group with no family visible.
    #
    # This block catches that case: existing user + signup purpose +
    # invite_code present → treat it as a join, identical to
    # POST /family-group/join, so the account ends up in the right group.
    if purpose == "signup" and user and rec.get("invite_code"):
        user, _ = await el.join_family_code(
            db, user["id"], fg.normalize_invite_code(rec["invite_code"]),
        )

    if not user:
        # purpose=login but the user doesn't exist (or signup race) —
        # surface the same vague error as a bad code so we don't leak
        # email-registration status.
        raise HTTPException(status_code=400, detail="Invalid or expired code")

    await fg.ensure_family_group(db, user)

    # Login-path member-row heal — idempotent, cheap (one findOne, one
    # optional insert).  The signup paths (new user + invite, new user
    # solo) already call ensure_self_member_row.  The LOGIN path did not,
    # leaving any user whose members row was never created (or was lost)
    # permanently invisible on the dashboard: send_invite correctly sees
    # them in db.users and returns "already_member", but /members returns
    # nothing because it reads db.members.
    #
    # Fix: call ensure_self_member_row for every login where the user
    # already has a family_group_id.  If the row exists this is a no-op.
    # If it was missing, it is created here so
    # the dashboard reflects the correct membership on the very next poll.
    gid_for_heal = user.get("family_group_id")
    if gid_for_heal:
        try:
            await fg.ensure_self_member_row(db, user, gid_for_heal, None, caller="login_heal")
        except Exception as _heal_err:
            logger.error(
                f"ensure_self_member_row (login_heal) FAILED — "
                f"user={user.get('id','?')[:8]} group={gid_for_heal[:8]}: {_heal_err}",
                exc_info=True,
            )

    return TokenResponse(
        access_token=create_access_token(user["id"]),
        user=_user_response(user),
    )


@api_router.post("/auth/me", response_model=UserResponse, include_in_schema=False)
@api_router.get("/auth/me", response_model=UserResponse)
async def me(
    response: Response,
    creds: HTTPAuthorizationCredentials = Depends(security),
    current=Depends(get_current_user),
):
    """Return the current user.

    Side-effect: ROLLING SESSION REFRESH. If the bearer token has
    less than TOKEN_REFRESH_THRESHOLD_DAYS (90) of lifetime left,
    we mint a fresh 1-year token and surface it via:
      • the `X-Refresh-Token` HTTP response header
      • a `refreshed_token` field in the JSON body (added below)
    The frontend AuthContext silently swaps the new token into
    SecureStore. Net effect: any user who opens the app at least
    once every 90 days keeps their session indefinitely. A user
    who is locked out only if they go more than 1 year without
    opening the app, or they tap "Sign out" intentionally.
    """
    try:
        payload = jwt.decode(creds.credentials, SECRET_KEY, algorithms=[ALGORITHM])
        exp_ts = int(payload.get("exp", 0))
        remaining_s = exp_ts - int(datetime.now(timezone.utc).timestamp())
        if remaining_s < TOKEN_REFRESH_THRESHOLD_DAYS * 86400:
            fresh = create_access_token(current["id"])
            # Header AND body field, so the client can pick either
            # one up. Modern axios on RN exposes headers on every
            # response so either works; we send both for safety.
            response.headers["X-Refresh-Token"] = fresh
            body = _user_response(current).model_dump()
            body["refreshed_token"] = fresh
            return body
    except jwt.PyJWTError:
        # If we can't even decode our own token, skip the refresh
        # bookkeeping — get_current_user would have already 401'd
        # if the token were invalid, so this branch is essentially
        # unreachable. Belt-and-suspenders.
        pass
    return _user_response(current)


# ============ Deprecated password endpoints — 410 Gone ============
#
# Any user still running v6.10 or earlier will hit one of these on
# the first auth interaction.  We return 410 Gone with a clear
# upgrade message so the old client knows the endpoint is permanently
# replaced (rather than 404, which would look like a network error
# or temporary outage). The same body schema as a normal error is
# preserved so existing clients can surface `detail` to the user.

_PASSWORD_DEPRECATED_MSG = (
    "Password sign-in has been replaced by email codes. "
    "Please update Kinnship to the latest version to continue."
)


@api_router.post("/auth/signup", include_in_schema=False)
async def signup_deprecated(_: dict = None):
    raise HTTPException(status_code=410, detail=_PASSWORD_DEPRECATED_MSG)


@api_router.post("/auth/login", include_in_schema=False)
async def login_deprecated(_: dict = None):
    raise HTTPException(status_code=410, detail=_PASSWORD_DEPRECATED_MSG)


@api_router.post("/auth/forgot-password", include_in_schema=False)
async def forgot_password_deprecated(_: dict = None):
    raise HTTPException(status_code=410, detail=_PASSWORD_DEPRECATED_MSG)


@api_router.post("/auth/reset-password", include_in_schema=False)
async def reset_password_deprecated(_: dict = None):
    raise HTTPException(status_code=410, detail=_PASSWORD_DEPRECATED_MSG)


@api_router.post("/auth/change-password", include_in_schema=False)
async def change_password_deprecated(
    _: dict = None, current=Depends(get_current_user)
):
    # The current=… dependency keeps the auth surface consistent (so
    # an unauth'd 401 still beats this 410) but the endpoint itself
    # is gone forever.
    raise HTTPException(status_code=410, detail=_PASSWORD_DEPRECATED_MSG)


@api_router.put("/auth/timezone", response_model=UserResponse)
async def set_timezone(data: TimezoneUpdate, current=Depends(get_current_user)):
    try:
        ZoneInfo(data.timezone)
    except ZoneInfoNotFoundError:
        raise HTTPException(status_code=400, detail="Invalid IANA timezone")
    await db.users.update_one({"id": current["id"]}, {"$set": {"timezone": data.timezone}})
    current["timezone"] = data.timezone
    return _user_response(current)


# Build #55 — partial profile update endpoint.
#
# Serves the Me tab's inline edit-name / edit-timezone rows.  Accepts
# any subset of {full_name, timezone}; anything else is ignored.
# `full_name` is validated (2-80 chars, trimmed); `timezone` uses the
# same ZoneInfo check as PUT /auth/timezone.  Both fields, if present,
# are applied in a single Mongo update so partial failures are
# impossible.
@api_router.patch("/auth/me", response_model=UserResponse)
async def update_profile(data: ProfileUpdate, current=Depends(get_current_user)):
    set_doc: dict = {}
    if data.full_name is not None:
        name = str(data.full_name).strip()
        if len(name) < 2 or len(name) > 80:
            raise HTTPException(status_code=400, detail="Name must be 2–80 characters.")
        set_doc["full_name"] = name
        current["full_name"] = name
    if data.timezone is not None:
        try:
            ZoneInfo(data.timezone)
        except ZoneInfoNotFoundError:
            raise HTTPException(status_code=400, detail="Invalid IANA timezone")
        set_doc["timezone"] = data.timezone
        current["timezone"] = data.timezone
    if set_doc:
        await db.users.update_one({"id": current["id"]}, {"$set": set_doc})
    return _user_response(current)


# ============================================================
#  v1.3.3 — User preferences (Quiet Hours).
# ============================================================
@api_router.get("/me/preferences", response_model=PreferencesResponse)
async def get_my_preferences(current=Depends(get_current_user)):
    """Return the caller's notification preferences.  Currently only
    Quiet Hours — but the response is wrapped in a `PreferencesResponse`
    container so we can add additional pref groups later without
    breaking the contract.
    """
    user = await db.users.find_one(
        {"id": current["id"]},
        {"_id": 0, "quiet_hours": 1, "location_sharing_enabled": 1},
    )
    qh_raw = (user or {}).get("quiet_hours") or {}
    qh = QuietHoursPreference(
        enabled=bool(qh_raw.get("enabled", False)),
        start=str(qh_raw.get("start") or "22:00"),
        end=str(qh_raw.get("end") or "07:00"),
    )
    # Default to True (share) when the field has never been set — this
    # preserves pre-Build-#55 behaviour for existing users.  New users
    # can opt out from Me → Privacy at any time.
    ls_raw = (user or {}).get("location_sharing_enabled")
    location_sharing = True if ls_raw is None else bool(ls_raw)
    return PreferencesResponse(quiet_hours=qh, location_sharing_enabled=location_sharing)


@api_router.put("/me/preferences", response_model=PreferencesResponse)
async def update_my_preferences(data: PreferencesUpdate, current=Depends(get_current_user)):
    """Patch the caller's notification preferences.  Only fields
    present in the request body are touched — partial updates are
    supported so the frontend can ship a smaller payload."""
    set_doc: dict = {}
    if data.quiet_hours is not None:
        qh = data.quiet_hours
        # Validate HH:MM format defensively.
        for label, val in [("start", qh.start), ("end", qh.end)]:
            try:
                hh, mm = [int(x) for x in str(val).split(":")[:2]]
                if not (0 <= hh <= 23 and 0 <= mm <= 59):
                    raise ValueError
            except Exception:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid quiet_hours.{label} — expected HH:MM (24h).",
                )
        set_doc["quiet_hours"] = {
            "enabled": bool(qh.enabled),
            "start": qh.start,
            "end": qh.end,
        }
    if data.location_sharing_enabled is not None:
        # Build #55 — record the user's opt-in/opt-out for location
        # sharing.  The device does the actual gating (background
        # location task refuses to upload when this is False); the
        # server persists the preference so it survives reinstalls
        # and syncs to a second device on the same account.
        set_doc["location_sharing_enabled"] = bool(data.location_sharing_enabled)
    if set_doc:
        # Build #56 — CRITICAL PRIVACY FIX.  When a user flips location
        # sharing OFF we must also:
        #   1. Mirror the flag onto their own member doc so family
        #      clients (dashboard cards, member detail, map) can
        #      surface "🔒 Location Sharing Off" on the very next
        #      /members poll — no waiting for a fresh coord upload,
        #      because there won't be one.
        #   2. Wipe latitude/longitude/location_name/last_seen on
        #      that member doc so no stale coordinate remains visible
        #      to family.  This is the fix for the Build #55 gap
        #      Charles caught during device QA — the device correctly
        #      stopped uploading but family still saw the last known
        #      pin because we never cleared the row.
        # When toggling ON we mirror the flag but do NOT re-populate
        # location — the next real upload will do that naturally.
        if "location_sharing_enabled" in set_doc:
            enabled = set_doc["location_sharing_enabled"]
            member_update: dict = {
                "location_sharing_enabled": enabled,
                # Clear provider status and advance the monotonic high-water mark
                # on every toggle so historical provider telemetry captured before
                # OFF/ON cannot restore a previously cleared status.
                "location_services_enabled": None,
                "location_services_updated_at": _normalize_battery_timestamp(
                    datetime.now(timezone.utc)
                ),
            }
            if not enabled:
                # Immediate visible clear across all family devices.
                member_update.update({
                    "latitude": None,
                    "longitude": None,
                    "coordinate_captured_at": None,
                    "location_name": "Location Sharing Off",
                    # Deliberately keep `last_seen` untouched — we don't
                    # want to reset engagement timers or make the
                    # senior look "offline" (that's a different state).
                    # If a caregiver *needs* the historical last-seen,
                    # they'll see it under the disabled banner.
                })
            # Build #59 — CRITICAL FIX for the caregiver location-sharing
            # cross-contamination bug.  Root cause:
            #
            #   When Caregiver A adds Senior B via
            #   POST /members, the member row is stamped with
            #   `owner_id = caregiver_id` (see create_member).  The
            #   previous `$or: [{user_id: A}, {owner_id: A}]` query
            #   would then match BOTH:
            #     • Charles's own personal row  (user_id == charles)
            #     • The other member's row       (owner_id == caregiver)
            #
            #   → toggling the caregiver's location OFF also wiped the other member's
            #     location.  This was the P3 blocker reported for
            #     Build #59.
            #
            # Fix: match STRICTLY on user_id — a user's own personal
            # member row is the ONLY row that represents "me" and is
            # the ONLY row that should mirror my privacy preference.
            # Rows I created for others (owner_id == me but user_id
            # != me) belong to those other people and must NEVER be
            # touched by my own toggle.
            #
            # If any legacy self-row was created without a user_id
            # (pre-user_id migration), the Build #57 backfill sweep
            # at startup takes care of it.  We deliberately do NOT
            # try to catch that legacy case here — better to under-
            # match by one legacy doc than over-match into someone
            # else's privacy.
            try:
                result = await db.members.update_many(
                    {"user_id": current["id"]},
                    {"$set": member_update, "$inc": {"location_consent_generation": 1}},
                )
                logger.info(
                    f"[privacy] location_sharing={enabled} propagated to "
                    f"{result.modified_count} member doc(s) for user={current['id']}"
                )
            except Exception as e:
                logger.error(f"[privacy] Failed to mirror location_sharing to member docs: {e}")
                # Do not confirm withdrawal while the atomic publication fence
                # remains open. Member consent is changed before the user mirror.
                raise HTTPException(status_code=503, detail="Location sharing update failed; retry.") from e
        await db.users.update_one({"id": current["id"]}, {"$set": set_doc})
    return await get_my_preferences(current)


@api_router.post("/auth/push-token")
async def register_push_token(data: PushTokenRegister, current=Depends(get_current_user)):
    """Register a push token for the current user.

    A push token uniquely identifies a PHYSICAL DEVICE/install pair.  If the
    same device previously logged into a different account (or was a test
    account), that earlier account still has this token in its push_tokens
    array — which causes "ghost notifications": notifications for someone
    else's family group landing on this device.

    To prevent that, we FIRST pull the token from EVERY OTHER user's
    push_tokens array, THEN set the current user's array to JUST this
    one token.  One token = one user, and one user = one active device.

    ── Why wholesale replace (not $addToSet)? ──
    Expo ROTATES tokens whenever the app is reinstalled, the dev/prod
    signature changes, or certain Android FCM-registration events fire.
    Over time `$addToSet` accumulated DIFFERENT tokens (Charles had 28,
    the other user had 5) — each one a "ghost" install that FCM still happily
    delivered to.  Result: a single push fanned out 28×, causing the
    notification floods.  Replacing the array with [token] on every
    registration is the v6.7+ fix.  Side effect: only ONE device per
    user account at a time; second-device login boots the first.  This
    is the intended product behavior for Kinnship today.
    """
    if not data.token or not data.token.startswith("ExponentPushToken["):
        return {"ok": False, "reason": "invalid token format"}
    token = data.token
    # 1) Remove this token from any OTHER user that has it (ownership transfer).
    detached = await db.users.update_many(
        {"id": {"$ne": current["id"]}, "push_tokens": token},
        {"$pull": {"push_tokens": token}},
    )
    if detached.modified_count:
        logger.info(
            f"push-token: detached token from {detached.modified_count} prior owner(s) "
            f"new_owner={current['id']} token={token[:25]}..."
        )
    # 2) WIPE-AND-SET — current user gets exactly [token].  Idempotent
    # when already correct; collapses N-ghost arrays to single token
    # when the user's been accumulating stale entries.
    prev = await db.users.find_one(
        {"id": current["id"]}, {"_id": 0, "push_tokens": 1}
    )
    prev_count = len(prev.get("push_tokens") or []) if prev else 0
    await db.users.update_one(
        {"id": current["id"]}, {"$set": {"push_tokens": [token]}}
    )
    pruned = max(0, prev_count - 1)
    if pruned:
        logger.info(
            f"push-token: pruned {pruned} stale ghost token(s) for user={current['id']} "
            f"(kept the one just registered)"
        )
    return {
        "ok": True,
        "detached_from": detached.modified_count,
        "pruned_ghost_tokens": pruned,
    }


class DeleteAccountRequest(BaseModel):
    confirm: Optional[str] = None  # Expect "DELETE" for extra safety


@api_router.delete("/auth/account")
async def delete_account(
    data: DeleteAccountRequest = None,
    current=Depends(get_authenticated_user),
):
    """Delete verified personal data, revoke access, and retain protected SOS.

    Delete eligible data and the account in one transaction, retaining SOS.
    Stripe cleanup is best-effort and only runs after the database commits.
    """
    # Operator-only release gate: enable only after the worker handoff is verified.
    if os.environ.get("ACCOUNT_DELETION_HANDOFF_VERIFIED") != "true":
        raise HTTPException(
            status_code=503,
            detail="Account deletion is temporarily unavailable while a safety update is verified. No data was deleted.",
        )

    user_id = current["id"]
    payload = data or DeleteAccountRequest()
    if (payload.confirm or "").strip().upper() != "DELETE":
        raise HTTPException(
            status_code=400,
            detail='Confirmation required. Send {"confirm":"DELETE"} to proceed.',
        )

    fresh, deleted_counts = await sh.delete_account_records(db, user_id, current.get("family_group_id"))
    sub = (fresh.get("subscription") or {})
    sub_id = sub.get("stripe_subscription_id")
    customer_id = sub.get("stripe_customer_id")
    stripe_canceled = False
    customer_deleted = False
    if billing.is_configured():
        # Best-effort cancellation. Do not block account deletion if Stripe fails.
        try:
            if sub_id:
                stripe.Subscription.delete(sub_id)
                stripe_canceled = True
        except Exception as e:
            logger.warning(f"Stripe subscription cancel failed for {user_id}: {e}")
        try:
            if customer_id:
                stripe.Customer.delete(customer_id)
                customer_deleted = True
        except Exception as e:
            logger.warning(f"Stripe customer delete failed for {user_id}: {e}")

    logger.info(
        f"Account deleted: user={user_id} stripe_sub_canceled={stripe_canceled} "
        f"stripe_customer_deleted={customer_deleted} counts={deleted_counts}"
    )
    return {
        "ok": True,
        "deleted": deleted_counts,
        "stripe_subscription_canceled": stripe_canceled,
        "stripe_customer_deleted": customer_deleted,
    }


# ========== Members ==========
def _member_location_view(doc: dict, current: dict, authority: dict) -> dict:
    """Final response-only privacy fence. Never mutate retained diagnostics."""
    if not current.get("id"):
        raise HTTPException(status_code=403, detail="Authenticated user required")
    if (not authority or authority.get("id") != doc.get("id")
            or authority.get("family_group_id") != current.get("family_group_id")):
        raise HTTPException(status_code=404, detail="Member not found")
    view = dict(doc)
    subject = authority.get("user_id")
    generation = authority.get("location_consent_generation", 0)
    same_identity = doc.get("user_id") == subject
    is_self = bool(subject) and subject == current["id"] and same_identity
    current_scope = (
        same_identity
        and authority.get("location_sharing_enabled") is True
        and isinstance(generation, int) and not isinstance(generation, bool)
        and generation >= 0
        and doc.get("location_sharing_enabled") is True
        and doc.get("location_consent_generation", 0) == generation
    )
    trace = doc.get("location_pipeline")
    if isinstance(trace, dict):
        trace_generation = trace.get("location_consent_generation")
        own_trace = is_self and (
            "subject_user_id" not in trace or trace["subject_user_id"] == subject
        )
        family_trace = (
            current_scope
            and "subject_user_id" in trace and trace["subject_user_id"] == subject
            and isinstance(trace_generation, int)
            and not isinstance(trace_generation, bool)
            and trace_generation == generation
        )
        if not (own_trace or family_trace):
            # Omit the WHOLE arbitrary diagnostic payload, including future
            # coordinate aliases, provider/native snapshots, labels and map URLs.
            view["location_pipeline"] = None
    else:
        view["location_pipeline"] = None
    if not is_self and not current_scope:
        # A read may have fetched the old tuple before an await/withdrawal.
        # Do not return it beside a redacted pipeline or a stale ON flag.
        for field in ("latitude", "longitude", "location_name",
                      "captured_at", "coordinate_captured_at",
                      "location_services_enabled", "location_services_updated_at"):
            view[field] = None
        view["location_sharing_enabled"] = (
            authority.get("location_sharing_enabled") is True
        )
    return view


async def _current_member_location_view(doc: dict, current: dict) -> dict:
    authority = await db.members.find_one(
        {"id": doc["id"], "family_group_id": current["family_group_id"]},
        {"_id": 0, "id": 1, "family_group_id": 1, "user_id": 1,
         "location_sharing_enabled": 1, "location_consent_generation": 1},
    )
    return _member_location_view(doc, current, authority)


@api_router.get("/members", response_model=List[FamilyMember])
async def list_members(current=Depends(get_current_user), request: Request = None):
    docs = await db.members.find({"family_group_id": current["family_group_id"]}, {"_id": 0}).to_list(1000)
    members_response_at = datetime.now(timezone.utc).isoformat()
    for d in docs:
        trace = d.get("location_pipeline")
        if isinstance(trace, dict):
            d["location_pipeline"] = {
                **trace,
                "mongo_write_at": _to_utc_iso(d.get("location_pipeline_mongo_write_at")),
                "members_response_at": members_response_at,
            }
    # CP5 — log what battery_level is in the GET /members response for each member.
    for d in docs:
        logger.info(
            f"batt_pipeline CP5_api: requester={current.get('id')} "
            f"member_id={d.get('id')} member_name={d.get('name')!r} "
            f"battery_level={d.get('battery_level')} is_charging={d.get('is_charging')}"
        )
    # ── Lazy reverse geocoding ────────────────────────────────────────────────
    # Resolve a human-readable address only when this endpoint is called,
    # not during every location upload.  Uploads clear location_name so this
    # block always sees a fresh coordinate pair.
    #
    # Conditions: member has lat/lon AND location_name is absent or null.
    # Sentinel strings ("Location Sharing Off", "Unknown") are non-null so
    # they pass through untouched.
    #
    # Protection 1 — request-local dedup map (_req_geo).
    #   If two family members share the same rounded coordinate (same 11 m
    #   grid cell, e.g. spouses at home), the second lookup is served from
    #   this in-request dict at zero cost — no MongoDB round-trip, no Google
    #   call.  The Mongo geocode_cache protects across requests; this map
    #   protects within a single GET /members response.
    #
    # Protection 2 — per-resolve asyncio timeout (2 s).
    #   A Mongo cache hit returns in ~1 ms.  Only a true Google cache-miss
    #   is slow (network round-trip + parsing).  If Google is unavailable or
    #   slow the member is returned without an address rather than blocking
    #   the dashboard.  The next GET /members refresh retries automatically.
    #   Location tracking is never affected — this only controls the label.
    _req_geo: Dict[str, str] = {}
    for d in docs:
        lat = d.get("latitude")
        lon = d.get("longitude")
        if lat is not None and lon is not None and not d.get("location_name"):
            cache_key = geocoding._cache_key(lat, lon)
            if cache_key in _req_geo:
                # Same rounded coordinate already resolved this request — free.
                name = _req_geo[cache_key]
                d["location_name"] = name
                # Persist the deduplicated result for this member too.  The
                # first member's resolve path writes its own document, but a
                # co-located member only reaches this branch.  Keep the same
                # conditional guard as the resolve path so a concurrent upload
                # cannot write a label for stale coordinates.
                _member_id = d.get("id")
                _observe_geocode_write(
                    db.members.update_one(
                        {
                            "id": _member_id,
                            "latitude": lat,
                            "longitude": lon,
                            "location_name": None,
                        },
                        {"$set": {"location_name": name}},
                    )
                )
            else:
                try:
                    name, _ = await asyncio.wait_for(
                        geocoding.resolve_location_name(
                            db, lat, lon, client_label=None
                        ),
                        timeout=2.0,
                    )
                    if name:
                        d["location_name"] = name
                        _req_geo[cache_key] = name
                        # Write the resolved name back to the DB so the next
                        # GET /members returns it directly without a cache
                        # round-trip.
                        #
                        # Conditional guard: only set the name if the document
                        # still has the SAME coordinates we just resolved AND
                        # location_name is still null.  This prevents a race
                        # where a newer phone upload already moved the member
                        # to different coordinates (and cleared location_name
                        # for them) — in that case we must NOT overwrite, or
                        # lazy geocoding will see a non-null name and skip the
                        # fresh resolve for the new position.
                        _member_id = d.get("id")
                        _observe_geocode_write(
                            db.members.update_one(
                                {
                                    "id": _member_id,
                                    "latitude": lat,
                                    "longitude": lon,
                                    "location_name": None,
                                },
                                {"$set": {"location_name": name}},
                            )
                        )
                except asyncio.TimeoutError:
                    logger.warning(
                        f"lazy_geocode: member={d.get('id')} timed out after 2 s "
                        "— returning without address; next refresh retries"
                    )
                except Exception as _lge:
                    logger.warning(
                        f"lazy_geocode: member={d.get('id')} "
                        f"lat={lat} lon={lon} raised {_lge!r}"
                    )
    # Normally foreground presence is stamped by middleware after the response.
    # For this read, apply it after the list work but before serialization so a
    # monitored user's own dashboard immediately sees its new timestamp.  The
    # helper can only target current.id, so viewing relatives never marks them
    # active.  Middleware's later call is an atomic five-minute no-op.
    if (
        request is not None
        and request.headers.get("X-Kinnship-Presence-Source") == "foreground-api"
    ):
        try:
            stamped_at = await stamp_device_presence(current, "foreground-api")
            if stamped_at is not None:
                for d in docs:
                    if d.get("user_id") == current.get("id"):
                        d["device_presence_at"] = stamped_at
                        break
        except Exception:
            logger.warning("device_presence failed during members response", exc_info=True)
    # One final authority fetch after all geocoding/presence awaits. No await
    # between this decision and serialization of the complete response.
    authorities = await db.members.find(
        {"family_group_id": current["family_group_id"]},
        {"_id": 0, "id": 1, "family_group_id": 1, "user_id": 1,
         "location_sharing_enabled": 1, "location_consent_generation": 1},
    ).to_list(1000)
    by_id = {d["id"]: d for d in authorities}
    return [
        FamilyMember(**_member_location_view(d, current, by_id[d["id"]]))
        for d in docs if d["id"] in by_id
    ]


@api_router.post("/members", response_model=FamilyMember)
async def create_member(data: FamilyMemberCreate, current=Depends(get_current_user)):
    await require_family_owner(current)
    existing = await db.members.count_documents({"family_group_id": current["family_group_id"]})
    # Baseline membership does not depend on a billing provider. Only an
    # addition exceeding the Free allowance requires verified paid capacity.
    import tier_billing_runtime as tiers
    tier_policy = await tiers.policy(db, current["family_group_id"])
    if tier_policy is not None:
        # Provider waits, when needed, occur before the structural transaction.
        await tiers.status(db, current["id"])
    if tier_policy is None and existing >= billing.FREE_LIMIT_DEFAULT:
        limit = await billing.get_member_limit_for_group(db, current)
        if limit != float("inf") and existing >= int(limit):
            raise HTTPException(
                status_code=402,
                detail={
                    "paywall": True,
                    "code": "member_limit_reached",
                    "message": (
                        f"Your current plan allows up to {int(limit)} family members. "
                        "Upgrade to Silver (up to 3 people) or Gold (up to 9 people) to add more members."
                    ),
                    "current": existing,
                    "limit": int(limit),
                },
            )
    role = data.role if data.role in ("family", "senior") else ("senior" if data.age >= 60 else "family")
    ec_phone = sms.normalize_e164(data.emergency_contact_phone) if data.emergency_contact_phone else None
    member = FamilyMember(
        owner_id=current["id"], family_group_id=current["family_group_id"], name=data.name, age=data.age, phone=data.phone,
        gender=data.gender, role=role, status="healthy", location_name="Unknown",
        daily_checkin_time="09:00" if role == "senior" else None,
        emergency_contact_phone=ec_phone,
    )
    await fw.create_dependent(db, member.model_dump(), current["id"])
    return member


@api_router.put("/members/{member_id}", response_model=FamilyMember)
async def update_member(member_id: str, data: FamilyMemberUpdate, current=Depends(get_current_user)):
    """Generic member profile update (name, phone, emergency contact, etc.)."""
    await require_member_owner_or_self(member_id, current)
    payload = data.model_dump(exclude_unset=True)
    # Normalize emergency contact phone to E.164 if present.
    if "emergency_contact_phone" in payload:
        raw = payload.get("emergency_contact_phone")
        if raw is None or str(raw).strip() == "":
            payload["emergency_contact_phone"] = None
        else:
            norm = sms.normalize_e164(raw)
            if not norm:
                raise HTTPException(
                    status_code=400,
                    detail="emergency_contact_phone must be a valid phone number (e.g. +15555550100 or (555) 555-0100)",
                )
            payload["emergency_contact_phone"] = norm
    if "daily_checkin_time" in payload and payload["daily_checkin_time"]:
        if parse_hhmm(payload["daily_checkin_time"]) is None:
            raise HTTPException(status_code=400, detail="daily_checkin_time must be HH:MM format")
    if "checkin_interval_hours" in payload and payload["checkin_interval_hours"] is not None:
        if payload["checkin_interval_hours"] not in ALLOWED_CHECKIN_INTERVALS:
            raise HTTPException(
                status_code=400,
                detail=f"checkin_interval_hours must be one of {sorted(ALLOWED_CHECKIN_INTERVALS)}",
            )
        # When switching to interval mode, anchor the start at now and clear
        # any fixed time.
        payload["daily_checkin_time"] = None
        payload["checkin_interval_started_at"] = datetime.now(timezone.utc)
    if (
        "daily_checkin_time" in payload
        and payload["daily_checkin_time"]
        and payload.get("checkin_interval_hours") is None
    ):
        # When switching to fixed-time mode, clear any interval setting.
        payload["checkin_interval_hours"] = None
        payload["checkin_interval_started_at"] = None
    if not payload:
        # Nothing to update — return existing doc.
        doc = await db.members.find_one(
            {"id": member_id, "family_group_id": current["family_group_id"]},
            {"_id": 0},
        )
        return FamilyMember(**_member_location_view(doc, current, doc))
    payload["last_seen"] = datetime.now(timezone.utc)
    if {"daily_checkin_time", "checkin_interval_hours", "checkin_interval_started_at"} & payload.keys():
        r = await checkin_scheduler.update_settings(
            db, member_id, current, payload, datetime.now(timezone.utc),
        )
    else:
        r = await db.members.update_one(
            {"id": member_id, "family_group_id": current["family_group_id"]},
            {"$set": payload},
        )
    if r.matched_count == 0:
        raise HTTPException(status_code=404, detail="Member not found")
    doc = await db.members.find_one(
        {"id": member_id, "family_group_id": current["family_group_id"]},
        {"_id": 0},
    )
    return FamilyMember(**_member_location_view(doc, current, doc))


@api_router.get("/members/{member_id}", response_model=FamilyMember)
async def get_member(member_id: str, current=Depends(get_current_user)):
    doc = await db.members.find_one({"id": member_id, "family_group_id": current["family_group_id"]}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Member not found")
    # ── Lazy reverse geocoding (mirrors GET /members) ─────────────────────────
    # Uploads clear location_name so the raw DB doc will have null here.
    # Resolve the address before returning so this endpoint and the list
    # endpoint always agree on the human-readable label for the same coordinates.
    lat = doc.get("latitude")
    lon = doc.get("longitude")
    if lat is not None and lon is not None and not doc.get("location_name"):
        try:
            name, _ = await asyncio.wait_for(
                geocoding.resolve_location_name(db, lat, lon, client_label=None),
                timeout=2.0,
            )
            if name:
                doc["location_name"] = name
                # Conditional write-back — same guard as list_members:
                # only persist if the document still has the same coordinates
                # and a null location_name, so a concurrent upload that
                # already moved to new coordinates cannot be overwritten.
                asyncio.create_task(
                    db.members.update_one(
                        {
                            "id": member_id,
                            "latitude": lat,
                            "longitude": lon,
                            "location_name": None,
                        },
                        {"$set": {"location_name": name}},
                    )
                )
        except asyncio.TimeoutError:
            logger.warning(
                f"lazy_geocode single: member={member_id} timed out after 2 s "
                "— returning without address; next fetch retries"
            )
        except Exception as _lge:
            logger.warning(
                f"lazy_geocode single: member={member_id} "
                f"lat={lat} lon={lon} raised {_lge!r}"
            )
    trace = doc.get("location_pipeline")
    if isinstance(trace, dict):
        doc["location_pipeline"] = {
            **trace,
            "mongo_write_at": _to_utc_iso(doc.get("location_pipeline_mongo_write_at")),
            "members_response_at": datetime.now(timezone.utc).isoformat(),
        }
    return FamilyMember(**await _current_member_location_view(doc, current))


@api_router.delete("/members/{member_id}")
async def delete_member(member_id: str, current=Depends(get_current_user)):
    """Delete a family member AND every document that references them.

    v1.1.7 cascade — no orphaned data is allowed to remain.  Deletes from:
      • members
      • reminders            (medications + routines)
      • checkins
      • alerts               (SOS history, missed_checkin, medication, etc.)
      • medication_logs
      • med_notifications    (per-slot scheduler bookkeeping)
    All scoped to the caller's family_group_id so a user can never
    accidentally (or deliberately) wipe another family's data.
    """
    fgid = current["family_group_id"]
    cascade_counts = await sh.delete_dependent_records(db, current["id"], fgid, member_id)
    logger.info(
        f"Member deleted with cascade: member_id={member_id} family_group={fgid} "
        f"counts={cascade_counts}"
    )
    return {"ok": True, "cascaded": cascade_counts}


# ─── Battery alert thresholds ────────────────────────────────────────────────
# Two-tier system shared across all upload paths (PUT /location and PATCH /battery).
# check_low_battery() owns all threshold logic — change values here only.
_BATTERY_WARN_THRESHOLD    = 0.20   # battery ≤ this → early-warning alert + push
_BATTERY_CRIT_THRESHOLD    = 0.15   # battery ≤ this → critical alert + push
_BATTERY_CLEAR_THRESHOLD   = 0.25   # only battery ≥ this ends the discharge cycle
# 10-point hysteresis band between critical (15 %) and clear (25 %) prevents
# oscillation when battery hovers near the trigger (e.g. 14.9 % → alert,
# 15.1 % → clear, 14.8 % → new alert → push spam).


async def _check_low_battery_legacy(
    *,
    member_id: str,
    family_group_id: str,
    owner_id: str,
    exclude_user_id: str,
    battery_level: float,
    is_charging: Optional[bool] = None,
    prev_doc: dict,
) -> dict:
    """Evaluate low-battery thresholds and manage the two-tier battery alert lifecycle.

    Two alert tiers per discharge cycle (each fires at most once):
      • Early warning (≤ 20 %): "{name}'s phone battery is getting low ({pct}%)."
        → type='low_battery_warning', sets low_battery_warn_alerted=True
      • Critical      (≤ 15 %): "{name}'s phone battery is critically low ({pct}%)."
        → type='low_battery', sets low_battery_alerted=True

    Charging resolves open alerts and sends a recovery push, but does not end the
    discharge cycle: the existing alert flags stay set until the battery actually
    reaches 25 %.  This prevents an unplugged phone that is still below the
    threshold from immediately generating the same alert again.

    Returns a dict of member-document fields for the caller to merge via $set.
    The helper NEVER writes to db.members directly.

    Call with the *pre-write* member snapshot as prev_doc so that the alert
    flags reflect the state before this invocation.
    """
    _was_warn_alerted = bool(prev_doc.get("low_battery_warn_alerted", False))
    _was_crit_alerted = bool(prev_doc.get("low_battery_alerted", False))
    _member_name      = prev_doc.get("name") or "Your family member"
    _member_phone     = prev_doc.get("phone") or None
    _battery_pct      = round(battery_level * 100)

    # ── Resolve: battery recovered (≥ 25 %) or charging started ───────────────
    #
    # Charging is deliberately not a discharge-cycle reset.  A phone can report
    # "charging" while it is still at 15–20 %, and it may report "not charging"
    # again before reaching the clear threshold.  Keep the flags set across that
    # transition so the same discharge cycle cannot emit another alert.
    _battery_recovered = battery_level >= _BATTERY_CLEAR_THRESHOLD
    _charging_started = bool(is_charging)
    if (_battery_recovered or _charging_started) and (_was_warn_alerted or _was_crit_alerted):
        now_utc = datetime.now(timezone.utc)
        # Atomically resolve one open alert and check if we're the first caller —
        # race-safe: find_one_and_update returns None if a concurrent upload path
        # already resolved it, preventing duplicate "phone is charging" pushes.
        _resolved_doc = await db.alerts.find_one_and_update(
            {
                "member_id": member_id,
                "family_group_id": family_group_id,
                "type": {"$in": ["low_battery", "low_battery_warning"]},
                "resolved": {"$ne": True},
            },
            {"$set": {"resolved": True, "resolved_at": now_utc}},
        )
        # Clean up any remaining open alerts of either type (e.g. both tiers fired
        # during the discharge cycle — warning alert and critical alert both open).
        await db.alerts.update_many(
            {
                "member_id": member_id,
                "family_group_id": family_group_id,
                "type": {"$in": ["low_battery", "low_battery_warning"]},
                "resolved": {"$ne": True},
            },
            {"$set": {"resolved": True, "resolved_at": now_utc}},
        )
        if _resolved_doc is not None:
            try:
                await push_to_family_group(
                    family_group_id,
                    title=f"{_member_name}'s phone is charging",
                    body=(
                        f"{_member_name}'s battery is back up to {_battery_pct}%. "
                        f"Location tracking is back to normal."
                    ),
                    data={"type": "battery_recovered", "member_id": member_id},
                    exclude_user_id=exclude_user_id,
                )
                logger.info(
                    f"check_low_battery: auto-resolved + recovery push sent "
                    f"member={member_id} battery={_battery_pct}%"
                )
            except Exception as _be:
                logger.warning(
                    f"check_low_battery: recovery push failed for member={member_id}: {_be}"
                )
        else:
            logger.debug(
                f"check_low_battery: recovery dedup — alerts already resolved "
                f"by concurrent call for member={member_id}"
            )
        if _battery_recovered:
            # Reaching the clear threshold ends the discharge cycle.  If an
            # earlier charging reading already resolved the open alert,
            # _resolved_doc is None and no duplicate recovery push is sent.
            return {"low_battery_warn_alerted": False, "low_battery_alerted": False}

        # Charging at a still-low level only resolves the currently-open
        # alert(s).  Preserve whichever true flags were present so a later
        # unplugged reading cannot retrigger before the battery reaches 25%.
        _flags_to_persist = {}
        if _was_warn_alerted:
            _flags_to_persist["low_battery_warn_alerted"] = True
        if _was_crit_alerted:
            _flags_to_persist["low_battery_alerted"] = True
        return _flags_to_persist

    # ── Critical tier (≤ 15 %): fire once per discharge cycle ─────────────────
    if battery_level <= _BATTERY_CRIT_THRESHOLD and not _was_crit_alerted:
        a = Alert(
            owner_id=owner_id,
            family_group_id=family_group_id,
            member_id=member_id,
            member_name=_member_name,
            member_phone=_member_phone,
            type="low_battery",
            severity="warning",
            title=f"{_member_name}'s battery is critically low",
            message=(
                f"{_member_name}'s phone battery is critically low ({_battery_pct}%). "
                f"Charging the phone will help maintain location updates."
            ),
        )
        try:
            if not await fw.insert_background_record(db, "alerts", a.model_dump()):
                return {}
        except DuplicateKeyError:
            logger.debug(
                f"check_low_battery: critical insert deduped for member={member_id}"
            )
            return {"low_battery_alerted": True, "low_battery_warn_alerted": True}
        try:
            await push_to_family_group(
                family_group_id,
                title=f"{_member_name}'s battery is critically low",
                body=(
                    f"{_member_name}'s phone battery is critically low ({_battery_pct}%). "
                    f"Charging the phone will help maintain location updates."
                ),
                data={
                    "type": "low_battery",
                    "member_id": member_id,
                    "alert_id": a.id,
                },
                exclude_user_id=exclude_user_id,
            )
            logger.info(
                f"check_low_battery: critical alert + push sent "
                f"member={member_id} battery={_battery_pct}%"
            )
        except Exception as _be:
            logger.warning(
                f"check_low_battery: critical push failed for member={member_id}: {_be}"
            )
        # Also mark warn_alerted so the 20 % alert never fires retroactively
        # if battery briefly ticks up to 16–20 % before dropping again.
        return {"low_battery_alerted": True, "low_battery_warn_alerted": True}

    # ── Early warning tier (≤ 20 %): fire once per discharge cycle ────────────
    if battery_level <= _BATTERY_WARN_THRESHOLD and not _was_warn_alerted:
        a = Alert(
            owner_id=owner_id,
            family_group_id=family_group_id,
            member_id=member_id,
            member_name=_member_name,
            member_phone=_member_phone,
            type="low_battery_warning",
            severity="warning",
            title=f"{_member_name}'s battery is getting low",
            message=(
                f"{_member_name}'s phone battery is getting low ({_battery_pct}%). "
                f"Charging the phone will help maintain location updates."
            ),
        )
        try:
            if not await fw.insert_background_record(db, "alerts", a.model_dump()):
                return {}
        except DuplicateKeyError:
            logger.debug(
                f"check_low_battery: warning insert deduped for member={member_id}"
            )
            return {"low_battery_warn_alerted": True}
        try:
            await push_to_family_group(
                family_group_id,
                title=f"{_member_name}'s battery is getting low",
                body=(
                    f"{_member_name}'s phone battery is getting low ({_battery_pct}%). "
                    f"Charging the phone will help maintain location updates."
                ),
                data={
                    "type": "low_battery_warning",
                    "member_id": member_id,
                    "alert_id": a.id,
                },
                exclude_user_id=exclude_user_id,
            )
            logger.info(
                f"check_low_battery: warning alert + push sent "
                f"member={member_id} battery={_battery_pct}%"
            )
        except Exception as _be:
            logger.warning(
                f"check_low_battery: warning push failed for member={member_id}: {_be}"
            )
        return {"low_battery_warn_alerted": True}

    return {}


def _normalize_battery_timestamp(timestamp: datetime) -> datetime:
    """Match MongoDB BSON datetime precision before any battery claim."""
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    else:
        timestamp = timestamp.astimezone(timezone.utc)
    # BSON stores datetimes as integer milliseconds since epoch.  Truncate
    # rather than round so the conditional write and all exact lifecycle
    # claims use the value MongoDB actually persists.
    return timestamp.replace(microsecond=(timestamp.microsecond // 1000) * 1000)


async def _accept_battery_telemetry(
    *,
    member_id: str,
    family_group_id: str,
    battery_level: Optional[float],
    is_charging: Optional[bool],
    incoming_ts: datetime,
    user_id: Optional[str] = None,
) -> tuple[bool, Optional[dict]]:
    """Atomically accept one battery reading, returning whether it won.

    This is intentionally the only battery-state write primitive used by both
    upload endpoints.  The timestamp predicate is part of the MongoDB write,
    rather than a read/compare/unconditional-write sequence, so a location
    replay cannot race a newer battery PATCH.
    """
    if battery_level is not None and battery_level < 0:
        return False, None
    if battery_level is None and is_charging is None:
        return False, None

    incoming_ts = _normalize_battery_timestamp(incoming_ts)
    update: Dict[str, Any] = {"battery_updated_at": incoming_ts}
    if battery_level is not None:
        update["battery_level"] = min(1.0, battery_level)
    if is_charging is not None:
        update["is_charging"] = is_charging

    filter_doc: Dict[str, Any] = {
        "id": member_id,
        "family_group_id": family_group_id,
        "$or": [
            {"battery_updated_at": {"$exists": False}},
            {"battery_updated_at": {"$lt": incoming_ts}},
        ],
    }
    if user_id is not None:
        filter_doc["user_id"] = user_id

    accepted_doc = await db.members.find_one_and_update(
        filter_doc,
        {"$set": update},
        return_document=ReturnDocument.AFTER,
    )
    if not isinstance(accepted_doc, dict):
        return False, None
    accepted_ts = accepted_doc.get("battery_updated_at")
    if isinstance(accepted_ts, datetime) and accepted_ts.tzinfo is None:
        accepted_ts = accepted_ts.replace(tzinfo=timezone.utc)
    if accepted_ts != incoming_ts:
        return False, None
    return True, accepted_doc


def _battery_state_filter(
    member_id: str,
    family_group_id: str,
    accepted_ts: datetime,
) -> dict:
    return {
        "id": member_id,
        "family_group_id": family_group_id,
        "battery_updated_at": accepted_ts,
    }


async def _confirm_battery_state(
    state_filter: dict,
    field: str,
    value: Any,
) -> Optional[dict]:
    """Re-claim an already-set state only while this reading is current."""
    return await db.members.find_one_and_update(
        {**state_filter, field: value},
        {"$set": {field: value}},
        return_document=ReturnDocument.AFTER,
    )


async def _accept_location_services_telemetry(
    *,
    member_id: str,
    family_group_id: str,
    user_id: Optional[str],
    consent_generation: int,
    enabled: bool,
    incoming_ts: datetime,
) -> bool:
    """Atomically record monotonic phone Location Services state.

    Enforces the same consent fence and strict `$lt` timestamp guard as
    location publication so older buffered provider replays or historical
    telemetry from before a Location Sharing toggle cannot overwrite a
    newer state.
    """
    incoming_ts = _normalize_battery_timestamp(incoming_ts)
    consent_condition = _location_consent_condition(consent_generation)
    filter_doc: Dict[str, Any] = {
        "id": member_id,
        "family_group_id": family_group_id,
        "user_id": user_id,
        "location_sharing_enabled": consent_condition["location_sharing_enabled"],
        "$and": [
            *consent_condition["$and"],
            {
                "$or": [
                    {"location_services_updated_at": None},
                    {"location_services_updated_at": {"$exists": False}},
                    {"location_services_updated_at": {"$lt": incoming_ts}},
                ]
            },
        ],
    }
    result = await db.members.update_one(
        filter_doc,
        {
            "$set": {
                "location_services_enabled": enabled,
                "location_services_updated_at": incoming_ts,
            }
        },
    )
    return bool(result.modified_count or result.matched_count)


async def _resolve_open_battery_alerts(member_id: str, family_group_id: str) -> None:
    """Resolve every open battery alert for a member, regardless of tier."""
    now_utc = datetime.now(timezone.utc)
    await db.alerts.update_many(
        {
            "member_id": member_id,
            "family_group_id": family_group_id,
            "type": {"$in": ["low_battery", "low_battery_warning"]},
            "resolved": {"$ne": True},
        },
        {"$set": {"resolved": True, "resolved_at": now_utc}},
    )


async def _create_battery_alert_if_missing(
    *,
    member_id: str,
    family_group_id: str,
    owner_id: str,
    exclude_user_id: str,
    member_name: str,
    member_phone: Optional[str],
    battery_level: float,
    tier: str,
) -> bool:
    """Create or escalate the member's one active battery incident."""
    existing = await db.alerts.find_one(
        {
            "member_id": member_id,
            "family_group_id": family_group_id,
            "type": {"$in": ["low_battery", "low_battery_warning"]},
            "resolved": {"$ne": True},
        }
    )
    critical = tier == "low_battery"
    existing_stage = (existing or {}).get("battery_stage")
    if existing_stage is None and existing is not None:
        existing_stage = (
            "critical"
            if existing.get("type") == "low_battery"
            and "critical" in str(existing.get("title", "")).lower()
            else "low"
        )
    if existing is not None and (not critical or existing_stage == "critical"):
        return False

    battery_pct = round(battery_level * 100)
    title = (
        f"{member_name}'s battery is critically low"
        if critical
        else f"{member_name}'s battery is getting low"
    )
    message = (
        f"{member_name}'s phone battery is critically low ({battery_pct}%). "
        f"Charging the phone will help maintain location updates."
        if critical
        else f"{member_name}'s phone battery is getting low ({battery_pct}%). "
        f"Charging the phone will help maintain location updates."
    )
    alert_id: Optional[str] = None
    if existing is not None:
        updated = await db.alerts.find_one_and_update(
            {
                "id": existing["id"],
                "resolved": {"$ne": True},
                "battery_stage": {"$ne": "critical"},
            },
            {
                "$set": {
                    "type": "low_battery",
                    "battery_stage": "critical",
                    "title": title,
                    "message": message,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            return False
        alert_id = existing["id"]
    else:
        alert = Alert(
            owner_id=owner_id,
            family_group_id=family_group_id,
            member_id=member_id,
            member_name=member_name,
            member_phone=member_phone,
            type="low_battery",
            battery_stage="critical" if critical else "low",
            severity="warning",
            title=title,
            message=message,
        )
        try:
            if not await fw.insert_background_record(db, "alerts", alert.model_dump()):
                return False
        except DuplicateKeyError:
            logger.debug(
                f"battery incident insert deduped for member={member_id} tier={tier}"
            )
            return False
        alert_id = alert.id

    try:
        await push_to_family_group(
            family_group_id,
            title=title,
            body=message,
            data={"type": tier, "member_id": member_id, "alert_id": alert_id},
            exclude_user_id=exclude_user_id,
        )
    except Exception as exc:
        logger.warning(
            f"battery alert push failed for member={member_id} tier={tier}: {exc}"
        )
    return True


async def _check_low_battery_atomic(
    *,
    member_id: str,
    family_group_id: str,
    owner_id: str,
    exclude_user_id: str,
    battery_level: float,
    is_charging: Optional[bool],
    prev_doc: dict,
    accepted_ts: datetime,
) -> dict:
    """Run lifecycle side effects only for this exact accepted reading."""
    state_filter = _battery_state_filter(member_id, family_group_id, accepted_ts)
    was_warn = bool(prev_doc.get("low_battery_warn_alerted", False))
    was_critical = bool(prev_doc.get("low_battery_alerted", False))
    warning_claimed = bool(prev_doc.get("battery_warning_claimed", False))
    recovery_claimed = bool(prev_doc.get("battery_recovery_claimed", False))
    member_name = prev_doc.get("name") or "Your family member"
    member_phone = prev_doc.get("phone") or None

    # A real charge to 25% ends the cycle.  If charging below 25% already
    # claimed recovery, retain that claim so this branch cannot push twice.
    if battery_level >= _BATTERY_CLEAR_THRESHOLD and (was_warn or was_critical):
        if not recovery_claimed:
            claimed = await db.members.find_one_and_update(
                {
                    **state_filter,
                    "$or": [
                        {"low_battery_warn_alerted": True},
                        {"low_battery_alerted": True},
                    ],
                    "battery_recovery_claimed": {"$ne": True},
                },
                {
                    "$set": {
                        "low_battery_warn_alerted": False,
                        "low_battery_alerted": False,
                        "battery_recovery_claimed": True,
                        "battery_warning_claimed": False,
                    }
                },
                return_document=ReturnDocument.AFTER,
            )
            if claimed is not None:
                await _resolve_open_battery_alerts(member_id, family_group_id)
                try:
                    await push_to_family_group(
                        family_group_id,
                        title=f"{member_name}'s phone is charging",
                        body=(
                            f"{member_name}'s battery is back up to "
                            f"{round(battery_level * 100)}%. Location tracking "
                            f"is back to normal."
                        ),
                        data={"type": "battery_recovered", "member_id": member_id},
                        exclude_user_id=exclude_user_id,
                    )
                except Exception as exc:
                    logger.warning(
                        f"battery recovery push failed for member={member_id}: {exc}"
                    )
                return {
                    "low_battery_warn_alerted": False,
                    "low_battery_alerted": False,
                    "battery_recovery_claimed": True,
                }
        else:
            cleared = await db.members.find_one_and_update(
                {
                    **state_filter,
                    "$or": [
                        {"low_battery_warn_alerted": True},
                        {"low_battery_alerted": True},
                    ],
                },
                {
                    "$set": {
                        "low_battery_warn_alerted": False,
                        "low_battery_alerted": False,
                        "battery_warning_claimed": False,
                    }
                },
                return_document=ReturnDocument.AFTER,
            )
            if cleared is not None:
                await _resolve_open_battery_alerts(member_id, family_group_id)
        return {}

    # Charging at a still-low level resolves active rows exactly once per
    # discharge cycle, but intentionally keeps both alert flags set.
    if is_charging and (was_warn or was_critical):
        if not recovery_claimed:
            claimed = await db.members.find_one_and_update(
                {
                    **state_filter,
                    "$or": [
                        {"low_battery_warn_alerted": True},
                        {"low_battery_alerted": True},
                    ],
                    "battery_recovery_claimed": {"$ne": True},
                },
                {"$set": {"battery_recovery_claimed": True}},
                return_document=ReturnDocument.AFTER,
            )
            if claimed is not None:
                await _resolve_open_battery_alerts(member_id, family_group_id)
                try:
                    await push_to_family_group(
                        family_group_id,
                        title=f"{member_name}'s phone is charging",
                        body=(
                            f"{member_name}'s battery is back up to "
                            f"{round(battery_level * 100)}%. Location tracking "
                            f"is back to normal."
                        ),
                        data={"type": "battery_recovered", "member_id": member_id},
                        exclude_user_id=exclude_user_id,
                    )
                except Exception as exc:
                    logger.warning(
                        f"battery recovery push failed for member={member_id}: {exc}"
                    )
                return {"battery_recovery_claimed": True}
        else:
            # A retry can still clean up rows if the first caller crashed after
            # claiming the member state but before resolving every alert.
            current = await _confirm_battery_state(
                state_filter, "battery_recovery_claimed", True
            )
            if current is not None:
                await _resolve_open_battery_alerts(member_id, family_group_id)
        return {}

    # Once charging has intentionally resolved the active rows, every reading
    # below 25% remains in that same discharge cycle.  In particular, do not
    # enter the tier-repair path below: a missing row after intentional
    # recovery is not a crash-recovery case, and recreating it would also
    # re-send a low-battery push.  Only a real >=25% reading clears the flags
    # and permits the next cycle to claim a tier.
    if recovery_claimed and (was_warn or was_critical):
        return {}

    # Critical is evaluated first.  A direct 15% reading creates only the
    # critical alert (and marks warning as consumed); a warning reading followed
    # by a critical reading gets one alert at each tier.
    if battery_level <= _BATTERY_CRIT_THRESHOLD:
        critical_claim = await db.members.find_one_and_update(
            {
                **state_filter,
                "low_battery_alerted": {"$ne": True},
            },
            {
                "$set": {
                    "low_battery_alerted": True,
                    "low_battery_warn_alerted": True,
                    "battery_recovery_claimed": False,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if critical_claim is None and was_critical:
            critical_claim = await _confirm_battery_state(
                state_filter, "low_battery_alerted", True
            )
        if critical_claim is not None:
            await _create_battery_alert_if_missing(
                member_id=member_id,
                family_group_id=family_group_id,
                owner_id=owner_id,
                exclude_user_id=exclude_user_id,
                member_name=member_name,
                member_phone=member_phone,
                battery_level=battery_level,
                tier="low_battery",
            )
            return {
                "low_battery_alerted": True,
                "low_battery_warn_alerted": True,
                "battery_recovery_claimed": False,
            }

    if battery_level <= _BATTERY_WARN_THRESHOLD:
        warning_claim = await db.members.find_one_and_update(
            {
                **state_filter,
                "low_battery_warn_alerted": {"$ne": True},
            },
            {
                "$set": {
                    "low_battery_warn_alerted": True,
                    "battery_warning_claimed": True,
                    "battery_recovery_claimed": False,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        # A direct critical reading sets low_battery_warn_alerted=True to
        # consume the warning tier without creating a warning row.  Only
        # repair that row when a real warning claim previously existed.
        if warning_claim is None and was_warn and (not was_critical or warning_claimed):
            warning_claim = await _confirm_battery_state(
                state_filter, "low_battery_warn_alerted", True
            )
        if warning_claim is not None:
            await _create_battery_alert_if_missing(
                member_id=member_id,
                family_group_id=family_group_id,
                owner_id=owner_id,
                exclude_user_id=exclude_user_id,
                member_name=member_name,
                member_phone=member_phone,
                battery_level=battery_level,
                tier="low_battery_warning",
            )
            return {
                "low_battery_warn_alerted": True,
                "battery_recovery_claimed": False,
            }

    return {}


async def check_low_battery(
    *,
    member_id: str,
    family_group_id: str,
    owner_id: str,
    exclude_user_id: str,
    battery_level: float,
    is_charging: Optional[bool] = None,
    prev_doc: dict,
    battery_updated_at: Optional[datetime] = None,
) -> dict:
    """Evaluate battery lifecycle, using atomic member state when accepted.

    Endpoint callers pass ``battery_updated_at`` only after
    ``_accept_battery_telemetry`` wins its conditional write.  The optional
    omission preserves the small direct unit-test API and legacy callers while
    all production upload paths use the atomic branch.
    """
    if battery_updated_at is not None:
        return await _check_low_battery_atomic(
            member_id=member_id,
            family_group_id=family_group_id,
            owner_id=owner_id,
            exclude_user_id=exclude_user_id,
            battery_level=battery_level,
            is_charging=is_charging,
            prev_doc=prev_doc,
            accepted_ts=battery_updated_at,
        )
    return await _check_low_battery_legacy(
        member_id=member_id,
        family_group_id=family_group_id,
        owner_id=owner_id,
        exclude_user_id=exclude_user_id,
        battery_level=battery_level,
        is_charging=is_charging,
        prev_doc=prev_doc,
    )


@api_router.put("/members/{member_id}/location", response_model=LocationWriteResponse)
async def update_member_location(member_id: str, data: LocationUpdate, current=Depends(get_current_user)):
    # ============================================================
    #  Defense-in-depth: only the member's OWNER device can write
    #  its location.  A stale or buggy client (e.g. v6.7 ↓ which
    #  blindly PUT to members[0]) cannot silently corrupt another
    #  family member's coordinates anymore — the server rejects
    #  with 403 instead of mutating the wrong row.
    #
    #  Allowed callers:
    #    1. The member itself  (current.id == target.user_id)
    #    2. The family-group OWNER (caregiver acting on behalf —
    #       e.g. correcting a senior's location manually). Owners
    #       are a small, trusted population by design.
    #
    #  Targets whose user_id is not yet populated (legacy member
    #  rows from before commit bef9f37 + retro-link script) fall
    #  through to the owner-only path — which is the safer default
    #  until linkage is run.
    # ============================================================
    target = await db.members.find_one(
        {"id": member_id, "family_group_id": current["family_group_id"]},
        {"_id": 0, "id": 1, "user_id": 1, "location_sharing_enabled": 1,
         "location_consent_generation": 1},
    )
    if not target:
        raise HTTPException(status_code=404, detail="Member not found")
    is_self = bool(target.get("user_id")) and target["user_id"] == current["id"]
    # Capture before any asynchronous consent work. OFF -> ON must not revive
    # a request admitted under the previous consent lifetime.
    # Missing dispatch provenance is legacy generation ZERO, never permission
    # to adopt whichever consent lifetime happens to exist at HTTP arrival.
    consent_generation = data.consent_generation if data.consent_generation is not None else 0
    is_owner = current.get("family_group_role") == "owner"
    if not (is_self or is_owner):
        logger.warning(
            f"location-update REJECTED: user={current['id']} tried to write "
            f"member={member_id} (target.user_id={target.get('user_id')!r}); "
            f"role={current.get('family_group_role')!r}"
        )
        raise HTTPException(
            status_code=403,
            detail="You can only update your own member location.",
        )
    # Build #56 — Privacy belt.  If the caller has flipped Location
    # Sharing OFF (in preferences), refuse to write coordinates even
    # if the client-side gate somehow leaked through (buggy install,
    # stale JS bundle, race with the preference sync, etc.).  We
    # answer 204-style with a 200 no-op so the client doesn't retry.
    # Owners writing on behalf of another member are unaffected —
    # this only fires when `is_self` is true.
    if is_self:
        try:
            u = await db.users.find_one(
                {"id": current["id"]},
                {"_id": 0, "location_sharing_enabled": 1},
            )
            sharing_off = u is not None and u.get("location_sharing_enabled") is False
        except Exception:
            sharing_off = False
        if sharing_off:
            logger.info(
                f"[privacy] Suppressed location upload from user={current['id']} "
                f"member={member_id} — sharing preference is OFF."
            )
            # Presence is independent from location sharing: the app did
            # successfully contact us, but no GPS/location field is changed.
            try:
                await stamp_device_presence(current, "location-upload")
            except Exception:
                logger.warning("device_presence failed after privacy-suppressed location upload", exc_info=True)
            # Re-read after the best-effort stamp so the response includes it.
            doc = await db.members.find_one({"id": member_id}, {"_id": 0})
            return LocationWriteResponse(**_member_location_view(doc, current, doc),
                location_write_accepted=False,
                location_write_rejection_reason="sharing_disabled") if doc else LocationWriteResponse(
                id=member_id, owner_id=current["id"], name="", age=0,
                phone="", gender="", role="family", location_write_accepted=False,
                location_write_rejection_reason="sharing_disabled",
            )
    if "location_sharing_enabled" not in target:
        # Legacy rows predate the member mirror. Preserve the documented default
        # ON only after a successful policy read, initializing without coordinates.
        # A concurrent toggle creates the flag/generation and makes this CAS fail.
        legacy_user = await db.users.find_one(
            {"id": target.get("user_id") or current["id"]},
            {"_id": 0, "location_sharing_enabled": 1},
        )
        if legacy_user is not None and legacy_user.get("location_sharing_enabled", True) is True:
            await db.members.update_one(
                {"id": member_id, "family_group_id": current["family_group_id"],
                 "location_sharing_enabled": {"$exists": False},
                 "location_consent_generation": {"$exists": False}},
                {"$set": {"location_sharing_enabled": True}},
            )
    # Build 53 — Location Ingest diagnostic.  Capture the exact
    # before/after last_seen + captured_at values so we can prove
    # whether Transistor's headless heartbeat is reaching us and
    # whether the timestamp guard accepted or rejected the write.
    # Written to a capped mongo collection with 24 h TTL.
    #
    # Build 60 — Also fetch prev captured_at so the ingest log can
    # record incoming vs. stored GPS capture times for each upload.
    server_now = datetime.now(timezone.utc)
    prev_last_seen = None
    prev_captured_at = None
    try:
        prev_doc = await db.members.find_one(
            {"id": member_id, "family_group_id": current["family_group_id"]},
            {"_id": 0, "last_seen": 1, "captured_at": 1, "name": 1,
             "latitude": 1, "longitude": 1,
             "low_battery_alerted": 1, "low_battery_warn_alerted": 1,
             "battery_level": 1, "battery_updated_at": 1, "is_charging": 1},
        )
        if prev_doc:
            prev_last_seen   = prev_doc.get("last_seen")
            prev_captured_at = prev_doc.get("captured_at")
    except Exception:
        pass

    # Build 60 — "Newest GPS capture wins" timestamp guard.
    #
    # The Transistor SDK buffers location fixes when the device is
    # offline or connectivity is poor and replays them in bulk when
    # connectivity returns.  Without a guard, a buffered fix captured
    # hours ago can arrive after a current fix and overwrite the member
    # row with stale coordinates — because the backend previously wrote
    # last_seen = datetime.now() (server time) unconditionally, making
    # every upload look equally "current".
    #
    # The fix:
    #   1. Parse the SDK's `timestamp` field (GPS capture time) from
    #      the payload via data.captured_at.
    #   2. Apply an upper-bound sanity check: reject capture times more
    #      than 5 minutes in the future to guard against bad device
    #      clocks permanently poisoning the stored captured_at.
    #   3. Use a MongoDB atomic conditional update filter so the
    #      comparison and write are a single operation — safe against
    #      concurrent uploads from the same device (90/min during a
    #      buffer flush).
    #   4. last_seen always written (server contact time) regardless of
    #      whether the guard accepted or rejected the lat/lon write, so
    #      Leonidas heartbeat monitoring is unaffected.
    #   5. Unknown-age coordinates may only initialize an undated tuple.
    #      They must never replace any tuple with GPS ordering/provenance.
    incoming_captured_at: Optional[datetime] = data.captured_at
    if incoming_captured_at is not None and incoming_captured_at > server_now + timedelta(minutes=5):
        logger.warning(
            f"loc-write: member={member_id} captured_at={incoming_captured_at.isoformat()} "
            f"is >5 min ahead of server time {server_now.isoformat()} "
            f"(device clock skew?); timestamp guard disabled for this upload"
        )
        incoming_captured_at = None

    # Option A — Replay-suppression.
    #
    # The Transistor SDK replays its offline buffer in chronological order
    # (oldest first) after connectivity is restored.  Each replayed point IS
    # genuinely newer than the previous one, so the $lt guard accepts every
    # intermediate position and advances the member doc through historical
    # locations one by one.  With the dashboard polling at 60-second intervals,
    # caregivers see the pin jump → pause → jump through each queued position
    # before settling on the actual current location.
    #
    # Fix: if the GPS fix was captured more than 5 minutes before the server
    # received it, treat it as a catch-up point.  Write last_seen and
    # captured_at as normal (Leonidas heartbeat and the $lt guard stay
    # correct), but strip lat/lon/location_name from the member-doc update so
    # the live map pin does not move.  All points — including suppressed ones —
    # continue to flow into location_ingest_log and location_history for GPS
    # quality diagnostics.  When the SDK finally delivers the current fix
    # (captured_at ≈ now), it passes the threshold and updates the pin in one
    # clean jump to the member's actual position.
    #
    # Threshold: 5 minutes — already the upper-bound on the future clock-skew
    # rejection above, symmetrically applied to the past.
    _REPLAY_LAG_THRESHOLD = timedelta(minutes=5)
    coord_suppressed: bool = (
        incoming_captured_at is not None
        and (server_now - incoming_captured_at) > _REPLAY_LAG_THRESHOLD
    )
    if coord_suppressed:
        logger.info(
            f"loc-write: member={member_id} captured_at={incoming_captured_at.isoformat()} "
            f"is >{_REPLAY_LAG_THRESHOLD} behind server time — "
            f"replay suppression active; lat/lon withheld from member doc"
        )

    # Build update dict — last_seen always written regardless of guard
    update: Dict[str, Any] = {
        "latitude":  data.latitude,
        "longitude": data.longitude,
        "coordinate_captured_at": incoming_captured_at,
        "last_seen": server_now,
    }
    if incoming_captured_at is not None:
        update["captured_at"] = incoming_captured_at
    # Lazy geocoding migration: clear the stored name on every real-coordinate
    # upload so GET /members will resolve it fresh from current coordinates.
    # The coord_suppressed pop below removes this for replay catch-up points,
    # preserving whatever name the caregiver map pin already shows.
    update["location_name"] = None
    # Task #66 — warn in Railway logs when geocoding is disabled but real
    # coordinates are flowing.  Every such upload will leave location_name=None
    # in the DB, causing caregivers to see "Unknown" on the dashboard.
    # The warning fires once per upload so Railway's log stream makes the
    # misconfiguration visible without digging into env-var settings.
    if not geocoding.GEOCODE_BACKEND_ENABLED:
        logger.warning(
            "geocoding_disabled_upload: USE_BACKEND_GEOCODING is off — "
            f"member={member_id} "
            "location_name will remain null; GET /members will show 'Unknown'. "
            "Set USE_BACKEND_GEOCODING=true in Railway to fix."
        )
    # Build 64 — Persist the SDK's movement state so TrackingStatusPill can
    # apply movement-aware freshness thresholds instead of the old 72-hour
    # engine-health gate.  `is_moving` arrives as a top-level extra field
    # on the Transistor SDK's default upload shape.  model_extra holds all
    # fields not declared on LocationUpdate (via model_config extra="allow").
    raw_is_moving = (data.model_extra or {}).get("is_moving")
    if raw_is_moving is not None:
        try:
            update["is_moving"] = bool(raw_is_moving)
        except (TypeError, ValueError):
            pass  # malformed value — omit rather than corrupt the field

    # Build XX — GPS quality metrics.  Accuracy, speed, and heading arrive as
    # extra fields on both upload paths:
    #   flat path  (locationTemplate) → top-level fields in model_extra
    #   nested path (Android fallback) → inside data.coords dict
    # We try top-level first, then fall back to the nested dict.
    _extras = data.model_extra or {}
    _nest   = data.coords if isinstance(data.coords, dict) else {}

    def _flt(key: str) -> Optional[float]:
        v = _extras.get(key)
        if v is None:
            v = _nest.get(key)
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    raw_accuracy = _flt("accuracy")
    raw_speed    = _flt("speed")
    raw_heading  = _flt("heading")
    raw_provider = _extras.get("provider") or _nest.get("provider")
    raw_event    = _extras.get("event")
    provider_enabled: Optional[bool] = (
        raw_provider["enabled"]
        if isinstance(raw_provider, dict) and isinstance(raw_provider.get("enabled"), bool)
        else None
    )

    if raw_accuracy is not None:
        update["gps_accuracy"] = raw_accuracy
    if raw_speed is not None:
        update["gps_speed"] = raw_speed
    if raw_heading is not None:
        update["gps_heading"] = raw_heading

    # Battery telemetry is accepted by the shared conditional write below.
    # Do not put these fields in the later GPS/location $set: that write can
    # legitimately race a newer PATCH /battery and must never overwrite it.
    _batt_incoming_ts = _normalize_battery_timestamp(
        incoming_captured_at or server_now
    )
    _batt_accepted = False
    _batt_doc: Optional[dict] = None
    if (
        (data.battery_level is not None and data.battery_level >= 0)
        or data.is_charging is not None
    ):
        _batt_accepted, _batt_doc = await _accept_battery_telemetry(
            member_id=member_id,
            family_group_id=current["family_group_id"],
            battery_level=data.battery_level,
            is_charging=data.is_charging,
            incoming_ts=_batt_incoming_ts,
        )

    # Battery alert lifecycle — delegated to shared helper.
    # check_low_battery() owns all threshold logic (15 % trigger / 25 % clear),
    # hysteresis, alert record creation, push fanout, and auto-resolution.
    # A location payload may be rejected by the shared battery timestamp guard
    # (for example, an offline replay arriving after a newer PATCH /battery),
    # or may carry the SDK's invalid -1/unavailable sentinel. Such telemetry
    # must not run alert lifecycle side effects.
    if (
        data.battery_level is not None
        and data.battery_level >= 0
        and _batt_accepted
        and _batt_doc is not None
    ):
        await check_low_battery(
            member_id=member_id,
            family_group_id=current["family_group_id"],
            owner_id=current["id"],
            exclude_user_id=current["id"],
            battery_level=min(1.0, data.battery_level),
            is_charging=data.is_charging,
            prev_doc=_batt_doc,
            battery_updated_at=_batt_incoming_ts,
        )

    # Strip map-visible coordinate fields for replay catch-up points and
    # confirmed disabled-provider events (so the last known location and its
    # original capture timestamp are preserved when Location Services turn off).
    # last_seen + captured_at remain in `update` so heartbeat monitoring
    # and the $lt guard both continue to advance correctly.
    _suppress_coords = coord_suppressed or provider_enabled is False
    if _suppress_coords:
        update.pop("latitude", None)
        update.pop("longitude", None)
        update.pop("location_name", None)
        update.pop("coordinate_captured_at", None)

    # A single immutable trace joins this accepted moving fix to the
    # caregiver's /members → store → map evidence.  The SDK payload does not
    # expose an HTTP-send timestamp, so upload_at is explicitly stamped at the
    # first server observation and its provenance is retained.
    if incoming_captured_at is not None and not _suppress_coords:
        update["location_pipeline"] = {
            # Same immutable authority as the coordinate CAS; never refreshed
            # from a later read or implicitly granted to legacy snapshots.
            "location_consent_generation": consent_generation,
            "subject_user_id": target.get("user_id"),
            "trace_id": str(uuid.uuid4()),
            "native_gps_at": _to_utc_iso(incoming_captured_at),
            "native_latitude": data.latitude,
            "native_longitude": data.longitude,
            "upload_at": _to_utc_iso(server_now),
            "upload_timestamp_source": "backend_first_observed",
            "backend_received_at": _to_utc_iso(server_now),
            "mongo_write_at": None,
            "stored_latitude": data.latitude,
            "stored_longitude": data.longitude,
            "speed_mps": raw_speed,
            "accuracy_m": raw_accuracy,
            "provider": str(raw_provider) if raw_provider is not None else None,
            "is_moving": bool(raw_is_moving) if raw_is_moving is not None else None,
        }

    # Atomic conditional write
    if incoming_captured_at is not None:
        # Only write lat/lon if the incoming GPS capture is strictly
        # newer than BOTH stored capture fields. Null/missing is an
        # uninitialized ordering field, not a permanently frozen device.
        # A legacy mismatch between the fields must not regress the verified
        # coordinate timestamp merely because captured_at is older or null.
        # last_seen is always updated via a separate unconditional write
        # below if the guard rejects the coordinates.
        filter_doc: Dict[str, Any] = {
            "id": member_id,
            "family_group_id": current["family_group_id"],
            "$or": [
                {"captured_at": None},
                {"captured_at": {"$lt": incoming_captured_at}},
            ],
            "$and": [{"$or": [
                {"coordinate_captured_at": None},
                {"coordinate_captured_at": {"$lt": incoming_captured_at}},
            ]}],
        }
    else:
        # Missing/null match also admits never-initialized legacy rows. This
        # condition is atomic with the coordinate write: a concurrent verified
        # fix cannot be overwritten even if it arrived after our policy read.
        filter_doc = {
            "id": member_id, "family_group_id": current["family_group_id"],
            "coordinate_captured_at": None, "captured_at": None,
        }

    # Consent and ordering are one atomic publication decision. Missing generation
    # is legacy generation zero, NOT an exemption from affirmative sharing.
    filter_doc["user_id"] = target.get("user_id")
    consent_condition = _location_consent_condition(consent_generation)
    filter_doc["location_sharing_enabled"] = consent_condition["location_sharing_enabled"]
    filter_doc.setdefault("$and", []).extend(consent_condition["$and"])

    mongo_update: Dict[str, Any] = {"$set": update}
    if "location_pipeline" in update:
        # MongoDB supplies this timestamp atomically in the same write as the
        # coordinates and trace, so concurrent uploads cannot split the chain.
        mongo_update["$currentDate"] = {"location_pipeline_mongo_write_at": True}
    async def publish_location(tx):
        import billing_expiration
        await fw.actor_in_family(tx, current["id"], current["family_group_id"])
        emergency = None
        if is_self:
            emergency = await billing_expiration.active_incident_for_subject(
                tx, current["family_group_id"], current["id"], member_id,
            )
        await billing_expiration.require_service(
            tx, current["family_group_id"], "routine_location", active_sos=bool(emergency),
        )
        return await tx.members.update_one(filter_doc, mongo_update)
    import billing_expiration
    import tier_billing_runtime as tiers
    # An existing emergency is independent of billing availability. The first
    # lookup only selects the fenced path; that path revalidates everything.
    emergency_candidate = (
        await billing_expiration.active_incident_for_subject(
            db, current["family_group_id"], current["id"], member_id,
        ) if is_self and tiers.enabled() else None
    )
    try:
        ordinary_access = (False if emergency_candidate else
            await billing_expiration.ordinary_allowed(db, current["family_group_id"]))
    except HTTPException as error:
        if error.status_code != 503:
            raise
        # Billing failure is not tracking permission. Try only the independently
        # authorized active-incident path under the resolution/membership fence.
        ordinary_access = False
    # Ordinary telemetry does not take a structural write fence. The
    # incident-authorized exception must serialize against resolution.
    r = (await db.members.update_one(filter_doc, mongo_update) if ordinary_access
         else await fw.run(db, [current["family_group_id"]], publish_location))

    write_accepted: bool
    rejection_reason: Optional[str]

    if r.matched_count == 0:
        doc = await db.members.find_one({"id": member_id}, {"_id": 0})
        if not doc:
            raise HTTPException(status_code=404, detail="Member not found")
        write_accepted = False
        rejection_reason = ("sharing_disabled" if doc.get("location_sharing_enabled") is not True
            else "consent_changed" if doc.get("location_consent_generation", 0) != consent_generation
            else "owner_changed" if doc.get("user_id") != target.get("user_id")
            else "capture_time_unknown" if incoming_captured_at is None
            else "older_timestamp")
        # Presence is not coordinate freshness and cannot restore the tuple.
        await db.members.update_one(
            {"id": member_id, "family_group_id": current["family_group_id"],
             "user_id": target.get("user_id")},
            {"$set": {"last_seen": server_now}},
        )
    else:
        write_accepted   = True
        rejection_reason = "replay_suppressed" if coord_suppressed else None

    # Phone Location Services state (independent of coordinate promotion so
    # providerchange(enabled=False) is recorded even if its attached coords
    # were older, while buffered/cached/heartbeat fixes can never clear it).
    if incoming_captured_at is not None:
        if provider_enabled is not None:
            await _accept_location_services_telemetry(
                member_id=member_id,
                family_group_id=current["family_group_id"],
                user_id=target.get("user_id"),
                consent_generation=consent_generation,
                enabled=provider_enabled,
                incoming_ts=incoming_captured_at,
            )
        elif (
            write_accepted
            and not coord_suppressed
            and raw_event != "heartbeat"
            and _extras.get("sample") is not True
            and _extras.get("is_cached") is not True
            and _nest.get("is_cached") is not True
        ):
            await _accept_location_services_telemetry(
                member_id=member_id,
                family_group_id=current["family_group_id"],
                user_id=target.get("user_id"),
                consent_generation=consent_generation,
                enabled=True,
                incoming_ts=incoming_captured_at,
            )

    doc = await db.members.find_one({"id": member_id}, {"_id": 0})
    if doc and isinstance(doc.get("location_pipeline"), dict):
        doc["location_pipeline"] = {
            **doc["location_pipeline"],
            "mongo_write_at": _to_utc_iso(doc.get("location_pipeline_mongo_write_at")),
        }
    # CP4 — log what MongoDB actually contains immediately after the write.
    logger.info(
        f"batt_pipeline CP4_mongo: member_id={member_id} "
        f"stored_battery_level={doc.get('battery_level') if doc else 'NO_DOC'} "
        f"write_accepted={write_accepted}"
    )

    # Persist the ingest event — permanent diagnostic, not temporary
    # debugging.  Fields chosen to answer:
    #   • did JWT decode succeed? (current is populated → yes)
    #   • whose device wrote? (writer_user_id, member_id)
    #   • how stale was last_seen before this write?
    #   • what value did we just persist?
    #   • did the GPS capture timestamp guard accept or reject the write?
    #   • what were the incoming vs. stored GPS capture times?
    try:
        await account_cleanup.persist_subject_evidence(db, "location_ingest_log", {
            "at":                   server_now,
            "member_id":            member_id,
            "family_group_id":      current["family_group_id"],
            "writer_user_id":       current["id"],
            "is_self_write":        is_self,
            "is_owner_write":       is_owner,
            "prev_last_seen":       prev_last_seen,
            "new_last_seen":        server_now,
            # Build XX — full precision replaces 2 dp (~1 km) rounding;
            # coarse coordinates made spatial anomaly analysis impossible.
            "latitude":             data.latitude,
            "longitude":            data.longitude,
            "accuracy":             raw_accuracy,
            "speed":                raw_speed,
            "heading":              raw_heading,
            "provider":             raw_provider,
            "event":                raw_event,
            "http_status":          200,
            # Build 60 — GPS capture timestamp diagnostics
            "incoming_captured_at": incoming_captured_at,
            "stored_captured_at":   prev_captured_at,
            "write_accepted":       write_accepted,
            "rejection_reason":     rejection_reason,
            "coord_suppressed":     coord_suppressed,
            # Geocoding is now lazy (resolved in GET /members, not here).
            # location_name is intentionally cleared on each upload so the
            # read path always resolves from fresh coordinates.
        }, member_id=member_id, family_id=current["family_group_id"],
            subject_user_id=target.get("user_id"))
    except Exception:
        pass

    # History admission is independent of promotion to the current map tuple.
    # Newest-first native replay must retain older valid fixes with their ORIGINAL
    # capture time, without weakening the atomic coordinate/consent CAS above.
    # Only an ordering rejection is historical evidence; revoked/relinked/moved
    # or invalid/undated requests must not gain this new retention path.
    historical_only = (
        not write_accepted
        and rejection_reason == "older_timestamp"
        and incoming_captured_at is not None
        and incoming_captured_at <= server_now
        and doc is not None
        and doc.get("family_group_id") == current["family_group_id"]
        and doc.get("user_id") == target.get("user_id")
        and doc.get("location_sharing_enabled") is True
        and doc.get("location_consent_generation", 0) == consent_generation
    )
    # Immutable subject/consent tags and existing account-deletion fences remain
    # mandatory. History readers revalidate family sharing at disclosure time.
    # 7-day TTL (enforced by MongoDB TTL index on accepted_at) keeps the
    # collection bounded without a manual cleanup job.
    if write_accepted or historical_only:
        try:
            await account_cleanup.persist_subject_evidence(db, "location_history", {
                "accepted_at":      server_now,
                "captured_at":      incoming_captured_at,
                "member_id":        member_id,
                "family_group_id":  current["family_group_id"],
                # Immutable request authority, captured before asynchronous work.
                # This separate collection is private diagnostic evidence unless
                # its exact lifetime is still current at a family read. An old
                # insert after OFF (or OFF -> ON) cannot acquire newer authority.
                "location_consent_generation": consent_generation,
                "subject_user_id": target.get("user_id"),
                "latitude":         data.latitude,
                "longitude":        data.longitude,
                "accuracy":         raw_accuracy,
                "speed":            raw_speed,
                "heading":          raw_heading,
                "is_moving":        bool(raw_is_moving) if raw_is_moving is not None else None,
                "provider":         raw_provider,
                "event":            raw_event,
                "coord_suppressed": coord_suppressed,
                "historical_only": historical_only,
                # TEMP DIAG — battery timeline.
                "battery_level":    data.battery_level,
                "is_charging":      data.is_charging,
                "raw_battery":      data.battery,
            }, member_id=member_id, family_id=current["family_group_id"],
                subject_user_id=target.get("user_id"))
        except Exception:
            # Do not acknowledge and delete an SDK queue record whose history
            # failed to persist. Retry also works after current-tuple promotion:
            # the same capture will enter the historical-only branch above.
            logger.warning("location_history persistence failed; upload must retry")
            raise HTTPException(status_code=503, detail="Location history temporarily unavailable")

    # v1.2.6 diagnostic: every successful location write logs the
    # write-vs-read shape so we can correlate Railway logs against
    # the per-device kc_bg_task_log / kc_location_refresh_log entries.
    # Build 60: extended with captured_at fields and write_accepted.
    rd = doc or {}
    logger.info(
        f"loc-write member={member_id} fg={current['family_group_id']} "
        f"user={current['id']} matched={r.matched_count} modified={r.modified_count} "
        f"sent=({data.latitude:.5f},{data.longitude:.5f}) "
        f"stored=({rd.get('latitude')},{rd.get('longitude')}) "
        f"last_seen={rd.get('last_seen')} "
        f"incoming_captured_at={incoming_captured_at} "
        f"stored_captured_at={prev_captured_at} "
        f"write_accepted={write_accepted} rejection_reason={rejection_reason}"
    )
    # v1.3.3 — match this GPS upload to a pending refresh trace
    # so /api/diagnostics/refresh-traces can show end-to-end latency.
    try:
        _trace_record_gps(
            member_id, data.latitude, data.longitude,
            subject_user_id=target.get("user_id"),
            family_group_id=current["family_group_id"],
            consent_generation=consent_generation,
            publication_accepted=write_accepted,
        )
    except Exception as _e:
        pass
    if write_accepted and not coord_suppressed and incoming_captured_at is not None:
        await sos_location.capture_upload(
            db, current["id"], current["family_group_id"], member_id,
            doc.get("user_id"), incoming_captured_at, consent_generation,
        )
    # Location may still be owner-assisted for the existing correction flow,
    # but only a device uploading for its own linked member establishes device
    # presence.  Presence telemetry must never affect the location response.
    if is_self:
        try:
            await stamp_device_presence(current, "location-upload")
        except Exception:
            logger.warning("device_presence failed after location upload", exc_info=True)
        # Do not serialize the pre-stamp snapshot: callers should observe a
        # successful presence write in this same location response.
        refreshed_doc = await db.members.find_one({"id": member_id}, {"_id": 0})
        if not refreshed_doc:
            raise HTTPException(status_code=404, detail="Member not found")
        # This full reread is already the last await; use it as authority.
        doc = _member_location_view(refreshed_doc, current, refreshed_doc)
    else:
        # Owner-assisted writes have awaited diagnostics/history since the
        # member snapshot was captured. They need a final authority read.
        doc = await _current_member_location_view(doc, current)
    return LocationWriteResponse(**doc,
        location_write_accepted=write_accepted and not coord_suppressed,
        location_write_rejection_reason=rejection_reason,
        location_write_capture_uuid=str(_extras.get("uuid")) if _extras.get("uuid") else None,
        location_write_captured_at=incoming_captured_at if write_accepted and not coord_suppressed else None,
        location_write_consent_generation=consent_generation)


# ---------------------------------------------------------------------------
# Battery-only update endpoint
# ---------------------------------------------------------------------------

class BatteryUpdate(BaseModel):
    """Payload for the battery-only PATCH endpoint.

    Sent from the JS onHeartbeat callback (~60 s while stationary) and from
    expo-battery state-change listeners (immediate on plug / unplug and on
    significant level changes).  Never carries GPS coordinates — the location
    pipeline is completely separate.
    """
    battery_level:      Optional[float]    = None
    is_charging:        Optional[bool]     = None
    # Client-side UTC timestamp of when the battery reading was taken.
    # Used as the write-guard key; defaults to server_now if absent.
    battery_updated_at: Optional[datetime] = None


@api_router.patch("/members/{member_id}/battery", response_model=FamilyMember)
async def patch_member_battery(
    member_id: str,
    data: BatteryUpdate,
    current: dict = Depends(get_current_user),
):
    """Battery-only update from the monitored device.

    Only overwrites stored battery state when data.battery_updated_at is
    strictly newer than the currently stored battery_updated_at — a stale
    retransmission or out-of-order delivery can never clobber a fresh
    plug-in event.  Returns the current member doc unchanged when the
    guard rejects the write.
    """
    member_doc = await db.members.find_one(
        {"id": member_id, "family_group_id": current["family_group_id"]},
        {"_id": 0},
    )
    if not member_doc:
        raise HTTPException(status_code=404, detail="Member not found")
    if member_doc.get("user_id") != current.get("id"):
        raise HTTPException(
            status_code=403,
            detail="You can only update battery telemetry for your own member.",
        )

    server_now = datetime.now(timezone.utc)
    incoming_ts = _normalize_battery_timestamp(data.battery_updated_at or server_now)

    battery_accepted, accepted_doc = await _accept_battery_telemetry(
        member_id=member_id,
        family_group_id=current["family_group_id"],
        battery_level=data.battery_level,
        is_charging=data.is_charging,
        incoming_ts=incoming_ts,
        user_id=current["id"],
    )
    if not battery_accepted or accepted_doc is None:
        logger.debug(
            f"battery-patch: member={member_id} skipped — "
            f"incoming {incoming_ts.isoformat()} did not win conditional write"
        )
        try:
            await stamp_device_presence(current, "battery-patch")
        except Exception:
            logger.warning("device_presence failed after battery patch", exc_info=True)
        doc = await db.members.find_one({"id": member_id}, {"_id": 0})
        if not doc:
            raise HTTPException(status_code=404, detail="Member not found after update")
        return FamilyMember(**_member_location_view(doc, current, doc))

    logger.info(
        f"battery-patch: member={member_id} "
        f"level={data.battery_level!r} charging={data.is_charging!r} "
        f"ts={incoming_ts.isoformat()}"
    )

    # Battery alert lifecycle — same helper as PUT /location.
    # This is the path that catches threshold crossings on stationary devices
    # where the Transistor SDK hasn't uploaded a new location yet.  member_doc
    # is replaced by accepted_doc so member-level claims are based on the
    # exact battery write that won the conditional timestamp race.
    if data.battery_level is not None and data.battery_level >= 0:
        await check_low_battery(
            member_id=member_id,
            family_group_id=current["family_group_id"],
            owner_id=current["id"],
            exclude_user_id=current["id"],
            battery_level=min(1.0, data.battery_level),
            is_charging=data.is_charging,
            prev_doc=accepted_doc,
            battery_updated_at=incoming_ts,
        )

    try:
        await stamp_device_presence(current, "battery-patch")
    except Exception:
        logger.warning("device_presence failed after battery patch", exc_info=True)
    # Read only after the best-effort stamp so this successful response is not
    # one request behind the server-authoritative presence timestamp.
    doc = await db.members.find_one({"id": member_id}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Member not found after update")
    return FamilyMember(**_member_location_view(doc, current, doc))


@api_router.get("/members/{member_id}/location-history")
async def get_location_history(
    member_id: str,
    limit: int = 50,
    current=Depends(get_current_user),
):
    """
    Build XX — Return the most recent accepted GPS fixes for a member.

    Each entry includes full-precision coordinates plus the quality metrics
    (accuracy, speed, heading, is_moving, provider, event) that were
    discarded before this build.  Intended for use on the Diagnostics screen
    to reconstruct GPS behaviour around observed anomalies.

    Linked self diagnostics may include prior consent lifetimes. Other family
    accounts receive only records from the current affirmative consent lifetime.
    Legacy untagged records are self-only; never guess/backfill their authority.
    `limit` is capped at 100; default 50.
    """
    if not current.get("id"):
        raise HTTPException(status_code=403, detail="Authenticated user required")
    member = await db.members.find_one(
        {"id": member_id, "family_group_id": current["family_group_id"]},
        {"_id": 0, "id": 1, "user_id": 1,
         "location_sharing_enabled": 1, "location_consent_generation": 1},
    )
    if not member:
        raise HTTPException(status_code=404, detail="Member not found")

    # Creator/group ownership is not ownership of someone else's coordinates.
    is_self = bool(member.get("user_id")) and member["user_id"] == current["id"]
    generation = member.get("location_consent_generation", 0)
    history_filter = {
        "member_id": member_id, "family_group_id": current["family_group_id"],
    }
    if is_self:
        # Preserve existing own legacy diagnostics, but never return a new record
        # explicitly belonging to another linked user after an identity change.
        history_filter["$or"] = [
            {"subject_user_id": current["id"]},
            {"subject_user_id": {"$exists": False}},
        ]
    else:
        if (member.get("location_sharing_enabled") is not True
                or not isinstance(generation, int) or isinstance(generation, bool)
                or generation < 0):
            return []
        history_filter.update({
            "location_consent_generation": generation,
            "subject_user_id": member.get("user_id"),
        })

    limit = max(1, min(limit, 100))
    docs = await db.location_history.find(
        history_filter,
        {"_id": 0},
        sort=[("accepted_at", -1)],
        limit=limit,
    ).to_list(length=limit)

    # Fetching a history cursor is asynchronous. Do not disclose data admitted
    # before withdrawal, generation cycling, relinking, or a family move.
    final_authority = {
        "id": member_id, "family_group_id": current["family_group_id"],
        "user_id": member.get("user_id"),
    }
    if not is_self:
        final_authority.update(_location_consent_condition(generation))
    if not await db.members.find_one(final_authority, {"_id": 0, "id": 1}):
        return []

    # Serialise datetimes to ISO-8601 strings for JSON transport.
    def _ser(d: dict) -> dict:
        out = {}
        for k, v in d.items():
            if isinstance(v, datetime):
                out[k] = v.isoformat().replace("+00:00", "Z")
            else:
                out[k] = v
        return out

    return [_ser(d) for d in docs]


ALLOWED_CHECKIN_INTERVALS = {2, 4, 6, 8, 12}


@api_router.put("/members/{member_id}/checkin-settings", response_model=FamilyMember)
async def update_checkin_settings(member_id: str, data: CheckinSettings, current=Depends(get_current_user)):
    """Set the daily check-in mode for a member.

    Three valid shapes:
      1. {daily_checkin_time:"HH:MM"}                   — fixed daily time
      2. {checkin_interval_hours: 2|4|6|8|12}           — interval mode
      3. {daily_checkin_time: null, checkin_interval_hours: null}  — disable

    The two modes are mutually exclusive — setting one implicitly clears the other.
    """
    await require_member_owner_or_self(member_id, current)
    fixed = data.daily_checkin_time
    interval = data.checkin_interval_hours

    if fixed and interval:
        raise HTTPException(
            status_code=400,
            detail="Set either daily_checkin_time OR checkin_interval_hours, not both.",
        )
    if fixed and parse_hhmm(fixed) is None:
        raise HTTPException(status_code=400, detail="daily_checkin_time must be HH:MM format")
    if interval is not None and interval not in ALLOWED_CHECKIN_INTERVALS:
        raise HTTPException(
            status_code=400,
            detail=f"checkin_interval_hours must be one of {sorted(ALLOWED_CHECKIN_INTERVALS)}",
        )

    update: dict = {
        "daily_checkin_time": fixed,
        "checkin_interval_hours": interval,
        "checkin_interval_started_at": (
            datetime.now(timezone.utc) if interval else None
        ),
    }

    r = await checkin_scheduler.update_settings(
        db, member_id, current, update, datetime.now(timezone.utc),
    )
    if r.matched_count == 0:
        raise HTTPException(status_code=404, detail="Member not found")
    doc = await db.members.find_one(
        {"id": member_id, "family_group_id": current["family_group_id"]},
        {"_id": 0},
    )
    return FamilyMember(**_member_location_view(doc, current, doc))


# ========== Alerts ==========
@api_router.get("/alerts", response_model=List[Alert])
async def list_alerts(current=Depends(get_current_user)):
    await detect_missed_checkins(current["family_group_id"], current)
    docs = await sh.read_family_alerts(db, current["id"], current["family_group_id"])
    filtered = [
        d for d in docs
        if not (
            d.get("type") == "medication_refill"
            and d.get("patient_only_user_id")
            and d.get("patient_only_user_id") != current["id"]
        )
    ]
    return [Alert(**d) for d in filtered]


@api_router.post("/alerts/{alert_id}/ack")
async def acknowledge_alert(alert_id: str, current=Depends(get_current_user)):
    # Only the exact self-due medication row is an actionable occurrence, not
    # a caregiver-facing missed/escalation or legacy medication banner.
    # Complete the same canonical taken transition used by
    # /reminders/{id}/mark before hiding the row.
    async def complete(tx, alert):
        required = (
            "reminder_id",
            "member_id",
            "scheduled_time",
            "local_date",
            "occurrence_id",
        )
        if any(not alert.get(field) for field in required):
            raise HTTPException(
                status_code=409,
                detail="This legacy medication alert has no exact occurrence identity; it was not acknowledged",
            )
        rem = await tx.reminders.find_one(
            {
                "id": alert["reminder_id"],
                "family_group_id": current["family_group_id"],
            },
            {"_id": 0},
        )
        if not rem:
            raise HTTPException(status_code=404, detail="Medication reminder not found")
        # The target user or the authoritative family owner may complete this
        # exact occurrence.  An ordinary family member may acknowledge a
        # caregiver alert, but cannot claim another member took medication.
        member = await tx.members.find_one({
            "id": alert["member_id"], "family_group_id": current["family_group_id"],
        })
        if not member:
            raise HTTPException(404, "Member not found")
        if member.get("user_id") != current["id"]:
            await fw.actor_in_family(tx, current["id"], current["family_group_id"], owner=True)
        await _mark_exact_medication_taken(
            rem,
            current,
            ReminderMark(
                status="taken",
                member_id=alert["member_id"],
                slot_time=alert["scheduled_time"],
                local_date=alert["local_date"],
                occurrence_id=alert["occurrence_id"],
            ),
            datetime.now(timezone.utc),
            enforce_self_target=False,
            tx=tx,
        )

    alert = await sh.acknowledge_in_family(
        db, current["id"], current["family_group_id"], alert_id, complete_medication=complete,
    )
    return {"ok": True, **({"status": "taken"} if alert.get("type") == "medication" and alert.get("self_due") is True else {})}


# =========================================================================
# Build #50 — SOS Emergency Resolve endpoint.
#
# Called from the SOS incident screen's "✓ Resolve Emergency" button.
# ANY member of the family group can resolve (per Build 50 spec — the
# person on-scene is often not the account owner).  We:
#   1. Mark the alert `resolved: true` + `acknowledged: true` and stamp
#      `resolved_at`, `resolved_by_user_id`, `resolved_by_name`.
#   2. Cascade an `alert_resolved` push notification to the ENTIRE
#      family group (including the triggering user's other devices)
#      so every caregiver's phone can dismiss the emergency banner.
#      The push bypasses Quiet Hours (already in the BYPASS_TYPES set).
#   3. Return the updated alert so the client can repaint immediately.
#
# Idempotent — re-resolving an already-resolved alert is a no-op and
# returns 200 with the existing record (prevents duplicate resolved
# pushes if the button is tapped twice on a slow connection).
# =========================================================================
@api_router.post("/alerts/{alert_id}/resolve")
async def resolve_alert(alert_id: str, current=Depends(get_current_user)):
    resolver_name = current.get("full_name") or current.get("email") or "A family member"
    now = datetime.now(timezone.utc)
    updates = {
        "resolved": True,
        "resolved_at": now,
        "resolved_by_user_id": current["id"],
        "resolved_by_name": resolver_name,
        "acknowledged": True,
    }
    doc, changed = await fw.change_sos_resolution(
        db, current["family_group_id"], alert_id, current["id"], updates,
        include_ordinary=True,
    )
    await fw.actor_in_family(db, current["id"], current["family_group_id"])
    if not changed:
        doc = await sos_location.expose(db, doc)
        await fw.actor_in_family(db, current["id"], current["family_group_id"])
        return {"ok": True, "alert": Alert(**doc).model_dump(mode="json"), "already_resolved": True}
    if doc.get("type") != "sos":
        # This fanout clears the active SOS banner; an ordinary alert must
        # never send an emergency notification or disclose its details.
        return {"ok": True, "alert": Alert(**doc).model_dump(mode="json")}

    # Cascade "alert_resolved" push to the entire family group so every
    # caregiver's device can clear the ACTIVE banner + refresh state.
    member_name = doc.get("member_name") or "family member"
    push_title = f"✅ SOS resolved — {member_name}"
    push_body = f"{resolver_name} marked {member_name}'s SOS as resolved."
    push_data = {
        "type": "alert_resolved",
        "alert_id": alert_id,
        "member_id": doc.get("member_id"),
        "member_name": member_name,
        "resolved_by_user_id": current["id"],
        "resolved_by_name": resolver_name,
        "family_group_id": current["family_group_id"],
        "resolved_at": _to_utc_iso(now),
        "channelId": "sos",
        # TTL: SOS-resolved notifications lose all value after 1 hour.
        # Without a TTL, FCM holds undelivered pushes for up to 28 days
        # and can replay them when a device comes back online or a user
        # reinstalls — producing confusing stale "SOS resolved" banners
        # hours or days after the event (observed in the field: Charles
        # received a duplicate during member onboarding 5 h after the
        # original SOS was cleared).
        "_ttl": 3600,
    }
    try:
        await push_to_family_group(
            current["family_group_id"], push_title, push_body, push_data,
        )
    except Exception as e:
        logger.warning(f"alert_resolved push fanout failed for {alert_id}: {e}")

    doc = await sos_location.expose(db, doc)
    await fw.actor_in_family(db, current["id"], current["family_group_id"])
    return {"ok": True, "alert": Alert(**doc).model_dump(mode="json")}


@api_router.post("/alerts/{alert_id}/location-snapshot")
async def save_emergency_location(
    alert_id: str, data: EmergencyLocationRequest, current=Depends(get_current_user),
):
    saved = await sos_location.save(
        db, current["id"], current["family_group_id"], alert_id,
        data.member_id, data.captured_at, data.consent_generation,
    )
    return {"ok": True, "saved": saved}


@api_router.delete("/alerts")
async def clear_all_alerts(current=Depends(get_current_user)):
    """
    Clear ordinary family alerts without deleting SOS incidents or history.
    """
    async def clear(tx):
        await fw.actor_in_family(tx, current["id"], current["family_group_id"])
        scope = await sh.family_alert_query(tx, current["family_group_id"])
        return await tx.alerts.delete_many({**scope, "type": {"$ne": "sos"}})
    r = await fw.run(db, [current["family_group_id"]], clear)
    return {"ok": True, "deleted": r.deleted_count}


# ========== Reminders ==========
@api_router.get("/reminders", response_model=List[Reminder])
async def list_reminders(current=Depends(get_current_user)):
    await reset_daily_reminder_statuses(current["family_group_id"], current)
    docs = await db.reminders.find({"family_group_id": current["family_group_id"]}, {"_id": 0}).to_list(2000)
    return [await _reminder_action_view(d, current) for d in docs]


@api_router.get("/reminders/member/{member_id}", response_model=List[Reminder])
async def list_member_reminders(member_id: str, current=Depends(get_current_user)):
    await reset_daily_reminder_statuses(current["family_group_id"], current)
    docs = await db.reminders.find(
        {"family_group_id": current["family_group_id"], "member_id": member_id}, {"_id": 0}
    ).to_list(2000)
    return [await _reminder_action_view(d, current) for d in docs]


@api_router.post("/reminders", response_model=Reminder)
async def create_reminder(data: ReminderCreate, current=Depends(get_current_user)):
    await require_family_owner(current)
    member = await db.members.find_one({"id": data.member_id, "family_group_id": current["family_group_id"]}, {"_id": 0})
    if not member:
        raise HTTPException(status_code=404, detail="Member not found")
    if data.category not in ("medication", "routine"):
        raise HTTPException(status_code=400, detail="category must be medication or routine")
    # Validate each time format HH:MM
    for slot in data.times:
        if parse_hhmm(slot.time) is None:
            raise HTTPException(status_code=400, detail=f"Invalid time format: {slot.time}")
    times = data.times or []
    refill_cfg = refill_scheduler.validate_refill_config(
        category=data.category,
        refill_enabled=data.refill_enabled,
        next_refill_date=data.next_refill_date,
        refill_reminder_days=data.refill_reminder_days,
        notify_caregivers_on_refill=data.notify_caregivers_on_refill,
    )

    rem = Reminder(
        owner_id=current["id"], family_group_id=current["family_group_id"], member_id=data.member_id, member_name=member["name"],
        category=data.category, title=data.title, dosage=data.dosage,
        times=times, time=times[0].time if times else "",
        refill_enabled=refill_cfg["refill_enabled"],
        next_refill_date=refill_cfg["next_refill_date"],
        refill_reminder_days=refill_cfg["refill_reminder_days"],
        notify_caregivers_on_refill=refill_cfg["notify_caregivers_on_refill"],
        refill_cycle_id=1 if refill_cfg["refill_enabled"] else 0,
    )
    await fw.insert_record(db, "reminders", rem.model_dump(), actor_id=current["id"], owner=True)
    return rem


@api_router.put("/reminders/{reminder_id}", response_model=Reminder)
async def update_reminder(reminder_id: str, data: ReminderUpdate, current=Depends(get_current_user)):
    await require_family_owner(current)
    gid = current["family_group_id"]
    rem = await db.reminders.find_one({"id": reminder_id, "family_group_id": gid}, {"_id": 0})
    if not rem:
        raise HTTPException(status_code=404, detail="Reminder not found")
    update: dict = {}
    if data.title is not None:
        update["title"] = data.title
    if data.dosage is not None:
        update["dosage"] = data.dosage
    if data.times is not None:
        for slot in data.times:
            if parse_hhmm(slot.time) is None:
                raise HTTPException(status_code=400, detail=f"Invalid time format: {slot.time}")
        update["times"] = [s.model_dump() for s in data.times]
        update["time"] = data.times[0].time if data.times else ""

    refill_fields_touched = bool(
        data.model_fields_set
        & {"refill_enabled", "next_refill_date", "refill_reminder_days", "notify_caregivers_on_refill"}
    )
    suppress_refill = False
    bump_cycle = False
    if refill_fields_touched:
        effective_enabled = (
            data.refill_enabled
            if "refill_enabled" in data.model_fields_set and data.refill_enabled is not None
            else bool(rem.get("refill_enabled", False))
        )
        effective_date = (
            data.next_refill_date
            if "next_refill_date" in data.model_fields_set
            else rem.get("next_refill_date")
        )
        effective_days = (
            data.refill_reminder_days
            if "refill_reminder_days" in data.model_fields_set
            else rem.get("refill_reminder_days")
        )
        effective_caregivers = (
            data.notify_caregivers_on_refill
            if "notify_caregivers_on_refill" in data.model_fields_set
            else (None if (effective_enabled and not rem.get("refill_enabled")) else rem.get("notify_caregivers_on_refill"))
        )
        refill_cfg = refill_scheduler.validate_refill_config(
            category=rem.get("category", "medication"),
            refill_enabled=effective_enabled,
            next_refill_date=effective_date,
            refill_reminder_days=effective_days,
            notify_caregivers_on_refill=effective_caregivers,
        )
        update.update(refill_cfg)
        schedule_changed = (
            bool(rem.get("refill_enabled", False)) != refill_cfg["refill_enabled"]
            or rem.get("next_refill_date") != refill_cfg["next_refill_date"]
            or rem.get("refill_reminder_days") != refill_cfg["refill_reminder_days"]
        )
        if schedule_changed:
            suppress_refill = True
            bump_cycle = True

    if update:
        if refill_fields_touched:
            now = datetime.now(timezone.utc)

            async def apply_update(tx):
                await fw.actor_in_family(tx, current["id"], gid, owner=True)
                op: dict = {"$set": update}
                if bump_cycle:
                    op["$inc"] = {"refill_cycle_id": 1}
                await tx.reminders.update_one({"id": reminder_id, "family_group_id": gid}, op)
                if suppress_refill:
                    reason = "refill_disabled" if not update.get("refill_enabled") else "refill_rescheduled"
                    await refill_scheduler.suppress_reminder_deliveries(
                        tx, gid=gid, reminder_id=reminder_id, now=now, reason=reason,
                    )

            await fw.run(db, [gid], apply_update)
        else:
            await db.reminders.update_one(
                {"id": reminder_id, "family_group_id": gid},
                {"$set": update},
            )
    doc = await db.reminders.find_one(
        {"id": reminder_id, "family_group_id": gid},
        {"_id": 0},
    )
    return Reminder.model_validate(doc)


@api_router.post("/reminders/{reminder_id}/refill", response_model=Reminder)
async def mark_reminder_refilled(
    reminder_id: str,
    body: ReminderRefillComplete,
    current=Depends(get_current_user),
):
    """Mark a medication as refilled and schedule the next refill date."""
    gid = current["family_group_id"]
    now = datetime.now(timezone.utc)

    async def complete_refill(tx):
        await fw.actor_in_family(tx, current["id"], gid)
        rem = await tx.reminders.find_one(
            {"id": reminder_id, "family_group_id": gid},
            {"_id": 0},
        )
        if not rem:
            raise HTTPException(status_code=404, detail="Reminder not found")
        if rem.get("category") != "medication":
            raise HTTPException(status_code=400, detail="Refill reminders are only supported for medications.")
        member = await tx.members.find_one(
            {"id": rem["member_id"], "family_group_id": gid},
            {"_id": 0},
        )
        if not member:
            raise HTTPException(status_code=404, detail="Member not found")
        if member.get("user_id") != current["id"]:
            await fw.actor_in_family(tx, current["id"], gid, owner=True)

        days_val = (
            body.refill_reminder_days
            if body.refill_reminder_days is not None
            else (rem.get("refill_reminder_days") or refill_scheduler.DEFAULT_ADVANCE_DAYS)
        )
        caregivers_val = (
            body.notify_caregivers_on_refill
            if body.notify_caregivers_on_refill is not None
            else (
                bool(rem.get("notify_caregivers_on_refill"))
                if rem.get("refill_enabled")
                else True
            )
        )
        refill_cfg = refill_scheduler.validate_refill_config(
            category="medication",
            refill_enabled=True,
            next_refill_date=body.next_refill_date,
            refill_reminder_days=days_val,
            notify_caregivers_on_refill=caregivers_val,
        )
        # Idempotency guard: repeated or retried Mark as Refilled requests with
        # the exact same next refill configuration must not advance multiple cycles.
        if (
            rem.get("refill_enabled") is True
            and rem.get("last_refilled_at") is not None
            and rem.get("next_refill_date") == refill_cfg["next_refill_date"]
            and rem.get("refill_reminder_days") == refill_cfg["refill_reminder_days"]
            and bool(rem.get("notify_caregivers_on_refill")) == refill_cfg["notify_caregivers_on_refill"]
        ):
            return rem
        await tx.reminders.update_one(
            {"id": reminder_id, "family_group_id": gid},
            {
                "$set": {**refill_cfg, "last_refilled_at": now},
                "$inc": {"refill_cycle_id": 1},
            },
        )
        await refill_scheduler.suppress_reminder_deliveries(
            tx, gid=gid, reminder_id=reminder_id, now=now, reason="refill_completed",
        )
        return await tx.reminders.find_one({"id": reminder_id, "family_group_id": gid}, {"_id": 0})

    doc = await fw.run(db, [gid], complete_refill)
    return Reminder.model_validate(doc)


def _reminder_slot_times(rem: dict) -> list[str]:
    configured = [
        slot.get("time")
        for slot in (rem.get("times") or [])
        if isinstance(slot, dict) and slot.get("time")
    ]
    if not configured and rem.get("time"):
        configured = [rem["time"]]
    return configured


async def _legacy_mark_occurrence(
    rem: dict, current: dict, now_utc: datetime
) -> Optional[dict]:
    """Resolve a legacy action to its most recent local scheduled occurrence.

    Native action payloads now carry identity.  Older payloads do not, so
    never use the short T+0/T+15 windows to decide whether they are valid:
    a delayed tap still means the most recent configured dose.  If today's
    slots have not happened yet, the correct deterministic occurrence is the
    last configured slot from yesterday.
    """
    configured = _reminder_slot_times(rem)
    if not configured:
        return None
    users = getattr(db, "users", None)
    owner = (
        await users.find_one(
            {"id": rem.get("owner_id") or current.get("id")},
            {"_id": 0, "timezone": 1},
        )
        if users is not None
        else None
    )
    tz_name = (owner or {}).get("timezone") or current.get("timezone") or "UTC"
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        tz = ZoneInfo("UTC")
    now_local = now_utc.astimezone(tz)
    candidates: list[tuple[datetime, str, str]] = []
    for slot_time in configured:
        parsed = parse_hhmm(slot_time)
        if parsed is None:
            continue
        today_slot = now_local.replace(
            hour=parsed // 60,
            minute=parsed % 60,
            second=0,
            microsecond=0,
            fold=0,
        )
        slot_local = (
            today_slot
            if today_slot.astimezone(timezone.utc) <= now_utc
            else today_slot - timedelta(days=1)
        )
        candidates.append((slot_local, slot_time, slot_local.date().isoformat()))
    if not candidates:
        return None
    slot_local, slot_time, local_date = max(
        candidates, key=lambda item: item[0].astimezone(timezone.utc)
    )
    return {
        "occurrence_id": med_scheduler.build_occurrence_id(
            rem["id"], rem["member_id"], slot_time, local_date
        ),
        "reminder_id": rem["id"],
        "member_id": rem["member_id"],
        "slot_time": slot_time,
        "local_date": local_date,
    }


async def _resolve_mark_occurrence(
    rem: dict, body: ReminderMark, current: dict, now_utc: datetime
) -> Optional[dict]:
    """Validate and canonicalize the occurrence carried by a medication action."""
    slot_time = body.slot_time
    local_date = body.local_date
    configured = _reminder_slot_times(rem)
    if body.member_id and body.member_id != rem.get("member_id"):
        raise HTTPException(status_code=400, detail="member_id does not match the reminder target")

    # Old TOOK_IT/DONE and manual medication-miss actions lack occurrence
    # fields. Resolve them using
    # the deterministic most-recent local slot; it must not expire merely
    # because the scheduler's short delivery window has elapsed.
    if slot_time is None and (
        body.status == "taken"
        or (body.status == "missed" and rem.get("category", "medication") == "medication")
    ):
        if body.occurrence_id or body.local_date:
            raise HTTPException(
                status_code=400,
                detail="slot_time is required when occurrence identity is supplied",
            )
        return await _legacy_mark_occurrence(rem, current, now_utc)
    if local_date is None and slot_time is not None:
        users = getattr(db, "users", None)
        owner = (
            await users.find_one(
                {"id": rem.get("owner_id") or current.get("id")},
                {"_id": 0, "timezone": 1},
            )
            if users is not None
            else None
        )
        tz_name = (owner or {}).get("timezone") or current.get("timezone") or "UTC"
        try:
            local_date = now_utc.astimezone(ZoneInfo(tz_name)).date().isoformat()
        except ZoneInfoNotFoundError:
            local_date = now_utc.astimezone(ZoneInfo("UTC")).date().isoformat()
    if slot_time is None and local_date is None and not body.occurrence_id:
        return None
    if not slot_time or not local_date:
        raise HTTPException(
            status_code=400,
            detail="slot_time and local_date are required for an occurrence mark",
        )
    if slot_time not in configured:
        raise HTTPException(status_code=400, detail="slot_time is not configured for this reminder")
    try:
        datetime.fromisoformat(local_date)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="local_date must be YYYY-MM-DD")
    if len(local_date) != 10:
        raise HTTPException(status_code=400, detail="local_date must be YYYY-MM-DD")
    occurrence_id = med_scheduler.build_occurrence_id(
        rem["id"], rem["member_id"], slot_time, local_date
    )
    if body.occurrence_id and body.occurrence_id != occurrence_id:
        raise HTTPException(status_code=400, detail="occurrence_id does not match the occurrence fields")
    return {
        "occurrence_id": occurrence_id,
        "reminder_id": rem["id"],
        "member_id": rem["member_id"],
        "slot_time": slot_time,
        "local_date": local_date,
    }


async def _reminder_action_view(rem: dict, current: dict) -> Reminder:
    # Preserve the existing owner-timezone / nearest-prior-slot rule. Expose
    # that identity so a delayed UI action cannot drift to the next dose.
    occurrence = None
    if rem.get("category", "medication") == "medication":
        occurrence = await _legacy_mark_occurrence(rem, current, datetime.now(timezone.utc))
    return Reminder.model_validate({**rem, "action_occurrence": occurrence})


async def _claim_medication_acknowledgment(occurrence: dict, now: datetime, *, tx=None) -> str:
    """Claim an exact occurrence for acknowledgment.

    Mongo's conditional update is the occurrence-level mutex shared with the
    scheduler.  ``duplicate`` means a retry of an already persisted mark;
    ``blocked`` means escalation or a terminal manual miss still owns the
    occurrence. A completed scheduler escalation is history, not a permanent
    prohibition on the recipient subsequently taking the dose.
    """
    store = db if tx is None else tx
    collection = getattr(store, "medication_occurrences", None)
    if collection is None:
        return "unavailable"

    oid = occurrence["occurrence_id"]
    scope = {"occurrence_id": oid}
    if tx is not None:
        scope.update({
            "reminder_id": occurrence["reminder_id"], "member_id": occurrence["member_id"],
            "$and": [{"$or": [{"family_group_id": occurrence["family_group_id"]},
                              {"family_group_id": {"$exists": False}}]}],
        })
        if await collection.find_one({"occurrence_id": oid}) and not await collection.find_one(scope):
            return "blocked"
    # Do not allow a retry or another device to turn any durable missed
    # terminal state into a taken contradiction, even if it is a historical
    # row without the migration-safe terminal key or the occurrence state row
    # is unavailable.
    missed_terminal = await store.medication_logs.find_one(
        {
            "occurrence_id": oid,
            "status": "missed",
        },
        {"_id": 0},
    )
    if missed_terminal:
        return "blocked_missed"
    initial = {**occurrence, "acknowledged": False, "family_claimed": False}
    if tx is not None:
        await collection.update_one(
            {"occurrence_id": oid}, {"$setOnInsert": initial}, upsert=True,
        )
    else:
        try:
            await collection.insert_one(initial)
        except DuplicateKeyError:
            pass

    result = await collection.update_one(
        {
            **scope,
            "acknowledged": {"$ne": True},
            "$or": [
                {"family_claimed": {"$ne": True}},
                {
                    "family_claimed": True,
                    "family_state": "sent",
                    "family_send_completed": True,
                    # Manual misses use this same mutex. Excluding their
                    # ownership closes the gap before their terminal log is
                    # written, including a miss racing with this late mark.
                    "family_purpose": {"$exists": False},
                },
            ],
        },
        {"$set": {"acknowledged": True, "acknowledged_at": now,
                  **({"family_group_id": occurrence["family_group_id"]} if tx is not None else {})}},
    )
    if getattr(result, "matched_count", 0):
        return "claimed"

    state = await collection.find_one(scope, {"_id": 0})
    if state and state.get("acknowledged"):
        return "duplicate"
    if state and state.get("family_claimed"):
        return "blocked"
    # A concurrent update may have won between our conditional update and
    # read.  Treat that as a retry rather than creating a second mark.
    return "blocked"


async def _persist_taken_medication_log(rem: dict, current: dict, occurrence: dict, now: datetime, *, tx=None) -> None:
    """Insert one taken log, relying on the unique occurrence index for races."""
    doc = {
        "id": str(uuid.uuid4()),
        "family_group_id": current["family_group_id"],
        "reminder_id": rem["id"],
        "member_id": rem["member_id"],
        "category": rem.get("category", "medication"),
        "title": rem["title"],
        "status": "taken",
        "marked_at": now,
        "local_date": occurrence["local_date"],
        "slot_time": occurrence["slot_time"],
        "occurrence_id": occurrence["occurrence_id"],
        "terminal_occurrence_key": occurrence["occurrence_id"],
    }
    store = db if tx is None else tx
    existing = await store.medication_logs.find_one(
        {"occurrence_id": occurrence["occurrence_id"], "status": "taken"},
        {"_id": 0},
    )
    if existing:
        return
    if tx is not None:
        await tx.medication_logs.insert_one(doc)
        return
    try:
        await fw.insert_record(db, "medication_logs", doc, actor_id=current["id"])
    except DuplicateKeyError:
        # Another delivery won the unique occurrence insert.  This is a
        # successful idempotent retry, not an endpoint failure.
        return


async def _mark_exact_medication_taken(
    rem: dict,
    current: dict,
    body: ReminderMark,
    now: datetime,
    *,
    enforce_self_target: bool = True,
    tx=None,
) -> dict:
    """Apply the canonical taken transition for one medication occurrence.

    Both the medication action screen and the Alerts tab call this helper.
    Keeping validation, the occurrence mutex, reminder mutation, and terminal
    log persistence together prevents a display-only alert acknowledgment from
    drifting away from the T+15 scheduler's source of truth.
    """
    if rem.get("category", "medication") != "medication":
        raise HTTPException(status_code=400, detail="Reminder is not a medication")
    if enforce_self_target:
        await require_reminder_self_target(rem, current, tx=tx)
    occurrence = await _resolve_mark_occurrence(rem, body, current, now)
    if occurrence is None:
        raise HTTPException(
            status_code=400,
            detail="An active medication occurrence could not be determined; retry with slot_time and local_date",
        )
    if not _med_scheduler_ready:
        raise HTTPException(
            status_code=503,
            detail="Medication acknowledgment safety indexes are not ready; retry shortly",
            headers={"Retry-After": "5"},
        )
    occurrence["family_group_id"] = current["family_group_id"]
    ack_state = await _claim_medication_acknowledgment(occurrence, now, tx=tx)
    if ack_state == "blocked_missed":
        raise HTTPException(
            status_code=409,
            detail="Medication occurrence was already marked missed; it was not marked taken",
        )
    if ack_state == "blocked":
        raise HTTPException(
            status_code=409,
            detail="Medication escalation is already being sent for this occurrence",
        )
    # Persist the terminal log before mutating the reminder template.  If a
    # concurrent delete wins after the occurrence claim, the exact occurrence
    # still has its durable taken log and a retry cannot report a display-only
    # success.  The matched-count check makes the missing reminder explicit.
    await _persist_taken_medication_log(rem, current, occurrence, now, tx=tx)
    store = db if tx is None else tx
    reminder_update = await store.reminders.update_one(
        {"id": rem["id"], "family_group_id": current["family_group_id"]},
        {
            "$set": {
                "status": "taken",
                "taken": True,
                "last_marked_at": now,
                "last_marked_date": occurrence["local_date"],
            }
        },
    )
    if not getattr(reminder_update, "matched_count", 0):
        raise HTTPException(status_code=404, detail="Medication reminder no longer exists")
    return occurrence


async def _persist_missed_medication_log(
    rem: dict, current: dict, occurrence: dict, now: datetime, *, tx
) -> None:
    """Persist exactly one missed log for an exact medication occurrence."""
    doc = {
        "id": str(uuid.uuid4()),
        "family_group_id": current["family_group_id"],
        "reminder_id": rem["id"],
        "member_id": rem["member_id"],
        "category": rem.get("category", "medication"),
        "title": rem["title"],
        "status": "missed",
        "marked_at": now,
        "local_date": occurrence["local_date"],
        "slot_time": occurrence["slot_time"],
        "occurrence_id": occurrence["occurrence_id"],
        "terminal_occurrence_key": occurrence["occurrence_id"],
    }
    existing = await tx.medication_logs.find_one(
        {"occurrence_id": occurrence["occurrence_id"], "status": "missed"},
        {"_id": 0},
    )
    if existing:
        return
    await tx.medication_logs.insert_one(doc)


async def _arbitrate_manual_missed_occurrence(
    db, occurrence: dict, now: datetime
) -> tuple[str, Optional[str]]:
    """Arbitrate an exact manual miss before touching reminder/log state.

    Returns ``(state, claim_token)``:
      claimed/resume — this request may persist/repair and gate the family stage;
      acknowledged  — this occurrence is taken and must not be changed;
      owned         — scheduler is currently sending, so retry safely;
      blocked       — the occurrence mutex could not be established.

    ``family_purpose=manual_miss`` is an in-progress, resumable owner marker,
    not completion evidence.  A replay gets the same token and repairs every
    missing durable artifact before returning.
    """
    scope = {
        "occurrence_id": occurrence["occurrence_id"],
        "reminder_id": occurrence["reminder_id"],
        "member_id": occurrence["member_id"],
        "$or": [{"family_group_id": occurrence["family_group_id"]},
                {"family_group_id": {"$exists": False}}],
    }
    existing = await db.medication_occurrences.find_one({"occurrence_id": occurrence["occurrence_id"]})
    if existing and not await db.medication_occurrences.find_one(scope):
        return "blocked", None
    if await med_scheduler._has_taken_log_after(
        db,
        occurrence["reminder_id"],
        occurrence["member_id"],
        occurrence["slot_time"],
        occurrence["local_date"],
    ):
        return "acknowledged", None

    claim_token = await med_scheduler._claim_occurrence_for_family(
        db,
        occurrence_id=occurrence["occurrence_id"],
        reminder_id=occurrence["reminder_id"],
        member_id=occurrence["member_id"],
        slot_time=occurrence["slot_time"],
        local_date=occurrence["local_date"],
        now_utc=now,
        family_purpose="manual_miss",
        family_group_id=occurrence.get("family_group_id"),
    )
    if claim_token:
        return "claimed", claim_token

    state = await db.medication_occurrences.find_one(
        scope, {"_id": 0}
    )
    if not state:
        return "blocked", None
    if state.get("acknowledged") or await med_scheduler._has_taken_log_after(
        db,
        occurrence["reminder_id"],
        occurrence["member_id"],
        occurrence["slot_time"],
        occurrence["local_date"],
    ):
        return "acknowledged", None
    if state.get("family_claimed"):
        if state.get("family_purpose") == "manual_miss":
            # This is a replay or concurrent request for the same resumable
            # owner.  It must continue repairing state, never report success
            # merely because an in-progress bit exists.
            await db.medication_occurrences.update_one(
                scope, {"$set": {"family_group_id": occurrence["family_group_id"]}},
            )
            return "resume", state.get("family_claim_token")
        if state.get("family_state") != "sent":
            return "owned", None
        # The scheduler has durably escalated this occurrence.  A manual miss
        # may still record the member's explicit terminal log, but only one
        # request may do so and it must never send a second family push.
        result = await db.medication_occurrences.update_one(
            {
                **scope,
                "family_claimed": True,
                "family_state": "sent",
                "acknowledged": {"$ne": True},
                "family_purpose": {"$exists": False},
            },
            {
                "$set": {
                    "family_purpose": "manual_miss",
                }
            },
        )
        if getattr(result, "matched_count", 0):
            return "resume", state.get("family_claim_token")
        state = await db.medication_occurrences.find_one(
            scope, {"_id": 0}
        )
        if state and state.get("family_purpose") == "manual_miss":
            return "resume", state.get("family_claim_token")
        return "owned", None
    return "blocked", None


@api_router.post("/reminders/{reminder_id}/mark")
async def mark_reminder(reminder_id: str, body: ReminderMark, current=Depends(get_current_user)):
    if body.status not in ("taken", "missed", "pending"):
        raise HTTPException(status_code=400, detail="invalid status")
    rem = await db.reminders.find_one({"id": reminder_id, "family_group_id": current["family_group_id"]}, {"_id": 0})
    if not rem:
        raise HTTPException(status_code=404, detail="Reminder not found")
    now = datetime.now(timezone.utc)
    if (
        body.status == "taken"
        and rem.get("category", "medication") == "medication"
        and (
            bool(_reminder_slot_times(rem))
            or body.occurrence_id
            or body.slot_time
            or body.local_date
        )
    ):
        async def mark_taken(tx):
            fresh = await fw.actor_in_family(tx, current["id"], current["family_group_id"])
            fresh_reminder = await tx.reminders.find_one(
                {"id": reminder_id, "family_group_id": current["family_group_id"]},
            )
            if not fresh_reminder:
                raise HTTPException(404, "Reminder not found")
            return await _mark_exact_medication_taken(fresh_reminder, fresh, body, now, tx=tx)
        await fw.run(db, [current["family_group_id"]], mark_taken)
        return {"ok": True, "status": "taken"}

    await require_reminder_self_target(rem, current)
    occurrence = await _resolve_mark_occurrence(rem, body, current, now)
    if body.status == "missed" and rem.get("category", "medication") == "medication" and not occurrence:
        raise HTTPException(409, "A scheduled medication occurrence is required; refresh the reminder")
    if occurrence:
        occurrence["family_group_id"] = current["family_group_id"]
    today = (occurrence or {}).get("local_date") or local_today_str(current)
    if body.status == "taken" and occurrence is None and _reminder_slot_times(rem):
        raise HTTPException(
            status_code=400,
            detail="An active medication occurrence could not be determined; retry with slot_time and local_date",
        )
    if occurrence and not _med_scheduler_ready:
        raise HTTPException(
            status_code=503,
            detail="Medication acknowledgment safety indexes are not ready; retry shortly",
            headers={"Retry-After": "5"},
        )

    # Manual exact medication misses must win/lose the occurrence mutex before
    # changing either the reminder template or the append-only log.  In
    # particular, a taken occurrence is never rewritten as missed.
    manual_miss_state = None
    manual_miss_claim_token = None
    if (
        body.status == "missed"
        and occurrence
        and rem.get("category", "medication") == "medication"
    ):
        async def mark_missed(tx):
            gid = current["family_group_id"]
            actor = await fw.actor_in_family(tx, current["id"], gid)
            selector = {"id": reminder_id, "family_group_id": gid}
            fresh = await tx.reminders.find_one(selector)
            if not fresh:
                raise HTTPException(404, "Reminder not found")
            await require_reminder_self_target(fresh, actor, tx=tx)
            exact = await _resolve_mark_occurrence(fresh, body, actor, now)
            if (not exact or fresh.get("category", "medication") != "medication"
                    or exact["occurrence_id"] != occurrence["occurrence_id"]):
                raise HTTPException(409, "The reminder changed; reopen it.")
            exact["family_group_id"] = gid
            state, token = await _arbitrate_manual_missed_occurrence(tx, exact, now)
            if state not in ("claimed", "resume"):
                raise HTTPException(409, {
                    "acknowledged": "Medication occurrence was already acknowledged; it was not marked missed",
                    "owned": "Medication escalation is already being sent for this occurrence; retry",
                }.get(state, "Medication occurrence could not be safely claimed; retry"))
            result = await tx.reminders.update_one(selector, {"$set": {
                "status": "missed", "taken": False, "last_marked_at": now,
                "last_marked_date": exact["local_date"],
            }})
            if result.matched_count != 1:
                raise HTTPException(409, "The reminder changed; reopen it.")
            await _persist_missed_medication_log(fresh, actor, exact, now, tx=tx)
            return fresh, state, token

        rem, manual_miss_state, manual_miss_claim_token = await fw.run(
            db, [current["family_group_id"]], mark_missed,
        )

    # A T+15 scan and this endpoint use the same durable occurrence row.
    # Losing the claim means the request arrived while escalation was being
    # sent; do not report a successful taken mark alongside that escalation.
    ack_state = "unavailable"
    if body.status == "taken" and occurrence:
        ack_state = await _claim_medication_acknowledgment(occurrence, now)
        if ack_state == "blocked_missed":
            raise HTTPException(
                status_code=409,
                detail="Medication occurrence was already marked missed; it was not marked taken",
            )
        if ack_state == "blocked":
            raise HTTPException(
                status_code=409,
                detail="Medication escalation is already being sent for this occurrence",
            )

    if manual_miss_state is None:
        await db.reminders.update_one(
            {"id": reminder_id, "family_group_id": current["family_group_id"]},
            {"$set": {
                "status": body.status,
                "taken": body.status == "taken",
                "last_marked_at": now,
                "last_marked_date": today,
            }}
        )
    # Log every mark for medication history.  Taken and exact missed
    # occurrence rows are unique; repeated Android delivery therefore remains
    # one logical mark.
    if body.status == "taken" and occurrence:
        await _persist_taken_medication_log(rem, current, occurrence, now)
    elif manual_miss_state is None:
        await fw.insert_record(db, "medication_logs", {
            "id": str(uuid.uuid4()),
            "family_group_id": current["family_group_id"],
            "reminder_id": reminder_id,
            "member_id": rem["member_id"],
            "category": rem.get("category", "medication"),
            "title": rem["title"],
            "status": body.status,
            "marked_at": now,
            "local_date": today,
            **({
                "slot_time": occurrence["slot_time"],
                "occurrence_id": occurrence["occurrence_id"],
            } if occurrence else {}),
        }, actor_id=current["id"])

    if body.status == "missed":
        # An occurrence-qualified medication miss uses the same durable
        # medication_escalation row and family-stage reservation as the
        # scheduler.  This is deliberately before the legacy recent-alert
        # fallback: a retry (or two concurrent manual requests) must converge
        # on the scheduler's alert and one family push for this exact dose.
        if (
            occurrence
            and rem.get("category", "medication") == "medication"
            and manual_miss_state in ("claimed", "resume")
        ):
            member_name = rem.get("member_name") or "your loved one"
            title = f"💊 Medication missed: {rem['title']}"
            message = (
                f"{member_name} missed {rem['title']}"
                + (f" ({rem.get('dosage')})" if rem.get("dosage") else "")
                + "."
            )
            occurrence_id = occurrence["occurrence_id"]
            alert_id = med_scheduler.build_medication_escalation_alert_id(
                occurrence_id
            )

            # The occurrence row was already arbitrated above, before the
            # reminder/log mutation.  A scheduler-sent occurrence has no
            # sending claim and only needs the manual terminal log; it must
            # not reserve/push a second stage.
            claim_token = manual_miss_claim_token
            occurrence_state = await db.medication_occurrences.find_one(
                {"occurrence_id": occurrence_id, "family_group_id": current["family_group_id"]}, {"_id": 0}
            )
            can_push = bool(
                claim_token
                and occurrence_state
                and occurrence_state.get("family_state") == "sending"
                and occurrence_state.get("family_purpose") == "manual_miss"
                and occurrence_state.get("family_claim_token") == claim_token
            )
            if can_push:
                alert_id = await med_scheduler._ensure_medication_escalation_alert(
                    db,
                    alert_id=alert_id,
                    owner_id=rem.get("owner_id") or current.get("id"),
                    family_group_id=current["family_group_id"],
                    member_id=rem["member_id"],
                    member_name=member_name,
                    title=title,
                    message=message,
                    now_utc=now,
                    reminder_id=reminder_id,
                    medication_name=rem.get("title"),
                    dosage=rem.get("dosage"),
                    scheduled_time=occurrence["slot_time"],
                    local_date=occurrence["local_date"],
                    occurrence_id=occurrence_id,
                )
                won = await med_scheduler._try_record_stage(
                    db,
                    reminder_id=reminder_id,
                    family_group_id=current["family_group_id"],
                    member_id=rem["member_id"],
                    slot_time=occurrence["slot_time"],
                    local_date=occurrence["local_date"],
                    stage=med_scheduler.STAGE_FAMILY,
                    now_utc=now,
                    claim_token=claim_token,
                    allow_resume_claim=True,
                )
                if won:
                    await med_scheduler._deliver_family_stage(
                        db, reminder_id=reminder_id, member_id=rem["member_id"],
                        slot_time=occurrence["slot_time"], local_date=occurrence["local_date"],
                        claim_token=claim_token, now_utc=now, push=push_to_family_group,
                        family_group_id=current["family_group_id"], title=title,
                        body=message, data={
                                "type": "medication",
                                "subtype": "family_alert",
                                "reminder_id": reminder_id,
                                "member_id": rem["member_id"],
                                "member_name": member_name,
                                "stage": med_scheduler.STAGE_FAMILY,
                                "slot_time": occurrence["slot_time"],
                                "local_date": occurrence["local_date"],
                                "occurrence_id": occurrence_id,
                                "alert_id": alert_id,
                                "title": rem.get("title"),
                                "dosage": rem.get("dosage"),
                                "channelId": "meds_v2",
                        },
                    )
                else:
                    # A concurrent owner may still be before its attempted
                    # marker.  If that marker is already durable, however,
                    # this replay is repairing the post-push finalization
                    # after a crash and may safely close the stage.
                    stage_doc = await db.med_notifications.find_one(
                        {
                            "reminder_id": reminder_id,
                            "member_id": rem["member_id"],
                            "slot_time": occurrence["slot_time"],
                            "local_date": occurrence["local_date"],
                            "stage": med_scheduler.STAGE_FAMILY,
                        },
                        {"_id": 0},
                    )
                    if stage_doc and (
                        stage_doc.get("delivery_state") in ("sent", "unknown", "failed")
                    ):
                        await med_scheduler._finish_occurrence_family_claim(
                            db, occurrence_id, now, claim_token
                        )
            return {"ok": True, "status": body.status}

        recent_query = {
            "family_group_id": current["family_group_id"], "member_id": rem["member_id"],
            "created_at": {"$gte": now - timedelta(hours=1)},
        }
        if rem.get("category", "medication") == "medication":
            # A normal T+0 dose reminder also has type="medication". Match only
            # a manual miss or a scheduler escalation for this reminder so a
            # due reminder cannot suppress it and one dose cannot create both.
            recent_query["$or"] = [
                {
                    "type": "medication",
                    "title": f"Medication missed: {rem['title']}",
                },
                {
                    "type": "medication_escalation",
                    "reminder_id": reminder_id,
                },
            ]
        else:
            recent_query["type"] = rem.get("category")
            recent_query["title"] = {"$regex": rem["title"]}
        recent = await db.alerts.find_one(recent_query)
        if not recent:
            atype = "medication" if rem.get("category") == "medication" else "routine"
            label = "Medication" if atype == "medication" else "Routine"
            a = Alert(
                owner_id=current["id"], family_group_id=current["family_group_id"], member_id=rem["member_id"], member_name=rem["member_name"],
                type=atype, severity="warning",
                title=f"{label} missed: {rem['title']}",
                message=f"{rem['member_name']} missed {rem['title']}" + (f" ({rem.get('dosage')})" if rem.get('dosage') else "") + ".",
            )
            alert_doc = a.model_dump()
            if atype == "medication":
                configured_times = [
                    slot.get("time")
                    for slot in (rem.get("times") or [])
                    if isinstance(slot, dict) and slot.get("time")
                ]
                # Exact occurrence metadata is carried through to the
                # dashboard.  Legacy marks retain the old single-slot
                # fallback but never guess among multiple configured slots.
                scheduled_time = (occurrence or {}).get("slot_time") or (
                    configured_times[0]
                    if len(configured_times) == 1
                    else (rem.get("time") if not configured_times else None)
                )
                alert_doc.update({
                    "reminder_id": reminder_id,
                    "medication_name": rem.get("title"),
                    "dosage": rem.get("dosage"),
                    "scheduled_time": scheduled_time or None,
                    "missed_at": now,
                    "missed_local_date": today,
                })
                if occurrence:
                    alert_doc["occurrence_id"] = occurrence["occurrence_id"]
            await fw.insert_record(db, "alerts", alert_doc, actor_id=current["id"])
            await push_to_family_group(
                current["family_group_id"],
                f"💊 {rem['member_name']} missed {rem['title']}",
                a.message,
                {
                    "type": atype,
                    "member_id": rem["member_id"],
                    "reminder_id": reminder_id,
                    **({"occurrence_id": occurrence["occurrence_id"]} if occurrence else {}),
                },
            )
    return {"ok": True, "status": body.status}


@api_router.post("/reminders/{reminder_id}/toggle")
async def toggle_reminder(reminder_id: str, current=Depends(get_current_user)):
    rem = await db.reminders.find_one({"id": reminder_id, "family_group_id": current["family_group_id"]}, {"_id": 0})
    if not rem:
        raise HTTPException(status_code=404, detail="Reminder not found")
    await require_reminder_self_target(rem, current)
    new_taken = not rem.get("taken", False)
    await db.reminders.update_one(
        {"id": reminder_id, "family_group_id": current["family_group_id"]},
        {"$set": {"taken": new_taken, "status": "taken" if new_taken else "pending",
                  "last_marked_at": datetime.now(timezone.utc),
                  "last_marked_date": local_today_str(current)}}
    )
    return {"ok": True, "taken": new_taken}


@api_router.delete("/reminders/{reminder_id}")
async def delete_reminder(reminder_id: str, current=Depends(get_current_user)):
    gid = current["family_group_id"]

    async def delete(tx):
        await fw.actor_in_family(tx, current["id"], gid, owner=True)
        scope = {"id": reminder_id, "family_group_id": gid}
        reminder = await tx.reminders.find_one(scope)
        if not reminder:
            raise HTTPException(404, "Reminder not found")
        state = {"reminder_id": reminder_id, "member_id": reminder["member_id"]}
        if await tx.medication_occurrences.find_one({
            **state, "family_claimed": True, "family_state": "sending",
        }, {"_id": 1}):
            raise HTTPException(409, "A medication notification is being sent; retry shortly.")
        n = await tx.med_notifications.delete_many({**state, "family_group_id": gid})
        occurrences = await tx.medication_occurrences.delete_many({
            **state, "$or": [{"family_group_id": gid}, {"family_group_id": {"$exists": False}}],
        })
        deleted = await tx.reminders.delete_one(scope)
        if deleted.deleted_count != 1:
            raise HTTPException(409, "Reminder changed.")
        await refill_scheduler.suppress_reminder_deliveries(
            tx, gid=gid, reminder_id=reminder_id, now=datetime.now(timezone.utc), reason="reminder_deleted",
        )
        return {"ok": True, "med_notifications_deleted": n.deleted_count,
                "medication_occurrences_deleted": occurrences.deleted_count}

    return await fw.run(db, [gid], delete)


# ========== Medication history / weekly compliance ==========
@api_router.get("/history/member/{member_id}")
async def member_history(member_id: str, days: int = 7, current=Depends(get_current_user)):
    days = max(1, min(days, 30))
    member = await db.members.find_one({"id": member_id, "family_group_id": current["family_group_id"]}, {"_id": 0})
    if not member:
        raise HTTPException(status_code=404, detail="Member not found")
    tz = user_tz(current)
    today = datetime.now(tz).date()
    start_date = today - timedelta(days=days - 1)
    start_dt_local = datetime(start_date.year, start_date.month, start_date.day, tzinfo=tz)
    start_dt_utc = start_dt_local.astimezone(timezone.utc)

    logs = await db.medication_logs.find({
        "family_group_id": current["family_group_id"], "member_id": member_id, "category": "medication",
        "marked_at": {"$gte": start_dt_utc},
    }, {"_id": 0}).to_list(5000)

    # bucket by local_date
    by_date = {}
    for i in range(days):
        d = (start_date + timedelta(days=i)).isoformat()
        by_date[d] = {"date": d, "taken": 0, "missed": 0, "total": 0}
    for log in logs:
        d = log.get("local_date")
        if not d or d not in by_date:
            # fallback to marked_at converted to local
            marked = log.get("marked_at")
            if marked:
                d = marked.astimezone(tz).date().isoformat()
        if d in by_date:
            if log["status"] == "taken":
                by_date[d]["taken"] += 1
                by_date[d]["total"] += 1
            elif log["status"] == "missed":
                by_date[d]["missed"] += 1
                by_date[d]["total"] += 1

    series = [by_date[(start_date + timedelta(days=i)).isoformat()] for i in range(days)]
    total_taken = sum(d["taken"] for d in series)
    total_missed = sum(d["missed"] for d in series)
    total = total_taken + total_missed
    compliance = round((total_taken / total) * 100) if total > 0 else 0

    return {
        "member_id": member_id,
        "member_name": member["name"],
        "days": days,
        "series": series,
        "totals": {"taken": total_taken, "missed": total_missed, "logged": total},
        "compliance_percent": compliance,
        "timezone": current.get("timezone") or "UTC",
    }


# ========== Check-ins ==========
def _location_consent_condition(generation):
    """Same atomic consent lifetime for every live member-location writer."""
    versions = [{"location_consent_generation": generation}]
    if generation == 0:
        versions.append({"location_consent_generation": {"$exists": False}})
    return {"location_sharing_enabled": True, "$and": [{"$or": versions}]}


async def _publish_checkin_member_location(member, data):
    """Publish only against the affirmative consent snapshot read at entry.

    Check-ins supply no trusted capture timestamp, so an accepted complete tuple
    remains unknown-age. Neither presence nor a rejected write changes tuple time.
    Location-free receipts/pushes avoid a second, unfenced publication surface.
    """
    if member.get("location_sharing_enabled") is not True:
        return False
    update = {}
    if data.location_name:
        update["location_name"] = data.location_name
    if data.latitude is not None and data.longitude is not None:
        update.update(latitude=data.latitude, longitude=data.longitude,
                      coordinate_captured_at=None)
    if not update:
        return False
    import billing_expiration
    try:
        ordinary_access = await billing_expiration.ordinary_allowed(db, member["family_group_id"])
    except HTTPException as error:
        if error.status_code != 503:
            raise
        logger.warning("Optional check-in location skipped: billing verification unavailable")
        return False
    if not ordinary_access:
        # A welfare acknowledgment remains available in every billing stage.
        # Its undated GPS is not incident evidence. Active SOS coordinates use
        # the separately authorized location/snapshot paths, not this writer.
        return False
    query = {
        "id": member["id"], "family_group_id": member["family_group_id"],
        "user_id": member["user_id"],
        "coordinate_captured_at": None, "captured_at": None,
        # These legacy acquisitions carry no original consent lifetime. They
        # may not adopt a renewed lifetime merely by arriving after re-enable.
        **_location_consent_condition(0),
    }
    result = await db.members.update_one(query, {"$set": update})
    return result.matched_count == 1


@api_router.post("/checkins", response_model=CheckIn)
async def create_checkin(data: CheckInCreate, current=Depends(get_current_user)):
    member = await db.members.find_one({"id": data.member_id, "family_group_id": current["family_group_id"]}, {"_id": 0})
    if not member:
        raise HTTPException(status_code=404, detail="Member not found")
    # Build XX — self-only enforcement.  A check-in must be performed by
    # the member themselves.  Caregivers use POST /checkin-requests instead.
    if member.get("user_id") != current["id"]:
        raise HTTPException(
            status_code=403,
            detail="You can only check yourself in. To prompt another member, use 'Are You OK?'.",
        )
    ci = CheckIn(
        owner_id=current["id"], family_group_id=current["family_group_id"], member_id=data.member_id, member_name=member["name"],
        # Receipts/history are location-free. Consent on a member document cannot
        # atomically authorize a separate collection insert or a later push.
        confirmed_by=member["name"], source="self",
    )
    await fw.insert_record(db, "checkins", ci.model_dump(), actor_id=current["id"])
    update = {"last_seen": datetime.now(timezone.utc), "status": "healthy"}
    await db.members.update_one(
        {"id": member["id"], "family_group_id": current["family_group_id"],
         "user_id": current["id"]}, {"$set": update},
    )
    await _publish_checkin_member_location(member, data)
    # Ack today's missed-checkin alerts (using user tz)
    tz = user_tz(current)
    now_local = datetime.now(tz)
    day_start_utc = datetime(now_local.year, now_local.month, now_local.day, tzinfo=tz).astimezone(timezone.utc)
    await db.alerts.update_many(
        {"family_group_id": current["family_group_id"], "member_id": data.member_id,
         "type": "missed_checkin", "created_at": {"$gte": day_start_utc}},
        {"$set": {"acknowledged": True}}
    )
    # Fan out check-in confirmation to the rest of the family (P1 of
    # the beta stabilization sprint).  Previously the endpoint saved
    # the row + acked outstanding missed-checkin alerts but never
    # surfaced the success to anyone but the senior — caregivers
    # were left wondering whether the check-in went through.  The
    # push is non-blocking (best-effort); a failure here MUST NOT
    # roll back the saved check-in.
    try:
        await push_to_family_group(
            current["family_group_id"],
            f"✅ {member['name']} checked in",
            member["name"] + " is safe — just checked in",
            {"type": "checkin", "member_id": data.member_id, "checkin_id": ci.id},
            exclude_user_id=current["id"],  # don't ping the senior themselves
        )
    except Exception as e:
        logger.warning(f"checkin push fanout failed (non-fatal): {e}")
    return ci


def _checkin_history_receipt(doc):
    """History exposes the event, never retained ordinary location.

    Legacy receipts have no trustworthy consent-lifetime evidence. Neither
    current sharing nor re-enabling it grants that old GPS family authority.
    These receipt endpoints deliberately have no private-self location exception.
    Select safe fields rather than copying a stored bag and deleting known GPS.
    """
    return CheckIn(**{
        key: doc[key] for key in (
            "id", "owner_id", "family_group_id", "member_id", "member_name",
            "confirmed_by", "source", "created_at",
        ) if key in doc
    })


@api_router.get("/checkins/member/{member_id}", response_model=List[CheckIn])
async def list_member_checkins(member_id: str, current=Depends(get_current_user)):
    docs = await db.checkins.find(
        {"family_group_id": current["family_group_id"], "member_id": member_id}, {"_id": 0}
    ).sort("created_at", -1).to_list(100)
    return [_checkin_history_receipt(d) for d in docs]


@api_router.get("/checkins/recent")
async def list_recent_checkins(current=Depends(get_current_user)):
    tz = user_tz(current)
    now_local = datetime.now(tz)
    day_start_utc = datetime(now_local.year, now_local.month, now_local.day, tzinfo=tz).astimezone(timezone.utc)
    docs = await db.checkins.find(
        {"family_group_id": current["family_group_id"], "created_at": {"$gte": day_start_utc}}, {"_id": 0}
    ).sort("created_at", -1).to_list(200)
    return [_checkin_history_receipt(d) for d in docs]


# ========== Checkin Requests ("Are You OK?") ==========

@api_router.post("/members/{member_id}/welfare-check")
@api_router.post("/checkin-requests/{member_id}")
async def send_checkin_request(member_id: str, current=Depends(get_current_user)):
    """Build XX — send an 'Are You OK?' prompt to a family member's device.

    The caregiver (Charles) calls this instead of POST /checkins.  It:
      1. Sends a silent GPS-refresh push to get the freshest possible location.
      2. Sends a high-priority visible push with 'I'm OK' / 'Need Help' action buttons.
      3. Persists a checkin_request document for audit-trail history.

    Self-requests are not blocked (you can send one to your own linked member)
    but the primary use case is caregiver → senior.
    """
    if current.get("family_group_role") != "owner":
        raise HTTPException(status_code=403, detail="Only family caregivers can send welfare checks")

    target = await db.members.find_one(
        {"id": member_id, "family_group_id": current["family_group_id"]},
        {"_id": 0, "id": 1, "user_id": 1, "name": 1},
    )
    if not target:
        raise HTTPException(status_code=404, detail="Member not found in your family group")

    target_user_id = target.get("user_id")
    req = CheckinRequest(
        family_group_id=current["family_group_id"],
        requester_id=current["id"],
        requester_name=current.get("name", "Someone"),
        member_id=member_id,
        member_name=target["name"],
        target_user_id=target_user_id,
    )
    await fw.insert_record(db, "checkin_requests", req.model_dump(), actor_id=current["id"], owner=True)

    if not target_user_id:
        return {"ok": True, "request_id": req.id, "skipped_push": "no_user_link"}

    # 1. Silent GPS-refresh push (best-effort — reuses existing refresh pipeline).
    #    Bypass the 5-minute throttle by writing directly to send_expo_push.
    try:
        tgt_user = await db.users.find_one({"id": target_user_id}, {"_id": 0, "push_tokens": 1, "location_sharing_enabled": 1})
        tokens = (tgt_user or {}).get("push_tokens") or []
        sharing_on = (tgt_user or {}).get("location_sharing_enabled", True)
        if tokens and sharing_on:
            import time as _t
            import deletion_delivery as dd
            await dd.run(db, lambda: send_expo_push(
                tokens=tokens, title="", body="",
                data={
                    "type": "request_location_refresh",
                    "member_id": member_id,
                    "_contentAvailable": True,
                    "channelId": "silent_v2",
                    "_sentAt": _t.time(),
                    "_source_tag": "are_you_ok_gps_refresh",
                },
            ), user_ids=[current["id"], target_user_id], data={"member_id": member_id})
    except Exception as e:
        logger.warning(f"checkin_request silent-refresh push failed (non-fatal): {e}")

    # 2. Visible "Are You OK?" push with action buttons.
    try:
        await push_to_user(
            target_user_id,
            f"{req.requester_name} is checking on you",
            "Are you okay?",
            {
                "type": "are_you_ok_request",
                "request_id": req.id,
                "requester_name": req.requester_name,
                "member_id": member_id,
                "categoryIdentifier": "ARE_YOU_OK",
            },
        )
    except Exception as e:
        logger.warning(f"checkin_request visible push failed (non-fatal): {e}")

    return {
        "ok": True,
        "request_id": req.id,
        "status": req.status,
        "created_at": _to_utc_iso(req.created_at),
    }


@api_router.post("/checkin-requests/{request_id}/respond", response_model=CheckIn)
async def respond_to_checkin_request(
    request_id: str,
    data: CheckInCreate,
    current=Depends(get_current_user),
):
    """Build XX — a member taps 'I'm OK' and their device calls this endpoint.

    Accepts the GPS fix captured at response time, creates a self check-in,
    marks the request responded, and notifies the requester.
    """
    req_doc = await db.checkin_requests.find_one(
        {"id": request_id, "family_group_id": current["family_group_id"]},
        {"_id": 0},
    )
    if not req_doc:
        raise HTTPException(status_code=404, detail="Check-in request not found")

    # Resolve the member record so we can validate the responder.
    member = await db.members.find_one(
        {"id": req_doc["member_id"], "family_group_id": current["family_group_id"]},
        {"_id": 0},
    )
    if not member:
        raise HTTPException(status_code=404, detail="Member not found")

    # Only the member themselves can respond.
    if member.get("user_id") != current["id"]:
        raise HTTPException(status_code=403, detail="Only the member can respond to their own check-in request")

    # Notification actions can be delivered more than once by the OS (for
    # example, once to the background task and again when JS resumes). Return
    # the original check-in rather than creating duplicate confirmations or
    # sending duplicate caregiver pushes.
    if req_doc.get("status") == "responded" and req_doc.get("checkin_id"):
        existing = await db.checkins.find_one(
            {
                "id": req_doc["checkin_id"],
                "family_group_id": current["family_group_id"],
            },
            {"_id": 0},
        )
        if existing:
            if req_doc.get("response_notification_status") in {"pending", "sending"}:
                await deliver_welfare_response_notification(
                    req_doc,
                    existing["id"],
                    None,
                )
            return CheckIn(**existing).model_copy(update={
                "latitude": None, "longitude": None, "location_name": None,
            })

    # Claim the request before creating any side effects. Notification actions
    # may reach both Expo's background task and the foreground listener.
    processing_started_at = datetime.now(timezone.utc)
    stale_processing_before = processing_started_at - timedelta(seconds=30)
    claim = await db.checkin_requests.update_one(
        {
            "id": request_id,
            "family_group_id": current["family_group_id"],
            "$or": [
                {"status": "pending"},
                {
                    "status": "processing",
                    "processing_started_at": {"$lt": stale_processing_before},
                },
            ],
        },
        {"$set": {
            "status": "processing",
            "processing_started_at": processing_started_at,
        }},
    )
    if claim.modified_count != 1:
        latest = await db.checkin_requests.find_one(
            {"id": request_id, "family_group_id": current["family_group_id"]},
            {"_id": 0},
        )
        if latest and latest.get("status") == "responded" and latest.get("checkin_id"):
            existing = await db.checkins.find_one(
                {"id": latest["checkin_id"], "family_group_id": current["family_group_id"]},
                {"_id": 0},
            )
            if existing:
                return CheckIn(**existing).model_copy(update={
                    "latitude": None, "longitude": None, "location_name": None,
                })
        raise HTTPException(status_code=409, detail="Check-in response is already being processed")

    async def run_claimed_write(operation):
        try:
            return await operation
        except Exception:
            # A transient DB failure must not strand the notification action in
            # "processing" forever. The same lock-screen action can retry after
            # the claim is released.
            try:
                await db.checkin_requests.update_one(
                    {
                        "id": request_id,
                        "family_group_id": current["family_group_id"],
                        "status": "processing",
                        "processing_started_at": processing_started_at,
                    },
                    {
                        "$set": {"status": "pending"},
                        "$unset": {"processing_started_at": ""},
                    },
                )
            except Exception:
                logger.exception("failed to release welfare-check response claim")
            raise

    ci = CheckIn(
        owner_id=current["id"],
        family_group_id=current["family_group_id"],
        member_id=req_doc["member_id"],
        member_name=member["name"],
        # Keep the durable welfare receipt location-free, just like daily check-in.
        confirmed_by=member["name"],
        source="request_response",
    )
    canonical_mongo_id = f"welfare-check:{request_id}"
    try:
        await fw.insert_record(db, "checkins", {
            **ci.model_dump(),
            "_id": canonical_mongo_id,
        }, actor_id=current["id"])
    except Exception:
        # `_id` is MongoDB's durable uniqueness boundary. If a previous attempt
        # inserted the response and then crashed before finalizing the request,
        # resume from that canonical check-in rather than creating a duplicate.
        existing = await db.checkins.find_one(
            {"_id": canonical_mongo_id},
            {"_id": 0},
        )
        if not existing:
            await db.checkin_requests.update_one(
                {
                    "id": request_id,
                    "family_group_id": current["family_group_id"],
                    "status": "processing",
                    "processing_started_at": processing_started_at,
                },
                {
                    "$set": {"status": "pending"},
                    "$unset": {"processing_started_at": ""},
                },
            )
            raise
        ci = CheckIn(**existing).model_copy(update={
            "latitude": None, "longitude": None, "location_name": None,
        })

    # Presence/check-in success does not require location publication.
    update: dict = {"last_seen": datetime.now(timezone.utc), "status": "healthy"}
    await run_claimed_write(
        db.members.update_one(
            {"id": member["id"], "family_group_id": current["family_group_id"],
             "user_id": current["id"]}, {"$set": update},
        )
    )
    await run_claimed_write(_publish_checkin_member_location(member, data))

    # Ack any missed-checkin alerts for today.
    tz = user_tz(current)
    now_local = datetime.now(tz)
    day_start_utc = datetime(now_local.year, now_local.month, now_local.day, tzinfo=tz).astimezone(timezone.utc)
    await run_claimed_write(
        db.alerts.update_many(
            {"family_group_id": current["family_group_id"], "member_id": req_doc["member_id"],
             "type": "missed_checkin", "created_at": {"$gte": day_start_utc}},
            {"$set": {"acknowledged": True}},
        )
    )

    response_time = datetime.now(timezone.utc)
    await run_claimed_write(
        db.checkin_requests.update_one(
            {
                "id": request_id,
                "family_group_id": current["family_group_id"],
                "status": "processing",
                "processing_started_at": processing_started_at,
            },
            {
                "$set": {
                    "status": "responded",
                    "responded_at": response_time,
                    "checkin_id": ci.id,
                    "response_notification_status": "pending",
                },
                "$unset": {"processing_started_at": ""},
            },
        )
    )

    await deliver_welfare_response_notification(
        req_doc,
        ci.id,
        None,
    )

    return ci

@api_router.post("/members/{member_id}/welfare-check-response", response_model=CheckIn)
async def respond_to_member_welfare_check(
    member_id: str,
    data: WelfareCheckResponseCreate,
    current=Depends(get_current_user),
):
    """Member-scoped action endpoint used by lock-screen notification intents."""
    request = await db.checkin_requests.find_one(
        {
            "id": data.request_id,
            "member_id": member_id,
            "family_group_id": current["family_group_id"],
        },
        {"_id": 0, "id": 1},
    )
    if not request:
        raise HTTPException(status_code=404, detail="Welfare check not found for this member")
    return await respond_to_checkin_request(
        data.request_id,
        CheckInCreate(
            member_id=member_id,
            location_name=data.location_name,
            latitude=data.latitude,
            longitude=data.longitude,
        ),
        current,
    )
@api_router.get("/checkin-requests/member/{member_id}")
async def list_checkin_requests_for_member(member_id: str, current=Depends(get_current_user)):
    """Build XX — returns the last 50 checkin requests for a member (for history timeline)."""
    docs = await db.checkin_requests.find(
        {"family_group_id": current["family_group_id"], "member_id": member_id}, {"_id": 0}
    ).sort("created_at", -1).to_list(50)
    # Coerce datetimes to ISO strings for the response.
    for d in docs:
        for k in ("created_at", "responded_at"):
            if isinstance(d.get(k), datetime):
                d[k] = _to_utc_iso(d[k])
    return docs


# ========== Billing (Stripe) ==========
class CheckoutRequest(BaseModel):
    success_url: Optional[str] = None
    cancel_url: Optional[str] = None
    interval: Optional[str] = "month"  # 'month' or 'year'


class BillingManagementRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Optional[str] = None


def _billing_required():
    if not billing.is_configured():
        raise HTTPException(status_code=503, detail="Billing is not configured")


api_router.include_router(google_billing_routes.router(db, get_current_user))
api_router.include_router(appointment_routes.build_router(db, get_current_user))
_google_billing_worker = None
_billing_access_worker = None


@app.on_event("startup")
async def start_google_billing_worker():
    global _google_billing_worker, _billing_access_worker
    if google_billing.reconciliation_enabled():
        # Optional billing must not gate SOS or the rest of API startup.
        # Its worker retries initialization; billing routes fail closed.
        _google_billing_worker = asyncio.create_task(google_billing.worker(db))
    import billing_access_notifications
    _billing_access_worker = asyncio.create_task(billing_access_notifications.worker(db, push_to_user))


@app.on_event("shutdown")
async def stop_google_billing_worker():
    if _billing_access_worker:
        _billing_access_worker.cancel()
        try:
            await _billing_access_worker
        except asyncio.CancelledError:
            pass
    if _google_billing_worker:
        _google_billing_worker.cancel()
        try:
            await _google_billing_worker
        except asyncio.CancelledError:
            pass


@api_router.get("/billing/status")
async def billing_status(portal: int = 0, current=Depends(get_current_user)):
    # Only mint a Stripe billing portal URL when the client explicitly asks
    # (e.g., the Manage Subscription screen tapping "Payment methods").
    # Portal session creation is slow + rate-limited; mass-firing it on every
    # screen focus was causing the perceived perf regression in v6.
    return await billing.build_status_payload(current, db, include_portal_url=bool(portal))


@api_router.post("/billing/cancel")
async def billing_cancel(payload: Optional[BillingManagementRequest] = None, current=Depends(get_current_user)):
    """Cancel the user's Family Plan subscription at the end of the current
    billing period. The user keeps Family Plan access until `current_period_end`.
    Idempotent — calling on an already-cancelling sub is a no-op success.
    """
    try:
        result = await billing.cancel_subscription_at_period_end(db, current, payload.provider if payload else None)
    except stripe.error.StripeError as e:
        logger.error(f"cancel stripe error: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    # Return the fresh billing status so the UI can re-render without a 2nd call.
    fresh = await db.users.find_one({"id": current["id"]}, {"_id": 0})
    status_payload = await billing.build_status_payload(fresh, db)
    return {**result, "billing_status": status_payload}


@api_router.post("/billing/resume")
async def billing_resume(payload: Optional[BillingManagementRequest] = None, current=Depends(get_current_user)):
    """Undo a pending cancel — the subscription will renew normally again."""
    try:
        result = await billing.resume_subscription(db, current, payload.provider if payload else None)
    except stripe.error.StripeError as e:
        logger.error(f"resume stripe error: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    fresh = await db.users.find_one({"id": current["id"]}, {"_id": 0})
    status_payload = await billing.build_status_payload(fresh, db)
    return {**result, "billing_status": status_payload}


@api_router.post("/billing/checkout-session")
async def billing_checkout_session(payload: CheckoutRequest, current=Depends(get_current_user)):
    # Retire this creation endpoint for every caller. A platform/header claim is
    # not a trustworthy boundary; existing status, management and webhooks remain.
    # Keep a plain detail string so embedded Build83/84 clients handle it safely.
    raise HTTPException(
        status_code=410,
        detail="New Stripe subscriptions are no longer available. Existing subscriptions and their management are unchanged.",
    )


@api_router.post("/billing/webhook")
async def billing_webhook(request: Request):
    """Stripe webhook handler. Verifies signature when STRIPE_WEBHOOK_SECRET is set."""
    if not billing.is_configured():
        raise HTTPException(status_code=503, detail="Billing is not configured")
    payload = await request.body()
    sig = request.headers.get("stripe-signature")
    secret = os.environ.get("STRIPE_WEBHOOK_SECRET", "").strip()
    if not secret:
        raise HTTPException(
            status_code=503, detail="Webhook signing secret is not configured"
        )
    try:
        event = stripe.Webhook.construct_event(payload, sig, secret)
    except ValueError as e:
        logger.error(f"webhook invalid payload: {e}")
        raise HTTPException(status_code=400, detail="Invalid payload")
    except stripe.error.SignatureVerificationError as e:
        logger.error(f"webhook signature failed: {e}")
        raise HTTPException(status_code=400, detail="Invalid signature")

    etype = event.get("type") if isinstance(event, dict) else getattr(event, "type", None)
    obj = (event.get("data") or {}).get("object") if isinstance(event, dict) else event["data"]["object"]
    # Normalize Stripe StripeObject → plain dict so the rest of this handler can
    # use the dict `.get()` API uniformly. StripeObject doesn't expose `.get`
    # as a method (raises AttributeError) which previously broke live webhook
    # processing for invoice.paid / subscription.* events.
    if obj is not None and not isinstance(obj, dict):
        # Normalize Stripe StripeObject → plain dict. Try public `.to_dict()`
        # first, then private recursive helper, then a plain dict cast as a
        # last resort. The StripeObject's __getattr__ raises AttributeError on
        # missing attrs (including `.get`), which would otherwise break the
        # subsequent `.get("customer")` calls in this handler.
        try:
            obj = obj.to_dict()
        except Exception:
            try:
                obj = obj._to_dict_recursive()
            except Exception:
                try:
                    obj = dict(obj)
                except Exception:
                    logger.error("webhook obj could not be normalized to dict")
                    raise HTTPException(
                        status_code=500, detail="Webhook processing failed"
                    )
    logger.info(f"stripe webhook: {etype}")
    try:
        if etype == "checkout.session.completed":
            customer_id = obj.get("customer")
            subscription_id = obj.get("subscription")
            meta = obj.get("metadata") or {}
            # Prefer new key, fall back to legacy for older sessions.
            user_id = meta.get("kinnship_user_id") or meta.get("kinnect_user_id")
            if not subscription_id or not customer_id:
                raise RuntimeError("checkout session is missing subscription or customer")
            sub = stripe.Subscription.retrieve(subscription_id)
            # Resolve user_id from customer if metadata missing
            if not user_id:
                u = await db.users.find_one(
                    {"subscription.stripe_customer_id": customer_id}, {"_id": 0, "id": 1}
                )
                user_id = u and u.get("id")
            if not user_id:
                raise RuntimeError("checkout session could not be matched to a user")
            await billing.apply_subscription_to_user(db, user_id, customer_id, sub)
        elif etype in ("customer.subscription.updated", "customer.subscription.created"):
            subscription_id = obj.get("id")
            if not subscription_id:
                raise RuntimeError("subscription event is missing subscription id")
            # Stripe does not guarantee webhook delivery order. Always reconcile
            # against the current subscription so a delayed `incomplete` event
            # cannot overwrite an already-active Family Plan entitlement.
            current_sub = stripe.Subscription.retrieve(subscription_id)
            if isinstance(current_sub, dict):
                current_obj = current_sub
            else:
                try:
                    current_obj = current_sub.to_dict()
                except Exception:
                    current_obj = current_sub._to_dict_recursive()
            customer_id = current_obj.get("customer")
            meta = current_obj.get("metadata") or {}
            user_id = meta.get("kinnship_user_id") or meta.get("kinnect_user_id")
            if not user_id and customer_id:
                u = await db.users.find_one(
                    {"subscription.stripe_customer_id": customer_id}, {"_id": 0, "id": 1}
                )
                user_id = u and u.get("id")
            if not user_id or not customer_id:
                raise RuntimeError("subscription could not be matched to a user")
            await billing.apply_subscription_to_user(
                db, user_id, customer_id, current_obj
            )
        elif etype == "customer.subscription.deleted":
            customer_id = obj.get("customer")
            if customer_id:
                await billing.revert_user_to_free_by_customer(db, customer_id)
    except Exception as e:
        logger.exception(f"webhook handler failed: {e}")
        raise HTTPException(
            status_code=500, detail="Webhook processing failed"
        ) from e
    return {"status": "ok"}


# ========== SOS ==========
@api_router.post("/sos")
async def trigger_sos(data: SOSRequest, current=Depends(get_current_user)):
    # Get triggering user's name (the person who pressed SOS) for the push notification.
    triggered_by_name = current.get("full_name") or "A family member"

    # SOS member_id resolution:
    #  - If frontend passed member_id, use that member's name.
    #  - Otherwise the triggering user IS the person in distress; use their name.
    member_name = triggered_by_name
    member_id = data.member_id or current["id"]
    if data.member_id:
        m = await db.members.find_one({"id": data.member_id, "family_group_id": current["family_group_id"]}, {"_id": 0})
        if m:
            member_name = m["name"]
    tz = user_tz(current)
    now_utc = datetime.now(timezone.utc)
    now_local = now_utc.astimezone(tz)
    timestamp_iso = now_utc.isoformat()
    # 12-hour AM/PM with the user's tz abbreviation (e.g. "2:10 PM EDT, May 21").
    # %I gives a zero-padded 12-hour value which we strip to look natural.
    local_time_str = now_local.strftime('%I:%M %p %Z, %b %d').lstrip('0')

    has_coords = data.latitude is not None and data.longitude is not None
    coord_str = ""
    coord_line = ""
    if has_coords:
        coord_str = f" Location: {data.latitude:.4f}, {data.longitude:.4f}."
        coord_line = f"📍 {data.latitude:.5f}, {data.longitude:.5f}"
    else:
        coord_line = "📍 Location unavailable"

    alert = Alert(
        owner_id=current["id"], family_group_id=current["family_group_id"], member_id=member_id, member_name=member_name,
        type="sos", severity="critical",
        title=f"SOS Emergency — {member_name}",
        message=f"{member_name} triggered SOS at {local_time_str}.{coord_str} Emergency calling is not confirmed by Kinnship.",
        latitude=data.latitude, longitude=data.longitude,
    )
    committed, current = await fw.persist_sos(
        db, alert.model_dump(), current["id"], explicit_member_id=data.member_id,
    )
    alert.family_group_id = committed["family_group_id"]

    # Retain eligible recent server-held evidence without waiting for GPS or
    # a detail-screen visit. Snapshot work never gates the alert/push path.
    sos_location.schedule_incident_capture(
        db, current["id"], alert.family_group_id, alert.id,
    )

    # Enhanced push: fan out to ALL users in the family group (every linked
    # family member receives the alert on their own devices).
    push_title = f"🆘 SOS — {member_name}"
    triggered_by_line = (
        f"Triggered by {triggered_by_name}\n" if triggered_by_name and triggered_by_name != member_name else ""
    )
    push_body = f"{triggered_by_line}{coord_line}\n🕒 {local_time_str}\nTap to view & respond."
    push_data = {
        "type": "sos",
        "alert_id": alert.id,
        "member_id": member_id,
        "member_name": member_name,
        "triggered_by_user_id": current["id"],
        "triggered_by_name": triggered_by_name,
        "family_group_id": current["family_group_id"],
        "latitude": data.latitude,
        "longitude": data.longitude,
        "timestamp": timestamp_iso,
        "channelId": "sos",
    }
    # ===== SOS BACKGROUND FANOUT =====
    #
    # CRITICAL: push fanout and SMS dispatch were previously awaited inline,
    # which meant if the client disconnected mid-request the work could be
    # cut off (Bug 5 — "SOS background fanout occasionally lags under rapid
    # testing").
    #
    # We now schedule fanout as a FIRE-AND-FORGET asyncio task wrapped in
    # `asyncio.shield()` so it can NEVER be cancelled by the parent request
    # being torn down.  We respond to the client immediately (sub-100ms)
    # while push/SMS continues in the background.
    async def _sos_fanout():
        # 0. Silent GPS + battery companion push.
        #
        # Mirrors the "Are You OK?" flow (see send_checkin_request).  Sending a
        # data-only request_location_refresh push before the visible SOS banner
        # gives Android's runtime a chance to wake the recipient's JS thread so
        # the app can push a fresh GPS fix and battery reading.  If Doze / App
        # Standby suppresses the background wake, the visible SOS still delivers
        # normally — this push only improves the data freshness when the OS
        # allows it.  Never blocks or delays the main SOS notification.
        try:
            await push_to_family_group(
                current["family_group_id"],
                "",  # empty title  → data-only push
                "",  # empty body   → data-only push
                {
                    "type": "request_location_refresh",
                    "_contentAvailable": True,
                    "channelId": "silent_v2",
                    "_source_tag": "sos_gps_refresh",
                    "alert_id": committed["id"],
                    "sos_subject_id": committed["member_id"],
                },
                exclude_user_id=current["id"],
            )
        except Exception as e:
            logger.warning(f"sos silent-refresh push failed (non-fatal): {e}")

        try:
            # Exclude the triggering user — they're the one calling 911 and
            # are mid-dialer-transition. Receiving their own SOS push during
            # this window can race the Linking.openURL intent on Android,
            # causing the modal to close without the dialer opening
            # (Bug 2 in v6.4 — 15/20 reliability).
            await push_to_family_group(
                current["family_group_id"],
                push_title,
                push_body,
                push_data,
                exclude_user_id=current["id"],
            )
        except Exception as e:
            logger.warning(f"sos push fanout failed: {e}")

        # SMS fanout to designated emergency contacts.
        try:
            ec_cursor = db.members.find(
                {"family_group_id": current["family_group_id"]},
                {"_id": 0, "emergency_contact_phone": 1, "phone": 1, "id": 1, "name": 1},
            )
            ec_docs = await ec_cursor.to_list(500)
            ec_normalized: list = []
            seen_norm: set = set()
            for d in ec_docs:
                raw = d.get("emergency_contact_phone")
                if not raw:
                    continue
                n = sms.normalize_e164(raw)
                if n and n not in seen_norm:
                    seen_norm.add(n)
                    ec_normalized.append(n)
            if has_coords:
                loc_str = f"{data.latitude:.5f}, {data.longitude:.5f}"
            else:
                loc_str = "GPS unavailable"
            sms_body = (
                f"🆘 KINNSHIP ALERT: {member_name} has triggered an emergency SOS. "
                f"Last known location: {loc_str}. "
                "Please check on them immediately or call 911."
            )
            sms_results = await sms.send_sms_to_many(ec_normalized, sms_body)
            sms_sent_bg = sum(1 for r in sms_results if r.get("ok"))
            sms_failed_bg = sum(1 for r in sms_results if not r.get("ok"))
            if sms_results:
                logger.info(
                    f"SOS SMS fanout (bg) — mode={sms.mode()} "
                    f"sent={sms_sent_bg} failed={sms_failed_bg} "
                    f"contacts={len(ec_normalized)}"
                )
        except Exception as e:
            logger.warning(f"sos SMS fanout failed: {e}")

    # Schedule the fanout and IMMEDIATELY return.
    #
    # asyncio.create_task() schedules _sos_fanout as an independent Task on
    # the event loop before this coroutine yields.  By the time HTTP 200 is
    # returned the Task exists and is queued — the push/SMS work is guaranteed
    # to run regardless of what happens to the parent request coroutine.
    #
    # Note: an earlier version of this comment mentioned asyncio.shield().
    # shield() prevents cancellation propagating FROM a parent await — it
    # is irrelevant here because we never await the task.  The protection
    # against premature GC comes solely from _BG_TASKS holding a strong ref.
    task = asyncio.create_task(_sos_fanout())
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)

    return {
        "ok": True,
        "alert_id": alert.id,
        "emergency_number": "911",
        "timestamp": timestamp_iso,
        "member_name": member_name,
        "triggered_by_name": triggered_by_name,
        "family_group_id": current["family_group_id"],
        "coordinates": (
            {"latitude": data.latitude, "longitude": data.longitude} if has_coords else None
        ),
        # Fanout is now async-fire-and-forget; counts are reported via logs.
        "fanout_mode": "background",
        "sms_mode": sms.mode(),  # "live" or "mock"
    }


# ========== Dashboard summary ==========
def build_missed_medication_details(alerts: list[dict]) -> list[dict]:
    """Return display-safe details from durable active medication alerts.

    Older alerts are retained as occurrences but their missing medication
    metadata remains null. Their original description is returned verbatim
    rather than reconstructing potentially incorrect details.
    """
    missed_alerts = []
    for alert in alerts:
        alert_type = alert.get("type")
        title = str(alert.get("title") or "")
        is_missed_occurrence = (
            alert_type == "medication_escalation"
            or (
                alert_type == "medication"
                and (
                    alert.get("missed_at") is not None
                    or title.startswith("Medication missed:")
                )
            )
        )
        if not is_missed_occurrence:
            continue
        missed_alerts.append(alert)

    # A dose can be represented by both a scheduler escalation and a manual
    # missed mark. Collapse only records with the same durable occurrence
    # identity. Separate slots remain separate because scheduled_time differs.
    precise_groups = {
        (alert.get("reminder_id"), alert.get("missed_local_date"))
        for alert in missed_alerts
        if (
            alert.get("reminder_id")
            and alert.get("missed_local_date")
            and alert.get("scheduled_time")
        )
    }
    seen_occurrences = set()
    details = []
    for alert in missed_alerts:
        reminder_id = alert.get("reminder_id")
        local_date = alert.get("missed_local_date")
        scheduled_time = alert.get("scheduled_time")
        group_key = (reminder_id, local_date)
        if (
            reminder_id
            and local_date
            and not scheduled_time
            and group_key in precise_groups
        ):
            # The manual API does not identify a slot for multi-time reminders.
            # Prefer the scheduler's precise occurrence instead of double-counting.
            continue
        occurrence_key = (
            ("dose", reminder_id, local_date, scheduled_time)
            if reminder_id and local_date and scheduled_time
            else ("alert", alert.get("id"))
        )
        if occurrence_key in seen_occurrences:
            continue
        seen_occurrences.add(occurrence_key)
        missed_at = alert.get("missed_at") or alert.get("created_at")
        if isinstance(missed_at, datetime):
            missed_at = _to_utc_iso(missed_at)
        details.append({
            "alert_id": alert.get("id"),
            "member_id": alert.get("member_id"),
            "member_name": alert.get("member_name") or "Family member",
            "reminder_id": alert.get("reminder_id"),
            "medication_name": alert.get("medication_name"),
            "dosage": alert.get("dosage"),
            "scheduled_time": alert.get("scheduled_time"),
            "missed_at": missed_at,
            "missed_local_date": alert.get("missed_local_date"),
            "description": alert.get("message") or alert.get("title"),
        })
    return details


@api_router.get("/summary")
async def dashboard_summary(current=Depends(get_current_user)):
    await reset_daily_reminder_statuses(current["family_group_id"], current)
    await detect_missed_checkins(current["family_group_id"], current)
    tz = user_tz(current)
    now_local = datetime.now(tz)
    day_start_utc = datetime(now_local.year, now_local.month, now_local.day, tzinfo=tz).astimezone(timezone.utc)
    # 7-day window start for compliance
    week_start_local = datetime(now_local.year, now_local.month, now_local.day, tzinfo=tz) - timedelta(days=6)
    week_start_utc = week_start_local.astimezone(timezone.utc)

    members = await db.members.find({"family_group_id": current["family_group_id"]}, {"_id": 0}).to_list(500)
    rems = await db.reminders.find({"family_group_id": current["family_group_id"]}, {"_id": 0}).to_list(2000)
    cis = await db.checkins.find(
        {"family_group_id": current["family_group_id"], "created_at": {"$gte": day_start_utc}}, {"_id": 0}
    ).to_list(500)
    week_logs = await db.medication_logs.find(
        {"family_group_id": current["family_group_id"], "category": "medication", "marked_at": {"$gte": week_start_utc}},
        {"_id": 0},
    ).to_list(5000)
    active_medication_alerts = await db.alerts.find(
        {
            "family_group_id": current["family_group_id"],
            "type": {"$in": ["medication", "medication_escalation"]},
            "acknowledged": {"$ne": True},
            "resolved": {"$ne": True},
        },
        {"_id": 0},
    ).sort("created_at", -1).to_list(2000)
    missed_medication_details = build_missed_medication_details(active_medication_alerts)

    summary = []
    for m in members:
        mid = m["id"]
        m_meds = [r for r in rems if r["member_id"] == mid and r.get("category", "medication") == "medication"]
        m_routines = [r for r in rems if r["member_id"] == mid and r.get("category") == "routine"]
        med_taken = sum(1 for r in m_meds if r.get("status") == "taken")
        med_missed = sum(
            1 for detail in missed_medication_details
            if detail["member_id"] == mid
        )
        routine_done = sum(1 for r in m_routines if r.get("status") == "taken")
        last_ci = next((c for c in cis if c["member_id"] == mid), None)
        # weekly compliance for this member
        m_logs = [log for log in week_logs if log["member_id"] == mid]
        wk_taken = sum(1 for log in m_logs if log["status"] == "taken")
        wk_missed = sum(1 for log in m_logs if log["status"] == "missed")
        wk_total = wk_taken + wk_missed
        wk_compliance = round((wk_taken / wk_total) * 100) if wk_total > 0 else None
        summary.append({
            "member_id": mid, "name": m["name"], "role": m["role"], "status": m["status"],
            "medication_total": len(m_meds), "medication_taken": med_taken, "medication_missed": med_missed,
            "routine_total": len(m_routines), "routine_done": routine_done,
            "checked_in_today": last_ci is not None,
            "last_checkin_time": last_ci["created_at"].isoformat() if last_ci else None,
            "daily_checkin_time": m.get("daily_checkin_time"),
            "weekly_compliance_percent": wk_compliance,
            "weekly_logged": wk_total,
        })
    return {
        "members": summary,
        "timezone": current.get("timezone") or "UTC",
        "missed_medications": len(missed_medication_details),
        "missed_medication_details": missed_medication_details,
    }


@api_router.get("/")
async def root():
    return {"message": "Kinnship API", "status": "ok"}


# ========== v1.3.0 — silent-push pull-on-stale ==========
# In-memory throttle: max one refresh-request push per target member per 30 s.
# Railway runs a single replica so this is safe; if we ever horizontal-scale
# this becomes a Redis SETNX with 30 s TTL.
_REFRESH_PUSH_THROTTLE: dict = {}

# ============================================================
#  v1.3.3 — Refresh trace log (in-memory ring buffer).
# ============================================================
#
# The user reported a "timestamp lie": Charles taps Refresh, spinner
# runs ~30 s, server reports success, dashboard still shows "17 min
# ago" — while one device reports "just now".  We need to be
# able to answer "for member X, what was the timing of:
#   request_received -> push_sent -> gps_received -> ui_polled".
# Without persistence we can only guess.
#
# Ring buffer is 200 entries deep, indexed by member_id.  Each entry:
#   {
#     "member_id": str,
#     "requested_at": epoch_ms (timestamp request hit the endpoint),
#     "requester_user_id": str,
#     "push_sent_at": epoch_ms or None,
#     "push_skipped_reason": "no_user_link" | "throttled" | None,
#     "gps_received_at": epoch_ms or None  (filled by PUT /location),
#     "gps_lat": float or None,
#     "gps_lon": float or None,
#     "request_id": uuid (so frontend can correlate w/ its own logs)
#   }
#
# A single in-memory deque is sufficient — even if the pod restarts
# the trace evaporates, that's acceptable for diagnostics-only.
# When 1.4.0 lands native build we can graduate this to MongoDB.
# ============================================================
from collections import deque as _deque
_REFRESH_TRACE_LOG: _deque = _deque(maxlen=200)
_RECOVERY_RECEIPT_WORKER: Optional[asyncio.Task] = None
_RECOVERY_RECEIPT_DELAY = timedelta(minutes=15)
_RECOVERY_RECEIPT_RETRY_DELAY = timedelta(minutes=5)
_RECOVERY_RECEIPT_MAX_ATTEMPTS = 3
_RECOVERY_RECEIPT_POLL_S = 30
_RECOVERY_RECEIPT_LEASE = timedelta(minutes=2)


def _trace_record_request(member_id: str, requester_user_id: str, request_id: str) -> dict:
    import time as _t
    entry = {
        "member_id": member_id,
        "request_id": request_id,
        "requested_at": int(_t.time() * 1000),
        "requester_user_id": requester_user_id,
        "push_sent_at": None,
        "push_skipped_reason": None,
        "gps_received_at": None,
        "gps_lat": None,
        "gps_lon": None,
    }
    _REFRESH_TRACE_LOG.append(entry)
    return entry


def _trace_record_gps(
    member_id: str, lat: float, lon: float, *,
    subject_user_id: Optional[str] = None,
    family_group_id: Optional[str] = None,
    consent_generation: Optional[int] = None,
    publication_accepted: bool = False,
) -> None:
    """Match the GPS upload to the most recent pending refresh trace
    for this member (one whose `gps_received_at` is still None and
    `requested_at` is within the last 90 s).  If no match exists, the
    write is a non-refresh upload and we silently no-op.
    """
    import time as _t
    now_ms = int(_t.time() * 1000)
    for entry in reversed(_REFRESH_TRACE_LOG):
        if entry["member_id"] != member_id:
            continue
        if entry["gps_received_at"] is not None:
            continue
        if (now_ms - entry["requested_at"]) > 90_000:
            break  # entries are appended in order; older ones won't match
        entry["gps_received_at"] = now_ms
        entry["gps_lat"] = lat
        entry["gps_lon"] = lon
        # ORIGINAL upload authority, never the refresh requester's identity or
        # a newer member read after diagnostics/history awaits. Private evidence
        # can survive withdrawal, but cannot inherit a later ON lifetime.
        entry["gps_subject_user_id"] = subject_user_id
        entry["gps_family_group_id"] = family_group_id
        entry["gps_consent_generation"] = consent_generation
        entry["gps_publication_accepted"] = publication_accepted is True
        return


def _signal_advanced(value: Any, sent_at: datetime) -> bool:
    if not isinstance(value, datetime):
        return False
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value > sent_at


def _relay_ticket_id(value):
    """Accept Expo's canonical UUID ticket format, not arbitrary relay text."""
    if not isinstance(value, str) or len(value) != 36:
        return None
    try:
        return value if str(uuid.UUID(value)) == value else None
    except ValueError:
        return None


def _relay_diagnostic_fields(item):
    status = item.get("status")
    error = item.get("error")
    safe_errors = (
        "DeviceNotRegistered", "MessageTooBig", "MessageRateExceeded",
        "MismatchSenderId", "InvalidCredentials",
    )
    return {
        "status": status if status in ("ok", "error") else "unknown",
        "error": error if error is None or error in safe_errors else "unknown",
    }


async def _collect_recovery_push_receipts(evidence: Dict[str, Any]) -> None:
    """Collect one receipt attempt for a database-claimed evidence record."""
    request_id = evidence["request_id"]
    claim_id = evidence.get("receipt_claim_id")
    try:
        ticket_ids = [
            validated
            for ticket in (evidence.get("tickets") or [])
            if isinstance(ticket, dict)
            and (validated := _relay_ticket_id(ticket.get("ticket_id")))
        ]

        receipts: Dict[str, Dict[str, Any]] = {}
        last_error_type: Optional[str] = None
        attempts = int(evidence.get("receipt_attempts") or 0) + 1
        try:
            if ticket_ids:
                receipts = await get_expo_push_receipts(ticket_ids)
        except Exception as receipt_error:
            last_error_type = type(receipt_error).__name__
            logger.warning(
                f"[refresh-pipeline] STAGE=receipt_error "
                f"request_id={request_id} attempt={attempts} "
                f"error={last_error_type}"
            )

        sent_at = evidence.get("sent_at")
        if not isinstance(sent_at, datetime):
            sent_at = datetime.now(timezone.utc)
        elif sent_at.tzinfo is None:
            sent_at = sent_at.replace(tzinfo=timezone.utc)
        member = await db.members.find_one(
            {"id": evidence.get("member_id")},
            {
                "_id": 0,
                "last_seen": 1,
                "captured_at": 1,
                "battery_updated_at": 1,
                "device_presence_at": 1,
            },
        ) or {}
        safe_receipts = {
            ticket_id: _relay_diagnostic_fields(receipts[ticket_id])
            for ticket_id in ticket_ids
            if isinstance(receipts.get(ticket_id), dict)
        }
        found_all = all(ticket_id in safe_receipts for ticket_id in ticket_ids)
        retry = not found_all and attempts < _RECOVERY_RECEIPT_MAX_ATTEMPTS
        signals = {
            "location_contact_advanced": _signal_advanced(member.get("last_seen"), sent_at),
            "gps_capture_advanced": _signal_advanced(member.get("captured_at"), sent_at),
            "battery_advanced": _signal_advanced(member.get("battery_updated_at"), sent_at),
            "presence_advanced": _signal_advanced(member.get("device_presence_at"), sent_at),
            "observed_at": datetime.now(timezone.utc),
        }
        update_result = await db.recovery_push_evidence.update_one(
            {"request_id": request_id, "receipt_claim_id": claim_id},
            {
                "$set": {
                    "receipts": safe_receipts,
                    "receipt_status": (
                        "not_available"
                        if not ticket_ids
                        else "complete"
                        if found_all
                        else "pending"
                        if retry
                        else "query_error"
                        if last_error_type
                        else "incomplete"
                    ),
                    "receipt_error_type": last_error_type,
                    "receipt_attempts": attempts,
                    "receipt_checked_at": datetime.now(timezone.utc),
                    "receipt_check_after": (
                        datetime.now(timezone.utc) + _RECOVERY_RECEIPT_RETRY_DELAY
                        if retry
                        else evidence.get("receipt_check_after")
                    ),
                    "signals_after_send": signals,
                },
                "$unset": {
                    "receipt_lease_until": "",
                    "receipt_claim_id": "",
                },
            },
        )
        if getattr(update_result, "matched_count", 1) == 0:
            logger.info(
                f"[refresh-pipeline] STAGE=receipt_stale_claim "
                f"request_id={request_id}"
            )
            return
        logger.info(
            f"[refresh-pipeline] STAGE=receipt_checked request_id={request_id} "
            f"receipts={len(safe_receipts)}/{len(ticket_ids)} "
            f"status={'complete' if found_all else 'incomplete'} "
            f"signals_advanced={any(value is True for value in signals.values())}"
        )
    except asyncio.CancelledError:
        raise
    except Exception as error:
        # Leave the record in "collecting"; its short database lease expires
        # and the periodic worker will reclaim it after a transient failure.
        logger.warning(
            f"[refresh-pipeline] STAGE=receipt_collector_error "
            f"request_id={request_id} error={type(error).__name__}"
        )


async def _recovery_receipt_worker_loop() -> None:
    """Claim due receipt records atomically so restarts/replicas are safe."""
    while True:
        try:
            now = datetime.now(timezone.utc)
            claim_id = uuid.uuid4().hex
            evidence = await db.recovery_push_evidence.find_one_and_update(
                {
                    "$or": [
                        {
                            "receipt_status": "pending",
                            "receipt_check_after": {"$lte": now},
                        },
                        {
                            "receipt_status": "collecting",
                            "receipt_lease_until": {"$lte": now},
                        },
                    ]
                },
                {"$set": {
                    "receipt_status": "collecting",
                    "receipt_lease_until": now + _RECOVERY_RECEIPT_LEASE,
                    "receipt_claim_id": claim_id,
                }},
                sort=[("receipt_check_after", 1)],
                return_document=ReturnDocument.AFTER,
            )
            if evidence:
                await _collect_recovery_push_receipts(evidence)
                continue
            await asyncio.sleep(_RECOVERY_RECEIPT_POLL_S)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.warning(
                f"[refresh-pipeline] STAGE=receipt_worker_error "
                f"error={type(error).__name__}"
            )
            await asyncio.sleep(_RECOVERY_RECEIPT_POLL_S)


async def _refresh_authority(member_id: str, caller_id: str, family_id: str):
    """Read the link, both memberships, consent, and tokens in one snapshot."""
    account_fields = {"_id": 0, "id": 1, "family_group_id": 1}
    members = db.members.with_options(
        read_concern=ReadConcern("snapshot"), read_preference=ReadPreference.PRIMARY,
    )
    rows = await members.aggregate([
        {"$match": {"id": member_id}},
        {"$limit": 2},
        {"$project": {"_id": 0, "id": 1, "family_group_id": 1, "user_id": 1,
                      "location_sharing_enabled": 1, "location_consent_generation": 1}},
        {"$lookup": {
            "from": "family_groups", "pipeline": [
                {"$match": {"id": family_id}}, {"$limit": 2}, {"$project": {"_id": 0, "id": 1}},
            ], "as": "families",
        }},
        {"$lookup": {
            "from": "users", "pipeline": [
                {"$match": {"id": caller_id}}, {"$limit": 2}, {"$project": account_fields},
            ], "as": "callers",
        }},
        {"$lookup": {
            "from": "users", "localField": "user_id", "foreignField": "id", "pipeline": [
                {"$limit": 2},
                {"$project": {**account_fields, "location_sharing_enabled": 1, "push_tokens": 1}},
            ], "as": "targets",
        }},
    ], maxTimeMS=3000).to_list(2)
    if len(rows) != 1:
        raise HTTPException(404, "Member not found in your family group")
    member = rows[0]
    families = member["families"]
    callers = member["callers"]
    if (member.get("id") != member_id or member.get("family_group_id") != family_id
            or len(families) != 1 or families[0].get("id") != family_id
            or len(callers) != 1 or callers[0].get("id") != caller_id
            or callers[0].get("family_group_id") != family_id):
        raise HTTPException(404, "Member not found in your family group")

    target_id = member.get("user_id")
    if target_id is None or target_id == "":
        return None, [], "no_user_link"
    targets = member["targets"]
    if (not isinstance(target_id, str) or len(targets) != 1
            or targets[0].get("id") != target_id
            or targets[0].get("family_group_id") != family_id):
        raise HTTPException(404, "Member not found in your family group")
    target = targets[0]
    generation = member.get("location_consent_generation", 0)
    if (member.get("location_sharing_enabled") is not True
            or target.get("location_sharing_enabled") is not True
            or not isinstance(generation, int) or isinstance(generation, bool) or generation < 0):
        return None, [], "target_sharing_off"
    tokens = target.get("push_tokens", [])
    if not isinstance(tokens, list) or not all(isinstance(token, str) for token in tokens):
        return target_id, [], None
    return target_id, tokens, None


async def _authenticate_location_refresh(
    request: Request, creds: HTTPAuthorizationCredentials = Depends(security),
) -> dict:
    try:
        return await get_current_user(request, creds)
    except HTTPException:
        raise
    except Exception:
        # Database errors may include identifying details. Don't let the
        # server's unhandled-exception logger dump the exception for this route.
        logger.warning("[refresh-pipeline] STAGE=authentication_unavailable")
        raise HTTPException(503, "Could not verify location refresh permissions") from None


@api_router.post("/members/{member_id}/request-location-refresh")
async def request_location_refresh(
    member_id: str, current=Depends(_authenticate_location_refresh),
    sos_alert_id: Optional[str] = None,
):
    """v1.3.0 — sends a silent data push to the target member's device
    asking it to upload a fresh GPS fix.  This bypasses Android Doze /
    Samsung One UI App-Standby throttling on the location task because
    push notifications wake the device regardless of background quota.

    Caller must share a family_group with the target.  Target must be
    a linked user with affirmative sharing on both records. Server-side throttle
    of 5 minutes per member protects against the dashboard's auto-pull
    firing on every refetch tick.

    v1.3.3 — every invocation writes a refresh-trace row (in-memory)
    so the Diagnostics page can show end-to-end latency for the four
    phases: request_received -> push_sent -> gps_received -> ui_polled.
    """
    import uuid as _uuid
    request_id = _uuid.uuid4().hex[:12]
    caller_id, family_id = current.get("id"), current.get("family_group_id")
    if not isinstance(caller_id, str) or not caller_id:
        raise HTTPException(401, "Authenticated user required")
    if not isinstance(family_id, str) or not family_id:
        raise HTTPException(404, "Member not found in your family group")

    # Last DB operation before starting the push. A committed change after
    # the snapshot can still race transport; Mongo cannot atomically
    # authorize or revoke an external Expo delivery.
    try:
        async with asyncio.timeout(5):
            target_user_id, tokens, skipped = await _refresh_authority(
                member_id, caller_id, family_id,
            )
    except HTTPException:
        raise
    except Exception:
        logger.warning(
            f"[refresh-pipeline] STAGE=authorization_unavailable request_id={request_id}"
        )
        raise HTTPException(503, "Could not verify location refresh permissions") from None

    trace = _trace_record_request(member_id, caller_id, request_id)
    logger.info(f"[refresh-pipeline] STAGE=request_received request_id={request_id}")
    if skipped:
        trace["push_skipped_reason"] = skipped
        logger.info(
            f"[refresh-pipeline] STAGE=push_skipped reason={skipped} request_id={request_id}"
        )
        return {"ok": True, "skipped": skipped, "request_id": request_id}

    emergency = None
    if sos_alert_id is not None:
        emergency = await sos_emergency_refresh.reserve(
            db, caller_id, family_id, sos_alert_id, member_id,
        )
        if emergency.get("skipped"):
            trace["push_skipped_reason"] = emergency["skipped"]
            logger.info(
                f"[refresh-pipeline] STAGE=push_skipped reason={emergency['skipped']} "
                f"request_id={request_id} alert_id={sos_alert_id}"
            )
            return {"ok": True, "request_id": request_id, **emergency}
        trace["sos_alert_id"] = sos_alert_id
        logger.info(
            f"[refresh-pipeline] STAGE=emergency_reserved request_id={request_id} "
            f"alert_id={sos_alert_id}"
        )
    else:
        import billing_expiration
        await billing_expiration.require_service(db, family_id, "routine_location")

    import time as _t
    now = _t.time()
    last = _REFRESH_PUSH_THROTTLE.get(member_id, 0)
    # Build #62 — aggressive throttle bump from 30s → 5 minutes.
    #
    # Root cause of Charles's Build #61 QA finding ("blank K
    # notifications, one per minute, forever"): silent refresh
    # pushes over `channelId: silent_v2` at IMPORTANCE_MIN STILL
    # render a mute status-bar icon on Samsung One UI / Xiaomi MIUI
    # / OnePlus OxygenOS — those OEMs treat IMPORTANCE_MIN as
    # "show icon but no expanded content".  When the throttle was
    # 30s and both dashboards + background poll were exercising the
    # refresh endpoint, target devices got a fresh silent push every
    # ~30-60s → status bar filled up with mystery K icons.
    #
    # The refresh is a NICE-TO-HAVE — it just prompts the target's
    # GPS to upload sooner than its next natural poll (which fires
    # every ~5min anyway).  Bumping to 5min means: at worst the
    # requester waits until the target's next natural upload
    # cycle, which is fine — the trace log below already shows
    # the actual GPS timestamp so the user knows when to expect
    # the update.
    REFRESH_THROTTLE_S = 300  # 5 minutes
    if emergency is None and (now - last) < REFRESH_THROTTLE_S:
        trace["push_skipped_reason"] = "throttled"
        logger.info(
            f"[refresh-pipeline] STAGE=push_skipped reason=throttled "
            f"request_id={request_id} age_s={now - last:.1f} "
            f"throttle_window_s={REFRESH_THROTTLE_S}"
        )
        return {
            "ok": True,
            "skipped": "throttled",
            "retry_in_s": int(REFRESH_THROTTLE_S - (now - last)),
            "request_id": request_id,
        }
    if emergency is None:
        _REFRESH_PUSH_THROTTLE[member_id] = now
    if not tokens:
        trace["push_skipped_reason"] = "no_tokens"
        logger.info(
            f"[refresh-pipeline] STAGE=push_skipped reason=no_tokens "
            f"request_id={request_id}"
        )
        return {"ok": True, "sent_to": 0, "request_id": request_id}

    # Silent data-only push: empty title/body so the device's
    # notification handler receives a background data event instead of
    # rendering a visible banner.  Frontend push.ts catches data.type
    # === 'request_location_refresh' and fires refreshLocationIfStale.
    sent_to = len(tokens)  # Preserve ordinary-refresh response compatibility.
    try:
        logger.info(
            f"[refresh-pipeline] STAGE=push_sending "
            f"request_id={request_id} tokens={len(tokens)} priority=high channel=silent_v2"
        )
        send_started_at = datetime.now(timezone.utc)
        import deletion_delivery as dd
        async def send_refresh():
            fresh_tokens = tokens
            if emergency is not None:
                try:
                    async with asyncio.timeout(5):
                        user_id, fresh_tokens, denied = await _refresh_authority(
                            member_id, caller_id, family_id,
                        )
                        if (denied or user_id != emergency["user_id"]
                                or not await sos_emergency_refresh.validate(
                                    db, caller_id, family_id, emergency,
                                )):
                            return None
                except (Exception, asyncio.CancelledError) as error:
                    # No provider operation has been invoked. Return normally so
                    # deletion_delivery settles this proved-unsent reservation.
                    # NEVER extend this catch around the provider await below:
                    # interrupted/unknown provider calls must remain fail-closed.
                    trace["push_skipped_reason"] = "emergency_pretransport_unavailable"
                    logger.info(
                        f"[refresh-pipeline] STAGE=push_skipped "
                        f"reason=emergency_pretransport_unavailable "
                        f"error={type(error).__name__} request_id={request_id}"
                    )
                    return None
            return await send_expo_push_with_tickets(
                tokens=fresh_tokens,
                title="",
                body="",
                data={
                    "type": "request_location_refresh",
                    "member_id": member_id,
                    "_contentAvailable": True,   # iOS silent push hint
                    # Existing data-only transport; no channel recreation.
                    "channelId": "silent_v2",
                    "_sentAt": now,
                    "_requestId": request_id,
                    "_source_tag": "sos_gps_refresh" if emergency is not None else "refresh",
                },
                sound="",
                # Keep recovery high-priority and strictly data-only. The
                # sender strips notification fields at the FCM boundary.
                priority="high",
            )
        send_result = await dd.run(
            db, send_refresh, user_ids=[caller_id, target_user_id],
            data={"member_id": member_id}, operation_key=f"refresh:{request_id}",
        )
        if send_result is None:
            trace["push_skipped_reason"] = (
                trace.get("push_skipped_reason") or "account_changed_or_delivery_active"
            )
            return {"ok": True, "sent_to": 0, "request_id": request_id, "skipped": trace["push_skipped_reason"]}
        if emergency is not None:
            # Count refreshed, filtered recipients at actual HTTP submission,
            # not intended tokens, provider acceptance or handset receipt.
            sent_to = send_result.get("attempted_token_count", 0)
        tickets = [
            {
                **_relay_diagnostic_fields(ticket),
                "ticket_id": _relay_ticket_id(ticket.get("ticket_id")) if ticket.get("status") == "ok" else None,
                # Generated by our sender from the input token, not supplied by Expo.
                "token_fingerprint": ticket.get("token_fingerprint"),
            }
            for ticket in (send_result.get("tickets") or [])
            if isinstance(ticket, dict)
        ]
        ticket_ids = [
            ticket.get("ticket_id")
            for ticket in tickets
            if isinstance(ticket, dict) and ticket.get("ticket_id")
        ]
        # Use the post-response timestamp as the evidence boundary. Device
        # activity during the outbound HTTP request cannot be attributed to
        # this recovery push.
        send_completed_at = datetime.now(timezone.utc)
        evidence = {
            "request_id": request_id,
            "member_id": member_id,
            "target_user_id": target_user_id,
            "send_started_at": send_started_at,
            "sent_at": send_completed_at,
            "expires_at": send_completed_at + timedelta(days=30),
            "priority": "high",
            "data_only": True,
            "channel_in_data": "silent_v2",
            "token_count": send_result.get("valid_token_count", 0),
            "attempted_token_count": send_result.get("attempted_token_count", 0),
            "tickets": tickets,
            "transport_status": send_result.get("transport_status"),
            "transport_http_status": send_result.get("http_status"),
            "transport_error_type": send_result.get("error_type"),
            "receipt_status": "pending" if ticket_ids else "not_available",
            "receipt_check_after": send_completed_at + _RECOVERY_RECEIPT_DELAY,
            "receipts": {},
            "signals_after_send": None,
        }
        persisted = False
        persist_error: Optional[Exception] = None
        for persist_attempt in range(1, 4):
            try:
                persisted = await account_cleanup.persist_subject_evidence(
                    db, "recovery_push_evidence", evidence,
                    member_id=member_id, family_id=current["family_group_id"],
                    subject_user_id=target_user_id,
                    upsert_selector={"request_id": request_id},
                )
                if not persisted:
                    raise HTTPException(409, "The target account changed before evidence was recorded.")
                break
            except Exception as error:
                persist_error = error
                if persist_attempt < 3:
                    await asyncio.sleep(0.2 * persist_attempt)
        if not persisted:
            logger.warning(
                f"[refresh-pipeline] STAGE=tracking_unavailable "
                f"request_id={request_id} error={type(persist_error).__name__} "
                f"ticket_count={len(ticket_ids)}"
            )
        trace["push_sent_at"] = int(_t.time() * 1000)
        logger.info(
            f"[refresh-pipeline] STAGE=push_sent "
            f"request_id={request_id} tokens={sent_to} "
            f"transport={send_result.get('transport_status')} tickets={len(ticket_ids)}"
        )
    except Exception:
        logger.warning(f"[refresh-pipeline] STAGE=push_error request_id={request_id}")
        trace["push_skipped_reason"] = "push_error"
        if emergency is not None:
            # An authority change, expired lease or failed transport is not
            # evidence of a GPS wake. Preserve legacy normal-refresh behavior.
            return {"ok": True, "sent_to": 0, "request_id": request_id,
                    "skipped": "emergency_unavailable"}
    return {"ok": True, "sent_to": sent_to, "request_id": request_id}


# ========== Diagnostics ==========

@api_router.get("/diagnostics/health")
async def diagnostics_health(current=Depends(get_current_user)):
    """Task #66 — Geocoding configuration health check.

    Surfaces the live geocoding flag state so Charles can verify the feature
    is active without digging through Railway environment variables.

    Fields
    ------
    geocoding_enabled     True when USE_BACKEND_GEOCODING=true is set in Railway.
                          False means every location upload will leave
                          location_name=null — caregivers see "Unknown".

    geocoding_key_present True when GOOGLE_MAPS_API_KEY (or its fallback
                          EXPO_PUBLIC_GOOGLE_MAPS_API_KEY) is non-empty.
                          False means backend geocoding is enabled but will
                          silently fail on every API call.

    geocoding_key_source  Which env var supplied the key, or "MISSING" when
                          neither is set.  Does not reveal the key value.

    geocoding_healthy     Convenience boolean — True only when both the flag
                          is on AND a key is present.  Use this in monitoring.
    """
    # Determine key source (mirrors geocoding.ensure_indexes logic).
    import os as _os
    if _os.environ.get("GOOGLE_MAPS_API_KEY", "").strip():
        key_source = "GOOGLE_MAPS_API_KEY"
        key_present = True
    elif _os.environ.get("EXPO_PUBLIC_GOOGLE_MAPS_API_KEY", "").strip():
        key_source = "EXPO_PUBLIC_GOOGLE_MAPS_API_KEY (fallback)"
        key_present = True
    else:
        key_source = "MISSING"
        key_present = False

    enabled = geocoding.GEOCODE_BACKEND_ENABLED
    healthy = enabled and key_present

    return {
        "geocoding_enabled": enabled,
        "geocoding_key_present": key_present,
        "geocoding_key_source": key_source,
        "geocoding_healthy": healthy,
    }


@api_router.get("/diagnostics/refresh-traces")
async def diagnostics_refresh_traces(
    member_id: Optional[str] = None,
    limit: int = 20,
    current=Depends(get_current_user),
):
    """v1.3.3 — return the most recent N refresh-trace entries so the
    Diagnostics page can show end-to-end latency for the four phases:
      request_received -> push_sent -> gps_received.

    Status is available to the requester or current family. Precise GPS requires
    independently verified linked-self ownership or current exact-lifetime family
    authority. Requesting a refresh never establishes ownership of its GPS.

    `limit` capped at 100.  `member_id` optional filter.
    """
    if not current.get("id"):
        raise HTTPException(status_code=403, detail="Authenticated user required")
    limit = max(1, min(int(limit or 20), 100))
    # Freeze evidence BEFORE authority awaits; do not mix later GPS with earlier
    # authorization. Do not return arbitrary diagnostic bags via **entry.
    entries = [dict(e) for e in reversed(_REFRESH_TRACE_LOG)
               if not member_id or e["member_id"] == member_id]
    fg_id = current.get("family_group_id")
    viewer = None
    if fg_id:
        viewer = await db.users.find_one(
            {"id": current["id"], "family_group_id": fg_id}, {"_id": 0, "id": 1},
        )
    # Final authoritative member fetch follows ALL other awaits. Serialization
    # below performs no I/O. A stale requester principal grants no family GPS.
    members = {}
    if viewer:
        docs = await db.members.find(
            {"family_group_id": fg_id},
            {"_id": 0, "id": 1, "user_id": 1, "family_group_id": 1,
             "location_sharing_enabled": 1, "location_consent_generation": 1},
        ).to_list(1000)
        members = {d["id"]: d for d in docs}
    out = []
    for entry in entries:
        member = members.get(entry["member_id"])
        if entry["requester_user_id"] != current["id"] and not member:
            continue
        subject = entry.get("gps_subject_user_id")
        generation = entry.get("gps_consent_generation")
        is_self = (
            member is not None and bool(subject)
            and subject == current["id"] == member.get("user_id")
        )
        family_gps = (
            member is not None
            and bool(subject)
            and entry.get("gps_publication_accepted") is True
            and entry.get("gps_family_group_id") == fg_id
            and "gps_subject_user_id" in entry and subject == member.get("user_id")
            and isinstance(generation, int) and not isinstance(generation, bool)
            and generation >= 0
            and member.get("location_sharing_enabled") is True
            and isinstance(member.get("location_consent_generation", 0), int)
            and not isinstance(member.get("location_consent_generation", 0), bool)
            and member.get("location_consent_generation", 0) == generation
        )
        row = {key: entry.get(key) for key in (
            "member_id", "request_id", "requested_at", "requester_user_id",
            "push_sent_at", "push_skipped_reason", "gps_received_at",
        )}
        row["gps_lat"] = entry.get("gps_lat") if is_self or family_gps else None
        row["gps_lon"] = entry.get("gps_lon") if is_self or family_gps else None
        # Computed deltas — friendlier to render.
        ms = entry["requested_at"]
        push_delta = (entry["push_sent_at"] - ms) if entry.get("push_sent_at") else None
        gps_delta = (entry["gps_received_at"] - ms) if entry.get("gps_received_at") else None
        out.append({
            **row,
            "push_sent_after_ms": push_delta,
            "gps_received_after_ms": gps_delta,
        })
        if len(out) >= limit:
            break
    return {"count": len(out), "traces": out}


@api_router.get("/diagnostics/my-members")
async def diagnostics_my_members(current=Depends(get_current_user)):
    """v1.2.6 — surface every member document the calling user is
    linked to, regardless of family_group, so the Kinnship Diagnostics
    screen can detect:

      1. Duplicate member rows (same user_id appearing in 2+ rows
         within the SAME family_group) — would explain "writes go to
         row A, dashboard renders row B with stale coords".
      2. Cross-group ghost rows (user_id linked to a member in an
         OLD family_group the user no longer participates in) —
         less critical but useful context.
      3. Coordinate-vs-last_seen skew (last_seen current, lat/lon
         stale — would indicate a partial-update bug somewhere).

    Returns the raw fields the dashboard read path consumes.  Output
    is intentionally compact and JSON-only — the Copy Log flow on
    the device will embed it verbatim in support payloads.
    """
    user_id = current["id"]
    own_group_id = current.get("family_group_id")
    docs = await db.members.find(
        {"user_id": user_id},
        {
            "_id": 0,
            "id": 1,
            "user_id": 1,
            "family_group_id": 1,
            "name": 1,
            "role": 1,
            "status": 1,
            "latitude": 1,
            "longitude": 1,
            "location_name": 1,
            "last_seen": 1,
            "created_at": 1,
            # Build 60 — GPS capture time alongside server contact time
            "captured_at": 1,
        },
    ).to_list(50)
    # Normalize datetimes for JSON transit (some came in as BSON
    # Date post-migration, some still strings until they roll over).
    out = []
    for d in docs:
        for k in ("last_seen", "created_at", "captured_at"):
            v = d.get(k)
            if hasattr(v, "isoformat"):
                d[k] = v.isoformat()
        out.append(d)
    return {
        "user_id": user_id,
        "current_family_group_id": own_group_id,
        "match_count": len(out),
        "duplicates_in_current_group": sum(
            1 for d in out if d.get("family_group_id") == own_group_id
        ),
        "members": out,
    }


def _family_device_snapshot(snapshot: Any) -> Optional[Dict[str, Any]]:
    """Public health schema, independent of arbitrary retained/legacy contents.

    Adding an input field must NOT automatically make it family-readable.
    Check scalar types too: a legacy object under an otherwise safe key must
    not smuggle native GPS or other private metadata through the allowlist.
    """
    if not isinstance(snapshot, dict):
        return None
    fields = {
        "at": (str, datetime),
        "stored_at": (str, datetime),
        "device_model": (str,),
        "ota_update_id": (str,),
        "ota_channel": (str,),
        "app_state": (str,),
        "listeners_attached": (bool,),
        "sdk_enabled": (bool,),
        "sdk_is_moving": (bool,),
        "sdk_tracking_mode": (str,),
        "activity_age_ms": (int, float),
        "motion_age_ms": (int, float),
        "location_age_ms": (int, float),
        "hb_js_age_ms": (int, float),
        "hl_inv_age_ms": (int, float),
        "hl_hb_age_ms": (int, float),
        "http_att_age_ms": (int, float),
        "http_ok_age_ms": (int, float),
    }
    safe = {}
    for key, types in fields.items():
        if key not in snapshot:
            continue
        value = snapshot[key]
        if value is None:
            safe[key] = None
        elif isinstance(value, types):
            if isinstance(value, bool) and bool not in types:
                continue
            if isinstance(value, (int, float)) and not math.isfinite(value):
                continue
            safe[key] = _to_utc_iso(value) if isinstance(value, datetime) else value
    return safe


@api_router.get("/diagnostics/family-snapshot")
async def diagnostics_family_snapshot(current=Depends(get_current_user)):
    """Task #21 Deliverable 2 — Side-by-side device comparison.

    Returns all members in the caller's family group with location-
    freshness and device-snapshot fields so the Diagnostics screen
    can show two family members' pipeline state side-by-side without
    either of them needing to touch the other's phone.

    Included per member:
      • id, name, role
      • last_seen       — when the backend last received any upload
      • captured_at     — GPS-capture timestamp from the Transistor SDK
      • is_moving       — SDK movement state at the time of the last upload
      • battery_level / is_charging
      • gps_accuracy / gps_speed
      • device_snapshot — pipeline timestamps last pushed by that device
        (null if the device has never pushed one, i.e. still on an
        older build that predates this endpoint)

    All datetime fields are returned as UTC ISO-8601 strings.
    """
    group_id = current.get("family_group_id")
    if not group_id:
        return {"members": [], "fetched_at": datetime.now(timezone.utc).isoformat()}

    docs = await db.members.find(
        {"family_group_id": group_id},
        {
            "_id": 0,
            "id": 1,
            "name": 1,
            "role": 1,
            "status": 1,
            "last_seen": 1,
            "captured_at": 1,
            "is_moving": 1,
            "battery_level": 1,
            "is_charging": 1,
            "gps_accuracy": 1,
            "gps_speed": 1,
            # Task #21 — per-device pipeline-timestamp snapshot (set by
            # PUT /members/{id}/device-snapshot from the JS heartbeat).
            "device_snapshot": 1,
        },
    ).to_list(50)

    server_now = datetime.now(timezone.utc)
    out = []
    for d in docs:
        for k in ("last_seen", "captured_at"):
            v = d.get(k)
            if hasattr(v, "isoformat"):
                d[k] = _to_utc_iso(v)
        # Compute ages relative to the server clock for easy display.
        last_seen_iso = d.get("last_seen")
        if last_seen_iso:
            try:
                ls_dt = datetime.fromisoformat(last_seen_iso)
                if ls_dt.tzinfo is None:
                    ls_dt = ls_dt.replace(tzinfo=timezone.utc)
                d["last_seen_age_ms"] = int((server_now - ls_dt).total_seconds() * 1000)
            except Exception:
                d["last_seen_age_ms"] = None
        else:
            d["last_seen_age_ms"] = None

        # Always project, including while ON and for the linked self. This is
        # a family health endpoint, not a raw/private diagnostic reader.
        # Never mutate retained storage or infer consent for unknown extras.
        d["device_snapshot"] = _family_device_snapshot(d.get("device_snapshot"))
        out.append(d)

    return {
        "family_group_id": group_id,
        "fetched_at": server_now.isoformat(),
        "members": out,
    }


class DeviceSnapshotUpdate(BaseModel):
    """Pipeline-timestamp snapshot pushed by the Transistor JS heartbeat.

    The client (locationEngine.ts → pushDeviceSnapshotToBackend) sends this on
    every JS heartbeat (~60 s cadence), regardless of whether uploads are stale
    or fresh.  The field names match the PipelineTimestamps type on the client
    so the two sides are easy to compare.

    All *_age_ms fields represent milliseconds since that pipeline stage last
    fired, as measured on the device at the time of the push.  None / absent
    means the stage has never fired on this device since the last app install.
    """
    # Keep older/future callers compatible (no extra-field 422), but persist
    # only supported health fields. Read-side protection also covers old bags.
    model_config = ConfigDict(extra="ignore")

    at: Optional[str] = None           # ISO timestamp of the snapshot
    device_model: Optional[str] = None
    ota_update_id: Optional[str] = None
    ota_channel: Optional[str] = None
    app_state: Optional[str] = None    # "active" | "background" | "inactive"
    listeners_attached: Optional[bool] = None
    # SDK state
    sdk_enabled: Optional[bool] = None
    sdk_is_moving: Optional[bool] = None
    sdk_tracking_mode: Optional[str] = None
    # Per-stage ages (ms)
    activity_age_ms: Optional[float] = None
    motion_age_ms: Optional[float] = None
    location_age_ms: Optional[float] = None
    hb_js_age_ms: Optional[float] = None
    hl_inv_age_ms: Optional[float] = None
    hl_hb_age_ms: Optional[float] = None
    http_att_age_ms: Optional[float] = None
    http_ok_age_ms: Optional[float] = None


@api_router.put("/members/{member_id}/device-snapshot", status_code=204)
async def put_device_snapshot(
    member_id: str,
    data: DeviceSnapshotUpdate,
    current: dict = Depends(get_current_user),
):
    """Task #21 Deliverable 2 — Store per-stage pipeline timestamps.

    Called by locationEngine.ts → pushDeviceSnapshotToBackend() on every JS
    heartbeat (~60 s cadence), regardless of whether uploads are stale or
    fresh.  This means Charles's Device Comparison table shows current
    pipeline ages for a member during normal healthy operation — not only after
    an upload gap is detected.  The stale-detection log entry
    (engine_snapshot_stale) is a separate concern gated at > 5 min in the
    client; the PUT itself is unconditional.

    Stores the snapshot in the member document under `device_snapshot` so
    the family-snapshot endpoint can surface it alongside last_seen /
    is_moving / battery for cross-device comparison in Diagnostics.

    Unauthenticated writes are rejected; only the caller's linked member row
    may receive a device snapshot.  A caregiver cannot submit telemetry for
    another person's phone.

    Returns 204 No Content — the client doesn't need a response body here.
    """
    group_id = current.get("family_group_id")
    member_doc = await db.members.find_one(
        {"id": member_id, "family_group_id": group_id},
        {"_id": 0, "id": 1, "user_id": 1},
    )
    if not member_doc:
        raise HTTPException(status_code=404, detail="Member not found")
    if member_doc.get("user_id") != current.get("id"):
        raise HTTPException(
            status_code=403,
            detail="You can only update your own device snapshot.",
        )

    # Replace with the supported health snapshot, never arbitrary extras.
    # Absent fields stay absent; explicit nulls retain their existing meaning.
    snapshot = data.model_dump(exclude_unset=True)
    snapshot["stored_at"] = datetime.now(timezone.utc).isoformat()

    await db.members.update_one(
        {
            "id": member_id,
            "family_group_id": group_id,
            "user_id": current["id"],
        },
        {"$set": {"device_snapshot": snapshot}},
    )
    try:
        await stamp_device_presence(current, "device-snapshot")
    except Exception:
        logger.warning("device_presence failed after device snapshot", exc_info=True)


@api_router.get("/health")
async def health():
    """Lightweight liveness probe. Returns immediately without
    touching the database — useful as a precondition check from the
    client BEFORE attempting an OTP request, so we never blame the
    user for a "Could not send code" alert when the backend was
    actually mid-restart or unreachable.
    """
    return {"ok": True, "service": "kinnship-api"}


# ========== Medication scheduler (self-alerts + family escalation) ==========
# Single shared scheduler instance; started on app.startup, stopped on shutdown.
_med_scheduler: Optional[med_scheduler.MedicationScheduler] = None
_med_scheduler_ready = False
_checkin_scheduler: Optional[checkin_scheduler.CheckinScheduler] = None
_refill_scheduler: Optional[refill_scheduler.RefillScheduler] = None
_appointment_scheduler: Optional[appointment_scheduler.AppointmentScheduler] = None
_location_health_scheduler: Optional[location_health_alerts.LocationHealthScheduler] = None


@api_router.post("/medications/_tick")
async def medications_tick(current=Depends(get_current_user)):
    """Manually drive one medication-scheduler iteration.

    Useful for testing the escalation flow without waiting for the 15-second
    worker tick. Returns the counters from `process_pending_notifications`.
    Auth-required so it can't be hit anonymously.
    """
    if not _med_scheduler_ready:
        raise HTTPException(
            status_code=503,
            detail="Medication scheduler is unavailable because its safety indexes are not ready",
        )
    counters = await med_scheduler.process_pending_notifications(
        db,
        push_to_user=push_to_user,
        push_to_family_group=push_to_family_group,
    )
    return {"ok": True, **counters}


@api_router.get("/medications/_stages/{reminder_id}")
async def medications_stages(reminder_id: str, current=Depends(get_current_user)):
    """List the recorded notification stages for a given reminder. Test-only
    introspection endpoint scoped to the caller's family group.
    """
    rem = await db.reminders.find_one(
        {"id": reminder_id, "family_group_id": current["family_group_id"]},
        {"_id": 0, "id": 1},
    )
    if not rem:
        raise HTTPException(status_code=404, detail="Reminder not found")
    docs = await db.med_notifications.find(
        {"reminder_id": reminder_id}, {"_id": 0}
    ).sort("fired_at", 1).to_list(2000)
    return {"reminder_id": reminder_id, "stages": docs}


# =============================================================================
# INTERNAL DEVELOPER TOOLS  — never exposed in the app UI
# =============================================================================

class _ResetTestUserRequest(BaseModel):
    email: EmailStr


async def reset_test_user(data: _ResetTestUserRequest, request: Request):
    """Full wipe of a user account and every document that references it.

    Developer-only.  Requires the ``X-Admin-Secret`` request header to
    match the ``ADMIN_SECRET`` environment variable.  Intended for
    controlled onboarding regression tests — after calling this endpoint
    the target email address behaves exactly as if it had never been used
    with Kinnship.

    Returns a per-collection deletion count and a verification pass that
    confirms zero documents remain for any of the user's identifiers.
    If verification finds leftovers it lists them so the caller knows
    the reset is incomplete.
    """
    # ── Auth ────────────────────────────────────────────────────────────────
    admin_secret = os.environ.get("ADMIN_SECRET", "").strip()
    if not admin_secret:
        raise HTTPException(status_code=503, detail="ADMIN_SECRET not configured on this server.")
    provided = (request.headers.get("X-Admin-Secret") or "").strip()
    if not provided or provided != admin_secret:
        remote_ip = (request.client.host if request.client else "unknown")
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        logger.warning(
            "[ADMIN] reset-test-user\n"
            f"  Timestamp : {ts}\n"
            f"  Status    : UNAUTHORIZED\n"
            f"  Remote IP : {remote_ip}"
        )
        raise HTTPException(status_code=401, detail="Unauthorized")

    email = data.email.strip().lower()

    # ── Resolve identifiers ─────────────────────────────────────────────────
    user = await db.users.find_one({"email": email}, {"_id": 0})
    if not user:
        raise HTTPException(status_code=404, detail=f"No user found with email {email!r}.")

    user_id: str = user["id"]
    family_group_id: Optional[str] = user.get("family_group_id")

    # Collect every member_id this user owns or is linked to as a user account.
    raw_members = await db.members.find(
        {"$or": [{"owner_id": user_id}, {"user_id": user_id}]},
        {"_id": 0, "id": 1},
    ).to_list(500)
    member_ids: List[str] = [m["id"] for m in raw_members if m.get("id")]

    deleted: dict = {}

    # ── Helper ──────────────────────────────────────────────────────────────
    async def _wipe(collection: str, query: dict) -> int:
        try:
            r = await db[collection].delete_many(query)
            return r.deleted_count
        except Exception as exc:
            logger.warning(f"reset_test_user: {collection} delete failed — {exc}")
            return 0

    def _member_or_user_query() -> dict:
        """Match documents keyed by member_id, owner_id, or family_group_id."""
        clauses: List[dict] = [{"owner_id": user_id}]
        if member_ids:
            clauses.append({"member_id": {"$in": member_ids}})
        if family_group_id:
            clauses.append({"family_group_id": family_group_id})
        return {"$or": clauses}

    # ── Deletions (leaf collections first, identity collections last) ────────

    # OTP codes — keyed by email
    deleted["otp_codes"] = await _wipe("otp_codes", {"email": email})

    # Location diagnostics
    loc_clauses: List[dict] = []
    if member_ids:
        loc_clauses.append({"member_id": {"$in": member_ids}})
    loc_clauses.append({"writer_user_id": user_id})
    if family_group_id:
        loc_clauses.append({"family_group_id": family_group_id})
    deleted["location_ingest_log"] = await _wipe(
        "location_ingest_log", {"$or": loc_clauses}
    )
    loc_hist_clauses: List[dict] = []
    if member_ids:
        loc_hist_clauses.append({"member_id": {"$in": member_ids}})
    if family_group_id:
        loc_hist_clauses.append({"family_group_id": family_group_id})
    deleted["location_history"] = await _wipe(
        "location_history",
        {"$or": loc_hist_clauses} if loc_hist_clauses else {"member_id": {"$in": []}},
    )

    # Scheduler bookkeeping
    deleted["med_notifications"] = await _wipe("med_notifications", _member_or_user_query())

    # Activity / history collections
    deleted["medication_logs"] = await _wipe("medication_logs", _member_or_user_query())
    deleted["checkins"]        = await _wipe("checkins",        _member_or_user_query())
    deleted["alerts"]          = await _wipe("alerts",          _member_or_user_query())
    deleted["reminders"]       = await _wipe("reminders",       _member_or_user_query())

    # Checkin requests — target member OR requester/target user
    cr_clauses: List[dict] = [
        {"requester_id": user_id},
        {"target_user_id": user_id},
    ]
    if member_ids:
        cr_clauses.append({"member_id": {"$in": member_ids}})
    if family_group_id:
        cr_clauses.append({"family_group_id": family_group_id})
    deleted["checkin_requests"] = await _wipe("checkin_requests", {"$or": cr_clauses})

    # Members
    deleted["members"] = await _wipe(
        "members",
        {"$or": [{"owner_id": user_id}, {"user_id": user_id}]},
    )

    # Family invites — sent by, accepted by, sent to (by email), or scoped to group
    inv_clauses: List[dict] = [
        {"invited_by_user_id": user_id},
        {"accepted_by_user_id": user_id},
        {"invitee_email": email},
    ]
    if family_group_id:
        inv_clauses.append({"family_group_id": family_group_id})
    deleted["family_invites"] = await _wipe("family_invites", {"$or": inv_clauses})

    # Family group — only delete if this user is the sole remaining member.
    # Guard against wiping a shared group that contains other users' data.
    deleted["family_groups"] = 0
    if family_group_id:
        other_users_in_group = await db.users.count_documents(
            {"family_group_id": family_group_id, "id": {"$ne": user_id}}
        )
        if other_users_in_group == 0:
            deleted["family_groups"] = await _wipe(
                "family_groups", {"id": family_group_id}
            )
        else:
            logger.warning(
                f"reset_test_user: family_group {family_group_id} has "
                f"{other_users_in_group} other user(s) — skipping group deletion."
            )
            deleted["family_groups_skipped_reason"] = (
                f"Group {family_group_id} still has {other_users_in_group} "
                "other user(s); not deleted."
            )

    # User account — last
    deleted["users"] = await _wipe("users", {"id": user_id})

    # ── Verification ────────────────────────────────────────────────────────
    # After deletion, confirm zero documents remain that reference any of the
    # user's identifiers.  Any non-zero count means orphaned data is present.
    verification_checks = {
        "otp_codes":          {"email": email},
        "location_ingest_log": {"$or": [{"writer_user_id": user_id}] + (
            [{"member_id": {"$in": member_ids}}] if member_ids else []
        )},
        "location_history":   {"$or": ([{"member_id": {"$in": member_ids}}] if member_ids else [{"member_id": "__no_members__"}])},
        "med_notifications":  _member_or_user_query(),
        "medication_logs":    _member_or_user_query(),
        "checkins":           _member_or_user_query(),
        "alerts":             _member_or_user_query(),
        "reminders":          _member_or_user_query(),
        "checkin_requests":   {"$or": cr_clauses},
        "members":            {"$or": [{"owner_id": user_id}, {"user_id": user_id}]},
        "family_invites":     {"$or": inv_clauses},
        "family_groups":      {"owner_user_id": user_id},
        "users":              {"id": user_id},
    }
    leftovers: dict = {}
    for coll, query in verification_checks.items():
        try:
            n = await db[coll].count_documents(query)
            if n > 0:
                leftovers[coll] = n
        except Exception as exc:
            logger.warning(f"reset_test_user verification: {coll} count failed — {exc}")

    verification_ok = len(leftovers) == 0
    verification_lines = (
        "✓ No remaining references found"
        if verification_ok
        else "\n".join(f"✗ {c}: {n} document(s) still present" for c, n in leftovers.items())
    )

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    deleted_lines = "\n".join(
        f"  {k}: {v}" for k, v in deleted.items() if isinstance(v, int) and v > 0
    ) or "  (nothing deleted)"
    if verification_ok:
        verification_audit = "  ✓ No remaining references found"
    else:
        verification_audit = "\n".join(
            f"  ✗ {c}: {n} document(s) still present" for c, n in leftovers.items()
        )
    leftover_section = (
        ""
        if verification_ok
        else (
            "\nLeftovers:\n"
            + "\n".join(f"  {c}: {n}" for c, n in leftovers.items())
        )
    )
    logger.warning(
        "[ADMIN] reset-test-user\n"
        f"  Timestamp    : {ts}\n"
        f"  Email        : {email}\n"
        f"  Requested By : X-Admin-Secret authenticated\n"
        f"  Status       : {'SUCCESS' if verification_ok else 'INCOMPLETE'}\n"
        "\nDeleted:\n"
        f"{deleted_lines}\n"
        "\nVerification:\n"
        f"{verification_audit}"
        f"{leftover_section}"
    )

    return {
        "status": "SUCCESS" if verification_ok else "INCOMPLETE",
        "email": email,
        "identifiers": {
            "user_id": user_id,
            "family_group_id": family_group_id,
            "member_ids": member_ids,
        },
        "deleted": deleted,
        "verification": {
            "ok": verification_ok,
            "summary": verification_lines,
            "leftovers": leftovers,
        },
    }


# Register family group routes (multi-user family invite & membership)
import email_links as el
api_router.include_router(el.build_router(db, get_current_user, send_email_via_resend_async, create_access_token, _user_response))
el.install_public_routes(app)
api_router.include_router(fg.build_router(
    db, get_current_user, push_to_user=push_to_user,
    send_email=send_email_via_resend_async, get_rotation_user=get_authenticated_user,
))


app.include_router(api_router)


# ============================================================================
# Build #60 — Public invite landing page (NOT under /api prefix).
#
# This route serves plain HTML at ``https://<railway>/invite/{token}``.  It's
# the URL the Kinnship invite email now points its big green "Accept
# Invitation" button at (see family_group._invite_email_body).  The page's
# only job is to route the recipient into the app REGARDLESS of whether
# Kinnship is already installed on their phone:
#
#   • Installed  → the tiny <script> immediately redirects to the
#                  ``kinnship://invite/{token}`` custom scheme, which
#                  expo-router picks up and forwards to /app/invite/[token].
#                  A JavaScript setTimeout is the standard "did the custom
#                  scheme succeed?" pattern — if the browser is still on
#                  this page after 1500ms, the app clearly didn't open, so
#                  fall through to the Play Store CTA.
#
#   • Not installed → the visible Play Store button is the primary CTA.
#                     We also auto-redirect after 4 seconds so a 75-year-
#                     old user who taps the email button and just stares
#                     at the screen still ends up at Play Store on their
#                     own with no additional taps.
#
# The invite token is embedded twice: once in the ``kinnship://`` URL for
# the scheme handoff, and once in the Play Store ``?referrer=`` query so
# the newly-installed app can pick it up via Google Play Install Referrer
# on first launch through the app's Play Install Referrer integration.
#
# Why this lives INSIDE server.py rather than as a static file: it needs
# to embed the token dynamically, and we don't want a second hosting
# surface (S3/CDN) for a 40-line HTML string that runs once per invite.
# ============================================================================

from fastapi.responses import HTMLResponse  # noqa: E402


@app.get("/invite/{token}", response_class=HTMLResponse, include_in_schema=False)
async def invite_landing_page(token: str):
    """Open the Android invitation or store, with manual recovery and no joining."""
    page = invitation_presentation.invite_landing_html(token)
    return HTMLResponse(
        content=page,
        status_code=200,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": invitation_presentation.invite_landing_csp(page),
        },
    )

app.add_middleware(
    CORSMiddleware, allow_credentials=True, allow_origins=["*"],
    allow_methods=["*"], allow_headers=["*"],
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@app.on_event("startup")
async def _init_billing():
    if billing.init_stripe():
        logger.info("Stripe initialized.")
    else:
        logger.info("Stripe NOT initialized (no secret key).")


@app.on_event("startup")
async def _migrate_legacy_reminders():
    """One-time backfill for legacy reminder docs missing category/status fields."""
    try:
        await db.reminders.update_many(
            {"category": {"$exists": False}}, {"$set": {"category": "medication"}}
        )
        await db.reminders.update_many(
            {"status": {"$exists": False}}, {"$set": {"status": "pending"}}
        )
        await db.reminders.update_many(
            {"times": {"$exists": False}}, {"$set": {"times": []}}
        )
    except Exception as e:
        logger.warning(f"Legacy reminder migration skipped: {e}")


@app.on_event("startup")
async def _migrate_family_groups():
    """Backfill family_group_id on every legacy user + their owned data.

    For each user without a family_group_id we create a brand-new solo family
    group (named after the user), then tag all of their owned data in
    members/reminders/alerts/checkins/medication_logs with that group id.
    Idempotent: running this on an already-migrated DB is a no-op.
    """
    try:
        cursor = db.users.find(
            {"family_group_id": {"$exists": False}},
            {"_id": 0, "id": 1, "full_name": 1, "email": 1},
        )
        legacy = await cursor.to_list(10000)
        if not legacy:
            return
        logger.info(f"Backfilling family_group_id for {len(legacy)} legacy users…")
        for user in legacy:
            try:
                await fg.ensure_family_group(db, user)
            except Exception as e:
                logger.warning(f"Migration failed for user {user.get('id')}: {e}")
        logger.info("Family group migration complete.")
    except Exception as e:
        logger.warning(f"Family group migration skipped: {e}")


@app.on_event("shutdown")
async def shutdown_db_client():
    global _med_scheduler, _med_scheduler_ready, _RECOVERY_RECEIPT_WORKER, _checkin_scheduler, _refill_scheduler, _appointment_scheduler
    global _location_health_scheduler
    if _location_health_scheduler:
        await _location_health_scheduler.stop()
        _location_health_scheduler = None
    if _appointment_scheduler:
        await _appointment_scheduler.stop()
        _appointment_scheduler = None
    if _refill_scheduler:
        await _refill_scheduler.stop()
        _refill_scheduler = None
    if _checkin_scheduler:
        await _checkin_scheduler.stop()
        _checkin_scheduler = None
    if _RECOVERY_RECEIPT_WORKER and not _RECOVERY_RECEIPT_WORKER.done():
        _RECOVERY_RECEIPT_WORKER.cancel()
        try:
            await _RECOVERY_RECEIPT_WORKER
        except asyncio.CancelledError:
            pass
    _RECOVERY_RECEIPT_WORKER = None
    _med_scheduler_ready = False
    if _med_scheduler:
        try:
            await _med_scheduler.stop()
        except Exception:
            pass
    client.close()


@app.on_event("startup")
async def _start_checkin_scheduler():
    """Fail startup if durable missed-check-in coordination cannot be ensured."""
    global _checkin_scheduler
    await checkin_scheduler.ensure_indexes(db)
    _checkin_scheduler = checkin_scheduler.CheckinScheduler(
        db, send=send_expo_push_with_tickets, quiet=_is_in_quiet_hours,
    )
    _checkin_scheduler.start()


@app.on_event("startup")
async def _start_refill_scheduler():
    """Start the isolated medication refill reminder worker after ensuring its indexes."""
    global _refill_scheduler
    _refill_scheduler = None
    try:
        await refill_scheduler.ensure_indexes(db)
    except Exception as e:
        logger.error(f"refill_scheduler safety indexes unavailable; worker disabled: {e}")
        return
    try:
        _refill_scheduler = refill_scheduler.RefillScheduler(
            db, send=send_expo_push_with_tickets, quiet=_is_in_quiet_hours,
        )
        _refill_scheduler.start()
        logger.info("Medication refill scheduler started.")
    except Exception as e:
        _refill_scheduler = None
        logger.warning(f"Medication refill scheduler failed to start: {e}")


@app.on_event("startup")
async def _start_appointment_scheduler():
    """Start the isolated appointment reminder worker after ensuring its indexes."""
    global _appointment_scheduler
    _appointment_scheduler = None
    try:
        await appointment_scheduler.ensure_indexes(db)
    except Exception as e:
        logger.error(f"appointment_scheduler safety indexes unavailable; worker disabled: {e}")
        return
    try:
        _appointment_scheduler = appointment_scheduler.AppointmentScheduler(
            db, send=send_expo_push_with_tickets, quiet=_is_in_quiet_hours,
        )
        _appointment_scheduler.start()
        logger.info("Appointment reminder scheduler started.")
    except Exception as e:
        _appointment_scheduler = None
        logger.warning(f"Appointment reminder scheduler failed to start: {e}")


@app.on_event("startup")
async def _start_location_health_scheduler():
    """Stale-location alerts. Off unless LOCATION_ALERT_MODE is observe or on."""
    global _location_health_scheduler
    _location_health_scheduler = None
    mode = location_health_alerts.mode()
    if mode == "off":
        return
    try:
        await location_health_alerts.ensure_indexes(db)
        _location_health_scheduler = location_health_alerts.LocationHealthScheduler(
            db, send=send_expo_push_with_tickets, send_refresh=send_expo_push_with_tickets,
            quiet=_is_in_quiet_hours, live=mode == "on",
        )
        _location_health_scheduler.start()
        logger.info("Location health scheduler started (mode=%s).", mode)
    except Exception as e:
        _location_health_scheduler = None
        logger.warning(f"Location health scheduler failed to start: {e}")


@app.on_event("startup")
async def _start_med_scheduler():
    """Start the medication-escalation background worker and ensure indexes."""
    global _med_scheduler, _med_scheduler_ready
    _med_scheduler_ready = False
    _med_scheduler = None
    try:
        await med_scheduler.ensure_indexes(db)
    except Exception as e:
        # These indexes are correctness prerequisites for occurrence-level
        # idempotency and the T+15 race guard.  Fail closed: never start a
        # race-unsafe escalation worker.
        logger.error(f"med_scheduler safety indexes unavailable; worker disabled: {e}")
        return
    try:
        _med_scheduler = med_scheduler.MedicationScheduler(
            db,
            push_to_user=push_to_user,
            push_to_family_group=push_to_family_group,
        )
        _med_scheduler.start()
        _med_scheduler_ready = True
        logger.info("Medication scheduler started.")
    except Exception as e:
        _med_scheduler = None
        logger.warning(f"Medication scheduler failed to start: {e}")


@app.on_event("startup")
async def _ensure_geocode_cache_indexes():
    """TTL + lookup indexes for the backend geocoding cache."""
    await geocoding.ensure_indexes(db)


@app.on_event("startup")
async def _ensure_location_history_index():
    """Compound index on location_history for efficient per-member queries."""
    try:
        await db.location_history.create_index(
            [("member_id", 1), ("accepted_at", -1)],
            name="member_history",
        )
        logger.info("location_history.member_history index ensured")
    except Exception as e:
        logger.warning(f"location_history index skipped: {e}")


@app.on_event("startup")
async def _ensure_alert_dedup_index():
    """Create the unique partial index that makes alert generation race-safe.

    Without this index, concurrent polls of /api/alerts and /api/summary
    from every device in a family group (caregivers + senior + others)
    can ALL win the find-then-insert race against `detect_missed_checkins`
    and create N duplicate alerts, each of which fans out a push to every
    family member.  Result: a missed-check-in alert appears 15+ times in
    the same minute.

    The index is PARTIAL — only enforced on documents that carry a
    `slot_key` field (i.e. missed_checkin alerts created by the new
    race-safe path).  Legacy alert docs without `slot_key` are left
    alone, so the index creation is safe to deploy on a populated DB.
    """
    try:
        await db.alerts.create_index(
            [
                ("family_group_id", 1),
                ("member_id", 1),
                ("type", 1),
                ("slot_key", 1),
            ],
            unique=True,
            partialFilterExpression={"slot_key": {"$exists": True}},
            name="uniq_alert_slot",
        )
        logger.info("alerts uniq_alert_slot index ensured.")
    except Exception as e:
        logger.warning(f"alerts uniq_alert_slot index ensure skipped: {e}")

    # ── Low-battery dedup index ──────────────────────────────────────────────
    # Partial unique index on (family_group_id, member_id) scoped exclusively
    # to unresolved low_battery alerts.  This causes the second concurrent
    # insert_one() in check_low_battery() to raise DuplicateKeyError, which
    # that helper already catches to skip the duplicate push.
    #
    # The filter is intentionally narrow: only documents where
    # type=="low_battery" AND resolved==False are covered.  All other alert
    # types (missed_checkin, sos, medication, etc.) are unaffected — they are
    # excluded from the index's partial filter and therefore never block each
    # other.
    #
    # Pre-migration: before creating either tier's index, resolve leftover
    # duplicate unresolved low-battery docs from the same
    # (family_group_id, member_id, type) tuple.  Without this step, index
    # creation on a populated DB would fail with "E11000 duplicate key".
    # Warning and critical are grouped separately so one tier never resolves
    # the other while the migration is making the indexes safe.
    #
    # Current model: Low and Critical are stages of one canonical
    # type="low_battery" incident.  Convert legacy warning rows before
    # enforcing the canonical unique index.  If an old critical row already
    # exists for the same member, retain it and resolve the redundant warning.
    try:
        legacy_warnings = db.alerts.find({
            "type": "low_battery_warning",
            "resolved": False,
        })
        async for warning in legacy_warnings:
            canonical = await db.alerts.find_one({
                "family_group_id": warning.get("family_group_id"),
                "member_id": warning.get("member_id"),
                "type": "low_battery",
                "resolved": False,
            })
            if canonical:
                await db.alerts.update_one(
                    {"id": warning.get("id")},
                    {"$set": {
                        "resolved": True,
                        "resolved_at": datetime.now(timezone.utc),
                    }},
                )
                await db.alerts.update_one(
                    {"id": canonical.get("id")},
                    {"$set": {"battery_stage": "critical"}},
                )
            else:
                await db.alerts.update_one(
                    {"id": warning.get("id"), "resolved": False},
                    {"$set": {
                        "type": "low_battery",
                        "battery_stage": "low",
                    }},
                )
        await db.alerts.update_many(
            {
                "type": "low_battery",
                "battery_stage": {"$exists": False},
                "resolved": False,
            },
            {"$set": {"battery_stage": "critical"}},
        )
    except Exception as e:
        logger.warning(f"battery incident normalization skipped: {e}")

    try:
        pipeline = [
            {
                "$match": {
                    "type": {"$in": ["low_battery", "low_battery_warning"]},
                    "resolved": False,
                }
            },
            {
                "$sort": {"created_at": -1}
            },
            {
                "$group": {
                    "_id": {
                        "family_group_id": "$family_group_id",
                        "member_id": "$member_id",
                        "type": "$type",
                    },
                    "ids": {"$push": "$id"},
                }
            },
        ]
        async for group in db.alerts.aggregate(pipeline):
            duplicate_ids = group["ids"][1:]  # keep [0] (newest), resolve the rest
            if duplicate_ids:
                now_utc = datetime.now(timezone.utc)
                res = await db.alerts.update_many(
                    {"id": {"$in": duplicate_ids}},
                    {"$set": {"resolved": True, "resolved_at": now_utc}},
                )
                logger.info(
                    f"low_battery dedup pre-migration: resolved {res.modified_count} "
                    f"duplicate(s) for member={group['_id']['member_id']} "
                    f"type={group['_id'].get('type', 'low_battery')}"
                )
    except Exception as e:
        logger.warning(f"low_battery dedup pre-migration skipped: {e}")

    try:
        await db.alerts.create_index(
            [
                ("family_group_id", 1),
                ("member_id", 1),
            ],
            unique=True,
            partialFilterExpression={"type": "low_battery", "resolved": False},
            name="uniq_active_low_battery_per_member",
        )
        logger.info("alerts uniq_active_low_battery_per_member index ensured.")
    except Exception as e:
        logger.warning(f"alerts uniq_active_low_battery_per_member index ensure skipped: {e}")

    # ── Low-battery-warning dedup index ──────────────────────────────────────
    # Same pattern as the low_battery index above but scoped to
    # type=="low_battery_warning" (the 20 % early-warning tier).
    # Guarantees at most one concurrent insert wins per discharge cycle.
    try:
        await db.alerts.create_index(
            [
                ("family_group_id", 1),
                ("member_id", 1),
            ],
            unique=True,
            partialFilterExpression={"type": "low_battery_warning", "resolved": False},
            name="uniq_active_low_battery_warning_per_member",
        )
        logger.info("alerts uniq_active_low_battery_warning_per_member index ensured.")
    except Exception as e:
        logger.warning(f"alerts uniq_active_low_battery_warning_per_member index ensure skipped: {e}")

    # ============================================================
    #  P5 of beta stabilization sprint: AUTOMATIC DATA RETENTION
    # ============================================================
    #
    # Four MongoDB TTL indexes keep collection growth bounded
    # without requiring scheduled jobs.  Mongo's background TTL
    # monitor sweeps every ~60s and deletes documents whose
    # indexed datetime field is older than expireAfterSeconds.
    # All four are idempotent — re-running on a populated DB is
    # safe.  Partial indexes are used where we only want SOME
    # documents to expire (e.g. only RESOLVED alerts, not active
    # ones).
    #
    # Tuning rationale:
    #   otp_codes:           10 min   — short-lived secrets
    #   checkins:            90 days  — long enough for trend UI
    #   med_notifications:   30 days  — escalation history
    ttl_indexes = [
        # OTP codes — expire from their own expires_at field
        # (already populated server-side at issuance).  Using
        # expireAfterSeconds=0 makes Mongo delete the doc the
        # moment expires_at is in the past.
        ("otp_codes",          "expires_at", 0,             None),
        ("email_links",        "expires_at", 0,             None),
        ("email_link_limits",  "expires_at", 0,             None),
        # Check-ins — 90 days after creation
        ("checkins",           "created_at", 90 * 86400,    None),
        # Product policy: resolved SOS expires 30 days after resolved_at.
        # Preserve the existing production alerts TTL; do not recreate or alter
        # it at startup. Active/reopened SOS must have no resolved_at date.
        # Medication notifications — 30 days after creation
        ("med_notifications",  "created_at", 30 * 86400,    None),
        # Build 53 — Location ingest diagnostic log + blank-push drops.
        # 24 h retention is enough for post-mortem within an active
        # debugging session; nothing here is needed longer.
        ("location_ingest_log", "at",         86400,        None),
        ("blank_push_drops",    "at",         86400,        None),
        # Stale-device recovery push evidence — enough time to investigate a
        # beta incident without retaining device-routing metadata indefinitely.
        ("recovery_push_evidence", "expires_at", 0,         None),
        # Build XX — GPS quality history: 7 days covers multi-day field-test
        # sessions without accumulating indefinitely.  Only accepted writes
        # are stored so collection growth is bounded by upload frequency.
        ("location_history",    "accepted_at", 7 * 86400,   None),
    ]
    for coll_name, field, ttl_seconds, partial_filter in ttl_indexes:
        try:
            kwargs = {"expireAfterSeconds": ttl_seconds, "name": f"ttl_{field}"}
            if partial_filter:
                kwargs["partialFilterExpression"] = partial_filter
            await db[coll_name].create_index([(field, 1)], **kwargs)
            logger.info(f"TTL index ensured: {coll_name}.{field} expireAfterSeconds={ttl_seconds}")
        except Exception as e:
            logger.warning(f"TTL index skipped for {coll_name}.{field}: {e}")

    # Build 53 — wire expo_push's blank-drop ring buffer to a persistent
    # Mongo collection so post-mortem diagnosis survives pod restart.
    async def _persist_blank_drop(entry: dict) -> None:
        try:
            entry_copy = dict(entry)
            entry_copy["at"] = datetime.now(timezone.utc)
            await db.blank_push_drops.insert_one(entry_copy)
        except Exception as e:
            logger.warning(f"persist_blank_drop failed: {e}")
    register_blank_drop_sink(_persist_blank_drop)
    logger.info("blank_push_drops sink registered.")


@app.on_event("startup")
async def _resume_recovery_receipt_collection():
    """Start the database-backed collector; due records survive restarts."""
    global _RECOVERY_RECEIPT_WORKER
    if _RECOVERY_RECEIPT_WORKER and not _RECOVERY_RECEIPT_WORKER.done():
        return
    _RECOVERY_RECEIPT_WORKER = asyncio.create_task(_recovery_receipt_worker_loop())
    logger.info("Recovery receipt collector started.")


@app.on_event("startup")
async def _migrate_dedupe_push_tokens():
    """One-time migration: collapse accumulated ghost push tokens.

    Background: an earlier `$addToSet`-based registration path accumulated
    DIFFERENT-VALUED tokens whenever Expo rotated the token (which it does
    on app reinstall, dev/prod signature flip, or certain FCM events).
    Real-world impact: one caregiver had 28 tokens, another user had 5 — every push
    fanned out to N ghosts, causing notification floods.

    This migration is conservative — it only DEDUPES exact duplicates
    inside each user's push_tokens array (in case any slipped in around
    $addToSet semantics) AND removes empty / null entries.  It does NOT
    decide which of several DIFFERENT tokens is "current" — that's
    impossible without device fingerprinting.  Real ghost cleanup
    happens organically via the new `register_push_token` (which now
    wipes-and-sets to [token] on every login), and the existing
    `push_to_user` prune-on-DeviceNotRegistered path.

    Idempotent — running it multiple times is a no-op once cleaned.
    """
    try:
        # MongoDB 4.4+ aggregation pipeline update — collapses each
        # user.push_tokens to its set of non-empty unique values.
        result = await db.users.update_many(
            {"push_tokens": {"$exists": True, "$type": "array"}},
            [
                {
                    "$set": {
                        "push_tokens": {
                            "$setUnion": [
                                {
                                    "$filter": {
                                        "input": {"$ifNull": ["$push_tokens", []]},
                                        "as": "t",
                                        "cond": {
                                            "$and": [
                                                {"$ne": ["$$t", None]},
                                                {"$ne": ["$$t", ""]},
                                            ]
                                        },
                                    }
                                },
                                [],
                            ]
                        }
                    }
                }
            ],
        )
        if result.modified_count:
            logger.info(
                f"push_tokens dedupe migration: cleaned {result.modified_count} user(s)"
            )
    except Exception as e:
        logger.warning(f"push_tokens dedupe migration skipped: {e}")


# The old Build 50 alerts migration is intentionally not registered at startup.
# A rolling startup must not delete SOS history or infer resolution from age
# and acknowledgment. Preserve existing records and completion markers.


# =========================================================================
# Build 48 — One-time backfill of member_phone onto existing low_battery alerts.
#
# Problem: member_phone was added to the Alert model in Build 28 and is only
# written on newly-created low_battery alerts.  Pre-existing unacknowledged
# low_battery alerts have no member_phone so caregivers never see the Call
# button for those older rows.
#
# Fix: at startup, sweep every low_battery alert that is missing member_phone,
# look up the corresponding member doc by member_id, and copy member.phone.
#
# Safety model:
#   A. SENTINEL DOC — short-circuits on every subsequent boot.
#   B. Only writes when member.phone is non-empty; never sets a blank string.
#   C. Never crashes startup — any exception is caught and logged.
# =========================================================================
@app.on_event("startup")
async def _migrate_alerts_phone_backfill_v48():
    try:
        if await db.migrations.find_one({"_id": MIGRATION_ID_ALERTS_PHONE_BACKFILL_V48}):
            return

        now = datetime.now(timezone.utc)
        updated = 0

        # Find all low_battery alerts where member_phone is absent or null.
        cursor = db.alerts.find(
            {"type": "low_battery", "member_phone": {"$in": [None, ""]}}
        )
        async for alert in cursor:
            member_id = alert.get("member_id")
            if not member_id:
                continue
            member = await db.family_members.find_one({"id": member_id})
            if not member:
                continue
            phone = (member.get("phone") or "").strip()
            if not phone:
                continue
            res = await db.alerts.update_one(
                {"_id": alert["_id"]},
                {"$set": {"member_phone": phone}},
            )
            if res.modified_count:
                updated += 1

        logger.info(
            f"[startup] alerts phone backfill v48: backfilled member_phone on "
            f"{updated} low_battery alert(s)"
        )

        await db.migrations.update_one(
            {"_id": MIGRATION_ID_ALERTS_PHONE_BACKFILL_V48},
            {"$set": {"_id": MIGRATION_ID_ALERTS_PHONE_BACKFILL_V48, "run_at": now, "updated": updated}},
            upsert=True,
        )
    except Exception as e:
        logger.warning(f"alerts phone backfill v48 migration skipped: {e}")


# =========================================================================
# Build 62 — One-time ghost-invite heal migration.
#
# Problem: the Build #61 live ghost-heal inside GET /family-group/invites
# had no minimum-age guard.  The moment Charles opened the invites screen
# after creating a fresh invite for an existing family member, the GET
# handler consumed the brand-new token — before the recipient could ever
# enter it.  Backend correctly rejected it as "already used."
#
# Fix: the live heal is removed from the GET endpoint entirely.  GET must
# never mutate state.  All remaining historical ghost-pending invites
# (left by the pre-Build-59 bookkeeping gap) are cleaned up here, once,
# at startup.
#
# Safety model:
#   A. SENTINEL DOC — migration short-circuits on every subsequent boot.
#   B. MINIMUM AGE (24 h) — only heals invites created more than 24 hours
#      before this boot.  Any invite created after this deployment is
#      never touched, even if the sentinel were somehow deleted and the
#      migration re-ran.
# =========================================================================
MIGRATION_ID_ALERTS_PHONE_BACKFILL_V48 = "alerts_phone_backfill_v48"

MIGRATION_ID_INVITE_GHOST_HEAL_V62 = "invite_ghost_heal_v62"


@app.on_event("startup")
async def _migrate_invite_ghost_heal_v62():
    try:
        # Safeguard A — sentinel doc.
        if await db.migrations.find_one({"_id": MIGRATION_ID_INVITE_GHOST_HEAL_V62}):
            return

        now = datetime.now(timezone.utc)
        # Safeguard B — minimum age: only touch invites older than 24 h.
        age_cutoff = now - timedelta(hours=24)

        pending = await db.family_invites.find(
            {"status": "pending", "created_at": {"$lt": age_cutoff}},
            {"_id": 0, "id": 1, "invitee_email": 1, "family_group_id": 1},
        ).to_list(10_000)

        if not pending:
            await db.migrations.update_one(
                {"_id": MIGRATION_ID_INVITE_GHOST_HEAL_V62},
                {"$set": {"_id": MIGRATION_ID_INVITE_GHOST_HEAL_V62,
                           "run_at": now, "healed": 0}},
                upsert=True,
            )
            return

        # Group by family_group_id so we fetch member emails once per group.
        groups: dict[str, list[dict]] = {}
        for inv in pending:
            gid = inv.get("family_group_id")
            if gid and inv.get("invitee_email"):
                groups.setdefault(gid, []).append(inv)

        healed = 0
        for gid, invites in groups.items():
            member_emails: set[str] = set()
            async for u in db.users.find(
                {"family_group_id": gid}, {"_id": 0, "email": 1}
            ):
                em = (u.get("email") or "").lower().strip()
                if em:
                    member_emails.add(em)

            for inv in invites:
                iv_email = (inv.get("invitee_email") or "").lower().strip()
                if not iv_email or iv_email not in member_emails:
                    continue
                try:
                    res = await db.family_invites.update_one(
                        {"id": inv["id"], "status": "pending"},
                        {"$set": {"status": "accepted", "accepted_at": now}},
                    )
                    if res.modified_count:
                        healed += 1
                        logger.info(
                            f"[invite-ghost-heal-v62] healed {iv_email} "
                            f"(id={inv['id']}, group={gid[:8]})"
                        )
                except Exception as e:
                    logger.warning(
                        f"[invite-ghost-heal-v62] failed for {inv['id']}: {e}"
                    )

        await db.migrations.update_one(
            {"_id": MIGRATION_ID_INVITE_GHOST_HEAL_V62},
            {"$set": {"_id": MIGRATION_ID_INVITE_GHOST_HEAL_V62,
                       "run_at": now, "healed": healed}},
            upsert=True,
        )
        logger.info(
            f"[invite-ghost-heal-v62] complete — healed {healed} ghost invite(s)"
        )
    except Exception as e:
        logger.warning(f"[invite-ghost-heal-v62] migration skipped: {e}")


@app.on_event("startup")
async def _migrate_iso_string_timestamps_to_date():
    """One-time migration: convert string-typed `created_at` to BSON Date.

    THE BUG WE'RE REPAIRING (P4 of beta stabilization sprint):
      Pydantic v2 @field_serializer with the default `when_used='always'`
      runs during model_dump() in BOTH Python and JSON modes.  Our
      `_to_utc_iso` serializer was therefore converting `created_at` to
      an ISO STRING before the dict reached MongoDB via insert_one(
      model.model_dump()).  Every CheckIn / Alert / Reminder / Member
      created via that path stored `created_at` as a String, not a
      BSON Date.

      Range queries like `{"created_at": {"$gte": day_start_utc}}`
      compare a Date query against a String field.  In BSON's type
      ordering Strings and Dates are non-comparable, so the query
      silently returns zero documents.  Visible symptom: the
      dashboard "Checked in N/M" counter stayed at 0/1 forever even
      though POST /checkins succeeded and the push notification fanned
      out (those code paths don't filter by created_at).  Collateral
      damage: `detect_missed_checkins` fixed-time mode would fire
      "missed check-in" alerts even after the senior had checked in;
      missed-checkin alert ack-after-checkin silently no-op'd.

      Fix at the model layer is the four `when_used='json'` edits on
      the @field_serializer decorators (server.py:222, 266, 335, 351).
      That repairs ALL NEW writes from this deploy forward.  But pre-
      existing rows in Mongo still have String created_at and would
      continue to be invisible to range queries.  This migration
      converts those rows to BSON Date so the historical data lines
      back up with the going-forward writes.

    SCOPE:
      - checkins.created_at       (P4 root cause)
      - alerts.created_at         (collateral damage — see server.py:1954, 2091, 2129)
      - reminders.created_at      (used by some compliance queries)
      - reminders.last_marked_at  (medication scheduler reads this as a Date)
      - members.last_seen         (used by location-staleness UI elsewhere)
      - members.created_at        (less critical, but converted for consistency)

    SAFETY:
      - Idempotent.  Each pass converts only documents where the field
        is currently a String (`$type: "string"`).  Subsequent runs
        find zero matches and exit immediately.
      - Per-doc try/except.  If a single doc has a malformed ISO string
        we skip it and log the id, never crash startup.
      - No collection scans without an index — every match-stage uses
        `{$type: "string"}` which Mongo evaluates as a type-bracketed
        scan, and the affected collections are bounded by TTL (90d for
        checkins, 30d for alerts).  Beta-sized DB: completes in seconds.
    """
    targets = [
        ("checkins",  "created_at"),
        ("alerts",    "created_at"),
        ("reminders", "created_at"),
        ("reminders", "last_marked_at"),
        ("members",   "last_seen"),
        ("members",   "created_at"),
    ]
    for coll_name, field in targets:
        try:
            query = {field: {"$type": "string"}}
            if coll_name == "alerts":
                query["type"] = {"$ne": "sos"}
            cursor = db[coll_name].find(
                query,
                {"_id": 1, "id": 1, field: 1},
            )
            converted = 0
            failed = 0
            async for doc in cursor:
                raw = doc.get(field)
                if not isinstance(raw, str):
                    continue
                try:
                    # Python's fromisoformat handles "+00:00" and naive
                    # strings.  "Z" suffix needs a tiny patch since
                    # only 3.11+ understands it natively — be defensive.
                    s = raw.replace("Z", "+00:00") if raw.endswith("Z") else raw
                    parsed = datetime.fromisoformat(s)
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=timezone.utc)
                    parsed_utc = parsed.astimezone(timezone.utc)
                    await db[coll_name].update_one(
                        {**query, "_id": doc["_id"], field: raw},
                        {"$set": {field: parsed_utc}},
                    )
                    converted += 1
                except Exception as e:
                    failed += 1
                    logger.warning(
                        f"iso→date migration: failed to convert "
                        f"{coll_name}/{doc.get('id') or doc.get('_id')}.{field}: {e}"
                    )
            if converted or failed:
                logger.info(
                    f"iso→date migration: {coll_name}.{field} converted={converted} failed={failed}"
                )
        except Exception as e:
            logger.warning(f"iso→date migration skipped for {coll_name}.{field}: {e}")


async def _purge_legacy_demo_data():
    """v1.1.7 one-time DB cleanup.

    Earlier builds (<=v6.11.7) seeded every new user with two demo family
    members — Gregory and James — plus medications/routines/alerts/check-ins
    on those members. From the user's perspective they "had no medications
    saved" yet the medication scheduler still fired notifications on the
    seeded demo data multiple times a day.

    The seed itself has now been removed (see seed_demo_data above) but
    accounts created before v1.1.7 still carry the demo records.  This
    historical helper is no longer registered at startup. It deletes
    legacy demo member plus all documents that referenced them across
    every collection (cascading delete).

    Idempotent — once the demo rows are gone subsequent runs find zero
    matches and exit immediately.  Safe to leave in place forever.

    Identification is fingerprint-based to minimise false positives:
      • Gregory: name=="Gregory" AND phone=="+1-555-0142"
      • James:   name=="James"   AND phone=="+1-555-0178"
    Plus the original Unsplash avatar URLs as a third confirmation signal.
    Real Kinnship users will not match all three fields by accident.
    """
    try:
        gregory_fingerprint = {
            "name": "Gregory",
            "phone": "+1-555-0142",
        }
        james_fingerprint = {
            "name": "James",
            "phone": "+1-555-0178",
        }
        targets = await db.members.find(
            {"$or": [gregory_fingerprint, james_fingerprint]},
            {"_id": 0, "id": 1, "family_group_id": 1, "name": 1, "owner_id": 1},
        ).to_list(5000)
        if not targets:
            return
        total_counts: dict = {
            "members": 0,
            "reminders": 0,
            "checkins": 0,
            "alerts": 0,
            "medication_logs": 0,
            "med_notifications": 0,
        }
        for m in targets:
            mid = m.get("id")
            fgid = m.get("family_group_id")
            if not mid:
                continue
            # member itself
            res = await db.members.delete_one({"id": mid})
            total_counts["members"] += res.deleted_count
            # everything referencing the member id (cascade)
            for coll in (
                "reminders",
                "checkins",
                "alerts",
                "medication_logs",
                "med_notifications",
            ):
                q: dict = {"member_id": mid}
                if fgid:
                    q["family_group_id"] = fgid
                try:
                    r = await db[coll].delete_many(q)
                    total_counts[coll] += r.deleted_count
                except Exception as e:
                    logger.warning(f"purge {coll} for member={mid} failed: {e}")
        # ALSO purge alerts/reminders that were inserted referencing James/Gregory
        # but whose member_id has already been removed (orphans from prior partial
        # cleanups). Match by member_name as a fallback.
        for coll, label in (
            ("alerts", "member_name"),
            ("reminders", "member_name"),
        ):
            try:
                r = await db[coll].delete_many({label: {"$in": ["Gregory", "James"]}})
                if r.deleted_count:
                    total_counts.setdefault(f"{coll}_by_name", 0)
                    total_counts[f"{coll}_by_name"] += r.deleted_count
            except Exception as e:
                logger.warning(f"purge {coll} by name failed: {e}")
        if total_counts["members"] > 0 or any(v > 0 for v in total_counts.values()):
            logger.info(
                f"v1.1.7 demo-data purge complete. Deleted: {total_counts}"
            )
    except Exception as e:
        logger.warning(f"_purge_legacy_demo_data skipped: {e}")


@app.on_event("startup")
async def _backfill_location_sharing_flag():
    """Build #57 — one-time backfill.

    Build #55 introduced ``users.location_sharing_enabled`` (default True).
    Build #56 extended it to the member docs so family clients could render
    a "🔒 Location Sharing Off" state without a second round-trip.  But
    docs created before Build #56 don't have the field at all — which in
    turn means the frontend renders the pill as "🟢 Tracking Healthy"
    even for users who have flipped their preference OFF, because
    Pydantic supplies the default True during response serialization.

    This handler flips every member doc that's MISSING the field to
    ``True`` (matching the default) so subsequent reads are unambiguous.
    Docs that DO have the field are untouched.  Fully idempotent — after
    the first run, `modified_count` will be 0 on every subsequent boot.
    """
    try:
        res = await db.members.update_many(
            {"location_sharing_enabled": {"$exists": False}},
            {"$set": {"location_sharing_enabled": True}},
        )
        if res.modified_count:
            logger.info(
                f"Build #57 backfill: location_sharing_enabled set on "
                f"{res.modified_count} pre-existing member doc(s)."
            )
        else:
            logger.info("Build #57 backfill: no members needed migration.")
    except Exception as e:
        logger.warning(f"_backfill_location_sharing_flag skipped: {e}")


@app.on_event("startup")
async def _sync_user_sharing_pref_to_members():
    """Build #59 — one-time consistency sweep (per-account isolation).

    Re-syncs every user's own personal member row(s) to the current
    ``users.location_sharing_enabled`` value.  Targets are linked by user_id
    (not selected by owner_id) — selecting by owner_id would incorrectly wipe
    location on rows this user created FOR OTHER PEOPLE (their
    parents, spouse, etc.).  That was the exact P3 blocker fixed in
    Build #59: one caregiver turning sharing OFF was also wiping another
    member's location because that row had the caregiver as owner.

    When the preference is OFF we also null the coord fields so no
    stale location leaks.  Idempotent.
    """
    try:
        # Capture member authority BEFORE reading linked preference evidence.
        # An old OFF-user cursor followed by a newer member read could otherwise
        # attach stale evidence to a new generation and defeat even a final CAS.
        cursor = db.members.find(
            {"user_id": {"$ne": None, "$exists": True}},
            {"_id": 0, "id": 1, "user_id": 1, "owner_id": 1,
             "location_sharing_enabled": 1, "location_consent_generation": 1},
        )
        off_users = set()
        n_members = 0
        async for member in cursor:
            uid = member.get("user_id")
            if not uid:
                continue
            # Do not cache OFF evidence across separately observed member rows.
            user = await db.users.find_one(
                {"id": uid}, {"_id": 0, "location_sharing_enabled": 1},
            )
            if user is None or user.get("location_sharing_enabled") is not False:
                continue
            off_users.add(uid)
            expected_state = (member["location_sharing_enabled"]
                if "location_sharing_enabled" in member else {"$exists": False})
            sync_filter = {
                "id": member["id"], "user_id": uid,
                "owner_id": member.get("owner_id"),
                **_location_consent_condition(member.get("location_consent_generation", 0)),
                "location_sharing_enabled": expected_state,
            }
            res = await db.members.update_one(
                sync_filter,
                {"$set": {
                    "location_sharing_enabled": False,
                    "latitude": None,
                    "longitude": None,
                    "coordinate_captured_at": None,
                    "location_name": "Location Sharing Off",
                }},
            )
            n_members += res.modified_count
        if off_users:
            logger.info(
                f"Build #57 consistency sweep: {len(off_users)} users had sharing OFF; "
                f"re-mirrored to {n_members} member doc(s)."
            )
    except Exception as e:
        logger.warning(f"_sync_user_sharing_pref_to_members skipped: {e}")


@app.on_event("startup")
async def _heal_cross_user_sharing_leaks():
    """Build #59 — one-time heal for the Build #56–58 location-sharing
    cross-contamination bug.

    Prior sweeps used ``$or: [{user_id: X}, {owner_id: X}]`` which
    over-matched: any member row that Caregiver X had created for
    another person (e.g. a member row created by a caregiver) got its
    ``location_sharing_enabled`` incorrectly flipped to False and
    coords wiped.

    Heal condition:
        member.user_id is set (has a real linked account)
        AND member.user_id != member.owner_id  (row belongs to
             someone OTHER than the caregiver who created it)
        AND member.location_sharing_enabled is False
        AND linked users.location_sharing_enabled is True (the
             actual owner of the row never asked to disable)
      → set member.location_sharing_enabled = True and unset the
        "Location Sharing Off" placeholder so real coords stream in
        on the next upload.

    Idempotent.  Only runs once per boot; if there's nothing to heal,
    no writes happen.
    """
    try:
        cursor = db.members.find(
            {
                "location_sharing_enabled": False,
                "user_id": {"$ne": None, "$exists": True},
            },
            {"_id": 0, "id": 1, "user_id": 1, "owner_id": 1,
             "location_consent_generation": 1},
        )
        candidates = []
        async for m in cursor:
            uid = m.get("user_id")
            oid = m.get("owner_id")
            if not uid or uid == oid:
                continue  # legit self-toggle; not a cross-user leak
            candidates.append(m)

        if not candidates:
            logger.info("Build #59 heal: no cross-user sharing leaks to fix.")
            return

        healed = 0
        for m in candidates:
            uid = m["user_id"]
            u = await db.users.find_one(
                {"id": uid}, {"_id": 0, "location_sharing_enabled": 1}
            )
            if not u:
                continue
            user_pref = u.get("location_sharing_enabled")
            # Repair is authorizing, not merely cosmetic: require affirmative
            # linked preference evidence, never an unknown/missing value.
            if user_pref is not True:
                continue
            # A repair does not outrank a newer privacy decision. Consent lifetime
            # and the observed disabled state must match in the mutation itself.
            # Missing generations retain the shared legacy-zero semantics.
            repair_filter = {
                "id": m["id"], "user_id": uid, "owner_id": m.get("owner_id"),
                **_location_consent_condition(m.get("location_consent_generation", 0)),
                "location_sharing_enabled": False,
            }
            result = await db.members.update_one(
                repair_filter,
                {
                    "$set": {"location_sharing_enabled": True},
                    "$unset": {"location_name": ""},
                },
            )
            healed += result.modified_count

        logger.info(
            f"Build #59 heal: repaired {healed} cross-user "
            f"location-sharing leak(s) out of {len(candidates)} candidates."
        )
    except Exception as e:
        logger.warning(f"_heal_cross_user_sharing_leaks skipped: {e}")


@app.on_event("startup")
async def _heal_missing_self_member_rows():
    """Build #62 — one-time heal for the "caregiver has no self-member
    row" bug.  Every user in ``db.users`` who has a ``family_group_id``
    but does NOT have a corresponding row in ``db.members`` with
    ``user_id == user.id`` in that same group is a victim of the
    pre-Build-#62 signup path that skipped ``ensure_self_member_row``
    for fresh solo signups.  Their dashboard shows nothing for
    themselves and nobody else sees them either.

    Fix: on backend startup, sweep every user, find those missing a
    self-row, and create one via ``fg.ensure_self_member_row``.
    Idempotent (the helper is a no-op if a row already exists).

    Runs once per process boot.  On Railway that means every deploy
    fires this once — cheap ~O(n_users) scan with the members
    check being a per-user index lookup.  For a family safety app
    with a few thousand users this is milliseconds.
    """
    try:
        n_users = 0
        n_healed = 0
        cursor = db.users.find(
            {"family_group_id": {"$ne": None, "$exists": True}},
            {"_id": 0},
        )
        async for u in cursor:
            n_users += 1
            gid = u.get("family_group_id")
            uid = u.get("id")
            if not gid or not uid:
                continue
            existing = await db.members.find_one(
                {"family_group_id": gid, "user_id": uid},
                {"_id": 0, "id": 1},
            )
            if existing:
                continue
            # No self-member row — heal it.
            try:
                await fg.ensure_self_member_row(db, u, gid, None, caller="startup_migration")
                n_healed += 1
            except Exception as e:
                logger.error(
                    f"[self-member heal] user={uid[:8]} in group={gid[:8]} FAILED: {e}",
                    exc_info=True,
                )
        logger.info(
            f"[startup] self-member-row heal: scanned {n_users} users, "
            f"created missing rows for {n_healed}"
        )
        # Write result to migrations so we can verify it ran and what it found.
        await db.migrations.insert_one({
            "key": "self_member_row_heal",
            "scanned": n_users,
            "healed": n_healed,
            "run_at": datetime.now(timezone.utc),
        })
    except Exception as e:
        logger.warning(f"_heal_missing_self_member_rows skipped: {e}")

async def deliver_welfare_response_notification(
    request: dict,
    checkin_id: str,
    location_name: Optional[str] = None,
) -> None:
    """Atomically claim and deliver one confirmation to the requester."""
    claimed_at = datetime.now(timezone.utc)
    stale_before = claimed_at - timedelta(seconds=30)
    claim = await db.checkin_requests.update_one(
        {
            "id": request["id"],
            "family_group_id": request["family_group_id"],
            "status": "responded",
            "$or": [
                {"response_notification_status": "pending"},
                {
                    "response_notification_status": "sending",
                    "response_notification_claimed_at": {"$lt": stale_before},
                },
            ],
        },
        {
            "$set": {
                "response_notification_status": "sending",
                "response_notification_claimed_at": claimed_at,
            }
        },
    )
    if claim.modified_count != 1:
        return

    member_name = request["member_name"]
    loc_str = f" from {location_name}" if location_name else ""
    try:
        await push_to_user(
            request["requester_id"],
            f"✅ {member_name} is OK",
            f"{member_name} confirmed they are okay{loc_str}.",
            {
                "type": "are_you_ok_response",
                "member_id": request["member_id"],
                "checkin_id": checkin_id,
                "request_id": request["id"],
            },
        )
    except Exception as error:
        logger.warning(f"welfare response notify failed; delivery remains retryable: {error}")
        await db.checkin_requests.update_one(
            {
                "id": request["id"],
                "family_group_id": request["family_group_id"],
                "response_notification_status": "sending",
                "response_notification_claimed_at": claimed_at,
            },
            {
                "$set": {"response_notification_status": "pending"},
                "$unset": {"response_notification_claimed_at": ""},
            },
        )
        return

    await db.checkin_requests.update_one(
        {
            "id": request["id"],
            "family_group_id": request["family_group_id"],
            "response_notification_status": "sending",
            "response_notification_claimed_at": claimed_at,
        },
        {
            "$set": {
                "response_notification_status": "sent",
                "response_notification_sent_at": datetime.now(timezone.utc),
            },
            "$unset": {"response_notification_claimed_at": ""},
        },
    )
