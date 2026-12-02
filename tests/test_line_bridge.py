"""29 พ.ย. 2569 — 🔗 hook LINE↔HD A–E: ฝั่ง HD (fake DB) + server.py มีจุดเรียกครบและปลอดภัยเมื่อไม่มี hook."""
import os
import re
import unittest
from datetime import date

from hd_module import line_bridge as lb

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = open(os.path.join(HERE, "..", "server.py"), encoding="utf-8").read()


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
        if s.startswith("SELECT l.lab_date, l.hb FROM hd_labs"):
            self._rows = [(date(2026, 11, 20), 9.1), (date(2026, 10, 20), 10.2)]
        elif s.startswith("SELECT id FROM hd_patient_mapping WHERE hn"):
            self._rows = [(7,)] if params[0] == "123" else []
        elif s.startswith("SELECT id, drug_name, dose FROM hd_medication_orders"):
            self._rows = [(r["id"], r["drug_name"], r["dose"]) for r in self.db["rows"] if r["is_active"]]
        elif s.startswith("UPDATE hd_medication_orders SET is_active = FALSE"):
            for r in self.db["rows"]:
                if r["id"] == params[1]:
                    r["is_active"], r["stop_reason"] = False, params[0]
        elif s.startswith("UPDATE hd_medication_orders SET dose"):
            for r in self.db["rows"]:
                if r["id"] == params[2]:
                    r["dose"] = params[0] or r["dose"]
        elif s.startswith("INSERT INTO hd_medication_orders"):
            rid = 100 + len(self.db["rows"])
            self.db["rows"].append({"id": rid, "drug_name": params[1], "dose": params[2], "is_active": True, "status": "pending"})
            self._rows = [(rid,)]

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
        self.db["committed"] = True

    def rollback(self):
        pass

    def close(self):
        pass


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.db = {"rows": [{"id": 1, "drug_name": "Amlodipine 5 mg", "dose": "5 mg", "is_active": True},
                            {"id": 2, "drug_name": "Epiao", "dose": "4000 IU", "is_active": True}], "log": [], "committed": False}
        self._orig_db, self._orig_on = lb._db, lb._on
        lb._db = lambda: _Conn(self.db)
        self.switches = set()
        lb._on = lambda key, default="off": (key in self.switches) or (default == "on" and key not in self.switches and False)

    def tearDown(self):
        lb._db, lb._on = self._orig_db, self._orig_on

    # B
    def test_hb_history_off_returns_none_on_returns_sorted(self):
        self.assertIsNone(lb.hb_history("123"))
        self.switches.add("hb_from_hd")
        h = lb.hb_history("HN123", 10)
        self.assertEqual([x["value"] for x in h], [10.2, 9.1])            # old → new
        self.assertEqual(h[-1]["date"], "2026-11-20")
        self.assertTrue(any("p.hn = %s" in q for q in self.db["log"]))

    # C
    def test_med_change_stop_increase_start(self):
        self.assertEqual(lb.med_change("123", "stop", "amlodipine")["skipped"], "off")
        self.switches.add("line_med_change_to_hd")
        r = lb.med_change("123", "stop", "amlodipine", reason="BP ต่ำ", who="แพทย์")
        self.assertEqual(r["ids"], [1])
        self.assertFalse(self.db["rows"][0]["is_active"])
        self.assertIn("BP ต่ำ", self.db["rows"][0]["stop_reason"])
        r = lb.med_change("123", "increase", "Epiao", "4000", "6000", "Hb ต่ำ")
        self.assertEqual(r["ids"], [2])
        self.assertEqual(self.db["rows"][1]["dose"], "6000")
        r = lb.med_change("123", "start", "IV iron", "", "100 mg", "Ferritin ต่ำ")
        self.assertEqual(self.db["rows"][-1]["drug_name"], "IV iron")
        self.assertEqual(self.db["rows"][-1]["status"], "pending")
        self.assertIn("ร่าง", r["done"])
        self.assertIn("ไม่อยู่ใน HD", lb.med_change("999", "stop", "x")["skipped"])
        self.assertTrue(self.db["committed"])

    # E
    def test_portal_link_switch(self):
        self.assertIsNone(lb.portal_link("123"))
        self.switches.add("portal_link_for_patients")
        url = lb.portal_link("HN 123")
        self.assertIn("/hd/my/", url)
        self.assertIn("openExternalBrowser=1", url)

    # A
    def test_lab_sync_kick_off_and_coalesce(self):
        class App:
            def app_context(self):
                raise RuntimeError("should not run when off")
        self.assertEqual(lb.lab_sync_kick(App(), "doc")["skipped"], "off")
        self.switches.add("lab_sync_on_event")
        lb._KICK["pending"] = True
        try:
            self.assertEqual(lb.lab_sync_kick(App(), "doc")["queued"], "coalesced")
        finally:
            lb._KICK["pending"] = False

    def test_register_sets_all_five(self):
        class App:
            config = {}
        lb.register(App)
        for k in ("HD_LAB_SYNC_FN", "HD_HB_HISTORY_FN", "HD_MED_CHANGE_FN", "HD_SETTING_FN", "HD_PORTAL_LINK_FN"):
            self.assertIn(k, App.config)


class ServerHookSitesTest(unittest.TestCase):
    """server.py: แต่ละ hook มีจุดเรียกเดียว อยู่ใน try และอ่านจาก app.config.get (ไม่มี hook = เส้นทางเดิม)"""

    def test_each_hook_called_once_inside_try(self):
        for key in ("HD_LAB_SYNC_FN", "HD_HB_HISTORY_FN", "HD_MED_CHANGE_FN", "HD_PORTAL_LINK_FN"):
            hits = [m.start() for m in re.finditer(rf'app\.config\.get\("{key}"\)', SERVER)]
            self.assertEqual(len(hits), 1, key)
            before = SERVER[max(0, hits[0] - 400):hits[0]]
            self.assertIn("try:", before, key)
        # 3 ธ.ค. 2569 (แพทย์อนุมัติแก้ "ตอบกลับ LINE ล้ม"): จุดที่ 3 = ⚙️ line_reply_fallback_push ใน _reply_fallback_enabled (อยู่ใน try)
        self.assertEqual(len(re.findall(r'app\.config\.get\("HD_SETTING_FN"\)', SERVER)), 3)
        i = SERVER.index('_fn = app.config.get("HD_SETTING_FN")')
        self.assertIn("try:", SERVER[max(0, i - 200):i])

    def test_legacy_switches_default_on(self):
        self.assertIn('_hd_set("legacy_digest_0800", "on")', SERVER)
        self.assertIn('_hd_set_b("legacy_backup_0800", "on")', SERVER)


if __name__ == "__main__":
    unittest.main()
