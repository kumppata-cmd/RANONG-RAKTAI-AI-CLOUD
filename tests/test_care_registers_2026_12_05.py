"""5 ธ.ค. 2569 (แพทย์อนุมัติ) — 🗂 ทะเบียนดูแลผู้ป่วย: วัคซีน · ติดเชื้อเส้นฟอก · รอปลูกถ่ายไต
ตรวจ: สวิตช์ปิดเป็นค่าเริ่มต้น · ตรรกะวันครบกำหนด/วันใส่สาย/อัตรา · ตรวจข้อมูลเข้า · ไม่ลบ ไม่ส่ง LINE · DDL อยู่ที่บูต"""
import os
import re
from datetime import date

from hd_module import care_registers as cr

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = date(2026, 12, 5)


def _src(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def test_switches_default_off_and_fail_closed():
    assert cr.status(lambda k, d="": d) == {"vaccines": False, "infections": False, "transplant": False}
    assert cr.enabled(lambda k, d="": "on", "vaccines") is True

    def boom(k, d=""):
        raise RuntimeError("db down")
    assert cr.enabled(boom, "transplant") is False


def test_vaccine_due_uses_entered_date_and_flu_is_yearly():
    recs = [{"vaccine": "influenza", "given_date": date(2025, 11, 1), "next_due": None, "dose_no": None},
            {"vaccine": "hbv", "given_date": date(2026, 10, 1), "next_due": date(2026, 12, 20), "dose_no": 2},
            {"vaccine": "hbv", "given_date": date(2026, 9, 1), "next_due": date(2026, 10, 1), "dose_no": 1},
            {"vaccine": "pcv", "given_date": date(2024, 1, 1), "next_due": None, "dose_no": 1}]
    st = cr.vaccine_status(recs, T)
    assert st["influenza"]["due"] == date(2026, 11, 1) and st["influenza"]["state"] == "overdue"
    assert st["hbv"]["doses"] == 2 and st["hbv"]["due"] == date(2026, 12, 20) and st["hbv"]["state"] == "soon"   # เข็มล่าสุดเป็นตัวกำหนด
    assert st["pcv"]["state"] == "ok" and st["pcv"].get("due") is None      # ไม่กรอก = ไม่เดาตารางวัคซีนเอง


def test_due_state_boundaries():
    assert cr.due_state(None, T) == "none"
    assert cr.due_state(date(2026, 12, 4), T) == "overdue"
    assert cr.due_state(T, T) == "soon"
    assert cr.due_state(date(2027, 1, 4), T) == "soon"
    assert cr.due_state(date(2027, 1, 5), T) == "ok"


def test_catheter_days_and_rate():
    s, e = date(2026, 1, 1), date(2026, 1, 31)
    assert cr.catheter_days([(date(2026, 1, 1), date(2026, 1, 10))], s, e) == 10          # นับวันต้นและวันปลาย
    assert cr.catheter_days([(date(2025, 12, 1), None)], s, e) == 31                      # ยังใส่อยู่ → ถึงสิ้นช่วง
    assert cr.catheter_days([(date(2026, 2, 1), None), (date(2025, 1, 1), date(2025, 6, 1))], s, e) == 0   # นอกช่วง
    assert cr.catheter_days([(date(2026, 1, 20), None), (date(2026, 1, 25), date(2026, 1, 26))], s, e) == 14
    assert cr.rate_per_1000(2, 1000) == 2.0 and cr.rate_per_1000(1, 365) == 2.74
    assert cr.rate_per_1000(3, 0) is None                                                 # ไม่มีวันใส่สาย = คำนวณไม่ได้ (ไม่ใช่ 0)


def test_validation_rejects_bad_input():
    ok, err = cr.validate_vaccine({"vaccine": "hbv", "given_date": "2026-12-01", "dose_no": "2"}, T)
    assert err is None and ok["dose_no"] == 2
    for bad in ({"vaccine": "x", "given_date": "2026-12-01"}, {"vaccine": "hbv"}, {"vaccine": "hbv", "given_date": "2026-12-09"},
                {"vaccine": "hbv", "given_date": "2026-12-01", "next_due": "2026-11-01"}, {"vaccine": "hbv", "given_date": "2026-12-01", "dose_no": "99"},
                {"vaccine": "hbv", "given_date": "05/12/2569"}):
        assert cr.validate_vaccine(bad, T)[1], bad
    assert cr.validate_catheter({"cath_type": "tunneled", "inserted_date": "2026-11-01", "removed_date": "2026-10-01"}, T)[1]
    assert cr.validate_catheter({"cath_type": "tunneled", "inserted_date": "2026-11-01"}, T)[1] is None
    assert cr.validate_infection({"event_date": "2026-12-01", "access_type": "tunneled", "infection_type": "sepsis"}, T)[1]
    c, err = cr.validate_infection({"event_date": "2026-12-01", "access_type": "avf", "infection_type": "local", "culture_done": "0"}, T)
    assert err is None and c["culture_done"] is False and c["outcome"] == "ongoing"
    c, err = cr.validate_transplant({"status": "listed_active", "next_serum_due": "2027-03-01"}, T)
    assert err is None and c["next_serum_due"] == date(2027, 3, 1)
    assert cr.validate_transplant({"status": "maybe"}, T)[1]
    assert len(cr.validate_vaccine({"vaccine": "hbv", "given_date": "2026-12-01", "notes": "x" * 999}, T)[0]["notes"]) == 300


def test_module_never_deletes_or_sends_line():
    src = _src("hd_module/care_registers.py")
    code = re.sub(r'""".*?"""', "", src, flags=re.S)
    assert not re.search(r"\bDELETE\s+FROM\b|\bDROP\b|\bTRUNCATE\b", code, re.I)
    assert "push" not in code.lower() and "line_bridge" not in code
    assert "UPDATE hd_patient_mapping" not in code and "INSERT INTO hd_patient_mapping" not in code and "hd_sessions" not in code


def test_tables_created_at_boot_not_in_routes():
    assert "from .care_registers import SQL as _cr_sql" in _src("hd_module/__init__.py")
    bp = _src("hd_module/blueprint.py")
    block = bp[bp.index("def _reg_call("):bp.index('@hd_bp.route("/checkin-digest"')]
    assert not re.search(r"CREATE\s+(TABLE|INDEX)|ALTER\s+TABLE", block, re.I)
    assert all(len(s) and "IF NOT EXISTS" in s for s in cr.SQL)


def test_routes_check_switch_and_roles_and_keep_identifiers_out_of_logs():
    bp = _src("hd_module/blueprint.py")
    block = bp[bp.index("def _reg_call("):bp.index('@hd_bp.route("/checkin-digest"')]
    routes = re.findall(r'@hd_bp\.route\("(/registers[^"]*)", methods=\["(\w+)"\]\)\n@require_role\(([^)]*)\)', block)
    assert len(routes) == 11          # 7 ธ.ค. 2569: +1 /registers/vaccines/<id>/edit (แพทย์อนุมัติ)
    assert all("auditor" not in r[2] for r in routes)
    hide = [r for r in routes if r[0].endswith("/hide")][0]
    assert hide[2] == '"physician", "admin"'
    edit = [r for r in routes if r[0].endswith("/edit")][0]
    assert edit[2] == '"physician", "admin"' and edit[1] == "POST"
    # ทุก route ที่อ่าน/เขียนข้อมูล (9 ทาง · ไม่นับ /status) ผ่านด่านสวิตช์ใน _reg_call — ตรง 5 ทาง + ผ่าน _reg_add 4 ทาง
    assert block.count("return _reg_call(") + block.count("resp = _reg_call(") - 1 + block.count("return _reg_add(") == 10
    assert "cr.enabled(get_setting_value, cr.KIND_SWITCH[kind])" in block
    for line in block.splitlines():
        if "logger." in line or "log_action(" in line:
            assert not re.search(r"\bhn\b|patient_name|pt\[|body", line), line
    for key in cr.SWITCHES.values():
        assert f'"{key}"' in bp and f"setting_{key}" in _src("hd_module/templates/hd_settings.html")


def test_page_escapes_and_has_no_delete_button():
    page = _src("hd_module/templates/hd_registers.html")
    assert "rgEsc(r.name" in page and "rgEsc(e.organism" in page and "rgEsc(c.site" in page
    assert "method: 'DELETE'" not in page and "ลบ)" in page
    assert '/hd/registers"' in _src("hd_module/templates/hd_base.html")
