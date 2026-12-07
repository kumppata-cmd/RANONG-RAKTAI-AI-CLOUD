"""7 ธ.ค. 2569 (แพทย์กำหนด CKD-MBD "ทำแบบเดียวกัน" + "ตามคำแนะนำ"): การ์ด MBD ใบเดียว ดู Ca + P + PTH ร่วมกัน
⚙️ lab_ap_mbd_table ค่าเริ่ม off = กฎเดิมทุกอย่าง"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hd_module import lab_autopilot as la  # noqa: E402

BASE = {**la.DEFAULTS, **la.TEXT_DEFAULTS}
ON = {**BASE, "lab_ap_mbd_table": "on", "lab_ap_pth_high": 600.0, "lab_ap_pth_low": 150.0, "lab_ap_binder_regimen": "CABIN",
      "lab_ap_binder_nonca_regimen": "NONCA", "lab_ap_binder_advice": "ADV", "lab_ap_pth_regimen": "PTHREG"}


def mbd(ph, ca, pth, p=ON, alb=4.0):
    return [x for x in la.evaluate({"phos": ph, "ca": ca, "pth": pth, "albumin": alb}, p) if x["domain"] == "mbd"]


def one(ph, ca, pth, **kw):
    r = mbd(ph, ca, pth, **kw)
    assert len(r) == 1, r
    return r[0]["action"], r[0]["proposed"].split("\n")


def test_switch_default_off_keeps_old_rule():
    assert la.TEXT_DEFAULTS["lab_ap_mbd_table"] == "off" and not la.mbd_table_on(BASE)
    old = mbd(6.5, 10.6, 900, p=BASE)
    assert [x["action"] for x in old] == ["binder_up", "ca_review", "pth_treat"]          # กฎเดิม: แยก 3 ใบ
    assert old[0]["proposed"] == BASE["lab_ap_binder_regimen"] and "vascular" not in old[0]["rationale"]
    assert mbd(5.0, 9.8, 300, p=BASE) == []                                               # กฎเดิมไม่เตือน Ca 9.5–10.2


def test_always_single_card_and_normal_is_silent():
    assert mbd(5.0, 9.0, 300) == [] and mbd(None, None, None) == []
    for ph in (2.0, 5.0, 6.5, 7.5):
        for ca in (8.0, 9.0, 9.8, 10.6):
            for pth in (100, 300, 900):
                assert len(mbd(ph, ca, pth)) <= 1


def test_high_p_calcium_binder_only_when_ca_and_pth_allow():
    a, L = one(6.5, 9.0, 300)
    assert a == "binder_up" and L == ["CABIN", "ADV"]
    for ca, pth in ((9.8, 300), (10.6, 300), (9.0, 100)):                                  # Ca > 9.5 / Ca สูง / PTH ต่ำ
        a, L = one(6.5, ca, pth)
        assert a == "binder_up" and L[0] == "NONCA" and "ลด/หยุด calcium-based binder" in L[1] and L[-1] == "ADV"
        assert "CABIN" not in L
    assert "hold/ลด active vitamin D" in one(6.5, 10.6, 300)[1][1]


def test_high_p_with_high_pth_holds_active_vitd_above_6():
    a, L = one(6.5, 9.0, 900)
    assert a == "binder_up" and any("hold active vitamin D จนกว่า P ≤ 6" in x for x in L) and "PTHREG" not in L
    a, L = one(5.8, 9.0, 900)
    assert any("แก้ฟอสเฟตก่อน" in x for x in L) and not any("hold active vitamin D" in x for x in L)


def test_very_high_p_adds_dialysis_review_and_no_aluminium():
    a, L = one(7.5, 9.0, 300)
    assert any("P > 7" in x and "adequacy" in x for x in L)
    assert not any("alumin" in x.lower() or "อะลูมิ" in x for x in L)                      # แพทย์เลือก: ไม่ใส่ aluminum rescue
    assert not any("P > 7" in x for x in one(7.0, 9.0, 300)[1])


def test_calcium_rows():
    a, L = one(5.0, 10.6, 300)
    assert a == "ca_review" and "ลด/หยุด calcium-based binder และ hold/ลด active vitamin D" == L[0] and any("dialysate Ca 1.5–2.0" in x for x in L)
    a, L = one(5.0, 9.8, 300)
    assert a == "ca_review" and "เปลี่ยนเป็น non-calcium binder" in L[0] and not any("dialysate" in x for x in L)
    assert mbd(5.0, 9.5, 300) == []                                                        # 9.5 พอดี = ในเป้า
    a, L = one(5.0, 8.0, 300)
    assert a == "ca_review" and "ประเมินอาการ" in L[0] and "ไม่ใช้ calcium binder เพื่อแก้ Ca อย่างเดียว" in L[0]
    a, L = one(6.5, 8.0, 300)
    assert a == "binder_up" and L[0] == "CABIN" and any("Ca ต่ำร่วม" in x for x in L)


def test_pth_rows():
    assert one(5.0, 9.0, 900) == ("pth_treat", ["PTHREG"])
    for ca in (9.8, 10.6):
        a, L = one(5.0, ca, 900)
        assert a == "pth_treat" and L[0].startswith("Cinacalcet 25 mg") and "PTHREG" not in L
    a, L = one(5.0, 9.0, 100)
    assert a == "vitd_active_hold" and any("เลี่ยง calcium-based binder" in x for x in L)
    assert mbd(5.0, 9.0, 600) == [] and mbd(5.0, 9.0, 150) == []                            # ขอบเกณฑ์ = ไม่เตือน
    assert one(2.0, 9.0, 300) == ("binder_hold", ["ลด/งด phosphate binder + ประเมินภาวะทุพโภชนาการ"])


def test_albumin_correction_used():
    assert mbd(5.0, 9.2, 300, alb=4.0) == []
    a, L = one(5.0, 9.2, 300, alb=3.0)                                                     # corr = 10.0 → 9.5–10.2
    assert a == "ca_review"


def test_card_text_and_other_domains():
    r = mbd(6.5, 9.8, 300)[0]
    assert "vascular calcification" in r["rationale"] and "P 6.5" in r["trigger_text"] and r["action"] in la.ACTION_TH
    labs = {"ferritin": 150, "tsat": 15, "phos": 6.5, "ca": 9.8, "pth": 900, "vitd": 12, "antihbs": 2, "hbsag": "negative", "albumin": 4.0}
    a = [x for x in la.evaluate(labs, BASE) if x["domain"] != "mbd"]
    b = [x for x in la.evaluate(labs, {**BASE, "lab_ap_mbd_table": "on"}) if x["domain"] != "mbd"]
    assert a == b and len(a) >= 3


def test_settings_wired():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    bp = open(os.path.join(root, "hd_module/blueprint.py"), encoding="utf-8").read()
    st = open(os.path.join(root, "hd_module/templates/hd_settings.html"), encoding="utf-8").read()
    assert '"lab_ap_mbd_table", "lab_ap_binder_nonca_regimen", "lab_ap_binder_advice"' in bp
    for k in ("lab_ap_mbd_table", "lab_ap_binder_nonca_regimen", "lab_ap_binder_advice"):
        assert k in st
    p = la.protocol(lambda k, d=None: {"lab_ap_mbd_table": "on", "lab_ap_pth_low": "150"}.get(k, ""))
    assert la.mbd_table_on(p) and p["lab_ap_pth_low"] == 150.0 and p["lab_ap_ca_target_high"] == 9.5
