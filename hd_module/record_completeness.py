"""8 ธ.ค. 2569 — 📋 ตรวจความครบถ้วนของบันทึกรอบฟอกย้อนหลัง (แพทย์อนุมัติ 8 ธ.ค. 2569 ข้อ 6)

⚙️ record_completeness (ค่าเริ่มต้น off) · อ่านอย่างเดียว ไม่บันทึก ไม่ส่ง LINE ไม่บังคับ ไม่ล็อกอะไร
ต่างจากรายการเตือนตอนกดจบรอบ (ที่มีอยู่แล้ว): หน้านี้รวมรอบที่ "จบไปแล้วแต่ยังขาดข้อมูล" ย้อนหลัง ให้ตามเก็บได้ในที่เดียว
"""
import logging
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

SWITCH = "record_completeness"
RULES = [("pre_weight", "น้ำหนักก่อนฟอก"), ("post_weight", "น้ำหนักหลังฟอก"), ("uf_goal", "เป้า UF"), ("actual_uf", "UF ที่ดึงได้จริง"),
         ("pre_bp", "ความดันก่อนฟอก"), ("post_bp", "ความดันหลังฟอก (ช่องหลังฟอก หรือช่องจำหน่ายใน Work Sheet)"), ("worksheet", "Work Sheet ยังไม่ได้บันทึก"),
         ("complication", "ช่องภาวะแทรกซ้อนยังไม่ได้ติ๊ก (รวมช่อง \"ไม่มี\")"), ("esa", "ยังไม่บันทึกการให้ ESA")]
RULE_TH = dict(RULES)
COMP_COLS = ["comp_hypotension", "comp_hypertension", "comp_muscle_cramp", "comp_chest_pain", "comp_headache", "comp_fever_chill",
             "comp_arrhythmia", "comp_va_problem", "comp_dialyzer", "comp_cardiac_arrest", "comp_dds", "comp_air_embolism",
             "comp_no_complication"]


def enabled(get_setting):
    try:
        return str(get_setting(SWITCH, "off") or "off").strip().lower() in ("on", "1", "true", "yes")
    except Exception:  # noqa: BLE001
        return False


def _thai_today():
    return (datetime.now(timezone.utc) + timedelta(hours=7)).date()


def missing(r):
    """r = dict ของ 1 รอบ → [rule key ที่ขาด] (ฟังก์ชันบริสุทธิ์)
    ESA: นับว่าขาดเฉพาะผู้ป่วยที่มียา ESA และช่อง esa_given ยังว่าง (None) — False = บันทึกแล้วว่าไม่ได้ให้ ไม่นับ"""
    out = []
    for k in ("pre_weight", "post_weight", "uf_goal", "actual_uf"):
        if r.get(k) is None:
            out.append(k)
    if not r.get("has_pre_bp"):
        out.append("pre_bp")
    if not r.get("has_post_bp"):
        out.append("post_bp")
    if r.get("ws") is None:
        pass                                                 # ตาราง Work Sheet อ่านไม่ได้ → ไม่ตัดสิน
    elif not r["ws"]:
        out.append("worksheet")
    elif not r.get("comp_touched"):
        out.append("complication")
    if r.get("on_esa") and r.get("esa_given") is None:
        out.append("esa")
    return out


def scan(conn, days=7, today=None):
    """รอบที่จบแล้ว (หรือปล่อยเตียงแล้ว) ใน N วันล่าสุดที่ยังขาดข้อมูล → dict · transaction อ่านอย่างเดียว"""
    today = today or _thai_today()
    days = max(1, min(int(days or 7), 31))
    since = today - timedelta(days=days - 1)
    try:
        with conn.cursor() as cur:
            try:
                cur.execute("SET TRANSACTION READ ONLY")
            except Exception:  # noqa: BLE001
                conn.rollback()
            cur.execute("""
                SELECT s.id, s.session_date, s.bed_number, p.hn, p.patient_name, s.status,
                       s.pre_weight, s.post_weight, s.uf_goal, s.actual_uf, s.esa_given,
                       COALESCE(p.esa_drug, '') <> '',
                       (EXISTS (SELECT 1 FROM hd_vital_signs v WHERE v.session_id = s.id AND v.phase = 'pre' AND v.sbp IS NOT NULL)
                        OR EXISTS (SELECT 1 FROM hd_flowsheet f WHERE f.session_id = s.id AND f.sbp IS NOT NULL)),
                       EXISTS (SELECT 1 FROM hd_vital_signs v WHERE v.session_id = s.id AND v.phase = 'post' AND v.sbp IS NOT NULL)
                FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                WHERE s.session_date >= %s AND s.session_date <= %s
                  AND (s.status = 'completed' OR (s.status = 'in_progress' AND s.bed_released_at IS NOT NULL))
                ORDER BY s.session_date DESC, s.bed_number NULLS LAST, s.id""", (since, today))
            rows = cur.fetchall()
            ws = None
            ws_bp = set()
            ids = [r[0] for r in rows]
            cur.execute("SAVEPOINT rc_ws")
            try:
                ws = {}
                if ids:
                    cur.execute("SELECT session_id, (" + " OR ".join(f"COALESCE({c}, FALSE)" for c in COMP_COLS) + "), "
                                "bp_discharge_sbp IS NOT NULL FROM hd_worksheet_data WHERE session_id = ANY(%s)", (ids,))
                    for sid, t, dbp in cur.fetchall():
                        ws[sid] = bool(t)
                        if dbp:
                            ws_bp.add(sid)       # BP ตอนจำหน่ายใน Work Sheet นับเป็น BP หลังฟอกได้ (ผลจริง 8 ธ.ค.: ช่อง post ว่างครึ่งหนึ่ง)
                cur.execute("RELEASE SAVEPOINT rc_ws")
            except Exception as e:  # noqa: BLE001
                cur.execute("ROLLBACK TO SAVEPOINT rc_ws")
                logger.info("record completeness: worksheet unavailable: %s", type(e).__name__)
                ws = None
    finally:
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
    items, counts, by_day = [], {k: 0 for k, _ in RULES}, {}
    for (sid, sdate, bed, hn, name, status, prew, postw, goal, uf, esa_given, on_esa, pre_bp, post_bp) in rows:
        r = {"pre_weight": prew, "post_weight": postw, "uf_goal": goal, "actual_uf": uf, "esa_given": esa_given, "on_esa": on_esa,
             "has_pre_bp": pre_bp, "has_post_bp": post_bp or sid in ws_bp,
             "ws": None if ws is None else (sid in ws), "comp_touched": bool(ws and ws.get(sid))}
        miss = missing(r)
        d = by_day.setdefault(sdate.isoformat(), {"sessions": 0, "incomplete": 0})
        d["sessions"] += 1
        if not miss:
            continue
        d["incomplete"] += 1
        for k in miss:
            counts[k] += 1
        items.append({"session_id": sid, "date": sdate.isoformat(), "bed": bed, "hn": hn, "name": name, "status": status,
                      "missing": miss, "missing_th": [RULE_TH[k] for k in miss]})
    return {"days": days, "since": since.isoformat(), "until": today.isoformat(), "sessions": len(rows), "incomplete": len(items),
            "complete_pct": round((len(rows) - len(items)) * 100.0 / len(rows), 1) if rows else None,
            "counts": [{"key": k, "label": v, "n": counts[k]} for k, v in RULES], "by_day": by_day, "items": items,
            "worksheet_readable": ws is not None}
