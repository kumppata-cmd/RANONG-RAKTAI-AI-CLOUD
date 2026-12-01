"""1 ธ.ค. 2569 — lab_sync: ใบแล็บที่มีค่าเกินขนาดคอลัมน์ (NumericValueOutOfRange) — PG จริง
ก่อนแก้: ทั้งใบบันทึกไม่ได้ วนลองทุกรอบ · หลังแก้: WBC/PLT แปลงหน่วย · ค่าเกินตัดเฉพาะค่านั้น + ธง + รอแพทย์ยืนยัน"""
import json
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
from hd_module import lab_sync  # noqa: E402

conn = pgshim.connect()
cur = conn.cursor()
cur.execute(lab_sync.CREATE_SQL)
for c in ("verified_status VARCHAR(20) DEFAULT 'pending'", "verified_by VARCHAR(80)", "delta_flags TEXT",
          "plt NUMERIC(7,1)", "hco3 NUMERIC(4,1)", "wbc NUMERIC(6,2)", "antihiv VARCHAR(20)",
          "iron NUMERIC(6,1)", "tibc NUMERIC(6,1)", "vitd NUMERIC(6,2)", "antihbc VARCHAR(20)"):
    cur.execute(f"ALTER TABLE hd_lab_docs ADD COLUMN IF NOT EXISTS {c}")
cur.execute("DELETE FROM hd_lab_docs WHERE hn = '70001'")
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = '70001'")
cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, is_active) VALUES ('70001','ทดสอบ แล็บ',55,TRUE)")
conn.commit()

today = (datetime.utcnow() + timedelta(hours=7)).strftime("%Y-%m-%d")
DOC = "5966bbf3testdoc0001"
REP = {"status": "pending", "specimen_date": today,
       "results": [{"analyte": "Hemoglobin", "value": 9.4}, {"analyte": "Hematocrit", "value": 28},
                   {"analyte": "Potassium", "value": 440}, {"analyte": "WBC", "value": 12300},
                   {"analyte": "Platelet", "value": 250000}, {"analyte": "Bicarbonate", "value": 21}]}


class _Idx:
    _docs = [{"document_id": DOC, "category": "lab", "patient_hn_folder": "70001_ทดสอบ", "submitted_at": today + "T09:00"}]

    def _ensure_fresh(self):
        pass


class _Store:
    def get(self, path):
        return json.dumps(REP) if path == f"_lab_results/{DOC}.json" else None


# 0) ยืนยันว่าเดิมล้มจริง: ใส่ K 440 ตรง ๆ ลง NUMERIC(4,2)
try:
    cur.execute("INSERT INTO hd_lab_docs (hn, doc_id, k) VALUES ('70001', 'x-overflow', 440)")
    raise SystemExit("ควรล้ม")
except Exception as e:
    assert "out of range" in str(e).lower() or "overflow" in str(e).lower(), e
conn.rollback() if hasattr(conn, "rollback") else None
print("✔ 0 ยืนยันสาเหตุ: K 440 ลง NUMERIC(4,2) = numeric field overflow (NumericValueOutOfRange)")

st = lab_sync.sync_labs(conn, _Store(), _Idx(), days=30)
assert st["inserted"] == 1 and st["errors"] == 0, st
cur.execute("SELECT hb, hct, k, wbc, plt, hco3, verified_status, delta_flags FROM hd_lab_docs WHERE doc_id = %s", (DOC,))
hb, hct, k, wbc, plt, hco3, vs, flags = cur.fetchone()
assert (float(hb), float(hct), k, float(wbc), float(plt), float(hco3)) == (9.4, 28.0, None, 12.3, 250.0, 21.0), (hb, hct, k, wbc, plt, hco3)
assert vs == "pending" and "K 440 เกินขนาดที่บันทึกได้" in flags, (vs, flags)
assert any("ค่าแล็บน่าสงสัย" in a for a in st["alerts"])
print("✔ 1 ใบเดิมที่ล้ม → บันทึกได้: Hb/Hct/HCO3 ครบ · WBC 12300→12.3 · PLT 250000→250 · K 440 ไม่บันทึก + ธง + รอแพทย์ยืนยัน")

st2 = lab_sync.sync_labs(conn, _Store(), _Idx(), days=30)
assert st2["inserted"] == 0 and st2["errors"] == 0 and st2["skipped"] == 1, st2
print("✔ 2 รอบถัดไปไม่วนลองซ้ำ (skipped) · errors 0")

cur.execute("DELETE FROM hd_lab_docs WHERE hn = '70001'")
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = '70001'")
conn.commit()
print("ALL OK")
