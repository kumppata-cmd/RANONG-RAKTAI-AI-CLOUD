"""6 ธ.ค. 2569 — 🩸 Hb ที่วัดจริง ชุดเดียวทุกหน้า — PG จริง + Flask จริง · ข้อมูลสมมติ ไม่มีข้อมูลผู้ป่วยจริง"""
import os
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
from flask import Flask  # noqa: E402

from hd_module import anemia, esa_autopilot, quality_report  # noqa: E402
from hd_module import blueprint as bp  # noqa: E402
from hd_module import hb_source as hs  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

A, B, C, D, E = "90971", "90972", "90973", "90974", "90975"
HNS = [A, B, C, D, E]
conn = pgshim.connect()
cur = conn.cursor()
cur.execute(esa_autopilot.CREATE_SQL)
conn.commit()
T = bp._thai_today()
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def wipe():
    ids = "(SELECT id FROM hd_patient_mapping WHERE hn = ANY(%s))"
    try:
        cur.execute("DELETE FROM hd_settings WHERE key = 'hb_count_session_typed'")
        conn.commit()
    except Exception:  # noqa: BLE001
        conn.rollback()
    for sql in (f"DELETE FROM hd_esa_proposals WHERE patient_id IN {ids}", f"DELETE FROM hd_medication_orders WHERE patient_id IN {ids}", f"DELETE FROM hd_lab_results WHERE patient_id IN {ids}",
                f"DELETE FROM hd_sessions WHERE patient_id IN {ids}", "DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)"):
        try:
            cur.execute(sql, (HNS,))
            conn.commit()
        except Exception:  # noqa: BLE001
            conn.rollback()


wipe()
pid = {}
for hn in HNS:
    cur.execute("""INSERT INTO hd_patient_mapping (hn, patient_name, is_active, dry_weight, esa_drug, esa_dose, esa_per_week)
                   VALUES (%s,%s,TRUE,60,'Epiao','4000 IU x2/สัปดาห์',2) RETURNING id""", (hn, "ทดสอบ " + hn))
    pid[hn] = cur.fetchone()[0]
bed = [70]


def lab(hn, days_ago, hb=None, fer=None, tsat=None, hct=None):
    cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, hemoglobin, hematocrit, ferritin, tsat, source) VALUES (%s,%s,%s,%s,%s,%s,'manual')",
                (pid[hn], T - timedelta(days=days_ago), hb, hct, fer, tsat))


def sess(hn, days_ago, hb=None, esa=None, dose="4000 IU"):
    bed[0] += 1
    cur.execute("""INSERT INTO hd_sessions (patient_id, bed_number, session_date, shift, status, hb_value, esa_given, esa_dose_given)
                   VALUES (%s,%s,%s,'morning','completed',%s,%s,%s) RETURNING id""",
                (pid[hn], bed[0] % 25 + 1, T - timedelta(days=days_ago), hb, esa, dose if esa else None))
    return cur.fetchone()[0]


# A: แล็บ 34 วันก่อน 6.5 + ค่าคัดลอกในรอบฟอก 4 รอบ (เคสจริง) · ferritin ต่ำ ใหม่ · บันทึก ESA 10 วันล่าสุด 2 ครั้งจาก 4 รอบ
lab(A, 62, hb=24)                 # ค่าลงผิด (Hct ลงช่อง Hb)
lab(A, 34, hb=6.5, fer=8, tsat=2)
for d, esa in ((10, True), (8, False), (5, True), (1, False)):
    sess(A, d, hb=6.5, esa=esa)
# B: แล็บ 2 ครั้ง ค่าเปลี่ยนจริง 9.0 → 10.4 + ค่าคัดลอก
lab(B, 60, hb=9.0, fer=400, tsat=30)
lab(B, 30, hb=10.4)
for d in (9, 6, 2):
    sess(B, d, hb=10.4, esa=True)
# C: พยาบาลพิมพ์ค่าใหม่ในรอบฟอก (ต่างจากแล็บ) แล้วถูกคัดลอกต่อ
lab(C, 40, hb=9.0, fer=300, tsat=25)
c_new = sess(C, 7, hb=11.0, esa=True)
sess(C, 4, hb=11.0, esa=True)
# D: แล็บเก่า 120 วัน + ค่าคัดลอกถึงเมื่อวาน → ต้องขึ้น "ไม่มี Hb ใน 90 วัน" (เดิม: ดูเหมือนมีผลเมื่อวาน)
lab(D, 120, hb=8.8, fer=500, tsat=30)
for d in (8, 3, 1):
    sess(D, d, hb=8.8, esa=True)
# E: ferritin ใบล่าสุด (100 วัน) ไม่มี TSAT · TSAT อยู่ใบก่อน (150 วัน) → ต้องได้ TSAT + ป้ายผลเหล็กเก่า
lab(E, 150, tsat=13)
lab(E, 100, fer=150)
lab(E, 20, hb=8.0)
conn.commit()

def setting(value):
    cur.execute("DELETE FROM hd_settings WHERE key = %s", (hs.SETTING_KEY,))
    if value is not None:
        cur.execute("INSERT INTO hd_settings (key, value) VALUES (%s, %s)", (hs.SETTING_KEY, value))
    conn.commit()


# ── โหมด "นับค่าที่พิมพ์ในรอบฟอกด้วย" (เปิดด้วยค่าตั้ง) — ตรวจกติกาค่าคัดลอก
setting("on")
check("ค่าตั้ง on → อ่านได้ว่าเปิด", hs.count_session_typed(cur) is True)
pts, sus = hs.measured(cur, list(pid.values()), T - timedelta(days=180))
check("A: เหลือ Hb จริง 1 จุด (วันเจาะ) · ค่า 24 ถูกแยกเป็นค่าน่าสงสัย", [(x["hb"], x["src"]) for x in pts[pid[A]]] == [(6.5, "lab")]
      and pts[pid[A]][0]["date"] == T - timedelta(days=34) and [s["hb"] for s in sus[pid[A]]] == [24.0], (pts.get(pid[A]), sus.get(pid[A])))
check("B: 2 จุด 9.0 → 10.4", [x["hb"] for x in pts[pid[B]]] == [9.0, 10.4])
check("C: ค่าที่พยาบาลพิมพ์ใหม่นับ 1 ครั้ง (รอบแรกที่พิมพ์)", [(x["hb"], x["src"]) for x in pts[pid[C]]] == [(9.0, "lab"), (11.0, f"session:{c_new}")], pts[pid[C]])
check("D: แล็บ 120 วันยังอยู่ · ค่าคัดลอกไม่ถูกนับ", [x["hb"] for x in pts[pid[D]]] == [8.8] and pts[pid[D]][0]["src"] == "lab")
p1, _ = hs.measured_for_hn(cur, C, T - timedelta(days=180))
check("อ่านรายคนตาม HN ได้ผลเดียวกัน", [x["hb"] for x in p1] == [9.0, 11.0])
items_on = {i["hn"]: i for i in anemia.collect(conn) if i["hn"] in HNS}
conn.rollback()
check("โหมดเปิด — Anemia C: ใช้ค่าที่พิมพ์ 11.0 · ที่มา = รอบฟอก · ไม่มีรายการ 'ยังไม่นำมาคิด'",
      items_on[C]["hb"] == 11.0 and items_on[C]["hb_src"] == "session" and items_on[C]["hb_typed"] == [], items_on[C])

# ── ค่าเริ่มต้น (ไม่มีค่าตั้ง) = ใช้เฉพาะผลแล็บ — ชุดเดียวกับหน้าที่อ่าน hd_labs
setting(None)
check("ไม่มีค่าตั้ง → ปิด (ใช้เฉพาะผลแล็บ)", hs.count_session_typed(cur) is False)
rx = hs.measured_ex(cur, list(pid.values()), T - timedelta(days=180))
check("ค่าเริ่มต้น C: ใช้ผลแล็บ 9.0 · ค่าที่พิมพ์ 11.0 รายงานแยก (ไม่หาย)", [x["hb"] for x in rx["points"][pid[C]]] == [9.0]
      and [x["hb"] for x in rx["typed"][pid[C]]] == [11.0] and rx["include_session"] is False, (rx["points"].get(pid[C]), rx["typed"].get(pid[C])))
check("ค่าเริ่มต้น A/B/D: ไม่มีค่าที่พิมพ์ใหม่ (ค่าคัดลอกไม่ใช่ค่าที่พิมพ์)", not any(pid[h] in rx["typed"] for h in (A, B, D)), rx["typed"])
check("HN ที่ไม่มี → ว่าง ไม่พัง", hs.measured_for_hn(cur, "no-such-hn") == ([], []))
conn.commit()

# ── Anemia Center
items = {i["hn"]: i for i in anemia.collect(conn) if i["hn"] in HNS}
conn.rollback()
a = items[A]
check("Anemia A: วันที่ Hb = วันเจาะจริง · ที่มา = ผลแล็บ · ไม่มีแนวโน้มปลอม · ไม่มีค่าคาดการณ์ติดลบ",
      a["hb"] == 6.5 and a["hb_date"] == (T - timedelta(days=34)).isoformat() and a["hb_src"] == "lab" and a["slope"] is None and a["hb_4w"] is None, a)
check("Anemia A: ค่าน่าสงสัย 24 แสดงแยก ไม่อยู่ในกราฟ", [x[1] for x in a["hb_suspect"]] == [24.0] and all(3 <= x[1] <= 20 for x in a["hb_points"]), a["hb_points"])
check("Anemia A: ESA คิดจากช่วงที่บันทึกจริง (11 วัน = 1.6 สป.) = 8000 ÷ 1.57 ≈ 5091 (เดิมหาร 4 = 2000)", a["esa_weekly_iu"] == 5091 and a["esa_weeks"] == 1.6, (a["esa_weekly_iu"], a["esa_weeks"]))
check("Anemia A: บันทึกฉีด 2 จากที่สั่ง ~3 ครั้ง · ค่าเดิม esa_given_rate ยังส่งอยู่", (a["esa_given_n"], a["esa_expected_n"], a["esa_given_rate"]) == (2, 3, 50), (a["esa_given_n"], a["esa_expected_n"], a["esa_given_rate"]))
check("Anemia A: ยังจัดกลุ่ม 'ให้เหล็กก่อน' และผลเหล็กยังใหม่ (ไม่มีป้ายเก่า)", a["tag"] == "iron_first" and a["iron_stale"] is False)
b = items[B]
check("Anemia B: Hb 10.4 วันเจาะจริง · แนวโน้มจากค่าจริง 2 จุด (+1.31/4 สป.)", b["hb"] == 10.4 and b["hb_date"] == (T - timedelta(days=30)).isoformat() and b["slope"] == 1.31, (b["hb_date"], b["slope"]))
c = items[C]
check("Anemia C (ค่าเริ่มต้น): ใช้ผลแล็บ 9.0 วันเจาะจริง · แสดงค่าที่พิมพ์ 11.0 แยกไว้", c["hb"] == 9.0 and c["hb_date"] == (T - timedelta(days=40)).isoformat() and c["hb_src"] == "lab"
      and c["hb_typed"] == [[(T - timedelta(days=7)).isoformat(), 11.0]] or c["hb_typed"] == [((T - timedelta(days=7)).isoformat(), 11.0)], c)
d_ = items[D]
check("Anemia D: ไม่มี Hb ใน 90 วัน (เดิม: ดูเหมือนมีผลเมื่อวาน)", d_["tag"] == "no_hb" and d_["hb"] is None, d_["tag"])
e = items[E]
check("Anemia E: ได้ทั้ง ferritin 150 และ TSAT 13 จากคนละใบ + วันที่แยกกัน", e["ferritin"] == 150 and e["tsat"] == 13 and e["fer_date"] == (T - timedelta(days=100)).isoformat()
      and e["tsat_date"] == (T - timedelta(days=150)).isoformat(), e)
check("Anemia E: ป้ายผลเหล็กเก่า + คำแนะนำให้ตรวจซ้ำ · กลุ่มไม่เปลี่ยน", e["iron_stale"] is True and e["tag"] == "iron_first" and "ควรตรวจ iron study ซ้ำ" in e["recommendation"], e["recommendation"])

# ── เชื่อมรายการยา: คำสั่งเหล็กที่ใช้อยู่
check("ยังไม่มีคำสั่งเหล็ก → ไม่แสดง", items[A]["iron_order"] is None and items[A]["esa_pending"] is False)
cur.execute("INSERT INTO hd_medication_orders (patient_id, drug_name, drug_category, dose, frequency, is_active) VALUES (%s,'Venofer','iron','100 mg','สัปดาห์ละครั้ง',TRUE)", (pid[A],))
cur.execute("INSERT INTO hd_medication_orders (patient_id, drug_name, drug_category, dose, is_active) VALUES (%s,'Iron sucrose','iron','100 mg',FALSE)", (pid[B],))
conn.commit()
it2 = {i["hn"]: i for i in anemia.collect(conn) if i["hn"] in HNS}
conn.rollback()
check("มีคำสั่งเหล็กที่ใช้อยู่ → การ์ดแสดงชื่อยา/ขนาด · คำสั่งที่หยุดแล้วไม่แสดง", it2[A]["iron_order"] and it2[A]["iron_order"]["text"] == "Venofer 100 mg สัปดาห์ละครั้ง"
      and it2[B]["iron_order"] is None and it2[A]["tag"] == "iron_first", it2[A]["iron_order"])

# ── ESA Autopilot
conn2 = pgshim.connect()
made = {x["hn"]: x for x in esa_autopilot.generate(conn2) if x["hn"] in HNS}
cur.execute("SELECT hn, hb, hb_date, hb_source FROM hd_esa_proposals WHERE hn = ANY(%s)", (HNS,))
props = {r[0]: r for r in cur.fetchall()}
conn.commit()
check("Autopilot A: เสนอจาก Hb 6.5 วันเจาะจริง · คีย์ lab:<วันที่>", A in props and float(props[A][1]) == 6.5 and props[A][2] == T - timedelta(days=34)
      and props[A][3] == "lab:" + (T - timedelta(days=34)).isoformat(), props.get(A))
check("Autopilot D: แล็บเก่า 120 วัน ไม่ถูกเสนอ (เดิม: เสนอจากค่าคัดลอกเมื่อวาน)", D not in props, props.get(D))
check("Autopilot C (ค่าเริ่มต้น): ใช้ผลแล็บ ไม่ใช้ค่าที่พิมพ์ในรอบฟอก", C in props and float(props[C][1]) == 9.0 and props[C][3].startswith("lab:"), props.get(C))
n0 = len(props)
sess(A, 0, hb=6.5, esa=True)
sess(B, 0, hb=10.4, esa=True)
conn.commit()
cur.execute("UPDATE hd_esa_proposals SET status = 'rejected', decided_at = NOW() - INTERVAL '40 days', created_at = NOW() WHERE hn = ANY(%s)", (HNS,))
conn.commit()
esa_autopilot.generate(conn2)
cur.execute("SELECT COUNT(*) FROM hd_esa_proposals WHERE hn = ANY(%s)", (HNS,))
check("Autopilot: มีรอบฟอกใหม่ที่คัดลอกค่าเดิม → ไม่เสนอซ้ำ (เดิม: เสนอซ้ำทุกรอบที่พ้นระยะเว้น)", cur.fetchone()[0] == n0)
conn.commit()
lab(A, 0, hb=7.4)
conn.commit()
esa_autopilot.generate(conn2)
cur.execute("SELECT hb_source FROM hd_esa_proposals WHERE hn = %s ORDER BY id DESC LIMIT 1", (A,))
check("Autopilot: มีผลแล็บใหม่จริง → เสนอใหม่", cur.fetchone()[0] == "lab:" + T.isoformat())
conn.commit()
conn2.close()

# ── API / รายงาน
app = Flask(__name__, template_folder=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hd_module", "templates"))
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
app.register_blueprint(bp.hd_web, url_prefix="/hd")
cl = app.test_client()
with app.app_context():
    DOC = {"Authorization": "Bearer " + create_token(1, "doc1", "physician")}

r = cl.get("/hd/api/v1/anemia", headers=DOC)
j = r.get_json()
mine = {i["hn"]: i for i in j["items"] if i["hn"] in HNS}
check("API /anemia: มีป้ายข้อเสนอ ESA รอแพทย์ (เชื่อม Autopilot) ตรงกับตารางข้อเสนอ", mine[A]["esa_pending"] is True and mine[D]["esa_pending"] is False, (mine[A]["esa_pending"], mine[D]["esa_pending"]))
check("API /anemia: 200 · มีฟิลด์ใหม่ + ข้อความ ESA เดิม (esa_text) ยังอยู่", r.status_code == 200 and mine[B]["hb_src"] == "lab" and "esa_text" in mine[B] and "counts" in j, list(mine[B])[:5])
r = cl.get("/hd/anemia")
check("หน้า /hd/anemia เปิดได้", r.status_code == 200 and "an-warn" in r.get_data(as_text=True))

r = cl.get(f"/hd/api/v1/epo/dashboard/{B}", headers=DOC)
j = r.get_json()
check("EPO dashboard B: กราฟ Hb = ค่าจริง 2 จุด (เดิม: 4 จุดจากค่าคัดลอก) · ประวัติ ESA ครบทุกรอบเหมือนเดิม",
      r.status_code == 200 and [h["hb"] for h in j["hb_trend"]] == [9.0, 10.4] and len(j["esa_history"]) == 4, j.get("hb_trend"))


def month_hb(hn_list, y, m):
    p, _ = hs.measured(cur, [pid[h] for h in hn_list], T.replace(day=1), None)
    return sum(len(v) for v in p.values())


r = cl.get(f"/hd/api/v1/report/esa-monthly?month={T.month}&year={T.year}", headers=DOC)
j = r.get_json()
rep = j.get("report") or j
plist = {x["hn"]: x for x in rep.get("patients", []) if x["hn"] in HNS}
cur.execute("""SELECT COUNT(*) FROM hd_sessions WHERE patient_id = %s AND status = 'completed' AND EXTRACT(MONTH FROM session_date) = %s
               AND EXTRACT(YEAR FROM session_date) = %s""", (pid[B], T.month, T.year))
b_sessions = cur.fetchone()[0]
conn.commit()
exp_b = [x["hb"] for x in hs.measured(cur, [pid[B]], T.replace(day=1), None)[0].get(pid[B], [])]
conn.commit()
check("รายงาน ESA รายเดือน: 200 · จำนวนรอบ/การฉีดของ B เหมือนเดิม · Hb ของ B = เฉพาะค่าที่วัดจริงในเดือน",
      r.status_code == 200 and B in plist and plist[B]["sessions"] == b_sessions and plist[B]["latest_hb"] == (exp_b[-1] if exp_b else None), (plist.get(B), exp_b))
r = cl.get(f"/hd/api/v1/report/quality-indicators?month={T.month}&year={T.year}", headers=DOC)
check("ตัวชี้วัดคุณภาพ: 200", r.status_code == 200, r.status_code)
with app.app_context():
    Dm = quality_report.collect_month(conn, T.year, T.month)
conn.rollback()
check("รายงานคุณภาพรายเดือน: สร้างได้ · มีหมวด anemia", isinstance(Dm.get("anemia"), dict) and "checked" in Dm["anemia"], Dm.get("anemia"))

# ── ทางถอย: ตัวอ่านใหม่ล้ม → ทุกหน้ายังทำงานด้วยวิธีเดิม
_orig, _orig_ex = hs.measured, hs.measured_ex


def boom(*a, **k):
    raise RuntimeError("simulated failure")


hs.measured = hs.measured_ex = boom
try:
    r = cl.get("/hd/api/v1/anemia", headers=DOC)
    mine = {i["hn"]: i for i in r.get_json()["items"] if i["hn"] in HNS}
    check("ทางถอย /anemia: 200 และกลับไปใช้วิธีเดิม (D มี Hb จากรอบฟอก)", r.status_code == 200 and mine[D]["hb"] == 8.8 and mine[D]["hb_suspect"] == [], mine[D]["hb"])
    r = cl.get(f"/hd/api/v1/epo/dashboard/{B}", headers=DOC)
    check("ทางถอย EPO dashboard: 200 และกราฟแบบเดิม (ทุกรอบฟอก)", r.status_code == 200 and len(r.get_json()["hb_trend"]) == 4, r.status_code)
    r = cl.get(f"/hd/api/v1/report/esa-monthly?month={T.month}&year={T.year}", headers=DOC)
    check("ทางถอย รายงาน ESA รายเดือน: 200", r.status_code == 200)
    r = cl.get(f"/hd/api/v1/report/quality-indicators?month={T.month}&year={T.year}", headers=DOC)
    check("ทางถอย ตัวชี้วัดคุณภาพ: 200", r.status_code == 200)
    with app.app_context():
        Dm = quality_report.collect_month(conn, T.year, T.month)
    conn.rollback()
    check("ทางถอย รายงานคุณภาพ: สร้างได้", isinstance(Dm.get("anemia"), dict))
    c3 = pgshim.connect()
    try:
        esa_autopilot.generate(c3)
        check("ทางถอย ESA Autopilot: รันจบไม่พัง", True)
    except Exception as ex:  # noqa: BLE001
        check("ทางถอย ESA Autopilot: รันจบไม่พัง", False, ex)
    c3.close()
finally:
    hs.measured, hs.measured_ex = _orig, _orig_ex

wipe()
print("\nผลรวม:", "ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
