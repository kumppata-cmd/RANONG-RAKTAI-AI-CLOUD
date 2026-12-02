"""29 พ.ย. 2569 ค่ำ — ชุดปรับปรุงฟีเจอร์เดิม 4 ข้อ (อนุมัติ): lab_guard · uf_guard · quality scorecard · rx_timeline.

กติกา: สวิตช์ปิด = เหมือนเดิม → ทดสอบว่า (ก) ฟังก์ชันล้วนให้ผลถูก (ข) blueprint ตรวจสวิตช์ก่อนเสมอ
(ค) โค้ดที่เพิ่มครอบด้วย try/except ที่จุดเรียก."""
import re
import unittest
from datetime import date, datetime

from hd_module import lab_guard as lg
from hd_module import uf_guard as ug
from hd_module import rx_timeline as rx
from hd_module import quality_report as qr


class LabGuardTest(unittest.TestCase):
    def test_clean_values_no_flags(self):
        self.assertEqual(lg.check({"hemoglobin": 10.5, "hematocrit": 32, "potassium": 4.8, "kt_v": 1.4, "urr": 71}), [])

    def test_range_error(self):
        f = lg.check({"potassium": 48})   # พิมพ์ 4.8 เป็น 48
        self.assertEqual(f[0]["sev"], "error")
        self.assertIn("K 48", f[0]["text"])
        self.assertTrue(lg.needs_confirm(f))

    def test_hb_hct_and_ktv_urr_consistency(self):
        f = lg.check({"hemoglobin": 10, "hematocrit": 20})
        self.assertTrue(any(x["code"] == "hb_hct" for x in f))
        f2 = lg.check({"kt_v": 1.4, "urr": 40})
        self.assertTrue(any(x["code"] == "ktv_urr" for x in f2))
        self.assertEqual(lg.check({"kt_v": 1.2, "urr": 66}), [])

    def test_delta_vs_previous(self):
        f = lg.check({"hemoglobin": 6.8}, prev={"hb": 11.0})
        self.assertTrue(any(x["code"] == "delta_hb" for x in f))
        self.assertTrue(any(x["code"] == "critical_hb" and x["sev"] == "info" for x in f))

    def test_critical_only_is_info_not_confirm(self):
        f = lg.check({"potassium": 6.8})
        self.assertEqual([x["sev"] for x in f], ["info"])
        self.assertFalse(lg.needs_confirm(f))

    def test_ignores_non_numeric_and_unknown(self):
        self.assertEqual(lg.check({"hepatitis_b": "negative", "notes": "x", "lab_date": "2026-11-29", "foo": 99}), [])


class UfGuardTest(unittest.TestCase):
    def test_rate_levels(self):
        r, w = ug.rate_check(2000, 60, 4)            # 8.3
        self.assertAlmostEqual(r, 8.3, places=1)
        self.assertEqual(w, [])
        r, w = ug.rate_check(3000, 60, 4)            # 12.5 → ระวัง
        self.assertEqual(len(w), 1)
        self.assertIn("ระวัง", w[0])
        r, w = ug.rate_check(4000, 60, 4)            # 16.7 → เกิน
        self.assertIn("เกินเพดาน 13", w[0])
        self.assertIn("ยืดเวลา", w[0])

    def test_missing_data_silent(self):
        self.assertEqual(ug.rate_check(None, 60, 4), (None, []))
        self.assertEqual(ug.rate_check(2000, None, 4), (None, []))
        self.assertEqual(ug.rate_check(2000, 0, 4), (None, []))

    def test_custom_limits(self):
        _, w = ug.rate_check(3000, 60, 4, {"uf_rate_max": 12, "uf_rate_caution": 9})
        self.assertIn("เกินเพดาน 12", w[0])


class ScorecardTest(unittest.TestCase):
    def test_targets_definitions(self):
        codes = [t[0] for t in qr.TARGETS]
        self.assertEqual(len(codes), len(set(codes)))
        self.assertTrue(qr.TARGETS[0][3](5.5) and not qr.TARGETS[0][3](5.6))
        pth = next(t for t in qr.TARGETS if t[0] == "HD-PTH")
        self.assertTrue(pth[3](300) and not pth[3](900))

    def test_scorecard_lines_skip_empty(self):
        rows = [{"code": "HD-PO4", "name": "P", "numerator": 3, "denominator": 5, "value_pct": 60.0, "target_pct": 60, "status": "pass"},
                {"code": "HD-PTH", "name": "PTH", "numerator": 0, "denominator": 0, "value_pct": 0, "target_pct": 60, "status": "na"}]
        out = qr.scorecard_lines(rows)
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].startswith("✅"))


class RxTimelineTest(unittest.TestCase):
    def test_hours(self):
        s = datetime(2026, 11, 2, 7, 0)
        self.assertEqual(rx._hours(s, datetime(2026, 11, 2, 11, 5)), 4.0)
        self.assertIsNone(rx._hours(s, None))
        self.assertIsNone(rx._hours(s, datetime(2026, 11, 3, 7, 0)))

    def test_build_with_fake_cursor(self):
        """ไม่มี PG: จำลอง cursor ให้คืนรอบ 3 รอบที่ BFR/ตัวกรองเปลี่ยน."""
        class Cur:
            def __init__(self):
                self.last = ""
            def execute(self, sql, params=()):
                self.last = sql
            def fetchall(self):
                q = self.last
                if "FROM hd_patient_mapping WHERE hn" in q:
                    return [(1,)]
                if "FROM hd_sessions" in q:
                    s = datetime(2026, 11, 1, 7, 0)
                    return [(date(2026, 11, 20), "FX-80", 300, 500, s, s.replace(hour=11), "2000u", "AVF", "Epo", "4000", True),
                            (date(2026, 11, 10), "FX-80", 280, 500, s, s.replace(hour=11), "2000u", "AVF", None, None, False),
                            (date(2026, 11, 1), "FX-60", 280, 500, s, s.replace(hour=11), "2000u", "AVF", None, None, False)]
                if "hd_dw_proposals" in q:
                    return [(datetime(2026, 11, 15, 9, 0), 60.0, 59.5)]
                if "hd_prescriptions" in q:
                    return []
                if "SELECT dry_weight" in q:
                    return [(59.5,)]
                return []
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
        class Conn:
            def cursor(self):
                return Cur()
        out = rx.build(Conn(), "000001")
        self.assertEqual(out["sessions"], 3)
        labels = [(c["label"], c["from"], c["to"]) for c in out["changes"]]
        self.assertIn(("ตัวกรอง", "FX-60", "FX-80"), labels)
        self.assertIn(("BFR", "280 mL/min", "300 mL/min"), labels)
        self.assertIn(("DW", "60 kg", "59.5 kg"), labels)
        self.assertEqual(out["current"]["esa"], "Epo 4000")
        self.assertEqual(out["last_change"], "2026-11-20")


class SwitchGuardTest(unittest.TestCase):
    """blueprint ต้องตรวจสวิตช์ก่อนทุกจุด และครอบ try/except — สวิตช์ปิด = เหมือนเดิม."""
    def setUp(self):
        with open("hd_module/blueprint.py", encoding="utf-8") as f:
            self.src = f.read()

    def test_switch_checked_before_each_hook(self):
        for key in ("lab_anti_error", "uf_rate_guard", "quality_targets", "rx_timeline"):
            self.assertGreaterEqual(self.src.count(f'get_setting_value("{key}", "off")'), 1, key)
            self.assertIn(f'"{key}"', self.src)   # allowed_keys

    def test_hooks_wrapped(self):
        for marker in ("from . import lab_guard as _lg", "from .uf_guard import rate_check",
                       # 2 ธ.ค. 2569 (แพทย์สั่ง): น้ำหนักบ้านไม่เติมช่องน้ำหนักก่อนฟอกแล้ว → home_weight (ค่าอ้างอิง) แทน uf_guard.home_weight_today
                       "from . import home_weight as _hw",
                       "from .quality_report import target_scorecard"):
            i = self.src.find(marker)
            self.assertGreater(i, 0, marker)
            self.assertIn("try:", self.src[max(0, i - 400):i], marker)

    def test_preset_includes_all_four(self):
        m = re.search(r'"improve": \{[^}]*"keys": \[([^\]]*)\]', self.src)
        self.assertIsNotNone(m)
        for key in ("lab_anti_error", "uf_rate_guard", "quality_targets", "rx_timeline"):
            self.assertIn(key, m.group(1))


if __name__ == "__main__":
    unittest.main()
