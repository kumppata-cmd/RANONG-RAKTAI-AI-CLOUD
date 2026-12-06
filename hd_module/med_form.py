"""💊 Lab→Order → รายการยา: จับคู่ตามตัวยา · ฟอร์มยืนยันก่อนลงรายการยา · คอร์สและนัดตรวจซ้ำ
แพทย์อนุมัติ 7 ธ.ค. 2569 (ชุด 1–3) — "ใช้งานง่าย ไม่ซับซ้อน แต่ต้องแม่นยำถูกต้อง ตรงกับคำสั่งของแพทย์"

ชุด 1 (แก้บั๊ก — มีผลเสมอ): เดิมสะพาน Autopilot → รายการยา จับคู่เป็น "กลุ่มยา" → สั่งเหล็ก IV ไปแก้แถวเหล็กกิน,
        สั่ง Vitamin D2 ไปแก้แถว calcitriol · ใหม่: ident() บอก "ตัวยา + ทางให้" — ตรงตัวเดียวจึงแก้ ไม่ตรง = เพิ่มแถวใหม่ ไม่เขียนทับยาคนละตัว
ชุด 2 (⚙️ ap_med_form · ค่าเริ่ม off): กดอนุมัติ → ฟอร์ม "ลงรายการยา" (ชื่อยา · ขนาด · ทางให้ · ความถี่ · ระยะเวลา · นัดตรวจซ้ำ)
        ระบบเติมให้จากข้อความคำสั่ง แพทย์แก้แล้วยืนยันครั้งเดียว → ลงรายการยาตาม "ช่องที่แพทย์ยืนยัน" ทุกตัวอักษร (ไม่เดา ไม่ตัดข้อความ)
ชุด 3: เก็บวันครบคอร์ส + วันนัดตรวจซ้ำ → ถึงกำหนดขึ้นรายการ "ถึงกำหนดทบทวน" ให้แพทย์ตัดสิน (หยุด / ให้ต่อ / ตรวจแล้ว) — ระบบไม่หยุดยาเอง

ไม่ลบข้อมูล (ปิดแถว + เก็บเหตุผล) · ไม่แตะ server.py · ปิดสวิตช์ = หน้าจอและขั้นตอนเหมือนเดิม
"""
import logging
import re
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

SWITCH = "ap_med_form"

SQL = [
    "ALTER TABLE hd_medication_orders ADD COLUMN IF NOT EXISTS course_end DATE",
    "ALTER TABLE hd_medication_orders ADD COLUMN IF NOT EXISTS recheck_date DATE",
    "ALTER TABLE hd_medication_orders ADD COLUMN IF NOT EXISTS recheck_note VARCHAR(120)",
]
_ready = {"ok": False}

MAXLEN = {"drug_name": 100, "dose": 50, "route": 20, "frequency": 50, "recheck_note": 120}
ROUTES = ("IV", "PO", "SC", "IM")
DUE_SOON_DAYS = 7

# ── ตัวยา (ident) ─────────────────────────────────────────────────────────────
# เรียงจากเจาะจงไปกว้าง · คำใน words เป็นตัวพิมพ์เล็ก
_IDENT_TABLE = [
    ("iron_iv", "iron", ("iron sucrose", "venofer", "ferric carboxymaltose", "ferinject", "iron dextran", "cosmofer", "isomaltoside", "monofer",
                         "ferric hydroxide sucrose", "sucroferric iv")),
    ("iron_po", "iron", ("ferrous", "fbc", "ferli", "polymaltose", "maltofer", "ferro-", "ferrosan", "feso4", "f-tab")),
    ("vitd_active", "vitd", ("calcitriol", "rocaltrol", "alfacalcidol", "alphacalcidol", "one-alpha", "one alpha", "alpha d3", "alpha-d3", "bon-one",
                             "bon one", "paricalcitol", "zemplar", "doxercalciferol")),
    ("vitd_nutri", "vitd", ("vitamin d2", "vit d2", "vit.d2", "vitd2", "ergocalciferol", "vitamin d3", "vit d3", "vit.d3", "vitd3", "cholecalciferol",
                            "calciferol", "วิตามินดี2", "วิตามินดี 2", "วิตามินดี3", "วิตามินดี 3")),
    ("cinacalcet", "pth", ("cinacalcet", "regpara", "mimpara", "sensipar")),
    ("binder_caco3", "binder", ("calcium carbonate", "caco3", "ca co3", "ca-co3", "chalkcap", "chalk cap", "calcium carb", "แคลเซียมคาร์บอเนต")),
    ("binder_ca_acetate", "binder", ("calcium acetate", "phoslo")),
    ("binder_sevelamer", "binder", ("sevelamer", "renvela", "renagel")),
    ("binder_lanthanum", "binder", ("lanthanum", "fosrenol")),
    ("binder_alum", "binder", ("aluminium hydroxide", "aluminum hydroxide", "alum milk", "al(oh)3")),
]
_GENERIC_IRON = ("iron", "เหล็ก", "ธาตุเหล็ก")
_IV_HINT = re.compile(r"(?<![a-z])(iv|i\.v\.|intraven\w*)(?![a-z])|ฉีด|ทางเส้น|หลังฟอก|ระหว่างฟอก|ทุกรอบฟอก", re.I)
_PO_HINT = re.compile(r"(?<![a-z])(po|p\.o\.|oral|orally|tab|tabs|cap|caps)(?![a-z])|กิน|รับประทาน|เม็ด|แคปซูล", re.I)

GROUPS_FOR_ACTION = {"iron_iv": ("iron",), "iron_hold": ("iron",), "binder_up": ("binder",), "binder_hold": ("binder",),
                     "pth_treat": ("vitd", "pth"), "vitd_supp": ("vitd",), "vitd_active_hold": ("vitd", "pth"), "ca_review": ("binder", "vitd")}
DISPLAY = {"iron_iv": "Iron sucrose", "iron_po": "Ferrous fumarate", "vitd_active": "Calcitriol", "vitd_nutri": "Vitamin D2", "cinacalcet": "Cinacalcet",
           "binder_caco3": "CaCO3", "binder_ca_acetate": "Calcium acetate", "binder_sevelamer": "Sevelamer", "binder_lanthanum": "Lanthanum",
           "binder_alum": "Aluminium hydroxide"}
IDENT_TH = {"iron_iv": "เหล็ก IV", "iron_po": "เหล็กชนิดกิน", "vitd_active": "active vitamin D", "vitd_nutri": "วิตามินดี (D2/D3)", "cinacalcet": "cinacalcet",
            "binder_caco3": "CaCO3", "binder_ca_acetate": "calcium acetate", "binder_sevelamer": "sevelamer", "binder_lanthanum": "lanthanum",
            "binder_alum": "aluminium hydroxide"}
DEFAULT_ROUTE = {"iron_iv": "IV", "iron_po": "PO", "vitd_active": "PO", "vitd_nutri": "PO", "cinacalcet": "PO"}


def _thai_today():
    return (datetime.now(timezone.utc) + timedelta(hours=7)).date()


def is_on(get_setting):
    try:
        return str(get_setting(SWITCH, "off") or "off").strip().lower() in ("on", "true", "1", "yes")
    except Exception:
        return False


def ensure(cur):
    if _ready["ok"]:
        return
    for q in SQL:
        cur.execute(q)
    _ready["ok"] = True


def ident(name, route="", extra=""):
    """→ (ident, group) ของยา · (None, None) = ไม่รู้จัก/กำกวม (ผู้เรียกต้องไม่เดา)
    เหล็ก: ชื่อเจาะจงชนะทางให้ · ชื่อกว้าง ("iron", "เหล็ก") ใช้ทางให้/ข้อความประกอบตัดสิน · ตัดสินไม่ได้ = กำกวม"""
    s = f" {name or ''} ".lower()
    for key, grp, words in _IDENT_TABLE:
        if any(w in s for w in words):
            return key, grp
    if any(re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", s) for w in _GENERIC_IRON):
        ctx = f"{route or ''} {extra or ''} {name or ''}"
        iv, po = bool(_IV_HINT.search(ctx)), bool(_PO_HINT.search(ctx))
        if iv and not po:
            return "iron_iv", "iron"
        if po and not iv:
            return "iron_po", "iron"
        return None, "iron"
    return None, None


def row_ident(row):
    """row = dict(id, drug, category, dose, route, frequency)"""
    return ident(row.get("drug"), row.get("route"), f"{row.get('dose') or ''} {row.get('frequency') or ''}")


# ── เติมฟอร์มจากข้อความคำสั่ง (ช่วยกรอกเท่านั้น — แพทย์เห็นและแก้ได้ทุกช่องก่อนยืนยัน) ─────────
_DOSE_RE = re.compile(r"(\d[\d,\.]*(?:\s*[–-]\s*\d[\d,\.]*)?\s*(?:mg|mcg|µg|ug|g|iu|unit|units|u|ml|cap|caps|tab|tabs|เม็ด|แคปซูล|มก\.?|กรัม)"
                      r"(?![a-z])(?:\s*/\s*(?:วัน|day|kg))?)", re.I)
_DAYS = r"(?:จันทร์|อังคาร|พุธ|พฤหัส(?:บดี)?|ศุกร์|เสาร์|อาทิตย์)"
_FREQ_PATTERNS = [
    r"ทุกวัน" + _DAYS + r"(?:\s*(?:,|และ)?\s*" + _DAYS + r")*",
    r"สัปดาห์ละ\s*\d*\s*ครั้ง", r"เดือนละ\s*\d*\s*ครั้ง", r"วันละ\s*\d+\s*ครั้ง", r"ทุก\s*\d+\s*(?:week|weeks|wk|สัปดาห์|วัน|เดือน|month|months)",
    r"ทุกรอบฟอก", r"หลังฟอก(?:ทุกครั้ง)?", r"ระหว่างฟอก", r"ก่อนนอน", r"พร้อมอาหาร|กับอาหาร", r"ทุกวัน",
    r"\d\s*x\s*\d(?:\s*(?:pc|ac|hs))?(?![a-z\d])",
    r"(?<![a-z])(?:od|bid|tid|qid|hs|qod|weekly|monthly|daily|q\d+h|pc|ac)(?![a-z])", r"\d\s*x\s*/?\s*(?:wk|week|สัปดาห์)",
]
_FREQ_RE = re.compile("|".join(f"(?:{p})" for p in _FREQ_PATTERNS), re.I)
_COUNT_RE = re.compile(r"(?:×|x|\*)\s*(\d+)\s*ครั้ง", re.I)
_DUR_RE = re.compile(r"(?:×|x|\*|นาน|ติดต่อกัน|เป็นเวลา|for)\s*(\d+)\s*(สัปดาห์|week|weeks|wk|wks|เดือน|month|months|mo)", re.I)
_RECHECK_RE = re.compile(r"(?:ตรวจ(?:ซ้ำ)?|f/?u|follow\s*-?\s*up|นัด(?:ตรวจ)?|recheck)\s*([^\d\n]{0,40}?)\s*(?:ซ้ำ)?\s*(?:ใน|อีก|ที่)?\s*(\d+)(?:\s*[–-]\s*(\d+))?\s*"
                         r"(สัปดาห์|week|weeks|wk|เดือน|month|months)", re.I)
_RECHECK_BARE_RE = re.compile(r"ตรวจ\s*([^\d\n]{0,30}?)\s*ซ้ำ|recheck|f/?u", re.I)
_RECHECK_DEFAULT = {"iron": "TSAT/Ferritin", "vitd": "25-OH vitamin D", "binder": "Ca/P", "pth": "PTH"}


def _weeks(n, unit):
    n = int(n)
    return n * 13 // 3 if re.match(r"(เดือน|mo)", unit, re.I) else n      # 3 เดือน = 13 สัปดาห์


def _find_drug(t):
    """→ (ident, ตำแหน่งเริ่ม, ตำแหน่งจบของชื่อยาในข้อความ) ของยาที่รู้จักตัวแรก หรือ (None, None, None)"""
    low = t.lower()
    first = None
    for k, _grp, words in _IDENT_TABLE:
        for w in words:
            i = low.find(w)
            if i >= 0 and (first is None or i < first[1] or (i == first[1] and len(w) > first[2] - first[1])):
                first = (k, i, i + len(w))
    return first or (None, None, None)


def suggest(text, note="", action=""):
    """ข้อความคำสั่ง (+ หมายเหตุ) → ค่าตั้งต้นของฟอร์ม · ช่องไหนอ่านไม่ออก = เว้นว่างให้แพทย์กรอก (ไม่เดา)"""
    t = re.sub(r"\s+", " ", (text or "")).strip()
    out = {"drug_name": "", "dose": "", "route": "", "frequency": "", "course_weeks": None, "recheck_weeks": None, "recheck_note": "", "ident": None}
    key, a, b = _find_drug(t)
    rest = t
    if key:
        # ชื่อยาตามที่แพทย์พิมพ์: ต่อท้ายด้วยตัวอักษรอังกฤษที่ตามมา (เช่น "Ferrous fumarate") และความแรงในวงเล็บ (เช่น "CaCO3 (1.5)")
        m = re.match(r"[A-Za-z\- ]*", t[b:])
        end = b + len(m.group(0).rstrip()) if m else b
        tail = t[b:end]
        if re.search(r"(?<![a-z])(iv|po|sc|im|oral|od|bid|tid|qid|hs|pc|ac|tab|tabs|cap|caps|x|for|to|prn|or|and)(?![a-z])", tail, re.I):
            end = b                                   # ส่วนต่อท้ายมีคำที่ไม่ใช่ชื่อยา → ใช้เฉพาะคำที่รู้จัก
        name = t[a:end].strip()
        pm = re.match(r"\s*(\(\s*\d[\d\.,]*\s*(?:g|mg|mcg|iu)?\s*\))", t[end:], re.I)
        if pm:
            name += " " + pm.group(1)
            end += pm.end()
        out["drug_name"] = (name[:1].upper() + name[1:])[:MAXLEN["drug_name"]]
        rest = t[end:]
    else:
        key, _g = ident(t, "", t)
        if key:
            out["drug_name"] = DISPLAY[key]
    out["ident"] = key
    grp = ident(out["drug_name"], "", t)[1] if out["drug_name"] else None
    m = _DOSE_RE.search(rest)
    if m:
        out["dose"] = re.sub(r"\s+", " ", m.group(1)).strip()[:MAXLEN["dose"]]
    # ทางให้: คำที่เขียนชัดเท่านั้น · ไม่เขียน = ตามชนิดยา (เหล็ก IV → IV, ยากิน → PO) · ไม่รู้ = เว้นว่าง
    if re.search(r"(?<![a-z])(sc|s\.c\.|subcut\w*)(?![a-z])", t, re.I):
        out["route"] = "SC"
    elif re.search(r"(?<![a-z])(im|i\.m\.)(?![a-z])", t, re.I):
        out["route"] = "IM"
    else:
        iv = bool(re.search(r"(?<![a-z])(iv|i\.v\.|intraven\w*)(?![a-z])|ฉีด|ทางเส้น", t, re.I))
        po = bool(_PO_HINT.search(t))
        if iv and not po:
            out["route"] = "IV"
        elif po and not iv:
            out["route"] = "PO"
        elif key:
            out["route"] = DEFAULT_ROUTE.get(key, "PO")
    fm = _FREQ_RE.search(rest)
    if fm:
        out["frequency"] = re.sub(r"\s+", " ", fm.group(0)).strip()
    cm = _COUNT_RE.search(rest)
    if cm:
        out["frequency"] = (out["frequency"] + f" × {cm.group(1)} ครั้ง").strip()
    out["frequency"] = out["frequency"][:MAXLEN["frequency"]]
    rm, src = _RECHECK_RE.search(rest), rest
    if not rm:
        rm, src = _RECHECK_RE.search(note or ""), None
    rest_wo = rest
    if rm:
        out["recheck_weeks"] = _weeks(rm.group(3) or rm.group(2), rm.group(4))
        what = re.sub(r"(ซ้ำ|ใน|อีก|แล้ว)", " ", rm.group(1) or "").strip(" :-")
        out["recheck_note"] = re.sub(r"\s+", " ", what)[:MAXLEN["recheck_note"]]
        if src is not None:
            rest_wo = rest[:rm.start()] + " " + rest[rm.end():]
    dm = _DUR_RE.search(rest_wo)
    if dm:
        out["course_weeks"] = _weeks(dm.group(1), dm.group(2))
    if not out["recheck_weeks"] and out["course_weeks"] and _RECHECK_BARE_RE.search(rest_wo + " " + (note or "")):
        out["recheck_weeks"] = out["course_weeks"]            # "แล้วตรวจซ้ำ" ไม่ระบุเวลา → เมื่อครบคอร์ส
    if not out["recheck_note"] and out["recheck_weeks"]:
        out["recheck_note"] = _RECHECK_DEFAULT.get(grp or "", "")
    return out


# ── ตรวจฟอร์มที่แพทย์ยืนยัน (ตรรกะล้วน) ───────────────────────────────────────
def _int_or_none(v, lo, hi, label):
    if v in (None, "", 0, "0"):
        return None, None
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        return None, f"{label} ต้องเป็นจำนวนเต็ม"
    if not (lo <= n <= hi):
        return None, f"{label} ต้องอยู่ระหว่าง {lo}–{hi}"
    return n, None


def validate(med):
    """med จากฟอร์ม → (clean, None) หรือ (None, ข้อความผิดพลาด) · ไม่ตัดข้อความเงียบ ๆ — ยาวเกินให้แพทย์แก้เอง"""
    if not isinstance(med, dict):
        return None, "ข้อมูลฟอร์มไม่ถูกต้อง"
    mode = str(med.get("mode") or "").strip()
    if mode not in ("new", "update", "none"):
        return None, "กรุณาเลือกวิธีลงรายการยา"
    out = {"mode": mode, "order_id": None, "stop_ids": []}
    for sid in med.get("stop_ids") or []:
        try:
            out["stop_ids"].append(int(sid))
        except (TypeError, ValueError):
            return None, "รายการยาที่จะหยุดไม่ถูกต้อง"
    if mode == "none":
        return out, None
    for k, label in (("drug_name", "ชื่อยา"), ("dose", "ขนาด"), ("route", "ทางให้"), ("frequency", "ความถี่"), ("recheck_note", "รายการตรวจซ้ำ")):
        v = re.sub(r"\s+", " ", str(med.get(k) or "")).strip()
        if len(v) > MAXLEN[k]:
            return None, f"{label} ยาวเกิน {MAXLEN[k]} ตัวอักษร — กรุณาย่อ"
        out[k] = v
    if not out["drug_name"]:
        return None, "กรุณาระบุชื่อยา"
    if not out["dose"]:
        return None, "กรุณาระบุขนาดยา"
    if not out["frequency"]:
        return None, "กรุณาระบุความถี่"
    out["route"] = out["route"].upper()
    if out["route"] not in ROUTES:
        return None, "กรุณาเลือกทางให้ยา (IV / PO / SC / IM)"
    out["course_weeks"], err = _int_or_none(med.get("course_weeks"), 1, 104, "ระยะเวลา (สัปดาห์)")
    if err:
        return None, err
    out["recheck_weeks"], err = _int_or_none(med.get("recheck_weeks"), 1, 104, "นัดตรวจซ้ำ (สัปดาห์)")
    if err:
        return None, err
    if mode == "update":
        try:
            out["order_id"] = int(med.get("order_id"))
        except (TypeError, ValueError):
            return None, "กรุณาเลือกยาเดิมที่จะแก้"
        if out["order_id"] in out["stop_ids"]:
            return None, "ยาที่เลือกแก้ กับยาที่เลือกหยุด เป็นแถวเดียวกัน"
    return out, None


def _d_th(d):
    months = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]
    return f"{d.day} {months[d.month - 1]} {(d.year + 543) % 100}"


def med_line(c, today=None):
    """บรรทัดสรุปยา (ใช้ทั้งในข้อความถึงพยาบาลและหมายเหตุของแถวยา) — มาจากช่องที่แพทย์ยืนยันเท่านั้น"""
    today = today or _thai_today()
    s = f"{c['drug_name']} {c['dose']} {c['route']} {c['frequency']}"
    if c.get("course_weeks"):
        s += f" · {c['course_weeks']} สัปดาห์ (ถึง {_d_th(today + timedelta(weeks=c['course_weeks']))})"
    if c.get("recheck_weeks"):
        s += f" · ตรวจซ้ำ {c.get('recheck_note') or ''} {_d_th(today + timedelta(weeks=c['recheck_weeks']))}".replace("  ", " ")
    return s


# ── ฐานข้อมูล ────────────────────────────────────────────────────────────────
_ROW_COLS = "id, drug_name, drug_category, dose, route, frequency, verify_status, notes"


def active_rows(cur, patient_id, groups=None):
    """ยาที่ใช้อยู่ (ยืนยันแล้ว/รอยืนยัน) ของผู้ป่วย · groups = จำกัดเฉพาะกลุ่ม (iron/binder/vitd/pth)"""
    cur.execute(f"""SELECT {_ROW_COLS} FROM hd_medication_orders
                    WHERE patient_id = %s AND is_active = TRUE AND COALESCE(verify_status,'confirmed') NOT IN ('rejected','merged','ai_draft')
                    ORDER BY id""", (patient_id,))
    out = []
    for r in cur.fetchall():
        row = {"id": r[0], "drug": r[1] or "", "category": r[2] or "", "dose": r[3] or "", "route": r[4] or "", "frequency": r[5] or "",
               "verify_status": r[6] or "confirmed"}
        key, grp = row_ident(row)
        if grp is None and row["category"] in ("iron", "binder", "vitd", "pth"):
            grp = row["category"]
        row.update({"ident": key, "group": grp, "ident_th": IDENT_TH.get(key, "")})
        if groups is None or grp in groups:
            out.append(row)
    return out


def form_data(cur, patient_id, action, text, note=""):
    """ข้อมูลตั้งต้นของฟอร์ม: ยาเดิมในกลุ่มที่เกี่ยว + ค่าที่อ่านได้จากข้อความ + วิธีลงที่แนะนำ"""
    groups = GROUPS_FOR_ACTION.get(action)
    if not groups:
        return {"is_med": False}
    rows = active_rows(cur, patient_id, groups)
    sug = suggest(text, note, action)
    same = [r for r in rows if sug["ident"] and r["ident"] == sug["ident"]]
    is_hold = action in ("iron_hold", "binder_hold", "vitd_active_hold")
    if is_hold:
        mode, oid = "none", None
    elif len(same) == 1:
        mode, oid = "update", same[0]["id"]
    else:
        mode, oid = "new", None
    stop = []
    if action == "iron_hold":
        stop = [r["id"] for r in rows if r["ident"] == "iron_iv"]
    elif action == "vitd_active_hold":
        stop = [r["id"] for r in rows if r["ident"] == "vitd_active"]
    return {"is_med": True, "is_hold": is_hold, "rows": rows, "suggest": sug, "default_mode": mode, "default_order_id": oid, "groups": list(groups),
            "default_stop_ids": stop, "maxlen": MAXLEN, "routes": list(ROUTES)}


def apply(cur, patient_id, med, who, user_id=None, today=None):
    """ลงรายการยาตามฟอร์มที่แพทย์ยืนยัน (ไม่ commit) → (result, None) หรือ (None, ข้อความผิดพลาด)
    result = {"done": ข้อความสรุป, "ids": [...], "stopped": [...], "nurse_lines": [...]}"""
    ensure(cur)
    today = today or _thai_today()
    c, err = validate(med)
    if err:
        return None, err
    cur.execute("SELECT id, drug_name, dose, route, frequency, is_active FROM hd_medication_orders WHERE patient_id = %s", (patient_id,))
    mine = {r[0]: r for r in cur.fetchall()}
    for sid in c["stop_ids"]:
        if sid not in mine or not mine[sid][5]:
            return None, "ยาที่เลือกหยุดไม่ใช่ยาที่ใช้อยู่ของผู้ป่วยรายนี้ — กรุณาเปิดฟอร์มใหม่"
    res = {"ids": [], "stopped": [], "nurse_lines": [], "done": ""}
    bits = []
    if c["mode"] in ("new", "update"):
        line = med_line(c, today)
        course_end = today + timedelta(weeks=c["course_weeks"]) if c.get("course_weeks") else None
        recheck = today + timedelta(weeks=c["recheck_weeks"]) if c.get("recheck_weeks") else None
        key, grp = ident(c["drug_name"], c["route"], f"{c['dose']} {c['frequency']}")
        if c["mode"] == "update":
            old = mine.get(c["order_id"])
            if not old or not old[5]:
                return None, "ยาเดิมที่เลือกแก้ไม่ใช่ยาที่ใช้อยู่ของผู้ป่วยรายนี้ — กรุณาเปิดฟอร์มใหม่"
            before = " ".join(str(x or "").strip() for x in old[1:5]).strip()
            note = f"Autopilot ({who or '-'}): {line} · เดิม: {before}"[:300]
            cur.execute("""UPDATE hd_medication_orders SET drug_name = %s, dose = %s, route = %s, frequency = %s, notes = %s,
                                  course_end = %s, recheck_date = %s, recheck_note = %s, verify_status = 'confirmed',
                                  updated_at = NOW(), updated_by = %s WHERE id = %s AND patient_id = %s""",
                        (c["drug_name"], c["dose"], c["route"], c["frequency"], note, course_end, recheck, c["recheck_note"] or None,
                         user_id, c["order_id"], patient_id))
            res["ids"].append(c["order_id"])
            bits.append(f"แก้ยาเดิม → {line}")
            res["nurse_lines"].append(f"💊 ปรับยา: {line}\n   (เดิม: {before})")
        else:
            note = f"Autopilot ({who or '-'}): {line}"[:300]
            cur.execute("""INSERT INTO hd_medication_orders (patient_id, drug_name, drug_category, dose, route, frequency, is_active, verify_status,
                                                             source, notes, ordered_by, updated_at, updated_by, course_end, recheck_date, recheck_note)
                           VALUES (%s,%s,%s,%s,%s,%s,TRUE,'confirmed','autopilot',%s,%s,NOW(),%s,%s,%s,%s) RETURNING id""",
                        (patient_id, c["drug_name"], grp, c["dose"], c["route"], c["frequency"], note, user_id, user_id, course_end, recheck,
                         c["recheck_note"] or None))
            res["ids"].append(cur.fetchone()[0])
            bits.append(f"เพิ่มยาใหม่ → {line}")
            res["nurse_lines"].append(f"💊 ยาใหม่: {line}")
    for sid in c["stop_ids"]:
        old = mine[sid]
        nm = " ".join(str(x or "").strip() for x in old[1:5]).strip()
        cur.execute("UPDATE hd_medication_orders SET is_active = FALSE, stop_reason = %s, updated_at = NOW(), updated_by = %s WHERE id = %s AND patient_id = %s",
                    (f"Autopilot: แพทย์สั่งหยุด ({who or '-'})"[:200], user_id, sid, patient_id))
        res["stopped"].append(sid)
        bits.append(f"หยุด {nm}")
        res["nurse_lines"].append(f"⛔ หยุดยา: {nm}")
    res["done"] = " · ".join(bits) if bits else "ไม่ลงรายการยา (ส่งคำสั่งถึงพยาบาลอย่างเดียว)"
    return res, None


# ── ชุด 3: ถึงกำหนดทบทวน ──────────────────────────────────────────────────────
def due_list(cur, today=None, soon_days=DUE_SOON_DAYS):
    """ยาที่ใช้อยู่ซึ่งครบคอร์ส หรือถึงนัดตรวจซ้ำ (รวมที่จะถึงใน soon_days วัน)"""
    ensure(cur)
    today = today or _thai_today()
    lim = today + timedelta(days=soon_days)
    cur.execute("""SELECT o.id, p.hn, p.patient_name, o.drug_name, o.dose, o.route, o.frequency, o.course_end, o.recheck_date, o.recheck_note
                   FROM hd_medication_orders o JOIN hd_patient_mapping p ON p.id = o.patient_id
                   WHERE o.is_active = TRUE AND p.is_active = TRUE AND ((o.course_end IS NOT NULL AND o.course_end <= %s)
                         OR (o.recheck_date IS NOT NULL AND o.recheck_date <= %s))
                   ORDER BY LEAST(COALESCE(o.course_end, DATE '2999-01-01'), COALESCE(o.recheck_date, DATE '2999-01-01')), o.id""", (lim, lim))
    out = []
    for r in cur.fetchall():
        ce, rd = r[7], r[8]
        out.append({"id": r[0], "hn": r[1], "name": r[2] or "", "drug": " ".join(str(x or "").strip() for x in r[3:7]).strip(),
                    "course_end": ce.isoformat() if ce and ce <= lim else None, "course_days": (ce - today).days if ce and ce <= lim else None,
                    "recheck_date": rd.isoformat() if rd and rd <= lim else None, "recheck_days": (rd - today).days if rd and rd <= lim else None,
                    "recheck_note": r[9] or ""})
    return out


REVIEW_ACTIONS = ("stop", "extend", "ongoing", "recheck_done", "recheck_snooze")


def review(cur, order_id, action, who, weeks=None, user_id=None, today=None):
    """แพทย์ตัดสินเมื่อถึงกำหนด (ไม่ commit) → (ข้อความสรุป, None) หรือ (None, ข้อความผิดพลาด)
    stop = หยุดยา (ครบคอร์ส) · extend = ให้ต่ออีก N สัปดาห์ · ongoing = ให้ต่อเนื่อง ไม่กำหนดคอร์ส
    recheck_done = ตรวจซ้ำแล้ว/รับทราบ · recheck_snooze = เลื่อนนัดตรวจ N สัปดาห์"""
    ensure(cur)
    today = today or _thai_today()
    if action not in REVIEW_ACTIONS:
        return None, "action ไม่ถูกต้อง"
    cur.execute("SELECT id, drug_name, is_active, course_end, recheck_date FROM hd_medication_orders WHERE id = %s FOR UPDATE", (order_id,))
    r = cur.fetchone()
    if not r or not r[2]:
        return None, "ไม่พบยานี้ในรายการที่ใช้อยู่"
    n = None
    if action in ("extend", "recheck_snooze"):
        n, err = _int_or_none(weeks, 1, 104, "จำนวนสัปดาห์")
        if err or not n:
            return None, err or "กรุณาระบุจำนวนสัปดาห์"
    if action == "stop":
        cur.execute("""UPDATE hd_medication_orders SET is_active = FALSE, stop_reason = %s, course_end = NULL, recheck_date = NULL,
                              updated_at = NOW(), updated_by = %s WHERE id = %s""", (f"ครบคอร์ส — แพทย์สั่งหยุด ({who or '-'})"[:200], user_id, order_id))
        return f"หยุด {r[1]} แล้ว (ครบคอร์ส)", None
    if action == "extend":
        base = max(r[3] or today, today)
        new = base + timedelta(weeks=n)
        cur.execute("UPDATE hd_medication_orders SET course_end = %s, updated_at = NOW(), updated_by = %s WHERE id = %s", (new, user_id, order_id))
        return f"ให้ {r[1]} ต่ออีก {n} สัปดาห์ (ถึง {_d_th(new)})", None
    if action == "ongoing":
        cur.execute("UPDATE hd_medication_orders SET course_end = NULL, updated_at = NOW(), updated_by = %s WHERE id = %s", (user_id, order_id))
        return f"ให้ {r[1]} ต่อเนื่อง (ไม่กำหนดคอร์ส)", None
    if action == "recheck_done":
        cur.execute("UPDATE hd_medication_orders SET recheck_date = NULL, updated_at = NOW(), updated_by = %s WHERE id = %s", (user_id, order_id))
        return f"บันทึกว่าตรวจซ้ำแล้ว ({r[1]})", None
    new = max(r[4] or today, today) + timedelta(weeks=n)
    cur.execute("UPDATE hd_medication_orders SET recheck_date = %s, updated_at = NOW(), updated_by = %s WHERE id = %s", (new, user_id, order_id))
    return f"เลื่อนนัดตรวจซ้ำ ({r[1]}) เป็น {_d_th(new)}", None



# ── 7 ธ.ค. 2569 (ข้อเสนอเพิ่ม 1 — แพทย์อนุมัติ): แถวยาที่สะพานรุ่นเดิมอาจแก้ผิดตัว (อ่านอย่างเดียว + ทำเครื่องหมาย "ตรวจแล้ว") ──
_BRIDGE_NOTE_RE = re.compile(r"^Autopilot: (iron_iv|binder_up|pth_treat|vitd_supp): (.*?)(?: · เดิม:| \(อนุมัติโดย|$)", re.S)
CHECKED_PREFIX = "ตรวจแล้ว · "


def bridge_suspects(cur):
    """แถวยาที่ใช้อยู่ ซึ่งสะพานรุ่นเดิม (ก่อน 7 ธ.ค. 2569) เขียนคำสั่งของยา "คนละตัว" ทับลงไป หรือระบบตัดสินไม่ได้
    → [{"id","hn","name","now","order_text","kind": "wrong"|"unsure","now_th","order_th"}] · ไม่แก้ข้อมูล"""
    cur.execute("""SELECT o.id, p.hn, p.patient_name, o.drug_name, o.dose, o.route, o.frequency, o.notes
                   FROM hd_medication_orders o JOIN hd_patient_mapping p ON p.id = o.patient_id
                   WHERE o.is_active = TRUE AND p.is_active = TRUE AND o.notes LIKE 'Autopilot: %%' AND COALESCE(o.source, 'manual') <> 'autopilot'
                   ORDER BY p.hn, o.id""")
    out = []
    for r in cur.fetchall():
        m = _BRIDGE_NOTE_RE.match(r[7] or "")
        if not m:
            continue
        a, _ga = ident(r[3], r[5], f"{r[4] or ''} {r[6] or ''}")
        b = suggest(m.group(2))["ident"]
        if a and b and a == b:
            continue                                   # ตัวยาเดียวกัน = แก้ถูกแถว
        out.append({"id": r[0], "hn": r[1], "name": r[2] or "", "now": " ".join(str(x or "").strip() for x in r[3:7]).strip(),
                    "order_text": m.group(2).strip(), "kind": "wrong" if (a and b) else "unsure",
                    "now_th": IDENT_TH.get(a, ""), "order_th": IDENT_TH.get(b, "")})
    return out


def bridge_mark_checked(cur, order_id, who):
    """แพทย์ตรวจ/แก้แถวนั้นแล้ว → ใส่คำนำหน้าในหมายเหตุ ให้หายจากรายการ (ไม่แก้ชื่อยา/ขนาด)"""
    cur.execute("SELECT notes FROM hd_medication_orders WHERE id = %s FOR UPDATE", (order_id,))
    r = cur.fetchone()
    if not r or not (r[0] or "").startswith("Autopilot: "):
        return False
    cur.execute("UPDATE hd_medication_orders SET notes = %s, updated_at = NOW() WHERE id = %s",
                ((f"{CHECKED_PREFIX}{who or '-'} · " + r[0])[:300], order_id))
    return True


# ── 7 ธ.ค. 2569 (ข้อเสนอเพิ่ม 3): คำสั่งที่ใช้บ่อย — แพทย์บันทึกเองจากฟอร์ม (ระบบไม่ตั้งสูตรยาให้) ──
PRESET_KEY = "med_form_presets"
PRESET_MAX = 40


def presets_load(raw):
    """ค่าตั้ง (JSON list) → รายการที่ผ่านการตรวจแล้ว · อ่านไม่ได้ = ว่าง"""
    import json
    try:
        data = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    out = []
    for p in data if isinstance(data, list) else []:
        c, err = validate(dict(p, mode="new") if isinstance(p, dict) else None)
        if err:
            continue
        out.append({k: c.get(k) for k in ("drug_name", "dose", "route", "frequency", "course_weeks", "recheck_weeks", "recheck_note")})
    return out[:PRESET_MAX]


def preset_group(p):
    return ident(p.get("drug_name"), p.get("route"), f"{p.get('dose') or ''} {p.get('frequency') or ''}")[1]


def presets_add(raw, med):
    """→ (รายการใหม่, None) หรือ (None, ข้อความผิดพลาด) · ซ้ำกับที่มี = ไม่เพิ่ม"""
    cur_list = presets_load(raw)
    c, err = validate(dict(med or {}, mode="new"))
    if err:
        return None, err
    item = {k: c.get(k) for k in ("drug_name", "dose", "route", "frequency", "course_weeks", "recheck_weeks", "recheck_note")}
    if item in cur_list:
        return cur_list, None
    if len(cur_list) >= PRESET_MAX:
        return None, f"คำสั่งที่ใช้บ่อยเต็มแล้ว ({PRESET_MAX} รายการ) — กรุณาลบรายการที่ไม่ใช้ก่อน"
    return cur_list + [item], None


def presets_remove(raw, index):
    cur_list = presets_load(raw)
    try:
        i = int(index)
    except (TypeError, ValueError):
        return None, "ไม่พบรายการ"
    if not (0 <= i < len(cur_list)):
        return None, "ไม่พบรายการ"
    return cur_list[:i] + cur_list[i + 1:], None


# ── 7 ธ.ค. 2569 (ข้อเสนอเพิ่ม 4 · ⚙️ med_review_line ค่าเริ่ม off): สรุปยาถึงกำหนดทบทวนถึง LINE ส่วนตัวแพทย์ สัปดาห์ละครั้ง ──
LINE_SWITCH = "med_review_line"


def review_line_text(items, base_url=""):
    """ข้อความสรุป (ไม่มีชื่อผู้ป่วย — HN เท่านั้น) · ไม่มีรายการ = None (ไม่ส่ง)"""
    if not items:
        return None
    lines = [f"⏰ ยาถึงกำหนดทบทวน {len(items)} รายการ"]
    for it in items[:15]:
        bits = []
        if it.get("course_end"):
            bits.append("ครบคอร์ส " + _when(it["course_days"]))
        if it.get("recheck_date"):
            bits.append(f"นัดตรวจซ้ำ {it.get('recheck_note') or ''} {_when(it['recheck_days'])}".replace("  ", " "))
        lines.append(f"• HN {it['hn']} — {it['drug']} · " + " · ".join(bits))
    if len(items) > 15:
        lines.append(f"… และอีก {len(items) - 15} รายการ")
    lines.append("เปิด Autopilot → แท็บ 🧪 Lab→Order เพื่อตัดสิน (ระบบไม่หยุดยาเอง)" + (f"\n{base_url}/hd/esa" if base_url else ""))
    return "\n".join(lines)


def _when(days):
    return f"เลยมา {-days} วัน" if days < 0 else ("วันนี้" if days == 0 else f"อีก {days} วัน")
