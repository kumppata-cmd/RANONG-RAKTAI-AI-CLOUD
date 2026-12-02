"""3 ธ.ค. 2569 — ข้อความรวม 18:00 (เตือนฟอก + ลิงก์เช็คอิน ตอบได้ตั้งแต่เย็น) — PG จริง + Flask จริง (LINE ปลอม)
1) 18:00 หา LINE id ด้วยตัวเดียวกับ 06:30 (PATIENT_LINE_ID_FN) — เดิมได้ 0/59
2) ข้ามคนถอนความยินยอม · log ไม่มีชื่อ · จำว่าใครได้ลิงก์
3) ลิงก์ของพรุ่งนี้ เปิด/ส่งคำตอบได้ตั้งแต่เย็น → บันทึกเป็นวันนัด · แจ้งไม่มา → กลุ่ม "นัดฟอกพรุ่งนี้"
4) 06:30 (สวิตช์เปิด) ส่งเฉพาะคนที่ยังไม่ได้ลิงก์ 18:00 · สวิตช์ปิด = ส่งทุกคนเหมือนเดิม"""
import os
import sys
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ["JWT_SECRET"] = "integration-secret-0123456789abcdef"
from flask import Flask  # noqa: E402

from hd_module import blueprint as bp  # noqa: E402
from hd_module import patient_engage as pe  # noqa: E402
from hd_module import pre_hd_reminder as phr  # noqa: E402

TH = timezone(timedelta(hours=7))
today = datetime.now(TH).date()
tomorrow = today + timedelta(days=1)
DAYS = ["จ", "อ", "พ", "พฤ", "ศ", "ส", "อา"]
HN_A, HN_B, HN_C, HN_D = "90981", "90982", "90983", "90984"   # A ผูก LINE · B ไม่ผูก · C ถอนยินยอม · D ผูก (วันนี้)
ALL = (HN_A, HN_B, HN_C, HN_D)

conn = pgshim.connect()
cur = conn.cursor()
cur.execute(phr.LINK_SENT_SQL)
for t, col in (("hd_prehd_checkins", "hn"), ("hd_prehd_link_sent", "hn"), ("hd_consents", "hn")):
    try:
        cur.execute(f"DELETE FROM {t} WHERE {col} = ANY(%s)", (list(ALL),))
        conn.commit()
    except Exception:
        conn.rollback()
try:
    cur.execute("DELETE FROM hd_attendance_reports WHERE hn = ANY(%s)", (list(ALL),))
    conn.commit()
except Exception:
    conn.rollback()
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", (list(ALL),))
for hn, d in ((HN_A, tomorrow), (HN_B, tomorrow), (HN_C, tomorrow), (HN_D, today)):
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active, schedule_days) VALUES (%s,%s,TRUE,%s)",
                (hn, f"ทดสอบ {hn}", DAYS[d.weekday()]))
conn.commit()
consent_ok = True
try:
    from hd_module import pdpa
    cur.execute("SELECT 1 FROM information_schema.tables WHERE table_name = 'hd_consents'")
    if cur.fetchone():
        cur.execute("""INSERT INTO hd_consents (hn, consent_type, status, via, notice_version)
                       VALUES (%s, 'line_messaging', 'withdrawn', 'test', 'v1')""", (HN_C,))
        conn.commit()
    else:
        consent_ok = False
except Exception as e:
    conn.rollback()
    consent_ok = False
    print("  (ข้ามเทสต์ consent:", type(e).__name__, ")")

LINE = {HN_A: "Ua", HN_C: "Uc", HN_D: "Ud"}
pushes, group = [], []
app = Flask(__name__, template_folder="../hd_module/templates")
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
app.register_blueprint(bp.hd_web)
app.config["PATIENT_LINE_ID_FN"] = lambda hn: LINE.get(hn, "")
app.config["LINE_PUSH_FN"] = lambda to, msg: pushes.append((to, msg)) or True
bp.push_nurse_group = lambda msg, fallback_recipients=True: group.append(msg) or True
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


# ── 1+2) 18:00 ──
with app.app_context():
    real_get = phr.get_tomorrow_patients

    def only_ours(db_url):
        pts, tm = real_get(db_url)
        return [p for p in pts if p["hn"] in ALL], tm
    phr.get_tomorrow_patients = only_ours
    r = phr.send_pre_hd_reminders(app.config["LINE_PUSH_FN"], "local", None, append_fn=pe.prehd_append_text)
    phr.get_tomorrow_patients = real_get
check("พบผู้ป่วยนัดพรุ่งนี้ 3 คน (A B C)", r.get("total_scheduled") == 3, r)
check("A ได้ข้อความรวม (LINE id ตัวเดียวกับ 06:30)", [t for t, _ in pushes] == ["Ua"], pushes)
check("B ไม่ผูก LINE → skipped", r.get("skipped") == 1, r)
if consent_ok:
    check("C ถอนความยินยอม → ไม่ส่ง", r.get("blocked") == 1, r)
msg = pushes[0][1] if pushes else ""
check("ข้อความเดียวมีทั้งเตือนนัด + ลิงก์ของพรุ่งนี้", "แจ้งเตือนนัดฟอกเลือด" in msg and f"/hd/checkin/{HN_A}.{tomorrow:%Y%m%d}." in msg, msg[:200])
check("บอกให้ตอบได้ตั้งแต่เย็น + ไป รพ. ถ้าอาการรุนแรง", "ตั้งแต่เย็นนี้" in msg and "1669" in msg)
check("สรุปสำหรับ log ไม่มีชื่อ/HN", "details" not in phr.summary_for_log(r) and "ทดสอบ" not in str(phr.summary_for_log(r)))
check("details ไม่มีชื่อผู้ป่วย", all("name" not in d for d in r.get("details", [])))
cur.execute("SELECT hn FROM hd_prehd_link_sent WHERE for_date = %s AND hn = ANY(%s)", (tomorrow, list(ALL)))
check("จำว่า A ได้ลิงก์ของพรุ่งนี้", [x[0] for x in cur.fetchall()] == [HN_A])

# ── 3) ตอบตั้งแต่เย็น ──
c = app.test_client()
tok = msg.split("/hd/checkin/")[1].split("?")[0]
saved_hour = pe.EVENING_FROM_HOUR
pe.EVENING_FROM_HOUR = 0          # จำลอง "หลัง 17:00 ของวันนี้"
page = c.get(f"/hd/checkin/{tok}").get_data(as_text=True)
check("หน้าเช็คอินเปิดได้ตอนเย็น + ข้อความแบบพรุ่งนี้", "เช็คอินก่อนมาฟอกพรุ่งนี้" in page and "หมดอายุ" not in page, page[:300])
check("ตอนเย็นไม่ถามน้ำหนัก (ให้ใส่พรุ่งนี้เช้า)", 'type="hidden" id="wt"' in page)
bp._SETTING_CACHE.clear()
cur.execute("INSERT INTO hd_settings (key, value) VALUES ('patient_absent_report','on') ON CONFLICT (key) DO UPDATE SET value='on'")
conn.commit()
rr = c.post("/hd/api/v1/prehd/submit", json={"token": tok, "weight_home": None, "symptoms": [], "meds_taken": "ครบ",
                                             "attend": "absent", "attend_reason": "ไม่สบาย"})
d = rr.get_json() or {}
check("ส่งคำตอบตอนเย็นได้", rr.status_code == 200 and d.get("ok"), (rr.status_code, d))
cur.execute("SELECT checkin_date FROM hd_prehd_checkins WHERE hn = %s", (HN_A,))
row = cur.fetchone()
check("บันทึกเป็นวันนัด (พรุ่งนี้)", row and row[0] == tomorrow, row)
check("แจ้งกลุ่มพยาบาลว่าเป็นนัดพรุ่งนี้", group and "นัดฟอกพรุ่งนี้" in group[-1] and "มาไม่ได้พรุ่งนี้" in group[-1], group[-1:] or group)
pe.EVENING_FROM_HOUR = saved_hour
check("ลิงก์พรุ่งนี้ใช้ไม่ได้ก่อน 17:00", pe.parse_token("checkin", tok, 1, evening_from_hour=17,
                                                         now=datetime.combine(today, datetime.min.time()).replace(hour=16, tzinfo=TH))[0] is None)
check("ใช้ได้ตั้งแต่ 17:00", pe.parse_token("checkin", tok, 1, evening_from_hour=17,
                                            now=datetime.combine(today, datetime.min.time()).replace(hour=17, tzinfo=TH))[0] == HN_A)
check("ไม่ส่ง evening_from_hour = แบบเดิม (ใช้ไม่ได้)", pe.parse_token("checkin", tok, 1)[0] is None)

# ── 4) 06:30 ──
cur.execute("INSERT INTO hd_prehd_link_sent (hn, for_date) VALUES (%s, %s) ON CONFLICT DO NOTHING", (HN_D, today))
conn.commit()
real_resolve = bp._resolve_patient_line_id
pushes.clear()
with app.app_context():
    r1 = pe.send_prehd_checkins(app.config["LINE_PUSH_FN"], "local", skip_linked=True)
got_d = [t for t, _ in pushes if t == "Ud"]
check("สวิตช์เปิด: D ได้ลิงก์ไปแล้วตอน 18:00 → 06:30 ไม่ส่งซ้ำ", not got_d and r1.get("had_link_1800", 0) >= 1, r1)
pushes.clear()
with app.app_context():
    r2 = pe.send_prehd_checkins(app.config["LINE_PUSH_FN"], "local", skip_linked=False)
check("สวิตช์ปิด: 06:30 ส่ง D เหมือนเดิม", [t for t, _ in pushes if t == "Ud"] == ["Ud"], r2)
cur.execute("DELETE FROM hd_prehd_link_sent WHERE hn = %s", (HN_D,))
conn.commit()
pushes.clear()
with app.app_context():
    r3 = pe.send_prehd_checkins(app.config["LINE_PUSH_FN"], "local", skip_linked=True)
check("สวิตช์เปิดแต่ 18:00 ส่งไม่ถึง → 06:30 ยังส่ง (ไม่มีใครตกหล่น)", [t for t, _ in pushes if t == "Ud"] == ["Ud"], r3)

# cleanup
cur.execute("DELETE FROM hd_settings WHERE key = 'patient_absent_report'")
for t in ("hd_prehd_checkins", "hd_prehd_link_sent", "hd_attendance_reports", "hd_consents"):
    try:
        cur.execute(f"DELETE FROM {t} WHERE hn = ANY(%s)", (list(ALL),))
        conn.commit()
    except Exception:
        conn.rollback()
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", (list(ALL),))
conn.commit()
print("ALL OK" if ok else "FAILED")
sys.exit(0 if ok else 1)
