"""7 ธ.ค. 2569 (แพทย์กำหนด — anti-HBs < 10: Engerix-B 40 mcg เดือน 0, 1, 2, 6 · "ที่เหลือตามคำแนะนำ")
⚙️ lab_ap_hbv_table ค่าเริ่ม off = กฎเดิมทุกอย่าง"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hd_module import lab_autopilot as la  # noqa: E402

BASE = {**la.DEFAULTS, **la.TEXT_DEFAULTS, "lab_ap_hbv_regimen": "BOOST", "lab_ap_hbv_series_regimen": "SERIES"}
ON = {**BASE, "lab_ap_hbv_table": "on"}
NEG = {"hbsag": "negative", "antihbs": 3}


def hbv(labs, ctx=None, p=ON):
    r = [x for x in la.evaluate(labs, p, ctx or {}) if x["domain"] == "hbv"]
    assert len(r) <= 1
    return (r[0]["action"], r[0]["proposed"].split("\n"), r[0]["rationale"]) if r else None


def test_switch_default_off_keeps_old_rule():
    assert la.TEXT_DEFAULTS["lab_ap_hbv_table"] == "off" and not la.hbv_table_on(BASE)
    assert hbv(NEG, {"antihbc_pos": True, "hbv_doses": 8}, BASE)[:2] == ("hbv_booster", ["BOOST"])     # กฎเดิม: booster ทุกราย
    assert hbv({"antihbs": 3}, {}, BASE) is None                                                       # กฎเดิม: ไม่มี HBsAg = เงียบ


def test_hbsag_positive_path_unchanged():
    a = hbv({"hbsag": "positive", "antihbs": 3}, {}, ON)
    b = hbv({"hbsag": "positive", "antihbs": 3}, {}, BASE)
    assert a == b and a[0] == "hbsag_pos"
    assert hbv({"hbsag": "positive", "antihbs": 3}, {"prev_hbsag_pos": True}) is None                   # ไม่เสนอวัคซีนให้ผู้ป่วย HBV


def test_antihbc_positive_orders_dna_not_vaccine():
    a, L, why = hbv(NEG, {"antihbc_pos": True, "hbv_doses": 0})
    assert a == "hbv_review" and "HBV DNA" in L[0] and "ยังไม่ฉีดวัคซีน" in L[0] and "SERIES" not in L and "BOOST" not in L


def test_missing_hbsag_asks_for_serology_first():
    a, L, why = hbv({"antihbs": 3})
    assert a == "hbv_review" and "ตรวจ HBsAg และ anti-HBc" in L[0] and "SERIES" not in L


def test_vaccine_pathway_by_register_history():
    a, L, why = hbv(NEG, {"antihbc_pos": False, "hbv_doses": 0})
    assert a == "hbv_vaccine" and L[0] == "SERIES" and "Primary series" in L[1] and any("ยืนยันประวัติก่อนสั่ง" in x for x in L)
    assert not any("ตรวจ anti-HBc หากยังไม่เคยตรวจ" in x for x in L) and "ไม่ต้องแยกเครื่อง" in why
    a, L, _ = hbv(NEG, {"antihbc_pos": None, "hbv_doses": None})                                       # อ่านทะเบียนไม่ได้ = ถือว่าไม่มีประวัติ
    assert a == "hbv_vaccine" and "ตรวจ anti-HBc หากยังไม่เคยตรวจ" in L
    a, L, _ = hbv(NEG, {"antihbc_pos": False, "hbv_doses": 2})
    assert a == "hbv_vaccine" and "2/4 เข็ม" in L[1]
    for d in (4, 7):
        a, L, _ = hbv(NEG, {"antihbc_pos": False, "hbv_doses": d})
        assert a == "hbv_vaccine" and L[0] == "SERIES" and L[1].startswith("Second series")
    assert all("1–2 เดือนหลังเข็มสุดท้าย" in " ".join(hbv(NEG, {"hbv_doses": d})[1]) for d in (0, 2, 4))


def test_non_responder_after_two_series_gets_no_vaccine_order():
    a, L, _ = hbv(NEG, {"antihbc_pos": False, "hbv_doses": 8})
    assert a == "hbv_review" and "non-responder" in L[0] and "ไม่สั่งวัคซีนต่อโดยอัตโนมัติ" in L[0]
    assert "SERIES" not in L and "BOOST" not in L and any("post-exposure" in x for x in L)


def test_waned_titre_gets_single_booster():
    a, L, why = hbv(NEG, {"antihbc_pos": False, "hbv_doses": 4, "prev_antihbs_ok": True})
    assert (a, L) == ("hbv_booster", ["BOOST"]) and "เคยมี anti-HBs ถึงเกณฑ์" in why
    assert hbv(NEG, {"antihbc_pos": True, "prev_antihbs_ok": True})[0] == "hbv_review"                  # anti-HBc บวกมาก่อนเสมอ


def test_threshold_and_series_size():
    assert hbv({"hbsag": "negative", "antihbs": 10}) is None and hbv({"hbsag": "negative"}) is None
    a, L, _ = hbv(NEG, {"hbv_doses": 3}, {**ON, "lab_ap_hbv_series_doses": 3.0})                        # series 3 เข็ม (ยี่ห้ออื่น)
    assert L[1].startswith("Second series")


def test_default_series_text_matches_physician_order():
    t = la.TEXT_DEFAULTS["lab_ap_hbv_series_regimen"]
    assert "Engerix-B 40 mcg IM deltoid" in t and "0, 1, 2, 6" in t and "20 mcg × 2 เข็ม" in t


def test_new_actions_labelled_and_never_synced_to_med_list():
    from hd_module import med_form as mf
    from hd_module import order_bridge as ob
    from hd_module import shadow_clone as sc
    for a in ("hbv_vaccine", "hbv_review"):
        assert a in la.ACTION_TH and a in sc.DECISION_TH and a not in mf.GROUPS_FOR_ACTION
        assert a not in open(ob.__file__, encoding="utf-8").read()


def test_other_domains_unaffected_and_settings_wired():
    labs = {"ferritin": 150, "tsat": 15, "phos": 6.5, "ca": 9.0, "pth": 300, "vitd": 12, "antihbs": 2, "hbsag": "negative", "albumin": 4.0}
    a = [x for x in la.evaluate(labs, BASE) if x["domain"] != "hbv"]
    b = [x for x in la.evaluate(labs, ON) if x["domain"] != "hbv"]
    assert a == b and len(a) >= 3
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    bp = open(os.path.join(root, "hd_module/blueprint.py"), encoding="utf-8").read()
    st = open(os.path.join(root, "hd_module/templates/hd_settings.html"), encoding="utf-8").read()
    assert '"lab_ap_hbv_table", "lab_ap_hbv_series_regimen"' in bp and "setting_lab_ap_hbv_table" in st and "'lab_ap_hbv_series_regimen'" in st
    src = open(la.__file__, encoding="utf-8").read()
    assert "SAVEPOINT sp_hbv_ctx" in src and "ROLLBACK TO SAVEPOINT sp_hbv_ctx" in src
