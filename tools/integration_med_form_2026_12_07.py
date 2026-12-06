"""7 ธ.ค. 2569 — 💊 Lab→Order → รายการยา (ชุด 1–3) — PG จริง + Flask จริง · ข้อมูลสมมติ ไม่มีข้อมูลผู้ป่วยจริง"""
import os
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ["DATABASE_URL"] = "local"
from flask import Flask  # noqa: E402

from hd_module import blueprint as bp  # noqa: E402
from hd_module import lab_autopilot as lap  # noqa: E402
from hd_module import med_form as mf  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

P1, P2 = "90951", "90952"
HNS = [P1, P2]
KEYS = [mf.SWITCH, "ap_sync_orders", "order_ack"]
conn = pgshim.connect()
cur = conn.cursor()
cur.execute(lap.CREATE_SQL)
for q in mf.SQL:
    cur.execute(q)
conn.commit()
T = bp._thai_today()
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def wipe():
    ids = "(SELECT id FROM hd_patient_mapping WHERE hn = ANY(%s))"
    for sql in (f"DELETE FROM hd_lab_proposals WHERE patient_id IN {ids}", f"DELETE FROM hd_medication_orders WHERE patient_id IN {ids}",
                "DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)"):
        try:
            cur.execute(sql, (HNS,))
            conn.commit()
        except Exception:  # noqa: BLE001
            conn.rollback()
    cur.execute("DELETE FROM hd_settings WHERE key = ANY(%s)", (KEYS,))
    conn.commit()


def setting(key, value):
    cur.execute("DELETE FROM hd_settings WHERE key = %s", (key,))
    if value is not None:
        cur.execute("INSERT INTO hd_settings (key, value) VALUES (%s, %s)", (key, value))
    conn.commit()
    try:
        bp._settings_cache.clear()
    except Exception:  # noqa: BLE001
        pass


wipe()
pid = {}
for hn in HNS:
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active, dry_weight) VALUES (%s,%s,TRUE,60) RETURNING id", (hn, "ทดสอบ " + hn))
    pid[hn] = cur.fetchone()[0]


def med(hn, name, cat, dose, route, freq):
    cur.execute("""INSERT INTO hd_medication_orders (patient_id, drug_name, drug_category, dose, route, frequency, is_active, verify_status)
                   VALUES (%s,%s,%s,%s,%s,%s,TRUE,'confirmed') RETURNING id""", (pid[hn], name, cat, dose, route, freq))
    return cur.fetchone()[0]


FE = med(P1, "Ferrous fumarate", "iron", "200 mg", "PO", "1x3 pc")
CALC = med(P1, "Calcitriol", "vitd", "0.25 mcg", "PO", "หลังฟอก")
CACO3 = med(P1, "CaCO3", "binder", "1 tab", "PO", "tid")
OTHER = med(P2, "Venofer", "iron", "100 mg", "IV", "ทุกรอบฟอก")
day = [0]


def prop(hn, domain, action, proposed):
    day[0] += 1
    cur.execute("""INSERT INTO hd_lab_proposals (patient_id, hn, domain, lab_date, trigger_text, action, proposed, rationale, status)
                   VALUES (%s,%s,%s,%s,'ทดสอบ',%s,%s,'เหตุผลทดสอบ','pending') RETURNING id""",
                (pid[hn], hn, domain, T - timedelta(days=day[0]), action, proposed))
    i = cur.fetchone()[0]
    conn.commit()
    return i


conn.commit()


def rows(hn, active_only=True):
    cur.execute("""SELECT id, drug_name, dose, route, frequency, is_active, verify_status, course_end, recheck_date, recheck_note, notes, stop_reason
                   FROM hd_medication_orders WHERE patient_id = %s ORDER BY id""", (pid[hn],))
    out = [dict(zip(("id", "drug", "dose", "route", "freq", "active", "vs", "course_end", "recheck", "recheck_note", "notes", "stop"), r)) for r in cur.fetchall()]
    conn.commit()
    return [r for r in out if r["active"]] if active_only else out


def by_id(hn, i):
    return [r for r in rows(hn, False) if r["id"] == i][0]


def pstatus(i):
    cur.execute("SELECT status, proposed FROM hd_lab_proposals WHERE id = %s", (i,))
    r = cur.fetchone()
    conn.commit()
    return r


app = Flask(__name__, template_folder=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hd_module", "templates"))
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
app.register_blueprint(bp.hd_web, url_prefix="/hd")
sent = []
bp.push_nurse_group = lambda m, fallback_recipients=True: (sent.append(m) or {"sent": True})
c = app.test_client()
with app.app_context():
    DOC = {"Authorization": "Bearer " + create_token(1, "doc1", "physician")}
    NUR = {"Authorization": "Bearer " + create_token(2, "nurse1", "nurse")}


def decide(i, body, h=DOC):
    with app.app_context():
        return c.post(f"/hd/api/v1/lab-ap/proposals/{i}/decide", json=dict({"decision": "approve"}, **body), headers=h)


setting("ap_sync_orders", "on")

# ══ ชุด 1 — สวิตช์ฟอร์มปิด (ค่าเริ่มต้น): ทางเดิม แต่ไม่เขียนทับยาคนละตัว
p_iron = prop(P1, "iron", "iron_iv", "Iron sucrose 100 mg IV หลังฟอก × 5 ครั้งติดต่อกัน")
r = decide(p_iron, {"proposed": "Venofer 100 mg iv ทุก 1 week ติดต่อกัน 3เดือน", "note": "F/U Iron profile 3เดือน",
                    "med": {"mode": "update", "order_id": FE, "drug_name": "X", "dose": "1", "route": "IV", "frequency": "x"}})
fe = by_id(P1, FE)
new = [x for x in rows(P1) if x["drug"] == "Venofer"]
check("ชุด 1: สั่ง Venofer IV → เหล็กชนิดกินเดิมไม่ถูกแตะ (เดิม: ถูกแก้ขนาด)", r.status_code == 200 and (fe["drug"], fe["dose"], fe["freq"]) == ("Ferrous fumarate", "200 mg", "1x3 pc"), fe)
check("ชุด 1: ได้ร่าง Venofer แถวใหม่ (รอยืนยัน) ทาง IV", len(new) == 1 and (new[0]["dose"], new[0]["route"], new[0]["vs"]) == ("100 mg", "IV", "pending"), new)
check("สวิตช์ปิด: ส่ง med มาก็ไม่ถูกใช้ (ทางเดิมล้วน)", fe["drug"] != "X" and r.get_json().get("orders", {}).get("form") is None, r.get_json().get("orders"))
VEN = new[0]["id"]
p_d2 = prop(P1, "vitd", "vitd_supp", "Vitamin D2 20,000 IU สัปดาห์ละครั้ง × 8 สัปดาห์ แล้วตรวจซ้ำ")
r = c.get(f"/hd/api/v1/lab-ap/proposals/{p_d2}/med-form", headers=DOC)
check("สวิตช์ปิด: ฟอร์มไม่ทำงาน (enabled=false)", r.get_json() == {"enabled": False, "is_med": False}, r.get_json())
r = c.get("/hd/api/v1/lab-ap/proposals?status=pending", headers=DOC)
check("สวิตช์ปิด: หน้าเว็บได้ med_form=false → ปุ่มอนุมัติทำงานแบบเดิม", r.get_json().get("med_form") is False)

# ══ ชุด 2 — เปิดสวิตช์ฟอร์ม
setting(mf.SWITCH, "on")
r = c.get(f"/hd/api/v1/lab-ap/proposals/{p_d2}/med-form?proposed=" + "เพิ่มVitamin D2 2 cap oralทุกวันจันทร์", headers=DOC)
j = r.get_json()
check("ฟอร์ม D2: เติมจากข้อความของแพทย์ถูกต้อง", j["enabled"] and j["is_med"] and (j["suggest"]["drug_name"], j["suggest"]["dose"], j["suggest"]["route"], j["suggest"]["frequency"])
      == ("Vitamin D2", "2 cap", "PO", "ทุกวันจันทร์"), j.get("suggest"))
check("ฟอร์ม D2: เห็น calcitriol เดิม แต่แนะนำ 'เพิ่มยาใหม่' (คนละตัวยา)", j["default_mode"] == "new" and [x["drug"] for x in j["rows"]] == ["Calcitriol"], (j["default_mode"], j["rows"]))
r = c.get(f"/hd/api/v1/lab-ap/proposals/{p_d2}/med-form", headers=NUR)
check("ฟอร์ม: พยาบาลเปิดไม่ได้ (403)", r.status_code == 403)

n0 = len(rows(P1, False))
r = decide(p_d2, {"proposed": "เพิ่มVitamin D2 2 cap oralทุกวันจันทร์", "med": {"mode": "new", "drug_name": "Vitamin D2", "dose": "", "route": "PO", "frequency": "ทุกวันจันทร์"}})
check("ฟอร์มไม่ครบ (ไม่มีขนาด) → 400 · ข้อเสนอยังรออนุมัติ · ไม่เขียนอะไร", r.status_code == 400 and r.get_json().get("code") == "med_form"
      and pstatus(p_d2)[0] == "pending" and len(rows(P1, False)) == n0, (r.get_json(), pstatus(p_d2)))
r = decide(p_d2, {"med": {"mode": "new", "drug_name": "Vitamin D2", "dose": "x" * 51, "route": "PO", "frequency": "ทุกวันจันทร์"}})
check("ข้อความยาวเกินช่อง → 400 ให้แพทย์ย่อเอง (ไม่ตัดเงียบ ๆ)", r.status_code == 400 and "ยาวเกิน" in r.get_json()["error"] and len(rows(P1, False)) == n0, r.get_json())
sent.clear()
r = decide(p_d2, {"proposed": "เพิ่มVitamin D2 2 cap oralทุกวันจันทร์", "note": "พยาบาลแจ้งคนไข้ด้วยครับ",
                  "med": {"mode": "new", "drug_name": "Vitamin D2", "dose": "2 cap", "route": "PO", "frequency": "ทุกวันจันทร์", "course_weeks": 8,
                          "recheck_weeks": 8, "recheck_note": "25-OH vitamin D"}})
j = r.get_json()
d2 = [x for x in rows(P1) if x["drug"] == "Vitamin D2"]
calc = by_id(P1, CALC)
check("ยืนยันฟอร์ม D2: ลงยาใหม่ตรงทุกช่อง · เป็นรายการจริง (ไม่ต้องยืนยันซ้ำ)", r.status_code == 200 and len(d2) == 1
      and (d2[0]["dose"], d2[0]["route"], d2[0]["freq"], d2[0]["vs"]) == ("2 cap", "PO", "ทุกวันจันทร์", "confirmed"), d2)
check("ยืนยันฟอร์ม D2: วันครบคอร์ส/นัดตรวจซ้ำ = วันนี้ + 8 สัปดาห์", d2[0]["course_end"] == T + timedelta(weeks=8) and d2[0]["recheck"] == T + timedelta(weeks=8)
      and d2[0]["recheck_note"] == "25-OH vitamin D", (d2[0]["course_end"], d2[0]["recheck"]))
check("ยืนยันฟอร์ม D2: calcitriol เดิมไม่ถูกแตะ", (calc["dose"], calc["freq"], calc["active"]) == ("0.25 mcg", "หลังฟอก", True), calc)
check("ยืนยันฟอร์ม D2: ข้อเสนออนุมัติ + เก็บข้อความคำสั่งของแพทย์", pstatus(p_d2) == ("approved", "เพิ่มVitamin D2 2 cap oralทุกวันจันทร์"), pstatus(p_d2))
check("ยืนยันฟอร์ม D2: พยาบาลได้ข้อความคำสั่ง + บรรทัดยาเดียวกับที่ลงจริง + หมายเหตุ", len(sent) == 1 and "เพิ่มVitamin D2 2 cap oralทุกวันจันทร์" in sent[0]
      and "💊 ยาใหม่: Vitamin D2 2 cap PO ทุกวันจันทร์ · 8 สัปดาห์" in sent[0] and "พยาบาลแจ้งคนไข้ด้วยครับ" in sent[0], sent)
check("ยืนยันฟอร์ม D2: ตอบกลับบอกสิ่งที่ลง", j["orders"]["form"] is True and "เพิ่มยาใหม่ → Vitamin D2 2 cap PO ทุกวันจันทร์" in j["orders"]["done"], j.get("orders"))

# ── แก้ยาเดิมตัวที่เลือก
p_b = prop(P1, "mbd", "binder_up", "เริ่ม/เพิ่ม phosphate binder (เช่น CaCO3 1 g tid กับอาหาร)")
r = c.get(f"/hd/api/v1/lab-ap/proposals/{p_b}/med-form?proposed=" + "CaCO3 (1.5) 1 tab tid pc", headers=DOC)
j = r.get_json()
check("ฟอร์ม CaCO3: ตรงตัวยาเดิมแถวเดียว → แนะนำ 'แก้ยาเดิม' แถวนั้น", j["default_mode"] == "update" and j["default_order_id"] == CACO3 and j["suggest"]["drug_name"] == "CaCO3 (1.5)", j)
r = decide(p_b, {"proposed": "CaCO3 (1.5) 1 tab tid pc", "med": {"mode": "update", "order_id": OTHER, "drug_name": "CaCO3 (1.5)", "dose": "1 tab", "route": "PO", "frequency": "tid pc"}})
check("เลือกแก้แถวของผู้ป่วยคนอื่น → 400 ไม่เขียน", r.status_code == 400 and pstatus(p_b)[0] == "pending" and by_id(P2, OTHER)["drug"] == "Venofer", r.get_json())
n1 = len(rows(P1, False))
sent.clear()
r = decide(p_b, {"proposed": "CaCO3 (1.5) 1 tab tid pc", "med": {"mode": "update", "order_id": CACO3, "drug_name": "CaCO3 (1.5)", "dose": "1 tab", "route": "PO", "frequency": "tid pc"}})
ca = by_id(P1, CACO3)
check("ยืนยันแก้ยาเดิม: แถวเดิมเปลี่ยนตรงทุกช่อง · ไม่เพิ่มแถว · เก็บค่าเดิมในหมายเหตุ", r.status_code == 200 and (ca["drug"], ca["dose"], ca["route"], ca["freq"]) == ("CaCO3 (1.5)", "1 tab", "PO", "tid pc")
      and len(rows(P1, False)) == n1 and "เดิม: CaCO3 1 tab PO tid" in ca["notes"], ca)
check("ยืนยันแก้ยาเดิม: พยาบาลเห็นทั้งค่าใหม่และค่าเดิม", "💊 ปรับยา: CaCO3 (1.5) 1 tab PO tid pc" in sent[0] and "(เดิม: CaCO3 1 tab PO tid)" in sent[0], sent)

# ── ทบทวน Ca (เดิมไม่เชื่อมรายการยา) → ลงยาได้
p_ca = prop(P2, "mbd", "ca_review", "ทบทวน calcium / active vitamin D (แคลเซียมต่ำ)")
r = c.get(f"/hd/api/v1/lab-ap/proposals/{p_ca}/med-form", headers=DOC)
j = r.get_json()
check("ฟอร์ม ทบทวน Ca: ข้อความอ่านไม่ออก → เว้นช่องว่างให้แพทย์กรอก (ไม่เดา)", j["is_med"] and j["suggest"]["drug_name"] == "" and j["default_mode"] == "new", j.get("suggest"))
r = decide(p_ca, {"proposed": "เริ่ม CaCO3 (1.5) 1 tab tid pc", "med": {"mode": "new", "drug_name": "CaCO3 (1.5)", "dose": "1 tab", "route": "PO", "frequency": "tid pc",
                                                                   "recheck_weeks": 4, "recheck_note": "Ca/P"}})
x = [z for z in rows(P2) if z["drug"] == "CaCO3 (1.5)"]
check("ยืนยัน ทบทวน Ca: CaCO3 เข้ารายการยา (เดิมการ์ดนี้ไม่เชื่อม) · ไม่กำหนดคอร์ส = ต่อเนื่อง", r.status_code == 200 and len(x) == 1 and x[0]["course_end"] is None
      and x[0]["recheck"] == T + timedelta(weeks=4), x)

# ── งดเหล็ก: เลือกหยุดเฉพาะแถวที่ติ๊ก
p_h = prop(P1, "iron", "iron_hold", "งดเหล็ก IV จนกว่าจะตรวจซ้ำ")
r = c.get(f"/hd/api/v1/lab-ap/proposals/{p_h}/med-form", headers=DOC)
j = r.get_json()
check("ฟอร์ม งดเหล็ก: ติ๊กหยุดให้เฉพาะเหล็ก IV (ไม่ติ๊กเหล็กกิน) · ไม่ลงยาใหม่", j["default_mode"] == "none" and j["default_stop_ids"] == [VEN], (j["default_mode"], j["default_stop_ids"]))
sent.clear()
r = decide(p_h, {"med": {"mode": "none", "stop_ids": [VEN]}})
check("ยืนยัน งดเหล็ก: Venofer ถูกปิดพร้อมเหตุผล · เหล็กกินยังใช้อยู่ · พยาบาลได้บรรทัดหยุดยา", r.status_code == 200 and by_id(P1, VEN)["active"] is False
      and "แพทย์สั่งหยุด" in by_id(P1, VEN)["stop"] and by_id(P1, FE)["active"] is True and "⛔ หยุดยา: Venofer 100 mg IV" in sent[0], (by_id(P1, VEN), sent))
p_h2 = prop(P1, "iron", "iron_hold", "งดเหล็ก IV จนกว่าจะตรวจซ้ำ")
r = decide(p_h2, {"med": {"mode": "none", "stop_ids": [VEN]}})
check("หยุดยาที่ปิดไปแล้ว → 400 ไม่อนุมัติ (ให้เปิดฟอร์มใหม่)", r.status_code == 400 and pstatus(p_h2)[0] == "pending", r.get_json())
n2 = len(rows(P1, False))
r = decide(p_h2, {"med": {"mode": "none"}})
check("เลือก 'ไม่ลงรายการยา': อนุมัติ + ส่งพยาบาล แต่รายการยาไม่เปลี่ยน", r.status_code == 200 and len(rows(P1, False)) == n2 and "ไม่ลงรายการยา" in r.get_json()["orders"]["done"], r.get_json())

# ── คำสั่งที่ไม่ใช่ยา / อนุมัติทาง LINE = ทางเดิม
p_v = prop(P2, "hbv", "hbv_booster", "HBV vaccine booster 40 mcg IM 1 เข็ม")
n3 = len(rows(P2, False))
r = decide(p_v, {"med": {"mode": "new", "drug_name": "X", "dose": "1", "route": "IM", "frequency": "x"}})
check("คำสั่งที่ไม่ใช่ยาประจำ (HBV booster): ไม่มีฟอร์ม ไม่ลงรายการยา", r.status_code == 200 and len(rows(P2, False)) == n3)
p_l = prop(P2, "iron", "iron_iv", "Iron sucrose 100 mg IV หลังฟอก × 5 ครั้งติดต่อกัน")
with app.app_context():
    msg = bp.lab_ap_line_command(f"อนุมัติแล็บ {p_l}", "หมอ (LINE)")
ven2 = by_id(P2, OTHER)
check("อนุมัติทาง LINE (ไม่มีฟอร์ม): ทางเดิม — ตรงตัวยาเดียวกันแถวเดียวจึงแก้ขนาด/ความถี่", msg and msg.startswith("✅") and (ven2["dose"], ven2["freq"]) == ("100 mg", "หลังฟอก × 5 ครั้ง"), (msg, ven2))

# ══ ชุด 3 — ถึงกำหนดทบทวน
r = c.get("/hd/api/v1/med-reviews", headers=NUR)
mine = [i for i in r.get_json()["items"] if i["hn"] in HNS]
check("ยังไม่ถึงกำหนด (อีก 4–8 สัปดาห์) → ไม่ขึ้นรายการ", r.status_code == 200 and mine == [], mine)
D2 = d2[0]["id"]
cur.execute("UPDATE hd_medication_orders SET course_end = %s, recheck_date = %s WHERE id = %s", (T - timedelta(days=2), T + timedelta(days=3), D2))
conn.commit()
r = c.get("/hd/api/v1/med-reviews", headers=NUR)
mine = [i for i in r.get_json()["items"] if i["hn"] in HNS]
check("ครบคอร์ส (เลยมา 2 วัน) + นัดตรวจซ้ำ (อีก 3 วัน) → ขึ้นรายการ พร้อมจำนวนวัน", len(mine) == 1 and mine[0]["id"] == D2 and mine[0]["course_days"] == -2
      and mine[0]["recheck_days"] == 3 and mine[0]["drug"] == "Vitamin D2 2 cap PO ทุกวันจันทร์", mine)
check("ถึงกำหนดแล้ว ยายังใช้อยู่ — ระบบไม่หยุดยาเอง", by_id(P1, D2)["active"] is True)
r = c.post(f"/hd/api/v1/med-reviews/{D2}", json={"action": "stop"}, headers=NUR)
check("ตัดสินเมื่อถึงกำหนด: พยาบาลทำไม่ได้ (403)", r.status_code == 403 and by_id(P1, D2)["active"] is True)
r = c.post(f"/hd/api/v1/med-reviews/{D2}", json={"action": "extend"}, headers=DOC)
check("ให้ต่อ แต่ไม่ระบุสัปดาห์ → 400", r.status_code == 400)
r = c.post(f"/hd/api/v1/med-reviews/{D2}", json={"action": "extend", "weeks": 4}, headers=DOC)
check("ให้ต่ออีก 4 สัปดาห์ → วันครบคอร์สใหม่ = วันนี้ + 4 สัปดาห์", r.status_code == 200 and by_id(P1, D2)["course_end"] == T + timedelta(weeks=4), by_id(P1, D2)["course_end"])
r = c.post(f"/hd/api/v1/med-reviews/{D2}", json={"action": "recheck_snooze", "weeks": 2}, headers=DOC)
check("เลื่อนนัดตรวจซ้ำ 2 สัปดาห์", r.status_code == 200 and by_id(P1, D2)["recheck"] == T + timedelta(days=3) + timedelta(weeks=2), by_id(P1, D2)["recheck"])
r = c.post(f"/hd/api/v1/med-reviews/{D2}", json={"action": "recheck_done"}, headers=DOC)
check("ตรวจซ้ำแล้ว → นัดหายจากรายการ ยายังใช้อยู่", r.status_code == 200 and by_id(P1, D2)["recheck"] is None and by_id(P1, D2)["active"] is True)
cur.execute("UPDATE hd_medication_orders SET course_end = %s WHERE id = %s", (T, D2))
conn.commit()
r = c.post(f"/hd/api/v1/med-reviews/{D2}", json={"action": "ongoing"}, headers=DOC)
check("ให้ต่อเนื่อง → ไม่มีวันครบคอร์ส ยายังใช้อยู่", r.status_code == 200 and by_id(P1, D2)["course_end"] is None and by_id(P1, D2)["active"] is True)
cur.execute("UPDATE hd_medication_orders SET course_end = %s WHERE id = %s", (T, D2))
conn.commit()
r = c.post(f"/hd/api/v1/med-reviews/{D2}", json={"action": "stop"}, headers=DOC)
check("หยุดยา (ครบคอร์ส) → ปิดแถวพร้อมเหตุผล (ไม่ลบ)", r.status_code == 200 and by_id(P1, D2)["active"] is False and "ครบคอร์ส" in by_id(P1, D2)["stop"], by_id(P1, D2))
r = c.post(f"/hd/api/v1/med-reviews/{D2}", json={"action": "stop"}, headers=DOC)
check("ตัดสินซ้ำกับยาที่หยุดแล้ว → 400", r.status_code == 400)

# ── ของเดิมยังเปิดได้
for path in ("/hd/esa", "/hd/settings"):
    r = c.get(path)
    check(f"หน้า {path} เปิดได้", r.status_code == 200, r.status_code)
r = c.get(f"/hd/api/v1/patients/{P1}/medications", headers=NUR)
check("หน้ารายการยาของผู้ป่วย (API เดิม) ยังอ่านได้หลังเพิ่มคอลัมน์", r.status_code == 200, r.status_code)

if "--keep" not in sys.argv:
    wipe()
print("\nผลรวม:", "ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
