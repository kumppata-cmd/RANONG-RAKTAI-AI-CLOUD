"""F9: Pre-HD LINE Reminder — ส่งข้อความแจ้งเตือนคนไข้ล่วงหน้า 1 วัน.

Separate from locked hd_schedule_reminder.
Called by background scheduler daily at 18:00.
"""
import logging
from datetime import date, timedelta, timezone, datetime as _dt

logger = logging.getLogger(__name__)

# Thai day abbreviations → weekday index (Mon=0)
_THAI_DAY_MAP = {
    "จ": 0, "อ": 1, "พ": 2, "พฤ": 3, "ศ": 4, "ส": 5, "อา": 6,
}


def _parse_schedule_days(schedule_text):
    """Parse 'จ/พ/ศ' → set of weekday indices."""
    if not schedule_text:
        return set()
    result = set()
    # Split by common separators
    import re
    parts = re.split(r"[/,\-\s.]+", schedule_text.strip())
    for p in parts:
        p = p.strip()
        if p in _THAI_DAY_MAP:
            result.add(_THAI_DAY_MAP[p])
    return result


def get_tomorrow_patients(db_url):
    """Get patients scheduled for tomorrow."""
    import psycopg2
    _thai_tz = timezone(timedelta(hours=7))
    thai_today = _dt.now(_thai_tz).date()
    tomorrow = thai_today + timedelta(days=1)
    tomorrow_weekday = tomorrow.weekday()  # Mon=0

    conn = psycopg2.connect(db_url, connect_timeout=5)
    with conn.cursor() as cur:
        cur.execute("""
            SELECT hn, patient_name, schedule_days, vascular_access
            FROM hd_patient_mapping
            WHERE is_active = TRUE AND schedule_days IS NOT NULL
              AND schedule_days != ''
        """)
        rows = cur.fetchall()
    conn.close()

    # 3 ธ.ค. 2569: ใช้ตัวอ่านวันนัดตัวเดียวกับเช็คอิน 06:30 / แดชบอร์ด (schedule_days.on_day — แก้ 2 ธ.ค.)
    try:
        from .schedule_days import on_day as _on_day
    except Exception:  # pragma: no cover
        _on_day = None
    patients = []
    for hn, name, sched, va in rows:
        hit = _on_day(sched, tomorrow_weekday) if _on_day else (tomorrow_weekday in _parse_schedule_days(sched))
        if hit:
            patients.append({
                "hn": hn, "name": name,
                "schedule": sched, "va": va,
            })
    return patients, tomorrow


def format_reminder_message(patient, tomorrow_date):
    """Format LINE reminder message."""
    thai_days = ["จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์", "อาทิตย์"]
    day_name = thai_days[tomorrow_date.weekday()]
    dd = tomorrow_date.strftime("%d/%m")

    return (
        f"🔔 แจ้งเตือนนัดฟอกเลือด\n"
        f"━━━━━━━━━━━━\n"
        f"สวัสดีครับ/ค่ะ คุณ{patient['name']}\n"
        f"📅 พรุ่งนี้ วัน{day_name} ({dd})\n"
        f"🏥 คลินิกระนอง รักษ์ไต\n"
        f"━━━━━━━━━━━━\n"
        f"📋 เตรียมตัวก่อนฟอก:\n"
        f"  ✅ ทานยาตามปกติ\n"
        f"  ✅ อาบน้ำให้สะอาด\n"
        f"  ✅ นำบัตร รพ. มาด้วย\n"
        f"  ✅ จำกัดน้ำและอาหารเค็ม\n"
        f"━━━━━━━━━━━━\n"
        f"หากมีอาการผิดปกติหรือต้องเลื่อนนัด\n"
        f"กรุณาแจ้งล่วงหน้า ผ่าน LINE หรือติดต่อ รพ.ระนอง"
    )


LINK_SENT_SQL = """
CREATE TABLE IF NOT EXISTS hd_prehd_link_sent (
    hn TEXT NOT NULL,
    for_date DATE NOT NULL,
    sent_at TIMESTAMPTZ DEFAULT NOW(),
    PRIMARY KEY (hn, for_date)
)
"""


def _default_line_id(hn, master_registry=None):
    """3 ธ.ค. 2569 (แพทย์สั่ง "ใช้ LINE id ตัวเดียวกับ 6:30"): ใช้ _resolve_patient_line_id ตัวเดียวกับเช็คอิน 06:30
    สาเหตุเดิม: วนหา reg_p.hn / reg_p.line_user_id ในทะเบียนกลาง (MasterPatientRegistry) ซึ่งไม่มีทั้ง 2 ช่อง
    (ทะเบียนกลางเก็บ clinic_hn และไม่เก็บ LINE id — LINE id อยู่ในตัวผูก LINE↔HN) → ทุกคน "no_line_id"
    (log 2 ธ.ค. 18:00: sent 0 / skipped 59) · master_registry ไม่ใช้แล้ว (คงพารามิเตอร์ไว้ให้ผู้เรียกเดิม)"""
    try:
        from .blueprint import _resolve_patient_line_id
        return _resolve_patient_line_id(hn) or ""
    except Exception as e:  # noqa: BLE001
        logger.info("pre_hd line id: %s", type(e).__name__)
        return ""


def _withdrawn_set(db_url, hns):
    """HN ที่ถอนความยินยอมรับข้อความ LINE (PDPA) — ทาง 06:30 เคารพอยู่แล้ว ทาง 18:00 เดิมไม่ได้ตรวจ"""
    out = set()
    if not hns:
        return out
    try:
        import psycopg2
        from .pdpa import status_for
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            with conn.cursor() as cur:
                for hn in hns:
                    try:
                        if (status_for(cur, hn).get("line_messaging") or {}).get("status") == "withdrawn":
                            out.add(hn)
                    except Exception:
                        conn.rollback()
                        break          # ตาราง consent ยังไม่มี/DB ขัดข้อง → เหมือนทาง 06:30 (ไม่กันใคร)
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.info("pre_hd consent check: %s", type(e).__name__)
    return out


def _mark_link_sent(db_url, hns, day):
    """จำว่าใครได้ลิงก์เช็คอินของวันนัดไปกับข้อความ 18:00 แล้ว — 06:30 จะส่งเฉพาะคนที่ยังไม่ได้"""
    if not hns:
        return
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            with conn.cursor() as cur:
                cur.execute(LINK_SENT_SQL)
                for hn in hns:
                    cur.execute("INSERT INTO hd_prehd_link_sent (hn, for_date) VALUES (%s, %s) ON CONFLICT DO NOTHING", (hn, day))
            conn.commit()
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("pre_hd link mark: %s", type(e).__name__)


def link_sent_hns(cur, day):
    """HN ที่ได้ลิงก์เช็คอินของวัน `day` ไปแล้วตอน 18:00 (ตารางยังไม่มี/ผิดพลาด = ว่าง → 06:30 ส่งทุกคนเหมือนเดิม)
    ใช้ได้ทั้ง connection แบบ autocommit (เช็คอิน 06:30 — SAVEPOINT ใช้ไม่ได้) และแบบ transaction (SAVEPOINT กันล้มทั้งก้อน)"""
    sp = False
    try:
        cur.execute("SAVEPOINT prehd_ls")
        sp = True
    except Exception:
        sp = False
    try:
        cur.execute("SELECT to_regclass('public.hd_prehd_link_sent') IS NOT NULL")   # 3 ธ.ค.: ทางอ่านไม่ใช้ DDL
        if not cur.fetchone()[0]:
            if sp:
                cur.execute("RELEASE SAVEPOINT prehd_ls")
            return set()
        cur.execute("SELECT hn FROM hd_prehd_link_sent WHERE for_date = %s", (day,))
        out = {r[0] for r in cur.fetchall()}
        if sp:
            cur.execute("RELEASE SAVEPOINT prehd_ls")
        return out
    except Exception as e:  # noqa: BLE001
        logger.info("prehd link_sent read: %s", type(e).__name__)
        if sp:
            try:
                cur.execute("ROLLBACK TO SAVEPOINT prehd_ls")
            except Exception:
                pass
        return set()


def send_pre_hd_reminders(push_fn, db_url, master_registry=None, append_fn=None, line_id_fn=None):
    """Send LINE reminders to all patients scheduled tomorrow.

    Args:
        push_fn: LINE push function (user_id, message)
        db_url: Database URL
        master_registry: ไม่ใช้แล้ว (3 ธ.ค. 2569) — LINE id ใช้ตัวหาเดียวกับเช็คอิน 06:30
        append_fn: ⚙️ prehd_single_message → ต่อท้ายลิงก์เช็คอินของวันนัด
        line_id_fn: hn → LINE id (ค่าเริ่ม = ตัวหาเดียวกับเช็คอิน 06:30)
    Returns:
        dict with sent count and details (details ไม่มีชื่อผู้ป่วย)
    """
    try:
        patients, tomorrow = get_tomorrow_patients(db_url)
    except Exception as e:
        logger.error("pre_hd_reminder DB error: %s", e)
        return {"sent": 0, "error": str(e)}

    if not patients:
        return {"sent": 0, "total_scheduled": 0, "message": "ไม่มีคนไข้นัดพรุ่งนี้"}

    sent = 0
    skipped = 0
    blocked = 0
    failed = 0
    details = []
    linked = []
    withdrawn = _withdrawn_set(db_url, [p["hn"] for p in patients])

    for p in patients:
        if p["hn"] in withdrawn:
            blocked += 1
            details.append({"hn": p["hn"], "status": "consent_withdrawn"})
            continue
        try:
            line_id = (line_id_fn(p["hn"]) if line_id_fn else _default_line_id(p["hn"], master_registry)) or None
        except Exception:
            line_id = None

        if not line_id:
            skipped += 1
            details.append({"hn": p["hn"], "status": "no_line_id"})
            continue

        msg = format_reminder_message(p, tomorrow)
        # 29 พ.ย. 2569 (แพ็ก 4.1c): ⚙️ prehd_single_message → แนบลิงก์เช็กอินของพรุ่งนี้ในข้อความเดียว (06:30 ไม่ส่งซ้ำ)
        has_link = False
        if append_fn:
            try:
                extra = append_fn(p, tomorrow)
                if extra:
                    msg = msg + "\n\n" + extra
                    has_link = True
            except Exception as _ae:  # noqa: BLE001
                logger.info("pre_hd append skipped: %s", _ae)
        try:
            ok = push_fn(line_id, msg)
            if ok is False:
                failed += 1
                details.append({"hn": p["hn"], "status": "push_failed"})
                continue
            sent += 1
            details.append({"hn": p["hn"], "status": "sent" + ("+link" if has_link else "")})
            if has_link:
                linked.append(p["hn"])
        except Exception as e:
            failed += 1
            logger.warning("Reminder send failed: %s", type(e).__name__)
            details.append({"hn": p["hn"], "status": f"error: {type(e).__name__}"})

    _mark_link_sent(db_url, linked, tomorrow)
    return {
        "sent": sent,
        "skipped": skipped,
        "blocked": blocked,
        "failed": failed,
        "with_checkin_link": len(linked),
        "total_scheduled": len(patients),
        "tomorrow": str(tomorrow),
        "details": details,
    }


def summary_for_log(result):
    """สรุปผลสำหรับ log — ไม่มีชื่อ/HN ผู้ป่วย (เดิม log ทั้ง details พร้อมชื่อจริง)"""
    if not isinstance(result, dict):
        return result
    return {k: v for k, v in result.items() if k != "details"}


def format_nurse_summary(result):
    """Format summary for nurse LINE group notification."""
    return (
        f"📋 สรุปนัดฟอกวันพรุ่งนี้ ({result.get('tomorrow','-')})\n"
        f"━━━━━━━━━━━━\n"
        f"📊 ทั้งหมด: {result.get('total_scheduled',0)} คน\n"
        f"✅ ส่ง LINE แจ้งเตือน: {result.get('sent',0)} คน\n"
        f"⚠️ ยังไม่ผูก LINE: {result.get('skipped',0)} คน\n"
        f"━━━━━━━━━━━━\n"
        f"กรุณาเตรียม Dialyzer และ VA supplies"
    )
