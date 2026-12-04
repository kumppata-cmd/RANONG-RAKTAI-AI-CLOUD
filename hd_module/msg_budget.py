"""📨 งบข้อความถึงผู้ป่วย (29 พ.ย. 2569, แพ็ก 4.1c)

ปัญหา: ผู้ป่วย 1 คนอาจได้ LINE จาก HD หลายประเภทในวันเดียว (เตือนฟอก · เช็กอิน · ผลเลือดใหม่ · สรุปหลังฟอก · สรุปเดือน · tip ·
ลิงก์ต่าง ๆ) โดยไม่มีใครนับรวม → รำคาญ/เลิกอ่าน/ถอนความยินยอม

วิธี: ห่อ LINE_PUSH_FN / LINE_PUSH_MESSAGES_FN ของแอป (ทุกการ push ของ HD ผ่านสองฟังก์ชันนี้) แบบ idempotent
  - ผู้รับที่เป็นเจ้าหน้าที่/กลุ่ม (physician_line_id · alert_recipients · nurse_group_id · id ขึ้นต้น C/R) → ส่งตามเดิมเสมอ
  - ผู้รับอื่น (= ผู้ป่วย/ญาติ) → นับข้อความที่ส่งแล้ววันนี้ (เวลาไทย) ใน hd_patient_push_log (เก็บ hash ของ id ไม่เก็บ id จริง)
      · ข้อความด่วน (🚨 / วิกฤต / ด่วน / ยกเลิกนัด) ไม่นับงบและไม่ถูกกัน · เตือนฟอก/เช็กอิน นับงบแต่ไม่ถูกกัน (1 ธ.ค.)
      · เกินงบ (ค่าเริ่มต้น 3/วัน) → ไม่ส่ง, บันทึก suppressed=TRUE เพื่อให้เห็นว่าอะไรถูกกัน
  - สวิตช์ ⚙️ patient_msg_budget ปิดเป็นค่าเริ่มต้น → ตัวห่อเป็น pass-through 100 %
  - DB ล่ม/ตารางยังไม่มี → ส่งตามเดิม (งบไม่เคยทำให้ข้อความหาย เพราะระบบล้ม)
ติดตั้ง: ensure_wrapped(app) ถูกเรียกจาก before_app_request (ทุก worker) และจาก scheduler tick — idempotent
"""
import hashlib
import logging
import os
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

SETTING_KEY = "patient_msg_budget"
MAX_KEY = "patient_msg_budget_max"
DEFAULT_MAX = 3
URGENT_MARKS = ("🚨", "วิกฤต", "ด่วน", "ยกเลิกนัด", "เลื่อนนัด", "ฉุกเฉิน")
# 1 ธ.ค. 2569: ข้อความ "นัดหมาย" ไม่ถูกกันด้วยงบ — เตือนฟอกพรุ่งนี้ 18:00 และลิงก์เช็กอินเช้าวันฟอก คือสิ่งที่ผู้ป่วยต้องได้ทุกครั้ง
# (พบว่าผู้ป่วยทดสอบไม่ได้รับเช็กอินหลัง 27 พ.ย. เมื่อเปิดงบ 3/วัน) · ยังนับรวมในงบเพื่อให้ข้อความอื่น ๆ ถูกกันแทน
ESSENTIAL_KINDS = ("urgent", "checkin", "reminder")

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS hd_patient_push_log (
    id SERIAL PRIMARY KEY,
    recipient_hash VARCHAR(64) NOT NULL,
    kind VARCHAR(40),
    preview VARCHAR(80),
    suppressed BOOLEAN DEFAULT FALSE,
    sent_at TIMESTAMP DEFAULT NOW()
)"""
INDEX_SQL = "CREATE INDEX IF NOT EXISTS ix_pplog_recipient_day ON hd_patient_push_log(recipient_hash, sent_at)"

_STATE = {"wrapped": False, "orig_push": None, "orig_multi": None, "table_ok": False}


def _thai_now():
    return datetime.now(timezone.utc) + timedelta(hours=7)


def _hash(user_id):
    return hashlib.sha256(("rnrk:" + str(user_id or "")).encode()).hexdigest()[:40]


def _get(key, default):
    try:
        from .blueprint import _setting_cached
        return _setting_cached(key, default)
    except Exception:
        try:
            from .blueprint import get_setting_value
            return get_setting_value(key, default)
        except Exception:
            return default


def is_enabled():
    return str(_get(SETTING_KEY, "off") or "off").strip().lower() in ("on", "true", "1", "yes")


def budget_max():
    try:
        return max(1, int(float(_get(MAX_KEY, str(DEFAULT_MAX)) or DEFAULT_MAX)))
    except (TypeError, ValueError):
        return DEFAULT_MAX


def staff_ids():
    ids = set()
    for key in ("physician_line_id", "alert_recipients", "nurse_group_id", "patient_msg_budget_exempt"):
        for part in str(_get(key, "") or "").replace(";", ",").split(","):
            p = part.strip()
            if p:
                ids.add(p)
    return ids


def is_patient_recipient(user_id, staff=None):
    uid = str(user_id or "")
    if not uid or uid[0] in ("C", "R"):          # group / room
        return False
    return uid not in (staff if staff is not None else staff_ids())


def classify(text):
    t = text if isinstance(text, str) else _preview_of(text)
    if any(m in t for m in URGENT_MARKS):
        return "urgent"
    if "เช็กอิน" in t or "เช็คอิน" in t or "/hd/checkin/" in t:
        return "checkin"
    if "นัดฟอก" in t or "พรุ่งนี้" in t and "ฟอก" in t:
        return "reminder"
    if "ผลเลือด" in t or "ผลแล็บ" in t:
        return "lab"
    if "สรุป" in t:
        return "summary"
    if "/hd/" in t:
        return "link"
    return "other"


def _preview_of(messages):
    try:
        for m in messages or []:
            if isinstance(m, dict):
                if m.get("text"):
                    return str(m["text"])
                if m.get("altText"):
                    return str(m["altText"])
    except Exception:
        pass
    return ""


def _conn():
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return None
    import psycopg2
    c = psycopg2.connect(db_url, connect_timeout=3)
    c.autocommit = True
    return c


def _count_today(cur, rh, day_start):
    cur.execute("SELECT COUNT(*) FROM hd_patient_push_log WHERE recipient_hash = %s AND suppressed = FALSE AND kind <> 'urgent' AND sent_at >= %s",
                (rh, day_start))
    return cur.fetchone()[0]


def decide(user_id, text, now=None, conn_factory=_conn, enabled=None, limit=None, staff=None):
    """→ ("send", kind) | ("suppress", kind) | ("pass", None). Never raises."""
    try:
        if enabled is None:
            enabled = is_enabled()
        if not enabled or not is_patient_recipient(user_id, staff):
            return "pass", None
        kind = classify(text)
        limit = limit or budget_max()
        now = now or _thai_now()
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        c = conn_factory()
        if c is None:
            return "pass", kind
        try:
            with c.cursor() as cur:
                if not _STATE["table_ok"]:
                    cur.execute(CREATE_SQL)
                    cur.execute(INDEX_SQL)
                    _STATE["table_ok"] = True
                rh = _hash(user_id)
                n = _count_today(cur, rh, day_start)
                suppress = kind not in ESSENTIAL_KINDS and n >= limit
                prev = (text if isinstance(text, str) else _preview_of(text))[:80]
                cur.execute("INSERT INTO hd_patient_push_log (recipient_hash, kind, preview, suppressed) VALUES (%s,%s,%s,%s)",
                            (rh, kind, prev, suppress))
            if not getattr(c, "autocommit", False):
                c.commit()
            return ("suppress" if suppress else "send"), kind
        finally:
            try:
                c.close()
            except Exception:
                pass
    except Exception as e:  # noqa: BLE001
        logger.info("msg_budget decide pass-through: %s", type(e).__name__)
        return "pass", None


def make_wrapper(orig):
    def _wrapped(user_id, payload, *a, **kw):
        verdict, kind = decide(user_id, payload)
        if verdict == "suppress":
            logger.info("msg_budget: suppressed %s message (budget reached)", kind)
            return False
        return orig(user_id, payload, *a, **kw)
    _wrapped.__hd_budget_wrapper__ = True
    _wrapped.__wrapped_orig__ = orig
    return _wrapped


def ensure_wrapped(app):
    """Idempotent: wrap once per process; re-wrap if server replaced the function later."""
    try:
        for key, slot in (("LINE_PUSH_FN", "orig_push"), ("LINE_PUSH_MESSAGES_FN", "orig_multi")):
            fn = app.config.get(key)
            if fn is None or getattr(fn, "__hd_budget_wrapper__", False):
                continue
            _STATE[slot] = fn
            app.config[key] = make_wrapper(fn)
            _STATE["wrapped"] = True
    except Exception as e:  # noqa: BLE001
        logger.info("msg_budget wrap skipped: %s", e)
    return _STATE["wrapped"]


def today_summary(conn, now=None):
    now = now or _thai_now()
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    with conn.cursor() as cur:
        try:
            cur.execute(CREATE_SQL)
        except Exception:
            pass
        cur.execute("""SELECT kind, COUNT(*) FILTER (WHERE NOT suppressed) AS sent, COUNT(*) FILTER (WHERE suppressed) AS suppressed_n
                       FROM hd_patient_push_log WHERE sent_at >= %s GROUP BY kind ORDER BY 2 DESC""", (day_start,))
        rows = cur.fetchall()
        cur.execute("SELECT COUNT(DISTINCT recipient_hash) FROM hd_patient_push_log WHERE sent_at >= %s", (day_start,))
        recipients = cur.fetchone()[0]
    return {"date": day_start.date().isoformat(), "enabled": is_enabled(), "limit": budget_max(), "recipients": recipients,
            "kinds": [{"kind": r[0], "sent": r[1], "suppressed": r[2]} for r in rows]}


KIND_TH = {"urgent": "ด่วน/วิกฤต", "checkin": "เช็คอิน", "reminder": "เตือนนัดฟอก", "lab": "ผลเลือด", "summary": "สรุป",
           "link": "ลิงก์", "other": "อื่น ๆ"}


def week_summary(cur, days=7, now=None):
    """4 ธ.ค. 2569: จำนวนข้อความถึงผู้ป่วย/ญาติ รายวัน × ประเภท ย้อน days วัน — อ่านอย่างเดียว (ไม่มี DDL · ตารางยังไม่มี = None)
    → {"days": [{"date", "sent", "suppressed", "recipients", "kinds": {kind: n}}], "kinds": [...]}"""
    now = now or _thai_now()
    cur.execute("SELECT to_regclass('hd_patient_push_log') IS NOT NULL")
    r = cur.fetchone()
    if not (r and r[0]):
        return None
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=max(1, min(int(days or 7), 31)) - 1)
    cur.execute("""SELECT sent_at::date, kind, COUNT(*) FILTER (WHERE NOT suppressed), COUNT(*) FILTER (WHERE suppressed),
                          COUNT(DISTINCT recipient_hash)
                   FROM hd_patient_push_log WHERE sent_at >= %s GROUP BY 1, 2 ORDER BY 1 DESC""", (start,))
    by = {}
    for d, kind, sent, sup, _rec in cur.fetchall():
        x = by.setdefault(str(d), {"date": str(d), "sent": 0, "suppressed": 0, "kinds": {}})
        x["sent"] += int(sent or 0)
        x["suppressed"] += int(sup or 0)
        x["kinds"][kind or "other"] = int(sent or 0)
    cur.execute("""SELECT sent_at::date, COUNT(DISTINCT recipient_hash) FROM hd_patient_push_log
                   WHERE sent_at >= %s AND NOT suppressed GROUP BY 1""", (start,))
    for d, n in cur.fetchall():
        if str(d) in by:
            by[str(d)]["recipients"] = int(n or 0)
    days_out = [by[k] for k in sorted(by, reverse=True)]
    kinds = sorted({k for x in days_out for k in x["kinds"]}, key=lambda k: -sum(x["kinds"].get(k, 0) for x in days_out))
    return {"days": days_out, "kinds": [{"kind": k, "th": KIND_TH.get(k, k)} for k in kinds], "enabled": is_enabled(), "limit": budget_max()}
