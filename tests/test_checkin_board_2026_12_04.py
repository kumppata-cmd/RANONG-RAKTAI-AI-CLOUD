"""4 ธ.ค. 2569 (แพทย์อนุมัติ "ทำข้อ ก") — 📋 กระดานเช็คอินก่อนฟอก: หน้ารวมคำตอบทุกคน · อ่านอย่างเดียว"""
import re
from pathlib import Path

from hd_module import checkin_board as cb

ROOT = Path(__file__).resolve().parent.parent
BP = (ROOT / "hd_module" / "blueprint.py").read_text(encoding="utf-8")
SRC = (ROOT / "hd_module" / "checkin_board.py").read_text(encoding="utf-8")


def test_read_only_module():
    code = re.sub(r'""".*?"""', "", SRC, flags=re.S)                       # ไม่นับ docstring
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|CREATE|ALTER|DROP)\b", code)
    assert "push" not in code.lower() and "commit()" not in code           # ไม่ส่ง LINE · ไม่เขียน DB
    assert "ensure(" not in code


def test_api_roles_and_day_param():
    i = BP.index('@hd_bp.route("/checkins/board", methods=["GET"])')
    body = BP[i:BP.index('@hd_bp.route("/checkin-digest"', i)]
    assert '@require_role("physician", "nurse", "admin")' in body          # ผู้ตรวจสอบ/ผู้ป่วยเข้าไม่ได้
    assert 'timedelta(days=1 if which == "tomorrow" else 0)' in body
    assert "ไม่ใช้คำนวณ UF" in body
    assert "str(e)" not in body                                            # ไม่ส่งรายละเอียด error ออกหน้าเว็บ


def test_weight_note_reference_only():
    assert cb.weight_note(62.5, 60.0) == {"home": 62.5, "dry": 60.0, "gain": 2.5, "pct": 4.2}
    assert cb.weight_note(62.5, None)["gain"] is None and cb.weight_note(62.5, 0)["pct"] is None


def _r(shift, name, answered=False, flagged=False, attend=None, linked=True):
    return {"hn": name, "name": name, "shift": shift, "answered": answered, "flagged": flagged, "linked": linked,
            "attend": ({"status": attend} if attend else None)}


def test_summarize_counts():
    rows = [_r("morning", "ก", True), _r("morning", "ข", True, True), _r("morning", "ค", attend="absent"),
            _r("morning", "ง"), _r("evening", "จ", linked=False), _r("", "ฉ", True)]
    s = cb.summarize(rows)
    assert s["all"] == {"scheduled": 6, "answered": 3, "flagged": 1, "attend": 1, "absent": 1, "pending": 2, "not_linked": 1}
    assert [x["shift"] for x in s["shifts"]] == ["morning", "evening", ""]   # รอบที่ไม่มีคน = ไม่แสดง
    assert s["shifts"][0]["scheduled"] == 4 and s["shifts"][0]["pending"] == 1


def test_page_and_menu():
    html = (ROOT / "hd_module" / "templates" / "hd_checkins.html").read_text(encoding="utf-8")
    assert "/hd/api/v1/checkins/board?day=" in html and "cbEsc(" in html
    assert "ไม่ใช้คำนวณ UF" in html and "อ่านอย่างเดียว" in html
    assert "method:" not in html                                            # หน้านี้ไม่มีการส่งคำสั่งแก้ข้อมูล
    for m in re.finditer(r"\+ (r|c|a|x)\.(name|hn|symptoms|meds|reason|wish|status_th|by|code|handled_by|at) ", html):
        raise AssertionError("ค่าจากฐานข้อมูลต้องผ่าน cbEsc: " + m.group(0))
    base = (ROOT / "hd_module" / "templates" / "hd_base.html").read_text(encoding="utf-8")
    assert '<a href="/hd/checkins" data-roles="physician,nurse,admin">' in base
    assert '@hd_web.route("/checkins")' in BP
