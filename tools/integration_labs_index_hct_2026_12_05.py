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
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active, hospital_hn, dry_weight, default_shift) VALUES (%s,%s,TRUE,%s,%s,%s)",
                (hn, "ทดสอบ " + hn, "000" + hn if hn == A else None, 48.5 if hn == A else None, "evening" if hn == A else None))
ins = "INSERT INTO hd_lab_results (patient_id, lab_date, hemoglobin, hematocrit, kt_v, source) SELECT id, %s::date, %s, %s, %s, 'itest' FROM hd_patient_mapping WHERE hn = %s"
cur.execute(ins, ("2026-10-01", None, 25, 0.8, A))
cur.execute(ins, ("2026-11-02", 8.6, 26, None, A))
cur.execute(ins, ("2026-12-01", None, 24, None, A))      # แถวล่าสุดมีแต่ Hct
cur.execute(ins, ("2026-11-10", 11.2, None, 1.4, B))      # ไม่เคยมี Hct
conn.commit()

app = Flask(__name__, template_folder=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hd_module", "templates"))
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
app.register_blueprint(bp.hd_web, url_prefix="/hd")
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
check("A: Hb = ค่าวัดจริงล่าสุด 8.6 (2 พ.ย.) ไม่ใช่ค่าแปลงจาก Hct 24 · มีวันที่กำกับ", rows[A]["hb"] == 8.6 and rows[A]["hb_date"] == "2026-11-02", rows[A])
check("A: Kt/V = 0.8 (1 ต.ค.) กลับมาแสดง · วันที่ Lab ล่าสุดยังเป็น 1 ธ.ค.", rows[A]["ktv"] == 0.8 and rows[A]["ktv_date"] == "2026-10-01" and rows[A]["lab_date"] == "2026-12-01", rows[A])
check("A: K ไม่เคยมี → null ไม่มีวันที่", rows[A]["k"] is None and rows[A]["k_date"] is None, rows[A])
check("B: ไม่เคยมี Hct → null · Hb/Kt/V จากแถวล่าสุด ไม่มีวันที่กำกับ", rows[B]["hct"] is None and rows[B]["hb"] == 11.2 and rows[B]["ktv"] == 1.4
      and rows[B]["hb_date"] is None and rows[B]["ktv_date"] is None, rows[B])
check("C: ไม่มีแล็บ → ทุกค่า null", rows[C]["hct"] is None and rows[C]["hb"] is None and rows[C]["lab_date"] is None, rows[C])
# หน้าเว็บ (preload ฝั่งเซิร์ฟเวอร์) ต้องได้ค่าเดียวกับ API
html = c.get("/hd/labs").get_data(as_text=True)
import json  # noqa: E402
import re  # noqa: E402

m = re.search(r"const _serverPatients = (\[.*?\]);", html, re.S)
sp = {p["hn"]: p for p in json.loads(m.group(1))} if m else {}
check("หน้าเว็บ preload: A ได้ Hb 8.6 (11-02) · Kt/V 0.8 (10-01) · Hct 24", bool(sp) and sp[A]["hb"] == 8.6 and sp[A]["hb_date"] == "2026-11-02"
      and sp[A]["ktv"] == 0.8 and sp[A]["ktv_date"] == "2026-10-01" and sp[A]["hct"] == 24.0 and sp[A]["lab_date"] == "2026-12-01", sp.get(A))
check("หน้าเว็บ preload: B ไม่มีวันที่กำกับ", bool(sp) and sp[B]["hb"] == 11.2 and sp[B]["hb_date"] is None and sp[B]["hct"] is None, sp.get(B))
check("API: ส่ง Hospital HN / DW จริงให้กล่องแก้ไข (A มี · B ว่าง)", rows[A]["hospital_hn"] == "000" + A and rows[A]["dry_weight"] == 48.5
      and rows[B]["hospital_hn"] == "" and rows[B]["dry_weight"] is None, (rows[A], rows[B]))
check("หน้าเว็บ preload: ส่ง Hospital HN / DW / รอบ จริง", bool(sp) and sp[A]["hosp_hn"] == "000" + A and sp[A]["dw"] == 48.5 and sp[A]["shift"] == "evening"
      and sp[B]["hosp_hn"] == "" and sp[B]["dw"] is None, sp.get(A))
wipe()
print("\nRESULT:", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
