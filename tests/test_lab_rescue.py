"""28 พ.ย. 2569 — อ่านซ้ำใบแล็บที่ไม่มีค่า + ซ่อมใบที่ถูกปิดเป็นชุดผิด"""
import json
import unittest
from hd_module import lab_sync


class FakeStorage:
    def __init__(self, files):
        self.files = dict(files)
        self.puts = []

    def get(self, path):
        return self.files.get(path)

    def put(self, path, data, content_type=None, create_only=False):
        if create_only and path in self.files:
            raise RuntimeError("exists")
        self.files[path] = data
        self.puts.append(path)
        return path


class FakeIndex:
    def __init__(self, docs):
        self._docs = docs

    def _ensure_fresh(self):
        pass


class FakeCur:
    def __init__(self):
        self.sql = []
        self.rows = {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, q, p=None):
        self.sql.append((" ".join(q.split()), p))
        if q.strip().startswith("INSERT INTO hd_lab_rescue"):
            import re
            m = re.search(r"VALUES \(%s,%s,'(\w+)'", q)
            self.rows[p[0]] = m.group(1) if m else p[2]

    def fetchall(self):
        last = self.sql[-1][0]
        if last.startswith("SELECT doc_id, status, tries FROM hd_lab_rescue"):
            return [(k, v, 0) for k, v in self.rows.items()]
        return []

    def fetchone(self):
        return None


class FakeConn:
    def __init__(self):
        self.cur = FakeCur()
        self.commits = 0

    def cursor(self):
        return self.cur

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass


DOCS = [
    {"document_id": "aaaa1111bbbb", "category": "lab", "patient_hn_folder": "67398_นาย", "gcs_object_path": "p/67398_นาย/a.jpg", "submitted_at": "2026-11-27T10:00"},
    {"document_id": "cccc2222dddd", "category": "lab", "patient_hn_folder": "67399_นาง", "gcs_object_path": "p/67399_นาง/c.jpg", "submitted_at": "2026-11-27T09:00"},
    {"document_id": "eeee3333ffff", "category": "lab", "patient_hn_folder": "", "gcs_object_path": "review/e.jpg", "submitted_at": "2026-11-27T08:00"},
]


class UnreadDocs(unittest.TestCase):
    def test_lists_only_hn_docs_without_json(self):
        st = FakeStorage({"_lab_results/cccc2222dddd.json": b"{}", "p/67398_นาย/a.jpg": b"img"})
        out = lab_sync.unread_lab_docs(FakeIndex(DOCS), st)
        self.assertEqual([hn for _, hn in out], ["67398"])


class Rescue(unittest.TestCase):
    def test_off_switch_marks_waiting(self):
        st = FakeStorage({"p/67398_นาย/a.jpg": b"img"})
        conn = FakeConn()
        r = lab_sync.rescue_unread(conn, st, FakeIndex(DOCS[:1]), enabled=False)
        self.assertEqual(r["waiting"], 1)
        self.assertEqual(conn.cur.rows["aaaa1111bbbb"], "off")
        self.assertEqual(st.puts, [])

    def test_reads_and_writes_json(self):
        st = FakeStorage({"p/67398_นาย/a.jpg": b"img"})
        conn = FakeConn()
        res = {"values": {"hb": {"value": 9.1, "unit": "g/dL"}, "k": {"value": 5.2, "unit": "mmol/L"}}, "header": {}, "problems": []}
        orig = lab_sync.sync_labs
        lab_sync.sync_labs = lambda *a, **k: {"inserted": 1}
        try:
            r = lab_sync.rescue_unread(conn, st, FakeIndex(DOCS[:1]), enabled=True, read_fn=lambda img: res)
        finally:
            lab_sync.sync_labs = orig
        self.assertEqual(r["read"], 1, r)
        self.assertIn("_lab_results/aaaa1111bbbb.json", st.files)
        rep = json.loads(st.files["_lab_results/aaaa1111bbbb.json"])
        self.assertTrue(rep.get("results"))
        self.assertEqual(conn.cur.rows["aaaa1111bbbb"], "read_ok")

    def test_ai_fail_then_no_values_after_retries(self):
        st = FakeStorage({"p/67398_นาย/a.jpg": b"img"})
        conn = FakeConn()
        r = lab_sync.rescue_unread(conn, st, FakeIndex(DOCS[:1]), enabled=True, read_fn=lambda img: None)
        self.assertEqual(r["ai_fail"], 1)
        self.assertEqual(st.puts, [])


if __name__ == "__main__":
    unittest.main()
