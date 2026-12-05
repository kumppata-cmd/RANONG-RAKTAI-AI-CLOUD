"""5 ธ.ค. 2569 (แพทย์อนุมัติ) — รายงาน M&M แสดง "เหตุการณ์ 11:02" ทั้งที่รอบฟอกจบ 18:02 น.
สาเหตุ: ฐานข้อมูลเก็บเวลาสากล (UTC) แบบไม่มีตัวบอกโซน แล้วหน้าเว็บอ่านเป็นเวลาเครื่อง → ช้าไป 7 ชม.
แก้: อ่านเป็น UTC แล้วแสดงเป็นเวลาไทยเสมอ (ไม่ขึ้นกับโซนเวลาของเครื่อง)"""
import os

from hd_module import auto_mm

T = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hd_module", "templates")


def _page(name):
    with open(os.path.join(T, name), encoding="utf-8") as fh:
        return fh.read()


def test_mm_pages_parse_utc_and_force_thai_zone():
    for name in ("hd_mm.html", "hd_mm_case.html"):
        page = _page(name)
        assert "const fmt = iso => { const d = hdParseUtc(iso);" in page, name
        assert "timeZone:'Asia/Bangkok'" in page and "new Date(iso).toLocaleString" not in page, name
        assert "const fmtEv = c => c && c.session_id ? fmt(c.event_at) : fmtDay(c && c.event_at);" in page, name
    assert "เหตุการณ์ ${fmtEv(C)}" in _page("hd_mm_case.html") and "${fmtEv(c)}" in _page("hd_mm.html")
    assert "function hdParseUtc(ts)" in _page("hd_base.html")


def test_settings_page_shows_thai_time():
    assert "hdParseUtc(s[key].updated_at)" in _page("hd_settings.html")


def test_pdf_event_time_is_thai():
    assert auto_mm.event_time_th({"session_id": 5, "event_at": "2026-12-05T11:02:00"}) == "2026-12-05 18:02 น."
    assert auto_mm.event_time_th({"session_id": 5, "event_at": "2026-12-05T18:30:00.5"}) == "2026-12-06 01:30 น."      # ข้ามวัน
    assert auto_mm.event_time_th({"session_id": 5, "event_at": "2026-12-05T11:02:00Z"}) == "2026-12-05 18:02 น."
    assert auto_mm.event_time_th({"session_id": 5, "event_at": "2026-12-05T18:02:00+07:00"}) == "2026-12-05 18:02 น."
    assert auto_mm.event_time_th({"session_id": None, "event_at": "2026-11-02T09:00:00"}) == "2026-11-02"            # แล็บ: เฉพาะวัน
    assert auto_mm.event_time_th({"session_id": 5, "event_at": None}) == "-" and auto_mm.event_time_th({}) == "-"
    assert auto_mm.event_time_th({"session_id": 5, "event_at": "ไม่ใช่เวลา"}) == "ไม่ใช่เวลา"
    src = open(auto_mm.__file__, encoding="utf-8").read()
    assert "เหตุการณ์ {_esc(event_time_th(case))}" in src
