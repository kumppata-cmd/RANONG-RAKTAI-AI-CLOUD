"""5 ธ.ค. 2569 — นำเข้า Excel สมุดงานรายเดือน (HN clinic · แผ่นชื่อเดือน) ผ่าน API จริง — PG จริง + Flask จริง · ข้อมูลสมมติ"""
import io
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
import openpyxl  # noqa: E402
from flask import Flask  # noqa: E402

from hd_module import blueprint as bp  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

A, B, C = "90971", "90972", "90973"
conn = pgshim.connect()
cur = conn.cursor()


def wipe():
    cur.execute("DELETE FROM hd_lab_results WHERE patient_id IN (SELECT id FROM hd_patient_mapping WHERE hn = ANY(%s))", ([A, B, C],))
    cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", ([A, B, C],))
    conn.commit()


wipe()
for hn in (A, B):
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active) VALUES (%s,%s,TRUE)", (hn, "ทดสอบ " + hn))
cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, hematocrit, source) SELECT id, DATE '2026-10-14', 30, 'itest' FROM hd_patient_mapping WHERE hn = %s", (A,))
conn.commit()

hdr = ["ลำดับ", "ชื่อ-สกุล", None, "HN รพ", " HN clinic", "ID", "ยาฉีด", "Hematocrit", "Dry weight ", "Kt/v เดือนก.ค"]
wb = openpyxl.Workbook()
ws = wb.active
ws.title = "ตค69"
for r in ([None], ["รายชื่อผู้ป่วยประจำปี 2569 ต.ค."], hdr, [1, "นาย", "ก", "00000001", int(A), "1111111111111", "E4", 30, 70, 1.4],
          [2, "นาง", "ข", "00000002", int(B), "2222222222222", "H4", 28, 60, 1.5], [3, "นาย", "ค", None, int(C), None, "E4", 25, 50, 1.2]):
    ws.append(r)
ws = wb.create_sheet("พย69")
for r in ([None], ["รายชื่อผู้ป่วยประจำปี 2569 ต.ค."], hdr, [1, "นาย", "ก", "00000001", int(A), "1111111111111", "E4", 33, 70, 1.4]):
    ws.append(r)
buf = io.BytesIO()
wb.save(buf)

sent = []
app = Flask(__name__)
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
bp.notify_patients_new_results = lambda hns, kind="ผลเลือด": sent.append(sorted(set(hns))) or {"notified": 0}
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


c = app.test_client()
with app.app_context():
    H = {"Authorization": "Bearer " + create_token(2, "nurse1", "nurse")}
r = c.post("/hd/api/v1/labs/import/preview", headers=H, data={"file": (io.BytesIO(buf.getvalue()), "ข้อมูล Pt ประจำเดือน.xlsx")}, content_type="multipart/form-data")
d = r.get_json() or {}
check("ไฟล์รูปแบบใหม่อ่านได้ (เดิม: ไม่พบแถวหัวตาราง)", r.status_code == 200, d)
m = {(x["hn"], x["lab_date"]): x for x in d.get("matched", [])}
check("อ่าน 2 แผ่น · จับคู่ด้วย HN clinic", [s["name"] for s in d.get("sheets", [])] == ["ตค69", "พย69"] and set(m) == {(A, "2026-10-01"), (B, "2026-10-01"), (A, "2026-11-01")}, set(m))
check("ค่าเดิมในเดือนเดียวกันที่เท่ากัน = ซ้ำ (ไม่บันทึกซ้ำ)", m[(A, "2026-10-01")]["duplicate"] and not m[(B, "2026-10-01")]["duplicate"] and not m[(A, "2026-11-01")]["duplicate"])
check("HN ที่ไม่มีในทะเบียน → แจ้งจับคู่ไม่ได้", [u["hn"] for u in d.get("unmatched", [])] == [C])
check("ไม่มีเลขบัตร/น้ำหนักแห้ง/Kt/V ในข้อมูลที่จะบันทึก", d.get("fields") == ["hematocrit"] and "1111111111111" not in str(d))
cur.execute("SELECT COUNT(*) FROM hd_lab_results WHERE patient_id IN (SELECT id FROM hd_patient_mapping WHERE hn = ANY(%s))", ([A, B],))
check("ดูตัวอย่าง = ยังไม่บันทึก", cur.fetchone()[0] == 1)
conn.commit()
r = c.post("/hd/api/v1/labs/import/commit", headers=H, json={"rows": d["matched"], "filename": d["filename"], "fields": d["fields"]})
res = r.get_json() or {}
check("ยืนยัน: บันทึก 2 ข้าม 1", r.status_code == 200 and res.get("inserted") == 2 and res.get("skipped") == 1, res)
cur.execute("""SELECT p.hn, l.lab_date::text, l.hematocrit FROM hd_lab_results l JOIN hd_patient_mapping p ON p.id = l.patient_id
               WHERE p.hn = ANY(%s) ORDER BY p.hn, l.lab_date""", ([A, B],))
got = [(h, str(dte), float(v)) for h, dte, v in cur.fetchall()]
conn.commit()
check("ผลในฐานข้อมูล: ของเดิมอยู่ครบ + ของใหม่ลงวันที่ 1 ของเดือน", got == [(A, "2026-10-14", 30.0), (A, "2026-11-01", 33.0), (B, "2026-10-01", 28.0)], got)
check("แจ้งผู้ป่วยเฉพาะคนที่มีผลใหม่จริง (พฤติกรรมเดิม)", sent == [[A, B]], sent)
wipe()
print("\nRESULT:", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
