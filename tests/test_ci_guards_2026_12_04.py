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


def test_phase_timer_logs_only_slow_and_never_changes_payload():
    from hd_module import blueprint as bp
    t = bp._PhaseTimer()
    t.mark("a")
    t.mark("b")
    assert [n for n, _ in t.phases] == ["a", "b"]
    assert t.log("x") is False                              # เร็ว = ไม่ log
    bp._PhaseTimer._last_log[0] = 0.0
    t._t0 -= 2.0                                            # จำลองคำขอ 2 วิ
    line = t.line("bed_dashboard", shift="morning", active=3)
    assert line.startswith("bed_dashboard timing total=2.") and " a=0.00 b=0.00" in line and "shift=morning active=3" in line
    assert t.log("bed_dashboard") is True
    assert t.log("bed_dashboard") is False                  # ไม่เกิน 1 บรรทัด/10 วิ
    t._t0 -= 5.0
    assert t.log("bed_dashboard") is True                   # ≥5 วิ log เสมอ
    i = BP.index("def _bed_dashboard_impl(")   # 10 ธ.ค. 2569: รับตัวเลือก _batch/_stats (ค่าเริ่ม None = แบบเดิม)
    body = BP[i:BP.index("# ── AI UF Coach", i)]
    assert body.count("_pt.mark(") == 8 and body.count("_pt.log(") == 1
    assert "hn" not in body[body.index("_pt.log("):body.index("_pt.log(") + 120].lower()   # log ไม่มีตัวตนผู้ป่วย
