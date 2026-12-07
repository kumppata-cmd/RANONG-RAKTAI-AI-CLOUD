"""🧪→💊 Lab-to-Order Autopilot — ผลแล็บยืนยันแล้ว → ร่าง "ข้อเสนอคำสั่ง" ตามโปรโตคอลคลินิก (ว้าว B ระยะ 1, 27 พ.ย. 2569)

ต่อยอดจาก esa_autopilot (Hb → ESA) ให้ครอบคลุมแล็บอื่น — ระบบ **เสนอ** แพทย์ **ตัดสิน** ไม่มีอะไรถูกสั่งเอง:
    iron  : TSAT / Ferritin  → เหล็ก IV ตาม regimen ที่ตั้ง / งดเหล็กเมื่อ ferritin สูง
    mbd   : P, Ca (corrected ด้วย albumin ถ้ามี), PTH → binder / active vit D / cinacalcet
    vitd  : 25-OH vitamin D ต่ำ → เสริม
    hbv   : anti-HBs < 10 (HBsAg ลบ) → booster · HBsAg บวกใหม่ → ทบทวน/แยกโซน
    hcv   : anti-HCV บวกใหม่ → ส่งต่อ/ยืนยัน RNA
(K สูง ไม่ซ้ำที่นี่ — มีระบบ lab alert วิกฤตส่ง LINE ทันทีอยู่แล้ว)

กติกาปลอดภัย: สวิตช์ ⚙️ `lab_autopilot` default off · เกณฑ์ทุกตัวแก้ได้ใน ⚙️ (คีย์ lab_ap_*) ·
กันซ้ำ: 1 ข้อเสนอ/ผู้ป่วย/หมวด/วันที่แล็บ, ไม่เสนอซ้ำถ้ามีรายการรออยู่, เว้น min_interval หลังตัดสิน ·
Anti-HIV ไม่เกี่ยวข้องและไม่ถูกอ่าน
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta, timezone

logger = logging.getLogger(__name__)

SETTING_KEY = "lab_autopilot"
# ระยะ 2: คำสั่ง LINE — 'อนุมัติแล็บ 41' / 'ไม่ปรับแล็บ 41' (ปุ่ม quick reply ส่งข้อความนี้ให้ ไม่ต้องพิมพ์)
LINE_CMD_RE = re.compile(r"^\s*(อนุมัติแล็บ|ไม่ปรับแล็บ|labyes|labno)\s*#?(\d{1,7})\s*$", re.I)

DEFAULTS = {
    # iron (ใช้คีย์เดียวกับ anemia.py เพื่อให้เกณฑ์ตรงกันทั้งระบบ)
    "anemia_ferritin_low": 200.0, "anemia_tsat_low": 20.0, "anemia_ferritin_high": 800.0, "lab_ap_tsat_high": 50.0,
    # mbd
    "lab_ap_p_high": 5.5, "lab_ap_p_low": 2.5, "lab_ap_ca_high": 10.2, "lab_ap_ca_low": 8.4,
    "lab_ap_pth_high": 600.0, "lab_ap_pth_low": 130.0,
    # vit D
    "lab_ap_vitd_low": 30.0,
    # hbv
    "lab_ap_antihbs_low": 10.0,
    # cadence
    "lab_ap_min_interval_days": 28.0, "lab_ap_lookback_days": 45.0,
    # 7 ธ.ค. 2569: เกณฑ์ชั้นกลางของตารางเหล็ก (ใช้เมื่อเปิด ⚙️ lab_ap_iron_tiers เท่านั้น)
    "lab_ap_ferritin_mid": 500.0, "lab_ap_tsat_mid": 30.0, "lab_ap_iron_hb": 10.0,
    # 7 ธ.ค. 2569: เกณฑ์ของตาราง CKD-MBD (ใช้เมื่อเปิด ⚙️ lab_ap_mbd_table เท่านั้น)
    "lab_ap_ca_target_high": 9.5, "lab_ap_p_very_high": 7.0, "lab_ap_p_vitd_hold": 6.0,
    # 7 ธ.ค. 2569: เกณฑ์บนของ 25(OH)D ตามช่วงอ้างอิงที่แพทย์กำหนด 30–100 (ใช้เมื่อเปิด ⚙️ lab_ap_vitd_table เท่านั้น)
    "lab_ap_vitd_high": 100.0,
    # 7 ธ.ค. 2569: จำนวนเข็มต่อ 1 series ของวัคซีน HBV ขนาด dialysis (ใช้เมื่อเปิด ⚙️ lab_ap_hbv_table เท่านั้น)
    "lab_ap_hbv_series_doses": 4.0,
    # 7 ธ.ค. 2569: จุดแบ่งระดับ PTH สำหรับข้อความ active vitamin D (ใช้เมื่อเปิด ⚙️ lab_ap_pth_tiers เท่านั้น)
    "lab_ap_pth_tier2": 1000.0,
}
TEXT_DEFAULTS = {
    "lab_ap_iron_regimen": "Iron sucrose 100 mg IV หลังฟอก × 5 ครั้งติดต่อกัน แล้วตรวจ TSAT/Ferritin ซ้ำใน 4–8 สัปดาห์",
    "lab_ap_binder_regimen": "เริ่ม/เพิ่ม phosphate binder (เช่น CaCO3 1 g tid กับอาหาร) + ทบทวนอาหารฟอสเฟตสูง",
    "lab_ap_pth_regimen": "เริ่ม/เพิ่ม calcitriol 0.25–0.5 mcg หลังฟอก หรือ cinacalcet 25 mg/วัน (ถ้า Ca ไม่ต่ำ)",
    "lab_ap_vitd_regimen": "Vitamin D2 20,000 IU สัปดาห์ละครั้ง × 8 สัปดาห์ แล้วตรวจซ้ำ",
    "lab_ap_hbv_regimen": "HBV vaccine booster 40 mcg IM 1 เข็ม แล้วตรวจ anti-HBs ซ้ำใน 1–2 เดือน",
    # 7 ธ.ค. 2569 (แพทย์กำหนด "ให้เหล็กตามนี้" — ตารางสรุปแนวทางสมาคมโรคไตฯ พ.ศ. 2564):
    # ⚙️ lab_ap_iron_tiers (ค่าเริ่ม off = กฎเดิมทุกอย่าง) · regimen2 = ชั้น ferritin 201–500
    "lab_ap_iron_tiers": "off",
    "lab_ap_iron_regimen2": "Iron sucrose 100 mg IV หลังฟอก ทุก 2–4 สัปดาห์ (100–200 mg/เดือน) แล้วตรวจ Ferritin/TSAT ซ้ำ",
}
MBD_TEXT_DEFAULTS = {
    # 7 ธ.ค. 2569 (แพทย์กำหนด "ทำแบบเดียวกัน" — ตารางควบคุม Ca/P: แนวทางสมาคมโรคไตฯ CKD-MBD 2565 + KDOQI 2003):
    # ⚙️ lab_ap_mbd_table (ค่าเริ่ม off = กฎเดิมทุกอย่าง) → การ์ด MBD ใบเดียว ดู Ca (ปรับ albumin) + P + PTH ร่วมกัน
    "lab_ap_mbd_table": "off",
    "lab_ap_binder_nonca_regimen": "Sevelamer 800 mg กินพร้อมอาหาร วันละ 3 ครั้ง",
    "lab_ap_binder_advice": ("คำแนะนำ: กินพร้อมมื้ออาหารเท่านั้น มื้อไหนไม่กินอาหารไม่ต้องกินยา · เลี่ยงอาหารแปรรูป น้ำอัดลมสีดำ เครื่องในสัตว์"
                             " · ตรวจ Ca, P ซ้ำ 4 สัปดาห์ · ถ้า P ยังสูงให้เพิ่ม non-calcium binder ไม่เพิ่ม CaCO3"),
}
TEXT_DEFAULTS.update(MBD_TEXT_DEFAULTS)
# 7 ธ.ค. 2569 (แพทย์กำหนด — เอกสาร Vitamin D ในผู้ป่วยฟอกเลือด: แนวทางสมาคมโรคไตฯ CKD-MBD 2565 + KDOQI):
# ⚙️ lab_ap_vitd_table (ค่าเริ่ม off = กฎเดิมทุกอย่าง)
TEXT_DEFAULTS["lab_ap_vitd_table"] = "off"
VITD_NOTE = "ทบทวน Ca/P/PTH ร่วมด้วย · ค่า 25(OH)D ต่ำอย่างเดียวไม่ใช่ข้อบ่งชี้ calcitriol/active vitamin D"
PTH_FOLLOWUP = "ติดตาม: Ca และ P ทุก 2 สัปดาห์ในเดือนแรก แล้วอย่างน้อยทุกเดือน · PTH ทุกเดือน 3 เดือน (ถึงเป้าแล้วทุก 3 เดือน)"
PTH_KDOQI_REF = ("อ้างอิง KDOQI 2003 (calcitriol กิน ต่อครั้งฟอก · ต้องมี Ca < 9.5, P < 5.5, Ca×P < 55): "
                 "PTH 300–600 → 0.5–1.5 mcg · 600–1,000 → 1–4 mcg · > 1,000 → 3–7 mcg (Ca < 10)")


# 7 ธ.ค. 2569 (แพทย์กำหนด — เอกสาร anti-HBs < 10 ในผู้ป่วยฟอกเลือด: แนวทางสมาคมโรคไตฯ HD 2565/2557 + ตารางวัคซีน CDC):
# ⚙️ lab_ap_hbv_table (ค่าเริ่ม off = กฎเดิม: HBsAg ลบ + anti-HBs ต่ำ = booster ทุกราย)
TEXT_DEFAULTS["lab_ap_hbv_table"] = "off"
TEXT_DEFAULTS["lab_ap_hbv_series_regimen"] = "Engerix-B 40 mcg IM deltoid (20 mcg × 2 เข็ม ต่อครั้ง) เดือนที่ 0, 1, 2, 6"
HBV_RECHECK = "ตรวจ anti-HBs 1–2 เดือนหลังเข็มสุดท้าย (≥ 10 = ตอบสนอง)"
HBV_NO_ISOLATE = "ไม่ต้องแยกเครื่องเพราะ anti-HBs ต่ำอย่างเดียว (HBsAg ลบ) — ใช้ standard precautions อย่างเคร่งครัด"


def hbv_table_on(p):
    return str((p or {}).get("lab_ap_hbv_table", "off") or "off").strip().lower() in ("on", "true", "1", "yes")


def hbv_by_table(hbsag, antihbs, ctx, p):
    """กฎ anti-HBs ต่ำตามเอกสารที่แพทย์กำหนด (7 ธ.ค. 2569) → ข้อเสนอ 1 รายการ หรือ None (ผู้เรียกจัดการ HBsAg บวกเอง)
    ctx: antihbc_pos (True/False/None) · hbv_doses (จำนวนเข็มในทะเบียนวัคซีน หรือ None = อ่านไม่ได้) · prev_antihbs_ok (เคย ≥ เกณฑ์)"""
    lo = p["lab_ap_antihbs_low"]
    if antihbs is None or antihbs >= lo or hbsag is True:
        return None
    trig = f"anti-HBs {antihbs:g}"

    def card(action, lines, why):
        return {"domain": "hbv", "action": action, "proposed": "\n".join(x for x in lines if x),
                "rationale": f"anti-HBs {antihbs:g} < {lo:g} mIU/mL — {why}", "priority": "routine", "trigger_text": trig}
    if hbsag is None:
        return card("hbv_review", ["ตรวจ HBsAg และ anti-HBc ก่อนสรุปและก่อนฉีดวัคซีน"], "ยังไม่มีผล HBsAg ในช่วงที่ตรวจ")
    hbc = ctx.get("antihbc_pos")
    if hbc is True:
        return card("hbv_review", ["ตรวจ HBV DNA (สงสัย prior/occult HBV infection) — ยังไม่ฉีดวัคซีนจนกว่าทราบผล",
                                   "DNA บวก: ประเมินและจัดการเป็นการติดเชื้อ HBV · DNA ลบ: พิจารณาฉีดวัคซีนและวัด response"],
                    "HBsAg ลบ แต่ anti-HBc บวก")
    tail = [HBV_RECHECK, "ตรวจ anti-HBc หากยังไม่เคยตรวจ" if hbc is None else ""]
    why_tail = f" · {HBV_NO_ISOLATE}"
    series = max(1, int(p["lab_ap_hbv_series_doses"]))
    doses = ctx.get("hbv_doses")
    if ctx.get("prev_antihbs_ok"):
        return card("hbv_booster", [p["lab_ap_hbv_regimen"]] + tail[1:], "เคยมี anti-HBs ถึงเกณฑ์แล้วลดลง (HBsAg ลบ)" + why_tail)
    if not doses:
        return card("hbv_vaccine", [p["lab_ap_hbv_series_regimen"], "Primary series ขนาดสำหรับ dialysis"] + tail
                    + ["ทะเบียนวัคซีนไม่มีประวัติ HBV — ยืนยันประวัติก่อนสั่ง: เคยฉีดครบแล้ว = second series · เคยมี anti-HBs ≥ 10 = booster 1 เข็ม"],
                    "ยังไม่มีภูมิ · ไม่มีประวัติวัคซีนในทะเบียน (HBsAg ลบ)" + why_tail)
    if doses < series:
        return card("hbv_vaccine", [p["lab_ap_hbv_series_regimen"], f"ฉีดต่อให้ครบ series (ทะเบียนบันทึกแล้ว {doses}/{series} เข็ม)"] + tail,
                    "ยังไม่มีภูมิ · ประวัติวัคซีนไม่ครบ (HBsAg ลบ)" + why_tail)
    if doses < 2 * series:
        return card("hbv_vaccine", [p["lab_ap_hbv_series_regimen"], f"Second series (ฉีดครบ 1 series แล้ว {doses} เข็ม แต่ anti-HBs ยังต่ำ)"] + tail,
                    "primary non-response (HBsAg ลบ)" + why_tail)
    return card("hbv_review", [f"Vaccine non-responder (anti-HBs < {lo:g} หลัง 2 series · {doses} เข็ม): ไม่สั่งวัคซีนต่อโดยอัตโนมัติ",
                               "บันทึกใน HD record · เฝ้าระวังเหมือนผู้ไม่มีภูมิ · ทบทวน HBsAg/anti-HBc และพิจารณา HBV DNA ตามข้อบ่งชี้",
                               "สัมผัสเลือด/สารคัดหลั่งจากผู้ที่ HBsAg บวก: ใช้ post-exposure protocol"],
                "ไม่ตอบสนองหลัง 2 series (HBsAg ลบ)" + why_tail)


def hbv_context(cur, patient_id):
    """อ่านข้อมูลประกอบของกฎ HBV (เรียกเมื่อสวิตช์เปิดเท่านั้น · ผู้เรียกครอบ SAVEPOINT) → dict"""
    out = {"antihbc_pos": None, "hbv_doses": None, "prev_antihbs_ok": False}
    cur.execute("SELECT antihbc FROM hd_labs WHERE patient_id = %s AND antihbc IS NOT NULL ORDER BY lab_date DESC LIMIT 1", (patient_id,))
    r = cur.fetchone()
    if r:
        out["antihbc_pos"] = _positive(r[0])
    cur.execute("SELECT antihbs FROM hd_labs WHERE patient_id = %s AND antihbs IS NOT NULL", (patient_id,))
    out["prev_antihbs_ok"] = any((_f(x[0]) or 0) >= 10 for x in cur.fetchall())
    cur.execute("SELECT to_regclass('hd_vaccinations')")
    if cur.fetchone()[0]:
        cur.execute("SELECT COUNT(*) FROM hd_vaccinations WHERE patient_id = %s AND vaccine = 'hbv' AND hidden = FALSE", (patient_id,))
        out["hbv_doses"] = int(cur.fetchone()[0])
    return out


# 7 ธ.ค. 2569 (แพทย์สั่ง "เอาแบบละเอียดไปเลย"): ข้อความ active vitamin D แยกตามระดับ PTH + แสดงแนวโน้ม PTH ในการ์ด
# ⚙️ lab_ap_pth_tiers (ค่าเริ่ม off = ข้อความ "PTH สูง" ข้อความเดียวทุกระดับ) · ทำงานเมื่อเปิด CKD-MBD ตามตารางด้วย
TEXT_DEFAULTS["lab_ap_pth_tiers"] = "off"
TEXT_DEFAULTS["lab_ap_pth_regimen_mid"] = "Calcitriol 1–4 mcg กินหลังฟอกทุกครั้ง (PTH 600–1,000 · เลือกขนาดตาม Ca, P)"
TEXT_DEFAULTS["lab_ap_pth_regimen_high"] = "Calcitriol 3–4 mcg กินหลังฟอกทุกครั้ง (PTH > 1,000 · ต้องมี Ca < 10 · เลือกขนาดตาม Ca, P)"


def pth_tiers_on(p):
    return str((p or {}).get("lab_ap_pth_tiers", "off") or "off").strip().lower() in ("on", "true", "1", "yes")


def pth_regimen_for(pth, p):
    """ข้อความ active vitamin D ตามระดับ PTH · สวิตช์ปิด/ไม่มีค่า = ข้อความ "PTH สูง" เดิม"""
    if not pth_tiers_on(p) or pth is None:
        return p["lab_ap_pth_regimen"]
    if pth > p["lab_ap_pth_tier2"]:
        return p["lab_ap_pth_regimen_high"]
    if pth > 600:
        return p["lab_ap_pth_regimen_mid"]
    return p["lab_ap_pth_regimen"]                         # PTH ≤ 600 (เมื่อแพทย์ตั้งเกณฑ์ PTH สูงต่ำกว่า 600)


def pth_trend_text(pth, prev):
    """prev = (ค่า, วันที่) ของ PTH ครั้งก่อน → บรรทัดแนวโน้ม หรือ "" """
    try:
        v, d = prev
        v = float(v)
        if pth is None or v <= 0:
            return ""
        pct = (pth - v) / v * 100.0
        arrow = "เพิ่มขึ้น" if pct >= 10 else ("ลดลง" if pct <= -10 else "ใกล้เคียงเดิม")
        when = d.strftime("%d/%m/") + str(d.year + 543) if hasattr(d, "strftime") else str(d)
        return f"แนวโน้ม PTH: ครั้งก่อน {v:g} ({when}) → ครั้งนี้ {pth:g} · {arrow} {abs(pct):.0f}%"
    except Exception:
        return ""


def vitd_table_on(p):
    return str((p or {}).get("lab_ap_vitd_table", "off") or "off").strip().lower() in ("on", "true", "1", "yes")


def vitd_by_table(vitd, ca_c, p):
    """กฎ 25(OH)D ตามเอกสารที่แพทย์กำหนด (7 ธ.ค. 2569) → ข้อเสนอ 1 รายการ หรือ None
    ต่ำ (< ต่ำ) + Ca ไม่สูง → natural vitamin D (ข้อความ "วิตามินดีต่ำ") · ต่ำ + Ca > Ca สูง → ชะลอ (ไม่เสนอยา)
    สูง (> สูง) → หยุดเพิ่ม natural vitamin D + ทบทวน · ร่วมกับ Ca สูง → ลด/หยุด active vitamin D"""
    if vitd is None:
        return None
    lo, hi, ca_hi = p["lab_ap_vitd_low"], p["lab_ap_vitd_high"], p["lab_ap_ca_high"]
    Ca_hi = ca_c is not None and ca_c > ca_hi
    trig = f"VitD {vitd:g}" + (f" / Ca {ca_c:g}" if Ca_hi else "")
    if vitd < lo:
        if Ca_hi:
            return {"domain": "vitd", "action": "vitd_review", "proposed": "ชะลอ natural vitamin D (D2/D3) จนกว่า Ca จะกลับสู่เกณฑ์ แล้วประเมินใหม่",
                    "rationale": f"25-OH vitamin D {vitd:g} ng/mL — ต่ำ (< {lo:g}) แต่ Ca {ca_c:g} สูง (> {ca_hi:g})", "priority": "routine", "trigger_text": trig}
        return {"domain": "vitd", "action": "vitd_supp", "proposed": p["lab_ap_vitd_regimen"],
                "rationale": f"25-OH vitamin D {vitd:g} ng/mL — ต่ำ (< {lo:g}) · เป้าหมาย > {lo:g}\n{VITD_NOTE}", "priority": "routine", "trigger_text": trig}
    if vitd > hi:
        return {"domain": "vitd", "action": "vitd_review",
                "proposed": "หยุดเพิ่ม natural vitamin D (D2/D3) · ทบทวนวิตามิน/อาหารเสริม/ยาฉีดที่มีวิตามินดีทั้งหมด · ตรวจ Ca, P, 25(OH)D ซ้ำ"
                            + ("\nCa สูงร่วม: ลด/หยุด active vitamin D · ทบทวน calcium supplement/binder และ dialysate calcium" if Ca_hi else ""),
                "rationale": f"25-OH vitamin D {vitd:g} ng/mL — สูงกว่าช่วงอ้างอิง (> {hi:g})" + (f" ร่วมกับ Ca {ca_c:g} สูง" if Ca_hi else "")
                             + "\n\"วิตามินดีสูง\" ไม่ได้แปลว่า PTH ต่ำ — ดูแนวโน้ม PTH แยกต่างหาก", "priority": "routine", "trigger_text": trig}
    return None
MBD_CAUTION = "⚠️ ระบบไม่ทราบ vascular calcification และยาที่ใช้อยู่จริง — ตรวจรายการยา/calcium load ก่อนอนุมัติ"


def mbd_table_on(p):
    return str((p or {}).get("lab_ap_mbd_table", "off") or "off").strip().lower() in ("on", "true", "1", "yes")


def mbd_by_table(phos, ca_c, pth, p, trig):
    """กฎ CKD-MBD ตามตารางที่แพทย์กำหนด (7 ธ.ค. 2569) → ข้อเสนอ "ใบเดียว" หรือ None · ca_c = Ca ปรับตาม albumin แล้ว
    ลำดับ: P สูง (เลือกชนิด binder จาก Ca/PTH) → Ca สูง → Ca 9.5–10.2 → Ca ต่ำ → PTH สูง → PTH ต่ำ → P ต่ำ"""
    p_hi, p_lo, p_vhi, p_hold = p["lab_ap_p_high"], p["lab_ap_p_low"], p["lab_ap_p_very_high"], p["lab_ap_p_vitd_hold"]
    ca_hi, ca_lo, ca_tg = p["lab_ap_ca_high"], p["lab_ap_ca_low"], p["lab_ap_ca_target_high"]
    pth_hi, pth_lo = p["lab_ap_pth_high"], p["lab_ap_pth_low"]
    P_hi = phos is not None and phos > p_hi
    P_lo = phos is not None and phos < p_lo
    Ca_hi = ca_c is not None and ca_c > ca_hi
    Ca_up = ca_c is not None and ca_tg < ca_c <= ca_hi          # 9.5–10.2
    Ca_lo = ca_c is not None and ca_c < ca_lo
    PTH_hi = pth is not None and pth > pth_hi
    PTH_lo = pth is not None and pth < pth_lo
    if not (P_hi or P_lo or Ca_hi or Ca_up or Ca_lo or PTH_hi or PTH_lo):
        return None
    nonca, cabin, advice = p["lab_ap_binder_nonca_regimen"], p["lab_ap_binder_regimen"], p["lab_ap_binder_advice"]
    why, extra = [], []

    def card(action, first):
        lines = [first] + extra
        return {"domain": "mbd", "action": action, "proposed": "\n".join(x for x in lines if x),
                "rationale": f"{trig} — " + " · ".join(why) + f"\n{MBD_CAUTION}", "priority": "routine", "trigger_text": trig}

    if P_hi:
        avoid_ca = Ca_hi or Ca_up or PTH_lo
        why.append(f"ฟอสเฟตสูง (> {p_hi:g})")
        if phos > p_vhi:
            why.append(f"P > {p_vhi:g}")
            extra.append(f"P > {p_vhi:g}: ทบทวน adequacy / เวลา-ความถี่การฟอก และการกินยาพร้อมมื้ออาหาร")
        if avoid_ca:
            why.append("Ca สูง" if Ca_hi else (f"Ca > {ca_tg:g}" if Ca_up else f"PTH ต่ำ (< {pth_lo:g})"))
            extra.append("ลด/หยุด calcium-based binder" + (" · hold/ลด active vitamin D" if Ca_hi else "")
                         + (" · ลด/งด active vitamin D และ cinacalcet (PTH ต่ำ)" if PTH_lo else ""))
        if PTH_hi:
            why.append(f"PTH สูง (> {pth_hi:g})")
            extra.append((f"PTH สูงร่วม: hold active vitamin D จนกว่า P ≤ {p_hold:g} แล้วประเมินซ้ำ" if phos > p_hold
                          else "PTH สูงร่วม: แก้ฟอสเฟตก่อน แล้วประเมิน PTH ซ้ำ")
                         + (" · ถ้าต้องรักษา PTH ใช้ cinacalcet (Ca สูง)" if (Ca_hi or Ca_up) else ""))
        if Ca_lo:
            why.append(f"Ca ต่ำ (< {ca_lo:g})")
            extra.append("Ca ต่ำร่วม: ประเมินอาการ, albumin/ionized Ca, Mg, 25(OH)D")
        extra.append(advice)
        return card("binder_up", nonca if avoid_ca else cabin)
    if Ca_hi or Ca_up:
        why.append(f"แคลเซียมสูง (> {ca_hi:g})" if Ca_hi else f"Ca {ca_tg:g}–{ca_hi:g}")
        if PTH_hi:
            why.append(f"PTH สูง (> {pth_hi:g})")
            extra.append("ลด/หยุด calcium-based binder · งด active vitamin D" if Ca_hi else "ลด calcium-based binder · เลี่ยง active vitamin D")
            return card("pth_treat", "Cinacalcet 25 mg กินวันละครั้ง (Ca สูง — งด active vitamin D)")
        if PTH_lo:
            why.append(f"PTH ต่ำ (< {pth_lo:g})")
            extra.append("ลด/งด active vitamin D และ cinacalcet (ระวัง adynamic bone)")
        if P_lo:
            extra.append("P ต่ำร่วม: ลด/งด phosphate binder + ประเมินภาวะทุพโภชนาการ")
        if Ca_hi:
            extra.append("ถ้ายังสูงหลังปรับยา: พิจารณา dialysate Ca 1.5–2.0 mEq/L ชั่วคราว (ประเมินความเสี่ยงรายบุคคล)")
            return card("ca_review", "ลด/หยุด calcium-based binder และ hold/ลด active vitamin D")
        return card("ca_review", "ลด calcium-based binder / เปลี่ยนเป็น non-calcium binder · ประเมิน PTH และ active vitamin D")
    if Ca_lo:
        why.append(f"แคลเซียมต่ำ (< {ca_lo:g})")
        if PTH_hi:
            why.append(f"PTH สูง (> {pth_hi:g})")
            extra.append("PTH สูงร่วม: แก้ Ca ต่ำ/วิตามินดีต่ำก่อน · " + pth_regimen_for(pth, p))
        if PTH_lo:
            extra.append("PTH ต่ำร่วม: ลด/งด cinacalcet")
        if P_lo:
            extra.append("P ต่ำร่วม: ลด/งด phosphate binder + ประเมินภาวะทุพโภชนาการ")
        return card("ca_review", "ประเมินอาการ, albumin/ionized Ca, Mg, P, 25(OH)D, PTH ก่อนแก้ · รักษาเมื่อมีอาการหรือ PTH สูงกว่าเป้า"
                                 " · ไม่ใช้ calcium binder เพื่อแก้ Ca อย่างเดียว")
    if PTH_hi:
        why.append(f"PTH สูง (> {pth_hi:g}) · Ca และ P อยู่ในเกณฑ์")
        if P_lo:
            extra.append("P ต่ำร่วม: ลด/งด phosphate binder")
        return card("pth_treat", pth_regimen_for(pth, p))
    if PTH_lo:
        why.append(f"PTH ต่ำ (< {pth_lo:g})")
        extra.append("เลี่ยง calcium-based binder (PTH ต่ำ)")
        if P_lo:
            extra.append("P ต่ำร่วม: ลด/งด phosphate binder + ประเมินภาวะทุพโภชนาการ")
        return card("vitd_active_hold", "ลด/งด active vitamin D และ cinacalcet (ระวัง adynamic bone)")
    why.append(f"ฟอสเฟตต่ำ (< {p_lo:g})")
    return card("binder_hold", "ลด/งด phosphate binder + ประเมินภาวะทุพโภชนาการ")


IRON_CAUTION = "⚠️ ก่อนให้: ไม่มีการติดเชื้อรุนแรง/สงสัย CRBSI · ไม่มีประวัติแพ้เหล็ก · ไม่ให้เกิน 2 รอบฟอกติดกัน"


def iron_tiers_on(p):
    return str((p or {}).get("lab_ap_iron_tiers", "off") or "off").strip().lower() in ("on", "true", "1", "yes")


def iron_by_table(fer, tsat, hb, p):
    """กฎเหล็กตามตารางที่แพทย์กำหนด (7 ธ.ค. 2569) → ข้อเสนอ 1 รายการ หรือ None
    หยุด     : ferritin > สูง (800) หรือ TSAT > สูง (40)
    ≤ 200    : เหล็ก IV ชุดเต็ม (regimen) — รวมกรณี TSAT 21–40% (แพทย์สั่ง "ใช้แบบเดิม")
    201–500  : Hb < 10 และ TSAT ≤ 30 → regimen2 · TSAT ≤ 20 (Hb ≥ 10/ไม่ทราบ) → regimen2 (แบบเดิม: TSAT ต่ำ = เสนอ)
    501–800  : ไม่เสนออัตโนมัติ (พิจารณารายคน)
    ไม่มี ferritin : TSAT ≤ 20 → ชุดเต็ม (แบบเดิม)"""
    if fer is None and tsat is None:
        return None
    trig = " / ".join(x for x in (f"Ferritin {fer:g}" if fer is not None else "", f"TSAT {tsat:g}%" if tsat is not None else "",
                                  f"Hb {hb:g}" if hb is not None else "") if x)
    hi_f, hi_t, lo_f, lo_t = p["anemia_ferritin_high"], p["lab_ap_tsat_high"], p["anemia_ferritin_low"], p["anemia_tsat_low"]
    mid_f, mid_t, hb_thr = p["lab_ap_ferritin_mid"], p["lab_ap_tsat_mid"], p["lab_ap_iron_hb"]

    def give(regimen, why):
        return {"domain": "iron", "action": "iron_iv", "proposed": regimen, "rationale": f"{trig} — {why}\n{IRON_CAUTION}",
                "priority": "routine", "trigger_text": trig}
    if (fer is not None and fer > hi_f) or (tsat is not None and tsat > hi_t):
        return {"domain": "iron", "action": "iron_hold", "proposed": "งดเหล็ก IV จนกว่าจะตรวจซ้ำ",
                "rationale": f"{trig} — เกินเกณฑ์ (ferritin > {hi_f:g} หรือ TSAT > {hi_t:g}%) ทบทวนเหล็กเกิน/การติดเชื้อ/การอักเสบ",
                "priority": "routine", "trigger_text": trig}
    if fer is None:
        return give(p["lab_ap_iron_regimen"], f"TSAT ≤ {lo_t:g}% (ไม่มีค่า ferritin)") if tsat <= lo_t else None
    if fer <= lo_f:
        if tsat is not None and tsat <= lo_t:
            return give(p["lab_ap_iron_regimen"], f"ขาดเหล็กแท้ (ferritin ≤ {lo_f:g} และ TSAT ≤ {lo_t:g}%) — ให้เหล็ก IV ก่อนเริ่ม/เพิ่ม ESA")
        return give(p["lab_ap_iron_regimen"], f"ferritin ≤ {lo_f:g}" + (f" (TSAT {tsat:g}%)" if tsat is not None else " (ไม่มีค่า TSAT)"))
    if fer <= mid_f:
        if tsat is not None and tsat <= mid_t and hb is not None and hb < hb_thr:
            return give(p["lab_ap_iron_regimen2"], f"ferritin {lo_f:g}–{mid_f:g} + Hb < {hb_thr:g} + TSAT ≤ {mid_t:g}% (functional iron deficiency)")
        if tsat is not None and tsat <= lo_t:
            return give(p["lab_ap_iron_regimen2"], f"ferritin {lo_f:g}–{mid_f:g} + TSAT ≤ {lo_t:g}%"
                        + (f" (Hb {hb:g} ≥ {hb_thr:g})" if hb is not None else " (ไม่มีค่า Hb ที่วัดจริง)"))
        return None
    return None                                            # 501–800: ไม่เสนออัตโนมัติ

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS hd_lab_proposals (
    id SERIAL PRIMARY KEY,
    patient_id INTEGER NOT NULL,
    hn VARCHAR(20),
    domain VARCHAR(20) NOT NULL,
    lab_date DATE,
    trigger_text TEXT,
    action VARCHAR(30) NOT NULL,
    proposed TEXT,
    rationale TEXT,
    priority VARCHAR(10) DEFAULT 'routine',
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    created_at TIMESTAMP DEFAULT NOW(),
    decided_by VARCHAR(100),
    decided_at TIMESTAMP,
    note TEXT,
    relayed BOOLEAN DEFAULT FALSE,
    UNIQUE (patient_id, domain, lab_date)
);
CREATE INDEX IF NOT EXISTS idx_lab_proposals_status ON hd_lab_proposals (status);
"""

DOMAIN_TH = {"iron": "เหล็ก", "mbd": "Ca/P/PTH", "vitd": "วิตามินดี", "hbv": "ไวรัสตับอักเสบบี", "hcv": "ไวรัสตับอักเสบซี"}
ACTION_TH = {
    "iron_iv": "ให้เหล็ก IV", "iron_hold": "งดเหล็ก", "binder_up": "เพิ่ม/เริ่ม binder", "binder_hold": "ลด/งด binder",
    "ca_review": "ทบทวน Ca", "pth_treat": "รักษา PTH สูง", "vitd_active_hold": "ลด/งด active vit D",
    "vitd_supp": "เสริมวิตามินดี", "vitd_review": "ทบทวนวิตามินดี", "hbv_booster": "ฉีด HBV booster",
    "hbv_vaccine": "ฉีดวัคซีน HBV (series)", "hbv_review": "ทบทวน HBV / anti-HBs ต่ำ", "hbsag_pos": "HBsAg บวก — ทบทวน", "hcv_pos": "anti-HCV บวก — ส่งต่อ",
}


def _f(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _thai_today():
    return (datetime.now(timezone.utc) + timedelta(hours=7)).date()


def _positive(v) -> bool | None:
    """'Positive' / 'Reactive' / '+' → True · 'Negative'/'Non-reactive'/'-' → False · อื่น ๆ None"""
    if v is None:
        return None
    s = str(v).strip().lower()
    if not s:
        return None
    if any(w in s for w in ("non", "neg", "ลบ", "-", "nr")):
        return False
    if any(w in s for w in ("pos", "react", "บวก", "+", "detected")):
        return True
    return None


def protocol(get_setting=None) -> dict:
    """เกณฑ์ตัวเลข + ข้อความ regimen จาก ⚙️ (คืนค่าเริ่มต้นเมื่อว่าง)"""
    out = {}
    for k, dv in DEFAULTS.items():
        v = None
        if get_setting:
            try:
                v = get_setting(k, "")
            except Exception:
                v = None
        try:
            out[k] = float(v) if v not in ("", None) else dv
        except (TypeError, ValueError):
            out[k] = dv
    for k, dv in TEXT_DEFAULTS.items():
        v = None
        if get_setting:
            try:
                v = get_setting(k, "")
            except Exception:
                v = None
        out[k] = (str(v).strip() if v not in ("", None) else dv)
    return out


def is_enabled(get_setting=None) -> bool:
    try:
        if get_setting is None:
            from .blueprint import get_setting_value as get_setting
        return str(get_setting(SETTING_KEY, "off") or "off").strip().lower() == "on"
    except Exception:
        return False


# ───────────────────────── pure rules ─────────────────────────

def evaluate(labs: dict, p: dict | None = None, context: dict | None = None) -> list[dict]:
    """labs: {ferritin, tsat, phos, ca, albumin, pth, vitd, hbsag, antihbs, antihcv} (ค่าว่างได้)
    context: {prev_hbsag_pos: bool|None, prev_antihcv_pos: bool|None}
    → รายการข้อเสนอ [{"domain","action","proposed","rationale","priority","trigger_text"}] (ว่าง = ไม่มีอะไรต้องทำ)"""
    p = {**DEFAULTS, **TEXT_DEFAULTS, **(p or {})}
    ctx = context or {}
    out = []
    fer, tsat = _f(labs.get("ferritin")), _f(labs.get("tsat"))
    phos, ca, alb, pth = _f(labs.get("phos")), _f(labs.get("ca")), _f(labs.get("albumin")), _f(labs.get("pth"))
    vitd = _f(labs.get("vitd"))
    hbsag, antihbs, antihcv = _positive(labs.get("hbsag")), _f(labs.get("antihbs")), _positive(labs.get("antihcv"))

    # ── iron ──
    if iron_tiers_on(p):                                   # 7 ธ.ค. 2569: ตารางที่แพทย์กำหนด (⚙️ lab_ap_iron_tiers)
        _it = iron_by_table(fer, tsat, _f(labs.get("hb")), p)
        if _it:
            out.append(_it)
    elif fer is not None or tsat is not None:
        trig = " / ".join(x for x in (f"Ferritin {fer:g}" if fer is not None else "", f"TSAT {tsat:g}%" if tsat is not None else "") if x)
        if (fer is not None and fer > p["anemia_ferritin_high"]) or (tsat is not None and tsat > p["lab_ap_tsat_high"]):
            out.append({"domain": "iron", "action": "iron_hold", "proposed": "งดเหล็ก IV จนกว่าจะตรวจซ้ำ",
                        "rationale": f"{trig} — เกินเกณฑ์ (ferritin > {p['anemia_ferritin_high']:g} หรือ TSAT > {p['lab_ap_tsat_high']:g}%) เสี่ยงเหล็กเกิน",
                        "priority": "routine", "trigger_text": trig})
        elif (fer is not None and fer < p["anemia_ferritin_low"]) or (tsat is not None and tsat < p["anemia_tsat_low"]):
            out.append({"domain": "iron", "action": "iron_iv", "proposed": p["lab_ap_iron_regimen"],
                        "rationale": f"{trig} — ขาดเหล็ก (ferritin < {p['anemia_ferritin_low']:g} หรือ TSAT < {p['anemia_tsat_low']:g}%)",
                        "priority": "routine", "trigger_text": trig})

    # ── mbd ──
    ca_c = ca
    if ca is not None and alb is not None and alb < 4.0:
        ca_c = round(ca + 0.8 * (4.0 - alb), 2)
    mbd_bits = [x for x in (f"P {phos:g}" if phos is not None else "", f"Ca {ca:g}" + (f" (corr {ca_c:g})" if ca_c != ca else "") if ca is not None else "",
                            f"PTH {pth:g}" if pth is not None else "") if x]
    trig_m = " / ".join(mbd_bits)
    _mbd_tbl = mbd_table_on(p)
    if _mbd_tbl:                                           # 7 ธ.ค. 2569: ตาราง CKD-MBD ที่แพทย์กำหนด (⚙️ lab_ap_mbd_table) — การ์ดใบเดียว
        _mt = mbd_by_table(phos, ca_c, pth, p, trig_m)
        if _mt:
            if vitd_table_on(p) and _mt["action"] == "pth_treat" and _mt["proposed"].split("\n")[0] == pth_regimen_for(pth, p):
                _mt["proposed"] += f"\n{PTH_FOLLOWUP}"       # เริ่ม/เพิ่ม active vitamin D → ข้อความติดตามผล + ช่วงขนาดอ้างอิง
                _mt["rationale"] += f"\n{PTH_KDOQI_REF}"
            if pth_tiers_on(p) and pth is not None and ctx.get("pth_prev"):
                _tr = pth_trend_text(pth, ctx.get("pth_prev"))
                if _tr:
                    _mt["rationale"] += f"\n{_tr}"
            out.append(_mt)
        _ca_c_keep = ca_c
        phos = ca_c = pth = None                           # ข้ามกฎเดิมด้านล่าง (ค่าเหล่านี้ไม่ถูกใช้หลังบล็อก MBD)
    if phos is not None and phos > p["lab_ap_p_high"]:
        out.append({"domain": "mbd", "action": "binder_up", "proposed": p["lab_ap_binder_regimen"],
                    "rationale": f"{trig_m} — ฟอสเฟตสูง (> {p['lab_ap_p_high']:g})", "priority": "routine", "trigger_text": trig_m})
    elif phos is not None and phos < p["lab_ap_p_low"]:
        out.append({"domain": "mbd", "action": "binder_hold", "proposed": "ลด/งด phosphate binder + ประเมินภาวะทุพโภชนาการ",
                    "rationale": f"{trig_m} — ฟอสเฟตต่ำ (< {p['lab_ap_p_low']:g})", "priority": "routine", "trigger_text": trig_m})
    if ca_c is not None and ca_c > p["lab_ap_ca_high"]:
        out.append({"domain": "mbd", "action": "ca_review", "proposed": "ลด/หยุด calcium-based binder และ active vitamin D · พิจารณา dialysate Ca ต่ำ",
                    "rationale": f"{trig_m} — แคลเซียมสูง (> {p['lab_ap_ca_high']:g})", "priority": "routine", "trigger_text": trig_m})
    elif ca_c is not None and ca_c < p["lab_ap_ca_low"]:
        out.append({"domain": "mbd", "action": "ca_review", "proposed": "ทบทวน calcium / active vitamin D (แคลเซียมต่ำ)",
                    "rationale": f"{trig_m} — แคลเซียมต่ำ (< {p['lab_ap_ca_low']:g})", "priority": "routine", "trigger_text": trig_m})
    if pth is not None and pth > p["lab_ap_pth_high"]:
        hi_ca = ca_c is not None and ca_c > p["lab_ap_ca_high"]
        out.append({"domain": "mbd", "action": "pth_treat",
                    "proposed": ("cinacalcet 25 mg/วัน (Ca สูง — งด active vit D)" if hi_ca else p["lab_ap_pth_regimen"]),
                    "rationale": f"{trig_m} — PTH สูง (> {p['lab_ap_pth_high']:g})", "priority": "routine", "trigger_text": trig_m})
    elif pth is not None and pth < p["lab_ap_pth_low"]:
        out.append({"domain": "mbd", "action": "vitd_active_hold", "proposed": "ลด/งด active vitamin D และ cinacalcet (ระวัง adynamic bone)",
                    "rationale": f"{trig_m} — PTH ต่ำ (< {p['lab_ap_pth_low']:g})", "priority": "routine", "trigger_text": trig_m})

    # ── vit D ──
    if vitd_table_on(p):                                   # 7 ธ.ค. 2569: เอกสาร Vitamin D ที่แพทย์กำหนด (⚙️ lab_ap_vitd_table)
        _vt = vitd_by_table(vitd, _ca_c_keep if _mbd_tbl else ca_c, p)
        if _vt:
            out.append(_vt)
    elif vitd is not None and vitd < p["lab_ap_vitd_low"]:
        out.append({"domain": "vitd", "action": "vitd_supp", "proposed": p["lab_ap_vitd_regimen"],
                    "rationale": f"25-OH vitamin D {vitd:g} ng/mL — ต่ำ (< {p['lab_ap_vitd_low']:g})", "priority": "routine",
                    "trigger_text": f"VitD {vitd:g}"})

    # ── hepatitis ──
    if hbsag is True and not ctx.get("prev_hbsag_pos"):
        out.append({"domain": "hbv", "action": "hbsag_pos", "proposed": "ยืนยัน HBsAg ซ้ำ + HBV DNA · จัดเครื่อง/โซนแยก · แจ้งทีมควบคุมการติดเชื้อ",
                    "rationale": "HBsAg บวก (ครั้งแรกในระบบ)", "priority": "urgent", "trigger_text": "HBsAg Positive"})
    elif hbv_table_on(p):                                  # 7 ธ.ค. 2569: เอกสาร anti-HBs < 10 ที่แพทย์กำหนด (⚙️ lab_ap_hbv_table)
        _hv = hbv_by_table(hbsag, antihbs, ctx, p)
        if _hv:
            out.append(_hv)
    elif hbsag is False and antihbs is not None and antihbs < p["lab_ap_antihbs_low"]:
        out.append({"domain": "hbv", "action": "hbv_booster", "proposed": p["lab_ap_hbv_regimen"],
                    "rationale": f"anti-HBs {antihbs:g} < {p['lab_ap_antihbs_low']:g} mIU/mL (HBsAg ลบ) — ภูมิไม่พอ",
                    "priority": "routine", "trigger_text": f"anti-HBs {antihbs:g}"})
    if antihcv is True and not ctx.get("prev_antihcv_pos"):
        out.append({"domain": "hcv", "action": "hcv_pos", "proposed": "ส่งตรวจ HCV RNA · ส่งต่ออายุรแพทย์ทางเดินอาหาร/ตับ · จัดเครื่องแยก",
                    "rationale": "anti-HCV บวก (ครั้งแรกในระบบ)", "priority": "urgent", "trigger_text": "anti-HCV Positive"})
    return out


# ───────────────────────── generate (DB) ─────────────────────────

def _latest_labs(cur, patient_id, since):
    """ค่าล่าสุดที่ไม่ว่างของแต่ละตัว (ภายใน lookback) + วันที่ของค่าที่ใหม่ที่สุด"""
    cur.execute("""SELECT lab_date, ferritin, tsat, phos, ca, albumin, pth, vitd, hbsag, antihbs, antihcv
                   FROM hd_labs WHERE patient_id = %s AND lab_date >= %s AND COALESCE(verified_status,'manual') <> 'rejected'
                   ORDER BY lab_date DESC LIMIT 10""", (patient_id, since))
    keys = ("ferritin", "tsat", "phos", "ca", "albumin", "pth", "vitd", "hbsag", "antihbs", "antihcv")
    labs, dates = {}, {}
    for r in cur.fetchall():
        for i, k in enumerate(keys, start=1):
            if k not in labs and r[i] not in (None, ""):
                labs[k] = r[i]
                dates[k] = r[0]
    return labs, dates


def _prev_positive(cur, patient_id, col, before):
    try:
        cur.execute(f"SELECT {col} FROM hd_labs WHERE patient_id = %s AND lab_date < %s AND {col} IS NOT NULL ORDER BY lab_date DESC LIMIT 3",
                    (patient_id, before))
        return any(_positive(r[0]) for r in cur.fetchall())
    except Exception:
        return False


def generate(conn, proto: dict | None = None) -> list[dict]:
    """สแกนผู้ป่วย active ทุกคน → สร้างข้อเสนอ pending ใหม่ (กันซ้ำ) → คืนรายการที่สร้าง"""
    p = {**DEFAULTS, **TEXT_DEFAULTS, **(proto or {})}
    created = []
    since = (_thai_today() - timedelta(days=int(p["lab_ap_lookback_days"]))).isoformat()
    with conn.cursor() as cur:
        cur.execute(CREATE_SQL)
        cur.execute("SELECT id, hn, patient_name FROM hd_patient_mapping WHERE is_active = TRUE ORDER BY id")
        patients = cur.fetchall()
        hb_by_pid = {}
        if iron_tiers_on(p):                               # Hb ที่วัดจริง (แหล่งเดียวกับ Anemia Center) — อ่านไม่ได้ = ไม่มี Hb (กฎยังทำงาน)
            try:
                from . import hb_source as _hs
                _pts, _ = _hs.measured(cur, [x[0] for x in patients], since=since, savepoint=True)
                hb_by_pid = {k: v[-1]["hb"] for k, v in _pts.items() if v}
            except Exception as e:  # noqa: BLE001
                logger.info("lab autopilot: hb unavailable: %s", type(e).__name__)
        for pid, hn, name in patients:
            try:
                labs, dates = _latest_labs(cur, pid, since)
                if labs and pid in hb_by_pid:
                    labs["hb"] = hb_by_pid[pid]
            except Exception as e:  # noqa: BLE001 — hd_labs อาจยังไม่มีคอลัมน์บางตัวในบางสภาพแวดล้อม
                conn.rollback()
                logger.info("lab autopilot: labs unavailable for %s: %s", hn, e)
                continue
            if not labs:
                continue
            hb_date = max(dates.values()) if dates else None
            ctx = {}
            if labs.get("hbsag") is not None and hb_date:
                ctx["prev_hbsag_pos"] = _prev_positive(cur, pid, "hbsag", dates.get("hbsag"))
            if labs.get("antihcv") is not None and hb_date:
                ctx["prev_antihcv_pos"] = _prev_positive(cur, pid, "antihcv", dates.get("antihcv"))
            if pth_tiers_on(p) and mbd_table_on(p) and labs.get("pth") is not None and dates.get("pth"):   # แนวโน้ม PTH (ข้อมูลประกอบ)
                try:
                    cur.execute("SAVEPOINT sp_pth_prev")
                    cur.execute("""SELECT pth, lab_date FROM hd_labs WHERE patient_id = %s AND pth IS NOT NULL AND lab_date < %s
                                   AND COALESCE(verified_status,'manual') <> 'rejected' ORDER BY lab_date DESC LIMIT 1""", (pid, dates["pth"]))
                    _pp = cur.fetchone()
                    cur.execute("RELEASE SAVEPOINT sp_pth_prev")
                    if _pp:
                        ctx["pth_prev"] = (_pp[0], _pp[1])
                except Exception as e:  # noqa: BLE001
                    cur.execute("ROLLBACK TO SAVEPOINT sp_pth_prev")
                    logger.info("lab autopilot: pth trend unavailable: %s", type(e).__name__)
            if hbv_table_on(p) and labs.get("antihbs") is not None:      # ข้อมูลประกอบกฎ HBV — อ่านไม่ได้ = ถือว่าไม่ทราบ (กฎยังทำงาน)
                try:
                    cur.execute("SAVEPOINT sp_hbv_ctx")
                    ctx.update(hbv_context(cur, pid))
                    cur.execute("RELEASE SAVEPOINT sp_hbv_ctx")
                except Exception as e:  # noqa: BLE001
                    cur.execute("ROLLBACK TO SAVEPOINT sp_hbv_ctx")
                    logger.info("lab autopilot: hbv context unavailable: %s", type(e).__name__)
            for prop in evaluate(labs, p, ctx):
                dom = prop["domain"]
                lab_date = max((dates[k] for k in dates if k in _DOMAIN_KEYS[dom]), default=hb_date)
                cur.execute("""SELECT status, decided_at FROM hd_lab_proposals WHERE patient_id = %s AND domain = %s
                               ORDER BY id DESC LIMIT 1""", (pid, dom))
                last = cur.fetchone()
                if last and last[0] == "pending":
                    continue
                if last and last[1] and (_thai_today() - last[1].date()).days < int(p["lab_ap_min_interval_days"]) and prop["priority"] != "urgent":
                    continue
                cur.execute("SELECT 1 FROM hd_lab_proposals WHERE patient_id = %s AND domain = %s AND lab_date = %s", (pid, dom, lab_date))
                if cur.fetchone():
                    continue
                cur.execute("""INSERT INTO hd_lab_proposals (patient_id, hn, domain, lab_date, trigger_text, action, proposed, rationale, priority)
                               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                            (pid, hn, dom, lab_date, prop["trigger_text"], prop["action"], prop["proposed"], prop["rationale"], prop["priority"]))
                created.append({"id": cur.fetchone()[0], "hn": hn, "name": name, "domain": dom, "action": prop["action"],
                                "proposed": prop["proposed"], "rationale": prop["rationale"], "priority": prop["priority"],
                                "trigger_text": prop["trigger_text"], "lab_date": lab_date.isoformat() if lab_date else None})
    conn.commit()
    return created


_DOMAIN_KEYS = {"iron": ("ferritin", "tsat"), "mbd": ("phos", "ca", "albumin", "pth"), "vitd": ("vitd",),
                "hbv": ("hbsag", "antihbs"), "hcv": ("antihcv",)}


# ───────────────────────── messages ─────────────────────────

def line_summary(created: list[dict], base_url: str) -> str:
    if not created:
        return ""
    urgent = [c for c in created if c["priority"] == "urgent"]
    L = [f"🧪→💊 Lab Autopilot — {len(created)} ข้อเสนอจากผลแล็บ (รออนุมัติ)" + (f" · 🚨 ด่วน {len(urgent)}" if urgent else ""), "━━━━━━━━━━━━"]
    for c in sorted(created, key=lambda x: (x["priority"] != "urgent", x["hn"]))[:10]:
        L.append(f"{'🚨' if c['priority'] == 'urgent' else '•'} {c['name']} (HN {c['hn']}) {c['trigger_text']} → {ACTION_TH.get(c['action'], c['action'])}")
    if len(created) > 10:
        L.append(f"… อีก {len(created) - 10} รายการ")
    L.append("━━━━━━━━━━━━")
    L.append(f"✍️ กดปุ่ม ✓/✗ ด้านล่าง หรือพิมพ์ 'อนุมัติแล็บ <เลข>' · แก้ข้อความ/ดูทั้งหมด: {base_url}/hd/esa (แท็บ 🧪 Lab→Order)")
    return "\n".join(L)


def quick_reply_items(created: list[dict], max_items: int = 12) -> list[dict]:
    """ปุ่ม LINE quick reply คู่ อนุมัติ/ไม่ปรับ ต่อข้อเสนอ (สูงสุด 13 ปุ่มตาม LINE) — เรียงด่วนก่อน"""
    items = []
    for c in sorted(created, key=lambda x: (x.get("priority") != "urgent", x.get("hn") or "")):
        if len(items) + 2 > max_items:
            break
        tag = f"#{c['id']} {(c.get('name') or '')[:8]}"
        items.append({"type": "action", "action": {"type": "message", "label": f"✓ {tag}"[:20], "text": f"อนุมัติแล็บ {c['id']}"}})
        items.append({"type": "action", "action": {"type": "message", "label": f"✗ {tag}"[:20], "text": f"ไม่ปรับแล็บ {c['id']}"}})
    return items


def nurse_order_text(row: dict, physician_name: str) -> str:
    """ข้อความส่งเข้ากลุ่มพยาบาลเมื่อแพทย์อนุมัติ (ใช้ท่อ physician_order เดิม)"""
    return (f"💊 คำสั่งแพทย์ (จากผลแล็บ) — {row.get('name') or ''} HN {row.get('hn')}\n"
            f"🧪 {row.get('trigger_text') or ''}\n"
            f"📝 {row.get('proposed') or ''}\n"
            f"เหตุผล: {row.get('rationale') or ''}\n"
            f"👨‍⚕️ {physician_name} · {(datetime.now(timezone.utc) + timedelta(hours=7)).strftime('%d/%m %H:%M')}")
