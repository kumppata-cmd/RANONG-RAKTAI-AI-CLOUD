"""7 ธ.ค. 2569 — ลดข้อความ LINE (PG จริง + Flask API จริง)
A) ⚙️ idh_line_once: 🟡 ความดันตก ส่ง LINE ครั้งแรก + อีกครั้งเมื่อ SBP < เกณฑ์ · แจ้งเตือนบนเว็บครบเหมือนเดิม · 🔴 ส่งเสมอ
B) ⚙️ order_remind_work_hours: คำสั่งไม่ด่วน งดเตือนนอกเวลาทำการ → ข้อความรวม 06:30 · คำสั่งจากแจ้งเตือนเตือนเหมือนเดิม"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ.setdefault("JWT_SECRET", "integration-secret-0123456789abcdef")
from flask import Flask  # noqa: E402

from hd_module import blueprint as bp  # noqa: E402
from hd_module import order_ack as oa  # noqa: E402
from hd_module import vital_alerts as va  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

HN = "90877"
conn = pgshim.connect()
cur = conn.cursor()
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def setting(k, v):
    cur.execute("INSERT INTO hd_settings (key, value) VALUES (%s,%s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (k, v))
    conn.commit()
    bp._SETTING_CACHE.clear()


# ───────── A) IDH ─────────
cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s", (HN,))
r = cur.fetchone()
if r:
    pid = r[0]
else:
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, is_active, schedule_days) VALUES (%s,'ทดสอบ ลดข้อความ',60.0,TRUE,'mon,wed,fri') RETURNING id", (HN,))
    pid = cur.fetchone()[0]
cur.execute("UPDATE hd_sessions SET status = 'completed' WHERE patient_id = %s AND status::text IN ('in_progress','scheduled')", (pid,))
cur.execute("INSERT INTO hd_sessions (patient_id, bed_number, status, session_date, shift, uf_goal) VALUES (%s, 28, 'in_progress', CURRENT_DATE, 'morning', 2000) RETURNING id", (pid,))
sid = cur.fetchone()[0]
conn.commit()
sent = []
app = Flask(__name__)
app.register_blueprint(bp.hd_bp)
app.config["LINE_PUSH_FN"] = lambda to, msg: sent.append((to, msg)) or True
H = {"Authorization": f"Bearer {create_token(2, 'nurse.test', 'nurse')}"}
c = app.test_client()
setting("alert_recipients", "Udoc")
setting("idh_twin", "off")


def vital(sbp, phase="intra"):
    cur.execute("UPDATE hd_clinical_alerts SET created_at = created_at - INTERVAL '31 minutes' WHERE session_id = %s", (sid,))
    cur.execute("UPDATE hd_vital_signs SET recorded_at = recorded_at - INTERVAL '31 minutes' WHERE session_id = %s", (sid,))
    conn.commit()
    va._LAST_PUSH.clear()
    n0 = len(sent)
    rr = c.post(f"/hd/api/v1/sessions/{sid}/vitals", headers=H, json={"phase": phase, "sbp": sbp, "dbp": 70, "hr": 80})
    assert rr.status_code in (200, 201), (rr.status_code, rr.data[:200])
    return [m for _, m in sent[n0:]]


def n_alerts(kind="idh"):
    cur.execute("SELECT COUNT(*) FROM hd_clinical_alerts WHERE session_id = %s AND alert_type = %s", (sid, kind))
    n = cur.fetchone()[0]
    conn.rollback()
    return n


setting("idh_line_once", "off")
vital(160, "pre")
m1 = vital(135)
m2 = vital(130)
check("ปิด: ความดันตกซ้ำ ส่ง LINE ทุกครั้ง (เดิม)", len(m1) == 1 and len(m2) == 1 and "ความดันตก (IDH)" in m2[0] and n_alerts() == 2, (m1, m2, n_alerts()))
setting("idh_line_once", "on")
m3 = vital(128)
check("เปิด: ซ้ำในรอบเดิม SBP ≥ 110 → ไม่ส่ง LINE แต่แจ้งเตือนบนเว็บยังถูกสร้าง", m3 == [] and n_alerts() == 3, (m3, n_alerts()))
m4 = vital(108)
check("เปิด: SBP ต่ำกว่า 110 ครั้งแรก → ส่ง 1 ครั้ง", len(m4) == 1 and "108" in m4[0] and n_alerts() == 4, m4)
m5 = vital(104)
check("เปิด: ต่ำกว่า 110 ครั้งถัดไป → ไม่ส่งซ้ำ (เว็บยังมี)", m5 == [] and n_alerts() == 5, m5)
m6 = vital(85)
check("🔴 วิกฤต (SBP < 90) ส่งเสมอ", len(m6) == 1 and "วิกฤต" in m6[0] and n_alerts("hypotension") == 1, m6)
setting("idh_line_sbp", "125")
cur.execute("INSERT INTO hd_sessions (patient_id, bed_number, status, session_date, shift, uf_goal) VALUES (%s, 27, 'in_progress', CURRENT_DATE, 'afternoon', 2000) RETURNING id", (pid,))
sid_old, sid = sid, cur.fetchone()[0]
cur.execute("UPDATE hd_sessions SET status = 'completed' WHERE id = %s", (sid_old,))
conn.commit()
vital(160, "pre")
a1, a2, a3 = vital(138), vital(131), vital(121)
check("รอบใหม่ + เกณฑ์ 125: ครั้งแรกส่ง · 131 ไม่ส่ง · 121 ส่ง", len(a1) == 1 and a2 == [] and len(a3) == 1, (a1, a2, a3))
r = c.get(f"/hd/api/v1/sessions/{sid}/alerts", headers=H).get_json()
check("หน้ารอบฟอกเห็นแจ้งเตือนครบ 3 รายการ", len([x for x in r["alerts"] if "ความดันตก" in x["title"]]) == 3, len(r["alerts"]))
setting("idh_line_once", "off"); setting("idh_line_sbp", "")
cur.execute("UPDATE hd_sessions SET status = 'completed' WHERE id = %s", (sid,))
conn.commit()

# ───────── B) คำสั่งไม่ด่วน ─────────
cur.execute(oa.SQL)
conn.commit()
MON0 = datetime(2031, 1, 5, 17, 0, tzinfo=timezone.utc)      # จันทร์ 6 ม.ค. 2574 00:00 น. ไทย


def th(day, hh, mm=0):
    return MON0 + timedelta(days=day, hours=hh, minutes=mm)


def order(kind, at):
    cur.execute("INSERT INTO hd_order_acks (kind, hn, summary, sent_by, relayed, sent_at) VALUES (%s,%s,%s,'itest',TRUE,%s) RETURNING id", (kind, HN, "itest-noise " + kind, at))
    i = cur.fetchone()[0]
    conn.commit()
    return i


def run(now, wh):
    g, p = [], []
    c2 = pgshim.connect()
    out = oa.run_reminders(c2, lambda m: g.append(m) or {"sent": True}, p.append, now=now, work_hours_only=wh)
    c2.close()
    return out, g, p


def clear():
    cur.execute("DELETE FROM hd_order_acks WHERE summary LIKE 'itest-noise%%'")
    conn.commit()


clear()
assert th(0, 1).astimezone(timezone(timedelta(hours=7))).weekday() == 0
x = order("lab_ap", th(0, 1))
out, g, p = run(th(0, 1, 31), False)
check("ปิด: Lab→Order ส่ง 01:00 → เตือน 01:31 (เดิม)", len(g) == 1 and f"C{x}" in g[0], g)
clear()
x1, x2, xa = order("lab_ap", th(0, 1)), order("esa", th(0, 1, 5)), order("alert", th(0, 1))
out, g, p = run(th(0, 1, 31), True)
check("เปิด: ตี 1:31 เตือนเฉพาะคำสั่งจากแจ้งเตือน (ไม่ด่วนเงียบ)", len(g) == 1 and f"C{xa}" in g[0] and f"C{x1}" not in g[0], g)
out, g, p = run(th(0, 2, 1), True)
check("เปิด: คำสั่งจากแจ้งเตือน เตือนครั้งที่ 2 + แจ้งแพทย์ เหมือนเดิม", len(g) == 1 and len(p) == 1 and f"C{xa}" in p[0], (g, p))
out, g, p = run(th(0, 6, 10), True)
check("06:10 ยังไม่เตือน (รอ 06:30)", g == [] and p == [], g)
out, g, p = run(th(0, 6, 31), True)
check("06:31 ข้อความรวม 1 ข้อความ ครบ 2 รายการ · ไม่แจ้งแพทย์", len(g) == 1 and f"C{x1}" in g[0] and f"C{x2}" in g[0] and f'รับคำสั่ง C{x1} C{x2}' in g[0] and p == [] and out.get("digest") == 2, (g, p, out))
out, g, p = run(th(0, 7, 31), True)
check("หลังข้อความรวม ไม่เตือนซ้ำอีก", g == [] and p == [], g)
clear()
y = order("lab_ap", th(0, 10))
out, g, p = run(th(0, 10, 31), True)
out2, g2, p2 = run(th(0, 11, 1), True)
check("เปิด: ในเวลาทำการ เตือน 30/60 นาที + แจ้งแพทย์ เหมือนเดิม", len(g) == 1 and len(g2) == 1 and len(p2) == 1 and f"C{y}" in g2[0], (g, g2, p2))
clear()
z = order("dw", th(0, 18, 50))                                  # ส่งปลายเวลาทำการ
out, g, p = run(th(0, 19, 21), True)
out2, g2, p2 = run(th(1, 6, 31), True)
check("ส่ง 18:50 → 19:21 ไม่เตือน · เช้าวันถัดไปอยู่ในข้อความรวม", g == [] and len(g2) == 1 and f"C{z}" in g2[0], (g, g2))
clear()
s1, s2 = order("dw", th(-2, 20)), order("lab_ap", th(-1, 12))   # เสาร์ 20:00 · อาทิตย์ 12:00
out, g, p = run(th(-1, 12, 31), True)
out2, g2, p2 = run(th(-1, 13, 5), True)
check("วันอาทิตย์: ไม่เตือนเลย", g == [] and g2 == [], (g, g2))
out, g, p = run(th(0, 6, 31), True)
check("จันทร์ 06:31: ข้อความรวมมีคำสั่งเสาร์เย็น + อาทิตย์", len(g) == 1 and f"C{s1}" in g[0] and f"C{s2}" in g[0], g)
clear()
w = order("lab_ap", th(0, 1))
cur.execute("UPDATE hd_order_acks SET ack_at = %s, ack_by = 'พยาบาล' WHERE id = %s", (th(0, 5), w))
conn.commit()
out, g, p = run(th(0, 6, 31), True)
check("รับคำสั่งก่อนเช้าแล้ว → ไม่มีข้อความรวม", g == [], g)
clear()
print("ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
