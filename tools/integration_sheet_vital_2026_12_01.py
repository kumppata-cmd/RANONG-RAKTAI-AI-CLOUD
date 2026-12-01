"""1 ธ.ค. 2569 — Integration บน PG จริง + Flask API จริง: HD Monitoring Sheet → vital 1 ช่องเวลา = 1 แถว
พยาบาลแจ้ง BP ซ้ำเวลาเดียวกัน: เดิมบันทึกช่องเดิมซ้ำ (เติม BFR/UF ทีหลัง) → INSERT vital ใหม่ทุกครั้ง"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ.setdefault("JWT_SECRET", "integration-secret")

from flask import Flask  # noqa: E402

from hd_module.auth import create_token  # noqa: E402
from hd_module.blueprint import hd_bp  # noqa: E402

conn = pgshim.connect()
cur = conn.cursor()
cur.execute("ALTER TABLE hd_flowsheet ADD COLUMN IF NOT EXISTS vital_id INTEGER")
cur.execute("""TRUNCATE hd_vital_signs, hd_uf_records, hd_flowsheet, hd_clinical_alerts, hd_dw_proposals, hd_lab_results, hd_lab_docs, hd_sessions,
               hd_prescriptions, hd_home_weights, hd_prehd_checkins, hd_medication_orders, hd_esa_proposals, hd_lab_proposals, hd_shadow_findings RESTART IDENTITY CASCADE""")
cur.execute("DELETE FROM hd_patient_mapping")
cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, is_active, schedule_days) VALUES ('701','นายทดสอบ ชีต',60.0,TRUE,'mon,wed,fri') RETURNING id")
pid = cur.fetchone()[0]
cur.execute("""INSERT INTO hd_sessions (patient_id, session_date, shift, bed_number, status, started_at, uf_goal, pre_weight)
               VALUES (%s, CURRENT_DATE, 'morning', 3, 'in_progress', NOW() - INTERVAL '2 hours', 2500, 62.5) RETURNING id""", (pid,))
sid = cur.fetchone()[0]
conn.commit()

app = Flask(__name__)
app.register_blueprint(hd_bp)
H = {"Authorization": f"Bearer {create_token(2, 'nurse.test', 'nurse')}"}
c = app.test_client()


def post(payload):
    r = c.post(f"/hd/api/v1/sessions/{sid}/flowsheet", headers=H, json=payload)
    assert r.status_code in (200, 201), (r.status_code, r.data[:300])
    return r.get_json()


def vitals():
    cur.execute("SELECT id, sbp, dbp, heart_rate FROM hd_vital_signs WHERE session_id = %s AND phase = 'intra' ORDER BY id", (sid,))
    return cur.fetchall()


# 1) ช่อง 08:00 บันทึก BP ครั้งแรก → vital 1 แถว ผูก vital_id
post({"slot_time": "08:00", "sbp": 120, "dbp": 80, "pr": 72})
v = vitals()
assert len(v) == 1 and v[0][1:] == (120, 80, 72), v
cur.execute("SELECT vital_id FROM hd_flowsheet WHERE session_id = %s AND slot_time = '08:00'", (sid,))
assert cur.fetchone()[0] == v[0][0]
print("✔ 1) ช่องใหม่ → vital 1 แถว + ผูก vital_id")

# 2) ช่องเดิม เติมค่าเครื่อง (BFR/VP) โดย BP เดิม → ไม่แทรก vital ใหม่
post({"slot_time": "08:00", "sbp": 120, "dbp": 80, "pr": 72, "bfr": 300, "vp": 120})
assert len(vitals()) == 1, vitals()
print("✔ 2) เติมค่าเครื่องช่องเดิม → ยัง 1 แถว (เดิมแทรกซ้ำ)")

# 3) ช่องเดิม แก้ BP → แก้แถวเดิม ไม่แทรกใหม่
post({"slot_time": "08:00", "sbp": 110, "dbp": 70, "pr": 80})
v = vitals()
assert len(v) == 1 and v[0][1:] == (110, 70, 80), v
print("✔ 3) แก้ BP ช่องเดิม → UPDATE แถวเดิม")

# 4) ช่องใหม่ 08:30 → แถวที่ 2 · ช่องที่ไม่มี SBP (UF อย่างเดียว) → ไม่แตะ vital
post({"slot_time": "08:30", "sbp": 115, "dbp": 75, "pr": 78})
post({"slot_time": "09:00", "total_uf": 1200, "ufr": 600})
assert len(vitals()) == 2, vitals()
print("✔ 4) ช่องใหม่ = แถวใหม่ · ช่อง UF อย่างเดียวไม่แตะ vital")

# 5) ย้อนกรณี DB เก่าที่ยังไม่มี vital_id: จำลองด้วยการลบ link → ครั้งถัดไปแทรกใหม่ (พฤติกรรมเดิม ไม่พัง)
cur.execute("UPDATE hd_flowsheet SET vital_id = NULL WHERE session_id = %s AND slot_time = '08:30'", (sid,))
conn.commit()
post({"slot_time": "08:30", "sbp": 115, "dbp": 75, "pr": 78, "bfr": 280})
assert len(vitals()) == 2   # record_core (ก): ค่าเดิมภายใน 2 นาที = ซ้ำ แม้ไม่มี link
print("✔ 5) ไม่มี link (แถวเก่า) → record_core กันซ้ำให้ ไม่ error")

# 6) alert: SBP 85 ที่ช่องใหม่ → มี alert · บันทึกช่องเดิมซ้ำค่าเดิม → ไม่สร้าง alert เพิ่ม
cur.execute("SELECT COUNT(*) FROM hd_clinical_alerts WHERE session_id = %s", (sid,))
n0 = cur.fetchone()[0]
post({"slot_time": "09:30", "sbp": 85, "dbp": 50, "pr": 100})
cur.execute("SELECT COUNT(*) FROM hd_clinical_alerts WHERE session_id = %s", (sid,))
n1 = cur.fetchone()[0]
post({"slot_time": "09:30", "sbp": 85, "dbp": 50, "pr": 100, "bfr": 250})
cur.execute("SELECT COUNT(*) FROM hd_clinical_alerts WHERE session_id = %s", (sid,))
n2 = cur.fetchone()[0]
assert n1 > n0 and n2 == n1, (n0, n1, n2)
print("✔ 6) alert เกิดครั้งเดียวตอน BP เปลี่ยน ไม่ซ้ำตอนเติมค่าเครื่อง")

# 7) ค. idempotency ของ Sheet: คิว offline ส่งซ้ำ key เดิม → ผลเดิม ไม่เปลี่ยนข้อมูล
r1 = post({"slot_time": "10:00", "sbp": 100, "dbp": 60, "pr": 70, "total_uf": 1500, "ufr": 700, "idempotency_key": "sheet-k-1"})
cur.execute("SELECT COUNT(*) FROM hd_flowsheet WHERE session_id = %s", (sid,))
n1 = cur.fetchone()[0]
r2 = post({"slot_time": "10:00", "sbp": 999, "dbp": 1, "pr": 1, "idempotency_key": "sheet-k-1"})   # payload ต่าง แต่ key เดิม = ส่งซ้ำ
assert r2.get("id") == r1.get("id") and r2.get("slot_time") == "10:00", (r1, r2)
cur.execute("SELECT sbp FROM hd_flowsheet WHERE session_id = %s AND slot_time = '10:00'", (sid,))
assert cur.fetchone()[0] == 100   # ไม่ถูกทับด้วย 999
print("✔ 7) Sheet idempotency: key เดิม → ผลเดิม ข้อมูลไม่เปลี่ยน")

cur.execute("""TRUNCATE hd_vital_signs, hd_uf_records, hd_flowsheet, hd_clinical_alerts, hd_sessions, hd_intra_submissions RESTART IDENTITY CASCADE""")
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = '701'")
conn.commit()
print("ALL OK")
