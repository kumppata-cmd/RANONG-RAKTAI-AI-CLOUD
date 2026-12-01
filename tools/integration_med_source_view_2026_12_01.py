"""1 ธ.ค. 2569 — 🖼 ใบยาในกล่องรอหมอเปิดเป็นจอดำ: ร่างจากใบยา AI เก็บ source_doc = sheet:<read_id>
→ ตามไปหาเอกสาร LINE จริง · PDF · ไม่มีรูป = บอกเหตุผล + รายการที่ AI อ่าน (ไม่มีชื่อผู้ป่วย) — PG จริง + Flask จริง"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ.setdefault("JWT_SECRET", "integration-secret-0123456789abcdef")

from flask import Flask  # noqa: E402

from hd_module.auth import create_token  # noqa: E402
from hd_module.blueprint import hd_bp  # noqa: E402

conn = pgshim.connect()
cur = conn.cursor()
cur.execute("""CREATE TABLE IF NOT EXISTS hd_med_sheet_reads (read_id VARCHAR(20) PRIMARY KEY, hn VARCHAR(20), sheet_hn VARCHAR(30),
               form VARCHAR(12), n_items INTEGER, result JSONB, created_by VARCHAR(80), created_at TIMESTAMPTZ DEFAULT NOW())""")
cur.execute("ALTER TABLE hd_med_sheet_reads ADD COLUMN IF NOT EXISTS source_doc VARCHAR(40)")
cur.execute("DELETE FROM hd_med_sheet_reads WHERE read_id IN ('rdline01','rdcam002','rdpdf003')")
res = {"form": "hospital", "header": {"hn": "60131", "name": "นายลับ ห้ามโชว์", "date": "28/11/69"},
       "items": [{"name": "Losartan", "strength": "100 mg", "sig_text": "pc"}, {"name": "Calcitriol", "strength": "0.25 mcg", "qty": "#12"}]}
for rid, src in (("rdline01", "line:aa11bb22"), ("rdcam002", None), ("rdpdf003", "line:cc33dd44")):
    cur.execute("INSERT INTO hd_med_sheet_reads (read_id, hn, form, n_items, result, created_by, source_doc) VALUES (%s,'60131','hospital',2,%s,'t',%s)",
                (rid, json.dumps(res, ensure_ascii=False), src))
conn.commit()

JPG = b"\xff\xd8\xff\xe0fakejpeg"
PDF = b"%PDF-1.4 fake"


class _Idx:
    _docs = [{"document_id": "aa11bb22ccddeeff", "gcs_object_path": "p/60131/rx/a.jpg"},
             {"document_id": "cc33dd44eeff0011", "gcs_object_path": "p/60131/rx/b.pdf"}]

    def _ensure_fresh(self):
        pass


class _Store:
    def get(self, path):
        return {"p/60131/rx/a.jpg": JPG, "p/60131/rx/b.pdf": PDF}.get(path)


app = Flask(__name__)
app.register_blueprint(hd_bp)
app.config["DOC_INDEX"] = _Idx()
app.config["STORAGE_OBJ"] = _Store()
c = app.test_client()
RN = {"Authorization": f"Bearer {create_token(2, 'rn.test', 'nurse')}"}
DR = {"Authorization": f"Bearer {create_token(1, 'dr.test', 'physician')}"}

r = c.get("/hd/api/v1/medications/source/sheet:rdline01", headers=DR)
assert r.status_code == 200 and r.mimetype == "image/jpeg" and r.data == JPG, (r.status_code, r.data[:200])
print("✔ 1 sheet:<read_id> → ตามไปเอกสาร LINE → รูปจริง (เดิม 404 = จอดำ)")

r = c.get("/hd/api/v1/medications/source/sheet:rdpdf003", headers=RN)
assert r.status_code == 200 and r.mimetype == "application/pdf", r.status_code
print("✔ 2 ใบยาเป็น PDF → application/pdf (พยาบาลเปิดได้)")

r = c.get("/hd/api/v1/medications/source/sheet:rdcam002", headers=DR)
d = r.get_json()
assert r.status_code == 404 and "กล้องในหน้า HD" in d["error"], d
assert d["read"]["items"] == ["Losartan 100 mg pc", "Calcitriol 0.25 mcg #12"] and d["read"]["date"] == "28/11/69", d["read"]
assert "นายลับ" not in r.get_data(as_text=True)
print("✔ 3 อ่านจากกล้อง HD ไม่มีรูป → บอกเหตุผล + รายการที่ AI อ่าน (ไม่มีชื่อผู้ป่วย)")

for ref in ("aa11bb22ccddeeff", "aa11bb22", "line:aa11bb22"):
    r = c.get(f"/hd/api/v1/medications/source/{ref}", headers=DR)
    assert r.status_code == 200 and r.data == JPG, (ref, r.status_code)
print("✔ 4 รหัสเต็ม / 8 ตัว / line:xxxx เปิดได้ (ทางเดิมไม่เสีย)")

r = c.get("/hd/api/v1/medications/source/zz99zz99", headers=DR)
assert r.status_code == 404 and r.get_json()["error"]
r = c.get("/hd/api/v1/medications/source/sheet:nosuch", headers=DR)
assert r.status_code == 404 and r.get_json()["read"] is None
r = c.get("/hd/api/v1/medications/source/sheet:rdline01")
assert r.status_code == 401
print("✔ 5 ไม่พบ = 404 พร้อมข้อความ · ไม่มี token = 401")

cur.execute("DELETE FROM hd_med_sheet_reads WHERE read_id IN ('rdline01','rdcam002','rdpdf003')")
conn.commit()
print("ALL OK")
