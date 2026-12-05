"""6 ธ.ค. 2569 (แพทย์ขอ) — หน้า Serology ทั้งหน่วยอ่านยาก
- ผลบวก HBsAg/HCV/HIV = แดงหนา · ผลปกติ = น้ำเงินหนา · Anti-HBs บวก = มีภูมิ (น้ำเงิน) ลบ = ยังไม่มีภูมิ (ส้ม)
- การ์ดสรุป: ผลปกติ / ผิดปกติ / รอฉีดวัคซีน / ผลยังไม่ครบ (กดเพื่อกรอง)
- ข้อความแจ้งเตือนแบบ 'error' เดิมไม่มีพื้นหลัง → ตัวหนังสือขาวอ่านไม่ออก (21 จุดใน 7 หน้า)"""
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


PAGE = _src("hd_module/templates/hd_serology.html")
BASE = _src("hd_module/templates/hd_base.html")


def test_error_toast_has_a_background():
    assert ".toast-danger, .toast-error { background: var(--danger); }" in BASE
    assert "(type==='danger'||type==='error')?'🚨 '" in BASE
    tdir = os.path.join(ROOT, "hd_module", "templates")
    types = set()
    for fn in os.listdir(tdir):
        if fn.endswith(".html"):
            types |= set(re.findall(r"showToast\([^()]*?,\s*'([a-z]+)'\s*[,)]", _src("hd_module/templates/" + fn)))
    for t in types:                                   # ทุกชนิดที่หน้าต่าง ๆ เรียกใช้ ต้องมีสีพื้น
        assert re.search(r"\.toast-" + t + r"\b[^{]*\{ background", BASE), t


def test_colours_and_summary_markup():
    assert ".sr-v.bad{color:#c81e1e}" in PAGE and ".sr-v.ok{color:#1d4ed8}" in PAGE and ".sr-v.warn{color:#c2410c}" in PAGE
    assert ".sr-v{font-size:1.2rem;font-weight:900" in PAGE
    assert '<div class="sr-sum" id="srSum"></div>' in PAGE
    for label in ("'ผลปกติ'", "'ผิดปกติ'", "'รอฉีดวัคซีน'", "'ผลยังไม่ครบ'"):
        assert label in PAGE
    assert "ไม่ส่งออก LINE" in PAGE                      # ข้อความกำกับ Anti-HIV ยังอยู่


def _run(tmp_path, body):
    if not shutil.which("node"):
        pytest.skip("ไม่มี node ในเครื่องนี้")
    i, j = PAGE.index("const G_LABEL = {"), PAGE.index("function srLoad(){")
    js = tmp_path / "t.js"
    js.write_text("const els = {}; const document = {getElementById: id => (els[id] = els[id] || {innerHTML: ''})};\n"
                  + PAGE[i:j] + "\n" + body, encoding="utf-8")
    out = subprocess.run(["node", str(js)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


PTS = """[
 {hn:'1', name:'ก', hbsag:'negative', antihbs:'positive', antihcv:'negative', antihiv:'negative', groups:[]},
 {hn:'2', name:'ข', hbsag:'positive', antihbs:'negative', antihcv:'negative', antihiv:'negative', groups:['hbsag_pos']},
 {hn:'3', name:'ค', hbsag:'negative', antihbs:'negative', antihcv:'negative', antihiv:'negative', groups:['no_immunity']},
 {hn:'4', name:'ง', hbsag:'negative', antihbs:null, antihcv:'negative', antihiv:null, groups:['no_immunity']},
 {hn:'5', name:'จ', hbsag:null, antihbs:null, antihcv:null, antihiv:null, groups:['no_immunity','never_tested']},
 {hn:'6', name:'ฉ', hbsag:'negative', antihbs:null, antihcv:null, antihiv:'positive', groups:['antihiv_pos','no_immunity']},
 {hn:'7', name:'ช', hbsag:'negative', antihbs:'negative', antihcv:'positive', antihiv:null, groups:['antihcv_pos','no_immunity']}]"""


def test_classification_and_counts(tmp_path):
    r = _run(tmp_path, "const P = " + PTS + """;
_srData = {patients: P, counts: {total: 7}}; srRender();
const num = k => (els.srSum.innerHTML.split("srSetFilter(\\'" + k + "\\')")[1] || '').match(/class="n">(\\d+)</)[1];
const cls = P.map(p => { const c = srClass(p); return c.main + (c.vaccine ? '+v' : ''); });
srSetFilter('x_abnormal'); const ab = (els.srBody.innerHTML.match(/<tr>/g) || []).length;
srSetFilter('x_vaccine'); const vac = (els.srBody.innerHTML.match(/<tr>/g) || []).length;
srSetFilter('hbsag_pos'); const old = (els.srBody.innerHTML.match(/<tr>/g) || []).length;
srSetFilter(''); const all = (els.srBody.innerHTML.match(/<tr>/g) || []).length;
console.log(JSON.stringify({cls, n: [num('x_normal'), num('x_abnormal'), num('x_vaccine'), num('x_incomplete')], ab, vac, old, all}));""")
    assert r["cls"] == ["normal", "abnormal", "normal+v", "incomplete", "incomplete", "abnormal", "abnormal+v"]
    assert r["n"] == ["2", "3", "2", "2"]             # ปกติ + ผิดปกติ + ยังไม่ครบ = 7 ราย · วัคซีนนับแยก
    assert (r["ab"], r["vac"], r["old"], r["all"]) == (3, 2, 1, 7)      # ตัวกรองเดิม (หมวด) ยังใช้ได้


def test_cells(tmp_path):
    r = _run(tmp_path, """console.log(JSON.stringify({
  a: srCell('positive', '2026-11-22', 'hbsag'), b: srCell('negative', '2026-11-22', 'antihcv'), c: srCell('positive', 'd', 'antihiv'),
  d: srCell('positive', 'd', 'antihbs'), e: srCell('negative', 'd', 'antihbs'), f: srCell(null, null, 'hbsag'), g: srCell(undefined, null, 'antihbs')}));""")
    assert 'class="sr-v bad">+<small>บวก' in r["a"] and "2026-11-22" in r["a"]
    assert 'class="sr-v ok">−<small>ปกติ' in r["b"]
    assert 'class="sr-v bad"' in r["c"]
    assert 'class="sr-v ok">+<small>มีภูมิ' in r["d"]            # Anti-HBs บวก = ดี ไม่ใช่สีแดง
    assert 'class="sr-v warn">−<small>ยังไม่มีภูมิ' in r["e"]
    assert 'class="sr-v unk">?' in r["f"] and 'class="sr-v unk">?' in r["g"]
