"""⚫ ผลลัพธ์ผู้ป่วย (เสียชีวิต / ย้าย / ปลูกถ่าย / ไตฟื้น / หยุดรักษา / ขาดการติดต่อ) — 29 พ.ย. 2569 (อนุมัติ)

ปรับปรุงปุ่ม "ระงับ" เดิม: ระงับต้องระบุผลลัพธ์ + วันที่ (เสียชีวิต → หมวดสาเหตุ/สถานที่/รายละเอียด/ICD-10) → ตาราง hd_patient_outcomes
ข้อมูลผู้ป่วยเดิมไม่ถูกแตะ · is_active=FALSE ยังเป็นกลไกซ่อนจากงานประจำวัน (ใช้อยู่แล้ว 90 จุด) · กู้คืนได้ (แถวผลลัพธ์ถูกทำเครื่องหมาย reverted)
สถิติรายปี: อัตราตายต่อ 100 patient-years (patient-years ประมาณจาก "เดือนที่มีรอบฟอก ≥1 ครั้ง" ของแต่ละคน /12 — ระบุชัดในผล)
"""
import csv
import io
import logging
from datetime import date, datetime, timedelta, timezone

logger = logging.getLogger(__name__)

OUTCOMES = {"death": "เสียชีวิต", "transfer": "ย้ายหน่วย/โรงพยาบาล", "transplant": "ปลูกถ่ายไต", "recovery": "ไตฟื้น หยุดฟอก",
            "withdraw": "ขอหยุดการรักษา", "lost": "ขาดการติดต่อ", "other": "อื่น ๆ"}
CAUSES = {"cardiovascular": "หัวใจและหลอดเลือด", "infection": "ติดเชื้อ / sepsis", "stroke": "หลอดเลือดสมอง", "cancer": "มะเร็ง",
          "withdrawal": "ขอหยุดฟอก", "bleeding": "เลือดออก", "hyperk_overload": "โพแทสเซียมสูง / น้ำเกิน", "accident": "อุบัติเหตุ",
          "other": "อื่น ๆ", "unknown": "ไม่ทราบ"}
PLACES = {"unit": "ในหน่วยไตเทียม", "hospital": "โรงพยาบาลนี้", "home": "บ้าน", "other_hospital": "โรงพยาบาลอื่น", "unknown": "ไม่ทราบ"}

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS hd_patient_outcomes (
    id SERIAL PRIMARY KEY,
    patient_id INTEGER NOT NULL,
    hn VARCHAR(20),
    outcome VARCHAR(20) NOT NULL,
    event_date DATE NOT NULL,
    cause_category VARCHAR(30),
    cause_detail VARCHAR(300),
    icd10 VARCHAR(10),
    place VARCHAR(20),
    notes VARCHAR(500),
    recorded_by VARCHAR(100),
    recorded_at TIMESTAMP DEFAULT NOW(),
    updated_at TIMESTAMP,
    reverted BOOLEAN DEFAULT FALSE
)"""
INDEX_SQL = "CREATE INDEX IF NOT EXISTS ix_outcomes_patient ON hd_patient_outcomes(patient_id, reverted)"


def ensure_tables(conn):
    with conn.cursor() as cur:
        cur.execute(CREATE_SQL)
        cur.execute(INDEX_SQL)
    conn.commit()


def _thai_today():
    return (datetime.now(timezone.utc) + timedelta(hours=7)).date()


def validate(body):
    """→ (clean_dict, error_message)"""
    outcome = (body.get("outcome") or "").strip().lower()
    if outcome not in OUTCOMES:
        return None, "ต้องระบุผลลัพธ์ (เสียชีวิต/ย้าย/ปลูกถ่าย/ไตฟื้น/หยุดรักษา/ขาดการติดต่อ/อื่น ๆ)"
    ev = (body.get("event_date") or "").strip()[:10]
    try:
        ev_date = date.fromisoformat(ev)
    except ValueError:
        return None, "ต้องระบุวันที่ (YYYY-MM-DD)"
    if ev_date > _thai_today() + timedelta(days=1):
        return None, "วันที่อยู่ในอนาคต"
    if ev_date < date(2000, 1, 1):
        return None, "วันที่ไม่สมเหตุสมผล"
    cause = (body.get("cause_category") or "").strip().lower() or None
    place = (body.get("place") or "").strip().lower() or None
    if outcome == "death":
        if cause not in CAUSES:
            return None, "เสียชีวิตต้องระบุหมวดสาเหตุ"
        if place and place not in PLACES:
            return None, "สถานที่ไม่ถูกต้อง"
    else:
        cause, place = None, None
    return {"outcome": outcome, "event_date": ev_date, "cause_category": cause, "cause_detail": (body.get("cause_detail") or "").strip()[:300] or None,
            "icd10": (body.get("icd10") or "").strip().upper()[:10] or None, "place": place,
            "notes": (body.get("notes") or "").strip()[:500] or None}, None


def record(conn, patient_id, hn, clean, who):
    """บันทึกผลลัพธ์ (แถวเดิมที่ยัง active ของผู้ป่วยนี้จะถูกแทนที่ = แก้ไขได้) → id"""
    ensure_tables(conn)
    with conn.cursor() as cur:
        cur.execute("UPDATE hd_patient_outcomes SET reverted = TRUE, updated_at = NOW() WHERE patient_id = %s AND reverted = FALSE", (patient_id,))
        cur.execute("""INSERT INTO hd_patient_outcomes (patient_id, hn, outcome, event_date, cause_category, cause_detail, icd10, place, notes, recorded_by)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                    (patient_id, hn, clean["outcome"], clean["event_date"], clean["cause_category"], clean["cause_detail"], clean["icd10"],
                     clean["place"], clean["notes"], (who or "")[:100]))
        oid = cur.fetchone()[0]
    return oid


def revert(conn, patient_id):
    with conn.cursor() as cur:
        cur.execute("UPDATE hd_patient_outcomes SET reverted = TRUE, updated_at = NOW() WHERE patient_id = %s AND reverted = FALSE", (patient_id,))
        return cur.rowcount


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else (str(v) if v is not None else None)


def _row(r):
    return {"id": r[0], "outcome": r[1], "outcome_th": OUTCOMES.get(r[1], r[1]), "event_date": _iso(r[2]),
            "cause_category": r[3], "cause_th": CAUSES.get(r[3]) if r[3] else None, "cause_detail": r[4], "icd10": r[5], "place": r[6],
            "place_th": PLACES.get(r[6]) if r[6] else None, "notes": r[7], "recorded_by": r[8], "recorded_at": _iso(r[9])}


def current(conn, patient_id):
    """ผลลัพธ์ปัจจุบันของผู้ป่วย (None = ยังรักษาอยู่/ระงับโดยไม่ระบุเหตุผล)"""
    try:
        with conn.cursor() as cur:
            cur.execute("SAVEPOINT po")
            cur.execute("""SELECT id, outcome, event_date, cause_category, cause_detail, icd10, place, notes, recorded_by, recorded_at
                           FROM hd_patient_outcomes WHERE patient_id = %s AND reverted = FALSE ORDER BY id DESC LIMIT 1""", (patient_id,))
            r = cur.fetchone()
            cur.execute("RELEASE SAVEPOINT po")
        return _row(r) if r else None
    except Exception:
        try:
            with conn.cursor() as cur:
                cur.execute("ROLLBACK TO SAVEPOINT po")
        except Exception:
            pass
        return None


def inactive_list(conn):
    """รายชื่อที่ระงับ พร้อมผลลัพธ์ · แยก 'ยังไม่ระบุเหตุผล' ให้เติม"""
    ensure_tables(conn)
    with conn.cursor() as cur:
        cur.execute("""SELECT p.id AS pid, p.hn AS phn, p.patient_name, p.hospital_hn, p.vascular_access, p.schedule_days,
                              o.oid, o.outcome, o.event_date, o.cause_category, o.cause_detail, o.icd10, o.place, o.notes, o.recorded_by, o.recorded_at
                       FROM hd_patient_mapping p
                       LEFT JOIN LATERAL (SELECT x.id AS oid, x.outcome, x.event_date, x.cause_category, x.cause_detail, x.icd10, x.place, x.notes, x.recorded_by, x.recorded_at
                                          FROM hd_patient_outcomes x WHERE x.patient_id = p.id AND x.reverted = FALSE ORDER BY x.id DESC LIMIT 1) o ON TRUE
                       WHERE p.is_active = FALSE ORDER BY o.event_date DESC NULLS FIRST, p.patient_name""")
        rows = cur.fetchall()
    out = []
    for r in rows:
        item = {"patient_id": r[0], "hn": r[1], "patient_name": r[2], "hospital_hn": r[3], "vascular_access": r[4], "schedule_days": r[5], "outcome": None}
        if r[6]:
            item["outcome"] = _row(r[6:16])
        out.append(item)
    return out


def yearly_stats(conn, year):
    """สถิติปี: เสียชีวิตตามเดือน/หมวด/สถานที่ · ผลลัพธ์อื่น · patient-years โดยประมาณ · อัตราตาย/100 PY"""
    ensure_tables(conn)
    y0, y1 = date(year, 1, 1), date(year, 12, 31)
    with conn.cursor() as cur:
        cur.execute("""SELECT outcome, COUNT(*) AS n FROM hd_patient_outcomes WHERE reverted = FALSE AND event_date BETWEEN %s AND %s GROUP BY outcome""", (y0, y1))
        by_outcome = {r[0]: r[1] for r in cur.fetchall()}
        cur.execute("""SELECT EXTRACT(MONTH FROM event_date)::int AS m, COUNT(*) AS n FROM hd_patient_outcomes
                       WHERE reverted = FALSE AND outcome = 'death' AND event_date BETWEEN %s AND %s GROUP BY 1 ORDER BY 1""", (y0, y1))
        by_month = {int(r[0]): r[1] for r in cur.fetchall()}
        cur.execute("""SELECT COALESCE(cause_category,'unknown') AS c, COUNT(*) AS n FROM hd_patient_outcomes
                       WHERE reverted = FALSE AND outcome = 'death' AND event_date BETWEEN %s AND %s GROUP BY 1 ORDER BY 2 DESC""", (y0, y1))
        by_cause = [{"key": r[0], "label": CAUSES.get(r[0], r[0]), "n": r[1]} for r in cur.fetchall()]
        cur.execute("""SELECT COALESCE(place,'unknown') AS p, COUNT(*) AS n FROM hd_patient_outcomes
                       WHERE reverted = FALSE AND outcome = 'death' AND event_date BETWEEN %s AND %s GROUP BY 1 ORDER BY 2 DESC""", (y0, y1))
        by_place = [{"key": r[0], "label": PLACES.get(r[0], r[0]), "n": r[1]} for r in cur.fetchall()]
        cur.execute("""SELECT AVG(EXTRACT(YEAR FROM AGE(o.event_date, p.date_of_birth))) AS age_avg,
                              AVG(EXTRACT(EPOCH FROM (o.event_date::timestamp - p.created_at)) / 86400.0 / 365.0) AS vintage_avg
                       FROM hd_patient_outcomes o JOIN hd_patient_mapping p ON p.id = o.patient_id
                       WHERE o.reverted = FALSE AND o.outcome = 'death' AND o.event_date BETWEEN %s AND %s""", (y0, y1))
        ag = cur.fetchone() or (None, None)
        # patient-years ≈ จำนวน (ผู้ป่วย, เดือน) ที่มีรอบฟอกเสร็จ ≥1 ครั้ง / 12
        cur.execute("""SELECT COUNT(*) AS n FROM (SELECT DISTINCT patient_id, date_trunc('month', session_date) FROM hd_sessions
                       WHERE status = 'completed' AND session_date BETWEEN %s AND %s) t""", (y0, y1))
        pm = cur.fetchone()[0] or 0
        cur.execute("""SELECT COUNT(DISTINCT patient_id) AS n FROM hd_sessions WHERE status = 'completed' AND session_date BETWEEN %s AND %s""", (y0, y1))
        treated = cur.fetchone()[0] or 0
        cur.execute("""SELECT o.hn, p.patient_name, o.event_date, o.cause_category, o.cause_detail, o.icd10, o.place, o.outcome
                       FROM hd_patient_outcomes o JOIN hd_patient_mapping p ON p.id = o.patient_id
                       WHERE o.reverted = FALSE AND o.event_date BETWEEN %s AND %s ORDER BY o.event_date""", (y0, y1))
        rows = cur.fetchall()
    py = round(pm / 12.0, 1)
    deaths = by_outcome.get("death", 0)
    return {"year": year, "by_outcome": [{"key": k, "label": OUTCOMES.get(k, k), "n": v} for k, v in sorted(by_outcome.items(), key=lambda t: -t[1])],
            "deaths": deaths, "deaths_by_month": [by_month.get(m, 0) for m in range(1, 13)], "by_cause": by_cause, "by_place": by_place,
            "age_avg": round(float(ag[0]), 1) if ag and ag[0] is not None else None,
            "vintage_avg_years": round(float(ag[1]), 1) if ag and ag[1] is not None else None,
            "patient_years": py, "patients_treated": treated,
            "mortality_per_100py": round(100.0 * deaths / py, 1) if py else None,
            "crude_mortality_pct": round(100.0 * deaths / treated, 1) if treated else None,
            "method": "patient-years ≈ จำนวนเดือนที่ผู้ป่วยแต่ละคนมีรอบฟอก ≥1 ครั้ง ÷ 12 · vintage นับจากวันที่สร้างทะเบียนใน HD (ไม่ใช่วันเริ่มฟอกจริง)",
            "rows": [{"hn": r[0], "name": r[1], "event_date": _iso(r[2]), "cause": CAUSES.get(r[3], r[3]) if r[3] else None, "cause_detail": r[4],
                      "icd10": r[5], "place": PLACES.get(r[6], r[6]) if r[6] else None, "outcome": OUTCOMES.get(r[7], r[7])} for r in rows]}


def csv_export(stats):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["ปี", stats["year"], "ผู้ป่วยที่ฟอกในปี", stats["patients_treated"], "patient-years (ประมาณ)", stats["patient_years"],
                "เสียชีวิต", stats["deaths"], "อัตราตาย/100PY", stats["mortality_per_100py"]])
    w.writerow([])
    w.writerow(["HN", "ชื่อ", "วันที่", "ผลลัพธ์", "หมวดสาเหตุ", "รายละเอียด", "ICD-10", "สถานที่"])
    for r in stats["rows"]:
        w.writerow([r["hn"], r["name"], r["event_date"], r["outcome"], r["cause"] or "", r["cause_detail"] or "", r["icd10"] or "", r["place"] or ""])
    return "﻿" + buf.getvalue()


def month_counts(conn, year, month):
    """สำหรับรายงาน ศ.ร.ต. รายเดือน → {"death": n, "transfer": n, "transplant": n, ...}"""
    try:
        ensure_tables(conn)
        y0 = date(year, month, 1)
        y1 = (date(year + (month // 12), (month % 12) + 1, 1) - timedelta(days=1))
        with conn.cursor() as cur:
            cur.execute("SELECT outcome, COUNT(*) AS n FROM hd_patient_outcomes WHERE reverted = FALSE AND event_date BETWEEN %s AND %s GROUP BY outcome", (y0, y1))
            return {r[0]: r[1] for r in cur.fetchall()}
    except Exception:
        return {}
