"""29 พ.ย. 2569 — ⚫ ผลลัพธ์ผู้ป่วย (เสียชีวิต/ย้าย/…): validate · csv · month bounds."""
import unittest
from datetime import date

from hd_module import patient_outcomes as po


class ValidateTest(unittest.TestCase):
    def test_requires_outcome_and_date(self):
        self.assertIn("ผลลัพธ์", po.validate({})[1])
        self.assertIn("วันที่", po.validate({"outcome": "transfer"})[1])
        self.assertIn("อนาคต", po.validate({"outcome": "transfer", "event_date": "2099-01-01"})[1])

    def test_death_requires_cause(self):
        self.assertIn("หมวดสาเหตุ", po.validate({"outcome": "death", "event_date": "2026-10-12"})[1])
        clean, err = po.validate({"outcome": "death", "event_date": "2026-10-12", "cause_category": "infection", "place": "hospital",
                                  "cause_detail": "septic shock", "icd10": "a41.9", "notes": "ญาติแจ้ง"})
        self.assertIsNone(err)
        self.assertEqual(clean["event_date"], date(2026, 10, 12))
        self.assertEqual(clean["icd10"], "A41.9")
        self.assertEqual(clean["place"], "hospital")

    def test_non_death_drops_cause(self):
        clean, err = po.validate({"outcome": "transplant", "event_date": "2026-11-01", "cause_category": "infection", "place": "home"})
        self.assertIsNone(err)
        self.assertIsNone(clean["cause_category"])
        self.assertIsNone(clean["place"])

    def test_csv(self):
        st = {"year": 2026, "patients_treated": 150, "patient_years": 140.5, "deaths": 2, "mortality_per_100py": 1.4,
              "rows": [{"hn": "1", "name": "ก", "event_date": "2026-10-12", "outcome": "เสียชีวิต", "cause": "ติดเชื้อ", "cause_detail": None, "icd10": "A41.9", "place": "โรงพยาบาลนี้"}]}
        out = po.csv_export(st)
        self.assertTrue(out.startswith("﻿"))
        self.assertIn("A41.9", out)
        self.assertIn("1.4", out)


if __name__ == "__main__":
    unittest.main()
