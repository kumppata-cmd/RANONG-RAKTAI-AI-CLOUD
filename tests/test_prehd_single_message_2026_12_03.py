"""3 ธ.ค. 2569 — ข้อความรวม 18:00 (แพทย์สั่ง: ใช้ LINE id ตัวเดียวกับ 06:30 · ตอบได้ตั้งแต่เย็น)"""
import os
import sys
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hd_module import patient_engage as pe  # noqa: E402
from hd_module import pre_hd_reminder as phr  # noqa: E402
from patient_master_registry import MasterPatient  # noqa: E402

TH = timezone(timedelta(hours=7))


def test_real_master_patient_has_no_line_id_fields():
    """สาเหตุ "ส่งได้ 0/59": โค้ดเดิมอ่าน reg_p.hn / reg_p.line_user_id ซึ่งทะเบียนกลางจริงไม่มี"""
    mp = MasterPatient(clinic_hn="12345", patient_name="x")
    assert not hasattr(mp, "line_user_id")
    assert getattr(mp, "hn", None) in (None, "") or not hasattr(mp, "hn")


def test_default_line_id_uses_same_resolver_as_0630(monkeypatch):
    import hd_module.blueprint as bp
    monkeypatch.setattr(bp, "_resolve_patient_line_id", lambda hn: "U" + hn)
    assert phr._default_line_id("777") == "U777"


def test_send_uses_line_id_fn_and_counts(monkeypatch):
    monkeypatch.setattr(phr, "get_tomorrow_patients",
                        lambda db: ([{"hn": "1", "name": "ก", "va": ""}, {"hn": "2", "name": "ข", "va": ""}], date(2026, 12, 4)))
    monkeypatch.setattr(phr, "_withdrawn_set", lambda db, hns: {"2"})
    marked = []
    monkeypatch.setattr(phr, "_mark_link_sent", lambda db, hns, d: marked.append((list(hns), d)))
    sent = []
    r = phr.send_pre_hd_reminders(lambda to, m: sent.append(to) or True, "db", None,
                                  append_fn=pe.prehd_append_text, line_id_fn=lambda hn: "Ua")
    assert sent == ["Ua"] and r["blocked"] == 1 and r["with_checkin_link"] == 1
    assert marked == [(["1"], date(2026, 12, 4))]
    assert "ก" not in str(phr.summary_for_log(r)) and all("name" not in d for d in r["details"])


def test_push_false_is_not_counted_as_sent(monkeypatch):
    monkeypatch.setattr(phr, "get_tomorrow_patients", lambda db: ([{"hn": "1", "name": "ก", "va": ""}], date(2026, 12, 4)))
    monkeypatch.setattr(phr, "_withdrawn_set", lambda db, hns: set())
    marked = []
    monkeypatch.setattr(phr, "_mark_link_sent", lambda db, hns, d: marked.append(list(hns)))
    r = phr.send_pre_hd_reminders(lambda to, m: False, "db", None, append_fn=pe.prehd_append_text, line_id_fn=lambda hn: "Ua")
    assert r["sent"] == 0 and r["failed"] == 1 and marked == [[]]


def test_evening_token_window():
    d = date(2026, 12, 4)
    tok = pe.make_token("checkin", "55", d.strftime("%Y%m%d"))
    at = lambda day, h: datetime(day.year, day.month, day.day, h, 0, tzinfo=TH)  # noqa: E731
    prev = d - timedelta(days=1)
    assert pe.parse_token("checkin", tok, 1, evening_from_hour=17, now=at(prev, 16))[0] is None
    assert pe.parse_token("checkin", tok, 1, evening_from_hour=17, now=at(prev, 17)) == ("55", d)
    assert pe.parse_token("checkin", tok, 1, evening_from_hour=17, now=at(prev - timedelta(days=1), 20))[0] is None
    assert pe.parse_token("checkin", tok, 1, evening_from_hour=17, now=at(d, 7)) == ("55", d)
    assert pe.parse_token("checkin", tok, 1, now=at(prev, 20))[0] is None          # ไม่ส่งค่า = แบบเดิม


def test_append_text_mentions_evening_and_emergency():
    t = pe.prehd_append_text({"hn": "9"}, date(2026, 12, 4))
    assert "/hd/checkin/9.20261204." in t and "ตั้งแต่เย็นนี้" in t and "1669" in t


def test_attendance_group_text_for_tomorrow():
    from hd_module import attendance as att
    s = att.group_text("ก", "1", "absent", for_tomorrow=True)
    assert "นัดฟอกพรุ่งนี้" in s and "มาไม่ได้พรุ่งนี้" in s
    assert "วันนี้" in att.group_text("ก", "1", "absent")        # แบบเดิมไม่เปลี่ยน
