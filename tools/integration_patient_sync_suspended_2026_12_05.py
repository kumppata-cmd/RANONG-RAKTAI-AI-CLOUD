"""5 ธ.ค. 2569 — งานคัดลอกทะเบียนตอนระบบเริ่มใหม่ ต้องไม่ทำให้ผู้ป่วยที่ระงับกลับมา — PG จริง
ก่อนแก้: ทุกครั้งที่ deploy ผู้ป่วยที่ระงับถูกเปิดใช้งาน · สร้างรายการ "(ไม่มีชื่อ)" จาก HN รพ. · เขียนชื่อทับ"""
import os
import sys
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
import hd_module  # noqa: E402
from hd_module import patient_outcomes as po  # noqa: E402

hd_module.HD_MODULE_ENABLED = True
conn = pgshim.connect()
cur = conn.cursor()
cur.execute(po.SQL if hasattr(po, "SQL") else po.CREATE_SQL)
conn.commit()
HNS = ["90941", "90942", "90943", "90944", "90945", "90946", "00990947", "00990948", "90949", "90950"]


def wipe():
    cur.execute("DELETE FROM hd_patient_outcomes WHERE hn = ANY(%s)", (HNS,))
    cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", (HNS,))
    conn.commit()


wipe()
ins = "INSERT INTO hd_patient_mapping (hn, patient_name, hospital_hn, is_active, schedule_days) VALUES (%s,%s,%s,%s,%s) RETURNING id"
cur.execute(ins, ("90941", "ผู้เสียชีวิต", "", False, "จ/พ/ศ")); dead = cur.fetchone()[0]          # ระงับถูกต้อง (มีบันทึกเหตุผล)
cur.execute(ins, ("90942", "ชื่อใน HD", "", True, "")); keep = cur.fetchone()[0]                    # ชื่อ HD ต้องไม่ถูกทับ
cur.execute(ins, ("90943", "ถูกเปิดกลับผิด", "", True, "")); wrong = cur.fetchone()[0]              # งานเดิมเปิดกลับ แต่ยังมีบันทึกเหตุผล
cur.execute(ins, ("90944", "กู้คืนด้วยปุ่ม", "", True, "")); restored = cur.fetchone()[0]           # กู้คืนถูกต้อง (reverted)
cur.execute(ins, ("90945", "", "", True, "")); noname = cur.fetchone()[0]                           # ชื่อว่างใน HD → เติมจากทะเบียนได้
cur.execute(ins, ("90946", "มี HN รพ.", "00990948", True, "")); cur.fetchone()
for pid, hn, rev in ((dead, "90941", False), (wrong, "90943", False), (restored, "90944", True)):
    cur.execute("INSERT INTO hd_patient_outcomes (patient_id, hn, outcome, event_date, reverted) VALUES (%s,%s,'death',CURRENT_DATE,%s)", (pid, hn, rev))
conn.commit()


def P(clinic, hosp, name, sched=""):
    return NS(clinic_hn=clinic, hospital_hn=hosp, patient_name=name, vascular_access="", dry_weight=None, dialysis_schedule=sched, esa_code="")


reg = NS(_patients=[
    P("90941", "", "ผู้เสียชีวิต", "อ/พฤ/ส"),      # ระงับแล้ว → ห้ามเปิด
    P("90942", "", "ชื่อจากทะเบียน LINE"),          # ห้ามทับชื่อ HD
    P("90943", "", "ถูกเปิดกลับผิด"),
    P("90944", "", "กู้คืนด้วยปุ่ม"),
    P("90945", "", "เติมชื่อให้"),
    P("", "00990947", ""),                           # มีแต่ HN รพ. ไม่มีชื่อ → ห้ามสร้าง
    P("", "00990948", "ซ้ำ HN รพ. ของ 90946"),       # HN รพ. ของคนเดิม → ห้ามสร้าง
    P("90949", "", "ผู้ป่วยใหม่จริง", "จ/พ/ศ"),      # ใหม่ มีชื่อ + HN คลินิก → สร้าง
    P("90950", "", ""),                              # ใหม่ ไม่มีชื่อ → ห้ามสร้าง
])
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def state():
    cur.execute("SELECT hn, patient_name, is_active, schedule_days FROM hd_patient_mapping WHERE hn = ANY(%s)", (HNS,))
    return {r[0]: r[1:] for r in cur.fetchall()}


for rnd in (1, 2):                      # รัน 2 รอบ = deploy 2 ครั้ง ผลต้องเหมือนกัน
    hd_module.sync_patients_to_hd_db(reg)
    conn.rollback()
    s = state()
    tag = f"[รอบ {rnd}] "
    check(tag + "ผู้ป่วยที่ระงับ ยังระงับอยู่", s["90941"][1] is False, s.get("90941"))
    check(tag + "ช่องเสริมของคนเดิมยังอัปเดตได้ (วันนัด)", s["90941"][2] == "อ/พฤ/ส", s.get("90941"))
    check(tag + "ชื่อใน HD ไม่ถูกทับ", s["90942"][0] == "ชื่อใน HD", s.get("90942"))
    check(tag + "คนที่ถูกเปิดกลับผิด (ยังมีบันทึกเหตุผล) → ระงับตามเดิม", s["90943"][1] is False, s.get("90943"))
    check(tag + "คนที่กู้คืนด้วยปุ่ม → ยังใช้งาน", s["90944"][1] is True, s.get("90944"))
    check(tag + "ชื่อว่างใน HD → เติมจากทะเบียน", s["90945"][0] == "เติมชื่อให้", s.get("90945"))
    check(tag + "ไม่สร้างรายการที่มีแต่ HN รพ. / ไม่มีชื่อ", "00990947" not in s and "90950" not in s, list(s))
    check(tag + "ไม่สร้างซ้ำจาก HN รพ. ของคนที่มีอยู่", "00990948" not in s, list(s))
    check(tag + "ผู้ป่วยใหม่ที่มีชื่อ + HN คลินิก → สร้าง ใช้งาน", s.get("90949") and s["90949"][1] is True and s["90949"][0] == "ผู้ป่วยใหม่จริง", s.get("90949"))
cur.execute("SELECT COUNT(*) FROM hd_patient_outcomes WHERE hn = ANY(%s) AND reverted = FALSE", (HNS,))
check("บันทึกเหตุผลการระงับไม่ถูกแตะ", cur.fetchone()[0] == 2)
wipe()
print("ALL OK" if ok else "FAILED")
sys.exit(0 if ok else 1)
