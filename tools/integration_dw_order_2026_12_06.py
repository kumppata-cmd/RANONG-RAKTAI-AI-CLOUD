"""6 ธ.ค. 2569 — 🎯 แพทย์สั่งปรับ Dry weight → พยาบาลยืนยันที่หน้าเริ่มฟอก — PG จริง + Flask จริง · ข้อมูลสมมติ ไม่มีข้อมูลผู้ป่วยจริง"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
from flask import Flask  # noqa: E402

from hd_module import blueprint as bp  # noqa: E402
from hd_module import dw_autopilot  # noqa: E402
from hd_module import dw_order as dwo  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

P1, P2, P3 = "90961", "90962", "90963"
HNS = [P1, P2, P3]
KEYS = [dwo.SWITCH, "alert_recipients", "order_ack"]
conn = pgshim.connect()
cur = conn.cursor()
for q in dwo.SQL:
    cur.execute(q)
cur.execute(dw_autopilot.CREATE_SQL)
conn.commit()
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def wipe():
    ids = "(SELECT id FROM hd_patient_mapping WHERE hn = ANY(%s))"
    for sql in ("DELETE FROM hd_dw_orders WHERE hn = ANY(%s)", f"DELETE FROM hd_dw_proposals WHERE patient_id IN {ids}",
                f"DELETE FROM hd_prescriptions WHERE patient_id IN {ids}", f"DELETE FROM hd_sessions WHERE patient_id IN {ids}",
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
for hn, dw in ((P1, 62.0), (P2, 70.0), (P3, 55.0)):
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active, dry_weight, schedule_days) VALUES (%s,%s,TRUE,%s,'จ,พ,ศ') RETURNING id",
                (hn, "ทดสอบ " + hn, dw))
    pid[hn] = cur.fetchone()[0]
    cur.execute("INSERT INTO hd_prescriptions (patient_id, dry_weight_target, effective_date, is_active) VALUES (%s,%s,CURRENT_DATE,TRUE)", (pid[hn], dw))
conn.commit()


def dw(hn):
    cur.execute("SELECT p.dry_weight, (SELECT dry_weight_target FROM hd_prescriptions r WHERE r.patient_id = p.id AND r.is_active LIMIT 1) FROM hd_patient_mapping p WHERE hn = %s", (hn,))
    r = cur.fetchone()
    conn.commit()
    return (float(r[0]) if r[0] is not None else None, float(r[1]) if r[1] is not None else None)


def orders(hn):
    cur.execute("SELECT status FROM hd_dw_orders WHERE hn = %s ORDER BY id", (hn,))
    r = [x[0] for x in cur.fetchall()]
    conn.commit()
    return r


app = Flask(__name__, template_folder=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hd_module", "templates"))
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
app.register_blueprint(bp.hd_web, url_prefix="/hd")
pushed = []
app.config["LINE_PUSH_FN"] = lambda uid, msg: pushed.append((uid, msg))
c = app.test_client()
with app.app_context():
    DOC = {"Authorization": "Bearer " + create_token(1, "doc1", "physician")}
    NUR = {"Authorization": "Bearer " + create_token(2, "nurse1", "nurse")}
    ADM = {"Authorization": "Bearer " + create_token(3, "admin1", "admin")}
BED = [20]


def start(hn, h=NUR, schedule=False):
    BED[0] = 20 + (BED[0] - 19) % 5
    body = {"patient_hn": hn, "bed_number": BED[0], "shift": "morning"}
    if schedule:
        body["schedule_only"] = True
    return c.post("/hd/api/v1/sessions", json=body, headers=h)


def end_all(hn):
    cur.execute("UPDATE hd_sessions SET status = 'cancelled' WHERE patient_id = %s AND status IN ('in_progress','scheduled')", (pid[hn],))
    conn.commit()


# ══ สวิตช์ปิด (ค่าเริ่มต้น) = เหมือนเดิมทุกอย่าง
check("ค่าเริ่มต้น: สวิตช์ปิด", dwo.is_on(bp.get_setting_value) is False)
r = c.post(f"/hd/api/v1/patients/{P1}/edit", json={"dry_weight": 61.5}, headers=DOC)
check("ปิด: แพทย์แก้ DW ที่หน้าแก้ไข → มีผลทันทีเหมือนเดิม ไม่มีคำสั่งค้าง", r.status_code == 200 and "dw_order" not in r.get_json() and dw(P1)[0] == 61.5 and orders(P1) == [], (r.status_code, dw(P1)))
r = c.get(f"/hd/api/v1/dw/orders?hn={P1}", headers=NUR)
check("ปิด: หน้าเริ่มฟอกไม่มีแถบ (enabled=false, order=null)", r.status_code == 200 and r.get_json() == {"enabled": False, "order": None, "text": ""}, r.get_json())
r = start(P1)
check("ปิด: เริ่มฟอกได้ตามปกติ", r.status_code in (200, 201) and r.get_json().get("session_id"), r.get_json())
end_all(P1)
cur.execute("UPDATE hd_patient_mapping SET dry_weight = 62.0 WHERE hn = %s", (P1,))
conn.commit()

# ══ เปิดสวิตช์
setting(dwo.SWITCH, "on")
setting("alert_recipients", "Udoctor1")
r = c.post(f"/hd/api/v1/patients/{P1}/edit", json={"dry_weight": 61.5, "vascular_access": "AVF Lt"}, headers=DOC)
j = r.get_json()
cur.execute("SELECT vascular_access FROM hd_patient_mapping WHERE hn = %s", (P1,))
va = cur.fetchone()[0]
conn.commit()
check("เปิด: แพทย์แก้ DW → เป็นคำสั่งรอยืนยัน · DW เดิมยังอยู่ทั้งทะเบียนและใบสั่งฟอก · ช่องอื่นบันทึกตามปกติ",
      r.status_code == 200 and j.get("dw_order", {}).get("to_dw") == 61.5 and dw(P1) == (62.0, 62.0) and va == "AVF Lt" and "รอพยาบาลยืนยัน" in j.get("message", ""), (j, dw(P1), va))
r = c.post(f"/hd/api/v1/patients/{P1}/edit", json={"dry_weight": 62.0}, headers=DOC)
check("เปิด: ส่งค่าเท่าเดิม → ไม่สร้างคำสั่งใหม่ ไม่พัง", r.status_code == 200 and orders(P1) == ["pending"], (r.status_code, orders(P1)))
r = c.post(f"/hd/api/v1/patients/{P1}/edit", json={"dry_weight": 16.5}, headers=DOC)
check("เปิด: พิมพ์ผิด 16.5 → ปฏิเสธ (นอกช่วง)", r.status_code == 400 and r.get_json().get("code") == "range", r.get_json())
r = c.post(f"/hd/api/v1/patients/{P1}/edit", json={"dry_weight": 58.0}, headers=DOC)
check("เปิด: เปลี่ยนเกิน 2 kg → ให้ยืนยันซ้ำ (ยังไม่สร้างคำสั่ง)", r.status_code == 409 and r.get_json().get("code") == "need_confirm_large" and orders(P1) == ["pending"], r.get_json())
r = c.post(f"/hd/api/v1/patients/{P1}/edit", json={"dry_weight": 59.5, "confirm_large": True}, headers=ADM)
check("เปิด: ยืนยันซ้ำแล้ว → คำสั่งใหม่แทนคำสั่งเดิมที่ค้าง (admin = แพทย์เจ้าของระบบ สั่งได้)", r.status_code == 200 and orders(P1) == ["superseded", "pending"] and dw(P1)[0] == 62.0, (r.get_json(), orders(P1)))
r = c.post(f"/hd/api/v1/patients/{P1}/edit", json={"dry_weight": 61.0}, headers=DOC)
oid = r.get_json()["dw_order"]["id"]
r = c.get(f"/hd/api/v1/dw/orders?hn={P1}", headers=NUR)
j = r.get_json()
check("เปิด: หน้าเริ่มฟอกเห็นคำสั่งล่าสุด + ข้อความแจ้ง (ไม่มีชื่อผู้ป่วย)", j["enabled"] is True and j["order"]["id"] == oid and j["text"] == "แพทย์สั่งปรับ Dry weight 62.0 → 61.0 kg · โดย doc1", j)

# ── ล็อกการเริ่มฟอก
r = start(P1)
j = r.get_json()
check("ล็อก: เริ่มฟอกไม่ได้ (409) + ส่งคำสั่งกลับมาให้หน้าเว็บแสดงแถบ", r.status_code == 409 and j.get("code") == "dw_order_pending" and j["dw_order"]["id"] == oid, j)
cur.execute("SELECT COUNT(*) FROM hd_sessions WHERE patient_id = %s AND status = 'in_progress'", (pid[P1],))
check("ล็อก: ไม่มีรอบฟอกถูกสร้าง", cur.fetchone()[0] == 0)
conn.commit()
r = start(P1, schedule=True)
check("ล็อก: การจองล่วงหน้า (ไม่ใช่การเริ่มฟอก) ยังทำได้", r.status_code in (200, 201), r.get_json())
end_all(P1)
r = start(P2)
check("ล็อก: ผู้ป่วยรายอื่นที่ไม่มีคำสั่งค้าง เริ่มฟอกได้ปกติ", r.status_code in (200, 201), r.get_json())
end_all(P2)

# ── ยืนยัน
r = c.post(f"/hd/api/v1/dw/orders/{oid}/confirm", json={}, headers=DOC)
check("ยืนยัน: ผู้สั่งยืนยันเองไม่ได้ (403)", r.status_code == 403 and r.get_json().get("code") == "same_user" and dw(P1)[0] == 62.0, r.get_json())
cur.execute("INSERT INTO hd_dw_proposals (patient_id, hn, current_dw, proposed_dw, direction, status) VALUES (%s,%s,62.0,61.5,'down','pending')", (pid[P1], P1))
conn.commit()
r = c.post(f"/hd/api/v1/dw/orders/{oid}/confirm", json={}, headers=NUR)
j = r.get_json()
cur.execute("SELECT status FROM hd_dw_proposals WHERE patient_id = %s ORDER BY id DESC LIMIT 1", (pid[P1],))
prop_st = cur.fetchone()[0]
conn.commit()
check("ยืนยัน: พยาบาลกดรับทราบ → ทะเบียน + ใบสั่งฟอก เป็นค่าใหม่พร้อมกัน", r.status_code == 200 and j["applied"] == 61.0 and dw(P1) == (61.0, 61.0), (j, dw(P1)))
check("ยืนยัน: ข้อเสนอ Autopilot ที่อิงค่าเก่าถูกปิด · คำสั่งเป็น 'ยืนยันแล้ว'", prop_st == "superseded" and orders(P1)[-1] == "confirmed", (prop_st, orders(P1)))
r = c.post(f"/hd/api/v1/dw/orders/{oid}/confirm", json={}, headers=NUR)
check("ยืนยัน: กดซ้ำ → 409 ไม่เขียนซ้ำ", r.status_code == 409, r.status_code)
r = c.get(f"/hd/api/v1/dw/orders?hn={P1}", headers=NUR)
check("ยืนยันแล้ว: แถบหาย", r.get_json()["order"] is None)
r = start(P1)
check("ยืนยันแล้ว: เริ่มฟอกได้", r.status_code in (200, 201), r.get_json())

# ── ระหว่างฟอก: สั่งใหม่ได้ แต่ยืนยันไม่ได้จนรอบถัดไป · ยกเลิกคำสั่ง
r = c.post(f"/hd/api/v1/patients/{P1}/edit", json={"dry_weight": 60.5}, headers=DOC)
oid2 = r.get_json()["dw_order"]["id"]
r = c.post(f"/hd/api/v1/dw/orders/{oid2}/confirm", json={}, headers=NUR)
check("กำลังฟอก: ยืนยันไม่ได้ (409) — ไม่เปลี่ยนค่าระหว่างรอบ", r.status_code == 409 and r.get_json().get("code") == "in_progress" and dw(P1)[0] == 61.0, r.get_json())
r = c.post(f"/hd/api/v1/dw/orders/{oid2}/cancel", json={}, headers=NUR)
check("ยกเลิกคำสั่ง: พยาบาลทำไม่ได้ (403)", r.status_code == 403)
r = c.post(f"/hd/api/v1/dw/orders/{oid2}/cancel", json={}, headers=DOC)
check("ยกเลิกคำสั่ง: แพทย์ทำได้ · ค่าเดิมไม่เปลี่ยน", r.status_code == 200 and orders(P1)[-1] == "cancelled" and dw(P1)[0] == 61.0)
end_all(P1)

# ── ยังไม่ใช้ — แจ้งแพทย์
r = c.put(f"/hd/api/v1/patients/{P2}", json={"dry_weight": 69.0}, headers=DOC)
j = r.get_json()
oid3 = (j.get("dw_order") or {}).get("id")
check("ทางแก้ไขอีกทาง (PUT /patients/<hn>): แพทย์ → คำสั่งรอยืนยันเช่นกัน", r.status_code == 200 and oid3 and dw(P2) == (70.0, 70.0), (j, dw(P2)))
r = c.post(f"/hd/api/v1/dw/orders/{oid3}/decline", json={"reason": ""}, headers=NUR)
check("ยังไม่ใช้: ต้องมีเหตุผล (400)", r.status_code == 400 and r.get_json().get("code") == "need_reason", r.get_json())
pushed.clear()
with app.app_context():
    r = c.post(f"/hd/api/v1/dw/orders/{oid3}/decline", json={"reason": "ผู้ป่วยยังบวม ขอแพทย์ทบทวน"}, headers=NUR)
j = r.get_json()
check("ยังไม่ใช้: บันทึก + ค่าเดิมไม่เปลี่ยน + แจ้ง LINE ส่วนตัวของแพทย์ (มีเหตุผล ไม่มีชื่อผู้ป่วย)",
      r.status_code == 200 and dw(P2) == (70.0, 70.0) and orders(P2) == ["declined"] and j["physician_notified"] is True and len(pushed) == 1
      and pushed[0][0] == "Udoctor1" and "ผู้ป่วยยังบวม" in pushed[0][1] and "ทดสอบ" not in pushed[0][1], (j, pushed))
r = start(P2)
check("ยังไม่ใช้: ปลดล็อก เริ่มฟอกได้ด้วยค่าเดิม", r.status_code in (200, 201), r.get_json())
sid2 = r.get_json().get("session_id")

# ── พยาบาลแก้ DW เอง = เหมือนเดิม (มีผลทันที) · ทาง Pre-HD ให้ใบสั่งฟอกตามด้วย
r = c.put(f"/hd/api/v1/patients/{P3}", json={"dry_weight": 54.5}, headers=NUR)
check("พยาบาลแก้ DW เอง: มีผลทันทีเหมือนเดิม (ทะเบียน + ใบสั่งฟอก) ไม่มีคำสั่งค้าง", r.status_code == 200 and dw(P3) == (54.5, 54.5) and orders(P3) == [], (r.get_json(), dw(P3)))
r = c.put(f"/hd/api/v1/sessions/{sid2}/pre-hd", json={"dry_weight": 69.5}, headers=NUR)
check("แก้ DW จากหน้า Pre-HD (รอบที่เริ่มแล้ว): ทะเบียน + ใบสั่งฟอก ตรงกัน (เดิมแก้เฉพาะทะเบียน)", r.status_code == 200 and dw(P2) == (69.5, 69.5), (r.get_json(), dw(P2)))
end_all(P2)

# ── อนุมัติข้อเสนอ DW Autopilot
cur.execute("INSERT INTO hd_dw_proposals (patient_id, hn, current_dw, proposed_dw, direction, status) VALUES (%s,%s,54.5,54.0,'down','pending') RETURNING id", (pid[P3], P3))
prop = cur.fetchone()[0]
conn.commit()
with app.app_context():
    r = c.post(f"/hd/api/v1/dw/proposals/{prop}/decide", json={"decision": "approve", "note": "ตาม BCM"}, headers=DOC)
j = r.get_json()
cur.execute("SELECT status FROM hd_dw_proposals WHERE id = %s", (prop,))
pst = cur.fetchone()[0]
conn.commit()
check("Autopilot: แพทย์อนุมัติ → เป็นคำสั่งรอยืนยัน · DW เดิมยังอยู่ · ข้อเสนอปิดเป็นอนุมัติ", r.status_code == 200 and j["applied"] is None and j["dw_order"]["to_dw"] == 54.0
      and dw(P3) == (54.5, 54.5) and pst == "approved", (j, dw(P3), pst))
r = c.get("/hd/api/v1/dw/orders?status=pending", headers=DOC)
mine = [o for o in r.get_json()["orders"] if o["hn"] in HNS]
check("รายการคำสั่งรอยืนยัน (หน้า Autopilot แท็บ 🎯): เห็นคำสั่งของ P3 พร้อม DW ปัจจุบัน", len(mine) == 1 and mine[0]["hn"] == P3 and mine[0]["now_dw"] == 54.5 and mine[0]["source"] == f"autopilot:{prop}", mine)
r = start(P3)
check("Autopilot: เริ่มฟอกถูกล็อกจนกว่าจะยืนยัน", r.status_code == 409 and r.get_json().get("code") == "dw_order_pending")
r = c.post(f"/hd/api/v1/dw/orders/{j['dw_order']['id']}/confirm", json={}, headers=NUR)
check("Autopilot: พยาบาลยืนยัน → ค่าใหม่เข้าทั้งสองที่", r.status_code == 200 and dw(P3) == (54.0, 54.0), dw(P3))

# ── การตรวจล็อกล้ม = ปล่อยผ่าน (ไม่ล็อกทั้งคลินิก)
r = c.post(f"/hd/api/v1/patients/{P3}/edit", json={"dry_weight": 53.5}, headers=DOC)
_orig = dwo.pending_for


def boom(*a, **k):
    raise RuntimeError("simulated failure")


dwo.pending_for = boom
try:
    r = start(P3)
    check("ตรวจล็อกล้ม (จำลอง): เริ่มฟอกได้ตามปกติ ไม่ทำให้ทั้งคลินิกเริ่มฟอกไม่ได้", r.status_code in (200, 201), r.get_json())
finally:
    dwo.pending_for = _orig
end_all(P3)

# ── ปิดสวิตช์กลับ: คำสั่งค้างไม่ล็อก ไม่แสดง
setting(dwo.SWITCH, "off")
r = start(P3)
check("ปิดสวิตช์กลับ: คำสั่งที่ค้างไม่ล็อกการเริ่มฟอก", r.status_code in (200, 201), r.get_json())
r = c.get(f"/hd/api/v1/dw/orders?hn={P3}", headers=NUR)
check("ปิดสวิตช์กลับ: หน้าเริ่มฟอกไม่แสดงแถบ", r.get_json()["order"] is None)
for path in ("/hd/session/new", "/hd/esa", "/hd/settings"):
    r = c.get(path)
    check(f"หน้า {path} เปิดได้", r.status_code == 200, r.status_code)

wipe()
print("\nผลรวม:", "ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
