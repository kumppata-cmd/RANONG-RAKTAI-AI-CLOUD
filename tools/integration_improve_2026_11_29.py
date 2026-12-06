"""29 พ.ย. 2569 ค่ำ — Integration ของชุดปรับปรุง 4 ข้อ กับ PostgreSQL จริง (ท้องถิ่น ผ่าน tools/pgshim) + Flask API จริง
รัน: python3 tools/integration_improve_2026_11_29.py   (ต้องมี DB ที่โหลดสคีมาแล้ว — ดู tools/sql_explain_check.py)
ตรวจ 2 รอบ: สวิตช์ปิด = ผลเหมือนเดิม (ไม่มีคีย์ใหม่) · สวิตช์เปิด = ฟีเจอร์ทำงานจริง"""
import os
import sys
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ.setdefault("JWT_SECRET", "integration-secret")

from flask import Flask  # noqa: E402

from hd_module import blueprint as bpmod  # noqa: E402
from hd_module.auth import create_token  # noqa: E402
from hd_module.blueprint import hd_bp  # noqa: E402

conn = pgshim.connect()
cur = conn.cursor()
cur.execute("""TRUNCATE hd_vital_signs, hd_uf_records, hd_flowsheet, hd_clinical_alerts, hd_dw_proposals, hd_lab_results, hd_lab_docs,
               hd_sessions, hd_prescriptions, hd_home_weights, hd_prehd_checkins, hd_medication_orders, hd_esa_proposals, hd_lab_proposals,
               hd_shadow_findings RESTART IDENTITY CASCADE""")
cur.execute("DELETE FROM hd_patient_mapping")
cur.execute("DELETE FROM hd_settings WHERE key IN ('lab_anti_error','uf_rate_guard','quality_targets','rx_timeline')")
conn.commit()
cur.execute("""INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, esa_dose, esa_drug, vascular_access, is_active, date_of_birth, schedule_days)
               VALUES ('200','นายทดสอบ ปรับปรุง',60.0,'4000 IU','Epiao','AVF',TRUE,'1954-05-01','mon,wed,fri') RETURNING id""")
pid = cur.fetchone()[0]
today = bpmod._thai_today()   # 7 ธ.ค. 2569: วันที่ไทยแบบเดียวกับระบบจริง
# 3 รอบฟอกที่เสร็จ: BFR 280→300, ตัวกรอง F8→FX-80
for i, (dz, bfr) in enumerate([("F8", 280), ("F8", 280), ("FX-80", 300)]):
    d = today - timedelta(days=14 - i * 5)
    s = datetime.combine(d, datetime.min.time()) + timedelta(hours=7)
    cur.execute("""INSERT INTO hd_sessions (patient_id, bed_number, session_date, status, pre_weight, post_weight, uf_goal, actual_uf,
                   started_at, ended_at, shift, dialyzer_type, blood_flow_rate, dialysate_flow_rate, heparin_dose, access_type)
                   VALUES (%s, 2, %s, 'completed', 62.5, 60.2, 2500, 2300, %s, %s, 'morning', %s, %s, 500, '2000u', 'AVF')""",
                (pid, d, s, s + timedelta(hours=4), dz, bfr))
# แล็บก่อนหน้า (เพื่อทดสอบค่ากระโดด) + ค่าสำหรับ scorecard
cur.execute("""INSERT INTO hd_lab_results (patient_id, lab_date, hemoglobin, hematocrit, potassium, calcium, phosphate, albumin, ipth, tsat, ferritin, hco3, kt_v, urr)
               VALUES (%s, %s, 11.0, 33, 4.8, 9.1, 5.0, 3.8, 300, 25, 400, 23, 1.4, 70)""", (pid, today - timedelta(days=20)))
# น้ำหนักจาก LINE วันนี้
cur.execute("INSERT INTO hd_home_weights (hn, weight, idwg_kg, over_limit, via, recorded_at) VALUES ('200', 63.1, 3.1, TRUE, 'line', NOW())")
# DW approved proposal
cur.execute("""INSERT INTO hd_dw_proposals (patient_id, hn, current_dw, proposed_dw, direction, rationale, status, decided_at)
               VALUES (%s, '200', 60.5, 60.0, 'down', 'test', 'approved', NOW() - INTERVAL '3 days')""", (pid,))
conn.commit()
print("seed ok pid", pid)

app = Flask(__name__)
app.register_blueprint(hd_bp)
tok = create_token(1, "integration", "physician")
H = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}
client = app.test_client()


def setting(key, val):
    cur.execute("INSERT INTO hd_settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (key, val))
    conn.commit()
    bpmod._SETTING_CACHE.clear()


def j(resp):
    out = resp.get_json()
    assert out is not None, resp.data[:200]
    return out


bad_lab = {"lab_date": today.isoformat(), "hemoglobin": 6.5, "hematocrit": 33, "potassium": 48, "kt_v": 1.4, "urr": 40}

# ───────── รอบ 1: สวิตช์ปิด = เหมือนเดิม ─────────
for k in ("lab_anti_error", "uf_rate_guard", "quality_targets", "rx_timeline"):
    setting(k, "off")
r = client.post("/hd/api/v1/patients/hn/200/labs/check", headers=H, json=bad_lab)
assert r.status_code == 200 and j(r) == {"enabled": False, "warnings": []}, j(r)
r = client.post("/hd/api/v1/patients/hn/200/labs", headers=H, json=bad_lab)
assert r.status_code == 201 and "warnings" not in j(r), (r.status_code, j(r))   # ปิด = บันทึกตรง ไม่มีคีย์ใหม่
lid_off = j(r)["id"]
r = client.get("/hd/api/v1/patients/200/last-clinical", headers=H)
# 7 ธ.ค. 2569: ตั้งแต่ 2 ธ.ค. (แพทย์สั่ง) น้ำหนักบ้านแสดงเป็นค่าอ้างอิงเสมอ ไม่ขึ้นกับสวิตช์ uf_rate_guard และไม่เติมช่องน้ำหนักก่อนฟอก
assert r.status_code == 200 and (j(r).get("home_weight_today") or {}).get("weight") == 63.1 and "pre_weight" not in j(r), j(r)
r = client.get("/hd/api/v1/patients/hn/200/rx-timeline", headers=H)
assert j(r) == {"enabled": False}
r = client.get(f"/hd/api/v1/report/quality-indicators?month={today.month}&year={today.year}", headers=H)
codes_off = [x["code"] for x in j(r)["indicators"]]
assert "HD-PO4" not in codes_off and "targets_on" not in j(r), codes_off
r = client.get(f"/hd/api/v1/quality-report?month={today.year}-{today.month:02d}", headers=H)
assert r.status_code == 200 and "targets" not in j(r) and "🎯" not in j(r)["text"]
r = client.post("/hd/api/v1/sessions", headers=H, json={"patient_hn": "200", "bed_number": 5, "pre_weight": 66.0, "dry_weight": 60.0, "duration_hours": 4})
assert r.status_code == 201 and "warnings" not in j(r), (r.status_code, j(r))
sid_off = j(r)["session_id"]
cur.execute("UPDATE hd_sessions SET status = 'cancelled' WHERE id = %s", (sid_off,)); conn.commit()
cur.execute("DELETE FROM hd_lab_results WHERE id = %s", (lid_off,)); conn.commit()
print("✔ รอบ 1 สวิตช์ปิด: ทุกทางเหมือนเดิม (ไม่มีคีย์ใหม่ ไม่กั้น ไม่เติม)")

# ───────── รอบ 2: สวิตช์เปิด ─────────
for k in ("lab_anti_error", "uf_rate_guard", "quality_targets", "rx_timeline"):
    setting(k, "on")
# 1) Lab Anti-Error
r = client.post("/hd/api/v1/patients/hn/200/labs/check", headers=H, json=bad_lab)
d = j(r)
codes = {w["code"] for w in d["warnings"]}
assert d["enabled"] and d["needs_confirm"] and {"range_k", "ktv_urr", "delta_hb", "critical_hb"} <= codes, codes
assert d["prev_date"] == (today - timedelta(days=20)).isoformat(), d
r = client.post("/hd/api/v1/patients/hn/200/labs", headers=H, json=bad_lab)
assert r.status_code == 409 and j(r)["needs_confirm"], (r.status_code, j(r))
cur.execute("SELECT COUNT(*) FROM hd_lab_results WHERE patient_id = %s AND lab_date = %s", (pid, today)); assert cur.fetchone()[0] == 0
r = client.post("/hd/api/v1/patients/hn/200/labs", headers=H, json={**bad_lab, "confirm_warnings": True})
assert r.status_code == 201 and j(r)["saved"] and len(j(r)["warnings"]) >= 3, (r.status_code, j(r))
lid = j(r)["id"]
good = {"lab_date": today.isoformat(), "hemoglobin": 10.8, "hematocrit": 33, "potassium": 5.1, "phosphate": 4.9, "calcium": 9.0, "albumin": 3.9, "ipth": 250, "tsat": 24, "ferritin": 350, "hco3": 22.5, "kt_v": 1.5, "urr": 72}
cur.execute("DELETE FROM hd_lab_results WHERE id = %s", (lid,)); conn.commit()
r = client.post("/hd/api/v1/patients/hn/200/labs", headers=H, json=good)
assert r.status_code == 201 and "warnings" not in j(r), j(r)   # ค่าดี = ผ่านเงียบ ๆ
print("✔ 1) Lab Anti-Error: check → 409 ต้องยืนยัน → ยืนยันแล้วบันทึก (audit) → ค่าดีผ่านเงียบ")
# 2) UF rate guard
r = client.get("/hd/api/v1/patients/200/last-clinical", headers=H)
hw = j(r).get("home_weight_today")
assert hw and hw["weight"] == 63.1 and hw["via"] == "line", j(r)
r = client.post("/hd/api/v1/sessions", headers=H, json={"patient_hn": "200", "bed_number": 6, "pre_weight": 66.0, "dry_weight": 60.0, "duration_hours": 4})
d = j(r)
assert r.status_code == 201 and d.get("uf_rate") == 25.0 and "เกินเพดาน" in d["warnings"][0], d
sid = d["session_id"]
r = client.post("/hd/api/v1/sessions", headers=H, json={"patient_hn": "200", "bed_number": 7, "pre_weight": 62.0, "dry_weight": 60.0, "duration_hours": 4})
assert r.status_code == 201 and "warnings" not in j(r), j(r)   # 8.3 mL/kg/h = เงียบ
cur.execute("UPDATE hd_sessions SET status = 'cancelled' WHERE id IN (%s, %s)", (sid, j(r)["session_id"])); conn.commit()
print("✔ 2) UF rate guard: น้ำหนัก LINE เติมให้ · 25 mL/kg/h เตือน (log_action ในหน่วยความจำเมื่อไม่มี db_session) · 8.3 เงียบ")
# 3) Quality scorecard
r = client.get(f"/hd/api/v1/report/quality-indicators?month={today.month}&year={today.year}", headers=H)
d = j(r)
sc = {x["code"]: x for x in d["indicators"]}
assert d.get("targets_on") and sc["HD-PO4"]["numerator"] == 1 and sc["HD-PO4"]["denominator"] == 1 and sc["HD-PO4"]["status"] == "pass", sc.get("HD-PO4")
assert sc["HD-FE"]["numerator"] == 1 and sc["HD-PTH"]["status"] == "pass" and sc["HD-HCO3"]["status"] == "pass", (sc["HD-FE"], sc["HD-PTH"])
r = client.get(f"/hd/api/v1/quality-report?month={today.year}-{today.month:02d}", headers=H)
d = j(r)
assert d.get("targets") and "🎯" in d["text"] and "Phosphate" in d["text"], d["text"][-400:]
r = client.get(f"/hd/api/v1/quality-report.pdf?month={today.year}-{today.month:02d}", headers=H)
assert r.status_code == 200 and r.data[:4] == b"%PDF" and len(r.data) > 3000, (r.status_code, len(r.data))
print("✔ 3) Scorecard: indicators + LINE text + PDF", len(r.data), "bytes")
# 4) Rx timeline
r = client.get("/hd/api/v1/patients/hn/200/rx-timeline", headers=H)
d = j(r)
labels = [(c["label"], c["from"], c["to"]) for c in d["changes"]]
assert d["enabled"] and d["sessions"] == 3 and ("BFR", "280 mL/min", "300 mL/min") in labels and ("ตัวกรอง", "F8", "FX-80") in labels and ("DW", "60.5 kg", "60 kg") in labels, labels
assert d["current"]["dialyzer_type"] == "FX-80" and d["current"]["dry_weight"] == "60" and d["formal"] == [], d["current"]
print("✔ 4) Rx timeline:", labels)

# ปิดสวิตช์กลับ + ล้างข้อมูลสังเคราะห์
for k in ("lab_anti_error", "uf_rate_guard", "quality_targets", "rx_timeline"):
    setting(k, "off")
conn.close()
print("✔ INTEGRATION OK — 4 ข้อ ทำงานจริงบน PostgreSQL · สวิตช์ปิด = เหมือนเดิม")
