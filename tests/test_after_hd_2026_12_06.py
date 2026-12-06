"""6 ธ.ค. 2569 (แพทย์อนุมัติ) — 🌿 ดูแลหลังฟอก: คำถามหลังฟอก + งบน้ำส่วนตัว (สวิตช์ปิดเป็นค่าเริ่มต้น)
ต้องคงไว้: สวิตช์ปิด = ทุกอย่างเหมือนเดิม · ไม่แตะ server.py · น้ำหนักบ้านไม่ใช้คำนวณ UF · แพทย์เห็นชอบก่อนใช้งบ"""
import os
import subprocess
from datetime import date, datetime, timedelta, timezone

import pytest

from hd_module import after_hd as ah
from hd_module import uf_coach as uc

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TH = timezone(timedelta(hours=7))


def _src(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def S(good, bad=()):
    return [{"idwg": g, "bad": False} for g in good] + [{"idwg": g, "bad": True} for g in bad]


# ── งบน้ำ: ตัวคำนวณ ─────────────────────────────────────────────────────────
def test_not_enough_data_uses_standard_and_says_so():
    for sess in ([], S([1.5, 2.0, 2.2]), S([1.0, 1.2], [2.0, 2.5, 2.8, 3.0])):      # น้อยรอบ / รอบราบรื่นไม่ถึง 3
        b = ah.compute_budget(sess, 60, 4)
        assert (b["kg"], b["basis"]) == (2.4, "standard") and "ข้อมูลยังไม่พอ" in b["reason"]


def test_personal_budget_from_own_sessions():
    b = ah.compute_budget(S([1.2, 1.5, 1.8, 2.0, 2.1, 2.2], [2.6, 2.9, 3.1]), 60, 4)
    assert (b["kg"], b["basis"], b["tolerated"], b["trouble"], b["n"], b["n_bad"]) == (2.1, "personal", 2.1, 2.9, 9, 3)
    b = ah.compute_budget(S([1.5, 2.0, 2.5, 2.8, 3.0, 3.2], [2.4, 2.6]), 60, 4)           # เคยไม่ราบรื่นที่ 2.5 → งบต้องต่ำกว่าจุดนั้น
    assert b["kg"] == 2.3 and b["trouble"] == 2.5 and "ต่ำกว่าจุดนั้น" in b["reason"]
    b = ah.compute_budget(S([1.5, 2.0, 2.2, 2.3, 2.5, 2.6], [1.0]), 70, 4)                # รอบไม่ราบรื่นรอบเดียว ยังไม่นับเป็นแบบแผน
    assert b["kg"] == 2.5 and b["trouble"] is None


def test_safety_ceiling_and_floor():
    b = ah.compute_budget(S([3.0, 3.2, 3.5, 3.8, 4.0, 4.2]), 60, 4)       # ทนได้มาก แต่ไม่ให้เกิน 4.5% ของน้ำหนักแห้ง
    assert b["kg"] == 2.7 == b["ceiling"] and "เพดานความปลอดภัย" in b["reason"]
    b = ah.compute_budget(S([2.0, 2.2, 2.4, 2.5, 2.6, 2.8]), 50, 3)        # ฟอก 3 ชม. → เพดานจาก 13 mL/kg/h = 1.95
    assert b["kg"] == 1.9 and b["ceiling"] == 1.9
    b = ah.compute_budget(S([0.3, 0.4, 0.5, 0.5, 0.6, 0.7], [0.6, 0.7]), 45, 4)
    assert b["kg"] == 1.0 == b["floor"]
    for dw in (None, "", 0, 10, 400, "abc"):
        assert ah.compute_budget(S([2, 2, 2, 2, 2, 2]), dw, 4) is None
    b = ah.compute_budget([{"idwg": None, "bad": False}, {"idwg": -1, "bad": False}, {"idwg": 12, "bad": True}, {"idwg": "x"}], 60, 4)
    assert b["n"] == 0 and b["basis"] == "standard"                         # ค่าผิดปกติไม่ถูกนำมาคิด


def test_budget_never_exceeds_ceiling_property():
    import random
    rnd = random.Random(6)
    for _ in range(400):
        dw = rnd.uniform(35, 110)
        sess = [{"idwg": rnd.uniform(0.2, 6), "bad": rnd.random() < 0.3} for _ in range(rnd.randint(0, 24))]
        b = ah.compute_budget(sess, dw, rnd.choice([3, 3.5, 4, 4.5, 5]))
        assert b["floor"] <= b["kg"] <= b["ceiling"] <= round(dw * 0.045, 1) + 1e-9
        assert b["basis"] in ("personal", "standard") and b["reason"]


# ── คำถามหลังฟอก ────────────────────────────────────────────────────────────
def test_answer_parsing_and_red_flags():
    a, err = ah.parse_answer({"band": "2h", "symptoms": ["cramp", "zzz", "chest"], "note": "  เพลีย   ถึงเย็น "})
    assert err is None and a["band"] == "2h" and a["keys"] == ["cramp", "chest"] and a["flagged"] is True and a["note"] == "เพลีย ถึงเย็น"
    a, _ = ah.parse_answer({"band": "lt30", "symptoms": []})
    assert a["symptoms"] == ah.NO_SYMPTOM and a["flagged"] is False
    for k in ah.RED_SYMPTOMS:
        assert ah.parse_answer({"band": "1h", "symptoms": [k]})[0]["flagged"] is True
    for k in ("tired", "dizzy", "cramp", "nausea", "headache", "insomnia"):
        assert ah.parse_answer({"band": "1h", "symptoms": [k]})[0]["flagged"] is False
    for bad in ({}, None, {"band": "x"}, {"band": ""}):
        assert ah.parse_answer(bad)[0] is None and ah.parse_answer(bad)[1]
    assert len(ah.parse_answer({"band": "1h", "note": "ก" * 500})[0]["note"]) == 200


def test_quiet_hours_and_message():
    for h, quiet in ((20, False), (21, True), (23, True), (0, True), (6, True), (7, False), (12, False)):
        assert ah.is_quiet(datetime(2026, 12, 7, h, 30, tzinfo=TH)) is quiet
    msg = ah.question_text("https://x/hd/recovery/5/tok", "เมื่อวาน")
    assert "https://x/hd/recovery/5/tok" in msg and "1669" in msg and "เมื่อวาน" in msg and "ไม่มีเจ้าหน้าที่เฝ้าตอบ" in msg
    for word in ("Hb", "HIV", "ผลเลือด"):
        assert word not in msg
    assert ah.token_kind(12) == "rec12"


def test_switches_default_off_and_settings():
    assert ah.enabled(lambda k, d="": d, ah.SWITCH_RECOVERY) is False and ah.enabled(lambda k, d="": "on", ah.SWITCH_BUDGET) is True

    def boom(*_a):
        raise RuntimeError("x")
    assert ah.enabled(boom, ah.SWITCH_RECOVERY) is False                    # อ่านไม่ได้ = ปิด
    assert ah.delay_hours(lambda k, d="": "") == 3.0 and ah.delay_hours(lambda k, d="": "5") == 5.0
    assert ah.delay_hours(lambda k, d="": "99") == 3.0 and ah.delay_hours(boom) == 3.0
    assert not hasattr(ah, "pilot_hns") and "post_hd_recovery_hns" not in _src("hd_module/blueprint.py")      # 6 ธ.ค.: แพทย์สั่งเอากลุ่มนำร่องออก — เปิด = ถามทุกคน
    assert "นำร่อง" not in _src("hd_module/templates/hd_settings.html") and "นำร่อง" not in _src("hd_module/templates/hd_aftercare.html")


# ── ถ้อยคำถึงผู้ป่วย: ตรงตามจริง ไม่สัญญาผล ────────────────────────────────
def test_patient_wording_is_truthful_about_the_source():
    p = ah.summary_note(2.1, 1.8, "วันพุธที่ 9 ธ.ค. 2569", "personal")
    assert "ไม่เกิน 2.1 กก." in p and "✅ อยู่ในงบ" in p and "ประวัติการฟอกของคุณเอง" in p and "มักฟอกได้ราบรื่นกว่า" in p
    for src in ("standard", "manual", None):
        t = ah.summary_note(2.4, 2.9, "", src)
        assert "ประวัติการฟอกของคุณ" not in t and "แพทย์กำหนดให้เหมาะกับคุณ" in t and "เกินงบ 0.5 กก." in t
    assert "อยู่ในงบ" not in ah.summary_note(2.1, None) and "เกินงบ" not in ah.summary_note(2.1, None)
    for t in (p, ah.coach_tag("personal"), ah.coach_tag("manual")):
        for promise in ("จะไม่", "รับรอง", "แน่นอน", "หายขาด", "UF"):
            assert promise not in t


# ── ตัวตอบน้ำหนักทาง LINE ──────────────────────────────────────────────────
class Cur:
    """จำลอง cursor: ตอบตามคำใน SQL"""
    def __init__(self, switch="off", approved=None, source="personal", fail_budget=False):
        self.switch, self.approved, self.source, self.fail = switch, approved, source, fail_budget
        self.sql, self._last = [], None

    def execute(self, sql, args=None):
        self.sql.append((sql, args))
        self._last = sql
        if self.fail and "hd_fluid_budgets" in sql:
            raise RuntimeError("relation does not exist")

    def fetchone(self):
        s = self._last
        if "FROM hd_settings" in s:
            return (self.switch,)
        if "FROM hd_fluid_budgets" in s:
            return (self.approved, self.source) if self.approved is not None else None
        if "FROM hd_patient_mapping" in s:
            return (7, "นายทดสอบ", 60.0, "จ/พ/ศ", None)
        if "FROM hd_sessions" in s:
            return (60.2, date(2026, 11, 16))
        return None


def _coach(cur):
    return uc.weight_coach(cur, "99999", 61.9, setting_pct="4", today=date(2026, 11, 17))


def test_coach_unchanged_when_switch_off_or_not_approved_or_broken():
    base, _ = _coach(Cur("off", approved=2.1))
    assert "ไม่ควรเกิน 2.4 กก. (4% ของน้ำหนักแห้ง 60.0 กก.)" in base and "งบน้ำส่วนตัว" not in base
    assert _coach(Cur("on", approved=None))[0] == base               # เปิดสวิตช์ แต่แพทย์ยังไม่เห็นชอบ
    assert _coach(Cur("on", approved=2.1, fail_budget=True))[0] == base     # ตารางล้ม → ระบบเดิม
    c = Cur("off", approved=2.1)
    _coach(c)
    assert not any("hd_fluid_budgets" in s for s, _ in c.sql)         # สวิตช์ปิด = ไม่อ่านตารางงบเลย


def test_coach_uses_approved_personal_budget():
    c = Cur("on", approved=1.5, source="personal")
    txt, ctx = _coach(c)                                              # ขึ้น 1.7 กก. — เกณฑ์เดิม 2.4 ผ่าน · งบส่วนตัว 1.5 เกิน
    assert "ไม่ควรเกิน 1.5 กก. (2.5% ของน้ำหนักแห้ง 60.0 กก.)" in txt and "🟠 ขึ้นเกินเกณฑ์แล้ว 0.2 กก." in txt
    assert "งบน้ำส่วนตัว" in txt and "ประวัติการฟอกของคุณเอง" in txt and ctx["personal_budget_kg"] == 1.5
    ins = [a for s, a in c.sql if s.startswith("INSERT INTO hd_home_weights")][0]
    assert ins == ("99999", 61.9, 1.7, True)                           # ธง "เกิน" ที่บันทึก ใช้งบเดียวกับที่บอกผู้ป่วย
    txt, _ = _coach(Cur("on", approved=3.0, source="manual"))
    assert "🟢" in txt and "แพทย์กำหนดให้เหมาะกับคุณ" in txt and "ประวัติการฟอกของคุณ" not in txt


# ── จุดเชื่อมในระบบ ─────────────────────────────────────────────────────────
def test_wiring_and_guards():
    bp = _src("hd_module/blueprint.py")
    for route in ('@hd_web.route("/aftercare")', '@hd_web.route("/recovery/<int:session_id>/<token>")', '@hd_bp.route("/recovery/submit", methods=["POST"])',
                  '@hd_bp.route("/aftercare/recovery/run", methods=["POST"])', '@hd_bp.route("/aftercare/budgets/hn/<hn>/approve", methods=["POST"])',
                  '@hd_bp.route("/aftercare/budgets/approve-all", methods=["POST"])'):
        assert route in bp, route
    for fn in ("aftercare_budget_approve", "aftercare_budget_revoke", "aftercare_budget_approve_all", "aftercare_budgets_refresh", "aftercare_recovery_run"):
        i = bp.index("def " + fn + "(")
        assert '@require_role("physician", "admin")' in bp[i - 120:i], fn          # เห็นชอบ/ส่ง = แพทย์เท่านั้น
    assert '"post_hd_recovery", "post_hd_recovery_delay_h",' in bp and '"fluid_budget",' in bp
    assert 'if not dry and not _ah.enabled(get_setting_value, _ah.SWITCH_RECOVERY):' in bp
    assert "[flex] + ([{\"type\": \"text\", \"text\": _fb_note}] if _fb_note else [])" in bp
    init = _src("hd_module/__init__.py")
    assert "from .after_hd import SQL as _ah_sql" in init
    assert "_ah_on = _ah.enabled(_gsv_ah, _ah.SWITCH_RECOVERY)" in init and "recovery_track_switch(_ah_on)" in init
    assert "if _ah_on and not _ah.is_quiet(now):" in init
    assert init.index("recovery_track_switch(_ah_on)") < init.index("if _ah_on and not _ah.is_quiet(now):")      # จำเวลาเปิดแม้ช่วงงดส่ง
    st = _src("hd_module/templates/hd_settings.html")
    for key in ("post_hd_recovery", "post_hd_recovery_delay_h", "fluid_budget"):
        assert f'id="setting_{key}"' in st and f'id="status_{key}"' in st
    assert st.count('<option value="off">ปิด (ค่าเริ่มต้น)</option>') >= 2
    assert '<a href="/hd/aftercare" data-roles="physician,nurse,admin">' in _src("hd_module/templates/hd_base.html")
    form = _src("hd_module/templates/hd_recovery_form.html")
    assert "{{ emergency }}" in form and 'href="tel:1669"' in form and "/hd/api/v1/recovery/submit" in form


def test_server_py_and_uf_logic_untouched():
    out = subprocess.run(["git", "diff", "--stat", "HEAD", "--", "server.py", "patient_master_registry.py", "hd_module/uf_guard.py",
                          "hd_module/home_weight.py", "hd_module/idh_fingerprint.py", "hd_module/patient_summary.py"],
                         cwd=ROOT, capture_output=True, text=True)
    assert out.stdout.strip() == ""
    mod = _src("hd_module/after_hd.py")
    for forbidden in ("uf_goal", "UPDATE hd_sessions", "UPDATE hd_prescriptions", "UPDATE hd_patient_mapping", "antihiv", "push_fn(gid"):
        assert forbidden not in mod, forbidden                         # โมดูลนี้ไม่ตั้ง UF ไม่แก้ใบสั่ง/ทะเบียน ไม่แตะผล HIV


# ── ถามเฉพาะรอบที่จบหลังเปิดสวิตช์ (ไม่ถามย้อนหลัง) ─────────────────────────
class SinceConn:
    """จำลอง hd_settings 1 คีย์ + จับพารามิเตอร์ของคำสั่งหารอบที่ถึงเวลา"""
    def __init__(self, since=None):
        self.store = {ah.KEY_SINCE: since} if since else {}
        self.due_args, self.commits = None, 0
        outer = self

        class C:
            def __enter__(s2):
                return s2

            def __exit__(s2, *a):
                return False

            def execute(s2, sql, args=None):
                s2.last = sql
                if sql.startswith("DELETE FROM hd_settings"):
                    outer.store.pop(args[0], None)
                elif sql.startswith("INSERT INTO hd_settings"):
                    outer.store[args[0]] = args[1]
                elif "FROM hd_sessions" in sql:
                    outer.due_args = args

            def fetchone(s2):
                v = outer.store.get(ah.KEY_SINCE)
                return (v,) if v else None

            def fetchall(s2):
                return []
        self._c = C

    def cursor(self):
        return self._c()

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass


NOON = datetime(2026, 12, 7, 5, 0)          # 12:00 น. เวลาไทย


def _send(conn, now=NOON, dry=False):
    return ah.send_due(conn, lambda *a: True, lambda hn: "U1", lambda k, d="": d, "https://x", lambda *a: "t", now_utc=now, dry_run=dry)


def test_first_run_after_switch_on_records_the_time_and_asks_nothing_older():
    c = SinceConn()
    out = _send(c)
    assert c.store[ah.KEY_SINCE] == "2026-12-07T05:00:00" and out["since"] == "2026-12-07T05:00:00Z"
    assert c.due_args == (NOON - timedelta(hours=3), NOON)          # ต้องจบหลังเปิดสวิตช์ และจบมาแล้ว ≥ 3 ชม. → ตอนเปิดไม่มีรอบไหนเข้าเกณฑ์
    later = NOON + timedelta(hours=5)
    _send(c, later)
    assert c.store[ah.KEY_SINCE] == "2026-12-07T05:00:00"            # เวลาเริ่มไม่เลื่อน
    assert c.due_args == (later - timedelta(hours=3), NOON)          # รอบที่จบหลังเปิด (ช่วง 12:00–14:00) ถูกถาม


def test_since_older_than_lookback_uses_lookback_and_off_clears():
    c = SinceConn("2026-11-01T00:00:00")
    _send(c)
    assert c.due_args == (NOON - timedelta(hours=3), NOON - timedelta(hours=ah.LOOKBACK_H))
    assert ah.track_switch(c, False, NOON) is None and ah.KEY_SINCE not in c.store      # ปิดสวิตช์ = ล้าง
    assert ah.track_switch(c, False, NOON) is None                                       # ปิดซ้ำ ไม่พัง
    again = NOON + timedelta(days=2)
    assert ah.track_switch(c, True, again) == again and c.store[ah.KEY_SINCE] == again.isoformat()   # เปิดใหม่ = นับใหม่
    c2 = SinceConn("ไม่ใช่วันที่")
    assert ah.track_switch(c2, True, NOON) == NOON                                        # ค่าเสีย → เริ่มนับใหม่


def test_preview_never_writes_and_quiet_hours_still_record_the_time():
    c = SinceConn()
    out = _send(c, dry=True)
    assert c.store == {} and out["due"] == 0 and c.due_args == (NOON - timedelta(hours=3), NOON)     # ดูตัวอย่างตอนยังไม่เปิด = 0 รอบ ไม่บันทึกอะไร
    night = datetime(2026, 12, 7, 15, 0)                               # 22:00 น. เวลาไทย
    c = SinceConn()
    out = _send(c, night)
    assert out["quiet"] is True and c.store[ah.KEY_SINCE] == "2026-12-07T15:00:00" and c.due_args is None   # งดส่ง แต่จำเวลาเปิดแล้ว
