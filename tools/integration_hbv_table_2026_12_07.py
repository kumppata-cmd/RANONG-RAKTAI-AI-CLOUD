"""7 ธ.ค. 2569 — anti-HBs ต่ำ ตามเอกสาร (PG จริง): generate() อ่าน anti-HBc · ทะเบียนวัคซีน · ประวัติ anti-HBs · สวิตช์ปิด = กฎเดิม"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
from hd_module import care_registers as cr  # noqa: E402
from hd_module import lab_autopilot as la  # noqa: E402

today = (datetime.now(timezone.utc) + timedelta(hours=7)).date()
HNS = ["90831", "90832", "90833", "90834", "90835", "90836", "90837"]
conn = pgshim.connect()
cur = conn.cursor()
cur.execute(la.CREATE_SQL)
for s in cr.SQL:
    cur.execute(s)
conn.commit()
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def wipe():
    cur.execute("DELETE FROM hd_lab_proposals WHERE hn = ANY(%s)", (HNS,))
    cur.execute("DELETE FROM hd_vaccinations WHERE hn = ANY(%s)", (HNS,))
    cur.execute("DELETE FROM hd_lab_results WHERE patient_id IN (SELECT id FROM hd_patient_mapping WHERE hn = ANY(%s))", (HNS,))
    cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", (HNS,))
    conn.commit()


wipe()
#        HBsAg,     anti-HBs ล่าสุด, anti-HBc,  เข็มในทะเบียน, anti-HBs เก่า (1 ปีก่อน)
DATA = {"90831": ("Negative", "3", "Negative", 0, None),      # primary series
        "90832": ("Negative", "3", "Positive", 0, None),      # HBV DNA
        "90833": ("Negative", "3", "Negative", 4, None),      # second series
        "90834": ("Negative", "3", "Negative", 8, None),      # non-responder
        "90835": ("Negative", "3", "Negative", 4, "85"),      # booster (เคยขึ้น)
        "90836": (None, "3", None, 0, None),                  # ไม่มี HBsAg
        "90837": ("Negative", "45", "Negative", 0, None)}     # มีภูมิ
pid = {}
for hn, (ag, hbs, hbc, doses, old) in DATA.items():
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active) VALUES (%s,%s,TRUE) RETURNING id", (hn, f"ทดสอบ {hn}"))
    pid[hn] = cur.fetchone()[0]
    cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, hepatitis_b, anti_hbs, anti_hbc) VALUES (%s,%s,%s,%s,%s)", (pid[hn], today - timedelta(days=2), ag, hbs, hbc))
    if old:
        cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, hepatitis_b, anti_hbs) VALUES (%s,%s,'Negative',%s)", (pid[hn], today - timedelta(days=365), old))
    for i in range(doses):
        cur.execute("INSERT INTO hd_vaccinations (patient_id, hn, vaccine, dose_no, given_date) VALUES (%s,%s,'hbv',%s,%s)", (pid[hn], hn, i + 1, today - timedelta(days=400 - i)))
conn.commit()
P_OFF = {**la.DEFAULTS, **la.TEXT_DEFAULTS, "lab_ap_hbv_regimen": "BOOST", "lab_ap_hbv_series_regimen": "SERIES"}
P_ON = {**P_OFF, "lab_ap_hbv_table": "on"}


def mine(created):
    return {c["hn"]: (c["action"], c["proposed"].split("\n")[0]) for c in created if c["hn"] in HNS and c["domain"] == "hbv"}


got = mine(la.generate(pgshim.connect(), P_OFF))
check("สวิตช์ปิด = กฎเดิม: HBsAg ลบ + anti-HBs ต่ำ = booster ทุกราย (รวม anti-HBc บวก และ non-responder) · ไม่มี HBsAg = เงียบ",
      got == {h: ("hbv_booster", "BOOST") for h in ("90831", "90832", "90833", "90834", "90835")}, got)
cur.execute("DELETE FROM hd_lab_proposals WHERE hn = ANY(%s)", (HNS,)); conn.commit()
got = mine(la.generate(pgshim.connect(), P_ON))
check("ไม่มีประวัติวัคซีน → primary series", got.get("90831") == ("hbv_vaccine", "SERIES"), got.get("90831"))
check("anti-HBc บวก → ตรวจ HBV DNA (ไม่เสนอวัคซีน)", got.get("90832", ("", ""))[0] == "hbv_review" and "HBV DNA" in got["90832"][1], got.get("90832"))
check("ฉีดครบ 4 เข็มแล้วไม่ขึ้น → second series", got.get("90833") == ("hbv_vaccine", "SERIES"), got.get("90833"))
check("ครบ 8 เข็ม → non-responder (ไม่สั่งวัคซีน)", got.get("90834", ("", ""))[0] == "hbv_review" and "non-responder" in got["90834"][1], got.get("90834"))
check("เคยมี anti-HBs 85 แล้วลดลง → booster 1 เข็ม", got.get("90835") == ("hbv_booster", "BOOST"), got.get("90835"))
check("ไม่มีผล HBsAg → ให้ตรวจ HBsAg + anti-HBc", got.get("90836", ("", ""))[0] == "hbv_review" and "ตรวจ HBsAg" in got["90836"][1], got.get("90836"))
check("anti-HBs 45 → ไม่มีการ์ด", "90837" not in got, got)
cur.execute("SELECT proposed FROM hd_lab_proposals WHERE hn = '90833'")
t = cur.fetchone()[0]; conn.rollback()
check("การ์ด second series ระบุจำนวนเข็มจากทะเบียน + ตรวจซ้ำ 1–2 เดือน", "Second series" in t and "4 เข็ม" in t and "1–2 เดือนหลังเข็มสุดท้าย" in t, t)
# รายการที่ซ่อนในทะเบียนไม่ถูกนับ
cur.execute("DELETE FROM hd_lab_proposals WHERE hn = ANY(%s)", (HNS,))
cur.execute("UPDATE hd_vaccinations SET hidden = TRUE WHERE hn = '90833'"); conn.commit()
got = mine(la.generate(pgshim.connect(), P_ON))
cur.execute("SELECT proposed FROM hd_lab_proposals WHERE hn = '90833'")
t = cur.fetchone()[0]; conn.rollback()
check("เข็มที่ถูก 'เอาออก' จากทะเบียนไม่ถูกนับ → กลับเป็น primary series", "Primary series" in t, t)
wipe()
print("ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
