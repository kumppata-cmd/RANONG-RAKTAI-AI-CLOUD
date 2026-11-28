"""28 พ.ย. 2569 — Med Sheet Reader ขั้นที่ 3 (LINE → ร่าง): logic tests without DB/API."""
import unittest
from hd_module import line_med_bridge as b


class HnFromFolder(unittest.TestCase):
    def test_folder_forms(self):
        self.assertEqual(b.hn_from_folder("67398_นายทดสอบ"), "67398")
        self.assertEqual(b.hn_from_folder("HN12345"), "12345")
        self.assertEqual(b.hn_from_folder("00049160_นางประนอม"), "00049160")
        self.assertEqual(b.hn_from_folder(""), "")
        self.assertEqual(b.hn_from_folder("review"), "")


class Summary(unittest.TestCase):
    def test_summary_text(self):
        pages = [{"items": [{"drug": "Sevelamer", "dose": "800 mg", "frequency": "13pt", "status": "active"},
                            {"drug": "Losartan", "dose": "50 mg", "frequency": "off", "status": "off"},
                            {"drug": "Epiao", "dose": "4000 u", "frequency": "q1w", "status": "active", "flags": ["unit"]}]}]
        t = b._summary_text("67398", "นายทดสอบ", pages, 2, 1, 1, "https://x", ["r1"])
        self.assertIn("HN 67398", t)
        self.assertIn("อ่านได้ 3 รายการ · สร้างร่าง 2 รายการ · ⚠️ มีธง 1 · หยุด/hold 1", t)
        self.assertIn("• Sevelamer 800 mg 13pt", t)
        self.assertNotIn("• Losartan", t)
        self.assertIn("Epiao 4000 u q1w ⚠️", t)
        self.assertIn("https://x/hd/pending-inbox", t)


class Guards(unittest.TestCase):
    def test_off_switch_is_noop(self):
        import hd_module.line_med_bridge as m
        orig = m.is_enabled
        m.is_enabled = lambda *a, **k: False
        try:
            r = m.handle("/nonexistent.jpg", "abcdef12", "67398_x", "U1")
        finally:
            m.is_enabled = orig
        self.assertEqual(r["status"], "off")

    def test_no_api_key(self):
        import os
        import hd_module.line_med_bridge as m
        orig = m.is_enabled
        m.is_enabled = lambda *a, **k: True
        old = os.environ.pop("ANTHROPIC_API_KEY", None)
        try:
            r = m.handle("/nonexistent.jpg", "abcdef12", "67398_x", "U1")
        finally:
            m.is_enabled = orig
            if old is not None:
                os.environ["ANTHROPIC_API_KEY"] = old
        self.assertEqual(r["status"], "no_api_key")


if __name__ == "__main__":
    unittest.main()
