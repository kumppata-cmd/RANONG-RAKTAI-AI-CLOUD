"""10 ธ.ค. 2569 — สารน้ำที่ให้ระหว่างฟอก + Net UF (⚙️ fluid_given · ค่าเริ่ม off = ไม่มีอะไรเปลี่ยน)

คำติชมพยาบาล: ปริมาณ NSS / Glucose ที่ให้ระหว่างฟอกยังต้องเขียนกระดาษ และอยากให้โปรแกรมสรุป Net UF
  • บันทึก ชนิด + ปริมาณ (mL) + เวลาให้ + หมายเหตุ ต่อรอบฟอก
  • Net UF = UF ที่เครื่องดึงสะสม − สารน้ำที่ให้รวม (แสดงเพิ่ม ไม่แก้ UF จริง/น้ำหนัก/เป้า UF ของรอบ)
  • ไม่มีการลบ — "ยกเลิกรายการ" = ซ่อน พร้อมเหตุผล (เก็บประวัติไว้)
ตาราง hd_fluid_given สร้างเมื่อใช้งานครั้งแรกหลังเปิดสวิตช์ · ไม่มีชื่อ/HN ใน log
"""
import logging
from datetime import datetime

logger = logging.getLogger(__name__)

SWITCH = "fluid_given"
TYPES = ("NSS", "50% Glucose", "เลือด/ส่วนประกอบเลือด", "อื่น ๆ")
ML_MIN, ML_MAX = 10, 2000
SQL = [
    """CREATE TABLE IF NOT EXISTS hd_fluid_given (
        id SERIAL PRIMARY KEY,
        session_id INTEGER NOT NULL REFERENCES hd_sessions(id),
        fluid_type VARCHAR(40) NOT NULL,
        volume_ml INTEGER NOT NULL,
        given_at TIMESTAMP NOT NULL,
        note VARCHAR(200),
        nurse_id INTEGER,
        created_at TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'utc'),
        hidden BOOLEAN NOT NULL DEFAULT FALSE,
        hidden_by INTEGER,
        hidden_at TIMESTAMP,
        hidden_reason VARCHAR(120))""",
    "CREATE INDEX IF NOT EXISTS idx_hd_fluid_given_session ON hd_fluid_given(session_id)",
]
_ready = {"ok": False}


def ensure(cur):
    if _ready["ok"]:
        return
    for q in SQL:
        cur.execute(q)
    _ready["ok"] = True


def clean(fluid_type, volume_ml, note=None):
    """→ (type, ml, note, error) · error เป็นข้อความภาษาคนเมื่อข้อมูลใช้ไม่ได้"""
    t = str(fluid_type or "").strip()[:40]
    if not t:
        return None, None, None, "กรุณาเลือกชนิดสารน้ำ"
    try:
        ml = int(round(float(volume_ml)))
    except (TypeError, ValueError):
        return None, None, None, "กรุณาใส่ปริมาณเป็นตัวเลข (mL)"
    if not ML_MIN <= ml <= ML_MAX:
        return None, None, None, f"ปริมาณต้องอยู่ระหว่าง {ML_MIN}–{ML_MAX} mL — ตรวจตัวเลขอีกครั้ง"
    n = (str(note).strip()[:200] or None) if note else None
    return t, ml, n, None


def add(cur, session_id, fluid_type, volume_ml, given_at=None, note=None, nurse_id=None):
    cur.execute("""INSERT INTO hd_fluid_given (session_id, fluid_type, volume_ml, given_at, note, nurse_id)
                   VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
                (int(session_id), fluid_type, int(volume_ml), given_at or datetime.utcnow(), note, nurse_id))
    return cur.fetchone()[0]


def hide(cur, session_id, fluid_id, user_id=None, reason=None):
    """ยกเลิกรายการ (ซ่อน ไม่ลบ) → True เมื่อซ่อนได้"""
    cur.execute("""UPDATE hd_fluid_given SET hidden = TRUE, hidden_by = %s, hidden_at = (NOW() AT TIME ZONE 'utc'), hidden_reason = %s
                   WHERE id = %s AND session_id = %s AND hidden = FALSE RETURNING id""",
                (user_id, (str(reason).strip()[:120] or None) if reason else None, int(fluid_id), int(session_id)))
    return cur.fetchone() is not None


def summary(cur, session_id):
    """→ {"items": [...], "total_ml", "uf_ml", "net_uf_ml"} · uf_ml = UF สะสมสูงสุดของรอบ (ไม่มี = None → net None)"""
    cur.execute("""SELECT id, fluid_type, volume_ml, given_at, note FROM hd_fluid_given
                   WHERE session_id = %s AND hidden = FALSE ORDER BY given_at, id""", (int(session_id),))
    items = [{"id": r[0], "type": r[1], "ml": int(r[2]), "at": (r[3].isoformat() + "Z") if r[3] else None, "note": r[4]}
             for r in cur.fetchall()]
    total = sum(i["ml"] for i in items)
    cur.execute("""SELECT GREATEST(COALESCE((SELECT MAX(uf_removed) FROM hd_uf_records WHERE session_id = %s AND uf_removed > 0), 0),
                                   COALESCE((SELECT actual_uf FROM hd_sessions WHERE id = %s), 0))""", (int(session_id), int(session_id)))
    r = cur.fetchone()
    uf = float(r[0]) if r and r[0] else 0.0
    uf_ml = int(round(uf)) if uf > 0 else None
    return {"items": items, "total_ml": total, "uf_ml": uf_ml,
            "net_uf_ml": (uf_ml - total) if (uf_ml is not None) else None}
