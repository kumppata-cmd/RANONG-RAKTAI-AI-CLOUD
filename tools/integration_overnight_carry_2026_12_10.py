"""10 ธ.ค. 2569 — ⚙️ ack_morning_carry: รายการขอติดต่อ/เช็คอินค้างข้ามคืน → เตือนรวม 1 ครั้งตั้งแต่ 06:30 น. (PG จริง · เวลาตายตัว)"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
from hd_module import contact_ack as ca  # noqa: E402
from hd_module import order_ack as oa  # noqa: E402

conn = pgshim.connect()
cur = conn.cursor()
ok = True
TAG = "itest-carry-2026-12-10"
KINDS = list(oa.CHECKIN_KINDS) + [oa.CONTACT_KIND]


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def th(day, hh, mm):
    return datetime(2026, 12, day, hh, mm, tzinfo=timezone.utc) - timedelta(hours=7)


def wipe():
    cur.execute("DELETE FROM hd_order_acks WHERE sent_by = %s", (TAG,))
    conn.commit()


def item(kind, sent, reminders=0, hn="90731", summ="ทดสอบ อาการเวียนหัว"):
    cur.execute("""INSERT INTO hd_order_acks (kind, ref_id, hn, bed, summary, sent_by, relayed, sent_at, reminders)
                   VALUES (%s, 1, %s, NULL, %s, %s, TRUE, %s, %s) RETURNING id""", (kind, hn, summ, TAG, sent.replace(tzinfo=None), reminders))
    oid = cur.fetchone()[0]
    conn.commit()
    return oid


def carry(now, kinds=KINDS, sent=True):
    g = []
    st = oa.run_overnight_carry(pgshim.connect(), lambda m: (g.append(m), {"sent": sent})[1], kinds, now=now)
    return st, g


def rem(oid):
    cur.execute("SELECT reminders FROM hd_order_acks WHERE id = %s", (oid,))
    v = cur.fetchone()[0]
    conn.commit()
    return v


with conn.cursor() as c0:
    oa.ensure(c0)
conn.commit()
wipe()
cur.execute("UPDATE hd_order_acks SET ack_at = NOW(), ack_by = 'itest-park' WHERE ack_at IS NULL AND relayed AND sent_by <> %s", (TAG,))
conn.commit()

check("สวิตช์ค่าเริ่มต้น = ปิด", oa.carry_enabled(lambda k, d="": d) is False and oa.carry_enabled(lambda k, d="": "on") is True)
c1 = item("contact", th(9, 22, 30), hn="90731")               # ผู้ป่วยขอติดต่อ 22:30 น. (ช่วงงดเตือน)
k1 = item("checkin", th(9, 21, 20), reminders=1)              # อาการจากเช็คอิน เตือนไปแล้ว 1 ครั้ง ก่อนเข้าช่วงงดเตือน
a1 = item("attend", th(9, 23, 10))                            # แจ้งไม่มา 23:10 น.
done = item("contact", th(9, 20, 0), reminders=2)             # เตือนครบแล้ว → ไม่เอา
old = item("contact", th(8, 9, 0))                            # เก่าเกิน 40 ชม. → ไม่เอา
today = item("contact", th(10, 5, 50))                        # ของวันนี้ → ทางเตือนเดิมดูแล ไม่เอา
dw = item("dw", th(9, 23, 0))                                 # คำสั่งแพทย์ → ไม่ใช่งานของตัวนี้

st, g = carry(th(10, 6, 0))
check("06:00 น. ยังไม่ถึงเวลา → ไม่ส่ง", st["carried"] == 0 and not g, (st, g))

# ทางเดิม (ไม่มีตัวนี้) ไม่เตือนรายการข้ามคืน — ยืนยันช่องโหว่เดิม
g0 = []
ca.run_reminders(pgshim.connect(), lambda m: (g0.append(m), {"sent": True})[1], None, now=th(10, 6, 35))
check("ยืนยันช่องโหว่เดิม: ทางเตือนเดิมไม่หยิบรายการขอติดต่อเมื่อคืน", not any(f"C{c1} " in m for m in g0), g0)
cur.execute("UPDATE hd_order_acks SET reminders = 0, reminded_at = NULL WHERE id = %s", (today,))
conn.commit()

st, g = carry(th(10, 6, 35), sent=False)
check("ส่งไม่ถึงกลุ่ม → ยังไม่นับว่าเตือน (รอบถัดไปลองใหม่)", st["carried"] == 0 and rem(c1) == 0 and rem(k1) == 1, st)
st, g = carry(th(10, 6, 35))
m = g[0] if g else ""
check("06:35 น. ส่งข้อความเดียวรวม 3 รายการ", st["carried"] == 3 and len(g) == 1 and "3 รายการ" in m, (st, g))
check("มีรายการขอติดต่อ + อาการเช็คอิน + แจ้งไม่มา พร้อมวันเวลาที่แจ้ง", all(f"C{x} " in m for x in (c1, k1, a1)) and "09/12 22:30" in m, m)
check("ไม่รวม: เตือนครบแล้ว · เก่าเกิน 40 ชม. · ของวันนี้ · คำสั่งแพทย์", not any(f"C{x} " in m or f"C{x}\"" in m for x in (done, old, today, dw)), m)
check("บอกวิธีรับทราบด้วยรหัส C", f"รับทราบ C{k1} C{c1} C{a1}" in m or all(f"C{x}" in m.split("รับทราบ")[-1] for x in (c1, k1, a1)), m)
check("ข้อความไม่มีชื่อผู้ป่วยในรายการขอติดต่อ (มีแต่ HN)", "HN 90731" in m)
check("นับว่าเตือนครบแล้ว → ไม่เตือนซ้ำ", rem(c1) == oa.MAX_REMINDERS and rem(k1) == oa.MAX_REMINDERS and rem(a1) == oa.MAX_REMINDERS)
st, g = carry(th(10, 6, 40))
check("รอบถัดไปไม่ส่งซ้ำ", st["carried"] == 0 and not g, g)
check("ไม่แตะรายการอื่น", rem(today) == 0 and rem(dw) == 0 and rem(old) == 0)

# เฉพาะเรื่องที่สวิตช์รับทราบเปิดอยู่
wipe()
c2 = item("contact", th(9, 22, 30))
k2 = item("checkin", th(9, 22, 40))
st, g = carry(th(10, 7, 0), kinds=[oa.CONTACT_KIND])
check("เปิดเฉพาะเรื่องขอติดต่อ → ส่งเฉพาะเรื่องนั้น", st["carried"] == 1 and f"C{c2} " in g[0] and f"C{k2} " not in g[0], g)
st, g = carry(th(10, 7, 5), kinds=[])
check("ไม่มีเรื่องใดเปิด → ไม่ส่ง", st["carried"] == 0 and not g)
st, g = carry(th(10, 22, 30), kinds=KINDS)
check("22:30 น. (ช่วงงดเตือน) → ไม่ส่ง", st["carried"] == 0 and not g and rem(k2) == 0)
cur.execute("UPDATE hd_order_acks SET ack_at = NOW(), ack_by = 'nurse' WHERE id = %s", (k2,))
conn.commit()
st, g = carry(th(10, 8, 0))
check("รายการที่มีผู้รับทราบแล้ว → ไม่ส่ง", st["carried"] == 0 and not g, g)

wipe()
cur.execute("UPDATE hd_order_acks SET ack_at = NULL, ack_by = NULL WHERE ack_by = 'itest-park'")
conn.commit()
print("ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
