"""7 ธ.ค. 2569 (แพทย์อนุมัติ ชุด 1–3) — 💊 Lab→Order → รายการยา: จับคู่ตามตัวยา · ฟอร์มยืนยัน · คอร์สและนัดตรวจซ้ำ
แพทย์สั่ง: "ใช้งานง่าย ไม่ซับซ้อน แต่ต้องแม่นยำถูกต้อง ตรงกับคำสั่งของผม"
หลัก: สิ่งที่ลงรายการยา = ช่องที่แพทย์ยืนยันทุกตัวอักษร · ระบบไม่เดา ไม่ตัดข้อความเงียบ ๆ ไม่เขียนทับยาคนละตัว ไม่หยุดยาเอง"""
import os
import re
from datetime import date

from hd_module import med_form as mf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as fh:
        return fh.read()


BP = _read("hd_module", "blueprint.py")


# ── ชุด 1: ตัวยา ──
def test_ident_separates_drugs_that_were_lumped_together():
    assert mf.ident("Venofer")[0] == "iron_iv" and mf.ident("Iron sucrose")[0] == "iron_iv"
    assert mf.ident("Ferrous fumarate", "IV")[0] == "iron_po"            # ชื่อเจาะจงชนะช่องทางให้ (ค่าเริ่มของตารางคือ IV)
    assert mf.ident("FBC")[0] == "iron_po"
    assert mf.ident("Calcitriol")[0] == "vitd_active" and mf.ident("Alpha D3")[0] == "vitd_active" and mf.ident("Alfacalcidol")[0] == "vitd_active"
    assert mf.ident("Vitamin D2")[0] == "vitd_nutri" and mf.ident("Ergocalciferol")[0] == "vitd_nutri" and mf.ident("Vit D3")[0] == "vitd_nutri"
    assert mf.ident("CaCO3 (1.5)")[0] == "binder_caco3" == mf.ident("Calcium carbonate")[0]
    assert mf.ident("Sevelamer")[0] == "binder_sevelamer" and mf.ident("Lanthanum")[0] == "binder_lanthanum"
    assert len({mf.ident(n)[0] for n in ("Venofer", "Ferrous fumarate", "Calcitriol", "Vitamin D2", "CaCO3", "Sevelamer")}) == 6


def test_generic_names_are_ambiguous_unless_route_is_clear():
    assert mf.ident("Iron", "IV")[0] == "iron_iv" and mf.ident("Iron", "PO")[0] == "iron_po"
    assert mf.ident("Iron", "") == (None, "iron")                         # กำกวม → ผู้เรียกต้องไม่เดา
    assert mf.ident("Vitamin D") == (None, None)                          # ไม่รู้ว่า D2 หรือ active
    assert mf.ident("Amlodipine") == (None, None)


# ── ชุด 2: เติมฟอร์มจากข้อความจริงของแพทย์ (ช่วยกรอก) ──
def _s(text, note=""):
    return {k: v for k, v in mf.suggest(text, note).items() if v not in ("", None)}


def test_prefill_from_the_doctors_real_orders():
    assert _s("เพิ่มVitamin D2 2 cap oralทุกวันจันทร์", "พยาบาลแจ้งคนไข้ด้วยครับ") == {
        "drug_name": "Vitamin D2", "dose": "2 cap", "route": "PO", "frequency": "ทุกวันจันทร์", "ident": "vitd_nutri"}
    assert _s("Venofer 100 mg iv ทุก 1 week ติดต่อกัน 3เดือน", "F/U Iron profile 3เดือน") == {
        "drug_name": "Venofer", "dose": "100 mg", "route": "IV", "frequency": "ทุก 1 week", "course_weeks": 13, "recheck_weeks": 13,
        "recheck_note": "Iron profile", "ident": "iron_iv"}
    assert _s("CaCO3 (1.5) 1 tab tid กับอาหาร") == {"drug_name": "CaCO3 (1.5)", "dose": "1 tab", "route": "PO", "frequency": "tid", "ident": "binder_caco3"}
    assert _s("Ferrous fumarate 200 mg 1x3 pc")["drug_name"] == "Ferrous fumarate"


def test_prefill_from_protocol_texts():
    a = _s("Iron sucrose 100 mg IV หลังฟอก × 5 ครั้งติดต่อกัน แล้วตรวจ TSAT/Ferritin ซ้ำใน 4–8 สัปดาห์")
    assert (a["drug_name"], a["dose"], a["route"], a["frequency"], a["recheck_weeks"], a["recheck_note"]) == \
        ("Iron sucrose", "100 mg", "IV", "หลังฟอก × 5 ครั้ง", 8, "TSAT/Ferritin") and "course_weeks" not in a
    b = _s("Vitamin D2 20,000 IU สัปดาห์ละครั้ง × 8 สัปดาห์ แล้วตรวจซ้ำ")
    assert (b["dose"], b["frequency"], b["course_weeks"], b["recheck_weeks"]) == ("20,000 IU", "สัปดาห์ละครั้ง", 8, 8)
    c = _s("เริ่ม/เพิ่ม calcitriol 0.25–0.5 mcg หลังฟอก หรือ cinacalcet 25 mg/วัน (ถ้า Ca ไม่ต่ำ)")
    assert (c["drug_name"], c["dose"], c["route"]) == ("Calcitriol", "0.25–0.5 mcg", "PO")     # "หลังฟอก" ไม่ได้แปลว่า IV


def test_unreadable_text_leaves_fields_blank_instead_of_guessing():
    assert _s("ทบทวน calcium / active vitamin D (แคลเซียมต่ำ)") == {}
    assert mf.suggest("")["drug_name"] == "" and mf.suggest(None)["dose"] == ""


# ── ชุด 2: ตรวจฟอร์ม ──
GOOD = {"mode": "new", "drug_name": " Venofer ", "dose": "100 mg", "route": "iv", "frequency": "ทุก 1 week", "course_weeks": 13,
        "recheck_weeks": "13", "recheck_note": "Iron profile"}


def test_validate_keeps_exactly_what_the_doctor_confirmed():
    c, err = mf.validate(GOOD)
    assert err is None
    assert (c["drug_name"], c["dose"], c["route"], c["frequency"], c["course_weeks"], c["recheck_weeks"], c["recheck_note"]) == \
        ("Venofer", "100 mg", "IV", "ทุก 1 week", 13, 13, "Iron profile")


def test_validate_rejects_instead_of_truncating_or_guessing():
    for patch, word in (({"drug_name": ""}, "ชื่อยา"), ({"dose": ""}, "ขนาด"), ({"frequency": ""}, "ความถี่"), ({"route": ""}, "ทางให้"),
                        ({"route": "ทางปาก"}, "ทางให้"), ({"dose": "x" * 51}, "ยาวเกิน"), ({"drug_name": "x" * 101}, "ยาวเกิน"),
                        ({"course_weeks": "สาม"}, "จำนวนเต็ม"), ({"course_weeks": 500}, "ระหว่าง"), ({"mode": "whatever"}, "วิธีลง")):
        c, err = mf.validate(dict(GOOD, **patch))
        assert c is None and word in err, (patch, err)
    assert mf.validate("x")[0] is None
    assert mf.validate(dict(GOOD, mode="update"))[1] == "กรุณาเลือกยาเดิมที่จะแก้"
    assert "แถวเดียวกัน" in mf.validate(dict(GOOD, mode="update", order_id=5, stop_ids=[5]))[1]


def test_mode_none_needs_no_drug_fields_and_blank_weeks_mean_ongoing():
    c, err = mf.validate({"mode": "none", "stop_ids": ["7"]})
    assert err is None and c == {"mode": "none", "order_id": None, "stop_ids": [7]}
    c, _ = mf.validate(dict(GOOD, course_weeks="", recheck_weeks=None))
    assert c["course_weeks"] is None and c["recheck_weeks"] is None


def test_med_line_is_built_only_from_confirmed_fields():
    c, _ = mf.validate(GOOD)
    assert mf.med_line(c, date(2026, 12, 7)) == "Venofer 100 mg IV ทุก 1 week · 13 สัปดาห์ (ถึง 8 มี.ค. 70) · ตรวจซ้ำ Iron profile 8 มี.ค. 70"
    c2, _ = mf.validate({"mode": "new", "drug_name": "Vitamin D2", "dose": "2 cap", "route": "PO", "frequency": "ทุกวันจันทร์"})
    assert mf.med_line(c2, date(2026, 12, 7)) == "Vitamin D2 2 cap PO ทุกวันจันทร์"


# ── โครงสร้าง / ความปลอดภัยของของเดิม ──
def test_switch_defaults_off_and_never_raises():
    assert mf.is_on(lambda k, d=None: d) is False and mf.is_on(lambda k, d=None: "on") is True

    def boom(k, d=None):
        raise RuntimeError("x")
    assert mf.is_on(boom) is False
    assert '"ap_med_form"' in BP and 'id="setting_ap_med_form"' in _read("hd_module", "templates", "hd_settings.html")


def test_form_path_only_when_switch_on_and_med_sent_else_legacy():
    body = BP[BP.index("def lab_ap_apply_decision("):BP.index("def lab_ap_decide(pid):")]
    assert 'if decision == "approve" and med is not None and _pid_row:' in body
    assert "_mf.is_on(get_setting_value) and row[\"action\"] in _mf.GROUPS_FOR_ACTION" in body
    assert body.index("_med_err") < body.index("conn.commit()")            # ฟอร์มไม่ผ่าน → rollback ก่อน commit (ไม่อนุมัติ ไม่เขียน)
    assert '"code": "med_form"}, 400' in body
    assert "elif decision == \"approve\" and _pid_row:" in body and "_ob.sync_lab_ap(conn, _pid_row[0], row[\"action\"], row[\"proposed\"], who)" in body
    assert "lab_ap_apply_decision(pid, decision, who_label, relay=True)" in BP        # อนุมัติทาง LINE = ทางเดิม (ไม่มีฟอร์ม)


def test_never_deletes_and_never_auto_stops():
    src = _read("hd_module", "med_form.py")
    assert "DELETE" not in src and "DROP" not in src
    assert all(q.startswith("ALTER TABLE hd_medication_orders ADD COLUMN IF NOT EXISTS") for q in mf.SQL)
    sched = _read("hd_module", "__init__.py")
    assert "from .med_form import SQL as _mf_sql" in sched
    assert "med_form" not in sched.replace("from .med_form import SQL as _mf_sql", "").replace("med form boot columns", "")   # ไม่มีงานตั้งเวลาหยุดยาเอง
    assert "med_form" not in _read("server.py") and "ap_med_form" not in _read("server.py")


def test_routes_and_roles():
    def role(path, methods):
        m = re.search(r'@hd_bp\.route\("' + re.escape(path) + r'", methods=\["' + methods + r'"\]\)\n@require_role\(([^)]*)\)', BP)
        assert m, path
        return m.group(1)
    assert role("/lab-ap/proposals/<int:pid>/med-form", "GET") == '"physician", "admin"'
    assert role("/med-reviews/<int:oid>", "POST") == '"physician", "admin"'
    assert role("/med-reviews", "GET") == '"physician", "nurse", "admin", "auditor"'


def test_page_has_form_preview_and_review_list():
    page = _read("hd_module", "templates", "hd_esa.html")
    for s in ('id="mfOverlay"', 'id="mfPreview"', "mfOpen(id)", "mfSubmit()", 'id="medReviews"', "medReview(", "loadMedReviews()",
              "รายการยาจะถูกบันทึกตามบรรทัดนี้ทุกตัวอักษร", 'maxlength="50"', 'maxlength="100"'):
        assert s in page, s
    assert "if(decision==='approve' && !skipForm && LAB_FORM && LAB_ITEMS[id] && LAB_FORM_ACTIONS.includes(LAB_ITEMS[id].action)) return mfOpen(id);" in page
    assert "let LAB_FORM = false" in page                                  # ค่าเริ่ม: ไม่เปิดฟอร์ม (สวิตช์ปิด = หน้าจอเดิม)
