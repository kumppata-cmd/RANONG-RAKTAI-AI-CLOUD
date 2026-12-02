"""2 ธ.ค. 2569 (แพทย์สั่ง) — น้ำหนักบ้าน = เตือนล่วงหน้า · UF จากน้ำหนักคลินิกที่พยาบาลยืนยันเท่านั้น"""
import os

from hd_module import home_weight as hw

ROOT = os.path.join(os.path.dirname(__file__), "..")
T = lambda n: open(os.path.join(ROOT, "hd_module", "templates", n), encoding="utf-8").read()  # noqa: E731


def test_assess_levels_and_estimates():
    a = hw.assess(63.8, 60.0)
    assert a["gain_kg"] == 3.8 and a["gain_pct"] == 6.3 and a["level"] == "alert"
    assert a["est_uf_l"] == 3.8 and a["hours"] == 4.0 and a["est_ufr"] == 15.8 and a["ufr_over"] is True
    assert hw.assess(61.5, 60.0)["level"] == "ok"            # 2.5%
    assert hw.assess(62.0, 60.0)["level"] == "warn"          # 3.3%
    assert hw.assess(61.0, 60.0, cfg={"warn_pct": 1.0})["level"] == "warn"
    assert hw.assess(60.0, None)["level"] == "unknown"
    assert hw.assess("x", 60) is None


def test_assess_uses_scale_offset():
    a = hw.assess(62.0, 60.0, {"offset": 0.8, "n": 4})
    assert a["est_clinic"] == 62.8 and a["gain_kg"] == 2.8 and a["offset"] == 0.8 and a["offset_n"] == 4
    assert hw.label(a) == "⚖️ บ้าน 62 · +2.8 กก. (4.7% DW)"


def test_thai_day_range_is_utc():
    from datetime import date, datetime
    s, e = hw._thai_day_utc_range(date(2026, 12, 2))
    assert s == datetime(2026, 12, 1, 17, 0) and e == datetime(2026, 12, 2, 17, 0)


def test_session_page_no_prefill_and_confirm_gate():
    s = T("hd_session.html")
    assert "pw.value = d.home_weight_today.weight" not in s           # เลิกเติมน้ำหนักบ้านลงช่อง
    assert "function confirmPreWeight()" in s and "pre_weight_confirmed:" in s
    assert "if(!pwConfirmed()){" in s and "|| !pwConfirmed()" in s       # calcIDWG + UF Planner ถูกกั้น
    assert "กรุณากด \"✔ ยืนยันน้ำหนักคลินิก\" ก่อนเริ่มฟอก" in s
    assert "flex-wrap: wrap" in s                                         # แท็บ 🔭 ไม่ตกขอบมือถือ


def test_dashboard_badges():
    d = T("hd_dashboard.html")
    assert "function hwBadges(" in d and "function hwShow(" in d and "hwBadges(b.home, b.checkin" in d
    assert "hwBadges(p.home, ci, p.hn, p.name)" in d


def test_med_panel_deep_link():
    d = T("hd_dashboard.html")
    assert "new URLSearchParams(location.search).get('med')" in d and "openMedPanel(hn)" in d
    pd = T("hd_patient_detail.html")
    assert '/hd/dashboard?med={{ patient_hn | urlencode }}' in pd
