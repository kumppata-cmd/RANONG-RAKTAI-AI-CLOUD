"""7 ธ.ค. 2569 (แพทย์กำหนด: ช่วงอ้างอิง 25(OH)D 30–100 · "อนุมัติทำพร้อมลงผลให้เลย")
⚙️ lab_ap_vitd_table ค่าเริ่ม off = กฎเดิมทุกอย่าง"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hd_module import lab_autopilot as la  # noqa: E402

BASE = {**la.DEFAULTS, **la.TEXT_DEFAULTS, "lab_ap_vitd_regimen": "D2REG", "lab_ap_pth_regimen": "PTHREG",
        "lab_ap_pth_high": 600.0, "lab_ap_pth_low": 150.0}
ON = {**BASE, "lab_ap_vitd_table": "on"}
BOTH = {**ON, "lab_ap_mbd_table": "on"}


def dom(labs, p, d="vitd"):
    return [x for x in la.evaluate(labs, p) if x["domain"] == d]


def test_switch_default_off_keeps_old_rule():
    assert la.TEXT_DEFAULTS["lab_ap_vitd_table"] == "off" and not la.vitd_table_on(BASE)
    r = dom({"vitd": 20, "ca": 10.8, "albumin": 4}, BASE)
    assert [(x["action"], x["proposed"]) for x in r] == [("vitd_supp", "D2REG")]          # กฎเดิม: ไม่ดู Ca
    assert dom({"vitd": 150}, BASE) == []                                                   # กฎเดิม: ไม่มีการ์ดกรณีสูง
    assert "calcitriol" not in r[0]["rationale"]


def test_low_with_normal_calcium_gives_natural_vitd():
    for p in (ON, BOTH):
        r = dom({"vitd": 20, "ca": 9.0, "albumin": 4}, p)
        assert [(x["action"], x["proposed"]) for x in r] == [("vitd_supp", "D2REG")]
        assert "ไม่ใช่ข้อบ่งชี้ calcitriol" in r[0]["rationale"]
        assert [(x["action"]) for x in dom({"vitd": 20}, p)] == ["vitd_supp"]              # ไม่มีค่า Ca = ถือว่าไม่สูง
        assert [(x["action"]) for x in dom({"vitd": 20, "ca": 10.2, "albumin": 4}, p)] == ["vitd_supp"]


def test_low_with_high_calcium_defers_and_never_proposes_drug():
    for p in (ON, BOTH):
        r = dom({"vitd": 20, "ca": 10.8, "albumin": 4}, p)
        assert len(r) == 1 and r[0]["action"] == "vitd_review" and "ชะลอ" in r[0]["proposed"] and "D2REG" not in r[0]["proposed"]
    # Ca ปรับตาม albumin: 9.6 + 0.8×(4−3) = 10.4 → สูง
    assert dom({"vitd": 20, "ca": 9.6, "albumin": 3.0}, BOTH)[0]["action"] == "vitd_review"


def test_reference_range_30_to_100_is_silent():
    for v in (30, 50, 100):
        assert dom({"vitd": v, "ca": 9.0, "albumin": 4}, BOTH) == []


def test_high_stops_natural_vitd_and_adds_active_hold_with_hypercalcemia():
    r = dom({"vitd": 120, "ca": 9.0, "albumin": 4}, BOTH)[0]
    assert r["action"] == "vitd_review" and "หยุดเพิ่ม natural vitamin D" in r["proposed"] and "active vitamin D" not in r["proposed"]
    assert "ไม่ได้แปลว่า PTH ต่ำ" in r["rationale"] and "> 100" in r["rationale"]
    r = dom({"vitd": 120, "ca": 10.8, "albumin": 4}, BOTH)[0]
    assert "ลด/หยุด active vitamin D" in r["proposed"]
    assert dom({"vitd": 120}, {**BOTH, "lab_ap_vitd_high": 150.0}) == []                    # เกณฑ์บนปรับได้


def test_low_25ohd_alone_never_creates_active_vitd_card():
    r = la.evaluate({"vitd": 12, "ca": 9.0, "phos": 5.0, "pth": 300, "albumin": 4}, BOTH)
    assert [x["action"] for x in r] == ["vitd_supp"]


def test_pth_card_gets_followup_and_reference_only_for_active_vitd():
    r = dom({"pth": 900, "ca": 9.0, "phos": 5.0, "albumin": 4}, BOTH, "mbd")[0]
    L = r["proposed"].split("\n")
    assert r["action"] == "pth_treat" and L[0] == "PTHREG" and "ทุก 2 สัปดาห์" in L[1] and "600–1,000 → 1–4 mcg" in r["rationale"]
    r = dom({"pth": 900, "ca": 10.6, "phos": 5.0, "albumin": 4}, BOTH, "mbd")[0]             # cinacalcet → ไม่ใส่ตาราง calcitriol
    assert r["proposed"].startswith("Cinacalcet") and "ทุก 2 สัปดาห์" not in r["proposed"] and "KDOQI 2003 (calcitriol" not in r["rationale"]
    r = dom({"pth": 900, "ca": 9.0, "phos": 5.0, "albumin": 4}, {**BASE, "lab_ap_mbd_table": "on"}, "mbd")[0]
    assert r["proposed"] == "PTHREG"                                                        # สวิตช์วิตามินดีปิด = การ์ด MBD เหมือนที่ deploy ไว้


def test_new_action_is_labelled_and_never_synced_to_med_list():
    from hd_module import med_form as mf
    from hd_module import order_bridge as ob
    from hd_module import shadow_clone as sc
    assert la.ACTION_TH["vitd_review"] == "ทบทวนวิตามินดี" and sc.DECISION_TH["vitd_review"] == "ทบทวนวิตามินดี"
    assert "vitd_review" not in mf.GROUPS_FOR_ACTION and "vitd_review" not in ob.STOP_IDENT
    assert "vitd_review" not in open(ob.__file__, encoding="utf-8").read()


def test_settings_wired():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    bp = open(os.path.join(root, "hd_module/blueprint.py"), encoding="utf-8").read()
    st = open(os.path.join(root, "hd_module/templates/hd_settings.html"), encoding="utf-8").read()
    assert '"lab_ap_vitd_table", "lab_ap_vitd_high"' in bp and "setting_lab_ap_vitd_table" in st and "setting_lab_ap_vitd_high" in st
    p = la.protocol(lambda k, d=None: {"lab_ap_vitd_table": "on"}.get(k, ""))
    assert la.vitd_table_on(p) and p["lab_ap_vitd_high"] == 100.0 and p["lab_ap_vitd_low"] == 30.0
