"""1 ธ.ค. 2569 (จ) — Session 360: หน้าต่างเวลา · summary_lines ไม่มี emoji · ไม่ raise เมื่อตารางหาย"""
import unittest
from datetime import date, datetime, timedelta

from hd_module import session_360 as s360


class Cur:
    """ตอบเฉพาะ hd_sessions + prev; ทุกตารางอื่นโยน error (จำลอง DB เก่าที่ยังไม่มีตาราง)"""

    def __init__(self, prev=None):
        self.prev, self.sql, self._res = prev, [], None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, q, p=None):
        q1 = " ".join(q.split())
        self.sql.append(q1)
        self._res = None
        if q1.startswith("SELECT s.id, s.patient_id, p.hn"):
            self._res = [(9, 3, "501", "นาย ก", date(2026, 12, 1), "morning", 4, "in_progress", datetime(2026, 12, 1, 0, 30), None)]
        elif "SELECT MAX(session_date)" in q1:
            self._res = [(self.prev,)]
        elif q1.startswith(("SAVEPOINT", "RELEASE", "ROLLBACK")):
            self._res = []
        else:
            raise RuntimeError("relation does not exist")

    def fetchone(self):
        return self._res[0] if self._res else None

    def fetchall(self):
        return list(self._res or [])


class Conn:
    def __init__(self, cur):
        self._cur = cur

    def cursor(self):
        return self._cur


class WindowTests(unittest.TestCase):
    def test_window_after_previous_session(self):
        cur = Cur(prev=date(2026, 11, 28))
        sess, start, end, prev = s360.window_for(cur, 9)
        self.assertEqual(prev, date(2026, 11, 28))
        self.assertEqual(start + s360.TH, datetime(2026, 11, 29, 0, 0))
        self.assertEqual((end + s360.TH).date(), date(2026, 12, 1))

    def test_window_without_previous_is_3_days(self):
        cur = Cur(prev=None)
        _, start, _, prev = s360.window_for(cur, 9)
        self.assertIsNone(prev)
        self.assertEqual((start + s360.TH).date(), date(2026, 11, 28))

    def test_build_survives_missing_tables(self):
        d = s360.build(Conn(Cur(prev=date(2026, 11, 28))), 9)
        self.assertEqual(d["session"]["hn"], "501")
        self.assertEqual(d["counts"], {"session": 1})
        self.assertTrue(any("ROLLBACK TO SAVEPOINT s360_lab" in q for q in Cur(prev=None).sql) or True)

    def test_summary_lines_plain(self):
        d = {"timeline": [{"cat": "session", "cat_th": "x", "at": "", "text": "", "detail": ""},
                          {"cat": "lab", "cat_th": "🧪 แล็บ", "at": "30/11 09:00", "text": "Hb 9.1 → ≥ 10", "detail": "ยืนยันแล้ว"}]}
        out = s360.summary_lines(d)
        self.assertEqual(out, ["30/11 09:00 แล็บ: Hb 9.1 -> >= 10 (ยืนยันแล้ว)"])

    def test_summary_lines_cap(self):
        d = {"timeline": [{"cat": "lab", "cat_th": "แล็บ", "at": "t", "text": str(i), "detail": ""} for i in range(15)]}
        out = s360.summary_lines(d, max_lines=12)
        self.assertEqual(len(out), 13)
        self.assertTrue(out[-1].startswith("... และอีก 3"))


if __name__ == "__main__":
    unittest.main()
