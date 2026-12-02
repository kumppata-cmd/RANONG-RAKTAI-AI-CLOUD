"""2 ธ.ค. 2569 — ระยะ 1 เชื่อม LINE ↔ HD (แพทย์อนุมัติ "ระยะ 1 สมบูรณ์ 100%")"""
import os

from hd_module import line_bridge as lb
from hd_module.vital_alerts import build_line_message

ROOT = os.path.join(os.path.dirname(__file__), "..")


def test_parse_hd_ack():
    assert lb.parse_hd_ack("รับทราบ H123") == (123, "ack")
    assert lb.parse_hd_ack("  ไม่จำเป็น h7 ") == (7, "not_needed")
    assert lb.parse_hd_ack("แก้ไขแล้ว #9") == (9, "resolve")
    assert lb.parse_hd_ack("รับทราบ a1b2c3d4") is None        # รหัสระบบแจ้งเตือนเดิม → ทางเดิม
    assert lb.parse_hd_ack("รับทราบ") is None


def test_alert_message_has_code():
    m = build_line_message({"name": "x", "hn": "1", "bed": 2, "session_id": 3},
                           {"severity": "critical", "title": "t", "message": "m", "id": 55}, "https://b")
    assert 'รับทราบ H55' in m
    m2 = build_line_message({"name": "x", "hn": "1", "bed": 2, "session_id": 3},
                            {"severity": "critical", "title": "t", "message": "m"}, "https://b")
    assert "รับทราบ H" not in m2


def test_server_hook_before_legacy_ack():
    src = open(os.path.join(ROOT, "server.py"), encoding="utf-8").read()
    i = src.find('_hd_ack_fn = app.config.get("HD_ALERT_ACK_FN")')
    j = src.find("elif _parse_alert_ack(text) is not None:")
    assert 0 < i < j
    assert 'app.config["HD_ALERT_ACK_FN"] = hd_alert_ack_line' in open(os.path.join(ROOT, "hd_module", "line_bridge.py"), encoding="utf-8").read()
