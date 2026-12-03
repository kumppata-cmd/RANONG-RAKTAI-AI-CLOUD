"""3 ธ.ค. 2569 — ใบยาจาก LINE: แฟ้มตั้งตาม HN รพ. (เช่น 00397xxx) → HD ต้องแปลงเป็น HN คลินิกผ่าน hospital_hn — PG จริง
ไม่เดา: ตรงหลายคน / ไม่ตรงใคร / ผู้ป่วย inactive → คืนเลขเดิม"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
from hd_module import line_med_bridge as lmb  # noqa: E402

conn = pgshim.connect()
cur = conn.cursor()
HNS = ("90971", "90972", "90973", "90974")
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", (list(HNS),))
for hn, hosp, act in (("90971", "00990071", True), ("90972", "990072", True), ("90973", "990072", True), ("90974", "00990074", False)):
    cur.execute("INSERT INTO hd_patient_mapping (hn, hospital_hn, patient_name, is_active) VALUES (%s, %s, %s, %s)", (hn, hosp, "ทดสอบ " + hn, act))
conn.commit()


def ok(c, m):
    print(("✓ " if c else "✗ ") + m)
    if not c:
        sys.exit(1)


ok(lmb.clinic_hn_for(cur, "90971") == "90971", "HN คลินิกอยู่แล้ว → คืนเดิม")
ok(lmb.clinic_hn_for(cur, "00990071") == "90971", "แฟ้ม HN รพ. (มีศูนย์นำ) → HN คลินิก")
ok(lmb.clinic_hn_for(cur, "990071") == "90971", "แฟ้ม HN รพ. (ไม่มีศูนย์นำ) → HN คลินิก")
ok(lmb.clinic_hn_for(cur, "990072") == "990072", "HN รพ. ซ้ำ 2 คน → ไม่เดา")
ok(lmb.clinic_hn_for(cur, "00990074") == "00990074", "ผู้ป่วย inactive → ไม่แปลง")
ok(lmb.clinic_hn_for(cur, "00123999") == "00123999", "ไม่ตรงใคร → คืนเดิม")
ok(lmb.clinic_hn_for(cur, "") == "", "ว่าง → ว่าง")
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", (list(HNS),))
conn.commit()
print("ALL OK")
