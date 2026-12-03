"""ลิงก์ในข้อความ LINE ต้องไม่มีวงเล็บ/เครื่องหมายติดท้าย — LINE จะรวมเป็นส่วนของ URL แล้วเปิดได้ 404
(3 ธ.ค. 2026: '…/hd/med-sheet-test)' → 404)"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GLUED = re.compile(r"/hd/[A-Za-z0-9/_\-]+[)\]]")


def test_hd_links_not_followed_by_bracket():
    bad = []
    for p in list((ROOT / "hd_module").glob("*.py")):
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if "push_fn(" in line or "lines.append(" in line or "L.append(" in line:
                if "base_url" in line and GLUED.search(line):
                    bad.append(f"{p.name}:{i}")
    assert not bad, bad


def test_hn_not_in_hd_message_link_on_own_line():
    s = (ROOT / "hd_module" / "line_med_bridge.py").read_text(encoding="utf-8")
    assert "med-sheet-test)" not in s
    assert "เปิดดู: {base_url}/hd/med-sheet-test" in s
