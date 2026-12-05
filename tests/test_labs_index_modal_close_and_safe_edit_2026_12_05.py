"""5 ธ.ค. 2569 (แพทย์แจ้ง) — หน้า Lab ผลเลือด: กล่อง "แก้ไขข้อมูลคนไข้" กดบันทึก/ยกเลิกแล้วปิดไม่ได้
สาเหตุ: หน้านี้ประกาศ closeModal (ลบคลาส open) ใน block content แต่แม่แบบหลักประกาศ closeModal (ลบคลาส show) ทีหลัง → ทับ
พบเพิ่ม: กล่องเปิดมาด้วย Hospital HN ว่าง แล้วกดบันทึก = เขียนค่าว่างทับค่าจริง → ส่งเฉพาะช่องที่แก้จริง"""
import json
import os
import re
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


PAGE = _src("hd_module/templates/hd_labs_index.html")


def test_page_does_not_reuse_the_base_template_close_function():
    base = _src("hd_module/templates/hd_base.html")
    assert "function closeModal(id){ document.getElementById(id).classList.remove('show'); }" in base
    assert base.index("{% block content %}") < base.index("function closeModal(id)")      # แม่แบบประกาศทีหลัง = ทับของหน้า
    assert not re.search(r"(?<!labs)closeModal\(", PAGE.replace("labsCloseModal(", ""))
    assert "function labsCloseModal(id){ document.getElementById(id).classList.remove('open'); }" in PAGE
    assert PAGE.count("labsCloseModal(") == 9 and ".modal-bg.open{display:flex}" in PAGE


def test_no_other_page_has_the_same_conflict():
    tdir = os.path.join(ROOT, "hd_module", "templates")
    for fn in os.listdir(tdir):
        if fn.endswith(".html") and fn != "hd_base.html":
            txt = _src(os.path.join("hd_module", "templates", fn))
            if "function closeModal(" in txt:
                assert "classList.remove('show')" in txt, fn


def test_list_carries_real_values_for_the_edit_dialog():
    bp = _src("hd_module/blueprint.py")
    block = bp[bp.index('@hd_bp.route("/patients/with-lab-summary"'):bp.index('@hd_bp.route("/labs/snapshot"')]
    assert '"hospital_hn": r[13] or "", "dry_weight": float(r[14]) if r[14] is not None else None' in block
    assert "hospital_hn, dry_weight, default_shift FROM hd_patient_mapping WHERE is_active = TRUE" in bp
    assert "default_shift: p.shift||null, hospital_hn: p.hosp_hn||'', dry_weight: p.dw==null?null:p.dw," in PAGE


def test_submit_sends_only_changed_fields(tmp_path):
    if not shutil.which("node"):
        pytest.skip("ไม่มี node ในเครื่องนี้")
    i, j = PAGE.index("let _editOrig = null;"), PAGE.index("/* ── Deactivate")
    js = tmp_path / "t.js"
    js.write_text("""
const els = {}; const sent = []; let closed = 0, reloaded = 0, alerts = [];
const mk = () => { let v = ''; return {get value(){ return v; }, set value(x){ v = String(x); }, classList:{add(){}, remove(){}}}; };   // เหมือน <input>: ค่าเป็นข้อความเสมอ
const document = {getElementById: id => (els[id] = els[id] || mk())};
const alert = m => alerts.push(m);
const labsCloseModal = () => { closed++; };
const loadPatients = () => { reloaded++; };
const hdFetch = (u, o) => { sent.push(JSON.parse(o.body)); return Promise.resolve({json: () => Promise.resolve({ok:true})}); };
""" + PAGE[i:j] + """
(async () => {
  openEdit('90001', 'ก', '', 'AVF', 'จ/ศ', '', 'evening');           // รายการไม่มี Hospital HN / DW
  submitEdit(); await null; await null;
  const r1 = {sent: sent.length, closed};
  openEdit('90001', 'ก', '00012345', 'AVF', 'จ/ศ', 48.5, 'evening');
  document.getElementById('editSched').value = 'อ/พฤ/ส';
  submitEdit(); await new Promise(r => setTimeout(r, 5));
  const r2 = sent.slice();
  openEdit('90001', 'ก', '00012345', 'AVF', 'จ/ศ', 48.5, 'evening');
  document.getElementById('editDW').value = '49';
  document.getElementById('editName').value = '';
  submitEdit(); await new Promise(r => setTimeout(r, 5));
  console.log(JSON.stringify({r1, r2, n: sent.length, alerts, reloaded}));
})();
""", encoding="utf-8")
    out = subprocess.run(["node", str(js)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    r = json.loads(out.stdout)
    assert r["r1"] == {"sent": 0, "closed": 1}                                  # ไม่แก้อะไร = ไม่ส่ง · ปิดกล่อง
    assert r["r2"] == [{"schedule_days": "อ/พฤ/ส"}]                              # ส่งเฉพาะช่องที่แก้ — ไม่มี hospital_hn
    assert r["n"] == 1 and r["alerts"] == ["ชื่อ-สกุลเว้นว่างไม่ได้"] and r["reloaded"] == 1
