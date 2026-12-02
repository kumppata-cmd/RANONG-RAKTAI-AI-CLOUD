"""2 ธ.ค. 2569 ระยะ 1 ข้อ 3 — คำสั่งรายงาน LINE ตอบจาก HD (PG จริง · เรียก view จริงผ่าน hook)"""
import os
import re
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"

from flask import Flask  # noqa: E402

from hd_module import line_reports as lr  # noqa: E402
from hd_module.blueprint import hd_bp, _thai_today  # noqa: E402

HNS = ["90971", "90972", "90973"]
conn = pgshim.connect()
cur = conn.cursor()
cur.execute("DELETE FROM hd_lab_results WHERE patient_id IN (SELECT id FROM hd_patient_mapping WHERE hn = ANY(%s))", (HNS,))
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", (HNS,))
cur.execute("""INSERT INTO hd_patient_mapping (hn, patient_name, is_active, vascular_access, esa_drug, schedule_days) VALUES
               ('90971','ก',TRUE,'AVF','Epiao','จ/พ/ศ'), ('90972','ข',TRUE,'Perm cath','','อ/พฤ'),
               ('90973','ค',FALSE,'AVF','Epiao','จ/พ/ศ') RETURNING id, hn""")
pid = {r[1]: r[0] for r in cur.fetchall()}
today = _thai_today()
for hn, d, hb, ph in (("90971", today - timedelta(days=5), 11.0, 4.5), ("90972", today - timedelta(days=6), 8.9, 6.8),
                      ("90971", today - timedelta(days=45), 9.0, 6.0), ("90972", today - timedelta(days=50), 9.5, 6.1),
                      ("90973", today - timedelta(days=3), 11.5, 4.0)):
    cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, hemoglobin, phosphate) VALUES (%s,%s,%s,%s)", (pid[hn], d, hb, ph))
conn.commit()
cur.execute("SELECT COUNT(*) FROM hd_patient_mapping WHERE is_active = TRUE")
n_active = cur.fetchone()[0]

app = Flask(__name__)
app.register_blueprint(hd_bp)
fn = lr.make_report_fn(app)

# 1) kpihd — ผู้ป่วยนับจาก HD active (ไม่ใช่ทะเบียนเอกสาร) + Hb จาก hd_labs + ลิงก์
t = fn("kpi")
assert t and f"(active ใน HD): {n_active} คน" in t and "Hb ในเป้า" in t and "/hd/kpi" in t, t
assert "90971" not in t and "ก " not in t.split("\n")[0]
print("✔ 1 kpihd: ผู้ป่วย active ใน HD", n_active, "คน · Hb จาก hd_labs · ลิงก์ /hd/kpi")

# 2) ha / สรุปเดือน — ตัวเลขชุดเดียวกับหน้า HD (view จริง) + ลิงก์
t = fn("ha")
assert t and t.startswith("📊 ตัวชี้วัดคุณภาพ HD") and "/hd/quality" in t, t
t = fn("monthly")
assert t and t.startswith("📊 รายงานประจำเดือน") and "/hd/quality" in t, t
print("✔ 2 ha / สรุปเดือน = ข้อความจาก /report/quality-indicators · /report/monthly-summary + ลิงก์")

# 3) KPIไต — รวมค่าที่กรอกใน HD · ไม่นับผู้ป่วยจำหน่าย
t = fn("nephro")
assert t and "Hb 10–12" in t and "/hd/labs" in t, t
m = re.search(r"Hb 10–12 g/dL: [\d.]+% \((\d+)/(\d+)\)", t)
assert m and int(m.group(2)) >= 2, t
print("✔ 3 KPIไต: ค่าล่าสุดต่อคน 90 วันจาก hd_labs · ลิงก์ /hd/labs")

# 4) แนวโน้มแล็บ เดือน — เทียบช่วงก่อนหน้า
t = fn("lab_trend", "monthly")
assert t and "แนวโน้มแล็บ HD — 1 เดือน" in t and "ก่อนหน้า" in t, t
assert fn("lab_trend", "weird") is None
print("✔ 4 แนวโน้มแล็บ: % ในเป้าช่วงนี้ vs ช่วงก่อน (ลูกศร) · ช่วงไม่รู้จัก → ทางเดิม")

# 5) สวิตช์ off → ทางเดิมทุกคำสั่ง
cur.execute("INSERT INTO hd_settings (key, value) VALUES ('line_reports_hd','off') ON CONFLICT (key) DO UPDATE SET value = 'off'")
conn.commit()
from hd_module import blueprint as _bp  # noqa: E402
try:
    _bp._SETTING_CACHE.clear()
except Exception:
    pass
for k in lr.KINDS:
    assert fn(k, "monthly") is None, k
print("✔ 5 ⚙️ line_reports_hd = off → ทุกคำสั่งกลับทางเดิม")

cur.execute("DELETE FROM hd_settings WHERE key = 'line_reports_hd'")
cur.execute("DELETE FROM hd_lab_results WHERE patient_id = ANY(%s)", (list(pid.values()),))
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", (HNS,))
conn.commit()
print("ALL OK")
