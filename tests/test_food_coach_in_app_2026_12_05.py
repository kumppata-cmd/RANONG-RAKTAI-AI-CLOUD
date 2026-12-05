"""5 ธ.ค. 2569 — โค้ชอาหาร: เปิดในแอป LINE แล้วปุ่มถ่ายรูปได้แค่หน้าเลือกไฟล์ → มีปุ่ม "เปิดในเบราว์เซอร์" · นอกแอปเหมือนเดิม"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
H = (ROOT / "hd_module" / "templates" / "hd_food_coach.html").read_text(encoding="utf-8")


def test_original_capture_inputs_unchanged():
    assert '<input type="file" id="cam" accept="image/*" capture="environment" style="display:none" onchange="go(this)">' in H
    assert '<input type="file" id="gal" accept="image/*" style="display:none" onchange="go(this)">' in H
    assert """onclick="document.getElementById('cam').click()">📸 ถ่ายรูปมื้อนี้</button>""" in H


def test_in_app_note_hidden_by_default_and_only_shown_in_app():
    assert 'id="inAppNote" style="display:none' in H
    assert "if(n && FC_IN_APP) n.style.display = '';" in H
    assert "/\\bLine\\/|FBAN|FBAV|Instagram/i" in H


def test_open_external_keeps_token_path_and_has_fallback():
    assert "u.searchParams.set('openExternalBrowser', '1')" in H
    assert "'intent://' + u.host + u.pathname + u.search" in H and "S.browser_fallback_url=" in H
    assert "setTimeout(function(){ if(!document.hidden) location.href = u.toString(); }, 1500);" in H


def test_all_food_links_still_request_external_browser():
    for f in ("patient_engage.py", "blueprint.py"):
        t = (ROOT / "hd_module" / f).read_text(encoding="utf-8")
        for line in t.split("\n"):
            if "/hd/food/{make_token(" in line:
                assert "?openExternalBrowser=1" in line, line.strip()[:80]
