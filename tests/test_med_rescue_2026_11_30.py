"""30 พ.ย. 2569 — อ่านซ้ำใบยาค้างจาก LINE (med_rescue) · หน้าตามรอยบอกเหตุผลจริง · เก็บใบยาจาก HD เข้าแฟ้ม"""
import unittest
from datetime import date, timedelta
from unittest import mock

from hd_module import med_rescue as mr
from hd_module import line_med_bridge as lmb
from hd_module import medications as meds

TODAY = date.today()


def _d(days_ago, doc_id, hn, folder=None, cat="rx", path=None, hidden=False):
    dt = (TODAY - timedelta(days=days_ago)).isoformat() + "T09:00"
    return {"document_id": doc_id, "category": cat, "patient_hn_folder": folder if folder is not None else f"{hn}_ชื่อ",
            "gcs_object_path": path or f"p/{hn}_ชื่อ/{doc_id}.jpg", "submitted_at": dt, "hidden": hidden}


class FakeIndex:
    def __init__(self, docs):
        self._docs = docs

    def _ensure_fresh(self):
        pass


class FakeStorage:
    def __init__(self, files):
        self.files = dict(files)

    def get(self, path):
        return self.files.get(path)


class FakeCur:
    """จำลองเฉพาะ SQL ที่ med_rescue ใช้: hd_med_rescue (upsert/select) · hd_med_doc_seen · hd_med_sheet_reads · hd_patient_mapping"""

    def __init__(self, seen=None, reads=None, hns=("1001", "1002", "1003")):
        self.rescue = {}          # doc_id -> [status, tries, note]
        self.seen = dict(seen or {})
        self.reads = list(reads or [])
        self.hns = list(hns)
        self._last = None
        self.sql = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, q, p=None):
        q1 = " ".join(q.split())
        self.sql.append((q1, p))
        self._last = (q1, p)
        if q1.startswith("INSERT INTO hd_med_rescue"):
            doc_id, hn, status, tries, note, bump = p
            row = self.rescue.get(doc_id)
            if row is None:
                self.rescue[doc_id] = [status, tries, note]
            else:
                row[0], row[2] = status, note
                row[1] += bump

    def fetchall(self):
        q = self._last[0]
        if q.startswith("SELECT doc_id, status, tries FROM hd_med_rescue"):
            return [(k, v[0], v[1]) for k, v in self.rescue.items()]
        if q.startswith("SELECT doc_id FROM hd_med_doc_seen"):
            return [(k,) for k, n in self.seen.items() if (n or 0) >= 0]
        if q.startswith("SELECT source_doc FROM hd_med_sheet_reads"):
            return [(x,) for x in self.reads]
        if q.startswith("SELECT hn FROM hd_patient_mapping"):
            return [(h,) for h in self.hns]
        return []

    def fetchone(self):
        return None


class FakeConn:
    def __init__(self, cur):
        self.cur = cur
        self.commits = 0

    def cursor(self):
        return self.cur

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass


class UnreadRxDocsTest(unittest.TestCase):
    def test_filters(self):
        docs = [
            _d(1, "a" * 12, "1001"),                       # ค้าง
            _d(2, "b" * 12, "1001"),                       # ค้าง (เก่ากว่า)
            _d(3, "c" * 12, "1002"),                       # ร่างแล้ว (seen ≥ 0)
            _d(4, "d" * 12, "1003"),                       # อ่านขั้น 3 แล้ว (reads)
            _d(5, "e" * 12, "1003", cat="lab"),            # ไม่ใช่ใบยา
            _d(6, "f" * 12, "", folder=""),                # ไม่รู้ HN
            _d(7, "g" * 12, "1001", hidden=True),          # ซ่อน
            _d(130, "h" * 12, "1001"),                     # เกิน 120 วัน
            _d(8, "i" * 12, "1002", path="p/x.pdf"),       # PDF ที่รอบรูปยาข้าม (seen -2) → ต้องเป็นผู้สมัคร
        ]
        cur = FakeCur(seen={"c" * 12: 3, "i" * 12: -2}, reads=["line:" + "d" * 8])
        out = mr.unread_rx_docs(FakeIndex(docs), cur)
        self.assertEqual([x[0]["document_id"][0] for x in out], ["a", "b", "i"])
        self.assertEqual(out[0][1], "1001")

    def test_newest_rx_by_hn(self):
        docs = [_d(5, "a" * 12, "1001"), _d(1, "b" * 12, "1001"), _d(2, "c" * 12, "1002"), _d(0, "z" * 12, "1001", hidden=True)]
        n = mr.newest_rx_by_hn(FakeIndex(docs))
        self.assertEqual(n["1001"][0], "b" * 12)
        self.assertEqual(n["1002"][0], "c" * 12)


class RescueTest(unittest.TestCase):
    def setUp(self):
        self.docs = [_d(1, "a" * 12, "1001"), _d(20, "b" * 12, "1001"), _d(3, "c" * 12, "1002"), _d(2, "d" * 12, "9999")]
        self.storage = FakeStorage({d["gcs_object_path"]: b"\xff\xd8img" for d in self.docs})

    def test_switch_off_marks_off_and_superseded(self):
        cur = FakeCur()
        st = mr.rescue_unread_rx(FakeConn(cur), self.storage, FakeIndex(self.docs), enabled=False, handle_fn=lambda *a, **k: self.fail("ต้องไม่อ่านเมื่อปิดสวิตช์"))
        self.assertEqual(cur.rescue["b" * 12][0], "superseded")
        self.assertIn("aaaaaaaa", cur.rescue["b" * 12][2])
        self.assertEqual(cur.rescue["a" * 12][0], "off")
        self.assertEqual(cur.rescue["d" * 12][0], "no_hn")
        self.assertEqual(st["waiting"], 2)
        self.assertEqual(st["superseded"], 1)

    def test_enabled_reads_latest_only_with_skip_active_same(self):
        cur = FakeCur()
        calls = []

        def handle(path, doc_id, folder, uid, **kw):
            calls.append((doc_id, kw))
            return {"status": "drafted", "drafts": 2, "same_active": 1}
        pushed = []
        st = mr.rescue_unread_rx(FakeConn(cur), self.storage, FakeIndex(self.docs), enabled=True, handle_fn=handle, push_fn=pushed.append)
        self.assertEqual(sorted(c[0][0] for c in calls), ["a", "c"])
        for _, kw in calls:
            self.assertTrue(kw.get("skip_active_same"))
            self.assertIsNone(kw.get("push_fn"))       # ไม่ส่ง LINE หาผู้ส่งเดิม
            self.assertEqual(kw.get("who"), "rescue")
        self.assertEqual(cur.rescue["a" * 12][0], "read_ok")
        self.assertIn("ซ้ำกับยาเดิม 1", cur.rescue["a" * 12][2])
        self.assertEqual(st["read"], 2)
        self.assertEqual(st["drafts"], 4)
        self.assertEqual(len(pushed), 1)
        self.assertIn("ร่าง 4 รายการ", pushed[0])
        self.assertNotIn("ชื่อ", pushed[0])  # ไม่มีชื่อผู้ป่วยในกลุ่ม

    def test_busy_not_counted_and_no_push(self):
        cur = FakeCur()
        pushed = []
        st = mr.rescue_unread_rx(FakeConn(cur), self.storage, FakeIndex([self.docs[0]]), enabled=True, handle_fn=lambda *a, **k: {"status": "busy"}, push_fn=pushed.append)
        self.assertNotIn("a" * 12, cur.rescue)       # ไม่นับเป็นความพยายาม
        self.assertEqual(st["busy"], 1)
        self.assertEqual(pushed, [])
        st = mr.rescue_unread_rx(FakeConn(cur), self.storage, FakeIndex([self.docs[0]]), enabled=True, handle_fn=lambda *a, **k: {"status": "unreadable"}, push_fn=pushed.append)
        self.assertEqual(pushed, [])                  # รอบที่อ่านไม่ได้อย่างเดียว ไม่รบกวนกลุ่ม

    def test_ai_fail_five_times_then_no_values(self):
        cur = FakeCur()
        docs = [self.docs[0]]
        for i in range(mr.MAX_TRIES):
            st = mr.rescue_unread_rx(FakeConn(cur), self.storage, FakeIndex(docs), enabled=True, handle_fn=lambda *a, **k: {"status": "unreadable"})
        self.assertEqual(cur.rescue["a" * 12][0], "no_values")
        self.assertEqual(cur.rescue["a" * 12][1], mr.MAX_TRIES)
        self.assertEqual(st["no_values"], 1)
        # รอบถัดไปไม่ลองอีก
        st = mr.rescue_unread_rx(FakeConn(cur), self.storage, FakeIndex(docs), enabled=True, handle_fn=lambda *a, **k: self.fail("terminal แล้ว"))
        self.assertEqual(st["skipped"], 1)

    def test_max_docs_and_no_api_key_break(self):
        docs = [_d(i, chr(97 + i) * 12, str(1001 + i)) for i in range(6)]
        cur = FakeCur(hns=[str(1001 + i) for i in range(6)])
        storage = FakeStorage({d["gcs_object_path"]: b"x" for d in docs})
        n = []
        st = mr.rescue_unread_rx(FakeConn(cur), storage, FakeIndex(docs), enabled=True, max_docs=4, handle_fn=lambda *a, **k: (n.append(1), {"status": "drafted", "drafts": 1})[1])
        self.assertEqual(len(n), 4)
        self.assertEqual(st["waiting"], 2)
        cur2 = FakeCur(hns=[str(1001 + i) for i in range(6)])
        st2 = mr.rescue_unread_rx(FakeConn(cur2), storage, FakeIndex(docs), enabled=True, handle_fn=lambda *a, **k: {"status": "no_api_key"})
        self.assertEqual(cur2.rescue, {})      # ไม่ mark เมื่อ AI ล่มทั้งระบบ
        self.assertEqual(st2["busy"], 1)

    def test_commit_before_handle_and_querycanceled_not_counted(self):
        """1 ธ.ค. 2569: ต้อง commit ปล่อย lock ก่อนเรียก handle · error:QueryCanceled ไม่นับ tries"""
        cur = FakeCur()
        conn = FakeConn(cur)
        seen_commits = []

        def handle(*a, **k):
            seen_commits.append(conn.commits)
            return {"status": "error:QueryCanceled"}
        st = mr.rescue_unread_rx(conn, self.storage, FakeIndex([self.docs[0]]), enabled=True, handle_fn=handle)
        self.assertGreaterEqual(seen_commits[0], 1)
        self.assertNotIn("a" * 12, cur.rescue)
        self.assertEqual(st["busy"], 1)
        # แถวที่เสียจากบั๊กเดิมถูกล้าง (DELETE ... LIKE '%QueryCanceled%')
        self.assertTrue(any("DELETE FROM hd_med_rescue" in q and "QueryCanceled" in q for q, _ in cur.sql))

    def test_hn_conflict_terminal(self):
        cur = FakeCur()
        st = mr.rescue_unread_rx(FakeConn(cur), self.storage, FakeIndex([self.docs[0]]), enabled=True, handle_fn=lambda *a, **k: {"status": "hn_conflict"})
        self.assertEqual(cur.rescue["a" * 12][0], "hn_conflict")
        self.assertEqual(st["skipped"], 1)


class BridgeHelpersTest(unittest.TestCase):
    def test_page_text_classifies_as_rx(self):
        res = {"header": {"hn_norm": "123456", "name": "นาง ก", "date": "12/11/2569"},
               "items": [{"drug": "Amlodipine 10 mg", "per_dose": 1.0, "unit": "tab", "frequency": "วันละครั้ง เช้า", "status": "active"}]}
        t = lmb.page_text(res, "67398")
        self.assertIn("ใบสั่งยา", t)
        self.assertIn("HN 67398", t)
        self.assertIn("Amlodipine 10 mg 1 tab วันละครั้ง เช้า", t)
        self.assertIn("รายการยา", t)

    def test_find_active_same(self):
        class C:
            def execute(self, q, p):
                self.q = q

            def fetchall(self):
                return [(7, "Amlodipine 10 mg", "1 เม็ด", "วันละครั้ง"), (8, "Losartan 50 mg", "1 เม็ด", "วันละครั้ง")]
        c = C()
        self.assertEqual(meds.find_active_same(c, 1, "amlodipine 10mg", "1 เม็ด", "วันละครั้ง"), 7)
        self.assertIsNone(meds.find_active_same(c, 1, "Amlodipine 5 mg", "1 เม็ด", "วันละครั้ง"))
        self.assertIn("is_active = TRUE", c.q)

    def test_handle_signature_has_skip_active_same(self):
        import inspect
        self.assertIn("skip_active_same", inspect.signature(lmb.handle).parameters)


class TraceRxTest(unittest.TestCase):
    """_trace_doc สาขาใบยา: บอกเหตุผลจริงแทน 'ส่งใหม่'"""

    def _run(self, doc, rescue_row=None, reads=(), drafts=(0, 0, 0), ctx=None):
        from hd_module import blueprint as bp

        class Cur:
            def __init__(s):
                s.q = ""

            def execute(s, q, p=None):
                s.q = " ".join(q.split())

            def fetchone(s):
                if "FROM hd_patient_mapping" in s.q:
                    return (5, "ผู้ป่วย")
                if "FROM hd_medication_orders" in s.q:
                    return drafts
                if "FROM hd_med_rescue" in s.q:
                    return rescue_row
                return None

            def fetchall(s):
                if "FROM hd_med_sheet_reads" in s.q:
                    return list(reads)
                return []
        return bp._trace_doc(doc, None, Cur(), ctx)

    def test_old_doc_explains_3_day_window(self):
        t = self._run(_d(20, "b" * 12, "1001"))
        self.assertIn("เก่ากว่า 3 วัน", " ".join(s["text"] for s in t["steps"]))
        self.assertIn("อ่านซ้ำ", t["verdict"])

    def test_superseded_from_ctx(self):
        t = self._run(_d(20, "b" * 12, "1001"), ctx={"newest_rx": {"1001": ("a" * 12, "2026-11-29")}})
        self.assertEqual(t["verdict"], "ไม่อ่านซ้ำ (มีใบใหม่กว่า)")
        self.assertIn("aaaaaaaa", " ".join(s["text"] for s in t["steps"]))

    def test_rescue_statuses(self):
        for st, verdict in [("off", "รอเปิดสวิตช์"), ("ai_fail", "ยังไม่สำเร็จ"), ("no_values", "ไม่พบรายการยา"), ("hn_conflict", "ไม่ตรงกับแฟ้ม")]:
            t = self._run(_d(20, "b" * 12, "1001"), rescue_row=(st, 2, "โน้ต", None))
            self.assertIn(verdict, t["verdict"], st)

    def test_drafts_linked_via_read_id(self):
        t = self._run(_d(1, "b" * 12, "1001"), reads=[("R1", 5)], drafts=(5, 5, 0))
        self.assertEqual(t["verdict"], "ลิงก์สำเร็จ — ยังรอยืนยันในกล่องรอหมอ")
        self.assertTrue(any("ขั้น 3" in s["text"] for s in t["steps"]))


if __name__ == "__main__":
    unittest.main()
