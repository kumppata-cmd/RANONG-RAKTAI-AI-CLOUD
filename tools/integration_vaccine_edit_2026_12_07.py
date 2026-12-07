"""7 ธ.ค. 2569 — แก้ไขรายการวัคซีนที่ลงผิด (PG จริง + Flask API จริง)
แก้ = ซ่อนรายการเดิม + เพิ่มรายการที่แก้แล้ว (ไม่ลบ ไม่เขียนทับ) · แพทย์/แอดมินเท่านั้น · สวิตช์ปิด = 404"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ["JWT_SECRET"] = "integration-secret-0123456789abcdef"
from flask import Flask  # noqa: E402

from hd_module import blueprint as bp  # noqa: E402
from hd_module import care_registers as cr  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

A, B = "90871", "90872"
conn = pgshim.connect()
cur = conn.cursor()
for s in cr.SQL:
    cur.execute(s)
cur.execute("DELETE FROM hd_vaccinations WHERE hn = ANY(%s)", ([A, B],))
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", ([A, B],))
for hn in (A, B):
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active) VALUES (%s,%s,TRUE)", (hn, f"ทดสอบ {hn}"))
conn.commit()
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def setting(k, v):
    cur.execute("INSERT INTO hd_settings (key, value) VALUES (%s,%s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (k, v))
    conn.commit()
    bp._SETTING_CACHE.clear()


app = Flask(__name__)
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
c = app.test_client()
DOC = {"Authorization": f"Bearer {create_token(1, 'doc.test', 'physician')}"}
NUR = {"Authorization": f"Bearer {create_token(2, 'nurse.test', 'nurse')}"}
U = "/hd/api/v1/registers/vaccines"


def rows(hn):
    cur.execute("SELECT id, vaccine, dose_no, given_date::text, next_due::text, place, hidden, hidden_by, recorded_by FROM hd_vaccinations WHERE hn = %s ORDER BY id", (hn,))
    r = [tuple(str(v) if hasattr(v, "isoformat") else v for v in row) for row in cur.fetchall()]
    conn.rollback()
    return r


setting("vaccine_register", "on")
r = c.post(U, headers=NUR, json={"hn": A, "vaccine": "covid", "dose_no": "1", "given_date": "2026-12-01", "next_due": "2027-12-31", "place": "คลินิก ระนอง รักษ์ไต"})
rid = r.get_json()["id"]
r2 = c.post(U, headers=NUR, json={"hn": B, "vaccine": "influenza", "given_date": "2026-12-01"})
rid_b = r2.get_json()["id"]
good = {"vaccine": "influenza", "dose_no": "2", "given_date": "2026-11-30", "next_due": "2027-11-30", "place": "รพ.ระนอง", "notes": "แก้ชนิดวัคซีน"}

r = c.post(f"{U}/{rid}/edit", headers=NUR, json=good)
check("พยาบาลแก้ไขไม่ได้ (403) · ข้อมูลไม่เปลี่ยน", r.status_code == 403 and len(rows(A)) == 1, r.status_code)
r = c.post(f"{U}/{rid}/edit", headers=DOC, json=dict(good, given_date="2099-01-01"))
check("ข้อมูลผิด (วันที่ฉีดในอนาคต) → 400 · ไม่ซ่อนรายการเดิม", r.status_code == 400 and rows(A)[0][6] is False and len(rows(A)) == 1, (r.status_code, rows(A)))
r = c.post(f"{U}/{rid}/edit", headers=DOC, json=dict(good, next_due="2026-11-01"))
check("ครบกำหนดก่อนวันที่ฉีด → 400", r.status_code == 400 and len(rows(A)) == 1, r.status_code)
r = c.post(f"{U}/{rid}/edit", headers=DOC, json=good)
rs = rows(A)
check("แพทย์แก้ไข → รายการเดิมถูกซ่อน (ไม่ลบ) + รายการใหม่ตามที่แก้", r.status_code == 200 and len(rs) == 2 and rs[0][6] is True and "(แก้ไข)" in (rs[0][7] or "")
      and rs[1][1:7] == ("influenza", 2, "2026-11-30", "2027-11-30", "รพ.ระนอง", False) and rs[1][8] == "doc.test", (r.status_code, rs))
check("รายการเดิมยังเก็บค่าเดิมครบ", rs[0][1:6] == ("covid", 1, "2026-12-01", "2027-12-31", "คลินิก ระนอง รักษ์ไต"), rs[0])
check("ผู้ป่วยอีกคนไม่ถูกแตะ", len(rows(B)) == 1 and rows(B)[0][6] is False)
r = c.post(f"{U}/{rid}/edit", headers=DOC, json=good)
check("แก้รายการที่ถูกซ่อนแล้วซ้ำ → 404 · ไม่เพิ่มแถว", r.status_code == 404 and len(rows(A)) == 2, r.status_code)
r = c.post(f"{U}/99999999/edit", headers=DOC, json=good)
check("ไม่พบรายการ → 404", r.status_code == 404)
b = c.get(U, headers=DOC).get_json()
ra = [x for x in b["rows"] if x["hn"] == A][0]
check("หน้าทะเบียนเห็นเฉพาะรายการที่แก้แล้ว 1 รายการ", len(ra["records"]) == 1 and ra["records"][0]["vaccine"] == "influenza" and "covid" not in ra["status"], ra)
new_id = ra["records"][0]["id"]
r = c.post(f"/hd/api/v1/registers/vaccines/{new_id}/hide", headers=DOC, json={})
ra = [x for x in c.get(U, headers=DOC).get_json()["rows"] if x["hn"] == A][0]
check("เอาออก (ซ่อน) ยังทำงาน · แถวยังอยู่ในฐานข้อมูล", r.status_code == 200 and ra["records"] == [] and len(rows(A)) == 2)
setting("vaccine_register", "off")
r = c.post(f"{U}/{rid_b}/edit", headers=DOC, json=good)
check("สวิตช์ปิด → 404 · ไม่เปลี่ยนข้อมูล", r.status_code == 404 and rows(B)[0][6] is False, r.status_code)
cur.execute("DELETE FROM hd_vaccinations WHERE hn = ANY(%s)", ([A, B],))
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", ([A, B],))
cur.execute("DELETE FROM hd_settings WHERE key = 'vaccine_register'")
conn.commit()
print("ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
