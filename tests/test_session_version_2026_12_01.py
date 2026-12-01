"""1 ธ.ค. 2569 (ข) — กันแก้ทับกัน: _session_version_conflict / _version_str"""
import unittest
from datetime import datetime

from hd_module import blueprint as bp


class Cur:
    def __init__(self, updated_at, who=None):
        self.updated_at, self.who, self.sql = updated_at, who, []

    def execute(self, q, p=None):
        self.sql.append(" ".join(q.split()))

    def fetchone(self):
        q = self.sql[-1]
        if q.startswith("SELECT updated_at FROM hd_sessions"):
            return (self.updated_at,)
        if "FROM hd_audit_logs a" in q:
            return self.who
        return None


class VersionTests(unittest.TestCase):
    def test_version_str_truncates_to_seconds(self):
        self.assertEqual(bp._version_str(datetime(2026, 12, 1, 13, 5, 9, 123456)), "2026-12-01T13:05:09")
        self.assertEqual(bp._version_str(None), "")

    def test_no_expected_means_no_check(self):
        self.assertIsNone(bp._session_version_conflict(Cur(datetime(2026, 12, 1, 13, 5, 9)), 1, {"pre_weight": 60}))

    def test_match_passes(self):
        self.assertIsNone(bp._session_version_conflict(Cur(datetime(2026, 12, 1, 13, 5, 9, 500)), 1, {"expected_updated_at": "2026-12-01T13:05:09"}))

    def test_mismatch_conflict_with_who(self):
        cur = Cur(datetime(2026, 12, 1, 13, 7, 0), who=(datetime(2026, 12, 1, 6, 6, 0), "พยาบาล ข"))
        r = bp._session_version_conflict(cur, 1, {"expected_updated_at": "2026-12-01T13:05:09"})
        self.assertTrue(r["conflict"])
        self.assertEqual(r["updated_at"], "2026-12-01T13:07:00")
        self.assertEqual(r["by"], "พยาบาล ข")
        self.assertEqual(r["at"], "13:06")

    def test_force_overrides(self):
        cur = Cur(datetime(2026, 12, 1, 13, 7, 0))
        self.assertIsNone(bp._session_version_conflict(cur, 1, {"expected_updated_at": "2026-12-01T13:05:09", "force": True}))


if __name__ == "__main__":
    unittest.main()
