"""💊 ชื่อยาเดียวกันที่เขียนต่างกัน (2 ธ.ค. 2569 · แพทย์สั่ง "เครื่องมือตรวจยาซ้ำที่ใช้ชื่อต่างกัน")

ใบยา รพ./ลายมือ/AI เขียนยาตัวเดียวกันหลายแบบ: CaCO3 = Calcium carbonate · Sodamint = NaHCO3 = Sodium bicarbonate
· Lasix = Furosemide · Eprex/Epiao/Hema-plus = Epoetin alfa … → เดิมระบบเห็นเป็นคนละยา (สร้างรายการซ้ำ / ไม่เตือนซ้ำ)
canon(name) → ชื่อกลาง (เช่น "calcium carbonate") หรือ None (ไม่รู้จัก → ใช้วิธีเทียบชื่อเดิม)

หลักความปลอดภัย: จับคู่แบบ "ชื่อทั้งคำ" เท่านั้น ไม่เดา (ไม่ fuzzy) — ยาคนละเกลือ/คนละตัวที่ชื่อขึ้นต้นเหมือนกัน
(Calcium acetate · Calcium gluconate · Ferrous sulfate · insulin คนละชนิด) ไม่ถูกรวม
ชื่อสั้นกำกวม ("calcium", "epo", "asa") นับเฉพาะเมื่อเป็นชื่อทั้งหมด (ไม่มีคำอื่นต่อท้ายนอกจากขนาดยา)
"""
import re

# ชื่อกลาง → ชื่อเรียกอื่น (ตัวพิมพ์เล็ก · ไม่ต้องใส่ขนาดยา)
GROUPS = {
    "calcium carbonate": ("caco3", "ca co3", "calcium carbonate", "calcium carb", "cal carb", "calcium"),
    "calcium acetate": ("calcium acetate", "phoslo", "ca acetate"),
    "sodium bicarbonate": ("nahco3", "na hco3", "sodium bicarbonate", "sodium bicarb", "sod bicarb", "sodamint",
                           "soda mint", "โซดามิ้นท์", "โซดามิน"),
    "epoetin alfa": ("epoetin alfa", "epoetin alpha", "epiao", "eprex", "hema-plus", "hemaplus", "hema plus", "hemax",
                     "erythropoietin", "epo"),
    "epoetin beta": ("epoetin beta", "recormon"),
    "iron sucrose": ("iron sucrose", "venofer"),
    "ferrous fumarate": ("ferrous fumarate", "fbc"),
    "calcitriol": ("calcitriol", "rocaltrol"),
    "alfacalcidol": ("alfacalcidol", "one-alpha", "alpha d3", "alfa d3"),
    "ergocalciferol": ("ergocalciferol", "calciferol", "vitamin d2", "vit d2"),
    "folic acid": ("folic acid", "folic", "folate"),
    "aspirin": ("aspirin", "asa", "aspent"),
    "clopidogrel": ("clopidogrel", "plavix", "apolets"),
    "atorvastatin": ("atorvastatin", "atrovastatin", "lipitor"),
    "simvastatin": ("simvastatin", "zocor"),
    "omeprazole": ("omeprazole", "losec", "miracid"),
    "losartan": ("losartan", "cozaar"),
    "amlodipine": ("amlodipine", "norvasc"),
    "manidipine": ("manidipine", "madiplot"),
    "nifedipine": ("nifedipine", "adalat"),
    "hydralazine": ("hydralazine", "apresoline"),
    "carvedilol": ("carvedilol", "dilatrend"),
    "metoprolol": ("metoprolol", "betaloc"),
    "atenolol": ("atenolol", "tenormin"),
    "enalapril": ("enalapril", "renitec"),
    "doxazosin": ("doxazosin", "cardura"),
    "furosemide": ("furosemide", "frusemide", "lasix"),
    "isosorbide dinitrate": ("isosorbide dinitrate", "isordil", "isdn"),
    "isosorbide mononitrate": ("isosorbide mononitrate", "isosorbide-5-mononitrate", "imdur", "ismn", "elantan"),
    "lorazepam": ("lorazepam", "ativan"),
    "gabapentin": ("gabapentin", "neurontin"),
    "senna": ("senna", "senokot"),
    "lactulose": ("lactulose", "duphalac"),
    "cinacalcet": ("cinacalcet", "sensipar", "mimpara", "regpara"),
    "sevelamer": ("sevelamer", "sevelamer carbonate", "sevelamer hydrochloride", "renvela", "renagel"),
    "lanthanum carbonate": ("lanthanum", "lanthanum carbonate", "fosrenol"),
    "paracetamol": ("paracetamol", "acetaminophen", "tylenol", "sara"),
    "metformin": ("metformin", "glucophage"),
    "allopurinol": ("allopurinol", "zyloric"),
    "domperidone": ("domperidone", "motilium"),
    "chlorpheniramine": ("chlorpheniramine", "cpm"),
    "warfarin": ("warfarin", "orfarin", "coumadin"),
}
# ชื่อสั้นกำกวม — นับเฉพาะเมื่อเป็นชื่อทั้งหมด
EXACT_ONLY = {"calcium", "epo", "asa", "fbc", "folic", "sara", "cpm", "isdn", "ismn", "lanthanum", "senna"}

_STRENGTH = re.compile(r"(?<![a-z])\d+(?:[.,]\d+)?\s*(?:mg|mcg|µg|ug|g|ml|iu|u|unit|units|%|mmol|meq)?\b", re.I)
_FORM = re.compile(r"\b(tab|tabs|tablet|tablets|cap|caps|capsule|capsules|inj|injection|syr|syrup|susp|amp|vial|sr|er|xr|"
                   r"mups|gpo|oral|po|iv|sc|im)\b|เม็ด|แคปซูล|ฉีด|มก\.?|มล\.?", re.I)


def _compact(s):
    return re.sub(r"[^a-z0-9ก-๙]+", "", s)


_INDEX = {}
for _c, _al in GROUPS.items():
    for _a in (_c,) + tuple(_al):
        _INDEX[_compact(_a.lower())] = _c


def clean(name):
    """ตัดขนาด/รูปแบบยา/วงเล็บ → ข้อความคำ (ตัวเล็ก) เช่น 'CaCO3 1500 mg tab' → 'caco3'"""
    s = str(name or "").lower()
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", s)
    s = _STRENGTH.sub(" ", s)
    s = _FORM.sub(" ", s)
    return " ".join(re.sub(r"[^a-z0-9ก-๙\- ]+", " ", s).split())


def canon(name):
    """→ ชื่อกลาง หรือ None (ไม่รู้จัก / กำกวม)"""
    words = clean(name).split()
    if not words:
        return None
    for n in range(len(words), 0, -1):                 # คำยาวสุดก่อน: "calcium acetate" ก่อน "calcium"
        key = _compact("".join(words[:n]))
        c = _INDEX.get(key)
        if not c:
            continue
        if n < len(words) and (key in EXACT_ONLY or len(key) < 5):
            return None                                 # "calcium xxx" ที่ไม่รู้จัก → ไม่เดา
        return c
    return None


def same_drug(a, b):
    """ชื่อกลางเดียวกัน (ทั้งคู่ต้องรู้จัก)"""
    ca, cb = canon(a), canon(b)
    return bool(ca and ca == cb)


def strengths(name):
    """ตัวเลขขนาดในชื่อ (ไม่นับเลขในชื่อสาร เช่น CaCO3 / D3) → tuple เรียง"""
    out = []
    for m in _STRENGTH.finditer(str(name or "").lower()):
        num = re.match(r"\d+(?:[.,]\d+)?", m.group(0).strip())
        if num:
            try:
                out.append(float(num.group(0).replace(",", "")))
            except ValueError:
                pass
    return tuple(sorted(out))
