"""6 ธ.ค. 2569 (แพทย์อนุมัติ) — แดชบอร์ด: เลือกวันที่ย้อนหลังจากปฏิทินได้ + กันเริ่มรอบฟอกผิดวัน
เดิม: รูปปฏิทินกดไม่ได้ ดูได้แค่ ±3 วัน · ดูวันอื่นแล้วกดเตียงว่าง = เริ่มรอบของวันนี้โดยไม่เตือน
ต้องคงไว้: ไม่เลือกวัน (หรือเลือกวันนี้) = ทำงานเหมือนเดิมทุกอย่าง"""
import json
import os
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with open(os.path.join(ROOT, "hd_module", "templates", "hd_dashboard.html"), encoding="utf-8") as fh:
    PAGE = fh.read()


def test_markup_and_every_start_link_is_guarded():
    assert '<input type="date" id="dayPick" onchange="pickDate(this.value)"' in PAGE
    assert 'id="dayTodayBtn" class="day-btn" onclick="goToday()" style="display:none;' in PAGE
    assert '<div id="dayBanner" style="display:none;' in PAGE
    assert 'id="statScheduledLabel">📅 นัดวันนี้</span>' in PAGE
    assert PAGE.count("/hd/session/new") == 5                    # ลิงก์ตั้งต้น 1 + จุดเริ่มรอบ 4 จุด
    assert "onclick=\"if(!hdStartGuard())return false;this.href='/hd/session/new?shift='+currentShift\"" in PAGE
    assert "onclick=\"if(hdStartGuard())window.location.href='/hd/session/new?bed={{ i }}&shift='+currentShift\"" in PAGE
    assert "if(!hdStartGuard()) return;" in PAGE
    assert "'&shift='+currentShift+'\" onclick=\"return hdStartGuard()\"" in PAGE
    for i in range(1, 8):                                         # ปุ่ม จ.–อา. เดิมอยู่ครบ
        assert f'data-day="{i % 7}" onclick="selectDay({i % 7})"' in PAGE
    assert "let _dateParam = _selectedDate ? '&date='+_selectedDate : '';" in PAGE      # วิธีส่งวันที่ไม่เปลี่ยน


def _run(tmp_path, body):
    if not shutil.which("node"):
        pytest.skip("ไม่มี node ในเครื่องนี้")
    i, j = PAGE.index("function getTodayThai(){"), PAGE.index("/* ── Completed sessions of this round")
    js = tmp_path / "t.js"
    js.write_text("""
const els = {}; let fetched = [], confirms = [], confirmAnswer = true, _selectedDate = null, _viewMode = 'single';
const mkBtn = d => ({dataset: {day: String(d)}, _c: new Set(), classList: {add(...a){ a.forEach(x => this._s.add(x)); }, remove(x){ this._s.delete(x); },
  toggle(x, on){ on ? this._s.add(x) : this._s.delete(x); }, _s: new Set()}});
const dayBtns = [1,2,3,4,5,6,0].map(mkBtn);
const todayBtn = {dataset: {}, classList: {add(){}, remove(){}, toggle(){}}};
const document = {
  getElementById: id => (els[id] = els[id] || {style: {}, value: '', textContent: ''}),
  querySelectorAll: sel => sel.includes('[data-day]') ? dayBtns : dayBtns.concat([todayBtn]),
  querySelector: sel => { const m = sel.match(/data-day="(\\d)"/); return m ? dayBtns.find(b => b.dataset.day === m[1]) : null; }};
const confirm = m => { confirms.push(m); return confirmAnswer; };
const fetchBeds = () => fetched.push('beds:' + (_selectedDate || 'today'));
const fetchAllRounds = () => fetched.push('all:' + (_selectedDate || 'today'));
const FIXED = new Date(Date.UTC(2026, 11, 5, 17, 30));          // = อาทิตย์ 6 ธ.ค. 2569 00:30 น. เวลาไทย
const RealDate = Date;
Date = class extends RealDate { constructor(...a){ if(a.length) super(...a); else super(FIXED.getTime()); } static now(){ return FIXED.getTime(); } };
const active = () => dayBtns.filter(b => b.classList._s.has('active')).map(b => b.dataset.day);
const ui = () => ({sel: _selectedDate, pick: els.dayPick.value, banner: els.dayBanner.style.display, bannerText: els.dayBanner.textContent,
  todayBtn: els.dayTodayBtn.style.display, stat: els.statScheduledLabel.textContent, label: els.dayLabel.textContent, active: active()});
""" + PAGE[i:j] + "\n" + body, encoding="utf-8")
    out = subprocess.run(["node", str(js)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_default_view_is_unchanged(tmp_path):
    r = _run(tmp_path, """initDayButtons(); const a = ui(); const g = hdStartGuard();
console.log(JSON.stringify({a, g, confirms, fetched}));""")
    a = r["a"]
    assert a["sel"] is None and a["pick"] == "2026-12-06" and a["banner"] == "none" and a["todayBtn"] == "none"
    assert a["stat"] == "📅 นัดวันนี้" and a["label"] == "วันอาทิตย์ 6/12/2569" and a["active"] == ["0"]
    assert r["g"] is True and r["confirms"] == [] and r["fetched"] == []        # วันนี้ = ไม่ถาม ไม่โหลดเพิ่ม


def test_pick_past_date_then_back(tmp_path):
    r = _run(tmp_path, """initDayButtons();
pickDate('2026-09-14'); const past = ui();
confirmAnswer = false; const g1 = hdStartGuard(); confirmAnswer = true; const g2 = hdStartGuard();
_viewMode = 'all'; pickDate('2027-01-04'); const fut = ui(); _viewMode = 'single';
pickDate(''); const cleared = ui();                      // ลบค่าในช่อง = ไม่เปลี่ยนวัน
pickDate('2026-12-06'); const viaPick = ui();            // เลือกวันนี้ = กลับโหมดปกติ
pickDate('2026-11-30'); goToday(); const back = ui();
console.log(JSON.stringify({past, g1, g2, n: confirms.length, msg: confirms[0], fut, cleared, viaPick, back, fetched}));""")
    p = r["past"]
    assert p["sel"] == "2026-09-14" and p["pick"] == "2026-09-14" and p["banner"] == "" and p["todayBtn"] == ""
    assert p["stat"] == "📅 นัดวันที่เลือก" and p["label"] == "วันจันทร์ 14/9/2569" and p["active"] == ["1"]
    assert "กำลังดูวันจันทร์ 14/9/2569 — ไม่ใช่วันนี้ (วันอาทิตย์ 6/12/2569)" in p["bannerText"]
    assert r["g1"] is False and r["g2"] is True and r["n"] == 2            # ดูวันอื่น → ถามทุกครั้ง · ตอบไม่ = ไม่เริ่ม
    assert "วันจันทร์ 14/9/2569" in r["msg"] and "วันอาทิตย์ 6/12/2569" in r["msg"]
    assert r["fut"]["sel"] == "2027-01-04" and r["fut"]["active"] == ["1"]
    assert r["cleared"]["sel"] == "2027-01-04" and r["cleared"]["pick"] == "2027-01-04"
    v = r["viaPick"]
    assert v["sel"] is None and v["banner"] == "none" and v["todayBtn"] == "none" and v["stat"] == "📅 นัดวันนี้" and v["active"] == ["0"]
    assert r["back"]["sel"] is None and r["back"]["banner"] == "none" and r["back"]["label"] == "วันอาทิตย์ 6/12/2569"
    assert r["fetched"] == ["beds:2026-09-14", "all:2027-01-04", "beds:today", "beds:2026-11-30", "beds:today"]


def test_weekday_buttons_still_work_and_show_the_banner(tmp_path):
    r = _run(tmp_path, """initDayButtons();
selectDay(3); const wed = ui(); selectDay(4); const thu = ui(); selectDay(0); const sun = ui();
console.log(JSON.stringify({wed, thu, sun, g: hdStartGuard(), n: confirms.length, fetched}));""")
    assert r["wed"]["sel"] == "2026-12-09" and r["wed"]["active"] == ["3"] and r["wed"]["banner"] == "" and r["wed"]["pick"] == "2026-12-09"
    assert r["thu"]["sel"] == "2026-12-03" and r["thu"]["active"] == ["4"]            # กติกาเดิมของปุ่ม: ห่างไม่เกิน 3 วัน (พ. = ถัดไป · พฤ. = ที่ผ่านมา) ไม่เปลี่ยน
    assert r["sun"]["sel"] == "2026-12-06" and r["sun"]["banner"] == "none" and r["sun"]["todayBtn"] == "none"
    assert r["g"] is True and r["n"] == 0 and len(r["fetched"]) == 3
