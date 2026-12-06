"""🌿 ดูแลหลังฟอก — วงจร LINE ↔ HD สองทาง (แพทย์อนุมัติ 6 ธ.ค. 2569 · สวิตช์ปิดเป็นค่าเริ่มต้นทั้งหมด · ไม่แตะ server.py)

ขั้น 1  คำถามหลังฟอก (⚙️ post_hd_recovery)
        จบรอบแล้ว N ชม. (ค่าเริ่ม 3) → LINE ถึงผู้ป่วย 1 ข้อความ พร้อมลิงก์ตอบ 2 ข้อ:
        "ใช้เวลานานแค่ไหนจึงรู้สึกเป็นปกติ" (ช่วงเวลา ไม่ใช่ตัวเลขแม่น) + อาการ
        ไม่ส่ง 21:00–07:00 · รอบละ 1 ครั้ง ไม่ถามซ้ำ · ไม่ตอบ = ไม่ตีความ · อาการอันตราย → กลุ่มพยาบาล
        ถามเฉพาะรอบที่จบ "หลัง" เปิดสวิตช์ (ไม่ถามย้อนหลัง) · เปิดสวิตช์ = ถามทุกคนที่ผูก LINE

ขั้น 2  งบน้ำส่วนตัว (⚙️ fluid_budget)
        เป้า "น้ำหนักขึ้นระหว่างรอบ" ของแต่ละคน คำนวณจากรอบฟอกของตัวเอง (รอบที่ราบรื่น vs รอบที่ความดันตก)
        ระบบ "เสนอ" → แพทย์ "เห็นชอบ" รายคน → จึงใช้: (ก) ตอบผู้ป่วยที่ส่งน้ำหนักทาง LINE (ข) แนบท้ายสรุปหลังฟอก
        ยังไม่เห็นชอบ = ระบบเดิมทุกอย่าง (เกณฑ์ % ของน้ำหนักแห้ง)

ขั้น 3  เชื่อมกัน — คำตอบหลังฟอก (ฟื้นช้า ≥ 6 ชม. / ยังไม่หาย) นับเป็น "รอบที่ไม่ราบรื่น" ในการคำนวณงบ

หลักที่ยึด
- น้ำหนักจากบ้าน = เตือนล่วงหน้า/ให้กำลังใจเท่านั้น · UF ยังคิดจากน้ำหนักที่ชั่งที่คลินิก (ไม่แตะ)
- ทุกตัวเลขอธิบายได้จากข้อมูลของผู้ป่วยเอง · มีเพดานความปลอดภัย · ข้อมูลไม่พอ = ใช้ค่ามาตรฐานและบอกว่าเป็นค่ามาตรฐาน
- ข้อความถึงผู้ป่วย: ไม่วินิจฉัย ไม่สัญญาผล ("มักจะ" ไม่ใช่ "จะ") · เคารพ PDPA · ไม่มี Anti-HIV / ผลเลือด
- โมดูลนี้ไม่เปลี่ยนใบสั่งฟอก ไม่ตั้ง UF ไม่สั่งอะไร
"""
import json
import logging
import statistics
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

SWITCH_RECOVERY = "post_hd_recovery"
SWITCH_BUDGET = "fluid_budget"
KEY_DELAY_H = "post_hd_recovery_delay_h"
KEY_SINCE = "post_hd_recovery_since"     # เวลา (UTC) ที่สวิตช์ถูกเปิด — ระบบบันทึกเอง ไม่ใช่ค่าที่ผู้ใช้ตั้ง
DEFAULT_DELAY_H = 3.0
LOOKBACK_H = 30               # รอบที่จบเกินนี้แล้วยังไม่ได้ถาม = ไม่ถามแล้ว (กันถามย้อนหลังเป็นกองตอนเปิดสวิตช์ครั้งแรก)
QUIET_FROM, QUIET_TO = 21, 7  # ไม่ส่ง 21:00–06:59 น. เวลาไทย
TOKEN_DAYS = 3
_THAI = timezone(timedelta(hours=7))

SQL = [
    """CREATE TABLE IF NOT EXISTS hd_recovery_reports (
        id SERIAL PRIMARY KEY,
        session_id INTEGER NOT NULL UNIQUE,
        patient_id INTEGER,
        hn VARCHAR(20) NOT NULL,
        session_date DATE,
        ended_at TIMESTAMP,
        asked_at TIMESTAMP,
        send_status VARCHAR(20),
        answered_at TIMESTAMP,
        drt_band VARCHAR(12),
        symptoms TEXT,
        note VARCHAR(200),
        flagged BOOLEAN DEFAULT FALSE,
        handled_by VARCHAR(80),
        handled_at TIMESTAMP,
        created_at TIMESTAMP DEFAULT NOW()
    )""",
    "CREATE INDEX IF NOT EXISTS ix_recovery_hn_date ON hd_recovery_reports(hn, session_date)",
    """CREATE TABLE IF NOT EXISTS hd_fluid_budgets (
        patient_id INTEGER PRIMARY KEY,
        proposed_kg NUMERIC(3,1),
        basis VARCHAR(20),
        detail TEXT,
        n_sessions INTEGER,
        computed_at TIMESTAMP,
        approved_kg NUMERIC(3,1),
        approved_by VARCHAR(80),
        approved_at TIMESTAMP,
        source VARCHAR(10)
    )""",
]

# ───────────────────────── สวิตช์ ─────────────────────────


def _on(v):
    return str(v or "off").strip().lower() in ("on", "true", "1", "yes")


def enabled(get_setting, key):
    """อ่านสวิตช์ — อ่านไม่ได้ = ปิด"""
    try:
        return _on(get_setting(key, "off"))
    except Exception:  # noqa: BLE001
        return False


def delay_hours(get_setting):
    try:
        v = float(get_setting(KEY_DELAY_H, "") or DEFAULT_DELAY_H)
        return v if 1.0 <= v <= 12.0 else DEFAULT_DELAY_H
    except Exception:  # noqa: BLE001
        return DEFAULT_DELAY_H


# ───────────────────────── ขั้น 1: คำถามหลังฟอก ─────────────────────────

BANDS = [("lt30", "น้อยกว่า 30 นาที", 0.25), ("1h", "ประมาณ 1 ชั่วโมง", 1.0), ("2h", "ประมาณ 2 ชั่วโมง", 2.0),
         ("4h", "ประมาณ 4 ชั่วโมง", 4.0), ("6h", "6 ชั่วโมงขึ้นไป", 6.0), ("not_yet", "ยังไม่หาย / ไม่แน่ใจ", None)]
BAND_TH = {k: th for k, th, _ in BANDS}
BAND_HOURS = {k: h for k, _, h in BANDS}
SLOW_BANDS = ("6h", "not_yet")          # ขั้น 3: นับเป็นรอบที่ไม่ราบรื่น
SYMPTOMS = [("tired", "เหนื่อย / เพลีย"), ("dizzy", "เวียนหัว / หน้ามืด"), ("cramp", "ตะคริว"), ("nausea", "คลื่นไส้ / อาเจียน"),
            ("headache", "ปวดหัว"), ("insomnia", "นอนไม่หลับ"), ("chest", "เจ็บหน้าอก / แน่นหน้าอก"),
            ("dyspnea", "หอบ / หายใจลำบาก"), ("bleed", "เลือดออกจากเส้นฟอก")]
SYMPTOM_TH = dict(SYMPTOMS)
RED_SYMPTOMS = ("chest", "dyspnea", "bleed")
NO_SYMPTOM = "ไม่มีอาการ"
EMERGENCY_LINE = ("🚑 ถ้าเจ็บหน้าอก หายใจลำบาก หรือเลือดออกจากเส้นฟอกไม่หยุด โทร 1669 ทันที — "
                  "ข้อความนี้ไม่มีเจ้าหน้าที่เฝ้าตอบ 24 ชั่วโมง")


def is_quiet(now_th):
    """ช่วงงดส่งข้อความ (เวลาไทย)"""
    return now_th.hour >= QUIET_FROM or now_th.hour < QUIET_TO


def token_kind(session_id):
    return f"rec{int(session_id)}"


def parse_answer(data):
    """คำตอบจากฟอร์ม → ({"band", "symptoms", "note", "flagged", "keys"}, None) หรือ (None, ข้อความผิดพลาด)"""
    data = data or {}
    band = str(data.get("band") or "").strip()
    if band not in BAND_TH:
        return None, "กรุณาเลือกเวลาที่ใช้กว่าจะรู้สึกเป็นปกติ"
    keys = [str(k) for k in (data.get("symptoms") or []) if str(k) in SYMPTOM_TH][:len(SYMPTOMS)]
    note = " ".join(str(data.get("note") or "").split())[:200]
    return {"band": band, "keys": keys, "symptoms": ", ".join(SYMPTOM_TH[k] for k in keys) or NO_SYMPTOM,
            "note": note, "flagged": any(k in RED_SYMPTOMS for k in keys)}, None


def question_text(url, when_th="วันนี้"):
    return (f"🌿 หลังฟอกเลือด{when_th}เป็นอย่างไรบ้างคะ/ครับ\n"
            "ช่วยตอบ 2 ข้อสั้น ๆ (ไม่ถึง 1 นาที) เพื่อให้ทีมดูแลปรับการฟอกให้เหมาะกับคุณ:\n"
            f"{url}\n\n{EMERGENCY_LINE}")


def _read_since(cur):
    cur.execute("SELECT value FROM hd_settings WHERE key = %s", (KEY_SINCE,))
    r = cur.fetchone()
    try:
        return datetime.fromisoformat(str(r[0])) if r and r[0] else None
    except ValueError:
        return None


def track_switch(conn, on, now_utc=None):
    """จำเวลาที่สวิตช์คำถามหลังฟอกถูกเปิด (6 ธ.ค. 2569 แพทย์อนุมัติ: ถามเฉพาะรอบที่จบ "หลัง" เปิดสวิตช์ — ไม่ถามย้อนหลัง)
    on  + ยังไม่มีเวลา → บันทึก "ตอนนี้" · on + มีแล้ว → คงเดิม · off → ลบ (เปิดครั้งหน้าเริ่มนับใหม่) → คืนเวลาเริ่ม หรือ None"""
    now_utc = now_utc or datetime.utcnow()
    with conn.cursor() as cur:
        since = _read_since(cur)
        if on and since is None:
            cur.execute("DELETE FROM hd_settings WHERE key = %s", (KEY_SINCE,))
            cur.execute("INSERT INTO hd_settings (key, value, description) VALUES (%s, %s, %s)",
                        (KEY_SINCE, now_utc.replace(microsecond=0).isoformat(), "เวลาเปิดสวิตช์คำถามหลังฟอก (UTC) — ระบบบันทึกเอง"))
            since = now_utc.replace(microsecond=0)
        elif not on and since is not None:
            cur.execute("DELETE FROM hd_settings WHERE key = %s", (KEY_SINCE,))
            since = None
    conn.commit()
    return since


def due_sessions(cur, now_utc, delay_h, since=None):
    """รอบที่จบแล้ว ≥ delay_h ชม. ที่ยังไม่เคยถาม — เฉพาะรอบที่จบหลัง since (เวลาเปิดสวิตช์) และไม่เกิน LOOKBACK_H
    → [(session_id, patient_id, hn, name, session_date, ended_at)]"""
    lower = now_utc - timedelta(hours=LOOKBACK_H)
    if since is not None and since > lower:
        lower = since
    cur.execute("""SELECT s.id, s.patient_id, p.hn, p.patient_name, s.session_date, COALESCE(s.ended_at, s.bed_released_at)
                   FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                   WHERE s.status = 'completed' AND p.is_active = TRUE
                     AND COALESCE(s.ended_at, s.bed_released_at) IS NOT NULL
                     AND COALESCE(s.ended_at, s.bed_released_at) <= %s
                     AND COALESCE(s.ended_at, s.bed_released_at) >= %s
                     AND NOT EXISTS (SELECT 1 FROM hd_recovery_reports r WHERE r.session_id = s.id)
                   ORDER BY COALESCE(s.ended_at, s.bed_released_at)""",
                (now_utc - timedelta(hours=delay_h), lower))
    return cur.fetchall()


def send_due(conn, push_fn, resolve_line_id, get_setting, base_url, make_token, now_utc=None, dry_run=False, consent_fn=None):
    """ส่งคำถามหลังฟอกให้รอบที่ถึงเวลา — คืนสถิติ ไม่ throw
    กันส่งซ้ำด้วยแถว UNIQUE(session_id) ที่สร้าง "ก่อน" ส่ง (ส่งไม่สำเร็จ = บันทึกสถานะ ไม่ลองซ้ำ)"""
    now_utc = now_utc or datetime.utcnow()
    now_th = (now_utc.replace(tzinfo=timezone.utc)).astimezone(_THAI)
    out = {"due": 0, "sent": 0, "no_line": 0, "blocked": 0, "failed": 0, "quiet": False, "dry_run": bool(dry_run)}
    # ถามเฉพาะรอบที่จบหลังเปิดสวิตช์: ส่งจริง = บันทึกเวลาเริ่มถ้ายังไม่มี · ดูตัวอย่าง = อ่านอย่างเดียว (ยังไม่เคยเปิด = นับจากตอนนี้ → 0 รอบ)
    if dry_run:
        with conn.cursor() as cur:
            since = _read_since(cur) or now_utc
        conn.rollback()
    else:
        since = track_switch(conn, True, now_utc)
    out["since"] = since.isoformat() + "Z" if since else None
    if is_quiet(now_th):
        out["quiet"] = True
        if not dry_run:
            return out
    with conn.cursor() as cur:
        rows = due_sessions(cur, now_utc, delay_hours(get_setting), since)
    conn.rollback()
    out["due"] = len(rows)
    for sid, pid, hn, _name, sdate, ended in rows:
        hn_s = str(hn or "")
        status = None
        try:
            if consent_fn and consent_fn(hn_s) is False:
                status = "blocked"
        except Exception:  # noqa: BLE001
            status = None
        lid = None
        if status is None:
            try:
                lid = resolve_line_id(hn_s)
            except Exception:  # noqa: BLE001
                lid = None
            if not lid:
                status = "no_line"
        if dry_run:
            out["sent" if status is None else status] += 1
            continue
        with conn.cursor() as cur:        # จองก่อนส่ง — worker อื่น/รอบถัดไปจะไม่ส่งซ้ำ
            cur.execute("""INSERT INTO hd_recovery_reports (session_id, patient_id, hn, session_date, ended_at, send_status)
                           VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (session_id) DO NOTHING RETURNING id""",
                        (sid, pid, hn_s, sdate, ended, status or "sending"))
            claimed = cur.fetchone()
        conn.commit()
        if not claimed:
            continue
        if status is not None:
            out[status] += 1
            continue
        day_str = sdate.strftime("%Y%m%d")
        url = f"{base_url}/hd/recovery/{sid}/{make_token(token_kind(sid), hn_s, day_str)}"
        when = "วันนี้" if sdate == now_th.date() else "เมื่อวาน"
        ok = False
        try:
            ok = push_fn(lid, question_text(url, when)) is not False
        except Exception as e:  # noqa: BLE001
            logger.warning("recovery push failed: %s", type(e).__name__)
        with conn.cursor() as cur:
            cur.execute("UPDATE hd_recovery_reports SET send_status = %s, asked_at = CASE WHEN %s THEN NOW() ELSE asked_at END WHERE id = %s",
                        ("sent" if ok else "failed", ok, claimed[0]))
        conn.commit()
        out["sent" if ok else "failed"] += 1
    return out


def save_answer(cur, session_id, hn, ans):
    """บันทึกคำตอบ (ตอบซ้ำ = แก้คำตอบเดิม) → id หรือ None ถ้าไม่มีแถวของรอบนี้"""
    cur.execute("""UPDATE hd_recovery_reports
                   SET answered_at = NOW(), drt_band = %s, symptoms = %s, note = %s, flagged = %s,
                       handled_by = CASE WHEN %s THEN NULL ELSE handled_by END,
                       handled_at = CASE WHEN %s THEN NULL ELSE handled_at END
                   WHERE session_id = %s AND UPPER(hn) = %s RETURNING id""",
                (ans["band"], ans["symptoms"], ans["note"] or None, ans["flagged"], ans["flagged"], ans["flagged"],
                 int(session_id), str(hn).upper()))
    r = cur.fetchone()
    return r[0] if r else None


def flag_text(name, hn, ans):
    return (f"🚨 หลังฟอก: {name or hn} (HN {hn}) แจ้งอาการ: {ans['symptoms']}"
            f" · ฟื้นตัว: {BAND_TH.get(ans['band'], ans['band'])}"
            + (f"\nข้อความ: {ans['note']}" if ans.get("note") else "")
            + "\nโปรดโทรติดตามอาการ — ผู้ป่วยได้รับคำแนะนำให้โทร 1669 แล้ว")


def _iso(ts):
    return (ts.isoformat() + "Z") if ts else None


def recent_reports(cur, days=14, limit=400):
    """รายการคำถาม/คำตอบย้อนหลัง → {"rows": [...], "summary": {...}}"""
    cur.execute("""SELECT r.id, r.session_id, r.hn, p.patient_name, r.session_date, r.send_status, r.asked_at, r.answered_at,
                          r.drt_band, r.symptoms, r.note, r.flagged, r.handled_by, r.handled_at
                   FROM hd_recovery_reports r LEFT JOIN hd_patient_mapping p ON p.id = r.patient_id
                   WHERE r.session_date >= %s ORDER BY r.session_date DESC, r.id DESC LIMIT %s""",
                (datetime.now(_THAI).date() - timedelta(days=int(days)), int(limit)))
    rows = []
    for (rid, sid, hn, name, sdate, st, asked, ans, band, sym, note, flagged, hby, hat) in cur.fetchall():
        rows.append({"id": rid, "session_id": sid, "hn": hn, "name": name or "", "date": sdate.isoformat() if sdate else None,
                     "send_status": st, "asked_at": _iso(asked), "answered_at": _iso(ans), "band": band,
                     "band_th": BAND_TH.get(band or "", ""), "symptoms": sym or "", "note": note or "",
                     "flagged": bool(flagged), "handled_by": hby or "", "handled_at": _iso(hat)})
    sent = [r for r in rows if r["send_status"] == "sent"]
    answered = [r for r in rows if r["answered_at"]]
    hours = [BAND_HOURS[r["band"]] for r in answered if BAND_HOURS.get(r["band"]) is not None]
    summary = {"asked": len(sent), "answered": len(answered),
               "answer_rate_pct": round(len(answered) / len(sent) * 100) if sent else None,
               "median_hours": statistics.median(hours) if hours else None,
               "slow": sum(1 for r in answered if r["band"] in SLOW_BANDS),
               "with_symptoms": sum(1 for r in answered if r["symptoms"] and r["symptoms"] != NO_SYMPTOM),
               "flagged_open": sum(1 for r in rows if r["flagged"] and not r["handled_at"]),
               "no_line": sum(1 for r in rows if r["send_status"] == "no_line"),
               "failed": sum(1 for r in rows if r["send_status"] == "failed")}
    return {"rows": rows, "summary": summary, "days": int(days)}


# ───────────────────────── ขั้น 2–3: งบน้ำส่วนตัว ─────────────────────────

MIN_SESSIONS = 6        # รอบที่มีข้อมูลครบ ต่ำกว่านี้ = ใช้ค่ามาตรฐาน
MIN_GOOD = 3
STD_PCT = 4.0           # ค่ามาตรฐาน: 4% ของน้ำหนักแห้ง
CEIL_PCT = 4.5          # เพดาน: ไม่เกิน 4.5% ของน้ำหนักแห้ง
CEIL_UFR = 13.0         # และไม่เกินที่ดึงได้ที่ 13 mL/kg/h ตามชั่วโมงฟอก
FLOOR_KG, FLOOR_PCT = 1.0, 1.5
MANUAL_MIN, MANUAL_MAX = 0.5, 6.0
IDH_SBP, IDH_DROP = 90, 30     # นิยามเดียวกับ idh_fingerprint


def _pctile(sorted_vals, q):
    """nearest-rank percentile ของลิสต์ที่เรียงแล้ว"""
    if not sorted_vals:
        return None
    k = max(0, min(len(sorted_vals) - 1, int(round(q * (len(sorted_vals) - 1)))))
    return sorted_vals[k]


def compute_budget(sessions, dry_weight, hours=4.0):
    """sessions: [{"idwg": กก., "bad": bool}] (ใหม่→เก่า หรือสลับก็ได้) → dict หรือ None ถ้าไม่มีน้ำหนักแห้ง
        kg · basis ('personal' | 'standard') · reason · n · n_bad · tolerated · trouble · ceiling · standard
    หลักคิด (อธิบายได้ทุกตัวเลข):
        tolerated = ระดับน้ำหนักขึ้นที่ "รอบราบรื่น" ส่วนใหญ่ (percentile 75) เคยอยู่
        trouble   = ค่ากลางของน้ำหนักขึ้นใน "รอบที่ไม่ราบรื่น" (ต้องมี ≥ 2 รอบ)
        งบ = tolerated แต่ต้องต่ำกว่า trouble 0.2 กก. · ไม่เกินเพดานความปลอดภัย · ไม่ต่ำกว่าพื้น"""
    try:
        dw = float(dry_weight)
    except (TypeError, ValueError):
        return None
    if not (20 <= dw <= 250):
        return None
    try:
        h = float(hours) if hours else 4.0
    except (TypeError, ValueError):
        h = 4.0
    h = h if 2.0 <= h <= 6.0 else 4.0
    ceiling = round(min(dw * CEIL_PCT / 100.0, CEIL_UFR * dw * h / 1000.0), 1)
    standard = round(min(dw * STD_PCT / 100.0, ceiling), 1)
    floor = round(min(max(FLOOR_KG, dw * FLOOR_PCT / 100.0), ceiling), 1)
    vals = []
    for s in sessions or []:
        try:
            g = float(s.get("idwg"))
        except (TypeError, ValueError):
            continue
        if 0 < g <= 8:
            vals.append((round(g, 1), bool(s.get("bad"))))
    good = sorted(g for g, bad in vals if not bad)
    bads = sorted(g for g, bad in vals if bad)
    out = {"n": len(vals), "n_bad": len(bads), "ceiling": ceiling, "standard": standard, "floor": floor,
           "tolerated": None, "trouble": None, "dw": dw, "hours": h}
    if len(vals) < MIN_SESSIONS or len(good) < MIN_GOOD:
        out.update(kg=standard, basis="standard",
                   reason=f"ข้อมูลยังไม่พอ (มี {len(vals)} รอบ ต้อง ≥ {MIN_SESSIONS} และรอบราบรื่น ≥ {MIN_GOOD}) — ใช้ค่ามาตรฐาน {STD_PCT:g}% ของน้ำหนักแห้ง")
        return out
    tolerated = _pctile(good, 0.75)
    personal = tolerated
    out["tolerated"] = tolerated
    why = f"รอบราบรื่น {len(good)} รอบ ส่วนใหญ่น้ำหนักขึ้นไม่เกิน {tolerated:g} กก."
    if len(bads) >= 2:
        trouble = round(statistics.median(bads), 1)
        out["trouble"] = trouble
        why += f" · รอบที่ไม่ราบรื่น {len(bads)} รอบ น้ำหนักขึ้นค่ากลาง {trouble:g} กก."
        if personal >= trouble:
            personal = round(trouble - 0.2, 1)
            why += " → ตั้งงบให้ต่ำกว่าจุดนั้น"
    if personal > ceiling:
        personal = ceiling
        why += f" · จำกัดที่เพดานความปลอดภัย {ceiling:g} กก."
    if personal < floor:
        personal = floor
        why += f" · ไม่ต่ำกว่า {floor:g} กก."
    out.update(kg=round(personal, 1), basis="personal", reason=why)
    return out


def session_history(cur, patient_id, limit=24):
    """รอบที่จบแล้วของผู้ป่วย → [{"session_id", "date", "idwg", "bad", "why"}] (ใหม่→เก่า)
    idwg = น้ำหนักก่อนฟอก − น้ำหนักหลังฟอกรอบก่อน (นิยามเดียวกับที่ตอบผู้ป่วยทาง LINE)
    bad  = ความดันตกระหว่างฟอก (SBP < 90 หรือ ตก ≥ 30) หรือ ผู้ป่วยตอบหลังฟอกว่าฟื้นช้า/ยังไม่หาย (ขั้น 3)"""
    cur.execute("""SELECT id, session_date, pre_weight, prev_post FROM (
                       SELECT s.id, s.session_date, s.pre_weight,
                              LAG(s.post_weight) OVER (ORDER BY s.session_date, s.id) AS prev_post
                       FROM hd_sessions s WHERE s.patient_id = %s AND s.status = 'completed') t
                   ORDER BY session_date DESC, id DESC LIMIT %s""", (patient_id, int(limit)))
    rows = cur.fetchall()
    ids = [r[0] for r in rows]
    if not ids:
        return []
    sbp = {}
    cur.execute("""SELECT session_id, sbp, recorded_at FROM hd_flowsheet WHERE session_id = ANY(%s) AND sbp IS NOT NULL
                   UNION ALL
                   SELECT session_id, sbp, recorded_at FROM hd_vital_signs WHERE session_id = ANY(%s) AND sbp IS NOT NULL
                   ORDER BY 1, 3""", (ids, ids))
    for sid, v, _at in cur.fetchall():
        sbp.setdefault(sid, []).append(int(v))
    slow = {}
    cur.execute("SAVEPOINT ah_rec")
    try:
        cur.execute("""SELECT session_id, drt_band FROM hd_recovery_reports
                       WHERE session_id = ANY(%s) AND answered_at IS NOT NULL""", (ids,))
        slow = {sid: band for sid, band in cur.fetchall()}
        cur.execute("RELEASE SAVEPOINT ah_rec")
    except Exception:  # noqa: BLE001
        cur.execute("ROLLBACK TO SAVEPOINT ah_rec")
    out = []
    for sid, sdate, pre, prev_post in rows:
        idwg = None
        try:
            if pre is not None and prev_post is not None:
                idwg = round(float(pre) - float(prev_post), 1)
        except (TypeError, ValueError):
            idwg = None
        why = []
        vs = sbp.get(sid) or []
        if len(vs) >= 2 and (min(vs) < IDH_SBP or (vs[0] - min(vs)) >= IDH_DROP):
            why.append("ความดันตก")
        if slow.get(sid) in SLOW_BANDS:
            why.append("ฟื้นช้า")
        out.append({"session_id": sid, "date": sdate.isoformat() if sdate else None, "idwg": idwg,
                    "bad": bool(why), "why": " + ".join(why)})
    return out


def refresh(conn, only_patient_id=None):
    """คำนวณ "ค่าที่เสนอ" ของผู้ป่วยที่ยังใช้งานและมีน้ำหนักแห้ง — ไม่แตะค่าที่แพทย์เห็นชอบแล้ว → {"computed", "personal", "standard"}"""
    with conn.cursor() as cur:
        cur.execute("""SELECT p.id, p.dry_weight,
                              COALESCE((SELECT r.duration_hours FROM hd_prescriptions r WHERE r.patient_id = p.id
                                        AND r.is_active = TRUE ORDER BY r.id DESC LIMIT 1), 4.0)
                       FROM hd_patient_mapping p
                       WHERE p.is_active = TRUE AND p.dry_weight IS NOT NULL AND (%s IS NULL OR p.id = %s)""",
                    (only_patient_id, only_patient_id))
        pats = cur.fetchall()
    conn.rollback()
    out = {"computed": 0, "personal": 0, "standard": 0}
    for pid, dw, hours in pats:
        try:
            with conn.cursor() as cur:
                hist = session_history(cur, pid)
                b = compute_budget(hist, dw, hours)
                if not b:
                    conn.rollback()
                    continue
                detail = json.dumps({k: b.get(k) for k in ("reason", "n", "n_bad", "tolerated", "trouble", "ceiling", "standard", "floor", "dw", "hours")},
                                    ensure_ascii=False)
                cur.execute("""INSERT INTO hd_fluid_budgets (patient_id, proposed_kg, basis, detail, n_sessions, computed_at)
                               VALUES (%s, %s, %s, %s, %s, NOW())
                               ON CONFLICT (patient_id) DO UPDATE SET proposed_kg = EXCLUDED.proposed_kg, basis = EXCLUDED.basis,
                                   detail = EXCLUDED.detail, n_sessions = EXCLUDED.n_sessions, computed_at = NOW()""",
                            (pid, b["kg"], b["basis"], detail, b["n"]))
            conn.commit()
            out["computed"] += 1
            out[b["basis"]] += 1
        except Exception as e:  # noqa: BLE001
            conn.rollback()
            logger.warning("fluid budget refresh failed: %s", type(e).__name__)
    return out


def budgets_list(cur, today=None):
    """ตารางงบน้ำทุกคน + น้ำหนักบ้านล่าสุด (48 ชม.) เทียบงบ"""
    cur.execute("""SELECT p.id, p.hn, p.patient_name, p.dry_weight, p.schedule_days,
                          b.proposed_kg, b.basis, b.detail, b.n_sessions, b.computed_at, b.approved_kg, b.approved_by, b.approved_at, b.source
                   FROM hd_patient_mapping p LEFT JOIN hd_fluid_budgets b ON b.patient_id = p.id
                   WHERE p.is_active = TRUE ORDER BY p.patient_name""")
    rows = cur.fetchall()
    usage = {}
    cur.execute("SAVEPOINT ah_hw")
    try:
        cur.execute("""SELECT DISTINCT ON (hn) hn, weight, idwg_kg, recorded_at FROM hd_home_weights
                       WHERE recorded_at >= NOW() - INTERVAL '48 hours' ORDER BY hn, recorded_at DESC""")
        usage = {str(hn).upper(): (float(w), float(g) if g is not None else None, at) for hn, w, g, at in cur.fetchall()}
        cur.execute("RELEASE SAVEPOINT ah_hw")
    except Exception:  # noqa: BLE001
        cur.execute("ROLLBACK TO SAVEPOINT ah_hw")
    out = []
    for (pid, hn, name, dw, sched, prop, basis, detail, n, cat, akg, aby, aat, src) in rows:
        try:
            d = json.loads(detail) if detail else {}
        except ValueError:
            d = {}
        hw = usage.get(str(hn or "").upper())
        used = hw[1] if hw else None
        limit = float(akg) if akg is not None else None
        level = None
        if used is not None and limit:
            level = "over" if used > limit else ("near" if (limit - used) <= 0.5 else "ok")
        out.append({"patient_id": pid, "hn": hn, "name": name or "", "dry_weight": float(dw) if dw is not None else None,
                    "schedule_days": sched or "", "proposed_kg": float(prop) if prop is not None else None, "basis": basis,
                    "reason": d.get("reason", ""), "n_sessions": n, "n_bad": d.get("n_bad"), "ceiling": d.get("ceiling"),
                    "standard": d.get("standard"), "computed_at": _iso(cat),
                    "approved_kg": limit, "approved_by": aby or "", "approved_at": _iso(aat), "source": src or "",
                    "home_weight": hw[0] if hw else None, "home_gain_kg": used, "home_at": _iso(hw[2]) if hw else None,
                    "home_level": level})
    counts = {"total": len(out), "approved": sum(1 for r in out if r["approved_kg"] is not None),
              "personal": sum(1 for r in out if r["basis"] == "personal"),
              "standard": sum(1 for r in out if r["basis"] == "standard"),
              "no_dw": sum(1 for r in out if r["dry_weight"] is None),
              "pending": sum(1 for r in out if r["proposed_kg"] is not None and r["approved_kg"] is None)}
    return {"rows": out, "counts": counts}


def approve(cur, patient_id, who, kg=None):
    """แพทย์เห็นชอบ: kg ไม่ส่ง = ใช้ค่าที่ระบบเสนอ · ส่ง = กำหนดเอง (0.5–6.0) → (kg, None) หรือ (None, ข้อผิดพลาด)"""
    if kg in (None, ""):
        cur.execute("SELECT proposed_kg, basis FROM hd_fluid_budgets WHERE patient_id = %s", (patient_id,))
        r = cur.fetchone()
        if not r or r[0] is None:
            return None, "ยังไม่มีค่าที่ระบบเสนอ — กด \"คำนวณใหม่\" ก่อน หรือกำหนดตัวเลขเอง"
        val = float(r[0])
        src = "personal" if r[1] == "personal" else "standard"      # ที่มาของตัวเลข — ใช้เลือกถ้อยคำถึงผู้ป่วยให้ตรงความจริง
    else:
        try:
            val = round(float(kg), 1)
        except (TypeError, ValueError):
            return None, "งบน้ำต้องเป็นตัวเลข"
        if not (MANUAL_MIN <= val <= MANUAL_MAX):
            return None, f"งบน้ำต้องอยู่ระหว่าง {MANUAL_MIN:g}–{MANUAL_MAX:g} กก."
        src = "manual"
    cur.execute("""INSERT INTO hd_fluid_budgets (patient_id, approved_kg, approved_by, approved_at, source)
                   VALUES (%s, %s, %s, NOW(), %s)
                   ON CONFLICT (patient_id) DO UPDATE SET approved_kg = EXCLUDED.approved_kg, approved_by = EXCLUDED.approved_by,
                       approved_at = NOW(), source = EXCLUDED.source""", (patient_id, val, str(who or "")[:80], src))
    return val, None


def revoke(cur, patient_id):
    cur.execute("UPDATE hd_fluid_budgets SET approved_kg = NULL, approved_by = NULL, approved_at = NULL, source = NULL WHERE patient_id = %s",
                (patient_id,))
    return cur.rowcount


def approved_for(cur, patient_id):
    """งบที่แพทย์เห็นชอบ → (กก., ที่มา 'personal'|'standard'|'manual') หรือ None
    อยู่ใน SAVEPOINT: ตารางยังไม่มี/ล้ม = None ไม่กระทบธุรกรรมของผู้เรียก"""
    cur.execute("SAVEPOINT ah_appr")
    try:
        cur.execute("SELECT approved_kg, source FROM hd_fluid_budgets WHERE patient_id = %s", (patient_id,))
        r = cur.fetchone()
        cur.execute("RELEASE SAVEPOINT ah_appr")
        return (float(r[0]), r[1] or "manual") if r and r[0] is not None else None
    except Exception:  # noqa: BLE001
        try:
            cur.execute("ROLLBACK TO SAVEPOINT ah_appr")
        except Exception:  # noqa: BLE001
            pass
        return None


def _switch_from_db(cur, key):
    """อ่านสวิตช์ตรงจาก hd_settings (ใช้ในเส้นทางที่ไม่มี Flask context เช่น ตัวตอบน้ำหนักทาง LINE) — ล้ม = ปิด"""
    cur.execute("SAVEPOINT ah_sw")
    try:
        cur.execute("SELECT value FROM hd_settings WHERE key = %s", (key,))
        r = cur.fetchone()
        cur.execute("RELEASE SAVEPOINT ah_sw")
        return _on(r[0] if r else "off")
    except Exception:  # noqa: BLE001
        try:
            cur.execute("ROLLBACK TO SAVEPOINT ah_sw")
        except Exception:  # noqa: BLE001
            pass
        return False


def coach_budget(cur, patient_id):
    """สำหรับตัวตอบน้ำหนักทาง LINE: (กก., ที่มา) เมื่อสวิตช์เปิด + แพทย์เห็นชอบแล้ว · นอกนั้น None = ระบบเดิม"""
    if not patient_id or not _switch_from_db(cur, SWITCH_BUDGET):
        return None
    return approved_for(cur, patient_id)


def source_phrase(source):
    """ถ้อยคำบอกที่มาของงบ — ตรงตามจริง: 'personal' เท่านั้นที่อ้างประวัติการฟอกของผู้ป่วยได้"""
    if source == "personal":
        return "คำนวณจากประวัติการฟอกของคุณเอง และแพทย์เห็นชอบแล้ว"
    return "แพทย์กำหนดให้เหมาะกับคุณ"


def coach_tag(source):
    return "\n🎯 เกณฑ์นี้คือ \"งบน้ำส่วนตัว\" ของคุณ — " + source_phrase(source)


def summary_note(budget_kg, idwg_kg=None, next_day_text="", source="manual"):
    """ข้อความแนบท้ายสรุปหลังฟอกถึงผู้ป่วย (ไม่วินิจฉัย ไม่สัญญาผล)"""
    lines = [f"🎯 งบน้ำส่วนตัวของคุณ: น้ำหนักขึ้นไม่เกิน {budget_kg:.1f} กก. ก่อนฟอกครั้งถัดไป" + (f" ({next_day_text})" if next_day_text else "")]
    try:
        g = float(idwg_kg) if idwg_kg is not None else None
    except (TypeError, ValueError):
        g = None
    if g is not None and 0 < g <= 8:
        if g <= budget_kg:
            lines.append(f"รอบนี้น้ำหนักขึ้นมา {g:.1f} กก. ✅ อยู่ในงบ เยี่ยมมาก")
        else:
            lines.append(f"รอบนี้น้ำหนักขึ้นมา {g:.1f} กก. — เกินงบ {g - budget_kg:.1f} กก. รอบหน้าลองคุมน้ำและอาหารเค็มให้มากขึ้นนะคะ/ครับ")
    if source == "personal":
        lines.append("ที่ผ่านมาเมื่อน้ำหนักขึ้นไม่เกินนี้ คุณมักฟอกได้ราบรื่นกว่า (" + source_phrase(source) + ")")
    else:
        lines.append("(" + source_phrase(source) + ")")
    lines.append("ชั่งน้ำหนักที่บ้านแล้วพิมพ์ \"น้ำหนัก 62.4\" ส่งมาได้ ระบบจะบอกว่าเหลืองบเท่าไร")
    return "\n".join(lines)
