"""1 ธ.ค. 2569 — record_core: ทางเขียนกลาง Vital/UF (กันซ้ำ 2 นาที · 1 ช่องเวลา = 1 แถว · source · ไม่ raise)"""
import unittest
from datetime import datetime, timedelta

from hd_module import record_core as rc


class Cur:
    """จำลอง DB: เก็บแถว vital/uf ในหน่วยความจำ ตอบเฉพาะ SQL ที่ record_core ใช้"""

    def __init__(self, fail_source_col=False):
        self.vitals, self.ufs, self.sql = [], [], []
        self.fail_source_col = fail_source_col
        self._res = None
        self._seq = 0

    def execute(self, q, p=None):
        q1 = " ".join(q.split())
        self.sql.append(q1)
        self._res = []
        if q1.startswith("SELECT id, sbp, dbp, heart_rate FROM hd_vital_signs"):
            sid, phase, lo, hi, _ = p
            self._res = [(v["id"], v["sbp"], v["dbp"], v["hr"]) for v in self.vitals
                         if v["sid"] == sid and v["phase"] == phase and lo <= v["ts"] <= hi]
        elif q1.startswith("INSERT INTO hd_vital_signs"):
            if "source" in q1 and self.fail_source_col:
                raise RuntimeError('column "source" does not exist')
            self._seq += 1
            sid, phase, ts, sbp, dbp, hr = p[:6]
            self.vitals.append({"id": self._seq, "sid": sid, "phase": phase, "ts": ts, "sbp": sbp, "dbp": dbp, "hr": hr,
                                "source": p[11] if len(p) > 11 else None})
            self._res = [(self._seq,)]
        elif q1.startswith("UPDATE hd_vital_signs SET sbp"):
            vid = p[5]
            for v in self.vitals:
                if v["id"] == vid:
                    v["sbp"] = p[0] if p[0] is not None else v["sbp"]
                    self._res = [(vid,)]
        elif q1.startswith("SELECT id, uf_removed, uf_rate, uf_remaining FROM hd_uf_records"):
            sid, slot = p
            self._res = [(u["id"], u["removed"], u["rate"], u["rem"]) for u in self.ufs if u["sid"] == sid and u["slot"] == slot][-1:]
        elif q1.startswith("UPDATE hd_uf_records SET"):
            for u in self.ufs:
                if u["id"] == p[-1]:
                    u["removed"] = p[0] if p[0] is not None else u["removed"]
                    u["rate"] = p[1] if p[1] is not None else u["rate"]
        elif q1.startswith("SELECT id FROM hd_uf_records WHERE session_id = %s AND uf_removed = %s"):
            sid, removed, lo, hi = p
            self._res = [(u["id"],) for u in self.ufs if u["sid"] == sid and u["removed"] == removed and lo <= u["ts"] <= hi][:1]
        elif q1.startswith("INSERT INTO hd_uf_records"):
            self._seq += 1
            self.ufs.append({"id": self._seq, "sid": p[0], "slot": p[1], "removed": p[2], "rate": p[3], "rem": p[4], "ts": p[5],
                             "source": p[8] if len(p) > 8 else None})
            self._res = [(self._seq,)]

    def fetchall(self):
        return list(self._res or [])

    def fetchone(self):
        return self._res[0] if self._res else None


T0 = datetime(2026, 12, 1, 1, 0, 0)


class VitalTests(unittest.TestCase):
    def test_insert_then_duplicate_within_2min(self):
        cur = Cur()
        r1 = rc.record_vital(cur, 5, "intra", sbp=120, dbp=80, hr=72, recorded_at=T0, source="sheet")
        r2 = rc.record_vital(cur, 5, "intra", sbp="120", dbp="80", hr="72", recorded_at=T0 + timedelta(seconds=50), source="quick")
        self.assertTrue(r1["created"])
        self.assertFalse(r2["created"])
        self.assertEqual(r2["duplicate_of"], r1["id"])
        self.assertEqual(len(cur.vitals), 1)
        self.assertEqual(cur.vitals[0]["source"], "sheet")

    def test_same_values_after_window_is_new_row(self):
        cur = Cur()
        rc.record_vital(cur, 5, "intra", sbp=120, dbp=80, hr=72, recorded_at=T0)
        r = rc.record_vital(cur, 5, "intra", sbp=120, dbp=80, hr=72, recorded_at=T0 + timedelta(minutes=30))
        self.assertTrue(r["created"])
        self.assertEqual(len(cur.vitals), 2)

    def test_different_value_same_minute_is_new_row(self):
        cur = Cur()
        rc.record_vital(cur, 5, "intra", sbp=120, dbp=80, hr=72, recorded_at=T0)
        r = rc.record_vital(cur, 5, "intra", sbp=122, dbp=88, hr=74, recorded_at=T0)
        self.assertTrue(r["created"])

    def test_phase_isolation_and_unknown_source(self):
        cur = Cur()
        rc.record_vital(cur, 5, "pre", sbp=120, dbp=80, hr=72, recorded_at=T0)
        r = rc.record_vital(cur, 5, "intra", sbp=120, dbp=80, hr=72, recorded_at=T0, source="hacker")
        self.assertTrue(r["created"])
        self.assertEqual(r["source"], "unknown")

    def test_nothing_to_save(self):
        cur = Cur()
        r = rc.record_vital(cur, 5, "intra")
        self.assertIsNone(r["id"])
        self.assertEqual(cur.sql, [])

    def test_fallback_without_source_column(self):
        cur = Cur(fail_source_col=True)
        r = rc.record_vital(cur, 5, "intra", sbp=100, dbp=60, hr=90, recorded_at=T0)
        self.assertTrue(r["created"])
        self.assertIn("ROLLBACK TO SAVEPOINT rc_v", cur.sql)
        self.assertIn("RELEASE SAVEPOINT rc_v", cur.sql)


class UfTests(unittest.TestCase):
    def test_slot_upsert_and_duplicate(self):
        cur = Cur()
        r1 = rc.record_uf(cur, 5, uf_removed=500, uf_rate=800, uf_remaining=2000, recorded_at=T0, slot_time="08:00", source="sheet")
        r2 = rc.record_uf(cur, 5, uf_removed=500, uf_rate=800, uf_remaining=2000, recorded_at=T0, slot_time="08:00", source="sheet")
        r3 = rc.record_uf(cur, 5, uf_removed=700, uf_rate=800, uf_remaining=1800, recorded_at=T0, slot_time="08:00", source="sheet")
        self.assertTrue(r1["created"])
        self.assertEqual(r2["duplicate_of"], r1["id"])
        self.assertTrue(r3["updated"])
        self.assertEqual(len(cur.ufs), 1)
        self.assertEqual(cur.ufs[0]["removed"], 700)

    def test_slot_from_timestamp_thai(self):
        cur = Cur()
        r = rc.record_uf(cur, 5, uf_removed=300, recorded_at=datetime(2026, 12, 1, 1, 7))
        self.assertTrue(r["created"])
        self.assertEqual(cur.ufs[0]["slot"], "08:07")

    def test_dedup_same_removed_within_2min_other_slot(self):
        cur = Cur()
        rc.record_uf(cur, 5, uf_removed=300, recorded_at=T0, slot_time="08:00")
        r = rc.record_uf(cur, 5, uf_removed=300, recorded_at=T0 + timedelta(minutes=1), slot_time="08:01")
        self.assertIsNotNone(r["duplicate_of"])
        self.assertEqual(len(cur.ufs), 1)


class BootTests(unittest.TestCase):
    def test_boot_sql_adds_source_columns(self):
        self.assertTrue(any("hd_vital_signs ADD COLUMN IF NOT EXISTS source" in q for q in rc.BOOT_SQL))
        self.assertTrue(any("hd_uf_records ADD COLUMN IF NOT EXISTS source" in q for q in rc.BOOT_SQL))

    def test_no_direct_inserts_left_in_blueprint(self):
        import os
        src = open(os.path.join(os.path.dirname(__file__), "..", "hd_module", "blueprint.py"), encoding="utf-8").read()
        self.assertNotIn("INSERT INTO hd_vital_signs", src)
        self.assertNotIn("INSERT INTO hd_uf_records", src)


if __name__ == "__main__":
    unittest.main()
