"""3 ธ.ค. 2569 — แก้จาก log Render (แพทย์อนุมัติ): ล็อกอินผิด 401 · ค่าความดันนอกช่วงบอกพยาบาล · Work Sheet เก็บ GCS — PG จริง + Flask จริง"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ["JWT_SECRET"] = "integration-secret-0123456789abcdef"

from flask import Flask  # noqa: E402

from hd_module import blueprint as bp  # noqa: E402
from hd_module.auth import create_token, hash_password  # noqa: E402

conn = pgshim.connect()
cur = conn.cursor()
cur.execute("""INSERT INTO hd_users (username, password_hash, full_name, role, is_active)
               VALUES ('it_fix_1203', %s, 'ทดสอบ', 'nurse', TRUE)
               ON CONFLICT (username) DO UPDATE SET password_hash = EXCLUDED.password_hash, failed_attempts = 0,
                   locked_until = NULL, is_active = TRUE
               RETURNING id""", (hash_password("right-pass-123"),))
uid = cur.fetchone()[0]
_old = "(SELECT s.id FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id WHERE p.hn = '90995')"
for _t in ("hd_flowsheet", "hd_vital_signs", "hd_clinical_alerts", "hd_uf_records"):
    cur.execute(f"DELETE FROM {_t} WHERE session_id IN {_old}")
cur.execute("DELETE FROM hd_sessions WHERE patient_id IN (SELECT id FROM hd_patient_mapping WHERE hn = '90995')")
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = '90995'")
cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active) VALUES ('90995','นายทดสอบ แก้บั๊ก',TRUE) RETURNING id")
pid = cur.fetchone()[0]
cur.execute("INSERT INTO hd_sessions (patient_id, session_date, shift, bed_number, status, started_at) VALUES (%s, CURRENT_DATE, 'morning', 9, 'in_progress', NOW() - INTERVAL '1 hour') RETURNING id", (pid,))
sid = cur.fetchone()[0]
conn.commit()


class Blob:
    def __init__(self, store, path):
        self.store, self.path, self.md5_hash = store, path, None

    def exists(self):
        return self.path in self.store

    def reload(self):
        pass

    def upload_from_string(self, data, content_type=None):
        self.store[self.path] = (len(data), content_type)


class Bucket:
    def __init__(self):
        self.store = {}

    def blob(self, path):
        return Blob(self.store, path)


class Storage:
    def __init__(self):
        self._bucket = Bucket()


app = Flask(__name__)
app.config["STORAGE_OBJ"] = Storage()
app.register_blueprint(bp.hd_bp)
c = app.test_client()
RN = {"Authorization": f"Bearer {create_token(uid, 'it_fix_1203', 'nurse')}"}

# 1) ล็อกอินผิด → 401 + ข้อความ (เดิม 500)
r = c.post("/hd/api/v1/auth/login", json={"username": "no_such_user_x", "password": "x"})
assert r.status_code == 401 and "ไม่ถูกต้อง" in r.get_json()["error"], (r.status_code, r.data[:200])
r = c.post("/hd/api/v1/auth/login", json={"username": "it_fix_1203", "password": "wrong-pass"})
assert r.status_code == 401 and "ไม่ถูกต้อง" in r.get_json()["error"], (r.status_code, r.data[:200])
cur.execute("SELECT failed_attempts FROM hd_users WHERE id = %s", (uid,))
assert cur.fetchone()[0] == 1
r = c.post("/hd/api/v1/auth/login", json={"username": "it_fix_1203", "password": "right-pass-123"})
assert r.status_code == 200 and r.get_json()["token"]
print("✔ 1 ล็อกอินชื่อ/รหัสผิด → 401 'ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง' (เดิม 500) · นับครั้งผิด · ถูก = เข้าได้")

# 2) ค่าความดันนอกช่วง → 400 + ข้อความไทย ไม่บันทึก · ปกติบันทึกได้
r = c.post(f"/hd/api/v1/sessions/{sid}/flowsheet", json={"slot_time": "10:00", "sbp": 1100, "dbp": 70, "pr": 80, "idempotency_key": "it1"}, headers=RN)
d = r.get_json()
assert r.status_code == 400 and "SBP 1100" in d["error"] and "30–300" in d["error"], (r.status_code, d)
cur.execute("SELECT COUNT(*) FROM hd_flowsheet WHERE session_id = %s", (sid,))
assert cur.fetchone()[0] == 0
r = c.post(f"/hd/api/v1/sessions/{sid}/flowsheet", json={"slot_time": "10:00", "sbp": 110, "dbp": 70, "pr": 80, "idempotency_key": "it2"}, headers=RN)
assert r.status_code in (200, 201), r.data[:300]
cur.execute("SELECT COUNT(*) FROM hd_vital_signs WHERE session_id = %s AND sbp = 110", (sid,))
assert cur.fetchone()[0] == 1
r = c.post(f"/hd/api/v1/sessions/{sid}/quick-vital", json={"sbp": 120, "dbp": 15, "hr": 70}, headers=RN)
assert r.status_code == 400 and "DBP 15" in r.get_json()["error"], r.data[:300]
r = c.post(f"/hd/api/v1/sessions/{sid}/vitals", json={"phase": "intra", "sbp": 120, "dbp": 70, "hr": 300}, headers=RN)
assert r.status_code == 400 and "PR 300" in r.get_json()["error"], r.data[:300]
print("✔ 2 Sheet/Quick BP/บันทึก vital: ค่านอกช่วง → แจ้งพยาบาลเป็นภาษาไทย ไม่บันทึกครึ่งๆ · ค่าปกติบันทึก+เข้าไทม์ไลน์")

# 3) Work Sheet → เก็บ GCS (HD-Records/WorkSheets/...) · ไม่แจ้งกลุ่ม (สวิตช์ off)
cur.execute("UPDATE hd_sessions SET status = 'completed', ended_at = NOW() WHERE id = %s", (sid,))
conn.commit()
sent = []
app.config["LINE_PUSH_FN"] = lambda to, m: sent.append(m) or True
with app.test_request_context("/"):
    res = bp._auto_worksheet_on_complete(sid)
assert res.get("ok") and res.get("gcs_path", "").startswith("HD-Records/WorkSheets/"), res
store = app.config["STORAGE_OBJ"]._bucket.store
assert store[res["gcs_path"]][1] == "application/pdf" and store[res["gcs_path"]][0] > 1000
assert "line_sent" not in res and not sent
print("✔ 3 Work Sheet PDF เก็บเข้า GCS แล้ว (เดิมไม่เคยทำงาน) · ไม่แจ้งกลุ่มพยาบาล (สวิตช์ปิด)")

cur.execute("DELETE FROM hd_flowsheet WHERE session_id = %s", (sid,))
cur.execute("DELETE FROM hd_vital_signs WHERE session_id = %s", (sid,))
cur.execute("DELETE FROM hd_clinical_alerts WHERE session_id = %s", (sid,))
cur.execute("DELETE FROM hd_uf_records WHERE session_id = %s", (sid,))
cur.execute("DELETE FROM hd_sessions WHERE id = %s", (sid,))
cur.execute("DELETE FROM hd_patient_mapping WHERE id = %s", (pid,))
cur.execute("UPDATE hd_users SET is_active = FALSE WHERE id = %s", (uid,))   # ผู้ใช้ทดสอบในฐานเครื่อง (มี audit อ้างอิง ลบไม่ได้)
conn.commit()
print("ALL OK")
