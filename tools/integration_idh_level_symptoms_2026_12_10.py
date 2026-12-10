"""10 ธ.ค. 2569 — 🟡 ความดันตก "แบบ A" (⚙️ idh_line_level) + ติ๊กอาการ (⚙️ intra_symptoms) · PG จริง + Flask API จริง
ผ่านทางบันทึก BP จริง (วัด BP ด่วน) — ดูว่า LINE ออกเมื่อไร และแจ้งเตือนบนหน้าเว็บยังครบ"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ.setdefault("JWT_SECRET", "integration-secret-0123456789abcdef")
from flask import Flask  # noqa: E402

from hd_module import blueprint as bp  # noqa: E402
from hd_module import ui_hub as uh  # noqa: E402
from hd_module import vital_alerts as va  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

HN = "90971"
KEYS = ["idh_line_level", "idh_level_cfg", "intra_symptoms", "idh_line_once", "idh_line_sbp"]
conn = pgshim.connect()
cur = conn.cursor()
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def setting(k, v):
    if v is None:
        cur.execute("DELETE FROM hd_settings WHERE key = %s", (k,))
    else:
        cur.execute("INSERT INTO hd_settings (key, value) VALUES (%s,%s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (k, v))
    conn.commit()
    bp._SETTING_CACHE.clear()
    uh.reset_cache()


cur.execute("SELECT value FROM hd_settings WHERE key = 'alert_recipients'")
_old_rcpt = cur.fetchone()
for k in KEYS:
    setting(k, None)
cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s", (HN,))
r = cur.fetchone()
if r:
    pid = r[0]
else:
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, is_active, schedule_days) VALUES (%s,'ทดสอบ ระดับเตือน',60.0,TRUE,'mon,wed,fri') RETURNING id", (HN,))
    pid = cur.fetchone()[0]
conn.commit()
sent = []
app = Flask(__name__)
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
app.config["LINE_PUSH_FN"] = lambda to, msg: sent.append((to, msg)) or True
H = {"Authorization": f"Bearer {create_token(2, 'nurse.test', 'nurse')}"}
c = app.test_client()
setting("alert_recipients", "Udoc")
setting("idh_twin", "off")
SIDS = []


def new_session(bed):
    cur.execute("UPDATE hd_sessions SET status = 'completed' WHERE patient_id = %s AND status::text IN ('in_progress','scheduled')", (pid,))
    cur.execute("INSERT INTO hd_sessions (patient_id, bed_number, status, session_date, shift, uf_goal, started_at) VALUES (%s,%s,'in_progress',CURRENT_DATE,'morning',2000,NOW() - INTERVAL '2 hours') RETURNING id", (pid, bed))
    s = cur.fetchone()[0]
    cur.execute("INSERT INTO hd_vital_signs (session_id, phase, recorded_at, sbp, dbp, heart_rate) VALUES (%s,'pre',NOW() - INTERVAL '115 minutes',160,90,78)", (s,))
    conn.commit()
    SIDS.append(s)
    return s


def bp_now(sid, sbp, age_min=6):
    """วัด BP ด่วน 1 ครั้ง โดยเลื่อนค่าก่อนหน้าให้เก่าลง age_min นาที (ยังอยู่ในช่วงกันซ้ำ 30 นาที) → ข้อความ LINE ที่ออก"""
    cur.execute("UPDATE hd_vital_signs SET recorded_at = recorded_at - make_interval(mins => %s) WHERE session_id = %s", (age_min, sid))
    cur.execute("UPDATE hd_clinical_alerts SET created_at = created_at - make_interval(mins => %s) WHERE session_id = %s", (age_min, sid))
    conn.commit()
    va._LAST_PUSH.clear()
    n0 = len(sent)
    rr = c.post(f"/hd/api/v1/sessions/{sid}/quick-vital", headers=H, json={"sbp": sbp, "dbp": 70, "hr": 84})
    assert rr.status_code == 200, (rr.status_code, rr.data[:200])
    return [m for _, m in sent[n0:]]


def alerts(sid, kind="idh"):
    cur.execute("SELECT message FROM hd_clinical_alerts WHERE session_id = %s AND alert_type = %s ORDER BY id", (sid, kind))
    out = [r[0] for r in cur.fetchall()]
    conn.commit()
    return out


# ───────── สวิตช์ปิด (ค่าเริ่มต้น) = เหมือนเดิม: ลด ≥20 ส่ง LINE ทันทีแม้ SBP ยังสูง ─────────
s0 = new_session(26)
m = bp_now(s0, 132)
check("ปิด: 160→132 ส่ง LINE 🟡 เหมือนเดิม ไม่มีบรรทัดแนวโน้ม", len(m) == 1 and "ความดันตก (IDH)" in m[0] and "📈" not in m[0], m)
m = bp_now(s0, 105)
check("ปิด: 105 ภายใน 30 นาที ถูกกันซ้ำเหมือนเดิม (ไม่มี LINE ไม่มีรายการใหม่)", m == [] and len(alerts(s0)) == 1, (m, alerts(s0)))

# ───────── แบบ A เปิด ─────────
setting("idh_line_level", "on")
s1 = new_session(27)
m = bp_now(s1, 133)
check("A: 160→133 = เฝ้าดู — มีแจ้งเตือนบนหน้าเว็บ แต่ไม่ส่ง LINE", m == [] and len(alerts(s1)) == 1, (m, alerts(s1)))
m = bp_now(s1, 124)
check("A: 124 ยังไม่ถึงเกณฑ์ — เงียบ และไม่สร้างรายการซ้ำใน 30 นาที", m == [] and len(alerts(s1)) == 1, (m, alerts(s1)))
m = bp_now(s1, 106)
check("A: 106 (ลด 54) ถึงเกณฑ์ภายใน 30 นาทีของรายการเฝ้าดู → ส่ง LINE ทันที ไม่รอ", len(m) == 1 and "(160 → 106)" in m[0] and len(alerts(s1)) == 2, (m, alerts(s1)))
check("A: ข้อความมีแนวโน้ม 3 ค่าล่าสุด + HR", m and "📈 แนวโน้ม SBP 133 → 124 → 106 · HR 84" in m[0], m)
m = bp_now(s1, 98)
check("A: 98 รอบเดียวกัน → ไม่ส่ง 🟡 ซ้ำ", m == [], m)
m = bp_now(s1, 86)
check("A: 86 → 🔴 วิกฤต ส่งเหมือนเดิม", len(m) == 1 and "วิกฤต" in m[0], m)

s2 = new_session(28)
m = bp_now(s2, 112)
check("A: 160→112 ลด 48 แต่ SBP ≥110 = เฝ้าดู ไม่ส่ง", m == [], m)
m = bp_now(s2, 99, age_min=40)
check("A: 99 (<100) → ส่ง 1 ครั้ง", len(m) == 1, m)
m = bp_now(s2, 97, age_min=40)
check("A: 97 หลังพ้นช่วงกันซ้ำ มีรายการใหม่บนเว็บ แต่ไม่ส่ง LINE ซ้ำ", m == [] and len(alerts(s2)) == 3, (m, alerts(s2)))

setting("idh_level_cfg", "110,120,20")
s3 = new_session(29)
m = bp_now(s3, 118)
check("A: ปรับเกณฑ์เป็น 110,120,20 → 160→118 ส่ง", len(m) == 1, m)
setting("idh_level_cfg", "abc")
check("A: เกณฑ์ผิดรูป → ใช้ค่าเริ่มต้น 100,110,30", va.level_cfg(bp.get_setting_value) == (100, 110, 30))
setting("idh_level_cfg", None)

# แบบ A ใช้แทน idh_line_once
setting("idh_line_once", "on")
s4 = new_session(30)
m = bp_now(s4, 135)
check("A + ส่งครั้งเดียวต่อรอบ เปิดคู่กัน → ใช้แบบ A (135 ไม่ส่ง)", m == [], m)
setting("idh_line_once", None)

# ตัวกรองพัง → ส่ง (ไม่เงียบ)
_orig = va.level_filter
va.level_filter = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
try:
    s5 = new_session(31)
    m = bp_now(s5, 134)
    check("A: ตัวกรองพัง → ส่ง LINE ตามเดิม และ BP ยังถูกบันทึก", len(m) == 1, m)
finally:
    va.level_filter = _orig
setting("idh_line_level", None)

# ───────── ติ๊กอาการ ─────────
def sym(sid, items):
    va._LAST_PUSH.clear()
    n0 = len(sent)
    rr = c.post(f"/hd/api/v1/sessions/{sid}/intra-symptoms", headers=H, json={"symptoms": items})
    return rr, [m for _, m in sent[n0:]]


s6 = new_session(32)
rr, m = sym(s6, ["ตะคริว"])
check("อาการ ปิด: ตอบ enabled:false ไม่บันทึกอะไร", rr.get_json() == {"enabled": False} and m == [] and not alerts(s6, "idh_sym") and not alerts(s6, "symptom"))
setting("intra_symptoms", "on")
setting("idh_line_level", "on")
m0 = bp_now(s6, 150)
rr, m = sym(s6, ["ตะคริว", "ไม่อยู่ในรายการ"])
j = rr.get_json()
check("อาการ: ตะคริวอย่างเดียว BP ปกติ → บันทึก + ขึ้นเว็บ (info) ไม่ส่ง LINE", rr.status_code == 200 and j["symptoms"] == ["ตะคริว"] and j["alert"]["severity"] == "info" and m == [] and m0 == [], (j, m))
cur.execute("SELECT symptoms FROM hd_vital_signs WHERE id = %s", (j["vital_id"],))
check("อาการ: เก็บลง BP ล่าสุดของรอบ", cur.fetchone()[0] == "ตะคริว")
conn.commit()
m0 = bp_now(s6, 128, age_min=40)
rr, m = sym(s6, ["หน้ามืด/เวียนหัว", "เหงื่อแตก/ตัวเย็น"])
j = rr.get_json()
check("อาการ: 160→128 แบบ A ไม่ส่ง แต่มีอาการ → ส่ง LINE 'ความดันตกมีอาการ'", m0 == [] and len(m) == 1 and "ความดันตกมีอาการ" in m[0] and "หน้ามืด/เวียนหัว, เหงื่อแตก/ตัวเย็น" in m[0] and j["line_sent"] == 1, (m0, m, j))
rr, m = sym(s6, ["คลื่นไส้/อาเจียน"])
check("อาการ: ติ๊กซ้ำภายใน 30 นาที → ไม่ส่ง LINE ซ้ำ", rr.status_code == 200 and m == [], m)
rr, m = sym(s6, ["แน่นหน้าอก"])
check("อาการ: แน่นหน้าอกภายใน 30 นาทีหลังแจ้งอาการอื่น → ยังส่ง LINE (ธงแดงใหม่)", len(m) == 1 and "แน่นหน้าอก" in m[0], m)
rr, m = sym(s6, ["แน่นหน้าอก"])
check("อาการ: แน่นหน้าอกซ้ำ → ไม่ส่งซ้ำ", m == [], m)
s7 = new_session(33)
bp_now(s7, 155)
rr, m = sym(s7, ["แน่นหน้าอก"])
check("อาการ: แน่นหน้าอก (ธงแดง) BP ไม่ตก → ส่ง LINE", len(m) == 1 and "แน่นหน้าอก" in m[0], m)
rr, _ = sym(s7, [])
check("อาการ: ไม่เลือกอะไร → 400", rr.status_code == 400)
rr, _ = sym(99999999, ["ตะคริว"])
check("อาการ: ไม่พบรอบ → 404", rr.status_code == 404)
cur.execute("UPDATE hd_sessions SET status = 'completed' WHERE id = %s", (s7,))
conn.commit()
rr, m = sym(s7, ["ตะคริว"])
check("อาการ: รอบจบแล้ว → 400 ไม่ส่ง", rr.status_code == 400 and m == [])
check("อาการ: ข้อความ LINE ของอาการไม่ทำให้แบบ A เข้าใจว่าส่ง 🟡 ไปแล้ว", va._prior_qualified(cur, s6, va.LEVEL_DEFAULT, 160) is False)
conn.commit()

# ───────── เก็บกวาด ─────────
for k in KEYS:
    setting(k, None)
setting("alert_recipients", _old_rcpt[0] if _old_rcpt else None)
cur.execute("DELETE FROM hd_clinical_alerts WHERE session_id = ANY(%s)", (SIDS,))
cur.execute("DELETE FROM hd_vital_signs WHERE session_id = ANY(%s)", (SIDS,))
cur.execute("UPDATE hd_sessions SET status = 'completed' WHERE id = ANY(%s)", (SIDS,))
conn.commit()
print("\nผล:", "ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
