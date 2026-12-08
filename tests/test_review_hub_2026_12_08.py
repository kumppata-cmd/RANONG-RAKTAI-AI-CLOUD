"""8 ธ.ค. 2569 — หน้า 🩺 ทบทวนคุณภาพ: แพทย์ทบทวนรายเดือน · ตัวชี้วัดรายเดือน · บันทึกไม่ครบ (สวิตช์ค่าเริ่ม off ทั้งหมด)"""
import os
import re
from datetime import date

import pytest

from hd_module import md_review as mr
from hd_module import record_completeness as rc
from hd_module import trt_kpi as tk

ROOT = os.path.dirname(os.path.dirname(__file__))


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


@pytest.mark.parametrize("mod", [mr, tk, rc])
def test_switch_default_off(mod):
    assert mod.enabled(lambda k, d="": d) is False
    assert mod.enabled(lambda k, d="": "on") is True
    assert mod.enabled(lambda k, d="": None) is False

    def boom(k, d=""):
        raise RuntimeError("x")
    assert mod.enabled(boom) is False


def test_parse_month():
    t = date(2026, 12, 9)
    assert mr.parse_month("", t) == date(2026, 12, 1)
    assert mr.parse_month("2026-11", t) == date(2026, 11, 1)
    assert mr.parse_month("2025-12", t) == date(2025, 12, 1)
    for bad in ("2027-01", "2025-11", "abc", "2026-13"):
        with pytest.raises(ValueError):
            mr.parse_month(bad, t)
    assert mr.month_end(date(2026, 12, 1)) == date(2027, 1, 1)
    assert mr.month_end(date(2026, 2, 1)) == date(2026, 3, 1)


def test_validate_review():
    ok = {k: "ok" for k in mr.ITEM_KEYS}
    clean, err = mr.validate({"items": ok, "dw_dir": "low", "note": " x " * 400})
    assert err is None and clean["dw_dir"] is None and len(clean["note"]) <= 500     # DW ปกติ → ไม่เก็บทิศทาง
    bad = dict(ok, dw="x")
    assert mr.validate({"items": bad})[1]                                             # DW ผิดปกติ ต้องบอกทิศทาง
    assert mr.validate({"items": bad, "dw_dir": "sideways"})[1]
    assert mr.validate({"items": bad, "dw_dir": "high"})[0]["dw_dir"] == "high"
    assert mr.validate({"items": {k: "ok" for k in mr.ITEM_KEYS[:-1]}})[1]            # ต้องครบทุกหัวข้อ
    assert mr.validate({"items": dict(ok, general="maybe")})[1]
    assert mr.validate({})[1] and mr.validate(None)[1]


def test_md_review_never_touches_orders_or_line():
    src = _read("hd_module", "md_review.py")
    assert "DELETE" not in src and "push" not in src.lower().replace("push_fn", "")
    assert "UPDATE hd_patient_mapping" not in src and "UPDATE hd_sessions" not in src
    assert "no_complication" not in "".join(mr.COMP_TH)                               # ช่อง "ไม่มี" ไม่นับเป็นเหตุ


def test_parse_kv_and_cutoffs():
    assert tk.parse_kv("hb_low=9.5, PHOS_HIGH = 6 ; junk, x=abc, ktv_low=-1", allowed=set(tk.CUTOFFS), lo=0.01) == {"hb_low": 9.5, "phos_high": 6.0}
    c = tk.cutoffs("hb_low=9.5, nope=3")
    assert c["hb_low"] == 9.5 and c["hb_high"] == tk.CUTOFFS["hb_high"] and "nope" not in c
    assert tk.cutoffs(None) == tk.CUTOFFS and tk.cutoffs("") == tk.CUTOFFS
    assert tk.parse_kv("q_ktv=150", lo=0, hi=100) == {}


def test_cell_never_invents_zero():
    assert tk.cell(0, 0) is None and tk.cell(3, None) is None
    assert tk.cell(1, 4) == {"num": 1, "den": 4, "pct": 25.0}
    assert tk.cell(0, 4)["pct"] == 0.0


def test_month_cells_rolling_mean_and_windows():
    c = tk.cutoffs()
    m, nxt = date(2026, 12, 1), date(2027, 1, 1)
    labs = {1: [(date(2026, 10, 5), {"hb": 9.0, "phos": 7.0}), (date(2026, 12, 5), {"hb": 12.0, "phos": 5.0})],     # เฉลี่ย Hb 10.5 · P 6.0
            2: [(date(2026, 8, 30), {"hb": 8.0, "pth": 700.0})],                                                  # Hb เก่าเกิน 3 เดือน · PTH ยังอยู่ใน 6 เดือน
            3: [(date(2026, 12, 1), {"hb": 14.0, "hbsag": "Negative", "antihcv": "Negative"})]}
    out = tk.month_cells(c, {1, 2, 3}, {1, 2, 3}, labs, m, nxt)
    assert out["q_hb_low"] == {"num": 0, "den": 2, "pct": 0.0}
    assert out["q_hb_high"]["num"] == 1
    assert out["q_phos"] == {"num": 1, "den": 1, "pct": 100.0}
    assert out["q_pth"] is None                                 # ค่าเฉลี่ย 3 เดือนไม่มี PTH → ว่าง
    assert out["p_pth"] == {"num": 1, "den": 3, "pct": 33.3}    # แต่นับว่าตรวจภายใน 6 เดือน
    assert out["p_viral"]["num"] == 1 and out["p_routine"]["num"] == 0
    assert out["q_ktv"] is None
    labs[3].append((date(2026, 12, 2), {"hb": 42.0}))             # ค่าน่าสงสัย (น่าจะเป็น Hct) ไม่นำมาคิด
    assert tk.month_cells(c, {3}, {3}, labs, m, nxt)["q_hb_high"] == {"num": 1, "den": 1, "pct": 100.0}


def test_access_kind():
    assert tk.access_kind("AVF Lt") == "avf" and tk.access_kind("AV graft") == "avg" and tk.access_kind("Perm cath") == "cath"
    assert tk.access_kind("") is None and tk.access_kind(None) is None and tk.access_kind("???") is None


def test_indicators_have_no_default_targets_and_flag_missing_sources():
    inds = tk.indicators(tk.cutoffs())
    keys = [i["key"] for i in inds]
    assert len(keys) == len(set(keys)) and {i["group"] for i in inds} == {"process", "quality", "outcome"}
    assert all("target" not in i for i in inds)
    assert {i["key"] for i in inds if i.get("nodata")} == {"p_ecg", "p_cxr", "o_admit"}
    assert "10" in [i for i in inds if i["key"] == "q_hb_low"][0]["label"]
    src = _read("hd_module", "trt_kpi.py")
    assert not re.search(r"\b(INSERT|UPDATE|DELETE)\b", src)


def test_missing_rules():
    full = dict(pre_weight=60, post_weight=58, uf_goal=2, actual_uf=2, has_pre_bp=True, has_post_bp=True, ws=True, comp_touched=True,
                on_esa=True, esa_given=False)
    assert rc.missing(full) == []                                                       # ESA งด (False) = บันทึกแล้ว
    assert rc.missing(dict(full, esa_given=None)) == ["esa"]
    assert rc.missing(dict(full, esa_given=None, on_esa=False)) == []
    assert rc.missing(dict(full, ws=False, comp_touched=False)) == ["worksheet"]
    assert rc.missing(dict(full, comp_touched=False)) == ["complication"]
    assert rc.missing(dict(full, ws=None, comp_touched=False)) == []                    # อ่าน Work Sheet ไม่ได้ → ไม่ตัดสิน
    assert rc.missing(dict(full, uf_goal=0)) == []                                      # 0 คือค่าที่กรอกแล้ว
    assert rc.missing(dict(full, post_weight=None, has_post_bp=False)) == ["post_weight", "post_bp"]
    src = _read("hd_module", "record_completeness.py")
    assert not re.search(r"\b(INSERT|UPDATE|DELETE)\b", src) and "comp_no_complication" in rc.COMP_COLS


def test_wiring():
    bp = _read("hd_module", "blueprint.py")
    for key in ("md_review", "trt_kpi", "trt_kpi_cutoffs", "trt_kpi_targets", "record_completeness"):
        assert f'"{key}"' in bp
        assert f'id="setting_{key}"' in _read("hd_module", "templates", "hd_settings.html")
    assert bp.count('return jsonify({"enabled": False})') >= 3
    i = bp.index('@hd_bp.route("/md-review", methods=["POST"])')
    assert '@require_role("physician", "admin")' in bp[i:i + 120]                        # พยาบาลบันทึกแทนแพทย์ไม่ได้
    assert '@hd_web.route("/review")' in bp
    assert 'href="/hd/review"' in _read("hd_module", "templates", "hd_base.html")
    page = _read("hd_module", "templates", "hd_review.html")
    for api in ("/hd/api/v1/md-review", "/hd/api/v1/kpi/trt", "/hd/api/v1/records/incomplete"):
        assert api in page
    srv = _read("server.py")
    assert "md_review" not in srv and "trt_kpi" not in srv                               # ไม่แตะ server.py
