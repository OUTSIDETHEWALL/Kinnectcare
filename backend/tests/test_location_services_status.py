"""Tests for phone Location Services disabled/restored status telemetry."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from test_location_consent_write_race import run, server
from test_location_pipeline_consent import PipelineHarness


class LocationServicesHarness(PipelineHarness):
    async def upload_payload(self, captured_at="fresh", **payload):
        body = {
            "latitude": 33.45,
            "longitude": -112.07,
            "consent_generation": self.member.get("location_consent_generation", 0),
            **payload,
        }
        if captured_at == "fresh":
            body["timestamp"] = datetime.now(timezone.utc).isoformat()
        elif captured_at is not None:
            body["timestamp"] = captured_at.isoformat()
        return await server.update_member_location(
            "member",
            server.LocationUpdate(**body),
            current=self.current,
        )


@pytest.fixture
def h():
    harness = LocationServicesHarness()
    with patch.object(server, "db", harness.db), \
            patch.object(server, "stamp_device_presence", AsyncMock()), \
            patch.object(server, "_trace_record_gps"), \
            patch.object(server.geocoding, "GEOCODE_BACKEND_ENABLED", False):
        yield harness


def test_disabled_provider_sets_status_and_preserves_last_known_location(h):
    async def scenario():
        now = datetime.now(timezone.utc)
        t_fix = now - timedelta(minutes=2)
        t_off = now - timedelta(seconds=30)

        await h.upload_payload(latitude=33.501, longitude=-112.091, captured_at=t_fix)
        assert h.member["latitude"] == 33.501
        assert h.member["longitude"] == -112.091
        assert h.member["coordinate_captured_at"] == t_fix
        assert h.member["location_services_enabled"] is True

        res = await h.upload_payload(
            latitude=0.0,
            longitude=0.0,
            captured_at=t_off,
            event="providerchange",
            provider={"enabled": False, "gps": False, "network": False, "status": 3},
        )
        assert res.location_services_enabled is False
        # Last known coordinates and original capture timestamp are preserved.
        assert h.member["latitude"] == 33.501
        assert h.member["longitude"] == -112.091
        assert h.member["coordinate_captured_at"] == t_fix

        caregiver_view = (await h.view("list"))[0]
        assert caregiver_view["location_services_enabled"] is False
        assert caregiver_view["latitude"] == 33.501
        assert caregiver_view["longitude"] == -112.091
    run(scenario())


def test_older_provider_replay_cannot_overwrite_newer_state(h):
    async def scenario():
        now = datetime.now(timezone.utc)
        t_old_off = now - timedelta(minutes=4)
        t_live_on = now - timedelta(minutes=1)
        t_old_on = now - timedelta(minutes=3)
        t_new_off = now - timedelta(seconds=20)

        # Live fix establishes enabled=True at t_live_on.
        await h.upload_payload(latitude=33.51, longitude=-112.09, captured_at=t_live_on)
        assert h.member["location_services_enabled"] is True

        # Older buffered providerchange(enabled=False) is rejected.
        await h.upload_payload(
            latitude=33.51,
            longitude=-112.09,
            captured_at=t_old_off,
            event="providerchange",
            provider={"enabled": False},
        )
        assert h.member["location_services_enabled"] is True

        # Newer providerchange(enabled=False) is accepted.
        await h.upload_payload(
            latitude=33.51,
            longitude=-112.09,
            captured_at=t_new_off,
            event="providerchange",
            provider={"enabled": False},
        )
        assert h.member["location_services_enabled"] is False

        # Older providerchange(enabled=True) cannot clear newer disabled state.
        await h.upload_payload(
            latitude=33.51,
            longitude=-112.09,
            captured_at=t_old_on,
            event="providerchange",
            provider={"enabled": True},
        )
        assert h.member["location_services_enabled"] is False
    run(scenario())


def test_newer_provider_enabled_or_live_gps_fix_clears_disabled_warning(h):
    async def scenario():
        now = datetime.now(timezone.utc)
        t1 = now - timedelta(minutes=3)
        t2 = now - timedelta(minutes=2)
        t3 = now - timedelta(minutes=1)
        t4 = now - timedelta(seconds=15)

        # Turn off -> explicit providerchange(enabled=True) clears it.
        await h.upload_payload(
            captured_at=t1,
            event="providerchange",
            provider={"enabled": False},
        )
        assert h.member["location_services_enabled"] is False

        await h.upload_payload(
            captured_at=t2,
            event="providerchange",
            provider={"enabled": True, "gps": True, "network": True},
        )
        assert h.member["location_services_enabled"] is True

        # Turn off again -> newer reliable live GPS fix (no provider dict) clears it.
        await h.upload_payload(
            captured_at=t3,
            event="providerchange",
            provider={"enabled": False},
        )
        assert h.member["location_services_enabled"] is False

        await h.upload_payload(
            latitude=33.60,
            longitude=-112.10,
            captured_at=t4,
        )
        assert h.member["location_services_enabled"] is True
        assert h.member["latitude"] == 33.60
        assert h.member["coordinate_captured_at"] == t4
    run(scenario())


def test_buffered_cached_heartbeat_and_undated_coords_cannot_clear_disabled_warning(h):
    async def scenario():
        now = datetime.now(timezone.utc)
        t_off = now - timedelta(minutes=10)

        await h.upload_payload(
            captured_at=t_off,
            event="providerchange",
            provider={"enabled": False},
        )
        assert h.member["location_services_enabled"] is False

        # 1. Older buffered coordinate (< t_off) cannot clear.
        await h.upload_payload(captured_at=t_off - timedelta(minutes=1))
        assert h.member["location_services_enabled"] is False

        # 2. Replay-suppressed coordinate (>5 min lag) cannot clear even if > t_off.
        await h.upload_payload(captured_at=now - timedelta(minutes=7))
        assert h.member["location_services_enabled"] is False

        # 3. Heartbeat event without explicit provider.enabled=True cannot clear.
        await h.upload_payload(captured_at=now - timedelta(seconds=50), event="heartbeat")
        assert h.member["location_services_enabled"] is False

        # 4. Cached / sample coordinates cannot clear.
        await h.upload_payload(captured_at=now - timedelta(seconds=40), is_cached=True)
        assert h.member["location_services_enabled"] is False

        await h.upload_payload(captured_at=now - timedelta(seconds=30), sample=True)
        assert h.member["location_services_enabled"] is False

        # 5. Undated coordinate cannot clear.
        await h.upload_payload(captured_at=None)
        assert h.member["location_services_enabled"] is False
    run(scenario())


@pytest.mark.parametrize("endpoint", ["single", "list"])
def test_location_sharing_off_on_clears_status_and_blocks_historical_provider_telemetry(h, endpoint):
    async def scenario():
        now = datetime.now(timezone.utc)
        t_before_off = now - timedelta(minutes=2)
        t_historical_replay = now - timedelta(minutes=1)

        await h.upload_payload(
            captured_at=t_before_off,
            event="providerchange",
            provider={"enabled": False},
        )
        assert (await h.view(endpoint))[0]["location_services_enabled"] is False

        # Turn Location Sharing OFF: status cleared and scrubbed from family view.
        await h.sharing(False)
        assert h.member["location_services_enabled"] is None
        off_view = (await h.view(endpoint))[0]
        assert off_view["location_sharing_enabled"] is False
        assert off_view["location_services_enabled"] is None

        # Turn Location Sharing back ON: status remains unknown (None).
        await h.sharing(True)
        assert h.member["location_services_enabled"] is None

        # Historical providerchange(enabled=False) from before re-enable is rejected.
        await h.upload_payload(
            captured_at=t_historical_replay,
            event="providerchange",
            provider={"enabled": False},
        )
        assert h.member["location_services_enabled"] is None
        assert (await h.view(endpoint))[0]["location_services_enabled"] is None

        # A genuinely newer providerchange(enabled=False) AFTER re-enable is accepted.
        t_after_reenable = datetime.now(timezone.utc) + timedelta(seconds=2)
        await h.upload_payload(
            captured_at=t_after_reenable,
            event="providerchange",
            provider={"enabled": False},
        )
        assert h.member["location_services_enabled"] is False
        assert (await h.view(endpoint))[0]["location_services_enabled"] is False
    run(scenario())


def test_partial_provider_flags_and_non_boolean_enabled_do_not_false_alarm(h):
    async def scenario():
        now = datetime.now(timezone.utc)
        # Indoor network-only fix: enabled=True, gps=False -> still enabled.
        await h.upload_payload(
            captured_at=now - timedelta(minutes=2),
            event="providerchange",
            provider={"enabled": True, "gps": False, "network": True},
        )
        assert h.member["location_services_enabled"] is True

        # Non-boolean enabled values are ignored.
        await h.upload_payload(
            captured_at=now - timedelta(minutes=1),
            event="providerchange",
            provider={"enabled": "false"},
        )
        assert h.member["location_services_enabled"] is True
    run(scenario())


def test_battery_updates_remain_independent_of_location_services_status(h):
    async def scenario():
        now = datetime.now(timezone.utc)
        t_off = now - timedelta(minutes=2)
        t_batt = now - timedelta(seconds=10)

        async def _find_one_and_update(query, mutation, **kwargs):
            from test_location_consent_write_race import matches
            if matches(h.member, query):
                h.apply(mutation)
                return dict(h.member)
            return None

        h.db.members.find_one_and_update = AsyncMock(side_effect=_find_one_and_update)

        await h.upload_payload(
            captured_at=t_off,
            event="providerchange",
            provider={"enabled": False},
            battery_level=0.80,
            is_charging=False,
        )
        assert h.member["location_services_enabled"] is False

        # Independent battery PATCH does not alter location_services_enabled.
        accepted, _ = await server._accept_battery_telemetry(
            member_id="member",
            family_group_id="family",
            battery_level=0.77,
            is_charging=True,
            incoming_ts=t_batt,
        )
        assert accepted is True
        assert h.member["battery_level"] == 0.77
        assert h.member["is_charging"] is True
        assert h.member["location_services_enabled"] is False
    run(scenario())
