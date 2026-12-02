"""2 ธ.ค. 2569 — ตรวจยาซ้ำที่ใช้ชื่อต่างกัน บน PG จริง + Flask API จริง:
รับยา (smart-accept) · รายการยา (dup_groups) · ตรวจทั้งคลินิก · หน้า 🔗 · หยุดยาจาก LINE · กันร่างซ้ำ"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ["JWT_SECRET"] = "integration-secret-0123456789abcdef"

from flask import Flask  # noqa: E402

from hd_module import line_bridge as lb  # noqa: E402
from hd_module import link_health as lh  # noqa: E402
from hd_module.auth import create_token  # noqa: E402
from hd_module.blueprint import hd_bp  # noqa: E402
from hd_module.medications import find_active_same, find_pending_duplicate, med_warnings  # noqa: E402

HN = "60141"
conn = pgshim.connect()
cur = conn.cursor()
cur.execute("DELETE FROM hd_medication_orders WHERE patient_id IN (SELECT id FROM hd_patient_mapping WHERE hn = %s)", (HN,))
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = %s", (HN,))
cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, is_active) VALUES (%s,'นายทดสอบ ชื่อยา',60,TRUE) RETURNING id", (HN,))
pid = cur.fetchone()[0]


def add(drug, dose, freq, active, status):
    cur.execute("""INSERT INTO hd_medication_orders (patient_id, drug_name, dose, route, frequency, drug_category, is_active, verify_status, source, updated_at)
                   VALUES (%s,%s,%s,'PO',%s,'oral',%s,%s,'manual',NOW()) RETURNING id""", (pid, drug, dose, freq, active, status))
    return cur.fetchone()[0]


ca = add("Calcium carbonate 1500 mg", "1 tab", "วันละ 3 ครั้ง หลังอาหาร", True, "confirmed")
nb = add("Sodium bicarbonate 300 mg", "1 tab", "วันละ 3 ครั้ง", True, "confirmed")
fu = add("Furosemide 500 mg", "1 tab", "วันละ 1 ครั้ง", True, "confirmed")
d1 = add("CaCO3 1500", "1 tab", "วันละ 3 ครั้ง หลังอาหาร", False, "ai_draft")     # ชื่อต่าง ขนาด/วิธีใช้เดิม → ซ้ำ
d2 = add("Sodamint 300 mg", "2 tab", "วันละ 3 ครั้ง", False, "ai_draft")          # ชื่อต่าง ขนาด/ครั้งเปลี่ยน → ปรับรายการเดิม
conn.commit()

app = Flask(__name__)
app.register_blueprint(hd_bp)
c = app.test_client()
DR = {"Authorization": f"Bearer {create_token(1, 'dr.test', 'physician')}"}
RN = {"Authorization": f"Bearer {create_token(2, 'rn.test', 'nurse')}"}

r = c.post(f"/hd/api/v1/patients/{HN}/medications/{d1}/smart-accept", json={"dry_run": True}, headers=DR).get_json()
assert r["action"] == "same" and r["target"] == ca, r
r = c.post(f"/hd/api/v1/patients/{HN}/medications/{d2}/smart-accept", json={"dry_run": True}, headers=DR).get_json()
assert r["action"] == "changed" and r["target"] == nb, r
r = c.post(f"/hd/api/v1/patients/{HN}/medications/{d1}/smart-accept", json={}, headers=DR).get_json()
assert r["ok"] and r["action"] == "same"
cur.execute("SELECT COUNT(*) FROM hd_medication_orders WHERE patient_id = %s AND is_active", (pid,))
assert cur.fetchone()[0] == 3                                   # ไม่สร้างแคลเซียมซ้ำ
print("✔ 1 กล่องรอหมอ 'รับยา': CaCO3 = Calcium carbonate เดิม → ปิดร่าง ไม่สร้างซ้ำ · Sodamint 2 เม็ด → ปรับรายการ Sodium bicarbonate เดิม")

w = med_warnings(cur, pid, "Lasix 40 mg")
assert any("Furosemide" in x for x in w), w
assert find_active_same(cur, pid, "CaCO3 1500", "1 tab", "วันละ 3 ครั้ง หลังอาหาร") == ca
d3 = add("NaHCO3 300", "2 tab", "วันละ 3 ครั้ง", False, "ai_draft")
conn.commit()
assert find_pending_duplicate(cur, pid, "Sodamint 300", "2 tab", "วันละ 3 ครั้ง") == d2
print("✔ 2 เตือนยาซ้ำตอนเพิ่ม (Lasix ↔ Furosemide) · ใบเก่าไม่ร่างซ้ำ · ร่างค้างชื่อต่างกันจับได้")

dup = add("CaCO3 1500 mg", "1 tab", "วันละ 3 ครั้ง", True, "confirmed")   # ยาใช้อยู่ซ้ำกันเอง
conn.commit()
d = c.get(f"/hd/api/v1/patients/{HN}/medications", headers=RN).get_json()
assert len(d["dup_groups"]) == 1 and {x["id"] for x in d["dup_groups"][0]} == {ca, dup}, d["dup_groups"]
a = c.get("/hd/api/v1/medications/duplicates", headers=DR).get_json()
assert any(p["hn"] == HN for p in a["patients"]), a
assert c.get("/hd/api/v1/medications/duplicates", headers=RN).status_code == 403
rep = lh.build(pgshim.connect())
assert any(x["hn"] == HN for x in rep["sections"]["med_dups"]["items"]) and any("ยาซ้ำ" in p for p in rep["problems"])
print("✔ 3 รายการยามีกล่อง 🔍 อาจเป็นยาเดียวกัน · ตรวจทั้งคลินิก (แพทย์) · หน้า 🔗 แสดง")

cur.execute("INSERT INTO hd_settings (key, value) VALUES ('line_med_change_to_hd','on') ON CONFLICT (key) DO UPDATE SET value='on'")
conn.commit()
lb._SET_CACHE = {} if hasattr(lb, "_SET_CACHE") else None
with app.app_context():
    res = lb.med_change(HN, "stop", "Sodamint", reason="ทดสอบ", who="dr")
cur.execute("SELECT is_active FROM hd_medication_orders WHERE id = %s", (nb,))
assert cur.fetchone()[0] is False, res
print("✔ 4 'หยุดยา Sodamint' ใน LINE → หยุด Sodium bicarbonate ในรายการ HD")

cur.execute("DELETE FROM hd_settings WHERE key = 'line_med_change_to_hd'")
cur.execute("DELETE FROM hd_medication_orders WHERE patient_id = %s", (pid,))
cur.execute("DELETE FROM hd_patient_mapping WHERE id = %s", (pid,))
conn.commit()
print("ALL OK")
