"""2 ธ.ค. 2569 — สรุปส่งต่อเวรแสดง "11:05 UTC" ตอน 18:05 ไทย → แสดงเวลาไทย"""
import os
from datetime import datetime, timezone

from hd_module.shift_handover import _thai_now_text

ROOT = os.path.join(os.path.dirname(__file__), "..")


def test_thai_now_text():
    assert _thai_now_text(datetime(2026, 12, 2, 11, 5, tzinfo=timezone.utc)) == "18:05 น. · 2 ธ.ค. 2569"
    assert _thai_now_text(datetime(2026, 12, 31, 18, 30, tzinfo=timezone.utc)) == "01:30 น. · 1 ม.ค. 2570"


def test_no_utc_label_in_line_texts():
    s = open(os.path.join(ROOT, "hd_module", "shift_handover.py"), encoding="utf-8").read()
    assert "UTC\"," not in s and "_thai_now_text()" in s
    c = open(os.path.join(ROOT, "hd_module", "clinical_alerts.py"), encoding="utf-8").read()
    assert "timedelta(hours=7)).strftime('%H:%M')} น." in c
    b = open(os.path.join(ROOT, "hd_module", "blueprint.py"), encoding="utf-8").read()
    assert "WHERE DATE(created_at) = %s AND acknowledged = FALSE" not in b


def test_handover_alert_line_and_day_start():
    from hd_module.shift_handover import _thai_day_start_utc_naive, alert_line
    a = {"title": "งด ESA ไม่ระบุเหตุผล — นายเหรา จิตรภักดี (HN 1)", "patient": "นายเหรา จิตรภักดี", "bed": 5, "severity": "warning"}
    assert alert_line(a) == "งด ESA ไม่ระบุเหตุผล — นายเหรา จิตรภักดี (HN 1) — เตียง 5"          # ชื่อไม่ซ้ำ
    assert alert_line({"title": "ความดันตก (IDH)", "patient": "นายก", "bed": 12}) == "ความดันตก (IDH) — นายก เตียง 12"
    assert _thai_day_start_utc_naive(datetime(2026, 12, 2, 11, 5, tzinfo=timezone.utc)) == datetime(2026, 12, 1, 17, 0)
    assert _thai_day_start_utc_naive(datetime(2026, 12, 2, 17, 30, tzinfo=timezone.utc)) == datetime(2026, 12, 2, 17, 0)
