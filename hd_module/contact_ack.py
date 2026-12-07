"""📢 ผู้ป่วยกด "ติดต่อเจ้าหน้าที่" ใน LINE → มีรหัส C ให้ผู้ที่ติดต่อกลับแล้วตอบปิดงาน (แพทย์อนุมัติ 7 ธ.ค. 2569)

เดิม: ข้อความแจ้งเจ้าหน้าที่ทุกคน ไม่มีหลักฐานว่าใครติดต่อกลับแล้ว (ต่างคนต่างคิดว่าคนอื่นทำ)
ใหม่ (⚙️ contact_ack · ค่าเริ่ม off = ข้อความเดิมทุกตัวอักษร):
  ข้อความถึงเจ้าหน้าที่ต่อท้าย  ↩️ ติดต่อกลับแล้ว ตอบ "รับทราบ C12"
  แพทย์/แอดมินตอบในแชตส่วนตัวกับบอท · พยาบาลตอบในกลุ่มพยาบาล (ทางรับรหัส C เดิม)
  ค้าง 30 และ 60 นาที → เตือนในกลุ่มพยาบาลแบบรวมข้อความเดียว (สูงสุด 2 ครั้ง) · ครั้งที่ 2 แจ้งแพทย์ 1:1
  22:00–06:00 ไม่เตือนซ้ำ
ใช้ตาราง hd_order_acks เดิม (kind = 'contact') · ไม่เก็บข้อความของผู้ป่วย เก็บเฉพาะ HN
พังที่จุดใด = ข้อความถึงเจ้าหน้าที่ยังส่งตามเดิมเสมอ
"""
import logging
from datetime import datetime, timedelta, timezone

from . import order_ack as oa

logger = logging.getLogger(__name__)

SWITCH = "contact_ack"
KIND = "contact"
SAME_MIN = 60          # ผู้ป่วยกดซ้ำภายใน 60 นาทีและยังไม่มีผู้ติดต่อกลับ → ใช้รหัสเดิม


def enabled(get_setting):
    try:
        return str(get_setting(SWITCH, "off") or "off").strip().lower() in ("on", "true", "1", "yes")
    except Exception:
        return False


def suffix(oid):
    return f"\n↩️ ติดต่อกลับแล้ว ตอบ \"รับทราบ C{oid}\"\n(พยาบาลตอบในกลุ่มพยาบาล)"


def _close(conn):
    try:
        if conn is not None:
            conn.rollback()
            conn.close()
    except Exception:
        pass


def open_request(conn_fn, get_setting, hn):
    """→ เลขรหัส (int) หรือ None (สวิตช์ปิด / DB มีปัญหา → ผู้เรียกส่งข้อความเดิม)"""
    if not enabled(get_setting):
        return None
    hn = (str(hn or "").strip())[:20] or None
    conn = None
    try:
        conn = conn_fn()
        if conn is None:
            return None
        with conn.cursor() as cur:
            oa.ensure(cur)
            if hn:
                cur.execute("""SELECT id FROM hd_order_acks WHERE kind = %s AND hn = %s AND ack_at IS NULL
                               AND sent_at >= NOW() - make_interval(mins => %s) ORDER BY id DESC LIMIT 1""", (KIND, hn, SAME_MIN))
                r = cur.fetchone()
                if r:
                    conn.rollback()
                    return int(r[0])
            cur.execute("""INSERT INTO hd_order_acks (kind, hn, summary, sent_by) VALUES (%s,%s,%s,'ผู้ป่วย (LINE)') RETURNING id""",
                        (KIND, hn, "ผู้ป่วยขอติดต่อเจ้าหน้าที่" + (f" · HN {hn}" if hn else " · ยังไม่ผูก LINE กับ HN")))
            oid = int(cur.fetchone()[0])
        conn.commit()
        return oid
    except Exception as e:  # noqa: BLE001
        logger.warning("contact_ack open: %s", type(e).__name__)
        return None
    finally:
        _close(conn)


def mark_sent(conn_fn, oid, sent=True):
    """ข้อความถึงเจ้าหน้าที่อย่างน้อย 1 คนแล้ว → เริ่มนับเวลาเตือนซ้ำ"""
    conn = None
    try:
        conn = conn_fn()
        if conn is None:
            return False
        with conn.cursor() as cur:
            cur.execute("UPDATE hd_order_acks SET relayed = %s WHERE id = %s AND kind = %s", (bool(sent), int(oid), KIND))
        conn.commit()
        return True
    except Exception as e:  # noqa: BLE001
        logger.info("contact_ack mark_sent: %s", type(e).__name__)
        return False
    finally:
        _close(conn)


def run_reminders(conn, push_group, push_physician=None, now=None):
    """เรียกทุก 5 นาที (เมื่อสวิตช์เปิด) → {"reminded", "escalated", "quiet"}"""
    now = now or datetime.now(timezone.utc)
    out = {"reminded": 0, "escalated": 0, "quiet": False}
    h = (now + timedelta(hours=7)).hour
    if h >= oa.QUIET_FROM or h < oa.QUIET_TO:
        out["quiet"] = True
        return out
    since = oa._thai_day_start_utc(now)
    with conn.cursor() as cur:
        if not oa.exists(cur):
            conn.rollback()
            return out
        cur.execute("""SELECT id, hn, sent_at, reminders FROM hd_order_acks
                       WHERE relayed AND ack_at IS NULL AND kind = %s AND sent_at >= %s AND reminders < %s
                         AND sent_at <= %s - make_interval(mins => %s * (reminders + 1))
                       ORDER BY id""", (KIND, since, oa.MAX_REMINDERS, now, oa.REMIND_MIN))
        due = cur.fetchall()
    conn.commit()
    if not due:
        return out

    def line(d):
        return f"• C{d[0]} " + (f"HN {d[1]}" if d[1] else "ยังไม่ผูก HN") + f" (แจ้ง {oa._hhmm(d[2])} น.)"
    L = [f"⏰ ผู้ป่วยขอติดต่อเจ้าหน้าที่ — ยังไม่มีผู้ติดต่อกลับ {len(due)} รายการ"] + [line(d) for d in due[:10]]
    if len(due) > 10:
        L.append(f"…และอีก {len(due) - 10} รายการ")
    L.append("↩️ ติดต่อกลับแล้ว ตอบ \"รับทราบ " + " ".join(f"C{d[0]}" for d in due[:10]) + "\"")
    try:
        r = push_group("\n".join(L)) or {}
    except Exception as e:  # noqa: BLE001
        logger.warning("contact reminder push: %s", type(e).__name__)
        r = {}
    esc = [d for d in due if (d[3] or 0) + 1 >= oa.MAX_REMINDERS]
    if esc and push_physician is not None:
        try:
            push_physician("⚠️ ผู้ป่วยขอติดต่อเจ้าหน้าที่ ยังไม่มีผู้ติดต่อกลับเกิน 60 นาที\n" + "\n".join(line(d) for d in esc[:8])
                           + "\n↩️ ติดต่อกลับแล้ว ตอบ \"รับทราบ " + " ".join(f"C{d[0]}" for d in esc[:8]) + "\"")
            out["escalated"] = len(esc)
        except Exception as e:  # noqa: BLE001
            logger.warning("contact escalate: %s", type(e).__name__)
    with conn.cursor() as cur:
        cur.execute("UPDATE hd_order_acks SET reminders = reminders + 1, reminded_at = NOW() WHERE id = ANY(%s)", ([d[0] for d in due],))
    conn.commit()
    if r.get("sent"):
        out["reminded"] = len(due)
    return out
