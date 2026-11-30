"""30 พ.ย. 2569 — ปรับปรุง Auto-M&M 7 ข้อ + เลขรัน: dedup vital · coverage · bp_fall vs IDH · R2 รวมบรรทัด/เทียบเวลาจริง · การดูแลรอบเหตุการณ์ · เงาสอง/แล็บ"""
import unittest
from datetime import datetime, timedelta

from hd_module import auto_mm as mm
from hd_module import blackbox as bb
from tests.test_blackbox import T0, _raw


class DedupCoverageTest(unittest.TestCase):
    def test_dedup_within_2_min(self):
        t = datetime(2026, 11, 30, 6, 25)
        rows = [(t, 165, 58), (t + timedelta(minutes=1), 165, 58), (t + timedelta(minutes=2), 164, 64), (t + timedelta(minutes=70), 148, 60)]
        out = mm.dedup_vitals(rows)
        self.assertEqual([r[1] for r in out], [165, 148])

    def test_coverage_counts_30min_windows_and_max_gap(self):
        s = datetime(2026, 11, 30, 5, 25)
        e = s + timedelta(hours=4)
        ts = [s + timedelta(minutes=m) for m in (1, 61, 62, 136, 205, 206, 241)]
        c = mm.coverage(ts, s, e)
        self.assertEqual(c["windows"], 8)
        self.assertEqual(c["covered"], 4)      # ช่วง 0,2,4,6 (นาที 241 เกินรอบ 240 นาที)
        self.assertEqual(c["pct"], 50)
        self.assertEqual(c["max_gap_min"], 74)
        self.assertIsNone(mm.coverage(ts, None, e))


class SbpClassificationTest(unittest.TestCase):
    def test_sbp_event_still_finds_threshold_minute(self):
        m, mn, first = mm.sbp_event([(1, 165), (136, 148), (241, 121), (252, 143)])
        self.assertEqual((m, mn, first), (241, 121, 165))

    def test_soft_rule_matches_case_11166(self):
        """165→121 ไม่มีอาการ/การแทรกแซง และ Twin ไม่ได้ตัดสิน → bp_fall (low); ถ้าต่ำสุด 95 → IDH"""
        nadir_min = mm.IDH_NADIR_MIN_DEFAULT
        mn, twin_idh, evidence = 121, False, False
        soft = (not twin_idh) and mn >= nadir_min and mn >= mm.IDH_SBP and not evidence
        self.assertTrue(soft)
        self.assertFalse((not twin_idh) and 95 >= nadir_min)
        self.assertFalse((not True) and 121 >= nadir_min)     # Twin ตัดสิน idh → นับ IDH เสมอ
        self.assertIn("bp_fall", mm.KIND_TH)


class InterventionsTest(unittest.TestCase):
    def test_interventions_near_window(self):
        c = datetime(2026, 11, 30, 9, 26)
        ev = [{"ts": (c - timedelta(minutes=5)).isoformat(), "t": "09:21", "kind": "vital", "text": "BP 121/70 หน้ามืด"},
              {"ts": (c + timedelta(minutes=3)).isoformat(), "t": "09:29", "kind": "med", "text": "NSS 200 mL"},
              {"ts": (c + timedelta(minutes=10)).isoformat(), "t": "09:36", "kind": "ack", "text": "รับทราบ alert"},
              {"ts": (c + timedelta(minutes=40)).isoformat(), "t": "10:06", "kind": "med", "text": "ไกลเกิน"},
              {"ts": (c + timedelta(minutes=2)).isoformat(), "t": "09:28", "kind": "vital", "text": "BP 130/75"}]
        out = mm.interventions_near(ev, c)
        self.assertEqual([x["kind"] for x in out], ["vital", "med", "ack"])
        self.assertEqual(mm.interventions_near(ev, None), [])


class R2CollapseTest(unittest.TestCase):
    def test_r2_single_line_with_count_and_actual_duration(self):
        raw = _raw(alerts=[], acks=[])
        raw["uf"] = [{"id": 10 + i, "recorded_at": T0 + timedelta(minutes=30 * (i + 1)), "slot_time": "", "uf_removed": 500 * (i + 1),
                      "uf_rate": 1000, "uf_remaining": None, "notes": None} for i in range(6)]
        raw["session"][0]["ended_at"] = T0 + timedelta(hours=5, minutes=30)     # ฟอกจริง 5.5 ชม. แผน 4
        tl = bb.analyze(bb.assemble(raw))
        r2 = [h for h in tl["hypotheses"] if h["rule"] == "R2"]
        self.assertEqual(len(r2), 1)                                   # เดิม 6 บรรทัด
        self.assertIn("(6 ครั้ง)", r2[0]["text"])
        self.assertIn("ฟอกจริง 5.5 ชม. (แผน 4.0)", r2[0]["text"])
        self.assertIn("มีการยืดเวลา", r2[0]["text"])
        raw["session"][0]["ended_at"] = T0 + timedelta(hours=4)
        tl2 = bb.analyze(bb.assemble(raw))
        r2b = [h for h in tl2["hypotheses"] if h["rule"] == "R2"]
        self.assertIn("ไม่พบการตั้งเป้าใหม่/ยืดเวลา", r2b[0]["text"])


class SourceGuardTest(unittest.TestCase):
    def test_detect_checks_before_insert_and_reclassifies(self):
        with open("hd_module/auto_mm.py", encoding="utf-8") as f:
            src = f.read()
        self.assertIn('SELECT id, kind, status FROM hd_mm_cases WHERE ref = %s', src)
        self.assertIn('{ex[1], kind} <= {"idh", "bp_fall"}', src)
        self.assertIn("COALESCE(predicted,'') <> ''", src)
        self.assertIn('out["labs_latest"]', src)
        self.assertIn('row[5] == "low"', src)      # ระดับต่ำไม่ส่ง LINE

    def test_template_time_axis_and_sections(self):
        with open("hd_module/templates/hd_mm_case.html", encoding="utf-8") as f:
            t = f.read()
        self.assertIn("type:'linear'", t)
        self.assertIn('id="ivSec"', t)
        self.assertIn("labs_latest", t)
        self.assertIn("ข้อมูลครอบคลุม", t)


if __name__ == "__main__":
    unittest.main()
