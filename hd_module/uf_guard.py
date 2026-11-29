"""💧 UF Rate Guard — น้ำหนักวันนี้ → เป้า UF → อัตรา → เตือน (29 พ.ย. 2569, ปรับปรุงฟีเจอร์เดิม)

แนวคิดจากระบบที่รับน้ำหนักจากเครื่องชั่งแล้วคำนวณ UF ให้ก่อนเริ่มฟอก (NEXADIA): คลินิกเราไม่มี
เครื่องชั่งต่อสาย แต่มี "น้ำหนักที่ผู้ป่วยส่งทาง LINE วันนี้" (hd_home_weights / เช็คอินเช้า)
→ ใช้เติมช่องน้ำหนักก่อนฟอกให้ก่อน (พยาบาลชั่งจริงแล้วแก้ได้) และตรวจอัตรา UF ตอนเริ่มรอบ
สวิตช์ ⚙️ uf_rate_guard (ค่าเริ่มต้น off = ไม่เติม ไม่เตือน เหมือนเดิม)
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def _f(v):
    try:
        if v in (None, ""):
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def rate_check(uf_goal_ml, dry_weight_kg, duration_hours, limits=None):
    """→ (rate mL/kg/h หรือ None, [ข้อความเตือน]) — ไม่มีข้อมูลพอ = (None, [])."""
    lim = limits or {}
    mx = float(lim.get("uf_rate_max", 13.0) or 13.0)
    caution = float(lim.get("uf_rate_caution", 10.0) or 10.0)
    goal, dw = _f(uf_goal_ml), _f(dry_weight_kg)
    hours = _f(duration_hours) or 4.0
    if goal is None or not dw or dw <= 0 or hours <= 0:
        return None, []
    rate = goal / dw / hours
    warn = []
    if rate > mx:
        extra_h = goal / dw / mx - hours
        warn.append(f"UF rate {rate:.1f} mL/kg/h เกินเพดาน {mx:g} — เสี่ยง IDH/ตะคริว · ทางเลือก: ยืดเวลา +{max(0.5, round(extra_h * 2) / 2):g} ชม. "
                    f"หรือจำกัดเป้าไว้ {int(mx * dw * hours):,} mL")
    elif rate > caution:
        warn.append(f"UF rate {rate:.1f} mL/kg/h อยู่ช่วงระวัง ({caution:g}–{mx:g}) — เฝ้าความดันถี่ขึ้น")
    return round(rate, 1), warn


def home_weight_today(cur, hn, today):
    """น้ำหนักที่ผู้ป่วยส่งเองวันนี้ (LINE/เช็คอิน) → {weight, via, at} หรือ None · ใช้ SAVEPOINT กันตารางไม่มี."""
    def _sp(sql):
        try:
            cur.execute(sql)
        except Exception:
            pass
    out = None
    _sp("SAVEPOINT uf_guard_hw")
    try:
        cur.execute("""SELECT weight, COALESCE(via, 'line'), recorded_at FROM hd_home_weights
                       WHERE hn = %s AND recorded_at >= %s::date AND recorded_at < (%s::date + 1)
                       ORDER BY recorded_at DESC LIMIT 1""", (hn, today, today))
        r = cur.fetchone()
        if r and r[0] is not None:
            out = {"weight": float(r[0]), "via": r[1] or "line",
                   "at": r[2].isoformat() if hasattr(r[2], "isoformat") else str(r[2])}
        if out is None:
            cur.execute("""SELECT weight_home, created_at FROM hd_prehd_checkins
                           WHERE hn = %s AND checkin_date = %s AND weight_home IS NOT NULL
                           ORDER BY created_at DESC LIMIT 1""", (hn, today))
            r = cur.fetchone()
            if r and r[0] is not None:
                out = {"weight": float(r[0]), "via": "checkin",
                       "at": r[1].isoformat() if hasattr(r[1], "isoformat") else str(r[1])}
        _sp("RELEASE SAVEPOINT uf_guard_hw")
    except Exception as e:  # noqa: BLE001
        _sp("ROLLBACK TO SAVEPOINT uf_guard_hw")
        logger.info("home_weight_today: %s", type(e).__name__)
        return None
    if out and not (20 <= out["weight"] <= 250):
        return None
    return out
