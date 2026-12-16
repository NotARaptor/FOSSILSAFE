from backend.database import Database
from backend.services.health_service import HealthService
from backend.utils.hardware import parse_tape_alerts


SAMPLE_SG_LOGS_CLEAN = """    IBM       ULTRIUM-HH6       J451
Tape alert page (ssc-3) [0x2e]
  Read warning: 0
  Write warning: 0
  Hard error: 0
  Media: 0
  Cleaning required: 0
  Cleaning requested: 0
"""

SAMPLE_SG_LOGS_ACTIVE = """    IBM       ULTRIUM-HH6       J451
Tape alert page (ssc-3) [0x2e]
  Read warning: 1
  Write warning: 0
  Hard error: 0
  Cleaning required: 1
"""


def test_parse_tape_alerts_ignores_page_header_and_zero_flags():
    assert parse_tape_alerts(SAMPLE_SG_LOGS_CLEAN) == []
    active = parse_tape_alerts(SAMPLE_SG_LOGS_ACTIVE)
    codes = {a["code"]: a for a in active}
    assert 46 not in codes
    assert 1 in codes and codes[1]["severity"] == "warning"
    assert 20 in codes and codes[20]["severity"] == "critical"


def test_health_service_filters_legacy_parser_artifacts_and_deduplicates(tmp_path):
    db = Database(str(tmp_path / "health.db"))
    drive = "/dev/fossilsafe-drive-nst"

    # Seed legacy parser-artifact warnings (Unknown Alert 46)
    for _ in range(10):
        db.add_tape_alert("HDA044L6", {"code": 46, "name": "Unknown Alert (46)", "severity": "warning", "message": "legacy"}, drive_id=drive)

    hs = HealthService(db)
    res_clean = hs.calculate_drive_health_score(drive, days=30)
    assert res_clean["score"] == 100.0
    assert res_clean["status"] == "healthy"
    assert res_clean["alert_stats"]["parser_artifacts"] == 10
    assert res_clean["alert_stats"]["critical"] == 0
    assert res_clean["alert_stats"]["warning"] == 0

    # Add 3 duplicate Read Warnings in same hour (collapsed to 1 incident -> -10 pts)
    for _ in range(3):
        db.add_tape_alert("HDA044L6", {"code": 1, "name": "Read Warning", "severity": "warning", "message": "read warn"}, drive_id=drive)
    res_warn = hs.calculate_drive_health_score(drive, days=30)
    assert res_warn["score"] == 90.0
    assert res_warn["alert_stats"]["warning"] == 1
    assert res_warn["alert_stats"]["critical"] == 0

    # Add 2 critical incidents -> severe drop with actionable guidance
    db.add_tape_alert("HDA044L6", {"code": 3, "name": "Hard Error", "severity": "critical", "message": "hard err"}, drive_id=drive)
    db.add_tape_alert("HDA044L6", {"code": 20, "name": "Clean Now", "severity": "critical", "message": "clean"}, drive_id=drive)
    res_crit = hs.calculate_drive_health_score(drive, days=30)
    assert res_crit["score"] == 40.0
    assert res_crit["status"] == "critical"
    assert res_crit["alert_stats"]["critical"] == 2
    assert any("Critical TapeAlerts" in r for r in res_crit["recommendations"])
    assert any("Cleaning TapeAlerts" in r for r in res_crit["recommendations"])
    db.close()
