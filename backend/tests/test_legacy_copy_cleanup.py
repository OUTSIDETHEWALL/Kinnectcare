from datetime import datetime, timezone
from pathlib import Path

import billing_access_notifications as ban


def test_courtesy_ending_notice_omits_permanent_two_person_allowance_wording():
    at = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    evidence = {
        "episode": {
            "id": "ep-copy-check",
            "expired_at": "2026-12-07T20:00:00+00:00",
            "confirmed_at": "2026-12-07T20:05:00+00:00",
            "courtesy_until": "2026-12-14T20:00:00+00:00",
            "sos_until": "2026-12-21T20:00:00+00:00",
            "paid_courtesy": True,
        }
    }
    _, key, text, _ = ban.stage_notice(evidence, at)
    assert key == "courtesy_ending"
    assert "permanent two-person allowance" not in text.lower()
    assert "other active coverage" in text.lower()
    assert "SOS protection continues until the stated safety deadline." in text


def test_server_member_limit_copy_references_silver_gold_instead_of_unlimited_family_plan():
    src = (Path(__file__).resolve().parents[1] / "server.py").read_text(encoding="utf-8")
    assert "Free plan allows up to" not in src
    assert "Upgrade to the Family Plan for unlimited members." not in src
    assert "Upgrade to Silver (up to 3 people) or Gold (up to 9 people) to add more members." in src
