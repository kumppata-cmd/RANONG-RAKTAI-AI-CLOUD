"""1 ธ.ค. 2569 — lab_sync: NumericValueOutOfRange ทำให้ใบแล็บทั้งใบบันทึกไม่ได้ (วนลองทุก 5 นาที)
→ WBC/PLT หน่วยต่อ µL แปลงเป็น ×10³ · ค่าที่ยังเกินขนาดคอลัมน์ตัดออกเฉพาะค่านั้น + ติดธงให้แพทย์ตรวจรูป"""
from hd_module.lab_sync import fit_numeric, normalize_units

LIM = {"k": (4, 2), "hco3": (4, 1), "wbc": (6, 2), "plt": (7, 1), "hb": (5, 1)}


def test_normalize_units():
    r = normalize_units({"wbc": 12300, "plt": 250000, "hb": 9.1})
    assert r == {"wbc": 12.3, "plt": 250.0, "hb": 9.1}
    assert normalize_units({"wbc": 8.5, "plt": None}) == {"wbc": 8.5, "plt": None}


def test_fit_numeric_drops_only_overflow():
    row, flags = fit_numeric({"k": 440.0, "hco3": 22.0, "hb": 9.1, "wbc": None}, LIM)
    assert row == {"k": None, "hco3": 22.0, "hb": 9.1, "wbc": None}
    assert len(flags) == 1 and flags[0].startswith("K 440 เกินขนาดที่บันทึกได้")
    row, flags = fit_numeric({"k": 99.994}, LIM)            # ปัดแล้ว 99.99 ยังเก็บได้
    assert row["k"] == 99.994 and not flags
    row, flags = fit_numeric({"k": 99.996}, LIM)            # ปัดแล้ว 100.00 = เกิน
    assert row["k"] is None and flags
    row, flags = fit_numeric({"hco3": -1234.0}, LIM)
    assert row["hco3"] is None and flags
    assert fit_numeric({"k": 4.4}, {}) == ({"k": 4.4}, [])
