"""5 ธ.ค. 2569 (แพทย์อนุมัติ) — หน้า Lab รายคน: Hct ที่นำเข้าแล้วมองไม่เห็น (ไม่มีคอลัมน์/ไม่มีกราฟ) + แสดง Hb ↔ Hct คู่กัน
ค่าประมาณคำนวณตอนแสดงเท่านั้น มีเครื่องหมาย ≈ · ไม่บันทึก · โมดูลตัดสินใจ (Anemia/ESA/ตัวชี้วัด) ไม่ถูกแตะ"""
import os
import re
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGE = open(os.path.join(ROOT, "hd_module", "templates", "hd_labs.html"), encoding="utf-8").read()


def test_history_table_has_hct_column_and_matching_cell_count():
    head = re.search(r"<thead><tr>(.*?)</tr></thead>", PAGE).group(1)
    ths = re.findall(r"<th>(.*?)</th>", head)
    assert ths[9:11] == ["Hb", "Hct"] and len(ths) == 18
    assert 'colspan="18"' in PAGE and 'colspan="16"' in PAGE and 'colspan="17"' not in PAGE and 'colspan="15"' not in PAGE
    row = re.search(r"return'<tr><td>'\+l\.date\+'</td>'\+srcTag\+cell\('bun'\)(.*?)</tr>';", PAGE).group(0)
    assert row.count("cell(") + row.count("hbHctCell(") + 1 + 2 == 18          # +1 HBsAg, +2 วันที่/ที่มา
    assert "'albumin','hemoglobin','hematocrit','plt'" in PAGE                  # แถวที่มีแต่ Hct ไม่ถูกยุบเป็น "ค่าอื่น"
    assert "OTHER_LABEL={tsat:" in PAGE


def test_hct_trend_button_and_estimate_legend():
    assert "drawTrend('hematocrit','Hct','%')" in PAGE and "const pts = trendPts(key);" in PAGE
    assert "จุดโปร่งขอบส้ม (≈) = ค่าประมาณ" in PAGE


def test_estimates_are_display_only_and_marked():
    block = PAGE[PAGE.index("function hbHctEst"):PAGE.index("function drawTrend")]
    assert "row.hematocrit/3" in block and "row.hemoglobin*3" in block and "≈" in block and "ไม่ใช่ค่าที่วัดจริง" in block
    assert "hdFetch" not in block and "fetch(" not in block                     # ไม่ส่งค่าประมาณกลับไปบันทึก
    save = PAGE[PAGE.index("hemoglobin:num('lHb')"):][:200]
    assert "hematocrit:num('lHct')" in save                                     # ฟอร์มบันทึกยังส่งเฉพาะค่าที่กรอกจริง
    for mod in ("anemia.py", "esa_autopilot.py", "quality_report.py", "lab_guard.py"):
        src = open(os.path.join(ROOT, "hd_module", mod), encoding="utf-8").read()
        assert "hbHctEst" not in src and "/ 3.0  # hct" not in src


def test_helpers_behave(tmp_path):
    if not shutil.which("node"):
        pytest.skip("ไม่มี node ในเครื่องนี้")
    js = tmp_path / "t.js"
    i, j = PAGE.index("function hbHctEst"), PAGE.index("function drawTrend")
    js.write_text("let _labHistory=[{date:'2026-10-01',hematocrit:30},{date:'2026-11-02',hemoglobin:8.6},{date:'2026-11-14'},{date:'2026-12-01',hematocrit:24,hemoglobin:8.1}];\n"
                  "const flagClass=()=>'';\n" + PAGE[i:j] +
                  "\nconsole.log(JSON.stringify([trendPts('hematocrit'),trendPts('hemoglobin'),hbHctEst({hemoglobin:9,hematocrit:20},'hemoglobin'),hbHctCell(_labHistory[2],'hematocrit')]));",
                  encoding="utf-8")
    out = subprocess.run(["node", str(js)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    import json
    hct, hb, both, empty = json.loads(out.stdout)
    assert hct == [{"d": "2026-10-01", "v": 30}, {"d": "2026-11-02", "v": 25.8, "est": True}, {"d": "2026-12-01", "v": 24}]
    assert hb == [{"d": "2026-10-01", "v": 10, "est": True}, {"d": "2026-11-02", "v": 8.6}, {"d": "2026-12-01", "v": 8.1}]
    assert both is None and empty == "<td>—</td>"                               # มีค่าวัดจริง = ไม่ประมาณทับ
