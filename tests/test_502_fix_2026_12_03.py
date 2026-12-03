"""3 ธ.ค. 2569 — 502 ตอน 08:17 / 12:52: ทางอ่านห้าม DDL · ตารางสร้างตอนบูต · single-flight · lock_timeout"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hd_module import attendance as att  # noqa: E402
from hd_module import order_ack as oa  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Cur:
    def __init__(self, exists):
        self.exists, self.sql, self._last = exists, [], None

    def execute(self, sql, params=None):
        self.sql.append(" ".join(sql.split()))
        self._last = sql

    def fetchone(self):
        return (self.exists,)

    def fetchall(self):
        return []


def _ddl(cur):
    return [s for s in cur.sql if s.upper().startswith(("CREATE", "ALTER"))]


def test_day_map_never_runs_ddl_when_table_missing():
    att._READY["ok"] = False
    c = Cur(False)
    assert att.day_map(c, "2026-12-03") == {}
    assert _ddl(c) == [] and att._READY["ok"] is False


def test_day_map_reads_when_table_exists():
    att._READY["ok"] = False
    c = Cur(True)
    att.day_map(c, "2026-12-03")
    assert _ddl(c) == [] and any("FROM hd_attendance_reports" in s for s in c.sql) and att._READY["ok"]
    att._READY["ok"] = False


def test_ensure_creates_only_when_missing_and_never_marks_ready_blindly():
    att._READY["ok"] = False
    c = Cur(False)
    att.ensure(c)
    assert len(_ddl(c)) == 1 and att._READY["ok"] is False     # เดิมตั้ง True ทั้งที่ธุรกรรมอาจถูกยกเลิก
    c2 = Cur(True)
    att.ensure(c2)
    assert _ddl(c2) == [] and att._READY["ok"] is True
    att._READY["ok"] = False


def test_order_ack_ensure_same_rule():
    oa._READY["ok"] = False
    c = Cur(True)
    oa.ensure(c)
    assert _ddl(c) == [] and oa._READY["ok"] is True
    oa._READY["ok"] = False
    c = Cur(False)
    oa.ensure(c)
    assert len(_ddl(c)) == 1 and oa._READY["ok"] is False


def test_boot_creates_phase2_tables():
    src = open(os.path.join(ROOT, "hd_module", "__init__.py"), encoding="utf-8").read()
    assert "fixes.extend([_att_sql, _oa_sql, _ls_sql])" in src


def test_link_sent_read_has_no_ddl():
    from hd_module import pre_hd_reminder as phr
    c = Cur(False)
    assert phr.link_sent_hns(c, "2026-12-03") == set()
    assert _ddl(c) == []


def test_single_flight_in_beds_endpoint():
    src = open(os.path.join(ROOT, "hd_module", "blueprint.py"), encoding="utf-8").read()
    i = src.index("def bed_dashboard():")
    body = src[i:i + 3000]
    assert "_BEDS_INFLIGHT" in body and "ev.wait(_BEDS_FOLLOW_WAIT_S)" in body and "finally:" in body


def test_dockerfile_lock_timeout():
    df = open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8").read()
    assert 'ENV PGOPTIONS="-c statement_timeout=30000 -c lock_timeout=8000"' in df
