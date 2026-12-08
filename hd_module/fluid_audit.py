"""8 ธ.ค. 2569 — วิเคราะห์สาเหตุน้ำ/Dry weight รายคน + ตัวชี้วัด 4 ตัว (อ่านอย่างเดียว)

แพทย์อนุมัติ 8 ธ.ค. 2569 ("อนุมัติให้ทำทั้ง 4 ขั้น") — ขั้น 1: แยกสาเหตุก่อนลงมือแก้

ตอบคำถาม: ผู้ป่วยแต่ละคนที่เป้า UF เกินเพดานบ่อย เป็นเพราะอะไร
    gain       น้ำหนักขึ้นระหว่างรอบสูงจริง (ค่ากลาง > เกณฑ์ % ของ DW)
    dw_low     DW อาจต่ำไป — มีความดันตก/ตะคริวบ่อย ทั้งที่น้ำหนักขึ้นไม่มาก
    dw_high    DW อาจสูงไป — ถึง DW ได้โดยไม่มีอาการ แต่ความดันก่อนฟอกยังสูง
    time       เวลาฟอกสั้นเมื่อเทียบกับน้ำที่ต้องดึง — น้ำหนักขึ้นไม่เกินเกณฑ์ แต่อัตราตามแผนเกินเพดาน
    carry      น้ำค้างสะสม — หลังฟอกสูงกว่า DW เป็นประจำ
    ok / nodata
ทุกอย่างเป็น "ข้อสังเกตจากข้อมูล" — ระบบไม่แก้ DW / เป้า UF / ใบสั่งฟอก และไม่ส่ง LINE
ไม่มีคำสั่งเขียนฐานข้อมูลในไฟล์นี้
"""
import logging
import math
from datetime import datetime, timedelta, timezone
from statistics import median

logger = logging.getLogger(__name__)

DEFAULTS = {"uf_rate_max": 13.0, "audit_idwg_pct": 4.0, "audit_sym_frac": 0.34, "audit_carry_kg": 0.5,
            "audit_pre_sbp": 160.0, "audit_min_sessions": 3}
GROUP_TH = {"gain": "น้ำหนักขึ้นระหว่างรอบสูง", "dw_low": "DW อาจต่ำไป", "dw_high": "DW อาจสูงไป",
            "time": "เวลาฟอกสั้นเทียบกับน้ำที่ต้องดึง", "carry": "น้ำค้างสะสม (หลังฟอกไม่ถึง DW)",
            "ok": "อยู่ในเกณฑ์", "nodata": "ข้อมูลยังไม่พอ"}
GROUP_ORDER = ["gain", "dw_low", "carry", "time", "dw_high", "ok", "nodata"]


def _thai_today():
    return (datetime.now(timezone.utc) + timedelta(hours=7)).date()


def _f(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _goal_ml(v):
    g = _f(v)
    if not g or g <= 0:
        return None
    return g * 1000.0 if g < 20 else g          # กันกรณีบันทึกเป็นลิตร


def _med(vals):
    vals = [v for v in vals if v is not None]
    return round(median(vals), 2) if vals else None


def classify(sessions, dry_weight, hours=4.0, limits=None):
    """sessions: [{"idwg", "post_weight", "uf_goal", "actual_uf", "idh", "cramp", "pre_sbp", "gap_days"}] (เก่า→ใหม่)
    → dict: groups (เรียงตามความสำคัญ), primary, ตัวเลขประกอบ, suggestions (ข้อความไทย)  · ฟังก์ชันบริสุทธิ์"""
    lim = dict(DEFAULTS, **(limits or {}))
    dw, h = _f(dry_weight), (_f(hours) or 4.0)
    h = h if 2.0 <= h <= 6.0 else 4.0
    n = len(sessions or [])
    out = {"n": n, "dw": dw, "hours": h, "groups": [], "primary": "nodata", "suggestions": []}
    if not dw or not (20 <= dw <= 250) or n < int(lim["audit_min_sessions"]):
        out["groups"] = ["nodata"]
        return out
    mx = float(lim["uf_rate_max"])
    idwg = [s["idwg"] for s in sessions if s.get("idwg") is not None and 0 < s["idwg"] <= 8]
    idwg_pct = [round(g / dw * 100, 2) for g in idwg]
    rates = [round(_goal_ml(s.get("uf_goal")) / dw / h, 1) for s in sessions if _goal_ml(s.get("uf_goal"))]
    miss = [round(_f(s["post_weight"]) - dw, 2) for s in sessions if _f(s.get("post_weight"))]
    sym = sum(1 for s in sessions if s.get("idh") or s.get("cramp"))
    idh = sum(1 for s in sessions if s.get("idh"))
    pre_sbp = [_f(s.get("pre_sbp")) for s in sessions if _f(s.get("pre_sbp"))]
    pre_high = sum(1 for v in pre_sbp if v >= float(lim["audit_pre_sbp"]))
    lg = [s["idwg"] for s in sessions if s.get("idwg") is not None and 0 < s["idwg"] <= 8 and (s.get("gap_days") or 0) >= 3]
    sg = [s["idwg"] for s in sessions if s.get("idwg") is not None and 0 < s["idwg"] <= 8 and 0 < (s.get("gap_days") or 0) <= 2]
    m_idwg, m_pct, m_rate, m_miss = _med(idwg), _med(idwg_pct), _med(rates), _med(miss)
    over = sum(1 for r in rates if r > mx)
    reached = sum(1 for m in miss if m <= 0.3)
    out.update({"idwg_kg": m_idwg, "idwg_pct": m_pct, "plan_rate": m_rate, "over_ceiling": over, "n_rate": len(rates),
                "post_minus_dw": m_miss, "reached_dw": reached, "n_post": len(miss), "idh": idh, "symptom_sessions": sym,
                "pre_sbp_high": pre_high, "n_pre_sbp": len(pre_sbp),
                "idwg_long_gap": _med(lg), "idwg_short_gap": _med(sg)})
    if not idwg and not rates and not miss:
        out["groups"] = ["nodata"]
        return out
    groups, sugg = [], []
    high_gain = m_pct is not None and m_pct > float(lim["audit_idwg_pct"])
    sym_often = sym >= max(2, math.ceil(n * float(lim["audit_sym_frac"])))
    cap_kg = round(mx * dw * h / 1000.0, 1)                       # น้ำที่ดึงได้ต่อรอบที่เพดาน
    if high_gain:
        groups.append("gain")
        t = f"น้ำหนักขึ้นค่ากลาง {m_idwg:g} กก. ({m_pct:g}% ของ DW) — ดึงได้อย่างปลอดภัยรอบละไม่เกิน {cap_kg:g} กก. ใน {h:g} ชม."
        if out["idwg_long_gap"] and out["idwg_short_gap"] and out["idwg_long_gap"] - out["idwg_short_gap"] >= 0.5:
            t += f" · ช่วงเว้น 2 วันขึ้น {out['idwg_long_gap']:g} กก. เทียบกับเว้น 1 วัน {out['idwg_short_gap']:g} กก."
        sugg.append(t + " → เน้นจำกัดน้ำ/เกลือ และงบน้ำส่วนตัว")
        need_h = m_idwg * 1000.0 / dw / mx if m_idwg else None
        if need_h and need_h > h:
            sugg.append(f"ถ้าน้ำหนักขึ้นเท่าเดิม ต้องใช้เวลาฟอก {math.ceil(need_h * 4) / 4:g} ชม. จึงจะไม่เกินเพดาน")
    if sym_often and not high_gain:
        groups.append("dw_low")
        sugg.append(f"มีความดันตก/ตะคริว {sym}/{n} รอบ ทั้งที่น้ำหนักขึ้นไม่เกินเกณฑ์ → ทบทวนว่า DW ต่ำเกินไปหรือไม่")
    if m_miss is not None and m_miss >= float(lim["audit_carry_kg"]) and len(miss) >= 3:
        groups.append("carry")
        room = round(cap_kg - (m_idwg or 0), 1)
        if room >= 0.2:
            k = math.ceil(m_miss / room)
            plan = f"ถ้าน้ำหนักขึ้นเท่าเดิม ดึงเพิ่มได้รอบละ ≈ {room:g} กก. โดยไม่เกินเพดาน → ใช้ ≈ {k} รอบ"
        else:
            plan = "น้ำหนักขึ้นแต่ละรอบก็เต็มเพดานแล้ว → ต้องยืดเวลาหรือเพิ่มรอบฟอก จึงจะลดน้ำค้างได้"
        sugg.append(f"หลังฟอกสูงกว่า DW ค่ากลาง {m_miss:g} กก. (ถึง DW {reached}/{len(miss)} รอบ) · {plan}"
                    + (" · มีอาการระหว่างฟอกร่วมด้วย ควรทบทวน DW ก่อนเร่งดึง" if sym_often else ""))
    if not high_gain and m_rate is not None and m_rate > mx:
        groups.append("time")
        need_h = m_rate * h / mx
        sugg.append(f"อัตราตามแผนค่ากลาง {m_rate:g} mL/kg/ชม. ทั้งที่น้ำหนักขึ้นไม่เกินเกณฑ์ → เวลาฟอก {h:g} ชม. สั้นไปสำหรับเป้านี้ "
                    f"(ต้องใช้ ≈ {math.ceil(need_h * 4) / 4:g} ชม.) หรือเป้า UF สูงกว่าน้ำหนักที่ขึ้นจริง")
    if (not sym and len(miss) >= 3 and reached >= math.ceil(len(miss) * 0.7) and len(pre_sbp) >= 3
            and pre_high >= math.ceil(len(pre_sbp) * 0.5)):
        groups.append("dw_high")
        sugg.append(f"ถึง DW {reached}/{len(miss)} รอบโดยไม่มีอาการ แต่ความดันก่อนฟอก ≥ {lim['audit_pre_sbp']:g} ใน {pre_high}/{len(pre_sbp)} รอบ → ทบทวนว่า DW สูงเกินไปหรือไม่")
    if not groups:
        groups = ["ok"]
    groups.sort(key=GROUP_ORDER.index)
    out.update(groups=groups, primary=groups[0], suggestions=sugg)
    return out


def _collect(cur, since, lookback):
    """รอบที่จบแล้วของผู้ป่วย active ตั้งแต่ lookback (เพื่อหาน้ำหนักหลังฟอกรอบก่อน) → {pid: {...}}"""
    cur.execute("""
        SELECT s.id, s.patient_id, s.session_date, s.pre_weight, s.post_weight, s.uf_goal, s.actual_uf,
               LAG(s.post_weight) OVER w, LAG(s.session_date) OVER w,
               COALESCE(s.notes,'') || ' ' || COALESCE(s.pre_hd_note,'') || ' ' || COALESCE(s.post_symptoms,''),
               p.hn, p.patient_name, p.dry_weight,
               COALESCE((SELECT r.duration_hours FROM hd_prescriptions r WHERE r.patient_id = p.id AND r.is_active = TRUE
                         ORDER BY r.id DESC LIMIT 1), 4.0)
        FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
        WHERE p.is_active = TRUE AND s.status = 'completed' AND s.session_date >= %s
        WINDOW w AS (PARTITION BY s.patient_id ORDER BY s.session_date, s.id)
        ORDER BY s.patient_id, s.session_date, s.id""", (lookback,))
    rows = cur.fetchall()
    ids = [r[0] for r in rows if r[2] >= since]
    sbp, pre, txt, alerts = {}, {}, {}, set()
    if ids:
        cur.execute("""SELECT session_id, sbp, recorded_at, phase, COALESCE(symptoms,'') FROM hd_vital_signs
                       WHERE session_id = ANY(%s) ORDER BY session_id, recorded_at""", (ids,))
        for sid, v, _at, phase, sym in cur.fetchall():
            if v is not None:
                sbp.setdefault(sid, []).append(int(v))
                if phase == "pre" and sid not in pre:
                    pre[sid] = int(v)
            if sym:
                txt[sid] = txt.get(sid, "") + " " + sym
        cur.execute("""SELECT session_id, sbp, COALESCE(remark,'') FROM hd_flowsheet
                       WHERE session_id = ANY(%s) ORDER BY session_id, recorded_at""", (ids,))
        for sid, v, rem in cur.fetchall():
            if v is not None:
                sbp.setdefault(sid, []).append(int(v))
            if rem:
                txt[sid] = txt.get(sid, "") + " " + rem
        cur.execute("""SELECT DISTINCT session_id FROM hd_clinical_alerts
                       WHERE session_id = ANY(%s) AND alert_type IN ('idh','hypotension')""", (ids,))
        alerts = {r[0] for r in cur.fetchall()}
    pats = {}
    for sid, pid, sdate, prew, postw, goal, actual, prev_post, prev_date, note, hn, name, dw, hours in rows:
        if sdate < since:
            continue
        vs = sbp.get(sid) or []
        t = (str(note or "") + " " + txt.get(sid, "")).lower()
        idwg = None
        if _f(prew) and _f(prev_post):
            idwg = round(_f(prew) - _f(prev_post), 1)
        gap = (sdate - prev_date).days if prev_date else None
        P = pats.setdefault(pid, {"hn": hn, "name": name, "dw": _f(dw), "hours": _f(hours) or 4.0, "sessions": []})
        P["sessions"].append({"date": sdate, "idwg": idwg, "pre_weight": _f(prew), "post_weight": _f(postw), "uf_goal": _f(goal),
                              "actual_uf": _f(actual), "gap_days": gap,
                              "idh": sid in alerts or (len(vs) >= 2 and (min(vs) < 90 or vs[0] - min(vs) >= 30)),
                              "cramp": any(w in t for w in ("ตะคริว", "cramp")),
                              "pre_sbp": pre.get(sid) or (vs[0] if vs else None)})
    return pats


def kpis(pats, limits=None):
    """ตัวชี้วัด 4 ตัว ทั้งช่วง + แยกรายสัปดาห์ (จันทร์เริ่มสัปดาห์) — ใช้ติดตามผลทุกเดือน"""
    lim = dict(DEFAULTS, **(limits or {}))
    mx = float(lim["uf_rate_max"])

    def blank():
        return {"sessions": 0, "rate_n": 0, "rate_over": 0, "idwg_n": 0, "idwg_pct_sum": 0.0, "idh": 0, "post_n": 0, "reached": 0}

    def fin(a):
        return {"sessions": a["sessions"],
                "over_ceiling_pct": round(a["rate_over"] / a["rate_n"] * 100, 1) if a["rate_n"] else None,
                "idwg_pct_mean": round(a["idwg_pct_sum"] / a["idwg_n"], 2) if a["idwg_n"] else None,
                "idh_pct": round(a["idh"] / a["sessions"] * 100, 1) if a["sessions"] else None,
                "reached_dw_pct": round(a["reached"] / a["post_n"] * 100, 1) if a["post_n"] else None,
                "n_rate": a["rate_n"], "n_idwg": a["idwg_n"], "n_post": a["post_n"]}
    tot, weeks = blank(), {}
    for P in pats.values():
        dw, h = P["dw"], P["hours"] if 2.0 <= (P["hours"] or 0) <= 6.0 else 4.0
        if not dw or not (20 <= dw <= 250):
            continue
        for s in P["sessions"]:
            wk = (s["date"] - timedelta(days=s["date"].weekday())).isoformat()
            for a in (tot, weeks.setdefault(wk, blank())):
                a["sessions"] += 1
                g = _goal_ml(s.get("uf_goal"))
                if g:
                    a["rate_n"] += 1
                    a["rate_over"] += 1 if g / dw / h > mx else 0
                if s.get("idwg") is not None and 0 < s["idwg"] <= 8:
                    a["idwg_n"] += 1
                    a["idwg_pct_sum"] += s["idwg"] / dw * 100
                a["idh"] += 1 if s.get("idh") else 0
                if s.get("post_weight"):
                    a["post_n"] += 1
                    a["reached"] += 1 if s["post_weight"] - dw <= 0.3 else 0
    return {"total": fin(tot), "weeks": [dict(fin(weeks[w]), week_start=w) for w in sorted(weeks)]}


def audit(conn, days=21, limits=None, today=None):
    """→ {"patients": [...], "groups": {...}, "kpi": {...}} · transaction อ่านอย่างเดียว แล้ว rollback"""
    lim = dict(DEFAULTS, **(limits or {}))
    days = max(7, min(int(days or 21), 120))
    today = today or _thai_today()
    since = today - timedelta(days=days)
    try:
        with conn.cursor() as cur:
            try:
                cur.execute("SET TRANSACTION READ ONLY")
            except Exception as e:  # noqa: BLE001
                conn.rollback()
                logger.info("fluid audit: read-only not set: %s", type(e).__name__)
            pats = _collect(cur, since, since - timedelta(days=10))
    finally:
        try:
            conn.rollback()
        except Exception:
            pass
    out, counts, multi = [], {}, 0
    for P in pats.values():
        c = classify(P["sessions"], P["dw"], P["hours"], lim)
        c.update(hn=P["hn"], name=P["name"], groups_th=[GROUP_TH[g] for g in c["groups"]], primary_th=GROUP_TH[c["primary"]])
        for g in c["groups"]:
            counts[g] = counts.get(g, 0) + 1
        multi += 1 if len([g for g in c["groups"] if g not in ("ok", "nodata")]) > 1 else 0
        out.append(c)
    out.sort(key=lambda c: (GROUP_ORDER.index(c["primary"]), -(c.get("over_ceiling") or 0), -(c.get("idwg_pct") or 0)))
    return {"days": days, "since": since.isoformat(), "until": today.isoformat(), "patients": out,
            "groups": {g: counts.get(g, 0) for g in GROUP_ORDER}, "groups_th": GROUP_TH, "multi_cause": multi,
            "kpi": kpis(pats, lim), "limits": {k: lim[k] for k in DEFAULTS}, "read_only": True}


def patient_note(c):
    """ข้อความสรุปสั้นสำหรับพิมพ์/อ่านให้ผู้ป่วยและญาติฟัง (เจ้าหน้าที่เป็นผู้ใช้ — ระบบไม่ส่งเอง) · ภาษาง่าย ไม่มีผลเลือด"""
    if not c or c.get("primary") == "nodata" or not c.get("dw"):
        return ""
    L = [f"สรุปเรื่องน้ำหนักของคุณ ({c['n']} รอบฟอกล่าสุด)"]
    if c.get("idwg_kg") is not None:
        L.append(f"• น้ำหนักขึ้นระหว่างรอบฟอกโดยทั่วไป {c['idwg_kg']:g} กก.")
    cap = round(DEFAULTS["uf_rate_max"] * c["dw"] * c["hours"] / 1000.0, 1)
    L.append(f"• เครื่องดึงน้ำได้อย่างปลอดภัยรอบละไม่เกินประมาณ {cap:g} กก. ถ้าขึ้นมากกว่านี้ อาจเป็นตะคริว ความดันตก หรือดึงน้ำออกไม่หมด")
    if c.get("idwg_long_gap") and c.get("idwg_short_gap") and c["idwg_long_gap"] - c["idwg_short_gap"] >= 0.5:
        L.append(f"• ช่วงที่เว้นฟอก 2 วัน น้ำหนักขึ้นมากกว่าปกติ ({c['idwg_long_gap']:g} กก.) ช่วงนั้นควรระวังน้ำและอาหารเค็มเป็นพิเศษ")
    if c.get("n_post"):
        L.append(f"• หลังฟอกลงถึงน้ำหนักเป้าหมาย {c['reached_dw']} จาก {c['n_post']} รอบ")
    L.append("• ชั่งน้ำหนักที่บ้านทุกเช้า แล้วพิมพ์ \"น้ำหนัก\" ตามด้วยตัวเลข ส่งมาทาง LINE ของคลินิกได้")
    L.append("หากมีอาการเหนื่อย นอนราบไม่ได้ หรือบวมมาก ให้ติดต่อคลินิกทันที")
    return "\n".join(L)
