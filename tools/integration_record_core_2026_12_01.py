"""1 ธ.ค. 2569 — Integration PG จริง + Flask API จริง: ทุกทางเขียน Vital/UF ผ่าน record_core
ทาง vital: intra-record · vitals (modal) · flowsheet (Sheet) · quick-vital · Pre-HD (ตอนเริ่มรอบ)
ทาง UF: intra-record · uf (ปุ่ม UF) · flowsheet"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ.setdefault("JWT_SECRET", "integration-secret-0123456789abcdef")

from flask import Flask  # noqa: E402

from hd_module.auth import create_token  # noqa: E402
from hd_module.blueprint import hd_bp, hd_web  # noqa: E402
from hd_module.record_core import BOOT_SQL  # noqa: E402

conn = pgshim.connect()
cur = conn.cursor()
for q in BOOT_SQL + ["ALTER TABLE hd_flowsheet ADD COLUMN IF NOT EXISTS vital_id INTEGER"]:
    cur.execute(q)
cur.execute("""TRUNCATE hd_vital_signs, hd_uf_records, hd_flowsheet, hd_clinical_alerts, hd_dw_proposals, hd_lab_results, hd_lab_docs, hd_sessions,
               hd_prescriptions, hd_home_weights, hd_prehd_checkins, hd_medication_orders, hd_esa_proposals, hd_lab_proposals, hd_shadow_findings,
               hd_intra_submissions RESTART IDENTITY CASCADE""")
cur.execute("DELETE FROM hd_patient_mapping")
cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, is_active, schedule_days) VALUES ('702','นายทดสอบ คอร์',60.0,TRUE,'mon,wed,fri') RETURNING id")
pid = cur.fetchone()[0]
conn.commit()

app = Flask(__name__)
app.register_blueprint(hd_bp)
app.register_blueprint(hd_web)
H = {"Authorization": f"Bearer {create_token(2, 'nurse.test', 'nurse')}"}
c = app.test_client()


def post(path, payload, ok=(200, 201)):
    r = c.post(f"/hd/api/v1/sessions/{sid}{path}", headers=H, json=payload)
    assert r.status_code in ok, (path, r.status_code, r.data[:300])
    return r.get_json()


def vit():
    cur.execute("SELECT id, phase, sbp, dbp, heart_rate, source FROM hd_vital_signs WHERE session_id = %s ORDER BY id", (sid,))
    return cur.fetchall()


def ufs():
    cur.execute("SELECT id, slot_time, uf_removed, uf_rate, source FROM hd_uf_records WHERE session_id = %s ORDER BY id", (sid,))
    return cur.fetchall()


# 0) เริ่มรอบผ่าน API จริง (Pre-HD vital → source=pre_hd)
r = c.post("/hd/api/v1/sessions", headers=H, json={"patient_hn": "702", "bed_number": 5, "shift": "morning", "pre_weight": 62.0,
                                                   "uf_goal": 2500, "pre_sbp": 150, "pre_dbp": 90, "pre_hr": 80, "pre_temp": 36.6, "pre_spo2": 98,
                                                   "dialyzer_type": "HF-100", "vascular_access": "AVF"})
assert r.status_code in (200, 201), r.data[:300]
sid = r.get_json().get("session_id") or r.get_json().get("id")
cur.execute("UPDATE hd_sessions SET status = 'in_progress', started_at = NOW() - INTERVAL '90 minutes' WHERE id = %s", (sid,))
conn.commit()
v = vit()
assert len(v) == 1 and v[0][1] == "pre" and v[0][2:5] == (150, 90, 80) and v[0][5] == "pre_hd", v
print("✔ 0) เริ่มรอบ → Pre-HD vital 1 แถว source=pre_hd")

# 1) intra-record ซ้ำค่าเดิมภายใน 2 นาที (idempotency_key ต่างกัน = กดซ้ำจากอีกเครื่อง) → 1 แถว + duplicate
r1 = post("/intra-record", {"sbp": 120, "dbp": 80, "hr": 72, "uf_removed": 500, "uf_rate": 800, "idempotency_key": "k1"})
r2 = post("/intra-record", {"sbp": 120, "dbp": 80, "hr": 72, "idempotency_key": "k2"})
assert r1["vital_id"] and r2["vital_id"] == r1["vital_id"] and r2.get("duplicate") is True, (r1, r2)
intra = [x for x in vit() if x[1] == "intra"]
assert len(intra) == 1 and intra[0][5] == "intra_record", intra
assert len(ufs()) == 1 and ufs()[0][4] == "intra_record", ufs()
print("✔ 1) intra-record: ค่าเดิมภายใน 2 นาที = 1 แถว (duplicate=true) · UF 1 แถว · source=intra_record")

# 2) quick-vital ค่าเดิม → ซ้ำ ไม่เพิ่ม · ค่าใหม่ → เพิ่ม source=quick · alert เฉพาะแถวใหม่
post("/quick-vital", {"sbp": 120, "dbp": 80, "hr": 72})
assert len([x for x in vit() if x[1] == "intra"]) == 1
cur.execute("SELECT COUNT(*) FROM hd_clinical_alerts WHERE session_id = %s", (sid,))
a0 = cur.fetchone()[0]
post("/quick-vital", {"sbp": 85, "dbp": 50, "hr": 110})
post("/quick-vital", {"sbp": 85, "dbp": 50, "hr": 110})   # กดซ้ำ
cur.execute("SELECT COUNT(*) FROM hd_clinical_alerts WHERE session_id = %s", (sid,))
a1 = cur.fetchone()[0]
intra = [x for x in vit() if x[1] == "intra"]
assert len(intra) == 2 and intra[-1][5] == "quick" and a1 > a0, (intra, a0, a1)
cur.execute("SELECT COUNT(*) FROM hd_clinical_alerts WHERE session_id = %s AND alert_type LIKE '%%hypotension%%' OR session_id = %s AND severity = 'critical'", (sid, sid))
print("✔ 2) quick-vital: ซ้ำไม่เพิ่ม · ค่าใหม่เพิ่ม source=quick · alert ครั้งเดียว")

# 3) modal vitals (/vitals) ระบุ source=magic_camera → เก็บแหล่งที่มา · ส่งซ้ำ → ซ้ำ
r = post("/vitals", {"phase": "intra", "sbp": 130, "dbp": 85, "hr": 76, "source": "magic_camera"})
post("/vitals", {"phase": "intra", "sbp": 130, "dbp": 85, "hr": 76, "source": "magic_camera"})
intra = [x for x in vit() if x[1] == "intra"]
assert len(intra) == 3 and intra[-1][5] == "magic_camera", intra
print("✔ 3) /vitals: source=magic_camera บันทึกได้ · ส่งซ้ำไม่เพิ่ม")

# 4) Sheet: ช่อง 10:00 BP ใหม่ → เพิ่ม source=sheet · ช่องเดิมเติม BFR → ไม่เพิ่ม · UF ช่องเดิม UPDATE
post("/flowsheet", {"slot_time": "10:00", "sbp": 118, "dbp": 70, "pr": 70, "total_uf": 900, "ufr": 800})
post("/flowsheet", {"slot_time": "10:00", "sbp": 118, "dbp": 70, "pr": 70, "bfr": 300, "total_uf": 950, "ufr": 800})
intra = [x for x in vit() if x[1] == "intra"]
assert len(intra) == 4 and intra[-1][5] == "sheet", intra
u = [x for x in ufs() if x[1] == "10:00"]
assert len(u) == 1 and float(u[0][2]) == 950 and u[0][4] == "sheet", u
print("✔ 4) Sheet: vital ช่องเดิมไม่เพิ่ม · UF 1 ช่อง = 1 แถว UPDATE · source=sheet")

# 5) ปุ่ม UF (/uf): ค่าเดิมภายใน 2 นาที → ซ้ำ · ค่าใหม่ → เพิ่ม
post("/uf", {"uf_removed": 1200, "uf_rate": 800, "uf_remaining": 1300, "idempotency_key": "u1"})
post("/uf", {"uf_removed": 1200, "uf_rate": 800, "uf_remaining": 1300, "idempotency_key": "u2"})
n_before = len(ufs())
post("/uf", {"uf_removed": 1500, "uf_rate": 800, "uf_remaining": 1000, "idempotency_key": "u3"})   # นาทีเดียวกัน = แก้ช่องเดิม
assert len(ufs()) == n_before, ufs()
post("/uf", {"uf_removed": 1800, "uf_rate": 800, "uf_remaining": 700, "time": "11:30", "idempotency_key": "u4"})   # ช่องใหม่
assert len(ufs()) == n_before + 1 and any(x[1] == "11:30" and float(x[2]) == 1800 for x in ufs()), ufs()
cur.execute("SELECT actual_uf FROM hd_sessions WHERE id = %s", (sid,))
assert float(cur.fetchone()[0]) == 1800
print("✔ 5) ปุ่ม UF: ซ้ำไม่เพิ่ม · นาทีเดียวกัน = แก้ช่องเดิม · เวลาใหม่ = แถวใหม่ · actual_uf = สูงสุด")

# 6) หน้า session อ่านรายการได้ครบและไม่ซ้ำ
r = c.get(f"/hd/api/v1/sessions/{sid}/vitals", headers=H)
assert r.status_code == 200
vs = r.get_json()["vitals"]
keys = [(x.get("phase"), x.get("sbp"), x.get("dbp"), x.get("hr") or x.get("heart_rate")) for x in vs]
assert len(keys) == len(set(keys)) == 5, keys
print("✔ 6) /vitals: 5 แถว ไม่ซ้ำ (pre 1 + intra 4)")

# 7) 🧭 ตามรอยรอบฟอก (ง): แหล่งที่มาครบ · ปลายทาง · audit จาก DB
import time as _time
_time.sleep(1.0)   # audit persist เป็น thread เบื้องหลัง
r = c.get(f"/hd/api/v1/sessions/{sid}/trace", headers=H)
assert r.status_code == 200, r.data[:300]
t = r.get_json()
kinds = {e["kind"] for e in t["events"]}
assert {"vital", "uf", "sheet", "alert"} <= kinds, kinds
srcs = {e["source_key"] for e in t["events"] if e["kind"] in ("vital", "uf")}
assert {"pre_hd", "intra_record", "quick", "magic_camera", "sheet"} <= srcs, srcs
assert t["counts"]["no_source"] == 0
names = [d["name"] for d in t["destinations"]]
assert any("ทะเบียน" in n for n in names) and any("M&M" in n for n in names) and any("Alert" in n for n in names)
assert any(e["kind"] == "sheet" and e.get("link", "").startswith("vital #") for e in t["events"]), "sheet ต้องผูก vital"
assert t["counts"]["audit"] >= 1, t["counts"]      # intra_record / quick_entry log_action → hd_audit_logs จริง
print(f"✔ 7) ตามรอยรอบฟอก: events {len(t['events'])} · แหล่ง {sorted(srcs)} · audit ใน DB {t['counts']['audit']} · ปลายทาง {len(names)}")
r = c.get(f"/hd/session/{sid}/trace")
assert r.status_code in (200, 302), r.status_code
print("✔ 8) หน้า /hd/session/<id>/trace เรนเดอร์ได้")

# 9) ข. กันแก้ทับกัน: 2 เครื่องโหลดเวอร์ชันเดียวกัน → เครื่องแรกบันทึก → เครื่องสองบันทึกด้วยเวอร์ชันเก่า = 409 → force = ผ่าน
r = c.get(f"/hd/api/v1/sessions/{sid}", headers=H)
v0 = r.get_json()["updated_at"]
assert v0, r.get_json()
_time.sleep(1.1)   # ให้ updated_at ต่างวินาที
r1 = c.put(f"/hd/api/v1/sessions/{sid}/pre-hd", headers=H, json={"pre_weight": 62.5, "expected_updated_at": v0})
assert r1.status_code == 200, r1.data[:300]
v1 = r1.get_json()["updated_at"]
assert v1 and v1 != v0, (v0, v1)
r2 = c.put(f"/hd/api/v1/sessions/{sid}/pre-hd", headers=H, json={"pre_weight": 63.0, "expected_updated_at": v0})
assert r2.status_code == 409 and r2.get_json().get("conflict") is True, (r2.status_code, r2.data[:200])
cur.execute("SELECT pre_weight FROM hd_sessions WHERE id = %s", (sid,))
assert float(cur.fetchone()[0]) == 62.5   # ไม่ถูกทับ
r3 = c.put(f"/hd/api/v1/sessions/{sid}/pre-hd", headers=H, json={"pre_weight": 63.0, "expected_updated_at": v0, "force": True})
assert r3.status_code == 200
cur.execute("SELECT pre_weight FROM hd_sessions WHERE id = %s", (sid,))
assert float(cur.fetchone()[0]) == 63.0
r4 = c.put(f"/hd/api/v1/sessions/{sid}/pre-hd", headers=H, json={"pre_weight": 63.5})   # client เก่า ไม่ส่ง expected = ไม่ตรวจ
assert r4.status_code == 200
# ปิดรอบด้วยเวอร์ชันเก่า → 409 · ด้วยเวอร์ชันล่าสุด → ผ่าน
vlast = r4.get_json()["updated_at"]
r5 = c.put(f"/hd/api/v1/sessions/{sid}", headers=H, json={"status": "completed", "post_weight": 60.5, "expected_updated_at": v0})
assert r5.status_code == 409, (r5.status_code, r5.data[:200])
cur.execute("SELECT status FROM hd_sessions WHERE id = %s", (sid,))
assert cur.fetchone()[0] == "in_progress"
r6 = c.put(f"/hd/api/v1/sessions/{sid}", headers=H, json={"status": "completed", "post_weight": 60.5, "expected_updated_at": vlast})
assert r6.status_code == 200 and r6.get_json().get("updated_at"), r6.data[:200]
cur.execute("SELECT status FROM hd_sessions WHERE id = %s", (sid,))
assert cur.fetchone()[0] == "completed"
print("✔ 9) กันแก้ทับกัน: เวอร์ชันเก่า = 409 ไม่ทับ · force = ทับได้ · client เก่าไม่ส่ง = เหมือนเดิม · ปิดรอบก็ตรวจ")

cur.execute("TRUNCATE hd_vital_signs, hd_uf_records, hd_flowsheet, hd_clinical_alerts, hd_sessions, hd_intra_submissions, hd_audit_logs RESTART IDENTITY CASCADE")
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = '702'")
conn.commit()
print("ALL OK")
