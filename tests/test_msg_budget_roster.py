"""29 พ.ย. 2569 — 📨 งบข้อความผู้ป่วย + 🗓 เวรแพทย์ + รวมเตือนฟอก 18:00 (fake DB)."""
import unittest
from datetime import datetime

from hd_module import msg_budget as mb
from hd_module import physician_roster as pr


class _Cur:
    def __init__(self, db):
        self.db, self._rows = db, []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        s = " ".join(sql.split())
        if s.startswith("CREATE"):
            return
        if s.startswith("SELECT COUNT(*) FROM hd_patient_push_log WHERE recipient_hash"):
            n = sum(1 for r in self.db if r[0] == params[0] and not r[3] and r[1] != "urgent")
            self._rows = [(n,)]
        elif s.startswith("INSERT INTO hd_patient_push_log"):
            self.db.append(tuple(params))

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _Conn:
    def __init__(self, db):
        self.db = db
        self.autocommit = True

    def cursor(self):
        return _Cur(self.db)

    def close(self):
        pass


class BudgetTest(unittest.TestCase):
    def setUp(self):
        self.db = []
        self.cf = lambda: _Conn(self.db)
        mb._STATE["table_ok"] = True
        self.staff = {"Ustaff1", "Cgroup1"}

    def d(self, uid, text, **kw):
        return mb.decide(uid, text, conn_factory=self.cf, enabled=True, limit=2, staff=self.staff, **kw)

    def test_staff_and_groups_pass_through(self):
        self.assertEqual(self.d("Ustaff1", "x")[0], "pass")
        self.assertEqual(self.d("Cgroup1", "x")[0], "pass")
        self.assertEqual(self.d("Cother", "x")[0], "pass")
        self.assertEqual(self.db, [])

    def test_patient_budget_then_suppress_urgent_exempt(self):
        self.assertEqual(self.d("Upat", "พรุ่งนี้นัดฟอกเลือด")[0], "send")
        self.assertEqual(self.d("Upat", "ผลเลือดใหม่มาแล้ว")[0], "send")
        v, kind = self.d("Upat", "สรุปหลังฟอก")
        self.assertEqual((v, kind), ("suppress", "summary"))
        self.assertEqual(self.d("Upat", "🚨 ด่วน ยกเลิกนัดพรุ่งนี้")[0], "send")
        self.assertEqual(self.d("Uother", "สรุปหลังฟอก")[0], "send")   # another patient has their own budget
        self.assertTrue(any(r[3] for r in self.db))                     # suppressed row logged
        self.assertTrue(all(len(r[0]) == 40 for r in self.db))         # hash, never the id

    def test_checkin_and_reminder_never_suppressed(self):
        """1 ธ.ค. 2569: เช็กอิน/เตือนฟอก = ข้อความนัดหมาย ต้องถึงผู้ป่วยแม้งบเต็ม (ข้อความอื่นยังถูกกัน)"""
        self.assertEqual(self.d("Upat", "ผลเลือดใหม่มาแล้ว")[0], "send")
        self.assertEqual(self.d("Upat", "สรุปหลังฟอก")[0], "send")
        self.assertEqual(self.d("Upat", "💡 tip วันนี้")[0], "suppress")
        self.assertEqual(self.d("Upat", "🌅 สวัสดีตอนเช้า — วันนี้มีนัดฟอกเลือด ช่วยตอบ 3 ข้อ https://x/hd/checkin/abc"), ("send", "checkin"))
        self.assertEqual(self.d("Upat", "พรุ่งนี้นัดฟอกเลือด เตียง 3"), ("send", "reminder"))
        self.assertEqual(self.d("Upat", "สรุปเดือน")[0], "suppress")

    def test_disabled_is_pass_through(self):
        self.assertEqual(mb.decide("Upat", "x", conn_factory=self.cf, enabled=False)[0], "pass")

    def test_db_unavailable_passes(self):
        self.assertEqual(mb.decide("Upat", "x", conn_factory=lambda: None, enabled=True, staff=set())[0], "pass")

    def test_wrapper_idempotent_and_calls_orig(self):
        calls = []
        orig = lambda uid, txt: calls.append((uid, txt)) or True  # noqa: E731

        class App:
            config = {"LINE_PUSH_FN": orig}
        mb.ensure_wrapped(App)
        w = App.config["LINE_PUSH_FN"]
        self.assertTrue(getattr(w, "__hd_budget_wrapper__", False))
        mb.ensure_wrapped(App)
        self.assertIs(App.config["LINE_PUSH_FN"], w)              # not double-wrapped
        # disabled switch → straight through
        mb.is_enabled = lambda: False
        try:
            self.assertTrue(w("Upat", "hello"))
        finally:
            del mb.is_enabled
        self.assertEqual(calls, [("Upat", "hello")])


class RosterTest(unittest.TestCase):
    def test_parse_and_on_duty(self):
        txt = "mon=Ua, tue=Ub, พฤ=Uc, default=Ud, 2026-12-05=Ue, garbage"
        r = pr.parse(txt)
        self.assertEqual(r["days"][0], "Ua")
        self.assertEqual(r["days"][3], "Uc")
        self.assertEqual(r["default"], "Ud")
        self.assertEqual(r["errors"], ["garbage"])
        self.assertEqual(pr.on_duty(txt, datetime(2026, 11, 30)), "Ua")   # Monday
        self.assertEqual(pr.on_duty(txt, datetime(2026, 12, 2)), "Ud")    # Wednesday → default
        self.assertEqual(pr.on_duty(txt, datetime(2026, 12, 5)), "Ue")    # date override (Saturday)
        self.assertIsNone(pr.on_duty("mon=Ua", datetime(2026, 12, 2)))
        self.assertEqual(len(pr.describe(txt, datetime(2026, 11, 30))["week"]), 7)


class PreHdSingleMessageTest(unittest.TestCase):
    def test_append_fn_adds_tomorrow_checkin_link(self):
        from datetime import date
        from hd_module import patient_engage as pe
        from hd_module import pre_hd_reminder as phr
        sent = []
        pts = [{"hn": "123", "name": "ทดสอบ", "shift": "morning", "bed_number": 3, "dry_weight": 60}]
        phr.get_tomorrow_patients = lambda db_url: (pts, date(2026, 12, 1))

        # 3 ธ.ค. 2569: ทะเบียนปลอมเดิมมีช่อง hn/line_user_id ซึ่งทะเบียนจริงไม่มี → บั๊ก "ส่งได้ 0/59" หลุดเทสต์
        # ตอนนี้ LINE id มาจากตัวหาเดียวกับเช็คอิน 06:30 (line_id_fn)
        phr.send_pre_hd_reminders(lambda uid, msg: sent.append((uid, msg)), "db", None, append_fn=pe.prehd_append_text,
                                  line_id_fn=lambda hn: "Upat" if hn == "123" else "")
        self.assertEqual(len(sent), 1)
        self.assertIn("/hd/checkin/123.20261201.", sent[0][1])
        self.assertIn("ตอบ 3 ข้อ", sent[0][1])
        # token is for tomorrow → valid on that day
        tok = sent[0][1].split("/hd/checkin/")[1].split("?")[0]
        self.assertTrue(tok.startswith("123.20261201."))


if __name__ == "__main__":
    unittest.main()
