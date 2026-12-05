"""5 ธ.ค. 2569 (แพทย์อนุมัติ) — การ์ดหน้ารวม Lab แสดง Hct (ค่าที่วัดจริงล่าสุด) · Hb/ตัวนับ Hb <10/Anemia Center ไม่เปลี่ยน"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def test_card_has_hct_chip_and_hb_logic_untouched():
    page = _src("hd_module/templates/hd_labs_index.html")
    assert "${hbChip(p.hb)}${hctChip(p.hct)}${kChip(p.k)}${ktvChip(p.ktv)}" in page
    assert "if(v===undefined) return '';" in page                               # โหมดดูย้อนหลังไม่มี Hct → ไม่แสดงป้ายหลอก
    assert "const hbLow = _patients.filter(p=>p.hb && p.hb < 10).length;" in page   # ตัวนับใช้ Hb ที่วัดจริงเหมือนเดิม
    assert "hct/3" not in page and "hct / 3" not in page                        # หน้ารวมไม่แปลงค่า


def test_api_returns_latest_measured_hct_without_changing_hb_source():
    bp = _src("hd_module/blueprint.py")
    block = bp[bp.index('@hd_bp.route("/patients/with-lab-summary"'):bp.index('@hd_bp.route("/labs/snapshot"')]
    assert "SELECT lab_date, hb, k, ktv FROM hd_labs" in block                   # Hb/K/KtV ยังมาจากแถวล่าสุดเหมือนเดิม
    assert "WHERE patient_id = p.id AND hct IS NOT NULL ORDER BY lab_date DESC NULLS LAST LIMIT 1" in block
    assert '"hct": float(r[10]) if r[10] is not None else None' in block and '"hct_date"' in block
    assert block.count("NULL::NUMERIC, NULL::NUMERIC, NULL::NUMERIC, NULL::NUMERIC, NULL::DATE") == 1   # ทางสำรองมีคอลัมน์เท่ากัน
    for mod in ("anemia.py", "esa_autopilot.py"):
        assert "hct_map" not in _src("hd_module/" + mod)
