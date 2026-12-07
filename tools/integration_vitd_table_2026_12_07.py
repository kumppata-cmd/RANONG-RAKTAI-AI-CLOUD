"""7 ธ.ค. 2569 — Vitamin D ตามเอกสาร (PG จริง): generate() · สวิตช์ปิด = กฎเดิม · การ์ดชนิดใหม่ vitd_review อนุมัติได้โดยไม่แตะรายการยา"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ["JWT_SECRET"] = "integration-secret-0123456789abcdef"
from flask import Flask  # noqa: E402

from hd_module import blueprint as bp  # noqa: E402
from hd_module import lab_autopilot as la  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

today = (datetime.now(timezone.utc) + timedelta(hours=7)).date()
HNS = ["90841", "90842", "90843", "90844"]
conn = pgshim.connect()
cur = conn.cursor()
cur.execute(la.CREATE_SQL)
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def wipe():
    cur.execute("DELETE FROM hd_lab_proposals WHERE hn = ANY(%s)", (HNS,))
    cur.execute("DELETE FROM hd_medication_orders WHERE patient_id IN (SELECT id FROM hd_patient_mapping WHERE hn = ANY(%s))", (HNS,))
    cur.execute("DELETE FROM hd_lab_results WHERE patient_id IN (SELECT id FROM hd_patient_mapping WHERE hn = ANY(%s))", (HNS,))
    cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", (HNS,))
    conn.commit()


wipe()
#        25(OH)D, Ca
DATA = {"90841": (20, 9.0),      # ต่ำ + Ca ปกติ → D2
        "90842": (20, 10.8),     # ต่ำ + Ca สูง → กฎเดิม: D2 · เอกสาร: ชะลอ
        "90843": (130, 9.0),     # สูง → กฎเดิม: ไม่มี · เอกสาร: หยุดเพิ่ม
        "90844": (60, 9.0)}      # ในช่วง 30–100
pid = {}
for hn, (vd, ca) in DATA.items():
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active) VALUES (%s,%s,TRUE) RETURNING id", (hn, f"ทดสอบ {hn}"))
    pid[hn] = cur.fetchone()[0]
    cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, vitamin_d, calcium, albumin) VALUES (%s,%s,%s,%s,4.0)", (pid[hn], today - timedelta(days=2), vd, ca))
conn.commit()
P_OFF = {**la.DEFAULTS, **la.TEXT_DEFAULTS, "lab_ap_vitd_regimen": "D2REG"}
P_ON = {**P_OFF, "lab_ap_vitd_table": "on", "lab_ap_mbd_table": "on"}


def mine(created):
    return {c["hn"]: (c["action"], c["proposed"], c["id"]) for c in created if c["hn"] in HNS and c["domain"] == "vitd"}


got = mine(la.generate(pgshim.connect(), P_OFF))
check("สวิตช์ปิด = กฎเดิม: ต่ำทั้ง 2 รายได้ D2 (ไม่ดู Ca) · สูงไม่มีการ์ด",
      {k: v[:2] for k, v in got.items()} == {"90841": ("vitd_supp", "D2REG"), "90842": ("vitd_supp", "D2REG")}, got)
cur.execute("DELETE FROM hd_lab_proposals WHERE hn = ANY(%s)", (HNS,)); conn.commit()
got = mine(la.generate(pgshim.connect(), P_ON))
check("เปิด: ต่ำ + Ca ปกติ → D2", got.get("90841", ("",))[:2] == ("vitd_supp", "D2REG"), got.get("90841"))
check("เปิด: ต่ำ + Ca สูง → ชะลอ (ไม่เสนอยา)", got.get("90842", ("", ""))[0] == "vitd_review" and "ชะลอ" in got["90842"][1], got.get("90842"))
check("เปิด: 130 → หยุดเพิ่ม natural vitamin D", got.get("90843", ("", ""))[0] == "vitd_review" and "หยุดเพิ่ม" in got["90843"][1], got.get("90843"))
check("เปิด: 60 (ในช่วง 30–100) → ไม่มีการ์ด", "90844" not in got, got)

# อนุมัติการ์ดชนิดใหม่ผ่าน API จริง → ไม่แตะรายการยา
app = Flask(__name__)
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
bp.push_nurse_group = lambda m, fallback_recipients=True: {"sent": True}
c = app.test_client()
DOC = {"Authorization": f"Bearer {create_token(1, 'doc.test', 'physician')}"}
cur.execute("INSERT INTO hd_settings (key, value) VALUES ('lab_autopilot','on') ON CONFLICT (key) DO UPDATE SET value = 'on'"); conn.commit()
bp._SETTING_CACHE.clear()
r = c.get("/hd/api/v1/lab-ap/proposals", headers=DOC).get_json()
it = [x for x in r.get("items", []) if x["id"] == got["90843"][2]]
check("การ์ดชนิดใหม่แสดงในรายการ พร้อมป้ายไทย", it and it[0]["action_th"] == "ทบทวนวิตามินดี", it)
r = c.post(f"/hd/api/v1/lab-ap/proposals/{got['90843'][2]}/decide", headers=DOC, json={"decision": "approve"})
cur.execute("SELECT status FROM hd_lab_proposals WHERE id = %s", (got["90843"][2],))
st = cur.fetchone()[0]
cur.execute("SELECT COUNT(*) FROM hd_medication_orders WHERE patient_id = %s", (pid["90843"],))
nmed = cur.fetchone()[0]; conn.rollback()
check("อนุมัติการ์ด 'ทบทวนวิตามินดี' ได้ · ไม่สร้าง/แก้รายการยา", r.status_code == 200 and st == "approved" and nmed == 0, (r.status_code, r.data[:200], st, nmed))
wipe()
print("ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
