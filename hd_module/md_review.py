"""8 ธ.ค. 2569 — 🩺 บันทึกทบทวนรายเดือนของแพทย์แบบติ๊ก + ป้าย "รอบมีเหตุ" รายคน (แพทย์อนุมัติ 8 ธ.ค. 2569 ข้อ 1 และ 4)

⚙️ md_review (ค่าเริ่มต้น off — ปิดอยู่ = ไม่สร้างตาราง ไม่มีอะไรทำงาน)
ข้อ 1  ต่อผู้ป่วย 1 คนต่อเดือน แพทย์ติ๊ก ปกติ/ผิดปกติ 6 หัวข้อ + ทิศทาง DW เมื่อไม่เหมาะสม + หมายเหตุ
       แก้ไข = ซ่อนแถวเดิม แล้วบันทึกแถวใหม่ (ไม่ลบ ไม่เขียนทับ) · เฉพาะแพทย์/ผู้ดูแลเป็นผู้บันทึก
ข้อ 4  "รอบมีเหตุ" คำนวณจากข้อมูลที่พยาบาลบันทึกอยู่แล้ว (ช่องติ๊กภาวะแทรกซ้อน/ปัญหาทางเทคนิคใน Work Sheet
       หรือ SBP ต่ำสุดระหว่างฟอก < 90) — อ่านอย่างเดียว ไม่เพิ่มงานพยาบาล
ไม่ส่ง LINE · ไม่แก้ DW / ใบสั่งฟอก / รอบฟอก — เป็นบันทึกความเห็นของแพทย์และข้อสังเกตจากข้อมูลเท่านั้น
"""
import json
import logging
from datetime import date, datetime, timedelta, timezone

logger = logging.getLogger(__name__)

SWITCH = "md_review"
ITEMS = [("general", "อาการทั่วไป"), ("fluid", "สถานะน้ำ (บวม / หอบ)"), ("dw", "Dry weight เหมาะสม"),
         ("tolerance", "ทนการฟอกได้ดี"), ("access", "เส้นฟอก"), ("plan", "แผนการรักษาคงเดิม")]
ITEM_KEYS = [k for k, _ in ITEMS]
DW_DIR = {"low": "DW น่าจะต่ำไป", "high": "DW น่าจะสูงไป / ยังมีน้ำเกิน"}
NADIR_SBP = 90
COMP_TH = {"comp_hypotension": "ความดันตก", "comp_hypertension": "ความดันสูง", "comp_muscle_cramp": "ตะคริว",
           "comp_chest_pain": "เจ็บหน้าอก", "comp_headache": "ปวดศีรษะ", "comp_fever_chill": "ไข้ / หนาวสั่น",
           "comp_arrhythmia": "หัวใจเต้นผิดจังหวะ", "comp_va_problem": "ปัญหาเส้นฟอก", "comp_dialyzer": "ปฏิกิริยาต่อตัวกรอง",
           "comp_cardiac_arrest": "หัวใจหยุดเต้น", "comp_dds": "DDS", "comp_air_embolism": "ฟองอากาศ",
           "tech_blood_leak": "เลือดรั่ว", "tech_clot_dialyzer": "ตัวกรองอุดตัน", "tech_clotted_bloodline": "สายเลือดอุดตัน",
           "tech_machine_problem": "เครื่องมีปัญหา", "tech_needle_gt2": "แทงเข็มเกิน 2 ครั้ง"}
CREATE_SQL = """
CREATE TABLE IF NOT EXISTS hd_md_reviews (
    id SERIAL PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES hd_patient_mapping(id),
    hn VARCHAR(20),
    month DATE NOT NULL,
    items TEXT NOT NULL,
    dw_dir VARCHAR(10),
    note VARCHAR(500),
    reviewed_by VARCHAR(100),
    reviewed_at TIMESTAMP DEFAULT NOW(),
    hidden BOOLEAN NOT NULL DEFAULT FALSE,
    hidden_by VARCHAR(100),
    hidden_at TIMESTAMP
)
"""
INDEX_SQL = "CREATE INDEX IF NOT EXISTS ix_md_reviews_month ON hd_md_reviews(month, patient_id) WHERE hidden = FALSE"


def _thai_today():
    return (datetime.now(timezone.utc) + timedelta(hours=7)).date()


def enabled(get_setting):
    try:
        return str(get_setting(SWITCH, "off") or "off").strip().lower() in ("on", "1", "true", "yes")
    except Exception:  # noqa: BLE001
        return False


def parse_month(s, today=None):
    """'YYYY-MM' → date วันที่ 1 · ว่าง = เดือนนี้ · อนาคต หรือเก่ากว่า 12 เดือน = ValueError"""
    today = today or _thai_today()
    if not s:
        return today.replace(day=1)
    try:
        y, m = str(s).strip()[:7].split("-")
        d = date(int(y), int(m), 1)
    except Exception as e:  # noqa: BLE001
        raise ValueError("รูปแบบเดือนไม่ถูกต้อง (YYYY-MM)") from e
    cur_m = today.replace(day=1)
    if d > cur_m:
        raise ValueError("ยังไม่ถึงเดือนนั้น")
    if (cur_m.year - d.year) * 12 + (cur_m.month - d.month) > 12:
        raise ValueError("ย้อนหลังได้ไม่เกิน 12 เดือน")
    return d


def month_end(first):
    return (first.replace(day=28) + timedelta(days=4)).replace(day=1)       # วันที่ 1 ของเดือนถัดไป (ขอบบนแบบไม่รวม)


def validate(body):
    """→ (clean, error) · items ต้องครบทุกหัวข้อ ค่า ok/x · dw = x ต้องระบุทิศทาง"""
    raw = (body or {}).get("items")
    if not isinstance(raw, dict):
        return None, "ไม่มีรายการที่ติ๊ก"
    items = {}
    for k in ITEM_KEYS:
        v = str(raw.get(k) or "").strip().lower()
        if v not in ("ok", "x"):
            return None, f"ยังไม่ได้เลือก: {dict(ITEMS)[k]}"
        items[k] = v
    dw_dir = str((body or {}).get("dw_dir") or "").strip().lower() or None
    if items["dw"] == "x":
        if dw_dir not in DW_DIR:
            return None, "Dry weight ไม่เหมาะสม — กรุณาเลือกว่า น่าจะต่ำไป หรือ น่าจะสูงไป"
    else:
        dw_dir = None
    note = str((body or {}).get("note") or "").strip()[:500] or None
    return {"items": items, "dw_dir": dw_dir, "note": note}, None


def save(conn, hn, month, clean, who):
    """ซ่อนบันทึกเดิมของเดือนนั้น (ถ้ามี) แล้วบันทึกใหม่ → id · สร้างตารางครั้งแรกที่ใช้"""
    with conn.cursor() as cur:
        cur.execute(CREATE_SQL)
        cur.execute(INDEX_SQL)
        cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s AND is_active = TRUE ORDER BY id LIMIT 1", (hn,))
        p = cur.fetchone()
        if not p:
            conn.rollback()
            return None
        cur.execute("""UPDATE hd_md_reviews SET hidden = TRUE, hidden_by = %s, hidden_at = NOW()
                       WHERE patient_id = %s AND month = %s AND hidden = FALSE""", (who, p[0], month))
        cur.execute("""INSERT INTO hd_md_reviews (patient_id, hn, month, items, dw_dir, note, reviewed_by)
                       VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                    (p[0], hn, month, json.dumps(clean["items"]), clean["dw_dir"], clean["note"], who))
        rid = cur.fetchone()[0]
    conn.commit()
    return rid


def _reviews(cur, month):
    """บันทึกของเดือน (ไม่รวมที่ซ่อน) → {patient_id: {...}} · ตารางยังไม่มี = {}"""
    cur.execute("SELECT to_regclass('hd_md_reviews')")
    if not (cur.fetchone() or [None])[0]:
        return {}
    cur.execute("""SELECT patient_id, items, dw_dir, note, reviewed_by, reviewed_at FROM hd_md_reviews
                   WHERE month = %s AND hidden = FALSE ORDER BY id""", (month,))
    out = {}
    for pid, items, dw_dir, note, by, at in cur.fetchall():
        try:
            it = json.loads(items) if isinstance(items, str) else dict(items or {})
        except Exception:  # noqa: BLE001
            it = {}
        out[pid] = {"items": it, "dw_dir": dw_dir, "note": note, "by": by,
                    "at": at.isoformat() if at else None, "all_ok": bool(it) and all(v == "ok" for v in it.values())}
    return out


def events(cur, first, nxt):
    """รอบมีเหตุของเดือน [first, nxt) → {patient_id: {"sessions", "eventful", "counts": {ข้อ: n}, "list": [...]}} · อ่านอย่างเดียว
    มีเหตุ = พยาบาลติ๊กภาวะแทรกซ้อน/ปัญหาทางเทคนิคใน Work Sheet หรือ SBP ต่ำสุดระหว่างฟอก < 90"""
    cur.execute("""SELECT s.id, s.patient_id, s.session_date,
                          (SELECT MIN(x) FROM (SELECT sbp AS x FROM hd_vital_signs WHERE session_id = s.id AND sbp IS NOT NULL
                                               UNION ALL SELECT sbp FROM hd_flowsheet WHERE session_id = s.id AND sbp IS NOT NULL) q),
                          (SELECT COUNT(*) FROM (SELECT 1 FROM hd_vital_signs WHERE session_id = s.id AND sbp IS NOT NULL
                                                 UNION ALL SELECT 1 FROM hd_flowsheet WHERE session_id = s.id AND sbp IS NOT NULL) q)
                   FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                   WHERE p.is_active = TRUE AND s.status = 'completed' AND s.session_date >= %s AND s.session_date < %s
                   ORDER BY s.session_date, s.id""", (first, nxt))
    rows = cur.fetchall()
    ids = [r[0] for r in rows]
    ws = {}
    if ids:
        cur.execute("SAVEPOINT mr_ws")
        try:
            cols = list(COMP_TH)
            cur.execute(f"SELECT session_id, {', '.join('COALESCE(' + c + ', FALSE)' for c in cols)} "
                        "FROM hd_worksheet_data WHERE session_id = ANY(%s)", (ids,))
            for r in cur.fetchall():
                ws[r[0]] = [c for c, v in zip(cols, r[1:]) if v]
            cur.execute("RELEASE SAVEPOINT mr_ws")
        except Exception as e:  # noqa: BLE001
            cur.execute("ROLLBACK TO SAVEPOINT mr_ws")
            logger.info("md review: worksheet unavailable: %s", type(e).__name__)
            ws = {}
    out = {}
    for sid, pid, sdate, nadir, n_sbp in rows:
        P = out.setdefault(pid, {"sessions": 0, "eventful": 0, "counts": {}, "list": []})
        P["sessions"] += 1
        what = [COMP_TH[c] for c in ws.get(sid, [])]
        if nadir is not None and (n_sbp or 0) >= 2 and int(nadir) < NADIR_SBP and "ความดันตก" not in what:
            what.append(f"SBP ต่ำสุด {int(nadir)}")
        if what:
            P["eventful"] += 1
            for w in what:
                key = "SBP ต่ำสุด < 90 (ไม่ได้ติ๊ก)" if w.startswith("SBP ต่ำสุด") else w
                P["counts"][key] = P["counts"].get(key, 0) + 1
            P["list"].append({"session_id": sid, "date": sdate.isoformat(), "what": what})
    return out


def board(conn, month):
    """รายชื่อผู้ป่วย active + บันทึกทบทวนของเดือน + รอบมีเหตุ → dict · transaction อ่านอย่างเดียว"""
    nxt = month_end(month)
    try:
        with conn.cursor() as cur:
            try:
                cur.execute("SET TRANSACTION READ ONLY")
            except Exception:  # noqa: BLE001
                conn.rollback()
            cur.execute("SELECT id, hn, patient_name, dry_weight FROM hd_patient_mapping WHERE is_active = TRUE ORDER BY patient_name")
            pats = cur.fetchall()
            rv = _reviews(cur, month)
            ev = events(cur, month, nxt)
    finally:
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
    out, done, n_x, dw = [], 0, 0, {"ok": 0, "low": 0, "high": 0}
    for pid, hn, name, dry in pats:
        r = rv.get(pid)
        e = ev.get(pid) or {"sessions": 0, "eventful": 0, "counts": {}, "list": []}
        if r:
            done += 1
            n_x += 0 if r["all_ok"] else 1
            dw[r["dw_dir"] or "ok"] += 1
        out.append({"hn": hn, "name": name, "dw": float(dry) if dry is not None else None, "review": r, "events": e})
    return {"month": month.isoformat()[:7], "patients": out, "items": [{"key": k, "label": v} for k, v in ITEMS], "dw_dir": DW_DIR,
            "summary": {"patients": len(out), "reviewed": done, "with_abnormal": n_x, "dw_verdict": dw,
                        "with_events": sum(1 for p in out if p["events"]["eventful"]),
                        "sessions": sum(p["events"]["sessions"] for p in out),
                        "eventful_sessions": sum(p["events"]["eventful"] for p in out)}}
