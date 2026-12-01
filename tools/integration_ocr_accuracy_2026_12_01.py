"""1 ธ.ค. 2569 (ฉ) — ความแม่น Magic Camera บน PG จริง + Flask API จริง:
confirm (filled/ไม่มีคอลัมน์) · รายงานภาพรวม/เกณฑ์แนะนำ · ตั้งเกณฑ์ (สิทธิ์) · reset"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ.setdefault("JWT_SECRET", "integration-secret-0123456789abcdef")

from flask import Flask  # noqa: E402

from hd_module import machine_ocr as mo  # noqa: E402
from hd_module.auth import create_token  # noqa: E402
from hd_module.blueprint import hd_bp  # noqa: E402

conn = pgshim.connect()
cur = conn.cursor()
cur.execute("DELETE FROM hd_ocr_samples")
cur.execute("DELETE FROM hd_settings WHERE key = 'mc_conf_overrides'")
cur.execute("ALTER TABLE hd_ocr_samples DROP COLUMN IF EXISTS filled")
conn.commit()

app = Flask(__name__)
app.register_blueprint(hd_bp)
c = app.test_client()
DR = {"Authorization": f"Bearer {create_token(1, 'dr.test', 'physician')}"}
RN = {"Authorization": f"Bearer {create_token(2, 'rn.test', 'nurse')}"}


def confirm(ai, conf, final, filled, rid):
    r = c.post("/hd/api/v1/machine-screen/confirm", headers=RN, json={"session_id": 1, "model": "nikkiso_dbb27", "read_id": rid,
                                                                       "ai": ai, "confidence": conf, "final": final, "filled": filled})
    assert r.status_code == 200 and r.get_json()["ok"], r.data[:200]
    return r.get_json()["saved"]


# 1) ยังไม่มีคอลัมน์ filled (ก่อน boot fix) → บันทึกได้แบบเดิม
assert confirm({"vp": 185}, {"vp": 0.9}, {"vp": 185}, ["vp"], "old1") == 1
print("✔ 1 ไม่มีคอลัมน์ filled → บันทึกแบบเดิมได้")

# 2) boot fix แล้ว → filled จริง
cur.execute("ALTER TABLE hd_ocr_samples ADD COLUMN IF NOT EXISTS filled BOOLEAN")
conn.commit()
for i in range(12):
    confirm({"uf_rate": 440}, {"uf_rate": 0.95}, {"uf_rate": 440}, ["uf_rate"], f"a{i}")
for i in range(4):
    confirm({"uf_rate": 880}, {"uf_rate": 0.74}, {"uf_rate": 800}, ["uf_rate"], f"b{i}")
confirm({"bfr": 300}, {"bfr": 0.6}, {"bfr": 300}, [], "c1")      # แค่แนะนำ แล้วพยาบาลใช้
cur.execute("SELECT field, filled, COUNT(*) FROM hd_ocr_samples GROUP BY 1, 2 ORDER BY 1, 2")
got = cur.fetchall()
assert ("bfr", False, 1) in got and ("uf_rate", True, 16) in got and ("vp", None, 1) in got, got
print("✔ 2 filled บันทึกตามจริง (ใส่ช่อง/แนะนำ/ไม่รู้)")

# 3) รายงาน
r = c.get("/hd/api/v1/machine-screen/accuracy?days=30", headers=DR)
d = r.get_json()
o = d["overall"]
assert o["n"] == 18 and o["wrong"] == 4 and o["filled_n"] == 16 and o["filled_precision"] == 0.75, o
f = d["models"]["nikkiso_dbb27"]["fields"]["uf_rate"]
assert f["errors"] == {"digit": 4} and f["threshold_suggest"]["threshold"] == 0.75, f
assert d["suggest"] and d["suggest"][0]["field"] == "uf_rate" and d["trend"], d["suggest"]
print("✔ 3 รายงาน: ภาพรวม · ชนิดความผิด · เกณฑ์แนะนำ 75% · รายสัปดาห์")

# 4) ตั้งเกณฑ์: พยาบาลไม่ได้ · แพทย์ได้ · มีผลกับ sanitize
r = c.post("/hd/api/v1/machine-screen/thresholds", headers=RN, json={"set": {"nikkiso_dbb27:uf_rate": 0.75}})
assert r.status_code == 403, r.status_code
r = c.post("/hd/api/v1/machine-screen/thresholds", headers=DR, json={"set": {"nikkiso_dbb27:uf_rate": 0.75, "junk": 1}})
assert r.status_code == 200 and r.get_json()["overrides"] == {"nikkiso_dbb27:uf_rate": 0.75}, r.data
cur.execute("SELECT value FROM hd_settings WHERE key = 'mc_conf_overrides'")
assert "0.75" in cur.fetchone()[0]
mo.set_overrides("")
d = c.get("/hd/api/v1/machine-screen/accuracy?days=30", headers=DR).get_json()
assert d["overrides"] == {"nikkiso_dbb27:uf_rate": 0.75} and d["suggest"] == [], d["suggest"]
res = mo.sanitize({"values": {"uf_rate": 0.44}, "confidence": {"uf_rate": 0.74}}, "nikkiso_dbb27")
assert res["values"] == {} and res["uncertain"][0]["field"] == "uf_rate"
print("✔ 4 ตั้งเกณฑ์ (แพทย์เท่านั้น) → อ่านจาก DB → ค่ามั่นใจ 74% ไม่ใส่ช่อง")

# 5) reset → 70% ทุกช่อง เหมือนเดิม
r = c.post("/hd/api/v1/machine-screen/thresholds", headers=DR, json={"reset": True})
assert r.get_json()["overrides"] == {}
res = mo.sanitize({"values": {"uf_rate": 0.44}, "confidence": {"uf_rate": 0.74}}, "nikkiso_dbb27")
assert res["values"] == {"uf_rate": 440}
print("✔ 5 reset → กลับเป็น 70% (ค่ามั่นใจ 74% ใส่ช่องเหมือนเดิม)")

cur.execute("DELETE FROM hd_ocr_samples")
cur.execute("DELETE FROM hd_settings WHERE key = 'mc_conf_overrides'")
conn.commit()
print("ALL OK")
