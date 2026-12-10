"""10 ธ.ค. 2569 — ⚙️ beds_batch: แดชบอร์ดเตียงแบบรวมรอบต้องให้ผล "เท่าเดิมทุกช่อง" · PG จริง + Flask จริง
สร้างข้อมูลทดสอบ 8 เตียง (ความดันหลายค่า · UF + เป้าที่ปรับ · alert · ตัวกรอง · heparin · flowsheet ·
รอบเก่าสำหรับลายนิ้วมือ IDH · แล็บ) แล้วเทียบ แบบเดิม กับ แบบรวมรอบ ทั้งตอน Kidney Twin เปิดและปิด"""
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

from hd_module import beds_batch as bb  # noqa: E402
from hd_module import blueprint as bp  # noqa: E402
from hd_module import ui_hub as uh  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

TODAY = datetime.now(timezone(timedelta(hours=7))).date()
NOW = datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None)
HNS = ["9096%d" % i for i in range(1, 9)]
conn = pgshim.connect()
cur = conn.cursor()
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def wipe():
    cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = ANY(%s)", (HNS,))
    pids = [r[0] for r in cur.fetchall()]
    if pids:
        cur.execute("SELECT id FROM hd_sessions WHERE patient_id = ANY(%s)", (pids,))
        sids = [r[0] for r in cur.fetchall()]
        if sids:
            for t in ("hd_vital_signs", "hd_uf_records", "hd_clinical_alerts", "hd_anticoagulation", "hd_flowsheet"):
                cur.execute(f"DELETE FROM {t} WHERE session_id = ANY(%s)", (sids,))
        for t in ("hd_dialyzer_tracking", "hd_prescriptions", "hd_lab_results", "hd_sessions"):
            cur.execute(f"DELETE FROM {t} WHERE patient_id = ANY(%s)", (pids,))
        cur.execute("DELETE FROM hd_patient_mapping WHERE id = ANY(%s)", (pids,))
    cur.execute("DELETE FROM hd_settings WHERE key = ANY(%s)", (["beds_batch", "idh_twin"],))
    conn.commit()
    uh.reset_cache()
    bp._SETTING_CACHE.clear()


def setting(key, val):
    cur.execute("INSERT INTO hd_settings (key, value) VALUES (%s,%s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (key, val))
    conn.commit()
    uh.reset_cache()
    bp._SETTING_CACHE.clear()


wipe()
# เตียงที่ชนกับข้อมูลทดสอบอื่นในวันนี้ → ใช้เตียง 11–18 รอบเย็น (เลี่ยงชุดทดสอบอื่นที่ใช้เตียงต้น ๆ)
cur.execute("DELETE FROM hd_sessions WHERE session_date = %s AND shift = 'evening' AND bed_number BETWEEN 11 AND 18 AND status <> 'completed' RETURNING id", (TODAY,))
conn.commit()
P, S = [], []
for i, hn in enumerate(HNS):
    cur.execute("""INSERT INTO hd_patient_mapping (hn, patient_name, is_active, dry_weight, date_of_birth, vascular_access)
                   VALUES (%s,%s,TRUE,%s,%s,'AVF') RETURNING id""", (hn, "ทดสอบรวมรอบ %d" % i, 48 + i * 3, "19%02d-03-0%d" % (45 + i * 4, i + 1)))
    pid = cur.fetchone()[0]
    P.append(pid)
    if i % 3 != 2:
        cur.execute("INSERT INTO hd_prescriptions (patient_id, duration_hours, effective_date, is_active) VALUES (%s,%s,%s,TRUE)", (pid, 4 if i % 2 else 4.5, TODAY))
    status = "scheduled" if i == 7 else "in_progress"
    cur.execute("""INSERT INTO hd_sessions (patient_id, bed_number, session_date, shift, status, started_at, uf_goal, pre_weight, heparin_dose)
                   VALUES (%s,%s,%s,'evening',%s,%s,%s,%s,%s) RETURNING id""",
                (pid, 11 + i, TODAY, status, (NOW - timedelta(minutes=40 + i * 25)) if status == "in_progress" else None,
                 [2500, 3.2, 1800, None, 4200, 900, 3000, 2000][i], [52.5, 55, None, 60.2, 64, 61, 68.4, 70][i],
                 "Heparin 2000/500" if i in (1, 4) else None))
    sid = cur.fetchone()[0]
    S.append(sid)
    if status != "in_progress":
        continue
    for k in range([0, 1, 3, 7, 5, 2, 6][i]):     # ความดันหลายค่า (เตียงแรกไม่มีเลย)
        cur.execute("""INSERT INTO hd_vital_signs (session_id, phase, recorded_at, sbp, dbp, heart_rate, temperature, spo2)
                       VALUES (%s,%s,%s,%s,%s,%s,36.6,98)""",
                    (sid, "pre" if k == 0 else "intra", NOW - timedelta(minutes=200 - k * 25 - i), 150 - k * (7 + i) + (i * 3) % 11, 80 - k, 70 + k * 2))
    if i == 3:   # ค่าที่ไม่มี SBP ต้องถูกข้าม
        cur.execute("INSERT INTO hd_vital_signs (session_id, phase, recorded_at, heart_rate) VALUES (%s,'intra',%s,88)", (sid, NOW))
    for k in range([2, 0, 4, 1, 3, 0, 5][i]):     # UF สะสม + อัตรา + เป้าที่ปรับบนเครื่อง
        cur.execute("INSERT INTO hd_uf_records (session_id, recorded_at, uf_removed, uf_rate, notes) VALUES (%s,%s,%s,%s,%s)",
                    (sid, NOW - timedelta(minutes=150 - k * 30), (300 * (k + 1)) if (i + k) % 4 else None, 600 + 50 * k + i * 40,
                     ("target=%d;extend=%d" % (2000 + i * 100, 15 * k)) if k in (1, 3) else None))
    for k in range([0, 1, 7, 2, 0, 3, 1][i]):     # alert (เกิน 5 รายการต้องตัดที่ 5 · เรียงตามความรุนแรง)
        cur.execute("""INSERT INTO hd_clinical_alerts (session_id, patient_id, alert_type, severity, message, title, acknowledged, created_at, physician_order)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (sid, pid, ["idh", "hypotension", "uf", "other"][k % 4], ["info", "warning", "critical"][(k + i) % 3], "ข้อความ %d" % k, "หัวข้อ %d" % k,
                     k == 6, NOW - timedelta(minutes=k * 3 + i), "สั่ง" if k == 2 else None))
    if i % 2 == 0:
        cur.execute("INSERT INTO hd_dialyzer_tracking (patient_id, dialyzer_type, reuse_count, max_reuse, status) VALUES (%s,'FX80',%s,12,'active')", (pid, i))
        cur.execute("INSERT INTO hd_dialyzer_tracking (patient_id, dialyzer_type, reuse_count, max_reuse, status) VALUES (%s,'ELISIO',%s,10,'active')", (pid, i + 1))
    if i in (0, 4, 5):
        cur.execute("INSERT INTO hd_anticoagulation (session_id, protocol, loading_dose, maintenance_dose, recorded_at) VALUES (%s,'heparin',2000,500,%s)", (sid, NOW - timedelta(minutes=30)))
        cur.execute("INSERT INTO hd_anticoagulation (session_id, protocol, loading_dose, maintenance_dose, recorded_at) VALUES (%s,'heparin',1500,%s,%s)", (sid, 400 + i, NOW - timedelta(minutes=10)))
    for k in range([3, 0, 5, 2, 0, 4, 1][i]):     # flowsheet ของรอบนี้ (Kidney Twin ใช้)
        cur.execute("INSERT INTO hd_flowsheet (session_id, slot_time, recorded_at, sbp, dbp, pr, ufr, total_uf) VALUES (%s,%s,%s,%s,70,%s,%s,%s)",
                    (sid, "%02d:00" % (8 + k), (NOW - timedelta(minutes=140 - k * 30)) if k != 2 else None, 140 - k * 9 - i, 72 + k, 650 + i * 10, 400 * (k + 1)))
    if i % 2 == 1:
        cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, hemoglobin, albumin) VALUES (%s,%s,%s,%s)", (pid, TODAY - timedelta(days=20), 9.5 + i / 4, 3.2 + i / 10))
        cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, hemoglobin, albumin) VALUES (%s,%s,%s,%s)", (pid, TODAY - timedelta(days=50), 8.0, 3.0))
    # รอบเก่า (ลายนิ้วมือ IDH + ประวัติ IDH): บางรอบมี flowsheet ครบ บางรอบต้องถอยไปใช้ vital + UF record
    for d in range([0, 3, 14, 5, 1, 8, 2][i]):
        cur.execute("""INSERT INTO hd_sessions (patient_id, bed_number, session_date, shift, status, started_at, uf_goal, pre_weight)
                       VALUES (%s,%s,%s,'morning','completed',%s,2500,60) RETURNING id""",
                    (pid, 11 + i, TODAY - timedelta(days=2 * (d + 1)), (NOW - timedelta(days=2 * (d + 1), hours=5)) if d % 3 else None))
        ps = cur.fetchone()[0]
        t0 = NOW - timedelta(days=2 * (d + 1), hours=5)
        if d % 4 != 1:
            for k in range(5 if d % 2 else 1):
                cur.execute("INSERT INTO hd_flowsheet (session_id, slot_time, recorded_at, sbp, total_uf) VALUES (%s,%s,%s,%s,%s)",
                            (ps, "%02d:00" % (6 + k), t0 + timedelta(minutes=45 * k), 150 - k * (4 + (d + i) % 9), 500 * k))
        if d % 4 in (1, 2):
            for k in range(4):
                cur.execute("INSERT INTO hd_vital_signs (session_id, phase, recorded_at, sbp) VALUES (%s,'intra',%s,%s)", (ps, t0 + timedelta(minutes=50 * k), 145 - k * (6 + d)))
                cur.execute("INSERT INTO hd_uf_records (session_id, recorded_at, uf_removed) VALUES (%s,%s,%s)", (ps, t0 + timedelta(minutes=50 * k - 5), 450 * k))
        if d % 3 == 0:
            cur.execute("INSERT INTO hd_clinical_alerts (session_id, patient_id, alert_type, severity, message, acknowledged) VALUES (%s,%s,'idh','warning','x',TRUE)", (ps, pid))
conn.commit()

# หยุดนาฬิกาของส่วนที่คิดจาก "เวลาปัจจุบัน" (UF Watch · Kidney Twin) เพื่อเทียบแบบเท่ากันเป๊ะ — เฉพาะในชุดทดสอบนี้
from hd_module import idh_twin as _tw  # noqa: E402
from hd_module import uf_watch as _uw  # noqa: E402

_FROZEN = datetime.now(timezone.utc)


class _FrozenDT(datetime):
    @classmethod
    def now(cls, tz=None):
        return _FROZEN if tz else _FROZEN.replace(tzinfo=None)


_uw.datetime = _FrozenDT
_tw.datetime = _FrozenDT

app = Flask(__name__)
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
bp._beds_cache_ttl = lambda: 0
c = app.test_client()
DOC = {"Authorization": "Bearer " + create_token(1, "it_bb_doc", "physician")}
NUR = {"Authorization": "Bearer " + create_token(2, "it_bb_nurse", "nurse")}
VOLATILE = ("waited_min",)


def run(batch):
    with app.test_request_context("/hd/api/v1/dashboard/beds?shift=evening"):
        st = {}
        out = bp._bed_dashboard_impl(_batch=batch, _stats=st)
        return out, st.get("cur")


def mine(payload):
    return [b for b in payload["beds"] if b.get("session_id") in S]


for twin in ("off", "on"):
    setting("idh_twin", twin)
    a, ca = run(False)
    b, cb = run(True)
    d = bb.diff_paths(a, b)
    check(f"Twin {twin}: ผลแบบรวมรอบ = แบบเดิมทุกช่อง", not d, d[:8])
    check(f"Twin {twin}: ไม่มี error ทั้งสองแบบ", not a["_debug_error"] and not b["_debug_error"], (a["_debug_error"], b["_debug_error"]))
    m = mine(a)
    check(f"Twin {twin}: ข้อมูลทดสอบขึ้นครบ 8 เตียง", len(m) == 8, len(m))
    filled = {k for x in m for k, v in x.items() if v not in (None, [], "")}
    need = {"current_vitals", "sbp_trend", "uf_goal", "uf_removed", "uf_watch", "idh_risk", "alerts", "dialyzer_type", "anticoag_drug", "anticoag_text"}
    check(f"Twin {twin}: ทุกส่วนที่รวมรอบมีข้อมูลจริงให้เทียบ", need <= filled, need - filled)
    check(f"Twin {twin}: alert ตัดที่ 5 และเรียงเหมือนเดิม", max(len(x["alerts"]) for x in m) == 5)
    if twin == "on":
        check("Twin on: คะแนน IDH ใช้ข้อมูลสด + มีลายนิ้วมือ", sum(1 for x in m if (x.get("idh_risk") or {}).get("live")) >= 6)
    print(f"   รอบที่ถามฐานข้อมูล: เดิม {ca.real} → รวมรอบ {cb.real} (ตอบจากหน่วยความจำ {cb.served})")
    check(f"Twin {twin}: ถามฐานข้อมูลน้อยลงเกินครึ่ง", cb.real * 2 < ca.real, (ca.real, cb.real))

# สวิตช์: ปิด/ไม่มีค่า = ใช้ cursor เดิม (ไม่ครอบ) · เปิด = ครอบ
setting("idh_twin", "on")
with app.test_request_context("/hd/api/v1/dashboard/beds?shift=evening"):
    st = {}
    bp._bed_dashboard_impl(_stats=st)
    check("สวิตช์ปิด (ค่าเริ่มต้น) → ไม่รวมรอบ", isinstance(st["cur"], bb.CountCursor))
    r_off = c.get("/hd/api/v1/dashboard/beds?shift=evening&fresh=1", headers=NUR).get_json()
setting("beds_batch", "on")
with app.test_request_context("/hd/api/v1/dashboard/beds?shift=evening"):
    st = {}
    bp._bed_dashboard_impl(_stats=st)
    check("สวิตช์เปิด → รวมรอบ", isinstance(st["cur"], bb.BatchCursor))
r_on = c.get("/hd/api/v1/dashboard/beds?shift=evening&fresh=1", headers=NUR).get_json()
check("หน้าแดชบอร์ดจริง: เปิดสวิตช์แล้วผลเท่าเดิม", not bb.diff_paths(r_off, r_on), bb.diff_paths(r_off, r_on)[:8])

# ตรวจสอบตัวเอง (แพทย์/แอดมินเท่านั้น · ไม่มีข้อมูลผู้ป่วยในคำตอบ)
r = c.get("/hd/api/v1/dashboard/beds/selfcheck?shift=evening", headers=DOC)
j = r.get_json()
check("selfcheck: เหมือนกัน + บอกเวลา/จำนวนรอบ", r.status_code == 200 and j["same"] and j["plain"]["db_rounds"] > j["batch"]["db_rounds"] > 0, j)
txt = r.get_data(as_text=True)
check("selfcheck: ไม่มีชื่อ/HN ในคำตอบ", "ทดสอบรวมรอบ" not in txt and not any(h in txt for h in HNS))
check("selfcheck: พยาบาลเรียกไม่ได้", c.get("/hd/api/v1/dashboard/beds/selfcheck?shift=evening", headers=NUR).status_code == 403)

# คำถามรวมรอบล้ม → ต้องถอยไปถามทีละเตียงและได้ผลเท่าเดิม
orig = bb._build
bb._build = lambda sql, kinds: "SELECT 1 FROM no_such_table_beds_batch"
try:
    b2, cb2 = run(True)
finally:
    bb._build = orig
a2, _ = run(False)
check("รวมรอบล้มทุกคำถาม → ถอยไปแบบเดิม ผลเท่าเดิม ไม่มี error", not bb.diff_paths(a2, b2) and not b2["_debug_error"], bb.diff_paths(a2, b2)[:6])

# อ่านอย่างเดียว
cur.execute("SELECT (SELECT COUNT(*) FROM hd_sessions), (SELECT COUNT(*) FROM hd_vital_signs), (SELECT COUNT(*) FROM hd_uf_records), (SELECT COUNT(*) FROM hd_clinical_alerts)")
before = tuple(cur.fetchone())
conn.commit()
run(True)
cur.execute("SELECT (SELECT COUNT(*) FROM hd_sessions), (SELECT COUNT(*) FROM hd_vital_signs), (SELECT COUNT(*) FROM hd_uf_records), (SELECT COUNT(*) FROM hd_clinical_alerts)")
check("แบบรวมรอบ = อ่านอย่างเดียว", tuple(cur.fetchone()) == before)
conn.commit()
# ───────── ⚙️ ws_helpers: ✓ Work Sheet · ป้าย 🎯 DW ใหม่ · BP หลังฟอก (อ่านอย่างเดียว) ─────────
setting("beds_batch", "off")
from hd_module import dw_order as dwo  # noqa: E402

bp._ensure_ws_table(pgshim.connect())
dwo._ready["ok"] = False
dwo.ensure(cur)
conn.commit()
cur.execute("INSERT INTO hd_worksheet_data (session_id) VALUES (%s) ON CONFLICT DO NOTHING", (S[1],))
cur.execute("INSERT INTO hd_dw_orders (patient_id, hn, from_dw, to_dw, status) VALUES (%s,%s,51,50.5,'pending')", (P[2], HNS[2]))
cur.execute("INSERT INTO hd_dw_orders (patient_id, hn, from_dw, to_dw, status, decided_at) VALUES (%s,%s,57,57.5,'confirmed',NOW() - INTERVAL '3 days')", (P[3], HNS[3]))
cur.execute("INSERT INTO hd_dw_orders (patient_id, hn, from_dw, to_dw, status, decided_at) VALUES (%s,%s,60,61,'confirmed',NOW() - INTERVAL '9 days')", (P[4], HNS[4]))
cur.execute("INSERT INTO hd_vital_signs (session_id, phase, recorded_at, sbp, dbp) VALUES (%s,'post',%s,132,78)", (S[1], NOW - timedelta(minutes=9)))
cur.execute("INSERT INTO hd_vital_signs (session_id, phase, recorded_at, sbp, dbp) VALUES (%s,'post',%s,128,74)", (S[1], NOW - timedelta(minutes=2)))
conn.commit()
off = c.get("/hd/api/v1/dashboard/beds?shift=evening&fresh=1", headers=NUR).get_json()
check("ws_helpers ปิด: ไม่มีช่อง ws_saved / dw_new บนการ์ดใด", not any(("ws_saved" in b or "dw_new" in b) for b in off["beds"]))
check("ws_helpers ปิด: API รอบเดียวตอบ enabled:false", c.get(f"/hd/api/v1/sessions/{S[1]}/nurse-helpers", headers=NUR).get_json() == {"enabled": False})
setting("ws_helpers", "on")
on = c.get("/hd/api/v1/dashboard/beds?shift=evening&fresh=1", headers=NUR).get_json()
by = {b["session_id"]: b for b in on["beds"] if b.get("session_id") in S}
check("ws_helpers เปิด: ✓ เฉพาะรอบที่บันทึก Work Sheet แล้ว", [sid for sid, b in by.items() if b.get("ws_saved")] == [S[1]])
check("ws_helpers เปิด: ป้าย DW — รอยืนยัน 1 · ยืนยันใน 7 วัน 1 · เกิน 7 วันไม่ขึ้น",
      by[S[2]].get("dw_new") == {"status": "pending", "from": 51.0, "to": 50.5, "days": None}
      and by[S[3]].get("dw_new") == {"status": "confirmed", "from": 57.0, "to": 57.5, "days": 3}
      and "dw_new" not in by[S[4]], (by[S[2]].get("dw_new"), by[S[3]].get("dw_new"), by[S[4]].get("dw_new")))
strip = lambda p: [{k: v for k, v in b.items() if k not in ("ws_saved", "dw_new")} for b in p["beds"]]  # noqa: E731
off2 = c.get("/hd/api/v1/dashboard/beds?shift=evening&fresh=1", headers=NUR).get_json()
check("ws_helpers เปิด: ช่องอื่นทุกช่องบนการ์ดเท่าเดิม", not bb.diff_paths(strip(off), strip(off2)), bb.diff_paths(strip(off), strip(off2))[:6])
h = c.get(f"/hd/api/v1/sessions/{S[1]}/nurse-helpers", headers=NUR).get_json()
check("API รอบเดียว: BP หลังฟอก = ค่าล่าสุด + ✓ Work Sheet", h["enabled"] and h["ws_saved"] and h["post_bp"]["sbp"] == 128 and h["post_bp"]["dbp"] == 74 and h["dw_new"] is None, h)
h2 = c.get(f"/hd/api/v1/sessions/{S[2]}/nurse-helpers", headers=NUR).get_json()
check("API รอบเดียว: ไม่มี BP หลังฟอก = None · มีป้าย DW รอยืนยัน", h2["post_bp"] is None and not h2["ws_saved"] and h2["dw_new"]["status"] == "pending", h2)
check("API รอบเดียว: ไม่พบรอบ = 404", c.get("/hd/api/v1/sessions/99999999/nurse-helpers", headers=NUR).status_code == 404)
setting("beds_batch", "on")
both = c.get("/hd/api/v1/dashboard/beds?shift=evening&fresh=1", headers=NUR).get_json()
check("เปิดพร้อมกัน beds_batch + ws_helpers: ผลเท่ากับเปิด ws_helpers อย่างเดียว", not bb.diff_paths(on, both), bb.diff_paths(on, both)[:6])

# ───────── ⚙️ prehd_start_time: ใช้ทางแก้เวลาเริ่มเดิม — ส่งแค่ started_time ต้องไม่แตะค่าอื่น ─────────
cur.execute("UPDATE hd_sessions SET status = 'in_progress', started_at = %s WHERE id = %s", (NOW - timedelta(minutes=5), S[7]))   # รอบที่เพิ่งกดเริ่ม ยังไม่มีบันทึกระหว่างฟอก
conn.commit()
cur.execute("SELECT pre_weight, uf_goal, heparin_dose, dialyzer_type, access_type, pre_symptoms, started_at FROM hd_sessions WHERE id = %s", (S[7],))
b4 = cur.fetchone()
conn.commit()
want = (b4[6] - timedelta(minutes=20))
hhmm = (want + timedelta(hours=7)).strftime("%H:%M")
r = c.put(f"/hd/api/v1/sessions/{S[7]}/pre-hd", headers=NUR, json={"started_time": hhmm, "reason": "late_start"})
cur.execute("SELECT pre_weight, uf_goal, heparin_dose, dialyzer_type, access_type, pre_symptoms, started_at FROM hd_sessions WHERE id = %s", (S[7],))
a4 = cur.fetchone()
conn.commit()
check("เวลาเริ่มจริง (ย้อน 20 นาที): บันทึกได้ และค่าอื่นของรอบไม่เปลี่ยน", r.status_code == 200 and tuple(a4[:6]) == tuple(b4[:6])
      and abs((a4[6] - want).total_seconds()) < 61, (r.status_code, r.get_json(), b4, a4))
fut = (datetime.now(timezone.utc) + timedelta(hours=7, minutes=30)).strftime("%H:%M")
r = c.put(f"/hd/api/v1/sessions/{S[7]}/pre-hd", headers=NUR, json={"started_time": fut, "reason": "late_start"})
cur.execute("SELECT started_at FROM hd_sessions WHERE id = %s", (S[7],))
check("เวลาเริ่มจริงในอนาคต: ถูกปฏิเสธ เวลาเดิมอยู่ครบ", r.status_code == 400 and cur.fetchone()[0] == a4[6], r.status_code)
conn.commit()
cur.execute("DELETE FROM hd_worksheet_data WHERE session_id = ANY(%s)", (S,))
cur.execute("DELETE FROM hd_dw_orders WHERE hn = ANY(%s)", (HNS,))
cur.execute("DELETE FROM hd_settings WHERE key = ANY(%s)", (["ws_helpers"],))
conn.commit()
wipe()
print("\nผล:", "ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
