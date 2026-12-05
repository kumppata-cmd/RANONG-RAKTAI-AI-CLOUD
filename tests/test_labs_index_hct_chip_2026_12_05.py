"""5 ธ.ค. 2569 (แพทย์อนุมัติ) — การ์ดหน้ารวม Lab แสดง Hct (ค่าที่วัดจริงล่าสุด) · Hb/ตัวนับ Hb <10/Anemia Center ไม่เปลี่ยน"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def test_card_has_hct_chip_and_hb_logic_untouched():
    page = _src("hd_module/templates/hd_labs_index.html")
    assert "${chipDated(hbChip(p.hb),p.hb_date)}${hctChip(p.hct)}${chipDated(kChip(p.k),p.k_date)}${chipDated(ktvChip(p.ktv),p.ktv_date)}" in page
    assert "if(v===undefined) return '';" in page                               # โหมดดูย้อนหลังไม่มี Hct → ไม่แสดงป้ายหลอก
    assert "const hbLow = _patients.filter(p=>p.hb && p.hb < 10).length;" in page   # ตัวนับใช้ Hb ที่วัดจริงเหมือนเดิม
    assert "hct/3" not in page and "hct / 3" not in page                        # หน้ารวมไม่แปลงค่า


def test_api_returns_latest_measured_hct_without_changing_hb_source():
    bp = _src("hd_module/blueprint.py")
    block = bp[bp.index('@hd_bp.route("/patients/with-lab-summary"'):bp.index('@hd_bp.route("/labs/snapshot"')]
    assert "SELECT lab_date, hb, k, ktv FROM hd_labs" in block                   # แถวล่าสุดยังใช้กำหนดวันที่ Lab ล่าสุด + ทางสำรอง
    assert "_latest_measured_labs(cur, [r[12] for r in rows])" in block          # Hb/K/KtV = ค่าวัดจริงล่าสุดของแต่ละตัว
    helper = bp[bp.index("def _latest_measured_labs("):bp.index('@hd_bp.route("/patients/with-lab-summary"')]
    for col in ("hb", "k", "ktv"):
        assert f"AND {col} IS NOT NULL ORDER BY patient_id, lab_date DESC NULLS LAST" in helper
    assert "hct" not in helper.replace("Hct", "")                                # ไม่แปลงจาก Hct
    assert "WHERE patient_id = p.id AND hct IS NOT NULL ORDER BY lab_date DESC NULLS LAST LIMIT 1" in block
    assert '"hct": float(r[10]) if r[10] is not None else None' in block and '"hct_date"' in block
    assert block.count("NULL::NUMERIC, NULL::NUMERIC, NULL::NUMERIC, NULL::NUMERIC, NULL::DATE") == 1   # ทางสำรองมีคอลัมน์เท่ากัน
    for mod in ("anemia.py", "esa_autopilot.py"):
        assert "hct_map" not in _src("hd_module/" + mod)


def test_chip_date_suffix_only_for_older_values():
    page = _src("hd_module/templates/hd_labs_index.html")
    assert "function chipDated(html, iso){" in page and "iso.slice(5,10)" in page
    bp = _src("hd_module/blueprint.py")
    assert "(d.isoformat() if d and d != r[6] else None)" in bp                  # ค่าจากแถวล่าสุด = ไม่มีวันที่กำกับ
    assert bp.count("= _latest_measured_labs(cur,") == 2                         # API + preload ของหน้าเว็บ ใช้ตัวเดียวกัน
