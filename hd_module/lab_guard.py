"""🛡 Lab Anti-Error — ด่านตรวจค่าแล็บก่อนบันทึก (29 พ.ย. 2569, ปรับปรุงฟีเจอร์เดิม)

แนวคิดจาก "Lab Anti Error (Hct, Kt/V)" ของโปรแกรมศูนย์ไตเทียม: ค่าที่กรอกมือ/อ่านจากใบ
ต้องผ่านด่าน 4 ชั้นก่อนลง hd_lab_results —
  1. ช่วงที่เป็นไปได้ทางสรีรวิทยา (เกิน = น่าจะพิมพ์ผิด/อ่านผิด)
  2. ความสอดคล้องภายในชุด (Hct ≈ 3×Hb · URR ↔ Kt/V · TSAT ↔ iron/TIBC)
  3. ค่ากระโดดจากผลครั้งก่อนของผู้ป่วยคนเดียวกัน
  4. ค่าวิกฤตที่ต้องให้แพทย์เห็น (K ≥ 6.5, Hb < 7, …) — แจ้งเฉย ๆ ไม่กั้น

ใช้กฎชุดเดียวกับ lab_sync.precision_flags (ทาง OCR จาก LINE) เพื่อให้ทางกรอกมือและทางรูป
เข้มเท่ากัน · ฟังก์ชันล้วน ไม่แตะฐานข้อมูลเอง (ยกเว้น prev_values ที่รับ cursor มา)
สวิตช์ ⚙️ lab_anti_error (ค่าเริ่มต้น off = ฟอร์มเดิมบันทึกตรงเหมือนเดิมทุกประการ)
"""
from __future__ import annotations

import logging
import math

logger = logging.getLogger(__name__)

# ฟิลด์ฟอร์ม/คอลัมน์ hd_lab_results → ชื่อสั้นใน hd_labs view
FORM_TO_SHORT = {
    "hemoglobin": "hb", "hematocrit": "hct", "potassium": "k", "sodium": "na",
    "calcium": "ca", "phosphate": "phos", "albumin": "albumin", "glucose": "glucose",
    "creatinine": "creatinine", "bun": "bun", "platelet": "plt", "hco3": "hco3",
    "wbc": "wbc", "kt_v": "ktv", "urr": "urr", "ipth": "pth", "ferritin": "ferritin",
    "tsat": "tsat", "iron": "iron", "tibc": "tibc", "vitamin_d": "vitd",
    "uric_acid": "uric", "hba1c": "hba1c",
}

LABEL = {"hb": "Hb", "hct": "Hct", "k": "K", "na": "Na", "ca": "Ca", "phos": "P", "albumin": "Alb",
         "glucose": "Glucose", "creatinine": "Cr", "bun": "BUN", "plt": "PLT", "hco3": "HCO3",
         "wbc": "WBC", "ktv": "Kt/V", "urr": "URR", "pth": "iPTH", "ferritin": "Ferritin",
         "tsat": "TSAT", "iron": "Iron", "tibc": "TIBC", "vitd": "Vit D", "uric": "Uric", "hba1c": "HbA1c"}

# ช่วงที่เป็นไปได้ (ขยายจาก lab_sync.PLAUSIBLE_RANGE ให้ครอบคลุมค่าที่ฟอร์มกรอกมือมี)
PLAUSIBLE = {
    "hb": (3, 20), "hct": (9, 60), "k": (1.5, 9.0), "na": (110, 170),
    "ca": (4, 16), "phos": (0.5, 15), "albumin": (1, 6),
    "glucose": (20, 1000), "creatinine": (0.5, 30), "bun": (2, 200),
    "plt": (10, 1000), "hco3": (5, 45), "wbc": (1, 60),
    "ktv": (0.3, 3.5), "urr": (20, 95), "pth": (5, 3000), "ferritin": (5, 5000),
    "tsat": (2, 100), "iron": (5, 500), "tibc": (50, 800), "vitd": (3, 200),
    "uric": (0.5, 20), "hba1c": (3, 20),
}
# ค่ากระโดดจากครั้งก่อน (หน่วยเดียวกับค่า)
DELTA = {
    "k": 1.5, "hb": 2.5, "hct": 8.0, "ca": 2.5, "phos": 4.0, "na": 10.0, "albumin": 1.5,
    "ktv": 0.6, "urr": 20.0, "creatinine": 5.0, "pth": 600.0,
}
# ค่าวิกฤต — แจ้งแพทย์ ไม่กั้นการบันทึก
CRITICAL = [
    ("k", lambda v: v >= 6.5, "K ≥ 6.5 — hyperkalemia วิกฤต"),
    ("k", lambda v: v < 3.0, "K < 3.0 — hypokalemia"),
    ("hb", lambda v: v < 7.0, "Hb < 7 — พิจารณาให้เลือด/ESA"),
    ("ca", lambda v: v >= 11.0, "Ca ≥ 11 — hypercalcemia"),
    ("phos", lambda v: v >= 7.0, "P ≥ 7 — hyperphosphatemia รุนแรง"),
    ("na", lambda v: v < 125 or v > 155, "Na ผิดปกติรุนแรง"),
    ("glucose", lambda v: v < 60 or v > 400, "Glucose ผิดปกติรุนแรง"),
    ("plt", lambda v: v < 50, "PLT < 50k"),
]


def _num(v):
    try:
        if v is None or v == "":
            return None
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def to_short(values: dict) -> dict:
    """แปลง dict จากฟอร์ม (hemoglobin, kt_v, …) → ชื่อสั้น (hb, ktv, …) เฉพาะค่าตัวเลข."""
    out = {}
    for k, v in (values or {}).items():
        s = FORM_TO_SHORT.get(k, k if k in PLAUSIBLE else None)
        if not s:
            continue
        n = _num(v)
        if n is not None:
            out[s] = n
    return out


def expected_urr(ktv: float) -> float:
    """URR ที่คาดจาก Kt/V (ประมาณจาก Daugirdas: Kt/V 1.2 ↔ URR ~65%, 1.4 ↔ ~72%)."""
    return 100.0 * (1.0 - math.exp(-0.9 * ktv))


def check(values: dict, prev: dict | None = None) -> list[dict]:
    """คืนรายการ {sev, code, text} — sev: 'error' (น่าจะผิด, ขอยืนยัน) · 'warning' (กระโดด/ไม่สอดคล้อง, ขอยืนยัน) · 'info' (วิกฤต, แจ้ง)."""
    v = to_short(values)
    p = to_short(prev) if prev else {}
    out = []
    for c, (lo, hi) in PLAUSIBLE.items():
        x = v.get(c)
        if x is None:
            continue
        if x < lo or x > hi:
            out.append({"sev": "error", "code": f"range_{c}",
                        "text": f"{LABEL[c]} {x:g} เกินช่วงที่เป็นไปได้ ({lo:g}–{hi:g}) — น่าจะพิมพ์/อ่านผิด"})
    hb, hct = v.get("hb"), v.get("hct")
    if hb is not None and hct is not None and abs(hct - 3.0 * hb) > 6.0:
        out.append({"sev": "warning", "code": "hb_hct",
                    "text": f"Hb {hb:g} / Hct {hct:g} ไม่สอดคล้อง (Hct ควร ≈ 3×Hb = {3*hb:.0f})"})
    ktv, urr = v.get("ktv"), v.get("urr")
    if ktv is not None and urr is not None and PLAUSIBLE["ktv"][0] <= ktv <= PLAUSIBLE["ktv"][1]:
        exp = expected_urr(ktv)
        if abs(urr - exp) > 12.0:
            out.append({"sev": "warning", "code": "ktv_urr",
                        "text": f"Kt/V {ktv:g} ↔ URR {urr:g}% ไม่สอดคล้อง (Kt/V นี้คาด URR ≈ {exp:.0f}%)"})
    iron, tibc, tsat = v.get("iron"), v.get("tibc"), v.get("tsat")
    if iron is not None and tibc and tsat is not None:
        calc = 100.0 * iron / tibc
        if abs(calc - tsat) > 8.0:
            out.append({"sev": "warning", "code": "tsat_calc",
                        "text": f"TSAT {tsat:g}% ไม่ตรงกับ Iron/TIBC ({calc:.0f}%)"})
    if p:
        for c, lim in DELTA.items():
            x, y = v.get(c), p.get(c)
            if x is None or y is None:
                continue
            if abs(x - y) >= lim:
                out.append({"sev": "warning", "code": f"delta_{c}",
                            "text": f"{LABEL[c]} เปลี่ยน {y:g} → {x:g} (ต่างเกิน {lim:g}) — ยืนยันว่าถูกต้อง"})
    for c, fn, msg in CRITICAL:
        x = v.get(c)
        if x is not None and c in PLAUSIBLE and PLAUSIBLE[c][0] <= x <= PLAUSIBLE[c][1]:
            try:
                if fn(x):
                    out.append({"sev": "info", "code": f"critical_{c}", "text": f"⚠ {msg} ({x:g})"})
            except Exception:
                pass
    return out


def needs_confirm(flags: list[dict]) -> bool:
    return any(f.get("sev") in ("error", "warning") for f in flags)


_PREV_COLS = ["hb", "hct", "k", "na", "ca", "phos", "albumin", "ktv", "urr", "creatinine", "pth"]


def prev_values(cur, patient_id, before_date):
    """ผลล่าสุดของผู้ป่วยก่อนวันที่กำหนด (ทุกแหล่ง, ไม่นับที่ถูกปฏิเสธ) → dict ชื่อสั้น หรือ None."""
    def _sp(sql):
        try:
            cur.execute(sql)
        except Exception:
            pass
    _sp("SAVEPOINT lab_guard_prev")   # ถ้า view ไม่มี/ล้ม ต้องไม่ทำให้ transaction ของการบันทึกพัง
    try:
        cur.execute(f"""SELECT lab_date, {', '.join(_PREV_COLS)} FROM hd_labs
                        WHERE patient_id = %s AND lab_date IS NOT NULL AND lab_date < %s
                          AND (verified_status IS DISTINCT FROM 'rejected')
                        ORDER BY lab_date DESC LIMIT 1""", (patient_id, before_date))
        r = cur.fetchone()
        _sp("RELEASE SAVEPOINT lab_guard_prev")
    except Exception as e:  # noqa: BLE001
        _sp("ROLLBACK TO SAVEPOINT lab_guard_prev")
        logger.info("lab_guard.prev_values: %s", type(e).__name__)
        return None
    if not r:
        return None
    out = {c: _num(x) for c, x in zip(_PREV_COLS, r[1:])}
    out["_date"] = r[0].isoformat() if hasattr(r[0], "isoformat") else str(r[0])
    return out
