"""Response-only UTC regression; synthetic BSON and real JS date parsing."""
import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import subprocess

from bson import BSON
from pydantic import ValidationError
import pytest

from test_location_consent_write_race import server


def alert_from_bson(captured=None):
    captured = captured or datetime(2026, 12, 4, 16, 50, 1, 92000, tzinfo=timezone.utc)
    return BSON.encode({
        "id": "synthetic-sos", "owner_id": "subject", "family_group_id": "family",
        "member_id": "subject", "member_name": "Synthetic subject", "type": "sos",
        "severity": "critical", "title": "Synthetic SOS", "message": "Synthetic",
        "created_at": datetime(2026, 12, 4, 16, 50, 7, 709000, tzinfo=timezone.utc),
        "resolved": True,
        "resolved_at": datetime(2026, 12, 4, 16, 50, 37, 671000, tzinfo=timezone.utc),
        "emergency_location": {
            "incident_id": "synthetic-sos", "family_group_id": "family",
            "member_id": "profile", "user_id": "subject", "consent_generation": 0,
            "latitude": 12.5, "longitude": 24.5, "captured_at": captured,
        },
    }).decode()


@pytest.mark.parametrize("offset", [None, timezone.utc, timezone(timedelta(hours=5, minutes=30))])
def test_bson_round_trip_nested_timestamp_is_explicit_utc_without_mutating_evidence(offset):
    assert Path(server.__file__).resolve().parent == Path(__file__).resolve().parents[1]
    utc = datetime(2026, 12, 4, 16, 50, 1, 92000, tzinfo=timezone.utc)
    original = utc.replace(tzinfo=None) if offset is None else utc.astimezone(offset)
    raw = alert_from_bson(original)
    before = copy.deepcopy(raw)
    assert raw["emergency_location"]["captured_at"].tzinfo is None
    view = server.Alert(**raw).model_dump(mode="json")
    captured = datetime.fromisoformat(view["emergency_location"]["captured_at"].replace("Z", "+00:00"))
    assert captured.tzinfo is not None and captured.utcoffset() == timedelta(0)
    assert captured == utc
    assert raw == before
    assert view["emergency_location"]["latitude"] == before["emergency_location"]["latitude"]
    assert view["emergency_location"]["longitude"] == before["emergency_location"]["longitude"]
    # Formatting must not change the representation used for database writes.
    assert server.Alert(**raw).model_dump()["emergency_location"]["captured_at"] == before["emergency_location"]["captured_at"]


def test_nested_model_json_and_full_alert_json_use_the_same_utc_contract():
    raw = alert_from_bson()
    direct = json.loads(server.EmergencyLocation(**raw["emergency_location"]).model_dump_json())
    nested = json.loads(server.Alert(**raw).model_dump_json())["emergency_location"]
    assert direct == nested
    assert direct["captured_at"].endswith(("+00:00", "Z"))


@pytest.mark.parametrize("device_zone", ["America/Phoenix", "UTC"])
def test_serialized_pre_sos_fix_has_the_same_instant_in_arizona_and_utc(device_zone):
    node = shutil.which("node")
    assert node, "Node is required to verify the application's JavaScript date contract"
    raw = alert_from_bson()
    payload = server.Alert(**raw).model_dump(mode="json")
    result = subprocess.run([node, "-e", """
      let input=''; process.stdin.on('data',d=>input+=d);
      process.stdin.on('end',()=>{
        const a=JSON.parse(input), c=Date.parse(a.emergency_location.captured_at);
        console.log(JSON.stringify({
          captured: new Date(c).toISOString(),
          valid: c>=Date.parse(a.created_at)-60000 && c<=Date.parse(a.resolved_at),
          oldTimestampAfterResolution: Date.parse('2026-12-04T16:50:01.092000')>Date.parse(a.resolved_at),
        }));
      });
    """], input=json.dumps(payload), text=True, capture_output=True,
        env={"TZ": device_zone}, timeout=10, check=True)
    dates = json.loads(result.stdout)
    assert dates["captured"] == "2026-12-04T16:50:01.092Z"
    assert dates["valid"] is True
    assert dates["oldTimestampAfterResolution"] is (device_zone == "America/Phoenix")


@pytest.mark.parametrize("invalid", ["not-a-date", "2026-99-99T25:00:00Z"])
def test_invalid_snapshot_dates_are_not_repaired_or_replaced(invalid):
    raw = alert_from_bson()
    raw["emergency_location"]["captured_at"] = invalid
    before = copy.deepcopy(raw)
    with pytest.raises(ValidationError):
        server.Alert(**raw)
    assert raw == before
