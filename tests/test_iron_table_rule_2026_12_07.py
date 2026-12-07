"""7 ธ.ค. 2569 (แพทย์กำหนด "ให้เหล็กตามนี้" + "ใช้แบบเดิมทั้ง 2 ข้อ"): กฎเหล็กตามตาราง Ferritin + TSAT + Hb
⚙️ lab_ap_iron_tiers ค่าเริ่ม off = กฎเดิมทุกอย่าง"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hd_module import lab_autopilot as la  # noqa: E402

BASE = dict(la.DEFAULTS, **la.TEXT_DEFAULTS)
ON = dict(BASE, lab_ap_iron_tiers="on", lab_ap_tsat_high=40.0, lab_ap_iron_regimen="FULL", lab_ap_iron_regimen2="MAINT")


def iron(fer, tsat, hb=None, p=ON):
    r = [x for x in la.evaluate({"ferritin": fer, "tsat": tsat, "hb": hb}, p) if x["domain"] == "iron"]
    assert len(r) <= 1
    return (r[0]["action"], r[0]["proposed"]) if r else None


def test_switch_default_off_keeps_old_rule_exactly():
    assert la.TEXT_DEFAULTS["lab_ap_iron_tiers"] == "off" and not la.iron_tiers_on(BASE) and not la.iron_tiers_on(None)
    # กฎเดิม: ferritin ต่ำ "หรือ" TSAT ต่ำ → เสนอ · Hb ไม่มีผล · ferritin 600 + TSAT 15 ยังเสนอ
    assert iron(600, 15, 8, BASE) == ("iron_iv", BASE["lab_ap_iron_regimen"])
    assert iron(300, 25, 9, BASE) is None
    assert iron(150, 35, 12, BASE) == ("iron_iv", BASE["lab_ap_iron_regimen"])
    assert iron(300, 45, 9, BASE) is None and iron(300, 51, 9, BASE)[0] == "iron_hold"      # TSAT สูงเดิม = 50
    old = [x for x in la.evaluate({"ferritin": 150, "tsat": 15}, BASE) if x["domain"] == "iron"][0]
    assert "CRBSI" not in old["rationale"]


def test_row1_ferritin_le_200_full_course():
    assert iron(150, 15, 9) == ("iron_iv", "FULL")
    assert iron(200, 20, 11) == ("iron_iv", "FULL")
    assert iron(150, 35, 11) == ("iron_iv", "FULL")          # ช่องว่างข้อ 1: แพทย์สั่ง "แบบเดิม" = เสนอ
    assert iron(150, None, None) == ("iron_iv", "FULL")


def test_row2_ferritin_201_500():
    assert iron(300, 25, 9.5) == ("iron_iv", "MAINT")        # Hb < 10 และ TSAT ≤ 30
    assert iron(500, 30, 9.9) == ("iron_iv", "MAINT")
    assert iron(300, 25, 10) is None                          # ช่องว่างข้อ 2: Hb ≥ 10 + TSAT 21–30 → ไม่เสนอ (แบบเดิม)
    assert iron(300, 25, None) is None                        # ไม่มี Hb ที่วัดจริง → ไม่ถือว่า Hb < 10
    assert iron(300, 18, 11) == ("iron_iv", "MAINT")          # TSAT ≤ 20 → เสนอ (แบบเดิม)
    assert iron(300, 31, 8) is None and iron(201, None, 8) is None


def test_row3_ferritin_501_800_no_automatic_proposal():
    assert iron(501, 10, 8) is None and iron(800, 15, 8) is None


def test_stop_rules():
    assert iron(801, 10, 8)[0] == "iron_hold"
    assert iron(150, 41, 8)[0] == "iron_hold" and iron(300, 40.5, 8)[0] == "iron_hold"
    assert iron(150, 40, 8) == ("iron_iv", "FULL")            # TSAT 40 พอดี ยังไม่หยุด (> 40 จึงหยุด)


def test_missing_values():
    assert iron(None, None, 8) is None
    assert iron(None, 15, 8) == ("iron_iv", "FULL") and iron(None, 25, 8) is None


def test_caution_and_trigger_text():
    r = [x for x in la.evaluate({"ferritin": 300, "tsat": 25, "hb": 9.5}, ON) if x["domain"] == "iron"][0]
    assert "CRBSI" in r["rationale"] and "แพ้เหล็ก" in r["rationale"] and "Hb 9.5" in r["trigger_text"]
    assert r["priority"] == "routine" and r["action"] in la.ACTION_TH


def test_other_domains_unaffected_by_switch():
    labs = {"ferritin": 300, "tsat": 25, "hb": 9.5, "phos": 6.5, "ca": 9.0, "pth": 900, "vitd": 12, "antihbs": 2, "hbsag": "negative"}
    a = [x for x in la.evaluate(labs, BASE) if x["domain"] != "iron"]
    b = [x for x in la.evaluate(labs, dict(BASE, lab_ap_iron_tiers="on")) if x["domain"] != "iron"]
    assert a == b and len(a) >= 3


def test_settings_wired():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    bp = open(os.path.join(root, "hd_module/blueprint.py"), encoding="utf-8").read()
    st = open(os.path.join(root, "hd_module/templates/hd_settings.html"), encoding="utf-8").read()
    assert '"lab_ap_iron_tiers", "lab_ap_iron_regimen2"' in bp
    assert "setting_lab_ap_iron_tiers" in st and "'lab_ap_iron_regimen2'" in st
    p = la.protocol(lambda k, d=None: {"lab_ap_iron_tiers": "on", "lab_ap_tsat_high": "40"}.get(k, ""))
    assert la.iron_tiers_on(p) and p["lab_ap_tsat_high"] == 40.0 and p["lab_ap_ferritin_mid"] == 500.0
