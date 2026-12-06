"""30 พ.ย. 2569 — Integration: (A) อนุมัติ "ให้เหล็ก IV ก่อน" → แถวเหล็กรอยืนยันในรายการยา + ข้อความท้ายตรงบริบท
(B) ใบสรุปแผนประจำวัน /esa/plan + /esa/plan.pdf · บน PostgreSQL จริง (ท้องถิ่น) + Flask API จริง"""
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
conn.commit()
pids = {}
for hn, nm, dose in (("301", "นายเหล็ก ทดสอบ", "4000 IU"), ("302", "นางเพิ่ม ทดสอบ", "4000 IU")):
    cur.execute("""INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, esa_dose, esa_drug, vascular_access, is_active, schedule_days)
                   VALUES (%s, %s, 60.0, %s, 'Epiao', 'AVF', TRUE, 'mon,wed,fri') RETURNING id""", (hn, nm, dose))
    pids[hn] = cur.fetchone()[0]
today = bpmod._thai_today()   # 7 ธ.ค. 2569: ใช้วันที่ไทยแบบเดียวกับระบบจริง (เดิม date.today() = UTC → ล้มช่วง 00:00–07:00 น.)
for hn in pids:
    s = datetime.combine(today - timedelta(days=2), datetime.min.time()) + timedelta(hours=7)
    cur.execute("""INSERT INTO hd_sessions (patient_id, bed_number, session_date, status, started_at, ended_at, shift)
                   VALUES (%s, 1, %s, 'completed', %s, %s, 'morning')""", (pids[hn], today - timedelta(days=2), s, s + timedelta(hours=4)))
cur.execute("""INSERT INTO hd_esa_proposals (patient_id, hn, hb, hb_date, hb_source, current_drug, current_dose, action, proposed_dose, rationale)
               VALUES (%s, '301', 9.2, %s, 'lab:1', 'Epiao', '4000 IU', 'iron', 'เหล็ก IV ตาม protocol', 'TSAT 15%%') RETURNING id""", (pids["301"], today))
p_iron = cur.fetchone()[0]
cur.execute("""INSERT INTO hd_esa_proposals (patient_id, hn, hb, hb_date, hb_source, current_drug, current_dose, action, proposed_dose, rationale)
               VALUES (%s, '302', 8.9, %s, 'lab:2', 'Epiao', '4000 IU', 'increase', '5000 IU', 'Hb < 10') RETURNING id""", (pids["302"], today))
p_inc = cur.fetchone()[0]
cur.execute("""INSERT INTO hd_lab_proposals (patient_id, hn, domain, lab_date, trigger_text, action, proposed, status, decided_by, decided_at)
               VALUES (%s, '302', 'mbd', %s, 'P 6.8', 'binder_up', 'เพิ่ม CaCO3 เป็น 2 เม็ด tid', 'approved', 'dr.test', NOW())""", (pids["302"], today))
cur.execute("""INSERT INTO hd_dw_proposals (patient_id, hn, current_dw, proposed_dw, direction, rationale, status, decided_by, decided_at)
               VALUES (%s, '301', 60.0, 59.5, 'down', 'test', 'approved', 'dr.test', NOW())""", (pids["301"],))
conn.commit()
print("seed ok")

app = Flask(__name__)
app.register_blueprint(hd_bp)
pushed = []
app.config["LINE_PUSH_FN"] = lambda uid, text: pushed.append((uid, text)) or True
tok = create_token(1, "dr.test", "physician")
H = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}
client = app.test_client()


def setting(key, val):
    cur.execute("INSERT INTO hd_settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (key, val))
    conn.commit()
    bpmod._SETTING_CACHE.clear()


def j(r):
    d = r.get_json()
    assert d is not None, r.data[:300]
    return d


# ── A) สะพานเหล็ก: สวิตช์ปิด = ไม่สร้างแถว (เหมือนเดิม) ──
setting("ap_sync_orders", "off")
cur.execute("""INSERT INTO hd_esa_proposals (patient_id, hn, hb, hb_date, hb_source, current_drug, current_dose, action, proposed_dose, rationale)
               VALUES (%s, '301', 9.2, %s, 'lab:0', 'Epiao', '4000 IU', 'iron', 'เหล็ก IV ตาม protocol', 'x') RETURNING id""", (pids["301"], today - timedelta(days=1)))
p_iron_off = cur.fetchone()[0]
conn.commit()
r = client.post(f"/hd/api/v1/esa/proposals/{p_iron_off}/decide", headers=H, json={"decision": "approve"})
assert r.status_code == 200 and j(r)["applied"] == "iron" and not j(r)["orders"], j(r)
cur.execute("SELECT COUNT(*) FROM hd_medication_orders"); assert cur.fetchone()[0] == 0
print("✔ A0 สวิตช์ปิด: อนุมัติเหล็กไม่สร้างแถว (เหมือนเดิม)")

setting("ap_sync_orders", "on")
r = client.post(f"/hd/api/v1/esa/proposals/{p_iron}/decide", headers=H, json={"decision": "approve", "note": "ให้ 5 ครั้ง"})
d = j(r)
assert r.status_code == 200 and d["applied"] == "iron" and d["orders"] and d["orders"].get("ids"), d
cur.execute("SELECT drug_name, dose, frequency, verify_status, source, is_active FROM hd_medication_orders WHERE patient_id = %s", (pids["301"],))
row = cur.fetchone()
assert row and row[3] == "pending" and row[4] == "autopilot" and row[5] and "Iron" in row[0] and "100 mg" in row[1], row
cur.execute("SELECT esa_dose FROM hd_patient_mapping WHERE id = %s", (pids["301"],)); assert cur.fetchone()[0] == "4000 IU"   # ESA คงเดิม
print("✔ A1 สวิตช์เปิด: อนุมัติเหล็ก → แถว", row[0], row[1], row[2], "รอยืนยัน · ESA คงเดิม")
r = client.post(f"/hd/api/v1/esa/proposals/{p_inc}/decide", headers=H, json={"decision": "approve"})
d = j(r)
assert d["applied"] == "5000 IU" and d["orders"] and d["orders"].get("ids"), d
print("✔ A2 อนุมัติเพิ่ม ESA → รายการยา (ทางเดิมยังทำงาน)")

# ── B) แผนประจำวัน ──
r = client.get(f"/hd/api/v1/esa/plan?date={today.isoformat()}", headers=H)
P = j(r)
kinds = sorted((i["hn"], i["kind"]) for i in P["items"])
assert P["counts"]["total"] == 5 and P["counts"]["iron"] == 2 and P["counts"]["ESA"] == 1 and P["counts"]["lab"] == 1 and P["counts"]["dw"] == 1, P["counts"]
assert all(i["shift"] == "morning" for i in P["items"]) and all(i["at"] for i in P["items"]), P["items"][:2]
esa_item = next(i for i in P["items"] if i["hn"] == "302" and i["kind"] == "ESA")
assert "4000 IU → 5000 IU" in esa_item["text"] and esa_item["hb"].startswith("8.9"), esa_item
iron_item = next(i for i in P["items"] if i["hn"] == "301" and "เหล็ก" in i["text"])
assert iron_item["note"] == "ให้ 5 ครั้ง" or any(i["note"] == "ให้ 5 ครั้ง" for i in P["items"]), P["items"]
r = client.get(f"/hd/api/v1/esa/plan.pdf?date={today.isoformat()}&shift=all", headers=H)
assert r.status_code == 200 and r.data[:4] == b"%PDF" and len(r.data) > 3000, (r.status_code, len(r.data))
open("/tmp/pgtest/plan.pdf", "wb").write(r.data)
r2 = client.get(f"/hd/api/v1/esa/plan.pdf?date={today.isoformat()}&shift=evening", headers=H)
assert r2.status_code == 200 and len(r2.data) < len(r.data)   # กะค่ำไม่มีรายการ → หน้าสั้นกว่า
r3 = client.get("/hd/api/v1/esa/plan?date=bad", headers=H); assert r3.status_code == 400
r4 = client.get(f"/hd/api/v1/esa/plan?date={(today - timedelta(days=30)).isoformat()}", headers=H); assert j(r4)["counts"]["total"] == 0
print("✔ B แผนประจำวัน:", kinds, "· PDF", len(r.data), "bytes")

setting("ap_sync_orders", "off")
conn.close()
print("✔ INTEGRATION OK — เหล็กเข้ารายการยา + ใบแผนประจำวัน")
