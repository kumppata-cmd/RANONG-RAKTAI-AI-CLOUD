"""🪪 เลขบัตรประชาชน + สิทธิ์การรักษา ของผู้ป่วย (แพทย์อนุมัติ 5 ธ.ค. 2569 · ข้อยกเว้นช่วงหยุดเพิ่มฟีเจอร์)

⚙️ patient_identity_fields (ค่าเริ่มต้น ปิด)

เก็บในตารางแยก hd_patient_identity (ไม่เพิ่มคอลัมน์ใน hd_patient_mapping) เพื่อให้เลขบัตรไม่ติดไปกับ
คำสั่งอ่านข้อมูลผู้ป่วยเดิม (รายชื่อ / LINE / Passport / PDF / รายงาน) โดยไม่ตั้งใจ

กฎของเลขบัตร
- รายการรวมคืนเฉพาะแบบปิดหลัก (4 หลักท้าย) · เลขเต็มขอได้ทีละคน เฉพาะแพทย์/แอดมิน และมี audit
- ไม่ใส่เลขบัตรใน log / audit / LINE
- เลขบัตรไทย 13 หลักต้องผ่านเลขตรวจสอบหลักที่ 13 · เอกสารอื่น (หนังสือเดินทาง/บัตรต่างด้าว) เลือกชนิด "อื่น ๆ"
"""
import re

SWITCH = "patient_identity_fields"
SCHEMES = {
    "uc": "สปสช. (บัตรทอง)",
    "sso": "ประกันสังคม",
    "csmbs": "ข้าราชการ (กรมบัญชีกลาง)",
    "lgo": "อปท.",
    "state_ent": "รัฐวิสาหกิจ",
    "cash": "จ่ายสด",
    "private": "ประกันเอกชน",
    "foreign": "ต่างด้าว / ประกันสุขภาพต่างด้าว",
    "other": "อื่น ๆ",
}
ID_TYPES = {"thai": "บัตรประชาชน 13 หลัก", "other": "เอกสารอื่น (หนังสือเดินทาง/บัตรต่างด้าว)"}

SQL = [
    """CREATE TABLE IF NOT EXISTS hd_patient_identity (
    patient_id INTEGER PRIMARY KEY, hn VARCHAR(20),
    id_type VARCHAR(10), national_id VARCHAR(20),
    scheme VARCHAR(20), scheme_note VARCHAR(200),
    updated_by VARCHAR(100), updated_at TIMESTAMP DEFAULT NOW())""",
]


def enabled(get_setting):
    try:
        return str(get_setting(SWITCH, "off") or "off").strip().lower() in ("on", "true", "1", "yes")
    except Exception:
        return False


def valid_thai_id(s):
    """เลขบัตรประชาชนไทย 13 หลัก: หลักที่ 13 = (11 − (Σ หลักที่ i × (14 − i)) mod 11) mod 10"""
    s = str(s or "")
    if not re.fullmatch(r"\d{13}", s):
        return False
    total = sum(int(s[i]) * (13 - i) for i in range(12))
    return (11 - total % 11) % 10 == int(s[12])


def mask(v):
    """แสดงเฉพาะ 4 ตัวท้าย — ค่าว่าง = ''"""
    v = str(v or "")
    if not v:
        return ""
    return "•" * max(len(v) - 4, 0) + v[-4:] if len(v) > 4 else "•" * len(v)


def clean(body):
    """ตรวจข้อมูลเข้า → (dict, None) หรือ (None, ข้อความผิดพลาด)
    คีย์ national_id ไม่อยู่ใน body = ไม่แตะเลขเดิม · ส่งค่าว่าง = ล้างเลข"""
    out = {}
    if "scheme" in body:
        sc = str(body.get("scheme") or "").strip().lower()
        if sc and sc not in SCHEMES:
            return None, "สิทธิ์การรักษาไม่ถูกต้อง"
        out["scheme"] = sc or None
    if "scheme_note" in body:
        out["scheme_note"] = (str(body.get("scheme_note") or "").strip()[:200]) or None
    if "national_id" in body:
        raw = re.sub(r"[\s\-]", "", str(body.get("national_id") or "")).upper()
        typ = str(body.get("id_type") or "thai").strip().lower()
        if typ not in ID_TYPES:
            return None, "ชนิดเอกสารไม่ถูกต้อง"
        if not raw:
            out["national_id"], out["id_type"] = None, None
        elif typ == "thai":
            if not valid_thai_id(raw):
                return None, "เลขบัตรประชาชนไม่ถูกต้อง (ต้องเป็นเลข 13 หลักและผ่านเลขตรวจสอบ) — ตรวจการพิมพ์อีกครั้ง"
            out["national_id"], out["id_type"] = raw, "thai"
        else:
            if not re.fullmatch(r"[A-Z0-9]{5,20}", raw):
                return None, "เลขเอกสารต้องเป็นตัวอักษรอังกฤษ/ตัวเลข 5–20 ตัว"
            out["national_id"], out["id_type"] = raw, "other"
    if not out:
        return None, "ไม่มีข้อมูลที่จะบันทึก"
    return out, None


def patient_by_hn(cur, hn):
    cur.execute("SELECT id, hn FROM hd_patient_mapping WHERE hn = %s", (str(hn or "").strip(),))
    return cur.fetchone()


def upsert(cur, patient, data, by):
    """บันทึกเฉพาะคีย์ที่ส่งมา (คีย์อื่นคงเดิม) — ชื่อคอลัมน์มาจากรายการคงที่เท่านั้น"""
    cols = [c for c in ("id_type", "national_id", "scheme", "scheme_note") if c in data]
    vals = [data[c] for c in cols]
    sets = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols)
    cur.execute(f"""INSERT INTO hd_patient_identity (patient_id, hn, {", ".join(cols)}, updated_by, updated_at)
                    VALUES (%s, %s, {", ".join(["%s"] * len(cols))}, %s, NOW())
                    ON CONFLICT (patient_id) DO UPDATE SET {sets}, hn = EXCLUDED.hn,
                        updated_by = EXCLUDED.updated_by, updated_at = NOW()""",
                [patient[0], patient[1]] + vals + [str(by or "")[:100]])


def masked_map(cur):
    """→ {hn: {scheme, scheme_label, scheme_note, has_id, id_masked, id_type}} — ไม่มีเลขเต็ม"""
    cur.execute("""SELECT p.hn, i.scheme, i.scheme_note, i.national_id, i.id_type
                   FROM hd_patient_identity i JOIN hd_patient_mapping p ON p.id = i.patient_id""")
    out = {}
    for hn, sc, note, nid, typ in cur.fetchall():
        out[hn] = {"scheme": sc, "scheme_label": SCHEMES.get(sc or "", ""), "scheme_note": note,
                   "has_id": bool(nid), "id_masked": mask(nid), "id_type": typ}
    return out


def full_id(cur, patient_id):
    """→ (national_id, id_type) หรือ (None, None) — เรียกเฉพาะทางที่ตรวจสิทธิ์แพทย์/แอดมินและบันทึก audit แล้ว"""
    cur.execute("SELECT national_id, id_type FROM hd_patient_identity WHERE patient_id = %s", (patient_id,))
    r = cur.fetchone()
    return (r[0], r[1]) if r else (None, None)


def scheme_counts(rows, active_hns):
    """นับผู้ป่วย active ตามสิทธิ์ (ไม่ระบุ = 'unset')"""
    out = {}
    for hn in active_hns:
        k = (rows.get(hn) or {}).get("scheme") or "unset"
        out[k] = out.get(k, 0) + 1
    return out


# ── 5 ธ.ค. 2569 (แพทย์อนุมัติ): นำเข้าเลขบัตรจาก Excel ทั้งชุด (ไฟล์ "ข้อมูล Pt ประจำเดือน") ──
#    เติมเฉพาะคนที่ยังไม่มีเลขในระบบ · ไม่เขียนทับเลขเดิม · ไม่แตะสิทธิ์การรักษา · ผลตรวจแสดงเลขแบบปิดหลักเท่านั้น
_HN_KEYS = ("hn", "hnclinic", "hnคลินิก", "hn(clinic)", "hn(คลินิก)", "เลขhn")
_ID_KEYS = ("id", "cid", "pid", "เลขบัตรประชาชน", "เลขบัตร", "เลขประจำตัวประชาชน", "เลขที่บัตรประชาชน", "idcard", "nationalid")


def _nrm(v):
    return re.sub(r"\s+", "", str(v or "")).lower()


def _cell_text(v):
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v if v is not None else "").strip()


def parse_id_sheets(sheets):
    """sheets = [(ชื่อแผ่น, rows)] → {"ids": {hn: เลข}, "bad": [{hn, reason}], "sheets": n, "errors": [...]}
    แผ่นหลัง ๆ ทับแผ่นก่อน (ข้อมูลเดือนล่าสุดชนะ) · HN เดียวกันแต่เลขไม่ตรงกันระหว่างแผ่น → ไม่นำเข้า แจ้งให้ตรวจ
    เลข 12 หลักจากเซลล์ตัวเลข = Excel ตัดเลข 0 นำหน้า → เติม 0 แล้วตรวจเลขตรวจสอบ"""
    seen, used, errors = {}, 0, []
    for name, rows in sheets:
        hdr_i, hn_c, id_c = -1, None, None
        for i, r in enumerate(rows[:40]):
            cells = [_nrm(c) for c in r]
            hn_c = next((j for j, c in enumerate(cells) if c in _HN_KEYS), None)
            id_c = next((j for j, c in enumerate(cells) if c in _ID_KEYS), None)
            if hn_c is not None and id_c is not None:
                hdr_i = i
                break
        if hdr_i < 0:
            continue
        used += 1
        for r in rows[hdr_i + 1:]:
            hn = _cell_text(r[hn_c] if hn_c < len(r) else None).upper()
            raw = r[id_c] if id_c < len(r) else None
            val = re.sub(r"[\s\-]", "", _cell_text(raw))
            if not hn or not re.search(r"\d", hn) or not val:
                continue
            if isinstance(raw, (int, float)) and re.fullmatch(r"\d{12}", val):
                val = "0" + val
            seen.setdefault(hn, [])
            if val not in seen[hn]:
                seen[hn].append(val)
    if not used:
        errors.append("ไม่พบแถวหัวตาราง (ต้องมีคอลัมน์ HN หรือ HN clinic และคอลัมน์ ID / เลขบัตรประชาชน)")
    ids, bad = {}, []
    for hn, vals in seen.items():
        if len(vals) > 1:
            bad.append({"hn": hn, "reason": "เลขบัตรในแต่ละแผ่นงานไม่ตรงกัน"})
        elif not re.fullmatch(r"\d{13}", vals[0]):
            bad.append({"hn": hn, "reason": "ไม่ใช่เลข 13 หลัก (ถ้าเป็นหนังสือเดินทาง กรอกเองแบบ \"เอกสารอื่น\")"})
        elif not valid_thai_id(vals[0]):
            bad.append({"hn": hn, "reason": "เลขตรวจสอบไม่ผ่าน — น่าจะพิมพ์ผิดในไฟล์"})
        else:
            ids[hn] = vals[0]
    return {"ids": ids, "bad": bad, "sheets": used, "errors": errors}


def plan_import(cur, ids):
    """เทียบกับระบบ → {"new": [(patient_id, hn, เลข)], "same": n, "conflict": [hn], "unmatched": [hn]}"""
    hns = sorted(ids)
    if not hns:
        return {"new": [], "same": 0, "conflict": [], "unmatched": []}
    cur.execute("""SELECT UPPER(p.hn), p.id, p.hn, i.national_id FROM hd_patient_mapping p
                   LEFT JOIN hd_patient_identity i ON i.patient_id = p.id WHERE UPPER(p.hn) = ANY(%s)""", (hns,))
    have = {r[0]: r for r in cur.fetchall()}
    out = {"new": [], "same": 0, "conflict": [], "unmatched": []}
    for hn in hns:
        r = have.get(hn)
        if not r:
            out["unmatched"].append(hn)
        elif not r[3]:
            out["new"].append((r[1], r[2], ids[hn]))
        elif r[3] == ids[hn]:
            out["same"] += 1
        else:
            out["conflict"].append(hn)
    return out


def apply_import(cur, plan, by):
    """บันทึกเฉพาะรายการ new (คนที่ยังไม่มีเลข) → จำนวนที่บันทึก"""
    n = 0
    for pid, hn, nid in plan["new"]:
        cur.execute("""INSERT INTO hd_patient_identity (patient_id, hn, id_type, national_id, updated_by, updated_at)
                       VALUES (%s, %s, 'thai', %s, %s, NOW())
                       ON CONFLICT (patient_id) DO UPDATE SET id_type = 'thai', national_id = EXCLUDED.national_id,
                           hn = EXCLUDED.hn, updated_by = EXCLUDED.updated_by, updated_at = NOW()
                       WHERE hd_patient_identity.national_id IS NULL""", (pid, hn, nid, str(by or "")[:100]))
        n += cur.rowcount
    return n


def import_report(parsed, plan, saved=None):
    """สรุปสำหรับหน้าจอ — ไม่มีเลขบัตรเต็ม (มีเฉพาะ HN + เหตุผล)"""
    rep = {"sheets": parsed["sheets"], "errors": parsed["errors"], "valid": len(parsed["ids"]), "bad": parsed["bad"][:200],
           "new": len(plan["new"]), "same": plan["same"], "conflict": plan["conflict"][:200], "unmatched": plan["unmatched"][:200]}
    if saved is not None:
        rep["saved"] = saved
    return rep
