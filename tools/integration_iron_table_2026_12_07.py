"""7 ธ.ค. 2569 — กฎเหล็กตามตาราง (PG จริง): generate() ดึง Hb ที่วัดจริง · สวิตช์ปิด = กฎเดิม · ข้อเสนอค้างเดิมไม่ถูกแตะ"""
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
HNS = ["90861", "90862", "90863", "90864", "90865"]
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
pid = {}
#        ferritin, tsat, hb
DATA = {"90861": (300, 25, 9.2),     # ตาราง: MAINT (Hb < 10) · กฎเดิม: ไม่เสนอ
        "90862": (300, 25, 11.0),    # ทั้งสองกฎ: ไม่เสนอ
        "90863": (600, 15, 8.5),     # ตาราง: ไม่เสนอ · กฎเดิม: เสนอ
        "90864": (150, 15, 9.0),     # ทั้งสองกฎ: FULL
        "90865": (300, 45, 9.0)}     # ตาราง (TSAT สูง 40): งด · กฎเดิม (50): ไม่เสนอ
for hn, (fer, ts, hb) in DATA.items():
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active) VALUES (%s,%s,TRUE) RETURNING id", (hn, f"ทดสอบ {hn}"))
    pid[hn] = cur.fetchone()[0]
    cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, ferritin, tsat, hemoglobin) VALUES (%s,%s,%s,%s,%s)", (pid[hn], today - timedelta(days=3), fer, ts, hb))
conn.commit()
P_OFF = {**la.DEFAULTS, **la.TEXT_DEFAULTS, "lab_ap_iron_regimen": "FULL", "lab_ap_iron_regimen2": "MAINT"}
P_ON = {**P_OFF, "lab_ap_iron_tiers": "on", "lab_ap_tsat_high": 40.0}


def mine(created):
    return {c["hn"]: (c["action"], c["proposed"]) for c in created if c["hn"] in HNS and c["domain"] == "iron"}


c1 = pgshim.connect()
got = mine(la.generate(c1, P_OFF))
check("สวิตช์ปิด = กฎเดิม: เสนอ 90863 (TSAT ต่ำ) และ 90864 เท่านั้น", got == {"90863": ("iron_iv", "FULL"), "90864": ("iron_iv", "FULL")}, got)
cur.execute("SELECT hn, status, proposed FROM hd_lab_proposals WHERE hn = ANY(%s) ORDER BY hn", (HNS,))
before = cur.fetchall(); conn.rollback()
got2 = mine(la.generate(pgshim.connect(), P_ON))
check("เปิดสวิตช์: ผู้ป่วยที่มีข้อเสนอค้างอยู่แล้วไม่ถูกแตะ/ไม่เสนอซ้ำ", "90863" not in got2 and "90864" not in got2, got2)
check("เปิดสวิตช์: 90861 (ferritin 300 · TSAT 25 · Hb 9.2) → MAINT โดยใช้ Hb จากผลแล็บ", got2.get("90861") == ("iron_iv", "MAINT"), got2)
check("เปิดสวิตช์: 90862 (Hb 11) ไม่เสนอ", "90862" not in got2, got2)
check("เปิดสวิตช์: 90865 (TSAT 45 > 40) → งดเหล็ก", got2.get("90865", ("",))[0] == "iron_hold", got2)
cur.execute("SELECT hn, status, proposed FROM hd_lab_proposals WHERE hn = ANY(%s) AND hn IN ('90863','90864') ORDER BY hn", (HNS,))
after = cur.fetchall(); conn.rollback()
check("ข้อเสนอค้างเดิมคงเดิมทุกตัวอักษร", after == [b for b in before if b[0] in ("90863", "90864")], after)
cur.execute("SELECT trigger_text, rationale FROM hd_lab_proposals WHERE hn = '90861'")
t, r = cur.fetchone(); conn.rollback()
check("การ์ดแสดง Hb ที่ใช้ตัดสิน + ข้อควรระวัง", "Hb 9.2" in t and "CRBSI" in r, (t, r))
# ชุดใหม่ทั้งหมดด้วยสวิตช์เปิด
cur.execute("DELETE FROM hd_lab_proposals WHERE hn = ANY(%s)", (HNS,)); conn.commit()
got3 = mine(la.generate(pgshim.connect(), P_ON))
check("เริ่มใหม่ด้วยสวิตช์เปิด: 90863 (ferritin 600) ไม่เสนอ · 90864 → FULL", "90863" not in got3 and got3.get("90864") == ("iron_iv", "FULL") and got3.get("90861") == ("iron_iv", "MAINT"), got3)
# Hb ที่พิมพ์ในรอบฟอก (ไม่ใช่ผลแล็บ) ไม่นับ: ลบ Hb ของ 90861 ออกจากแล็บ
cur.execute("DELETE FROM hd_lab_proposals WHERE hn = ANY(%s)", (HNS,))
cur.execute("UPDATE hd_lab_results SET hemoglobin = NULL WHERE patient_id = %s", (pid["90861"],)); conn.commit()
got4 = mine(la.generate(pgshim.connect(), P_ON))
check("ไม่มี Hb ที่วัดจริง → ไม่ถือว่า Hb < 10 (ไม่เสนอ)", "90861" not in got4, got4)
wipe()
print("ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
