"""🧭 Record Core — ทางเขียนกลางของ Vital Signs และ UF (1 ธ.ค. 2569, แพทย์อนุมัติ "ก")

ปัญหาเดิม: hd_vital_signs ถูก INSERT จาก 5 ทาง (Pre-HD · บันทึกระหว่างฟอก · modal vital · HD Monitoring Sheet · Quick BP)
และ hd_uf_records จาก 3 ทาง แต่ละทางมีกฎกันซ้ำไม่เท่ากัน → พยาบาลเจอ BP ซ้ำ (1 ธ.ค.) และไม่มีใครรู้ว่าแถวไหนมาจากทางไหน

กติกาของทางกลาง (ทุกทางต้องเรียกผ่านนี่):
- ทุกแถวมี `source` (pre_hd / intra_record / vital_modal / sheet / quick / magic_camera / voice / machine / import)
- Vital: ค่าเดียวกัน (sbp, dbp, hr) ของ session+phase เดียวกัน ภายใน DUP_WINDOW_MIN นาที = ซ้ำ → คืนแถวเดิม ไม่แทรก (created=False)
  ผู้เรียกใช้ created เป็นตัวตัดสินว่าจะประเมิน alert หรือไม่ → ไม่มี alert ซ้ำจากแถวซ้ำ
- UF: 1 ช่องเวลา (slot_time) ของ session = 1 แถว → มีแล้ว UPDATE · ไม่มี INSERT · ค่าสะสมเท่าเดิมภายใน 2 นาที = ซ้ำ
- ไม่ raise เรื่อง schema: ถ้าคอลัมน์ source ยังไม่มี (ก่อน boot-fix) แทรกแบบไม่มี source
- ไม่ commit เอง — อยู่ใน transaction ของผู้เรียก · ใช้ SAVEPOINT ภายในเพื่อไม่ทำ transaction ผู้เรียกพัง
"""
import logging
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

DUP_WINDOW_MIN = 2
SOURCES = ("pre_hd", "post_hd", "intra_record", "vital_modal", "sheet", "quick", "magic_camera", "voice", "machine", "import", "unknown")

BOOT_SQL = [
    "ALTER TABLE hd_vital_signs ADD COLUMN IF NOT EXISTS source VARCHAR(24)",
    "ALTER TABLE hd_uf_records ADD COLUMN IF NOT EXISTS source VARCHAR(24)",
]


# ช่วงที่ฐานข้อมูลยอมรับ (CHECK constraints ของ hd_vital_signs) — 3 ธ.ค. 2569: ตรวจก่อนถึง DB
# เดิมค่าเกินช่วง (เช่น พิมพ์ SBP 1100) → INSERT ล้มเงียบ (log "record_vital failed") พยาบาลเห็น "บันทึกสำเร็จ"
VITAL_LIMITS = (("sbp", "SBP", 30, 300), ("dbp", "DBP", 20, 200), ("hr", "PR", 20, 250))


def vital_range_error(sbp=None, dbp=None, hr=None):
    """→ ข้อความภาษาคน ถ้ามีค่านอกช่วง · None = ผ่าน"""
    vals = {"sbp": _num(sbp), "dbp": _num(dbp), "hr": _num(hr)}
    bad = [f"{label} {vals[k]} (ต้องอยู่ระหว่าง {lo}–{hi})" for k, label, lo, hi in VITAL_LIMITS
           if vals[k] is not None and not lo <= vals[k] <= hi]
    return ("ค่านอกช่วงที่บันทึกได้: " + " · ".join(bad) + " — ตรวจตัวเลขอีกครั้ง") if bad else None


def norm_source(s):
    s = (s or "unknown").strip().lower()
    return s if s in SOURCES else "unknown"


def _num(v, cast=int):
    if v in (None, ""):
        return None
    try:
        return cast(float(v)) if cast is int else cast(v)
    except (TypeError, ValueError):
        return None


def _same(a, b):
    return (a is None and b is None) or (a is not None and b is not None and float(a) == float(b))


def record_vital(cur, session_id, phase="intra", sbp=None, dbp=None, hr=None, temp=None, spo2=None, rr=None,
                 symptoms=None, nurse_id=None, recorded_at=None, source="unknown", dedup=True):
    """บันทึก vital 1 แถว → {"id", "created", "duplicate_of", "source"} · ไม่ raise (คืน id None เมื่อแทรกไม่ได้)"""
    sbp, dbp, hr, spo2, rr = _num(sbp), _num(dbp), _num(hr), _num(spo2), _num(rr)
    temp = _num(temp, float)
    src = norm_source(source)
    out = {"id": None, "created": False, "duplicate_of": None, "source": src}
    if all(v is None for v in (sbp, dbp, hr, temp, spo2, rr)) and not symptoms:
        return out
    err = vital_range_error(sbp, dbp, hr)
    if err:
        out["error"] = err
        logger.info("record_vital rejected (%s): out of range", src)
        return out
    ts = recorded_at or datetime.utcnow()
    cur.execute("SAVEPOINT rc_v")
    try:
        if dedup and sbp is not None:
            cur.execute("""SELECT id, sbp, dbp, heart_rate FROM hd_vital_signs
                           WHERE session_id = %s AND phase = %s::hd_vital_phase
                             AND recorded_at BETWEEN %s AND %s
                           ORDER BY ABS(EXTRACT(EPOCH FROM (recorded_at - %s))) ASC LIMIT 20""",
                        (session_id, phase, ts - timedelta(minutes=DUP_WINDOW_MIN), ts + timedelta(minutes=DUP_WINDOW_MIN), ts))
            for rid, s2, d2, h2 in cur.fetchall():
                if _same(s2, sbp) and _same(d2, dbp) and _same(h2, hr):
                    out["id"], out["duplicate_of"] = rid, rid
                    cur.execute("RELEASE SAVEPOINT rc_v")
                    return out
        try:
            cur.execute("""INSERT INTO hd_vital_signs
                               (session_id, phase, recorded_at, sbp, dbp, heart_rate, temperature, spo2, respiratory_rate, symptoms, nurse_id, source)
                           VALUES (%s, %s::hd_vital_phase, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                        (session_id, phase, ts, sbp, dbp, hr, temp, spo2, rr, symptoms, nurse_id, src))
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT rc_v")
            cur.execute("SAVEPOINT rc_v")
            cur.execute("""INSERT INTO hd_vital_signs
                               (session_id, phase, recorded_at, sbp, dbp, heart_rate, temperature, spo2, respiratory_rate, symptoms, nurse_id)
                           VALUES (%s, %s::hd_vital_phase, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                        (session_id, phase, ts, sbp, dbp, hr, temp, spo2, rr, symptoms, nurse_id))
        out["id"] = cur.fetchone()[0]
        out["created"] = True
        cur.execute("RELEASE SAVEPOINT rc_v")
    except Exception as e:
        cur.execute("ROLLBACK TO SAVEPOINT rc_v")
        logger.warning("record_vital failed (%s): %s", src, e)
    return out


def update_vital(cur, vital_id, session_id, sbp=None, dbp=None, hr=None, temp=None, spo2=None, source=None):
    """แก้แถวเดิม (ช่องเวลา Sheet เดิม / แก้ Pre-HD) — COALESCE เฉพาะค่าที่ส่งมา · คืน True เมื่อแก้ได้"""
    if vital_range_error(sbp, dbp, hr):
        return False
    cur.execute("SAVEPOINT rc_vu")
    try:
        cur.execute("""UPDATE hd_vital_signs SET sbp = COALESCE(%s, sbp), dbp = COALESCE(%s, dbp), heart_rate = COALESCE(%s, heart_rate),
                       temperature = COALESCE(%s, temperature), spo2 = COALESCE(%s, spo2)
                       WHERE id = %s AND session_id = %s RETURNING id""",
                    (_num(sbp), _num(dbp), _num(hr), _num(temp, float), _num(spo2), vital_id, session_id))
        ok = cur.fetchone() is not None
        if ok and source:
            try:
                cur.execute("UPDATE hd_vital_signs SET source = %s WHERE id = %s AND source IS NULL", (norm_source(source), vital_id))
            except Exception:
                cur.execute("ROLLBACK TO SAVEPOINT rc_vu")
                cur.execute("SAVEPOINT rc_vu")
        cur.execute("RELEASE SAVEPOINT rc_vu")
        return ok
    except Exception as e:
        cur.execute("ROLLBACK TO SAVEPOINT rc_vu")
        logger.warning("update_vital failed: %s", e)
        return False


def record_uf(cur, session_id, uf_removed=None, uf_rate=None, uf_remaining=None, recorded_at=None, slot_time=None,
              notes=None, nurse_id=None, source="unknown", dedup=True):
    """บันทึก UF: 1 ช่องเวลา = 1 แถว → {"id", "created", "updated", "duplicate_of", "source"} · ไม่ raise"""
    removed = _num(uf_removed, float)
    rate = _num(uf_rate, float)
    remaining = _num(uf_remaining, float)
    src = norm_source(source)
    out = {"id": None, "created": False, "updated": False, "duplicate_of": None, "source": src}
    if removed is None and rate is None and remaining is None:
        return out
    ts = recorded_at or datetime.utcnow()
    if not slot_time:
        slot_time = (ts + timedelta(hours=7)).strftime("%H:%M")
    cur.execute("SAVEPOINT rc_u")
    try:
        cur.execute("SELECT id, uf_removed, uf_rate, uf_remaining FROM hd_uf_records WHERE session_id = %s AND slot_time = %s ORDER BY id DESC LIMIT 1",
                    (session_id, slot_time))
        ex = cur.fetchone()
        if ex:
            if _same(ex[1], removed if removed is not None else ex[1]) and _same(ex[2], rate if rate is not None else ex[2]) \
                    and _same(ex[3], remaining if remaining is not None else ex[3]):
                out["id"], out["duplicate_of"] = ex[0], ex[0]
                cur.execute("RELEASE SAVEPOINT rc_u")
                return out
            cur.execute("""UPDATE hd_uf_records SET uf_removed = COALESCE(%s, uf_removed), uf_rate = COALESCE(%s, uf_rate),
                           uf_remaining = COALESCE(%s, uf_remaining), notes = COALESCE(%s, notes), recorded_at = COALESCE(%s, recorded_at)
                           WHERE id = %s""", (removed, rate, remaining, notes, recorded_at, ex[0]))
            out["id"], out["updated"] = ex[0], True
            cur.execute("RELEASE SAVEPOINT rc_u")
            return out
        if dedup and removed is not None:
            cur.execute("""SELECT id FROM hd_uf_records WHERE session_id = %s AND uf_removed = %s
                           AND recorded_at BETWEEN %s AND %s LIMIT 1""",
                        (session_id, removed, ts - timedelta(minutes=DUP_WINDOW_MIN), ts + timedelta(minutes=DUP_WINDOW_MIN)))
            d = cur.fetchone()
            if d:
                out["id"], out["duplicate_of"] = d[0], d[0]
                cur.execute("RELEASE SAVEPOINT rc_u")
                return out
        try:
            cur.execute("""INSERT INTO hd_uf_records (session_id, slot_time, uf_removed, uf_rate, uf_remaining, recorded_at, nurse_id, notes, source)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                        (session_id, slot_time, removed, rate, remaining, ts, nurse_id, notes, src))
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT rc_u")
            cur.execute("SAVEPOINT rc_u")
            cur.execute("""INSERT INTO hd_uf_records (session_id, slot_time, uf_removed, uf_rate, uf_remaining, recorded_at, nurse_id, notes)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                        (session_id, slot_time, removed, rate, remaining, ts, nurse_id, notes))
        out["id"] = cur.fetchone()[0]
        out["created"] = True
        cur.execute("RELEASE SAVEPOINT rc_u")
    except Exception as e:
        cur.execute("ROLLBACK TO SAVEPOINT rc_u")
        logger.warning("record_uf failed (%s): %s", src, e)
    return out


def sync_actual_uf(cur, session_id):
    """actual_uf = ค่าสะสมสูงสุดของรอบ (กติกาเดียวกับ UF Watch) — ไม่ถอยหลังเมื่อแก้ช่องเก่า"""
    try:
        cur.execute("""UPDATE hd_sessions SET actual_uf = (SELECT MAX(uf_removed) FROM hd_uf_records WHERE session_id = %s AND uf_removed > 0)
                       WHERE id = %s""", (session_id, session_id))
    except Exception as e:
        logger.info("sync_actual_uf: %s", e)
