"""4 ธ.ค. 2569 (แพทย์อนุมัติ) — คำตอบเช็คอินก่อนฟอก → รหัส C ให้พยาบาลรับทราบ + ชื่อผู้รับ + สรุปค่ำ
ค่าเริ่มต้นปิดทั้งคู่ · ปิด = ข้อความ/ช่องทางเดิม"""
from datetime import date, datetime, timezone
from pathlib import Path

from hd_module import checkin_digest as cd
from hd_module import line_bridge as lb
from hd_module import order_ack as oa

ROOT = Path(__file__).resolve().parent.parent
BP = (ROOT / "hd_module" / "blueprint.py").read_text(encoding="utf-8")
SRV = (ROOT / "server.py").read_text(encoding="utf-8")


def test_switches_default_off():
    assert oa.checkin_enabled(lambda k, d=None: d) is False
    assert cd.enabled(lambda k, d=None: d) is False
    assert oa.checkin_enabled(lambda k, d=None: "on") is True
    assert '"checkin_ack", "checkin_evening_digest"' in BP
    html = (ROOT / "hd_module" / "templates" / "hd_settings.html").read_text(encoding="utf-8")
    for k in ("checkin_ack", "checkin_evening_digest"):
        assert f'id="setting_{k}"><option value="off">' in html     # ตัวเลือกแรก = ปิด


def test_off_keeps_old_push_paths():
    i = BP.index("def prehd_submit():")
    body = BP[i:BP.index("def attendance_handle(rid):")]
    assert "if _ck_on:" in body and "elif push_fn and gid:\n                push_fn(gid, _flag_msg)" in body
    assert "push_nurse_group(_att_msg, fallback_recipients=False)" in body
    # ข้อความ 🚨 เดิมไม่เปลี่ยนตัวอักษร
    assert "🚨 Pre-HD Check-in{' (ตอบตั้งแต่เย็น · นัดฟอกพรุ่งนี้)' if evening else ''}: {pname} (HN {hn}) แจ้งอาการ: {symptoms}" in body


def test_multi_code_ack_regex():
    assert lb.order_ack_ids("รับทราบ C12 C13") == [12, 13]
    assert lb.order_ack_ids("รับทราบ c12,c13 , C12") == [12, 13]
    assert lb.order_ack_ids("รับคำสั่ง C7") == [7]
    assert lb.parse_hd_ack("รับทราบ C12 C13") == (12, "order_ack")
    assert lb.parse_hd_ack("รับทราบ H5") == (5, "ack")
    for t in ("รับทราบค่ะ", "รับทราบ C12 ค่ะ", "c1234567", "รับทราบ C1234567", "C12"):
        assert lb.parse_hd_ack(t) is None, t
    assert len(lb.order_ack_ids("รับทราบ " + " ".join(f"C{i}" for i in range(1, 11)))) == 10
    assert lb.order_ack_ids("รับทราบ " + " ".join(f"C{i}" for i in range(1, 12))) == []     # เกิน 10 = ไม่รับ


def test_suffix_wording():
    assert oa.suffix(5) == '\n↩️ พยาบาลผู้รับ ตอบ "รับคำสั่ง C5"'            # คำสั่งแพทย์เดิมไม่เปลี่ยน
    assert oa.checkin_suffix(5) == '\n↩️ พยาบาลผู้รับ ตอบ "รับทราบ C5"'
    assert set(oa.CHECKIN_KINDS) <= set(oa.KIND_TH)


class _Conn:
    def cursor(self):
        raise AssertionError("ช่วงงดเตือนต้องไม่แตะฐานข้อมูล")


def test_quiet_hours_no_db_no_push():
    sent = []
    for hh_utc in (15, 16, 18, 22):          # 22:00, 23:00, 01:00, 05:00 ไทย
        r = oa.run_checkin_reminders(_Conn(), sent.append, sent.append, now=datetime(2026, 12, 4, hh_utc, 30, tzinfo=timezone.utc))
        assert r["quiet"] is True
    assert not sent


def test_old_reminder_excludes_checkin_kinds():
    src = (ROOT / "hd_module" / "order_ack.py").read_text(encoding="utf-8")
    body = src[src.index("def run_reminders("):src.index("def ack_web(")]
    assert "AND kind <> ALL(%s)" in body and "list(CHECKIN_KINDS)" in body


def _d(ci, att, acks=()):
    return {"today": date(2026, 12, 5), "roster": [{"hn": "1", "name": "ก"}, {"hn": "2", "name": "ข"}, {"hn": "3", "name": "ค"}],
            "checkins": ci, "attend": att, "acks": list(acks)}


def test_digest_text():
    assert cd.text(_d({}, {})) == ""                                   # ยังไม่มีใครตอบ = ไม่ส่ง
    assert cd.text({"today": date(2026, 12, 5), "roster": [], "checkins": {}, "attend": {}}) == ""
    ci = {"1": {"symptoms": "ไม่มีอาการผิดปกติ", "flagged": False}, "2": {"symptoms": "เจ็บอก", "flagged": True}}
    acks = [{"code": "C9", "kind": "checkin", "relayed": True, "ack_at": "19:40", "ack_by": "สมศรี"},
            {"code": "C10", "kind": "attend", "relayed": True, "ack_at": None, "ack_by": None}]
    t = cd.text(_d(ci, {"3": {"status_th": "❌ มาไม่ได้วันนี้", "reason": "ไข้"}}, acks), "https://x")
    assert "นัด 3 คน · ตอบแล้ว 2 · ยังไม่ตอบ 0" in t
    assert "✅ ปกติ 1 · 🚨 มีอาการ 1 · 🙋 แจ้งไม่มา/เลื่อน/สาย 1" in t
    assert "รับทราบแล้ว 1/2 รายการ · โดย สมศรี" in t
    assert 'ยังไม่มีผู้รับทราบ: C10\n↩️ ตอบ "รับทราบ C10"' in t
    assert "HN" not in t and t.endswith("https://x/hd/dashboard")
    assert t.count("\n") <= 9                                           # ฉบับเดียว สั้น


def test_scheduler_and_server_hook():
    init = (ROOT / "hd_module" / "__init__.py").read_text(encoding="utf-8")
    assert 'if now.hour == 20 and now.minute >= 30:' in init and '_claim_once(app, "checkin_digest", now.date())' in init
    assert "_cd.enabled(_gsv_cd) and _claim_once" in init               # ตรวจสวิตช์ก่อนจองรอบ
    i = SRV.index("_nm_k = _line_group_member_name(_gid_k, _line_user_id)")
    blk = SRV[i - 400:i + 300]
    assert "if _in_ng:" in blk and "except Exception:" in blk          # ดึงชื่อไม่ได้ = ค่าเดิม
    assert 'f" {str(user_hash)[:6]}"' in blk                           # ค่าเดิมยังอยู่


def test_reminder_runs_when_only_checkin_switch_on():
    i = BP.index("def run_order_reminders():")
    body = BP[i:BP.index("def _checkin_digest_text():")]
    assert "if not _ord_on and not _ck_on:" in body
    assert "if _ord_on else" in body and "run_checkin_reminders" in body
