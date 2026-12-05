"""🎬 Auto-M&M — ห้องประชุมทบทวนเหตุการณ์ที่เขียนรายงานเอง (ขั้น 1, 29 พ.ย. 2569 — ฟีเจอร์ประกวด)

ทุกเหตุการณ์ไม่พึงประสงค์ที่ระบบจับได้จากข้อมูลที่มีอยู่แล้ว → "เคส M&M" 1 เคส พร้อมรายงานที่ประกอบเอง:
  • ไทม์ไลน์นาทีต่อนาที (Kidney Black Box)  • IDH Replay: ย้อนรันคะแนน Kidney Twin บนข้อมูลจริง → ระบบ "ควร" เตือนได้ก่อนกี่นาที
  • ซองปลอดภัย IDH Fingerprint ถูกละเมิดตอนไหน      • "ถ้า…" 3 แบบ (UF ตาม envelope / ข้อเสนอที่ไม่ได้ทำ / แบบแผนตัวเองจากเงาสอง)
  • สัญญาณก่อนเกิดเหตุ (หมอเงา 30 วัน)                 • ช่องให้แพทย์เขียน root cause / บทเรียน · กระดานเดือน

ชนิดเหตุการณ์ (ขั้น 1): idh · critical_alert · early_stop · access · hb_drop · k_high · missed
กติกา: วิเคราะห์ย้อนหลังเท่านั้น ไม่สั่งอะไร · ไม่ระบุชื่อพยาบาล (ใช้ "ทีมเวร") · สวิตช์ ⚙️ auto_mm ปิดเป็นค่าเริ่มต้น ·
       LINE ถึงแพทย์ 1:1 เท่านั้น (⚙️ auto_mm_line) · ไม่มี HIV · ทุก query ล้มได้โดยไม่ทำให้เคสอื่นล้ม
"""
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone

logger = logging.getLogger(__name__)

SETTING_KEY = "auto_mm"
LINE_KEY = "auto_mm_line"
IDH_SBP, IDH_DROP = 90, 30
TWIN_HIGH_DEFAULT = 60

KIND_TH = {"idh": "ความดันตกระหว่างฟอก (IDH)", "critical_alert": "แจ้งเตือนวิกฤตระหว่างรอบ", "early_stop": "หยุดฟอกก่อนกำหนด",
           "access": "ปัญหาเส้นฟอก/เข็ม", "hb_drop": "Hb ตก ≥ 2 g/dL", "k_high": "โพแทสเซียมสูงวิกฤต", "missed": "ขาดฟอกต่อเนื่อง",
           "bp_fall": "ความดันลดมาก (ไม่ถึงเกณฑ์ IDH)"}
KIND_ICON = {"idh": "🩸", "critical_alert": "🚨", "early_stop": "⏹", "access": "🩹", "hb_drop": "📉", "k_high": "⚡", "missed": "🚫", "bp_fall": "📉"}
# 30 พ.ย. 2569 (ปรับปรุง): SBP ตก ≥30 แต่ต่ำสุดยัง ≥ เกณฑ์นี้ และไม่มีอาการ/การแทรกแซง → "ความดันลดมาก" ระดับต่ำ ไม่นับ IDH (ลดเคสหลอก)
IDH_NADIR_MIN_DEFAULT = 100
INTERVENTION_WORDS = ("nss", "saline", "bolus", "โหลด", "น้ำเกลือ", "ยกขา", "trendelenburg", "นอนราบ", "หยุด uf", "หยุดดึง", "ลด uf", "ลดดึง", "uf 0",
                      "หยุดน้ำ", "ลดน้ำ", "หน้ามืด", "วิงเวียน", "เป็นลม", "ตะคริว", "คลื่นไส้", "อาเจียน", "เหงื่อ", "หมดสติ", "ออกซิเจน", "o2 ")


def dedup_vitals(rows, within_min=2):
    """รวมค่าที่บันทึกซ้ำภายใน ≤ within_min นาที (คีย์มือ + Magic Camera) ให้เหลือค่าแรก — rows เรียงเวลา, ตัวแรกของ tuple = ts"""
    out = []
    for r in rows:
        ts = r[0]
        if out and ts and out[-1][0] and abs((ts.replace(tzinfo=None) - out[-1][0].replace(tzinfo=None)).total_seconds()) <= within_min * 60:
            continue
        out.append(r)
    return out


def coverage(vital_ts, started, ended, window_min=30):
    """สัดส่วนช่วงเวลา (ทุก window_min นาที) ที่มี vital อย่างน้อย 1 ค่า + ช่องว่างยาวสุด → {"pct", "max_gap_min", "windows", "covered"}"""
    if not started:
        return None
    end = ended or (max((t for t in vital_ts if t), default=None))
    if not end:
        return None
    total = max(1.0, (end.replace(tzinfo=None) - started.replace(tzinfo=None)).total_seconds() / 60.0)
    n_win = max(1, int(total // window_min) + (1 if total % window_min else 0))
    hit = set()
    pts = sorted(t.replace(tzinfo=None) for t in vital_ts if t)
    for t in pts:
        m = (t - started.replace(tzinfo=None)).total_seconds() / 60.0
        if 0 <= m <= total:
            hit.add(int(m // window_min))
    gaps = []
    prev = started.replace(tzinfo=None)
    for t in pts + [end.replace(tzinfo=None)]:
        gaps.append((t - prev).total_seconds() / 60.0)
        prev = t
    return {"pct": round(100.0 * len(hit) / n_win), "max_gap_min": int(max(gaps) if gaps else total), "windows": n_win, "covered": len(hit)}


def _setting_int(cur, key, default):
    try:
        cur.execute("SAVEPOINT mm_set")
        cur.execute("SELECT value FROM hd_settings WHERE key = %s", (key,))
        r = cur.fetchone()
        cur.execute("RELEASE SAVEPOINT mm_set")
        return int(float(r[0])) if r and r[0] not in (None, "") else default
    except Exception:
        try:
            cur.execute("ROLLBACK TO SAVEPOINT mm_set")
        except Exception:
            pass
        return default

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS hd_mm_cases (
    id SERIAL PRIMARY KEY,
    ref VARCHAR(60) UNIQUE NOT NULL,
    kind VARCHAR(30) NOT NULL,
    severity VARCHAR(10) DEFAULT 'medium',
    patient_id INTEGER,
    hn VARCHAR(20),
    session_id INTEGER,
    event_at TIMESTAMP,
    title VARCHAR(200),
    summary JSONB,
    status VARCHAR(20) DEFAULT 'new',
    root_cause TEXT,
    lesson TEXT,
    reviewed_by VARCHAR(100),
    reviewed_at TIMESTAMP,
    line_sent BOOLEAN DEFAULT FALSE,
    detected_at TIMESTAMP DEFAULT NOW(),
    built_at TIMESTAMP
)"""
INDEX_SQL = ("CREATE INDEX IF NOT EXISTS ix_mm_event ON hd_mm_cases(event_at)",
             "CREATE INDEX IF NOT EXISTS ix_mm_status ON hd_mm_cases(status)")


def _f(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _thai_now():
    return datetime.now(timezone.utc) + timedelta(hours=7)


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else (str(v) if v is not None else None)


def event_time_th(case):
    """เวลาเหตุการณ์สำหรับแสดง (เวลาไทย) — 5 ธ.ค. 2569
    เหตุการณ์ในรอบฟอก: event_at เป็นเวลาสากล (UTC) → +7 ชม. · เหตุการณ์จากแล็บ/ขาดนัด (ไม่มีรอบฟอก): เก็บเป็นวันที่ → แสดงเฉพาะวัน"""
    raw = str((case or {}).get("event_at") or "")
    if not raw:
        return "-"
    if not (case or {}).get("session_id"):
        return raw[:10]
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return (dt + timedelta(hours=7)).strftime("%Y-%m-%d %H:%M") + " น."
    except ValueError:
        return raw[:16].replace("T", " ")


def is_enabled(get_setting=None):
    try:
        if get_setting is None:
            from .blueprint import _setting_cached as get_setting
        return str(get_setting(SETTING_KEY, "off") or "off").strip().lower() in ("on", "true", "1", "yes")
    except Exception:
        return False


def _q(cur, sql, params=()):
    try:
        cur.execute("SAVEPOINT mm")
        cur.execute(sql, params)
        rows = cur.fetchall()
        cur.execute("RELEASE SAVEPOINT mm")
        return rows
    except Exception as e:  # noqa: BLE001
        logger.info("auto_mm query skipped: %s", str(e)[:120])
        try:
            cur.execute("ROLLBACK TO SAVEPOINT mm")
        except Exception:
            pass
        return []


def ensure_tables(conn):
    with conn.cursor() as cur:
        cur.execute(CREATE_SQL)
        for s in INDEX_SQL:
            cur.execute(s)
    conn.commit()


# ───────────────────────── 1) ตรวจจับเหตุการณ์ ─────────────────────────

def sbp_event(series, pre=None):
    """series: [(minute, sbp)] เรียงเวลา → (minute_of_idh, min_sbp, first_sbp) หรือ (None, min, first)"""
    if not series:
        return None, None, None
    first = pre if pre is not None else series[0][1]
    mn = min(s for _, s in series)
    for m, s in series:
        if s < IDH_SBP or (first - s) >= IDH_DROP:
            return m, mn, first
    return None, mn, first


def _intervention_evidence(cur, sid):
    """มีหลักฐานอาการ/การแทรกแซงในรอบไหม: symptoms ใน vital/flowsheet · หมายเหตุมีคำสำคัญ · alert ที่มี symptoms · UF rate ถูกลดเหลือ 0"""
    try:
        rows = _q(cur, """SELECT COALESCE(symptoms,'') FROM hd_vital_signs WHERE session_id = %s AND COALESCE(symptoms,'') <> ''
                          UNION ALL SELECT COALESCE(remark,'') FROM hd_flowsheet WHERE session_id = %s AND COALESCE(remark,'') <> ''
                          UNION ALL SELECT COALESCE(notes,'') FROM hd_uf_records WHERE session_id = %s AND COALESCE(notes,'') <> ''
                          UNION ALL SELECT COALESCE(message,'') FROM hd_clinical_alerts WHERE session_id = %s""", (sid, sid, sid, sid))
        for (txt,) in rows:
            t = (txt or "").lower()
            if any(w in t for w in INTERVENTION_WORDS):
                return True
        z = _q(cur, "SELECT 1 FROM hd_uf_records WHERE session_id = %s AND uf_rate IS NOT NULL AND uf_rate <= 0 LIMIT 1", (sid,))
        return bool(z)
    except Exception:
        return False


def interventions_near(events, center_ts, window_min=15):
    """เหตุการณ์ที่เป็น 'การดูแล' ภายใน ±window นาทีรอบเวลาที่กำหนด จาก blackbox events → [{"t","kind","text"}]"""
    if not events or not center_ts:
        return []
    out = []
    c = center_ts.replace(tzinfo=None) if hasattr(center_ts, "replace") else None
    for e in events:
        try:
            ts = datetime.fromisoformat(str(e.get("ts")).replace("Z", "")).replace(tzinfo=None)
        except Exception:
            continue
        if c is None or abs((ts - c).total_seconds()) > window_min * 60:
            continue
        k = e.get("kind")
        txt = (e.get("text") or "")
        low = txt.lower()
        if k in ("med", "order", "ack", "incident", "machine", "line") or (k in ("uf", "vital") and any(w in low for w in INTERVENTION_WORDS)):
            out.append({"t": e.get("t"), "kind": k, "text": txt[:160]})
    return out[:12]


def detect(conn, since_days=3, now=None):
    """สแกนรอบ/แล็บ/การขาดฟอกในช่วงที่กำหนด → เพิ่มเคสใหม่ (idempotent ด้วย ref). คืน {"new": n, "refs": [...]}"""
    ensure_tables(conn)
    now = now or _thai_now()
    since = (now - timedelta(days=since_days)).date()
    found = []
    with conn.cursor() as cur:
        # รอบที่จบแล้ว
        for sid, pid, hn, sdate, started, ended, status, uf_goal, actual_uf, hours, bed in _q(cur, """
                SELECT s.id, s.patient_id, p.hn, s.session_date, s.started_at, s.ended_at, s.status::text, s.uf_goal, s.actual_uf,
                       COALESCE((SELECT r.duration_hours FROM hd_prescriptions r WHERE r.patient_id = s.patient_id AND r.is_active = TRUE
                                 ORDER BY r.id DESC LIMIT 1), 4.0), s.bed_number
                FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                WHERE s.session_date >= %s AND s.status IN ('completed','cancelled') ORDER BY s.id""", (since,)):
            ev_at = ended or started or datetime(sdate.year, sdate.month, sdate.day, 12)
            vit = dedup_vitals(_q(cur, """SELECT recorded_at, sbp FROM (SELECT recorded_at, sbp FROM hd_vital_signs WHERE session_id = %s AND sbp IS NOT NULL
                             UNION ALL SELECT COALESCE(recorded_at, NOW()), sbp FROM hd_flowsheet WHERE session_id = %s AND sbp IS NOT NULL) t
                             ORDER BY recorded_at""", (sid, sid)))
            series = []
            for ts, sbp in vit:
                m = ((ts.replace(tzinfo=None) - started.replace(tzinfo=None)).total_seconds() / 60.0) if (started and ts) else 0
                series.append((round(m), int(sbp)))
            outc = _q(cur, "SELECT outcome FROM hd_idh_twin_state WHERE session_id = %s", (sid,))
            idh_min, mn, first = sbp_event(series)
            twin_idh = bool(outc and outc[0][0] == "idh")
            if (twin_idh or idh_min is not None) and status == "completed":
                # 30 พ.ย. 2569: ตก ≥30 แต่ต่ำสุดยัง ≥ nadir_min และไม่มีอาการ/การแทรกแซงที่บันทึก → bp_fall (low) ไม่ใช่ IDH
                nadir_min = _setting_int(cur, "mm_idh_nadir_min", IDH_NADIR_MIN_DEFAULT)
                evidence = _intervention_evidence(cur, sid)
                soft = (not twin_idh) and mn is not None and mn >= nadir_min and mn >= IDH_SBP and not evidence
                if soft:
                    found.append((f"s{sid}:idh", "bp_fall", "low", pid, hn, sid, ev_at,
                                  f"SBP ลด {first} → {mn} เตียง {bed or '-'} (ต่ำสุดยัง ≥{nadir_min} ไม่มีอาการ/การแทรกแซงที่บันทึก)"))
                else:
                    sev = "high" if (mn is not None and mn < 80) else "medium"
                    found.append((f"s{sid}:idh", "idh", sev, pid, hn, sid, ev_at,
                                  f"IDH เตียง {bed or '-'} SBP ต่ำสุด {mn if mn is not None else '?'}" + (f" (เริ่ม {first})" if first else "") +
                                  (" · มีอาการ/การแทรกแซง" if evidence else "")))
            crit = _q(cur, "SELECT COUNT(*), MIN(alert_type) FROM hd_clinical_alerts WHERE session_id = %s AND severity::text = 'critical'", (sid,))
            if crit and crit[0][0]:
                found.append((f"s{sid}:critical_alert", "critical_alert", "high", pid, hn, sid, ev_at,
                              f"แจ้งเตือนวิกฤต {crit[0][0]} รายการ ({crit[0][1]}) เตียง {bed or '-'}"))
            acc = _q(cur, """SELECT COUNT(*) FROM hd_clinical_alerts WHERE session_id = %s AND (alert_type ILIKE '%%access%%' OR alert_type ILIKE '%%vp%%'
                             OR alert_type ILIKE '%%needle%%' OR message ILIKE '%%เข็ม%%' OR message ILIKE '%%เส้นฟอก%%' OR message ILIKE '%%infiltrat%%')""", (sid,))
            if acc and acc[0][0]:
                found.append((f"s{sid}:access", "access", "medium", pid, hn, sid, ev_at, f"ปัญหาเส้นฟอก/เข็ม เตียง {bed or '-'} ({acc[0][0]} สัญญาณ)"))
            if status == "completed" and started and ended and hours:
                mins = (ended.replace(tzinfo=None) - started.replace(tzinfo=None)).total_seconds() / 60.0
                if mins < float(hours) * 60.0 - 45:
                    found.append((f"s{sid}:early_stop", "early_stop", "medium", pid, hn, sid, ev_at,
                                  f"หยุดก่อนกำหนด {int(float(hours) * 60 - mins)} นาที เตียง {bed or '-'}" +
                                  (f" · UF {actual_uf:.0f}/{uf_goal:.0f}" if actual_uf is not None and uf_goal else "")))
        # แล็บ
        for pid, hn, lab_date, hb, k, prev_hb in _q(cur, """
                SELECT l.patient_id, p.hn, l.lab_date, l.hb, l.k,
                       (SELECT l2.hb FROM hd_labs l2 WHERE l2.patient_id = l.patient_id AND l2.hb IS NOT NULL AND l2.lab_date < l.lab_date
                        AND l2.lab_date >= l.lab_date - INTERVAL '90 days' ORDER BY l2.lab_date DESC LIMIT 1) AS prev_hb
                FROM hd_labs l JOIN hd_patient_mapping p ON p.id = l.patient_id
                WHERE l.lab_date >= %s AND COALESCE(l.verified_status,'') <> 'rejected'""", (since,)):
            ev_at = datetime(lab_date.year, lab_date.month, lab_date.day, 9)
            if hb is not None and prev_hb is not None and float(prev_hb) - float(hb) >= 2.0:
                found.append((f"l{pid}:{lab_date.isoformat()}:hb_drop", "hb_drop", "medium", pid, hn, None, ev_at, f"Hb {float(prev_hb):.1f} → {float(hb):.1f}"))
            if k is not None and float(k) >= 6.5:
                found.append((f"l{pid}:{lab_date.isoformat()}:k_high", "k_high", "high", pid, hn, None, ev_at, f"K {float(k):.1f} mmol/L"))
        # ขาดฟอกต่อเนื่อง (2 รอบหลังสุดยกเลิกทั้งคู่)
        for pid, hn, n_cancel, last_date in _q(cur, """
                SELECT x.patient_id, p.hn, x.n, x.last_date FROM (
                  SELECT patient_id, COUNT(*) AS n, MAX(session_date) AS last_date FROM (
                    SELECT patient_id, session_date, status::text,
                           ROW_NUMBER() OVER (PARTITION BY patient_id ORDER BY session_date DESC, id DESC) AS rn
                    FROM hd_sessions WHERE session_date >= CURRENT_DATE - INTERVAL '21 days' AND status IN ('completed','cancelled')) r
                  WHERE rn <= 2 AND status = 'cancelled' GROUP BY patient_id HAVING COUNT(*) >= 2) x
                JOIN hd_patient_mapping p ON p.id = x.patient_id WHERE x.last_date >= %s""", (since,)):
            found.append((f"m{pid}:{last_date.isoformat()}", "missed", "medium", pid, hn, None, datetime(last_date.year, last_date.month, last_date.day, 12),
                          f"ขาดฟอก {n_cancel} รอบติดกัน (ล่าสุด {last_date.isoformat()})"))
        new = []
        for ref, kind, sev, pid, hn, sid, ev_at, title in found:
            # 30 พ.ย. 2569: ตรวจก่อน insert — ON CONFLICT ทุก 5 นาทีเผาเลขรัน (เคส #122 → #11166 ในคืนเดียว)
            cur.execute("SELECT id, kind, status FROM hd_mm_cases WHERE ref = %s", (ref,))
            ex = cur.fetchone()
            if ex:
                # เกณฑ์เปลี่ยน (idh ↔ bp_fall) → ปรับเคสที่ยังไม่ได้ทบทวนให้ตรงเกณฑ์ปัจจุบัน
                if ex[1] != kind and ex[2] in ("new", "ready") and {ex[1], kind} <= {"idh", "bp_fall"}:
                    cur.execute("UPDATE hd_mm_cases SET kind = %s, severity = %s, title = %s WHERE id = %s", (kind, sev, title[:200], ex[0]))
                continue
            cur.execute("""INSERT INTO hd_mm_cases (ref, kind, severity, patient_id, hn, session_id, event_at, title)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (ref) DO NOTHING RETURNING id""",
                        (ref, kind, sev, pid, hn, sid, ev_at, title[:200]))
            r = cur.fetchone()
            if r:
                new.append(r[0])
    conn.commit()
    return {"new": len(new), "ids": new, "scanned": len(found)}


# ───────────────────────── 2) IDH Replay ─────────────────────────

def replay(static, vitals, ufs, started_at, duration_hours, fingerprint=None, high=TWIN_HIGH_DEFAULT):
    """ย้อนรันคะแนน Kidney Twin ทีละจุด vital (pure): static = features_for(); vitals=[(ts, sbp, hr)]; ufs=[(ts, removed, rate)]
    → {"points": [{"min", "sbp", "score", "level"}], "first_high_min", "idh_min", "lead_min", "factors_at_high"}"""
    from .idh_twin import score_live
    pts, first_high, factors_high = [], None, []
    sbps = []
    hrs = []
    series = []
    for ts, sbp, hr in vitals:
        m = ((ts.replace(tzinfo=None) - started_at.replace(tzinfo=None)).total_seconds() / 60.0) if (started_at and ts) else 0
        sbps.append(int(sbp))
        if hr:
            hrs.append(int(hr))
        series.append((round(m), int(sbp)))
        f = dict(static)
        f["sbp_series"] = sbps[-4:]
        f["pre_sbp"] = sbps[0]
        f["min_sbp"] = min(sbps)
        if len(hrs) >= 2:
            f["hr_first"], f["hr_last"] = hrs[0], hrs[-1]
        f["elapsed_min"] = max(0.0, m)
        f["duration_hours"] = duration_hours or f.get("duration_hours") or 4.0
        past_uf = [(u_ts, rem, rate) for u_ts, rem, rate in ufs if u_ts and ts and u_ts.replace(tzinfo=None) <= ts.replace(tzinfo=None)]
        if past_uf:
            f["uf_removed_now"], f["uf_rate_now"] = _f(past_uf[-1][1]), _f(past_uf[-1][2])
        if fingerprint:
            f["fingerprint"] = fingerprint
        try:
            res = score_live(f)
        except Exception as e:  # noqa: BLE001
            logger.info("replay score: %s", type(e).__name__)
            res = {"score": 0, "level": "low", "factors": []}
        pts.append({"min": round(m), "sbp": int(sbp), "score": int(res["score"]), "level": res["level"]})
        if first_high is None and int(res["score"]) >= high:
            first_high, factors_high = round(m), [x.get("text") for x in res.get("factors", [])][:6]
    idh_min, mn, first = sbp_event(series)
    lead = (idh_min - first_high) if (idh_min is not None and first_high is not None) else None
    return {"points": pts, "first_high_min": first_high, "idh_min": idh_min, "lead_min": lead, "min_sbp": mn, "first_sbp": first,
            "factors_at_high": factors_high, "high_threshold": high}


# ───────────────────────── 3) ประกอบรายงาน ─────────────────────────

def _safe_build_blackbox(conn, sid):
    try:
        from . import blackbox as bb
        tl = bb.build(conn, sid)
        if not tl:
            return None
        ev = []
        for e in tl["events"]:
            if e["kind"] in ("start", "vital", "uf", "alert", "ack", "med", "order", "machine", "machine_obs", "incident", "end", "release", "line"):
                ev.append({"t": bb._th(e["ts"]), "ts": e["ts"], "kind": e["kind"], "text": e["text"],
                           "data": {k: v for k, v in (e.get("data") or {}).items() if k in ("sbp", "dbp", "hr", "removed", "rate", "rate_kg", "severity", "title", "symptoms")}})
        return {"session": tl["session"], "events": ev, "facts": tl.get("facts", []), "missing": tl.get("missing", []),
                "hypotheses": [f"{h.get('rule', '')} {h.get('text', '')}".strip() for h in tl.get("hypotheses", [])],
                "alert_reviews": tl.get("alert_reviews", [])}
    except Exception as e:  # noqa: BLE001
        logger.info("mm blackbox: %s", type(e).__name__)
        try:
            conn.rollback()
        except Exception:
            pass
        return None


def _context_30d(cur, pid, event_at):
    """สัญญาณก่อนเกิดเหตุ: หมอเงา · ข้อเสนอ autopilot (ค้าง/ปฏิเสธ/อนุมัติ) · เงาสอง · แล็บล่าสุด · ยา"""
    since = event_at - timedelta(days=30)
    out = {}
    out["shadow"] = [{"rule": r[0], "severity": r[1], "text": r[2], "status": r[3], "at": _iso(r[4])} for r in
                     _q(cur, "SELECT rule, severity, text, status, first_seen FROM hd_shadow_findings WHERE patient_id = %s AND first_seen BETWEEN %s AND %s ORDER BY first_seen DESC LIMIT 12",
                        (pid, since.date(), event_at.date()))]
    props = []
    for r in _q(cur, "SELECT 'esa', action, proposed_dose, status, created_at, decided_at, note FROM hd_esa_proposals WHERE patient_id = %s AND created_at BETWEEN %s AND %s", (pid, since, event_at)):
        props.append({"kind": r[0], "action": r[1], "proposed": r[2], "status": r[3], "created": _iso(r[4]), "decided": _iso(r[5]), "note": r[6]})
    for r in _q(cur, "SELECT 'dw', direction, proposed_dw::text, status, created_at, decided_at, note FROM hd_dw_proposals WHERE patient_id = %s AND created_at BETWEEN %s AND %s", (pid, since, event_at)):
        props.append({"kind": r[0], "action": r[1], "proposed": r[2], "status": r[3], "created": _iso(r[4]), "decided": _iso(r[5]), "note": r[6]})
    for r in _q(cur, "SELECT 'lab:' || domain, action, proposed, status, created_at, decided_at, note FROM hd_lab_proposals WHERE patient_id = %s AND created_at BETWEEN %s AND %s", (pid, since, event_at)):
        props.append({"kind": r[0], "action": r[1], "proposed": r[2], "status": r[3], "created": _iso(r[4]), "decided": _iso(r[5]), "note": r[6]})
    out["proposals"] = props
    # 30 พ.ย. 2569: เงาสอง — เฉพาะที่มีค่าคาดจริง (เดิมแสดงบรรทัดว่าง "คาด → จริง รอ")
    out["clone"] = [{"domain": r[0], "predicted": r[1], "actual": r[2], "matched": r[3], "confidence": _f(r[4]), "at": _iso(r[5])} for r in
                    _q(cur, """SELECT domain, predicted, actual, matched, confidence, created_at FROM hd_clone_predictions
                               WHERE patient_id = %s AND created_at BETWEEN %s AND %s AND COALESCE(predicted,'') <> '' ORDER BY created_at DESC LIMIT 10""",
                       (pid, since, event_at))]
    out["labs"] = [{"date": _iso(r[0]), "hb": _f(r[1]), "k": _f(r[2]), "albumin": _f(r[3]), "phos": _f(r[4]), "ca": _f(r[5])} for r in
                   _q(cur, "SELECT lab_date, hb, k, albumin, phos, ca FROM hd_labs WHERE patient_id = %s AND lab_date <= %s ORDER BY lab_date DESC LIMIT 4", (pid, event_at.date()))]
    # 30 พ.ย. 2569: ค่าล่าสุดที่มีจริงของแต่ละตัว (120 วัน) บรรทัดเดียว — แทนหลายแถวที่เป็นขีด
    latest = {}
    for col, key in (("hb", "hb"), ("k", "k"), ("albumin", "albumin"), ("phos", "phos"), ("ca", "ca"), ("pth", "pth"), ("ktv", "ktv")):
        r = _q(cur, f"""SELECT lab_date, {col} FROM hd_labs WHERE patient_id = %s AND {col} IS NOT NULL AND lab_date <= %s
                        AND lab_date >= %s AND (verified_status IS DISTINCT FROM 'rejected') ORDER BY lab_date DESC LIMIT 1""",
               (pid, event_at.date(), event_at.date() - timedelta(days=120)))
        if r:
            latest[key] = {"v": _f(r[0][1]), "date": _iso(r[0][0])}
    out["labs_latest"] = latest
    out["meds"] = [{"drug": r[0], "dose": r[1], "freq": r[2]} for r in
                   _q(cur, "SELECT drug_name, dose, frequency FROM hd_medication_orders WHERE patient_id = %s AND is_active = TRUE AND COALESCE(verify_status,'confirmed') IN ('confirmed','pending') ORDER BY id LIMIT 20", (pid,))]
    return out


def _counterfactuals(kind, case_detail):
    """3 บรรทัด 'ถ้า…' — เป็นการประมาณการจากข้อมูลในระบบ ระบุชัดเสมอ"""
    cf = []
    rp, fp, s = case_detail.get("replay") or {}, case_detail.get("fingerprint") or {}, (case_detail.get("blackbox") or {}).get("session") or {}
    if kind == "idh":
        safe, goal, hours = fp.get("safe_uf_ml"), _f(s.get("uf_goal")), _f(s.get("duration_hours")) or 4.0
        if safe and goal and goal > safe:
            extra_min = int(((goal - safe) / goal) * hours * 60) if goal else 0
            cf.append({"what": "UF ตามซองปลอดภัยส่วนตัว", "text": f"ถ้าจำกัด UF รอบนี้ที่ {safe:,.0f} mL (เป้าจริง {goal:,.0f}) ต้องยืดเวลา ~{extra_min} นาที หรือเหลือน้ำ {goal - safe:,.0f} mL ไว้รอบหน้า — ประวัติผู้ป่วยรายนี้ไม่เกิด IDH เมื่อ UF ≤ {safe:,.0f}",
                       "basis": "IDH Fingerprint (รอบก่อน ๆ ของผู้ป่วยเอง)"})
        elif fp.get("enough"):
            cf.append({"what": "UF ตามซองปลอดภัยส่วนตัว", "text": f"เป้า UF อยู่ในซองปลอดภัย ({fp.get('safe_uf_ml')}) อยู่แล้ว — สาเหตุน่าจะไม่ใช่ปริมาณน้ำ ดูปัจจัยอื่นใน replay", "basis": "IDH Fingerprint"})
        if rp.get("lead_min") is not None:
            cf.append({"what": "เตือนล่วงหน้า", "text": f"ถ้า Kidney Twin เปิดใช้ (เกณฑ์ ≥{rp.get('high_threshold')}) ระบบจะเตือนที่นาที {rp['first_high_min']} ก่อน IDH จริง (นาที {rp['idh_min']}) = ล่วงหน้า {rp['lead_min']} นาที จากปัจจัย: " + "; ".join(rp.get("factors_at_high") or []),
                       "basis": "ย้อนรันคะแนน Twin บน vital/UF จริงของรอบนี้"})
        elif rp.get("points"):
            cf.append({"what": "เตือนล่วงหน้า", "text": "คะแนน Twin ไม่ถึงเกณฑ์ก่อน IDH — เหตุการณ์นี้ 'ทายไม่ได้' จากปัจจัยที่มี → ควรเพิ่มการวัด BP ถี่ขึ้นหรือพิจารณาปัจจัยใหม่", "basis": "ย้อนรันคะแนน Twin"})
    rejected = [p for p in (case_detail.get("context") or {}).get("proposals", []) if p.get("status") in ("rejected", "pending")]
    if rejected:
        cf.append({"what": "ข้อเสนอที่ยังไม่ได้ทำ", "text": "ใน 30 วันก่อนเกิดเหตุ มีข้อเสนอ " + ", ".join(f"{p['kind']} {p['action']} {p.get('proposed') or ''} ({p['status']})" for p in rejected[:4]) + " — ควรทบทวนว่าถ้าทำแล้วจะเปลี่ยนผลไหม",
                   "basis": "ESA/DW/Lab-Autopilot"})
    clone = [c for c in (case_detail.get("context") or {}).get("clone", []) if c.get("matched") is False]
    if clone:
        cf.append({"what": "แบบแผนตัวเอง (เงาสอง)", "text": "คำตัดสินที่ต่างจากแบบแผนของแพทย์เองก่อนเกิดเหตุ: " + ", ".join(f"{c['domain']} คาด {c['predicted']} แต่ทำ {c['actual']}" for c in clone[:3]), "basis": "เงาสอง"})
    return cf


def build_case(conn, case_id):
    """ประกอบรายงานให้เคส 1 ใบ → summary JSON (status new → ready)"""
    with conn.cursor() as cur:
        cur.execute("SELECT id, ref, kind, patient_id, hn, session_id, event_at FROM hd_mm_cases WHERE id = %s", (case_id,))
        r = cur.fetchone()
    if not r:
        return None
    _, ref, kind, pid, hn, sid, event_at = r
    detail = {"kind": kind, "kind_th": KIND_TH.get(kind, kind)}
    if sid:
        detail["blackbox"] = _safe_build_blackbox(conn, sid)
        with conn.cursor() as cur:
            try:
                from .idh_predictor import features_for
                cur.execute("SAVEPOINT mmf")
                static = features_for(cur, sid) or {}
                cur.execute("RELEASE SAVEPOINT mmf")
            except Exception:
                cur.execute("ROLLBACK TO SAVEPOINT mmf")
                static = {}
            fp = {}
            try:
                from .idh_fingerprint import fingerprint_for, plan_check
                cur.execute("SAVEPOINT mmp")
                fp = fingerprint_for(cur, pid, exclude_session=sid) or {}
                cur.execute("RELEASE SAVEPOINT mmp")
                detail["fingerprint"] = {k: fp.get(k) for k in ("enough", "safe_uf_ml", "uf_break_ml", "time_break_min", "max_uf_tolerated_ml", "n_sessions", "n_idh")}
                pc = plan_check(fp, _f(static.get("uf_goal")))
                if pc:
                    detail["fingerprint"]["plan_check"] = pc
            except Exception:
                cur.execute("ROLLBACK TO SAVEPOINT mmp")
            srow = _q(cur, "SELECT started_at, ended_at FROM hd_sessions WHERE id = %s", (sid,))
            started = srow[0][0] if srow else None
            ended = srow[0][1] if srow else None
            vit = dedup_vitals([(a, int(b), (int(c) if c is not None else None)) for a, b, c in _q(cur, """SELECT recorded_at, sbp, heart_rate FROM hd_vital_signs WHERE session_id = %s AND sbp IS NOT NULL
                       UNION ALL SELECT COALESCE(recorded_at, NOW()), sbp, pr FROM hd_flowsheet WHERE session_id = %s AND sbp IS NOT NULL ORDER BY 1""", (sid, sid))])
            ufs = _q(cur, """SELECT recorded_at, uf_removed, uf_rate FROM (SELECT recorded_at, uf_removed, uf_rate FROM hd_uf_records WHERE session_id = %s
                             UNION ALL SELECT COALESCE(recorded_at, NOW()), total_uf, ufr FROM hd_flowsheet WHERE session_id = %s AND (total_uf IS NOT NULL OR ufr IS NOT NULL)) t
                             WHERE recorded_at IS NOT NULL ORDER BY recorded_at""", (sid, sid))
            tw = _q(cur, "SELECT alerted_at, alert_score, peak_score, outcome FROM hd_idh_twin_state WHERE session_id = %s", (sid,))
            if tw:
                a = tw[0]
                detail["twin_live"] = {"alerted_at": _iso(a[0]), "alert_score": a[1], "peak_score": a[2], "outcome": a[3],
                                       "alerted_min": (round((a[0].replace(tzinfo=None) - started.replace(tzinfo=None)).total_seconds() / 60) if (a[0] and started) else None)}
            if vit and started:
                try:
                    from .idh_twin import config as _twcfg
                    high = int((_twcfg() or {}).get("idh_twin_high") or TWIN_HIGH_DEFAULT)
                except Exception:
                    high = TWIN_HIGH_DEFAULT
                detail["replay"] = replay(static, vit, ufs, started, _f(static.get("duration_hours")), fingerprint=fp if fp.get("enough") else None, high=high)
                # 30 พ.ย. 2569: ความครอบคลุมของข้อมูล vital (replay น่าเชื่อถือแค่ไหน) + การดูแลรอบเหตุการณ์ (±15 นาที)
                try:
                    cov = coverage([v[0] for v in vit], started, ended)
                    if cov:
                        detail["replay"]["coverage"] = cov
                    idh_m = detail["replay"].get("idh_min")
                    center = (started.replace(tzinfo=None) + timedelta(minutes=idh_m)) if (idh_m is not None and started) else None
                    if center is None and vit:
                        center = min(vit, key=lambda v: v[1])[0]
                    detail["interventions"] = interventions_near((detail.get("blackbox") or {}).get("events") or [], center)
                    detail["interventions_center"] = _iso(center)
                except Exception as e:  # noqa: BLE001
                    logger.info("mm coverage/interventions: %s", type(e).__name__)
                # นาทีที่ UF สะสมเกินซองปลอดภัย
                safe = fp.get("safe_uf_ml") if fp else None
                if safe:
                    for u_ts, rem, _rate in ufs:
                        if rem is not None and float(rem) > float(safe):
                            detail["replay"]["envelope_breach_min"] = round((u_ts.replace(tzinfo=None) - started.replace(tzinfo=None)).total_seconds() / 60)
                            break
    with conn.cursor() as cur:
        detail["context"] = _context_30d(cur, pid, event_at or _thai_now())
    detail["counterfactuals"] = _counterfactuals(kind, detail)
    with conn.cursor() as cur:
        cur.execute("UPDATE hd_mm_cases SET summary = %s, status = CASE WHEN status = 'new' THEN 'ready' ELSE status END, built_at = NOW() WHERE id = %s",
                    (json.dumps(detail, ensure_ascii=False, default=str), case_id))
    conn.commit()
    return detail


def line_text(case_row, detail, base_url=""):
    kind, title, hn, cid = case_row["kind"], case_row["title"], case_row["hn"], case_row["id"]
    rp = (detail or {}).get("replay") or {}
    lead = f" · Twin ควรเตือนก่อน {rp['lead_min']} นาที" if rp.get("lead_min") is not None else ""
    cfs = (detail or {}).get("counterfactuals") or []
    first_cf = (" · " + cfs[0]["text"][:90] + "…") if cfs else ""
    return f"🎬 Auto-M&M {KIND_ICON.get(kind, '')} {KIND_TH.get(kind, kind)}\nHN {hn}: {title}{lead}{first_cf}\n👉 {base_url}/hd/mm/{cid}"


def run_cycle(conn, push_fn=None, physician_ids=None, base_url="", since_days=3, max_build=6, line_enabled=False):
    """ตรวจจับ → ประกอบรายงานเคสที่ยังไม่มี → (ถ้าเปิด) ส่ง LINE แพทย์ 1:1 เคสละ 1 ครั้ง"""
    det = detect(conn, since_days=since_days)
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM hd_mm_cases WHERE summary IS NULL ORDER BY id LIMIT %s", (max_build,))
        todo = [r[0] for r in cur.fetchall()]
    built, sent = [], 0
    for cid in todo:
        try:
            d = build_case(conn, cid)
            built.append(cid)
        except Exception as e:  # noqa: BLE001
            logger.warning("mm build %s: %s", cid, e)
            try:
                conn.rollback()
            except Exception:
                pass
            continue
        if line_enabled and push_fn and physician_ids:
            with conn.cursor() as cur:
                cur.execute("SELECT id, kind, title, hn, line_sent, severity FROM hd_mm_cases WHERE id = %s", (cid,))
                row = cur.fetchone()
            if row and not row[4] and row[5] == "low":   # 30 พ.ย. 2569: ระดับต่ำ (bp_fall) อยู่บนกระดาน ไม่ส่ง LINE
                with conn.cursor() as cur:
                    cur.execute("UPDATE hd_mm_cases SET line_sent = TRUE WHERE id = %s", (cid,))
                conn.commit()
                row = None
            if row and not row[4]:
                txt = line_text({"id": row[0], "kind": row[1], "title": row[2], "hn": row[3]}, d, base_url)
                ok = False
                for rid in physician_ids:
                    try:
                        ok = bool(push_fn(rid, txt)) or ok
                    except Exception as e:  # noqa: BLE001
                        logger.info("mm line: %s", type(e).__name__)
                if ok:
                    with conn.cursor() as cur:
                        cur.execute("UPDATE hd_mm_cases SET line_sent = TRUE WHERE id = %s", (cid,))
                    conn.commit()
                    sent += 1
    return {"detected": det, "built": built, "line_sent": sent}


# ───────────────────────── 4) อ่าน / กระดาน / ทบทวน ─────────────────────────

def list_cases(conn, status=None, kind=None, days=60, limit=200, hn=None):
    sql = """SELECT c.id, c.ref, c.kind, c.severity, c.hn, m.patient_name, c.session_id, c.event_at, c.title, c.status, c.reviewed_by, c.reviewed_at,
                    c.line_sent, (c.summary->'replay'->>'lead_min') AS lead_min, jsonb_array_length(COALESCE(c.summary->'counterfactuals','[]'::jsonb)) AS n_cf
             FROM hd_mm_cases c LEFT JOIN hd_patient_mapping m ON m.id = c.patient_id WHERE c.event_at >= NOW() - (%s || ' days')::interval"""
    params = [str(int(days))]
    if status:
        sql += " AND c.status = %s"
        params.append(status)
    if kind:
        sql += " AND c.kind = %s"
        params.append(kind)
    if hn:
        sql += " AND c.hn = %s"
        params.append(hn)
    sql += " ORDER BY c.event_at DESC LIMIT %s"
    params.append(limit)
    with conn.cursor() as cur:
        rows = _q(cur, sql, tuple(params))
    return [{"id": r[0], "ref": r[1], "kind": r[2], "kind_th": KIND_TH.get(r[2], r[2]), "icon": KIND_ICON.get(r[2], ""), "severity": r[3], "hn": r[4],
             "name": r[5], "session_id": r[6], "event_at": _iso(r[7]), "title": r[8], "status": r[9], "reviewed_by": r[10], "reviewed_at": _iso(r[11]),
             "line_sent": r[12], "lead_min": (int(r[13]) if r[13] not in (None, "", "null") else None), "n_cf": r[14]} for r in rows]


def get_case(conn, case_id):
    with conn.cursor() as cur:
        rows = _q(cur, """SELECT c.id, c.ref, c.kind, c.severity, c.hn, m.patient_name, c.session_id, c.event_at, c.title, c.status, c.root_cause, c.lesson,
                                 c.reviewed_by, c.reviewed_at, c.summary, c.detected_at, c.built_at
                          FROM hd_mm_cases c LEFT JOIN hd_patient_mapping m ON m.id = c.patient_id WHERE c.id = %s""", (case_id,))
    if not rows:
        return None
    r = rows[0]
    summ = r[14] if isinstance(r[14], dict) else (json.loads(r[14]) if r[14] else None)
    return {"id": r[0], "ref": r[1], "kind": r[2], "kind_th": KIND_TH.get(r[2], r[2]), "icon": KIND_ICON.get(r[2], ""), "severity": r[3], "hn": r[4], "name": r[5],
            "session_id": r[6], "event_at": _iso(r[7]), "title": r[8], "status": r[9], "root_cause": r[10], "lesson": r[11], "reviewed_by": r[12],
            "reviewed_at": _iso(r[13]), "summary": summ, "detected_at": _iso(r[15]), "built_at": _iso(r[16])}


def review(conn, case_id, status, root_cause, lesson, who):
    if status not in ("ready", "agenda", "reviewed", "dismissed"):
        return False
    with conn.cursor() as cur:
        cur.execute("""UPDATE hd_mm_cases SET status = %s, root_cause = %s, lesson = %s, reviewed_by = %s, reviewed_at = NOW() WHERE id = %s""",
                    (status, (root_cause or "")[:2000] or None, (lesson or "")[:2000] or None, (who or "")[:100], case_id))
        ok = cur.rowcount > 0
    conn.commit()
    return ok


def board(conn, months=3):
    """กระดานเดือน: จำนวนเหตุการณ์ตามชนิด · นาทีเตือนล่วงหน้าเฉลี่ย · % ที่ Twin ทายได้ · สถานะทบทวน"""
    since = (_thai_now().replace(day=1) - timedelta(days=31 * (months - 1))).replace(day=1)
    with conn.cursor() as cur:
        rows = _q(cur, """SELECT to_char(event_at, 'YYYY-MM') AS ym, kind, COUNT(*) AS n,
                                 AVG(NULLIF(summary->'replay'->>'lead_min','')::numeric) FILTER (WHERE kind = 'idh') AS lead_avg,
                                 COUNT(*) FILTER (WHERE kind = 'idh' AND (summary->'replay'->>'lead_min') IS NOT NULL AND (summary->'replay'->>'lead_min')::numeric > 0) AS predicted,
                                 COUNT(*) FILTER (WHERE status IN ('reviewed','agenda')) AS reviewed,
                                 COUNT(*) FILTER (WHERE lesson IS NOT NULL AND lesson <> '') AS lessons
                          FROM hd_mm_cases WHERE event_at >= %s GROUP BY 1, 2 ORDER BY 1 DESC, 3 DESC""", (since,))
    months_out = {}
    for ym, kind, n, lead, predicted, reviewed, lessons in rows:
        m = months_out.setdefault(ym, {"month": ym, "total": 0, "kinds": [], "idh": 0, "idh_predicted": 0, "lead_avg": None, "reviewed": 0, "lessons": 0})
        m["total"] += n
        m["reviewed"] += reviewed
        m["lessons"] += lessons
        m["kinds"].append({"kind": kind, "kind_th": KIND_TH.get(kind, kind), "icon": KIND_ICON.get(kind, ""), "n": n})
        if kind == "idh":
            m["idh"] = n
            m["idh_predicted"] = predicted
            m["lead_avg"] = round(float(lead), 1) if lead is not None else None
    return sorted(months_out.values(), key=lambda x: x["month"], reverse=True)


# ───────────────────────── 5) ขั้น 2: PDF 1 หน้า + บทเรียนรายเดือน (AI ร่าง แพทย์อนุมัติ) ─────────────────────────

_PDF_MAP = {"→": "->", "←": "<-", "≥": ">=", "≤": "<=", "×": "x", "·": "|", "—": "-", "–": "-", "≈": "~"}


def _esc(s):
    """escape สำหรับ Paragraph + แทนสัญลักษณ์ที่ฟอนต์ Loma ไม่มี (→ ≥ ≤ อีโมจิ) ให้อ่านออกใน PDF"""
    t = str(s if s is not None else "")
    for a, b in _PDF_MAP.items():
        t = t.replace(a, b)
    t = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]", "", t)
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def case_pdf(case):
    """รายงาน M&M 1–2 หน้า (ไทย, Loma) จาก get_case() → bytes · ไม่มีชื่อบุคคลในทีม · ไม่มี HIV"""
    import io
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from .daily_records import _styles, register_fonts
    register_fonts()
    st = _styles()
    S = case.get("summary") or {}
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=12 * mm, bottomMargin=12 * mm, title=f"Auto-M&M #{case['id']}")
    el = [Paragraph(f"รายงานทบทวนเหตุการณ์อัตโนมัติ (Auto-M&amp;M) - เคส #{case['id']}", st["h1"]),
          Paragraph(f"{_esc(case.get('kind_th'))} · {_esc(case.get('name'))} (HN {_esc(case.get('hn'))}) · เหตุการณ์ {_esc(event_time_th(case))} · "
                    f"ระดับ {'รุนแรง' if case.get('severity') == 'high' else 'ปานกลาง'} · สถานะ {_esc(case.get('status'))}", st["muted"]),
          Paragraph(_esc(case.get("title")), st["base"]), Spacer(1, 4)]
    rp, tw, fp = S.get("replay") or {}, S.get("twin_live") or {}, S.get("fingerprint") or {}
    if rp.get("points"):
        el.append(Paragraph("IDH Replay — ย้อนรันคะแนน Kidney Twin บนข้อมูลจริงของรอบนี้", st["h2"]))
        rows = [["นาทีที่เกิด IDH", rp.get("idh_min", "-")], [f"นาทีแรกที่คะแนน ≥ {rp.get('high_threshold')}", rp.get("first_high_min") if rp.get("first_high_min") is not None else "ไม่ถึง"],
                ["เตือนล่วงหน้าได้", f"{rp['lead_min']} นาที" if rp.get("lead_min") is not None else "-"], ["SBP แรก → ต่ำสุด", f"{rp.get('first_sbp', '-')} → {rp.get('min_sbp', '-')}"],
                ["Twin จริงตอนนั้น", (f"เตือนนาที {tw.get('alerted_min')} (คะแนน {tw.get('alert_score')})" if tw.get("alerted_min") is not None else ("ไม่ได้เตือน" if tw else "ไม่ได้เปิดใช้"))],
                ["ซองปลอดภัย UF / เกินซองที่นาที", f"{fp.get('safe_uf_ml') or '-'} mL / {rp.get('envelope_breach_min', '-')}"]]
        t = Table([[Paragraph(_esc(a), st["cell"]), Paragraph(_esc(b), st["cell"])] for a, b in rows], colWidths=[62 * mm, 110 * mm])
        t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.3, colors.lightgrey), ("BACKGROUND", (0, 0), (0, -1), colors.whitesmoke)]))
        el.append(t)
        if rp.get("factors_at_high"):
            el.append(Paragraph("ปัจจัย ณ จุดเตือน: " + _esc(" · ".join(rp["factors_at_high"])), st["small"]))
    cfs = S.get("counterfactuals") or []
    if cfs:
        el.append(Paragraph("\"ถ้า…\" — ทางเลือกที่ระบบประมาณจากข้อมูลของผู้ป่วยเอง (ไม่ใช่คำสั่ง)", st["h2"]))
        for c in cfs:
            el.append(Paragraph(f"<b>{_esc(c.get('what'))}</b> — {_esc(c.get('text'))} <font color='#666666'>(ที่มา: {_esc(c.get('basis'))})</font>", st["base"]))
    bb = S.get("blackbox") or {}
    if bb.get("facts"):
        el.append(Paragraph("ข้อเท็จจริงของรอบ (Black Box)", st["h2"]))
        for f in bb["facts"][:12]:
            el.append(Paragraph("• " + _esc(f), st["base"]))
    if bb.get("hypotheses"):
        el.append(Paragraph("สมมติฐานจากกติกา: " + _esc(" / ".join(bb["hypotheses"][:5])), st["small"]))
    ev = [e for e in (bb.get("events") or []) if e.get("kind") in ("start", "alert", "uf", "med", "order", "end") or (e.get("kind") == "vital" and (e.get("data") or {}).get("sbp") is not None)]
    if ev:
        el.append(Paragraph("ไทม์ไลน์ย่อ (เวลาไทย)", st["h2"]))
        data = [[Paragraph(_esc(e["t"]), st["cell"]), Paragraph(_esc(e["kind"]), st["cell"]), Paragraph(_esc(e["text"]), st["cell"])] for e in ev[:40]]
        t = Table(data, colWidths=[16 * mm, 20 * mm, 136 * mm])
        t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.2, colors.lightgrey)]))
        el.append(t)
    ctx = S.get("context") or {}
    bits = []
    if ctx.get("shadow"):
        bits.append("หมอเงา: " + "; ".join(f"{x.get('text')} ({x.get('status')})" for x in ctx["shadow"][:4]))
    if ctx.get("proposals"):
        bits.append("ข้อเสนอ Autopilot: " + "; ".join(f"{p.get('kind')} {p.get('action')} → {p.get('status')}" for p in ctx["proposals"][:5]))
    if ctx.get("labs_latest"):
        LB = {"hb": "Hb", "k": "K", "albumin": "Alb", "phos": "P", "ca": "Ca", "pth": "PTH", "ktv": "Kt/V"}
        bits.append("แล็บล่าสุด: " + " · ".join(f"{LB[k]} {v['v']:g} ({str(v['date'])[8:10]}/{str(v['date'])[5:7]})" for k, v in ctx["labs_latest"].items() if v.get("v") is not None))
    elif ctx.get("labs"):
        l0 = ctx["labs"][0]
        _v = lambda x: "-" if x is None else x  # noqa: E731
        bits.append(f"แล็บล่าสุด {str(l0.get('date') or '')[:10]}: Hb {_v(l0.get('hb'))} K {_v(l0.get('k'))} Alb {_v(l0.get('albumin'))} P {_v(l0.get('phos'))}")
    if S.get("interventions") is not None and S.get("kind") in ("idh", "bp_fall"):
        iv = S.get("interventions") or []
        bits.append("การดูแลรอบเหตุการณ์ (±15 นาที): " + ("; ".join(f"{x.get('t')} {x.get('text')}" for x in iv[:6]) if iv else "ไม่พบบันทึก — ถ้ามีการดูแลจริง ควรบันทึกใน flowsheet"))
    cov = ((S.get("replay") or {}).get("coverage") or {})
    if cov:
        bits.append(f"ความครอบคลุม vital: {cov.get('pct')}% ของช่วง 30 นาที · ช่องว่างยาวสุด {cov.get('max_gap_min')} นาที")
    if ctx.get("meds"):
        bits.append("ยา: " + ", ".join(f"{m.get('drug')} {m.get('dose') or ''}".strip() for m in ctx["meds"][:10]))
    if bits:
        el.append(Paragraph("สัญญาณ 30 วันก่อนเกิดเหตุ", st["h2"]))
        for b in bits:
            el.append(Paragraph(_esc(b), st["small"]))
    el.append(Paragraph("บันทึกของแพทย์", st["h2"]))
    el.append(Paragraph("สาเหตุราก: " + _esc(case.get("root_cause") or "—"), st["base"]))
    el.append(Paragraph("บทเรียน: " + _esc(case.get("lesson") or "—"), st["base"]))
    el.append(Spacer(1, 6))
    el.append(Paragraph("เอกสารนี้สร้างอัตโนมัติจากข้อมูลในระบบ HD Smart Monitoring เพื่อการทบทวนคุณภาพภายในหน่วย · ไม่ระบุชื่อบุคคลในทีม · การประมาณ \"ถ้า…\" ไม่ใช่คำแนะนำการรักษา", st["muted"]))
    doc.build(el)
    return buf.getvalue()


LESSON_SYSTEM = ("คุณเป็นเลขานุการที่ประชุม M&M ของหน่วยไตเทียม สรุป 'บทเรียน 3–5 ข้อ' ของเดือนจากรายการเหตุการณ์และบันทึกของแพทย์ที่ให้ "
                 "ภาษาไทย เป็นข้อ ๆ สั้น ๆ แต่ละข้อระบุ (ก) รูปแบบที่เห็นซ้ำ พร้อมจำนวน (ข) สิ่งที่จะเปลี่ยนในเชิงระบบ ไม่โทษบุคคล ไม่เอ่ยชื่อใคร "
                 "ห้ามอ้างตำรา ห้ามแต่งตัวเลข ถ้าข้อมูลน้อยให้บอกตรง ๆ")


def monthly_lessons(conn, month, post_fn=None, model=None):
    """month 'YYYY-MM' → AI ร่างบทเรียน (ไม่บันทึกเอง ให้แพทย์กดบันทึกจากหน้าเว็บ) → {"text", "n", "error"}"""
    from . import ai_text
    with conn.cursor() as cur:
        rows = _q(cur, """SELECT kind, severity, title, status, root_cause, lesson, summary->'replay'->>'lead_min' AS lead_min, event_at
                          FROM hd_mm_cases WHERE to_char(event_at, 'YYYY-MM') = %s ORDER BY event_at""", (month,))
    if not rows:
        return {"text": None, "n": 0, "error": "no_cases"}
    lines = []
    for kind, sev, title, status, rc, lesson, lead, when in rows:
        lines.append(f"- {str(when)[:10]} | {KIND_TH.get(kind, kind)} | {sev} | {title} | Twin ล่วงหน้า {lead or '-'} นาที | สถานะ {status}"
                     + (f" | root cause: {rc}" if rc else "") + (f" | บทเรียนที่แพทย์บันทึก: {lesson}" if lesson else ""))
    prompt = f"เดือน {month} — เหตุการณ์ {len(rows)} รายการ:\n" + "\n".join(lines) + "\n\nสรุปบทเรียนของเดือนนี้:"
    txt, err = ai_text.ask(prompt, system=LESSON_SYSTEM, model=model, max_tokens=900, post_fn=post_fn)
    if err or not txt:
        return {"text": None, "n": len(rows), "error": err or "empty"}
    return {"text": txt.strip()[:4000], "n": len(rows), "error": None}


LESSONS_SQL = """
CREATE TABLE IF NOT EXISTS hd_mm_monthly (
    id SERIAL PRIMARY KEY,
    month VARCHAR(7) UNIQUE NOT NULL,
    lessons TEXT,
    approved_by VARCHAR(100),
    approved_at TIMESTAMP,
    n_cases INTEGER,
    created_at TIMESTAMP DEFAULT NOW()
)"""


def save_monthly(conn, month, text, who, n_cases=None):
    with conn.cursor() as cur:
        cur.execute(LESSONS_SQL)
        cur.execute("""INSERT INTO hd_mm_monthly (month, lessons, approved_by, approved_at, n_cases) VALUES (%s,%s,%s,NOW(),%s)
                       ON CONFLICT (month) DO UPDATE SET lessons = EXCLUDED.lessons, approved_by = EXCLUDED.approved_by, approved_at = NOW(), n_cases = EXCLUDED.n_cases""",
                    (month, (text or "")[:6000], (who or "")[:100], n_cases))
    conn.commit()
    return True


def list_monthly(conn):
    with conn.cursor() as cur:
        try:
            cur.execute(LESSONS_SQL)
        except Exception:
            pass
        rows = _q(cur, "SELECT month, lessons, approved_by, approved_at, n_cases FROM hd_mm_monthly ORDER BY month DESC LIMIT 12")
    return [{"month": r[0], "lessons": r[1], "approved_by": r[2], "approved_at": _iso(r[3]), "n_cases": r[4]} for r in rows]
