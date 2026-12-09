"""✍️ คำสั่งแพทย์ตอบรับได้ (ระยะ 2 ข้อ 5 · แพทย์อนุมัติ 2 ธ.ค. 2569)

ทุกคำสั่งแพทย์ที่ HD ส่งเข้ากลุ่มพยาบาล (คำสั่งจากแจ้งเตือน · ESA · Lab→Order · น้ำหนักแห้ง) ได้รหัส C<เลข>
  พยาบาลตอบในกลุ่ม "รับคำสั่ง C12" → บันทึกผู้รับ/เวลา
  ยังไม่มีผู้รับ 30 นาที → เตือนซ้ำในกลุ่ม · 60 นาที → เตือนซ้ำ + แจ้งแพทย์ 1:1 (สูงสุด 2 ครั้ง · เฉพาะคำสั่งวันนี้)
  คำสั่งจากแจ้งเตือนที่พยาบาลกดรับทราบในหน้า HD หลังแพทย์สั่ง = ถือว่ารับแล้ว (ไม่เตือนซ้ำ)
⚙️ order_ack: off (ค่าเริ่ม = ข้อความ/การส่งเหมือนเดิมทุกตัวอักษร) · on
"""
import logging
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

SQL = """
CREATE TABLE IF NOT EXISTS hd_order_acks (
    id SERIAL PRIMARY KEY,
    kind VARCHAR(12),
    ref_id INTEGER,
    hn VARCHAR(20),
    bed VARCHAR(10),
    summary TEXT,
    sent_by VARCHAR(100),
    sent_at TIMESTAMPTZ DEFAULT NOW(),
    relayed BOOLEAN DEFAULT FALSE,
    ack_by VARCHAR(100),
    ack_at TIMESTAMPTZ,
    reminders INTEGER DEFAULT 0,
    reminded_at TIMESTAMPTZ
)
"""
KIND_TH = {"alert": "คำสั่งจากแจ้งเตือน", "esa": "ESA/เหล็ก", "lab_ap": "คำสั่งจากผลแล็บ", "dw": "น้ำหนักแห้ง",
           "checkin": "🚨 อาการจากเช็คอิน", "attend": "🙋 แจ้งไม่มา/เลื่อน/สาย",
           "contact": "📢 ผู้ป่วยขอติดต่อ"}
# 7 ธ.ค. 2569 (แพทย์อนุมัติ): ผู้ป่วยกด "ติดต่อเจ้าหน้าที่" ใช้รหัส C ปิดงาน — ⚙️ contact_ack (ค่าเริ่ม off) · เตือนซ้ำแยกใน contact_ack.py
CONTACT_KIND = "contact"
# 4 ธ.ค. 2569 (แพทย์อนุมัติ): คำตอบเช็คอินก่อนฟอก (อาการเตือน · แจ้งไม่มา) ใช้รหัส C ให้พยาบาลรับทราบ — ⚙️ checkin_ack (ค่าเริ่ม off)
CHECKIN_KINDS = ("checkin", "attend")
QUIET_FROM, QUIET_TO = 22, 6          # 22:00–06:00 ไม่เตือนซ้ำในกลุ่ม (รายการค้างขึ้นสรุปเช้า)
REMIND_MIN = 30
MAX_REMINDERS = 2
# 7 ธ.ค. 2569 (แพทย์อนุมัติ · ⚙️ order_remind_work_hours ค่าเริ่ม off = เตือนเหมือนเดิม):
# คำสั่งไม่ด่วน (ESA/เหล็ก · Lab→Order · น้ำหนักแห้ง) งดเตือนซ้ำนอกเวลาทำการ (ก่อน 06:00 · หลัง 19:00 · วันอาทิตย์)
# คำสั่งที่ส่งนอกเวลา → เตือนรวมข้อความเดียว 1 ครั้งในเช้าวันทำการถัดไป (06:30 น.) ไม่แจ้งแพทย์ซ้ำ
# คำสั่งจากแจ้งเตือนระหว่างฟอก (kind 'alert') เตือนเหมือนเดิมทุกอย่าง
WORK_SWITCH = "order_remind_work_hours"
NONURGENT_KINDS = ("esa", "lab_ap", "dw")
WORK_FROM, WORK_TO = 6, 19
LOOKBACK_H = 40                       # เสาร์เย็น → จันทร์เช้า


def work_hours_enabled(get_setting):
    try:
        return str(get_setting(WORK_SWITCH, "off") or "off").strip().lower() in ("on", "true", "1", "yes")
    except Exception:
        return False


def in_work_hours(dt):
    """dt (UTC/aware/naive-UTC) อยู่ในเวลาทำการไทยหรือไม่ (จ.–ส. 06:00–19:00)"""
    dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    th = dt.astimezone(timezone.utc) + timedelta(hours=7)
    return th.weekday() != 6 and WORK_FROM <= th.hour < WORK_TO


def _work_start_utc(now):
    th = now.astimezone(timezone.utc) + timedelta(hours=7)
    return th.replace(hour=WORK_FROM, minute=0, second=0, microsecond=0) - timedelta(hours=7)


def _morning_digest(conn, push_group, now, out):
    """คำสั่งไม่ด่วนที่ค้างมาจากก่อนเปิดทำการวันนี้และยังไม่เคยเตือน → ข้อความเดียว 1 ครั้ง หลังเปิดทำการ 30 นาที"""
    if not in_work_hours(now) or now < _work_start_utc(now) + timedelta(minutes=REMIND_MIN):
        return
    with conn.cursor() as cur:
        cur.execute("""SELECT id, kind, summary, sent_at FROM hd_order_acks
                       WHERE relayed AND ack_at IS NULL AND reminders = 0 AND kind = ANY(%s)
                         AND sent_at >= %s AND sent_at < %s ORDER BY id""",
                    (list(NONURGENT_KINDS), now - timedelta(hours=LOOKBACK_H), _work_start_utc(now)))
        rows = cur.fetchall()        # รวมคำสั่งที่ส่งปลายเวลาทำการแล้วยังไม่ทันได้เตือน (reminders = 0)
    conn.commit()
    if not rows:
        return
    L = [f"⏰ คำสั่งแพทย์ที่ส่งก่อนเปิดทำการ ยังไม่มีผู้รับ {len(rows)} รายการ"]
    for oid, kind, summ, _sent in rows[:10]:
        L.append(f"• C{oid} {KIND_TH.get(kind, kind)}" + (f" — {(summ or '').replace(chr(10), ' ')[:60]}" if summ else ""))
    if len(rows) > 10:
        L.append(f"…และอีก {len(rows) - 10} รายการ (ดูทั้งหมดที่หน้า 🔗 สุขภาพการเชื่อมต่อ)")
    L.append("↩️ ตอบ \"รับคำสั่ง " + " ".join(f"C{r[0]}" for r in rows[:10]) + "\"")
    try:
        r = push_group("\n".join(L)) or {}
    except Exception as e:  # noqa: BLE001
        logger.warning("order morning digest push: %s", type(e).__name__)
        r = {}
    if not r.get("sent"):
        return                                             # ส่งไม่ถึง → รอบถัดไปลองใหม่
    with conn.cursor() as cur:
        cur.execute("UPDATE hd_order_acks SET reminders = %s, reminded_at = NOW() WHERE id = ANY(%s)", (MAX_REMINDERS, [x[0] for x in rows]))
    conn.commit()
    out["digest"] = len(rows)
_READY = {"ok": False}


def exists(cur):
    """ตารางมีจริงใน DB แล้วหรือยัง (ไม่ใช้ DDL · ไม่รอ lock)"""
    if _READY["ok"]:
        return True
    cur.execute("SELECT to_regclass('public.hd_order_acks') IS NOT NULL")
    ok = bool(cur.fetchone()[0])
    if ok:
        _READY["ok"] = True
    return ok


def ensure(cur):
    """3 ธ.ค. 2569: ตารางสร้างตอนบูตแล้ว · ที่นี่ตรวจก่อน สร้างเฉพาะเมื่อยังไม่มีจริง (เดิมตั้ง _READY
    แม้ CREATE อยู่ใน transaction ที่ถูกยกเลิก → ตารางไม่มีจริง + คำขอพร้อมกันรอ lock กันเอง)"""
    if not exists(cur):
        cur.execute(SQL)


def enabled(get_setting):
    try:
        return str(get_setting("order_ack", "off") or "off").strip().lower() in ("on", "true", "1", "yes")
    except Exception:
        return False


def checkin_enabled(get_setting):
    try:
        return str(get_setting("checkin_ack", "off") or "off").strip().lower() in ("on", "true", "1", "yes")
    except Exception:
        return False


def suffix(oid):
    return f"\n↩️ พยาบาลผู้รับ ตอบ \"รับคำสั่ง C{oid}\""


def checkin_suffix(oid):
    return f"\n↩️ พยาบาลผู้รับ ตอบ \"รับทราบ C{oid}\""


def find_same(conn_fn, kind, ref_id, summary, hours=36):
    """เคยส่งเรื่องเดียวกัน (kind + ref + เนื้อหาเดิม) ใน hours ชม. แล้วหรือยัง → รหัส หรือ None (กันข้อความซ้ำเมื่อผู้ป่วยกดส่งซ้ำ)"""
    conn = None
    try:
        conn = conn_fn()
        with conn.cursor() as cur:
            if not exists(cur):
                return None
            cur.execute("""SELECT id FROM hd_order_acks WHERE kind = %s AND ref_id = %s AND summary = %s AND relayed
                           AND sent_at >= NOW() - make_interval(hours => %s) ORDER BY id DESC LIMIT 1""",
                        (kind[:12], ref_id, (summary or "")[:500], hours))
            r = cur.fetchone()
            return r[0] if r else None
    except Exception as e:  # noqa: BLE001
        logger.info("order_ack find_same: %s", type(e).__name__)
        return None
    finally:
        try:
            if conn is not None:
                conn.rollback()
                conn.close()
        except Exception:
            pass


def _thai_day_start_utc(now=None):
    now = now or datetime.now(timezone.utc)
    th = now + timedelta(hours=7)
    return datetime(th.year, th.month, th.day, tzinfo=timezone.utc) - timedelta(hours=7)


def _hhmm(ts):
    if not ts:
        return "-"
    ts = ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)
    return (ts + timedelta(hours=7)).strftime("%H:%M")


def relay(conn_fn, push, get_setting, kind, ref_id, hn, bed, summary, who, msg, force=False, suffix_fn=None):
    """ส่งคำสั่งเข้ากลุ่ม · push(msg) → dict {"sent": bool, ...} (เหมือน push_nurse_group)
    สวิตช์ปิด / DB มีปัญหา → push(msg) เดิมทุกตัวอักษร · force=True: ผู้เรียกตรวจสวิตช์ของตัวเองแล้ว (checkin_ack)"""
    suffix_fn = suffix_fn or suffix
    if not force and not enabled(get_setting):
        return push(msg)
    oid, conn = None, None
    try:
        conn = conn_fn()
        with conn.cursor() as cur:
            ensure(cur)
            cur.execute("""INSERT INTO hd_order_acks (kind, ref_id, hn, bed, summary, sent_by)
                           VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
                        (kind[:12], ref_id, (hn or "")[:20] or None, (str(bed) if bed not in (None, "") else None),
                         (summary or "")[:500], (who or "")[:100]))
            oid = cur.fetchone()[0]
        conn.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning("order_ack open: %s", type(e).__name__)
        try:
            conn and conn.rollback()
        except Exception:
            pass
        oid = None
    res = push(msg + suffix_fn(oid) if oid else msg) or {"sent": False}
    if oid and conn is not None:
        try:
            with conn.cursor() as cur:
                cur.execute("UPDATE hd_order_acks SET relayed = %s WHERE id = %s", (bool(res.get("sent")), oid))
            conn.commit()
            res = dict(res, order_code=f"C{oid}")
        except Exception as e:  # noqa: BLE001
            logger.info("order_ack relayed flag: %s", type(e).__name__)
    try:
        conn and conn.close()
    except Exception:
        pass
    return res


def ack(conn, oid, who):
    """→ ข้อความตอบใน LINE (ไม่มีชื่อ/HN)"""
    with conn.cursor() as cur:
        ensure(cur)
        cur.execute("SELECT bed, summary, ack_by, ack_at, kind, ref_id FROM hd_order_acks WHERE id = %s", (oid,))
        r = cur.fetchone()
        if not r:
            conn.rollback()
            return f"❌ ไม่พบคำสั่ง C{oid}"
        bed, summ, by, at, kind, ref_id = r
        if at:
            conn.rollback()
            if kind == CONTACT_KIND:
                return f"ℹ️ C{oid} มีผู้ติดต่อกลับแล้ว ({by or '-'} {_hhmm(at)} น.)"
            if kind in CHECKIN_KINDS:
                return f"ℹ️ C{oid} มีผู้รับทราบแล้ว ({by or '-'} {_hhmm(at)} น.)"
            return f"ℹ️ คำสั่ง C{oid} มีผู้รับแล้ว ({by or '-'} {_hhmm(at)} น.)"
        cur.execute("UPDATE hd_order_acks SET ack_by = %s, ack_at = NOW() WHERE id = %s AND ack_at IS NULL", ((who or "")[:100], oid))
        if kind == "attend" and ref_id:
            _close_attendance(cur, ref_id, who)
    conn.commit()
    if kind == CONTACT_KIND:
        return f"✅ C{oid} บันทึกว่าติดต่อกลับผู้ป่วยแล้ว · {(who or '-')[:40]} {_hhmm(datetime.now(timezone.utc))} น."
    if kind in CHECKIN_KINDS:
        return f"✅ C{oid} รับทราบแล้ว · {(who or '-')[:40]} {_hhmm(datetime.now(timezone.utc))} น."
    s = (summ or "").replace("\n", " ")
    return f"✅ รับคำสั่ง C{oid} แล้ว" + (f" · เตียง {bed}" if bed else "") + (f"\n📝 {s[:80]}" if s else "")


def _close_attendance(cur, rid, who):
    """รับทราบ C ของ 'แจ้งไม่มา' ใน LINE = รับทราบป้ายบนแดชบอร์ดด้วย (ไม่ยกเลิกรอบ) — พังได้ไม่กระทบการรับทราบ"""
    try:
        cur.execute("SAVEPOINT oa_att")
        cur.execute("""UPDATE hd_attendance_reports SET handled_by = %s, handled_at = NOW(), handled_action = 'noted'
                       WHERE id = %s AND handled_by IS NULL""", ((who or "")[:100], rid))
        cur.execute("RELEASE SAVEPOINT oa_att")
    except Exception as e:  # noqa: BLE001
        try:
            cur.execute("ROLLBACK TO SAVEPOINT oa_att")
        except Exception:
            pass
        logger.info("order_ack close attendance: %s", type(e).__name__)


def close_by_ref(conn, kind, ref_id, who):
    """พยาบาลกดรับทราบบนหน้า HD → ปิดรหัส C ของเรื่องเดียวกัน (ไม่เตือนซ้ำ) → จำนวนที่ปิด"""
    with conn.cursor() as cur:
        if not exists(cur):
            conn.rollback()
            return 0
        cur.execute("UPDATE hd_order_acks SET ack_by = %s, ack_at = NOW() WHERE kind = %s AND ref_id = %s AND ack_at IS NULL",
                    ((who or "")[:100], kind[:12], ref_id))
        n = cur.rowcount or 0
    conn.commit()
    return n


def _auto_close_alert_acks(cur, since):
    """คำสั่งจากแจ้งเตือนที่พยาบาลกดรับทราบในหน้า HD หลังแพทย์สั่ง → ถือว่ารับแล้ว"""
    cur.execute("""UPDATE hd_order_acks o SET ack_by = 'รับทราบในระบบ HD', ack_at = a.acknowledged_at
                   FROM hd_clinical_alerts a
                   WHERE o.kind = 'alert' AND o.ack_at IS NULL AND a.id = o.ref_id AND o.sent_at >= %s
                     AND a.acknowledged_at IS NOT NULL AND a.acknowledged_at >= o.sent_at""", (since,))
    return cur.rowcount or 0


def run_checkin_reminders(conn, push_group, push_physician=None, now=None):
    """⚙️ checkin_ack · เรียกทุก 5 นาที: อาการเตือน/แจ้งไม่มา ที่ยังไม่มีผู้รับทราบ 30/60 นาที
    → เตือนกลุ่ม "ข้อความเดียวรวมทุกรายการ" (สูงสุด 2 ครั้ง) · ครั้งที่ 2 แจ้งแพทย์ 1:1 เฉพาะ 🚨 อาการ
    22:00–06:00 ไม่เตือน (รายการค้างขึ้นสรุปเช้า) → {"reminded", "escalated", "quiet"}"""
    now = now or datetime.now(timezone.utc)
    out = {"reminded": 0, "escalated": 0, "quiet": False}
    h = (now + timedelta(hours=7)).hour
    if h >= QUIET_FROM or h < QUIET_TO:
        out["quiet"] = True
        return out
    since = _thai_day_start_utc(now)
    with conn.cursor() as cur:
        if not exists(cur):
            conn.rollback()
            return out
        cur.execute("""SELECT id, kind, summary, sent_at, reminders FROM hd_order_acks
                       WHERE relayed AND ack_at IS NULL AND kind = ANY(%s) AND sent_at >= %s AND reminders < %s
                         AND sent_at <= %s - make_interval(mins => %s * (reminders + 1))
                       ORDER BY id""", (list(CHECKIN_KINDS), since, MAX_REMINDERS, now, REMIND_MIN))
        due = cur.fetchall()
    conn.commit()
    if not due:
        return out
    L = [f"⏰ เช็คอินก่อนฟอก — ยังไม่มีผู้รับทราบ {len(due)} รายการ"]
    for oid, kind, summ, sent_at, n in due[:10]:
        L.append(f"• C{oid} {'🚨' if kind == 'checkin' else '🙋'} " + (summ or "").replace("\n", " ")[:70] + f" (ส่ง {_hhmm(sent_at)})")
    if len(due) > 10:
        L.append(f"…และอีก {len(due) - 10} รายการ")
    L.append("↩️ ตอบ \"รับทราบ " + " ".join(f"C{d[0]}" for d in due[:10]) + "\"")
    try:
        r = push_group("\n".join(L)) or {}
    except Exception as e:  # noqa: BLE001
        logger.warning("checkin reminder push: %s", type(e).__name__)
        r = {}
    esc = [d for d in due if d[1] == "checkin" and (d[4] or 0) + 1 >= MAX_REMINDERS]
    if esc and push_physician is not None:
        try:
            push_physician("⚠️ อาการจากเช็คอินก่อนฟอก ยังไม่มีพยาบาลรับทราบ — โปรดติดต่อพยาบาลโดยตรง\n"
                           + "\n".join(f"• C{d[0]} " + (d[2] or "").replace("\n", " ")[:100] + f" (ส่ง {_hhmm(d[3])})" for d in esc[:8]))
            out["escalated"] = len(esc)
        except Exception as e:  # noqa: BLE001
            logger.warning("checkin escalate: %s", type(e).__name__)
    with conn.cursor() as cur:
        cur.execute("UPDATE hd_order_acks SET reminders = reminders + 1, reminded_at = NOW() WHERE id = ANY(%s)", ([d[0] for d in due],))
    conn.commit()
    if r.get("sent"):
        out["reminded"] = len(due)
    return out


CARRY_SWITCH = "ack_morning_carry"
CARRY_FROM_MIN = 6 * 60 + 30          # 06:30 น. (หลังช่วงงดเตือน 22:00–06:00)


def carry_enabled(get_setting):
    try:
        return str(get_setting(CARRY_SWITCH, "off") or "off").strip().lower() in ("on", "true", "1", "yes")
    except Exception:
        return False


def run_overnight_carry(conn, push_group, kinds, now=None):
    """10 ธ.ค. 2569 (แพทย์อนุมัติ · ⚙️ ack_morning_carry ค่าเริ่ม off): รายการ "ผู้ป่วยขอติดต่อ / อาการ-แจ้งไม่มาจากเช็คอิน"
    ที่แจ้งก่อนเที่ยงคืนแล้วยังไม่มีผู้รับทราบ → เตือนในกลุ่ม "ข้อความเดียวรวมทุกรายการ" 1 ครั้ง ตั้งแต่ 06:30 น. ของวันถัดไป
    (เดิม: งดเตือน 22:00–06:00 แล้วเช้ามาดูเฉพาะรายการของ "วันนี้" → รายการข้ามคืนไม่ถูกเตือนอีกเลย)
    ไม่แจ้งแพทย์ซ้ำ · ย้อนได้ 40 ชม. · ส่งไม่ถึง = รอบถัดไปลองใหม่ → {"carried": n}"""
    now = now or datetime.now(timezone.utc)
    out = {"carried": 0}
    kinds = [k for k in (kinds or [])]
    th = now.astimezone(timezone.utc) + timedelta(hours=7)
    if not kinds or th.hour * 60 + th.minute < CARRY_FROM_MIN or th.hour >= QUIET_FROM:
        return out
    with conn.cursor() as cur:
        if not exists(cur):
            conn.rollback()
            return out
        cur.execute("""SELECT id, kind, hn, summary, sent_at FROM hd_order_acks
                       WHERE relayed AND ack_at IS NULL AND kind = ANY(%s) AND reminders < %s
                         AND sent_at >= %s AND sent_at < %s ORDER BY id""",
                    (kinds, MAX_REMINDERS, now - timedelta(hours=LOOKBACK_H), _thai_day_start_utc(now)))
        rows = cur.fetchall()
    conn.commit()
    if not rows:
        return out

    def line(r):
        oid, kind, hn, summ, sent = r
        _s = sent.replace(tzinfo=timezone.utc) if sent.tzinfo is None else sent.astimezone(timezone.utc)
        when = (_s + timedelta(hours=7)).strftime("%d/%m %H:%M")
        if kind == CONTACT_KIND:
            return f"• C{oid} 📢 ขอติดต่อเจ้าหน้าที่ " + (f"HN {hn}" if hn else "ยังไม่ผูก HN") + f" (แจ้ง {when} น.)"
        return f"• C{oid} {'🚨' if kind == 'checkin' else '🙋'} " + (summ or "").replace("\n", " ")[:70] + f" (ส่ง {when} น.)"
    L = [f"🌅 รายการค้างข้ามคืน — ยังไม่มีผู้รับทราบ {len(rows)} รายการ"] + [line(r) for r in rows[:10]]
    if len(rows) > 10:
        L.append(f"…และอีก {len(rows) - 10} รายการ (ดูทั้งหมดที่หน้า 🔗 สุขภาพการเชื่อมต่อ)")
    L.append("↩️ ดำเนินการแล้ว ตอบ \"รับทราบ " + " ".join(f"C{r[0]}" for r in rows[:10]) + "\"")
    try:
        r = push_group("\n".join(L)) or {}
    except Exception as e:  # noqa: BLE001
        logger.warning("overnight carry push: %s", type(e).__name__)
        r = {}
    if not r.get("sent"):
        return out                                         # ส่งไม่ถึง → รอบถัดไปลองใหม่ (ยังไม่นับว่าเตือนแล้ว)
    with conn.cursor() as cur:
        cur.execute("UPDATE hd_order_acks SET reminders = %s, reminded_at = NOW() WHERE id = ANY(%s)", (MAX_REMINDERS, [x[0] for x in rows]))
    conn.commit()
    out["carried"] = len(rows)
    return out


def run_reminders(conn, push_group, push_physician=None, now=None, work_hours_only=False):
    """เรียกทุก 5 นาที → {"closed", "reminded", "escalated"} · ไม่รวมรายการเช็คอิน (run_checkin_reminders)
    work_hours_only (⚙️ order_remind_work_hours): คำสั่งไม่ด่วน งดเตือนนอกเวลาทำการ + เตือนรวมตอนเช้า · False = เดิมทุกอย่าง"""
    now = now or datetime.now(timezone.utc)
    since = _thai_day_start_utc(now)
    # 10 ธ.ค. 2569 (แก้บั๊ก): เดิมเตือนเฉพาะคำสั่งที่ "ส่งวันนี้" → คำสั่งที่ส่งช่วง 23:00–24:00 เสียการเตือน 30/60 นาที
    # และการแจ้งแพทย์เมื่อข้ามเที่ยงคืน · เพิ่มช่วงย้อน 2 ชม. (ครอบการเตือนครั้งที่ 2 ที่ 60 นาที) — ของเดิมทุกกรณียังเตือนเหมือนเดิม
    due_since = min(since, now - timedelta(minutes=REMIND_MIN * MAX_REMINDERS + 60))
    out = {"closed": 0, "reminded": 0, "escalated": 0}
    with conn.cursor() as cur:
        ensure(cur)
        try:
            cur.execute("SAVEPOINT oa_close")
            out["closed"] = _auto_close_alert_acks(cur, since)
            cur.execute("RELEASE SAVEPOINT oa_close")
        except Exception as e:  # noqa: BLE001
            try:
                cur.execute("ROLLBACK TO SAVEPOINT oa_close")
            except Exception:
                pass
            logger.info("order_ack auto close: %s", type(e).__name__)
        cur.execute("""SELECT id, kind, bed, summary, sent_at, reminders FROM hd_order_acks
                       WHERE relayed AND ack_at IS NULL AND sent_at >= %s AND reminders < %s
                         AND sent_at <= %s - make_interval(mins => %s * (reminders + 1))
                         AND kind <> ALL(%s)
                       ORDER BY id""", (due_since, MAX_REMINDERS, now, REMIND_MIN, list(CHECKIN_KINDS) + [CONTACT_KIND]))
        due = cur.fetchall()
    conn.commit()
    if work_hours_only:
        try:
            _now_ok = in_work_hours(now)
            # ไม่ด่วน: นอกเวลา = ยังไม่เตือน · ที่ส่งนอกเวลา = ไปข้อความรวมตอนเช้า (ไม่เตือนรายตัว)
            due = [d for d in due if d[1] not in NONURGENT_KINDS or (_now_ok and in_work_hours(d[4]))]
            _morning_digest(conn, push_group, now, out)
        except Exception as e:  # noqa: BLE001
            try:
                conn.rollback()
            except Exception:
                pass
            logger.warning("order work-hours filter: %s", type(e).__name__)
    for oid, kind, bed, summ, sent_at, n in due:
        mins = int((now - (sent_at if sent_at.tzinfo else sent_at.replace(tzinfo=timezone.utc))).total_seconds() // 60)
        s = (summ or "").replace("\n", " ")[:100]
        txt = (f"⏰ คำสั่งแพทย์ C{oid} ยังไม่มีผู้รับ ({mins} นาที · ส่ง {_hhmm(sent_at)} น.)\n"
               f"{KIND_TH.get(kind, kind)}" + (f" · เตียง {bed}" if bed else "") + (f"\n📝 {s}" if s else "")
               + f"\n↩️ ตอบ \"รับคำสั่ง C{oid}\"")
        try:
            r = push_group(txt) or {}
        except Exception as e:  # noqa: BLE001
            logger.warning("order reminder push: %s", type(e).__name__)
            r = {}
        if n + 1 >= MAX_REMINDERS and push_physician is not None:
            try:
                push_physician(f"⚠️ คำสั่งแพทย์ C{oid}" + (f" เตียง {bed}" if bed else "")
                               + f" ยังไม่มีพยาบาลตอบรับ {mins} นาที — โปรดติดต่อพยาบาลโดยตรง\n📝 {s}")
                out["escalated"] += 1
            except Exception as e:  # noqa: BLE001
                logger.warning("order escalate: %s", type(e).__name__)
        with conn.cursor() as cur:
            cur.execute("UPDATE hd_order_acks SET reminders = reminders + 1, reminded_at = NOW() WHERE id = %s", (oid,))
        conn.commit()
        if r.get("sent"):
            out["reminded"] += 1
    return out


def ack_web(conn, oid, who):
    with conn.cursor() as cur:
        ensure(cur)
        cur.execute("UPDATE hd_order_acks SET ack_by = %s, ack_at = NOW() WHERE id = %s AND ack_at IS NULL RETURNING id",
                    ((who or "")[:100], oid))
        ok = cur.fetchone() is not None
    conn.commit()
    return ok


def listing(conn, days=1, now=None):
    """คำสั่งของวันนี้ (หรือย้อน days วัน) → [{code, kind, bed, hn, summary, sent, by, ack_by, ack_at, reminders}]"""
    now = now or datetime.now(timezone.utc)
    since = _thai_day_start_utc(now) - timedelta(days=max(0, days - 1))
    with conn.cursor() as cur:
        ensure(cur)
        cur.execute("""SELECT id, kind, bed, hn, summary, sent_at, sent_by, relayed, ack_by, ack_at, reminders
                       FROM hd_order_acks WHERE sent_at >= %s ORDER BY id DESC LIMIT 100""", (since,))
        rows = cur.fetchall()
    conn.rollback()
    return [{"code": f"C{r[0]}", "id": r[0], "kind": r[1], "kind_th": KIND_TH.get(r[1], r[1]), "bed": r[2], "hn": r[3],
             "summary": (r[4] or "")[:200], "sent": _hhmm(r[5]), "by": r[6], "relayed": bool(r[7]),
             "ack_by": r[8], "ack_at": _hhmm(r[9]) if r[9] else None, "reminders": r[10] or 0} for r in rows]
