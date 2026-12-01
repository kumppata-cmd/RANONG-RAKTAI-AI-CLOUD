"""1 ธ.ค. 2569 (ช) — คุณภาพการแจ้งเตือนบน PG จริง + Flask API จริง:
ยืนยัน/ชั่วคราว/ไม่วัดซ้ำ · ทำนายถูก · IDH เตือนล่วงหน้า · ค่าวิกฤตไม่มี alert · 👎 ตอนรับทราบ · ไม่มีคอลัมน์ feedback ก็ทำงาน"""
import os
import sys
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ.setdefault("JWT_SECRET", "integration-secret-0123456789abcdef")

from flask import Flask  # noqa: E402

from hd_module.auth import create_token  # noqa: E402
from hd_module.blueprint import hd_bp  # noqa: E402

conn = pgshim.connect()
cur = conn.cursor()
cur.execute("""TRUNCATE hd_vital_signs, hd_uf_records, hd_flowsheet, hd_clinical_alerts, hd_sessions RESTART IDENTITY CASCADE""")
cur.execute("DELETE FROM hd_settings WHERE key IN ('alert_severe_sbp','alert_sbp_drop')")
cur.execute("ALTER TABLE hd_clinical_alerts ADD COLUMN IF NOT EXISTS feedback VARCHAR(12)")
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = '801'")
cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, is_active) VALUES ('801','นางทดสอบ เตือน',55.0,TRUE) RETURNING id")
pid = cur.fetchone()[0]
t0 = datetime.utcnow() - timedelta(hours=5)
sids = []
for _ in range(3):
    cur.execute("""INSERT INTO hd_sessions (patient_id, session_date, shift, bed_number, status, started_at, pre_weight)
                   VALUES (%s, %s, 'morning', 1, 'in_progress', %s, 57) RETURNING id""", (pid, date.today(), t0))
    sids.append(cur.fetchone()[0])
S1, S2, S3 = sids


def vit(sid, minute, sbp, phase="intra", hr=80):
    cur.execute("""INSERT INTO hd_vital_signs (session_id, phase, recorded_at, sbp, dbp, heart_rate) VALUES (%s, %s::hd_vital_phase, %s, %s, 60, %s)""",
                (sid, phase, t0 + timedelta(minutes=minute), sbp, hr))


def alert(sid, minute, atype, sev, title):
    at = t0 + timedelta(minutes=minute)
    cur.execute("""INSERT INTO hd_clinical_alerts (session_id, patient_id, alert_type, severity, title, message, acknowledged, created_at, triggered_at)
                   VALUES (%s, %s, %s, %s::hd_alert_severity, %s, 'x', FALSE, %s, %s) RETURNING id""", (sid, pid, atype, sev, title, at, at))
    return cur.fetchone()[0]


# S1: ต่ำวิกฤต แล้ววัดซ้ำปกติ → ชั่วคราว
vit(S1, 0, 140, "pre"); vit(S1, 60, 85); vit(S1, 75, 110)
a1 = alert(S1, 60, "hypotension", "critical", "ความดันต่ำวิกฤต — BP 85/60")
# S2: Twin เตือน +40 → IDH จริง +60 (ลด 25) → วัดซ้ำยังต่ำ → ยืนยัน
vit(S2, 0, 150, "pre"); vit(S2, 30, 145); vit(S2, 60, 125); vit(S2, 80, 120)
alert(S2, 40, "idh_risk", "warning", "Kidney Twin เสี่ยง IDH สูง — นาง (HN 801) เตียง 1")
alert(S2, 60, "idh", "warning", "ความดันตก (IDH) — BP 125/60")
# S3: SBP 80 ไม่มี alert เลย (ช่องโหว่) · ความดันสูงไม่มีวัดซ้ำ
vit(S3, 0, 130, "pre"); vit(S3, 30, 185); vit(S3, 200, 80)
alert(S3, 30, "hypertension", "warning", "ความดันสูง — BP 185/60")
conn.commit()

app = Flask(__name__)
app.register_blueprint(hd_bp)
c = app.test_client()
DR = {"Authorization": f"Bearer {create_token(1, 'dr.test', 'physician')}"}
RN = {"Authorization": f"Bearer {create_token(2, 'rn.test', 'nurse')}"}

# 1) 👎 ตอนรับทราบ → feedback + acknowledged_at
r = c.post(f"/hd/api/v1/alerts/{a1}/acknowledge", headers=RN, json={"feedback": "not_needed"})
assert r.status_code == 200 and r.get_json()["feedback"] == "not_needed", r.data
cur.execute("SELECT acknowledged, acknowledged_at IS NOT NULL, feedback FROM hd_clinical_alerts WHERE id = %s", (a1,))
assert cur.fetchone() == (True, True, "not_needed")
r = c.post(f"/hd/api/v1/alerts/{a1}/acknowledge", headers=RN, json={"feedback": "junk"})
cur.execute("SELECT feedback FROM hd_clinical_alerts WHERE id = %s", (a1,))
assert cur.fetchone()[0] == "not_needed"
print("✔ 1 รับทราบ + 👎 ไม่จำเป็น → บันทึก feedback + เวลารับทราบ · ค่าแปลกไม่ทับ")

# 2) รายงาน
r = c.get("/hd/api/v1/alerts/quality?days=30", headers=RN)
assert r.status_code == 403
r = c.get("/hd/api/v1/alerts/quality?days=30", headers=DR)
assert r.status_code == 200, r.data[:300]
d = r.get_json()
K = {k["kind"]: k for k in d["kinds"]}
assert K["hypotension"]["transient"] == 1 and K["hypotension"]["not_needed"] == 1 and K["hypotension"]["ack_rate"] == 1.0, K["hypotension"]
assert K["idh"]["confirmed"] == 1, K["idh"]
assert K["idh_risk"]["came_true"] == 1 and K["idh_risk"]["ppv"] == 1.0, K["idh_risk"]
assert K["hypertension"]["no_followup"] == 1, K["hypertension"]
o = d["overall"]
assert o["alerts"] == 4 and o["sessions"] == 3 and o["idh_sessions"] == 3 and o["idh_warned"] == 1, o
assert o["missed_critical"] == 1 and d["missed"][0]["session_id"] == S3 and d["missed"][0]["value"] == 80, d["missed"]
assert d["suggestions"][0]["level"] == "high"
txt = str(d)
assert "801" not in txt and "นางทดสอบ" not in txt, "ห้ามมี HN/ชื่อ"
print("✔ 2 รายงาน: ชั่วคราว · ยืนยัน · ทำนายถูก · ไม่วัดซ้ำ · IDH เตือนล่วงหน้า 1/3 · ค่าวิกฤตไม่มี alert 1 · ไม่มี HN/ชื่อ")

# 3) เกณฑ์จาก ⚙️ มีผล (SBP วิกฤต 80 → S3 ค่า 80 ไม่ใช่วิกฤตแล้ว)
cur.execute("INSERT INTO hd_settings (key, value) VALUES ('alert_severe_sbp','80') ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value")
conn.commit()
d = c.get("/hd/api/v1/alerts/quality?days=30", headers=DR).get_json()
assert d["cfg"]["severe_sbp"] == 80 and d["overall"]["missed_critical"] == 0, d["overall"]
cur.execute("DELETE FROM hd_settings WHERE key = 'alert_severe_sbp'")
conn.commit()
print("✔ 3 ใช้เกณฑ์จริงใน ⚙️ (alert_severe_sbp)")

# 4) ยังไม่มีคอลัมน์ feedback (ก่อน boot fix) → รับทราบ + รายงานยังทำงาน
cur.execute("ALTER TABLE hd_clinical_alerts DROP COLUMN feedback")
conn.commit()
a9 = alert(S3, 210, "hypotension", "critical", "ความดันต่ำวิกฤต — BP 80/60")
conn.commit()
r = c.post(f"/hd/api/v1/alerts/{a9}/acknowledge", headers=RN, json={"feedback": "useful"})
assert r.status_code == 200, r.data
cur.execute("SELECT acknowledged FROM hd_clinical_alerts WHERE id = %s", (a9,))
assert cur.fetchone()[0] is True
d = c.get("/hd/api/v1/alerts/quality?days=30", headers=DR).get_json()
assert d["overall"]["alerts"] == 5 and d["overall"]["feedback_on"] is False and d["overall"]["missed_critical"] == 0, d["overall"]
cur.execute("ALTER TABLE hd_clinical_alerts ADD COLUMN IF NOT EXISTS feedback VARCHAR(12)")
conn.commit()
print("✔ 4 ไม่มีคอลัมน์ feedback → รับทราบได้ตามเดิม · รายงานทำงาน")

cur.execute("TRUNCATE hd_vital_signs, hd_clinical_alerts, hd_sessions RESTART IDENTITY CASCADE")
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = '801'")
conn.commit()
print("ALL OK")
