"""8 ธ.ค. 2569 — ชุดน้ำ/DW: วิเคราะห์สาเหตุ (อ่านอย่างเดียว) · สรุป UF เรียงหนักสุดก่อน · เตือนช่วงเว้น 2 วัน (สวิตช์ปิดเป็นค่าเริ่มต้น)"""
import os
import re
from datetime import date, datetime

from hd_module import fluid_audit as fa
from hd_module import long_gap as lg
from hd_module import uf_watch as uw

ROOT = os.path.dirname(os.path.dirname(__file__))


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def S(idwg=None, post=None, goal=None, idh=False, cramp=False, pre_sbp=None, gap=2):
    return {"idwg": idwg, "post_weight": post, "uf_goal": goal, "actual_uf": None, "idh": idh, "cramp": cramp, "pre_sbp": pre_sbp, "gap_days": gap}


# ───── classify ─────
def test_high_gain_group_and_hours_needed():
    c = fa.classify([S(3.5, 50.2, 3500), S(3.4, 50.1, 3400), S(3.6, 50.3, 3600), S(3.5, 50.0, 3500)], 50, 4)
    assert c["primary"] == "gain" and c["idwg_pct"] == 7.0 and c["over_ceiling"] == 4
    assert any("ต้องใช้เวลาฟอก" in t for t in c["suggestions"])


def test_dw_low_when_symptoms_without_high_gain():
    c = fa.classify([S(1.5, 50.0, 1500, idh=True), S(1.6, 50.1, 1600, cramp=True), S(1.4, 49.9, 1400), S(1.5, 50.0, 1500, idh=True)], 50, 4)
    assert c["groups"] == ["dw_low"] and c["symptom_sessions"] == 3


def test_symptoms_with_high_gain_is_gain_not_dw_low():
    c = fa.classify([S(3.5, 50, 3500, idh=True), S(3.5, 50, 3500, idh=True), S(3.5, 50, 3500, cramp=True)], 50, 4)
    assert "gain" in c["groups"] and "dw_low" not in c["groups"]


def test_carry_over_plan_counts_sessions():
    c = fa.classify([S(1.5, 51.0, 1500), S(1.5, 51.1, 1500), S(1.5, 50.9, 1500), S(1.5, 51.0, 1500)], 50, 4)
    assert c["primary"] == "carry" and c["post_minus_dw"] == 1.0 and c["reached_dw"] == 0
    assert any("≈ 1 รอบ" in t for t in c["suggestions"])          # เพดาน 2.6 − ขึ้น 1.5 = 1.1 กก./รอบ ≥ ค้าง 1.0


def test_carry_with_no_room_says_extend_or_add_session():
    c = fa.classify([S(2.6, 51.0, 2600), S(2.6, 51.0, 2600), S(2.6, 51.0, 2600)], 50, 4)
    assert "carry" in c["groups"] and any("ยืดเวลาหรือเพิ่มรอบ" in t for t in c["suggestions"])


def test_time_group_when_rate_high_but_gain_ok():
    c = fa.classify([S(1.8, 50, 3000), S(1.9, 50, 3000), S(1.8, 50, 3000)], 50, 4)        # 15 mL/kg/h ทั้งที่ขึ้น 3.6%
    assert c["groups"] == ["time"]


def test_dw_high_needs_reach_no_symptoms_and_high_pre_bp():
    c = fa.classify([S(1.5, 50.0, 1500, pre_sbp=170), S(1.5, 50.1, 1500, pre_sbp=165), S(1.5, 49.9, 1500, pre_sbp=150), S(1.5, 50.0, 1500, pre_sbp=180)], 50, 4)
    assert c["groups"] == ["dw_high"]
    c2 = fa.classify([S(1.5, 50.0, 1500, pre_sbp=170, idh=True), S(1.5, 50.1, 1500, pre_sbp=165), S(1.5, 49.9, 1500, pre_sbp=180)], 50, 4)
    assert "dw_high" not in c2["groups"]


def test_ok_and_nodata():
    assert fa.classify([S(1.5, 50, 1500), S(1.4, 50.1, 1400), S(1.6, 49.9, 1600)], 50, 4)["groups"] == ["ok"]
    assert fa.classify([S(1.5, 50, 1500)], 50, 4)["groups"] == ["nodata"]
    assert fa.classify([S(1.5, 50, 1500)] * 5, None, 4)["groups"] == ["nodata"]
    assert fa.classify([S()] * 4, 50, 4)["groups"] == ["nodata"]


def test_goal_in_litres_is_handled_and_bad_values_ignored():
    c = fa.classify([S(1.5, 50, 3.0), S(1.5, 50, 3.0), S(99, 50, 3.0)], 50, 4)
    assert c["plan_rate"] == 15.0 and c["idwg_kg"] == 1.5


def test_long_gap_difference_is_reported():
    ss = [S(3.6, 50, 3500, gap=3), S(2.4, 50, 2400, gap=2), S(3.8, 50, 3500, gap=3), S(2.2, 50, 2400, gap=2)]
    c = fa.classify(ss, 50, 4)
    assert c["idwg_long_gap"] == 3.7 and c["idwg_short_gap"] == 2.3 and any("ช่วงเว้น 2 วัน" in t for t in c["suggestions"])


def test_kpis_weekly_and_total():
    pats = {1: {"dw": 50.0, "hours": 4.0, "sessions": [
        {"date": date(2026, 11, 30), "uf_goal": 3500, "idwg": 3.5, "idh": True, "post_weight": 50.2},
        {"date": date(2026, 12, 2), "uf_goal": 2000, "idwg": 2.0, "idh": False, "post_weight": 51.0},
        {"date": date(2026, 12, 7), "uf_goal": 2000, "idwg": 2.0, "idh": False, "post_weight": 50.0}]},
        2: {"dw": None, "hours": 4.0, "sessions": [{"date": date(2026, 12, 7), "uf_goal": 9000, "idwg": 5, "idh": True, "post_weight": 60}]}}
    k = fa.kpis(pats)
    assert k["total"] == {"sessions": 3, "over_ceiling_pct": 33.3, "idwg_pct_mean": 5.0, "idh_pct": 33.3, "reached_dw_pct": 66.7,
                          "n_rate": 3, "n_idwg": 3, "n_post": 3}
    assert [w["week_start"] for w in k["weeks"]] == ["2026-11-30", "2026-12-07"] and k["weeks"][0]["sessions"] == 2


def test_patient_note_is_plain_and_has_no_labs():
    c = fa.classify([S(3.5, 50.2, 3500, gap=3), S(2.4, 50.1, 3400, gap=2), S(3.6, 50.3, 3600, gap=3), S(2.5, 50.0, 3500, gap=2)], 50, 4)
    t = fa.patient_note(c)
    assert "2.6 กก." in t and "ช่วงที่เว้นฟอก 2 วัน" in t and "ติดต่อคลินิก" in t
    for w in ("Hb", "HIV", "PTH", "mL/kg", "DW", "IDH", "HN"):
        assert w not in t
    assert fa.patient_note({"primary": "nodata"}) == ""


def test_audit_module_is_read_only():
    code = "\n".join(ln.split("#")[0] for ln in _read("hd_module/fluid_audit.py").split('"""', 2)[2].splitlines()).upper()
    for w in ("INSERT ", "UPDATE ", "DELETE ", "CREATE ", "ALTER ", "DROP ", "COMMIT("):
        assert w not in code, w
    assert "SET TRANSACTION READ ONLY" in code and "CONN.ROLLBACK()" in code and "PUSH" not in code


# ───── UF watch: worst first ─────
def _beds():
    def u(flag, nrk):
        return {"flag": flag, "need_rate_kg": nrk, "text": f"t{nrk}"}
    return [{"bed": 1, "name": "a", "uf": u("high_rate", 14.0)}, {"bed": 2, "name": "b", "uf": u("ok", 5)},
            {"bed": 3, "name": "c", "uf": u("high_rate", 30.5)}, {"bed": 4, "name": "d", "uf": u("caution", 11)},
            {"bed": 5, "name": "e", "uf": u("high_rate", 21.8)}, {"bed": 6, "name": "f", "uf": u("behind", 9)},
            {"bed": 7, "name": "g", "uf": u("high_rate", 16.3)}, {"bed": 8, "name": "h", "uf": u("high_rate", 18.2)},
            {"bed": 9, "name": "i", "uf": u("high_rate", 13.5)}]


def test_handover_default_is_unchanged():
    L = uw.handover_lines(_beds())
    assert L[0] == "💧 UF ต้องดู 8 เตียง:" and len(L) == 7
    assert [x.split(":")[0].strip() for x in L[1:]] == ["เตียง 1", "เตียง 3", "เตียง 5", "เตียง 7", "เตียง 8", "เตียง 9"]
    assert uw.handover_lines(_beds(), worst_first=False) == L


def test_handover_worst_first_orders_by_needed_rate():
    L = uw.handover_lines(_beds(), worst_first=True)
    assert L[0] == "💧 UF ต้องดู 8 เตียง (เกินเพดาน 6 เตียง) — 5 เตียงที่หนักสุด:"
    assert [x.split(":")[0].strip() for x in L[1:6]] == ["เตียง 3", "เตียง 5", "เตียง 8", "เตียง 7", "เตียง 1"]
    assert L[6].startswith("  … และอีก 3 เตียง: 9, 6, 4")
    assert uw.handover_lines([], worst_first=True) == [] and uw.handover_lines(_beds()[1:2], worst_first=True) == ["💧 UF: ทุกเตียงตามแผน"]


def test_handover_caller_keeps_old_call_when_switch_off():
    src = _read("hd_module/shift_handover.py")
    assert 'handover_lines(result["active_beds"], worst_first=_wf) if _wf else handover_lines(result["active_beds"])' in src
    assert "uf_watch_worst_first" in src


# ───── long gap ─────
def test_long_gap_switch_default_off_and_window():
    assert lg.enabled(lambda k, d=None: d) is False and lg.enabled(lambda k, d=None: "on") is True
    assert lg.enabled(lambda k, d=None: 1 / 0) is False
    assert lg.in_window(datetime(2026, 12, 11, 17, 0)) and lg.in_window(datetime(2026, 12, 11, 19, 59))
    assert not lg.in_window(datetime(2026, 12, 11, 16, 59)) and not lg.in_window(datetime(2026, 12, 11, 20, 0))


def test_long_gap_message_is_plain():
    t = lg.message(date(2026, 12, 14), 3, 2.0)
    assert "เว้นฟอก 2 วัน" in t and "วันจันทร์ที่ 14 ธ.ค." in t and "ไม่เกิน 2 กก." in t and "1669" in t
    for w in ("Hb", "HIV", "PTH", "HN", "IDH", "DW"):
        assert w not in t


def test_long_gap_outside_window_does_nothing():
    class Boom:
        def cursor(self):
            raise AssertionError("ต้องไม่แตะฐานข้อมูลนอกช่วงเวลา")
    r = lg.run(Boom(), None, None, now_utc=datetime(2026, 12, 11, 3, 0))        # 10:00 น. ไทย
    assert r["window"] is False and r["sent"] == 0 and r["due"] == 0


def test_routes_roles_and_switch_registration():
    bp = _read("hd_module/blueprint.py")
    assert re.search(r'@hd_bp\.route\("/fluid/audit", methods=\["GET"\]\)\n@require_role\("physician", "admin"\)\ndef fluid_audit_now', bp)
    assert re.search(r'@hd_bp\.route\("/aftercare/long-gap/preview", methods=\["GET"\]\)\n@require_role\("physician", "admin"\)\ndef long_gap_preview', bp)
    assert '"uf_watch_worst_first", "long_gap_reminder",' in bp
    blk = bp[bp.index("def long_gap_preview"):bp.index('@hd_bp.route("/fluid/push"')]
    assert "run_long_gap_cycle(dry_run=True)" in blk and "dry_run=False" not in blk
    init = _read("hd_module/__init__.py")
    assert "_lg.enabled(_gsv_lg) and _lg.in_window(now)" in init
    st = _read("hd_module/templates/hd_settings.html")
    for k in ("uf_watch_worst_first", "long_gap_reminder"):
        assert f'id="setting_{k}"><option value="off">' in st
    assert "server.py" not in _read("hd_module/long_gap.py").split('"""', 2)[2]


def test_fluid_page_audit_is_get_only():
    tpl = _read("hd_module/templates/hd_fluid.html")
    fn = tpl[tpl.index("async function faRun"):tpl.index("async function flPush")]
    assert "/hd/api/v1/fluid/audit" in fn and "/aftercare/long-gap/preview" in fn and "method:" not in fn
