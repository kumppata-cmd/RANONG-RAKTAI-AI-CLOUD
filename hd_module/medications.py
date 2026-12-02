"""ระบบยาครบวงจร — 22 พ.ย. 2569 (แพทย์สั่ง: พยาบาลแก้ได้+รอแพทย์รับทราบ, ข้อเสริม 1–4)

หลักความปลอดภัย (ตามกติการะบบ): AI อ่านรูปยา = เสนอฉบับร่างเท่านั้น (verify_status='ai_draft')
ยาเข้ารายการจริงเมื่อแพทย์/แอดมินกดยืนยัน · การแก้ของพยาบาลมีผลทันทีแต่ติดป้าย 'pending'
รอแพทย์รับทราบ · ไม่มีการลบจริง — หยุดยา = is_active FALSE + เหตุผล
"""
import json
import logging
import os
import re

logger = logging.getLogger("hd.medications")

# สถานะการยืนยัน
ST_AI = "ai_draft"       # จาก AI อ่านรูป — ยังไม่ถือเป็นยาปัจจุบันจนกว่าแพทย์ยืนยัน
ST_PENDING = "pending"   # พยาบาลเพิ่ม/แก้ — มีผลแล้ว รอแพทย์รับทราบ
ST_OK = "confirmed"

# ข้อ 3: ยากลุ่มต้องระวังในโรคไต (rule-based — เตือน ไม่บล็อก)
RENAL_CAUTION = (
    ("nsaid", "NSAIDs — เลี่ยงในผู้ป่วยไต"),
    ("ibuprofen", "NSAIDs — เลี่ยงในผู้ป่วยไต"),
    ("diclofenac", "NSAIDs — เลี่ยงในผู้ป่วยไต"),
    ("naproxen", "NSAIDs — เลี่ยงในผู้ป่วยไต"),
    ("mefenamic", "NSAIDs — เลี่ยงในผู้ป่วยไต"),
    ("ponstan", "NSAIDs — เลี่ยงในผู้ป่วยไต"),
    ("metformin", "ระวังใน ESRD — สะสม/lactic acidosis"),
    ("nitrofurantoin", "ห้ามใน GFR ต่ำ"),
    ("spironolactone", "ระวัง K สูงในผู้ป่วยฟอกไต"),
    ("kcl", "โพแทสเซียมเสริม — ระวัง K สูง"),
    ("potassium chloride", "โพแทสเซียมเสริม — ระวัง K สูง"),
    ("gentamicin", "aminoglycoside — ปรับขนาดตามการฟอก"),
    ("amikacin", "aminoglycoside — ปรับขนาดตามการฟอก"),
    ("vancomycin", "ปรับขนาดตามการฟอก/ระดับยา"),
    ("enoxaparin", "LMWH — สะสมในไตวาย ระวังเลือดออก"),
    ("colchicine", "ลดขนาดใน ESRD"),
    ("baclofen", "สะสมในไตวาย — ซึม/สับสน"),
    ("gabapentin", "ปรับขนาดตามการฟอก"),
    ("pregabalin", "ปรับขนาดตามการฟอก"),
    ("digoxin", "ระวังพิษยา — ติดตามระดับ/K"),
    ("alum", "ยาลดกรดมีอะลูมิเนียม — เลี่ยงสะสมในผู้ป่วยไต"),
)


def _norm(s):
    return re.sub(r"[^a-z0-9ก-๙]+", "", (s or "").lower())


def _dosekey(s):
    return re.sub(r"[^0-9a-z.]", "", (s or "").lower())


def _freqkey(s):
    return re.sub(r"[^0-9a-zก-๙]", "", (s or "").lower())


def find_pending_duplicate(cur, patient_id, drug, dose, frequency):
    """28 พ.ย. 2569: มีร่าง ai_draft/pending ของผู้ป่วยนี้ที่ 'ยาเดียวกัน+ขนาดเดียวกัน' ค้างอยู่แล้วไหม → id หรือ None
    (ใช้กันทุกทางเข้า: LINE ขั้น 3 · รูปยาจาก LINE · หน้าอ่านใบยา · OCR ใน HD) — ความถี่ต่างกันไม่นับซ้ำ"""
    cur.execute("""SELECT id, drug_name, dose, frequency FROM hd_medication_orders
                   WHERE patient_id = %s AND verify_status IN (%s, %s) AND is_active = FALSE
                   ORDER BY id""", (patient_id, ST_AI, ST_PENDING))
    k, dk, fk = _drugkey(drug), _dosekey(dose), _freqkey(frequency)
    for rid, dn, ds, fq in cur.fetchall():
        if _drugkey(dn) == k and _dosekey(ds) == dk and _freqkey(fq) == fk:
            return rid
    return None


def find_active_same(cur, patient_id, drug, dose, frequency):
    """30 พ.ย. 2569: ยาปัจจุบันที่ใช้อยู่ (is_active) ของผู้ป่วยนี้ 'ยาเดียวกัน+ขนาด+ความถี่เดียวกัน' มีแล้วไหม → id หรือ None
    ใช้ตอนอ่านซ้ำใบยาเก่าจาก LINE (med_rescue) — ใบเก่ามักซ้ำกับยาที่ยืนยันไปแล้ว ไม่ควรร่างซ้ำให้แพทย์ตรวจอีก"""
    cur.execute("""SELECT id, drug_name, dose, frequency FROM hd_medication_orders
                   WHERE patient_id = %s AND is_active = TRUE ORDER BY id""", (patient_id,))
    # ชื่อยาเทียบทั้งความแรง (_norm) — ต่างความแรง = ปรับยา ต้องร่างให้แพทย์เห็น (ต่างจาก find_pending_duplicate ที่ใช้ _drugkey)
    # ขนาด/ครั้ง: ใบยาเขียน "1 mg"/"1 tab"/"1 เม็ด" ปนกัน → เทียบตัวเลขเมื่อมีทั้งคู่ ไม่มีตัวเลขค่อยเทียบข้อความ
    def _dnum(x):
        m = re.findall(r"\d+(?:\.\d+)?", x or "")
        return m[0] if m else None
    k, fk = _norm(drug), _freqkey(frequency)
    for rid, dn, ds, fq in cur.fetchall():
        if _freqkey(fq) != fk:
            continue
        if _norm(dn) != k and not same_name(drug, dn):     # 2 ธ.ค. 2569: ชื่อเรียกอื่น + ขนาดเท่ากัน = ยาเดียวกัน
            continue
        n1, n2 = _dnum(dose), _dnum(ds)
        if (n1 is not None and n2 is not None and float(n1) == float(n2)) or (n1 is None and n2 is None and _dosekey(dose) == _dosekey(ds)):
            return rid
    return None


def dedup_pending_drafts(cur, patient_id=None, who="system"):
    """รวมร่างที่ซ้ำกัน (ยา+ขนาด+ความถี่เดียวกัน) ของผู้ป่วย: เก็บตัวเก่าสุด ที่เหลือปิดเป็น 'merged' พร้อมหมายเหตุ · คืนจำนวนที่ปิด"""
    params = [ST_AI]
    where = "verify_status = %s AND is_active = FALSE"
    if patient_id is not None:
        where += " AND patient_id = %s"
        params.append(patient_id)
    cur.execute(f"SELECT id, patient_id, drug_name, dose, frequency FROM hd_medication_orders WHERE {where} ORDER BY patient_id, id", params)
    seen = {}
    dup_ids = []
    for rid, pid, dn, ds, fq in cur.fetchall():
        key = (pid, _drugkey(dn), _dosekey(ds), _freqkey(fq))
        if key in seen:
            dup_ids.append((rid, seen[key]))
        else:
            seen[key] = rid
    for rid, keep in dup_ids:
        cur.execute("""UPDATE hd_medication_orders SET verify_status = 'merged', updated_at = NOW(),
                           notes = LEFT(CONCAT_WS('; ', NULLIF(notes,''), %s), 300)
                       WHERE id = %s""", (f"ซ้ำกับร่าง #{keep} (รวมอัตโนมัติ)", rid))
    return len(dup_ids)


def _drugkey(s):
    """ชื่อยาแบบตัดขนาด/หน่วยทิ้ง — ให้ 'Amlodipine 5 mg' ชนกับ 'Amlodipine 10 mg' ได้.
    2 ธ.ค. 2569: ชื่อเรียกอื่นของยาเดียวกัน (CaCO3 = Calcium carbonate · Sodamint = Sodium bicarbonate · Lasix = Furosemide)
    → คีย์เดียวกัน (drug_synonyms) · ไม่รู้จัก = วิธีเดิม"""
    try:
        from .drug_synonyms import canon
        c = canon(s)
        if c:
            return re.sub(r"[^a-zก-๙]+", "", c)
    except Exception:  # noqa: BLE001
        pass
    s = (s or "").lower()
    s = re.sub(r"\d+(\.\d+)?", " ", s)
    s = re.sub(r"\b(mg|mcg|g|ml|iu|u|unit|units|tab|tabs|cap|caps)\b", " ", s)
    s = re.sub(r"(มก|มล|เม็ด|แคปซูล|หน่วย|ยูนิต)", " ", s)
    return re.sub(r"[^a-zก-๙]+", "", s)


def med_warnings(cur, patient_id, drug_name, exclude_id=None):
    """ตรวจ 3 อย่าง: ยาซ้ำซ้อน · ตรงกับยาที่แพ้ · กลุ่มต้องระวังในโรคไต. คืน list[str]."""
    warns = []
    nd = _norm(drug_name)
    nk = _drugkey(drug_name)
    if not nd:
        return warns
    try:
        cur.execute("""SELECT id, drug_name FROM hd_medication_orders
                       WHERE patient_id = %s AND is_active = TRUE""", (patient_id,))
        for oid, dn in cur.fetchall():
            if exclude_id and oid == exclude_id:
                continue
            k2 = _drugkey(dn)
            if nk and k2 and (k2 == nk or nk in k2 or k2 in nk):
                warns.append(f"⚠️ อาจซ้ำซ้อนกับรายการเดิม: {dn}")
                break
        cur.execute("SELECT drug_allergies FROM hd_patient_mapping WHERE id = %s", (patient_id,))
        r = cur.fetchone()
        allergies = (r[0] or "") if r else ""
        for a in re.split(r"[,;/\n]+", allergies):
            na = _norm(a)
            if na and (na in nd or nd in na):
                warns.append(f"🚨 ผู้ป่วยแพ้ยา: {a.strip()} — ตรวจก่อนสั่ง!")
                break
    except Exception as e:
        logger.warning("med_warnings: %s", e)
    low = (drug_name or "").lower()
    for key, msg in RENAL_CAUTION:
        if key in low:
            warns.append(f"⚠️ {msg}")
            break
    return warns


def read_meds_photo(img_bytes):
    """AI อ่านรูปซองยา/ใบรายการยา → list[{drug, dose, frequency, route}] + err.
    ใช้โครงเดียวกับ Food Coach (ai_model + retry + รวมบล็อก text)."""
    import base64
    import time as _time
    import requests as _rq
    from .patient_engage import ai_model

    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        return None, "no_api_key"
    # ย่อรูปฝั่ง server กันพลาด (ฝั่งเว็บย่อมาแล้ว)
    try:
        import io
        from PIL import Image
        im = Image.open(io.BytesIO(img_bytes))
        im.thumbnail((1400, 1400))
        buf = io.BytesIO()
        im.convert("RGB").save(buf, "JPEG", quality=88)
        img_bytes = buf.getvalue()
    except Exception:
        pass
    prompt = (
        "คุณคือเภสัชกรผู้ช่วยอ่านรายการยาจากรูป ซึ่งอาจเป็น: ซองยา, ฉลากยา, "
        "ใบสั่งยาโรงพยาบาล (ตาราง: ชื่อยา/วิธีใช้/จำนวน), ใบ refill, หรือใบสรุปยา\n"
        "ให้ดึง 'รายการยาทุกตัว' ที่อ่านออก — ใบสั่งยาแบบตารางให้ไล่ทีละแถว "
        "แม้ลายมือ/ตัวพิมพ์จาง อ่านได้บางส่วนก็เอาส่วนที่ชัด\n"
        "ตอบเป็น JSON array เท่านั้น ไม่มีข้อความอื่น รูปแบบ:\n"
        '[{"drug":"ชื่อยา+ความแรง เช่น Amlodipine 10 mg","dose":"จำนวนต่อครั้ง เช่น 1 เม็ด",'
        '"frequency":"วิธี/เวลา ภาษาไทย เช่น วันละครั้ง เช้า ก่อนอาหาร","route":"PO/IV/SC"}]\n"'
        "กติกา: ชื่อยาต้องมาจากที่เห็นจริง ห้ามเดาชื่อยา — ช่องอื่นอ่านไม่ออกให้ใส่ \"\" · "
        "ถ้ารูปไม่มีรายการยาเลย (เช่น ใบแล็บ บิล บัตร) ตอบ []"
    )
    body = json.dumps({
        "model": ai_model(), "max_tokens": 2500,
        "messages": [{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                         "data": base64.b64encode(img_bytes).decode()}},
            {"type": "text", "text": prompt}]}],
    }).encode("utf-8")
    err = "empty"
    for attempt in (1, 2):
        try:
            resp = _rq.post("https://api.anthropic.com/v1/messages",
                            headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                                     "content-type": "application/json"},
                            data=body, timeout=45)
        except Exception as e:
            err = f"net:{type(e).__name__}"
            if attempt == 1:
                _time.sleep(1.5)
                continue
            return None, err
        if resp.status_code != 200:
            logger.warning("meds ocr HTTP %s: %s", resp.status_code, resp.text[:150])
            if resp.status_code == 400 and "credit balance" in (resp.text or ""):
                return None, "no_credit"
            err = f"api:{resp.status_code}"
            if attempt == 1 and resp.status_code in (429, 500, 502, 503, 529):
                _time.sleep(1.5)
                continue
            return None, err
        txt = "".join(b.get("text", "") for b in (resp.json().get("content") or [])
                      if b.get("type") == "text").strip()
        if txt:
            m = re.search(r"\[.*\]", txt, re.S)
            if not m:
                return [], None
            try:
                items = json.loads(m.group(0))
            except Exception:
                return None, "parse"
            out = []
            for it in items[:25]:
                drug = str(it.get("drug", "")).strip()[:100]
                if drug:
                    out.append({"drug": drug,
                                "dose": str(it.get("dose", "")).strip()[:50],
                                "frequency": str(it.get("frequency", "")).strip()[:50],
                                "route": (str(it.get("route", "PO")).strip() or "PO")[:20]})
            return out, None
        if attempt == 1:
            _time.sleep(1.5)
    return None, err


def _norm_txt(s):
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def same_name(a, b):
    """ชื่อเดียวกัน: ข้อความตรงกัน หรือ ชื่อเรียกอื่นของยาเดียวกัน + ขนาดในชื่อเท่ากัน (CaCO3 1500 = Calcium carbonate 1500 mg)"""
    if _norm_txt(a) == _norm_txt(b):
        return True
    try:
        from .drug_synonyms import same_drug, strengths
        return same_drug(a, b) and strengths(a) == strengths(b)
    except Exception:  # noqa: BLE001
        return False


def active_duplicates(cur, patient_id):
    """🔍 ยาที่ใช้อยู่ (is_active) ซ้ำกันเอง — รวมชื่อเรียกต่างกัน → [{"key", "items": [{id, drug, dose, frequency}]}]"""
    cur.execute("""SELECT id, drug_name, dose, frequency FROM hd_medication_orders
                   WHERE patient_id = %s AND is_active = TRUE AND COALESCE(verify_status, 'confirmed') NOT IN ('rejected', 'merged')
                   ORDER BY id""", (patient_id,))
    groups = {}
    for oid, dn, ds, fq in cur.fetchall():
        k = _drugkey(dn)
        if k:
            groups.setdefault(k, []).append({"id": oid, "drug": dn, "dose": ds or "", "frequency": fq or ""})
    return [{"key": k, "items": v} for k, v in groups.items() if len(v) > 1]


def reconcile(cur, patient_id):
    """ข้อ 2 (แพทย์สั่ง): เทียบ 'ร่างยาจากใบใหม่ (ai_draft)' กับ 'รายการปัจจุบัน'
    คืน {new, changed, same, missing} — จับคู่ด้วยชื่อยาแบบตัดขนาด (_drugkey)."""
    cur.execute("""SELECT id, drug_name, dose, frequency, route, source_doc
                   FROM hd_medication_orders
                   WHERE patient_id = %s AND verify_status = %s
                   ORDER BY id""", (patient_id, ST_AI))
    drafts = [{"id": r[0], "drug": r[1], "dose": r[2] or "", "frequency": r[3] or "",
               "route": r[4] or "", "source_doc": r[5]} for r in cur.fetchall()]
    cur.execute("""SELECT id, drug_name, dose, frequency, intra_hd
                   FROM hd_medication_orders
                   WHERE patient_id = %s AND is_active = TRUE AND verify_status != %s
                   ORDER BY drug_name""", (patient_id, ST_AI))
    current = [{"id": r[0], "drug": r[1], "dose": r[2] or "", "frequency": r[3] or "",
                "intra_hd": bool(r[4])} for r in cur.fetchall()]
    cur_by_key = {}
    for c in current:
        cur_by_key.setdefault(_drugkey(c["drug"]), c)
    out = {"new": [], "changed": [], "same": [], "missing": []}
    matched_ids = set()
    for d in drafts:
        c = cur_by_key.get(_drugkey(d["drug"]))
        if not c:
            out["new"].append(d)
            continue
        matched_ids.add(c["id"])
        if _norm_txt(d["dose"]) == _norm_txt(c["dose"]) and \
                _norm_txt(d["frequency"]) == _norm_txt(c["frequency"]) and \
                same_name(d["drug"], c["drug"]):
            out["same"].append({"draft": d, "current": c})
        else:
            out["changed"].append({"draft": d, "current": c})
    if drafts:   # "หายไปจากใบใหม่" มีความหมายเฉพาะเมื่อมีใบใหม่ให้เทียบ
        out["missing"] = [c for c in current if c["id"] not in matched_ids]
    return out


MED_SEEN_SQL = """
CREATE TABLE IF NOT EXISTS hd_med_doc_seen (
    doc_id TEXT PRIMARY KEY,
    hn TEXT,
    n_items INTEGER,
    created_at TIMESTAMPTZ DEFAULT NOW()
)
"""


def sync_med_photos(conn, storage, doc_index, push_fn=None, days=3, max_docs=60):
    """รูปยาที่ส่งเข้า LINE OA (classifier จัดหมวด rx/medication แล้ว) → AI อ่าน
    → สร้างรายการ 'ai_draft' ของ HN นั้น รอแพทย์ยืนยัน → แจ้งกลุ่มพยาบาล.
    ทำงานใน hd scheduler ทุก 15 นาที — idempotent ด้วยตาราง hd_med_doc_seen.
    AI ล้มทั้งระบบ (เครดิต/คีย์) = ไม่ mark seen เพื่อให้รอบหน้าลองใหม่."""
    from datetime import timedelta
    from .lab_sync import _doc_hn, _thai_today
    stats = {"scanned": 0, "drafted": 0, "no_hn": 0, "skipped": 0, "errors": 0, "notified": 0}
    if doc_index is None or storage is None:
        return stats
    try:
        doc_index._ensure_fresh()
        docs = [d for d in list(doc_index._docs) if d.get("category") in ("rx", "medication")]
    except Exception as e:
        logger.warning("med_photo_sync: doc index unavailable: %s", e)
        return stats
    cutoff = (_thai_today() - timedelta(days=days)).isoformat()
    docs.sort(key=lambda d: (d.get("submitted_at") or d.get("received_at") or d.get("upload_date") or ""),
              reverse=True)
    with conn.cursor() as cur:
        cur.execute(MED_SEEN_SQL)
        cur.execute("SELECT doc_id FROM hd_med_doc_seen")
        seen = {r[0] for r in cur.fetchall()}
        cur.execute("SELECT id, hn FROM hd_patient_mapping")
        pid_by_hn = {str(r[1]).strip().upper(): r[0] for r in cur.fetchall()}
        for d in docs[:max_docs]:
            doc_id = d.get("document_id") or ""
            if not doc_id or doc_id in seen:
                stats["skipped"] += 1
                continue
            ddate = (d.get("submitted_at") or d.get("received_at") or d.get("upload_date") or "")[:10]
            if ddate and ddate < cutoff:
                continue
            path = d.get("gcs_object_path") or ""
            if not path.lower().endswith((".jpg", ".jpeg", ".png")):
                cur.execute("INSERT INTO hd_med_doc_seen (doc_id, hn, n_items) VALUES (%s,%s,-2) "
                            "ON CONFLICT DO NOTHING", (doc_id, ""))
                continue
            stats["scanned"] += 1
            hn = _doc_hn(d)
            if not hn or hn not in pid_by_hn:
                stats["no_hn"] += 1
                cur.execute("INSERT INTO hd_med_doc_seen (doc_id, hn, n_items) VALUES (%s,%s,-1) "
                            "ON CONFLICT DO NOTHING", (doc_id, hn or ""))
                continue
            try:
                raw = storage.get(path)
            except Exception:
                raw = None
            if not raw:
                stats["errors"] += 1
                cur.execute("INSERT INTO hd_med_doc_seen (doc_id, hn, n_items) VALUES (%s,%s,-3) "
                            "ON CONFLICT DO NOTHING", (doc_id, hn))
                continue
            items, err = read_meds_photo(raw)
            if items is None:
                # ระบบ AI ล่มทั้งกระดาน — อย่า mark seen, เลิกทั้งรอบ รอรอบหน้า
                if err in ("no_api_key", "no_credit") or str(err).startswith(("net:", "api:")):
                    logger.warning("med_photo_sync: AI down (%s) — จะลองใหม่รอบหน้า", err)
                    break
                stats["errors"] += 1
                cur.execute("INSERT INTO hd_med_doc_seen (doc_id, hn, n_items) VALUES (%s,%s,-4) "
                            "ON CONFLICT DO NOTHING", (doc_id, hn))
                continue
            pid = pid_by_hn[hn]
            n_dup = 0
            for it in items:
                if find_pending_duplicate(cur, pid, it["drug"], it["dose"], it["frequency"]):
                    n_dup += 1
                    continue
                warns = med_warnings(cur, pid, it["drug"])
                cur.execute("""
                    INSERT INTO hd_medication_orders
                        (patient_id, drug_name, dose, route, frequency, drug_category,
                         is_active, verify_status, source, notes, updated_at, source_doc)
                    VALUES (%s,%s,%s,%s,%s,'other',FALSE,%s,'line_photo',%s,NOW(),%s)
                """, (pid, it["drug"], it["dose"], it["route"], it["frequency"],
                      ST_AI, ("; ".join(warns))[:300] or None, doc_id))
            if n_dup:
                stats["dup_skipped"] = stats.get("dup_skipped", 0) + n_dup
            cur.execute("INSERT INTO hd_med_doc_seen (doc_id, hn, n_items) VALUES (%s,%s,%s) "
                        "ON CONFLICT DO NOTHING", (doc_id, hn, len(items)))
            seen.add(doc_id)
            stats["drafted"] += len(items)
            if push_fn and items:
                try:
                    names = " · ".join(i["drug"] for i in items[:5])
                    more = f" และอีก {len(items) - 5} ตัว" if len(items) > 5 else ""
                    push_fn(f"📸💊 รูปยาใหม่จาก LINE — HN {hn}\n"
                            f"AI อ่านได้ {len(items)} รายการ: {names}{more}\n"
                            f"👉 แดชบอร์ด → แท็บ 💊 ยา → จัดการยา → กด ✔ ยืนยันทีละรายการ (แพทย์)")
                    stats["notified"] += 1
                except Exception as pe:
                    logger.warning("med_photo_sync push: %s", pe)
    try:
        conn.commit()
    except Exception:
        pass
    return stats


# ── 3 ธ.ค. 2569: ปุ่ม "📥 ดึงรูปยาจาก LINE" ในแผงยาของผู้ป่วย (แพทย์แจ้ง "ดึงรูปยาจาก LINE ไม่ได้") ──
# เดิมปุ่มเรียกรอบรวมทุก HN ย้อนหลัง 3 วัน (รอบเดียวกับ scheduler ทุก 15 นาที) → แทบทุกครั้งได้ "สแกน 0 รูป"
# แล้วข้อความหายใน 0.4 วิ ดูเหมือนปุ่มไม่ทำงาน. ทางใหม่ (เมื่อส่ง hn มา): ดูใบยาของ HN นี้ย้อนหลัง 120 วัน
# บอกสถานะทุกใบ อ่านใบล่าสุดที่ยังไม่เคยได้ร่าง (หรือใบที่แพทย์เลือก "อ่านซ้ำ") · ไม่ส่ง hn = ทำงานแบบเดิมทุกอย่าง
HN_SYNC_DAYS = 120
HN_SYNC_PDF_PAGES = 2
HN_SYNC_BUDGET_S = 60          # gunicorn timeout 120 วิ — หยุดอ่านหน้าถัดไปเมื่อใช้เวลาเกินนี้

SEEN_STATE = {-1: "no_hn", -2: "not_image", -3: "fetch_fail", -4: "ai_fail", -5: "bad_file"}
STATE_TH = {
    "new": "ยังไม่ได้อ่าน",
    "drafted": "อ่านแล้ว",
    "sheet_read": "อ่านแล้ว (Med Sheet Reader)",
    "no_hn": "ตอนส่งยังไม่รู้ HN",
    "not_image": "เป็น PDF — รอบอัตโนมัติข้าม",
    "fetch_fail": "ดึงไฟล์ไม่ได้",
    "ai_fail": "AI อ่านไม่สำเร็จ",
    "bad_file": "เปิดไฟล์เป็นภาพไม่ได้",
}


def _doc_when(d):
    return d.get("submitted_at") or d.get("received_at") or d.get("upload_date") or ""


def _thai_when(s):
    """เวลาส่งในดัชนีเอกสารเป็น UTC (มี +00:00 หรือ naive จากเครื่อง Render) → 'YYYY-MM-DD HH:MM' เวลาไทย"""
    from datetime import datetime, timedelta, timezone
    s = str(s or "")
    if "T" not in s:
        return s[:10]
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone(timedelta(hours=7))).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return s[:16].replace("T", " ")


def patient_rx_docs(doc_index, hn, days=HN_SYNC_DAYS):
    """ใบยา (หมวด rx/medication ที่ไม่ถูกซ่อน) ของ HN นี้ ย้อนหลัง `days` วัน — ใหม่สุดก่อน"""
    from datetime import timedelta
    from .lab_sync import _doc_hn, _thai_today
    hn = str(hn or "").strip().upper()
    if not hn or doc_index is None:
        return []
    try:
        doc_index._ensure_fresh()
    except Exception:
        pass
    try:
        docs = list(getattr(doc_index, "_docs", []) or [])
    except Exception:
        return []
    cutoff = (_thai_today() - timedelta(days=days)).isoformat()
    out = []
    for d in docs:
        if d.get("category") not in ("rx", "medication") or d.get("hidden"):
            continue
        if not d.get("document_id") or _doc_hn(d) != hn:
            continue
        dd = _doc_when(d)[:10]
        if dd and dd < cutoff:
            continue
        out.append(d)
    out.sort(key=_doc_when, reverse=True)
    return out


def _doc_states(cur, doc_ids):
    """{doc_id: (state, n_items)} จาก hd_med_doc_seen + hd_med_sheet_reads"""
    st = {}
    if not doc_ids:
        return st
    cur.execute(MED_SEEN_SQL)
    cur.execute("SELECT doc_id, n_items FROM hd_med_doc_seen WHERE doc_id = ANY(%s)", (list(doc_ids),))
    for did, n in cur.fetchall():
        n = int(n if n is not None else 0)
        st[did] = ("drafted", n) if n >= 0 else (SEEN_STATE.get(n, "ai_fail"), 0)
    try:
        cur.execute("SAVEPOINT rx_hn_reads")
        cur.execute("SELECT source_doc, COALESCE(n_items, 0) FROM hd_med_sheet_reads WHERE source_doc = ANY(%s)",
                    (["line:" + i[:8] for i in doc_ids],))
        by8 = {}
        for src, n in cur.fetchall():
            by8[(src or "")[5:]] = by8.get((src or "")[5:], 0) + int(n or 0)
        cur.execute("RELEASE SAVEPOINT rx_hn_reads")
    except Exception:
        cur.execute("ROLLBACK TO SAVEPOINT rx_hn_reads")
        by8 = {}
    for did in doc_ids:
        if did[:8] in by8 and st.get(did, ("", 0))[0] != "drafted":
            st[did] = ("sheet_read", by8[did[:8]])
    return st


def _photo_pages(path, raw):
    """ภาพที่จะให้ AI อ่าน: รูป = [raw] · PDF = หน้าแรก ≤2 หน้า (แปลงเป็น JPEG) · อื่น ๆ = []"""
    low = (path or "").lower()
    if low.endswith((".jpg", ".jpeg", ".png", ".webp", ".heic")) and raw[:5] != b"%PDF-":
        return [raw]
    if low.endswith(".pdf") or raw[:5] == b"%PDF-":
        try:
            from .lab_sheet_reader import pdf_pages_to_jpeg
            return pdf_pages_to_jpeg(raw, max_pages=HN_SYNC_PDF_PAGES) or []
        except Exception as e:  # noqa: BLE001
            logger.info("rx hn pdf pages: %s", type(e).__name__)
            return []
    return [raw]


def sync_med_photos_for_hn(conn, storage, doc_index, hn, doc_id=None, read_fn=None, clock=None):
    """อ่านใบยาจาก LINE ของผู้ป่วย 1 คน (ปุ่มในแผงยา) → dict สำหรับหน้าเว็บ
    - doc_id ว่าง: อ่านใบล่าสุดที่ยังไม่เคยได้ร่าง (ใบที่เคยพลาด -1/-3/-4 หรือ PDF ลองใหม่ได้)
    - doc_id = รหัสใบ (ขึ้นต้น ≥8 ตัว): อ่านใบนั้นซ้ำ (แพทย์เลือก) · ร่างที่ซ้ำร่างค้าง/ซ้ำยาปัจจุบัน → ข้าม
    ไม่แจ้งกลุ่มพยาบาล (คนกดเห็นผลบนจอแล้ว) · ไม่ลบอะไร"""
    import time as _time
    read_fn = read_fn or read_meds_photo
    clock = clock or _time.monotonic
    hn = str(hn or "").strip().upper()
    out = {"hn": hn, "found": 0, "read": 0, "drafted": 0, "dup_skipped": 0, "same_active": 0, "docs": [], "target": None}
    if storage is None or doc_index is None:
        out["error"] = "ระบบเอกสาร LINE ยังไม่พร้อม (ลองใหม่อีกครั้ง)"
        return out
    docs = patient_rx_docs(doc_index, hn)
    out["found"] = len(docs)
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM hd_patient_mapping WHERE UPPER(TRIM(hn)) = %s ORDER BY id LIMIT 1", (hn,))
        r = cur.fetchone()
        if not r:
            out["error"] = f"ไม่พบ HN {hn} ในระบบ HD"
            return out
        pid = r[0]
        states = _doc_states(cur, [d["document_id"] for d in docs])
        target = None
        want = (doc_id or "").strip()
        if want:
            target = next((d for d in docs if d["document_id"].startswith(want) and len(want) >= 8), None)
            if target is None:
                out["error"] = "ไม่พบใบยานี้ในแฟ้มของผู้ป่วย"
        else:
            # bad_file (เปิดเป็นภาพไม่ได้) ไม่วนลองเองทุกครั้งที่กด — อ่านซ้ำได้ด้วยปุ่ม 🔄 ของใบนั้น
            target = next((d for d in docs if states.get(d["document_id"], ("new", 0))[0] not in ("drafted", "sheet_read", "bad_file")), None)
        if target is not None:
            did = target["document_id"]
            path = target.get("gcs_object_path") or ""
            out["target"] = did[:8]
            try:
                raw = storage.get(path) if path else None
            except Exception:
                raw = None
            pages = _photo_pages(path, raw) if raw else []
            if not raw:
                out["note"] = "ดึงไฟล์จากที่เก็บไม่ได้"
                n_mark = -3
            elif not pages:
                out["note"] = "เปิดไฟล์นี้เป็นภาพไม่ได้"
                n_mark = -5
            else:
                conn.commit()          # อย่าถือ transaction ค้างระหว่างรอ AI
                t0 = clock()
                items, err, n_pages = [], None, 0
                for img in pages:
                    if n_pages and clock() - t0 > HN_SYNC_BUDGET_S:
                        break
                    its, e = read_fn(img)
                    n_pages += 1
                    if its is None:
                        err = e
                        break
                    items.extend(its)
                out["pages"] = n_pages
                if err and not items:
                    out["error"] = ("AI ไม่พร้อม (คีย์/เครดิต) — ลองใหม่ภายหลัง" if err in ("no_api_key", "no_credit")
                                    else f"AI อ่านไม่สำเร็จ ({err}) — ลองกดใหม่อีกครั้ง")
                    n_mark = None if (err in ("no_api_key", "no_credit") or str(err).startswith(("net:", "api:"))) else -4
                else:
                    out["read"] = 1
                    for it in items:
                        if find_pending_duplicate(cur, pid, it["drug"], it["dose"], it["frequency"]):
                            out["dup_skipped"] += 1
                            continue
                        if find_active_same(cur, pid, it["drug"], it["dose"], it["frequency"]):
                            out["same_active"] += 1
                            continue
                        warns = med_warnings(cur, pid, it["drug"])
                        cur.execute("""
                            INSERT INTO hd_medication_orders
                                (patient_id, drug_name, dose, route, frequency, drug_category,
                                 is_active, verify_status, source, notes, updated_at, source_doc)
                            VALUES (%s,%s,%s,%s,%s,'other',FALSE,%s,'line_photo',%s,NOW(),%s)
                        """, (pid, it["drug"], it["dose"], it["route"], it["frequency"],
                              ST_AI, ("; ".join(warns))[:300] or None, did))
                        out["drafted"] += 1
                    out["items_read"] = len(items)
                    n_mark = len(items)
            if n_mark is not None:
                cur.execute(MED_SEEN_SQL)
                # อ่านสำเร็จ → บันทึกผลจริงทับรหัสพลาดเดิม (-1/-3/-4) · อ่านซ้ำใบที่เคยได้ร่าง → ไม่ทับจำนวนเดิมด้วยค่าติดลบ
                cur.execute("""INSERT INTO hd_med_doc_seen (doc_id, hn, n_items) VALUES (%s,%s,%s)
                               ON CONFLICT (doc_id) DO UPDATE SET hn = EXCLUDED.hn,
                                   n_items = CASE WHEN EXCLUDED.n_items >= 0 THEN EXCLUDED.n_items
                                                  WHEN hd_med_doc_seen.n_items >= 0 THEN hd_med_doc_seen.n_items
                                                  ELSE EXCLUDED.n_items END""", (did, hn, n_mark))
            conn.commit()
            states = _doc_states(cur, [d["document_id"] for d in docs])
    for d in docs[:8]:
        did = d["document_id"]
        stt, n = states.get(did, ("new", 0))
        path = (d.get("gcs_object_path") or "").lower()
        out["docs"].append({"doc8": did[:8], "date": _thai_when(_doc_when(d)),
                            "kind": "pdf" if path.endswith(".pdf") else "img",
                            "state": stt, "state_th": STATE_TH.get(stt, stt), "n_items": n})
    try:
        conn.commit()
    except Exception:
        pass
    return out


def meds_list_command(cur, body):
    """คำสั่งกลุ่มพยาบาล: 'ยา <HN>' — รายการยาปัจจุบันแบบย่อ. คืนข้อความตอบเสมอ."""
    m = re.search(r"(\d{3,9})", body or "")
    if not m:
        return "ใช้: ยา <HN> เช่น ยา 68443"
    hn = m.group(1)
    cur.execute("""SELECT p.patient_name, p.drug_allergies, p.id
                   FROM hd_patient_mapping p WHERE p.hn = %s""", (hn,))
    pr = cur.fetchone()
    if not pr:
        return f"ไม่พบ HN {hn} ในทะเบียนผู้ป่วย"
    cur.execute("""SELECT drug_name, dose, frequency, intra_hd, COALESCE(verify_status,'confirmed')
                   FROM hd_medication_orders WHERE patient_id = %s AND is_active = TRUE
                   ORDER BY intra_hd DESC, drug_name""", (pr[2],))
    rows = cur.fetchall()
    lines = [f"💊 ยาปัจจุบัน — {pr[0] or hn} (HN {hn})"]
    if pr[1]:
        lines.append(f"🚨 แพ้ยา: {pr[1]}")
    if not rows:
        lines.append("— ยังไม่มีทะเบียนยา (เพิ่มที่แดชบอร์ด แท็บ 💊 ยา)")
    for r in rows[:25]:
        tag = " 💉ระหว่างฟอก" if r[3] else ""
        pend = " ⏳รอยืนยัน" if r[4] in (ST_PENDING, ST_AI) else ""
        lines.append(f"• {r[0]} {r[1] or ''} {r[2] or ''}{tag}{pend}".rstrip())
    if len(rows) > 25:
        lines.append(f"… และอีก {len(rows) - 25} รายการ")
    return "\n".join(lines)


def build_med_list_pdf(patient, orders, allergies):
    """ข้อ 4: ใบรายการยาปัจจุบัน (A4) ให้ผู้ป่วยพกไป รพ.อื่น. คืน bytes."""
    import io
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas as _canvas
    from .hd_worksheet import _register_fonts, _thai_date
    from datetime import datetime, timezone, timedelta

    _register_fonts()
    buf = io.BytesIO()
    c = _canvas.Canvas(buf, pagesize=A4)
    W, H = A4
    y = H - 50
    c.setFont("Loma-Bold", 16)
    c.drawCentredString(W / 2, y, "รายการยาปัจจุบัน — คลินิกระนอง รักษ์ไต")
    y -= 22
    now_th = datetime.now(timezone(timedelta(hours=7)))
    c.setFont("Loma", 9)
    c.drawCentredString(W / 2, y, f"พิมพ์เมื่อ {_thai_date(now_th.date())} {now_th.strftime('%H:%M')} น. · เอกสารนี้ไม่ใช่ใบสั่งยา")
    y -= 26
    c.setFont("Loma-Bold", 12)
    c.drawString(50, y, f"ผู้ป่วย: {patient.get('name', '-')}   HN: {patient.get('hn', '-')}")
    y -= 16
    if allergies:
        c.setFont("Loma-Bold", 11)
        c.setFillColorRGB(0.8, 0, 0)
        c.drawString(50, y, f"🚨 แพ้ยา: {allergies}")
        c.setFillColorRGB(0, 0, 0)
        y -= 16
    y -= 8
    c.setFont("Loma-Bold", 9)
    xs = (50, 230, 320, 470)
    for x, h in zip(xs, ("ชื่อยา", "ขนาด/ครั้ง", "วิธีรับประทาน/เวลา", "หมายเหตุ")):
        c.drawString(x, y, h)
    y -= 4
    c.line(50, y, W - 50, y)
    y -= 14
    c.setFont("Loma", 9)
    for o in orders:
        if y < 70:
            c.showPage()
            _register_fonts()
            c.setFont("Loma", 9)
            y = H - 60
        tag = " (ระหว่างฟอก)" if o.get("intra_hd") else ""
        c.setFont("Loma-Bold", 9)
        c.drawString(xs[0], y, (o.get("drug", "") + tag)[:42])
        c.setFont("Loma", 9)
        c.drawString(xs[1], y, (o.get("dose") or "")[:18])
        c.drawString(xs[2], y, (o.get("frequency") or "")[:30])
        c.drawString(xs[3], y, (o.get("notes") or "")[:22])
        y -= 14
    if not orders:
        c.drawString(50, y, "— ไม่มีรายการยาที่ยืนยันแล้ว —")
    c.setFont("Loma", 7)
    c.drawCentredString(W / 2, 40, "มีข้อสงสัยเรื่องยา กรุณาปรึกษาแพทย์/พยาบาลคลินิกระนอง รักษ์ไต")
    c.save()
    return buf.getvalue()
