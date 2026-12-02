"""2 ธ.ค. 2569 ระยะ 1 ข้อ 1 + 4 — ทะเบียนเดียว (HD → LINE) + 🔗 หน้าสุขภาพการเชื่อม บน PG จริง + Flask API จริง"""
import json
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ.setdefault("JWT_SECRET", "integration-secret-0123456789abcdef")

from flask import Flask  # noqa: E402

from hd_module import registry_sync as rs  # noqa: E402
from hd_module.auth import create_token  # noqa: E402
from hd_module.blueprint import hd_bp, hd_web  # noqa: E402
from hd_module.lab_sync import RESCUE_SQL as LAB_RESCUE_SQL  # noqa: E402
from hd_module.med_rescue import RESCUE_SQL as MED_RESCUE_SQL  # noqa: E402
from hd_module.medications import MED_SEEN_SQL  # noqa: E402
from hd_module.msg_budget import CREATE_SQL as PUSH_LOG_SQL  # noqa: E402


class P:
    def __init__(self, clinic_hn="", hospital_hn="", patient_name="", **kw):
        self.clinic_hn, self.hospital_hn, self.patient_name = clinic_hn, hospital_hn, patient_name
        self.updated_at = ""
        self.kw = kw


class Master:
    def __init__(self, pts):
        self._patients = pts
        self._loaded = True
        self.saves = 0

    def _load(self):
        self._loaded = True

    def list_all(self):
        return list(self._patients)

    def _rebuild_index(self):
        pass

    def _save(self):
        self.saves += 1
        return True, ""


class DocIndex:
    def __init__(self, docs):
        self._docs = docs

    def _ensure_fresh(self):
        pass


HNS = ("90951", "90952", "90953", "90954")
conn = pgshim.connect()
cur = conn.cursor()
for sql in (LAB_RESCUE_SQL, MED_RESCUE_SQL, MED_SEEN_SQL, PUSH_LOG_SQL):
    cur.execute(sql)
cur.execute("DELETE FROM hd_settings WHERE key IN ('registry_sync', 'registry_sync_last')")
cur.execute("DELETE FROM hd_lab_docs WHERE hn = ANY(%s)", (list(HNS),))
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", (list(HNS),))
cur.execute("""INSERT INTO hd_patient_mapping (hn, patient_name, hospital_hn, is_active) VALUES
               ('90951','นาย ทะเบียน หนึ่ง','H-111',TRUE), ('90952','นาง ทะเบียน สอง',NULL,TRUE),
               ('90953','นาย จำหน่าย แล้ว',NULL,FALSE), ('90954','นาย ใหม่ ใน HD','H-444',TRUE) RETURNING id, hn""")
pid = {r[1]: r[0] for r in cur.fetchall()}
conn.commit()

today = (datetime.utcnow() + timedelta(hours=7)).date().isoformat()
docs = [
    {"document_id": "labok0001aaaa", "category": "lab", "patient_hn_folder": "90951_x", "submitted_at": today},
    {"document_id": "labmiss002bbbb", "category": "lab", "patient_hn_folder": "90952_x", "submitted_at": today},
    {"document_id": "labnohn03cccc", "category": "lab", "submitted_at": today},
    {"document_id": "rxunread4dddd", "category": "rx", "patient_hn_folder": "90951_x", "submitted_at": today},
    {"document_id": "rxwrong05eeee", "category": "rx", "patient_hn_folder": "12345678_x", "submitted_at": today},
    {"document_id": "oldlab06ffff", "category": "lab", "patient_hn_folder": "90952_x", "submitted_at": "2020-01-01"},
]
cur.execute("INSERT INTO hd_lab_docs (patient_id, hn, doc_id, status) VALUES (%s,'90951','labok0001aaaa','approved')", (pid["90951"],))
conn.commit()

master = Master([P("90951", "", "นาย ทะเบียน หนึ่ง เดิม"), P("090952", "", "นาง ทะเบียน สอง"),
                 P("90953", "", "นาย จำหน่าย แล้ว"), P("77001", "", "เฉพาะ LINE")])
app = Flask(__name__, template_folder=os.path.join(os.path.dirname(os.path.dirname(__file__)), "hd_module", "templates"))
app.config["MASTER_REGISTRY"] = master
app.config["DOC_INDEX"] = DocIndex(docs)
app.register_blueprint(hd_bp)
app.register_blueprint(hd_web)
c = app.test_client()
DR = {"Authorization": f"Bearer {create_token(1, 'dr.test', 'physician')}"}
RN = {"Authorization": f"Bearer {create_token(2, 'rn.test', 'nurse')}"}

# 1) โหมดเริ่มต้น = shadow · เทียบ ไม่เขียน
with app.app_context():
    from hd_module.blueprint import run_registry_sync, _registry_sync_mode
    assert _registry_sync_mode() == "shadow"
    st = run_registry_sync()
assert st["mode"] == "shadow" and st["applied"] == 0 and master.saves == 0, st
assert st["add"] >= 1 and st["name"] >= 1 and st["hospital_hn"] >= 1 and st["hn_format"] >= 1 and st["inactive"] >= 1, st
names = [p.patient_name for p in master._patients]
assert "นาย ใหม่ ใน HD" not in names
print("✔ 1 shadow (ค่าเริ่ม): เทียบครบทุกหมวด · ไม่เขียนทะเบียน LINE")

# 2) หน้า + API
r = c.get("/hd/api/v1/link-health?days=30", headers=RN)
assert r.status_code == 403, r.status_code
r = c.get("/hd/api/v1/link-health?days=30", headers=DR)
assert r.status_code == 200, r.data[:300]
d = r.get_json()
S = d["sections"]
assert S["lab"]["total"] == 3 and S["lab"]["missing_n"] == 1 and S["lab"]["no_hn"] == 1 and S["lab"]["missing"][0]["doc"] == "labmiss0", S["lab"]
assert S["rx"]["unread_n"] == 2 and S["rx"]["unread"][0]["rescue"] == "รอคิว", S["rx"]
assert S["hn"]["mismatch_n"] == 1 and S["hn"]["mismatch"][0]["hn"] == "12345678", S["hn"]
assert S["registry"]["mode"] == "shadow" and S["registry"]["report"]["counts"]["add"] >= 1
assert [j["job"] for j in S["jobs"]] == ["lab_sync", "med_photo_sync", "registry_sync"]
assert not d["healthy"] and any("ใบแล็บ" in p for p in d["problems"]) and any("ทะเบียน" in p for p in d["problems"])
assert c.get("/hd/link-health").status_code == 200
print("✔ 2 🔗 API: ใบแล็บหลุด 1 / ไม่มี HN 1 · ใบยายังไม่อ่าน 2 · HN ไม่ตรง 1 · ทะเบียน shadow · พยาบาลเข้าไม่ได้ · หน้าเว็บเปิดได้")

# 3) ใบยาที่อ่านแล้ว / ใบแล็บที่ผูกในหน้า Lab → ไม่นับหลุด
cur.execute("INSERT INTO hd_med_doc_seen (doc_id, hn, n_items) VALUES ('rxunread4dddd','90951',3) ON CONFLICT DO NOTHING")
cur.execute("INSERT INTO hd_med_rescue (doc_id, hn, status, tries) VALUES ('rxwrong05eeee','12345678','no_values',3) ON CONFLICT (doc_id) DO UPDATE SET status = 'no_values'")
conn.commit()
d = c.get("/hd/api/v1/link-health", headers=DR).get_json()
assert d["sections"]["rx"]["unread_n"] == 1 and d["sections"]["rx"]["rescue_status"].get("no_values") == 1, d["sections"]["rx"]
print("✔ 3 ใบยาที่อ่านแล้วไม่นับ · สถานะตัวอ่านซ้ำแสดง")

# 4) สิทธิ์ + ตั้งโหมด on + run now → เขียนตาม HD
assert c.post("/hd/api/v1/link-health/registry", json={"mode": "on"}, headers=RN).status_code == 403
assert c.post("/hd/api/v1/link-health/registry", json={"mode": "wrong"}, headers=DR).status_code == 400
r = c.post("/hd/api/v1/link-health/registry", json={"mode": "on", "run_now": True}, headers=DR)
assert r.status_code == 200, r.data[:300]
o = r.get_json()
assert o["mode"] == "on" and o["result"]["applied"] >= 3 and master.saves == 1, o
by = {p.clinic_hn: p for p in master._patients}
assert by["90951"].patient_name == "นาย ทะเบียน หนึ่ง" and by["90951"].hospital_hn == "H-111"
assert "90954" in by and by["90954"].hospital_hn == "H-444"
assert "77001" in by and "090952" in by and "90952" not in by          # ไม่ลบ · ไม่เปลี่ยนรูปแบบ HN
assert "90953" in by                                                    # จำหน่ายแล้ว ไม่ลบจากทะเบียน
rep = o["report"]
assert rep["counts"]["add"] == 0 and rep["counts"]["name"] == 0 and rep["counts"]["hn_format"] == 1
r = c.post("/hd/api/v1/link-health/registry", json={"run_now": True}, headers=DR)
assert r.get_json()["result"]["applied"] == 0 and master.saves == 1      # รอบสองไม่มีอะไรเปลี่ยน = ไม่บันทึก
print("✔ 4 โหมด on: HD ชนะ (ชื่อ/HN รพ./เพิ่มใหม่) · ไม่ลบ · ไม่เปลี่ยนรูปแบบ HN · รอบซ้ำไม่เขียน · พยาบาลตั้งโหมดไม่ได้")

# 5) ผู้ป่วยจำหน่ายแล้ว → gate · แก้ชื่อจาก LINE → HD
rs.invalidate_inactive()
dbf = pgshim.connect
assert rs.is_patient_active("90953", dbf) is False
assert rs.is_patient_active("90951", dbf) is True and rs.is_patient_active("55555", dbf) is True
msg = rs.edit_from_line(dbf, "090952", "นาง ทะเบียน สอง ใหม่", "h-222")
assert msg == "· อัปเดตในระบบ HD แล้ว", msg
cur.execute("SELECT patient_name, hospital_hn FROM hd_patient_mapping WHERE hn = '90952'")
assert cur.fetchone() == ("นาง ทะเบียน สอง ใหม่", "H-222")
print("✔ 5 จำหน่ายใน HD → งดส่ง LINE · แก้ชื่อจาก LINE เขียน HD (HN 0 นำหน้าก็จับคู่ได้)")

# 6) off → ไม่ทำอะไร
c.post("/hd/api/v1/link-health/registry", json={"mode": "off"}, headers=DR)
with app.app_context():
    assert run_registry_sync() == {"mode": "off"}
cur.execute("SELECT value FROM hd_settings WHERE key = 'registry_sync_last'")
assert json.loads(cur.fetchone()[0])["mode"] == "on"
print("✔ 6 off = ไม่รัน (รายงานล่าสุดยังอยู่)")

cur.execute("DELETE FROM hd_settings WHERE key IN ('registry_sync', 'registry_sync_last')")
cur.execute("DELETE FROM hd_med_doc_seen WHERE doc_id = 'rxunread4dddd'")
cur.execute("DELETE FROM hd_med_rescue WHERE doc_id = 'rxwrong05eeee'")
cur.execute("DELETE FROM hd_lab_docs WHERE hn = ANY(%s)", (list(HNS),))
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", (list(HNS),))
conn.commit()
print("ALL OK")
