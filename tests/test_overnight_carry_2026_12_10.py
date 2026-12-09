"""10 ธ.ค. 2569 — ⚙️ ack_morning_carry (ค่าเริ่ม off): รายการขอติดต่อ/เช็คอินค้างข้ามคืน → เตือนรวม 06:30 น."""
import os
import re
from datetime import datetime, timedelta, timezone

from hd_module import order_ack as oa

ROOT = os.path.dirname(os.path.dirname(__file__))


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


def test_switch_default_off():
    assert oa.carry_enabled(lambda k, d="": d) is False
    assert oa.carry_enabled(lambda k, d="": "on") is True
    assert oa.carry_enabled(lambda k, d="": None) is False

    def boom(k, d=""):
        raise RuntimeError("x")
    assert oa.carry_enabled(boom) is False


class _NoDb:
    def cursor(self):
        raise AssertionError("ต้องไม่แตะฐานข้อมูลนอกช่วงเวลา/เมื่อไม่มีเรื่องที่เปิด")


def test_time_window_and_empty_kinds_do_not_touch_db():
    def th(h, m):
        return datetime(2026, 12, 10, h, m, tzinfo=timezone.utc) - timedelta(hours=7)
    for now in (th(0, 10), th(5, 59), th(6, 29), th(22, 0), th(23, 59)):
        assert oa.run_overnight_carry(_NoDb(), lambda m: {"sent": True}, ["contact"], now=now) == {"carried": 0}
    assert oa.run_overnight_carry(_NoDb(), lambda m: {"sent": True}, [], now=th(9, 0)) == {"carried": 0}


def test_wiring_only_runs_when_switch_on_and_never_escalates():
    bp = _read("hd_module", "blueprint.py")
    i = bp.index("def run_order_reminders():")
    seg = bp[i:i + 4500]
    assert "if (_ck_on or _ct_on) and oa.carry_enabled(get_setting_value):" in seg
    assert "oa.run_overnight_carry(conn, lambda m: push_nurse_group(m, fallback_recipients=False), _kinds)" in seg
    assert '"ack_morning_carry"' in bp
    src = _read("hd_module", "order_ack.py")
    j = src.index("def run_overnight_carry(")
    fn = src[j:src.index("\ndef run_reminders(", j)]
    assert "push_physician" not in fn and "DELETE" not in fn                     # ไม่แจ้งแพทย์ซ้ำ ไม่ลบข้อมูล
    assert "patient_name" not in fn
    st = _read("hd_module", "templates", "hd_settings.html")
    m = re.search(r'id="setting_ack_morning_carry">(.*?)</select>', st, flags=re.S)
    assert m and m.group(1).lstrip().startswith('<option value="off">')
    assert "'ack_morning_carry'" in st[st.index("const SG_GROUPS"):st.index("function sgBuild")]   # อยู่ในหมวด LINE ถึงทีม
    assert "ack_morning_carry" not in _read("server.py")
