"""6 ธ.ค. 2569 — 🌿 ดูแลหลังฟอก (คำถามหลังฟอก + งบน้ำส่วนตัว) — PG จริง + Flask จริง · ข้อมูลสมมติ ไม่มีข้อมูลผู้ป่วยจริง"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
from flask import Flask  # noqa: E402

from hd_module import after_hd as ah  # noqa: E402
from hd_module import blueprint as bp  # noqa: E402
from hd_module import pdpa, uf_coach  # noqa: E402
from hd_module.auth import create_token  # noqa: E402
from hd_module.patient_engage import make_token  # noqa: E402

A, B, C, D = "90981", "90982", "90983", "90984"
HNS = [A, B, C, D]
KEYS = [ah.SWITCH_RECOVERY, ah.SWITCH_BUDGET, ah.KEY_DELAY_H, ah.KEY_SINCE, "post_hd_recovery_hns", "patient_push_requires_consent", "nurse_group_id"]
conn = pgshim.connect()
cur = conn.cursor()
for q in ah.SQL:
    cur.execute(q)
cur.execute(pdpa.CREATE_SQL if hasattr(pdpa, "CREATE_SQL") else "SELECT 1")
cur.execute(uf_coach.HOME_WEIGHT_SQL)
conn.commit()
TH = timezone(timedelta(hours=7))
TODAY = datetime.now(TH).date()
NOW_UTC = datetime(TODAY.year, TODAY.month, TODAY.day, 5, 0)          # 12:00 น. เวลาไทยของวันนี้ (นอกช่วงงดส่ง)
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def wipe():
    ids = "(SELECT id FROM hd_patient_mapping WHERE hn = ANY(%s))"
    for sql in (f"DELETE FROM hd_recovery_reports WHERE hn = ANY(%s)", f"DELETE FROM hd_fluid_budgets WHERE patient_id IN {ids}",
                f"DELETE FROM hd_vital_signs WHERE session_id IN (SELECT id FROM hd_sessions WHERE patient_id IN {ids})",
                f"DELETE FROM hd_sessions WHERE patient_id IN {ids}", "DELETE FROM hd_home_weights WHERE hn = ANY(%s)",
                "DELETE FROM hd_consents WHERE hn = ANY(%s)", "DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)"):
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
for hn, dw in ((A, 60.0), (B, 55.0), (C, 70.0), (D, None)):
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active, dry_weight, schedule_days) VALUES (%s,%s,TRUE,%s,'จ,พ,ศ') RETURNING id",
                (hn, "ทดสอบ " + hn, dw))
    pid[hn] = cur.fetchone()[0]
conn.commit()
bed = [90]


def session(hn, days_ago, pre, post, sbps=(140, 135, 130), ended=None, status="completed"):
    bed[0] += 1
    d = TODAY - timedelta(days=days_ago)
    cur.execute("""INSERT INTO hd_sessions (patient_id, bed_number, session_date, shift, status, pre_weight, post_weight, started_at, ended_at)
                   VALUES (%s, %s, %s, 'morning', %s, %s, %s, %s, %s) RETURNING id""",
                (pid[hn], (bed[0] % 20) + 1, d, status, pre, post, datetime(d.year, d.month, d.day, 1, 0), ended or datetime(d.year, d.month, d.day, 5, 0)))
    sid = cur.fetchone()[0]
    for i, v in enumerate(sbps):
        cur.execute("INSERT INTO hd_vital_signs (session_id, phase, recorded_at, sbp, dbp) VALUES (%s, 'intra', %s, %s, 80)",
                    (sid, datetime(d.year, d.month, d.day, 1, 0) + timedelta(minutes=30 * i), v))
    return sid


# A: 10 รอบย้อนหลัง — หลังฟอกจบที่ 60.0 ทุกครั้ง · น้ำหนักขึ้นน้อย = ราบรื่น · ขึ้นมาก = ความดันตก
gains = [(1.2, 0), (2.6, 1), (1.5, 0), (2.9, 1), (1.8, 0), (2.0, 0), (3.1, 1), (2.1, 0), (2.2, 0)]
session(A, 30, 62.0, 60.0)                                   # รอบแรก ไม่มีน้ำหนักหลังฟอกรอบก่อน → ไม่นับ
for i, (g, bad) in enumerate(gains):
    session(A, 27 - 3 * i, 60.0 + g, 60.0, (140, 120, 85) if bad else (140, 135, 130))
sA = session(A, 0, 61.8, 60.0, ended=NOW_UTC - timedelta(hours=4))           # วันนี้ จบ 4 ชม.ก่อน "ตอนนี้"
sB = session(B, 0, 56.5, 55.0, ended=NOW_UTC - timedelta(hours=5))
sC = session(C, 0, 71.5, 70.0, ended=NOW_UTC - timedelta(hours=6))
sA_new = session(A, 0, 60.5, 60.0, ended=NOW_UTC - timedelta(hours=1))       # เพิ่งจบ 1 ชม. → ยังไม่ถึงเวลา
sD_old = session(D, 3, 50.0, 49.0, ended=NOW_UTC - timedelta(hours=60))      # เก่าเกิน 30 ชม. → ไม่ถามย้อนหลัง
sD_run = session(D, 0, 50.0, None, ended=None, status="in_progress")         # ยังฟอกอยู่ → ไม่ถาม
with conn.cursor() as c2:
    pdpa.record(c2, C, "line_messaging", "withdrawn", "line", "itest")
conn.commit()

app = Flask(__name__, template_folder=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hd_module", "templates"))
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
app.register_blueprint(bp.hd_web, url_prefix="/hd")
pushed, multi = [], []
app.config["PATIENT_LINE_ID_FN"] = lambda hn: {A: "U" + "a" * 32, C: "U" + "c" * 32}.get(str(hn), "")
app.config["LINE_PUSH_FN"] = lambda uid, text: pushed.append((uid, text)) or True
app.config["LINE_PUSH_MESSAGES_FN"] = lambda uid, msgs: multi.append((uid, msgs)) or True
c = app.test_client()
with app.app_context():
    DOC = {"Authorization": "Bearer " + create_token(1, "doc1", "physician")}
    NUR = {"Authorization": "Bearer " + create_token(2, "nurse1", "nurse")}


def rows_for(hns=HNS):
    conn.rollback()
    cur.execute("SELECT session_id, hn, send_status, asked_at IS NOT NULL, answered_at IS NOT NULL, drt_band, flagged FROM hd_recovery_reports WHERE hn = ANY(%s) ORDER BY session_id", (hns,))
    return cur.fetchall()


def run(dry=False, now=NOW_UTC):
    with app.app_context():
        cn = pgshim.connect()
        try:
            return ah.send_due(cn, app.config["LINE_PUSH_FN"], bp._resolve_patient_line_id, bp.get_setting_value, "https://t.example", make_token,
                               now_utc=now, dry_run=dry, consent_fn=bp._ah_consent_ok)
        finally:
            cn.close()


# ── 1) สวิตช์ปิด (ค่าเริ่มต้น) ──
st = c.get("/hd/api/v1/aftercare/status", headers=NUR).get_json()
check("ค่าเริ่มต้น: สวิตช์ทั้งสองปิด · หน่วง 3 ชม.", st["recovery_on"] is False and st["budget_on"] is False and st["delay_h"] == 3.0 and st["can_approve"] is False, st)
r = c.post("/hd/api/v1/aftercare/recovery/run", json={"dry_run": False}, headers=DOC)
check("สวิตช์ปิด: สั่งส่งจริงไม่ได้ (400) ไม่มีข้อความออก", r.status_code == 400 and not pushed and rows_for() == [], (r.status_code, pushed))
r = c.post("/hd/api/v1/aftercare/recovery/run", json={"dry_run": True}, headers=NUR)
check("พยาบาลสั่งตรวจ/ส่งไม่ได้ (403)", r.status_code == 403, r.status_code)

# ── 2) คำถามหลังฟอก ──
# 2ก) เปิดสวิตช์ครั้งแรก "ตอนนี้" → ไม่ถามย้อนหลังแม้มี 3 รอบที่จบไปแล้ว
d = run(dry=True)
check("ยังไม่เคยเปิด: ดูตัวอย่าง = 0 รอบ (ไม่ถามย้อนหลัง) และไม่บันทึกอะไร", d["due"] == 0 and not pushed and rows_for() == [], d)
d = run()
conn.rollback()
cur.execute("SELECT value FROM hd_settings WHERE key = %s", (ah.KEY_SINCE,))
_since = cur.fetchone()
check("เปิดครั้งแรก: จำเวลาเปิด · ไม่ส่งถึงรอบที่จบก่อนเปิด", d["due"] == 0 and d["sent"] == 0 and not pushed and rows_for() == []
      and _since and str(_since[0]).replace(" ", "T") == NOW_UTC.isoformat(), (d, _since))
d = run(now=NOW_UTC + timedelta(hours=4))
check("4 ชม.หลังเปิด: รอบที่จบก่อนเปิดยังไม่ถูกถาม", d["due"] == 0 and not pushed, d)
# 2ข) จำลองว่าเปิดสวิตช์ไว้ตั้งแต่เมื่อวาน → ส่วนที่เหลือทดสอบการส่งตามปกติ
setting(ah.KEY_SINCE, (NOW_UTC - timedelta(hours=20)).isoformat())
d = run(dry=True)
check("ดูตัวอย่าง: ถึงเวลา 3 รอบ (A, B, C) · จะส่ง 1 · ไม่ผูก LINE 1 · ไม่ยินยอม 1 · ยังไม่ส่งจริง",
      (d["due"], d["sent"], d["no_line"], d["blocked"]) == (3, 1, 1, 1) and not pushed and rows_for() == [], d)
night = datetime(TODAY.year, TODAY.month, TODAY.day, 15, 0)         # 22:00 น. เวลาไทย
d = run(now=night)
check("ช่วงงดส่ง 21:00–07:00: ไม่ส่ง ไม่จองแถว", d["quiet"] is True and d["sent"] == 0 and not pushed and rows_for() == [], d)
d = run()
check("ส่งจริง: 1 ข้อความถึง A", d["sent"] == 1 and len(pushed) == 1 and pushed[0][0] == "U" + "a" * 32, (d, len(pushed)))
msg = pushed[0][1] if pushed else ""
link = next((w for w in msg.split() if w.startswith("https://t.example/hd/recovery/")), "")
check("ข้อความ: มีลิงก์ของรอบนั้น + เบอร์ 1669 · ไม่มีชื่อ/HN/ผลเลือด", f"/hd/recovery/{sA}/" in link and "1669" in msg and A not in msg.replace(link, "") and "ทดสอบ" not in msg, msg[:120])
rr = {r[0]: r for r in rows_for()}
check("บันทึกสถานะ: A ส่งแล้ว · B ยังไม่ผูก LINE · C ไม่ยินยอม · รอบที่ยังไม่ถึงเวลา/เก่าเกิน/ยังฟอกอยู่ ไม่มีแถว",
      rr.get(sA, (0, 0, ""))[2] == "sent" and rr[sA][3] and rr.get(sB, (0, 0, ""))[2] == "no_line" and rr.get(sC, (0, 0, ""))[2] == "blocked"
      and sA_new not in rr and sD_old not in rr and sD_run not in rr and len(rr) == 3, rr)
d2 = run()
check("รันซ้ำ: ไม่ส่งซ้ำ ไม่ถามคนเดิมอีก", d2["due"] == 0 and len(pushed) == 1, d2)
d3 = run(now=NOW_UTC + timedelta(hours=2.5))
check("อีก 2.5 ชม.: รอบที่เพิ่งจบถึงเวลา → ส่งเพิ่ม 1", d3["sent"] == 1 and len(pushed) == 2 and f"/hd/recovery/{sA_new}/" in pushed[1][1], d3)

# 6 ธ.ค. 2569: แพทย์สั่งเอากลุ่มนำร่องออก — ค่าเก่าที่อาจค้างใน ⚙️ ต้องไม่มีผล (เปิด = ถามทุกคน)
cur.execute("DELETE FROM hd_recovery_reports WHERE session_id = %s", (sA_new,))
conn.commit()
setting("post_hd_recovery_hns", "11111, 22222")
d4 = run(now=NOW_UTC + timedelta(hours=2.5))
check("ไม่มีกลุ่มนำร่องแล้ว: ค่าเก่าใน ⚙️ ไม่มีผล → ส่งตามปกติ", d4["sent"] == 1 and "not_pilot" not in d4 and len(pushed) == 3, d4)
setting("post_hd_recovery_hns", None)
n_before_answers = len(pushed)

# ── 3) ผู้ป่วยตอบ ──
tok = link.rsplit("/", 1)[-1]
pg = c.get(f"/hd/recovery/{sA}/{tok}")
html = pg.get_data(as_text=True)
check("หน้าตอบ: เปิดได้ มี 6 ช่วงเวลา + อาการ + คำเตือน 1669", pg.status_code == 200 and html.count('name="band"') == 6 and "tel:1669" in html and "ลิงก์นี้หมดอายุ" not in html)
bad = c.get(f"/hd/recovery/{sA}/{tok[:-2]}xx").get_data(as_text=True)
check("ลิงก์ปลอม/ผิดรอบ: ขึ้นหมดอายุ ไม่มีฟอร์ม", "ลิงก์นี้หมดอายุ" in bad and 'name="band"' not in bad and "ลิงก์นี้หมดอายุ" in c.get(f"/hd/recovery/{sB}/{tok}").get_data(as_text=True))
sub = lambda body: c.post("/hd/api/v1/recovery/submit", json=body)      # noqa: E731
r = sub({"token": tok, "session_id": sB, "band": "1h"})
check("ส่งคำตอบข้ามรอบด้วยลิงก์ของคนอื่น → 403", r.status_code == 403, r.status_code)
r = sub({"token": tok, "session_id": sA, "band": "zzz"})
check("คำตอบไม่ครบ → 400 ไม่บันทึก", r.status_code == 400 and not {x[0]: x for x in rows_for()}[sA][4], r.status_code)
n_group = len(pushed)
r = sub({"token": tok, "session_id": sA, "band": "2h", "symptoms": ["tired", "cramp"], "note": "เพลียถึงเย็น"})
x = {x[0]: x for x in rows_for()}[sA]
check("ตอบปกติ: บันทึก · ไม่ติดธง · ไม่แจ้งกลุ่ม", r.status_code == 200 and x[4] and x[5] == "2h" and x[6] is False and len(pushed) == n_group, (r.get_json(), x))
setting("nurse_group_id", "C" + "g" * 32)
r = sub({"token": tok, "session_id": sA, "band": "6h", "symptoms": ["chest"]})
x = {x[0]: x for x in rows_for()}[sA]
gmsg = pushed[-1][1] if len(pushed) > n_group else ""
check("แก้คำตอบเป็นอาการอันตราย: ติดธง · แจ้งกลุ่มพยาบาล 1 ครั้ง · ผู้ป่วยเห็นคำเตือน 1669",
      r.status_code == 200 and x[5] == "6h" and x[6] is True and len(pushed) == n_group + 1 and pushed[-1][0].startswith("C") and "เจ็บหน้าอก" in gmsg
      and "1669" in (r.get_json() or {}).get("message", ""), (r.get_json(), len(pushed) - n_group))
setting("nurse_group_id", None)

# ── 4) หน้าเจ้าหน้าที่ ──
lj = c.get("/hd/api/v1/aftercare/recovery?days=14", headers=NUR).get_json()
mine = [x for x in lj["rows"] if x["hn"] in HNS]
a_row = next(x for x in mine if x["session_id"] == sA)
check("รายการ: A ตอบแล้ว 6 ชม. ติดธง · สรุปนับถูก", a_row["band"] == "6h" and a_row["flagged"] and a_row["answered_at"] and lj["summary"]["flagged_open"] >= 1
      and lj["summary"]["slow"] >= 1, a_row)
r = c.post(f"/hd/api/v1/aftercare/recovery/{a_row['id']}/handled", headers=NUR)
lj = c.get("/hd/api/v1/aftercare/recovery?days=14", headers=NUR).get_json()
a_row = next(x for x in lj["rows"] if x["session_id"] == sA)
check("พยาบาลกดรับทราบ: บันทึกชื่อ + เวลา", r.status_code == 200 and a_row["handled_by"] == "nurse1" and a_row["handled_at"], a_row)
for url in ("/hd/aftercare", "/hd/settings"):
    check(f"หน้าเว็บ {url} เปิดได้", c.get(url).status_code in (200, 302))

# ── 5) งบน้ำส่วนตัว ──
r = c.post("/hd/api/v1/aftercare/budgets/refresh", headers=NUR)
check("พยาบาลสั่งคำนวณไม่ได้ (403)", r.status_code == 403, r.status_code)
r = c.post("/hd/api/v1/aftercare/budgets/refresh", headers=DOC)
bj = c.get("/hd/api/v1/aftercare/budgets", headers=NUR).get_json()
bm = {x["hn"]: x for x in bj["rows"] if x["hn"] in HNS}
# A: รอบวันนี้ (ขึ้น 1.8) ผู้ป่วยตอบว่าฟื้นช้า 6 ชม. → นับเป็นรอบไม่ราบรื่น (ขั้น 3) · รอบที่เพิ่งจบ (0.5) ราบรื่น
exp = ah.compute_budget([{"idwg": g, "bad": bool(b)} for g, b in gains] + [{"idwg": 1.8, "bad": True}, {"idwg": 0.5, "bad": False}], 60.0, 4)
check("คำนวณ: A ได้ค่าจากประวัติของตัวเอง (ความดันตก 3 รอบ + ฟื้นช้า 1 รอบ = 4 รอบไม่ราบรื่น)",
      r.status_code == 200 and bm[A]["basis"] == "personal" and bm[A]["proposed_kg"] == exp["kg"] and bm[A]["n_sessions"] == 11 and bm[A]["n_bad"] == 4, (bm[A], exp))
check("คำนวณ: B/C ข้อมูลไม่พอ → ค่ามาตรฐาน 4% (2.2 / 2.8) · D ไม่มีน้ำหนักแห้ง → ไม่เสนอ",
      bm[B]["basis"] == "standard" and bm[B]["proposed_kg"] == 2.2 and bm[C]["proposed_kg"] == 2.8 and bm[D]["proposed_kg"] is None and bm[D]["dry_weight"] is None, (bm[B], bm[C], bm[D]))
check("ยังไม่มีใครถูกเห็นชอบ", all(bm[h]["approved_kg"] is None for h in HNS))
r = c.post(f"/hd/api/v1/aftercare/budgets/hn/{A}/approve", json={}, headers=NUR)
check("พยาบาลเห็นชอบไม่ได้ (403)", r.status_code == 403, r.status_code)
for kg in ("abc", 0.2, 9):
    r = c.post(f"/hd/api/v1/aftercare/budgets/hn/{B}/approve", json={"kg": kg}, headers=DOC)
    check(f"กำหนดเองผิดช่วง ({kg}) → 400", r.status_code == 400, r.status_code)
r = c.post(f"/hd/api/v1/aftercare/budgets/hn/{D}/approve", json={}, headers=DOC)
check("เห็นชอบคนที่ยังไม่มีค่าเสนอ → 400", r.status_code == 400, r.status_code)
r = c.post("/hd/api/v1/aftercare/budgets/approve-all", json={}, headers=DOC)
bm = {x["hn"]: x for x in c.get("/hd/api/v1/aftercare/budgets", headers=NUR).get_json()["rows"] if x["hn"] in HNS}
check("เห็นชอบทั้งชุด: เฉพาะคนที่เสนอจากประวัติ (A) · ค่ามาตรฐาน (B, C) ไม่ถูกเห็นชอบอัตโนมัติ",
      r.status_code == 200 and bm[A]["approved_kg"] == exp["kg"] and bm[A]["source"] == "personal" and bm[A]["approved_by"] == "doc1"
      and bm[B]["approved_kg"] is None and bm[C]["approved_kg"] is None, (r.get_json(), bm[A]))
r = c.post(f"/hd/api/v1/aftercare/budgets/hn/{B}/approve", json={"kg": 1.8}, headers=DOC)
bm = {x["hn"]: x for x in c.get("/hd/api/v1/aftercare/budgets", headers=NUR).get_json()["rows"] if x["hn"] in HNS}
check("กำหนดเอง B = 1.8 กก.", r.status_code == 200 and bm[B]["approved_kg"] == 1.8 and bm[B]["source"] == "manual", bm[B])
c.post("/hd/api/v1/aftercare/budgets/refresh", headers=DOC)
bm2 = {x["hn"]: x for x in c.get("/hd/api/v1/aftercare/budgets", headers=NUR).get_json()["rows"] if x["hn"] in HNS}
check("คำนวณใหม่: ไม่แตะค่าที่แพทย์เห็นชอบ", bm2[A]["approved_kg"] == exp["kg"] and bm2[B]["approved_kg"] == 1.8 and bm2[B]["proposed_kg"] == 2.2, (bm2[A], bm2[B]))


# ── 6) ตัวตอบน้ำหนักทาง LINE (ฟังก์ชันเดียวกับที่ server.py เรียก) ──
def coach(hn, kg):
    cn = pgshim.connect()
    try:
        with cn.cursor() as cc:
            out = uf_coach.weight_coach(cc, hn, kg, setting_pct="4")
        cn.commit()
        return out
    finally:
        cn.close()


txt_off, _ = coach(A, 61.9)
check("สวิตช์งบน้ำปิด: ตอบด้วยเกณฑ์เดิม 4% (2.4 กก.) แม้แพทย์เห็นชอบไว้แล้ว", "ไม่ควรเกิน 2.4 กก. (4% ของน้ำหนักแห้ง" in txt_off and "งบน้ำส่วนตัว" not in txt_off, txt_off)
setting(ah.SWITCH_BUDGET, "on")
txt_on, ctx = coach(A, 61.9)
check(f"สวิตช์เปิด: A ใช้งบส่วนตัว {exp['kg']} กก. + บอกที่มา (ประวัติของตัวเอง)",
      f"ไม่ควรเกิน {exp['kg']:.1f} กก." in txt_on and "งบน้ำส่วนตัว" in txt_on and "ประวัติการฟอกของคุณเอง" in txt_on and ctx["personal_budget_kg"] == exp["kg"], txt_on)
txt_b, _ = coach(B, 56.0)
check("สวิตช์เปิด: B (แพทย์กำหนดเอง 1.8) ไม่อ้างประวัติของผู้ป่วย", "ไม่ควรเกิน 1.8 กก." in txt_b and "แพทย์กำหนดให้เหมาะกับคุณ" in txt_b and "ประวัติการฟอกของคุณ" not in txt_b, txt_b)
txt_c, _ = coach(C, 71.0)
check("สวิตช์เปิด: C (ยังไม่เห็นชอบ) ใช้เกณฑ์เดิม 4%", "(4% ของน้ำหนักแห้ง" in txt_c and "งบน้ำส่วนตัว" not in txt_c, txt_c)
bm = {x["hn"]: x for x in c.get("/hd/api/v1/aftercare/budgets", headers=NUR).get_json()["rows"] if x["hn"] in HNS}
check("ตารางงบ: เห็นน้ำหนักบ้านล่าสุดเทียบงบ (A ขึ้น 1.9)", bm[A]["home_weight"] == 61.9 and bm[A]["home_gain_kg"] == 1.9 and bm[A]["home_level"] in ("ok", "near", "over"), bm[A])

# ── 7) สรุปหลังฟอกถึงผู้ป่วย ──
with app.test_request_context():
    res = bp.send_patient_summary(sA)
texts = [m for m in (multi[-1][1] if multi else []) if isinstance(m, dict) and m.get("type") == "text"]
check("สรุปหลังฟอก (สวิตช์เปิด): การ์ดเดิม + ข้อความงบน้ำ ในการส่งครั้งเดียว", res.get("sent") is True and len(multi) == 1 and len(multi[0][1]) == 2 and len(texts) == 1
      and f"ไม่เกิน {exp['kg']:.1f} กก." in texts[0]["text"], (res, len(multi)))
check("ข้อความงบน้ำ: บอกผลรอบนี้ (ขึ้น 1.8) · ไม่มี UF/ผลเลือด", "รอบนี้น้ำหนักขึ้นมา 1.8 กก." in texts[0]["text"] and "UF" not in texts[0]["text"] and "Hb" not in texts[0]["text"], texts[0]["text"] if texts else "")
setting(ah.SWITCH_BUDGET, "off")
with app.test_request_context():
    res = bp.send_patient_summary(sA)
check("สรุปหลังฟอก (สวิตช์ปิด): ส่งการ์ดเดิมอย่างเดียว เหมือนก่อนมีฟีเจอร์", res.get("sent") is True and len(multi) == 2 and len(multi[1][1]) == 1, (res, [len(m[1]) for m in multi]))
r = c.post(f"/hd/api/v1/aftercare/budgets/hn/{A}/revoke", headers=DOC)
bm = {x["hn"]: x for x in c.get("/hd/api/v1/aftercare/budgets", headers=NUR).get_json()["rows"] if x["hn"] in HNS}
check("ยกเลิกการเห็นชอบ: ค่าเห็นชอบหาย ค่าที่เสนอยังอยู่", r.status_code == 200 and bm[A]["approved_kg"] is None and bm[A]["proposed_kg"] == exp["kg"], bm[A])

# ── 8) ไม่แตะข้อมูลการรักษา ──
conn.rollback()
cur.execute("SELECT uf_goal, pre_weight, post_weight, status FROM hd_sessions WHERE id = %s", (sA,))
_s = cur.fetchone()
check("รอบฟอกไม่ถูกแก้ (UF เป้า/น้ำหนัก/สถานะ)", _s[0] is None and float(_s[1]) == 61.8 and float(_s[2]) == 60.0 and _s[3] == "completed", _s)
cur.execute("SELECT dry_weight FROM hd_patient_mapping WHERE hn = %s", (A,))
check("น้ำหนักแห้งไม่ถูกแก้", float(cur.fetchone()[0]) == 60.0)

wipe()
conn.close()
print("\nผลรวม:", "ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
