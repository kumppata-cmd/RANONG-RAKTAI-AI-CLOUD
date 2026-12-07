"""7 ธ.ค. 2569 (แพทย์สั่ง "เอาแบบละเอียดไปเลยครับพร้อมลงผลให้"): ข้อความ active vitamin D แยกตามระดับ PTH + แนวโน้ม PTH
⚙️ lab_ap_pth_tiers ค่าเริ่ม off = ข้อความเดียวทุกระดับ"""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hd_module import lab_autopilot as la  # noqa: E402

BASE = {**la.DEFAULTS, **la.TEXT_DEFAULTS, "lab_ap_pth_high": 600.0, "lab_ap_pth_low": 150.0, "lab_ap_mbd_table": "on", "lab_ap_vitd_table": "on",
        "lab_ap_pth_regimen": "BASE", "lab_ap_pth_regimen_mid": "MID", "lab_ap_pth_regimen_high": "HIGH"}
ON = {**BASE, "lab_ap_pth_tiers": "on"}
OKL = {"ca": 9.0, "phos": 5.0, "albumin": 4.0}


def mbd(labs, ctx=None, p=ON):
    r = [x for x in la.evaluate(labs, p, ctx or {}) if x["domain"] == "mbd"]
    assert len(r) <= 1
    return r[0] if r else None


def test_switch_default_off_single_text_and_no_trend():
    assert la.TEXT_DEFAULTS["lab_ap_pth_tiers"] == "off" and not la.pth_tiers_on(BASE)
    for v in (700, 1500):
        r = mbd({**OKL, "pth": v}, {"pth_prev": (500, date(2026, 9, 1))}, BASE)
        assert r["proposed"].split("\n")[0] == "BASE" and "แนวโน้ม PTH" not in r["rationale"]


def test_text_by_pth_level():
    assert mbd({**OKL, "pth": 700})["proposed"].split("\n")[0] == "MID"
    assert mbd({**OKL, "pth": 1000})["proposed"].split("\n")[0] == "MID"          # 1,000 พอดี = ระดับกลาง
    assert mbd({**OKL, "pth": 1001})["proposed"].split("\n")[0] == "HIGH"
    r = mbd({**OKL, "pth": 450}, p={**ON, "lab_ap_pth_high": 300.0})             # แพทย์ตั้งเกณฑ์ต่ำกว่า 600
    assert r["proposed"].split("\n")[0] == "BASE"
    assert la.pth_regimen_for(None, ON) == "BASE"


def test_followup_and_reference_still_attached_for_every_tier():
    for v in (700, 1500):
        r = mbd({**OKL, "pth": v})
        assert "ทุก 2 สัปดาห์" in r["proposed"] and "KDOQI 2003" in r["rationale"]


def test_safety_conditions_override_tier_text():
    r = mbd({"ca": 10.6, "phos": 5.0, "albumin": 4.0, "pth": 1500})
    assert r["proposed"].startswith("Cinacalcet") and "HIGH" not in r["proposed"]
    r = mbd({"ca": 9.0, "phos": 6.5, "albumin": 4.0, "pth": 1500})
    assert r["action"] == "binder_up" and "hold active vitamin D" in r["proposed"] and "HIGH" not in r["proposed"]
    r = mbd({"ca": 8.0, "phos": 5.0, "albumin": 4.0, "pth": 1500})
    assert r["action"] == "ca_review" and "แก้ Ca ต่ำ/วิตามินดีต่ำก่อน · HIGH" in r["proposed"]


def test_trend_line_is_information_only():
    a = mbd({**OKL, "pth": 900}, {"pth_prev": (600, date(2026, 9, 1))})
    b = mbd({**OKL, "pth": 900}, {})
    assert a["action"] == b["action"] and a["proposed"] == b["proposed"]
    assert a["rationale"].endswith("แนวโน้ม PTH: ครั้งก่อน 600 (01/09/2569) → ครั้งนี้ 900 · เพิ่มขึ้น 50%")
    assert "ลดลง 67%" in mbd({**OKL, "pth": 100}, {"pth_prev": (300, date(2026, 9, 1))})["rationale"]
    assert "ใกล้เคียงเดิม" in mbd({**OKL, "pth": 1200}, {"pth_prev": ("1250", date(2026, 9, 1))})["rationale"]
    assert la.pth_trend_text(900, None) == "" and la.pth_trend_text(900, ("x", None)) == "" and la.pth_trend_text(900, (0, date(2026, 9, 1))) == ""


def test_needs_mbd_table_and_settings_wired():
    r = [x for x in la.evaluate({**OKL, "pth": 1500}, {**ON, "lab_ap_mbd_table": "off"}) if x["domain"] == "mbd"]
    assert r[0]["proposed"] == "BASE"                                              # กฎเดิมไม่ถูกแตะ
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    bp = open(os.path.join(root, "hd_module/blueprint.py"), encoding="utf-8").read()
    st = open(os.path.join(root, "hd_module/templates/hd_settings.html"), encoding="utf-8").read()
    assert '"lab_ap_pth_tiers", "lab_ap_pth_regimen_mid", "lab_ap_pth_regimen_high"' in bp
    for k in ("setting_lab_ap_pth_tiers", "'lab_ap_pth_regimen_mid'", "'lab_ap_pth_regimen_high'"):
        assert k in st
    src = open(la.__file__, encoding="utf-8").read()
    assert "SAVEPOINT sp_pth_prev" in src and "ROLLBACK TO SAVEPOINT sp_pth_prev" in src
