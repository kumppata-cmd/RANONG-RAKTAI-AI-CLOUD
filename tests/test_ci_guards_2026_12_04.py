"""4 ธ.ค. 2569 — เทสต์กันบั๊กแบบที่เจอสัปดาห์นี้ (ไม่แตะโค้ดใช้งานจริง)
1) ผล push_nurse_group คือ {"sent": …} — ห้ามอ่านคีย์ "ok" อย่างเดียว (ปุ่มสรุปเวรขึ้น "ส่งไม่สำเร็จ" ทุกครั้ง)
2) สวิตช์ในหน้าตั้งค่าทุกตัวต้องอยู่ในรายการที่ API ยอมรับ (ไม่งั้นกดบันทึกแล้วไม่ติด)
3) หน้า 🔗 มีตารางข้อความผู้ป่วย 7 วัน แบบอ่านอย่างเดียว"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BP = (ROOT / "hd_module" / "blueprint.py").read_text(encoding="utf-8")


def test_push_nurse_group_result_not_read_as_ok_only():
    lines = BP.split("\n")
    bad = []
    for i, l in enumerate(lines):
        m = re.match(r"\s*(\w+)\s*=\s*push_nurse_group\(", l)
        if not m:
            continue
        var = m.group(1)
        for j in range(i + 1, min(i + 8, len(lines))):
            t = lines[j]
            if re.search(rf'\b{var}\.get\("ok"', t) and f'{var}.get("sent"' not in t:
                bad.append(j + 1)
            if re.search(rf'\b{var}\["ok"\]', t):
                bad.append(j + 1)
    assert not bad, f'อ่านผล push_nurse_group ด้วยคีย์ "ok" ที่บรรทัด {bad} — ต้องใช้ "sent"'


def test_settings_cards_are_in_allowed_keys():
    html = (ROOT / "hd_module" / "templates" / "hd_settings.html").read_text(encoding="utf-8")
    i = BP.index("allowed_keys")
    allowed = set(re.findall(r'"([a-z0-9_]+)"', BP[i:i + 12000]))
    saved = set(re.findall(r"saveSetting\('([a-z0-9_]+)'\)", html))
    assert saved, "ไม่พบปุ่มบันทึกในหน้าตั้งค่า"
    missing = sorted(k for k in saved if k not in allowed)
    assert not missing, f"สวิตช์ในหน้าตั้งค่าที่ API ไม่รับ: {missing}"
    no_input = sorted(k for k in saved if f'id="setting_{k}"' not in html)
    assert not no_input, f"ปุ่มบันทึกไม่มีช่องกรอกคู่กัน: {no_input}"


def test_patient_message_week_table_is_read_only():
    src = (ROOT / "hd_module" / "msg_budget.py").read_text(encoding="utf-8")
    body = src[src.index("def week_summary("):]
    assert "to_regclass('hd_patient_push_log')" in body
    assert not re.search(r"\b(CREATE|ALTER|INSERT|UPDATE|DELETE)\b", body)
    assert "recipient_hash" in body and "preview" not in body          # ไม่ดึงเนื้อข้อความ/ตัวตนผู้รับ
    html = (ROOT / "hd_module" / "templates" / "hd_link_health.html").read_text(encoding="utf-8")
    assert 'id="lhMsgs"' in html and "lhMsgs(d.sections || {})" in html
