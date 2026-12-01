"""📷 Magic Camera 2.0 — อ่านหน้าจอเครื่องฟอกไตแบบรู้รุ่น (25 พ.ย. 2569)

profile ต่อรุ่นตั้งจากรูปจริงของหน่วย (โฟลเดอร์ "รูปหน้าจอHD" 7 รุ่น 111 รูป):
  Fresenius 4008B · 4008S (OCM) · 5008S · NIKKISO DBB-07 · DBB-27 · DBB-27C · DBB-EXA
หลักการ:
  * ค่าที่ "เป็นตัวเลขบนจอ" เท่านั้นที่อ่าน — ค่าที่รุ่นนั้นแสดงเป็นแท่ง LED/แท่งกราฟ (เช่น AP/VP/TMP ของ 4008)
    ไม่อ่านเป็นตัวเลข (บอกพยาบาลให้อ่านเอง) เพราะเดาจากแท่งได้ผิด ±50 mmHg
  * หน่วยต่างกันตามรุ่น: NIKKISO แสดง UF volume/goal เป็น L และ UF rate เป็น L/h → แปลงเป็น mL / mL/h
  * ทุกค่ามี confidence 0–1; ต่ำกว่าเกณฑ์ = ไม่ใส่ลงช่อง (ให้พยาบาลพิมพ์เอง) ไม่มี "ผิดเงียบ ๆ"
  * ตัวอย่างทุกครั้งที่พยาบาลยืนยัน → hd_ocr_samples (ตัวเลขอย่างเดียว) → วัดความแม่นรายรุ่นรายฟิลด์จริง
ไม่เก็บรูป · รูปหน้าจอบางรุ่นมีป้ายชื่อผู้ป่วยติดข้างเครื่อง — prompt สั่งไม่อ่าน/ไม่ตอบข้อความใด ๆ นอกจากตัวเลข
"""
import json
import logging
import threading
import uuid
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

# ฟิลด์ของ HD Monitoring Sheet (ตรงกับฟอร์มรวม 📝) + ช่วงที่เป็นไปได้ (นอกช่วง = ตัดทิ้ง)
FIELDS = {
    "uf_removed":   {"label": "UF Removed", "unit": "mL",     "range": (0, 8000)},
    "uf_rate":      {"label": "UF Rate",    "unit": "mL/h",   "range": (0, 3000)},
    "uf_goal":      {"label": "UF Goal",    "unit": "mL",     "range": (0, 8000)},
    "time_left_min": {"label": "เวลาเหลือ",  "unit": "นาที",   "range": (0, 600)},
    "bfr":          {"label": "BFR",        "unit": "mL/min", "range": (50, 500)},
    "dfr":          {"label": "DFR",        "unit": "mL/min", "range": (300, 800)},
    "ap":           {"label": "AP",         "unit": "mmHg",   "range": (-300, 300)},
    "vp":           {"label": "VP",         "unit": "mmHg",   "range": (-50, 500)},
    "tmp":          {"label": "TMP",        "unit": "mmHg",   "range": (-100, 500)},
    "conductivity": {"label": "Cond.",      "unit": "mS/cm",  "range": (12, 16)},
    "dialysate_temp": {"label": "Dialysate T", "unit": "°C",  "range": (34, 39)},
    "sbp":          {"label": "SBP",        "unit": "mmHg",   "range": (50, 260)},
    "dbp":          {"label": "DBP",        "unit": "mmHg",   "range": (20, 160)},
    "hr":           {"label": "PR",         "unit": "/min",   "range": (30, 200)},
    "heparin_rate": {"label": "Heparin",    "unit": "mL/h",   "range": (0, 10)},
}

# รุ่นเครื่อง: label, คำบอกใบ้ให้ AI (ตำแหน่ง/หน่วย/รูปแบบ), ฟิลด์ที่มีเป็นตัวเลข, ฟิลด์ที่เป็นแท่ง (ไม่อ่าน)
MACHINE_PROFILES = {
    "fresenius_4008b": {
        "label": "Fresenius 4008B", "brand": "Fresenius", "keywords": ["4008 B", "4008B"],
        "numeric": ["uf_removed", "uf_rate", "uf_goal", "time_left_min", "bfr", "heparin_rate"],
        "bargraph": ["ap", "vp", "tmp", "conductivity"],
        "hint": ("จอตัวเลข 7-segment สีเขียวในกรอบ 'Ultrafiltration' 4 ช่องเรียงจากบนลงล่าง: UF Volume (mL ที่ดึงแล้ว), "
                 "UF Rate (mL/h, แสดง 4 หลักเช่น 0750 = 750), UF Goal (mL), Time Left (รูป H-MM เช่น 0-53 = 53 นาที). "
                 "BFR อยู่จอเล็กซ้ายล่างของตัวเครื่อง (เช่น 300). จอเล็กกลางล่างคือ heparin mL/h (เช่น 02.8 = 2.8). "
                 "Arterial/Venous/TMP/Conductivity เป็นแท่ง LED ไม่ใช่ตัวเลข — ให้ตอบ null เสมอ"),
    },
    "fresenius_4008s": {
        "label": "Fresenius 4008S (OCM)", "brand": "Fresenius", "keywords": ["4008 S", "4008S", "OCM"],
        "numeric": ["uf_removed", "uf_rate", "uf_goal", "time_left_min", "bfr", "heparin_rate"],
        "bargraph": ["ap", "vp", "tmp", "conductivity"],
        "hint": ("จอ LCD สี: คอลัมน์ขวาเป็นกล่องดำตัวเลขขาว เรียงบนลงล่าง UF Volume (mL ดึงแล้ว), UF Time Left (h:min), "
                 "UF Rate (mL/h), UF Goal (mL), Eff. Blood Flow (mL/min — ใช้เป็น BFR ได้ถ้าจอเล็ก 7-segment ล่างซ้ายอ่านไม่ได้; "
                 "ถ้าอ่านได้ทั้งคู่ให้ใช้จอเล็ก 7-segment เป็น bfr), Cum. Blood Vol. (L — ไม่ต้องใช้). "
                 "จอเล็กกลางล่างคือ heparin mL/h (02.8 = 2.8). Arterial/Venous/TMP/Conductivity เป็นแท่ง LED ซ้ายจอ — ตอบ null"),
    },
    "fresenius_5008s": {
        "label": "Fresenius 5008S", "brand": "Fresenius", "keywords": ["5008", "HDF postdilution", "ISO goal"],
        "numeric": ["uf_removed", "uf_rate", "uf_goal", "time_left_min", "bfr", "ap", "vp", "tmp"],
        "bargraph": [],
        "hint": ("จอสีเทา-ฟ้า: แถวบน 'UF goal (mL) · UF time (h:min) · UF rate (mL/h) · UF volume (mL ดึงแล้ว)'. "
                 "ซ้ายบน ART (ตัวเลขติดลบ เช่น -185) ซ้ายล่าง VEN (เช่น 135) กลาง TMP (เช่น 190) — เป็นตัวเลขอ่านได้. "
                 "ขวาบนตัวเลขใหญ่สีเขียวใต้ 'Blood flow' คือ BFR mL/min (เช่น 300). แถว ISO goal/time/rate ไม่ต้องใช้"),
    },
    "nikkiso_dbb07": {
        "label": "NIKKISO DBB-07", "brand": "NIKKISO", "keywords": ["DBB-07", "Treat.time", "Total conduct"],
        "numeric": ["uf_removed", "uf_rate", "time_left_min", "bfr", "conductivity", "dialysate_temp", "vp", "tmp", "heparin_rate"],
        "bargraph": [],
        "hint": ("จอเขียวอ่อน แถวบนช่องฟ้า: 'Treat.time remaining' (hrs:mins), 'UF volume' เป็น **ลิตร** (0.94 = 940 mL), "
                 "'UF rate' เป็น **L/h** (0.43 = 430 mL/h), 'Total conduct.' mS/cm, 'BP1' = BFR mL/min. "
                 "แถวถัดไป 'D. temp.' °C, 'V press.' = VP mmHg, 'TMP' mmHg. ปุ่ม HP x.x mL/h = heparin. ไม่มี AP และ UF goal บนจอนี้ → null"),
    },
    "nikkiso_dbb27": {
        "label": "NIKKISO DBB-27", "brand": "NIKKISO", "keywords": ["DBB-27", "VEN PRESS", "DIALY FLOW"],
        "numeric": ["uf_removed", "uf_rate", "uf_goal", "time_left_min", "bfr", "dfr", "conductivity", "dialysate_temp", "vp", "tmp", "heparin_rate"],
        "bargraph": [],
        "hint": ("จอเขียว: แถวบน 'VEN PRESS' (mmHg), 'TMP' (mmHg อาจติดลบ เช่น -9), 'UF VOLUME' **ลิตร** (0.99 = 990 mL), "
                 "'UF GOAL' **ลิตร** (1.70 = 1700), 'UF RATE' **L/h** (0.44 = 440). ขวา: IP (heparin mL/h), DIALY TEMP °C, "
                 "T CONDUCT mS/cm, DIALY FLOW = DFR mL/min. ล่างขวา 'B. FLW' = BFR mL/min. 'REMAIN TIME h:mm' = เวลาเหลือ. ไม่มี AP → null"),
    },
    "nikkiso_dbb27c": {
        "label": "NIKKISO DBB-27C", "brand": "NIKKISO", "keywords": ["DBB-27C", "27C"],
        "numeric": ["uf_removed", "uf_rate", "uf_goal", "time_left_min", "bfr", "dfr", "conductivity", "dialysate_temp", "vp", "tmp", "heparin_rate"],
        "bargraph": [],
        "hint": ("จอเขียวเข้มเหมือน DBB-27: 'VEN PRESS', 'TMP' (อาจติดลบ), 'UF VOLUME' **ลิตร**, 'UF GOAL' **ลิตร**, 'UF RATE' **L/h** "
                 "(ตัวเลขอาจมีช่องว่างแทนจุด เช่น '0 58' = 0.58). ขวา IP (heparin), DIALY TEMP, T CONDUCT, DIALY FLOW = DFR. "
                 "ล่างขวา 'B. FLW' = BFR. เวลาเหลืออาจไม่แสดง → null. ไม่มี AP → null"),
    },
    "nikkiso_exa": {
        "label": "NIKKISO DBB-EXA", "brand": "NIKKISO", "keywords": ["DBB-EXA", "EXA", "Remain time"],
        "numeric": ["uf_removed", "uf_rate", "uf_goal", "time_left_min", "bfr", "conductivity", "dialysate_temp", "ap", "vp", "tmp", "heparin_rate"],
        "bargraph": [],
        "hint": ("จอขาว-เขียว: แถวบน ART (ติดลบ เช่น -191), VEN, TMP เป็นตัวเลขใหญ่. กล่องเขียวขวา 'UF volume' **ลิตร** (2.38 = 2380) "
                 "และ 'UF rate' **L/h** (1.13 = 1130); ตัวเลขเล็กใต้แถบ (เช่น 4.50) คือ UF goal เป็นลิตร. "
                 "'Remain time h:mm' กลางจอ. ขวา COND mS/cm, TEMP °C (dialysate), Heparin mL/h. ล่างขวา 'BF rate' = BFR mL/min. "
                 "รุ่นย่อย DBB-EXA ES: มีกล่อง BP (SBP/DBP) และ HR ให้อ่านด้วย; ถ้า ART ไม่ใช่เลขติดลบชัดเจน (เห็นแค่ 0/1) ให้เว้น ap ไว้"),
    },
}

# ค่า AP (ความดันก่อนปั๊ม) ขณะฟอกต้องเป็นลบชัดเจน — 26 พ.ย. 2569 จอ EXA ES ให้ "ap 1/0" ทั้ง 8 ใบ (ไม่ใช่ค่าจริง)
AP_IMPLAUSIBLE_ABS = 20

GENERIC_HINT = ("ถ้าไม่รู้รุ่น: ค่าที่ลงท้าย L หรือ L/h ให้แปลงเป็น mL / mL/h (×1000). "
                "AP/VP/TMP ที่แสดงเป็นแท่งไฟ ไม่ใช่ตัวเลข → null")

CONF_MIN = 0.70          # ต่ำกว่านี้ = ไม่ใส่ลงช่อง (ให้พยาบาลพิมพ์)
LITER_FIELDS = ("uf_removed", "uf_goal", "uf_rate")


def profile_for(model):
    return MACHINE_PROFILES.get((model or "").strip().lower())


def model_choices():
    return [{"id": k, "label": v["label"], "brand": v["brand"]} for k, v in MACHINE_PROFILES.items()]


def guess_model(brand=None, model_text=None):
    """ทะเบียนเครื่อง (brand/model) → รหัสรุ่น; ไม่ตรงอะไรเลย → None"""
    txt = f"{brand or ''} {model_text or ''}".upper().replace("-", "").replace(" ", "")
    if not txt.strip():
        return None
    order = ["nikkiso_dbb27c", "nikkiso_dbb27", "nikkiso_dbb07", "nikkiso_exa",
             "fresenius_5008s", "fresenius_4008s", "fresenius_4008b"]
    for mid in order:
        for kw in MACHINE_PROFILES[mid]["keywords"]:
            if kw.upper().replace("-", "").replace(" ", "") in txt:
                return mid
    if "4008" in txt:
        return "fresenius_4008s" if "S" in txt.split("4008")[-1][:1] else "fresenius_4008b"
    return None


def build_prompt(model):
    p = profile_for(model)
    keys = ", ".join(f'"{k}"' for k in FIELDS)
    lines = [
        "นี่คือรูปหน้าจอเครื่องฟอกไตในหน่วยไตเทียม อ่าน **เฉพาะตัวเลขบนจอ** แล้วตอบเป็น JSON เท่านั้น ห้ามมีข้อความอื่น",
        "ห้ามอ่านหรือตอบชื่อคน ป้าย สติกเกอร์ หรือข้อความใด ๆ นอกจากตัวเลขของเครื่อง",
        "รูปแบบ: {\"model_seen\": <ชื่อรุ่นที่เห็นบนเครื่อง หรือ null>, \"values\": {<field>: <number หรือ null>}, "
        "\"confidence\": {<field>: 0.0–1.0}, \"unreadable_reason\": <ข้อความสั้น ๆ หรือ null>}",
        f"field ที่รับ: {keys}",
        "หน่วยที่ต้องการ: uf_removed/uf_goal = mL, uf_rate = mL/h, time_left_min = นาที (H:MM → นาที), bfr/dfr = mL/min, "
        "ap/vp/tmp = mmHg (ติดลบได้), conductivity = mS/cm, dialysate_temp = °C, heparin_rate = mL/h",
        "ตัวเลข 7-segment สับได้ง่าย 8↔0, 6↔5, 1↔7, 3↔9 — ถ้าไม่มั่นใจให้ลด confidence ต่ำกว่า 0.7 หรือใส่ null ห้ามเดา",
        "ค่าที่ไม่มีบนจอรุ่นนี้ หรือแสดงเป็นแท่งไฟ/แท่งกราฟ ให้ใส่ null (ห้ามประมาณจากแท่ง)",
    ]
    if p:
        lines.append(f"รุ่นเครื่อง (พยาบาลเลือก): {p['label']} — {p['hint']}")
        if p["bargraph"]:
            lines.append("รุ่นนี้ฟิลด์ต่อไปนี้เป็นแท่งไฟ ตอบ null เสมอ: " + ", ".join(p["bargraph"]))
    else:
        lines.append(GENERIC_HINT)
    return "\n".join(lines)


# ── ฉ (1 ธ.ค. 2569): เกณฑ์มั่นใจรายช่อง/รายรุ่น จากผลวัดจริง ───────────────────────────────
# ค่า: {"<model>:<field>": 0.8, "<field>": 0.75} · ว่าง = CONF_MIN เดิมทุกช่อง (เหมือนเดิม 100%)
# ตั้งจากหน้า 📷📊 ความแม่นอ่านจอ (แพทย์กด "ใช้เกณฑ์ที่แนะนำ") → hd_settings mc_conf_overrides
CONF_OVERRIDES = {}
CONF_BOUNDS = (0.50, 0.97)


def parse_overrides(text):
    """JSON → dict ที่ผ่านการตรวจ (key รู้จัก · ค่าอยู่ในขอบ) · ผิดรูป = {}"""
    try:
        d = json.loads(text) if isinstance(text, str) else (text or {})
    except Exception:
        return {}
    out = {}
    if not isinstance(d, dict):
        return out
    for key, v in d.items():
        key = str(key).strip().lower()
        fld = key.split(":", 1)[-1]
        if fld not in FIELDS:
            continue
        if ":" in key and key.split(":", 1)[0] not in MACHINE_PROFILES:
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        out[key] = round(max(CONF_BOUNDS[0], min(CONF_BOUNDS[1], v)), 2)
    return out


def set_overrides(text):
    global CONF_OVERRIDES
    CONF_OVERRIDES = parse_overrides(text)
    return CONF_OVERRIDES


def conf_min_for(field, model=None, overrides=None):
    ov = CONF_OVERRIDES if overrides is None else overrides
    m = (model or "").strip().lower()
    if m and f"{m}:{field}" in ov:
        return ov[f"{m}:{field}"]
    return ov.get(field, CONF_MIN)


def sanitize(raw, model):
    """ผล JSON จาก AI → {values, confidence, uncertain, dropped, model_seen, model_mismatch, reason}
    - แปลงลิตร→mL เมื่อค่าเล็กผิดปกติ (NIKKISO ส่ง 0.94) · ตัดค่านอกช่วง · ค่า confidence < CONF_MIN → uncertain (ไม่ใส่ช่อง)
    - ฟิลด์ที่รุ่นนั้นเป็นแท่ง → ตัดทิ้งเสมอ"""
    p = profile_for(model)
    vals = (raw or {}).get("values") or {}
    confs = (raw or {}).get("confidence") or {}
    out, conf_out, uncertain, dropped = {}, {}, [], []
    for k, spec in FIELDS.items():
        v = vals.get(k)
        if v is None or v == "":
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            dropped.append(k)
            continue
        if p and k in p["bargraph"]:
            dropped.append(k)
            continue
        # 26 พ.ย.: ค่าที่รุ่นนั้น "ไม่มีบนจอ" (เช่น AP บน DBB-07 ที่ AI ส่ง -1/0 มา) → ตัดทิ้ง
        # (sbp/dbp/hr มาจากเครื่องวัดความดันข้างเครื่องได้ จึงไม่ตัด)
        if p and k not in p["numeric"] and k not in ("sbp", "dbp", "hr"):
            dropped.append(k)
            continue
        # ลิตร → mL (NIKKISO / EXA): UF ที่น้อยกว่า 20 ไม่มีทางเป็น mL จริง
        if k in LITER_FIELDS and 0 < abs(v) < 20:
            v = v * 1000
        if k == "time_left_min" and 0 < v < 10 and float(v) != int(v):
            v = int(v) * 60 + round((v - int(v)) * 100)   # 1.47 (h.mm) → 107
        lo, hi = spec["range"]
        if not (lo <= v <= hi):
            dropped.append(k)
            continue
        c = confs.get(k)
        try:
            c = max(0.0, min(1.0, float(c))) if c is not None else 0.5
        except (TypeError, ValueError):
            c = 0.5
        v = round(v, 1) if k in ("conductivity", "dialysate_temp", "heparin_rate") else round(v)
        if k == "ap" and abs(v) < AP_IMPLAUSIBLE_ABS:
            dropped.append("ap")          # 0/±1 ไม่ใช่ค่า AP จริง (จอไม่โชว์/อ่านสัญลักษณ์)
            continue
        if c < conf_min_for(k, model):
            uncertain.append({"field": k, "value": v, "confidence": round(c, 2)})
            continue
        out[k] = v
        conf_out[k] = round(c, 2)
    seen = (raw or {}).get("model_seen")
    mismatch = False
    if seen and p:
        g = guess_model(model_text=str(seen))
        mismatch = bool(g and g != model)
    uf_check = uf_math_check(out, uncertain)
    return {"values": out, "confidence": conf_out, "uncertain": uncertain, "dropped": dropped,
            "model_seen": seen, "model_mismatch": mismatch, "uf_check": uf_check,
            "reason": (raw or {}).get("unreadable_reason")}


UF_MATH_TOL = 0.12   # ±12% — เครื่องปัดอัตราเป็นหลักสิบ/เวลาเป็นนาที


def uf_math_check(values, uncertain):
    """🧮 26 พ.ย. 2569 (จากผลทดสอบ DBB-27 25 ใบ): จอที่มี UF goal/removed/rate/เวลาเหลือ ตรวจตัวเองได้
    ด้วยสมการ  rate × เวลาเหลือ ≈ goal − removed
    - uf_rate ที่ AI "ไม่แน่ใจ" แต่ตรงสมการ (±12%) → ยกเป็นค่ามั่นใจ (ใบ 6: 1050, ใบ 9: 370, ใบ 14: 30 ล้วนตรง)
    - uf_rate ที่ AI มั่นใจ แต่ผิดสมการ >35% → ย้ายไป "ไม่แน่ใจ" (จับอ่านผิด)
    - time_left_min ที่ AI "ไม่แน่ใจ" แต่ตรงสมการ (±12%) → ยกเป็นค่ามั่นใจ (Fresenius 5008S 5/8 ใบ)
    แก้ dict ในที่ · คืน {"status": ok|promoted|demoted|skip, "expected": …}"""
    goal, rem, t = values.get("uf_goal"), values.get("uf_removed"), values.get("time_left_min")
    if goal is None or rem is None:
        return {"status": "skip"}
    need = goal - rem
    rate = values.get("uf_rate")
    if (not t or t <= 0) and rate and need > 0:
        # 🧮 Fresenius 5008S live test 26 พ.ย. 2569: เวลาเหลือ (hh:mm บนจอ) ถูก AI ตีว่า "ไม่แน่ใจ" 5/8 ใบ
        # ทั้งที่ตรงสมการทุกใบ → ถ้า rate × t/60 ≈ goal − removed (±12%) ยกเวลาเหลือเป็นค่ามั่นใจ
        for u in list(uncertain):
            tv = u.get("value")
            if u.get("field") == "time_left_min" and tv and tv > 0 and abs(rate * tv / 60.0 - need) / need <= UF_MATH_TOL:
                uncertain.remove(u)
                values["time_left_min"] = tv
                return {"status": "promoted", "field": "time_left_min", "expected": round(need / tv * 60.0), "value": tv,
                        "note": f"เวลาเหลือ {tv} นาที ยืนยันด้วยสมการ ({rate} mL/h × {tv} นาที ≈ {need:.0f} mL ที่ต้องดึงอีก)"}
        return {"status": "skip"}
    if not t or t <= 0:
        return {"status": "skip"}
    if need <= 0:
        return {"status": "skip", "note": "ครบเป้าแล้ว"}
    expected = need / t * 60.0
    if rate is None:
        for u in list(uncertain):
            if u.get("field") == "uf_rate" and u.get("value") and abs(u["value"] - expected) / expected <= UF_MATH_TOL:
                uncertain.remove(u)
                values["uf_rate"] = u["value"]
                return {"status": "promoted", "expected": round(expected), "value": u["value"],
                        "note": f"UF rate {u['value']} ยืนยันด้วยสมการ (ต้องดึงอีก {need:.0f} mL ใน {t} นาที ≈ {expected:.0f} mL/h)"}
        return {"status": "skip", "expected": round(expected)}
    if abs(rate - expected) / expected > 0.35 and abs(rate - expected) > 60:
        values.pop("uf_rate", None)
        uncertain.append({"field": "uf_rate", "value": rate, "confidence": 0.5,
                          "note": f"ไม่ตรงสมการ: ต้องดึงอีก {need:.0f} mL ใน {t} นาที ≈ {expected:.0f} mL/h"})
        return {"status": "demoted", "expected": round(expected), "value": rate}
    return {"status": "ok", "expected": round(expected), "value": rate}


# ── กัน 502: อ่านรูปพร้อมกันได้จำกัด (Claude Vision ค้าง thread ได้นานสุด = timeout) ─────────────
VISION_SLOTS = threading.BoundedSemaphore(2)
VISION_TIMEOUT_S = 25


def read_with_claude(img_bytes, model, api_key, ai_model_id, post_fn=None):
    """เรียก Claude Vision 1 ครั้ง → sanitize(). คืน None ถ้าไม่มี key / คิวเต็ม (raise RuntimeError('busy')) / อ่านไม่ได้"""
    import base64
    import io
    if not api_key:
        return None
    try:
        from PIL import Image, ImageOps
        im = ImageOps.exif_transpose(Image.open(io.BytesIO(img_bytes))).convert("RGB")
        if max(im.size) > 1568:
            im.thumbnail((1568, 1568))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        img_bytes = buf.getvalue()
    except Exception:
        pass
    body = json.dumps({
        "model": ai_model_id, "max_tokens": 4000,   # 26 พ.ย.: 1200 ถูกใช้หมดไปกับการ "คิด" ของรุ่นใหม่ → JSON ขาด → อ่านไม่ได้ ~40%
        "messages": [{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                         "data": base64.b64encode(img_bytes).decode()}},
            {"type": "text", "text": build_prompt(model)},
        ]}],
    }).encode("utf-8")
    if not VISION_SLOTS.acquire(blocking=False):
        raise RuntimeError("busy")
    try:
        if post_fn is None:
            import requests as _rq
            post_fn = lambda b: _rq.post("https://api.anthropic.com/v1/messages",
                                         headers={"x-api-key": api_key, "anthropic-version": "2023-06-01",
                                                  "content-type": "application/json"},
                                         data=b, timeout=VISION_TIMEOUT_S)
        resp = post_fn(body)
    finally:
        VISION_SLOTS.release()
    if getattr(resp, "status_code", 0) != 200:
        logger.info("machine-screen claude HTTP %s", getattr(resp, "status_code", "?"))
        return None
    rj = resp.json()
    txt = "".join(x.get("text", "") for x in (rj.get("content") or []) if x.get("type") == "text").strip()
    raw = extract_json(txt)
    if raw is None:
        logger.warning("machine-screen claude: no JSON (stop=%s, len=%s): %s",
                       rj.get("stop_reason"), len(txt), txt[:160].replace("\n", " "))
        return None
    if isinstance(raw, dict) and "values" not in raw:        # รูปแบบเก่า (flat) → ห่อ
        raw = {"values": raw, "confidence": {}}
    out = sanitize(raw, model)
    out["raw_text_len"] = len(txt)
    return out


def extract_json(txt):
    """ดึง JSON object ตัวแรกออกจากข้อความ (รองรับ ```json … ```, ข้อความนำหน้า, และ JSON ที่ถูกตัดท้าย → None)"""
    if not txt:
        return None
    t = txt.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    try:
        return json.loads(t)
    except Exception:
        pass
    i = t.find("{")
    if i < 0:
        return None
    # หาวงเล็บปิดที่สมดุล
    depth = 0
    for j in range(i, len(t)):
        if t[j] == "{":
            depth += 1
        elif t[j] == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(t[i:j + 1])
                except Exception:
                    return None
    return None


# ── ตัวอย่างเฉลย: AI อ่าน vs พยาบาลยืนยัน ───────────────────────────────────────────────
TOLERANCE = {"uf_removed": 10, "uf_goal": 10, "uf_rate": 10, "time_left_min": 2, "bfr": 5, "dfr": 10,
             "ap": 5, "vp": 5, "tmp": 5, "conductivity": 0.15, "dialysate_temp": 0.15,
             "sbp": 2, "dbp": 2, "hr": 2, "heparin_rate": 0.15}


def outcome_of(field, ai_value, nurse_value):
    """ok = ตรง (ภายใน tolerance) · wrong = AI ให้ค่าแต่พยาบาลแก้ · blank = AI ไม่ให้ค่า พยาบาลกรอกเอง · unused = AI ให้ค่า พยาบาลไม่ใช้"""
    if ai_value is None and nurse_value is None:
        return None
    if ai_value is None:
        return "blank"
    if nurse_value is None:
        return "unused"
    return "ok" if abs(float(ai_value) - float(nurse_value)) <= TOLERANCE.get(field, 0) else "wrong"


def record_samples(cur, session_id, model, ai_values, ai_conf, nurse_values, read_id, nurse_id=None, filled=None):
    """บันทึกตัวอย่างต่อฟิลด์ (ตัวเลขอย่างเดียว) → จำนวนแถวที่บันทึก
    filled (ฉ 1 ธ.ค.) = รายชื่อช่องที่ AI "ใส่ลงช่องให้เอง" · None = client เก่า (ไม่รู้ → NULL)"""
    n = 0
    fset = set(filled) if filled is not None else None
    for k in FIELDS:
        a = ai_values.get(k) if ai_values else None
        v = nurse_values.get(k) if nurse_values else None
        oc = outcome_of(k, a, v)
        if oc is None:
            continue
        c = (ai_conf or {}).get(k)
        f = None if fset is None else (k in fset and a is not None)
        cur.execute("SAVEPOINT ocr_s")
        try:
            cur.execute("""INSERT INTO hd_ocr_samples (session_id, machine_model, field, ai_value, confidence, nurse_value,
                                                       outcome, read_id, nurse_id, filled)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        (session_id, (model or "")[:40] or None, k, a, c, v, oc, (read_id or "")[:40] or None, nurse_id, f))
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT ocr_s")   # ยังไม่มีคอลัมน์ filled → แบบเดิม
            cur.execute("""INSERT INTO hd_ocr_samples (session_id, machine_model, field, ai_value, confidence, nurse_value,
                                                       outcome, read_id, nurse_id)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        (session_id, (model or "")[:40] or None, k, a, c, v, oc, (read_id or "")[:40] or None, nurse_id))
        cur.execute("RELEASE SAVEPOINT ocr_s")
        n += 1
    return n


BANDS = ((0.9, 1.01, "≥90%"), (0.8, 0.9, "80–89%"), (0.7, 0.8, "70–79%"), (0.0, 0.7, "<70%"))
SUGGEST_TARGET = 0.95     # เกณฑ์ที่แนะนำ = ต่ำสุดที่ทำให้ "ค่าที่ใส่ช่อง" ถูก ≥ 95%
SUGGEST_MIN_N = 10        # ตัวอย่างน้อยกว่านี้ = ยังไม่แนะนำ
THRESH_STEPS = (0.5, 0.6, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95)


def error_kind(field, ai, nurse):
    """ประเภทความผิด (ตัวเลขล้วน ไม่มีข้อมูลผู้ป่วย): scale (×10/×1000) · digit (หลักเดียวต่าง เช่น 8↔0) · sign · other"""
    try:
        a, b = float(ai), float(nurse)
    except (TypeError, ValueError):
        return "other"
    if b != 0 and a == -b:
        return "sign"
    for f in (10, 100, 1000):
        if b and (abs(a * f - b) <= TOLERANCE.get(field, 0) * 2 or abs(a / f - b) <= TOLERANCE.get(field, 0) * 2):
            return "scale"
    sa, sb = ("%g" % abs(a)), ("%g" % abs(b))
    if len(sa) == len(sb) and sum(1 for x, y in zip(sa, sb) if x != y) == 1:
        return "digit"
    return "other"


ERROR_TH = {"digit": "เลขหลักเดียวผิด (เช่น 8↔0, 6↔5)", "scale": "ผิดหลัก/หน่วย (×10, ลิตร↔mL)",
            "sign": "เครื่องหมาย +/−", "other": "ค่าอื่น/อ่านคนละช่อง"}


def suggest_threshold(pairs, target=SUGGEST_TARGET, min_n=SUGGEST_MIN_N):
    """pairs = [(confidence, is_ok)] ของครั้งที่ AI ให้ค่าและพยาบาลใช้ค่า → เกณฑ์ต่ำสุดที่ถูก ≥ target (n ≥ min_n)
    คืน {"threshold", "precision", "n", "coverage"} หรือ None (ตัวอย่างไม่พอ/ไม่มีเกณฑ์ไหนถึง)"""
    pairs = [(float(c), bool(ok)) for c, ok in pairs if c is not None]
    if len(pairs) < min_n:
        return None
    for t in THRESH_STEPS:
        sel = [ok for c, ok in pairs if c >= t]
        if len(sel) >= min_n and sum(sel) / len(sel) >= target:
            return {"threshold": t, "precision": round(sum(sel) / len(sel), 3), "n": len(sel),
                    "coverage": round(len(sel) / len(pairs), 3)}
    return None


def accuracy_report(cur, days=30):
    """สรุป ok/wrong/blank/unused ต่อรุ่นต่อฟิลด์ (เฉพาะที่พยาบาลยืนยันแล้ว)
    ฉ (1 ธ.ค.): + ภาพรวม · ช่วงความมั่นใจ · เกณฑ์ที่แนะนำ · ชนิดความผิด · แนวโน้มรายสัปดาห์"""
    since = datetime.utcnow() - timedelta(days=days)
    cur.execute("""SELECT COALESCE(machine_model,'unknown'), field, outcome, COUNT(*)
                   FROM hd_ocr_samples WHERE created_at >= %s AND outcome IS NOT NULL
                   GROUP BY 1, 2, 3""", (since,))
    rep = {}
    for model, field, oc, n in cur.fetchall():
        m = rep.setdefault(model, {"label": (profile_for(model) or {}).get("label", model), "fields": {}, "reads": 0})
        f = m["fields"].setdefault(field, {"ok": 0, "wrong": 0, "blank": 0, "unused": 0})
        f[oc] = f.get(oc, 0) + int(n)
    for m in rep.values():
        for f in m["fields"].values():
            tot = f["ok"] + f["wrong"] + f["blank"] + f["unused"]
            f["n"] = tot
            given = f["ok"] + f["wrong"] + f["unused"]
            f["precision"] = round(f["ok"] / given, 3) if given else None     # เมื่อ AI ให้ค่า ถูกกี่ %
            f["coverage"] = round(given / tot, 3) if tot else None            # AI ให้ค่าได้กี่ % ของครั้งที่พยาบาลกรอก
    cur.execute("""SELECT COALESCE(machine_model,'unknown'), COUNT(DISTINCT read_id) FROM hd_ocr_samples
                   WHERE created_at >= %s GROUP BY 1""", (since,))
    for model, n in cur.fetchall():
        if model in rep:
            rep[model]["reads"] = int(n)
    out = {"days": days, "models": rep}
    try:
        out.update(_report_extras(cur, since, rep))
    except Exception as e:     # ส่วนเสริมล้ม = ตารางเดิมยังแสดง
        logger.info("ocr report extras: %s", type(e).__name__)
        try:
            cur.connection.rollback()
        except Exception:
            pass
    return out


def _report_extras(cur, since, rep):
    cur.execute("""SELECT COALESCE(machine_model,'unknown'), field, ai_value, confidence, nurse_value, outcome, created_at
                   FROM hd_ocr_samples WHERE created_at >= %s AND outcome IS NOT NULL
                   ORDER BY created_at LIMIT 20000""", (since,))
    rows = cur.fetchall()
    filled_map = {}
    try:
        cur.execute("SAVEPOINT ocr_r")
        cur.execute("""SELECT COUNT(*) FILTER (WHERE filled IS TRUE), COUNT(*) FILTER (WHERE filled IS TRUE AND outcome = 'ok'),
                              COUNT(*) FILTER (WHERE filled IS NOT NULL)
                       FROM hd_ocr_samples WHERE created_at >= %s AND outcome IS NOT NULL""", (since,))
        fr = cur.fetchone() or (0, 0, 0)
        filled_map = {"filled": int(fr[0] or 0), "filled_ok": int(fr[1] or 0), "known": int(fr[2] or 0)}
        cur.execute("RELEASE SAVEPOINT ocr_r")
    except Exception:
        cur.execute("ROLLBACK TO SAVEPOINT ocr_r")
    tot = len(rows)
    ok = sum(1 for r in rows if r[5] == "ok")
    given = sum(1 for r in rows if r[5] in ("ok", "wrong", "unused"))
    wrong = sum(1 for r in rows if r[5] == "wrong")
    overall = {"n": tot, "ok": ok, "wrong": wrong, "blank": sum(1 for r in rows if r[5] == "blank"),
               "help_rate": round(ok / tot, 3) if tot else None,           # % ค่าที่พยาบาลไม่ต้องพิมพ์เอง (AI ถูก)
               "precision": round(ok / given, 3) if given else None,
               "filled_precision": (round(filled_map["filled_ok"] / filled_map["filled"], 3)
                                    if filled_map.get("filled") else None),
               "filled_n": filled_map.get("filled", 0)}
    # ช่วงความมั่นใจ + เกณฑ์แนะนำ ต่อรุ่นต่อช่อง
    pairs, bands, errs = {}, {}, {}
    for model, field, a, c, v, oc, _ts in rows:
        if oc in ("ok", "wrong") and c is not None:
            pairs.setdefault((model, field), []).append((float(c), oc == "ok"))
            for lo, hi, lab in BANDS:
                if lo <= float(c) < hi:
                    b = bands.setdefault(model, {}).setdefault(field, {}).setdefault(lab, [0, 0])
                    b[0] += 1
                    b[1] += 1 if oc == "ok" else 0
                    break
        if oc == "wrong":
            ek = error_kind(field, a, v)
            e = errs.setdefault(model, {}).setdefault(field, {})
            e[ek] = e.get(ek, 0) + 1
    suggest = []
    for (model, field), ps in pairs.items():
        cur_t = conf_min_for(field, model)
        sg = suggest_threshold(ps)
        if model in rep and field in rep[model]["fields"]:
            F = rep[model]["fields"][field]
            F["bands"] = {lab: {"n": x[0], "ok": x[1], "precision": round(x[1] / x[0], 3)}
                          for lab, x in (bands.get(model, {}).get(field, {}) or {}).items()}
            F["errors"] = errs.get(model, {}).get(field, {})
            F["threshold_now"] = cur_t
            F["threshold_suggest"] = sg
        if sg and model != "unknown" and abs(sg["threshold"] - cur_t) >= 0.05:
            suggest.append({"model": model, "field": field, "label": FIELDS.get(field, {}).get("label", field),
                            "now": cur_t, **sg})
    for model, fl in errs.items():
        for field, e in fl.items():
            if model in rep and field in rep[model]["fields"]:
                rep[model]["fields"][field].setdefault("errors", e)
    # แนวโน้มรายสัปดาห์ (จันทร์เป็นวันแรก เวลาไทย)
    weeks = {}
    for _m, _f, _a, _c, _v, oc, ts in rows:
        if ts is None:
            continue
        d = (ts + timedelta(hours=7)).date()
        wk = (d - timedelta(days=d.weekday())).isoformat()
        w = weeks.setdefault(wk, [0, 0, 0])
        w[0] += 1
        w[1] += 1 if oc == "ok" else 0
        w[2] += 1 if oc == "wrong" else 0
    trend = [{"week": k, "n": v[0], "help_rate": round(v[1] / v[0], 3) if v[0] else None, "wrong": v[2]}
             for k, v in sorted(weeks.items())]
    return {"overall": overall, "suggest": sorted(suggest, key=lambda x: (x["model"], x["field"])),
            "trend": trend, "overrides": dict(CONF_OVERRIDES), "conf_min": CONF_MIN, "error_th": ERROR_TH}


def new_read_id():
    return uuid.uuid4().hex[:16]
