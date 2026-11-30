"""30 พ.ย. 2569 — Integration บน PostgreSQL จริง (ท้องถิ่น) + Flask API จริง:
(ก) อ่านซ้ำใบยาค้าง: ใบล่าสุดต่อคนเท่านั้น · PDF ได้ · ร่าง ai_draft · ข้ามรายการที่ตรงยาปัจจุบัน · กันซ้ำ · ปิดสวิตช์ = ไม่อ่าน
(ข) /documents/trace บอกเหตุผล (มีใบใหม่กว่า / rescue status / เก่ากว่า 3 วัน)
(ค) /med-sheet/file เก็บใบยาจาก HD → mark seen/rescue + ผูก read_id · hook ขั้น 3 ไม่ร่างซ้ำ
AI ถูก stub (msr.read_sheet) — ไม่เรียก Anthropic"""
import os
import sys
import io
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ["ANTHROPIC_API_KEY"] = "sk-integration-stub"
os.environ.setdefault("JWT_SECRET", "integration-secret")

from flask import Flask  # noqa: E402

from hd_module import blueprint as bpmod  # noqa: E402
from hd_module import line_med_bridge as lmb  # noqa: E402
from hd_module import med_rescue as mr  # noqa: E402
from hd_module import med_sheet_reader as msr  # noqa: E402
from hd_module.auth import create_token  # noqa: E402
from hd_module.blueprint import hd_bp  # noqa: E402

conn = pgshim.connect()
cur = conn.cursor()
for t in ("hd_med_rescue", "hd_med_doc_seen", "hd_med_sheet_reads", "hd_med_sheet_samples"):
    cur.execute(f"DROP TABLE IF EXISTS {t}")
cur.execute("""TRUNCATE hd_vital_signs, hd_uf_records, hd_flowsheet, hd_clinical_alerts, hd_dw_proposals, hd_lab_results, hd_lab_docs, hd_sessions, hd_prescriptions,
               hd_home_weights, hd_prehd_checkins, hd_medication_orders, hd_esa_proposals, hd_lab_proposals, hd_shadow_findings RESTART IDENTITY CASCADE""")
cur.execute("DELETE FROM hd_patient_mapping")
cur.execute("DELETE FROM hd_settings WHERE key = 'med_sheet_ai'")
conn.commit()
pids = {}
for hn, nm in (("501", "นายหนึ่ง ทดสอบ"), ("502", "นางสอง ทดสอบ")):
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, is_active, schedule_days) VALUES (%s,%s,60.0,TRUE,'mon,wed,fri') RETURNING id", (hn, nm))
    pids[hn] = cur.fetchone()[0]
# ยาปัจจุบันที่ยืนยันแล้วของ 501 — ใบเก่าซ้ำตัวนี้ต้องไม่ถูกร่างซ้ำ
cur.execute("""INSERT INTO hd_medication_orders (patient_id, drug_name, dose, route, frequency, drug_category, is_active, verify_status, source, updated_at)
               VALUES (%s, 'Amlodipine 10 mg', '1 tab', 'PO', 'วันละครั้ง เช้า', 'other', TRUE, 'confirmed', 'manual', NOW())""", (pids["501"],))
conn.commit()
today = date.today()


def D(days_ago, doc_id, hn, ext=".jpg"):
    return {"document_id": doc_id, "category": "rx", "patient_hn_folder": f"{hn}_ชื่อ", "gcs_object_path": f"p/{hn}_ชื่อ/{doc_id}{ext}",
            "submitted_at": (today - timedelta(days=days_ago)).isoformat() + "T09:00"}


DOCS = [D(30, "new501aaaaaa", "501", ".pdf"), D(60, "old501bbbbbb", "501"), D(10, "new502cccccc", "502")]


class Index:
    _docs = DOCS

    def _ensure_fresh(self):
        pass


class Storage:
    files = {d["gcs_object_path"]: (b"%PDF-1.4 stub" if d["gcs_object_path"].endswith(".pdf") else b"\xff\xd8\xff stub") for d in DOCS}

    def get(self, p):
        return self.files.get(p)


# ── stub AI: PDF → 1 หน้า · read_sheet คืนผลคงที่ ──
from hd_module import lab_sheet_reader as lsr  # noqa: E402
lsr.pdf_pages_to_jpeg = lambda data, max_pages=3: [b"\xff\xd8\xff page1"]
READS = {"n": 0}


def fake_read_sheet(img, api_key, model, double=True, post_fn=None):
    READS["n"] += 1
    return {"read_id": f"RID{READS['n']:04d}", "form": "hospital", "passes": 2, "header": {"hn_norm": "", "name": "", "date": "1/11/2569"},
            "items": [
                {"name_raw": "Amlodipine", "canonical": "amlodipine", "strength": 10.0, "unit": "mg", "per_dose": 1.0, "frequency": "วันละครั้ง เช้า", "route": "PO", "status": "active", "conf": 0.95},
                {"name_raw": "Losartan", "canonical": "losartan", "strength": 50.0, "unit": "mg", "per_dose": 1.0, "frequency": "วันละครั้ง", "route": "PO", "status": "active", "conf": 0.9},
            ], "uncertain": [], "flags": []}


msr.read_sheet = fake_read_sheet
pushed = []

# 1) ปิดสวิตช์ → ไม่อ่าน แต่บันทึก off/superseded
st = mr.rescue_unread_rx(conn, Storage(), Index(), max_docs=4, push_fn=pushed.append)
cur.execute("SELECT doc_id, status FROM hd_med_rescue ORDER BY doc_id")
rows = dict(cur.fetchall())
assert rows == {"new501aaaaaa": "off", "new502cccccc": "off", "old501bbbbbb": "superseded"}, rows
assert READS["n"] == 0 and st["waiting"] == 2 and st["superseded"] == 1, st
print("✔ 1) ปิดสวิตช์: ไม่เรียก AI · ใบล่าสุด = off (รอ) · ใบเก่า = superseded")

# 2) เปิดสวิตช์ → อ่านเฉพาะใบล่าสุด 2 ใบ (PDF ได้) → ร่าง ai_draft · Amlodipine ของ 501 ตรงยาปัจจุบัน → ไม่ร่าง
cur.execute("INSERT INTO hd_settings (key, value) VALUES ('med_sheet_ai', 'on')")
conn.commit()
bpmod._SETTING_CACHE.clear() if hasattr(bpmod, "_SETTING_CACHE") else None
st = mr.rescue_unread_rx(conn, Storage(), Index(), max_docs=4, push_fn=pushed.append, base_url="http://x")
assert READS["n"] == 2, READS
cur.execute("SELECT doc_id, status, note FROM hd_med_rescue ORDER BY doc_id")
rows = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
assert rows["new501aaaaaa"][0] == "read_ok" and "ร่าง 1 รายการ" in rows["new501aaaaaa"][1] and "ซ้ำกับยาเดิม 1" in rows["new501aaaaaa"][1], rows
assert rows["new502cccccc"] == ("read_ok", "ร่าง 2 รายการ"), rows
assert rows["old501bbbbbb"][0] == "superseded"
cur.execute("SELECT patient_id, drug_name, verify_status, is_active, source_doc FROM hd_medication_orders WHERE verify_status = 'ai_draft' ORDER BY id")
drafts = cur.fetchall()
assert sorted((d[0], d[1]) for d in drafts) == sorted([(pids["501"], "Losartan 50 mg"), (pids["502"], "Amlodipine 10 mg"), (pids["502"], "Losartan 50 mg")]), drafts
assert all(d[3] is False and d[4].startswith("sheet:RID") for d in drafts)
cur.execute("SELECT source_doc, created_by FROM hd_med_sheet_reads ORDER BY read_id")
reads = cur.fetchall()
assert sorted(reads) == [("line:new501aa", "rescue"), ("line:new502cc", "rescue")], reads
cur.execute("SELECT doc_id, n_items FROM hd_med_doc_seen ORDER BY doc_id")
assert dict(cur.fetchall()) == {"new501aaaaaa": 1, "new502cccccc": 2}
assert st["read"] == 2 and st["drafts"] == 3, st
assert len(pushed) == 1 and "ร่าง 3 รายการ" in pushed[0] and "ทดสอบ" not in pushed[0], pushed
print("✔ 2) เปิดสวิตช์: อ่าน 2 ใบล่าสุด (PDF ได้) · ร่าง 3 (ข้าม Amlodipine ที่ตรงยาปัจจุบัน) · reads/seen ถูก mark · สรุปกลุ่ม 1 ข้อความ ไม่มีชื่อ")

# 3) รอบถัดไป: ไม่อ่านซ้ำ ไม่ร่างซ้ำ
st = mr.rescue_unread_rx(conn, Storage(), Index(), max_docs=4, push_fn=pushed.append)
assert READS["n"] == 2 and st["candidates"] == 1 and st["skipped"] == 1 and st["read"] == 0, (READS, st)   # ใบ superseded ยังเป็นผู้สมัครแต่ข้าม
cur.execute("SELECT COUNT(*) FROM hd_medication_orders WHERE verify_status = 'ai_draft'")
assert cur.fetchone()[0] == 3
print("✔ 3) รอบถัดไป: ไม่เรียก AI (ใบ superseded ข้าม) · ร่างยังคง 3")

# 4) Flask API: /documents/trace บอกเหตุผล · /documents/sync-now รวม rescue · /med-sheet/file
app = Flask(__name__)
app.register_blueprint(hd_bp)
app.config["DOC_INDEX"] = Index()
app.config["STORAGE_OBJ"] = Storage()
filed = []


def fake_file(data, ext, hd_user, hn, res, approved_by="", category="lab", text=None):
    filed.append({"ext": ext, "hn": hn, "category": category, "text": text, "bytes": len(data)})
    return {"doc_id": "hdfile9999zz", "existing": False, "folder": f"{hn}_ชื่อ"}


app.config["HD_FILE_LAB_SHEET_FN"] = fake_file
tok = create_token(1, "dr.test", "physician")
H = {"Authorization": f"Bearer {tok}"}
client = app.test_client()
r = client.get("/hd/api/v1/documents/trace?hn=501", headers=H)
assert r.status_code == 200, r.data[:200]
items = {it["doc8"]: it for it in r.get_json()["items"]}
assert items["new501aa"]["verdict"].startswith("ลิงก์สำเร็จ"), items["new501aa"]
assert items["old501bb"]["verdict"] == "ไม่อ่านซ้ำ (มีใบใหม่กว่า)", items["old501bb"]
assert any("new501aa" in s["text"] for s in items["old501bb"]["steps"])
assert any("ขั้น 3" in s["text"] for s in items["new501aa"]["steps"])
print("✔ 4) /documents/trace: ใบล่าสุด = ลิงก์สำเร็จ (ร่างผูกผ่าน read_id) · ใบเก่า = มีใบใหม่กว่า")

# ใบใหม่ของ 502 ที่ยังไม่ถูกอ่าน + ปิดสวิตช์ → trace บอก "รอเปิดสวิตช์" หลัง sync-now
DOCS.append(D(5, "newer502dddd", "502"))
Storage.files[DOCS[-1]["gcs_object_path"]] = b"\xff\xd8\xff stub2"
cur.execute("UPDATE hd_settings SET value = 'off' WHERE key = 'med_sheet_ai'")
conn.commit()
bpmod._SETTING_CACHE.clear() if hasattr(bpmod, "_SETTING_CACHE") else None
from hd_module import medications as medmod  # noqa: E402
medmod.sync_med_photos = lambda *a, **k: {"scanned": 0, "drafted": 0}
bpmod.push_nurse_group = lambda msg: pushed.append(msg)
r = client.post("/hd/api/v1/documents/sync-now", headers=H)
assert r.status_code == 200, r.data[:300]
mp = r.get_json()["med_photo"]
assert mp.get("rescue", {}).get("waiting") == 1, mp
r = client.get("/hd/api/v1/documents/trace?hn=502", headers=H)
items = {it["doc8"]: it for it in r.get_json()["items"]}
assert items["newer502"]["verdict"] == "รอเปิดสวิตช์ med_sheet_ai", items["newer502"]
assert items["new502cc"]["verdict"].startswith("ลิงก์สำเร็จ")
print("✔ 5) ซิงก์ตอนนี้: รวม rescue (waiting 1 เมื่อปิดสวิตช์) · trace ใบใหม่ = รอเปิดสวิตช์ · ใบที่อ่านแล้วยังลิงก์สำเร็จ")

# 6) /med-sheet/file: HD อ่านใบ → เก็บเข้าแฟ้ม (category rx) → mark seen/rescue + ผูก read_id → hook ขั้น 3 ไม่ร่างซ้ำ
res = fake_read_sheet(b"", "", "")
res["read_id"] = "RIDHD01"
bpmod._MED_READS["RIDHD01"] = (0, res) if isinstance(bpmod._MED_READS, dict) else None
cur.execute("INSERT INTO hd_med_sheet_reads (read_id, hn, sheet_hn, form, n_items, result, created_by) VALUES ('RIDHD01','502','','hospital',2,'{}','hd_user:1')")
conn.commit()
r = client.post("/hd/api/v1/med-sheet/file", headers=H, data={"file": (io.BytesIO(b"\xff\xd8\xff hdsheet"), "sheet.jpg"), "hn": "502", "read_id": "RIDHD01", "n_drafts": "2"},
                content_type="multipart/form-data")
assert r.status_code == 200, r.data[:300]
j = r.get_json()
assert j["ok"] and j["doc8"] == "hdfile99" and filed[-1]["category"] == "rx" and "ใบสั่งยา" in filed[-1]["text"] and "HN 502" in filed[-1]["text"], (j, filed)
cur.execute("SELECT n_items FROM hd_med_doc_seen WHERE doc_id = 'hdfile9999zz'")
assert cur.fetchone()[0] == 2
cur.execute("SELECT status, note FROM hd_med_rescue WHERE doc_id = 'hdfile9999zz'")
assert cur.fetchone()[0] == "read_ok"
cur.execute("SELECT source_doc FROM hd_med_sheet_reads WHERE read_id = 'RIDHD01'")
assert cur.fetchone()[0] == "line:hdfile99"
# hook ขั้น 3 (เหมือน server.py เรียกหลังเก็บแฟ้ม) → already_read ไม่เรียก AI
cur.execute("UPDATE hd_settings SET value = 'on' WHERE key = 'med_sheet_ai'")
conn.commit()
bpmod._SETTING_CACHE.clear() if hasattr(bpmod, "_SETTING_CACHE") else None
n0 = READS["n"]
out = lmb.handle("x.jpg", "hdfile9999zz", "502_ชื่อ", "", data=b"\xff\xd8\xff hdsheet")
assert out["status"] == "already_read" and READS["n"] == n0, (out, READS)
cur.execute("SELECT COUNT(*) FROM hd_medication_orders WHERE verify_status = 'ai_draft'")
assert cur.fetchone()[0] == 3
print("✔ 6) /med-sheet/file: เก็บเป็น rx + ข้อความจัดประเภท · mark seen/rescue · ผูก read_id · hook ขั้น 3 = already_read (ไม่ร่างซ้ำ)")

# 7) trace ของใบที่ HD เก็บ → ลิงก์สำเร็จ ผ่าน read_id
DOCS.append({"document_id": "hdfile9999zz", "category": "rx", "patient_hn_folder": "502_ชื่อ", "gcs_object_path": "p/502_ชื่อ/hdfile9999zz.jpg", "submitted_at": today.isoformat() + "T10:00"})
# ร่างจาก HD page ใช้ source_doc sheet:<read_id>
cur.execute("""INSERT INTO hd_medication_orders (patient_id, drug_name, dose, route, frequency, drug_category, is_active, verify_status, source, source_doc, updated_at)
               VALUES (%s, 'Losartan 50 mg', '1 tab', 'PO', 'วันละครั้ง', 'other', FALSE, 'ai_draft', 'hd_sheet', 'sheet:RIDHD01', NOW())""", (pids["502"],))
conn.commit()
r = client.get("/hd/api/v1/documents/trace?ref=hdfile99", headers=H)
it = r.get_json()["items"][0]
assert it["verdict"].startswith("ลิงก์สำเร็จ"), it
print("✔ 7) trace ใบที่ HD เก็บเข้าแฟ้ม = ลิงก์สำเร็จ (ร่างผูกผ่าน read_id)")

# ล้างข้อมูลทดสอบ
for t in ("hd_med_rescue", "hd_med_doc_seen", "hd_med_sheet_reads", "hd_med_sheet_samples"):
    cur.execute(f"DROP TABLE IF EXISTS {t}")
cur.execute("DELETE FROM hd_settings WHERE key = 'med_sheet_ai'")
conn.commit()
print("ALL OK")
