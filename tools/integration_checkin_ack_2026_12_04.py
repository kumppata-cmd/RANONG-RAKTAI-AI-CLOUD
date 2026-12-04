"""4 ธ.ค. 2569 — คำตอบเช็คอินก่อนฟอก → รหัส C ให้พยาบาลรับทราบ + สรุปค่ำ — PG จริง + Flask จริง (LINE ปลอม)
1) สวิตช์ปิด = ข้อความ/ช่องทางเดิมทุกตัวอักษร ไม่มีรหัส
2) เปิด: 🚨 อาการ / 🙋 แจ้งไม่มา มีรหัส C · กดส่งซ้ำเนื้อหาเดิมไม่ส่งซ้ำ · บันทึกส่งถึง LINE
3) "รับทราบ C1 C2" หลายรหัส · บันทึกชื่อผู้รับ · แจ้งไม่มา → ป้ายแดชบอร์ดรับทราบด้วย
4) เตือนซ้ำรวมข้อความเดียว · งด 22:00–06:00 · แจ้งแพทย์เฉพาะ 🚨 ครั้งที่ 2 · คำสั่งแพทย์เดิมไม่ปนกัน
5) สรุปค่ำ"""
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
from hd_module import checkin_digest as cd  # noqa: E402
from hd_module import line_bridge as lb  # noqa: E402
from hd_module import order_ack as oa  # noqa: E402
from hd_module import patient_engage as pe  # noqa: E402

TH = timezone(timedelta(hours=7))
today = datetime.now(TH).date()
tomorrow = today + timedelta(days=1)
DAYS = ["จ", "อ", "พ", "พฤ", "ศ", "ส", "อา"]
HN_A, HN_B, HN_C = "90961", "90962", "90963"
ALL = [HN_A, HN_B, HN_C]

conn = pgshim.connect()
cur = conn.cursor()
cur.execute(oa.SQL)
conn.commit()
from hd_module import attendance as att  # noqa: E402
cur.execute(att.SQL)
conn.commit()
for t, col in (("hd_prehd_checkins", "hn"), ("hd_attendance_reports", "hn"), ("hd_order_acks", "hn"), ("hd_patient_mapping", "hn")):
    cur.execute(f"DELETE FROM {t} WHERE {col} = ANY(%s)", (ALL,))
cur.execute("DELETE FROM hd_order_acks WHERE summary LIKE 'itest-%%'")
for hn in ALL:
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active, schedule_days) VALUES (%s,%s,TRUE,%s)",
                (hn, f"ทดสอบ {hn}", DAYS[tomorrow.weekday()]))
conn.commit()


def setting(k, v):
    cur.execute("INSERT INTO hd_settings (key, value) VALUES (%s,%s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (k, v))
    conn.commit()
    bp._SETTING_CACHE.clear()


direct, group = [], []
app = Flask(__name__, template_folder="../hd_module/templates")
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
app.config["LINE_PUSH_FN"] = lambda to, msg: direct.append((to, msg)) or True
GROUP_OK = {"ok": True}


def fake_group(msg, fallback_recipients=True):
    group.append((msg, fallback_recipients))
    return {"sent": GROUP_OK["ok"], "method": "group", "count": 1, "error": None}


bp.push_nurse_group = fake_group
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def tok(hn):
    return pe.make_token("checkin", hn, tomorrow.strftime("%Y%m%d")) if False else pe.checkin_link_for_day(hn, tomorrow).split("/hd/checkin/")[1].split("?")[0]


pe.EVENING_FROM_HOUR = 0
c = app.test_client()
setting("patient_absent_report", "on")
setting("nurse_group_id", "Gtest")

# ── 1) ปิด ──
setting("checkin_ack", "off")
r = c.post("/hd/api/v1/prehd/submit", json={"token": tok(HN_A), "symptoms": ["เจ็บอก"], "meds_taken": "ครบ"})
check("ปิด: ส่งคำตอบได้ + flagged", r.status_code == 200 and (r.get_json() or {}).get("flagged"), r.get_json())
check("ปิด: 🚨 ส่งตรงเข้ากลุ่มแบบเดิม ไม่มีรหัส C", len(direct) == 1 and direct[0][0] == "Gtest" and "รับทราบ C" not in direct[0][1] and not group, (direct, group))
cur.execute("SELECT COUNT(*) FROM hd_order_acks WHERE hn = ANY(%s)", (ALL,))
check("ปิด: ไม่สร้างรายการรหัส C", cur.fetchone()[0] == 0)
old_msg = direct[0][1]

# ── 2) เปิด ──
setting("checkin_ack", "on")
direct.clear()
r = c.post("/hd/api/v1/prehd/submit", json={"token": tok(HN_A), "symptoms": ["เจ็บอก"], "meds_taken": "ครบ"})
check("เปิด: 🚨 ไปทาง push_nurse_group (สำรองรายคนได้) + มีรหัส", len(group) == 1 and group[0][1] is True and "รับทราบ C" in group[0][0] and not direct, (group, direct))
check("เปิด: เนื้อข้อความเดิมครบ + ต่อท้ายรหัสเท่านั้น", group[0][0].startswith(old_msg), group[0][0][:120])
cur.execute("SELECT id, kind, relayed, ref_id FROM hd_order_acks WHERE hn = %s", (HN_A,))
rows = cur.fetchall()
check("บันทึกรายการ kind=checkin · ส่งถึง LINE · มี ref", len(rows) == 1 and rows[0][1] == "checkin" and rows[0][2] and rows[0][3], rows)
CA = rows[0][0]
r = c.post("/hd/api/v1/prehd/submit", json={"token": tok(HN_A), "symptoms": ["เจ็บอก"], "meds_taken": "ครบ", "weight_home": 60})
check("กดส่งซ้ำอาการเดิม → ไม่ส่งข้อความซ้ำ", len(group) == 1 and r.status_code == 200, group)
r = c.post("/hd/api/v1/prehd/submit", json={"token": tok(HN_B), "symptoms": [], "meds_taken": "ครบ", "attend": "absent", "attend_reason": "ไม่สบาย"})
check("แจ้งไม่มา → มีรหัส C", len(group) == 2 and "รับทราบ C" in group[1][0] and "มาไม่ได้" in group[1][0], group[-1:])
cur.execute("SELECT id, kind, ref_id FROM hd_order_acks WHERE hn = %s", (HN_B,))
rb = cur.fetchall()
check("บันทึก kind=attend + ref ป้ายแจ้งไม่มา", len(rb) == 1 and rb[0][1] == "attend" and rb[0][2], rb)
CB = rb[0][0]
r = c.post("/hd/api/v1/prehd/submit", json={"token": tok(HN_C), "symptoms": [], "meds_taken": "ครบ"})
check("ตอบปกติ → ไม่ส่งข้อความรายคน", len(group) == 2 and not direct, (group, direct))
GROUP_OK["ok"] = False
r = c.post("/hd/api/v1/prehd/submit", json={"token": tok(HN_C), "symptoms": ["หอบเหนื่อย"], "meds_taken": "ครบ"})
GROUP_OK["ok"] = True
cur.execute("SELECT id, relayed FROM hd_order_acks WHERE hn = %s", (HN_C,))
rc = cur.fetchall()
check("LINE ส่งไม่สำเร็จ → บันทึก relayed = false (รู้ว่าไม่ถึง)", len(rc) == 1 and rc[0][1] is False, rc)

# ── 3) รับทราบ ──
check("อ่านหลายรหัส", lb.order_ack_ids(f"รับทราบ C{CA} c{CB}") == [CA, CB] and lb.order_ack_ids(f"รับทราบ C{CA}, C{CB}") == [CA, CB])
check("รหัสเดียวแบบเดิมยังใช้ได้", lb.parse_hd_ack("รับคำสั่ง C12") == (12, "order_ack") and lb.order_ack_ids("รับคำสั่ง C12") == [12])
check("ข้อความทั่วไปไม่ชน", lb.parse_hd_ack("รับทราบ C12 ค่ะ ขอบคุณ") is None and lb.parse_hd_ack("รับทราบค่ะ") is None and lb.parse_hd_ack("c1234567") is None)
ans = lb.hd_alert_ack_line(f"รับทราบ C{CA} C{CB}", "สมศรี ใจดี")
check("ตอบบรรทัดเดียวต่อรหัส + มีชื่อผู้รับ", ans.count("\n") == 1 and f"✅ C{CA} รับทราบแล้ว · สมศรี ใจดี" in ans and f"✅ C{CB} รับทราบแล้ว" in ans, ans)
cur.execute("SELECT ack_by FROM hd_order_acks WHERE id = ANY(%s) ORDER BY id", ([CA, CB],))
check("บันทึกชื่อผู้รับทราบ", [x[0] for x in cur.fetchall()] == ["สมศรี ใจดี"] * 2)
cur.execute("SELECT handled_by, handled_action FROM hd_attendance_reports WHERE hn = %s", (HN_B,))
hb = cur.fetchone()
check("แจ้งไม่มา: ป้ายแดชบอร์ดเป็นรับทราบด้วย (ไม่ยกเลิกรอบ)", hb and hb[0] == "สมศรี ใจดี" and hb[1] == "noted", hb)
ans2 = lb.hd_alert_ack_line(f"รับทราบ C{CA}", "อีกคน")
check("รับซ้ำ → บอกว่าใครรับไปแล้ว", "มีผู้รับทราบแล้ว (สมศรี ใจดี" in ans2, ans2)

# ── 4) เตือนซ้ำ ──
cur.execute("""INSERT INTO hd_order_acks (kind, hn, summary, relayed, sent_at) VALUES
               ('checkin', %s, 'itest-อาการ1', TRUE, NOW() - interval '40 minutes'),
               ('attend', %s, 'itest-ไม่มา', TRUE, NOW() - interval '35 minutes'),
               ('checkin', %s, 'itest-ใหม่', TRUE, NOW() - interval '5 minutes'),
               ('esa', %s, 'itest-คำสั่งแพทย์', TRUE, NOW() - interval '40 minutes') RETURNING id""", (HN_A, HN_B, HN_A, HN_A))
ids = [x[0] for x in cur.fetchall()]
conn.commit()
noon = datetime.now(timezone.utc).replace(hour=5, minute=0, second=0, microsecond=0)     # 12:00 ไทย
cur.execute("UPDATE hd_order_acks SET sent_at = %s - (NOW() - sent_at) WHERE id = ANY(%s)", (noon, ids))
conn.commit()
g2, ph = [], []
c2 = pgshim.connect()
quiet = oa.run_checkin_reminders(c2, lambda m: g2.append(m) or {"sent": True}, ph.append, now=noon.replace(hour=16))   # 23:00 ไทย
check("22:00–06:00 ไม่เตือน", quiet.get("quiet") and not g2, quiet)
o1 = oa.run_checkin_reminders(c2, lambda m: g2.append(m) or {"sent": True}, ph.append, now=noon)
check("เตือนรวมข้อความเดียว 2 รายการ (รายการใหม่ 5 นาทียังไม่เตือน)", len(g2) == 1 and o1["reminded"] == 2 and f"C{ids[0]}" in g2[0] and f"C{ids[1]}" in g2[0] and f"C{ids[2]}" not in g2[0], (o1, g2))
check("ข้อความเตือนบอกวิธีตอบหลายรหัส", f'รับทราบ C{ids[0]} C{ids[1]}' in g2[0], g2[0])
check("ไม่ปนคำสั่งแพทย์", f"C{ids[3]}" not in g2[0])
check("ครั้งแรกยังไม่แจ้งแพทย์", not ph and o1["escalated"] == 0)
o_same = oa.run_checkin_reminders(c2, lambda m: g2.append(m) or {"sent": True}, ph.append, now=noon + timedelta(minutes=5))
check("ยังไม่ถึงรอบ 60 นาที → ไม่เตือนซ้ำ", len(g2) == 1, o_same)
o2 = oa.run_checkin_reminders(c2, lambda m: g2.append(m) or {"sent": True}, ph.append, now=noon + timedelta(minutes=30))
check("ครั้งที่ 2: เตือนกลุ่ม + แจ้งแพทย์เฉพาะ 🚨", len(g2) == 2 and len(ph) == 1 and f"C{ids[0]}" in ph[0] and f"C{ids[1]}" not in ph[0], (o2, ph))
o3 = oa.run_checkin_reminders(c2, lambda m: g2.append(m) or {"sent": True}, ph.append, now=noon + timedelta(minutes=90))
check("ครบ 2 ครั้งแล้วไม่เตือนรายการเดิมอีก", f"C{ids[0]}" not in (g2[2] if len(g2) > 2 else ""), g2[2:])
g3 = []
oo = oa.run_reminders(c2, lambda m: g3.append(m) or {"sent": True}, None, now=noon)
check("ตัวเตือนคำสั่งแพทย์เดิม: เตือนเฉพาะคำสั่งแพทย์ ไม่แตะรายการเช็คอิน",
      any(f"C{ids[3]}" in m for m in g3) and not any(f"C{ids[0]}" in m or f"C{ids[1]}" in m for m in g3), g3)
c2.close()

# ── 5) สรุปค่ำ ──
c3 = pgshim.connect()
d = cd.collect(c3, today)
c3.close()
d["roster"] = [r for r in d["roster"] if r["hn"] in ALL]
txt = cd.text(d, "https://x")
check("สรุปค่ำ: นับ นัด 3 · ตอบแล้ว 3", "นัด 3 คน · ตอบแล้ว 3 · ยังไม่ตอบ 0" in txt, txt)
check("สรุปค่ำ: ปกติ 0 · มีอาการ 2 · แจ้งไม่มา 1", "✅ ปกติ 0 · 🚨 มีอาการ 2 · 🙋 แจ้งไม่มา/เลื่อน/สาย 1" in txt, txt)
check("สรุปค่ำ: บอกผู้รับทราบ", "โดย สมศรี ใจดี" in txt, txt)
check("สรุปค่ำ: ไม่มี HN", "HN" not in txt, txt)
d0 = dict(d, checkins={}, attend={})
check("ยังไม่มีใครตอบ → ไม่ส่ง", cd.text(d0) == "")
setting("checkin_evening_digest", "off")
with app.app_context():
    check("สวิตช์สรุปค่ำปิด → ไม่ส่ง", bp.run_checkin_digest() == {"off": True})

# cleanup
setting("checkin_ack", "off")
for t, col in (("hd_prehd_checkins", "hn"), ("hd_attendance_reports", "hn"), ("hd_order_acks", "hn"), ("hd_patient_mapping", "hn")):
    cur.execute(f"DELETE FROM {t} WHERE {col} = ANY(%s)", (ALL,))
conn.commit()
print("ALL OK" if ok else "FAILED")
sys.exit(0 if ok else 1)
