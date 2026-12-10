"""10 ธ.ค. 2569 — คำติชมพยาบาลคนที่ 3 (ก1–ก4) · PG จริง + Flask API จริง
ก1 ⚙️ vital_slot_time: BP จาก Sheet ใช้เวลาของช่อง · กรอกย้อนหลัง >30 นาทีไม่ส่ง LINE
ก2 แถวเวลาจริงไม่ทับช่องครึ่งชั่วโมง · วัด BP ด่วนระบุเวลาได้
ก3 ⚙️ weight_edit: แก้น้ำหนักรอบที่ปิดแล้ว (เหตุผล + ประวัติ + UF จริง)
ก4 ⚙️ fluid_given: สารน้ำที่ให้ + Net UF (ยกเลิก = ซ่อน)"""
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
from hd_module import fluid_given as fg  # noqa: E402
from hd_module import ui_hub as uh  # noqa: E402
from hd_module import vital_alerts as va  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

HN = "90931"
KEYS = ["vital_slot_time", "weight_edit", "fluid_given", "idh_line_level", "idh_line_once", "intra_symptoms"]
conn = pgshim.connect()
cur = conn.cursor()
ok = True
UTC = lambda: datetime.now(timezone.utc).replace(tzinfo=None)   # noqa: E731


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def setting(k, v):
    if v is None:
        cur.execute("DELETE FROM hd_settings WHERE key = %s", (k,))
    else:
        cur.execute("INSERT INTO hd_settings (key, value) VALUES (%s,%s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (k, v))
    conn.commit()
    bp._SETTING_CACHE.clear()
    uh.reset_cache()


def hhmm(ts_utc):
    return (ts_utc + timedelta(hours=7)).strftime("%H:%M")


cur.execute("SELECT value FROM hd_settings WHERE key = 'alert_recipients'")
_old_rcpt = cur.fetchone()
for k in KEYS:
    setting(k, None)
cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s", (HN,))
r = cur.fetchone()
if r:
    pid = r[0]
else:
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, is_active, schedule_days) VALUES (%s,'ทดสอบ เวลา น้ำหนัก สารน้ำ',60.0,TRUE,'mon,wed,fri') RETURNING id", (HN,))
    pid = cur.fetchone()[0]
conn.commit()
sent = []
app = Flask(__name__)
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
app.config["LINE_PUSH_FN"] = lambda to, msg: sent.append((to, msg)) or True
NUR = {"Authorization": f"Bearer {create_token(2, 'nurse.test', 'nurse')}"}
DOC = {"Authorization": f"Bearer {create_token(1, 'doc.test', 'physician')}"}
c = app.test_client()
setting("alert_recipients", "Udoc")
setting("idh_twin", "off")
SIDS = []
START = UTC().replace(second=0, microsecond=0) - timedelta(hours=3)


def new_session(bed, status="in_progress", days_ago=0, pre=62.0, post=None, uf=None):
    cur.execute("UPDATE hd_sessions SET status = 'completed' WHERE patient_id = %s AND status::text IN ('in_progress','scheduled')", (pid,))
    cur.execute("""INSERT INTO hd_sessions (patient_id, bed_number, status, session_date, shift, uf_goal, started_at, ended_at, pre_weight, post_weight, actual_uf)
                   VALUES (%s,%s,%s,CURRENT_DATE - %s,'morning',2000,%s,%s,%s,%s,%s) RETURNING id""",
                (pid, bed, status, days_ago, START - timedelta(days=days_ago),
                 (START - timedelta(days=days_ago) + timedelta(hours=4)) if status == "completed" else None, pre, post, uf))
    s = cur.fetchone()[0]
    cur.execute("INSERT INTO hd_vital_signs (session_id, phase, recorded_at, sbp, dbp, heart_rate) VALUES (%s,'pre',%s,160,90,78)", (s, START - timedelta(days=days_ago, minutes=10)))
    conn.commit()
    SIDS.append(s)
    return s


def sheet(sid, slot, sbp, **extra):
    va._LAST_PUSH.clear()
    n0 = len(sent)
    rr = c.post(f"/hd/api/v1/sessions/{sid}/flowsheet", headers=NUR, json=dict({"slot_time": slot, "sbp": sbp, "dbp": 70, "pr": 80}, **extra))
    assert rr.status_code in (200, 201), (rr.status_code, rr.data[:200])
    return [m for _, m in sent[n0:]]


def vital_of(sid, sbp):
    cur.execute("SELECT recorded_at FROM hd_vital_signs WHERE session_id = %s AND sbp = %s AND phase::text = 'intra' ORDER BY id DESC LIMIT 1", (sid, sbp))
    r = cur.fetchone()
    conn.commit()
    return r[0] if r else None


def near(a, b, mins=2):
    return a is not None and abs((a - b).total_seconds()) <= mins * 60


# ───────── ก1 ปิด (ค่าเริ่มต้น): เวลา = ตอนกดบันทึก · ส่ง LINE เหมือนเดิม ─────────
s0 = new_session(26)
slot_old = hhmm(START + timedelta(minutes=30))
m = sheet(s0, slot_old, 131)
check("ก1 ปิด: BP ช่องเมื่อ 2.5 ชม.ก่อน ถูกประทับเป็นเวลาที่กด (แบบเดิม)", near(vital_of(s0, 131), UTC()))
check("ก1 ปิด: ส่ง LINE 🟡 เหมือนเดิม", len(m) == 1, m)

# ───────── ก1 เปิด ─────────
setting("vital_slot_time", "on")
s1 = new_session(27)
slot1 = hhmm(START + timedelta(minutes=30))
m = sheet(s1, slot1, 132)
check("ก1 เปิด: BP ใช้เวลาของช่อง (เริ่มฟอก + 30 นาที)", near(vital_of(s1, 132), START + timedelta(minutes=30), 1), vital_of(s1, 132))
cur.execute("SELECT COUNT(*) FROM hd_clinical_alerts WHERE session_id = %s AND alert_type = 'idh'", (s1,))
check("ก1 เปิด: ค่าย้อนหลัง >30 นาที — มีแจ้งเตือนบนหน้าเว็บ แต่ไม่ส่ง LINE", m == [] and cur.fetchone()[0] == 1, m)
conn.commit()
now_slot = hhmm(UTC() - timedelta(minutes=5))
cur.execute("UPDATE hd_clinical_alerts SET created_at = created_at - INTERVAL '40 minutes' WHERE session_id = %s", (s1,))
conn.commit()
m = sheet(s1, now_slot, 128)
check("ก1 เปิด: ค่าที่เพิ่งวัด (5 นาทีก่อน) → ใช้เวลานั้น และส่ง LINE ตามปกติ", near(vital_of(s1, 128), UTC() - timedelta(minutes=5), 2) and len(m) == 1, (vital_of(s1, 128), m))
fut = hhmm(UTC() + timedelta(minutes=40))
sheet(s1, fut, 150)
check("ก1 เปิด: ช่องเวลาอนาคต → ใช้เวลาที่กดบันทึก (ไม่ลงเวลาล่วงหน้า)", near(vital_of(s1, 150), UTC()))
m = sheet(s1, slot1, 104)
check("ก1 เปิด: แก้ค่าในช่องเก่า → ไม่ส่ง LINE เหมือนเพิ่งเกิด", m == [], m)
cur.execute("SELECT sbp, recorded_at FROM hd_vital_signs WHERE session_id = %s AND phase::text = 'intra' ORDER BY recorded_at", (s1,))
order = [r[0] for r in cur.fetchall()]
conn.commit()
check("ก1 เปิด: ลำดับ BP ตามเวลาวัดจริง (ช่องเก่ามาก่อน)", order == [104, 128, 150], order)
check("ก1: ช่องเวลาอ่านไม่ได้ → ใช้เวลาที่กด", bp._parse_entry_time("xx") is None)


# ───────── ก2 แถวเวลาจริง + วัด BP ด่วนระบุเวลา ─────────
exact = hhmm(START + timedelta(minutes=37))
sheet(s1, exact, 118)
cur.execute("SELECT slot_time, sbp FROM hd_flowsheet WHERE session_id = %s ORDER BY slot_time", (s1,))
rows = dict(cur.fetchall())
conn.commit()
check("ก2: แถวเวลาจริง (เริ่ม+37 นาที) เป็นแถวแยก ไม่ทับช่องครึ่งชั่วโมง", rows.get(exact) == 118 and rows.get(slot1) == 104, rows)
check("ก2: BP ของแถวเวลาจริงใช้เวลานั้น", near(vital_of(s1, 118), START + timedelta(minutes=37), 1))
g = c.get(f"/hd/api/v1/sessions/{s1}/flowsheet", headers=NUR).get_json()
check("ก2: API ของ Sheet ส่งแถวเวลาจริงกลับมาด้วย (หน้าเว็บนำไปแสดง)", exact in [r["slot_time"] for r in g["rows"]])
t_q = hhmm(UTC() - timedelta(minutes=50))
va._LAST_PUSH.clear()
n0 = len(sent)
rr = c.post(f"/hd/api/v1/sessions/{s1}/quick-vital", headers=NUR, json={"sbp": 137, "dbp": 72, "hr": 80, "time": t_q})
check("ก2: วัด BP ด่วนระบุเวลา 50 นาทีก่อน → ใช้เวลานั้น ไม่ส่ง LINE", rr.status_code == 200 and near(vital_of(s1, 137), UTC() - timedelta(minutes=50), 2) and len(sent) == n0, (vital_of(s1, 137), sent[n0:]))
rr = c.post(f"/hd/api/v1/sessions/{s1}/quick-vital", headers=NUR, json={"sbp": 139, "dbp": 72, "hr": 80})
check("ก2: วัด BP ด่วนไม่ระบุเวลา → ตอนนี้ (เหมือนเดิม)", rr.status_code == 200 and near(vital_of(s1, 139), UTC()))
setting("vital_slot_time", None)
rr = c.post(f"/hd/api/v1/sessions/{s1}/quick-vital", headers=NUR, json={"sbp": 141, "dbp": 72, "hr": 80, "time": t_q})
check("ก2 ปิดสวิตช์: ส่งเวลามาก็ไม่ใช้ (เหมือนเดิม)", near(vital_of(s1, 141), UTC()))

setting("vital_slot_time", "on")
s1b = new_session(25)
sheet(s1b, hhmm(START - timedelta(minutes=20)), 149)       # ช่องแรกปัดลง → เวลาอยู่ก่อนค่าก่อนฟอก (START−10 นาที)
check("ก1 เปิด: ช่องที่อยู่ก่อนค่าก่อนฟอก → เลื่อนมาอยู่หลังค่าก่อนฟอก 1 นาที (ค่าก่อนฟอกยังเป็นค่าแรก)",
      near(vital_of(s1b, 149), START - timedelta(minutes=9), 0.2), vital_of(s1b, 149))
with app.test_request_context():
    check("ก1 เปิด: ระบบแจ้งเตือนยังถือ 160 เป็นค่าก่อนฟอก", va.session_context(cur, s1b)["pre_sbp"] == 160)
conn.commit()
setting("vital_slot_time", None)

# ───────── ก3 แก้น้ำหนัก ─────────
s3 = new_session(28, status="completed", pre=65.2, post=60.0, uf=5200)      # UF เดิม = ผลต่างน้ำหนัก
W = f"/hd/api/v1/sessions/{s3}/weights"
rr = c.put(W, headers=NUR, json={"pre_weight": 62.5, "reason": "พิมพ์ผิด"})
check("ก3 ปิด: 404 ไม่แก้อะไร", rr.status_code == 404)
setting("weight_edit", "on")
check("ก3: ไม่มีเหตุผล → 400", c.put(W, headers=NUR, json={"pre_weight": 62.5}).status_code == 400)
check("ก3: น้ำหนักนอกช่วง → 400", c.put(W, headers=NUR, json={"pre_weight": 620, "reason": "พิมพ์ผิด"}).status_code == 400)
check("ก3: ผลต่างผิดปกติ (ก่อน 75 หลัง 60) → 400", c.put(W, headers=NUR, json={"pre_weight": 75, "reason": "พิมพ์ผิด"}).status_code == 400)
check("ก3: ไม่ได้เปลี่ยนค่า → 400", c.put(W, headers=NUR, json={"pre_weight": 65.2, "reason": "พิมพ์ผิด"}).status_code == 400)
rr = c.put(W, headers=NUR, json={"pre_weight": 62.5, "reason": "พิมพ์ผิด 65.2 ต้องเป็น 62.5"})
j = rr.get_json()
cur.execute("SELECT pre_weight, post_weight, actual_uf, notes FROM hd_sessions WHERE id = %s", (s3,))
row = cur.fetchone()
conn.commit()
check("ก3: แก้น้ำหนักก่อนฟอก 65.2→62.5 · UF จริงคำนวณใหม่ 5200→2500 · จดลง notes", rr.status_code == 200 and float(row[0]) == 62.5 and float(row[1]) == 60.0
      and float(row[2]) == 2500 and j["uf_recalculated"] and "[แก้น้ำหนัก ก่อนฟอก 65.2→62.5" in (row[3] or "") and "พิมพ์ผิด" in row[3], (rr.status_code, j, row))
s3b = new_session(29, status="completed", pre=63.0, post=60.5, uf=2700)     # UF เดิม = ค่าจากเครื่อง (ไม่เท่าผลต่าง)
rr = c.put(f"/hd/api/v1/sessions/{s3b}/weights", headers=NUR, json={"post_weight": 60.8, "reason": "ชั่งใหม่"})
cur.execute("SELECT post_weight, actual_uf FROM hd_sessions WHERE id = %s", (s3b,))
row = cur.fetchone()
conn.commit()
check("ก3: UF จริงเป็นค่าจากเครื่อง → แก้น้ำหนักแล้ว UF จริงไม่ถูกแตะ", rr.status_code == 200 and float(row[0]) == 60.8 and float(row[1]) == 2700 and not rr.get_json()["uf_recalculated"], (rr.get_json(), row))
s3c = new_session(30, status="completed", days_ago=9, pre=63.0, post=60.5, uf=2500)
check("ก3: รอบเก่ากว่า 7 วัน พยาบาลแก้ไม่ได้", c.put(f"/hd/api/v1/sessions/{s3c}/weights", headers=NUR, json={"post_weight": 60.9, "reason": "ชั่งใหม่"}).status_code == 403)
check("ก3: รอบเก่ากว่า 7 วัน แพทย์แก้ได้", c.put(f"/hd/api/v1/sessions/{s3c}/weights", headers=DOC, json={"post_weight": 60.9, "reason": "ชั่งใหม่"}).status_code == 200)
s3d = new_session(31)
check("ก3: รอบที่กำลังฟอก → 400 (ใช้ปุ่มแก้ไขข้อมูลก่อนฟอกเดิม)", c.put(f"/hd/api/v1/sessions/{s3d}/weights", headers=NUR, json={"pre_weight": 61, "reason": "พิมพ์ผิด"}).status_code == 400)
check("ก3: ไม่พบรอบ → 404", c.put("/hd/api/v1/sessions/99999999/weights", headers=NUR, json={"pre_weight": 61, "reason": "พิมพ์ผิด"}).status_code == 404)

# ───────── ก4 สารน้ำ + Net UF ─────────
F = f"/hd/api/v1/sessions/{s3d}/fluids"
check("ก4 ปิด: GET ตอบ enabled:false · POST 404", c.get(F, headers=NUR).get_json() == {"enabled": False} and c.post(F, headers=NUR, json={"type": "NSS", "ml": 100}).status_code == 404)
setting("fluid_given", "on")
fg._ready["ok"] = False
j = c.get(F, headers=NUR).get_json()
check("ก4: ยังไม่มีรายการ → ว่าง Net UF ยังไม่มี", j["enabled"] and j["items"] == [] and j["total_ml"] == 0 and j["net_uf_ml"] is None, j)
check("ก4: ปริมาณผิด (0 / 5000 / ตัวอักษร) → 400", all(c.post(F, headers=NUR, json={"type": "NSS", "ml": x}).status_code == 400 for x in (0, 5000, "abc")))
check("ก4: ไม่เลือกชนิด → 400", c.post(F, headers=NUR, json={"type": "", "ml": 100}).status_code == 400)
check("ก4: เวลาอนาคต → 400", c.post(F, headers=NUR, json={"type": "NSS", "ml": 100, "time": hhmm(UTC() + timedelta(minutes=30))}).status_code == 400)
t1 = hhmm(START + timedelta(minutes=70))
r1 = c.post(F, headers=NUR, json={"type": "NSS", "ml": 200, "time": t1, "note": "ความดันตก"})
r2 = c.post(F, headers=NUR, json={"type": "50% Glucose", "ml": 50})
j = r2.get_json()
check("ก4: บันทึก NSS 200 + Glucose 50 → รวม 250 เรียงตามเวลาให้", r1.status_code == 201 and r2.status_code == 201 and j["total_ml"] == 250
      and [i["type"] for i in j["items"]] == ["NSS", "50% Glucose"] and j["items"][0]["note"] == "ความดันตก", j)
cur.execute("SELECT given_at FROM hd_fluid_given WHERE id = %s", (r1.get_json()["id"],))
check("ก4: เวลาที่ให้ตามที่ระบุ (เริ่ม+70 นาที)", near(cur.fetchone()[0], START + timedelta(minutes=70), 1))
conn.commit()
check("ก4: ยังไม่มี UF จากเครื่อง → Net UF ยังไม่แสดง", j["uf_ml"] is None and j["net_uf_ml"] is None, j)
cur.execute("INSERT INTO hd_uf_records (session_id, recorded_at, uf_removed, uf_rate) VALUES (%s, NOW(), 1800, 600)", (s3d,))
cur.execute("SELECT uf_goal, actual_uf, pre_weight FROM hd_sessions WHERE id = %s", (s3d,))
before = cur.fetchone()
conn.commit()
j = c.get(F, headers=NUR).get_json()
check("ก4: Net UF = UF เครื่อง 1800 − สารน้ำ 250 = 1550", j["uf_ml"] == 1800 and j["net_uf_ml"] == 1550, j)
rr = c.put(f"{F}/{r2.get_json()['id']}/hide", headers=NUR, json={"reason": "ลงผิด"})
j = rr.get_json()
cur.execute("SELECT COUNT(*), COUNT(*) FILTER (WHERE hidden), MAX(hidden_reason) FROM hd_fluid_given WHERE session_id = %s", (s3d,))
cnt = cur.fetchone()
check("ก4: ยกเลิกรายการ = ซ่อน (แถวยังอยู่ครบ + เหตุผล) · รวมเหลือ 200 · Net UF 1600", rr.status_code == 200 and j["total_ml"] == 200 and j["net_uf_ml"] == 1600
      and tuple(cnt) == (2, 1, "ลงผิด"), (j, cnt))
check("ก4: ยกเลิกซ้ำ → 404", c.put(f"{F}/{r2.get_json()['id']}/hide", headers=NUR, json={}).status_code == 404)
# ── สูตรแพทย์ (10 ธ.ค. เย็น): Total UF เครื่อง = Net UF goal + น้ำเข้า − น้ำออก · ต่อแบบคู่ 200 / ต่อทีละสาย 0 ──
C = F + "/conn"
check("ก4 สูตร: วิธีต่อสายผิด → 400", c.put(C, headers=NUR, json={"mode": "x"}).status_code == 400 and c.put(C, headers=NUR, json={}).status_code == 400)
j = c.put(C, headers=NUR, json={"mode": "paired"}).get_json()
check("ก4 สูตร: ต่อแบบคู่ → น้ำเข้าตั้งต้น 200 · น้ำเข้า 400 · Net UF 1800−400 = 1400 · Net ตามเป้า 2000−400 = 1600",
      (j["conn"], j["base_ml"], j["extra_ml"], j["in_ml"], j["net_uf_ml"], j["goal_ml"], j["net_goal_ml"]) == ("paired", 200, 200, 400, 1400, 2000, 1600), j)
j = c.put(C, headers=NUR, json={"mode": "single"}).get_json()
cur.execute("SELECT COUNT(*), COUNT(*) FILTER (WHERE hidden) FROM hd_fluid_given WHERE session_id = %s AND direction = 'conn'", (s3d,))
cc = tuple(cur.fetchone())
conn.commit()
check("ก4 สูตร: เปลี่ยนเป็นต่อทีละสาย → ตั้งต้น 0 · น้ำเข้า 200 · Net UF 1600 · ของเดิมซ่อนไว้ไม่ลบ", (j["conn"], j["base_ml"], j["in_ml"], j["net_uf_ml"]) == ("single", 0, 200, 1600) and cc == (2, 1), (j, cc))
c.put(C, headers=NUR, json={"mode": "paired"})
r3 = c.post(F, headers=NUR, json={"type": "NSS", "ml": 100, "direction": "in"})
j = r3.get_json()
check("ก4 สูตร: ให้ NSS 100 เพิ่ม → บอกผล 2 ทาง (ไม่ปรับเครื่อง Net เหลือ 1500 · คง Net เดิม ตั้งเครื่อง 2100)",
      r3.status_code == 201 and j["in_ml"] == 500 and j.get("hint") == {"added_ml": 100, "goal_ml": 2000, "net_if_unchanged": 1500, "set_to_keep": 2100}, j)
r4 = c.post(F, headers=NUR, json={"type": "ปัสสาวะ", "ml": 150, "direction": "out"})
j = r4.get_json()
check("ก4 สูตร: น้ำออก (ปัสสาวะ 150) → บวกกลับ Net UF = 1800 − 500 + 150 = 1450 · ไม่ปนกับน้ำเข้า · ไม่มี hint",
      r4.status_code == 201 and j["out_ml"] == 150 and j["in_ml"] == 500 and j["net_uf_ml"] == 1450 and [i["type"] for i in j["outs"]] == ["ปัสสาวะ"]
      and all(i["type"] != "ปัสสาวะ" for i in j["items"]) and "hint" not in j, j)
check("ก4 สูตร: direction แปลก (conn / xyz) ทาง POST → 400", all(c.post(F, headers=NUR, json={"type": "NSS", "ml": 100, "direction": d}).status_code == 400 for d in ("conn", "xyz")))
cur.execute("INSERT INTO hd_flowsheet (session_id, slot_time, total_uf) VALUES (%s, '23:59', 2100)", (s3d,))
conn.commit()
j = c.get(F, headers=NUR).get_json()
check("ก4 สูตร: Total UF เครื่อง ใช้ค่าสะสมสูงสุดจากเครื่อง (Sheet 2100 > บันทึก UF 1800) → Net 1750", j["uf_ml"] == 2100 and j["net_uf_ml"] == 1750 and j["out_types"] == list(fg.OUT_TYPES), j)
cur.execute("DELETE FROM hd_flowsheet WHERE session_id = %s AND slot_time = '23:59'", (s3d,))
conn.commit()
cur.execute("SELECT uf_goal, actual_uf, pre_weight FROM hd_sessions WHERE id = %s", (s3d,))
check("ก4: ไม่แตะเป้า UF / UF จริง / น้ำหนักของรอบ", tuple(cur.fetchone()) == tuple(before))
conn.commit()
html = c.get(f"/hd/api/v1/sessions/{s3d}/export-summary", headers=NUR).get_data(as_text=True)
check("ก4: ใบสรุปรอบแยกช่อง Total UF เครื่อง · น้ำเข้า · น้ำออก · Net UF",
      all(x in html for x in ('<span class="label">Total UF เครื่อง</span><span class="value">1800 mL</span>',
                              '<span class="label">น้ำเข้าระหว่างฟอก</span><span class="value">500 mL (ต่อแบบคู่ 200 + NSS 200 + NSS 100)</span>',
                              '<span class="label">น้ำออกอื่น</span><span class="value">150 mL (ปัสสาวะ 150)</span>',
                              '<span class="label">Net UF</span><span class="value">1450 mL</span>')))
setting("fluid_given", None)
html = c.get(f"/hd/api/v1/sessions/{s3d}/export-summary", headers=NUR).get_data(as_text=True)
check("ก4 ปิด: ใบสรุปรอบไม่มีบรรทัดสารน้ำ (เหมือนเดิม)", "น้ำเข้าระหว่างฟอก" not in html and "Total UF เครื่อง" not in html and "Net UF" not in html)
check("ก4: ไม่พบรอบ → 404", (setting("fluid_given", "on") or c.get("/hd/api/v1/sessions/99999999/fluids", headers=NUR).status_code) == 404)
# เทียบกับน้ำหนักที่ลดจริง (รอบที่ปิดแล้ว): เครื่อง 3200 − ต่อคู่ 200 = Net 3000 แต่น้ำหนักลด 2500 → ต่าง 500 > 300 → ขึ้นหมายเหตุ
s4 = new_session(32, status="completed", pre=65.0, post=62.5, uf=2500)
cur.execute("INSERT INTO hd_uf_records (session_id, recorded_at, uf_removed, uf_rate) VALUES (%s, NOW(), 3200, 800)", (s4,))
conn.commit()
F4 = f"/hd/api/v1/sessions/{s4}/fluids"
j = c.put(F4 + "/conn", headers=NUR, json={"mode": "paired"}).get_json()
check("ก4 สูตร: Total UF เครื่องไม่ใช้ UF จริงของรอบ (2500 จากน้ำหนัก) · Net 3000 ต่างจากน้ำหนักลด 2500 เกิน 300 → ขึ้นหมายเหตุ",
      (j["uf_ml"], j["net_uf_ml"], j["weight_loss_ml"], j["weight_gap_ml"], j["weight_flag"]) == (3200, 3000, 2500, -500, True), j)
j = c.post(F4, headers=NUR, json={"type": "NSS", "ml": 300}).get_json()
check("ก4 สูตร: ลงน้ำที่ลืม (NSS 300) → Net 2700 ต่าง 200 ไม่เกินเกณฑ์ → หมายเหตุหาย · รอบปิดแล้วไม่มี hint", j["net_uf_ml"] == 2700 and j["weight_flag"] is False and "hint" not in j, j)
cur.execute("SELECT uf_goal, actual_uf, pre_weight, post_weight FROM hd_sessions WHERE id = %s", (s4,))
check("ก4 สูตร: ไม่แตะตัวเลขของรอบที่ปิดแล้ว", tuple(float(x) for x in cur.fetchone()) == (2000.0, 2500.0, 65.0, 62.5))
conn.commit()

# ───────── เก็บกวาด ─────────
for k in KEYS:
    setting(k, None)
setting("alert_recipients", _old_rcpt[0] if _old_rcpt else None)
cur.execute("DELETE FROM hd_fluid_given WHERE session_id = ANY(%s)", (SIDS,))
for t in ("hd_clinical_alerts", "hd_vital_signs", "hd_uf_records", "hd_flowsheet"):
    cur.execute(f"DELETE FROM {t} WHERE session_id = ANY(%s)", (SIDS,))
cur.execute("UPDATE hd_sessions SET status = 'completed' WHERE id = ANY(%s)", (SIDS,))
conn.commit()
print("\nผล:", "ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
