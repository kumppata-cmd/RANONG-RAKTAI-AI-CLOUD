"""10 ธ.ค. 2569 — คำติชมพยาบาล ข้อ 1–5 (แพทย์อนุมัติ): ทุกข้อเป็นสวิตช์ค่าเริ่ม off · ปิด = เหมือนเดิม"""
import os
import re
from datetime import datetime, timedelta, timezone

from hd_module import beds_batch as bb
from hd_module import nurse_helpers as nh
from hd_module import ui_hub as uh

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NEW = ("beds_batch", "auth_refresh_on_load", "ws_helpers", "prehd_start_time")


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


def _tpl(name):
    return _read("hd_module", "templates", name)


# ───────────────────────── สวิตช์ ─────────────────────────
def test_new_switches_default_off_and_saveable():
    assert set(NEW) <= set(uh.FLAGS)
    assert all(uh.OFF[k] is False for k in NEW)
    bp = _read("hd_module", "blueprint.py")
    line = next(x for x in bp.splitlines() if '"beds_batch", "auth_refresh_on_load", "ws_helpers", "prehd_start_time",' in x)
    assert line.startswith("        ")           # อยู่ในรายการ allowed_keys
    st = _tpl("hd_settings.html")
    for k in NEW:
        assert st.count(f'id="setting_{k}"') == 1 and st.count(f"saveSetting('{k}')") == 1
        sel = st[st.index(f'id="setting_{k}"'):]
        assert sel[:sel.index("</select>")].index('value="off"') < sel[:sel.index("</select>")].index('value="on"')
        assert st.count(f"'{k}'") >= 2           # การ์ด + อยู่ในหมวดพับได้


# ───────────────────────── ข้อ 1: รวมรอบ ─────────────────────────
class FakeCur:
    """จำลองฐานข้อมูล: ตาราง t_a (แถวต่อ session) · t_p (แถวต่อ patient) — นับจำนวนรอบ"""

    def __init__(self, fail_batch=False):
        self.a = {1: [("a1", 10), ("a1b", 11)], 2: [], 3: [("a3", 30)]}
        self.p = {101: [("p101",)], 102: [("p102",)], 103: []}
        self.calls = []
        self.rows = []
        self.fail_batch = fail_batch
        self.rowcount = -1

    def execute(self, sql, params=None):
        self.calls.append(sql)
        if sql.startswith("SELECT _b.o"):
            if self.fail_batch:
                raise RuntimeError("boom")
            sids, pids = params[0], params[1]
            out = []
            for o, (s, p) in enumerate(zip(sids, pids), start=1):
                src = self.a.get(s, []) if "FROM t_a" in sql else self.p.get(p, [])
                if "LIKE '%%x%%'" in sql and "FROM t_a" in sql:
                    src = [r for r in src if "1" in r[0]]
                for rn, r in enumerate(src, start=1):
                    out.append((o, rn) + tuple(r))
            self.rows = out
        elif "FROM t_a" in sql:
            self.rows = list(self.a.get(params[0], []))
        elif "FROM t_p" in sql:
            self.rows = list(self.p.get(params[0], []))
        else:
            self.rows = [("other",)]

    def fetchall(self):
        r, self.rows = self.rows, []
        return r

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    def close(self):
        self.closed = True


PAIRS = [(1, 101), (2, 102), (3, 103)]
QA = "SELECT name, v FROM t_a WHERE session_id = %s ORDER BY v"
QP = "SELECT name FROM t_p WHERE patient_id = %s"


def test_batch_answers_equal_plain_and_use_one_round_per_question():
    plain, fc = FakeCur(), FakeCur()
    cur = bb.BatchCursor(fc, PAIRS)
    for sid, pid in PAIRS:
        for q, v in ((QA, sid), (QP, pid)):
            plain.execute(q, (v,))
            want = plain.fetchall()
            cur.execute(q, (v,))
            assert cur.fetchall() == want
            cur.execute(q, (v,))                       # fetchone ก็ต้องเท่ากัน
            assert cur.fetchone() == (want[0] if want else None)
    assert len(fc.calls) == 2 and cur.real == 2 and cur.served == 12      # 12 คำถาม → ฐานข้อมูล 2 รอบ


def test_batch_only_serves_exact_same_question():
    fc = FakeCur()
    cur = bb.BatchCursor(fc, PAIRS)
    cur.execute(QA, (1,))
    cur.fetchall()
    n = len(fc.calls)
    cur.execute(QA, (999,))                            # รหัสที่ไม่ใช่เตียงในรอบ → ไปฐานข้อมูลจริง
    assert len(fc.calls) == n + 1 and fc.calls[-1] == QA
    cur.execute("SELECT name, v FROM t_a WHERE session_id = %s", (1,))    # sql ต่างกัน = คนละคำถาม → รวมรอบของตัวเอง
    assert cur.fetchall() == [("a1", 10), ("a1b", 11)]
    cur.execute("SELECT 1", None)                      # ไม่มีพารามิเตอร์ → ส่งต่อ
    assert cur.fetchone() == ("other",)
    cur.execute("UPDATE t_a SET v = 1 WHERE session_id = %s", (1,))       # ไม่ใช่ SELECT → ไม่รวมรอบเด็ดขาด
    assert fc.calls[-1].startswith("UPDATE")
    cur.execute(QA, (True,))                           # bool ไม่ใช่รหัส
    assert fc.calls[-1] == QA
    cur.execute("SELECT name FROM t_a WHERE hn = %s", ("1",))             # ข้อความ → ส่งต่อ
    assert fc.calls[-1].endswith("hn = %s")


def test_batch_failure_falls_back_to_per_bed_queries():
    fc = FakeCur(fail_batch=True)
    cur = bb.BatchCursor(fc, PAIRS)
    got = []
    for sid, _ in PAIRS:
        cur.execute(QA, (sid,))
        got.append(cur.fetchall())
    assert got == [[("a1", 10), ("a1b", 11)], [], [("a3", 30)]]
    assert sum(1 for c in fc.calls if c.startswith("SELECT _b.o")) == 1   # ลองรวมรอบครั้งเดียวแล้วเลิก
    assert cur.served == 0


def test_build_keeps_literal_percent_and_constants():
    q = "SELECT a FROM t WHERE s = %s AND n LIKE '%%x%%' AND p = %s LIMIT %s"
    assert bb._build(q, ["s", "p", None]) == "SELECT a FROM t WHERE s = _b.s AND n LIKE '%%x%%' AND p = _b.p LIMIT %s"
    assert bb._build("SELECT a FROM t WHERE s = %(sid)s", ["s"]) is None
    assert bb._build(q, ["s"]) is None
    fc = FakeCur()
    cur = bb.BatchCursor(fc, PAIRS)
    cur.execute("SELECT name, v FROM t_a WHERE session_id = %s AND name LIKE '%%x%%'", (3,))
    assert cur.fetchall() == []
    cur.execute("SELECT name, v FROM t_a WHERE session_id = %s AND name LIKE '%%x%%'", (1,))
    assert cur.fetchall() == [("a1", 10), ("a1b", 11)] and len(fc.calls) == 1


def test_wrap_needs_autocommit_and_two_beds():
    class Conn:
        autocommit = False
    fc = FakeCur()
    assert bb.wrap(fc, Conn(), [(1, 1), (2, 2)]) is fc
    Conn.autocommit = True
    assert bb.wrap(fc, Conn(), [(1, 1)]) is fc
    assert bb.wrap(fc, Conn(), []) is fc


def test_diff_paths_has_no_values():
    a = {"beds": [{"patient_name": "ก", "uf": 1}, {"x": [1, 2]}]}
    b = {"beds": [{"patient_name": "ข", "uf": 1}, {"x": [1, 3], "y": 0}]}
    d = bb.diff_paths(a, b)
    assert d == [".beds[0].patient_name", ".beds[1].x[1]", ".beds[1].y (มีฝั่งเดียว)"]
    assert bb.diff_paths(a, a) == []


def test_dashboard_impl_wraps_only_when_switched_on():
    bp = _read("hd_module", "blueprint.py")
    i = bp.index("def _bed_dashboard_impl(_batch=None, _stats=None):")
    body = bp[i:bp.index("@hd_bp.route(\"/sessions/<int:session_id>/nurse-helpers\"")]
    assert body.count("_bb.wrap(cur, conn, session_ids)") == 1
    k = body.index("_bb.wrap(cur, conn, session_ids)")
    assert "if _batch:" in body[k - 120:k] and "_batch = bool(_ui_flags().get(_bb.SWITCH))" in body[k - 300:k]
    assert body.index('_pt.mark("pending_tray")') < k < body.index("# Fetch latest vitals for active sessions")
    assert '@require_role("physician", "admin")\ndef bed_dashboard_selfcheck' in bp


# ───────────────────────── ข้อ 2: ต่ออายุล็อกอิน ─────────────────────────
def test_token_refresh_on_load_is_switched_and_uses_existing_endpoint():
    base = _tpl("hd_base.html")
    g = "{% if ui is defined and ui and ui.auth_refresh_on_load %}"
    assert base.count(g) == 1
    blk = base[base.index(g):]
    blk = blk[:blk.index("{% endif %}")]
    assert "_hdRefreshIfOld" in blk and "_hdRefreshIfOld" not in base.replace(blk, "")
    assert "/hd/api/v1/auth/refresh" in blk and "30*60" in blk and "p.role === 'display'" in blk
    assert "getHdToken() === token" in blk             # ไม่เขียนทับบัตรผ่านที่เพิ่งล็อกอินใหม่
    assert base.count("}, 2*60*60*1000); /* every 2 hours */") == 1        # ของเดิมอยู่ครบ


# ───────────────────────── ข้อ 3–4: ตัวช่วยพยาบาล ─────────────────────────
class RowsCur:
    def __init__(self, rows, has=True):
        self._rows, self._has, self.sql = rows, has, []
        self._out = []

    def execute(self, sql, params=None):
        self.sql.append(sql)
        self._out = [(self._has,)] if "to_regclass" in sql else list(self._rows)

    def fetchone(self):
        return self._out[0] if self._out else None

    def fetchall(self):
        return list(self._out)


def test_dw_news_rules():
    now = datetime(2026, 12, 10, 3, 0, tzinfo=timezone.utc)
    rows = [   # เรียง id ใหม่ → เก่า
        ("A", 60, 59.5, "confirmed", now - timedelta(days=2)),
        ("A", 60.5, 60, "pending", None),                      # รอยืนยันชนะ แม้เก่ากว่า
        ("B", 50, 50.5, "confirmed", now - timedelta(days=8)),  # เกิน 7 วัน
        ("C", 70, 70, "confirmed", now - timedelta(days=1)),    # ค่าไม่เปลี่ยน
        ("D", None, 55, "confirmed", (now - timedelta(hours=5)).replace(tzinfo=None)),
        ("E", 48, 47.5, "confirmed", None),
    ]
    out = nh.dw_news(RowsCur(rows), ["A", "B", "C", "D", "E"], now=now)
    assert out == {"A": {"status": "pending", "from": 60.5, "to": 60.0, "days": None},
                   "D": {"status": "confirmed", "from": None, "to": 55.0, "days": 0}}
    assert nh.dw_news(RowsCur(rows, has=False), ["A"], now=now) == {}      # ตารางยังไม่มี = ไม่มีป้าย (ไม่สร้างตาราง)
    assert nh.dw_news(RowsCur(rows), [], now=now) == {}
    c = RowsCur([(5,)], has=False)
    assert nh.ws_saved(c, [5]) == set() and not any("CREATE" in s.upper() for s in c.sql)
    assert nh.ws_saved(RowsCur([(5,)]), [5, 6]) == {5}


def test_attach_adds_fields_only_to_beds_with_session():
    now = datetime.now(timezone.utc)

    class C(RowsCur):
        def execute(self, sql, params=None):
            self.sql.append(sql)
            if "to_regclass" in sql:
                self._out = [(True,)]
            elif "hd_worksheet_data" in sql:
                self._out = [(7,)]
            else:
                self._out = [("H2", 60, 61, "confirmed", now)]
    beds = [{"bed_number": 1, "status": "available"}, {"bed_number": 2, "session_id": 7, "patient_hn": "H1"},
            {"bed_number": 3, "session_id": 8, "patient_hn": "H2"}]
    nh.attach(C([]), beds)
    assert beds[0] == {"bed_number": 1, "status": "available"}
    assert beds[1].get("ws_saved") is True and "dw_new" not in beds[1]
    assert "ws_saved" not in beds[2] and beds[2]["dw_new"]["to"] == 61.0


def test_helpers_markup_is_switched_or_data_driven():
    bp = _read("hd_module", "blueprint.py")
    assert bp.count('if _ui_flags().get("ws_helpers"):') == 1 and bp.count('if not _ui_flags().get("ws_helpers"):') == 1
    dash = _tpl("hd_dashboard.html")
    # ปุ่มเดิมอยู่ครบทุกตัวอักษร · ของใหม่ทำงานเฉพาะเมื่อ payload มีช่อง ws_saved / dw_new (มีเมื่อเปิดสวิตช์เท่านั้น)
    assert dash.count('''wsBtn = `<a class="quick-vital-btn" style="text-decoration:none;background:#0d6efd22;color:#0d6efd;font-size:.62rem;" href="/hd/worksheet/${b.session_id}" onclick="event.stopPropagation()">📋 Work Sheet</a>`;''') == 1
    assert "if(b.session_id && b.ws_saved){" in dash and "if(b.session_id && b.dw_new && b.dw_new.to != null){" in dash
    assert "let dwNewBadge = '';" in dash and "${hnLine}${dwNewBadge}" in dash
    ws = _tpl("hd_worksheet.html")
    g = "{% if ui is defined and ui and ui.ws_helpers %}"
    assert ws.count(g) == 2
    j = ws.index(g, ws.index("loadSession();\n"))
    blk = ws[j:ws.index("{% endif %}", j)]
    assert "{% else %}\n  loadWorksheetData();\n" in blk                   # ปิด = เรียกแบบเดิม
    assert "if(!sb || !db || sb.value || db.value) return;" in blk          # เติมเฉพาะเมื่อช่องว่าง
    assert "worksheet-data',{" not in blk and "saveWorksheet" not in blk    # ไม่บันทึกเอง
    ses = _tpl("hd_session.html")
    assert ses.count(g) == 1 and 'id="nhDwBadge"' in ses[ses.index(g):ses.index(g) + 250]
    assert "if(!sid || !document.getElementById('nhDwBadge')) return;" in ses


# ───────────────────────── ข้อ 5: เวลาเริ่มฟอกจริง ─────────────────────────
def test_start_time_field_is_switched_and_blank_means_unchanged():
    ses = _tpl("hd_session.html")
    g = "{% if ui is defined and ui and ui.prehd_start_time %}"
    assert ses.count(g) == 1
    blk = ses[ses.index(g):]
    blk = blk[:blk.index("{% endif %}")]
    assert 'id="startTimeActual"' in blk and ses.count('id="startTimeActual"') == 1
    assert re.search(r'<input type="time" class="form-control" id="startTimeActual" style="[^"]*">', blk)   # ไม่มีค่าเริ่มต้น
    fn = ses[ses.index("function startTimeActualApply(sid){"):ses.index("function nurseHelpersLoad(sid){")]
    assert "if(!el || !el.value || !sid) return;" in fn                    # ไม่มีช่อง (สวิตช์ปิด) หรือเว้นว่าง = ไม่ทำอะไร
    assert "'/pre-hd',{method:'PUT', body:JSON.stringify({started_time: v, reason: 'late_start'})}" in fn
    # คำขอเริ่มรอบ (POST /sessions) ไม่ถูกแตะ: ไม่ส่งเวลาไปกับการเริ่มรอบ
    start = ses[ses.index("function startSession(){"):ses.index("/* ═══ จองรอบฟอก")]
    body = start[start.index("const data = {"):start.index("sessionData.hn = hn;")]
    assert "started_time" not in body and "startTimeActual" not in body
    assert start.index("startTimeActualApply(d.session_id)") > start.index("sheetLink.style.display = 'block';")
