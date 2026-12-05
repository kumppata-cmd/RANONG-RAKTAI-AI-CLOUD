"""💉 พจนานุกรม ESA กลาง — แหล่งเดียวของ "รหัสยา → ชื่อยา" และ "รูปแบบขนาดยา" (แพทย์อนุมัติ 5 ธ.ค. 2569)

ทำไมต้องมี: ESA ถูกเขียนหลายแบบในระบบ — รหัส (E4/H4/HM) ในทะเบียน LINE และไฟล์ Excel · ชื่อการค้าในหน้ารอบฟอก ·
ข้อความขนาดยาหลายรูปแบบ ("8000ū 2time/wk", "4000 IU x2/สัปดาห์", "hold") → แต่ละหน้าอ่านกันไม่ออก

ความหมายที่แพทย์ยืนยัน (5 ธ.ค. 2569)
    E4 = Epiao 4000 unit · H4 = Hemax 4000 unit · HM = Hema-plus 4000 unit · hypercrit = Hypercrit 4000 unit
    eposis = Eposis 10000 unit · H4+H10 = Hemax 4000 unit ร่วมกับ Hemax 10000 unit
    "8000ū 2time/wk" ในไฟล์พยาบาล = ยอดรวม 8000 unit/สัปดาห์ = ฉีดครั้งละ 4000 unit × 2 ครั้ง

รูปแบบที่เก็บในฐานข้อมูล (ไม่เปลี่ยนจากเดิม — ใช้คอลัมน์เดิม ไม่เพิ่มตาราง)
    hd_patient_mapping.esa_drug      ชื่อการค้า เช่น "Epiao" (ค่าเก่าที่เป็นรหัส "E4" ยังอ่านได้)
    hd_patient_mapping.esa_dose      "4000 IU x2/สัปดาห์" · "10000 IU ทุก 2 สัปดาห์" · "hold" · หรือข้อความกำหนดเอง
                                     → ตัวเลขแรก = ขนาดต่อครั้ง (ตรงกับที่ ESA Autopilot / Anemia Center / เงาสอง อ่านอยู่)
    hd_patient_mapping.esa_per_week  จำนวนครั้งต่อสัปดาห์ (0.5 = ทุก 2 สัปดาห์)

รูปแบบที่แสดงให้คนอ่าน (หน่วย unit อย่างเดียว ไม่ใช้ amp)
    "Epiao · 8000 unit/สัปดาห์ · ครั้งละ 4000 × 2 ครั้ง"

โมดูลนี้ไม่แตะฐานข้อมูล ไม่ส่ง LINE — เป็นตัวแปลง/ตัวจัดรูปแบบล้วน
"""
import re

BRANDS = ("Epiao", "Hemax", "Hema-plus", "Hypercrit", "Eposis", "Darbepoetin")

# รหัสย่อ → (ชื่อยา, ขนาดต่อครั้งตั้งต้น unit) — ตรงกับ ESA_CODE_MAP ของทะเบียนฝั่ง LINE
CODES = {
    "E4": ("Epiao", 4000), "H4": ("Hemax", 4000), "HM": ("Hema-plus", 4000), "HM4": ("Hema-plus", 4000),
    "H10": ("Hemax", 10000), "HYPERCRIT": ("Hypercrit", 4000), "EPOSIS": ("Eposis", 10000),
}
_BRAND_ALIASES = {
    "epiao": "Epiao", "hemax": "Hemax", "hemaplus": "Hema-plus", "hema-plus": "Hema-plus", "hypercrit": "Hypercrit",
    "eposis": "Eposis", "darbepoetin": "Darbepoetin", "aranesp": "Darbepoetin",
}
_DEFAULT_PER_INJECTION = {"Epiao": 4000, "Hemax": 4000, "Hema-plus": 4000, "Hypercrit": 4000, "Eposis": 10000}
MAX_LEN = 50          # ความยาวคอลัมน์ esa_drug / esa_dose


def _clean(v):
    return "" if v is None else re.sub(r"\s+", " ", str(v)).strip()


def _g(n):
    """ตัวเลขแบบไม่มีทศนิยมเกินจำเป็น: 4000.0 → '4000' · 0.5 → '0.5'"""
    return f"{float(n):g}"


def _one_drug(tok):
    """ชิ้นเดียว (ไม่มี +) → (ชื่อยา, ขนาดต่อครั้งตั้งต้น|None, รู้จักไหม)"""
    t = _clean(tok)
    if not t:
        return "", None, False
    hit = CODES.get(t.upper().replace(" ", ""))
    if hit:
        return hit[0], hit[1], True
    key = re.sub(r"[\s_]", "", t.lower())
    for alias, brand in _BRAND_ALIASES.items():
        if key == alias or key.startswith(alias):
            m = re.search(r"(\d[\d,]{2,})", t)                     # "Epiao 4000" → ขนาดจากข้อความ
            return brand, (int(m.group(1).replace(",", "")) if m else _DEFAULT_PER_INJECTION.get(brand)), True
    return t, None, False


def resolve_drug(raw):
    """รหัสหรือชื่อยา → {"brand", "per_injection", "known", "combo", "raw"}
    'E4' → Epiao/4000 · 'H4+H10' → 'Hemax 4000+10000' (combo — ระบบไม่คำนวณขนาดให้) · ชื่อที่ไม่รู้จัก → คืนตามที่เขียน
    แถวคำอธิบายในไฟล์ ('Eposis 3000………… Eposis 10000……') → ว่าง"""
    s = _clean(raw)
    if not s or "…" in s or ".." in s or len(s) > 30:
        return {"brand": "", "per_injection": None, "known": False, "combo": False, "raw": s}
    parts = [p for p in re.split(r"[+/,]", s) if _clean(p)]
    if len(parts) > 1:
        got = []
        for part in parts:
            t = _clean(part)
            if got and re.fullmatch(r"\d[\d,]{2,}", t):          # "Hemax 4000+10000" → ตัวเลขล้วน = ยาตัวเดียวกับชิ้นก่อนหน้า
                got.append((got[-1][0], int(t.replace(",", "")), got[-1][2]))
            else:
                got.append(_one_drug(t))
        brands = []
        for b, _, _ in got:
            if b and b not in brands:
                brands.append(b)
        if len(brands) == 1 and all(x[1] for x in got):
            brand = f"{brands[0]} " + "+".join(str(x[1]) for x in got)
        else:
            brand = "+".join(brands)
        return {"brand": brand[:MAX_LEN], "per_injection": None, "known": all(x[2] for x in got), "combo": True, "raw": s}
    brand, per, known = _one_drug(s)
    return {"brand": brand[:MAX_LEN], "per_injection": per, "known": known, "combo": False, "raw": s}


def brand_for_select(drug):
    """ชื่อยาสำหรับเลือกในรายการ (หน้ารอบฟอก / กล่องแก้ไข) — ไม่รู้จัก/ยาผสม = ''"""
    d = resolve_drug(drug)
    if d["combo"]:
        base = d["brand"].split(" ")[0].split("+")[0]
        return base if base in BRANDS else ""
    return d["brand"] if d["brand"] in BRANDS else ""


def compose_dose(per_injection, per_week=None, interval_weeks=None):
    """→ (ข้อความที่เก็บใน esa_dose, esa_per_week) — รูปแบบเดียวกับที่ทะเบียนประจำปีเขียนมาตลอด
    4000, 2 → ('4000 IU x2/สัปดาห์', 2.0) · 10000, interval 2 → ('10000 IU ทุก 2 สัปดาห์', 0.5) · 4000 → ('4000 IU', None)"""
    p = float(per_injection)
    if interval_weeks:
        m = float(interval_weeks)
        return f"{_g(p)} IU ทุก {_g(m)} สัปดาห์", round(1.0 / m, 2)
    if per_week:
        k = float(per_week)
        return f"{_g(p)} IU x{_g(k)}/สัปดาห์", k
    return f"{_g(p)} IU", None


_NUM = r"(\d[\d,]*(?:\.\d+)?)"
_UNIT = r"(?:\s*(?:iu|units?|u|ū|ยูนิต))?"
_RE_HOLD = re.compile(r"hold|งด|พักยา|\boff\b", re.I)
_RE_CANON = re.compile(_NUM + _UNIT + r"\s*[x×]\s*(\d+(?:\.\d+)?)\s*(?:ครั้ง)?\s*/\s*(?:สัปดาห์|สป\.?|wk|week)", re.I)
_RE_INTERVAL = re.compile(_NUM + _UNIT + r"\s*(?:ทุก|q)\s*(\d+)\s*(?:สัปดาห์|สป\.?|wk?s?|weeks?)", re.I)
_RE_NURSE = re.compile(_NUM + _UNIT + r"\s*(\d+)\s*(?:times?|ครั้ง)\s*/?\s*(?:wk|week|สัปดาห์|สป\.?)?", re.I)
_RE_WEEKLY = re.compile(_NUM + _UNIT + r"\s*/\s*(?:wk|week|สัปดาห์|สป\.?)", re.I)
_RE_BARE = re.compile(r"^" + _NUM + _UNIT + r"$", re.I)


def _f(s):
    return float(str(s).replace(",", ""))


def parse_dose(text, per_week=None):
    """ข้อความขนาดยา (รูปแบบใดก็ได้ที่มีในระบบ) → dict
        hold · per_injection · per_week · interval_weeks · weekly_total · custom (อ่านไม่ออก = True) · raw
    รูปแบบพยาบาล "8000ū 2time/wk" = ยอดรวม/สัปดาห์ ÷ จำนวนครั้ง · รูปแบบที่เก็บ "4000 IU x2/สัปดาห์" = ต่อครั้ง × ครั้ง
    หารไม่ลงตัว / มีเครื่องหมาย + / อ่านไม่ออก → custom (ระบบไม่เดา)"""
    s = _clean(text)
    out = {"hold": False, "per_injection": None, "per_week": None, "interval_weeks": None, "weekly_total": None,
           "custom": False, "raw": s}
    try:
        col_pw = float(per_week) if per_week not in (None, "") else None
    except (TypeError, ValueError):
        col_pw = None
    if not s:
        return out
    if _RE_HOLD.search(s):
        out["hold"] = True
        return out
    if "+" in s:
        out["custom"] = True
        return out
    m = _RE_CANON.search(s)
    if m:
        p, k = _f(m.group(1)), float(m.group(2))
        if p > 0 and k > 0:
            out.update(per_injection=p, per_week=k, weekly_total=p * k)
            return out
    m = _RE_INTERVAL.search(s)
    if m:
        p, iv = _f(m.group(1)), float(m.group(2))
        if p > 0 and iv > 0:
            out.update(per_injection=p, interval_weeks=iv, per_week=round(1.0 / iv, 2), weekly_total=p / iv)
            return out
    m = _RE_NURSE.search(s)
    if m:
        total, k = _f(m.group(1)), float(m.group(2))
        if total > 0 and k > 0 and (total / k) == int(total / k):
            out.update(per_injection=total / k, per_week=k, weekly_total=total)
            return out
        out["custom"] = True
        return out
    m = _RE_WEEKLY.search(s)
    if m:
        total = _f(m.group(1))
        out["weekly_total"] = total
        if col_pw and col_pw >= 1 and (total / col_pw) == int(total / col_pw):
            out.update(per_injection=total / col_pw, per_week=col_pw)
        return out
    m = _RE_BARE.match(s)
    if m:
        p = _f(m.group(1))
        out["per_injection"] = p
        if col_pw:
            if col_pw >= 1:
                out.update(per_week=col_pw, weekly_total=p * col_pw)
            else:
                out.update(per_week=col_pw, interval_weeks=round(1.0 / col_pw), weekly_total=p * col_pw)
        return out
    out["custom"] = True
    return out


def describe(drug, dose_text, per_week=None):
    """ข้อมูล ESA ที่เก็บไว้ → dict สำหรับแสดงผลและฟอร์ม (ไม่เปลี่ยนข้อมูล)
        brand · brand_select · drug_known · combo · hold · per_injection · per_week · interval_weeks · weekly_total ·
        custom (ยาหรือขนาดยาที่ระบบไม่รู้จัก) · dose_custom (เฉพาะขนาดยาอ่านไม่ออก) · dose_raw ·
        text (ข้อความเดียวที่ทุกหน้าใช้แสดง) · default_per_injection"""
    d = resolve_drug(drug)
    p = parse_dose(dose_text, per_week)
    brand = d["brand"]
    custom = bool(p["custom"] or (d["combo"] and not p["hold"]) or (brand and not d["known"] and not d["combo"]))
    bits = [brand] if brand else []
    if p["hold"]:
        bits.append("พักยา (hold)")
    elif p["custom"] or (d["combo"] and p["raw"]):
        bits.append(p["raw"])
    elif p["per_injection"] and p["interval_weeks"]:
        bits.append(f"ครั้งละ {_g(p['per_injection'])} unit ทุก {_g(p['interval_weeks'])} สัปดาห์")
    elif p["per_injection"] and p["per_week"]:
        bits.append(f"{_g(p['weekly_total'])} unit/สัปดาห์")
        bits.append(f"ครั้งละ {_g(p['per_injection'])} × {_g(p['per_week'])} ครั้ง")
    elif p["per_injection"]:
        bits.append(f"ครั้งละ {_g(p['per_injection'])} unit (ยังไม่ระบุความถี่)")
    elif p["weekly_total"]:
        bits.append(f"{_g(p['weekly_total'])} unit/สัปดาห์ (ยังไม่ระบุจำนวนครั้ง)")
    text = " · ".join(b for b in bits if b)
    if custom and text and not p["hold"]:
        text += " (กำหนดเอง)"
    return {
        "brand": brand, "brand_select": brand_for_select(drug), "drug_known": d["known"], "combo": d["combo"],
        "hold": p["hold"], "per_injection": p["per_injection"], "per_week": p["per_week"],
        "interval_weeks": p["interval_weeks"], "weekly_total": p["weekly_total"], "custom": custom,
        "dose_custom": bool(p["custom"]), "dose_raw": p["raw"], "text": text or "-",
        "default_per_injection": d["per_injection"],
    }


def from_form(form):
    """ฟอร์ม ESA ของกล่องแก้ไขคนไข้ → ({"esa_drug", "esa_dose", "esa_per_week"}, None) หรือ (None, ข้อความผิดพลาด)
    form = {drug, mode: 'none'|'regimen'|'hold'|'custom', per_injection, per_week, interval_weeks, custom_text}
    - none   = ไม่ได้รับ ESA → ล้างทั้ง 3 ช่อง
    - hold   = พักยา → esa_dose = 'hold' (คงความถี่เดิม)
    - custom = เก็บข้อความตามที่พิมพ์ ไม่แปลง"""
    form = form or {}
    mode = _clean(form.get("mode")).lower()
    if mode not in ("none", "regimen", "hold", "custom"):
        return None, "รูปแบบฟอร์ม ESA ไม่ถูกต้อง"
    if mode == "none":
        return {"esa_drug": "", "esa_dose": "", "esa_per_week": None}, None
    drug_raw = _clean(form.get("drug"))
    if not drug_raw:
        return None, "ต้องเลือกยา ESA"
    if len(drug_raw) > MAX_LEN:
        return None, f"ชื่อยายาวเกิน {MAX_LEN} ตัวอักษร"
    brand = resolve_drug(drug_raw)["brand"] or drug_raw
    out = {"esa_drug": brand[:MAX_LEN]}
    if mode == "hold":
        out["esa_dose"] = "hold"
        return out, None
    if mode == "custom":
        txt = _clean(form.get("custom_text"))
        if not txt:
            return None, "ต้องพิมพ์ขนาดยา (กำหนดเอง)"
        if len(txt) > MAX_LEN:
            return None, f"ขนาดยายาวเกิน {MAX_LEN} ตัวอักษร"
        out["esa_dose"] = txt
        pw = parse_dose(txt).get("per_week")
        if pw:
            out["esa_per_week"] = pw
        return out, None
    try:
        per = float(str(form.get("per_injection") or "").replace(",", ""))
    except ValueError:
        return None, "ขนาดต่อครั้งต้องเป็นตัวเลข"
    if not (500 <= per <= 40000):
        return None, "ขนาดต่อครั้งต้องอยู่ระหว่าง 500–40000 unit"
    iv, pw = form.get("interval_weeks"), form.get("per_week")
    try:
        iv = float(iv) if iv not in (None, "") else None
        pw = float(pw) if pw not in (None, "") else None
    except (TypeError, ValueError):
        return None, "ความถี่ต้องเป็นตัวเลข"
    if iv:
        if iv not in (2.0, 3.0, 4.0):
            return None, "ฉีดทุกกี่สัปดาห์ เลือกได้ 2, 3 หรือ 4"
        out["esa_dose"], out["esa_per_week"] = compose_dose(per, interval_weeks=iv)
    elif pw:
        if pw not in (1.0, 2.0, 3.0):
            return None, "จำนวนครั้งต่อสัปดาห์ เลือกได้ 1, 2 หรือ 3"
        out["esa_dose"], out["esa_per_week"] = compose_dose(per, per_week=pw)
    else:
        return None, "ต้องเลือกความถี่"
    return out, None


def normalize_code(raw):
    """สำหรับทะเบียนประจำปี (Excel): รหัส/ชื่อยา → (ชื่อยา, ขนาดต่อครั้งเป็นข้อความ)
    'E4' → ('Epiao', '4000 IU') · 'HM' → ('Hema-plus', '4000 IU') · 'H4+H10' → ('Hemax 4000+10000', '4000+10000 IU')
    ชื่อที่ไม่รู้จัก → (ตามที่เขียน, '') · แถวคำอธิบาย → ('', '')"""
    d = resolve_drug(raw)
    if not d["brand"]:
        return "", ""
    if d["combo"]:
        m = re.search(r"(\d[\d+]*\d)$", d["brand"])
        return d["brand"], (m.group(1) + " IU") if m else ""
    return d["brand"], (f"{_g(d['per_injection'])} IU" if d["per_injection"] else "")


def parse_regimen(raw):
    """คอลัมน์ "จำนวนการฉีด" ของพยาบาล → dict เดิมของ registry_import (weekly_iu, per_week, dose_iu, text) หรือ {"hold": True}
    '8000ū 2time/wk' → 8000 / 2 / 4000 / '4000 IU x2/สัปดาห์' · '10000ū q 2 wk' → 5000 / 0.5 / 10000 · อ่านไม่ออก → None"""
    s = _clean(raw)
    if not s:
        return None
    p = parse_dose(s)
    if p["hold"]:
        return {"hold": True, "text": "hold"}
    if p["custom"] or not p["per_injection"]:
        if p["weekly_total"]:                       # "8000 IU/wk" ไม่บอกจำนวนครั้ง → ถือเป็น 1 ครั้ง/สัปดาห์ (พฤติกรรมเดิม)
            text, pw = compose_dose(p["weekly_total"], per_week=1)
            return {"weekly_iu": round(p["weekly_total"]), "per_week": 1.0, "dose_iu": round(p["weekly_total"]), "text": text}
        return None
    if p["interval_weeks"]:
        text, pw = compose_dose(p["per_injection"], interval_weeks=p["interval_weeks"])
    else:
        pw = p["per_week"] or 1.0
        text, pw = compose_dose(p["per_injection"], per_week=pw)
    return {"weekly_iu": round(p["per_injection"] * pw), "per_week": pw, "dose_iu": round(p["per_injection"]), "text": text}
