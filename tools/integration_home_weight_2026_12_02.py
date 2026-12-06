"""2 ธ.ค. 2569 — น้ำหนักบ้าน (เตือนล่วงหน้า) vs น้ำหนักคลินิก (พยาบาลยืนยัน) — PG จริง + Flask API จริง"""
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ.setdefault("JWT_SECRET", "integration-secret-0123456789abcdef")

from flask import Flask  # noqa: E402

from hd_module import home_weight as hw  # noqa: E402
from hd_module.auth import create_token  # noqa: E402
from hd_module.blueprint import hd_bp, _thai_today  # noqa: E402
from hd_module.uf_coach import HOME_WEIGHT_SQL as HW_SQL  # noqa: E402

conn = pgshim.connect()
cur = conn.cursor()
cur.execute(HW_SQL)
cur.execute("""CREATE TABLE IF NOT EXISTS hd_prehd_checkins (id SERIAL PRIMARY KEY, hn TEXT NOT NULL, checkin_date DATE NOT NULL,
               weight_home NUMERIC, symptoms TEXT, meds_taken TEXT, flagged BOOLEAN DEFAULT FALSE,
               created_at TIMESTAMPTZ DEFAULT NOW(), UNIQUE (hn, checkin_date))""")
cur.execute("ALTER TABLE hd_home_weights ADD COLUMN IF NOT EXISTS via VARCHAR(20) DEFAULT 'line'")
cur.execute("ALTER TABLE hd_sessions ADD COLUMN IF NOT EXISTS pre_weight_confirmed_by VARCHAR(80)")
cur.execute("ALTER TABLE hd_sessions ADD COLUMN IF NOT EXISTS pre_weight_confirmed_at TIMESTAMP")
HN = "80801"
cur.execute("DELETE FROM hd_home_weights WHERE hn = %s", (HN,))
cur.execute("DELETE FROM hd_prehd_checkins WHERE hn = %s", (HN,))
cur.execute("DELETE FROM hd_sessions WHERE patient_id IN (SELECT id FROM hd_patient_mapping WHERE hn = %s)", (HN,))
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = %s", (HN,))
days = "จ/พ/ศ/อ/พฤ/ส/อา"
cur.execute("""INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, is_active, schedule_days)
               VALUES (%s,'นางทดสอบ น้ำหนัก',60,TRUE,%s) RETURNING id""", (HN, days))
pid = cur.fetchone()[0]
today = _thai_today()
# ประวัติ 3 รอบ: คลินิก − บ้าน = +0.8, +0.6, +1.0 → offset +0.8
for k, (clin, home) in enumerate(((62.8, 62.0), (61.6, 61.0), (63.0, 62.0)), start=1):
    d = today - timedelta(days=2 * k)
    cur.execute("INSERT INTO hd_sessions (patient_id, session_date, shift, bed_number, status, pre_weight) VALUES (%s,%s,'morning',3,'completed',%s)",
                (pid, d, clin))
    cur.execute("INSERT INTO hd_prehd_checkins (hn, checkin_date, weight_home, symptoms) VALUES (%s,%s,%s,'สบายดี')", (HN, d, home))
# วันนี้: LINE ตอน 06:10 น. ไทย = 23:10 UTC เมื่อวาน (เดิมคิวรีแบบวันที่ UTC จะหาไม่เจอ) + เช็คอิน 06:40 น.
t_line = datetime(today.year, today.month, today.day, 6, 10) - timedelta(hours=7)
cur.execute("INSERT INTO hd_home_weights (hn, weight, via, recorded_at) VALUES (%s, 63.0, 'line', %s)", (HN, t_line))
# 7 ธ.ค. 2569: กำหนดเวลาเช็คอิน 06:40 น. ไทยให้ตายตัว (เดิมใช้ NOW() → ถ้ารันก่อน 06:10 น. เช็คอินจะ "เก่ากว่า" LINE แล้วล้ม)
t_ci = t_line + timedelta(minutes=30)
cur.execute("""INSERT INTO hd_prehd_checkins (hn, checkin_date, weight_home, symptoms, meds_taken, flagged, created_at)
               VALUES (%s,%s,63.4,'ขา/หน้าบวมมากขึ้น','ไม่ครบ',FALSE, %s)""", (HN, today, t_ci))
conn.commit()

# 1) อ่านน้ำหนักบ้านวันนี้ (ช่วงเวลาไทย) + เครื่องชั่ง
got = hw.today_for(cur, [HN], today)[HN]
assert got["weight"] == 63.4 and got["via"] == "checkin", got
off = hw.scale_offset(cur, HN)
assert off == {"offset": 0.8, "n": 3}, off
cur.execute("DELETE FROM hd_prehd_checkins WHERE hn = %s AND checkin_date = %s", (HN, today))
conn.commit()
assert hw.today_for(cur, [HN], today)[HN] == {"weight": 63.0, "via": "line", "at": t_line.isoformat() + "Z"}
cur.execute("""INSERT INTO hd_prehd_checkins (hn, checkin_date, weight_home, symptoms, meds_taken, flagged, created_at)
               VALUES (%s,%s,63.4,'ขา/หน้าบวมมากขึ้น','ไม่ครบ',FALSE, %s)""", (HN, today, t_ci))
conn.commit()
print("✔ 1 น้ำหนักบ้านวันนี้ (ช่วงเวลาไทย: LINE 06:10 น. หาเจอ) · เช็คอินใหม่กว่าใช้ก่อน · เครื่องชั่งบ้านต่ำกว่าคลินิกเฉลี่ย 0.8 (3 ครั้ง)")

app = Flask(__name__)
app.register_blueprint(hd_bp)
c = app.test_client()
RN = {"Authorization": f"Bearer {create_token(2, 'rn.test', 'nurse')}"}

# 2) last-clinical: ค่าอ้างอิง + ประมาณการ (ไม่มีค่าใดถูกเติมเป็นน้ำหนักก่อนฟอก)
d = c.get(f"/hd/api/v1/patients/{HN}/last-clinical", headers=RN).get_json()
a = d["home_assess"]
assert d["home_weight_today"]["weight"] == 63.4 and a["est_clinic"] == 64.2 and a["gain_kg"] == 4.2 and a["gain_pct"] == 7.0, a
assert a["level"] == "alert" and a["ufr_over"] is True, a
print("✔ 2 หน้า Pre-HD: บ้าน 63.4 → ประมาณที่คลินิก 64.2 (+4.2 กก. 7% DW) 🔴 · UFR ประมาณเกินเพดาน")

# 3) แดชบอร์ด: รายชื่อวันนี้มีป้ายน้ำหนักบ้าน + เช็คอิน (อาการ/ยา)
d = c.get("/hd/api/v1/dashboard/beds", headers=RN).get_json()
tp = next(x for x in d.get("today_patients", []) if x["hn"] == HN)
assert tp["home"]["level"] == "alert" and tp["home"]["via"] == "checkin" and tp["checkin"]["meds"] == "ไม่ครบ", tp
print("✔ 3 แดชบอร์ด: รายชื่อวันนี้มีป้าย ⚖️ บ้าน 🔴 + เช็คอิน (อาการ · ยาไม่ครบ)")

# 4) เริ่มฟอกด้วยน้ำหนักคลินิกที่ยืนยัน → บันทึกผู้ยืนยัน/เวลา
r = c.post("/hd/api/v1/sessions", headers=RN, json={"patient_hn": HN, "bed_number": 3, "pre_weight": 64.0,
                                                     "pre_weight_confirmed": True, "dry_weight": 60})
assert r.status_code in (200, 201), r.data[:300]
sid = r.get_json()["session_id"]
cur.execute("SELECT pre_weight, pre_weight_confirmed_by, pre_weight_confirmed_at IS NOT NULL FROM hd_sessions WHERE id = %s", (sid,))
pw, by, at = cur.fetchone()
assert float(pw) == 64.0 and by == "rn.test" and at, (pw, by, at)
s = c.get(f"/hd/api/v1/sessions/{sid}", headers=RN).get_json()
assert s["pre_weight"] == 64.0 and s["pre_weight_confirmed_by"] == "rn.test" and s["pre_weight_confirmed_at"].endswith("Z")
assert s["home_weight_today"]["weight"] == 63.4 and s["home_assess"]["level"] == "alert"
print("✔ 4 เริ่มฟอก 64.0 กก. (ยืนยัน) → บันทึกผู้ยืนยัน rn.test + เวลา · หน้า session ได้ทั้งค่าคลินิกและค่าบ้าน")

# 5) แก้น้ำหนักโดยไม่ยืนยัน → ล้างการยืนยัน · ส่งค่าเดิม (ไคลเอนต์เก่า) → ไม่ล้าง · ยืนยันใหม่ → บันทึก
r = c.put(f"/hd/api/v1/sessions/{sid}/pre-hd", headers=RN, json={"pre_weight": 64.0})
assert r.status_code == 200, r.data[:200]
cur.execute("SELECT pre_weight_confirmed_by FROM hd_sessions WHERE id = %s", (sid,))
assert cur.fetchone()[0] == "rn.test"
r = c.put(f"/hd/api/v1/sessions/{sid}/pre-hd", headers=RN, json={"pre_weight": 64.5})
cur.execute("SELECT pre_weight, pre_weight_confirmed_by FROM hd_sessions WHERE id = %s", (sid,))
pw, by = cur.fetchone()
assert float(pw) == 64.5 and by is None, (pw, by)
r = c.put(f"/hd/api/v1/sessions/{sid}/pre-hd", headers=RN, json={"pre_weight": 64.5, "pre_weight_confirmed": True})
cur.execute("SELECT pre_weight_confirmed_by FROM hd_sessions WHERE id = %s", (sid,))
assert cur.fetchone()[0] == "rn.test"
print("✔ 5 แก้ค่าไม่ยืนยัน = ล้างการยืนยัน · ส่งค่าเดิมไม่ล้าง · ยืนยันใหม่บันทึกอีกครั้ง")

# 6) การ์ดเตียง: ป้ายบ้าน + เช็คอิน
cur.execute("SELECT shift FROM hd_sessions WHERE id = %s", (sid,))
d = c.get(f"/hd/api/v1/dashboard/beds?shift={cur.fetchone()[0]}", headers=RN).get_json()
bed = next(b for b in d["beds"] if b.get("session_id") == sid)
assert bed["home"]["home"] == 63.4 and bed["checkin"]["symptoms"].startswith("ขา/หน้าบวม"), {k: bed.get(k) for k in ("home", "checkin")}
print("✔ 6 การ์ดเตียง: ป้าย ⚖️ บ้าน + เช็คอิน (แตะดูรายละเอียด)")

cur.execute("DELETE FROM hd_home_weights WHERE hn = %s", (HN,))
cur.execute("DELETE FROM hd_prehd_checkins WHERE hn = %s", (HN,))
cur.execute("DELETE FROM hd_sessions WHERE patient_id = %s", (pid,))
cur.execute("DELETE FROM hd_patient_mapping WHERE id = %s", (pid,))
conn.commit()
print("ALL OK")
