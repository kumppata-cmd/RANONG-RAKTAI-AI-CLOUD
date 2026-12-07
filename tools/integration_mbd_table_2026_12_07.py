"""7 ธ.ค. 2569 — CKD-MBD ตามตาราง (PG จริง): generate() สร้างการ์ด MBD ใบเดียวต่อผู้ป่วย · สวิตช์ปิด = กฎเดิม · ข้อเสนอค้างไม่ถูกแตะ"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
from hd_module import lab_autopilot as la  # noqa: E402

today = (datetime.now(timezone.utc) + timedelta(hours=7)).date()
HNS = ["90851", "90852", "90853", "90854"]
conn = pgshim.connect()
cur = conn.cursor()
cur.execute(la.CREATE_SQL)
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def wipe():
    cur.execute("DELETE FROM hd_lab_proposals WHERE hn = ANY(%s)", (HNS,))
    cur.execute("DELETE FROM hd_lab_results WHERE patient_id IN (SELECT id FROM hd_patient_mapping WHERE hn = ANY(%s))", (HNS,))
    cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", (HNS,))
    conn.commit()


wipe()
#        P,   Ca,   albumin, PTH
DATA = {"90851": (6.5, 10.6, 4.0, 900),    # กฎเดิม: การ์ดแรก = เพิ่ม binder (CaCO3) · ตาราง: non-calcium + ลด Ca binder
        "90852": (6.5, 9.0, 4.0, 300),     # ทั้งสอง: binder ชนิดแคลเซียม
        "90853": (5.0, 9.8, 4.0, 300),     # กฎเดิม: ไม่มี · ตาราง: ทบทวน Ca (9.5–10.2)
        "90854": (5.0, 9.0, 4.0, 300)}     # ปกติ
pid = {}
for hn, (ph, ca, alb, pth) in DATA.items():
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active) VALUES (%s,%s,TRUE) RETURNING id", (hn, f"ทดสอบ {hn}"))
    pid[hn] = cur.fetchone()[0]
    cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, phosphate, calcium, albumin, ipth) VALUES (%s,%s,%s,%s,%s,%s)",
                (pid[hn], today - timedelta(days=3), ph, ca, alb, pth))
conn.commit()
P_OFF = {**la.DEFAULTS, **la.TEXT_DEFAULTS, "lab_ap_pth_high": 600.0, "lab_ap_pth_low": 150.0, "lab_ap_binder_regimen": "CABIN",
         "lab_ap_binder_nonca_regimen": "NONCA", "lab_ap_binder_advice": "ADV"}
P_ON = {**P_OFF, "lab_ap_mbd_table": "on"}


def mine(created):
    out = {}
    for c in created:
        if c["hn"] in HNS and c["domain"] == "mbd":
            out.setdefault(c["hn"], []).append((c["action"], c["proposed"]))
    return out


got = mine(la.generate(pgshim.connect(), P_OFF))
check("สวิตช์ปิด = กฎเดิม: P สูง + Ca สูง ได้การ์ดเดียวคือ 'เพิ่ม binder' ด้วยข้อความ binder ชนิดแคลเซียม (ปัญหาเดิม)",
      got.get("90851") == [("binder_up", "CABIN")] and got.get("90852") == [("binder_up", "CABIN")] and "90853" not in got and "90854" not in got, got)
cur.execute("SELECT hn, action, proposed, status FROM hd_lab_proposals WHERE hn = ANY(%s) ORDER BY id", (HNS,))
before = cur.fetchall(); conn.rollback()
got2 = mine(la.generate(pgshim.connect(), P_ON))
check("เปิดสวิตช์: ผู้ป่วยที่มีการ์ดค้างไม่ถูกแตะ/ไม่เสนอซ้ำ", "90851" not in got2 and "90852" not in got2, got2)
check("เปิดสวิตช์: Ca 9.8 (P ปกติ) → ทบทวน Ca ใบเดียว", [a for a, _ in got2.get("90853", [])] == ["ca_review"], got2)
cur.execute("SELECT hn, action, proposed, status FROM hd_lab_proposals WHERE hn IN ('90851','90852') ORDER BY id")
check("การ์ดค้างเดิมคงเดิมทุกตัวอักษร", cur.fetchall() == [b for b in before if b[0] in ("90851", "90852")])
conn.rollback()
cur.execute("DELETE FROM hd_lab_proposals WHERE hn = ANY(%s)", (HNS,)); conn.commit()
got3 = mine(la.generate(pgshim.connect(), P_ON))
a51 = got3.get("90851", [])
check("เริ่มใหม่ด้วยสวิตช์เปิด: P สูง + Ca สูง + PTH สูง → ใบเดียว · non-calcium · ลด/หยุด Ca binder · hold active vit D · ไม่มี CABIN",
      len(a51) == 1 and a51[0][0] == "binder_up" and a51[0][1].startswith("NONCA\n") and "ลด/หยุด calcium-based binder" in a51[0][1]
      and "hold active vitamin D" in a51[0][1] and "CABIN" not in a51[0][1] and a51[0][1].endswith("ADV"), a51)
check("P สูง + Ca ปกติ → binder ชนิดแคลเซียม + คำแนะนำต่อท้าย", got3.get("90852") == [("binder_up", "CABIN\nADV")], got3.get("90852"))
check("ปกติ → ไม่มีการ์ด · ทุกคนไม่เกิน 1 ใบ", "90854" not in got3 and all(len(v) == 1 for v in got3.values()), got3)
cur.execute("SELECT rationale FROM hd_lab_proposals WHERE hn = '90851'")
r = cur.fetchone()[0]; conn.rollback()
check("การ์ดมีคำเตือน vascular calcification / ตรวจรายการยา", "vascular calcification" in r, r)
wipe()
print("ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
