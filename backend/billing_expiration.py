"""Server-owned expiration stages. Never edits a provider entitlement.

Only a successful, original-purchaser-bound provider snapshot can establish an
episode. Local clocks, canceled auto-renewal and webhook claims cannot do so.
All persistence is performed inside the existing family transaction.
"""
import hashlib
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from tier_billing_policy import PLANS, utc

DAY = timedelta(days=1)


def instant(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return utc(value)


def wire(value):
    value = instant(value)
    # Match MongoDB's millisecond precision across the grant and its ledger.
    return value.replace(microsecond=value.microsecond // 1000 * 1000).isoformat()


def millis(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(value / 1000, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def project(previous, grants, snapshot, rules, *, account_id, app_id, environment, at):
    """Project history only from the already validated provider snapshot.

    A prior verified ACTIVE paid period is required for full courtesy. An
    expired unpaid trial gets no full courtesy and at most one seven-day
    SOS-only window per account/environment. Rechecking never resets either
    window. Missing/deleted upstream rows are not confirmed expiration.
    """
    current = instant(at)
    previous = previous or {}
    history = dict(previous.get("paid_periods") or {})
    state = {
        "paid_periods": history,
        "first_trial_expired_at": previous.get("first_trial_expired_at"),
        "episode": previous.get("episode"),
        "resume_at": previous.get("resume_at"),
        "restored_episode": previous.get("restored_episode"),
        "restored_pending_id": previous.get("restored_pending_id"),
        "provider_grace": dict(previous.get("provider_grace") or {}),
        "last_coverage": previous.get("last_coverage"),
    }
    grants = tuple(grants)
    for grant in grants:
        if grant.verification_mode == "subscription_grace_lease":
            state["provider_grace"][grant.subscription_id] = wire(grant.access_until)
        if grant.provider_status == "active" and grant.verification_mode == "paid_period":
            old = instant((history.get(grant.subscription_id) or {}).get("until"))
            if old is None or grant.access_until > old:
                history[grant.subscription_id] = {
                    "until": wire(grant.access_until), "tier": grant.tier,
                }
    if grants:
        # A restored authoritative grant, including actual provider grace,
        # resumes normal access immediately. Historical trial use is retained.
        if state["episode"] or previous.get("last_coverage"):
            prior_phase = phase(previous, at=current)
            if not prior_phase["full_access"]:
                state["resume_at"] = wire(current)
                if state["episode"]:
                    state["restored_episode"] = state["episode"]["id"]
                    state["restored_pending_id"] = None
                else:
                    # Normal renewals verified shortly after period_end never
                    # had an expiration episode; only notify restoration if a
                    # verification_pending interruption was actually issued.
                    state["restored_episode"] = None
                    state["restored_pending_id"] = prior_phase.get("pending_id")
        best = max(grants, key=lambda g: (PLANS[g.tier].member_limit, g.access_until))
        state["last_coverage"] = {
            "until": wire(best.access_until), "tier": best.tier,
            "trial_only": best.provider_status == "trialing" or not bool(history),
        }
        state["episode"] = None
        return state
    by_product = {r.store_identifier: r for r in rules}
    candidates = []
    for sub in snapshot[0]:
        product = snapshot[2].get(sub.get("product_id"), {})
        rule = by_product.get(product.get("store_identifier"))
        entitlement_items = (sub.get("entitlements") or {}).get("items", [])
        if not isinstance(entitlement_items, list):
            continue
        entitlement_ids = {
            item.get("id") for item in entitlement_items
            if isinstance(item, dict)
        }
        if (
            rule is None or product.get("app_id") != app_id
            or sub.get("store") != "play_store" or sub.get("environment") != environment
            or sub.get("customer_id") != account_id
            or sub.get("original_customer_id") != account_id
            or sub.get("ownership") != "purchased"
            or sub.get("status") != "expired" or sub.get("gives_access") is not False
            or not isinstance(sub.get("id"), str) or not sub["id"]
            # RevenueCat API v2 clears entitlements.items to [] once a
            # subscription expires; if items are present, still enforce match.
            or (entitlement_items and rule.entitlement_id not in entitlement_ids)
        ):
            continue
        end = millis(sub.get("ends_at"))
        if end is None or end > current:
            continue
        if "starts_at" in sub:
            start = millis(sub["starts_at"])
            if start is None or start > end or start > current:
                continue
        grace_end = millis(sub.get("grace_period_ends_at"))
        if grace_end is not None:
            if grace_end > current:
                continue
            end = max(end, grace_end)
        elif sub["id"] in state["provider_grace"]:
            # The provider has not supplied the actual grace-end timestamp.
            # Never backdate the courtesy clock across verified provider grace.
            # The first authoritative expired observation is immutable below.
            end = current
        candidates.append((end, sub["id"], rule.tier))
    if not candidates:
        return state
    end, subscription_id, tier = max(candidates)
    paid = history.get(subscription_id)
    # Do not turn ambiguous history into a newly invented paid courtesy grant.
    paid_cycle = (paid or {}).get("until")
    episode_id = hashlib.sha256(
        f"{account_id}:{environment}:{subscription_id}:{paid_cycle or 'unpaid'}".encode()
    ).hexdigest()
    old = state["episode"]
    if old and old.get("id") == episode_id:
        return state  # Repeated/delayed evidence cannot restart the clock.
    if paid:
        phase_end = end + 7 * DAY
        safety_end = end + 14 * DAY
    else:
        used = instant(state["first_trial_expired_at"])
        end = min(end, used) if used else end
        state["first_trial_expired_at"] = wire(end)
        phase_end, safety_end = end, end + 7 * DAY
    state["episode"] = {
        "id": episode_id, "subscription_id": subscription_id, "tier": tier,
        "paid_courtesy": bool(paid), "expired_at": wire(end),
        "confirmed_at": wire(current), "courtesy_until": wire(phase_end),
        "sos_until": wire(safety_end),
    }
    return state


def phase(evidence, *, at):
    episode = (evidence or {}).get("episode")
    if not episode:
        # Missing evidence is not expiration, nor permission to renew a lease.
        # Preserve already verified dates; after those dates only a bounded
        # provisional SOS window remains while the provider is unavailable.
        current = instant(at)
        coverage = list(((evidence or {}).get("paid_periods") or {}).values())
        if (evidence or {}).get("last_coverage"):
            coverage.append(evidence["last_coverage"])
        coverage = [row for row in coverage if row.get("tier") in PLANS and instant(row.get("until"))]
        valid = [row for row in coverage if instant(row["until"]) > current]
        result = {"stage": "verification_pending", "full_access": bool(valid),
                  "new_sos": bool(valid), "resubscribe_path": "/upgrade"}
        if valid:
            best = max(valid, key=lambda r: (PLANS[r["tier"]].member_limit, instant(r["until"])))
            result.update(tier=best["tier"], routine_until=best["until"])
        elif coverage:
            latest = max(coverage, key=lambda r: instant(r["until"]))
            if latest.get("trial_only"):
                # Only confirmed expiry establishes the one-time trial window.
                # Provider absence cannot create one, or restart a consumed
                # window after another genuine provider trial/restoration.
                used = instant((evidence or {}).get("first_trial_expired_at"))
                until = (min(instant(latest["until"]), used) + 7 * DAY
                         if used else instant(latest["until"]))
            else:
                until = instant(latest["until"]) + 14 * DAY
            key = hashlib.sha256(wire(instant(latest["until"])).encode()).hexdigest()
            result.update(new_sos=current < until, sos_until=wire(until), pending_id=key)
        return result
    current = instant(at)
    end = instant(episode.get("expired_at"))
    courtesy = instant(episode.get("courtesy_until"))
    safety = instant(episode.get("sos_until"))
    confirmed = instant(episode.get("confirmed_at"))
    if (not current or not confirmed or confirmed > current or not end or not courtesy
            or not safety or not (end <= confirmed and end <= courtesy <= safety)):
        raise HTTPException(503, "Expiration evidence requires review")
    stage = "courtesy" if current < courtesy else "sos_only" if current < safety else "restricted"
    return {
        "stage": stage, "full_access": stage == "courtesy",
        "new_sos": stage in ("courtesy", "sos_only"),
        "expired_at": wire(end), "courtesy_until": wire(courtesy),
        "sos_until": wire(safety), "paid_courtesy": episode["paid_courtesy"],
        "resubscribe_path": "/upgrade", "episode_id": episode["id"],
    }


async def family_access(db, family_id, *, at=None):
    """Read-only local authorization; no provider I/O on safety critical paths."""
    import tier_billing_runtime as tiers
    import family_write_fence as fw
    current = at or tiers.now()
    if not tiers.enabled():
        return {"stage": "legacy", "full_access": True, "new_sos": True}
    if await tiers.policy(db, family_id) is None:
        return {"stage": "legacy", "full_access": True, "new_sos": True}
    async def resolve(tx):
        result = await tiers.resolve(tx, family_id, at=current)
        if result is None:
            return {"stage": "legacy", "full_access": True, "new_sos": True}
        if result["financial_state"] == "legacy_paid":
            return {"stage": "paid", "full_access": True, "new_sos": True}
        sponsor = await tx.users.find_one({"id": result["sponsor_id"], "family_group_id": family_id})
        mirror = ((sponsor or {}).get("tier_billing_v1") or {}).get(result["policy"]["environment"]) or {}
        if (mirror.get("family_id") != family_id
                or mirror.get("sponsor_revision") != result["sponsor_revision"]
                or mirror.get("environment") != result["policy"]["environment"]):
            mirror = {}
        if result["grants"]:
            return {"stage": "paid", "full_access": True, "new_sos": True,
                    "resume_at": (mirror.get("expiration") or {}).get("resume_at"),
                    "routine_until": wire(max(g.access_until for g in result["grants"]))}
        count = len(await tiers.membership.population(tx, family_id))
        if result["capacity"].tier in ("grandfathered", "legacy_free", "review_required") and count <= 2:
            return {"stage": "grandfathered", "full_access": True, "new_sos": True}
        if not mirror.get("has_purchase"):
            # Legacy subscribers are not silently migrated into the new tier
            # expiration mechanism. Their financial rules remain separate.
            legacy = await tx.users.find_one({
                "family_group_id": family_id, "$or": [
                    {"subscription.stripe_subscription_id": {"$exists": True}},
                    {"google_subscription.has_purchase": True},
                ],
            })
            if legacy:
                return {"stage": "legacy", "full_access": True, "new_sos": True}
            return {"stage": "restricted", "full_access": False, "new_sos": False,
                    "resubscribe_path": "/upgrade"}
        access = phase(mirror.get("expiration"), at=current)
        if access["stage"] == "courtesy":
            access["routine_until"] = access["courtesy_until"]
        return access
    import billing_read_snapshot
    return await billing_read_snapshot.run(db, [family_id], resolve)


async def require_service(db, family_id, service, *, at=None, active_sos=False):
    # active_sos must come from an existing authorized incident lookup, never
    # from a client boolean or a generic claim that a family has an emergency.
    if active_sos:
        return {"stage": "active_sos", "full_access": False, "new_sos": False}
    access = await family_access(db, family_id, at=at)
    if access["full_access"] or (service == "new_sos" and access["new_sos"]):
        return access
    code = 503 if access["stage"] == "verification_pending" else 402
    raise HTTPException(code, {
        "code": "billing_verification_pending" if code == 503 else "subscription_restricted",
        "stage": access["stage"], "resubscribe_path": "/upgrade",
        "message": "Verify or renew your subscription. Your account and records are preserved.",
    })


async def ordinary_allowed(db, family_id, *, at=None):
    return (await family_access(db, family_id, at=at))["full_access"]


async def occurrence_allowed(db, family_id, occurrence_at, *, at=None):
    access = await family_access(db, family_id, at=at)
    resumed = instant(access.get("resume_at"))
    return access["full_access"] and (not resumed or instant(occurrence_at) >= resumed)


def emergency_refresh(data):
    return bool(data and data.get("type") == "request_location_refresh"
                and data.get("_source_tag") == "sos_gps_refresh")


async def emergency_refresh_authorized(db, family_id, data, recipient_id):
    """Only the current linked, consenting subject of this unresolved SOS.

    Metadata is not authority. Recheck during delivery reservation under the
    family fence; a late device response still needs the location write fence.
    """
    if not recipient_id or not data.get("alert_id") or not data.get("sos_subject_id"):
        return False
    alert = await db.alerts.find_one({
        "id": data["alert_id"], "family_group_id": family_id,
        "type": "sos", "resolved": {"$ne": True},
    })
    if not alert or alert.get("member_id") != data["sos_subject_id"]:
        return False
    owner, subject, kind = alert.get("owner_id"), alert.get("member_id"), alert.get("sos_subject_kind")
    if not owner or kind not in (None, "user", "member"):
        return False
    if not await db.users.find_one({"id": owner, "family_group_id": family_id}):
        return False
    selector = {"family_group_id": family_id}
    if kind == "user" or (kind is None and subject == owner):
        if subject != owner:
            return False
        if kind is None and await db.members.find_one({
            "id": subject, "user_id": {"$ne": owner},
        }):
            return False
        selector["user_id"] = owner
    else:
        selector["id"] = subject
    profiles = await db.members.find(selector).to_list(2)
    if len(profiles) != 1 or profiles[0].get("user_id") != recipient_id:
        return False
    user = await db.users.find_one({"id": recipient_id, "family_group_id": family_id})
    if not user or user.get("location_sharing_enabled") is not True:
        return False
    from sos_location_snapshot import sharing_matches
    profile = profiles[0]
    return sharing_matches(profile, profile["id"], recipient_id,
                           user.get("location_consent_generation", 0))


async def prepare_push(db, family_id, data, *, recipient_id=None):
    data = dict(data or {})
    if emergency_refresh(data):
        return data if await emergency_refresh_authorized(
            db, family_id, data, recipient_id,
        ) else None
    if data.get("type") in (
        "sos", "alert_resolved", "billing_access", "family_invite", "family_join", "account_security",
    ):
        return data
    access = await family_access(db, family_id)
    if not access["full_access"]:
        return None
    until = instant(access.get("routine_until"))
    if until:
        import tier_billing_runtime as tiers
        remaining = int((until - tiers.now()).total_seconds())
        if remaining <= 0:
            return None
        data["billing_coverage_until"] = wire(until)
        data["_ttl"] = min(remaining, data["_ttl"]) if type(data.get("_ttl")) is int else remaining
    return data


async def active_incident_for_subject(db, family_id, user_id, member_id):
    """Find only this linked subject's existing unresolved emergency.

    Does not replace the original handler's consent or incident authorization.
    A caregiver's unrelated SOS must not reopen routine tracking of a relative.
    """
    alert = await db.alerts.find_one({
        "family_group_id": family_id, "type": "sos", "resolved": {"$ne": True},
        "$or": [{"owner_id": user_id, "member_id": user_id}, {"member_id": member_id}],
    })
    if not alert:
        return None
    if alert.get("sos_subject_kind") == "member" and alert["member_id"] != member_id:
        return None
    if not await emergency_refresh_authorized(db, family_id, {
        "alert_id": alert["id"], "sos_subject_id": alert["member_id"],
    }, user_id):
        return None
    # The write target must be this exact linked profile, including for legacy
    # self SOS incidents whose saved subject is the initiating account ID.
    profile = await db.members.find_one({
        "id": member_id, "family_group_id": family_id, "user_id": user_id,
    })
    return alert if profile else None


async def authorize_request(db, user, request):
    """Never gate authentication, privacy controls, records or billing recovery."""
    if request.method in ("GET", "HEAD", "OPTIONS", "DELETE"):
        return
    path = request.url.path.removeprefix("/api")
    if (
        path.startswith(("/auth/", "/billing/", "/family"))
        or path == "/me/preferences"
        or (path.startswith("/alerts/") and path.endswith(("/ack", "/resolve", "/location-snapshot")))
        or (path.startswith("/reminders/") and path.endswith("/mark"))
        or (path.startswith("/checkin-requests/") and path.endswith("/respond"))
        or (path.startswith("/members/") and path.endswith(
            ("/location", "/battery", "/device-snapshot", "/request-location-refresh", "/welfare-check-response")))
    ):
        return
    await require_service(db, user["family_group_id"], "new_sos" if path == "/sos" else "routine")
