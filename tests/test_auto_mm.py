"""29 พ.ย. 2569 — 🎬 Auto-M&M ขั้น 1: นิยาม IDH · replay · counterfactual · line text · detect/build บน fake DB."""
import json
import unittest
from datetime import datetime, timedelta

from hd_module import auto_mm as mm


class SbpEventTest(unittest.TestCase):
    def test_idh_by_absolute_and_by_drop(self):
        self.assertEqual(mm.sbp_event([(0, 150), (30, 140), (60, 88)]), (60, 88, 150))
        self.assertEqual(mm.sbp_event([(0, 160), (30, 150), (60, 128)]), (60, 128, 160))   # drop ≥30
        self.assertEqual(mm.sbp_event([(0, 130), (30, 125), (60, 120)]), (None, 120, 130))
        self.assertEqual(mm.sbp_event([]), (None, None, None))


class ReplayTest(unittest.TestCase):
    def test_replay_finds_high_before_idh(self):
        t0 = datetime(2026, 11, 28, 8, 0)
        static = {"uf_goal": 3500, "pre_weight": 63.5, "duration_hours": 4.0, "dry_weight": 60.0, "idh_history": 3, "hb": 9.0, "albumin": 3.2, "age": 72}
        vit = [(t0, 135, 70), (t0 + timedelta(minutes=30), 128, 78), (t0 + timedelta(minutes=60), 118, 88), (t0 + timedelta(minutes=90), 109, 96),
               (t0 + timedelta(minutes=120), 86, 102)]      # drop reaches 30 and SBP < 90 both at minute 120
        ufs = [(t0 + timedelta(minutes=30), 900, 1000), (t0 + timedelta(minutes=60), 1800, 1000), (t0 + timedelta(minutes=90), 2700, 1000)]
        r = mm.replay(static, vit, ufs, t0, 4.0, high=60)
        self.assertEqual(len(r["points"]), 5)
        self.assertEqual(r["idh_min"], 120)
        self.assertIsNotNone(r["first_high_min"])
        self.assertLess(r["first_high_min"], 120)
        self.assertEqual(r["lead_min"], 120 - r["first_high_min"])
        self.assertTrue(r["factors_at_high"])
        self.assertTrue(all(0 <= p["score"] <= 100 for p in r["points"]))

    def test_replay_no_idh(self):
        t0 = datetime(2026, 11, 28, 8, 0)
        vit = [(t0, 130, 70), (t0 + timedelta(minutes=60), 128, 72), (t0 + timedelta(minutes=120), 126, 74)]
        r = mm.replay({"uf_goal": 1500, "dry_weight": 60.0, "duration_hours": 4.0}, vit, [], t0, 4.0)
        self.assertIsNone(r["idh_min"])
        self.assertIsNone(r["lead_min"])


class CounterfactualTest(unittest.TestCase):
    def test_idh_counterfactuals(self):
        d = {"replay": {"lead_min": 23, "first_high_min": 67, "idh_min": 90, "high_threshold": 60, "factors_at_high": ["SBP ตกต่อเนื่อง"], "points": [1]},
             "fingerprint": {"enough": True, "safe_uf_ml": 2400, "uf_break_ml": 2600},
             "blackbox": {"session": {"uf_goal": 3200, "duration_hours": 4.0}},
             "context": {"proposals": [{"kind": "dw", "action": "down", "proposed": "59.5", "status": "rejected"}],
                         "clone": [{"domain": "dw", "predicted": "down", "actual": "keep", "matched": False}]}}
        cf = mm._counterfactuals("idh", d)
        whats = [c["what"] for c in cf]
        self.assertIn("UF ตามซองปลอดภัยส่วนตัว", whats)
        self.assertIn("เตือนล่วงหน้า", whats)
        self.assertIn("ข้อเสนอที่ยังไม่ได้ทำ", whats)
        self.assertIn("แบบแผนตัวเอง (เงาสอง)", whats)
        self.assertIn("2,400", cf[0]["text"])
        self.assertIn("23 นาที", cf[1]["text"])

    def test_line_text(self):
        t = mm.line_text({"id": 5, "kind": "idh", "title": "IDH เตียง 3 SBP ต่ำสุด 78", "hn": "123"},
                         {"replay": {"lead_min": 18}, "counterfactuals": [{"text": "ถ้าจำกัด UF…"}]}, base_url="https://x")
        self.assertIn("🎬 Auto-M&M", t)
        self.assertIn("HN 123", t)
        self.assertIn("ก่อน 18 นาที", t)
        self.assertIn("https://x/hd/mm/5", t)
        self.assertNotIn("พยาบาล", t)


# ───────── fake DB for detect() ─────────
class _Cur:
    def __init__(self, db):
        self.db, self._rows = db, []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        s = " ".join(sql.split())
        self.db["log"].append(s)
        self._rows = []
        if s.startswith(("SAVEPOINT", "RELEASE", "ROLLBACK", "CREATE")):
            return
        if "FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id WHERE s.session_date >= %s" in s:
            self._rows = self.db["sessions"]
        elif s.startswith("SELECT recorded_at, sbp FROM (SELECT recorded_at, sbp FROM hd_vital_signs"):
            self._rows = self.db["vitals"].get(params[0], [])
        elif s.startswith("SELECT outcome FROM hd_idh_twin_state"):
            self._rows = []
        elif s.startswith("SELECT COUNT(*), MIN(alert_type) FROM hd_clinical_alerts"):
            self._rows = [(self.db["crit"].get(params[0], 0), "hypotension")]
        elif "alert_type ILIKE '%access%'" in s:
            self._rows = [(0,)]
        elif "FROM hd_labs l JOIN hd_patient_mapping p" in s:
            self._rows = self.db["labs"]
        elif "ROW_NUMBER() OVER" in s:
            self._rows = self.db["missed"]
        elif s.startswith("INSERT INTO hd_mm_cases"):
            if params[0] in self.db["refs"]:
                self._rows = []
            else:
                self.db["refs"].add(params[0])
                self.db["cases"].append(params)
                self._rows = [(len(self.db["cases"]),)]

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _Conn:
    def __init__(self, db):
        self.db = db

    def cursor(self):
        return _Cur(self.db)

    def commit(self):
        pass

    def rollback(self):
        pass


class DetectTest(unittest.TestCase):
    def test_detect_kinds_and_idempotent(self):
        t0 = datetime(2026, 11, 28, 8, 0)
        d0 = t0.date()
        db = {"log": [], "refs": set(), "cases": [],
              # id, pid, hn, sdate, started, ended, status, uf_goal, actual_uf, hours, bed
              "sessions": [(1, 10, "100", d0, t0, t0 + timedelta(hours=4), "completed", 3000, 2900, 4.0, 3),
                           (2, 11, "101", d0, t0, t0 + timedelta(hours=2), "completed", 3000, 1500, 4.0, 4),
                           (3, 12, "102", d0, t0, t0 + timedelta(hours=4), "completed", 2000, 2000, 4.0, 5)],
              "vitals": {1: [(t0, 150), (t0 + timedelta(minutes=120), 85)], 2: [(t0, 130), (t0 + timedelta(minutes=60), 128)], 3: [(t0, 130)]},
              "crit": {3: 1},
              "labs": [(13, "103", d0, 7.8, 5.0, 10.1), (14, "104", d0, 11.0, 6.7, 11.0)],
              "missed": [(15, "105", 2, d0)]}
        conn = _Conn(db)
        r = mm.detect(conn, since_days=3, now=t0 + timedelta(hours=6))
        kinds = sorted(c[1] for c in db["cases"])
        self.assertEqual(kinds, ["critical_alert", "early_stop", "hb_drop", "idh", "k_high", "missed"])
        self.assertEqual(r["new"], 6)
        idh = next(c for c in db["cases"] if c[1] == "idh")
        self.assertEqual(idh[2], "medium")           # min 85 ≥ 80
        self.assertIn("SBP ต่ำสุด 85", idh[7])
        early = next(c for c in db["cases"] if c[1] == "early_stop")
        self.assertIn("120 นาที", early[7])
        # second run adds nothing
        self.assertEqual(mm.detect(conn, since_days=3, now=t0 + timedelta(hours=6))["new"], 0)


if __name__ == "__main__":
    unittest.main()
