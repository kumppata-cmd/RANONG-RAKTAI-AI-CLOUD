"""3 ธ.ค. 2569 — ปุ่ม 📥 ดึงรูปยาจาก LINE (ต่อ HN) + 🖨 ใบรายการยา ด้วย ?token= — PG จริง + Flask จริง (AI ปลอม)"""
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ["JWT_SECRET"] = "integration-secret-0123456789abcdef"

from flask import Flask  # noqa: E402

from hd_module import blueprint as bp  # noqa: E402
from hd_module import medications as meds  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

HN = "90996"
conn = pgshim.connect()
cur = conn.cursor()
cur.execute("DELETE FROM hd_medication_orders WHERE patient_id IN (SELECT id FROM hd_patient_mapping WHERE hn = %s)", (HN,))
cur.execute(meds.MED_SEEN_SQL)
cur.execute("DELETE FROM hd_med_doc_seen WHERE hn = %s", (HN,))
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = %s", (HN,))
cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active) VALUES (%s,'นายทดสอบ รูปยา',TRUE) RETURNING id", (HN,))
pid = cur.fetchone()[0]
cur.execute("""INSERT INTO hd_medication_orders (patient_id, drug_name, dose, frequency, is_active, verify_status)
               VALUES (%s,'Amlodipine 10 mg','1 เม็ด','วันละครั้ง เช้า',TRUE,'confirmed')""", (pid,))
conn.commit()

now = datetime.now()
iso = lambda d: (now - timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%S")  # noqa: E731
DOCS = [
    {"document_id": "aaaaaaaa1111", "category": "rx", "patient_hn_folder": f"{HN}_ทดสอบ",
     "gcs_object_path": f"x/y/z/{HN}_ทดสอบ/rx_new.jpg", "submitted_at": iso(10)},          # 10 วัน: รอบอัตโนมัติ (3 วัน) ไม่เห็น
    {"document_id": "bbbbbbbb2222", "category": "rx", "patient_hn_folder": f"{HN}_ทดสอบ",
     "gcs_object_path": f"x/y/z/{HN}_ทดสอบ/rx_old.jpg", "submitted_at": iso(30)},
    {"document_id": "cccccccc3333", "category": "lab", "patient_hn_folder": f"{HN}_ทดสอบ",
     "gcs_object_path": f"x/y/z/{HN}_ทดสอบ/lab.jpg", "submitted_at": iso(1)},             # หมวดอื่น ไม่นับ
    {"document_id": "dddddddd4444", "category": "rx", "patient_hn_folder": "99999_คนอื่น",
     "gcs_object_path": "x/y/z/99999_คนอื่น/rx.jpg", "submitted_at": iso(1)},               # HN อื่น ไม่นับ
    {"document_id": "eeeeeeee5555", "category": "rx", "patient_hn_folder": f"{HN}_ทดสอบ", "hidden": True,
     "gcs_object_path": f"x/y/z/{HN}_ทดสอบ/rx_hidden.jpg", "submitted_at": iso(2)},         # ซ่อนแล้ว ไม่นับ
]


class DocIndex:
    _docs = DOCS

    def _ensure_fresh(self):
        pass


class Storage:
    def get(self, path):
        return b"\xff\xd8fakejpeg" if path.endswith(".jpg") else None


calls = []


def fake_read(img):
    calls.append(img)
    return ([{"drug": "Amlodipine 10 mg", "dose": "1 เม็ด", "frequency": "วันละครั้ง เช้า", "route": "PO"},   # ซ้ำยาปัจจุบัน → ข้าม
             {"drug": "Calcium carbonate 1500 mg", "dose": "1 เม็ด", "frequency": "วันละ 3 ครั้ง พร้อมอาหาร", "route": "PO"}], None)


meds.read_meds_photo = fake_read

app = Flask(__name__, template_folder="../hd_module/templates")
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
app.config["DOC_INDEX"] = DocIndex()
app.config["STORAGE_OBJ"] = Storage()
tok = create_token(1, "it_med_hn", "nurse")
H = {"Authorization": f"Bearer {tok}"}
c = app.test_client()
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + (f" — {extra}" if extra and not cond else ""))
    ok = ok and bool(cond)


# 1) กดครั้งแรก: อ่านใบล่าสุด (10 วัน) · ข้ามยาที่ใช้อยู่ · ร่าง CaCO3 1 รายการ
r = c.post("/hd/api/v1/medications/sync-photos", json={"hn": HN}, headers=H)
d = r.get_json()
check("200", r.status_code == 200, r.data[:200])
check("พบ 2 ใบ (ไม่นับ lab/HN อื่น/ซ่อน)", d.get("found") == 2, d)
check("อ่านใบใหม่สุด", d.get("read") == 1 and d.get("target") == "aaaaaaaa", d)
check("ร่าง 1 · ตรงยาปัจจุบัน 1", d.get("drafted") == 1 and d.get("same_active") == 1, d)
check("สถานะรายใบ", [x["state"] for x in d.get("docs", [])] == ["drafted", "new"], d.get("docs"))
cur.execute("SELECT drug_name, verify_status, is_active, source_doc FROM hd_medication_orders WHERE patient_id=%s AND verify_status='ai_draft'", (pid,))
rows = cur.fetchall()
check("ร่างอยู่ใน DB เป็น ai_draft ไม่ active", len(rows) == 1 and rows[0][2] is False and rows[0][3] == "aaaaaaaa1111", rows)

# 2) กดซ้ำ: อ่านใบถัดไป (30 วัน) · CaCO3 ซ้ำร่างค้าง → ข้าม
r = c.post("/hd/api/v1/medications/sync-photos", json={"hn": HN}, headers=H)
d = r.get_json()
check("กดซ้ำอ่านใบถัดไป", d.get("target") == "bbbbbbbb" and d.get("drafted") == 0 and d.get("dup_skipped") == 1, d)

# 3) กดอีก: ไม่มีใบใหม่ → read 0 · ไม่เรียก AI
n_before = len(calls)
d = c.post("/hd/api/v1/medications/sync-photos", json={"hn": HN}, headers=H).get_json()
check("ไม่มีใบใหม่ → ไม่เรียก AI", d.get("read") == 0 and len(calls) == n_before and d.get("found") == 2, d)

# 4) อ่านซ้ำใบที่เลือก
d = c.post("/hd/api/v1/medications/sync-photos", json={"hn": HN, "doc_id": "aaaaaaaa"}, headers=H).get_json()
check("อ่านซ้ำใบเลือก · ไม่ร่างซ้ำ", d.get("read") == 1 and d.get("target") == "aaaaaaaa" and d.get("drafted") == 0, d)
cur.execute("SELECT n_items FROM hd_med_doc_seen WHERE doc_id='aaaaaaaa1111'")
check("seen คงจำนวนเดิม", cur.fetchone()[0] == 2)

# 5) ใบที่เคยพลาด (-4) ลองใหม่ได้ · AI ล่ม (no_credit) → ไม่ mark พลาดทับ
cur.execute("UPDATE hd_med_doc_seen SET n_items=-4 WHERE doc_id='bbbbbbbb2222'")
conn.commit()
meds.read_meds_photo = lambda img: (None, "no_credit")
d = c.post("/hd/api/v1/medications/sync-photos", json={"hn": HN}, headers=H).get_json()
check("AI ล่ม → error ภาษาไทย", d.get("target") == "bbbbbbbb" and "AI ไม่พร้อม" in (d.get("error") or ""), d)
cur.execute("SELECT n_items FROM hd_med_doc_seen WHERE doc_id='bbbbbbbb2222'")
check("ไม่ทับรหัสพลาด", cur.fetchone()[0] == -4)
meds.read_meds_photo = fake_read
d = c.post("/hd/api/v1/medications/sync-photos", json={"hn": HN}, headers=H).get_json()
check("ใบที่เคยพลาดอ่านใหม่สำเร็จ", d.get("read") == 1 and d.get("target") == "bbbbbbbb", d)
cur.execute("SELECT n_items FROM hd_med_doc_seen WHERE doc_id='bbbbbbbb2222'")
check("seen กลับเป็นจำนวนจริง", cur.fetchone()[0] == 2)

# 6) HN ไม่มีใน HD / doc_id ไม่ใช่ของคนนี้
d = c.post("/hd/api/v1/medications/sync-photos", json={"hn": "12121212"}, headers=H).get_json()
check("HN ไม่มี → error", "ไม่พบ HN" in (d.get("error") or ""), d)
d = c.post("/hd/api/v1/medications/sync-photos", json={"hn": HN, "doc_id": "dddddddd"}, headers=H).get_json()
check("doc ของคนอื่น → ไม่อ่าน", "ไม่พบใบยานี้" in (d.get("error") or "") and d.get("read") == 0, d)

# 7) ไม่ส่ง hn = รอบรวมเดิม (คีย์เดิม)
d = c.post("/hd/api/v1/medications/sync-photos", json={}, headers=H).get_json()
check("ไม่ส่ง hn → รอบเดิม", "scanned" in d and "hn" not in d, d)

# 8) ใบรายการยา PDF: ?token= ผ่าน · ไม่มี token = 401
r = c.get(f"/hd/api/v1/patients/{HN}/medications/pdf?token={tok}")
check("PDF ด้วย ?token= → 200 pdf", r.status_code == 200 and r.mimetype == "application/pdf", (r.status_code, r.data[:120]))
r = c.get(f"/hd/api/v1/patients/{HN}/medications/pdf")
check("PDF ไม่มี token → 401", r.status_code == 401)

# cleanup
cur.execute("DELETE FROM hd_medication_orders WHERE patient_id=%s", (pid,))
cur.execute("DELETE FROM hd_med_doc_seen WHERE hn=%s", (HN,))
cur.execute("DELETE FROM hd_patient_mapping WHERE id=%s", (pid,))
conn.commit()
print("ALL OK" if ok else "FAILED")
sys.exit(0 if ok else 1)
