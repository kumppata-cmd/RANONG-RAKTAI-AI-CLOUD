"""5 ธ.ค. 2569 — ป้าย Hct บนการ์ดหน้ารวม Lab — PG จริง + Flask จริง · ข้อมูลสมมติ"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
from flask import Flask  # noqa: E402

from hd_module import blueprint as bp  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

A, B, C = "90991", "90992", "90993"
conn = pgshim.connect()
cur = conn.cursor()


def wipe():
    cur.execute("DELETE FROM hd_lab_results WHERE patient_id IN (SELECT id FROM hd_patient_mapping WHERE hn = ANY(%s))", ([A, B, C],))
    cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", ([A, B, C],))
    conn.commit()


wipe()
for hn in (A, B, C):
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active) VALUES (%s,%s,TRUE)", (hn, "ทดสอบ " + hn))
ins = "INSERT INTO hd_lab_results (patient_id, lab_date, hemoglobin, hematocrit, kt_v, source) SELECT id, %s::date, %s, %s, %s, 'itest' FROM hd_patient_mapping WHERE hn = %s"
cur.execute(ins, ("2026-10-01", None, 25, 0.8, A))
cur.execute(ins, ("2026-11-02", 8.6, 26, None, A))
cur.execute(ins, ("2026-12-01", None, 24, None, A))      # แถวล่าสุดมีแต่ Hct
cur.execute(ins, ("2026-11-10", 11.2, None, 1.4, B))      # ไม่เคยมี Hct
conn.commit()

app = Flask(__name__)
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


c = app.test_client()
with app.app_context():
    H = {"Authorization": "Bearer " + create_token(2, "nurse1", "nurse")}
r = c.get("/hd/api/v1/patients/with-lab-summary", headers=H)
d = r.get_json() or {}
rows = {p["hn"]: p for p in d.get("patients", []) if p["hn"] in (A, B, C)}
check("API ตอบปกติ ไม่มี error", r.status_code == 200 and "error" not in d and len(rows) == 3, d.get("error"))
check("A: Hct = ค่าวัดจริงล่าสุด 24 (1 ธ.ค.)", rows[A]["hct"] == 24.0 and rows[A]["hct_date"] == "2026-12-01", rows[A])
check("A: Hb/Kt/V ยังมาจากแถวล่าสุดเหมือนเดิม (ว่าง) — ไม่มีการแปลงจาก Hct", rows[A]["hb"] is None and rows[A]["ktv"] is None and rows[A]["lab_date"] == "2026-12-01", rows[A])
check("B: ไม่เคยมี Hct → null · Hb เดิมอยู่", rows[B]["hct"] is None and rows[B]["hb"] == 11.2 and rows[B]["ktv"] == 1.4, rows[B])
check("C: ไม่มีแล็บ → ทุกค่า null", rows[C]["hct"] is None and rows[C]["hb"] is None and rows[C]["lab_date"] is None, rows[C])
wipe()
print("\nRESULT:", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
