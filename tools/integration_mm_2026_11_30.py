"""30 พ.ย. 2569 — Integration ปรับปรุง Auto-M&M บน PostgreSQL จริง: bp_fall vs IDH · reclassify · เลขรันไม่เผา · coverage/interventions/labs_latest ใน build_case"""
import os, sys
from datetime import date, datetime, timedelta
sys.path.insert(0, os.path.dirname(__file__)); sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim; pgshim.install(); os.environ["HD_DATABASE_URL"] = "local"
from hd_module import auto_mm as mm

conn = pgshim.connect(); cur = conn.cursor()
cur.execute("""TRUNCATE hd_vital_signs, hd_uf_records, hd_flowsheet, hd_clinical_alerts, hd_sessions, hd_lab_results, hd_mm_cases, hd_idh_twin_state,
               hd_medication_orders, hd_esa_proposals, hd_dw_proposals, hd_lab_proposals, hd_shadow_findings, hd_clone_predictions RESTART IDENTITY CASCADE""")
cur.execute("DELETE FROM hd_patient_mapping"); cur.execute("DELETE FROM hd_settings WHERE key = 'mm_idh_nadir_min'"); conn.commit()
today = date.today()
def patient(hn, nm):
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, is_active, schedule_days) VALUES (%s,%s,75.0,TRUE,'mon,wed,fri') RETURNING id", (hn, nm)); return cur.fetchone()[0]
def session(pid, start, hours, sbps, symptoms=None, uf_notes=None):
    s = datetime.combine(today - timedelta(days=1), datetime.min.time()) + timedelta(hours=start)
    cur.execute("""INSERT INTO hd_sessions (patient_id, bed_number, session_date, status, pre_weight, post_weight, uf_goal, actual_uf, started_at, ended_at, shift)
                   VALUES (%s, 7, %s, 'completed', 80.5, 76.4, 4000, 4100, %s, %s, 'morning') RETURNING id""", (pid, today - timedelta(days=1), s, s + timedelta(hours=hours)))
    sid = cur.fetchone()[0]
    for m, sbp in sbps:
        cur.execute("INSERT INTO hd_vital_signs (session_id, phase, recorded_at, sbp, dbp, heart_rate, symptoms) VALUES (%s,'intra',%s,%s,80,70,%s)",
                    (sid, s + timedelta(minutes=m), sbp, symptoms if m == 241 else None))
    for i in range(8):
        cur.execute("INSERT INTO hd_uf_records (session_id, recorded_at, uf_removed, uf_rate, notes) VALUES (%s,%s,%s,1000,%s)", (sid, s + timedelta(minutes=35 + 30 * i), 500 * (i + 1), uf_notes))
    return sid, s
pA = patient("401", "A soft"); pB = patient("402", "B symptomatic"); pC = patient("403", "C true idh")
series = [(60, 165), (61, 165), (62, 164), (136, 148), (137, 148), (205, 150), (206, 150), (241, 121), (252, 143), (253, 143), (331, 143)]
sA, stA = session(pA, 5.4, 5.5, series)                                  # 165→121 ไม่มีอาการ → bp_fall
sB, stB = session(pB, 5.4, 5.5, series, symptoms="หน้ามืด")                # มีอาการ → idh
sC, stC = session(pC, 5.4, 4.0, [(1, 150), (120, 130), (180, 85), (200, 110)])  # ต่ำสุด 85 → idh
cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, hemoglobin) VALUES (%s, %s, 10.0)", (pA, today - timedelta(days=28)))
cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, potassium, albumin) VALUES (%s, %s, 4.8, 3.6)", (pA, today - timedelta(days=8)))
cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, phosphate) VALUES (%s, %s, 6.1)", (pA, today - timedelta(days=2)))
cur.execute("INSERT INTO hd_clone_predictions (source, patient_id, hn, domain, predicted, actual, matched, confidence, created_at) VALUES ('esa:1',%s,'401','esa','increase',NULL,NULL,0.7,%s)", (pA, datetime.now() - timedelta(days=3)))
cur.execute("INSERT INTO hd_clone_predictions (source, patient_id, hn, domain, predicted, actual, matched, confidence, created_at) VALUES ('dw:1',%s,'401','dw','',NULL,NULL,0.5,%s)", (pA, datetime.now() - timedelta(days=3)))
conn.commit()

d1 = mm.detect(conn, since_days=3)
cur.execute("SELECT last_value FROM hd_mm_cases_id_seq"); seq0 = cur.fetchone()[0]
cur.execute("SELECT ref, kind, severity, title FROM hd_mm_cases ORDER BY id"); rows = cur.fetchall()
kinds = {r[0]: (r[1], r[2]) for r in rows}
assert kinds[f"s{sA}:idh"] == ("bp_fall", "low"), kinds
assert kinds[f"s{sB}:idh"] == ("idh", "medium") and "มีอาการ" in [r for r in rows if r[0] == f"s{sB}:idh"][0][3], rows
assert kinds[f"s{sC}:idh"] == ("idh", "medium"), kinds
print("✔ 1) จำแนก: A 165→121 ไม่มีอาการ = bp_fall(low) · B มีอาการ = IDH · C ต่ำสุด 85 = IDH")
# สแกนซ้ำ 3 รอบ → เลขรันไม่ขยับ ไม่มีเคสใหม่
for _ in range(3):
    d = mm.detect(conn, since_days=3); assert d["new"] == 0
cur.execute("SELECT last_value FROM hd_mm_cases_id_seq"); seq1 = cur.fetchone()[0]
cur.execute("SELECT COUNT(*) FROM hd_mm_cases"); n = cur.fetchone()[0]
assert seq1 == seq0, (seq0, seq1, n)
print("✔ 8) เลขรัน: สแกนซ้ำ 3 รอบ sequence ไม่ขยับ (", seq0, "→", seq1, "สำหรับ", n, "เคส)")
# เปลี่ยนเกณฑ์ → reclassify เคสที่ยังไม่ทบทวน
cur.execute("INSERT INTO hd_settings (key, value) VALUES ('mm_idh_nadir_min','130')"); conn.commit()
mm.detect(conn, since_days=3)
cur.execute("SELECT kind FROM hd_mm_cases WHERE ref = %s", (f"s{sA}:idh",)); assert cur.fetchone()[0] == "idh"
cur.execute("UPDATE hd_settings SET value = '100' WHERE key = 'mm_idh_nadir_min'"); conn.commit()
mm.detect(conn, since_days=3)
cur.execute("SELECT kind, id FROM hd_mm_cases WHERE ref = %s", (f"s{sA}:idh",)); k, cidA = cur.fetchone(); assert k == "bp_fall"
print("✔ 1b) เปลี่ยนเกณฑ์ใน ⚙️ → เคสที่ยังไม่ทบทวนถูกจัดประเภทใหม่ตาม")
# build_case
D = mm.build_case(conn, cidA)
rp = D["replay"]; cov = rp["coverage"]
assert len(rp["points"]) == 6, len(rp["points"])          # dedup 11 → 6
assert cov["pct"] <= 60 and cov["max_gap_min"] >= 70, cov
assert D["interventions"] == [] and D["interventions_center"], D.get("interventions")
ll = D["context"]["labs_latest"]
assert ll["hb"]["v"] == 10.0 and ll["k"]["v"] == 4.8 and ll["phos"]["v"] == 6.1 and "ca" not in ll, ll
assert [c["domain"] for c in D["context"]["clone"]] == ["esa"], D["context"]["clone"]
hyp = (D["blackbox"] or {}).get("hypotheses") or []
r2 = [h for h in hyp if h.startswith("R2")]
assert len(r2) == 1 and "ครั้ง)" in r2[0] and "ฟอกจริง 5.5" in r2[0], hyp
print("✔ 2-7) build_case: dedup 11→6 จุด · coverage", cov, "· การดูแล = ไม่พบ (บอกให้บันทึก) · แล็บล่าสุดรายตัว", {k: v["v"] for k, v in ll.items()}, "· เงาสองกรองบรรทัดว่าง · R2 1 บรรทัด")
DB = mm.build_case(conn, [r for r in rows if r[0] == f"s{sB}:idh"] and cidA + 1)
pdf = mm.case_pdf(mm.get_case(conn, cidA)); assert pdf[:4] == b"%PDF"; open("/tmp/pgtest/mm_case.pdf", "wb").write(pdf)
# LINE: low ไม่ส่ง
pushed = []
cur.execute("UPDATE hd_mm_cases SET line_sent = FALSE, status = 'new', summary = NULL"); conn.commit()
res = mm.run_cycle(conn, push_fn=lambda uid, t: pushed.append(t) or True, physician_ids=["U1"], since_days=3, line_enabled=True)
assert not any("ความดันลดมาก" in t for t in pushed) and any("IDH" in t for t in pushed), pushed
cur.execute("SELECT line_sent FROM hd_mm_cases WHERE id = %s", (cidA,)); assert cur.fetchone()[0] is True
print("✔ LINE: ส่งเฉพาะ IDH", len(pushed), "ข้อความ · bp_fall อยู่บนกระดานไม่ส่ง")
conn.close(); print("✔ INTEGRATION OK — Auto-M&M ปรับปรุง")
