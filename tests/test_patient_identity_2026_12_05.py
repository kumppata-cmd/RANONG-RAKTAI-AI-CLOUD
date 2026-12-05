"""5 ธ.ค. 2569 (แพทย์อนุมัติ) — 🪪 เลขบัตรประชาชน + สิทธิ์การรักษา ในหน้าทะเบียนคนไข้
ตรวจ: สวิตช์ปิดเป็นค่าเริ่มต้น · เลขตรวจสอบ 13 หลัก · ปิดหลัก · เลขเต็มเฉพาะแพทย์/แอดมิน · เลขบัตรไม่หลุดไปทางอื่น — เลขในเทสต์เป็นเลขสมมติ"""
import os
import re

from hd_module import patient_identity as pi

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GOOD = "1101700230708"      # เลขสมมติที่ผ่านสูตรเลขตรวจสอบ


def _src(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def test_switch_default_off_and_fail_closed():
    assert pi.enabled(lambda k, d="": d) is False
    assert pi.enabled(lambda k, d="": "on") is True

    def boom(k, d=""):
        raise RuntimeError("x")
    assert pi.enabled(boom) is False


def test_thai_id_checksum():
    assert pi.valid_thai_id(GOOD)
    assert not pi.valid_thai_id(GOOD[:-1] + str((int(GOOD[-1]) + 1) % 10))     # หลักสุดท้ายผิด
    assert not pi.valid_thai_id(GOOD[:5] + str((int(GOOD[5]) + 1) % 10) + GOOD[6:])   # พิมพ์ผิด 1 หลัก
    for bad in ("", None, "123", "11017002307085", "11017O0230708", "1-1017-00230-70-8"):
        assert not pi.valid_thai_id(bad), bad
    total = sum(int(GOOD[i]) * (13 - i) for i in range(12))
    assert (11 - total % 11) % 10 == int(GOOD[12])


def test_mask_shows_only_last_four():
    assert pi.mask(GOOD) == "•" * 9 + "0708"
    assert pi.mask("") == "" and pi.mask(None) == "" and pi.mask("AB12") == "••••"
    assert GOOD[:9] not in pi.mask(GOOD)


def test_clean_rules():
    d, err = pi.clean({"scheme": "sso", "scheme_note": " รพ.ระนอง ", "national_id": "1-1017-00230-70-8"})
    assert err is None and d == {"scheme": "sso", "scheme_note": "รพ.ระนอง", "national_id": GOOD, "id_type": "thai"}
    assert pi.clean({"scheme": "gold"})[1] and pi.clean({})[1]
    assert pi.clean({"national_id": "1101700230709"})[1]                        # เลขตรวจสอบไม่ผ่าน
    d, err = pi.clean({"scheme": "uc"})
    assert err is None and "national_id" not in d                              # ไม่ส่งเลข = ไม่แตะเลขเดิม
    d, err = pi.clean({"national_id": "", "id_type": "thai"})
    assert err is None and d == {"national_id": None, "id_type": None}
    d, err = pi.clean({"national_id": "mc 123456", "id_type": "other"})
    assert err is None and d["national_id"] == "MC123456" and d["id_type"] == "other"
    assert pi.clean({"national_id": "ab", "id_type": "other"})[1] and pi.clean({"national_id": GOOD, "id_type": "x"})[1]
    assert set(pi.SCHEMES) >= {"uc", "sso", "csmbs", "lgo", "cash", "other"}


def test_scheme_counts():
    rows = {"1": {"scheme": "uc"}, "2": {"scheme": "sso"}, "3": {"scheme": None}, "9": {"scheme": "uc"}}
    assert pi.scheme_counts(rows, ["1", "2", "3", "4"]) == {"uc": 1, "sso": 1, "unset": 2}


def test_separate_table_and_core_patient_table_untouched():
    src = _src("hd_module/patient_identity.py")
    code = re.sub(r'""".*?"""', "", src, flags=re.S)
    assert "hd_patient_identity" in pi.SQL[0] and "IF NOT EXISTS" in pi.SQL[0]
    assert not re.search(r"(UPDATE|INSERT INTO|ALTER TABLE)\s+hd_patient_mapping", code)
    assert not re.search(r"\bDELETE\s+FROM\b|\bDROP\b", code, re.I) and "push" not in code.lower()
    assert "from .patient_identity import SQL as _pi_sql" in _src("hd_module/__init__.py")


def test_national_id_column_is_read_only_inside_the_identity_module():
    """เลขบัตรต้องไม่ถูกอ่านจากที่อื่น (LINE / Passport / PDF / รายงาน / รายชื่อผู้ป่วยเดิม)"""
    hits = []
    for base in ("hd_module", "."):
        for fn in os.listdir(os.path.join(ROOT, base)):
            if fn.endswith(".py") and fn != "patient_identity.py":
                txt = _src(os.path.join(base, fn))
                if "hd_patient_identity" in txt or re.search(r"\bnational_id\b", re.sub(r"#.*", "", txt.replace('"national_id"', ""))):
                    hits.append(fn)
    assert sorted(set(hits)) == ["__init__.py", "blueprint.py"] or sorted(set(hits)) == ["blueprint.py"], hits
    bp = _src("hd_module/blueprint.py")
    block = bp[bp.index("def _pid_run("):bp.index("# ── 🗂 ทะเบียนดูแลผู้ป่วย: วัคซีน")]
    assert bp.count("national_id") == block.count("national_id")              # ไม่มีที่อื่นใน blueprint แตะเลขบัตร


def test_routes_roles_switch_and_no_values_in_logs():
    bp = _src("hd_module/blueprint.py")
    block = bp[bp.index("def _pid_run("):bp.index("# ── 🗂 ทะเบียนดูแลผู้ป่วย: วัคซีน")]
    routes = dict((r, roles) for r, roles in re.findall(r'@hd_bp\.route\("([^"]+)", methods=\["\w+"\]\)\n@require_role\(([^)]*)\)', block))
    assert routes["/patients/hn/<hn>/identity/full"] == '"physician", "admin"'
    assert "auditor" not in "".join(routes.values()) and len(routes) == 4
    assert "pi.masked_map(cur)" in block and block.count("pi.full_id(") == 1
    assert block.count("_pid_run(") == 5 and "pi.enabled(get_setting_value)" in block
    assert 'action="patient.identity_view_full"' in block and "no-store" in block
    for line in block.splitlines():
        if "logger." in line or "new_values" in line:
            assert not re.search(r"\bnid\b|national_id\]|body|data\[|parsed|plan", line), line
    assert '"patient_identity_fields"' in bp and "setting_patient_identity_fields" in _src("hd_module/templates/hd_settings.html")


def test_page_is_unchanged_when_switch_is_off():
    page = _src("hd_module/templates/hd_patient_list.html")
    assert "let _idn={on:false,rows:{},schemes:{}};" in page
    assert "if(!_idn.on)return '';" in page and "if(_idn.on&&idnCanEdit)" in page
    assert 'id="filterScheme" onchange="filterP()" style="display:none"' in page
    assert "const scheme=_idn.on?document.getElementById('filterScheme').value:'';" in page
    assert "idnH(r.scheme_label" in page and "idnH(r.id_masked)" in page
    assert "(r.has_id&&canEdit)" in page                                       # ลิงก์ดูเลขเต็มเฉพาะแพทย์/แอดมิน


# ── นำเข้าเลขบัตรจาก Excel ทั้งชุด ──
def _mk(n):
    """เลขสมมติ 13 หลักที่ผ่านเลขตรวจสอบ จาก 12 หลักแรก"""
    t = sum(int(n[i]) * (13 - i) for i in range(12))
    return n + str((11 - t % 11) % 10)


ID1, ID2, ID0 = _mk("385990006361"), _mk("385010003909"), _mk("012345678901")
HDR = ["ลำดับ", "ชื่อ-สกุล", None, "HN รพ", " HN clinic", "ID", "Hematocrit"]


def test_parse_id_sheets_rules():
    oct_rows = [[None], HDR, [1, "นาย", "ก", "00000001", 90001, int(ID1), 30], [2, "นาง", "ข", "00000002", 90002.0, ID2[:-1] + "0" if ID2[-1] != "0" else ID2[:-1] + "1", 28],
                [3, "นาย", "ค", None, 90003, None, 25], [4, "นาย", "ง", None, 90004, "MC123456", 25], [5, "นาย", "จ", None, 90005, int(ID0), 25]]
    nov_rows = [[None], HDR, [1, "นาย", "ก", "00000001", 90001, f"{ID1[0]}-{ID1[1:5]}-{ID1[5:10]}-{ID1[10:12]}-{ID1[12]}", 31]]
    res = pi.parse_id_sheets([("ตค69", oct_rows), ("พย69", nov_rows), ("อื่น", [["a", "b"], [1, 2]])])
    assert res["sheets"] == 2 and res["errors"] == []
    assert res["ids"] == {"90001": ID1, "90005": ID0}                       # ขีดคั่นถูกตัด · เลข 0 นำหน้าที่ Excel ตัด ถูกเติมคืน
    reasons = {b["hn"]: b["reason"] for b in res["bad"]}
    assert "เลขตรวจสอบไม่ผ่าน" in reasons["90002"] and "13 หลัก" in reasons["90004"] and "90003" not in reasons
    assert ID1 not in str(res["bad"]) and int(ID0) < 10 ** 12


def test_parse_id_sheets_conflict_between_sheets_and_no_header():
    a = [HDR, [1, "นาย", "ก", "x", 90001, ID1, 30]]
    b = [HDR, [1, "นาย", "ก", "x", 90001, ID2, 30]]
    res = pi.parse_id_sheets([("ตค69", a), ("พย69", b)])
    assert res["ids"] == {} and "ไม่ตรงกัน" in res["bad"][0]["reason"]
    res = pi.parse_id_sheets([("s", [["HN รพ", "ID"], ["1", ID1]])])         # มีแต่ HN รพ → ไม่ใช้
    assert res["ids"] == {} and res["errors"]


def test_plan_and_apply_never_overwrite():
    class Cur:
        rowcount = 1

        def __init__(self):
            self.sql = []

        def execute(self, q, a=None):
            self.sql.append(" ".join(q.split()))

        def fetchall(self):
            return [("90001", 1, "90001", None), ("90002", 2, "90002", ID2), ("90003", 3, "90003", ID1)]
    cur = Cur()
    plan = pi.plan_import(cur, {"90001": ID1, "90002": ID2, "90003": ID2, "90009": ID0})
    assert plan == {"new": [(1, "90001", ID1)], "same": 1, "conflict": ["90003"], "unmatched": ["90009"]}
    assert pi.apply_import(cur, plan, "doc") == 1
    assert "WHERE hd_patient_identity.national_id IS NULL" in cur.sql[-1] and "scheme" not in cur.sql[-1]   # ไม่ทับเลขเดิม ไม่แตะสิทธิ์
    rep = pi.import_report({"ids": {"90001": ID1}, "bad": [], "sheets": 1, "errors": []}, plan, 1)
    assert rep["new"] == 1 and rep["saved"] == 1 and ID1 not in str(rep) and ID2 not in str(rep)


def test_import_route_is_physician_admin_only_and_reports_no_numbers():
    bp = _src("hd_module/blueprint.py")
    i = bp.index('@hd_bp.route("/patients/identity/import"')
    block = bp[i:bp.index("# ── 🗂 ทะเบียนดูแลผู้ป่วย: วัคซีน")]
    assert '@require_role("physician", "admin")' in block.split("def patients_identity_import")[0]
    assert "pi.import_report(parsed, plan, saved)" in block and "write=confirm" in block
    assert 'new_values={"saved": done["saved"], "bad": done["bad"], "conflict": done["conflict"]}' in block
    page = _src("hd_module/templates/hd_patient_list.html")
    assert 'id="idnImportBtn" style="display:none' in page and "if(canEdit)document.getElementById('idnImportBtn').style.display='';" in page
