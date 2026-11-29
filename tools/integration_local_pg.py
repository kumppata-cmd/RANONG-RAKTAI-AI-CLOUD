"""29 พ.ย. 2569 — Integration run ของโมดูลใหม่กับ PostgreSQL จริง (ท้องถิ่น ผ่าน tools/pgshim) + ข้อมูลสังเคราะห์
รัน: HD_DATABASE_URL=local python3 tools/integration_local_pg.py   (ต้องมี DB ที่โหลดสคีมาแล้ว — ดู tools/sql_explain_check.py)"""
import os
import sys
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"

from hd_module import auto_mm, msg_budget, order_bridge, shadow_clone  # noqa: E402

conn = pgshim.connect()
cur = conn.cursor()
# ── reset synthetic data ──
for t in ("hd_mm_cases", "hd_clone_predictions", "hd_clone_decisions", "hd_clone_patterns", "hd_patient_push_log"):
    cur.execute(f"DROP TABLE IF EXISTS {t}")
cur.execute("""TRUNCATE hd_vital_signs, hd_uf_records, hd_flowsheet, hd_clinical_alerts, hd_idh_twin_state, hd_esa_proposals, hd_dw_proposals,
               hd_lab_proposals, hd_shadow_findings, hd_medication_orders, hd_lab_results, hd_sessions, hd_prescriptions RESTART IDENTITY CASCADE""")
cur.execute("DELETE FROM hd_patient_mapping")
conn.commit()

# patients
cur.execute("""INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, esa_dose, esa_drug, vascular_access, is_active, date_of_birth, schedule_days)
               VALUES ('100','นายทดสอบ หนึ่ง',60.0,'4000 IU','Epiao','AVF',TRUE,'1954-05-01','mon,wed,fri'),
                      ('101','นางทดสอบ สอง',55.0,'2000 IU','Eprex','AVG',TRUE,'1960-01-01','tue,thu,sat') RETURNING id""")
pids = [r[0] for r in cur.fetchall()]
p1, p2 = pids
cur.execute("INSERT INTO hd_prescriptions (patient_id, duration_hours, effective_date, blood_flow_rate, dialysate_flow_rate, dialyzer_type) VALUES (%s, 4.0, CURRENT_DATE, 300, 500, 'F8') ", (p1,))
t0 = datetime.now() - timedelta(days=1, hours=6)
# session with IDH for p1
cur.execute("""INSERT INTO hd_sessions (patient_id, bed_number, session_date, status, pre_weight, post_weight, uf_goal, actual_uf, started_at, ended_at, shift)
               VALUES (%s, 3, %s, 'completed', 63.5, 60.3, 3500, 3200, %s, %s, 'morning') RETURNING id""", (p1, t0.date(), t0, t0 + timedelta(hours=4)))
sid = cur.fetchone()[0]
for m, sbp, hr in [(0, 138, 70), (30, 130, 76), (60, 120, 84), (90, 110, 92), (120, 86, 100), (150, 104, 90), (240, 118, 80)]:
    cur.execute("INSERT INTO hd_vital_signs (session_id, phase, recorded_at, sbp, dbp, heart_rate) VALUES (%s, 'intra', %s, %s, 70, %s)", (sid, t0 + timedelta(minutes=m), sbp, hr))
for m, rem in [(30, 900), (60, 1800), (90, 2700), (120, 3100)]:
    cur.execute("INSERT INTO hd_uf_records (session_id, recorded_at, uf_removed, uf_rate) VALUES (%s, %s, %s, 1000)", (sid, t0 + timedelta(minutes=m), rem))
cur.execute("INSERT INTO hd_clinical_alerts (session_id, patient_id, alert_type, severity, message) VALUES (%s, %s, 'hypotension', 'critical', 'SBP 86')", (sid, p1))
# older sessions for fingerprint (no IDH)
for d in range(2, 8):
    ts = t0 - timedelta(days=d * 2)
    cur.execute("INSERT INTO hd_sessions (patient_id, bed_number, session_date, status, pre_weight, post_weight, uf_goal, actual_uf, started_at, ended_at, shift) VALUES (%s, 3, %s, 'completed', 62.5, 60.2, 2400, 2300, %s, %s, 'morning') RETURNING id", (p1, ts.date(), ts, ts + timedelta(hours=4)))
    s2 = cur.fetchone()[0]
    for m, sbp in [(0, 135), (60, 130), (120, 126), (180, 124), (240, 122)]:
        cur.execute("INSERT INTO hd_vital_signs (session_id, phase, recorded_at, sbp, dbp, heart_rate) VALUES (%s,'intra',%s,%s,70,72)", (s2, ts + timedelta(minutes=m), sbp))
        cur.execute("INSERT INTO hd_flowsheet (session_id, slot_time, recorded_at, total_uf, ufr, sbp) VALUES (%s, %s, %s, %s, 600, %s)", (s2, (ts + timedelta(minutes=m)).strftime("%H:%M"), ts + timedelta(minutes=m), m * 10, sbp))
# p2: cancelled twice (missed), lab with Hb drop and K high
for d in (1, 3):
    ts = t0 - timedelta(days=d)
    cur.execute("INSERT INTO hd_sessions (patient_id, bed_number, session_date, status, shift, cancel_reason) VALUES (%s, 5, %s, 'cancelled', 'morning', 'ไม่มา')", (p2, ts.date()))
cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, hemoglobin, potassium, source) VALUES (%s, CURRENT_DATE - 40, 11.2, 5.0, 'manual'), (%s, CURRENT_DATE - 1, 8.9, 6.7, 'manual')", (p2, p2))
cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, hemoglobin, tsat, ferritin, source) VALUES (%s, CURRENT_DATE - 2, 13.2, 25, 400, 'manual')", (p1,))
# decisions history for เงาสอง: 6 ESA proposals decided
for i in range(6):
    when = datetime.now() - timedelta(days=60 - i * 9)
    hb = 13.3 if i % 2 == 0 else 8.4
    act = "hold" if i % 2 == 0 else "increase"
    cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, hemoglobin, source) VALUES (%s, %s, %s, 'manual')", (p1, (when - timedelta(days=1)).date(), hb))
    cur.execute("""INSERT INTO hd_esa_proposals (patient_id, hn, hb, hb_date, current_drug, current_dose, action, proposed_dose, status, created_at, decided_by, decided_at)
                   VALUES (%s,'100',%s,%s,'Epiao','4000 IU',%s,%s,'approved',%s,'kamphon',%s)""", (p1, hb, (when - timedelta(days=1)).date(), act, "6000 IU" if act == "increase" else None, when - timedelta(hours=2), when))
# pending proposal now (Hb 13.2 → expect hold)
cur.execute("INSERT INTO hd_esa_proposals (patient_id, hn, hb, hb_date, current_drug, current_dose, action, proposed_dose, status, created_at) VALUES (%s,'100',13.2,CURRENT_DATE-2,'Epiao','4000 IU','hold',NULL,'pending',NOW())", (p1,))
# meds
cur.execute("INSERT INTO hd_medication_orders (patient_id, drug_name, drug_category, dose, route, frequency, is_active, verify_status) VALUES (%s,'Epiao','esa','4000 IU','SC','ตามรอบ',TRUE,'confirmed'), (%s,'Amlodipine','antihypertensive','5 mg','PO','od',TRUE,'confirmed')", (p1, p1))
conn.commit()
print("✔ synthetic data loaded: patients", pids, "idh session", sid)

# ── Auto-M&M ──
det = auto_mm.detect(conn, since_days=5)
print("detect:", det)
cur.execute("SELECT id, kind, hn, title FROM hd_mm_cases ORDER BY id")
cases = cur.fetchall()
print("cases:", cases)
kinds = sorted(c[1] for c in cases)
assert "idh" in kinds and "critical_alert" in kinds and "hb_drop" in kinds and "k_high" in kinds and "missed" in kinds, kinds
idh_case = next(c for c in cases if c[1] == "idh")
d = auto_mm.build_case(conn, idh_case[0])
rp = d.get("replay") or {}
print("replay:", {k: rp.get(k) for k in ("idh_min", "first_high_min", "lead_min", "min_sbp", "envelope_breach_min")}, "points", len(rp.get("points", [])))
assert rp.get("idh_min") == 120, rp
assert d.get("blackbox") and d["blackbox"]["events"], "blackbox timeline missing"
print("fingerprint:", d.get("fingerprint"))
print("counterfactuals:", [c["what"] for c in d["counterfactuals"]])
print("context keys:", {k: len(v) for k, v in d["context"].items()})
print("list:", auto_mm.list_cases(conn)[:2])
print("board:", auto_mm.board(conn))
assert auto_mm.review(conn, idh_case[0], "agenda", "UF เร็วช่วงต้น", "ใช้ UF profile", "kamphon")
sent = []
r = auto_mm.run_cycle(conn, push_fn=lambda uid, txt: sent.append((uid, txt)) or True, physician_ids=["Udoc"], base_url="https://x", since_days=5, line_enabled=True)
print("run_cycle:", r, "line msgs:", len(sent))
assert sent and "Auto-M&M" in sent[0][1]
case_full = auto_mm.get_case(conn, idh_case[0])
assert case_full["status"] == "agenda" and case_full["summary"]
print("✔ Auto-M&M OK")

# ── เงาสอง ──
st = shadow_clone.ingest(conn)
print("ingest:", st)
assert st["added"] == 6
bt = shadow_clone.backtest(conn, "esa", min_cases=3)
print("backtest:", bt)
pr = shadow_clone.predict_pending(conn, min_cases=4)
print("predict_pending:", pr)
preds = shadow_clone.list_predictions(conn, status="open")
print("open prediction:", {k: preds[0][k] for k in ("source", "predicted", "confidence", "n_cases")} if preds else None)
assert preds and preds[0]["predicted"] == "hold", preds
# physician decides → reconcile
cur.execute("UPDATE hd_esa_proposals SET status='approved', decided_by='kamphon', decided_at=NOW() WHERE status='pending'")
conn.commit()
shadow_clone.ingest(conn)
print("reconcile:", shadow_clone.reconcile(conn))
sb = shadow_clone.scoreboard(conn)
print("scoreboard:", sb)
assert sb[0]["resolved"] == 1 and sb[0]["agree"] == 1
print("status keys:", list(shadow_clone.status(conn, with_backtest=True).keys()))
print("mirror:", shadow_clone.mirror(conn)["resolved"])
print("✔ เงาสอง OK")

# ── order bridge ──
res = order_bridge.sync_esa(conn, p1, "increase", "6000 IU", "4000 IU", "kamphon", esa_drug="Epiao")
conn.commit()
print("bridge esa:", res)
cur.execute("SELECT drug_name, dose, is_active FROM hd_medication_orders WHERE patient_id = %s ORDER BY id", (p1,))
rows = cur.fetchall()
print(rows)
assert rows[0][1] == "6000 IU"
res = order_bridge.sync_lab_ap(conn, p1, "iron_iv", "Iron sucrose 100 mg IV ทุกรอบฟอก ×10", "kamphon")
conn.commit()
print("bridge lab_ap:", res)
cur.execute("SELECT drug_name, dose, verify_status, source FROM hd_medication_orders WHERE patient_id = %s AND drug_category = 'iron'", (p1,))
print(cur.fetchall())
print("✔ order bridge OK")

# ── msg budget (direct DB) ──
msg_budget._STATE["table_ok"] = False
cf = lambda: pgshim.connect()  # noqa: E731  (production _conn() sets autocommit; decide() now commits itself too)
print("budget:", [msg_budget.decide("Upat", t, conn_factory=cf, enabled=True, limit=2, staff=set())[0] for t in ("พรุ่งนี้นัดฟอก", "ผลเลือดใหม่", "สรุปหลังฟอก", "🚨 ด่วน")])
print("summary:", msg_budget.today_summary(pgshim.connect()))
print("✔ msg budget OK")

# ── fixed queries: last-clinical rx, passport sessions, time machine meds, BI ──
cur.execute("""SELECT duration_hours, dialysate_flow_rate, blood_flow_rate, dialyzer_type, uf_max FROM hd_prescriptions
               WHERE patient_id = %s AND is_active = TRUE ORDER BY effective_date DESC, id DESC LIMIT 1""", (p1,))
print("rx prefill:", cur.fetchone())
cur.execute("""SELECT session_date FROM hd_sessions WHERE patient_id = %s AND status IN ('completed','in_progress') ORDER BY session_date DESC, id DESC LIMIT 1""", (p1,))
print("passport last session:", cur.fetchone())
cur.execute("""SELECT drug_name, CASE WHEN is_active THEN NULL ELSE COALESCE(updated_at, ordered_at) END FROM hd_medication_orders WHERE patient_id = %s""", (p1,))
print("time machine meds:", len(cur.fetchall()))
cur.execute("""SELECT COUNT(*), COUNT(*) FILTER (WHERE status = 'completed'), AVG(EXTRACT(EPOCH FROM (ended_at - started_at))/3600) FROM hd_sessions
               WHERE EXTRACT(MONTH FROM session_date) = EXTRACT(MONTH FROM CURRENT_DATE)""")
print("bi stats:", cur.fetchone())
conn.close()
print("\n✅ ALL LOCAL INTEGRATION CHECKS PASSED")

# ── stage 2: PDF + monthly lessons + preset ──
conn = pgshim.connect()
c1 = auto_mm.get_case(conn, 1)
pdf = auto_mm.case_pdf(c1)
assert pdf[:4] == b"%PDF" and len(pdf) > 3000, len(pdf)
open("/tmp/pgtest/mm_case_1.pdf", "wb").write(pdf)
print("pdf bytes:", len(pdf))
seen = {}
class R:
    status_code = 200
    text = "x"
    def json(self):
        return {"content": [{"type": "text", "text": "1. IDH 1 ครั้งจาก UF เกินซอง → ใช้ UF profile"}]}
def post(b):
    import json as _j
    seen["body"] = _j.loads(b); return R()
ml = auto_mm.monthly_lessons(conn, datetime.now().strftime("%Y-%m"), post_fn=post, model="m")
print("monthly:", ml)
assert ml["text"] and "temperature" not in seen["body"] and ml["n"] >= 5
assert auto_mm.save_monthly(conn, datetime.now().strftime("%Y-%m"), ml["text"], "kamphon", ml["n"])
print("monthly list:", auto_mm.list_monthly(conn)[0]["month"])
conn.close()
print("✔ stage 2 OK")
