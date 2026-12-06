"""🩸 Hb ที่วัดจริง — ตัวอ่านชุดเดียวของทุกหน้าใน HD (แพทย์อนุมัติ "ชุดเต็ม" 6 ธ.ค. 2569)

ปัญหาที่พบจากข้อมูลจริง (6 ธ.ค. 2569):
  หน้ารอบฟอกเติม Hb จากแล็บล่าสุดลง hd_sessions.hb_value ทุกรอบ → หน้าที่อ่าน hb_value นับ "ค่าคัดลอก" เป็นผลตรวจใหม่ของวันฟอก
  (127/138 รายแสดงวันที่ Hb เป็นวันฟอกล่าสุด · แนวโน้มเป็น 0 · ค่าเก่าดูใหม่ตลอด) และมีค่าลงผิด เช่น 24, 93 ทำให้คาดการณ์เพี้ยน

กติกาชุดเดียว:
  1) ผลแล็บ (hd_labs: LINE / กรอกมือ / นำเข้าไฟล์) = ค่าวัดจริงเสมอ ใช้วันเจาะ
  2) Hb ในรอบฟอก นับเฉพาะเมื่อ "ต่างจากค่าวัดจริงล่าสุดก่อนหน้า" (= พยาบาลพิมพ์ค่าใหม่เอง) · เท่ากับค่าก่อนหน้า = ค่าคัดลอก ไม่นับ
  3) ค่านอกช่วง 3–20 g/dL = น่าสงสัย ไม่นำมาคิด แต่รายงานแยกให้แพทย์เห็น (ไม่ลบ ไม่แก้ข้อมูล)

อ่านอย่างเดียว · ไม่เขียนฐานข้อมูล · ผู้เรียกทุกจุดมีทางถอยกลับไปใช้วิธีเดิมถ้าตัวอ่านนี้ล้ม
"""
import logging
from datetime import date, datetime, timedelta

logger = logging.getLogger(__name__)

HB_MIN, HB_MAX = 3.0, 20.0
SAME_EPS = 0.05          # ต่างกันไม่เกินนี้ = ค่าเดียวกัน (ค่าคัดลอก)
BASE_LOOKBACK_DAYS = 400  # ย้อนหา "ค่าวัดจริงก่อนหน้า" เพื่อรู้ว่าค่าในรอบฟอกเป็นค่าคัดลอกหรือไม่


def _f(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _d(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        return None


def plausible(hb):
    v = _f(hb)
    return v is not None and HB_MIN <= v <= HB_MAX


def merge(lab_rows, session_rows, since=None, until=None):
    """ตรรกะล้วน (ไม่แตะ DB) — ทดสอบได้ตรง ๆ
    lab_rows: [(date, hb, hct)] · session_rows: [(date, hb, hct, session_id)]
    → (points, suspects)
       points   = [{"date", "hb", "hct", "src"}] เก่า→ใหม่ · src = "lab" หรือ "session:<id>"
       suspects = [{"date", "hb", "src"}] ค่านอกช่วง 3–20"""
    since, until = _d(since), _d(until)
    ev = []
    for r in lab_rows or []:
        d, hb = _d(r[0]), _f(r[1])
        if d and hb is not None:
            ev.append((d, 0, hb, _f(r[2]) if len(r) > 2 else None, "lab"))
    for r in session_rows or []:
        d, hb = _d(r[0]), _f(r[1])
        if d and hb is not None:
            ev.append((d, 1, hb, _f(r[2]) if len(r) > 2 else None, f"session:{r[3]}" if len(r) > 3 and r[3] is not None else "session"))
    ev.sort(key=lambda e: (e[0], e[1]))
    points, suspects, last, lab_days = [], [], None, set()
    for d, kind, hb, hct, src in ev:
        if not plausible(hb):
            suspects.append({"date": d, "hb": hb, "src": src})
            continue
        if kind == 0:
            if d in lab_days:           # แล็บวันเดียวกันหลายแถว (หลายแหล่ง) → ใช้แถวแรก
                continue
            lab_days.add(d)
        else:
            if d in lab_days:           # มีผลแล็บวันเดียวกันแล้ว → ใช้แล็บ
                continue
            if last is not None and abs(hb - last) <= SAME_EPS:
                continue                # ค่าคัดลอกจากค่าก่อนหน้า
        last = hb
        points.append({"date": d, "hb": hb, "hct": hct, "src": src})
    inr = lambda x: (since is None or x["date"] >= since) and (until is None or x["date"] <= until)      # noqa: E731
    return [p for p in points if inr(p)], [s for s in suspects if inr(s)]


def _run(cur, sql, params, savepoint):
    if not savepoint:
        cur.execute(sql, params)
        return cur.fetchall()
    cur.execute("SAVEPOINT hbsrc")
    try:
        cur.execute(sql, params)
        rows = cur.fetchall()
        cur.execute("RELEASE SAVEPOINT hbsrc")
        return rows
    except Exception:
        cur.execute("ROLLBACK TO SAVEPOINT hbsrc")
        raise


def measured(cur, patient_ids=None, since=None, until=None, savepoint=False, completed_only=False):
    """Hb ที่วัดจริงของผู้ป่วยหลายคนในครั้งเดียว → ({patient_id: points}, {patient_id: suspects})
    patient_ids=None = ทุกคน · since/until = ช่วงวันที่ของผลที่ต้องการ (รวมปลาย)
    savepoint=True เมื่อผู้เรียกอยู่ใน transaction ที่ต้องไม่พังถ้าคำสั่งนี้ล้ม"""
    since, until = _d(since), _d(until)
    base = (since - timedelta(days=BASE_LOOKBACK_DAYS)) if since else None
    conds_l, conds_s, pl, ps = ["hb IS NOT NULL"], ["hb_value IS NOT NULL"], [], []
    if patient_ids is not None:
        ids = list(patient_ids)
        if not ids:
            return {}, {}
        conds_l.append("patient_id = ANY(%s)")
        conds_s.append("patient_id = ANY(%s)")
        pl.append(ids)
        ps.append(ids)
    if base:
        conds_l.append("lab_date >= %s")
        conds_s.append("session_date >= %s")
        pl.append(base)
        ps.append(base)
    if until:
        conds_l.append("lab_date <= %s")
        conds_s.append("session_date <= %s")
        pl.append(until)
        ps.append(until)
    if completed_only:
        conds_s.append("status = 'completed'")
    labs = _run(cur, "SELECT patient_id, lab_date, hb, hct FROM hd_labs WHERE " + " AND ".join(conds_l), tuple(pl), savepoint)
    sess = _run(cur, "SELECT patient_id, session_date, hb_value, hct_value, id FROM hd_sessions WHERE " + " AND ".join(conds_s), tuple(ps), savepoint)
    by_l, by_s = {}, {}
    for pid, d, hb, hct in labs:
        by_l.setdefault(pid, []).append((d, hb, hct))
    for pid, d, hb, hct, sid in sess:
        by_s.setdefault(pid, []).append((d, hb, hct, sid))
    pts, sus = {}, {}
    for pid in set(by_l) | set(by_s):
        p, s = merge(by_l.get(pid), by_s.get(pid), since, until)
        if p:
            pts[pid] = p
        if s:
            sus[pid] = s
    return pts, sus


def measured_for_hn(cur, hn, since=None, until=None, savepoint=False):
    """Hb ที่วัดจริงของผู้ป่วยคนเดียว (ตาม HN) → (points, suspects)"""
    rows = _run(cur, "SELECT id FROM hd_patient_mapping WHERE hn = %s", (hn,), savepoint)
    if not rows:
        return [], []
    pid = rows[0][0]
    pts, sus = measured(cur, [pid], since, until, savepoint)
    return pts.get(pid, []), sus.get(pid, [])


def source_key(point):
    """คีย์ของ "ผลตรวจครั้งนี้" สำหรับกันเสนอซ้ำ: แล็บ → lab:YYYY-MM-DD · รอบฟอก → session:<id>"""
    return f"lab:{point['date'].isoformat()}" if point["src"] == "lab" else point["src"]
