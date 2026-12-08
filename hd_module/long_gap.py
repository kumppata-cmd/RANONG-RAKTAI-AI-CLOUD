"""8 ธ.ค. 2569 — เตือนผู้ป่วยก่อนช่วงเว้นฟอก 2 วัน (ขั้น 4 · แพทย์อนุมัติ 8 ธ.ค. 2569)

⚙️ long_gap_reminder (ค่าเริ่มต้น off — ปิดอยู่ = ไม่ทำอะไรเลย ไม่สร้างตาราง ไม่ส่งข้อความ)
ส่งถึง: ผู้ป่วยที่ **แพทย์เห็นชอบงบน้ำส่วนตัวแล้ว** เท่านั้น (แพทย์เป็นผู้เลือกว่าใครอยู่ในโปรแกรม)
เมื่อไร: วันที่ฟอกเสร็จและรอบถัดไปตามตารางห่าง ≥ 3 วันปฏิทิน (เช่น ศ→จ, ส→อ) · ช่วง 17:00–19:59 น. · คนละ 1 ข้อความต่อช่วงเว้น
ไม่ส่ง: ถอนความยินยอม PDPA · ไม่ได้ผูก LINE · ไม่มีผลเลือด/ชื่อยาในข้อความ
กันส่งซ้ำ: แถว UNIQUE(patient_id, gap_date) ที่จอง "ก่อน" ส่ง (ส่งไม่สำเร็จ = บันทึกสถานะ ไม่ลองซ้ำ)
"""
import logging
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

SWITCH = "long_gap_reminder"
SEND_FROM, SEND_TO = 17, 20           # เวลาไทย [17:00, 20:00)
MIN_GAP_DAYS = 3
_THAI = timezone(timedelta(hours=7))
CREATE_SQL = """
CREATE TABLE IF NOT EXISTS hd_long_gap_sends (
    id SERIAL PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES hd_patient_mapping(id),
    hn VARCHAR(20),
    gap_date DATE NOT NULL,
    next_date DATE,
    budget_kg NUMERIC(4,1),
    send_status VARCHAR(20) NOT NULL DEFAULT 'sending',
    created_at TIMESTAMP DEFAULT NOW(),
    UNIQUE (patient_id, gap_date)
)
"""
DAY_FULL = ["วันจันทร์", "วันอังคาร", "วันพุธ", "วันพฤหัสบดี", "วันศุกร์", "วันเสาร์", "วันอาทิตย์"]
MONTH_TH = ["", "ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]


def enabled(get_setting):
    try:
        return str(get_setting(SWITCH, "off") or "off").strip().lower() in ("on", "1", "true", "yes")
    except Exception:  # noqa: BLE001
        return False


def in_window(now_th):
    return SEND_FROM <= now_th.hour < SEND_TO


def message(next_date, gap_days, budget_kg):
    """ข้อความถึงผู้ป่วย — ภาษาง่าย ไม่มีผลเลือด/ยา"""
    d = f"{DAY_FULL[next_date.weekday()]}ที่ {next_date.day} {MONTH_TH[next_date.month]}"
    return ("💧 ช่วงนี้เว้นฟอก " + str(gap_days - 1) + f" วัน — ฟอกครั้งถัดไป{d}\n"
            "ช่วงเว้นยาว น้ำหนักมักขึ้นมากกว่าปกติ ขอให้ระวังเป็นพิเศษ\n"
            f"• เป้าของคุณ: น้ำหนักขึ้นไม่เกิน {budget_kg:g} กก. ก่อนมาฟอกครั้งหน้า (ตามที่แพทย์กำหนด)\n"
            "• เลี่ยงอาหารเค็ม น้ำซุป น้ำแกง และผลไม้ฉ่ำน้ำ\n"
            "• ชั่งน้ำหนักทุกเช้า แล้วพิมพ์ \"น้ำหนัก\" ตามด้วยตัวเลข ส่งมาทางนี้ได้\n"
            "🚑 ถ้าเหนื่อย นอนราบไม่ได้ หรือเจ็บหน้าอก โทร 1669 ทันที — ข้อความนี้ไม่มีเจ้าหน้าที่เฝ้าตอบ 24 ชั่วโมง")


def due(cur, today):
    """ผู้ป่วยที่ฟอกเสร็จวันนี้ + มีงบน้ำที่แพทย์เห็นชอบ + รอบถัดไปห่าง ≥ 3 วัน → [(pid, hn, next_date, gap_days, kg)] · อ่านอย่างเดียว"""
    from .patient_summary import next_schedule_day
    cur.execute("SELECT to_regclass('hd_fluid_budgets')")
    if not (cur.fetchone() or [None])[0]:
        return []
    cur.execute("""SELECT p.id, p.hn, p.schedule_days, b.approved_kg
                   FROM hd_patient_mapping p JOIN hd_fluid_budgets b ON b.patient_id = p.id
                   WHERE p.is_active = TRUE AND b.approved_kg IS NOT NULL
                     AND EXISTS (SELECT 1 FROM hd_sessions s WHERE s.patient_id = p.id AND s.session_date = %s AND s.status = 'completed')
                   ORDER BY p.id""", (today,))
    out = []
    for pid, hn, sched, kg in cur.fetchall():
        nxt = next_schedule_day(sched, today)
        if not nxt:
            continue
        gap = (nxt - today).days
        if gap >= MIN_GAP_DAYS:
            out.append((pid, str(hn or ""), nxt, gap, float(kg)))
    return out


def run(conn, push_fn, resolve_line_id, consent_fn=None, now_utc=None, dry_run=False):
    """→ สถิติ {"due","sent","no_line","blocked","failed","already","window","dry_run"} · ไม่ throw
    dry_run = อ่านอย่างเดียว (ไม่สร้างตาราง ไม่จอง ไม่ส่ง) และไม่สนช่วงเวลา"""
    now_utc = now_utc or datetime.utcnow()
    now_th = now_utc.replace(tzinfo=timezone.utc).astimezone(_THAI)
    today = now_th.date()
    out = {"due": 0, "sent": 0, "no_line": 0, "blocked": 0, "failed": 0, "already": 0,
           "window": in_window(now_th), "dry_run": bool(dry_run), "date": today.isoformat()}
    if not dry_run and not out["window"]:
        return out
    try:
        with conn.cursor() as cur:
            if not dry_run:
                cur.execute(CREATE_SQL)
            rows = due(cur, today)
            done = set()
            cur.execute("SELECT to_regclass('hd_long_gap_sends')")
            if (cur.fetchone() or [None])[0]:
                cur.execute("SELECT patient_id FROM hd_long_gap_sends WHERE gap_date = %s", (today,))
                done = {r[0] for r in cur.fetchall()}
        if dry_run:
            conn.rollback()
        else:
            conn.commit()
    except Exception as e:  # noqa: BLE001
        conn.rollback()
        logger.warning("long gap reminder: %s", type(e).__name__)
        out["error"] = type(e).__name__
        return out
    out["due"] = len(rows)
    for pid, hn, nxt, gap, kg in rows:
        if pid in done:
            out["already"] += 1
            continue
        status, lid = None, None
        try:
            if consent_fn and consent_fn(hn) is False:
                status = "blocked"
        except Exception:  # noqa: BLE001
            status = None
        if status is None:
            try:
                lid = resolve_line_id(hn)
            except Exception:  # noqa: BLE001
                lid = None
            if not lid:
                status = "no_line"
        if dry_run:
            out["sent" if status is None else status] += 1
            continue
        try:
            with conn.cursor() as cur:        # จองก่อนส่ง — worker อื่น/รอบถัดไปจะไม่ส่งซ้ำ
                cur.execute("""INSERT INTO hd_long_gap_sends (patient_id, hn, gap_date, next_date, budget_kg, send_status)
                               VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (patient_id, gap_date) DO NOTHING RETURNING id""",
                            (pid, hn, today, nxt, kg, status or "sending"))
                claimed = cur.fetchone()
            conn.commit()
        except Exception as e:  # noqa: BLE001
            conn.rollback()
            logger.warning("long gap claim failed: %s", type(e).__name__)
            continue
        if not claimed:
            out["already"] += 1
            continue
        if status is not None:
            out[status] += 1
            continue
        ok = False
        try:
            ok = push_fn(lid, message(nxt, gap, kg)) is not False
        except Exception as e:  # noqa: BLE001
            logger.warning("long gap push failed: %s", type(e).__name__)
        try:
            with conn.cursor() as cur:
                cur.execute("UPDATE hd_long_gap_sends SET send_status = %s WHERE id = %s", ("sent" if ok else "failed", claimed[0]))
            conn.commit()
        except Exception:  # noqa: BLE001
            conn.rollback()
        out["sent" if ok else "failed"] += 1
    return out
