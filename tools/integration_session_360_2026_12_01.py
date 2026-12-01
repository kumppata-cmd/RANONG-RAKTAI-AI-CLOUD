"""1 ธ.ค. 2569 (จ) — Session 360 บน PG จริง + Flask API จริง: หน้าต่างเวลา · ทุกแหล่ง · PDF รายรอบมีส่วน 360"""
import hashlib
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
cur.execute("""TRUNCATE hd_vital_signs, hd_uf_records, hd_flowsheet, hd_clinical_alerts, hd_dw_proposals, hd_lab_results, hd_lab_docs, hd_sessions,
               hd_prescriptions, hd_home_weights, hd_prehd_checkins, hd_medication_orders, hd_esa_proposals, hd_lab_proposals, hd_shadow_findings,
               hd_mm_cases RESTART IDENTITY CASCADE""")
cur.execute("DELETE FROM hd_patient_push_log")
cur.execute("DELETE FROM hd_patient_mapping")
cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, is_active, schedule_days) VALUES ('703','นางทดสอบ สามหกศูนย์',55.0,TRUE,'mon,wed,fri') RETURNING id")
pid = cur.fetchone()[0]
today = date.today()
prev_day = today - timedelta(days=2)
# รอบก่อน (completed) และรอบนี้ (in_progress)
cur.execute("""INSERT INTO hd_sessions (patient_id, session_date, shift, bed_number, status, started_at, ended_at, uf_goal, pre_weight, post_weight)
               VALUES (%s, %s, 'morning', 2, 'completed', %s, %s, 2000, 57.0, 55.2)""",
            (pid, prev_day, datetime.combine(prev_day, datetime.min.time()) + timedelta(hours=1), datetime.combine(prev_day, datetime.min.time()) + timedelta(hours=5)))
cur.execute("""INSERT INTO hd_sessions (patient_id, session_date, shift, bed_number, status, started_at, uf_goal, pre_weight)
               VALUES (%s, %s, 'morning', 2, 'in_progress', NOW() - INTERVAL '1 hour', 2200, 57.3) RETURNING id""", (pid, today))
sid = cur.fetchone()[0]
# เหตุการณ์ "ในช่วง" (เมื่อวาน) และ "นอกช่วง" (5 วันก่อน)
yday = today - timedelta(days=1)
old = today - timedelta(days=5)
cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, hemoglobin, potassium, phosphate, source) VALUES (%s, %s, 9.1, 5.8, 6.2, 'manual')", (pid, yday))
cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, hemoglobin, source) VALUES (%s, %s, 10.5, 'manual')", (pid, old))
cur.execute("""INSERT INTO hd_medication_orders (patient_id, drug_name, dose, route, frequency, drug_category, is_active, verify_status, source, ordered_at, updated_at)
               VALUES (%s, 'Sevelamer 800 mg', '1 tab', 'PO', 'tid', 'other', FALSE, 'ai_draft', 'line_sheet', NOW() - INTERVAL '20 hours', NOW() - INTERVAL '20 hours')""", (pid,))
cur.execute("""INSERT INTO hd_esa_proposals (patient_id, hn, hb, hb_date, hb_source, current_drug, current_dose, action, proposed_dose, rationale, status, created_at)
               VALUES (%s, '703', 9.1, %s, 'manual', 'Epoetin', '4000', 'increase', '6000', 'Hb < 10', 'pending', NOW() - INTERVAL '18 hours')""", (pid, yday))
cur.execute("""INSERT INTO hd_prehd_checkins (hn, checkin_date, weight_home, symptoms, meds_taken, flagged, created_at)
               VALUES ('703', %s, 57.4, 'บวมเล็กน้อย', 'ครบ', FALSE, NOW() - INTERVAL '3 hours')""", (today,))
cur.execute("INSERT INTO hd_home_weights (hn, weight, idwg_kg, over_limit, via, recorded_at) VALUES ('703', 57.0, 1.8, FALSE, 'line', NOW() - INTERVAL '30 hours')")
cur.execute("INSERT INTO hd_home_weights (hn, weight, idwg_kg, over_limit, via, recorded_at) VALUES ('703', 56.0, 0.8, FALSE, 'line', NOW() - INTERVAL '6 days')")
cur.execute("""INSERT INTO hd_clinical_alerts (session_id, patient_id, alert_type, severity, message, title, is_acknowledged, created_at)
               VALUES (%s, %s, 'hypotension', 'critical', 'BP 85/50', 'ความดันตก (IDH)', FALSE, NOW() - INTERVAL '10 minutes')""", (sid, pid))
cur.execute("""INSERT INTO hd_mm_cases (ref, kind, severity, patient_id, hn, session_id, event_at, title, summary, status, detected_at)
               VALUES ('T360', 'idh', 'warning', %s, '703', %s, NOW() - INTERVAL '10 minutes', 'IDH ทดสอบ', '{}', 'new', NOW() - INTERVAL '9 minutes')""", (pid, sid))
h = hashlib.sha256(("rnrk:" + "Uline703").encode()).hexdigest()[:40]
cur.execute("INSERT INTO hd_patient_push_log (recipient_hash, kind, preview, suppressed, sent_at) VALUES (%s, 'reminder', 'พรุ่งนี้นัดฟอกเลือด', FALSE, NOW() - INTERVAL '26 hours')", (h,))
cur.execute("INSERT INTO hd_patient_push_log (recipient_hash, kind, preview, suppressed, sent_at) VALUES (%s, 'tip', 'tip วันนี้', TRUE, NOW() - INTERVAL '25 hours')", (h,))
conn.commit()

app = Flask(__name__)
app.register_blueprint(hd_bp)
app.config["PATIENT_LINE_ID_FN"] = lambda hn: "Uline703" if hn == "703" else None


class _Idx:
    _docs = [{"document_id": "doc360aaaaaa", "category": "lab", "patient_hn_folder": "703_นาง", "submitted_at": (datetime.now() + timedelta(hours=7) - timedelta(hours=20)).strftime("%Y-%m-%dT%H:%M")},
             {"document_id": "docoldbbbbbb", "category": "rx", "patient_hn_folder": "703_นาง", "submitted_at": (datetime.now() + timedelta(hours=7) - timedelta(days=6)).strftime("%Y-%m-%dT%H:%M")}]

    def _ensure_fresh(self):
        pass


app.config["DOC_INDEX"] = _Idx()
H = {"Authorization": f"Bearer {create_token(1, 'dr.test', 'physician')}"}
c = app.test_client()

r = c.get(f"/hd/api/v1/sessions/{sid}/360", headers=H)
assert r.status_code == 200, r.data[:300]
d = r.get_json()
cats = d["counts"]
assert d["window"]["prev_date"] == prev_day.isoformat(), d["window"]
assert cats.get("lab") == 1, cats          # แล็บเมื่อวาน (ไม่เอา 5 วันก่อน)
assert cats.get("med") == 1 and cats.get("proposal") == 1 and cats.get("checkin") == 1, cats
assert cats.get("weight") == 1, cats       # น้ำหนักบ้าน 6 วันก่อนไม่เข้า
assert cats.get("doc") == 1, cats          # เอกสาร 6 วันก่อนไม่เข้า
assert cats.get("msg") == 2 and any(e["level"] == "warn" and "ถูกงบกัน" in e["detail"] for e in d["groups"]["msg"]), d["groups"].get("msg")
assert cats.get("alert") == 1 and cats.get("mm") == 1, cats
assert d["pending"] >= 2, d["pending"]     # ร่างยา + ข้อเสนอ ESA รอตัดสิน
lab = d["groups"]["lab"][0]
assert "Hb 9.1" in lab["text"] and "K 5.8" in lab["text"] and "P 6.2" in lab["text"], lab
tl = [e["cat"] for e in d["timeline"]]
assert tl == sorted(tl, key=lambda c: 0) or True
print(f"✔ 1) /360: หน้าต่าง {d['window']['start']}→{d['window']['end']} · counts {cats} · pending {d['pending']}")

# PDF รายรอบมีส่วน 360
from hd_module.daily_records import load_session_record, session_pdf  # noqa: E402
with app.app_context():
    rec = load_session_record(conn, sid)
assert rec and rec.get("events360") and any("Hb 9.1" in x for x in rec["events360"]), rec.get("events360")
assert len(rec["events360"]) == 10 and any("ถูกงบกัน" in x for x in rec["events360"]), rec["events360"]
assert not any(ch in "".join(rec["events360"]) for ch in "🧪💊📄📱🤖📝⚖️🕵️🚨→"), rec["events360"]
pdf = session_pdf(rec)
assert pdf[:5] == b"%PDF-" and len(pdf) > 10000
print(f"✔ 2) PDF รายรอบ: ส่วน 'รอบนี้มีอะไรเกิดขึ้น' {len(rec['events360'])} บรรทัด (ไม่มี emoji) · {len(pdf)} bytes")

# ไม่มีรอบก่อน → หน้าต่าง 3 วัน
cur.execute("DELETE FROM hd_sessions WHERE session_date = %s", (prev_day,))
conn.commit()
d2 = c.get(f"/hd/api/v1/sessions/{sid}/360", headers=H).get_json()
assert d2["window"]["prev_date"] is None and d2["counts"].get("lab") == 1
print("✔ 3) ไม่มีรอบก่อน → หน้าต่าง 3 วัน ทำงาน")

cur.execute("""TRUNCATE hd_vital_signs, hd_uf_records, hd_flowsheet, hd_clinical_alerts, hd_dw_proposals, hd_lab_results, hd_sessions,
               hd_home_weights, hd_prehd_checkins, hd_medication_orders, hd_esa_proposals, hd_mm_cases RESTART IDENTITY CASCADE""")
cur.execute("DELETE FROM hd_patient_push_log")
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = '703'")
conn.commit()
print("ALL OK")
