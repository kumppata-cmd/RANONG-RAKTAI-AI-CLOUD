"""2 ธ.ค. 2569 — ระยะ 2 ปิดวงจรสื่อสาร LINE ↔ HD (แพทย์อนุมัติ "ทำต่อระยะที่2ได้เลยครับ")"""
import os
from datetime import date, datetime, timedelta, timezone

from hd_module import attendance as att
from hd_module import hd_docs_line as hdl
from hd_module import line_bridge as lb
from hd_module import nurse_brief as nb
from hd_module import order_ack as oa

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _src(*p):
    return open(os.path.join(ROOT, *p), encoding="utf-8").read()


# ── ข้อ 5 ──
def test_parse_order_ack():
    assert lb.parse_hd_ack("รับคำสั่ง C12") == (12, "order_ack")
    assert lb.parse_hd_ack(" รับทราบ c7 ") == (7, "order_ack")
    assert lb.parse_hd_ack("รับทราบคำสั่ง C123456") == (123456, "order_ack")
    assert lb.parse_hd_ack("รับทราบ c1234567") is None        # รหัส hex 8 ตัวของระบบเดิม → ทางเดิม
    assert lb.parse_hd_ack("รับทราบ H5") == (5, "ack")


def test_relay_switch_off_identical():
    sent = []
    r = oa.relay(lambda: (_ for _ in ()).throw(AssertionError("no db when off")), lambda m: sent.append(m) or {"sent": True},
                 lambda k, d="": "off", "alert", 1, "1", 3, "x", "dr", "ข้อความเดิม")
    assert sent == ["ข้อความเดิม"] and r == {"sent": True}


class _Cur:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.sql = sql
        if sql.strip().startswith("INSERT INTO hd_order_acks"):
            self.db.rows.append(list(params))
        if sql.strip().startswith("UPDATE hd_order_acks SET relayed"):
            self.db.relayed = params

    def fetchone(self):
        return (len(self.db.rows),)


class _Conn:
    def __init__(self, fail=False):
        self.rows, self.relayed, self.fail = [], None, fail

    def cursor(self):
        if self.fail:
            raise RuntimeError("db down")
        return _Cur(self)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


def test_relay_on_adds_code_and_db_down_falls_back():
    oa._READY["ok"] = True
    c = _Conn()
    sent = []
    r = oa.relay(lambda: c, lambda m: sent.append(m) or {"sent": True, "method": "group"}, lambda k, d="": "on",
                 "alert", 9, "80802", 4, "NSS 200 mL", "dr", "✍️ คำสั่งแพทย์")
    assert sent[0].startswith("✍️ คำสั่งแพทย์") and 'รับคำสั่ง C1' in sent[0]
    assert r["order_code"] == "C1" and c.relayed == (True, 1)
    sent.clear()
    r = oa.relay(lambda: _Conn(fail=True), lambda m: sent.append(m) or {"sent": True}, lambda k, d="": "on",
                 "alert", 9, "80802", 4, "x", "dr", "เดิม")
    assert sent == ["เดิม"]                                       # DB ล่ม = ส่งข้อความเดิม ไม่หาย


def test_blueprint_relays_use_order_helper():
    s = _src("hd_module", "blueprint.py")
    for k in ('_relay_order("alert"', '_relay_order("esa"', '_relay_order("lab_ap"', '_relay_order("dw"'):
        assert k in s
    assert "def run_order_reminders()" in s and '"order_ack",' in s


# ── ข้อ 6 ──
def test_attendance_parse():
    assert att.parse({})[0] == "come"
    assert att.parse({"attend": "absent", "attend_reason": "ไม่สบาย", "attend_note": " ไข้ \n สูง "}) == ("absent", "ไม่สบาย", "ไข้ สูง", "")
    assert att.parse({"attend": "reschedule", "attend_reason": "hack<script>", "attend_wish": "พรุ่งนี้"}) == ("reschedule", "อื่นๆ", "", "พรุ่งนี้")
    assert att.parse({"attend": "drop table"})[0] == "come"
    t = att.group_text("นาย ก", "80802", "absent", "ไม่สบาย", "ไข้", "", "https://x")
    assert "มาไม่ได้" in t and "HN 80802" in t and "https://x/hd/dashboard" in t


def test_checkin_form_attend_only_when_on():
    s = _src("hd_module", "templates", "hd_checkin_form.html")
    assert "{% if attend_on %}" in s and "body.attend=" in s and "if(ATTEND_ON)" in s
    b = _src("hd_module", "blueprint.py")
    assert 'if "attend" in data:' in b and "attendance_handle" in b


# ── ข้อ 8 ──
def test_schedule_weekdays_exact_tokens():
    assert nb.schedule_weekdays("จ/พ/ศ") == {0, 2, 4}
    assert nb.schedule_weekdays("พฤ") == {3}                    # 'พ' ไม่ชน 'พฤ'
    assert nb.schedule_weekdays("อา, อ") == {6, 1}
    assert nb.schedule_weekdays("") == set()


def test_nurse_brief_text():
    d = {"today": date(2026, 12, 2), "orders": [],
         "roster": [{"hn": "1", "name": "ก", "dw": 60}, {"hn": "2", "name": "ข", "dw": 60}, {"hn": "3", "name": "ค", "dw": 60}],
         "checkins": {"1": {"symptoms": "เจ็บอก/แน่นหน้าอก", "flagged": True, "meds": "ครบ", "weight": 61},
                      "2": {"symptoms": "ไม่มีอาการผิดปกติ", "flagged": False, "meds": "ไม่ครบ", "weight": None}},
         "home": {"2": {"level": "alert", "gain_kg": 3.4, "gain_pct": 5.7, "ufr_over": True}},
         "attend": {"3": {"status": "absent", "status_th": "❌ มาไม่ได้วันนี้", "reason": "ไม่สบาย", "wish": "", "handled": False}}}
    t = nb.text(d, "https://b")
    assert "นัดฟอกวันนี้ 3 คน · ตอบเช็คอินแล้ว 2 · ยังไม่ตอบ 0" in t
    assert "🚨 เจ็บอก" in t and "🔴 น้ำหนักบ้าน +3.4" in t and "ยาเช้าไม่ครบ" in t and "มาไม่ได้วันนี้" in t
    assert nb.text(dict(d, roster=[]), "x") == ""


# ── ข้อ 7 ──
def test_hd_docs_code_and_token(monkeypatch):
    monkeypatch.setenv("HD_JWT_SECRET", "test-secret")
    assert hdl.parse_code("HD123") == 123 and hdl.parse_code(" hd 7 ") == 7 and hdl.parse_code("a1b2c3d4") is None
    url = hdl.link_for(55, "https://b")
    assert url.startswith("https://b/hd/doc/session/")
    assert hdl.parse_link_token(url.rsplit("/", 1)[1]) == 55
    assert hdl.parse_link_token("55.20200101.abc") is None
    old = hdl.link_for(55, "https://b", now=datetime.now(timezone.utc) - timedelta(days=3)).rsplit("/", 1)[1]
    assert hdl.parse_link_token(old) is None                    # หมดอายุ


def test_server_hooks_staff_only():
    s = _src("server.py")
    assert s.count('+ _hd_docs_line("search", query, user_hash)') == 2
    assert '_hd_file = _hd_docs_line("file", doc_id_query, user_hash)' in s
    i = s.find("def _hd_docs_line(")
    assert "is_admin_user(user_hash) or is_physician_user(user_hash)" in s[i:i + 700]


def test_phase2_preset_and_keys():
    s = _src("hd_module", "blueprint.py")
    assert '"phase2": {"label"' in s
    for k in ("order_ack", "patient_absent_report", "nurse_morning_brief", "hd_docs_to_line"):
        assert f'"{k}"' in s
