"""5 ธ.ค. 2569 (แพทย์อนุมัติ) — งานคัดลอกทะเบียนตอนระบบเริ่มใหม่ ห้ามทำให้ผู้ป่วยที่ระงับกลับมา
เดิม: ON CONFLICT … is_active = TRUE → ผู้ป่วยที่ระงับ (เสียชีวิต/HN ผิด) กลับมาทุกครั้งที่ deploy"""
import re
from pathlib import Path

import hd_module

ROOT = Path(__file__).resolve().parent.parent
SRC = (ROOT / "hd_module" / "__init__.py").read_text(encoding="utf-8")
BODY = SRC[SRC.index("def sync_patients_to_hd_db("):SRC.index("def create_default_hd_users(")]


def test_boot_sync_never_reactivates_or_overwrites_name():
    upd = BODY[BODY.index("ON CONFLICT (hn) DO UPDATE SET"):BODY.index('""", (')]
    assert "is_active" not in upd                                         # ห้ามแตะสถานะตอนอัปเดตคนเดิม
    assert "patient_name = EXCLUDED.patient_name," not in upd             # ห้ามเขียนชื่อทับ
    assert "COALESCE(hd_patient_mapping.patient_name, '') = ''" in upd


def test_only_reactivation_paths_are_known():
    """ทั้ง hd_module มีที่เปิดใช้งานผู้ป่วย (UPDATE … is_active = TRUE) ได้ที่เดียว = ปุ่มกู้คืน"""
    hits = []
    for p in (ROOT / "hd_module").glob("*.py"):
        t = p.read_text(encoding="utf-8")
        for m in re.finditer(r"UPDATE hd_patient_mapping[^\"']{0,200}?is_active\s*=\s*TRUE", t, flags=re.S):
            seg = m.group(0)
            if re.search(r"SET[^W]*is_active\s*=\s*TRUE", seg, flags=re.S):
                hits.append(p.name)
    assert hits == ["blueprint.py"], hits
    bp = (ROOT / "hd_module" / "blueprint.py").read_text(encoding="utf-8")
    i = bp.index("def reactivate_patient(hn):")
    assert "_po.revert(conn, r[0])" in bp[i:i + 1200]                     # กู้คืนด้วยปุ่ม = ยกเลิกบันทึกผลลัพธ์เสมอ


def test_registry_row_allowed_rules():
    ok = hd_module.registry_row_allowed
    existing, hosp = {"100", "200"}, {"397268"}
    assert ok({"hn": "100", "patient_name": ""}, existing, hosp) is True          # คนเดิม → อัปเดตช่องเสริมได้
    assert ok({"hn": "300", "patient_name": "ก", "has_clinic_hn": True}, existing, hosp) is True
    assert ok({"hn": "300", "patient_name": "  ", "has_clinic_hn": True}, existing, hosp) is False      # ไม่มีชื่อ
    assert ok({"hn": "00555", "patient_name": "ก", "has_clinic_hn": False}, existing, hosp) is False    # มีแต่ HN รพ.
    assert ok({"hn": "00397268", "patient_name": "ก", "has_clinic_hn": True}, existing, hosp) is False  # HN รพ. ของคนเดิม
    assert ok({"hn": "301", "patient_name": "ก", "hospital_hn": "397268", "has_clinic_hn": True}, existing, hosp) is False
    assert ok({"hn": "", "patient_name": "ก"}, existing, hosp) is False
    assert hd_module.hospital_hn_key("00397268") == hd_module.hospital_hn_key("397268") == "397268"
    assert hd_module.hospital_hn_key(None) == "" and hd_module.hospital_hn_key("000") == ""


def test_resuspend_only_touches_unreverted_outcomes():
    fn = SRC[SRC.index("def resuspend_by_outcome("):SRC.index("def sync_patients_to_hd_db(")]
    assert "o.reverted = FALSE" in fn and "p.is_active = TRUE" in fn and "to_regclass('hd_patient_outcomes')" in fn
    assert "DELETE" not in fn and "hd_patient_outcomes SET" not in fn      # ไม่ลบ/ไม่แก้บันทึกเหตุผล
    assert BODY.index("conn.commit()") < BODY.index("resuspend_by_outcome(cur)")


def test_bridge_marks_clinic_hn():
    b = (ROOT / "hd_module" / "patient_bridge.py").read_text(encoding="utf-8")
    assert 'record["has_clinic_hn"] = bool(getattr(p, \'clinic_hn\', \'\'))' in b
