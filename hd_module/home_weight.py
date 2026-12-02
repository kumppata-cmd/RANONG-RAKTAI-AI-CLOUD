"""⚖️ น้ำหนักบ้าน = สัญญาณเตือนล่วงหน้า · น้ำหนักคลินิก (พยาบาลยืนยัน) = ค่าเดียวที่ใช้คำนวณ UF (แพทย์สั่ง 2 ธ.ค. 2569)

- today_for(cur, hns, today) → {hn: {weight, via, at}} น้ำหนักที่ผู้ป่วยส่งเองวันนี้ (LINE / เช็คอินเช้า)
  hd_home_weights.recorded_at เป็นเวลา UTC (NOW() บน Render) → ช่วง "วันนี้ไทย" = 00:00–24:00 น. ไทย แปลงเป็น UTC
- scale_offset(cur, hn) → ค่าเฉลี่ย (คลินิก − บ้าน) ของวันที่มีทั้งสองค่า (≥3 ครั้ง) = เครื่องชั่งบ้านเพี้ยนไปทางไหน
- assess(home, dw, offset, hours, cfg) → ประมาณการล่วงหน้า (ไม่ใช่ค่าที่ใช้สั่ง UF):
  น้ำหนักขึ้นจาก DW กก./% · ระดับ ok/warn/alert (เกณฑ์ % DW จาก ⚙️) · UF ที่น่าจะต้องดึง · UFR ถ้าฟอกตามชั่วโมงปกติ
อ่านอย่างเดียว · ทุกคำสั่ง SQL อยู่ใน SAVEPOINT · ล้ม = ไม่มีป้าย (ไม่กระทบหน้าเดิม)
"""
import logging
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

WARN_PCT = 3.0       # ⚙️ home_weight_warn_pct — น้ำหนักขึ้น ≥ 3% ของ DW = 🟠
ALERT_PCT = 5.0      # ⚙️ home_weight_alert_pct — ≥ 5% = 🔴
UFR_MAX = 13.0       # mL/kg/h (ใช้ค่าจาก ⚙️ uf_rate_max ถ้ามี)
MISMATCH_KG = 1.5    # คลินิกต่างจากที่ประมาณจากบ้านเกินนี้ → ถามชั่งซ้ำ
OFFSET_MIN_N = 3
OFFSET_MAX_ABS = 5.0  # คู่ที่ต่างเกิน 5 กก. = ผิดคน/ผิดวัน ไม่นำมาเฉลี่ย


def _thai_day_utc_range(day):
    start = datetime(day.year, day.month, day.day) - timedelta(hours=7)
    return start, start + timedelta(days=1)


def _iso(at):
    """เวลา → ISO UTC ลงท้าย Z (รับได้ทั้ง TIMESTAMP ไม่มีโซน = UTC และ TIMESTAMPTZ)"""
    if not at:
        return None
    try:
        if getattr(at, "tzinfo", None) is not None:
            from datetime import timezone
            at = at.astimezone(timezone.utc).replace(tzinfo=None)
        return at.isoformat() + "Z"
    except Exception:
        return None


def _sp(cur, sql):
    try:
        cur.execute(sql)
    except Exception:
        pass


def today_for(cur, hns, today):
    hns = [str(h) for h in (hns or []) if h]
    if not hns:
        return {}
    out = {}
    start, end = _thai_day_utc_range(today)
    _sp(cur, "SAVEPOINT hw_today")
    try:
        cur.execute("""SELECT hn, weight, COALESCE(via, 'line'), recorded_at FROM hd_home_weights
                       WHERE hn = ANY(%s::text[]) AND recorded_at >= %s AND recorded_at < %s
                       ORDER BY recorded_at""", (hns, start, end))
        for hn, w, via, at in cur.fetchall():
            if w is not None and 20 <= float(w) <= 250:
                out[str(hn)] = {"weight": float(w), "via": via or "line", "at": _iso(at)}
        _sp(cur, "RELEASE SAVEPOINT hw_today")
    except Exception as e:  # noqa: BLE001
        _sp(cur, "ROLLBACK TO SAVEPOINT hw_today")
        logger.info("home weights today: %s", type(e).__name__)
    _sp(cur, "SAVEPOINT hw_ci")
    try:
        cur.execute("""SELECT hn, weight_home, created_at FROM hd_prehd_checkins
                       WHERE hn = ANY(%s::text[]) AND checkin_date = %s AND weight_home IS NOT NULL
                       ORDER BY created_at""", (hns, today))
        for hn, w, at in cur.fetchall():
            hn = str(hn)
            if w is None or not (20 <= float(w) <= 250):
                continue
            iso = _iso(at)
            if hn not in out or (iso and (out[hn].get("at") or "") < iso):
                out[hn] = {"weight": float(w), "via": "checkin", "at": iso}
        _sp(cur, "RELEASE SAVEPOINT hw_ci")
    except Exception as e:  # noqa: BLE001
        _sp(cur, "ROLLBACK TO SAVEPOINT hw_ci")
        logger.info("checkin weights today: %s", type(e).__name__)
    return out


def scale_offset(cur, hn, limit=10):
    """เฉลี่ย (น้ำหนักก่อนฟอกที่คลินิก − น้ำหนักบ้านวันเดียวกัน) ของ ≤ limit ครั้งล่าสุด · < 3 คู่ = None"""
    pairs = []
    _sp(cur, "SAVEPOINT hw_off")
    try:
        cur.execute("""SELECT s.session_date, s.pre_weight FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                       WHERE p.hn = %s AND s.pre_weight IS NOT NULL AND s.status <> 'cancelled'
                       ORDER BY s.session_date DESC LIMIT 30""", (str(hn),))
        clinic = {r[0]: float(r[1]) for r in cur.fetchall() if r[1] is not None}
        home = {}
        if clinic:
            cur.execute("""SELECT checkin_date, weight_home FROM hd_prehd_checkins
                           WHERE hn = %s AND weight_home IS NOT NULL AND checkin_date = ANY(%s::date[])""",
                        (str(hn), list(clinic.keys())))
            for d, w in cur.fetchall():
                home[d] = float(w)
            cur.execute("""SELECT (recorded_at + INTERVAL '7 hours')::date, weight FROM hd_home_weights
                           WHERE hn = %s AND (recorded_at + INTERVAL '7 hours')::date = ANY(%s::date[])
                           ORDER BY recorded_at""", (str(hn), list(clinic.keys())))
            for d, w in cur.fetchall():
                home.setdefault(d, float(w))
        for d in sorted(clinic, reverse=True):
            if d in home and abs(clinic[d] - home[d]) <= OFFSET_MAX_ABS:
                pairs.append(clinic[d] - home[d])
            if len(pairs) >= limit:
                break
        _sp(cur, "RELEASE SAVEPOINT hw_off")
    except Exception as e:  # noqa: BLE001
        _sp(cur, "ROLLBACK TO SAVEPOINT hw_off")
        logger.info("scale offset: %s", type(e).__name__)
        return None
    if len(pairs) < OFFSET_MIN_N:
        return None
    return {"offset": round(sum(pairs) / len(pairs), 1), "n": len(pairs)}


def assess(home_weight, dry_weight, offset=None, hours=None, cfg=None):
    cfg = cfg or {}
    warn = float(cfg.get("warn_pct", WARN_PCT) or WARN_PCT)
    alert = float(cfg.get("alert_pct", ALERT_PCT) or ALERT_PCT)
    ufr_max = float(cfg.get("ufr_max", UFR_MAX) or UFR_MAX)
    try:
        hw = float(home_weight)
    except (TypeError, ValueError):
        return None
    off = float((offset or {}).get("offset") or 0) if isinstance(offset, dict) else 0.0
    est = round(hw + off, 1)
    out = {"home": hw, "est_clinic": est, "offset": off or None, "offset_n": (offset or {}).get("n") if isinstance(offset, dict) else None}
    try:
        dw = float(dry_weight) if dry_weight else None
    except (TypeError, ValueError):
        dw = None
    if not dw or dw <= 0:
        out["level"] = "unknown"
        return out
    gain = round(est - dw, 1)
    pct = round(gain / dw * 100, 1)
    out.update({"dw": dw, "gain_kg": gain, "gain_pct": pct,
                "level": "alert" if pct >= alert else ("warn" if pct >= warn else "ok"),
                "warn_pct": warn, "alert_pct": alert})
    try:
        h = float(hours) if hours else 4.0
    except (TypeError, ValueError):
        h = 4.0
    if gain > 0 and h > 0:
        ufr = round(gain * 1000 / dw / h, 1)
        out.update({"est_uf_l": gain, "hours": h, "est_ufr": ufr, "ufr_over": ufr > ufr_max, "ufr_max": ufr_max})
    return out


def label(a):
    """ข้อความป้ายสั้น ๆ (ใช้ทั้ง API และทดสอบ)"""
    if not a:
        return ""
    s = f"⚖️ บ้าน {a['home']:g}"
    if a.get("gain_kg") is not None:
        s += f" · {'+' if a['gain_kg'] >= 0 else ''}{a['gain_kg']:g} กก. ({a['gain_pct']:g}% DW)"
    return s
