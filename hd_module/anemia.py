"""Anemia Command Center — iron + ESA + Hb trajectory per patient (ว้าว รอบ 2 — #4).

Pulls together what the system already records:
    Hb        : lab documents (hd_lab_docs), manual labs (hd_lab_results), session hb_value
    Iron      : ferritin / TSAT from the same lab sources
    ESA       : actual doses given in the last 4 weeks (hd_sessions.esa_*), fallback
                standing dose × sessions/week; dose parsed with esa_autopilot.parse_dose
    Iron given: hd_medication_given (category iron / drug name)
and derives, per patient:
    ERI  (ESA resistance index) = weekly ESA IU / kg / Hb
    iron status (KDOQI-HD: ferritin < 200 or TSAT < 20 % → iron deficient)
    Hb slope (g/dL per 4 weeks) and a simple 4-week projection
    one plain-language recommendation the physician can act on (propose only)

Thresholds are deliberately conservative and overridable through limits.
"""
import logging
import re
from datetime import date, datetime, timedelta, timezone

logger = logging.getLogger(__name__)

DEFAULTS = {"anemia_ferritin_low": 200.0, "anemia_tsat_low": 20.0, "anemia_ferritin_high": 800.0,
            "anemia_eri_high": 15.0, "anemia_eri_mod": 8.0, "anemia_hb_low": 10.0, "anemia_hb_high": 12.0}


def _f(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _thai_today():
    return (datetime.now(timezone.utc) + timedelta(hours=7)).date()


def parse_iu(text):
    """'4000 IU' → 4000; '40 mcg' darbepoetin → ×200 IU-equivalent; None if unknown."""
    if not text:
        return None
    m = re.search(r"(\d[\d,]*\.?\d*)\s*(iu|unit|u|mcg|µg|ug)?", str(text), re.I)
    if not m:
        return None
    val = float(m.group(1).replace(",", ""))
    unit = (m.group(2) or "").lower()
    if unit in ("mcg", "µg", "ug"):
        return val * 200.0
    return val


def hb_slope(points):
    """points: [(date, hb)] oldest→newest → g/dL per 28 days using least squares over ≤ 6 points, or None."""
    pts = [(d, _f(h)) for d, h in points if _f(h) is not None][-6:]
    if len(pts) < 2:
        return None
    d0 = pts[0][0]
    xs = [((d - d0).days) / 28.0 for d, _ in pts]
    ys = [h for _, h in pts]
    if max(xs) - min(xs) < 0.25:   # under a week of spread — slope meaningless
        return None
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None
    return round(sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx, 2)


def assess(p, limits=None):
    """p: {hb, hb_date, hb_points, ferritin, tsat, esa_weekly_iu, weight, iron_recent_mg, iron_last_date,
           esa_drug, esa_dose, transfusion}
    → {"eri", "iron_status", "slope", "hb_4w", "priority": 0-3, "tag", "recommendation", "reasons": []}"""
    lim = dict(DEFAULTS, **(limits or {}))
    hb, fer, tsat, w = _f(p.get("hb")), _f(p.get("ferritin")), _f(p.get("tsat")), _f(p.get("weight"))
    esa_wk = _f(p.get("esa_weekly_iu"))
    reasons, rec, tag, pri = [], "", "ok", 0
    eri = round(esa_wk / w / hb, 1) if (esa_wk and w and hb) else None

    if fer is None and tsat is None:
        iron = "unknown"
    elif (fer is not None and fer < float(lim["anemia_ferritin_low"])) or (tsat is not None and tsat < float(lim["anemia_tsat_low"])):
        iron = "deficient"
    elif fer is not None and fer > float(lim["anemia_ferritin_high"]) and (tsat is None or tsat < float(lim["anemia_tsat_low"])):
        iron = "functional"      # iron locked away — inflammation
    elif fer is not None and fer > float(lim["anemia_ferritin_high"]):
        iron = "overload"
    else:
        iron = "replete"

    slope = hb_slope(p.get("hb_points") or [])
    hb_4w = round(hb + slope, 1) if (hb is not None and slope is not None) else None
    if hb_4w is not None:
        hb_4w = max(3.0, min(20.0, hb_4w))      # 6 ธ.ค. 2569: ค่าคาดการณ์ต้องอยู่ในช่วงที่เป็นไปได้ (เคยขึ้นติดลบ)
    lo, hi = float(lim["anemia_hb_low"]), float(lim["anemia_hb_high"])

    if hb is None:
        return {"eri": eri, "iron_status": iron, "slope": slope, "hb_4w": None, "priority": 1, "tag": "no_hb",
                "recommendation": "ยังไม่มี Hb ใน 90 วัน — ส่งตรวจ CBC", "reasons": ["ไม่มีผล Hb"]}

    if hb < lo:
        if iron == "deficient":
            pri, tag = 3, "iron_first"
            rec = "Hb ต่ำ + ขาดเหล็ก → ให้เหล็ก IV ก่อน (ยังไม่เพิ่ม ESA)"
            reasons.append(f"ferritin {fer:g}" if fer is not None else "ferritin ?")
            reasons.append(f"TSAT {tsat:g}%" if tsat is not None else "TSAT ?")
        elif iron == "unknown":
            pri, tag = 2, "check_iron"
            rec = "Hb ต่ำ แต่ไม่มี ferritin/TSAT → ส่ง iron study ก่อนปรับ ESA"
        elif eri is not None and eri >= float(lim["anemia_eri_high"]):
            pri, tag = 3, "hyporesponse"
            rec = f"ESA ไม่ตอบสนอง (ERI {eri}) → หาสาเหตุ: อักเสบ/ติดเชื้อ, hyperparathyroid (PTH), เลือดออกเรื้อรัง, ขาด B12/folate, ฟอกไม่พอ"
            reasons.append(f"ERI {eri} ≥ {lim['anemia_eri_high']:g}")
        elif iron == "functional":
            pri, tag = 2, "inflammation"
            rec = "Hb ต่ำ, ferritin สูงแต่ TSAT ต่ำ (functional iron deficiency) → หาแหล่งอักเสบ/ติดเชื้อ; ESA ตาม protocol"
        else:
            pri, tag = 2, "esa_up"
            rec = "Hb ต่ำ เหล็กพอ → ปรับ ESA ตาม protocol (ESA Autopilot เสนอให้)"
        if slope is not None and slope <= -1.0:
            reasons.append(f"Hb ลดลง {abs(slope):.1f} g/dL/4 สัปดาห์")
            if tag in ("esa_up",):
                rec += " · Hb ลดเร็ว — ตรวจเลือดออก/การได้รับ ESA จริง"
    elif hb > hi:
        pri, tag = 2 if hb > 13 else 1, "hb_high"
        rec = "Hb เกินเป้า → ESA Autopilot เสนอลด/งด; ถ้าได้เหล็ก IV อยู่ให้หยุด"
        if slope is not None and slope >= 2.0:
            reasons.append(f"Hb ขึ้นเร็ว +{slope:.1f} g/dL/4 สัปดาห์")
            pri = 2
    else:
        tag = "ok"
        if iron == "deficient":
            pri, tag = 1, "iron_maint"
            rec = "Hb ในเป้า แต่เหล็กต่ำ → เติมเหล็กเพื่อคง Hb และประหยัด ESA"
        elif hb_4w is not None and (hb_4w < lo or hb_4w > hi):
            pri, tag = 1, "drifting"
            rec = f"Hb ในเป้าแต่แนวโน้มจะ{'ต่ำกว่า' if hb_4w < lo else 'เกิน'}เป้าใน 4 สัปดาห์ (≈{hb_4w}) → เฝ้าระวัง/ปรับก่อน"
        else:
            rec = "คงแผนเดิม"
    if iron == "overload":
        reasons.append(f"ferritin {fer:g} สูง — งดเหล็ก")
        if tag in ("iron_first", "iron_maint"):
            tag, rec = "overload", "ferritin สูงมาก → งดเหล็ก ทบทวนสาเหตุ"
    if eri is not None and tag not in ("hyporesponse",) and eri >= float(lim["anemia_eri_mod"]):
        reasons.append(f"ERI {eri} (ปานกลาง)")
    if p.get("iron_stale") and iron != "unknown":      # 6 ธ.ค. 2569: ผลเหล็กเก่า — บอกให้เห็น ไม่เปลี่ยนการจัดกลุ่ม
        reasons.append("ผลเหล็กเก่ากว่า 3 เดือน")
        if tag in ("iron_first", "iron_maint"):
            rec += " · ผลเหล็กเก่ากว่า 3 เดือน — ควรตรวจ iron study ซ้ำก่อน"
    return {"eri": eri, "iron_status": iron, "slope": slope, "hb_4w": hb_4w, "priority": pri, "tag": tag,
            "recommendation": rec, "reasons": reasons}


TAG_TH = {"iron_first": "🧲 ให้เหล็กก่อน", "check_iron": "🔬 ส่ง iron study", "hyporesponse": "⚠️ ESA ไม่ตอบสนอง",
          "inflammation": "🔥 functional iron def.", "esa_up": "💊 ปรับ ESA", "hb_high": "🔺 Hb สูง",
          "iron_maint": "🧲 เติมเหล็ก", "drifting": "📉 แนวโน้มออกนอกเป้า", "overload": "⛔ เหล็กเกิน",
          "no_hb": "❓ ไม่มี Hb", "ok": "✅ คงแผน"}


IRON_STALE_DAYS = 90
IRON_NAME_PATTERNS = ['%iron%', '%venofer%', '%ferric%', '%ferrous%', '%sucrose%', '%เหล็ก%']


def _legacy_hb_points(cur, ids, since_long):
    """วิธีเดิม (ก่อน 6 ธ.ค. 2569) — ใช้เป็นทางถอยเท่านั้นเมื่อตัวอ่าน Hb ชุดเดียวล้ม"""
    hbp = {}
    for sql in (
        """SELECT patient_id, lab_date, hb FROM hd_labs
           WHERE patient_id = ANY(%s) AND hb IS NOT NULL AND lab_date >= %s""",
        """SELECT patient_id, session_date, hb_value FROM hd_sessions
           WHERE patient_id = ANY(%s) AND hb_value IS NOT NULL AND session_date >= %s"""):
        try:
            cur.execute("SAVEPOINT an")
            cur.execute(sql, (ids, since_long))
            for pid, d, hb in cur.fetchall():
                if d:
                    hbp.setdefault(pid, {})[d] = float(hb)
            cur.execute("RELEASE SAVEPOINT an")
        except Exception as e:
            cur.execute("ROLLBACK TO SAVEPOINT an")
            logger.info("anemia hb source skipped: %s", str(e)[:80])
    return hbp


def collect(conn, limits=None, days=90):
    """Assess every active patient (read-only). Returns list sorted by priority desc."""
    since = (_thai_today() - timedelta(days=days)).isoformat()
    since_long = (_thai_today() - timedelta(days=180)).isoformat()
    out = []
    with conn.cursor() as cur:
        cur.execute("""SELECT id, hn, patient_name, dry_weight, esa_drug, esa_dose, COALESCE(esa_per_week, hd_per_week, 3)
                       FROM hd_patient_mapping WHERE is_active = TRUE ORDER BY patient_name""")
        pats = cur.fetchall()
        ids = [p[0] for p in pats]
        if not ids:
            return out
        # Hb points — 6 ธ.ค. 2569: ใช้ตัวอ่าน "Hb ที่วัดจริง" ชุดเดียว (ไม่นับค่าคัดลอกในรอบฟอก · ตัดค่านอกช่วง 3–20)
        hbp, hb_src, hb_suspect, hb_typed = {}, {}, {}, {}
        try:
            from . import hb_source as _hbs
            _r = _hbs.measured_ex(cur, ids, since_long, savepoint=True)
            _pts, _sus = _r["points"], _r["suspects"]
            # ค่าที่พิมพ์ในรอบฟอก (ใหม่กว่าผลแล็บล่าสุด) ที่ไม่ได้นำมาคิด — แสดงให้แพทย์เห็น ไม่ซ่อน
            hb_typed = {pid: [(x["date"].isoformat(), x["hb"]) for x in lst[-2:]] for pid, lst in _r["typed"].items()}
            for pid, lst in _pts.items():
                hbp[pid] = {x["date"]: x["hb"] for x in lst}
                hb_src[pid] = {x["date"]: x["src"] for x in lst}
            hb_suspect = {pid: [(x["date"].isoformat(), x["hb"]) for x in lst] for pid, lst in _sus.items()}
        except Exception as e:
            logger.warning("anemia: measured-Hb reader failed, using legacy sources (%s)", str(e)[:80])
            hbp, hb_src, hb_suspect, hb_typed = _legacy_hb_points(cur, ids, since_long), {}, {}, {}
        # iron studies — 6 ธ.ค. 2569: ferritin ล่าสุด และ TSAT ล่าสุด แยกกัน (เดิมหยิบใบล่าสุดใบเดียว → TSAT หาย 74 ราย)
        iron = {}
        try:
            cur.execute("SAVEPOINT an2")
            cur.execute("""SELECT patient_id, lab_date, ferritin, tsat FROM hd_labs
                           WHERE patient_id = ANY(%s) AND (ferritin IS NOT NULL OR tsat IS NOT NULL) AND lab_date IS NOT NULL""", (ids,))
            for pid, d, fer, ts in cur.fetchall():
                cur_i = iron.setdefault(pid, {"fer": None, "fer_date": None, "tsat": None, "tsat_date": None})
                if _f(fer) is not None and (cur_i["fer_date"] is None or d > cur_i["fer_date"]):
                    cur_i["fer"], cur_i["fer_date"] = _f(fer), d
                if _f(ts) is not None and (cur_i["tsat_date"] is None or d > cur_i["tsat_date"]):
                    cur_i["tsat"], cur_i["tsat_date"] = _f(ts), d
            cur.execute("RELEASE SAVEPOINT an2")
        except Exception as e:
            cur.execute("ROLLBACK TO SAVEPOINT an2")
            logger.info("anemia iron source skipped: %s", str(e)[:80])
        # ESA actually given in the last 28 days
        esa_given = {}
        try:
            cur.execute("SAVEPOINT an3")
            cur.execute("""SELECT patient_id, esa_dose_given, esa_drug_given, esa_given, session_date FROM hd_sessions
                           WHERE patient_id = ANY(%s) AND session_date >= CURRENT_DATE - 28 AND status = 'completed'""", (ids,))
            for pid, dose_txt, drug, given, sdate in cur.fetchall():
                esa_given.setdefault(pid, []).append((given, dose_txt, drug, sdate))
            cur.execute("RELEASE SAVEPOINT an3")
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT an3")
        # iron given (90 days)
        iron_given = {}
        try:
            cur.execute("SAVEPOINT an4")
            cur.execute("""SELECT s.patient_id, g.given_at, g.drug_name, g.dose_given FROM hd_medication_given g
                           JOIN hd_sessions s ON s.id = g.session_id
                           LEFT JOIN hd_medication_orders o ON o.id = g.order_id
                           WHERE s.patient_id = ANY(%s) AND g.given_at >= %s
                             AND (o.drug_category = 'iron' OR g.drug_name ILIKE '%%iron%%' OR g.drug_name ILIKE '%%venofer%%'
                                  OR g.drug_name ILIKE '%%ferric%%' OR g.drug_name ILIKE '%%เหล็ก%%' OR g.drug_name ILIKE '%%sucrose%%')""",
                        (ids, since))
            for pid, at, name, dose in cur.fetchall():
                iron_given.setdefault(pid, []).append((at, name, dose))
            cur.execute("RELEASE SAVEPOINT an4")
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT an4")

    # 6 ธ.ค. 2569 (ข้อมูลชุดเดียว): คำสั่งเหล็กที่ใช้อยู่ (รายการยา) + ข้อเสนอ ESA ที่รอแพทย์ (Autopilot) — อ่านอย่างเดียว ล้ม = ไม่แสดง
    iron_orders, esa_pending = {}, set()
    with conn.cursor() as cur:
        try:
            cur.execute("SAVEPOINT an5")
            cur.execute("""SELECT patient_id, drug_name, dose, frequency, ordered_at FROM hd_medication_orders
                           WHERE patient_id = ANY(%s) AND is_active = TRUE AND COALESCE(verify_status, 'confirmed') = 'confirmed'
                             AND (drug_category = 'iron' OR drug_name ILIKE ANY(%s))
                           ORDER BY ordered_at""", (ids, IRON_NAME_PATTERNS))
            for _pid, _nm, _dose, _freq, _at in cur.fetchall():
                iron_orders[_pid] = {"text": " ".join(x for x in (str(_nm or "").strip(), str(_dose or "").strip(), str(_freq or "").strip()) if x),
                                     "since": _at.date().isoformat() if hasattr(_at, "date") else None}
            cur.execute("RELEASE SAVEPOINT an5")
        except Exception as e:
            cur.execute("ROLLBACK TO SAVEPOINT an5")
            logger.warning("anemia iron orders skipped: %s", str(e)[:200])
        try:
            cur.execute("SAVEPOINT an6")
            cur.execute("SELECT DISTINCT patient_id FROM hd_esa_proposals WHERE patient_id = ANY(%s) AND status = 'pending'", (ids,))
            esa_pending = {r[0] for r in cur.fetchall()}
            cur.execute("RELEASE SAVEPOINT an6")
        except Exception as e:
            cur.execute("ROLLBACK TO SAVEPOINT an6")
            logger.info("anemia esa pending skipped: %s", str(e)[:80])

    for pid, hn, name, dw, esa_drug, esa_dose, per_week in pats:
        per_week = float(per_week) if per_week is not None else 3.0   # esa_per_week may be NUMERIC
        pts = sorted(hbp.get(pid, {}).items())
        recent = [(d, h) for d, h in pts if d.isoformat() >= since]
        hb, hb_date = (recent[-1][1], recent[-1][0]) if recent else (None, None)
        _ir = iron.get(pid) or {}
        fer, tsat, fer_date, tsat_date = _ir.get("fer"), _ir.get("tsat"), _ir.get("fer_date"), _ir.get("tsat_date")
        d_iron = max([x for x in (fer_date, tsat_date) if x], default=None)
        iron_stale = bool(d_iron and (_thai_today() - d_iron).days > IRON_STALE_DAYS)
        # weekly ESA: actual doses in 28 days /4 ; fallback standing dose × per_week
        given = esa_given.get(pid, [])
        iu_given = [parse_iu(g[1]) or parse_iu(esa_dose) for g in given if g[0]]
        esa_n = esa_expected = esa_weeks = None
        if given:
            # 6 ธ.ค. 2569: หารด้วยจำนวนสัปดาห์ที่มีบันทึกจริง (เดิมหาร 4 เสมอ → ต่ำเกินจริงเมื่อเพิ่งเริ่มบันทึก)
            _first = min([g[3] for g in given if len(g) > 3 and g[3]], default=None)
            esa_weeks = min(4.0, max(1.0, ((_thai_today() - _first).days + 1) / 7.0)) if _first else 4.0
            esa_wk = sum(x for x in iu_given if x) / esa_weeks
            sessions_4w = len(given)
            esa_n = sum(1 for g in given if g[0])
            esa_rate = esa_n / len(given)
            esa_expected = max(1, int(round((per_week or 3) * esa_weeks))) if esa_dose else None
        else:
            base = parse_iu(esa_dose)
            esa_wk = base * (per_week or 3) if base else None
            sessions_4w, esa_rate = 0, None
        ig = sorted(iron_given.get(pid, []))
        iron_mg = 0.0
        for _, _, dose in ig:
            m = re.search(r"(\d+(?:\.\d+)?)", str(dose or ""))
            if m:
                iron_mg += float(m.group(1))
        pdata = {"hb": hb, "hb_date": hb_date, "hb_points": pts, "ferritin": fer, "tsat": tsat, "iron_date": d_iron,
                 "esa_weekly_iu": esa_wk, "weight": _f(dw), "iron_recent_mg": iron_mg,
                 "iron_last_date": ig[-1][0] if ig else None, "esa_drug": esa_drug, "esa_dose": esa_dose, "iron_stale": iron_stale}
        a = assess(pdata, limits)
        a.update({"patient_id": pid, "hn": hn, "name": name, "hb": hb, "hb_date": hb_date.isoformat() if hb_date else None,
                  "hb_points": [(d.isoformat(), h) for d, h in pts[-8:]], "ferritin": fer, "tsat": tsat,
                  "iron_date": d_iron.isoformat() if d_iron else None, "esa_drug": esa_drug, "esa_dose": esa_dose,
                  "esa_weekly_iu": round(esa_wk) if esa_wk else None, "esa_sessions_4w": sessions_4w,
                  "esa_given_rate": round(esa_rate * 100) if esa_rate is not None else None,
                  "iron_recent_mg": iron_mg, "iron_last_date": ig[-1][0].date().isoformat() if ig and hasattr(ig[-1][0], "date") else None,
                  "weight": _f(dw), "tag_th": TAG_TH.get(a["tag"], a["tag"]),
                  # 6 ธ.ค. 2569 (Hb ชุดเดียว): ที่มาของ Hb ล่าสุด · ค่าน่าสงสัยที่ไม่นำมาคิด · วันที่ของ ferritin/TSAT แยกกัน · ESA ตามช่วงที่บันทึกจริง
                  "hb_src": ((hb_src.get(pid) or {}).get(hb_date) or "").split(":")[0] or None,
                  "hb_suspect": hb_suspect.get(pid, []), "hb_typed": hb_typed.get(pid, []),
                  "iron_order": iron_orders.get(pid), "esa_pending": pid in esa_pending,
                  "fer_date": fer_date.isoformat() if fer_date else None, "tsat_date": tsat_date.isoformat() if tsat_date else None,
                  "iron_stale": iron_stale, "esa_given_n": esa_n, "esa_expected_n": esa_expected,
                  "esa_weeks": round(esa_weeks, 1) if esa_weeks else None})
        out.append(a)
    out.sort(key=lambda x: (-x["priority"], x["hb"] if x["hb"] is not None else 0))
    return out


def iron_status_for(cur, patient_id, limits=None):
    """Quick helper for ESA Autopilot: (status, ferritin, tsat) — 6 ธ.ค. 2569: ferritin ล่าสุด และ TSAT ล่าสุด แยกกัน (ตรงกับ Anemia Center)"""
    lim = dict(DEFAULTS, **(limits or {}))
    fer = tsat = None
    for col in ("ferritin", "tsat"):
        try:
            cur.execute("SAVEPOINT ir")
            cur.execute(f"""SELECT {col} FROM hd_labs WHERE patient_id = %s AND {col} IS NOT NULL
                            ORDER BY lab_date DESC NULLS LAST LIMIT 1""", (patient_id,))
            r = cur.fetchone()
            cur.execute("RELEASE SAVEPOINT ir")
            if r:
                if col == "ferritin":
                    fer = _f(r[0])
                else:
                    tsat = _f(r[0])
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT ir")
    if fer is None and tsat is None:
        return "unknown", None, None
    if (fer is not None and fer < float(lim["anemia_ferritin_low"])) or (tsat is not None and tsat < float(lim["anemia_tsat_low"])):
        return "deficient", fer, tsat
    return "replete", fer, tsat
