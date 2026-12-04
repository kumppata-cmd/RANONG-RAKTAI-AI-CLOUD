"""4 ธ.ค. 2569 — 📋 กระดานเช็คอินก่อนฟอก — PG จริง + Flask จริง · อ่านอย่างเดียว"""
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

from hd_module import attendance as att  # noqa: E402
from hd_module import blueprint as bp  # noqa: E402
from hd_module import order_ack as oa  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

TH = timezone(timedelta(hours=7))
today = datetime.now(TH).date()
tomorrow = today + timedelta(days=1)
DAYS = ["จ", "อ", "พ", "พฤ", "ศ", "ส", "อา"]
A, B, C, D, E = "90951", "90952", "90953", "90954", "90955"
ALL = [A, B, C, D, E]
conn = pgshim.connect()
cur = conn.cursor()
cur.execute(oa.SQL)
cur.execute(att.SQL)
conn.commit()


def wipe():
    for t in ("hd_prehd_checkins", "hd_attendance_reports", "hd_order_acks", "hd_patient_mapping"):
        cur.execute(f"DELETE FROM {t} WHERE hn = ANY(%s)", (ALL,))
    conn.commit()


wipe()
for hn, sh, dw, days, act in ((A, "morning", 60, DAYS[tomorrow.weekday()], True), (B, "morning", 55, DAYS[tomorrow.weekday()], True),
                              (C, "evening", None, DAYS[tomorrow.weekday()], True), (D, "morning", 50, DAYS[tomorrow.weekday()], True),
                              (E, "morning", 50, DAYS[tomorrow.weekday()], False)):
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active, schedule_days, default_shift, dry_weight) VALUES (%s,%s,%s,%s,%s,%s)",
                (hn, f"ทดสอบ <{hn}>", act, days, sh, dw))
cur.execute("INSERT INTO hd_prehd_checkins (hn, checkin_date, weight_home, symptoms, meds_taken, flagged) VALUES (%s,%s,62.5,'เจ็บอก','ครบ',TRUE) RETURNING id", (A, tomorrow))
ci_id = cur.fetchone()[0]
cur.execute("INSERT INTO hd_prehd_checkins (hn, checkin_date, weight_home, symptoms, meds_taken, flagged) VALUES (%s,%s,NULL,'ไม่มีอาการผิดปกติ','ครบ',FALSE)", (B, tomorrow))
cur.execute("INSERT INTO hd_attendance_reports (hn, report_date, status, reason) VALUES (%s,%s,'absent','ไม่สบาย')", (C, tomorrow))
cur.execute("INSERT INTO hd_order_acks (kind, ref_id, hn, summary, relayed, ack_by, ack_at) VALUES ('checkin', %s, %s, 'itest', TRUE, 'สมศรี', NOW())", (ci_id, A))
cur.execute("INSERT INTO hd_order_acks (kind, hn, summary, relayed) VALUES ('attend', %s, 'itest', TRUE)", (C,))
conn.commit()
cur.execute("SELECT COUNT(*) FROM hd_prehd_checkins"), None
n_before = {t: None for t in ("hd_prehd_checkins", "hd_attendance_reports", "hd_order_acks")}
for t in n_before:
    cur.execute(f"SELECT COUNT(*), COALESCE(MAX(id),0) FROM {t}")
    n_before[t] = cur.fetchone()

sent = []
app = Flask(__name__, template_folder="../hd_module/templates")
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
app.config["LINE_PUSH_FN"] = lambda to, msg: sent.append(msg) or True
app.config["PATIENT_LINE_ID_FN"] = lambda hn: "" if hn == D else "U" + hn
bp.push_nurse_group = lambda *a, **k: sent.append("group") or {"sent": True}
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


c = app.test_client()
with app.app_context():
    nurse = create_token(2, "nurse1", "nurse")
    aud = create_token(3, "aud1", "auditor")
H = {"Authorization": f"Bearer {nurse}"}
check("ไม่ล็อกอิน → เข้าไม่ได้", c.get("/hd/api/v1/checkins/board").status_code in (401, 403))
check("ผู้ตรวจสอบ (auditor) → เข้าไม่ได้", c.get("/hd/api/v1/checkins/board", headers={"Authorization": f"Bearer {aud}"}).status_code == 403)
r = c.get("/hd/api/v1/checkins/board?day=tomorrow", headers=H)
d = r.get_json() or {}
rows = {x["hn"]: x for x in d.get("rows", []) if x["hn"] in ALL}
check("พยาบาลเปิดได้ + วันที่ = พรุ่งนี้", r.status_code == 200 and d.get("date") == tomorrow.isoformat(), (r.status_code, d.get("date")))
check("รายชื่อ = ผู้ป่วย active ที่นัดวันนั้น (ไม่รวมคนจำหน่าย)", set(rows) == {A, B, C, D}, set(rows))
a = rows.get(A, {})
check("A: มีอาการ + น้ำหนักบ้านเทียบ DW", a.get("flagged") and a["checkin"]["symptoms"] == "เจ็บอก" and a["weight"] == {"home": 62.5, "dry": 60.0, "gain": 2.5, "pct": 4.2}, a)
check("A: รู้ว่าใครรับทราบ", a["ack"]["checkin"] and a["ack"]["checkin"]["by"] == "สมศรี" and a["ack"]["checkin"]["code"].startswith("C"), a.get("ack"))
b = rows.get(B, {})
check("B: ตอบปกติ ไม่มีน้ำหนัก", b.get("answered") and not b.get("flagged") and b.get("weight") is None and b["checkin"]["meds"] == "ครบ", b)
cc = rows.get(C, {})
check("C: แจ้งไม่มา + ยังไม่มีผู้รับ + รอบค่ำ", cc["attend"]["status"] == "absent" and cc["attend"]["reason"] == "ไม่สบาย" and cc["ack"]["attend"]["by"] == "" and cc["shift"] == "evening" and not cc["answered"], cc)
dd = rows.get(D, {})
check("รอบแรก: ไม่ถามสถานะผูก LINE (เร็ว)", d.get("linked") is False and dd.get("linked") is None and not dd.get("answered"), dd)
rl = c.get("/hd/api/v1/checkins/board?day=tomorrow&linked=1", headers=H).get_json() or {}
dl = {x["hn"]: x for x in rl.get("rows", [])}
check("รอบสอง (?linked=1): D ยังไม่ผูก LINE · ถามเฉพาะคนที่ยังไม่ตอบ", rl.get("linked") is True and dl[D]["linked"] is False and dl[A]["linked"] is None, (dl[D].get("linked"), dl[A].get("linked")))
keys = [x["hn"] for x in d["rows"] if x["hn"] in (A, B, D)]
check("เรียงในรอบ: มีอาการก่อน → ตอบแล้ว/ยังไม่ตอบ", keys[0] == A and keys[-1] == D, keys)
r2 = c.get("/hd/api/v1/checkins/board", headers=H)
d2 = r2.get_json() or {}
check("ค่าเริ่ม = วันนี้ · ไม่ปนคำตอบของพรุ่งนี้", d2.get("day") == "today" and d2.get("date") == today.isoformat()
      and not any(x["answered"] for x in d2.get("rows", []) if x["hn"] in ALL), d2.get("date"))
check("ไม่ส่ง LINE ใด ๆ", not sent, sent)
same = True
for t, v in n_before.items():
    cur.execute(f"SELECT COUNT(*), COALESCE(MAX(id),0) FROM {t}")
    same = same and tuple(cur.fetchone()) == tuple(v)
check("ไม่เขียนฐานข้อมูล (จำนวนแถวเท่าเดิม)", same)
page = (open(os.path.join(os.path.dirname(__file__), "..", "hd_module", "templates", "hd_checkins.html"), encoding="utf-8").read())
check("ชื่อที่มีอักขระ < > ถูก escape ในหน้า (ใช้ cbEsc)", "cbEsc(r.name" in page and "<" in a["name"])
wipe()
print("ALL OK" if ok else "FAILED")
sys.exit(0 if ok else 1)
