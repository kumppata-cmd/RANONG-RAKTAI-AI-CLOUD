"""5 ธ.ค. 2569 — ESA ระบบเดียวทั้งระบบ — PG จริง + Flask จริง · ข้อมูลสมมติ (ไม่มีข้อมูลผู้ป่วยจริง)
ตรวจ: งานคัดลอกทะเบียนไม่เขียนทับ ESA ของ HD · กล่องแก้ไข (ฟอร์ม ESA) · API ทุกหน้าที่แสดง ESA · นำเข้า Excel · สิทธิ์เดิม"""
import io
import os
import sys
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
import openpyxl  # noqa: E402
from flask import Flask  # noqa: E402

import hd_module  # noqa: E402
from hd_module import blueprint as bp  # noqa: E402
from hd_module import esa_autopilot, registry_import as ri  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

hd_module.HD_MODULE_ENABLED = True
A, B, C, D, E = "90971", "90972", "90973", "90974", "90975"
HNS = [A, B, C, D, E]
conn = pgshim.connect()
cur = conn.cursor()


def wipe():
    for t in ("hd_lab_results", "hd_prescriptions"):
        try:
            cur.execute(f"DELETE FROM {t} WHERE patient_id IN (SELECT id FROM hd_patient_mapping WHERE hn = ANY(%s))", (HNS,))
            conn.commit()
        except Exception:  # noqa: BLE001
            conn.rollback()
    cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", (HNS,))
    conn.commit()


wipe()
seed = "INSERT INTO hd_patient_mapping (hn, patient_name, is_active, schedule_days, vascular_access, esa_drug, esa_dose, esa_per_week) VALUES (%s,%s,TRUE,%s,%s,%s,%s,%s)"
cur.execute(seed, (A, "ทดสอบ ก", "จ,พ,ศ", "AVF", "E4", "", None))                       # ค่าเก่าเป็นรหัส
cur.execute(seed, (B, "ทดสอบ ข", "อ,พฤ,ส", "AVF", "Hemax", "4000 IU x2/สัปดาห์", 2))   # แพทย์ตั้งไว้ใน HD
cur.execute(seed, (C, "ทดสอบ ค", "จ,พ,ศ", "AVG", "", "", None))                        # ยังว่าง
cur.execute(seed, (E, "ทดสอบ จ", "จ,พ,ศ", "AVF", "Epiao", "hold", 2))
conn.commit()
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def st(hn):
    conn.rollback()
    cur.execute("SELECT esa_drug, esa_dose, esa_per_week, schedule_days, vascular_access, dry_weight, is_active FROM hd_patient_mapping WHERE hn = %s", (hn,))
    r = cur.fetchone()
    return None if not r else (r[0], r[1], float(r[2]) if r[2] is not None else None, r[3], r[4], float(r[5]) if r[5] is not None else None, r[6])


# ── 1) งานคัดลอกทะเบียน LINE ตอนระบบเริ่มใหม่ ──
def P(clinic, name, code):
    return NS(clinic_hn=clinic, hospital_hn="", patient_name=name, vascular_access="", dry_weight=None, dialysis_schedule="", esa_code=code)


reg = NS(_patients=[P(A, "ทดสอบ ก", "H4"), P(B, "ทดสอบ ข", "E4"), P(C, "ทดสอบ ค", "HM"), P(D, "ทดสอบ ง", "E4"), P(E, "ทดสอบ จ", "H4")])
for rnd in (1, 2):
    hd_module.sync_patients_to_hd_db(reg)
    tag = f"[เริ่มระบบรอบ {rnd}] "
    check(tag + "HD มีค่าแล้ว (รหัสเก่า E4) → ทะเบียน LINE (H4) ไม่เขียนทับ", st(A)[:2] == ("E4", ""), st(A))
    check(tag + "ค่าที่แพทย์ตั้งใน HD (Hemax 4000×2) อยู่ครบ", st(B)[:3] == ("Hemax", "4000 IU x2/สัปดาห์", 2.0), st(B))
    check(tag + "ช่องว่าง → เติมจากทะเบียนเป็นชื่อยา (HM → Hema-plus)", st(C)[0] == "Hema-plus", st(C))
    check(tag + "คนไข้ใหม่ → สร้างพร้อมชื่อยา (E4 → Epiao)", (st(D) or ("",))[0] == "Epiao", st(D))
    check(tag + "คนที่พักยา (hold) ไม่ถูกแก้", st(E)[:3] == ("Epiao", "hold", 2.0), st(E))

app = Flask(__name__, template_folder=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hd_module", "templates"))
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
app.register_blueprint(bp.hd_web, url_prefix="/hd")
c = app.test_client()
with app.app_context():
    DOC = {"Authorization": "Bearer " + create_token(1, "doc1", "physician")}
    NUR = {"Authorization": "Bearer " + create_token(2, "nurse1", "nurse")}


def edit(hn, body, hdr=None):
    r = c.post(f"/hd/api/v1/patients/{hn}/edit", json=body, headers=hdr or DOC)
    return r.status_code, (r.get_json() or {})


# ── 2) รายชื่อ (ทะเบียนคนไข้) ──
d = c.get("/hd/api/v1/patients/with-lab-summary", headers=NUR).get_json() or {}
rows = {p["hn"]: p for p in d.get("patients", []) if p["hn"] in HNS}
check("รายชื่อ: API ปกติ ครบ 5 คน", "error" not in d and len(rows) == 5, d.get("error"))
check("รายชื่อ: รหัสเก่า E4 แสดงเป็นชื่อยา", rows[A]["esa"]["text"] == "Epiao" and rows[A]["esa_drug"] == "E4", rows[A].get("esa"))
check("รายชื่อ: รูปแบบเดียว 'Hemax · 8000 unit/สัปดาห์ · ครั้งละ 4000 × 2 ครั้ง'",
      rows[B]["esa"]["text"] == "Hemax · 8000 unit/สัปดาห์ · ครั้งละ 4000 × 2 ครั้ง" and rows[B]["esa_per_week"] == 2.0, rows[B].get("esa"))
check("รายชื่อ: พักยา", rows[E]["esa"]["text"] == "Epiao · พักยา (hold)" and rows[E]["esa"]["hold"] is True, rows[E].get("esa"))
check("รายชื่อ: ค่าเดิมของหน้า Lab ยังอยู่ (hospital_hn, hb, hct)", all(k in rows[A] for k in ("hospital_hn", "dry_weight", "hb", "hct", "ktv_date")))

# ── 3) กล่องแก้ไข ──
code, j = edit(A, {"esa": {"mode": "regimen", "drug": "Epiao", "per_injection": "4000", "per_week": 2}})
check("แก้ไข: ฟอร์ม 4000 × 2 → เก็บ 'Epiao' / '4000 IU x2/สัปดาห์' / 2", code == 200 and st(A)[:3] == ("Epiao", "4000 IU x2/สัปดาห์", 2.0), (code, j, st(A)))
check("แก้ไข: ช่องอื่นไม่ถูกแตะ (ตารางฟอก/เส้นฟอก)", st(A)[3:5] == ("จ,พ,ศ", "AVF"), st(A))
check("ESA Autopilot อ่านค่าที่เก็บได้ = ครั้งละ 4000", esa_autopilot.parse_dose(st(A)[1])[0] == 4000.0, esa_autopilot.parse_dose(st(A)[1]))
code, j = edit(A, {"dry_weight": 50})
check("แก้ไข: ส่งเฉพาะ DW → ESA อยู่ครบ", code == 200 and st(A)[:3] == ("Epiao", "4000 IU x2/สัปดาห์", 2.0) and st(A)[5] == 50.0, (code, st(A)))
code, j = edit(A, {"esa": {"mode": "hold", "drug": "Epiao"}})
check("แก้ไข: พักยา → 'hold' · ความถี่เดิมคงไว้", code == 200 and st(A)[:3] == ("Epiao", "hold", 2.0), (code, j, st(A)))
code, j = edit(A, {"esa": {"mode": "regimen", "drug": "Eposis", "per_injection": 10000, "interval_weeks": 2}})
check("แก้ไข: ทุก 2 สัปดาห์ → '10000 IU ทุก 2 สัปดาห์' / 0.5", code == 200 and st(A)[:3] == ("Eposis", "10000 IU ทุก 2 สัปดาห์", 0.5), (code, j, st(A)))
code, j = edit(A, {"esa": {"mode": "custom", "drug": "Hemax 4000+10000", "custom_text": "4000 จ. / 10000 ศ."}})
check("แก้ไข: กำหนดเอง → เก็บตามที่พิมพ์", code == 200 and st(A)[:2] == ("Hemax 4000+10000", "4000 จ. / 10000 ศ."), (code, j, st(A)))
before = st(A)
for bad in ({"mode": "regimen", "drug": "Epiao", "per_injection": "abc", "per_week": 2}, {"mode": "regimen", "drug": "Epiao", "per_injection": 4000},
            {"mode": "regimen", "drug": "", "per_injection": 4000, "per_week": 2}, {"mode": "zzz"}, {"mode": "custom", "drug": "Epiao", "custom_text": ""}):
    code, j = edit(A, {"esa": bad, "dry_weight": 77})
    check(f"แก้ไข: ฟอร์มไม่ครบ ({bad.get('mode')}) → 400 ไม่เขียนอะไรเลย (รวม DW)", code == 400 and j.get("error") and st(A) == before, (code, j, st(A)))
code, j = edit(A, {"esa": {"mode": "none"}})
check("แก้ไข: ไม่ได้รับ ESA → ล้าง 3 ช่อง", code == 200 and st(A)[:3] == ("", "", None), (code, j, st(A)))
code, j = edit(A, {"esa_drug": "Epiao", "esa_dose": "4000 IU"})
check("แก้ไข: ทางเดิม (esa_drug/esa_dose) ยังใช้ได้เหมือนเดิม", code == 200 and st(A)[:2] == ("Epiao", "4000 IU"), (code, j, st(A)))
code, j = edit(B, {"esa": {"mode": "none"}}, NUR)
check("สิทธิ์เดิม: พยาบาลแก้ไม่ได้ (403) ค่าไม่เปลี่ยน", code == 403 and st(B)[:3] == ("Hemax", "4000 IU x2/สัปดาห์", 2.0), (code, st(B)))
code, j = edit("NOPE-0", {"esa": {"mode": "none"}})
check("แก้ไข: HN ไม่มี → 404", code == 404, (code, j))

# ── 4) หน้าคนไข้ / หน้ารอบฟอก (ประวัติ ESA) / Anemia Center ──
r = c.get(f"/hd/api/v1/patients/{B}", headers=NUR)
dj = r.get_json() or {}
check("หน้าคนไข้: ข้อความ ESA รูปแบบเดียว + ช่องเดิมอยู่ครบ", r.status_code == 200 and (dj.get("esa") or {}).get("text") == "Hemax · 8000 unit/สัปดาห์ · ครั้งละ 4000 × 2 ครั้ง"
      and dj.get("esa_drug") == "Hemax" and dj.get("esa_dose") == "4000 IU x2/สัปดาห์" and dj.get("esa_per_week") == 2.0, dj)
r = c.get(f"/hd/api/v1/patients/{B}/esa-history", headers=NUR)
hj = r.get_json() or {}
pe = (hj.get("prescribed") or {}).get("esa") or {}
check("หน้ารอบฟอก: prescribed เดิมอยู่ครบ + ชื่อยา/ขนาดต่อครั้ง", r.status_code == 200 and hj["prescribed"]["esa_drug"] == "Hemax"
      and hj["prescribed"]["esa_dose"] == "4000 IU x2/สัปดาห์" and pe.get("brand_select") == "Hemax" and pe.get("per_injection") == 4000.0
      and "records" in hj and "latest_lab" in hj, hj)
pe = ((c.get(f"/hd/api/v1/patients/{E}/esa-history", headers=NUR).get_json() or {}).get("prescribed") or {}).get("esa") or {}
check("หน้ารอบฟอก: คนที่พักยา → hold = จริง ไม่มีขนาดให้เติมอัตโนมัติ", pe.get("hold") is True and pe.get("per_injection") is None, pe)
pe = ((c.get(f"/hd/api/v1/patients/{C}/esa-history", headers=NUR).get_json() or {}).get("prescribed") or {}).get("esa") or {}
check("หน้ารอบฟอก: มีแต่ชื่อยา (Hema-plus) ยังไม่มีขนาด → เลือกยาได้ ไม่เดาขนาด", pe.get("brand_select") == "Hema-plus" and pe.get("per_injection") is None, pe)
r = c.get("/hd/api/v1/patients/NOPE-0/esa-history", headers=NUR)
check("หน้ารอบฟอก: HN ไม่มี → ไม่พัง", r.status_code == 200 and (r.get_json() or {}).get("prescribed", {}).get("esa") is None, r.get_json())
r = c.get("/hd/api/v1/anemia", headers=NUR)
aj = r.get_json() or {}
mine = [i for i in aj.get("items", []) if i.get("hn") in HNS]
check("Anemia Center: API ปกติ + มีข้อความ ESA ทุกรายการ", r.status_code == 200 and all("esa_text" in i for i in aj.get("items", [])), list(aj)[:5])
bi = next((i for i in mine if i["hn"] == B), None)
check("Anemia Center: ยอด ESA/สัปดาห์ ของ 4000×2 = 8000 (การคำนวณเดิม)", bi is not None and bi.get("esa_weekly_iu") == 8000
      and bi.get("esa_text") == "Hemax · 8000 unit/สัปดาห์ · ครั้งละ 4000 × 2 ครั้ง", bi)
ei = next((i for i in mine if i["hn"] == E), None)
check("Anemia Center: คนที่พักยา ไม่นับขนาดยา", ei is not None and not ei.get("esa_weekly_iu"), ei)
for url in ("/hd/patients", "/hd/anemia", f"/hd/patient/{B}"):
    r = c.get(url)
    check(f"หน้าเว็บ {url.replace(B, '<HN>')} เปิดได้", r.status_code in (200, 302), r.status_code)

# ── 5) นำเข้า Excel รายชื่อ (ปุ่มเดิม) — รหัส H4/HM ถูกตัว ──
HDR = ["ลำดับ", "ชื่อ-สกุล", None, "HN รพ", " HN clinic", "ID", "ยาฉีด", "Hematocrit", "จำนวนการฉีด",
       "วันฟอก", "รอบการฟอก", "จำนวน HD/wk", "Vascular Access", "BFR/min"]
wb = openpyxl.Workbook()
ws = wb.active
ws.title = "ธค69"
ws.append([None] * 12)
ws.append([None, "รายชื่อผู้ป่วยประจำปี 2569"])
ws.append(HDR)
ws.append([1, "นาย", "ทดสอบ ก", "", A, None, "H4", 30, "8000ū 2time/wk", "จ/พ/ศ", "รอบเช้า", 3, "AVF", 300])
ws.append([2, "นาง", "ทดสอบ ข", "", B, None, "HM", 31, "4000ū 1time/wk", "อ/พฤ/ส", "รอบเช้า", 3, "AVF", 300])
ws.append([3, "นาย", "ทดสอบ ค", "", C, None, "E4", 29, "Hold", "จ/พ/ศ", "รอบเช้า", 3, "AVG", 300])
ws.append([4, "นาย", "ทดสอบ ง", "", D, None, "H4+H10", 28, "7000u 3time/wk", "จ/พ/ศ", "รอบเช้า", 3, "AVF", 300])
ws.append([5, "นาย", "ทดสอบ จ", "", E, None, "Esprogen", 33, None, "จ/พ/ศ", "รอบเช้า", 3, "AVF", 300])
buf = io.BytesIO()
wb.save(buf)
rows_x, _ = ri.parse_roster(buf.getvalue())
got = {r["hn_clinic"]: (r["esa_drug"], r["esa_dose"], r["esa_per_week"]) for r in rows_x}
check("Excel: อ่านครบ 5 แถว", len(rows_x) == 5, len(rows_x))
c2 = pgshim.connect()
s_prev = ri.apply_roster(c2, rows_x, confirm=False)
check("Excel: ดูตัวอย่างก่อน ไม่เขียน", s_prev.get("written") == 0 and st(B)[:3] == ("Hemax", "4000 IU x2/สัปดาห์", 2.0), s_prev.get("written"))
s_do = ri.apply_roster(c2, rows_x, confirm=True)
c2.close()
check("Excel: H4 → Hemax 4000×2", st(A)[:3] == ("Hemax", "4000 IU x2/สัปดาห์", 2.0), st(A))
check("Excel: HM → Hema-plus 4000×1", st(B)[:3] == ("Hema-plus", "4000 IU x1/สัปดาห์", 1.0), st(B))
check("Excel: Hold → 'hold' (ชื่อยาเป็น Epiao)", st(C)[:2] == ("Epiao", "hold"), st(C))
check("Excel: H4+H10 + ขนาดที่หารไม่ลงตัว → เก็บตามที่เขียน ไม่เดา", st(D)[:2] == ("Hemax 4000+10000", "7000u 3time/wk"), st(D))
check("Excel: ยาที่ไม่รู้จัก → เก็บชื่อตามที่เขียน · ขนาดเดิม (hold) ไม่ถูกลบ", st(E)[:2] == ("Esprogen", "hold"), st(E))
hd_module.sync_patients_to_hd_db(reg)
check("หลังนำเข้า แล้วระบบเริ่มใหม่ → ค่าจาก Excel อยู่ครบ (ทะเบียน LINE ไม่ทับ)", st(A)[0] == "Hemax" and st(B)[0] == "Hema-plus" and st(D)[0] == "Hemax 4000+10000", (st(A), st(B), st(D)))
d = c.get("/hd/api/v1/patients/with-lab-summary", headers=NUR).get_json() or {}
rows = {p["hn"]: p for p in d.get("patients", []) if p["hn"] in HNS}
check("รายชื่อหลังนำเข้า: ยาผสม/ยาไม่รู้จัก ติดป้าย (กำหนดเอง)", rows[D]["esa"]["text"] == "Hemax 4000+10000 · 7000u 3time/wk (กำหนดเอง)"
      and rows[E]["esa"]["text"] == "Esprogen · พักยา (hold)", (rows[D]["esa"]["text"], rows[E]["esa"]["text"]))

wipe()
conn.close()
print("\nผลรวม:", "ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
