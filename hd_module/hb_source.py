"""🩸 Hb ที่วัดจริง — ตัวอ่านชุดเดียวของทุกหน้าใน HD (แพทย์อนุมัติ "ชุดเต็ม" 6 ธ.ค. 2569)

ปัญหาที่พบจากข้อมูลจริง (6 ธ.ค. 2569):
  หน้ารอบฟอกเติม Hb จากแล็บล่าสุดลง hd_sessions.hb_value ทุกรอบ → หน้าที่อ่าน hb_value นับ "ค่าคัดลอก" เป็นผลตรวจใหม่ของวันฟอก
  (127/138 รายแสดงวันที่ Hb เป็นวันฟอกล่าสุด · แนวโน้มเป็น 0 · ค่าเก่าดูใหม่ตลอด) และมีค่าลงผิด เช่น 24, 93 ทำให้คาดการณ์เพี้ยน

กติกาชุดเดียว:
  1) ผลแล็บ (hd_labs: LINE / กรอกมือ / นำเข้าไฟล์) = ค่าวัดจริงเสมอ ใช้วันเจาะ
  2) Hb ในรอบฟอก นับเฉพาะเมื่อ "ต่างจากค่าวัดจริงล่าสุดก่อนหน้า" (= พยาบาลพิมพ์ค่าใหม่เอง) · เท่ากับค่าก่อนหน้า = ค่าคัดลอก ไม่นับ
  3) ค่านอกช่วง 3–20 g/dL = น่าสงสัย ไม่นำมาคิด แต่รายงานแยกให้แพทย์เห็น (ไม่ลบ ไม่แก้ข้อมูล)

  4) (แพทย์สั่ง 6 ธ.ค. 2569 "ให้ข้อมูลเป็นชุดเดียวกัน") ค่าเริ่มต้น = ใช้เฉพาะผลแล็บ — ตรงกับหน้าที่อ่าน hd_labs อยู่แล้ว
     (หมอเงา · Time Machine · หน้า Lab · สรุปเช้า · LINE ติดตามHb) และตรงกับหลัก "Anemia Center ใช้ Hb ที่วัดจริงเท่านั้น"
     (พบว่าค่าที่พิมพ์ในรอบฟอก 27/37 ราย = Hct ÷ 3 พอดี คือค่าประมาณ) · ค่าที่พิมพ์ในรอบฟอกไม่หาย: รายงานแยกเป็น "typed" ให้แพทย์เห็น
     เปิดให้นับค่าที่พิมพ์ในรอบฟอกได้ด้วยค่าตั้ง hd_settings.hb_count_session_typed = on

อ่านอย่างเดียว · ไม่เขียนฐานข้อมูล · ผู้เรียกทุกจุดมีทางถอยกลับไปใช้วิธีเดิมถ้าตัวอ่านนี้ล้ม
"""
import logging
from datetime import date, datetime, timedelta

logger = logging.getLogger(__name__)

HB_MIN, HB_MAX = 3.0, 20.0
SAME_EPS = 0.05          # ต่างกันไม่เกินนี้ = ค่าเดียวกัน (ค่าคัดลอก)
BASE_LOOKBACK_DAYS = 400  # ย้อนหา "ค่าวัดจริงก่อนหน้า" เพื่อรู้ว่าค่าในรอบฟอกเป็นค่าคัดลอกหรือไม่
SETTING_KEY = "hb_count_session_typed"   # on = นับ Hb ที่พยาบาลพิมพ์ในรอบฟอกด้วย · ค่าเริ่มต้น (ไม่มี/ปิด) = ใช้เฉพาะผลแล็บ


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


def count_session_typed(cur, savepoint=False):
    """อ่านค่าตั้ง hb_count_session_typed — อ่านไม่ได้/ไม่มี = ปิด (ใช้เฉพาะผลแล็บ)"""
    try:
        rows = _run(cur, "SELECT value FROM hd_settings WHERE key = %s", (SETTING_KEY,), savepoint)
        return bool(rows) and str(rows[0][0] or "").strip().lower() in ("on", "1", "true", "yes")
    except Exception as e:
        logger.info("hb_source: setting unreadable — lab only (%s)", str(e)[:60])
        return False


def split_typed(points, include_session):
    """ตรรกะล้วน: แยกค่าที่พิมพ์ในรอบฟอกออกจากชุดที่ใช้คิด
    → (points ที่ใช้คิด, typed = ค่าที่พิมพ์ในรอบฟอกซึ่ง "ใหม่กว่าผลแล็บล่าสุด" และไม่ได้ถูกนับ)"""
    if include_session:
        return list(points), []
    labs = [p for p in points if p["src"] == "lab"]
    last_lab = labs[-1]["date"] if labs else None
    typed = [p for p in points if p["src"] != "lab" and (last_lab is None or p["date"] > last_lab)]
    return labs, typed


def measured_ex(cur, patient_ids=None, since=None, until=None, savepoint=False, include_session=None):
    """Hb ที่วัดจริงของผู้ป่วยหลายคนในครั้งเดียว → {"points": {pid: [...]}, "suspects": {pid: [...]}, "typed": {pid: [...]}, "include_session": bool}
    patient_ids=None = ทุกคน · since/until = ช่วงวันที่ของผลที่ต้องการ (รวมปลาย)
    savepoint=True เมื่อผู้เรียกอยู่ใน transaction ที่ต้องไม่พังถ้าคำสั่งนี้ล้ม
    include_session=None → อ่านจากค่าตั้ง (ค่าเริ่มต้น: ใช้เฉพาะผลแล็บ)"""
    since, until = _d(since), _d(until)
    if include_session is None:
        include_session = count_session_typed(cur, savepoint)
    base = (since - timedelta(days=BASE_LOOKBACK_DAYS)) if since else None
    conds_l, conds_s, pl, ps = ["hb IS NOT NULL"], ["hb_value IS NOT NULL"], [], []
    if patient_ids is not None:
        ids = list(patient_ids)
        if not ids:
            return {"points": {}, "suspects": {}, "typed": {}, "include_session": include_session}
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
    labs = _run(cur, "SELECT patient_id, lab_date, hb, hct FROM hd_labs WHERE " + " AND ".join(conds_l), tuple(pl), savepoint)
    sess = _run(cur, "SELECT patient_id, session_date, hb_value, hct_value, id FROM hd_sessions WHERE " + " AND ".join(conds_s), tuple(ps), savepoint)
    by_l, by_s = {}, {}
    for pid, d, hb, hct in labs:
        by_l.setdefault(pid, []).append((d, hb, hct))
    for pid, d, hb, hct, sid in sess:
        by_s.setdefault(pid, []).append((d, hb, hct, sid))
    pts, sus, typed = {}, {}, {}
    for pid in set(by_l) | set(by_s):
        p_all, s_all = merge(by_l.get(pid), by_s.get(pid))          # ทั้งช่วง — ต้องรู้ผลแล็บล่าสุดก่อนตัดช่วง
        p_use, t = split_typed(p_all, include_session)
        inr = lambda x: (since is None or x["date"] >= since) and (until is None or x["date"] <= until)      # noqa: E731
        p_use, t, s_in = [x for x in p_use if inr(x)], [x for x in t if inr(x)], [x for x in s_all if inr(x)]
        if p_use:
            pts[pid] = p_use
        if s_in:
            sus[pid] = s_in
        if t:
            typed[pid] = t
    return {"points": pts, "suspects": sus, "typed": typed, "include_session": include_session}


def measured(cur, patient_ids=None, since=None, until=None, savepoint=False, include_session=None):
    """แบบย่อของ measured_ex → ({patient_id: points}, {patient_id: suspects})"""
    r = measured_ex(cur, patient_ids, since, until, savepoint, include_session)
    return r["points"], r["suspects"]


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
