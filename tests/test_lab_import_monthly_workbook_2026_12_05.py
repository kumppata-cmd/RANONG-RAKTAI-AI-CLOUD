"""5 ธ.ค. 2569 (แพทย์อนุมัติ) — นำเข้า Excel "ข้อมูล Pt ประจำเดือน": หัว HN clinic · หลายแผ่นงานชื่อเดือน · ไม่มีคอลัมน์วันที่ตรวจ
ก่อนแก้: "ไม่พบแถวหัวตาราง" · ไฟล์รูปแบบเดิม (รายงาน Hct ของคลินิก) ต้องได้ผลเหมือนเดิมทุกประการ — ข้อมูลในเทสต์เป็นข้อมูลสมมติ"""
import io
from datetime import date

from hd_module import lab_import as li

HDR_OCT = ["ลำดับ", "ชื่อ-สกุล", None, "HN รพ", " HN clinic", "ID", "ยาฉีด", "Hematocrit", "จำนวนการฉีด", "Dry weight ", "Kt/v เดือนก.ค"]
HDR_NOV = ["ลำดับ", "ชื่อ-สกุล", None, "ว/ด/ป เกิด", "HN รพ", " HN clinic", "ID", "ยาฉีด", "Hematocrit", "Dry weight ", "Kt/v เดือนต.ค."]


def _oct():
    return [[None], ["รายชื่อผู้ป่วยประจำปี 2569 ต.ค."], HDR_OCT,
            [1, "นาย", "ก ทดสอบ", "00000001", 90001, "1111111111111", "E4", 30, "8000u", 72.5, 1.4],
            [2, "นาง", "ข ทดสอบ", "00000002", 90002.0, "2222222222222", "H4", "28", "hold", 66, 1.5],
            [3, "นาย", "ค ทดสอบ", None, 90003, None, "E4", None, None, 50, 1.2],          # ไม่มี Hct → ข้าม
            [None, None, None, None, None, None, None, None, None, None, None]]


def _nov():
    return [[None], ["รายชื่อผู้ป่วยประจำปี 2569 ต.ค."], HDR_NOV,       # ชื่อรายงานค้างจากเดือนก่อน → ต้องใช้ชื่อแผ่นงาน
            [1, "นาย", "ก ทดสอบ", "1/1/2500", "00000001", 90001, "1111111111111", "E4", 33, 72.5, 1.4]]


def test_sheet_month_names():
    assert li.sheet_month("ตค69") == date(2026, 10, 1)
    assert li.sheet_month("ธค 69") == date(2026, 12, 1)
    assert li.sheet_month("พ.ย. 2569") == date(2026, 11, 1)
    assert li.sheet_month("ตุลาคม 2569") == date(2026, 10, 1)
    assert li.sheet_month("มค70") == date(2027, 1, 1)
    for bad in ("Sheet1", "", None, "ตค", "69", "สรุป69", "ตค1969"):
        assert li.sheet_month(bad) is None, bad


def test_hn_clinic_is_the_hn_and_hospital_hn_is_ignored():
    m = li._map_header(HDR_OCT)
    assert m == {1: "name", 4: "hn", 7: "hematocrit"}          # HN รพ / Kt/v เดือน… / Dry weight ไม่ถูกจับ
    assert li._map_header(["ลำดับ", "HN รพ", "Hematocrit"]) is None


def test_monthly_workbook_reads_every_month_sheet():
    res = li.parse_workbook([("ตค69", _oct()), ("พย69", _nov()), ("หมายเหตุ", [["HN", "Hct"], ["90009", 20]])], today=date(2026, 12, 5))
    rows = res["rows"]
    assert [(r["hn"], r["lab_date"], r["hematocrit"], r["sheet"]) for r in rows] == [
        ("90001", "2026-10-01", 30.0, "ตค69"), ("90002", "2026-10-01", 28.0, "ตค69"), ("90001", "2026-11-01", 33.0, "พย69")]
    assert res["fields"] == ["hematocrit"] and res["errors"] == []
    assert res["sheets"] == [{"name": "ตค69", "month": "2026-10", "rows": 2}, {"name": "พย69", "month": "2026-11", "rows": 1}]
    assert rows[0]["name"] == "นาย ก ทดสอบ"                     # หัวชื่อผสานเซลล์ → ต่อคำนำหน้ากับชื่อ
    for r in rows:                                               # เลขบัตร/น้ำหนักแห้ง/Kt/V เดือนอื่น ไม่เข้ามา
        assert set(r) <= {"row", "hn", "name", "lab_date", "hematocrit", "sheet"}


def test_future_month_sheet_is_skipped_with_a_note():
    res = li.parse_workbook([("พย69", _nov()), ("มค70", _nov())], today=date(2026, 12, 5))
    assert len(res["rows"]) == 1 and any("อนาคต" in e for e in res["errors"])


def test_lab_date_column_still_wins_over_sheet_month():
    raw = [["HN clinic", "Hct", "วันที่ตรวจ"], [90001, 31, "07/10/2569"], [90002, 29, None]]
    rows = li.parse_workbook([("ตค69", raw)], today=date(2026, 12, 5))["rows"]
    assert [r["lab_date"] for r in rows] == ["2026-10-07", "2026-10-01"]


def test_old_single_report_format_is_unchanged():
    raw = [["รายงานผลตรวจ Hematocrit วันที่ 2 พฤศจิกายน พ.ศ. 2569 ถึง 2 พฤศจิกายน พ.ศ. 2569"],
           ["ลำดับ", "ชื่อ-สกุล", "HN", "Hct(%)", "HB(g/dL)", "วันที่ตรวจ"], [1, "ก", "90001", 24, 8, None]]
    old = li.parse_rows(raw)
    new = li.parse_workbook([("Sheet1", raw), ("Sheet2", [["HN", "Hct"], ["90002", 30]])], today=date(2026, 12, 5))
    assert new.pop("sheets") == [] and new == old               # แผ่นแรกเท่านั้น + วันที่จากชื่อรายงาน เหมือนเดิม
    assert old["rows"][0]["lab_date"] == "2026-11-02" and old["rows"][0]["name"] == "ก"
    assert li.parse_workbook([], today=date(2026, 12, 5))["rows"] == []


def test_read_sheets_roundtrip_xlsx():
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "ตค69"
    for r in _oct():
        ws.append(r)
    ws2 = wb.create_sheet("พย69")
    for r in _nov():
        ws2.append(r)
    wb.create_sheet("ว่าง")
    buf = io.BytesIO()
    wb.save(buf)
    sheets = li.read_sheets("ข้อมูล.xlsx", buf.getvalue())
    assert [n for n, _ in sheets] == ["ตค69", "พย69"]
    res = li.parse_workbook(sheets, today=date(2026, 12, 5))
    assert len(res["rows"]) == 3 and {r["hn"] for r in res["rows"]} == {"90001", "90002"}
    assert li.read_file("ข้อมูล.xlsx", buf.getvalue())[2][4] == " HN clinic"      # ตัวอ่านเดิมยังอยู่


def test_route_uses_workbook_parser():
    import os
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hd_module", "blueprint.py"), encoding="utf-8").read()
    assert "li.parse_workbook(li.read_sheets(f.filename, data), today=_thai_today())" in src
