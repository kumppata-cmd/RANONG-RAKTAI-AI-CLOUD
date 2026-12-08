"""8 ธ.ค. 2569 — วิเคราะห์สาเหตุน้ำ/Dry weight รายคน + ตัวชี้วัด (อ่านอย่างเดียว)

แพทย์อนุมัติ 8 ธ.ค. 2569 ("อนุมัติให้ทำทั้ง 4 ขั้น") — ขั้น 1: แยกสาเหตุก่อนลงมือแก้
ปรับ 8 ธ.ค. 2569 ค่ำ (แพทย์อนุมัติ "ใช้หลาย parameter ช่วยกัน"): ประเมิน DW จาก "หลักฐานหลายแหล่ง" แทนเกณฑ์ความดันอย่างเดียว

กลุ่มจากน้ำหนักโดยตรง (เหมือนเดิม)
    gain       น้ำหนักขึ้นระหว่างรอบสูงจริง (ค่ากลาง > เกณฑ์ % ของ DW)
    carry      น้ำค้างสะสม — หลังฟอกสูงกว่า DW เป็นประจำ
    time       เวลาฟอกสั้นเมื่อเทียบกับน้ำที่ต้องดึง
กลุ่มจากหลักฐานหลายแหล่ง (5 แหล่ง: nurse = ช่องติ๊ก Work Sheet/บันทึกพยาบาล · bp = ค่าความดัน · weight = น้ำหนัก · uf = ผล UF · bcm = ผล BCM)
    dw_low     DW อาจต่ำไป        ← พยาบาลติ๊กความดันตก/ตะคริว · SBP ต่ำสุด < 90 · SBP หลังฟอก < 100 · ต้องแก้ไข (Trendelenburg/ลด UFR/hypertonic) · ดึงน้ำไม่ถึงเป้า · BCM น้ำขาด
    dw_high    ยังมีน้ำเกิน/DW อาจสูงไป ← พยาบาลติ๊กบวม/หอบ/นอนราบไม่ได้/crepitation/เส้นเลือดคอโป่ง · SBP ก่อน/หลังฟอก ≥ 160 · หลังฟอกสูงกว่า DW · BCM น้ำเกิน
    conflict   ข้อมูลขัดกัน — มีหลักฐานทั้งสองทางในระดับเท่ากัน ระบบไม่สรุปให้
    ระดับ: likely = ≥ 2 แหล่งชี้ทางเดียวกัน · watch = แหล่งเดียว   (หลักฐาน 1 ข้อ = เกิด ≥ 2 รอบ)
    ผู้ป่วยกลุ่ม gain: แสดงหลักฐานครบ แต่ไม่จัดเข้ากลุ่ม DW (อาการอาจมาจากการดึงน้ำมาก)
ทุกอย่างเป็น "ข้อสังเกตจากข้อมูล" — ระบบไม่แก้ DW / เป้า UF / ใบสั่งฟอก และไม่ส่ง LINE
ไม่มีคำสั่งเขียนฐานข้อมูลในไฟล์นี้
"""
import logging
import math
from datetime import datetime, timedelta, timezone
from statistics import median

logger = logging.getLogger(__name__)

DEFAULTS = {"uf_rate_max": 13.0, "audit_idwg_pct": 4.0, "audit_carry_kg": 0.5,
            "audit_pre_sbp": 160.0, "audit_min_sessions": 3, "audit_min_events": 2,
            "audit_nadir_sbp": 90.0, "audit_post_sbp_low": 100.0, "audit_bcm_max_days": 180}
GROUP_TH = {"gain": "น้ำหนักขึ้นระหว่างรอบสูง", "dw_low": "DW อาจต่ำไป", "dw_high": "ยังมีน้ำเกิน / DW อาจสูงไป",
            "conflict": "ข้อมูลขัดกัน (ให้แพทย์ดูเอง)", "time": "เวลาฟอกสั้นเทียบกับน้ำที่ต้องดึง",
            "carry": "น้ำค้างสะสม (หลังฟอกไม่ถึง DW)", "ok": "อยู่ในเกณฑ์", "nodata": "ข้อมูลยังไม่พอ"}
GROUP_ORDER = ["gain", "dw_low", "conflict", "dw_high", "carry", "time", "ok", "nodata"]
LEVEL_TH = {"likely": "น่าจะใช่", "watch": "ควรสังเกต"}
SOURCE_TH = {"nurse": "บันทึกพยาบาล", "bp": "ค่าความดัน", "weight": "น้ำหนัก", "uf": "ผล UF", "bcm": "ผล BCM"}
WS_COLS = ("comp_hypotension", "comp_muscle_cramp", "assess_edema", "assess_dyspnea", "assess_orthopnea",
           "assess_crepitation", "assess_jvp_engorged", "nm_trendelenburg", "nm_decrease_ufr", "nm_hypertonic")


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


def _evidence(sessions, dw, bcm, lim):
    """→ (low, high): รายการหลักฐาน [{"key","text","k","n","source"}] ของแต่ละทาง · หลักฐาน 1 ข้อ = เกิด ≥ audit_min_events รอบ"""
    need = int(lim["audit_min_events"])
    n = len(sessions)

    def cnt(pred, base=None):
        pool = [s for s in sessions if (base(s) if base else True)]
        return sum(1 for s in pool if pred(s)), len(pool)

    def has_ws(s):
        return bool(s.get("ws"))

    low, high = [], []

    def add(side, key, text, k, m, source, ok=None):
        if (ok if ok is not None else k >= need):
            side.append({"key": key, "text": f"{text} {k}/{m} รอบ", "k": k, "n": m, "source": source})
    k, m = cnt(lambda s: s.get("ws_hypo"), has_ws)
    add(low, "ws_hypo", "พยาบาลติ๊กความดันตก", k, m, "nurse")
    k, m = cnt(lambda s: s.get("ws_cramp") or s.get("cramp"))
    add(low, "cramp", "ตะคริว (ติ๊ก/บันทึก)", k, m, "nurse")
    k, m = cnt(lambda s: s.get("ws_rescue"), has_ws)
    add(low, "rescue", "ต้องแก้ไขระหว่างฟอก (Trendelenburg / ลด UFR / hypertonic)", k, m, "nurse")
    k, m = cnt(lambda s: s["nadir_sbp"] < lim["audit_nadir_sbp"], lambda s: s.get("nadir_sbp") is not None)
    add(low, "nadir", f"SBP ต่ำสุดระหว่างฟอก < {lim['audit_nadir_sbp']:g}", k, m, "bp")
    k, m = cnt(lambda s: s["post_sbp"] < lim["audit_post_sbp_low"], lambda s: s.get("post_sbp") is not None)
    add(low, "post_low", f"SBP หลังฟอก < {lim['audit_post_sbp_low']:g}", k, m, "bp")
    k, m = cnt(lambda s: s.get("uf_short"), lambda s: s.get("uf_short") is not None)
    add(low, "uf_short", "ดึงน้ำได้ไม่ถึง 85% ของเป้า", k, m, "uf")
    k, m = cnt(lambda s: s.get("ws_edema"), has_ws)
    add(high, "edema", "พยาบาลติ๊กบวม", k, m, "nurse")
    k, m = cnt(lambda s: s.get("ws_resp"), has_ws)
    add(high, "resp", "พยาบาลติ๊กหอบ / นอนราบไม่ได้", k, m, "nurse")
    k, m = cnt(lambda s: s.get("ws_lung"), has_ws)
    add(high, "lung", "พยาบาลติ๊ก crepitation / เส้นเลือดคอโป่ง", k, m, "nurse")
    hi = float(lim["audit_pre_sbp"])
    k, m = cnt(lambda s: s["pre_sbp"] >= hi, lambda s: s.get("pre_sbp") is not None)
    add(high, "pre_high", f"SBP ก่อนฟอก ≥ {hi:g}", k, m, "bp", ok=(m >= 3 and k >= math.ceil(m * 0.5)))
    k, m = cnt(lambda s: s["post_sbp"] >= hi, lambda s: s.get("post_sbp") is not None)
    add(high, "post_high", f"SBP หลังฟอก ≥ {hi:g}", k, m, "bp", ok=(m >= 3 and k >= math.ceil(m * 0.5)))
    miss = [round(s["post_weight"] - dw, 2) for s in sessions if s.get("post_weight")]
    if len(miss) >= 3 and median(miss) >= float(lim["audit_carry_kg"]):
        k = sum(1 for x in miss if x > 0.3)
        high.append({"key": "above_dw", "text": f"หลังฟอกสูงกว่า DW {k}/{len(miss)} รอบ (ค่ากลาง +{median(miss):.1f} กก.)", "k": k, "n": len(miss), "source": "weight"})
    if bcm and bcm.get("flags"):
        when = f"OH {bcm.get('oh'):+g} L · {bcm.get('days_ago')} วันก่อน" if bcm.get("oh") is not None else ""
        if "under" in bcm["flags"]:
            low.append({"key": "bcm_under", "text": f"ผล BCM: น้ำขาด ({when})", "k": 1, "n": 1, "source": "bcm"})
        elif "over_severe" in bcm["flags"] or "over" in bcm["flags"]:
            high.append({"key": "bcm_over", "text": f"ผล BCM: น้ำเกิน{'มาก' if 'over_severe' in bcm['flags'] else ''} ({when})", "k": 1, "n": 1, "source": "bcm"})
    _ = n
    return low, high


def _level(ev):
    src = {e["source"] for e in ev}
    return "likely" if len(src) >= 2 else ("watch" if src else None)


def classify(sessions, dry_weight, hours=4.0, limits=None, bcm=None):
    """sessions (เก่า→ใหม่): [{"idwg","post_weight","uf_goal","actual_uf","gap_days","pre_sbp","post_sbp","nadir_sbp","cramp",
                              "uf_short","ws","ws_hypo","ws_cramp","ws_edema","ws_resp","ws_lung","ws_rescue"}]
    bcm: {"flags": [...], "oh", "days_ago"} | None
    → dict: groups, primary, levels, evidence_low/high, ตัวเลขประกอบ, suggestions · ฟังก์ชันบริสุทธิ์"""
    lim = dict(DEFAULTS, **(limits or {}))
    dw, h = _f(dry_weight), (_f(hours) or 4.0)
    h = h if 2.0 <= h <= 6.0 else 4.0
    n = len(sessions or [])
    out = {"n": n, "dw": dw, "hours": h, "groups": [], "primary": "nodata", "suggestions": [], "levels": {},
           "evidence_low": [], "evidence_high": [], "sources_low": [], "sources_high": []}
    if not dw or not (20 <= dw <= 250) or n < int(lim["audit_min_sessions"]):
        out["groups"] = ["nodata"]
        return out
    mx = float(lim["uf_rate_max"])
    idwg = [s["idwg"] for s in sessions if s.get("idwg") is not None and 0 < s["idwg"] <= 8]
    idwg_pct = [round(g / dw * 100, 2) for g in idwg]
    rates = [round(_goal_ml(s.get("uf_goal")) / dw / h, 1) for s in sessions if _goal_ml(s.get("uf_goal"))]
    miss = [round(_f(s["post_weight"]) - dw, 2) for s in sessions if _f(s.get("post_weight"))]
    lg = [s["idwg"] for s in sessions if s.get("idwg") is not None and 0 < s["idwg"] <= 8 and (s.get("gap_days") or 0) >= 3]
    sg = [s["idwg"] for s in sessions if s.get("idwg") is not None and 0 < s["idwg"] <= 8 and 0 < (s.get("gap_days") or 0) <= 2]
    m_idwg, m_pct, m_rate, m_miss = _med(idwg), _med(idwg_pct), _med(rates), _med(miss)
    over = sum(1 for r in rates if r > mx)
    reached = sum(1 for m in miss if m <= 0.3)
    ws_n = sum(1 for s in sessions if s.get("ws"))
    idh_nurse = sum(1 for s in sessions if s.get("ws_hypo"))
    idh_sbp = sum(1 for s in sessions if s.get("nadir_sbp") is not None and s["nadir_sbp"] < lim["audit_nadir_sbp"])
    out.update({"idwg_kg": m_idwg, "idwg_pct": m_pct, "plan_rate": m_rate, "over_ceiling": over, "n_rate": len(rates),
                "post_minus_dw": m_miss, "reached_dw": reached, "n_post": len(miss),
                "idh_nurse": idh_nurse, "idh_sbp": idh_sbp, "n_ws": ws_n,
                "idwg_long_gap": _med(lg), "idwg_short_gap": _med(sg)})
    low, high = _evidence(sessions, dw, bcm, lim)
    lv_low, lv_high = _level(low), _level(high)
    out.update(evidence_low=low, evidence_high=high, sources_low=sorted({e["source"] for e in low}),
               sources_high=sorted({e["source"] for e in high}))
    if not idwg and not rates and not miss and not low and not high:
        out["groups"] = ["nodata"]
        return out
    groups, sugg, levels = [], [], {}
    high_gain = m_pct is not None and m_pct > float(lim["audit_idwg_pct"])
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
        if low:
            sugg.append("มีอาการ/ความดันต่ำระหว่างฟอกร่วมด้วย — อาจมาจากการดึงน้ำมาก จึงยังไม่จัดเข้ากลุ่ม DW (ดูหลักฐานประกอบ)")
    else:
        if lv_low and lv_high and lv_low == lv_high:
            groups.append("conflict")
            levels["conflict"] = lv_low
            sugg.append("มีหลักฐานทั้งทาง DW ต่ำไปและทางน้ำเกิน ในระดับเท่ากัน — ระบบไม่สรุปให้ ควรตรวจร่างกาย/ดูผล BCM ประกอบ")
        elif lv_low and (not lv_high or lv_low == "likely"):
            groups.append("dw_low")
            levels["dw_low"] = lv_low
            sugg.append(f"หลักฐานจาก {len(out['sources_low'])} แหล่ง ({', '.join(SOURCE_TH[x] for x in out['sources_low'])}) ชี้ว่า DW อาจต่ำไป → ทบทวน DW"
                        + (" · มีสัญญาณน้ำเกินจากอีก 1 แหล่งด้วย" if lv_high else ""))
        elif lv_high:
            groups.append("dw_high")
            levels["dw_high"] = lv_high
            sugg.append(f"หลักฐานจาก {len(out['sources_high'])} แหล่ง ({', '.join(SOURCE_TH[x] for x in out['sources_high'])}) ชี้ว่ายังมีน้ำเกินหรือ DW อาจสูงไป → ทบทวน DW"
                        + (" · มีสัญญาณ DW ต่ำไปจากอีก 1 แหล่งด้วย" if lv_low else ""))
    if m_miss is not None and m_miss >= float(lim["audit_carry_kg"]) and len(miss) >= 3:
        groups.append("carry")
        room = round(cap_kg - (m_idwg or 0), 1)
        if room >= 0.2:
            k = math.ceil(m_miss / room)
            plan = f"ถ้าน้ำหนักขึ้นเท่าเดิม ดึงเพิ่มได้รอบละ ≈ {room:g} กก. โดยไม่เกินเพดาน → ใช้ ≈ {k} รอบ"
        else:
            plan = "น้ำหนักขึ้นแต่ละรอบก็เต็มเพดานแล้ว → ต้องยืดเวลาหรือเพิ่มรอบฟอก จึงจะลดน้ำค้างได้"
        sugg.append(f"หลังฟอกสูงกว่า DW ค่ากลาง {m_miss:g} กก. (ถึง DW {reached}/{len(miss)} รอบ) · {plan}"
                    + (" · มีอาการ/ความดันต่ำระหว่างฟอกร่วมด้วย ควรทบทวน DW ก่อนเร่งดึง" if low else ""))
    if not high_gain and m_rate is not None and m_rate > mx:
        groups.append("time")
        need_h = m_rate * h / mx
        sugg.append(f"อัตราตามแผนค่ากลาง {m_rate:g} mL/kg/ชม. ทั้งที่น้ำหนักขึ้นไม่เกินเกณฑ์ → เวลาฟอก {h:g} ชม. สั้นไปสำหรับเป้านี้ "
                    f"(ต้องใช้ ≈ {math.ceil(need_h * 4) / 4:g} ชม.) หรือเป้า UF สูงกว่าน้ำหนักที่ขึ้นจริง")
    if not groups:
        groups = ["ok"]
    groups.sort(key=GROUP_ORDER.index)
    out.update(groups=groups, primary=groups[0], suggestions=sugg, levels=levels)
    return out


def _collect(cur, since, lookback, lim):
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
    pids = sorted({r[1] for r in rows if r[2] >= since})
    sbp, pre, post, txt, ws, bcm = {}, {}, {}, {}, {}, {}
    if ids:
        cur.execute("""SELECT session_id, sbp, recorded_at, phase, COALESCE(symptoms,'') FROM hd_vital_signs
                       WHERE session_id = ANY(%s) ORDER BY session_id, recorded_at""", (ids,))
        for sid, v, _at, phase, sym in cur.fetchall():
            if v is not None:
                sbp.setdefault(sid, []).append(int(v))
                if phase == "pre" and sid not in pre:
                    pre[sid] = int(v)
                if phase == "post":
                    post[sid] = int(v)
            if sym:
                txt[sid] = txt.get(sid, "") + " " + sym
        cur.execute("""SELECT session_id, sbp, COALESCE(remark,'') FROM hd_flowsheet
                       WHERE session_id = ANY(%s) ORDER BY session_id, recorded_at""", (ids,))
        for sid, v, rem in cur.fetchall():
            if v is not None:
                sbp.setdefault(sid, []).append(int(v))
            if rem:
                txt[sid] = txt.get(sid, "") + " " + rem
        # ช่องติ๊กใน Work Sheet (พยาบาลบันทึกเอง) — ตาราง/คอลัมน์ไม่มี = ข้ามแหล่งนี้ ไม่ล้มทั้งรายงาน
        cur.execute("SAVEPOINT fa_ws")
        try:
            cur.execute(f"SELECT session_id, {', '.join('COALESCE(' + c + ', FALSE)' for c in WS_COLS)} "
                        "FROM hd_worksheet_data WHERE session_id = ANY(%s)", (ids,))
            for r in cur.fetchall():
                d = dict(zip(WS_COLS, r[1:]))
                ws[r[0]] = {"ws": True, "ws_hypo": bool(d["comp_hypotension"]), "ws_cramp": bool(d["comp_muscle_cramp"]),
                            "ws_edema": bool(d["assess_edema"]), "ws_resp": bool(d["assess_dyspnea"] or d["assess_orthopnea"]),
                            "ws_lung": bool(d["assess_crepitation"] or d["assess_jvp_engorged"]),
                            "ws_rescue": bool(d["nm_trendelenburg"] or d["nm_decrease_ufr"] or d["nm_hypertonic"])}
            cur.execute("RELEASE SAVEPOINT fa_ws")
        except Exception as e:  # noqa: BLE001
            cur.execute("ROLLBACK TO SAVEPOINT fa_ws")
            logger.info("fluid audit: worksheet unavailable: %s", type(e).__name__)
            ws = {}
    if pids:                                   # ผล BCM ล่าสุดต่อคน (ไม่เก่ากว่า audit_bcm_max_days)
        cur.execute("SAVEPOINT fa_bcm")
        try:
            from . import fluid_status as _fs
            cur.execute("""SELECT DISTINCT ON (patient_id) patient_id, assessed_at, oh_pre_l, rel_oh_pct FROM hd_fluid_assessments
                           WHERE patient_id = ANY(%s) ORDER BY patient_id, assessed_at DESC, id DESC""", (pids,))
            today = _thai_today()
            for pid, at, oh, rel in cur.fetchall():
                age = (today - at).days if at else None
                if age is None or age > int(lim["audit_bcm_max_days"]):
                    continue
                fl = [x for x in _fs.flags({"oh_pre_l": _f(oh), "rel_oh_pct": _f(rel), "lti": 99}, lim.get("bcm_limits")) if x in ("over_severe", "over", "under")]
                bcm[pid] = {"flags": fl, "oh": _f(oh), "days_ago": age}
            cur.execute("RELEASE SAVEPOINT fa_bcm")
        except Exception as e:  # noqa: BLE001
            cur.execute("ROLLBACK TO SAVEPOINT fa_bcm")
            logger.info("fluid audit: BCM unavailable: %s", type(e).__name__)
            bcm = {}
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
        g_ml, a_ml = _goal_ml(goal), _goal_ml(actual)
        P = pats.setdefault(pid, {"hn": hn, "name": name, "dw": _f(dw), "hours": _f(hours) or 4.0, "sessions": [], "bcm": bcm.get(pid)})
        w = ws.get(sid) or {}
        nadir = min(vs) if len(vs) >= 2 else None
        sess = {"date": sdate, "idwg": idwg, "pre_weight": _f(prew), "post_weight": _f(postw), "uf_goal": _f(goal),
                "actual_uf": _f(actual), "gap_days": gap, "nadir_sbp": nadir,
                "pre_sbp": pre.get(sid) or (vs[0] if vs else None),
                "post_sbp": post.get(sid) or (vs[-1] if len(vs) >= 2 else None),
                "cramp": any(x in t for x in ("ตะคริว", "cramp")),
                "uf_short": (a_ml < 0.85 * g_ml) if (g_ml and a_ml is not None and _f(actual) is not None) else None}
        sess.update(w)
        sess["idh"] = bool(w.get("ws_hypo")) or (nadir is not None and nadir < lim["audit_nadir_sbp"])
        P["sessions"].append(sess)
    return pats


def kpis(pats, limits=None):
    """ตัวชี้วัด ทั้งช่วง + แยกรายสัปดาห์ (จันทร์เริ่มสัปดาห์) — ความดันตกแสดง 2 ค่า: พยาบาลติ๊ก และ SBP ต่ำสุด < เกณฑ์ + จำนวนรอบที่สองแหล่งไม่ตรงกัน"""
    lim = dict(DEFAULTS, **(limits or {}))
    mx, nd = float(lim["uf_rate_max"]), float(lim["audit_nadir_sbp"])

    def blank():
        return {"sessions": 0, "rate_n": 0, "rate_over": 0, "idwg_n": 0, "idwg_pct_sum": 0.0, "post_n": 0, "reached": 0,
                "ws_n": 0, "ws_hypo": 0, "sbp_n": 0, "sbp_low": 0, "both_n": 0, "sbp_only": 0, "nurse_only": 0}

    def pct(a, b):
        return round(a / b * 100, 1) if b else None

    def fin(a):
        return {"sessions": a["sessions"], "over_ceiling_pct": pct(a["rate_over"], a["rate_n"]),
                "idwg_pct_mean": round(a["idwg_pct_sum"] / a["idwg_n"], 2) if a["idwg_n"] else None,
                "idh_nurse_pct": pct(a["ws_hypo"], a["ws_n"]), "idh_sbp_pct": pct(a["sbp_low"], a["sbp_n"]),
                "sbp_low_not_ticked": a["sbp_only"], "ticked_sbp_not_low": a["nurse_only"], "n_both": a["both_n"],
                "reached_dw_pct": pct(a["reached"], a["post_n"]),
                "n_rate": a["rate_n"], "n_idwg": a["idwg_n"], "n_post": a["post_n"], "n_ws": a["ws_n"], "n_sbp": a["sbp_n"]}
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
                low = s.get("nadir_sbp") is not None and s["nadir_sbp"] < nd
                if s.get("ws"):
                    a["ws_n"] += 1
                    a["ws_hypo"] += 1 if s.get("ws_hypo") else 0
                if s.get("nadir_sbp") is not None:
                    a["sbp_n"] += 1
                    a["sbp_low"] += 1 if low else 0
                if s.get("ws") and s.get("nadir_sbp") is not None:
                    a["both_n"] += 1
                    a["sbp_only"] += 1 if (low and not s.get("ws_hypo")) else 0
                    a["nurse_only"] += 1 if (s.get("ws_hypo") and not low) else 0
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
            pats = _collect(cur, since, since - timedelta(days=10), lim)
    finally:
        try:
            conn.rollback()
        except Exception:
            pass
    out, counts, multi, levels = [], {}, 0, {}
    for P in pats.values():
        c = classify(P["sessions"], P["dw"], P["hours"], lim, P.get("bcm"))
        c.update(hn=P["hn"], name=P["name"], groups_th=[GROUP_TH[g] for g in c["groups"]], primary_th=GROUP_TH[c["primary"]])
        for g, lv in c["levels"].items():
            levels.setdefault(g, {"likely": 0, "watch": 0})[lv] += 1
        for g in c["groups"]:
            counts[g] = counts.get(g, 0) + 1
        multi += 1 if len([g for g in c["groups"] if g not in ("ok", "nodata")]) > 1 else 0
        out.append(c)
    out.sort(key=lambda c: (GROUP_ORDER.index(c["primary"]), 0 if "likely" in c["levels"].values() else 1,
                            -(c.get("over_ceiling") or 0), -(c.get("idwg_pct") or 0)))
    return {"days": days, "since": since.isoformat(), "until": today.isoformat(), "patients": out,
            "groups": {g: counts.get(g, 0) for g in GROUP_ORDER}, "group_order": GROUP_ORDER, "groups_th": GROUP_TH,
            "levels": levels, "level_th": LEVEL_TH, "source_th": SOURCE_TH, "multi_cause": multi,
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
