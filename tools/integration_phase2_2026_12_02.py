"""2 ธ.ค. 2569 ระยะ 2 — คำสั่งแพทย์ตอบรับ · แจ้งไม่มา · สรุปเช้าพยาบาล · เอกสาร HD จาก LINE (PG จริง + Flask API จริง)"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ["JWT_SECRET"] = "integration-secret-0123456789abcdef"
os.environ["HD_JWT_SECRET"] = "integration-secret-0123456789abcdef"

from flask import Flask  # noqa: E402

from hd_module import blueprint as bp  # noqa: E402
from hd_module import line_bridge as lb  # noqa: E402
from hd_module import order_ack as oa  # noqa: E402
from hd_module.auth import create_token  # noqa: E402
from hd_module.patient_engage import make_token  # noqa: E402

GID = "C" + "a" * 32
PHYS = "U" + "b" * 32
pushed = []


def push(to, msg):
    pushed.append((to, msg))
    return True


conn = pgshim.connect()
cur = conn.cursor()
cur.execute("DROP TABLE IF EXISTS hd_order_acks")
cur.execute("DROP TABLE IF EXISTS hd_attendance_reports")
oa._READY["ok"] = False
from hd_module import attendance as _att  # noqa: E402
_att._READY["ok"] = False
HNS = ["90981", "90982"]
cur.execute("DELETE FROM hd_clinical_alerts WHERE session_id IN (SELECT s.id FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id WHERE p.hn = ANY(%s))", (HNS,))
cur.execute("DELETE FROM hd_vital_signs WHERE session_id IN (SELECT s.id FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id WHERE p.hn = ANY(%s))", (HNS,))
cur.execute("DELETE FROM hd_sessions WHERE patient_id IN (SELECT id FROM hd_patient_mapping WHERE hn = ANY(%s))", (HNS,))
cur.execute("DELETE FROM hd_prehd_checkins WHERE hn = ANY(%s)", (HNS,))
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", (HNS,))
today = bp._thai_today()
letter = {0: "จ", 1: "อ", 2: "พ", 3: "พฤ", 4: "ศ", 5: "ส", 6: "อา"}[today.weekday()]
cur.execute("""INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, is_active, schedule_days) VALUES
               ('90981','นายทดสอบ ระยะสอง',60,TRUE,%s), ('90982','นางทดสอบ ขาดนัด',55,TRUE,%s) RETURNING id, hn""", (letter, letter))
pid = {r[1]: r[0] for r in cur.fetchall()}
cur.execute("INSERT INTO hd_sessions (patient_id, session_date, shift, bed_number, status, started_at) VALUES (%s,%s,'morning',6,'in_progress',NOW()) RETURNING id", (pid["90981"], today))
sid = cur.fetchone()[0]
cur.execute("INSERT INTO hd_sessions (patient_id, session_date, shift, bed_number, status) VALUES (%s,%s,'afternoon',7,'scheduled') RETURNING id", (pid["90982"], today))
sid2 = cur.fetchone()[0]
cur.execute("""INSERT INTO hd_clinical_alerts (session_id, patient_id, alert_type, severity, title, message, acknowledged)
               VALUES (%s,%s,'hypotension','critical','ความดันต่ำ','BP 82/50',FALSE) RETURNING id""", (sid, pid["90981"]))
aid = cur.fetchone()[0]
for k, v in (("order_ack", "on"), ("patient_absent_report", "on"), ("nurse_morning_brief", "on"), ("hd_docs_to_line", "on"),
             ("nurse_group_id", GID), ("physician_line_id", PHYS)):
    cur.execute("INSERT INTO hd_settings (key, value) VALUES (%s,%s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (k, v))
conn.commit()
bp._SETTING_CACHE.clear()

app = Flask(__name__, template_folder=os.path.join(os.path.dirname(os.path.dirname(__file__)), "hd_module", "templates"))
app.config["LINE_PUSH_FN"] = push
app.register_blueprint(bp.hd_bp)
app.register_blueprint(bp.hd_web)
c = app.test_client()
DR = {"Authorization": f"Bearer {create_token(1, 'dr.test', 'physician')}"}
RN = {"Authorization": f"Bearer {create_token(2, 'rn.test', 'nurse')}"}

# ── ข้อ 5 ──
r = c.post(f"/hd/api/v1/alerts/{aid}/order", json={"order": "NSS 200 mL bolus · ลด UF"}, headers=DR)
assert r.status_code == 200 and r.get_json()["relayed_to_nurses"], r.data[:300]
to, msg = pushed[-1]
assert to == GID and "NSS 200 mL" in msg and 'รับคำสั่ง C' in msg, msg
code = msg.split('รับคำสั่ง C')[1].split('"')[0]
oid = int(code)
t = lb.hd_alert_ack_line(f"รับคำสั่ง C{oid}", "กลุ่มพยาบาล abc123")
assert t.startswith(f"✅ รับคำสั่ง C{oid} แล้ว") and "เตียง 6" in t and "90981" not in t, t
assert "มีผู้รับแล้ว" in lb.hd_alert_ack_line(f"รับคำสั่ง C{oid}", "x")
assert lb.hd_alert_ack_line("รับคำสั่ง C999999", "x").startswith("❌ ไม่พบ")
print("✔ 5a คำสั่งจากแจ้งเตือน → กลุ่มมีรหัส C · 'รับคำสั่ง C..' บันทึกผู้รับ · ซ้ำ/ไม่พบ ตอบถูก")

with app.test_request_context("/"):
    r = bp._relay_order("dw", 1, "90982", None, "น้ำหนักแห้ง → 54.5 kg", "dr", "🎯 ปรับน้ำหนักแห้ง")
assert r["sent"] and r["order_code"].startswith("C")
oid2 = int(r["order_code"][1:])
cur.execute("UPDATE hd_order_acks SET sent_at = NOW() - INTERVAL '31 minutes' WHERE id = %s", (oid2,))
conn.commit()
n0 = len(pushed)
with app.app_context():
    st = bp.run_order_reminders()
assert st["reminded"] == 1 and st["escalated"] == 0, st
assert pushed[-1][0] == GID and f"C{oid2} ยังไม่มีผู้รับ" in pushed[-1][1]
with app.app_context():
    assert bp.run_order_reminders()["reminded"] == 0                     # ยังไม่ถึง 60 นาที
cur.execute("UPDATE hd_order_acks SET sent_at = NOW() - INTERVAL '61 minutes' WHERE id = %s", (oid2,))
conn.commit()
with app.app_context():
    st = bp.run_order_reminders()
assert st["reminded"] == 1 and st["escalated"] == 1, st
assert any(p[0] == PHYS and f"C{oid2}" in p[1] for p in pushed[n0:])
with app.app_context():
    assert bp.run_order_reminders()["reminded"] == 0                     # ครบ 2 ครั้งแล้วหยุด
print("✔ 5b ค้าง 30 นาที → เตือนกลุ่ม · 60 นาที → เตือนซ้ำ + แพทย์ 1:1 · ครบ 2 ครั้งหยุด")

# คำสั่งจากแจ้งเตือนที่รับทราบในหน้า HD หลังสั่ง → ปิดเอง
cur.execute("""INSERT INTO hd_clinical_alerts (session_id, patient_id, alert_type, severity, title, message, acknowledged)
               VALUES (%s,%s,'hypotension','warning','ความดันต่ำ','BP 95/60',FALSE) RETURNING id""", (sid, pid["90981"]))
aid2 = cur.fetchone()[0]
conn.commit()
c.post(f"/hd/api/v1/alerts/{aid2}/order", json={"order": "วัดซ้ำ 15 นาที"}, headers=DR)
oid3 = int(pushed[-1][1].split('รับคำสั่ง C')[1].split('"')[0])
c.post(f"/hd/api/v1/alerts/{aid2}/acknowledge", json={}, headers=RN)
cur.execute("UPDATE hd_order_acks SET sent_at = sent_at - INTERVAL '40 minutes' WHERE id = %s", (oid3,))
cur.execute("UPDATE hd_clinical_alerts SET acknowledged_at = NOW() WHERE id = %s AND acknowledged_at IS NULL", (aid2,))
conn.commit()
with app.app_context():
    st = bp.run_order_reminders()
assert st["closed"] >= 1 and st["reminded"] == 0, st
d = c.get("/hd/api/v1/orders", headers=RN).get_json()
assert d["pending"] == 1 and {x["code"] for x in d["items"]} >= {f"C{oid}", f"C{oid2}", f"C{oid3}"}, d
assert c.post(f"/hd/api/v1/orders/{oid2}/ack", headers=RN).status_code == 200
assert c.get("/hd/api/v1/orders", headers=RN).get_json()["pending"] == 0
print("✔ 5c รับทราบแจ้งเตือนในหน้า HD หลังสั่ง = ปิดเอง · API รายการ/รับแทน")

# สวิตช์ปิด = ข้อความเดิมทุกตัวอักษร
cur.execute("UPDATE hd_settings SET value = 'off' WHERE key = 'order_ack'")
conn.commit()
bp._SETTING_CACHE.clear()
c.post(f"/hd/api/v1/alerts/{aid2}/order", json={"order": "ทดสอบปิด"}, headers=DR)
assert "รับคำสั่ง" not in pushed[-1][1] and pushed[-1][1].endswith("→ เตียง 6")
with app.app_context():
    assert bp.run_order_reminders() == {"off": True}
cur.execute("UPDATE hd_settings SET value = 'on' WHERE key = 'order_ack'")
conn.commit()
bp._SETTING_CACHE.clear()
print("✔ 5d ⚙️ order_ack off → ข้อความ/การส่งเหมือนเดิม · ไม่เตือนซ้ำ")

# ── ข้อ 6 ──
day_str = today.strftime("%Y%m%d")
tok = make_token("checkin", "90982", day_str)
page = c.get(f"/hd/checkin/{tok}").get_data(as_text=True)
assert "วันนี้มาฟอกตามนัดได้ไหม" in page and "นอนโรงพยาบาล" in page
n0 = len(pushed)
r = c.post("/hd/api/v1/prehd/submit", json={"token": tok, "weight_home": None, "symptoms": ["ไข้"], "meds_taken": "ครบ",
                                            "attend": "absent", "attend_reason": "ไม่สบาย", "attend_note": "ไข้ตั้งแต่เมื่อคืน"})
d = r.get_json()
assert r.status_code == 200 and d["attend"] == "absent" and "โทรติดต่อกลับ" in d["message"], d
assert any(p[0] == GID and "มาไม่ได้วันนี้" in p[1] and "ไม่สบาย" in p[1] for p in pushed[n0:])
beds = c.get("/hd/api/v1/dashboard/beds?shift=afternoon", headers=RN).get_json()
tp = {p["hn"]: p for p in beds.get("today_patients", [])}
assert tp["90982"]["attend"]["status"] == "absent" and not tp["90982"]["attend"]["handled"], tp.get("90982")
rid = tp["90982"]["attend"]["id"]
r = c.post(f"/hd/api/v1/attendance/{rid}/handle", json={"action": "cancel_session"}, headers=RN)
assert r.status_code == 200 and r.get_json()["cancelled"] == 1, r.data
cur.execute("SELECT status::text, cancel_reason FROM hd_sessions WHERE id = %s", (sid2,))
st, why = cur.fetchone()
assert st == "cancelled" and "ไม่มา" in why and "ไม่สบาย" in why, (st, why)
# เปลี่ยนใจ "มาตามนัด" หลังพยาบาลจัดการแล้ว → ไม่ลบประวัติ
r = c.post("/hd/api/v1/prehd/submit", json={"token": tok, "symptoms": [], "meds_taken": "ครบ", "attend": "come"})
assert "attend" not in r.get_json()
cur.execute("SELECT COUNT(*) FROM hd_attendance_reports WHERE hn = '90982'")
assert cur.fetchone()[0] == 1
print("✔ 6 เช็คอิน 'มาไม่ได้' → กลุ่มพยาบาล + ป้าย Dashboard → พยาบาลยกเลิกรอบ (นับ no-show เดิม) · ประวัติไม่หาย")

# ── ข้อ 8 ──
cur.execute("INSERT INTO hd_prehd_checkins (hn, checkin_date, weight_home, symptoms, meds_taken, flagged) VALUES ('90981',%s,64.2,'เจ็บอก/แน่นหน้าอก','ไม่ครบ',TRUE) ON CONFLICT (hn, checkin_date) DO UPDATE SET weight_home = 64.2", (today,))
conn.commit()
d = c.get("/hd/api/v1/nurse-brief", headers=RN).get_json()
t = d["text"]
assert d["roster"] >= 2 and "นัดฟอกวันนี้" in t and "นายทดสอบ ระยะสอง" in t and "🚨 เจ็บอก" in t and "ยาเช้าไม่ครบ" in t, t
assert "นางทดสอบ ขาดนัด" in t and "มาไม่ได้วันนี้" in t, t
n0 = len(pushed)
with app.app_context():
    st = bp.run_nurse_brief()
assert st["sent"] and pushed[-1][0] == GID and pushed[-1][1] == t, st
print("✔ 8 สรุปเช้า: นัด/เช็คอิน/ต้องดู (อาการ·น้ำหนักบ้าน·ยา)/แจ้งไม่มา → กลุ่มพยาบาล")

# ── ข้อ 7 ──
fn = lb.make_docs_fn(app)

blk = fn("search", "ผลแล็บ 90981")
assert blk and f"HD{sid}" in blk and "นายทดสอบ ระยะสอง" in blk, blk
assert fn("search", "ขาดนัด") is None                                     # มีแต่รอบ cancelled → ไม่มีรายการ
assert fn("search", "zz") is None
rep = fn("file", f"HD{sid}")
assert rep and "/hd/doc/session/" in rep and "ห้ามส่งต่อ" in rep, rep
link = rep.split("/hd/doc/session/")[1].split()[0]
r = c.get(f"/hd/doc/session/{link}")
assert r.status_code == 200 and r.mimetype == "application/pdf" and r.data[:4] == b"%PDF", (r.status_code, r.data[:80])
assert c.get("/hd/doc/session/1.20200101.deadbeef").status_code == 403
assert fn("file", "HD999999999").startswith("❌")
assert fn("file", "a1b2c3d4") is None
print("✔ 7 'ค้นหา <HN>' ต่อท้ายรอบฟอก HD · 'ขอไฟล์ HD..' → ลิงก์ PDF 24 ชม. เปิดได้ · ลิงก์ปลอม/หมดอายุ = 403")

# ── cleanup ──
cur.execute("DELETE FROM hd_settings WHERE key IN ('order_ack','patient_absent_report','nurse_morning_brief','hd_docs_to_line','nurse_group_id','physician_line_id')")
cur.execute("DELETE FROM hd_clinical_alerts WHERE session_id IN (%s, %s)", (sid, sid2))
cur.execute("DELETE FROM hd_sessions WHERE id IN (%s, %s)", (sid, sid2))
cur.execute("DELETE FROM hd_prehd_checkins WHERE hn = ANY(%s)", (HNS,))
cur.execute("DELETE FROM hd_attendance_reports WHERE hn = ANY(%s)", (HNS,))
cur.execute("DELETE FROM hd_order_acks")
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", (HNS,))
conn.commit()
print("ALL OK")
