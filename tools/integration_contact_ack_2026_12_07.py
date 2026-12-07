"""7 ธ.ค. 2569 — 📢 ผู้ป่วยขอติดต่อเจ้าหน้าที่ → รหัส C ปิดงาน (⚙️ contact_ack) — PG จริง
1) สวิตช์ปิด = ไม่มีรหัส ไม่เขียนอะไร  2) เปิด: รหัส · กดซ้ำใช้รหัสเดิม · ไม่เก็บข้อความ/ชื่อ
3) "รับทราบ C.." ปิดงาน + ชื่อผู้ปิด · ปิดซ้ำบอกว่ามีผู้ติดต่อกลับแล้ว  4) เตือน 30/60 นาที · แจ้งแพทย์ครั้งที่ 2 · งด 22–06
5) คำเตือน "คำสั่งแพทย์" และบอร์ดเช็คอิน ไม่หยิบรายการนี้"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ["JWT_SECRET"] = "integration-secret-0123456789abcdef"
from flask import Flask  # noqa: E402

from hd_module import blueprint as bp  # noqa: E402
from hd_module import contact_ack as ca  # noqa: E402
from hd_module import line_bridge as lb  # noqa: E402
from hd_module import order_ack as oa  # noqa: E402

HN_A, HN_B = "90971", "90972"
conn = pgshim.connect()
cur = conn.cursor()
cur.execute(oa.SQL)
conn.commit()
cur.execute("DELETE FROM hd_order_acks WHERE hn = ANY(%s) OR (kind = 'contact' AND hn IS NULL)", ([HN_A, HN_B],))
conn.commit()
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def setting(k, v):
    cur.execute("INSERT INTO hd_settings (key, value) VALUES (%s,%s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (k, v))
    conn.commit()
    bp._SETTING_CACHE.clear()


def count():
    cur.execute("SELECT COUNT(*) FROM hd_order_acks WHERE kind = 'contact'")
    n = cur.fetchone()[0]
    conn.rollback()
    return n


direct, group = [], []
app = Flask(__name__)
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
app.config["LINE_PUSH_FN"] = lambda to, msg: direct.append((to, msg)) or True
bp.push_nurse_group = lambda m, fallback_recipients=True: group.append(m) or {"sent": True}
fn = lb.make_contact_fn(app)
setting("physician_line_id", "Udoc")

# 1) ปิด
setting("contact_ack", "off")
n0 = count()
check("ปิด: ไม่มีรหัส ไม่เขียนแถว", fn("open", HN_A) is None and count() == n0)
setting("order_ack", "off"); setting("checkin_ack", "off")
with app.app_context():
    check("ปิดทุกสวิตช์: งานเตือนซ้ำไม่ทำอะไร", bp.run_order_reminders() == {"off": True})

# 2) เปิด
setting("contact_ack", "on")
r1 = fn("open", HN_A)
check("เปิด: ได้รหัส + ข้อความต่อท้าย", r1 and r1["id"] and f'ตอบ "รับทราบ C{r1["id"]}"' in r1["suffix"], r1)
cur.execute("SELECT kind, hn, summary, relayed, ack_at, sent_by FROM hd_order_acks WHERE id = %s", (r1["id"],))
row = cur.fetchone(); conn.rollback()
check("แถว: kind contact · HN · ยังไม่นับว่าส่ง · ไม่มีชื่อ/ข้อความผู้ป่วย",
      row[0] == "contact" and row[1] == HN_A and row[3] is False and row[4] is None and row[2] == f"ผู้ป่วยขอติดต่อเจ้าหน้าที่ · HN {HN_A}", row)
check("ส่งถึงเจ้าหน้าที่แล้ว → relayed", fn("sent", r1["id"]) is True)
r1b = fn("open", HN_A)
check("กดซ้ำภายใน 60 นาที → รหัสเดิม ไม่เพิ่มแถว", r1b["id"] == r1["id"] and count() == n0 + 1, r1b)
r2 = fn("open", "")
check("ยังไม่ผูก HN → ได้รหัส (ไม่รวมกับรายอื่น)", r2 and r2["id"] != r1["id"])
fn("sent", r2["id"])
r3 = fn("open", "")
check("ไม่ผูก HN กดอีกครั้ง → รหัสใหม่ (ไม่รู้ว่าเป็นคนเดียวกัน)", r3["id"] not in (r1["id"], r2["id"]))

# 4) เตือนซ้ำ
now = datetime.now(timezone.utc)
day10 = (now + timedelta(hours=7)).replace(hour=10, minute=0, second=0, microsecond=0) - timedelta(hours=7)   # 10:00 น. ไทยวันนี้
cur.execute("UPDATE hd_order_acks SET sent_at = %s WHERE id = ANY(%s)", (day10, [r1["id"], r2["id"], r3["id"]]))
conn.commit()
c2 = pgshim.connect()
phys = []
out = ca.run_reminders(c2, lambda m: group.append(m) or {"sent": True}, phys.append, now=day10 + timedelta(minutes=20))
check("20 นาที: ยังไม่เตือน", out["reminded"] == 0 and not group, out)
out = ca.run_reminders(c2, lambda m: group.append(m) or {"sent": True}, phys.append, now=day10 + timedelta(minutes=31))
check("31 นาที: เตือนกลุ่ม 1 ข้อความรวม 2 รายการ (รายการที่ยังไม่ส่งถึงใครไม่นับ) · ยังไม่แจ้งแพทย์",
      out["reminded"] == 2 and len(group) == 1 and f"C{r1['id']} HN {HN_A}" in group[0] and f"C{r2['id']} ยังไม่ผูก HN" in group[0]
      and f"C{r3['id']}" not in group[0] and "10:00" in group[0] and not phys, (out, group))
out = ca.run_reminders(c2, lambda m: group.append(m) or {"sent": True}, phys.append, now=day10 + timedelta(minutes=40))
check("40 นาที: ไม่เตือนซ้ำถี่", out["reminded"] == 0 and len(group) == 1)
out = ca.run_reminders(c2, lambda m: group.append(m) or {"sent": True}, phys.append, now=day10 + timedelta(minutes=61))
check("61 นาที: เตือนครั้งที่ 2 + แจ้งแพทย์", out["reminded"] == 2 and out["escalated"] == 2 and len(group) == 2 and len(phys) == 1 and "เกิน 60 นาที" in phys[0], (out, phys))
out = ca.run_reminders(c2, lambda m: group.append(m) or {"sent": True}, phys.append, now=day10 + timedelta(minutes=120))
check("หลังครบ 2 ครั้ง: ไม่เตือนอีก", out["reminded"] == 0 and len(group) == 2)
night = (now + timedelta(hours=7)).replace(hour=23, minute=0, second=0, microsecond=0) - timedelta(hours=7)
cur.execute("UPDATE hd_order_acks SET reminders = 0, sent_at = %s WHERE id = %s", (night - timedelta(minutes=40), r1["id"])); conn.commit()
out = ca.run_reminders(c2, lambda m: group.append(m) or {"sent": True}, phys.append, now=night)
check("23:00 น.: งดเตือน", out["quiet"] and len(group) == 2, out)
cur.execute("UPDATE hd_order_acks SET sent_at = %s WHERE id = %s", (day10, r1["id"])); conn.commit()

# 5) ไม่ปนกับคำเตือนคำสั่งแพทย์ / บอร์ดเช็คอิน
g2, p2 = [], []
o = oa.run_reminders(c2, lambda m: g2.append(m) or {"sent": True}, p2.append, now=day10 + timedelta(minutes=45))
check("คำเตือน \"คำสั่งแพทย์\" ไม่หยิบรายการติดต่อ", not any(f"C{r1['id']}" in m or f"C{r2['id']}" in m for m in g2 + p2), g2)
o = oa.run_checkin_reminders(c2, lambda m: g2.append(m) or {"sent": True}, p2.append, now=day10 + timedelta(minutes=45))
check("คำเตือนเช็คอิน ไม่หยิบรายการติดต่อ", not any(f"C{r1['id']}" in m for m in g2 + p2), g2)
setting("order_ack", "off"); setting("checkin_ack", "off")
with app.app_context():
    res = bp.run_order_reminders()
check("เปิดเฉพาะ contact_ack: งานเตือนซ้ำทำเฉพาะส่วนติดต่อ", "contact" in res and res.get("off") is True, res)

# 3) ปิดงาน
a = lb.hd_alert_ack_line(f"รับทราบ C{r1['id']}", "พยาบาล ก")
check("รับทราบ C → บันทึกว่าติดต่อกลับแล้ว + ชื่อ · ไม่มี HN ในข้อความตอบ", a.startswith(f"✅ C{r1['id']} บันทึกว่าติดต่อกลับผู้ป่วยแล้ว · พยาบาล ก") and HN_A not in a, a)
a2 = lb.hd_alert_ack_line(f"รับทราบ C{r1['id']}", "แพทย์")
check("ปิดซ้ำ → แจ้งว่ามีผู้ติดต่อกลับแล้ว (ชื่อคนแรก)", "มีผู้ติดต่อกลับแล้ว (พยาบาล ก" in a2, a2)
out = ca.run_reminders(c2, lambda m: group.append(m) or {"sent": True}, phys.append, now=day10 + timedelta(minutes=31))
r4 = fn("open", HN_A)
check("ปิดงานแล้วกดใหม่ → รหัสใหม่", r4["id"] != r1["id"])
a3 = lb.hd_alert_ack_line(f"รับทราบ C{r2['id']} C{r3['id']}", "แอดมิน")
check("ปิดหลายรหัสพร้อมกัน", a3.count("บันทึกว่าติดต่อกลับผู้ป่วยแล้ว") == 2, a3)
items = [x for x in oa.listing(pgshim.connect(), days=1) if x["kind"] == "contact"]
check("หน้า 🔗 เห็นรายการ (ป้าย 📢) พร้อมผู้ปิดงาน", items and all(x["kind_th"] == "📢 ผู้ป่วยขอติดต่อ" for x in items) and any(x["ack_by"] == "พยาบาล ก" for x in items))

cur.execute("DELETE FROM hd_order_acks WHERE hn = ANY(%s) OR (kind = 'contact' AND hn IS NULL)", ([HN_A, HN_B],))
cur.execute("DELETE FROM hd_settings WHERE key = 'contact_ack'")
conn.commit()
print("ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
