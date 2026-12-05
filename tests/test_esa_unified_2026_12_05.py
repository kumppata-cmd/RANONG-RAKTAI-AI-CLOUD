"""5 ธ.ค. 2569 (แพทย์อนุมัติ) — ESA ระบบเดียวทั้งระบบ
- พจนานุกรมกลาง hd_module/esa_catalog.py: รหัส → ชื่อยา (E4 Epiao · H4 Hemax · HM Hema-plus · hypercrit · eposis · H4+H10)
- ขนาดยา: รูปแบบพยาบาล "8000ū 2time/wk" = ครั้งละ 4000 × 2 · เก็บ "4000 IU x2/สัปดาห์" (ตัวเลขแรก = ต่อครั้ง ตามที่ Autopilot อ่าน)
- กล่องแก้ไขในทะเบียนคนไข้: ไม่เขียนค่าว่างทับ ESA / ตารางฟอก / เส้นฟอก — ส่งเฉพาะช่องที่แก้
- ทะเบียน LINE ไม่เขียนทับ ESA ที่ HD มีอยู่แล้ว"""
import json
import os
import shutil
import subprocess

import pytest

from hd_module import esa_catalog as ec

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


# ── รหัสยา ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("code,brand,per", [
    ("E4", "Epiao", 4000), ("H4", "Hemax", 4000), ("HM", "Hema-plus", 4000), ("hm", "Hema-plus", 4000),
    ("H10", "Hemax", 10000), ("hypercrit", "Hypercrit", 4000), ("eposis", "Eposis", 10000), ("Eposis", "Eposis", 10000),
    ("Epiao", "Epiao", 4000), ("Hema-plus", "Hema-plus", 4000), ("hema plus", "Hema-plus", 4000),
])
def test_doctor_confirmed_codes(code, brand, per):
    d = ec.resolve_drug(code)
    assert (d["brand"], d["per_injection"], d["known"], d["combo"]) == (brand, per, True, False)
    assert ec.brand_for_select(code) == brand


def test_combo_and_unknown_and_legend_rows():
    d = ec.resolve_drug("H4+H10")
    assert (d["brand"], d["combo"], d["known"], d["per_injection"]) == ("Hemax 4000+10000", True, True, None)
    assert ec.resolve_drug("Hemax 4000+10000")["brand"] == "Hemax 4000+10000"       # ค่าที่เก็บแล้ว อ่านกลับได้เหมือนเดิม
    assert ec.brand_for_select("H4+H10") == "Hemax"
    u = ec.resolve_drug("Esprogen")                                                  # ยาที่ไม่มีในพจนานุกรม → เก็บตามที่เขียน ไม่เดา
    assert (u["brand"], u["known"], u["per_injection"]) == ("Esprogen", False, None)
    assert ec.brand_for_select("Esprogen") == ""
    for junk in ("", None, "Eposis 3000………… Eposis 10000……"):
        assert ec.resolve_drug(junk)["brand"] == ""
    assert ec.normalize_code("H4+H10") == ("Hemax 4000+10000", "4000+10000 IU")
    assert ec.normalize_code("HM") == ("Hema-plus", "4000 IU")


def test_matches_line_registry_code_map():
    """ต้องตรงกับ ESA_CODE_MAP ของทะเบียนฝั่ง LINE (ไม่แก้ไฟล์นั้น — เทียบอย่างเดียว)"""
    import patient_master_registry as pmr
    for code, val in pmr.ESA_CODE_MAP.items():
        brand = val[0] if isinstance(val, (tuple, list)) else (val.get("name") or val.get("drug") or "")
        got = ec.resolve_drug(code)["brand"]
        assert got.split(" ")[0].lower().replace("-", "") == str(brand).split(" ")[0].lower().replace("-", ""), code


# ── ขนาดยา ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("text,per,pw,weekly", [
    ("8000ū 2time/wk", 4000, 2, 8000),            # รูปแบบพยาบาล: ยอดรวม/สัปดาห์ ÷ จำนวนครั้ง
    ("8000u 2time/wk", 4000, 2, 8000),
    ("4000ū 1time/wk", 4000, 1, 4000),
    ("12000 unit 3 ครั้ง/สัปดาห์", 4000, 3, 12000),
    ("4000 IU x2/สัปดาห์", 4000, 2, 8000),        # รูปแบบที่เก็บ: ต่อครั้ง × ครั้ง
    ("4,000 IU x2/สัปดาห์", 4000, 2, 8000),
    ("4000 IU x1/สัปดาห์", 4000, 1, 4000),
])
def test_dose_forms_agree(text, per, pw, weekly):
    p = ec.parse_dose(text)
    assert (p["per_injection"], p["per_week"], p["weekly_total"], p["hold"], p["custom"]) == (per, pw, weekly, False, False)


def test_interval_hold_bare_and_unreadable():
    q = ec.parse_dose("10000ū q 2 wk")
    assert (q["per_injection"], q["interval_weeks"], q["per_week"], q["weekly_total"]) == (10000, 2, 0.5, 5000)
    assert ec.parse_dose("10000 IU ทุก 2 สัปดาห์")["interval_weeks"] == 2
    for h in ("hold", "Hold", "งด", "พักยา"):
        assert ec.parse_dose(h)["hold"] is True and ec.parse_dose(h)["per_injection"] is None
    b = ec.parse_dose("4000 IU", 2)                       # ตัวเลขล้วน = ต่อครั้ง · ความถี่จากคอลัมน์ esa_per_week
    assert (b["per_injection"], b["per_week"], b["weekly_total"]) == (4000, 2, 8000)
    assert ec.parse_dose("4000 IU")["per_week"] is None
    w = ec.parse_dose("8000 IU/wk")                       # ยอดรวมที่ไม่บอกจำนวนครั้ง → ไม่เดาขนาดต่อครั้ง
    assert (w["weekly_total"], w["per_injection"]) == (8000, None)
    for bad in ("7000u 3time/wk", "4000+10000 IU", "ตามแพทย์สั่ง"):
        assert ec.parse_dose(bad)["custom"] is True and ec.parse_dose(bad)["per_injection"] is None
    assert ec.parse_dose("")["custom"] is False


def test_first_number_of_stored_text_is_the_per_injection_dose():
    """ESA Autopilot / Anemia Center / เงาสอง อ่าน "ตัวเลขแรก" ของ esa_dose — ต้องเป็นขนาดต่อครั้งเสมอ (ไม่แก้ 3 ระบบนั้น)"""
    from hd_module import anemia, esa_autopilot
    for per, kw in ((4000, {"per_week": 2}), (4000, {"per_week": 1}), (10000, {"interval_weeks": 2}), (6000, {"per_week": 3})):
        text, pw = ec.compose_dose(per, **kw)
        assert esa_autopilot.parse_dose(text)[0] == per
        assert anemia.parse_iu(text) == per
        assert ec.parse_dose(text)["per_injection"] == per and ec.parse_dose(text)["per_week"] == pw
    assert ec.compose_dose(4000, per_week=2) == ("4000 IU x2/สัปดาห์", 2.0)
    assert ec.compose_dose(10000, interval_weeks=2) == ("10000 IU ทุก 2 สัปดาห์", 0.5)
    assert esa_autopilot.parse_dose("hold")[0] is None and not anemia.parse_iu("hold")     # พักยา = ไม่นับขนาดยา


def test_one_display_format_unit_only():
    assert ec.describe("E4", "4000 IU x2/สัปดาห์", 2)["text"] == "Epiao · 8000 unit/สัปดาห์ · ครั้งละ 4000 × 2 ครั้ง"
    assert ec.describe("Epiao", "8000ū 2time/wk")["text"] == "Epiao · 8000 unit/สัปดาห์ · ครั้งละ 4000 × 2 ครั้ง"
    assert ec.describe("HM", "hold", 2)["text"] == "Hema-plus · พักยา (hold)"
    assert ec.describe("eposis", "10000 IU ทุก 2 สัปดาห์", 0.5)["text"] == "Eposis · ครั้งละ 10000 unit ทุก 2 สัปดาห์"
    assert ec.describe("H4", "4000 IU")["text"] == "Hemax · ครั้งละ 4000 unit (ยังไม่ระบุความถี่)"
    assert ec.describe("", "")["text"] == "-"
    c = ec.describe("E4", "ตามแพทย์สั่ง")
    assert c["text"] == "Epiao · ตามแพทย์สั่ง (กำหนดเอง)" and c["custom"] and c["dose_custom"]
    u = ec.describe("Esprogen", "4000 IU x1/สัปดาห์", 1)
    assert u["custom"] and not u["dose_custom"] and u["brand_select"] == "" and u["per_injection"] == 4000
    for a in (("E4", "4000 IU x2/สัปดาห์", 2), ("H4+H10", "4000 IU x2/สัปดาห์", 2), ("HM", "hold", None)):
        assert "amp" not in ec.describe(*a)["text"].lower()


# ── ฟอร์ม → รูปแบบที่เก็บ ───────────────────────────────────────────────────
def test_form_to_stored_fields():
    ok = lambda f: ec.from_form(f)[0]          # noqa: E731
    err = lambda f: ec.from_form(f)[1]         # noqa: E731
    assert ok({"mode": "none"}) == {"esa_drug": "", "esa_dose": "", "esa_per_week": None}
    assert ok({"mode": "regimen", "drug": "Epiao", "per_injection": "4000", "per_week": 2}) == \
        {"esa_drug": "Epiao", "esa_dose": "4000 IU x2/สัปดาห์", "esa_per_week": 2.0}
    assert ok({"mode": "regimen", "drug": "E4", "per_injection": 10000, "interval_weeks": 2}) == \
        {"esa_drug": "Epiao", "esa_dose": "10000 IU ทุก 2 สัปดาห์", "esa_per_week": 0.5}
    assert ok({"mode": "hold", "drug": "Hemax"}) == {"esa_drug": "Hemax", "esa_dose": "hold"}      # ไม่แตะความถี่เดิม
    assert ok({"mode": "custom", "drug": "Hemax 4000+10000", "custom_text": "4000 จ. / 10000 ศ."}) == \
        {"esa_drug": "Hemax 4000+10000", "esa_dose": "4000 จ. / 10000 ศ."}
    assert ok({"mode": "custom", "drug": "Esprogen", "custom_text": "x"})["esa_drug"] == "Esprogen"
    for bad in ({"mode": "x"}, {}, None, {"mode": "regimen", "drug": "", "per_injection": 4000, "per_week": 2},
                {"mode": "regimen", "drug": "Epiao", "per_injection": "abc", "per_week": 2},
                {"mode": "regimen", "drug": "Epiao", "per_injection": 4000},
                {"mode": "regimen", "drug": "Epiao", "per_injection": 100, "per_week": 2},
                {"mode": "regimen", "drug": "Epiao", "per_injection": 400000, "per_week": 2},
                {"mode": "regimen", "drug": "Epiao", "per_injection": 4000, "per_week": 5},
                {"mode": "regimen", "drug": "Epiao", "per_injection": 4000, "interval_weeks": 7},
                {"mode": "custom", "drug": "Epiao", "custom_text": ""},
                {"mode": "custom", "drug": "Epiao", "custom_text": "x" * 51},
                {"mode": "hold", "drug": "y" * 51}):
        assert ec.from_form(bad)[0] is None and err(bad)


# ── จุดเชื่อมในระบบ ─────────────────────────────────────────────────────────
def test_roster_import_uses_the_shared_dictionary():
    ri = _src("hd_module/registry_import.py")
    assert "ESA_PREFIX" not in ri
    assert "return esa_catalog.normalize_code(raw)" in ri and "return esa_catalog.parse_regimen(raw)" in ri
    from hd_module.registry_import import normalize_esa, parse_regimen
    assert normalize_esa("H4") == ("Hemax", "4000 IU") and normalize_esa("HM") == ("Hema-plus", "4000 IU")
    assert parse_regimen("8000ū 2time/wk")["text"] == "4000 IU x2/สัปดาห์"
    assert parse_regimen("7000u 3time/wk") is None            # หารไม่ลงตัว → ไม่เดา (ตัวนำเข้าเก็บข้อความเดิม)
    assert '_clean(g("esa_regimen"))[:50]' in ri


def test_boot_sync_keeps_hd_esa_and_fills_only_empty():
    init = _src("hd_module/__init__.py")
    assert "esa_drug = CASE WHEN COALESCE(hd_patient_mapping.esa_drug, '') = '' THEN EXCLUDED.esa_drug ELSE hd_patient_mapping.esa_drug END" in init
    assert "esa_dose = CASE WHEN COALESCE(hd_patient_mapping.esa_dose, '') = '' THEN EXCLUDED.esa_dose ELSE hd_patient_mapping.esa_dose END" in init
    assert "EXCLUDED.esa_drug != ''" not in init
    from hd_module import registry_esa_brand
    assert registry_esa_brand("E4") == "Epiao" and registry_esa_brand("HM") == "Hema-plus"
    assert registry_esa_brand("") == "" and registry_esa_brand(None) == "" and registry_esa_brand("Esprogen") == "Esprogen"


def test_cost_report_prices_unchanged_for_brand_names():
    from hd_module.monthly_report import ESA_COST_PER_DOSE as c
    assert (c["E4"], c["H4"], c["HM"], c["H10"], c["H4+H10"], c["hypercrit"], c["eposis"]) == (850, 900, 800, 2200, 3100, 750, 700)
    for code in ("E4", "H4", "HM", "H4+H10", "hypercrit", "eposis"):
        assert c[ec.resolve_drug(code)["brand"]] == c[code]


def test_autopilot_and_anemia_logic_untouched():
    import subprocess as sp
    out = sp.run(["git", "diff", "--stat", "HEAD", "--", "hd_module/esa_autopilot.py", "hd_module/anemia.py",
                  "hd_module/shadow_clone.py", "patient_master_registry.py", "server.py"],
                 cwd=ROOT, capture_output=True, text=True)
    assert out.stdout.strip() == ""


def test_apis_expose_the_shared_view():
    bp = _src("hd_module/blueprint.py")
    assert 'if isinstance(data.get("esa"), dict):' in bp and "esa_catalog.from_form(data[\"esa\"])" in bp
    assert "def _esa_profile_map(cur):" in bp and "esa_map = _esa_profile_map(cur)" in bp
    assert '"esa_per_week": esa_pw, "esa": esa_view,' in bp
    assert 'prescribed["esa"] = _esa_cat.describe(' in bp
    ses = _src("hd_module/templates/hd_session.html")
    assert "sessionData.esa_drug = (_pe && _pe.brand_select) || d.prescribed.esa_drug;" in ses
    assert "_pe.hold ? null" in ses and "String(_pe.per_injection)" in ses


# ── กล่องแก้ไขในทะเบียนคนไข้ ────────────────────────────────────────────────
PAGE = _src("hd_module/templates/hd_patient_list.html")


def test_dialog_markup():
    assert 'id="editESADose"' not in PAGE
    for el in ('id="editESA"', 'id="editESAOther"', 'id="editESAPer"', 'id="editESAFreq"', 'id="editESACustom"',
               'id="editESASummary"', "esaQuick(4000,'w1')", "esaQuick(4000,'w2')", "esaQuick(4000,'w3')", "esaQuick(null,'hold')"):
        assert el in PAGE, el
    assert "amp" not in PAGE[PAGE.index('<div class="esa-box">'):PAGE.index('id="editGoal"')].lower().replace("example", "")


def _run(tmp_path, body):
    if not shutil.which("node"):
        pytest.skip("ไม่มี node ในเครื่องนี้")
    i, j = PAGE.index("const ESA_BRANDS="), PAGE.index("function deactivateFromEdit(){")
    js = tmp_path / "t.js"
    js.write_text("""
const els = {}; const sent = []; let closed = 0, reloaded = 0, alerts = [];
const mk = id => { let v = ''; const opts = (id==='editVA') ? ['', 'AVF', 'AVG', 'DLC', 'Perm Cath'] : (id==='editSched') ? ['', 'จ/พ/ศ', 'อ/พฤ/ส'] : null;
  const o = {style:{}, className:'', textContent:'', disabled:false, classList:{add(){}, remove(){}},
    get options(){ return (opts||[]).map(x => ({value:x})); },
    querySelectorAll(){ return []; }, appendChild(c){ if(opts) opts.push(c.value); },
    get value(){ return v; }, set value(x){ x = String(x); if(opts && !opts.includes(x)) { v = ''; } else { v = x; } }};
  return o; };
const document = {getElementById: id => (els[id] = els[id] || mk(id)), createElement: () => ({setAttribute(){}})};
const alert = m => alerts.push(m);
const closeM = () => { closed++; };
const loadP = () => { reloaded++; };
let allP = [];
const hdFetch = (u, o) => { if(o) sent.push({u, b: JSON.parse(o.body)}); return Promise.resolve({json: () => Promise.resolve(o ? {ok:true} : {goal:'เดิม'})}); };
const V = (id, x) => { document.getElementById(id).value = x; };
const wait = () => new Promise(r => setTimeout(r, 5));
""" + PAGE[i:j] + "\n(async () => {\n" + body + "\n})();\n", encoding="utf-8")
    out = subprocess.run(["node", str(js)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


P1 = ("{hn:'90001', patient_name:'ก', hospital_hn:'00012345', vascular_access:'Perm Cath+AVF', schedule_days:'จ,พ,ศ', dry_weight:48.5,"
      " default_shift:null, esa_drug:'E4', esa_dose:'4000 IU x2/สัปดาห์', esa_per_week:2,"
      " esa:{brand:'Epiao', combo:false, hold:false, dose_custom:false, per_injection:4000, per_week:2, interval_weeks:null,"
      " text:'Epiao · 8000 unit/สัปดาห์ · ครั้งละ 4000 × 2 ครั้ง'}}")


def test_open_then_save_without_edits_writes_nothing(tmp_path):
    r = _run(tmp_path, "allP = [" + P1 + """];
  openEdit('90001'); await wait();
  const shown = {drug: els.editESA.value, per: els.editESAPer.value, freq: els.editESAFreq.value, sum: els.editESASummary.textContent,
                 now: els.editESANow.textContent, va: els.editVA.value, sched: els.editSched.value};
  submitEdit(); await wait();
  console.log(JSON.stringify({shown, sent, closed, alerts}));""")
    assert r["shown"] == {"drug": "Epiao", "per": "4000", "freq": "w2", "sum": "Epiao · 8000 unit/สัปดาห์ · ครั้งละ 4000 × 2 ครั้ง",
                          "now": "ที่บันทึกไว้: Epiao · 8000 unit/สัปดาห์ · ครั้งละ 4000 × 2 ครั้ง",
                          "va": "Perm Cath+AVF", "sched": "จ,พ,ศ"}          # ค่าที่เก็บแสดงครบ (เดิมว่าง → ถูกเขียนทับ)
    assert r["sent"] == [] and r["closed"] == 1 and r["alerts"] == []


def test_only_changed_fields_are_sent(tmp_path):
    r = _run(tmp_path, "allP = [" + P1 + """];
  openEdit('90001'); await wait();
  V('editDW', '49'); submitEdit(); await wait();
  const a = sent.splice(0);
  openEdit('90001'); await wait();
  esaQuick(4000, 'w3'); const sum3 = els.editESASummary.textContent; submitEdit(); await wait();
  const b = sent.splice(0);
  openEdit('90001'); await wait();
  esaQuick(null, 'hold'); submitEdit(); await wait();
  const c = sent.splice(0);
  openEdit('90001'); await wait();
  V('editESA', ''); esaFormChanged(); submitEdit(); await wait();
  const d = sent.splice(0);
  openEdit('90001'); await wait();
  V('editESAFreq', 'q2'); V('editESAPer', '10000'); esaFormChanged(); submitEdit(); await wait();
  const e = sent.splice(0);
  openEdit('90001'); await wait();
  V('editGoal', 'ใหม่'); submitEdit(); await wait();
  const f = sent.splice(0);
  console.log(JSON.stringify({a, b, c, d, e, f, sum3, alerts}));""")
    edit = "/hd/api/v1/patients/90001/edit"
    assert r["a"] == [{"u": edit, "b": {"dry_weight": 49}}]
    assert r["b"] == [{"u": edit, "b": {"esa": {"mode": "regimen", "drug": "Epiao", "per_injection": "4000", "per_week": 3}}}]
    assert r["sum3"] == "จะบันทึกเป็น: Epiao · 12000 unit/สัปดาห์ · ครั้งละ 4000 × 3 ครั้ง"
    assert r["c"] == [{"u": edit, "b": {"esa": {"mode": "hold", "drug": "Epiao"}}}]
    assert r["d"] == [{"u": edit, "b": {"esa": {"mode": "none"}}}]
    assert r["e"] == [{"u": edit, "b": {"esa": {"mode": "regimen", "drug": "Epiao", "per_injection": "10000", "interval_weeks": 2}}}]
    assert r["f"] == [{"u": "/hd/api/v1/patients/90001/goal", "b": {"goal": "ใหม่"}}]      # แก้เป้าหมายอย่างเดียว ไม่แตะข้อมูลคนไข้
    assert r["alerts"] == []
    for call in r["a"] + r["b"] + r["c"] + r["d"] + r["e"]:
        assert not ({"esa_drug", "esa_dose", "hospital_hn", "schedule_days", "vascular_access", "default_shift"} & set(call["b"]))


def test_incomplete_esa_is_blocked_and_special_cases_fill(tmp_path):
    r = _run(tmp_path, """allP = [
   {hn:'1', patient_name:'ก', esa_drug:'HM', esa_dose:'hold', esa:{brand:'Hema-plus', hold:true, text:'Hema-plus · พักยา (hold)'}},
   {hn:'2', patient_name:'ข', esa_drug:'H4+H10', esa_dose:'4000 จ. / 10000 ศ.', esa:{brand:'Hemax 4000+10000', combo:true, dose_custom:true, text:'x'}},
   {hn:'3', patient_name:'ค', esa_drug:'', esa_dose:'', esa:{brand:'', text:'-'}},
   {hn:'4', patient_name:'ง', esa_drug:'Esprogen', esa_dose:'4000 IU x1/สัปดาห์', esa:{brand:'Esprogen', per_injection:4000, per_week:1, text:'y'}},
   {hn:'5', patient_name:'จ', esa_drug:'H4', esa_dose:'4000 IU', esa:{brand:'Hemax', per_injection:4000, text:'z'}}];
  const snap = () => ({drug: els.editESA.value, other: els.editESAOther.value, per: els.editESAPer.value, freq: els.editESAFreq.value, custom: els.editESACustom.value});
  const out = {};
  for (const hn of ['1','2','3','4','5']) { openEdit(hn); await wait(); out[hn] = snap(); submitEdit(); await wait(); }
  const untouched = sent.length;
  openEdit('1'); await wait(); V('editESAFreq', 'w2'); esaFormChanged(); const warn = els.editESASummary.className; submitEdit(); await wait();
  const blocked = sent.length;
  V('editESAPer', '4000'); esaFormChanged(); submitEdit(); await wait();
  openEdit('3'); await wait(); V('editName', ''); submitEdit(); await wait();
  console.log(JSON.stringify({out, untouched, blocked, warn, sent, alerts, now3: els.editESANow.textContent}));""")
    o = r["out"]
    assert o["1"] == {"drug": "Hema-plus", "other": "", "per": "", "freq": "hold", "custom": ""}
    assert o["2"] == {"drug": "__other", "other": "Hemax 4000+10000", "per": "", "freq": "custom", "custom": "4000 จ. / 10000 ศ."}
    assert o["3"] == {"drug": "", "other": "", "per": "", "freq": "", "custom": ""}
    assert o["4"] == {"drug": "__other", "other": "Esprogen", "per": "4000", "freq": "w1", "custom": ""}
    assert o["5"] == {"drug": "Hemax", "other": "", "per": "4000", "freq": "", "custom": ""}     # ยังไม่ระบุความถี่ — ไม่เดา
    assert r["untouched"] == 0 and r["blocked"] == 0 and r["warn"] == "esa-sum warn"
    assert r["sent"] == [{"u": "/hd/api/v1/patients/1/edit",
                          "b": {"esa": {"mode": "regimen", "drug": "Hema-plus", "per_injection": "4000", "per_week": 2}}}]
    assert r["alerts"] == ["ESA: ใส่ขนาดต่อครั้ง 500–40000 unit", "ชื่อ-สกุลเว้นว่างไม่ได้"]
    assert r["now3"] == "ที่บันทึกไว้: ยังไม่มีข้อมูล"
