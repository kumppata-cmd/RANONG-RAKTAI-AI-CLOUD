"""10 ธ.ค. 2569 — สารน้ำเข้า/ออกระหว่างฟอก + Net UF (⚙️ fluid_given · ค่าเริ่ม off = ไม่มีอะไรเปลี่ยน)

คำติชมพยาบาล + สูตรที่แพทย์กำหนด (10 ธ.ค. เย็น):
  Total UF ที่ตั้งเครื่อง = Net UF goal + น้ำเข้าระหว่างฟอก − ปัสสาวะ/สารน้ำออกอื่นที่วัดได้
  ⇒ Net UF = Total UF เครื่อง − น้ำเข้า + น้ำออก
  • น้ำเข้า = น้ำเข้าตั้งต้นจากวิธีต่อสาย (ต่อแบบคู่ 200 · ต่อทีละสาย 0 — ค่าตายตัว พยาบาลบวกในเป้าเครื่องเองอยู่แล้ว ระบบไม่บวกซ้ำ)
              + สารน้ำที่ให้เพิ่มระหว่างฟอก (NSS / Glucose / อื่น ๆ)
  • Total UF เครื่อง = ค่าสะสมจากเครื่องเท่านั้น (hd_uf_records / hd_flowsheet) — ไม่ใช้ actual_uf ของรอบ เพราะหลังปิดรอบอาจเป็นค่าที่คิดจากน้ำหนัก
  • เป็นตัวเลขแสดงเพิ่ม ไม่แก้ UF จริง/น้ำหนัก/เป้า UF ของรอบ · ระบบบอกผล 2 ทาง ไม่ตัดสินใจแทน
  • ไม่มีการลบ — "ยกเลิกรายการ" = ซ่อน พร้อมเหตุผล (เก็บประวัติไว้)
ตาราง hd_fluid_given สร้างเมื่อใช้งานครั้งแรกหลังเปิดสวิตช์ · ไม่มีชื่อ/HN ใน log
"""
import logging
from datetime import datetime

logger = logging.getLogger(__name__)

SWITCH = "fluid_given"
TYPES = ("NSS", "50% Glucose", "เลือด/ส่วนประกอบเลือด", "อื่น ๆ")
OUT_TYPES = ("ปัสสาวะ", "อาเจียน", "อื่น ๆ")
CONN = {"paired": 200, "single": 0}          # น้ำเข้าตั้งต้น (mL) — ค่าตายตัวตามที่แพทย์กำหนด
CONN_LABEL = {"paired": "ต่อแบบคู่", "single": "ต่อทีละสาย"}
WEIGHT_GAP_ML = 300                          # Net UF ต่างจากน้ำหนักที่ลดจริงเกินนี้ → ขึ้นหมายเหตุให้ตรวจ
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
        hidden_reason VARCHAR(120),
        direction VARCHAR(8) NOT NULL DEFAULT 'in')""",
    "ALTER TABLE hd_fluid_given ADD COLUMN IF NOT EXISTS direction VARCHAR(8) NOT NULL DEFAULT 'in'",
    "CREATE INDEX IF NOT EXISTS idx_hd_fluid_given_session ON hd_fluid_given(session_id)",
]
_ready = {"ok": False}


def ensure(cur):
    if _ready["ok"]:
        return
    for q in SQL:
        cur.execute(q)
    _ready["ok"] = True


def clean(fluid_type, volume_ml, note=None, direction="in"):
    """→ (type, ml, note, error) · error เป็นข้อความภาษาคนเมื่อข้อมูลใช้ไม่ได้"""
    t = str(fluid_type or "").strip()[:40]
    if not t:
        return None, None, None, "กรุณาเลือกชนิด" + ("น้ำออก" if direction == "out" else "สารน้ำ")
    try:
        ml = int(round(float(volume_ml)))
    except (TypeError, ValueError):
        return None, None, None, "กรุณาใส่ปริมาณเป็นตัวเลข (mL)"
    if not ML_MIN <= ml <= ML_MAX:
        return None, None, None, f"ปริมาณต้องอยู่ระหว่าง {ML_MIN}–{ML_MAX} mL — ตรวจตัวเลขอีกครั้ง"
    n = (str(note).strip()[:200] or None) if note else None
    return t, ml, n, None


def clean_direction(d):
    """→ 'in' | 'out' | None (ค่าอื่นใช้ไม่ได้ — 'conn' ตั้งได้ทาง set_conn เท่านั้น)"""
    d = str(d or "in").strip().lower()
    return d if d in ("in", "out") else None


def add(cur, session_id, fluid_type, volume_ml, given_at=None, note=None, nurse_id=None, direction="in"):
    cur.execute("""INSERT INTO hd_fluid_given (session_id, fluid_type, volume_ml, given_at, note, nurse_id, direction)
                   VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                (int(session_id), fluid_type, int(volume_ml), given_at or datetime.utcnow(), note, nurse_id, direction))
    return cur.fetchone()[0]


def set_conn(cur, session_id, mode, nurse_id=None):
    """วิธีต่อสาย → น้ำเข้าตั้งต้น (paired 200 · single 0) · เปลี่ยนใจ = ซ่อนของเดิมแล้วลงใหม่ (ไม่ลบ) → id | None เมื่อ mode ผิด"""
    if mode not in CONN:
        return None
    cur.execute("""UPDATE hd_fluid_given SET hidden = TRUE, hidden_by = %s, hidden_at = (NOW() AT TIME ZONE 'utc'), hidden_reason = %s
                   WHERE session_id = %s AND direction = 'conn' AND hidden = FALSE""",
                (nurse_id, "เปลี่ยนวิธีต่อสาย", int(session_id)))
    return add(cur, session_id, mode, CONN[mode], None, None, nurse_id, "conn")


def hide(cur, session_id, fluid_id, user_id=None, reason=None):
    """ยกเลิกรายการ (ซ่อน ไม่ลบ) → True เมื่อซ่อนได้"""
    cur.execute("""UPDATE hd_fluid_given SET hidden = TRUE, hidden_by = %s, hidden_at = (NOW() AT TIME ZONE 'utc'), hidden_reason = %s
                   WHERE id = %s AND session_id = %s AND hidden = FALSE RETURNING id""",
                (user_id, (str(reason).strip()[:120] or None) if reason else None, int(fluid_id), int(session_id)))
    return cur.fetchone() is not None


def _num(x):
    try:
        return float(x) if x is not None else None
    except (TypeError, ValueError):
        return None


def summary(cur, session_id):
    """ยอดของรอบ (mL):
      items/outs      รายการน้ำเข้าที่ให้เพิ่ม / น้ำออก
      conn, base_ml   วิธีต่อสาย ('paired'|'single'|None) และน้ำเข้าตั้งต้น
      extra_ml        น้ำที่ให้เพิ่มรวม (= total_ml ชื่อเดิม) · in_ml = base + extra · out_ml
      uf_ml           Total UF เครื่อง (ไม่มีค่าจากเครื่อง = None)
      net_uf_ml       uf_ml − in_ml + out_ml (uf_ml ไม่มี = None)
      goal_ml, net_goal_ml   เป้าที่ตั้งเครื่อง และ Net UF ตามเป้านั้น (goal − in + out)
      weight_loss_ml, weight_gap_ml, weight_flag   เทียบกับน้ำหนักที่ลดจริง (ชั่งที่คลินิก)"""
    sid = int(session_id)
    cur.execute("""SELECT id, fluid_type, volume_ml, given_at, note, direction FROM hd_fluid_given
                   WHERE session_id = %s AND hidden = FALSE ORDER BY given_at, id""", (sid,))
    items, outs, conn = [], [], None
    for r in cur.fetchall():
        d = (r[5] if len(r) > 5 else None) or "in"
        if d == "conn":
            conn = r[1] if r[1] in CONN else conn
            continue
        it = {"id": r[0], "type": r[1], "ml": int(r[2]), "at": (r[3].isoformat() + "Z") if r[3] else None, "note": r[4]}
        (outs if d == "out" else items).append(it)
    base = CONN.get(conn, 0)
    extra = sum(i["ml"] for i in items)
    out_ml = sum(i["ml"] for i in outs)
    in_ml = base + extra
    cur.execute("""SELECT GREATEST(COALESCE((SELECT MAX(uf_removed) FROM hd_uf_records WHERE session_id = %s AND uf_removed > 0), 0),
                                   COALESCE((SELECT MAX(total_uf) FROM hd_flowsheet WHERE session_id = %s AND total_uf > 0), 0)),
                          s.uf_goal, s.pre_weight, s.post_weight
                   FROM hd_sessions s WHERE s.id = %s""", (sid, sid, sid))
    r = cur.fetchone() or (None, None, None, None)
    uf = _num(r[0]) or 0.0
    uf_ml = int(round(uf)) if uf > 0 else None
    goal = _num(r[1] if len(r) > 1 else None)
    goal_ml = int(round(goal)) if goal and goal > 0 else None
    pre, post = _num(r[2] if len(r) > 2 else None), _num(r[3] if len(r) > 3 else None)
    net = (uf_ml - in_ml + out_ml) if uf_ml is not None else None
    loss = int(round((pre - post) * 1000)) if (pre and post) else None
    gap = (loss - net) if (loss is not None and net is not None) else None
    return {"items": items, "outs": outs, "conn": conn, "base_ml": base, "extra_ml": extra, "total_ml": extra,
            "in_ml": in_ml, "out_ml": out_ml, "uf_ml": uf_ml, "net_uf_ml": net,
            "goal_ml": goal_ml, "net_goal_ml": (goal_ml - in_ml + out_ml) if goal_ml is not None else None,
            "weight_loss_ml": loss, "weight_gap_ml": gap,
            "weight_flag": bool(gap is not None and abs(gap) > WEIGHT_GAP_ML),
            "has_any": bool(items or outs or conn)}


def lines(s):
    """ข้อความแยกช่องสำหรับใบสรุปรอบ → [(label, value)] · ไม่มีอะไรบันทึก = []"""
    if not s or not s.get("has_any"):
        return []
    parts = []
    if s.get("conn"):
        parts.append(f"{CONN_LABEL[s['conn']]} {s['base_ml']}")
    parts += [f"{i['type']} {i['ml']}" for i in s["items"]]
    out = [("Total UF เครื่อง", f"{s['uf_ml']} mL" if s["uf_ml"] is not None else "ยังไม่มีค่าจากเครื่อง"),
           ("น้ำเข้าระหว่างฟอก", f"{s['in_ml']} mL" + (f" ({' + '.join(parts)})" if parts else ""))]
    if s["outs"]:
        out.append(("น้ำออกอื่น", f"{s['out_ml']} mL ({' + '.join(i['type'] + ' ' + str(i['ml']) for i in s['outs'])})"))
    if s["net_uf_ml"] is not None:
        out.append(("Net UF", f"{s['net_uf_ml']} mL"))
    if s.get("weight_flag"):
        out.append(("ตรวจสอบ", f"น้ำหนักลดจริง {s['weight_loss_ml']} mL ต่างจาก Net UF {abs(s['weight_gap_ml'])} mL — ตรวจว่าลงน้ำเข้า/ออกครบ และชั่งน้ำหนักถูกต้อง"))
    return out
