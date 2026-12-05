"""5 ธ.ค. 2569 — 🗂 ทะเบียนดูแลผู้ป่วย (วัคซีน · ติดเชื้อเส้นฟอก · รอปลูกถ่ายไต) — PG จริง + Flask จริง"""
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
from hd_module import care_registers as cr  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

TH = timezone(timedelta(hours=7))
today = datetime.now(TH).date()
iso = lambda n: (today - timedelta(days=n)).isoformat()  # noqa: E731
A, B, C, X = "90961", "90962", "90963", "90964"
ALL = [A, B, C, X]
conn = pgshim.connect()
cur = conn.cursor()
for s in cr.SQL:
    cur.execute(s)
conn.commit()


def wipe():
    for t in cr.TABLES.values():
        cur.execute(f"DELETE FROM {t} WHERE hn = ANY(%s)", (ALL,))
    cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", (ALL,))
    conn.commit()


wipe()
for hn, act in ((A, True), (B, True), (C, True), (X, False)):
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active) VALUES (%s,%s,%s)", (hn, f"ทดสอบ <{hn}>", act))
cur.execute("SELECT COUNT(*) FROM hd_sessions"); sess_before = cur.fetchone()[0]
cur.execute("SELECT md5(string_agg(hn || COALESCE(patient_name,'') || is_active::text || COALESCE(updated_at::text,''), '|' ORDER BY hn)) FROM hd_patient_mapping")
map_before = cur.fetchone()[0]
conn.commit()

SET = {}
bp.get_setting_value = lambda k, d="": SET.get(k, d)
sent = []
app = Flask(__name__, template_folder="../hd_module/templates")
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
app.config["LINE_PUSH_FN"] = lambda to, msg: sent.append(msg) or True
bp.push_nurse_group = lambda *a, **k: sent.append("group") or {"sent": True}
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


c = app.test_client()
with app.app_context():
    N = {"Authorization": "Bearer " + create_token(2, "nurse1", "nurse")}
    P = {"Authorization": "Bearer " + create_token(1, "doc1", "physician")}
    AUD = {"Authorization": "Bearer " + create_token(3, "aud1", "auditor")}
R = "/hd/api/v1/registers/"


def count(t):
    cur.execute(f"SELECT COUNT(*) FROM {t} WHERE hn = ANY(%s)", (ALL,))
    n = cur.fetchone()[0]
    conn.commit()
    return n


# ── รอบ 1: สวิตช์ปิด (ค่าเริ่มต้น) ──
check("ปิด: สถานะ = ปิดทั้ง 3", c.get(R + "status", headers=N).get_json() == {"vaccines": False, "infections": False, "transplant": False})
codes = [c.get(R + k, headers=N).status_code for k in ("vaccines", "infections", "transplant")]
codes += [c.post(R + k, headers=N, json={"hn": A}).status_code for k in ("vaccines", "infections", "catheters", "transplant")]
codes += [c.post(R + "catheters/1/remove", headers=N, json={}).status_code, c.post(R + "vaccines/1/hide", headers=P, json={}).status_code]
check("ปิด: ทุกทางตอบ 404 ปิดใช้งาน", codes == [404] * 9, codes)
check("ปิด: ไม่มีแถวใหม่", sum(count(t) for t in cr.TABLES.values()) == 0)
check("ไม่ล็อกอิน / auditor → เข้าไม่ได้", c.get(R + "vaccines").status_code == 401 and c.get(R + "vaccines", headers=AUD).status_code == 403)

# ── รอบ 2: เปิด 💉 วัคซีน อย่างเดียว ──
SET["vaccine_register"] = "on"
check("เปิดวัคซีน: อีก 2 ทะเบียนยังปิด", c.get(R + "infections", headers=N).status_code == 404 and c.get(R + "transplant", headers=N).status_code == 404)
r = c.post(R + "vaccines", headers=N, json={"hn": A, "vaccine": "influenza", "given_date": iso(400)})
check("บันทึกไข้หวัดใหญ่ 400 วันก่อน", r.status_code == 200 and r.get_json().get("ok"), r.get_json())
r = c.post(R + "vaccines", headers=N, json={"hn": A, "vaccine": "hbv", "dose_no": "1", "given_date": iso(20), "next_due": (today + timedelta(days=10)).isoformat(), "place": "รพ.ระนอง"})
hbv_id = r.get_json().get("id")
check("บันทึกตับอักเสบบี เข็ม 1 + วันครบกำหนด", r.status_code == 200 and hbv_id)
check("HN ไม่มีในทะเบียน → 404", c.post(R + "vaccines", headers=N, json={"hn": "nope", "vaccine": "hbv", "given_date": iso(1)}).status_code == 404)
check("วันที่อนาคต → 400", c.post(R + "vaccines", headers=N, json={"hn": A, "vaccine": "hbv", "given_date": (today + timedelta(days=2)).isoformat()}).status_code == 400)
check("ชนิดวัคซีนผิด → 400", c.post(R + "vaccines", headers=N, json={"hn": A, "vaccine": "'; DROP", "given_date": iso(1)}).status_code == 400)
d = c.get(R + "vaccines", headers=N).get_json()
rows = {x["hn"]: x for x in d["rows"] if x["hn"] in ALL}
a = rows.get(A, {})
check("รายชื่อ = ผู้ป่วย active เท่านั้น", set(rows) == {A, B, C}, set(rows))
check("A: ไข้หวัดใหญ่เลยกำหนด (1 ปี) · ตับอักเสบบีใกล้ครบ", a["status"]["influenza"]["state"] == "overdue" and a["status"]["hbv"]["state"] == "soon" and a["worst"] == "overdue", a.get("status"))
check("B: ยังไม่มีประวัติ", rows[B]["worst"] == "none" and rows[B]["records"] == [])
check("พยาบาลซ่อนไม่ได้ (403)", c.post(R + f"vaccines/{hbv_id}/hide", headers=N, json={}).status_code == 403)
check("แพทย์ซ่อนได้ · ซ่อนซ้ำ = 404", c.post(R + f"vaccines/{hbv_id}/hide", headers=P, json={}).status_code == 200 and c.post(R + f"vaccines/{hbv_id}/hide", headers=P, json={}).status_code == 404)
a2 = {x["hn"]: x for x in c.get(R + "vaccines", headers=N).get_json()["rows"]}[A]
cur.execute("SELECT hidden, hidden_by FROM hd_vaccinations WHERE id = %s", (hbv_id,)); hrow = cur.fetchone(); conn.commit()
check("ซ่อนแล้ว: ไม่แสดง ไม่นับ แต่แถวยังอยู่ในฐานข้อมูล", "hbv" not in a2["status"] and len(a2["records"]) == 1 and hrow == (True, "doc1"), (a2["status"], hrow))

# ── รอบ 3: เปิด 🦠 ติดเชื้อเส้นฟอก ──
SET["access_infection_log"] = "on"
d0 = c.get(R + "infections", headers=N).get_json()
base_days, base_bsi = d0["summary"]["catheter_days"], d0["summary"]["catheter_bsi"]
r = c.post(R + "catheters", headers=N, json={"hn": B, "cath_type": "tunneled", "site": "Rt IJV", "inserted_date": iso(99)})
cath_b = r.get_json().get("id")
r2 = c.post(R + "catheters", headers=N, json={"hn": C, "cath_type": "nontunneled", "inserted_date": iso(29), "removed_date": iso(20)})
check("บันทึกสาย 2 ราย", r.status_code == 200 and r2.status_code == 200, (r.get_json(), r2.get_json()))
check("ถอดก่อนใส่ → 400", c.post(R + "catheters", headers=N, json={"hn": C, "cath_type": "tunneled", "inserted_date": iso(5), "removed_date": iso(9)}).status_code == 400)
for body in ({"hn": B, "event_date": iso(10), "access_type": "tunneled", "infection_type": "bacteremia", "culture_done": "1", "organism": "S. aureus", "outcome": "admitted"},
             {"hn": B, "event_date": iso(50), "access_type": "tunneled", "infection_type": "exit_site"},
             {"hn": A, "event_date": iso(5), "access_type": "avf", "infection_type": "local"},
             {"hn": B, "event_date": iso(500), "access_type": "tunneled", "infection_type": "bacteremia"}):
    assert c.post(R + "infections", headers=N, json=body).status_code == 200
d = c.get(R + "infections", headers=N).get_json()
s = d["summary"]
check("วันใส่สาย = 100 + 10 (นับวันต้น–ปลาย)", s["catheter_days"] - base_days == 110, s["catheter_days"] - base_days)
check("นับเฉพาะติดเชื้อในกระแสเลือดจากสาย ในช่วง 12 เดือน", s["catheter_bsi"] - base_bsi == 1, s)
check("อัตราต่อ 1,000 วันใส่สาย ตรงสูตร", s["bsi_rate_per_1000"] == round(s["catheter_bsi"] * 1000.0 / s["catheter_days"], 2), s)
mine = [e for e in d["events"] if e["hn"] in ALL]
check("เหตุการณ์เกิน 12 เดือนไม่อยู่ในช่วง · AVF นับเป็นเหตุการณ์แต่ไม่เข้าอัตราสาย", len(mine) == 3 and sum(1 for e in mine if e["access_type"] == "avf") == 1, len(mine))
check("ถอดสาย: วันที่ก่อนวันใส่ → 400", c.post(R + f"catheters/{cath_b}/remove", headers=N, json={"removed_date": iso(200)}).status_code == 400)
check("ถอดสาย: สำเร็จ · ถอดซ้ำ → 400", c.post(R + f"catheters/{cath_b}/remove", headers=N, json={"removed_date": iso(0), "removal_reason": "ใช้ AVF ได้"}).status_code == 200
      and c.post(R + f"catheters/{cath_b}/remove", headers=N, json={"removed_date": iso(0)}).status_code == 400)
cb = [x for x in c.get(R + "infections", headers=N).get_json()["catheters"] if x["id"] == cath_b][0]
check("สายที่ถอดแล้ว: มีวันถอด + จำนวนวัน 100", cb["removed_date"] == iso(0) and cb["days"] == 100, cb)

# ── รอบ 4: เปิด 🫘 รอปลูกถ่ายไต ──
SET["transplant_register"] = "on"
assert c.post(R + "transplant", headers=N, json={"hn": A, "status": "evaluating"}).status_code == 200
r = c.post(R + "transplant", headers=N, json={"hn": A, "status": "listed_active", "center": "ศูนย์ ก", "listed_date": iso(30), "last_serum_date": iso(100),
                                              "next_serum_due": iso(8), "next_review_due": (today + timedelta(days=200)).isoformat()})
check("เปลี่ยนสถานะ A: ประเมิน → ขึ้นทะเบียน", r.status_code == 200, r.get_json())
assert c.post(R + "transplant", headers=N, json={"hn": B, "status": "not_candidate", "next_serum_due": iso(8)}).status_code == 200
d = c.get(R + "transplant", headers=N).get_json()
rows = {x["hn"]: x for x in d["rows"] if x["hn"] in ALL}
check("A: แสดงสถานะล่าสุด + ส่งเลือดเลยกำหนด", rows[A]["status"] == "listed_active" and rows[A]["serum_state"] == "overdue" and rows[A]["review_state"] == "ok", rows[A])
check("B: ไม่เหมาะสม → ไม่เตือนครบกำหนด · C: ยังไม่ระบุ", rows[B]["serum_state"] == "none" and rows[C]["status"] is None, (rows[B], rows[C]))
check("ประวัติสถานะเดิมยังอยู่ (2 แถวของ A)", count("hd_transplant_status") == 3)
check("สถานะผิด → 400", c.post(R + "transplant", headers=N, json={"hn": A, "status": "x"}).status_code == 400)

# ── ผลข้างเคียง ──
cur.execute("SELECT COUNT(*) FROM hd_sessions"); sess_after = cur.fetchone()[0]
cur.execute("SELECT md5(string_agg(hn || COALESCE(patient_name,'') || is_active::text || COALESCE(updated_at::text,''), '|' ORDER BY hn)) FROM hd_patient_mapping")
check("ไม่แตะรอบฟอกและทะเบียนผู้ป่วย", sess_after == sess_before and cur.fetchone()[0] == map_before)
conn.commit()
check("ไม่ส่ง LINE ใด ๆ", not sent, sent)
SET.clear()
check("ปิดสวิตช์กลับ: ทุกทาง 404 อีกครั้ง · ข้อมูลยังอยู่", [c.get(R + k, headers=N).status_code for k in ("vaccines", "infections", "transplant")] == [404] * 3 and count("hd_vaccinations") == 2)
wipe()
print("\nRESULT:", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
