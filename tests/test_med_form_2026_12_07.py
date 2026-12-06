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


# ══ 7 ธ.ค. 2569 (ข้อเสนอเพิ่ม 1–5 — แพทย์อนุมัติ) ══
def test_presets_are_doctor_defined_and_validated():
    assert mf.presets_load("") == [] and mf.presets_load("not json") == [] and mf.presets_load('{"a":1}') == []      # ระบบไม่ตั้งสูตรยาให้
    med = {"drug_name": "Venofer", "dose": "100 mg", "route": "IV", "frequency": "ทุก 1 week", "course_weeks": 13, "recheck_weeks": 13,
           "recheck_note": "Iron profile", "mode": "update", "order_id": 9, "stop_ids": [1]}
    new, err = mf.presets_add("", med)
    assert err is None and new == [{"drug_name": "Venofer", "dose": "100 mg", "route": "IV", "frequency": "ทุก 1 week", "course_weeks": 13,
                                    "recheck_weeks": 13, "recheck_note": "Iron profile"}]
    import json
    raw = json.dumps(new, ensure_ascii=False)
    assert mf.presets_add(raw, med) == (new, None)                           # ซ้ำ = ไม่เพิ่ม
    assert mf.presets_add(raw, {"drug_name": "X"})[0] is None                # ไม่ครบ = ไม่บันทึก
    assert mf.preset_group(new[0]) == "iron"
    assert mf.presets_remove(raw, 0) == ([], None) and mf.presets_remove(raw, 5)[0] is None and mf.presets_remove(raw, "x")[0] is None
    bad = json.dumps(new + [{"drug_name": "", "dose": "1"}], ensure_ascii=False)
    assert mf.presets_load(bad) == new                                       # รายการเสียถูกข้าม ไม่พัง


def test_review_line_text_has_hn_but_no_patient_name():
    assert mf.review_line_text([]) is None                                   # ไม่มีรายการ = ไม่ส่ง
    items = [{"hn": "T1", "name": "ผู้ป่วยทดสอบ", "drug": "Venofer 100 mg IV ทุก 1 week", "course_end": "2026-12-06", "course_days": -1,
              "recheck_date": "2026-12-12", "recheck_days": 5, "recheck_note": "Iron profile"}]
    t = mf.review_line_text(items, "https://x")
    assert "⏰ ยาถึงกำหนดทบทวน 1 รายการ" in t and "• HN T1 — Venofer 100 mg IV ทุก 1 week · ครบคอร์ส เลยมา 1 วัน · นัดตรวจซ้ำ Iron profile อีก 5 วัน" in t
    assert "ผู้ป่วยทดสอบ" not in t and "ระบบไม่หยุดยาเอง" in t and t.endswith("https://x/hd/esa")
    many = [dict(items[0], hn=f"T{i}") for i in range(20)]
    assert "… และอีก 5 รายการ" in mf.review_line_text(many)


def test_bridge_note_pattern_reads_old_and_new_note_formats():
    m = mf._BRIDGE_NOTE_RE.match("Autopilot: iron_iv: Venofer 100 mg iv ทุก 1 week ติดต่อกัน 3เดือน (อนุมัติโดย dr)")
    assert m and m.group(2) == "Venofer 100 mg iv ทุก 1 week ติดต่อกัน 3เดือน"
    m = mf._BRIDGE_NOTE_RE.match("Autopilot: vitd_supp: เพิ่มVitamin D2 2 cap oralทุกวันจันทร์ · เดิม: 0.25 mcg หลังฟอก (อนุมัติโดย dr)")
    assert m and m.group(2) == "เพิ่มVitamin D2 2 cap oralทุกวันจันทร์"
    assert mf._BRIDGE_NOTE_RE.match("Autopilot (dr): Venofer 100 mg IV") is None          # แถวจากฟอร์มใหม่ไม่เข้าข่าย
    assert mf._BRIDGE_NOTE_RE.match(mf.CHECKED_PREFIX + "dr · Autopilot: iron_iv: x") is None   # ตรวจแล้ว = ไม่ขึ้นอีก


def test_extra_routes_roles_and_switches():
    def role(path, methods):
        m = re.search(r'@hd_bp\.route\("' + re.escape(path) + r'", methods=\[' + methods + r'\]\)\n@require_role\(([^)]*)\)', BP)
        assert m, path
        return m.group(1)
    for path, methods in (("/med-bridge-check", '"GET"'), ("/med-bridge-check/<int:oid>/checked", '"POST"'), ("/med-form/presets", '"GET", "POST"'),
                          ("/esa/proposals/<int:pid>/med-form", '"GET"')):
        assert role(path, methods) == '"physician", "admin"', path
    assert '"med_review_line"' in BP and 'id="setting_med_review_line"' in _read("hd_module", "templates", "hd_settings.html")
    run = BP[BP.index("def run_med_review_line("):BP.index("def run_med_review_line(") + 1500]
    assert 'if str(get_setting_value(_mf.LINE_SWITCH, "off") or "off").strip().lower() != "on":' in run and "push_nurse_group" not in run   # ปิด = ไม่ส่ง · ไม่ส่งเข้ากลุ่ม
    sched = _read("hd_module", "__init__.py")
    blk = sched[sched.index("med_review_line ค่าเริ่ม off"):sched.index("# Patient Education: weekly tips")]
    assert "now.weekday() == 0 and now.hour == 8" in blk and '_claim_once(app, "med_review_line", now.date())' in blk and '== "on"' in blk


def test_esa_iron_uses_form_only_when_switch_on_and_med_sent():
    body = BP[BP.index("def esa_decide(pid):"):BP.index("def patient_idh_fingerprint(hn):")]
    assert 'if isinstance(data.get("med"), dict):' in body and "if _mf.is_on(get_setting_value):" in body
    assert 'elif decision == "approve" and applied == "iron" and _med_res is not None:' in body
    assert '_ob.sync_lab_ap(conn, patient_id, "iron_iv", _txt, who)' in body          # ทางเดิมยังอยู่
    page = _read("hd_module", "templates", "hd_esa.html")
    assert "if(decision==='approve' && !skipForm && ESA_FORM && ESA_ITEMS[id] && ESA_ITEMS[id].action==='iron') return mfOpen(id, 'esa');" in page
    assert "let ESA_FORM = false" in page
    for s in ("mfPresetSave()", "mfPresetUse(", 'id="medSuspects"', "medSuspectDone(", "/hd/dashboard?med="):
        assert s in page, s


def test_course_shown_in_med_panel_and_passport_without_breaking_old_rows():
    dash = _read("hd_module", "templates", "hd_dashboard.html")
    assert "function medCourseTag(o)" in dash and "if(!o || (!o.course_end && !o.recheck_date)) return '';" in dash
    pp = _read("hd_module", "passport.py")
    assert "SAVEPOINT pp_course" in pp and "ROLLBACK TO SAVEPOINT pp_course" in pp
    assert "{% if m.until %}" in _read("hd_module", "templates", "hd_passport.html")
    assert "med course fields skipped" in BP
