"""7 ธ.ค. 2569 (แพทย์อนุมัติ "ขั้น 2"): ลดข้อความ LINE โดยไม่แตะเหตุการณ์วิกฤต
1) ⚙️ idh_line_once: 🟡 ความดันตก ส่ง LINE ครั้งแรก + อีกครั้งเมื่อ SBP ต่ำกว่าเกณฑ์ (ปิด = ส่งทุกครั้งเหมือนเดิม)
2) ⚙️ order_remind_work_hours: คำสั่งไม่ด่วน งดเตือนซ้ำนอกเวลาทำการ (ปิด = เดิม)"""
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hd_module import order_ack as oa  # noqa: E402
from hd_module import vital_alerts as va  # noqa: E402


class Cur:
    def __init__(self, prior):
        self.prior, self.sql = prior, []

    def execute(self, sql, params=None):
        self.sql.append(sql)

    def fetchall(self):
        return [(m,) for m in self.prior]


def idh(sbp, pre=160, aid=9):
    return {"id": aid, "alert_type": "idh", "severity": "warning", "message": f"SBP ลดลง {pre - sbp} mmHg จากก่อนฟอก ({pre} → {sbp})"}


def msg(sbp, pre=160):
    return idh(sbp, pre)["message"]


def test_switch_off_sends_everything_without_query():
    c = Cur([msg(130)])
    a = [idh(125)]
    assert va.line_filter(c, 1, a, False, 110) is a and c.sql == []
    assert va.idh_line_enabled(lambda k, d=None: d) is False and va.idh_line_enabled(lambda k, d=None: "on") is True
    assert va.idh_line_enabled(lambda k, d=None: 1 / 0) is False


def test_first_idh_of_session_is_sent():
    assert va.line_filter(Cur([]), 1, [idh(135)], True, 110) == [idh(135)]
    assert va.line_filter(Cur([]), 1, [idh(95)], True, 110) == [idh(95)]


def test_repeat_above_floor_not_sent():
    assert va.line_filter(Cur([msg(135)]), 1, [idh(128)], True, 110) == []
    assert va.line_filter(Cur([msg(135), msg(128)]), 1, [idh(110)], True, 110) == []      # 110 ไม่ต่ำกว่า 110


def test_first_drop_below_floor_sent_once():
    assert va.line_filter(Cur([msg(135)]), 1, [idh(109)], True, 110) == [idh(109)]
    assert va.line_filter(Cur([msg(135), msg(109)]), 1, [idh(104)], True, 110) == []     # เคยส่งตอนต่ำกว่าเกณฑ์แล้ว
    assert va.line_filter(Cur([msg(135)]), 1, [idh(118)], True, 120) == [idh(118)]         # เกณฑ์ปรับได้


def test_critical_and_other_kinds_always_sent():
    crit = {"id": 3, "alert_type": "hypotension", "severity": "critical", "message": "SBP 85 < 90 mmHg (เกณฑ์วิกฤต)"}
    hr = {"id": 4, "alert_type": "heart_rate", "severity": "warning", "message": "HR 125"}
    c = Cur([msg(135)])
    assert va.line_filter(c, 1, [crit, hr, idh(128)], True, 110) == [crit, hr]


def test_unreadable_message_is_sent_not_silenced():
    a = {"id": 5, "alert_type": "idh", "severity": "warning", "message": "รูปแบบใหม่"}
    assert va.line_filter(Cur([msg(135)]), 1, [a], True, 110) == [a]
    fast = {"id": 6, "alert_type": "idh", "severity": "warning", "message": "SBP ลดลง 35 mmHg จากครั้งก่อน (150 → 115)"}
    assert va._sbp_now(fast["message"]) == 115


def test_floor_setting_bounds():
    assert va.idh_line_sbp(lambda k, d=None: "") == 110
    assert va.idh_line_sbp(lambda k, d=None: "120") == 120
    assert va.idh_line_sbp(lambda k, d=None: "40") == 110 and va.idh_line_sbp(lambda k, d=None: "abc") == 110


def test_blueprint_filter_is_guarded_and_evaluation_untouched():
    src = open(os.path.join(os.path.dirname(va.__file__), "blueprint.py"), encoding="utf-8").read()
    i = src.index("def _process_vital_alerts(")
    body = src[i:src.index("# ═══════════ Idempotency", i)]
    assert "created = store_alerts(cur, session_id, ctx[\"patient_id\"], alerts)" in body      # การสร้างแจ้งเตือนบนเว็บเหมือนเดิม
    assert "SAVEPOINT sp_idh_line" in body and "ROLLBACK TO SAVEPOINT sp_idh_line" in body and "to_line = created" in body
    assert "return created" in body


def _utc(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


def test_work_hours_thai_mon_sat_6_to_19():
    assert oa.in_work_hours(_utc("2026-12-06T23:00")) is True       # จ. 06:00
    assert oa.in_work_hours(_utc("2026-12-06T22:59")) is False      # จ. 05:59
    assert oa.in_work_hours(_utc("2026-12-07T11:59")) is True       # จ. 18:59
    assert oa.in_work_hours(_utc("2026-12-07T12:00")) is False      # จ. 19:00
    assert oa.in_work_hours(_utc("2026-12-06T05:00")) is False      # อา. 12:00
    assert oa.in_work_hours(datetime(2026, 12, 7, 3, 0)) is True    # naive = UTC
    assert oa.work_hours_enabled(lambda k, d=None: d) is False and oa.work_hours_enabled(lambda k, d=None: "on") is True
    assert "alert" not in oa.NONURGENT_KINDS and set(oa.NONURGENT_KINDS) == {"esa", "lab_ap", "dw"}


def test_default_call_signature_unchanged():
    import inspect
    assert inspect.signature(oa.run_reminders).parameters["work_hours_only"].default is False
    src = open(os.path.join(os.path.dirname(oa.__file__), "blueprint.py"), encoding="utf-8").read()
    assert "oa.run_reminders(conn, lambda m: push_nurse_group(m, fallback_recipients=False), _phys)) if _ord_on else" in src
