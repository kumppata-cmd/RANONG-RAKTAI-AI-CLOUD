"""7 ธ.ค. 2569 — PTH แยกระดับ + แนวโน้ม (PG จริง): generate() อ่าน PTH ครั้งก่อนจากผลแล็บ · สวิตช์ปิด = ข้อความเดียว"""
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
HNS = ["90821", "90822", "90823"]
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
#        PTH ล่าสุด, PTH ครั้งก่อน (90 วันก่อน)
DATA = {"90821": (850, 620), "90822": (1400, None), "90823": (400, 380)}
pid = {}
for hn, (now_v, old_v) in DATA.items():
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active) VALUES (%s,%s,TRUE) RETURNING id", (hn, f"ทดสอบ {hn}"))
    pid[hn] = cur.fetchone()[0]
    cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, ipth, calcium, phosphate, albumin) VALUES (%s,%s,%s,9.0,5.0,4.0)", (pid[hn], today - timedelta(days=2), now_v))
    if old_v:
        cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, ipth) VALUES (%s,%s,%s)", (pid[hn], today - timedelta(days=90), old_v))
conn.commit()
P_OFF = {**la.DEFAULTS, **la.TEXT_DEFAULTS, "lab_ap_pth_high": 600.0, "lab_ap_pth_low": 150.0, "lab_ap_mbd_table": "on", "lab_ap_vitd_table": "on",
         "lab_ap_pth_regimen": "BASE", "lab_ap_pth_regimen_mid": "MID", "lab_ap_pth_regimen_high": "HIGH"}
P_ON = {**P_OFF, "lab_ap_pth_tiers": "on"}


def mine(created):
    return {c["hn"]: (c["action"], c["proposed"].split("\n")[0], c["rationale"]) for c in created if c["hn"] in HNS and c["domain"] == "mbd"}


got = mine(la.generate(pgshim.connect(), P_OFF))
check("สวิตช์ปิด: ข้อความเดียวทุกระดับ · ไม่มีแนวโน้ม", got.get("90821", ("", ""))[1] == "BASE" and got.get("90822", ("", ""))[1] == "BASE"
      and "แนวโน้ม PTH" not in got["90821"][2] and "90823" not in got, {k: v[:2] for k, v in got.items()})
cur.execute("DELETE FROM hd_lab_proposals WHERE hn = ANY(%s)", (HNS,)); conn.commit()
got = mine(la.generate(pgshim.connect(), P_ON))
check("เปิด: PTH 850 → ข้อความระดับ 600–1,000", got.get("90821", ("", ""))[:2] == ("pth_treat", "MID"), got.get("90821", ("",))[:2])
check("เปิด: PTH 1,400 → ข้อความระดับ > 1,000", got.get("90822", ("", ""))[:2] == ("pth_treat", "HIGH"), got.get("90822", ("",))[:2])
check("เปิด: การ์ดแสดงแนวโน้มจากผลครั้งก่อนจริง (620 → 850 เพิ่มขึ้น 37%)", "ครั้งก่อน 620" in got["90821"][2] and "ครั้งนี้ 850" in got["90821"][2] and "เพิ่มขึ้น 37%" in got["90821"][2], got["90821"][2])
check("ไม่มีผลครั้งก่อน → ไม่มีบรรทัดแนวโน้ม (การ์ดยังถูกสร้าง)", "แนวโน้ม PTH" not in got["90822"][2])
check("PTH 400 (≤ เกณฑ์ 600) → ไม่มีการ์ด", "90823" not in got, got.get("90823"))
wipe()
print("ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
