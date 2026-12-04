"""4 ธ.ค. 2569 (แพทย์อนุมัติข้อ 5, 7, 9) — ลดข้อความระบบถึงแพทย์ · ค่าเริ่มต้น = แบบเดิมทุกข้อ"""
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from hd_module import ops_digest as od

ROOT = Path(__file__).resolve().parent.parent
BP = (ROOT / "hd_module" / "blueprint.py").read_text(encoding="utf-8")
NOW = datetime(2026, 12, 5, 0, 30, tzinfo=timezone.utc)      # 07:30 ไทย 5 ธ.ค.
TODAY = date(2026, 12, 5)


def _gs(**kw):
    return lambda k, d=None: kw.get(k, d)


def test_defaults_are_old_behaviour():
    assert od.deploy_mode(_gs()) == "each" and od.night_mode(_gs()) == "always" and od.handover_confirm_on(_gs()) is False
    assert od.deploy_mode(_gs(deploy_notify_mode="xx")) == "each"            # ค่าแปลก = แบบเดิม
    assert od.night_mode(_gs(night_report_mode="FAIL_ONLY ")) == "fail_only"
    html = (ROOT / "hd_module" / "templates" / "hd_settings.html").read_text(encoding="utf-8")
    assert 'id="setting_deploy_notify_mode"><option value="each">' in html
    assert 'id="setting_night_report_mode"><option value="always">' in html
    assert 'id="setting_handover_resend_confirm"><option value="off">' in html
    assert '"deploy_notify_mode", "night_report_mode", "handover_resend_confirm"' in BP


def test_no_extra_lines_keeps_brief_identical():
    msg = "หัว\nเนื้อ\n━━━━━━━━━━━━\n📊 Dashboard"
    assert od.insert_before_footer(msg, []) == msg and od.insert_before_footer(msg, [""]) == msg and od.insert_before_footer(msg, None) == msg
    out = od.insert_before_footer(msg, ["ก", "", "ข"])
    assert out == "หัว\nเนื้อ\n🛠 ระบบ\nก\nข\n━━━━━━━━━━━━\n📊 Dashboard"
    assert od.insert_before_footer("ไม่มีเส้น", ["ก"]).endswith("🛠 ระบบ\nก")


def test_deploy_log_and_line():
    log = ""
    for i, h in enumerate((30, 20, 3, 1)):
        log = od.record_deploy(log, f"abc{i}000xyz", NOW - timedelta(hours=h))
    log = od.record_deploy(log, "abc3000xyz", NOW - timedelta(minutes=30))     # commit เดิมบูตซ้ำ = ไม่นับซ้ำ
    assert len(json.loads(log)) == 4
    line = od.deploy_line(log, NOW)
    assert "3 เวอร์ชัน" in line and "ล่าสุด abc3000" in line and "(07:00 น.)" in line
    assert od.deploy_line("", NOW) == "" and od.deploy_line("{bad", NOW) == ""
    assert od.deploy_line(od.record_deploy("", "old1234", NOW - timedelta(days=3)), NOW) == ""
    big = ""
    for i in range(50):
        big = od.record_deploy(big, f"{i:07d}", NOW)
    assert len(json.loads(big)) == od.DEPLOY_KEEP


def _ex(d, **kw):
    return json.dumps(dict({"date": d, "ok": 12, "failed": 0, "drive_failed": 0, "error": None}, **kw))


def _bk(at, **kw):
    return json.dumps(dict({"at": at, "gcs": "gs://x", "verify": True, "restore": None}, **kw))


def test_night_lines_ok_problem_and_missing():
    ok = od.night_lines(_ex("2026-12-04"), _bk("2026-12-04T23:00:12+00:00"), TODAY)
    assert ok == ["📦 สำเนาบันทึก 22:30 ✓ 12 ไฟล์", "💾 สำรองฐานข้อมูล 23:00 ✓"]
    # งานไม่ได้รันเมื่อคืน (ผลค้างของวันก่อน) → ต้องเตือน ไม่เงียบ
    miss = od.night_lines(_ex("2026-12-03"), _bk("2026-12-03T23:00:12+00:00"), TODAY)
    assert all(x.startswith("⚠️") and "ไม่พบผล" in x for x in miss)
    assert all(x.startswith("⚠️") for x in od.night_lines("", "", TODAY))
    assert all(x.startswith("⚠️") for x in od.night_lines("{bad", "[1]", TODAY))
    bad = od.night_lines(_ex("2026-12-04", failed=2), _bk("2026-12-04T23:00:12+00:00", verify=False), TODAY)
    assert "มีปัญหา" in bad[0] and "ล้มเหลว 2" in bad[0] and "มีปัญหา" in bad[1]
    assert "มีปัญหา" in od.night_lines(_ex("2026-12-04"), _bk("2026-12-04T23:00:12+00:00", restore={"ok": False}), TODAY)[1]
    assert "มีปัญหา" in od.night_lines(_ex("2026-12-04"), _bk("2026-12-04T23:00:12+00:00", gcs=None), TODAY)[1]
    assert od.night_lines(_ex("2026-12-04"), _bk("2026-12-05T06:10:00+00:00"), TODAY)[1].endswith("✓")   # กดสำรองเองเช้านี้


def test_export_quiet_only_when_clean():
    assert od.export_has_problem({"ok": 5, "failed": 0}) is False
    for r in ({"error": "x"}, {"failed": 1}, {"drive_failed": 1}):
        assert od.export_has_problem(r) is True
    st = json.loads(od.export_status({"ok": 5, "failed": 0, "trigger": "scheduled"}, date(2026, 12, 4), NOW))
    assert st["date"] == "2026-12-04" and st["ok"] == 5 and st["error"] is None


def test_handover_record():
    log = od.handover_record("", TODAY, "morning", "อัตโนมัติ", NOW.replace(hour=5, minute=10))
    assert od.handover_sent(log, TODAY, "morning") == {"at": "12:10", "by": "อัตโนมัติ"}
    assert od.handover_sent(log, TODAY, "afternoon") is None
    assert od.handover_sent(log, TODAY + timedelta(days=1), "morning") is None      # วันใหม่ = ยังไม่ส่ง
    assert od.handover_sent("{bad", TODAY, "morning") is None
    for i in range(30):
        log = od.handover_record(log, TODAY + timedelta(days=i), "morning", "x", NOW)
    assert len(json.loads(log)) == od.HANDOVER_KEEP


def test_wiring():
    i = BP.index("def run_daily_export(")
    body = BP[i:BP.index("SUMMARY_REMIND_STAGES")]
    assert 'if trigger == "scheduled":' in body and "if push_fn and ids and not _quiet_ok:" in body   # กดส่งเอง = แจ้งผลเสมอ
    i = BP.index("def announce_deploy_once():")
    body = BP[i:BP.index("def run_med_photo_sync():")]
    assert body.index("_claim_once(current_app") < body.index('_od.deploy_mode(get_setting_value) == "daily"') < body.index("🚀 Deploy สำเร็จ")
    i = BP.index("def handover_push():")
    body = BP[i:BP.index("def _handover_mark_sent(")]
    assert 'not data.get("force")' in body and 'r.get("sent"' in body      # แก้: เดิมอ่านคีย์ "ok" → ขึ้น "ส่งไม่สำเร็จ" ทุกครั้ง
    i = BP.index("def run_morning_brief(")
    body = BP[i:i + 2500]
    assert "extra_lines=extra" in body and 'night_mode(get_setting_value) == "fail_only"' in body
    hv = (ROOT / "hd_module" / "templates" / "hd_handover.html").read_text(encoding="utf-8")
    assert "d.needs_confirm" in hv and "force:true" in hv
