"""🌉 สะพาน Autopilot → รายการยา (29 พ.ย. 2569, แพ็ก 4.1b)

ปัญหา: อนุมัติข้อเสนอ ESA / Lab-to-Order แล้ว `hd_patient_mapping.esa_dose` เปลี่ยน แต่ `hd_medication_orders`
(ที่ Passport · ตรวจกำยา · หมอเงา · เงาสอง · หน้าผู้ป่วย อ่าน) ไม่เปลี่ยนตาม → สองที่บอกคนละอย่าง

วิธี: หลังการอนุมัติ (ทั้งหน้าเว็บและคำสั่ง LINE ผ่านแกนเดียวกัน) เรียก sync_* ที่นี่
  - ESA  increase/decrease/review/resume → แก้ `dose` ของแถว ESA ที่ active (ไม่มีแถว → สร้างร่าง pending)
         hold → ปิดแถว ESA ที่ active พร้อม stop_reason · resume → เปิดแถวที่ปิดล่าสุดกลับ
  - Lab-AP iron_iv / binder_up / pth_treat / vitd_supp → สร้างแถวใหม่ (verify_status='pending', source='autopilot')
         ถ้ามีแถวกลุ่มเดียวกัน active อยู่ → แก้ dose/notes แทน · iron_hold / binder_hold / vitd_active_hold → ปิดแถวกลุ่มนั้น
         ca_review / hbv_booster / hbsag_pos / hcv_pos → ไม่ใช่ยาประจำ ไม่แตะ
กติกา: สวิตช์ ⚙️ `ap_sync_orders` ปิดเป็นค่าเริ่มต้น · ทุกอย่างอยู่ใน savepoint ของตัวเอง ไม่ทำให้การอนุมัติล้ม ·
       ไม่ลบแถว ใช้ is_active/stop_reason/notes เท่านั้น · คืน dict บอกว่าทำอะไรไปเพื่อแสดงผลและ log
"""
import logging
import re

logger = logging.getLogger(__name__)

SETTING_KEY = "ap_sync_orders"

ESA_WORDS = ("epo", "epoetin", "eprex", "epiao", "hema", "erythropoietin", "darbepoetin", "aranesp", "mircera", "esa", "recormon", "espogen")
IRON_WORDS = ("iron", "venofer", "ferric", "เหล็ก", "ferrous", "fe ")
BINDER_WORDS = ("sevelamer", "renvela", "calcium carbonate", "caco3", "calcium acetate", "lanthanum", "fosrenol", "แคลเซียมคาร์บอเนต", "binder")
VITD_WORDS = ("calcitriol", "alfacalcidol", "one-alpha", "paricalcitol", "rocaltrol", "vitamin d", "vit d", "ergocalciferol", "cholecalciferol", "วิตามินดี")
GROUPS = {"esa": ESA_WORDS, "iron": IRON_WORDS, "binder": BINDER_WORDS, "vitd": VITD_WORDS}

_DRUG_HEAD_RE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9\-\s\(\)/]{1,40}?|[฀-๿][฀-๿\s]{1,30}?)\s*(?=\d|$)")
_FREQ_RE = re.compile(r"\b(od|bid|tid|qid|hs|prn|q\d+h|weekly|monthly|\d\s*x\s*/?\s*(?:wk|week|สัปดาห์)|ทุกรอบฟอก|หลังฟอก|ทุกวัน|วันละ\s*\d|สัปดาห์ละ\s*\d)\b", re.I)


def is_enabled(get_setting=None):
    try:
        if get_setting is None:
            from .blueprint import get_setting_value as get_setting
        return str(get_setting(SETTING_KEY, "off") or "off").strip().lower() in ("on", "true", "1", "yes")
    except Exception:
        return False


def group_of(drug_name, category=None):
    s = f"{drug_name or ''} {category or ''}".lower()
    for grp, words in GROUPS.items():
        if any(w in s for w in words):
            return grp
    return None


def parse_proposed(text, fallback_name):
    """'Iron sucrose 100 mg IV ทุกรอบฟอก ×10' → (name, dose, frequency). Free text, best effort."""
    t = (text or "").strip()
    if not t:
        return fallback_name, "", ""
    m = _DRUG_HEAD_RE.match(t)
    name = (m.group(1).strip(" -") if m else "")[:100] or fallback_name
    rest = t[m.end():].strip() if m else t
    fm = _FREQ_RE.search(rest)
    freq = fm.group(1) if fm else ""
    dose = rest[:fm.start()].strip(" ,;") if fm else rest
    dose = re.sub(r"\s+", " ", dose)[:50]
    return name, dose, freq[:50]


def _active_rows(cur, patient_id, grp):
    cur.execute("""SELECT id, drug_name, drug_category, dose, frequency, verify_status FROM hd_medication_orders
                   WHERE patient_id = %s AND is_active = TRUE AND COALESCE(verify_status,'confirmed') <> 'rejected' ORDER BY id""", (patient_id,))
    return [r for r in cur.fetchall() if group_of(r[1], r[2]) == grp]


def _note(who, what):
    return f"Autopilot: {what} (อนุมัติโดย {who or '-'})"[:300]


def _deactivate(cur, rows, reason):
    for r in rows:
        cur.execute("UPDATE hd_medication_orders SET is_active = FALSE, stop_reason = %s, updated_at = NOW() WHERE id = %s", (reason[:200], r[0]))
    return [r[0] for r in rows]


def _insert(cur, patient_id, name, category, dose, route, freq, notes, status="pending"):
    cur.execute("""INSERT INTO hd_medication_orders (patient_id, drug_name, drug_category, dose, route, frequency, is_active,
                                                     verify_status, source, notes, updated_at)
                   VALUES (%s,%s,%s,%s,%s,%s,TRUE,%s,'autopilot',%s,NOW()) RETURNING id""",
                (patient_id, (name or category)[:100], category, (dose or "")[:50], route, (freq or "")[:50], status, notes))
    return cur.fetchone()[0]


def sync_esa(conn, patient_id, action, new_dose, current_dose, who, esa_drug=None):
    """→ {"done": "...", "ids": [...]} หรือ {"skipped": reason}. ไม่ raise."""
    try:
        with conn.cursor() as cur:
            cur.execute("SAVEPOINT ob")
            try:
                rows = _active_rows(cur, patient_id, "esa")
                out = {"ids": []}
                if action == "hold":
                    out["ids"] = _deactivate(cur, rows, _note(who, "งด ESA ชั่วคราว"))
                    out["done"] = f"ปิดแถว ESA {len(out['ids'])} รายการ (งดชั่วคราว)" if out["ids"] else "ไม่มีแถว ESA ที่ active ให้ปิด"
                elif action in ("increase", "decrease", "review", "resume") and new_dose:
                    if rows:
                        for r in rows:
                            cur.execute("UPDATE hd_medication_orders SET dose = %s, notes = %s, updated_at = NOW() WHERE id = %s",
                                        (str(new_dose)[:50], _note(who, f"{action} {current_dose or '-'} → {new_dose}"), r[0]))
                            out["ids"].append(r[0])
                        out["done"] = f"แก้ขนาด ESA {len(rows)} แถว → {new_dose}"
                    else:
                        # resume → เปิดแถวที่ถูกงดล่าสุดกลับ ถ้ามี
                        cur.execute("""SELECT id FROM hd_medication_orders WHERE patient_id = %s AND is_active = FALSE
                                       AND stop_reason LIKE 'Autopilot: งด ESA%%' ORDER BY updated_at DESC NULLS LAST, id DESC LIMIT 1""", (patient_id,))
                        prev = cur.fetchone()
                        if prev and action == "resume":
                            cur.execute("UPDATE hd_medication_orders SET is_active = TRUE, stop_reason = NULL, dose = %s, notes = %s, updated_at = NOW() WHERE id = %s",
                                        (str(new_dose)[:50], _note(who, f"กลับมาให้ ESA {new_dose}"), prev[0]))
                            out["ids"] = [prev[0]]
                            out["done"] = f"เปิดแถว ESA เดิมกลับ → {new_dose}"
                        else:
                            rid = _insert(cur, patient_id, esa_drug or "ESA", "esa", str(new_dose), "SC/IV", "ตามรอบฟอก",
                                          _note(who, f"{action} → {new_dose} (ไม่มีแถว ESA เดิม สร้างร่างรอยืนยัน)"))
                            out["ids"] = [rid]
                            out["done"] = f"สร้างร่าง ESA ใหม่ → {new_dose} (รอยืนยันชื่อยา)"
                else:
                    cur.execute("RELEASE SAVEPOINT ob")
                    return {"skipped": f"action {action} ไม่เปลี่ยนรายการยา"}
                cur.execute("RELEASE SAVEPOINT ob")
                return out
            except Exception as e:  # noqa: BLE001
                cur.execute("ROLLBACK TO SAVEPOINT ob")
                logger.warning("order_bridge esa: %s", e)
                return {"skipped": f"error {type(e).__name__}"}
    except Exception as e:  # noqa: BLE001
        return {"skipped": f"error {type(e).__name__}"}


LAB_ACTION_GROUP = {"iron_iv": ("iron", "start"), "iron_hold": ("iron", "stop"), "binder_up": ("binder", "start"),
                    "binder_hold": ("binder", "stop"), "pth_treat": ("vitd", "start"), "vitd_supp": ("vitd", "start"),
                    "vitd_active_hold": ("vitd", "stop")}
DEFAULT_NAME = {"iron": "Iron sucrose", "binder": "Phosphate binder", "vitd": "Vitamin D"}
DEFAULT_ROUTE = {"iron": "IV", "binder": "PO", "vitd": "PO"}


# 7 ธ.ค. 2569 (ชุด 1 — แก้บั๊ก แพทย์อนุมัติ): จับคู่ตาม "ตัวยา + ทางให้" (med_form.ident) ไม่ใช่กลุ่มยา
#   เดิม: แก้แถวแรกของกลุ่ม → สั่ง Venofer IV ไปแก้ขนาดของเหล็กชนิดกิน · สั่ง Vitamin D2 ไปแก้แถว calcitriol · งดเหล็ก IV ไปปิดเหล็กกินด้วย
#   ใหม่: ตรงตัวยาเดียวกัน "แถวเดียว" จึงแก้ขนาด/ความถี่ · ไม่ตรง หรือกำกวม → เพิ่มร่างใหม่ (ไม่เขียนทับยาคนละตัว)
#         งดเหล็ก IV → ปิดเฉพาะเหล็ก IV · งด active vitamin D → ปิดเฉพาะ active vitamin D (ไม่แตะ D2/D3) · binder_hold เหมือนเดิม
STOP_IDENT = {"iron_hold": ("iron_iv",), "vitd_active_hold": ("vitd_active",)}


def sync_lab_ap(conn, patient_id, action, proposed_text, who):
    spec = LAB_ACTION_GROUP.get(action)
    if not spec:
        return {"skipped": f"action {action} ไม่ใช่ยาประจำ"}
    grp, mode = spec
    try:
        from . import med_form as _mf
        with conn.cursor() as cur:
            cur.execute("SAVEPOINT ob")
            try:
                rows = _mf.active_rows(cur, patient_id, (grp,))
                if mode == "stop":
                    only = STOP_IDENT.get(action)
                    targets = [r for r in rows if (only is None or r["ident"] in only)]
                    reason = _note(who, f"{action}: {proposed_text or ''}")
                    for r in targets:
                        cur.execute("UPDATE hd_medication_orders SET is_active = FALSE, stop_reason = %s, updated_at = NOW() WHERE id = %s",
                                    (reason[:200], r["id"]))
                    ids = [r["id"] for r in targets]
                    cur.execute("RELEASE SAVEPOINT ob")
                    return {"ids": ids, "done": f"ปิดแถว {grp} {len(ids)} รายการ" if ids else f"ไม่มีแถว {grp} ที่ตรงตัวยาให้ปิด"}
                sug = _mf.suggest(proposed_text)
                name, dose, freq = parse_proposed(proposed_text, DEFAULT_NAME[grp])
                dose, freq = (sug["dose"] or dose)[:50], (sug["frequency"] or freq)[:50]
                same = [r for r in rows if sug["ident"] and r["ident"] == sug["ident"]]
                if len(same) == 1:
                    r = same[0]
                    cur.execute("UPDATE hd_medication_orders SET dose = COALESCE(NULLIF(%s,''), dose), frequency = COALESCE(NULLIF(%s,''), frequency), "
                                "notes = %s, updated_at = NOW() WHERE id = %s",
                                (dose, freq, _note(who, f"{action}: {proposed_text or ''} · เดิม: {r['dose']} {r['frequency']}".strip()), r["id"]))
                    cur.execute("RELEASE SAVEPOINT ob")
                    return {"ids": [r["id"]], "done": f"แก้แถว {r['drug']} → {dose or r['dose']} {freq or r['frequency'] or ''}".strip()}
                name = (sug["drug_name"] or name)[:100]
                rid = _insert(cur, patient_id, name, grp, dose, sug["route"] or DEFAULT_ROUTE[grp], freq, _note(who, f"{action}: {proposed_text or ''}"))
                cur.execute("RELEASE SAVEPOINT ob")
                why = "" if not rows else " — ไม่เขียนทับยาเดิมที่เป็นคนละตัว/กำกวม"
                return {"ids": [rid], "done": f"สร้างร่าง {name} {dose} {freq} (รอยืนยัน){why}".strip()}
            except Exception as e:  # noqa: BLE001
                cur.execute("ROLLBACK TO SAVEPOINT ob")
                logger.warning("order_bridge lab_ap: %s", e)
                return {"skipped": f"error {type(e).__name__}"}
    except Exception as e:  # noqa: BLE001
        return {"skipped": f"error {type(e).__name__}"}
