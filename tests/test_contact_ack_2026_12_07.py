"""7 ธ.ค. 2569 (แพทย์อนุมัติ "แก้ไขทั้ง 2 ข้อ")
1) ข้อความ "ผู้ป่วยติดต่อ" แสดงเวลาไทย (เดิม UTC)
2) ⚙️ contact_ack: รหัส C ให้ผู้ที่ติดต่อกลับแล้วตอบปิดงาน — ปิด/ผิดพลาด = ข้อความเดิมทุกตัวอักษร"""
import os
import re
import sys

os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "ci-test-dummy-token")
os.environ.setdefault("LINE_CHANNEL_SECRET", "ci-test-dummy-secret")
os.environ.setdefault("ADMIN_SECRET", "ci-test-admin-secret")
os.environ.setdefault("GCS_BUCKET_NAME", "ci-test-bucket")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402
from hd_module import contact_ack as ca  # noqa: E402
from hd_module import line_bridge as lb  # noqa: E402
from hd_module import order_ack as oa  # noqa: E402


class _P:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _run(monkeypatch, hook):
    sent = []
    monkeypatch.setattr(server, "_staff_line_ids", lambda: ["Ustaff1", "Ustaff2"])
    monkeypatch.setattr(server, "push_message", lambda to, msg: sent.append((to, msg)) or True)
    monkeypatch.setattr(server.hn_registry, "get_by_owner", lambda h: _P(clinic_hn="63202", hospital_hn="", display_name="คุณเอ"))
    monkeypatch.setattr(server.master_registry, "match_hn", lambda hn: None)
    if hook is None:
        monkeypatch.delitem(server.app.config, "HD_CONTACT_ACK_FN", raising=False)
    else:
        monkeypatch.setitem(server.app.config, "HD_CONTACT_ACK_FN", hook)
    reply = server.handle_search_command("ติดต่อเจ้าหน้าที่", "hash-ct")
    return reply, sent


def test_time_shown_in_thai_time():
    assert server._esc_time_th("2026-12-07T03:04:11+00:00") == "07/12 10:04 น."
    assert server._esc_time_th("2026-12-06T18:30:00+00:00") == "07/12 01:30 น."      # ข้ามวัน
    assert server._esc_time_th("ไม่ใช่เวลา") == "ไม่ใช่เวลา"
    assert server._esc_time_th("") == ""


def test_no_hook_message_has_thai_time_and_no_code(monkeypatch):
    reply, sent = _run(monkeypatch, None)
    assert reply and len(sent) == 2
    body = sent[0][1]
    assert re.search(r"เวลา: \d\d/\d\d \d\d:\d\d น\.$", body), body
    assert "รับทราบ C" not in body and "T" not in body.split("เวลา:")[1]


def test_switch_off_hook_returns_none_same_message(monkeypatch):
    calls = []
    _, base = _run(monkeypatch, None)
    _, sent = _run(monkeypatch, lambda a, b=None: calls.append((a, b)) and None)
    strip = lambda s: re.sub(r"เวลา: .*", "", s)    # noqa: E731
    assert strip(sent[0][1]) == strip(base[0][1]) and "รับทราบ C" not in sent[0][1]
    assert calls == [("open", "63202")]             # ไม่เรียก "sent" เมื่อไม่มีรหัส


def test_switch_on_adds_code_and_marks_sent(monkeypatch):
    calls = []

    def hook(action, arg=None):
        calls.append((action, arg))
        return {"id": 12, "suffix": ca.suffix(12)} if action == "open" else True
    reply, sent = _run(monkeypatch, hook)
    assert reply and all('ตอบ "รับทราบ C12"' in m for _, m in sent)
    assert calls == [("open", "63202"), ("sent", 12)]
    assert lb.order_ack_ids("รับทราบ C12") == [12] and lb.parse_hd_ack("รับทราบ C12") == (12, "order_ack")


def test_hook_error_still_notifies_staff(monkeypatch):
    def boom(action, arg=None):
        raise RuntimeError("db down")
    reply, sent = _run(monkeypatch, boom)
    assert reply and len(sent) == 2 and "📢 ผู้ป่วยติดต่อ" in sent[0][1] and "รับทราบ C" not in sent[0][1]


def test_push_fails_does_not_mark_sent(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "_staff_line_ids", lambda: ["Ustaff1"])
    monkeypatch.setattr(server, "push_message", lambda to, msg: False)
    monkeypatch.setattr(server.hn_registry, "get_by_owner", lambda h: None)
    monkeypatch.setitem(server.app.config, "HD_CONTACT_ACK_FN",
                        lambda a, b=None: calls.append((a, b)) or ({"id": 5, "suffix": ca.suffix(5)} if a == "open" else True))
    assert server.handle_search_command("ติดต่อเจ้าหน้าที่", "hash-ct2")
    assert calls == [("open", "")]                  # ส่งไม่ถึงใคร → ไม่เริ่มนับเวลาเตือนซ้ำ


def test_switch_default_off_and_kind_separated():
    assert ca.enabled(lambda k, d=None: d) is False
    assert ca.enabled(lambda k, d=None: "on") is True
    assert ca.enabled(lambda k, d=None: 1 / 0) is False
    assert ca.KIND == oa.CONTACT_KIND and ca.KIND not in oa.CHECKIN_KINDS
    src = open(oa.__file__, encoding="utf-8").read()
    assert "list(CHECKIN_KINDS) + [CONTACT_KIND]" in src        # คำเตือน "คำสั่งแพทย์" ไม่หยิบรายการติดต่อ
    assert "contact_ack" in open(os.path.join(os.path.dirname(oa.__file__), "blueprint.py"), encoding="utf-8").read()
