"""1 ธ.ค. 2569 — ✅ รับยาในกล่องรอหมอแบบเทียบยาเดิม (ไม่สร้างยาซ้ำ) + รับทราบรายการพยาบาลแก้ได้จริง — PG จริง + Flask จริง"""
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
from hd_module.blueprint import _med_hard_flag, hd_bp  # noqa: E402

conn = pgshim.connect()
cur = conn.cursor()
cur.execute("DELETE FROM hd_medication_orders WHERE patient_id IN (SELECT id FROM hd_patient_mapping WHERE hn = '60131')")
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = '60131'")
cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, is_active) VALUES ('60131','นายทดสอบ ยาซ้ำ',60,TRUE) RETURNING id")
pid = cur.fetchone()[0]


def order(drug, dose, freq, status, active, cat="other", notes=None):
    cur.execute("""INSERT INTO hd_medication_orders (patient_id, drug_name, dose, route, frequency, drug_category, is_active, verify_status, source, notes, source_doc, updated_at)
                   VALUES (%s,%s,%s,'PO',%s,%s,%s,%s,%s,%s,%s,NOW()) RETURNING id""",
                (pid, drug, dose, freq, cat, active, status, "hd_sheet" if status == "ai_draft" else "manual", notes,
                 "sheet:rd1" if status == "ai_draft" else None))
    return cur.fetchone()[0]


cur_los = order("Losartan 100 mg", "100 mg", "pc", "confirmed", True)
cur_cal = order("Calcitriol 0.25 mcg", "0.25 mcg", "วันฟอก 3 ครั้ง/สัปดาห์", "confirmed", True)
d_same = order("Losartan 100 mg", "100 mg", "pc", "ai_draft", False, notes="⚠️ อาจซ้ำซ้อนกับรายการเดิม: Losartan 100 mg")
d_chg = order("Calcitriol 0.5 mcg", "0.5 mcg", "วันฟอก 3 ครั้ง/สัปดาห์", "ai_draft", False, notes="⚠️ อาจซ้ำซ้อนกับรายการเดิม: Calcitriol 0.25 mcg")
d_new = order("Amlodipine 5 mg", "5 mg", "เช้า", "ai_draft", False)
p_esa = order("E4", "5000 IU", "ตามรอบฟอก", "pending", True, cat="esa")
p_stop = order("Omeprazole 20 mg", "20 mg", "ac", "pending", False)
conn.commit()

app = Flask(__name__)
app.register_blueprint(hd_bp)
c = app.test_client()
DR = {"Authorization": f"Bearer {create_token(1, 'dr.test', 'physician')}"}
RN = {"Authorization": f"Bearer {create_token(2, 'rn.test', 'nurse')}"}
U = lambda i: f"/hd/api/v1/patients/60131/medications/{i}/smart-accept"  # noqa: E731


def n_active(name_like):
    cur.execute("SELECT COUNT(*) FROM hd_medication_orders WHERE patient_id = %s AND is_active = TRUE AND drug_name LIKE %s", (pid, name_like))
    return cur.fetchone()[0]


# 1) dry run บอกแผน ไม่บันทึก
plans = {i: c.post(U(i), headers=DR, json={"dry_run": True}).get_json() for i in (d_same, d_chg, d_new, p_esa, p_stop)}
assert plans[d_same]["action"] == "same" and plans[d_chg]["action"] == "changed" and plans[d_new]["action"] == "new", plans
assert plans[p_esa]["action"] == "ack" and "คงหยุดไว้" in plans[p_stop]["message"]
assert "0.25 mcg" in plans[d_chg]["message"] and "0.5 mcg" in plans[d_chg]["message"]
cur.execute("SELECT verify_status FROM hd_medication_orders WHERE id = ANY(%s::int[]) ORDER BY id", ([d_same, d_chg, d_new],))
assert [r[0] for r in cur.fetchall()] == ["ai_draft"] * 3
print("✔ 1 ทดลองก่อน (dry run): ตรงของเดิม / ขนาดเปลี่ยน / ยาใหม่ / รับทราบ — ยังไม่บันทึก")

# 2) พยาบาลกดไม่ได้
assert c.post(U(d_same), headers=RN, json={}).status_code == 403
print("✔ 2 พยาบาลกดรับยาไม่ได้ (แพทย์/แอดมินเท่านั้น)")

# 3) บันทึกจริง
for i in (d_same, d_chg, d_new, p_esa, p_stop):
    r = c.post(U(i), headers=DR, json={})
    assert r.status_code == 200 and r.get_json()["ok"], (i, r.data)
assert n_active("Losartan%") == 1, "ยาซ้ำต้องไม่เกิด"
assert n_active("Calcitriol%") == 1
cur.execute("SELECT drug_name, dose, verify_status FROM hd_medication_orders WHERE id = %s", (cur_cal,))
assert cur.fetchone() == ("Calcitriol 0.5 mcg", "0.5 mcg", "confirmed")
cur.execute("SELECT is_active, verify_status FROM hd_medication_orders WHERE id = %s", (d_new,))
assert cur.fetchone() == (True, "confirmed")
cur.execute("SELECT id, is_active, verify_status FROM hd_medication_orders WHERE id = ANY(%s::int[]) ORDER BY id", ([d_same, d_chg, p_esa, p_stop],))
got = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
assert got[d_same] == (False, "merged") and got[d_chg] == (False, "merged"), got
assert got[p_esa] == (True, "confirmed") and got[p_stop] == (False, "confirmed"), got
print("✔ 3 ตรงของเดิม = ปิดร่าง (Losartan ยังมี 1 แถว) · ขนาดเปลี่ยน = แก้แถวเดิม 0.25→0.5 · ยาใหม่ = เพิ่ม · ESA รับทราบจริง · ยาที่หยุดคงหยุด")

# 4) กดซ้ำ = 409 ไม่ทำซ้ำ · HN ผิด = 404
assert c.post(U(d_same), headers=DR, json={}).status_code == 409
assert c.post(f"/hd/api/v1/patients/99999/medications/{d_new}/smart-accept", headers=DR, json={}).status_code == 404
print("✔ 4 กดซ้ำ = แจ้งว่าจัดการแล้ว · HN ไม่ตรง = ไม่พบ")

# 5) ธงที่ต้องให้แพทย์ดูเอง ไม่นับ "อาจซ้ำ"
assert _med_hard_flag("⚠️ อาจซ้ำซ้อนกับรายการเดิม: Losartan 100 mg") is False
assert _med_hard_flag("pc; ⚠️ อาจซ้ำซ้อนกับรายการเดิม: X") is False
assert _med_hard_flag("ใบยาระบุหยุด (off/#0); ⚠️ อาจซ้ำซ้อนกับรายการเดิม: X") is True
assert _med_hard_flag("🚨 ผู้ป่วยแพ้ยา: Penicillin") is True
assert _med_hard_flag("hs; ⚠️ ขนาดผิดปกติ โปรดตรวจ; ⚠️ อาจซ้ำซ้อนกับรายการเดิม: Lactulose") is True
print("✔ 5 รับทั้งใบ: ข้ามเฉพาะธงแพ้ยา/หยุด/hold/ขนาดผิดปกติ — \"อาจซ้ำ\" รับได้ (ระบบเทียบของเดิมให้)")

cur.execute("DELETE FROM hd_medication_orders WHERE patient_id = %s", (pid,))
cur.execute("DELETE FROM hd_patient_mapping WHERE id = %s", (pid,))
conn.commit()
print("ALL OK")
