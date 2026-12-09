"""10 ธ.ค. 2569 — แก้บั๊ก: ปุ่ม "บัตรผู้ป่วย PDF" ในหน้าข้อมูลผู้ป่วยเปิดแล้ว Not Found + กันลิงก์หน้าเว็บเสียทั้งระบบ"""
import glob
import os
import re

ROOT = os.path.dirname(os.path.dirname(__file__))


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


def _web_routes():
    web = re.findall(r'@hd_web\.route\("([^"]+)"', _read("hd_module", "blueprint.py"))
    rx = [re.compile("^" + re.sub(r"<[^>]+>", "[^/]+", re.escape(w).replace(r"\<", "<").replace(r"\>", ">")) + "/?$") for w in web]
    return web, rx


def test_patient_card_button_points_to_existing_page():
    d = _read("hd_module", "templates", "hd_patient_detail.html")
    assert 'href="/hd/patient-card/{{ patient_hn }}"' in d and "/card.pdf\" target" not in d
    bp = _read("hd_module", "blueprint.py")
    assert '@hd_web.route("/patient-card/<hn>")' in bp
    i = bp.index('@hd_web.route("/patient/<hn>/card.pdf")')                       # ลิงก์เดิม (หน้าที่เปิดค้าง) ไม่ 404 อีก
    assert 'redirect(url_for("hd_web.patient_card_page", hn=hn))' in bp[i:i + 700]
    card = _read("hd_module", "templates", "hd_patient_card.html")
    assert "hdFetch('/hd/api/v1/patients/'+encodeURIComponent(HN)+'/card.pdf')" in card   # PDF ดึงผ่านการล็อกอิน
    assert '@hd_bp.route("/patients/<hn>/card.pdf"' in bp


def test_every_page_link_in_templates_has_a_route():
    web, rx = _web_routes()
    bad = []
    pat = re.compile(r'''(?:href=|location\.href\s*=\s*|window\.open\(|location\.assign\()\s*["'`](/hd/[^"'`?#]*)''')
    for f in glob.glob(os.path.join(ROOT, "hd_module", "templates", "*.html")):
        s = open(f, encoding="utf-8").read()
        for m in pat.finditer(s):
            u = m.group(1)
            if u.startswith(("/hd/api/", "/hd/static")):
                continue
            p = re.sub(r"\{\{[^}]*\}\}|\$\{[^}]*\}", "X", u)[3:] or "/"
            if any(r.match(p) for r in rx):
                continue
            if re.match(r"""["']\s*\+""", s[m.end():m.end() + 4]) and any(w.startswith(p) for w in web):
                continue                                                           # ต่อ URL ด้วยตัวแปร เช่น '/hd/patient/' + hn
            bad.append((os.path.basename(f), u))
    assert bad == [], bad


def test_order_reminders_cover_orders_sent_before_midnight():
    """แก้บั๊ก 10 ธ.ค.: คำสั่งที่ส่ง 23:00–24:00 ต้องยังอยู่ในรายการเตือนหลังเที่ยงคืน (ทดสอบจริงบน PG ใน tools/integration_order_remind_midnight)"""
    src = _read("hd_module", "order_ack.py")
    i = src.index("def run_reminders(")
    seg = src[i:i + 2600]
    assert "due_since = min(since, now - timedelta(minutes=REMIND_MIN * MAX_REMINDERS + 60))" in seg
    assert "(due_since, MAX_REMINDERS, now, REMIND_MIN" in seg
    assert "_auto_close_alert_acks(cur, since)" in seg                 # การปิดอัตโนมัติใช้ช่วงเดิม ไม่เปลี่ยน
