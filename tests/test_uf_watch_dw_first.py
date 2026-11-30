"""30 พ.ย. 2569 — UF Watch: DW มาก่อนเป้าที่ตั้ง + จุดตรวจชั่วโมงถัดไป (ปรับปรุงการ์ด UF Progress เดิม)."""
import unittest
from datetime import datetime, timedelta, timezone

from hd_module.uf_watch import DEFAULTS, FLAG_TH, evaluate


def _st(min_ago):
    return datetime.now(timezone.utc) - timedelta(minutes=min_ago)


class DwFirstTest(unittest.TestCase):
    def test_real_case_goal_over_dw_overrides_speed_up(self):
        """ตัว 39 kg ก่อนฟอก 39.8 (IDWG 0.8) เป้า 1500 · 62 นาที ได้ 290 ที่ 380 mL/h → เดิมบอกเร่ง ตอนนี้บอกถึง DW แล้ว"""
        st = _st(62)
        w = evaluate(1500, 290, st, 4.0, dry_weight=39.0, last_record_at=st + timedelta(minutes=60), current_rate=380, pre_weight=39.8)
        self.assertEqual(w["flag"], "dw_reached")
        self.assertEqual(w["flag_th"], FLAG_TH["dw_reached"])
        self.assertEqual(w["dw_need_ml"], 1100)
        self.assertEqual(w["goal_over_dw_ml"], 400)
        self.assertIn("ลดเป้าเป็น ~1100", w["text"])
        self.assertIn(w["flag_before_dw"], ("behind", "caution"))
        self.assertLess(w["projected_vs_dw"], 0)

    def test_goal_reasonable_keeps_original_flag(self):
        st = _st(62)
        w = evaluate(1100, 290, st, 4.0, dry_weight=39.0, last_record_at=st + timedelta(minutes=60), current_rate=380, pre_weight=39.8)
        self.assertEqual(w["flag"], "ok")
        self.assertNotIn("goal_over_dw_text", w)

    def test_goal_over_dw_but_projection_short_keeps_behind_with_note(self):
        """เป้าสูงกว่า DW แต่ถ้าอัตราตอนนี้ยังไม่ถึง DW → คงธงเดิม แต่เติมหมายเหตุเป้าสูง"""
        st = _st(120)
        w = evaluate(2000, 300, st, 4.0, dry_weight=60.0, last_record_at=st + timedelta(minutes=115), current_rate=150, pre_weight=61.0)
        self.assertIn(w["flag"], ("behind", "caution", "high_rate"))
        self.assertIn("goal_over_dw_text", w)
        self.assertIn("⚠ เป้า 2000 สูงกว่าที่ต้องถึง DW", w["text"])

    def test_allowance_from_limits(self):
        st = _st(62)
        w = evaluate(1500, 290, st, 4.0, dry_weight=39.0, last_record_at=st, current_rate=380, pre_weight=39.8,
                     limits=dict(DEFAULTS, goal_allowance_ml=700))
        self.assertEqual(w["dw_need_ml"], 1500)          # 800 + 700 → เป้าพอดี ไม่เตือน
        self.assertNotIn("goal_over_dw_text", w)

    def test_no_weights_no_change(self):
        st = _st(62)
        w = evaluate(1500, 290, st, 4.0, last_record_at=st, current_rate=380)
        self.assertNotIn("dw_need_ml", w)
        self.assertIn(w["flag"], ("behind", "ok", "caution"))


class CheckpointTest(unittest.TestCase):
    def test_next_hour_checkpoint(self):
        st = _st(62)
        w = evaluate(1500, 290, st, 4.0, last_record_at=st, current_rate=380)
        self.assertEqual(w["next_checkpoint"], {"at_min": 120, "expected_ml": 750})
        w2 = evaluate(1500, 1400, _st(230), 4.0, last_record_at=_st(5), current_rate=380)
        self.assertEqual(w2["next_checkpoint"], {"at_min": 240, "expected_ml": 1500})   # ชั่วโมงสุดท้าย = เป้าเต็ม
        w3 = evaluate(1500, 1500, _st(245), 4.0, last_record_at=_st(2), current_rate=380)
        self.assertNotIn("next_checkpoint", w3)        # เลยเวลาแล้ว ไม่มีจุดตรวจ


if __name__ == "__main__":
    unittest.main()
