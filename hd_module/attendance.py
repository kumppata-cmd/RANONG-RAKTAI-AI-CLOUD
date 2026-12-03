"""🙋 ผู้ป่วยแจ้งไม่มา / ขอเลื่อน / มาสาย จากหน้าเช็คอิน (ระยะ 2 ข้อ 6 · แพทย์อนุมัติ 2 ธ.ค. 2569)

หน้าเช็คอิน (ลิงก์ 06:30 หรือแนบกับเตือน 18:00) มีข้อ "วันนี้มาฟอกได้ไหม" → บันทึก hd_attendance_reports
→ แจ้งกลุ่มพยาบาลทันที → ป้ายบนรายชื่อนัดวันนี้ใน Dashboard → พยาบาลกด "รับทราบ" หรือ "ยกเลิกรอบวันนี้"
(ยกเลิก = hd_sessions ที่ยัง scheduled ของวันนั้น → cancelled + เหตุผล "ผู้ป่วยแจ้งไม่มา: …" → นับใน no-show 90 วันเดิม)
ระบบไม่ยกเลิกรอบเอง · ⚙️ patient_absent_report: off (ค่าเริ่ม = หน้าเช็คอินเหมือนเดิม) · on
"""
import logging

logger = logging.getLogger(__name__)

SQL = """
CREATE TABLE IF NOT EXISTS hd_attendance_reports (
    id SERIAL PRIMARY KEY,
    hn TEXT NOT NULL,
    report_date DATE NOT NULL,
    status VARCHAR(12) NOT NULL,
    reason TEXT,
    note TEXT,
    wish_day TEXT,
    source VARCHAR(12) DEFAULT 'checkin',
    created_at TIMESTAMPTZ DEFAULT NOW(),
    handled_by VARCHAR(100),
    handled_at TIMESTAMPTZ,
    handled_action VARCHAR(20),
    UNIQUE (hn, report_date)
)
"""
STATUSES = ("absent", "reschedule", "late")
STATUS_TH = {"absent": "❌ มาไม่ได้วันนี้", "reschedule": "📅 ขอเลื่อนวันฟอก", "late": "⏰ จะมาสาย"}
REASONS = ("ไม่สบาย", "นอนโรงพยาบาล", "ติดธุระ", "เดินทางไม่ได้", "อื่นๆ")
_READY = {"ok": False}


def exists(cur):
    """ตารางมีจริงใน DB แล้วหรือยัง (ไม่ใช้ DDL · ไม่รอ lock)"""
    if _READY["ok"]:
        return True
    cur.execute("SELECT to_regclass('public.hd_attendance_reports') IS NOT NULL")
    ok = bool(cur.fetchone()[0])
    if ok:
        _READY["ok"] = True
    return ok


def ensure(cur):
    """ทางเขียนเท่านั้น (ผู้เรียก commit เอง) · 3 ธ.ค. 2569 (502 ตอน 08:17 และ 12:52):
    เดิมรัน CREATE TABLE ทุกครั้งที่ _READY ยังไม่ตั้ง แม้ในคำขออ่านของแดชบอร์ดที่ไม่ commit
    → ตารางไม่เคยถูกสร้างจริง และคำขอจากหลายเครื่องรอ lock ของ CREATE ของกันและกันจนเธรดหมด
    ตอนนี้ตารางสร้างตอนบูต (hd_module/__init__) · ที่นี่ตรวจก่อน สร้างเฉพาะเมื่อยังไม่มีจริง"""
    if not exists(cur):
        cur.execute(SQL)


def enabled(get_setting):
    try:
        return str(get_setting("patient_absent_report", "off") or "off").strip().lower() in ("on", "true", "1", "yes")
    except Exception:
        return False


def _clean(s, n):
    return " ".join(str(s or "").split())[:n]


def parse(data):
    """dict จากฟอร์ม → (status, reason, note, wish) · มาตามนัด/ไม่มีข้อมูล = ("come", …)"""
    st = str((data or {}).get("attend") or "come").strip().lower()
    if st not in STATUSES:
        return "come", "", "", ""
    reason = _clean(data.get("attend_reason"), 40)
    if reason not in REASONS:
        reason = "อื่นๆ" if reason else ""
    return st, reason, _clean(data.get("attend_note"), 160), _clean(data.get("attend_wish"), 60)


def save(cur, hn, day, status, reason="", note="", wish=""):
    """→ "saved" | "cleared" (เปลี่ยนใจมาตามนัด) | "none" """
    ensure(cur)
    if status not in STATUSES:
        cur.execute("DELETE FROM hd_attendance_reports WHERE hn = %s AND report_date = %s AND handled_at IS NULL RETURNING id", (hn, day))
        return "cleared" if cur.fetchone() else "none"
    cur.execute("""INSERT INTO hd_attendance_reports (hn, report_date, status, reason, note, wish_day)
                   VALUES (%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (hn, report_date) DO UPDATE SET status = EXCLUDED.status, reason = EXCLUDED.reason,
                       note = EXCLUDED.note, wish_day = EXCLUDED.wish_day, created_at = NOW(),
                       handled_by = NULL, handled_at = NULL, handled_action = NULL""",
                (hn, day, status, reason or None, note or None, wish or None))
    return "saved"


def group_text(name, hn, status, reason="", note="", wish="", base="", for_tomorrow=False):
    s = (f"🙋 ผู้ป่วยแจ้งผ่านเช็คอิน{' (นัดฟอกพรุ่งนี้)' if for_tomorrow else ''}: {name or ''} (HN {hn})\n"
         f"{STATUS_TH.get(status, status).replace('วันนี้', 'พรุ่งนี้') if for_tomorrow else STATUS_TH.get(status, status)}")
    if reason:
        s += f" · เหตุผล: {reason}"
    if wish:
        s += f"\n📅 วันที่สะดวก: {wish}"
    if note:
        s += f"\n💬 {note}"
    s += ("\n👉 โทรยืนยันกับผู้ป่วย · พรุ่งนี้กด รับทราบ/ยกเลิกรอบ ในรายชื่อนัดวันนี้ (Dashboard)" if for_tomorrow
          else "\n👉 โทรยืนยันกับผู้ป่วย แล้วกด รับทราบ/ยกเลิกรอบ ในรายชื่อนัดวันนี้ (Dashboard)")
    if base:
        s += f"\n{base}/hd/dashboard"
    return s


def patient_reply(status):
    if status == "absent":
        return "รับทราบค่ะ/ครับ 💚 พยาบาลจะโทรติดต่อกลับเพื่อนัดวันฟอกชดเชย — ถ้าอาการแย่ลงให้มาโรงพยาบาลทันที"
    if status == "reschedule":
        return "รับทราบค่ะ/ครับ 💚 พยาบาลจะโทรยืนยันวันใหม่ให้ — ระหว่างนี้ควบคุมน้ำและเกลือตามที่แพทย์แนะนำ"
    if status == "late":
        return "รับทราบค่ะ/ครับ 💚 พยาบาลจะเตรียมเตียงรอ เดินทางปลอดภัยนะคะ/ครับ"
    return ""


def day_map(cur, day):
    """{hn: {id, status, status_th, reason, note, wish, handled, action}} ของวันนั้น
    ทางอ่าน (แดชบอร์ด/สรุปเช้า): ห้าม DDL — ตารางยังไม่มี = ยังไม่มีใครแจ้ง → {}"""
    if not exists(cur):
        return {}
    cur.execute("""SELECT id, hn, status, reason, note, wish_day, handled_by, handled_action, created_at
                   FROM hd_attendance_reports WHERE report_date = %s""", (day,))
    out = {}
    for rid, hn, st, rs, nt, wd, hb, ha, at in cur.fetchall():
        out[str(hn)] = {"id": rid, "status": st, "status_th": STATUS_TH.get(st, st), "reason": rs or "", "note": nt or "",
                        "wish": wd or "", "handled": bool(hb), "handled_by": hb, "action": ha}
    return out


def handle(conn, rid, who, action="noted"):
    """พยาบาลจัดการ: noted (รับทราบ) | cancel_session (ยกเลิกรอบ scheduled ของวันนั้น) → {"ok", "cancelled"}"""
    if action not in ("noted", "cancel_session"):
        return {"ok": False, "error": "action"}
    with conn.cursor() as cur:
        ensure(cur)
        cur.execute("SELECT hn, report_date, status, reason FROM hd_attendance_reports WHERE id = %s", (rid,))
        r = cur.fetchone()
        if not r:
            conn.rollback()
            return {"ok": False, "error": "ไม่พบรายการ"}
        hn, day, st, reason = r
        n = 0
        if action == "cancel_session":
            why = ("ผู้ป่วยแจ้งไม่มา" if st == "absent" else "ผู้ป่วยขอเลื่อน (แจ้งไม่มา)") + (f": {reason}" if reason else "") + " (เช็คอิน)"
            cur.execute("""UPDATE hd_sessions s SET status = 'cancelled', cancel_reason = %s
                           FROM hd_patient_mapping p
                           WHERE p.id = s.patient_id AND p.hn = %s AND s.session_date = %s AND s.status = 'scheduled'
                           RETURNING s.id""", (why[:200], hn, day))
            n = len(cur.fetchall())
        cur.execute("""UPDATE hd_attendance_reports SET handled_by = %s, handled_at = NOW(), handled_action = %s
                       WHERE id = %s""", ((who or "")[:100], action, rid))
    conn.commit()
    return {"ok": True, "cancelled": n, "hn": hn}
