"""2 ธ.ค. 2569 — สรุปส่งต่อเวร: เวลาไทย · Alert วันนี้ (ครบ) แยกจากค้างวันก่อน (จำนวน+ลิงก์) · ชื่อไม่ซ้ำ — PG จริง"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
from hd_module.shift_handover import generate_handover_summary  # noqa: E402

conn = pgshim.connect()
cur = conn.cursor()
cur.execute("SELECT COUNT(*) FROM hd_clinical_alerts WHERE acknowledged = FALSE")
base_unacked = cur.fetchone()[0]
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = '90997'")
cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active) VALUES ('90997','นายทดสอบ ส่งเวร',TRUE) RETURNING id")
pid = cur.fetchone()[0]
cur.execute("INSERT INTO hd_sessions (patient_id, session_date, shift, bed_number, status) VALUES (%s, CURRENT_DATE, 'morning', 5, 'completed') RETURNING id", (pid,))
sid = cur.fetchone()[0]
cur.execute("""INSERT INTO hd_clinical_alerts (session_id, patient_id, alert_type, severity, title, message, acknowledged, created_at) VALUES
   (%s,%s,'esa','warning','งด ESA ไม่ระบุเหตุผล — นายทดสอบ ส่งเวร (HN 90997)','m',FALSE, NOW() - INTERVAL '10 minutes'),
   (%s,%s,'idh','critical','ความดันตก (IDH) — BP 82/50','m',FALSE, NOW() - INTERVAL '5 minutes'),
   (%s,%s,'idh','warning','ของเก่า','m',FALSE, NOW() - INTERVAL '3 days')""", (sid, pid, sid, pid, sid, pid))
conn.commit()
r = generate_handover_summary("local", "evening")
t = r["line_message"]
assert " UTC" not in t and " น. · " in t.split("\n")[1], t
assert [a["title"] for a in r["pending_alerts"]][:2] == ["ความดันตก (IDH) — BP 82/50", "งด ESA ไม่ระบุเหตุผล — นายทดสอบ ส่งเวร (HN 90997)"]
assert "ของเก่า" not in t and r["older_unacked"] >= 1 and "🗂 ค้างจากวันก่อน" in t and "/hd/alerts" in t, t
assert "(HN 90997) — เตียง 5" in t and t.count("นายทดสอบ ส่งเวร") == 2, t      # 1 ในรายการเตียงเสร็จ + 1 ใน title (ไม่ซ้ำท้าย)
assert "🔴 ความดันตก (IDH) — BP 82/50 — นายทดสอบ ส่งเวร เตียง 5" in t
print("✔ สรุปส่งต่อเวร: เวลาไทย · วันนี้เรียงวิกฤตก่อน · ของเก่าเป็นจำนวน+ลิงก์ · ชื่อไม่ซ้ำ")
print("\n".join(l for l in t.split("\n") if "ack" in l or "ค้าง" in l or "เตียง 5" in l))
cur.execute("DELETE FROM hd_clinical_alerts WHERE session_id = %s", (sid,))
cur.execute("DELETE FROM hd_sessions WHERE id = %s", (sid,))
cur.execute("DELETE FROM hd_patient_mapping WHERE id = %s", (pid,))
conn.commit()
print("ALL OK")
