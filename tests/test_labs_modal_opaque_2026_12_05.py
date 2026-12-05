"""5 ธ.ค. 2569 — กล่อง "นำเข้าผล Lab จาก Excel" (และกล่องอื่นในหน้า Lab) โปร่งใสจนอ่านไม่ออก
สาเหตุ: ใช้ตัวแปรสี --card-bg ที่ธีมไม่ได้กำหนด → พื้นหลังกล่องไม่มีสี"""
import os
import re

T = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hd_module", "templates")


def test_labs_modal_uses_a_colour_the_theme_defines():
    page = open(os.path.join(T, "hd_labs_index.html"), encoding="utf-8").read()
    base = open(os.path.join(T, "hd_base.html"), encoding="utf-8").read()
    rule = re.search(r"\n\.modal\{([^}]*)\}", page).group(1)
    assert "background:var(--bg-card,#fff)" in rule and "--card-bg" not in rule
    assert re.search(r"--bg-card\s*:", base)                      # ธีมกำหนดตัวแปรนี้จริง (สว่าง + มืด)
    assert base.count("--bg-card:") >= 2
