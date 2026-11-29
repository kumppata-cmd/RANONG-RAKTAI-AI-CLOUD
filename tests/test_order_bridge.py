"""29 พ.ย. 2569 — 🌉 สะพาน Autopilot → hd_medication_orders (fake DB)."""
import unittest

from hd_module import order_bridge as ob


class _Cur:
    def __init__(self, db):
        self.db, self._rows = db, []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        s = " ".join(sql.split())
        self.db.log.append(s)
        self._rows = []
        if s.startswith(("SAVEPOINT", "RELEASE", "ROLLBACK")):
            return
        if s.startswith("SELECT id, drug_name, drug_category, dose, frequency, verify_status FROM hd_medication_orders"):
            self._rows = [(r["id"], r["drug_name"], r["drug_category"], r["dose"], r["frequency"], r["verify_status"])
                          for r in self.db.rows if r["patient_id"] == params[0] and r["is_active"] and r["verify_status"] != "rejected"]
        elif s.startswith("UPDATE hd_medication_orders SET is_active = FALSE"):
            for r in self.db.rows:
                if r["id"] == params[1]:
                    r["is_active"], r["stop_reason"] = False, params[0]
        elif s.startswith("UPDATE hd_medication_orders SET dose = %s, notes"):
            for r in self.db.rows:
                if r["id"] == params[2]:
                    r["dose"], r["notes"] = params[0], params[1]
        elif s.startswith("UPDATE hd_medication_orders SET dose = COALESCE"):
            for r in self.db.rows:
                if r["id"] == params[3]:
                    r["dose"] = params[0] or r["dose"]
                    r["frequency"] = params[1] or r["frequency"]
                    r["notes"] = params[2]
        elif s.startswith("UPDATE hd_medication_orders SET is_active = TRUE"):
            for r in self.db.rows:
                if r["id"] == params[2]:
                    r["is_active"], r["stop_reason"], r["dose"] = True, None, params[0]
        elif s.startswith("SELECT id FROM hd_medication_orders WHERE patient_id = %s AND is_active = FALSE"):
            c = [r for r in self.db.rows if r["patient_id"] == params[0] and not r["is_active"] and (r.get("stop_reason") or "").startswith("Autopilot: งด ESA")]
            self._rows = [(c[-1]["id"],)] if c else []
        elif s.startswith("INSERT INTO hd_medication_orders"):
            rid = len(self.db.rows) + 1
            self.db.rows.append({"id": rid, "patient_id": params[0], "drug_name": params[1], "drug_category": params[2], "dose": params[3],
                                 "route": params[4], "frequency": params[5], "is_active": True, "verify_status": params[6], "notes": params[7],
                                 "source": "autopilot"})
            self._rows = [(rid,)]

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _Conn:
    def __init__(self, rows=None):
        self.rows, self.log = rows or [], []

    def cursor(self):
        return _Cur(self)


def _row(i, pid, name, cat, dose, active=True, status="confirmed", freq=""):
    return {"id": i, "patient_id": pid, "drug_name": name, "drug_category": cat, "dose": dose, "frequency": freq,
            "is_active": active, "verify_status": status, "notes": None, "stop_reason": None}


class ParseTest(unittest.TestCase):
    def test_group_and_parse(self):
        self.assertEqual(ob.group_of("Eprex 4000 IU"), "esa")
        self.assertEqual(ob.group_of("Venofer", None), "iron")
        self.assertEqual(ob.group_of("Sevelamer 800", "other"), "binder")
        self.assertEqual(ob.group_of("Amlodipine"), None)
        self.assertEqual(ob.parse_proposed("Iron sucrose 100 mg IV ทุกรอบฟอก ×10", "Iron"), ("Iron sucrose", "100 mg IV", "ทุกรอบฟอก"))
        self.assertEqual(ob.parse_proposed("", "Iron sucrose"), ("Iron sucrose", "", ""))


class EsaTest(unittest.TestCase):
    def test_increase_updates_active_esa_row(self):
        db = _Conn([_row(1, 7, "Epiao", "esa", "4000 IU"), _row(2, 7, "Amlodipine", "antihypertensive", "5 mg")])
        res = ob.sync_esa(db, 7, "increase", "6000 IU", "4000 IU", "kamphon")
        self.assertEqual(res["ids"], [1])
        self.assertEqual(db.rows[0]["dose"], "6000 IU")
        self.assertEqual(db.rows[1]["dose"], "5 mg")
        self.assertIn("RELEASE SAVEPOINT ob", db.log)

    def test_hold_then_resume_restores_same_row(self):
        db = _Conn([_row(1, 7, "Epiao", "esa", "4000 IU")])
        res = ob.sync_esa(db, 7, "hold", None, "4000 IU", "kamphon")
        self.assertEqual(res["ids"], [1])
        self.assertFalse(db.rows[0]["is_active"])
        self.assertTrue(db.rows[0]["stop_reason"].startswith("Autopilot: งด ESA"))
        res2 = ob.sync_esa(db, 7, "resume", "2000 IU", "งดชั่วคราว", "kamphon")
        self.assertEqual(res2["ids"], [1])
        self.assertTrue(db.rows[0]["is_active"])
        self.assertEqual(db.rows[0]["dose"], "2000 IU")

    def test_no_esa_row_creates_pending_draft(self):
        db = _Conn([])
        res = ob.sync_esa(db, 7, "increase", "6000 IU", "4000 IU", "kamphon", esa_drug="Eprex")
        self.assertEqual(len(db.rows), 1)
        self.assertEqual(db.rows[0]["drug_name"], "Eprex")
        self.assertEqual(db.rows[0]["verify_status"], "pending")
        self.assertIn("ร่าง", res["done"])

    def test_iron_action_skipped(self):
        db = _Conn([_row(1, 7, "Epiao", "esa", "4000 IU")])
        self.assertIn("skipped", ob.sync_esa(db, 7, "iron", None, "4000 IU", "k"))
        self.assertEqual(db.rows[0]["dose"], "4000 IU")


class LabApTest(unittest.TestCase):
    def test_iron_iv_inserts_pending_when_none(self):
        db = _Conn([])
        res = ob.sync_lab_ap(db, 7, "iron_iv", "Iron sucrose 100 mg IV ทุกรอบฟอก ×10", "kamphon")
        self.assertEqual(db.rows[0]["drug_category"], "iron")
        self.assertEqual(db.rows[0]["dose"], "100 mg IV")
        self.assertEqual(db.rows[0]["verify_status"], "pending")
        self.assertEqual(db.rows[0]["route"], "IV")
        self.assertIn("รอยืนยัน", res["done"])

    def test_binder_up_updates_existing_binder(self):
        db = _Conn([_row(1, 7, "CaCO3", "binder", "1 tab", freq="tid")])
        res = ob.sync_lab_ap(db, 7, "binder_up", "Calcium carbonate 2 tab tid pc", "kamphon")
        self.assertEqual(res["ids"], [1])
        self.assertEqual(db.rows[0]["dose"], "2 tab")
        self.assertEqual(db.rows[0]["frequency"], "tid")
        self.assertEqual(len(db.rows), 1)

    def test_hold_deactivates_group_only(self):
        db = _Conn([_row(1, 7, "Venofer", "iron", "100 mg"), _row(2, 7, "Epiao", "esa", "4000 IU")])
        res = ob.sync_lab_ap(db, 7, "iron_hold", "TSAT 45%", "kamphon")
        self.assertEqual(res["ids"], [1])
        self.assertFalse(db.rows[0]["is_active"])
        self.assertTrue(db.rows[1]["is_active"])

    def test_non_drug_actions_skipped(self):
        db = _Conn([])
        for a in ("hbv_booster", "ca_review", "hcv_pos", "hbsag_pos"):
            self.assertIn("skipped", ob.sync_lab_ap(db, 7, a, "x", "k"))
        self.assertEqual(db.rows, [])


if __name__ == "__main__":
    unittest.main()
