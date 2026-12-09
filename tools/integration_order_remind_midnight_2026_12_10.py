"""10 ธ.ค. 2569 — แก้บั๊ก: คำสั่งแพทย์ที่ส่งก่อนเที่ยงคืน ต้องยังได้เตือน 30/60 นาที + แจ้งแพทย์ เมื่อข้ามเที่ยงคืน (PG จริง)"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
from hd_module import order_ack as oa  # noqa: E402

conn = pgshim.connect()
cur = conn.cursor()
ok = True
TAG = "itest-midnight-2026-12-10"


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def th(day, hh, mm):
    """เวลาไทย → UTC aware"""
    return datetime(2026, 12, day, hh, mm, tzinfo=timezone.utc) - timedelta(hours=7)


def wipe():
    cur.execute("DELETE FROM hd_order_acks WHERE sent_by = %s", (TAG,))
    conn.commit()


def order(kind, sent):
    cur.execute("""INSERT INTO hd_order_acks (kind, ref_id, hn, bed, summary, sent_by, relayed, sent_at)
                   VALUES (%s, 1, NULL, 3, 'ทดสอบ', %s, TRUE, %s) RETURNING id""", (kind, TAG, sent.replace(tzinfo=None)))
    oid = cur.fetchone()[0]
    conn.commit()
    return oid


def run(now, wh=False):
    g, p = [], []
    st = oa.run_reminders(pgshim.connect(), lambda m: (g.append(m), {"sent": True})[1], lambda m: p.append(m), now=now, work_hours_only=wh)
    mine = [m for m in g if any(f"C{i} " in m or f"C{i}\"" in m for i in IDS)]
    return st, mine, [m for m in p if any(f"C{i}" in m for i in IDS)]


with conn.cursor() as c0:
    oa.ensure(c0)
conn.commit()
wipe()
cur.execute("UPDATE hd_order_acks SET ack_at = NOW(), ack_by = 'itest-park' WHERE ack_at IS NULL AND relayed AND sent_by <> %s", (TAG,))   # กันรายการค้างของชุดอื่นปน
parked = cur.rowcount
conn.commit()
IDS = []

# 1) คำสั่งด่วน (จากแจ้งเตือนระหว่างฟอก) ส่ง 23:40 น. → ข้ามเที่ยงคืนต้องยังเตือน
a = order("alert", th(9, 23, 40))
IDS.append(a)
st, g, p = run(th(10, 0, 5))
check("ยังไม่ถึง 30 นาที → ยังไม่เตือน", len(g) == 0, g)
st, g, p = run(th(10, 0, 15))
check("ส่ง 23:40 → 00:15 (35 นาที ข้ามเที่ยงคืน) เตือนครั้งที่ 1", len(g) == 1 and f"C{a}" in g[0] and not p, (st, g))
st, g, p = run(th(10, 0, 20))
check("ไม่เตือนซ้ำก่อนถึง 60 นาที", len(g) == 0, g)
st, g, p = run(th(10, 0, 45))
check("00:45 (65 นาที) เตือนครั้งที่ 2 + แจ้งแพทย์", len(g) == 1 and len(p) == 1, (st, g, p))
st, g, p = run(th(10, 1, 30))
check("ครบ 2 ครั้งแล้วไม่เตือนอีก", len(g) == 0 and not p, g)

# 2) ของเดิม: ส่งวันเดียวกัน เตือนเหมือนเดิม
b = order("alert", th(10, 9, 0))
IDS.append(b)
st, g, p = run(th(10, 9, 31))
check("ส่ง 09:00 → 09:31 เตือน (พฤติกรรมเดิม)", len(g) == 1 and f"C{b}" in g[0], g)
st, g, p = run(th(10, 15, 0))
check("ค้างทั้งวัน (เช่น ระบบหยุดชั่วคราว) ยังเตือนครั้งที่ 2 ในวันเดียวกัน (พฤติกรรมเดิม)", len(g) == 1 and len(p) == 1, (g, p))

# 3) ไม่ปลุกของเก่า: ส่ง 20:00 เมื่อวาน ไม่เคยเตือน → 00:30 ไม่เตือน (เกินช่วงย้อน 2 ชม.)
c = order("alert", th(9, 20, 0))
IDS.append(c)
st, g, p = run(th(10, 0, 30))
check("คำสั่งเก่าเกิน 2 ชม. จากเมื่อวาน ไม่ถูกปลุกขึ้นมาเตือน", not any(f"C{c}" in m for m in g), g)

# 4) สวิตช์งดเตือนนอกเวลาทำการ: คำสั่งไม่ด่วนส่ง 23:40 → กลางคืนไม่เตือน (รอสรุปเช้า)
d = order("dw", th(9, 23, 40))
IDS.append(d)
st, g, p = run(th(10, 0, 15), wh=True)
check("สวิตช์งดเตือนนอกเวลา: คำสั่งไม่ด่วนไม่เตือนตอนกลางคืน", not any(f"C{d}" in m for m in g) and not p, g)
cur.execute("SELECT reminders FROM hd_order_acks WHERE id = %s", (d,))
check("…และยังไม่ถูกนับว่าเตือนแล้ว (สรุปเช้าจะเก็บ)", cur.fetchone()[0] == 0)
conn.commit()
st, g, p = run(th(10, 6, 35), wh=True)
check("06:35 น. วันทำการ → เข้าข้อความสรุปเช้า", any(f"C{d}" in m and "ก่อนเปิดทำการ" in m for m in g), g)

wipe()
cur.execute("UPDATE hd_order_acks SET ack_at = NULL, ack_by = NULL WHERE ack_by = 'itest-park'")
conn.commit()
print(f"(พักรายการค้างของชุดอื่น {parked} รายการ แล้วคืนค่า)")
print("ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
