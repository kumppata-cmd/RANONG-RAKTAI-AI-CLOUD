"""30 พ.ย. 2569 — ใบสรุปแผนประจำวัน + สะพานเหล็กจากการอนุมัติ ESA (ปรับปรุงฟีเจอร์เดิม)."""
import unittest
from datetime import date, datetime

from hd_module import plan_sheet as ps


class _Cur:
    def __init__(self, data):
        self.data, self.last = data, ""
    def execute(self, sql, params=()):
        self.last = sql
    def fetchall(self):
        for key, rows in self.data.items():
            if key in self.last:
                return rows
        return []
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False


class _Conn:
    def __init__(self, data):
        self.data = data
    def cursor(self):
        return _Cur(self.data)


class PlanSheetTest(unittest.TestCase):
    def _P(self):
        ts = datetime(2026, 11, 30, 0, 53)   # UTC → 07:53 ไทย
        data = {
            "DISTINCT ON (patient_id)": [(1, "morning"), (2, "evening")],
            "FROM hd_esa_proposals": [(1, "301", "A", "mon,wed,fri", "iron", "4000 IU", "เหล็ก IV ตาม protocol", 9.2, date(2026, 11, 29), "dr.k", ts, ""),
                                      (2, "302", "B", "tue,thu,sat", "increase", "4000 IU", "5000 IU", 8.9, date(2026, 11, 30), "dr.k", ts, "x"),
                                      (2, "302", "B", "tue,thu,sat", "hold", "4000 IU", None, 13.1, None, "dr.k", ts, "")],
            "FROM hd_lab_proposals": [(1, "301", "A", "mon,wed,fri", "iron", "iron_iv", "Iron sucrose 100 mg", "dr.k", ts, "")],
            "FROM hd_dw_proposals": [(2, "302", "B", "tue,thu,sat", 60.0, 59.5, "dr.k", ts, "")],
        }
        return ps.collect(_Conn(data), date(2026, 11, 30))

    def test_collect_counts_and_order(self):
        P = self._P()
        self.assertEqual(P["counts"], {"ESA": 2, "iron": 1, "lab": 1, "dw": 1, "total": 5, "patients": 2})
        self.assertEqual([i["shift"] for i in P["items"]][:2], ["morning", "morning"])   # กะเช้าก่อนกะค่ำ
        self.assertEqual(P["items"][0]["at"], "07:53")
        texts = [i["text"] for i in P["items"]]
        self.assertTrue(any("ให้เหล็ก IV ก่อน (ESA คงเดิม)" in t and "protocol" not in t for t in texts))
        self.assertIn("⬆ เพิ่ม ESA: 4000 IU → 5000 IU", texts)
        self.assertIn("⏸ งด ESA ชั่วคราว (เดิม 4000 IU)", texts)
        self.assertIn("DW 60 → 59.5 kg", texts)
        self.assertTrue(any(i["hb"] == "8.9 (30/11)" for i in P["items"]))

    def test_pdf_builds_and_filters_shift(self):
        P = self._P()
        full = ps.pdf_bytes(P)
        self.assertTrue(full.startswith(b"%PDF"))
        evening = ps.pdf_bytes(P, shift="evening")
        self.assertTrue(evening.startswith(b"%PDF"))
        self.assertTrue(ps.pdf_bytes({"date": "2026-11-30", "items": [], "counts": P["counts"]}).startswith(b"%PDF"))

    def test_glyph_sanitizer(self):
        self.assertEqual(ps._g("⬆ เพิ่ม ESA: 4000 → 5000"), "เพิ่ม เพิ่ม ESA: 4000 -> 5000")
        self.assertEqual(ps._g("💉 ให้เหล็ก"), "ให้เหล็ก")
        self.assertEqual(ps._g(None), "")


class DecideBridgeGuardTest(unittest.TestCase):
    """blueprint: อนุมัติเหล็กต้องผ่านสะพานเมื่อเปิด ap_sync_orders และข้อความท้ายตรงบริบท."""
    def setUp(self):
        with open("hd_module/blueprint.py", encoding="utf-8") as f:
            self.src = f.read()

    def test_iron_bridge_present_and_guarded(self):
        i = self.src.find('elif decision == "approve" and applied == "iron":')
        self.assertGreater(i, 0)
        blk = self.src[i:i + 900]
        self.assertIn("_ob.is_enabled()", blk)
        self.assertIn('sync_lab_ap(conn, patient_id, "iron_iv"', blk)
        self.assertIn("except Exception", blk)

    def test_message_tail_per_action(self):
        self.assertIn('tail = "ให้เหล็ก IV ตั้งแต่รอบถัดไป · ESA ขนาดเดิม"', self.src)
        self.assertIn('tail = "งด ESA ตั้งแต่รอบถัดไป"', self.src)
        self.assertIn('tail += " · เข้ารายการยาแล้ว (รอยืนยัน)"', self.src)

    def test_plan_routes_exist(self):
        self.assertIn('@hd_bp.route("/esa/plan", methods=["GET"])', self.src)
        self.assertIn('@hd_bp.route("/esa/plan.pdf", methods=["GET"])', self.src)


if __name__ == "__main__":
    unittest.main()
