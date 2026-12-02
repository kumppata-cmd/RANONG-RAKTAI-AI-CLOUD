"""2 ธ.ค. 2569 ระยะ 1 ข้อ 2 — รับทราบแจ้งเตือน HD จาก LINE ("รับทราบ H123") — PG จริง"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
from hd_module import line_bridge as lb  # noqa: E402
from hd_module.vital_alerts import store_alerts, build_line_message  # noqa: E402

conn = pgshim.connect()
cur = conn.cursor()
cur.execute("ALTER TABLE hd_clinical_alerts ADD COLUMN IF NOT EXISTS feedback VARCHAR(12)")
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = '90901'")
cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, is_active) VALUES ('90901','ทดสอบ แจ้งเตือน',60,TRUE) RETURNING id")
pid = cur.fetchone()[0]
cur.execute("INSERT INTO hd_sessions (patient_id, session_date, shift, bed_number, status) VALUES (%s, CURRENT_DATE, 'morning', 7, 'in_progress') RETURNING id", (pid,))
sid = cur.fetchone()[0]
created = store_alerts(cur, sid, pid, [{"alert_type": "hypotension", "severity": "critical", "title": "ความดันต่ำวิกฤต", "message": "BP 82/50"},
                                       {"alert_type": "heart_rate", "severity": "warning", "title": "ชีพจรผิดปกติ", "message": "HR 130"}])
conn.commit()
a1, a2 = created[0]["id"], created[1]["id"]
msg = build_line_message({"name": "ทดสอบ", "hn": "90901", "bed": 7, "session_id": sid}, created[0], "https://x")
assert f'รับทราบ H{a1}' in msg and f'ไม่จำเป็น H{a1}' in msg
print("✔ 1 ข้อความแจ้งเตือนมีรหัส H<id> ให้ตอบกลับ")

assert lb.hd_alert_ack_line("รับทราบ a1b2c3d4", "x") is None
t = lb.hd_alert_ack_line(f"รับทราบ H{a1}", "แพทย์ abc123")
assert t.startswith("✅ รับทราบแล้ว") and "เตียง 7" in t and "90901" not in t, t
cur.execute("SELECT acknowledged, is_acknowledged, acknowledged_at IS NOT NULL, feedback FROM hd_clinical_alerts WHERE id = %s", (a1,))
assert cur.fetchone() == (True, True, True, None)
t = lb.hd_alert_ack_line(f"ไม่จำเป็น H{a2}", "กลุ่มพยาบาล 9f9f9f")
cur.execute("SELECT acknowledged, feedback FROM hd_clinical_alerts WHERE id = %s", (a2,))
assert cur.fetchone() == (True, "not_needed") and t.startswith("👎"), t
t = lb.hd_alert_ack_line(f"รับทราบ H{a1}", "แพทย์ abc123")
assert "เคยรับทราบแล้ว" in t
assert lb.hd_alert_ack_line("รับทราบ H999999999", "x").startswith("❌ ไม่พบ")
print("✔ 2 รับทราบ → acknowledged + เวลา · ไม่จำเป็น → feedback · ซ้ำ = แจ้งว่าเคยรับทราบ · ไม่พบ = แจ้ง · รหัสระบบเดิมไม่ชน")

cur.execute("DELETE FROM hd_clinical_alerts WHERE session_id = %s", (sid,))
cur.execute("DELETE FROM hd_sessions WHERE id = %s", (sid,))
cur.execute("DELETE FROM hd_patient_mapping WHERE id = %s", (pid,))
conn.commit()
print("ALL OK")
