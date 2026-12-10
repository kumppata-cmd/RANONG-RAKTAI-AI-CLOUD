"""10 ธ.ค. 2569 (แพทย์แจ้ง): Sheet / PDF แสดงค่าตามเวลาที่วัดจริง ไม่ปัดเข้าช่อง 30 นาที ไม่ทับกัน — แก้การแสดงผล ไม่มีสวิตช์
(พฤติกรรมกับฐานข้อมูลจริงอยู่ใน tools/integration_sheet_true_time_2026_12_10.py)"""
import os
from datetime import date, datetime, timedelta

from hd_module import daily_records as dr

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


BP = _read("hd_module", "blueprint.py")
FN = BP[BP.index("def flowsheet_entries(conn, session_id):"):BP.index('@hd_bp.route("/sessions/<int:session_id>/flowsheet", methods=["GET"])')]


def test_merge_rule_true_time_no_overwrite():
    assert "_off <= 5" in FN and 'phase == "intra"' in FN                                 # ลงช่องเฉพาะเมื่อห่าง ≤ 5 นาที
    assert '(e is None or e.get("sbp") is None)' in FN                                    # และช่องยังไม่มี BP
    assert 'st = rec_thai.strftime("%H:%M")' in FN                                        # นอกนั้น = แถวเวลาจริง
    assert "vid in linked_vitals" in FN and "SELECT vital_id FROM hd_flowsheet" in FN     # ค่าที่พิมพ์ใน Sheet ไม่ขึ้นซ้ำ
    assert "latest reading in the slot wins" not in FN                                    # กติกาเดิม (ค่าล่าสุดทับ) ถูกถอด
    assert "entries.sort(key=_order)" in FN and "m + 1440 if m < _base_min - 120 else m" in FN   # ข้ามเที่ยงคืน


def test_merge_is_read_only():
    up = FN.upper()
    assert "INSERT INTO" not in up and "UPDATE HD_" not in up and "DELETE FROM" not in up


def test_no_new_switch_for_this_fix():
    sh = _read("hd_module", "templates", "hd_sheet.html")
    i = sh.index("std.has(r.slot_time)")
    assert sh.rfind("{% endif %}", 0, i) >= sh.rfind("{% if ", 0, i)                     # แสดงแถวเวลาจริงเสมอ
    assert "r.tag==='ก่อนฟอก'?'ก่อนฟอก':'หลังฟอก'" in sh                                  # ป้ายมาจากค่าคงที่ ไม่ใช่ข้อความจากผู้ใช้
    now = sh[sh.index("function openEntryNow(){"):sh.index("function openEntryNow(){") + 1600]
    assert "now.getMinutes() < 30 ? '00' : '30'" not in now                               # ไม่ปัดลงเข้าช่องเสมออีกแล้ว
    assert "|| r.sbp) return;" in now and "let idx = -1, best = 6;" in now                # ใช้ช่องเมื่อ ≤ 5 นาที และช่องยังไม่มี BP


def _rec(n_rows):
    start = datetime(2026, 12, 10, 12, 27)
    sheet = []
    for i in range(n_rows):
        t = start + timedelta(hours=7, minutes=3 + 7 * i)
        sheet.append({"slot_time": t.strftime("%H:%M"), "sbp": 120 - i % 40, "dbp": 70, "pr": 80, "rr": None, "temp": None, "spo2": None,
                      "bfr": None, "vp": None, "tmp": None, "ap": None, "conductivity": None, "dialysate_temp": None,
                      "ufr": None, "total_uf": None, "remark": "", "synced": True, "tag": "ก่อนฟอก" if i == 0 else None})
    return {"session_id": 57, "date": date(2026, 12, 10), "shift": "evening", "bed": 1, "status": "completed",
            "started_at": start, "ended_at": start + timedelta(hours=4), "pre_weight": 66.5, "post_weight": 64.6,
            "uf_goal": 500, "actual_uf": 500, "esa_given": False, "esa_drug": None, "esa_dose": None, "esa_route": None, "esa_skip": None,
            "hb": 9.8, "hct": 30, "notes": "", "pre_hd_note": None, "hn": "00000", "name": "ทดสอบ ระบบ", "va": "AVF", "dry_weight": 64.5,
            "esa_rx": "", "schedule": "จ/พ/ศ", "vitals": [], "alerts": [], "sheet": sheet}


def _pages(pdf):
    return pdf.count(b"/Type /Page\n") + pdf.count(b"/Type /Page ")


def test_pdf_handles_many_true_time_rows():
    """ผู้ป่วยที่วัดถี่: 12 แถว = 2 หน้าเหมือนเดิม · 60 แถว (วัดทุก ~7 นาทีทั้งรอบ) ตารางต่อหน้าถัดไปได้ ไม่ล้ม"""
    p12, p60 = dr.session_pdf(_rec(12)), dr.session_pdf(_rec(60))
    assert p12.startswith(b"%PDF") and _pages(p12) == 2
    assert p60.startswith(b"%PDF") and _pages(p60) >= 2
    src = _read("hd_module", "daily_records.py")
    assert "แสดงตามเวลาที่วัดจริง" in src and "รวมเข้าช่อง 30 นาทีอัตโนมัติ" not in src
