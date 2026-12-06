"""🎯 คำสั่งปรับ Dry weight — แพทย์สั่ง → พยาบาลยืนยันที่หน้าเริ่มฟอก (Pre-HD) → ค่าใหม่เข้าทั้งระบบพร้อมกัน
แพทย์อนุมัติ 6 ธ.ค. 2569 ("ให้ล็อกการเริ่มฟอกจนกว่าพยาบาลจะกดยืนยัน")

สวิตช์ ⚙️ dw_nurse_confirm (ค่าเริ่มต้น ปิด) — ปิดอยู่ = ทุกอย่างทำงานเหมือนเดิม (แพทย์แก้/อนุมัติแล้วมีผลทันที)
เปิดแล้ว:
  1) แพทย์ (physician/admin) สั่งปรับ DW ที่หน้าแก้ไขผู้ป่วย หรืออนุมัติข้อเสนอ DW Autopilot
     → เก็บเป็น "คำสั่งรอยืนยัน" (ตารางนี้) ยังไม่เปลี่ยน hd_patient_mapping.dry_weight
     · เปลี่ยนเกิน LARGE_STEP_KG ต้องยืนยันซ้ำ (กันพิมพ์ผิด) · คำสั่งใหม่แทนคำสั่งเดิมที่ยังค้าง
  2) หน้าเริ่มฟอกขึ้นแถบแจ้ง · เริ่มรอบฟอก (in_progress) ของรายนั้นไม่ได้จนกว่าพยาบาลจะกด
       "รับทราบและใช้ค่าใหม่"  → เขียนทะเบียน + ใบสั่งฟอก + ปิดข้อเสนอ Autopilot ที่อิงค่าเก่า ในธุรกรรมเดียว
       "ยังไม่ใช้ — แจ้งแพทย์"   → ปลดล็อก ใช้ค่าเดิม · แจ้ง LINE ส่วนตัวของแพทย์ (เหตุผลบังคับ)
  3) ผู้ป่วยกำลังฟอกอยู่ → ยืนยันไม่ได้ (มีผลรอบถัดไป ไม่เปลี่ยนเป้า UF ของรอบที่กำลังเดิน)

ไม่แตะ: การนำเข้า Excel รายชื่อ (มีผลทันทีเหมือนเดิม) · การแก้ DW โดยพยาบาล (เหมือนเดิม) · server.py
"""
import logging

logger = logging.getLogger(__name__)

SWITCH = "dw_nurse_confirm"
LARGE_STEP_KG = 2.0
DW_MIN, DW_MAX = 20.0, 200.0

SQL = [
    """CREATE TABLE IF NOT EXISTS hd_dw_orders (
        id SERIAL PRIMARY KEY,
        patient_id INTEGER NOT NULL,
        hn VARCHAR(20) NOT NULL,
        from_dw NUMERIC(5,1),
        to_dw NUMERIC(5,1) NOT NULL,
        source VARCHAR(40),
        note VARCHAR(300),
        ordered_by VARCHAR(80),
        ordered_role VARCHAR(20),
        ordered_at TIMESTAMPTZ DEFAULT NOW(),
        status VARCHAR(12) NOT NULL DEFAULT 'pending',
        decided_by VARCHAR(80),
        decided_at TIMESTAMPTZ,
        decide_note VARCHAR(300)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_hd_dw_orders_pending ON hd_dw_orders (patient_id) WHERE status = 'pending'",
]
_ready = {"ok": False}

STATUS_TH = {"pending": "รอพยาบาลยืนยัน", "confirmed": "พยาบาลยืนยันแล้ว", "declined": "พยาบาลยังไม่ใช้ (แจ้งแพทย์)",
             "superseded": "ถูกแทนด้วยคำสั่งใหม่", "cancelled": "แพทย์ยกเลิก"}


def ensure(cur):
    if _ready["ok"]:
        return
    for q in SQL:
        cur.execute(q)
    _ready["ok"] = True


def is_on(get_setting):
    try:
        return str(get_setting(SWITCH, "off") or "off").strip().lower() == "on"
    except Exception:
        return False


def _f(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def validate(to_dw, from_dw, confirm_large=False):
    """→ (ค่า float, None) หรือ (None, {"error", "code"}) — ตรรกะล้วน"""
    new = _f(to_dw)
    if new is None:
        return None, {"error": "Dry weight ต้องเป็นตัวเลข", "code": "invalid"}
    if not (DW_MIN <= new <= DW_MAX):
        return None, {"error": "Dry weight อยู่นอกช่วงที่สมเหตุสมผล (20–200 kg)", "code": "range"}
    old = _f(from_dw)
    if old is not None and abs(new - old) < 0.05:
        return None, {"error": "ค่าใหม่เท่ากับ Dry weight ปัจจุบัน", "code": "same"}
    if old is not None and abs(new - old) > LARGE_STEP_KG + 1e-9 and not confirm_large:
        return None, {"error": f"เปลี่ยน Dry weight {old:.1f} → {new:.1f} kg (ต่าง {abs(new - old):.1f} kg) มากกว่า {LARGE_STEP_KG:g} kg — ยืนยันอีกครั้งว่าถูกต้อง",
                      "code": "need_confirm_large", "from": old, "to": new}
    return round(new, 1), None


def _row(r):
    return {"id": r[0], "patient_id": r[1], "hn": r[2], "from_dw": _f(r[3]), "to_dw": _f(r[4]), "source": r[5] or "", "note": r[6] or "",
            "ordered_by": r[7] or "", "ordered_at": r[8].isoformat() if hasattr(r[8], "isoformat") else r[8], "status": r[9],
            "status_th": STATUS_TH.get(r[9], r[9]), "decided_by": r[10] or "",
            "decided_at": r[11].isoformat() if hasattr(r[11], "isoformat") else r[11], "decide_note": r[12] or ""}


_COLS = "id, patient_id, hn, from_dw, to_dw, source, note, ordered_by, ordered_at, status, decided_by, decided_at, decide_note"


def create(cur, patient_id, hn, to_dw, who, role, source="edit", note="", confirm_large=False):
    """สร้างคำสั่งรอยืนยัน (ไม่ commit) → (order, None) หรือ (None, error dict) · คำสั่งเดิมที่ค้างของรายเดียวกันถูกแทน"""
    ensure(cur)
    cur.execute("SELECT dry_weight FROM hd_patient_mapping WHERE id = %s", (patient_id,))
    r = cur.fetchone()
    if not r:
        return None, {"error": "ไม่พบผู้ป่วย", "code": "not_found"}
    new, err = validate(to_dw, r[0], confirm_large)
    if err:
        return None, err
    cur.execute("""UPDATE hd_dw_orders SET status = 'superseded', decided_by = %s, decided_at = NOW()
                   WHERE patient_id = %s AND status = 'pending'""", ((who or "")[:80], patient_id))
    cur.execute(f"""INSERT INTO hd_dw_orders (patient_id, hn, from_dw, to_dw, source, note, ordered_by, ordered_role)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING {_COLS}""",
                (patient_id, hn, _f(r[0]), new, (source or "")[:40], (note or "")[:300], (who or "")[:80], (role or "")[:20]))
    return _row(cur.fetchone()), None


def pending_for(cur, patient_id=None, hn=None):
    """คำสั่งที่ยังรอยืนยันของผู้ป่วย (ล่าสุด) หรือ None"""
    ensure(cur)
    if patient_id is not None:
        cur.execute(f"SELECT {_COLS} FROM hd_dw_orders WHERE patient_id = %s AND status = 'pending' ORDER BY id DESC LIMIT 1", (patient_id,))
    else:
        cur.execute(f"SELECT {_COLS} FROM hd_dw_orders WHERE hn = %s AND status = 'pending' ORDER BY id DESC LIMIT 1", (hn,))
    r = cur.fetchone()
    return _row(r) if r else None


def list_orders(cur, status="pending", limit=100):
    ensure(cur)
    where, params = ("", ()) if status == "all" else ("WHERE o.status = %s", (status,))
    cur.execute(f"""SELECT {', '.join('o.' + c for c in _COLS.split(', '))}, p.patient_name, p.dry_weight
                    FROM hd_dw_orders o LEFT JOIN hd_patient_mapping p ON p.id = o.patient_id
                    {where} ORDER BY o.id DESC LIMIT %s""", params + (limit,))
    out = []
    for r in cur.fetchall():
        d = _row(r[:13])
        d.update({"name": r[13] or "", "now_dw": _f(r[14])})
        out.append(d)
    return out


def _get(cur, order_id, for_update=True):
    cur.execute(f"SELECT {_COLS} FROM hd_dw_orders WHERE id = %s" + (" FOR UPDATE" if for_update else ""), (order_id,))
    r = cur.fetchone()
    return _row(r) if r else None


def confirm(cur, order_id, who):
    """พยาบาลยืนยัน → เขียนค่าใหม่ทุกที่ในธุรกรรมเดียว (ไม่ commit) → (order, None) หรือ (None, error dict)"""
    ensure(cur)
    o = _get(cur, order_id)
    if not o:
        return None, {"error": "ไม่พบคำสั่งนี้", "code": "not_found"}
    if o["status"] != "pending":
        return None, {"error": f"คำสั่งนี้{STATUS_TH.get(o['status'], o['status'])}แล้ว", "code": "not_pending"}
    cur.execute("SELECT 1 FROM hd_sessions WHERE patient_id = %s AND status = 'in_progress' AND bed_released_at IS NULL LIMIT 1", (o["patient_id"],))
    if cur.fetchone():
        return None, {"error": "ผู้ป่วยกำลังฟอกอยู่ — ยืนยันได้ตอนเริ่มรอบถัดไป (ไม่เปลี่ยนเป้า UF ของรอบที่กำลังเดิน)", "code": "in_progress"}
    cur.execute("UPDATE hd_patient_mapping SET dry_weight = %s, updated_at = NOW() WHERE id = %s", (o["to_dw"], o["patient_id"]))
    sync_downstream(cur, o["patient_id"], o["to_dw"])
    cur.execute("UPDATE hd_dw_orders SET status = 'confirmed', decided_by = %s, decided_at = NOW() WHERE id = %s", ((who or "")[:80], order_id))
    o.update({"status": "confirmed", "status_th": STATUS_TH["confirmed"], "decided_by": who or ""})
    return o, None


def sync_downstream(cur, patient_id, new_dw):
    """ให้ใบสั่งฟอกตามทะเบียน + ปิดข้อเสนอ DW Autopilot ที่อิงค่าเก่า (เหมือนเส้นทางแก้ไขผู้ป่วยเดิม)"""
    cur.execute("UPDATE hd_prescriptions SET dry_weight_target = %s, updated_at = NOW() WHERE patient_id = %s AND is_active = TRUE",
                (new_dw, patient_id))
    cur.execute("SAVEPOINT dwo_sup")
    try:
        from .dw_autopilot import CREATE_SQL as _DW_SQL, supersede_stale
        cur.execute(_DW_SQL)
        supersede_stale(cur)
        cur.execute("RELEASE SAVEPOINT dwo_sup")
    except Exception as e:
        cur.execute("ROLLBACK TO SAVEPOINT dwo_sup")
        logger.warning("dw order: supersede skipped (%s)", str(e)[:80])


def close(cur, order_id, who, status, note=""):
    """ปิดคำสั่งโดยไม่ใช้ค่า: status = 'declined' (พยาบาล — เหตุผลบังคับ) หรือ 'cancelled' (แพทย์)"""
    ensure(cur)
    if status not in ("declined", "cancelled"):
        return None, {"error": "status ไม่ถูกต้อง", "code": "invalid"}
    note = (note or "").strip()[:300]
    if status == "declined" and not note:
        return None, {"error": "กรุณาระบุเหตุผลที่ยังไม่ใช้ค่าใหม่ (ส่งถึงแพทย์)", "code": "need_reason"}
    o = _get(cur, order_id)
    if not o:
        return None, {"error": "ไม่พบคำสั่งนี้", "code": "not_found"}
    if o["status"] != "pending":
        return None, {"error": f"คำสั่งนี้{STATUS_TH.get(o['status'], o['status'])}แล้ว", "code": "not_pending"}
    cur.execute("UPDATE hd_dw_orders SET status = %s, decided_by = %s, decided_at = NOW(), decide_note = %s WHERE id = %s",
                (status, (who or "")[:80], note, order_id))
    o.update({"status": status, "status_th": STATUS_TH[status], "decided_by": who or "", "decide_note": note})
    return o, None


def order_text(o):
    """ข้อความแถบแจ้ง/LINE — ไม่มีชื่อผู้ป่วย"""
    frm = f"{o['from_dw']:.1f}" if o.get("from_dw") is not None else "ยังไม่มี"
    return f"แพทย์สั่งปรับ Dry weight {frm} → {o['to_dw']:.1f} kg" + (f" ({o['note']})" if o.get("note") else "") + f" · โดย {o.get('ordered_by') or '-'}"
