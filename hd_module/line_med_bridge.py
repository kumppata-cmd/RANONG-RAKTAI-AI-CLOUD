"""💊📄 Med Sheet Reader ขั้นที่ 3 — LINE OA → ร่างยา (28 พ.ย. 2569 แพทย์อนุมัติ "อนุมัติขั้น3เลยครับ").

Flow (ต่อท้าย pipeline เอกสารเดิม ไม่แทนที่อะไร):
  LINE รับรูป/PDF → จัดประเภทเดิม = "rx" (ใบยา) และเก็บแฟ้มแล้ว → server.py เรียก
  app.config["HD_MED_SHEET_LINE_FN"](filepath, doc_id, patient_hn_folder, line_user_id)
  → ที่นี่: ตรวจสวิตช์ ⚙️ med_sheet_ai → อ่าน 2 รอบ (med_sheet_reader) → จับคู่ผู้ป่วย
  (HN แฟ้ม > HN รพ./ชื่อบนใบ) → สร้างร่าง ai_draft (source 'hd_sheet' เหมือนหน้าเว็บ)
  → ตอบ LINE ผู้ส่งว่าอ่านได้กี่รายการ/ธงอะไร + ลิงก์กล่องรอหมอ

กติกาความปลอดภัย
- ปิดสวิตช์ / ไม่มี key / อ่านไม่ได้ / ไม่รู้ว่าใบของใคร → ไม่สร้างอะไร, ไม่ raise, ทางเดิมเดินต่อปกติ
- ร่างทุกตัวเป็น ai_draft (is_active = FALSE) — ไม่มีผลต่อรายการยาจริงจนกว่าแพทย์/พยาบาลยืนยันในกล่องรอหมอ
- ใบยาที่ HN บนใบไม่ตรงกับแฟ้ม → ไม่สร้างร่าง แจ้งให้คนตรวจ
- กันอ่านซ้ำ: doc เดียวกันอ่านครั้งเดียว (hd_med_sheet_reads.source_doc)
"""
import logging
import os
import re

logger = logging.getLogger(__name__)

SETTING_KEY = "med_sheet_ai"
MAX_BYTES = 12 * 1024 * 1024
MAX_PAGES = 3


def is_enabled(get_setting=None):
    try:
        if get_setting is None:
            from .blueprint import get_setting_value as get_setting
        return str(get_setting(SETTING_KEY, "off") or "off").strip().lower() in ("on", "1", "true", "yes")
    except Exception:
        return False


def hn_from_folder(folder):
    """'67398_ชื่อ' → '67398' · 'HN12345' → '12345' · '' → ''"""
    f = (folder or "").split("/")[-1].split("_")[0].strip()
    f = re.sub(r"^(?:HN|hn)\s*", "", f)
    return f if re.fullmatch(r"\d{3,12}", f) else ""


def clinic_hn_for(cur, hn):
    """เลขแฟ้ม → HN คลินิกใน hd_patient_mapping · ถ้าเป็น HN คลินิกอยู่แล้วคืนตามเดิม ·
    ถ้าตรง hospital_hn ของผู้ป่วย active คนเดียว คืน HN คลินิกของคนนั้น · นอกนั้นคืนค่าเดิม (ไม่เดา)"""
    if not hn:
        return hn
    try:
        cur.execute("SELECT 1 FROM hd_patient_mapping WHERE hn = %s AND is_active = TRUE", (hn,))
        if cur.fetchone():
            return hn
        key = hn.lstrip("0")
        if not key:
            return hn
        cur.execute("""SELECT hn FROM hd_patient_mapping WHERE is_active = TRUE
                       AND ltrim(regexp_replace(COALESCE(hospital_hn,''), '\\D', '', 'g'), '0') = %s LIMIT 2""", (key,))
        rows = cur.fetchall() or []
        if len(rows) == 1 and rows[0][0]:
            return rows[0][0]
    except Exception as e:
        logger.warning("clinic_hn_for(%s): %s", hn, e)
    return hn


def _pages(filepath, data=None):
    from .lab_sheet_reader import pdf_pages_to_jpeg
    if data is None:
        with open(filepath, "rb") as fh:
            data = fh.read()
    if not data or len(data) > MAX_BYTES:
        return []
    ext = os.path.splitext(filepath or "")[1].lower()
    if ext == ".pdf" or data[:5] == b"%PDF-":
        return pdf_pages_to_jpeg(data, max_pages=MAX_PAGES) or []
    return [data]


def _summary_text(hn, name, pages, n_drafts, n_flag, n_off, base_url, read_ids, n_dup=0):
    lines = [f"💊📄 อ่านใบยาแล้ว — {name or ''} (HN {hn})".strip()]
    total = sum(len(p.get("items") or []) for p in pages)
    lines.append(f"อ่านได้ {total} รายการ · สร้างร่าง {n_drafts} รายการ" + (f" · ⚠️ มีธง {n_flag}" if n_flag else "") + (f" · หยุด/hold {n_off} (ไม่สร้างร่าง)" if n_off else "")
                 + (f" · ซ้ำกับร่างที่ค้างอยู่ {n_dup} (ไม่สร้างซ้ำ)" if n_dup else ""))
    shown = 0
    for p in pages:
        for it in p.get("items") or []:
            if shown >= 10:
                break
            if (it.get("status") or "active") != "active":
                continue
            flag = " ⚠️" if (it.get("flags") or it.get("notes")) else ""
            lines.append(f"• {it.get('drug') or it.get('drug_raw') or '?'} {it.get('dose') or ''} {it.get('frequency') or ''}{flag}".rstrip())
            shown += 1
    if total > shown:
        lines.append(f"…และอีก {total - shown} รายการ")
    lines.append("")
    lines.append("ร่างยังไม่มีผลจนกว่าจะยืนยัน → กล่องรอหมอ: " + (f"{base_url}/hd/pending-inbox" if base_url else "/hd/pending-inbox"))
    lines.append("ดูผลอ่านเต็ม: " + (f"{base_url}/hd/med-sheet-test" if base_url else "/hd/med-sheet-test"))
    return "\n".join(lines)[:4800]


def handle(filepath, doc_id, patient_hn_folder, line_user_id, push_fn=None, base_url="", who="line", data=None, skip_active_same=False):
    """ทางเข้าจาก server.py · คืน dict สรุป (ไม่ raise). `data` = bytes ของไฟล์ (ใช้เมื่อรันใน thread แยกหลังไฟล์ถูกลบ)
    skip_active_same (30 พ.ย. 2569, med_rescue): รายการที่ตรงกับยาปัจจุบันที่ยืนยันแล้ว → ไม่ร่างซ้ำ (นับใน same_active)"""
    out = {"doc_id": (doc_id or "")[:8], "status": "skipped"}
    try:
        if not is_enabled():
            out["status"] = "off"
            return out
        api_key = (os.environ.get("ANTHROPIC_API_KEY", "") or "").strip()
        if not api_key:
            out["status"] = "no_api_key"
            return out
        import psycopg2
        from . import med_sheet_reader as msr
        from .lab_sheet_reader import match_patient
        from .medications import med_warnings, ST_AI, find_pending_duplicate, find_active_same
        from .patient_engage import ai_model
        db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
        if not db_url:
            out["status"] = "no_db"
            return out
        src_tag = f"line:{(doc_id or '')[:8]}"
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            with conn.cursor() as cur:
                # กันอ่านซ้ำ (เช่น retry ของ pipeline)
                cur.execute("""CREATE TABLE IF NOT EXISTS hd_med_sheet_reads (read_id VARCHAR(20) PRIMARY KEY, hn VARCHAR(20), sheet_hn VARCHAR(30),
                               form VARCHAR(12), n_items INTEGER, result JSONB, created_by VARCHAR(80), created_at TIMESTAMPTZ DEFAULT NOW())""")
                # 1 ธ.ค. 2569: ALTER ... ADD COLUMN IF NOT EXISTS ต้องขอ ACCESS EXCLUSIVE lock แม้คอลัมน์มีอยู่แล้ว →
                # ถ้ามี transaction อื่นค้าง SELECT ตารางนี้อยู่ (เช่น med_rescue) จะรอจน statement_timeout = QueryCanceled
                # จึงเช็กจาก information_schema ก่อน แล้ว ALTER เฉพาะตอนยังไม่มีคอลัมน์จริง ๆ
                cur.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'hd_med_sheet_reads' AND column_name = 'source_doc'")
                if not cur.fetchone():
                    cur.execute("ALTER TABLE hd_med_sheet_reads ADD COLUMN IF NOT EXISTS source_doc VARCHAR(40)")
                cur.execute("SELECT read_id FROM hd_med_sheet_reads WHERE source_doc = %s LIMIT 1", (src_tag,))
                if cur.fetchone():
                    out["status"] = "already_read"
                    return out
                # 30 พ.ย. 2569: ใบที่ HD อ่าน+ร่างแล้วค่อย "เก็บเข้าแฟ้ม" (hd_med_doc_seen ≥ 0) → ไม่อ่านซ้ำ/ไม่ร่างซ้ำ
                try:
                    cur.execute("SAVEPOINT lmb_seen")
                    cur.execute("SELECT 1 FROM hd_med_doc_seen WHERE doc_id = %s AND COALESCE(n_items, 0) >= 0", (doc_id or src_tag,))
                    seen_ok = bool(cur.fetchone())
                    cur.execute("RELEASE SAVEPOINT lmb_seen")
                except Exception:
                    cur.execute("ROLLBACK TO SAVEPOINT lmb_seen")
                    seen_ok = False
                if seen_ok:
                    out["status"] = "already_read"
                    return out
            conn.commit()
            pages_img = _pages(filepath, data)
            if not pages_img:
                out["status"] = "no_pages"
                return out
            pages = []
            n_busy = 0
            for i, img in enumerate(pages_img, start=1):
                try:
                    res = msr.read_sheet(img, api_key, ai_model(), double=True)
                except RuntimeError:   # คิว AI เต็ม (VISION_SLOTS) — ไม่ใช่ภาพอ่านไม่ได้
                    res = None
                    n_busy += 1
                if res:
                    res["page"] = i
                    pages.append(res)
            if not pages:
                # 30 พ.ย. 2569: แยก "คิวเต็ม" ออกจาก "อ่านไม่ได้" ให้ med_rescue ไม่นับเป็นความพยายามที่ล้ม
                out["status"] = "busy" if n_busy and n_busy == len(pages_img) else "unreadable"
                if push_fn and line_user_id:
                    push_fn(line_user_id, f"💊📄 ใบยา {src_tag[5:]} — AI อ่านไม่สำเร็จ (ภาพไม่ชัด/คิวเต็ม) ลองส่งใหม่ หรืออ่านที่ {base_url}/hd/med-sheet-test")
                return out
            folder_hn = hn_from_folder(patient_hn_folder)
            with conn.cursor() as cur:
                # 3 ธ.ค. 2569: แฟ้มฝั่ง LINE อาจตั้งตาม HN รพ. (เช่น 00397268) แต่ HD ใช้ HN คลินิก (เช่น 68405)
                # → ถ้าเลขแฟ้มไม่ใช่ HN คลินิก ให้แปลงผ่าน hospital_hn (เฉพาะเมื่อตรงผู้ป่วย active คนเดียว)
                folder_hn = clinic_hn_for(cur, folder_hn)
                pt = match_patient(cur, pages[0].get("header") or {})
                # ใช้ HN จากใบเฉพาะเมื่อจับคู่ได้ทั้ง HN และชื่อ (matched) — name_mismatch/not_found ไม่เอามาตัดสิน
                sheet_hn = (pt or {}).get("hn") if (pt or {}).get("status") == "matched" else ""
                hn = folder_hn or sheet_hn
                if folder_hn and sheet_hn and folder_hn != sheet_hn:
                    out["status"] = "hn_conflict"
                    msg = (f"⚠️ ใบยา {src_tag[5:]}: แฟ้มที่ระบบจัดคือ HN {folder_hn} แต่ชื่อ/HN บนใบตรงกับ HN {sheet_hn} ({(pt or {}).get('patient_name') or ''}) "
                           f"— ยังไม่สร้างร่าง กรุณาตรวจแฟ้มแล้วอ่านซ้ำที่ {base_url}/hd/med-sheet-test")
                    if push_fn and line_user_id:
                        push_fn(line_user_id, msg)
                    return out
                if not hn:
                    out["status"] = "no_hn"
                    if push_fn and line_user_id:
                        push_fn(line_user_id, f"💊📄 ใบยา {src_tag[5:]} อ่านได้ {sum(len(p.get('items') or []) for p in pages)} รายการ แต่ยังไม่รู้ว่าเป็นของใคร — "
                                              f"ย้ายเข้า HN ในกล่องรอหมอ แล้วกด 'สร้างร่าง' ที่ {base_url}/hd/med-sheet-test (ผลอ่านเก็บไว้ 7 วัน)")
                    # เก็บผลอ่านไว้ให้กดสร้างร่างจากหน้าเว็บได้
                    for res in pages:
                        _remember(cur, res, who, src_tag)
                    conn.commit()
                    return out
                cur.execute("SELECT id, patient_name FROM hd_patient_mapping WHERE hn = %s AND is_active = TRUE", (hn,))
                pr = cur.fetchone()
                if not pr:
                    out["status"] = "hn_not_in_hd"
                    for res in pages:
                        _remember(cur, res, who, src_tag)
                    conn.commit()
                    if push_fn and line_user_id:
                        push_fn(line_user_id, f"💊📄 ใบยา {src_tag[5:]} — HN {hn} ยังไม่อยู่ในระบบ HD จึงยังไม่สร้างร่าง (ผลอ่านเก็บไว้ 7 วัน)\nถ้าเป็น HN รพ. ให้กรอก HN รพ. ในทะเบียนผู้ป่วย HD แล้วอ่านซ้ำ\nเปิดดู: {base_url}/hd/med-sheet-test")
                    return out
                pid, pname = pr
                n_drafts = n_flag = n_off = 0
                read_ids = []
                for res in pages:
                    res["patient"] = pt
                    drafts = msr.to_drafts(res)
                    res["drafts"] = drafts
                    _remember(cur, res, who, src_tag)
                    read_ids.append(res["read_id"])
                    n_off += sum(1 for it in (res.get("items") or []) if (it.get("status") or "active") != "active")
                    ids = []
                    ins_drafts = []
                    n_dup = 0
                    for d in drafts:
                        # กันร่างซ้ำ (ใบเดิมส่งซ้ำ/หน้าซ้ำ/อ่านจากหน้าเว็บไปแล้ว): ยา+ขนาด+ความถี่เดียวกันค้างอยู่ → ข้าม
                        if find_pending_duplicate(cur, pid, d["drug"], d.get("dose"), d.get("frequency")):
                            n_dup += 1
                            continue
                        if skip_active_same and find_active_same(cur, pid, d["drug"], d.get("dose"), d.get("frequency")):
                            out["same_active"] = out.get("same_active", 0) + 1
                            continue
                        ins_drafts.append(d)
                        warns = []
                        try:
                            warns = med_warnings(cur, pid, d["drug"])
                        except Exception:
                            pass
                        notes = "; ".join(x for x in ([d.get("notes") or ""] + list(warns or [])) if x)[:300] or None
                        if notes:
                            n_flag += 1
                        cur.execute("""INSERT INTO hd_medication_orders
                                           (patient_id, drug_name, dose, route, frequency, drug_category, is_active, verify_status,
                                            source, notes, updated_at, source_doc, ordered_by)
                                       VALUES (%s,%s,%s,%s,%s,'other',FALSE,%s,'hd_sheet',%s,NOW(),%s,NULL) RETURNING id""",
                                    (pid, d["drug"][:100], (d.get("dose") or "")[:50], d.get("route") or "PO", (d.get("frequency") or "")[:50],
                                     ST_AI, notes, f"sheet:{res['read_id']}"))
                        ids.append(cur.fetchone()[0])
                    msr.record_samples(cur, res["read_id"], res.get("form"), hn, ins_drafts, ids)
                    n_drafts += len(ids)
                    out["dup_skipped"] = out.get("dup_skipped", 0) + n_dup
                # กันรอบ "รูปยาจาก LINE" (ทุก 15 นาที) มาร่างซ้ำ doc เดียวกัน
                try:
                    from .medications import MED_SEEN_SQL as _SEEN_SQL
                    cur.execute(_SEEN_SQL)
                    cur.execute("INSERT INTO hd_med_doc_seen (doc_id, hn, n_items) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                                (doc_id or src_tag, hn, n_drafts))
                except Exception as _se:
                    logger.info("med seen mark: %s", type(_se).__name__)
            conn.commit()
            out.update({"status": "drafted", "hn": hn, "drafts": n_drafts, "flagged": n_flag, "pages": len(pages), "read_ids": read_ids})
            if push_fn and line_user_id:
                push_fn(line_user_id, _summary_text(hn, pname, pages, n_drafts, n_flag, n_off, base_url, read_ids, out.get("dup_skipped", 0)))
            try:
                from .blueprint import log_action
                log_action(user_id=None, action="med_sheet.line_drafts", resource_type="patient", resource_id=hn,
                           new_values={"doc": src_tag, "drafts": n_drafts, "flagged": n_flag, "pages": len(pages)}, ip_address="")
            except Exception:
                pass
            return out
        finally:
            try:
                conn.close()
            except Exception:
                pass
    except Exception as e:  # noqa: BLE001
        logger.warning("line_med_bridge: %s: %s", type(e).__name__, str(e)[:160])
        out["status"] = f"error:{type(e).__name__}"
        return out


def _remember(cur, res, who, src_tag):
    """เก็บผลอ่านลง hd_med_sheet_reads (เหมือน _med_remember ของหน้าเว็บ) + source_doc กันซ้ำ"""
    import json
    try:
        from . import med_sheet_reader as msr
        res.setdefault("summary", msr.summary_lines(res, res.get("patient")))
    except Exception:
        pass
    hdr = res.get("header") or {}
    cur.execute("""INSERT INTO hd_med_sheet_reads (read_id, hn, sheet_hn, form, n_items, result, created_by, source_doc)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (read_id) DO NOTHING""",
                (res["read_id"], ((res.get("patient") or {}).get("hn") or "")[:20], (hdr.get("hn_norm") or hdr.get("hn") or "")[:30], (res.get("form") or "")[:12],
                 len(res.get("items") or []), json.dumps(res, ensure_ascii=False, default=str), (who or "line")[:80], src_tag))


def page_text(res, hn=""):
    """ข้อความแทน OCR ให้ระบบเอกสารเดิมใช้ตอน HD 'เก็บใบยาเข้าแฟ้ม' (30 พ.ย. 2569) — จัดประเภท = ใบยา (rx), หา HN, index ค้นหา"""
    h = (res or {}).get("header") or {}
    lines = ["ใบสั่งยา / รายการยา (อ่านด้วย Med Sheet Reader จากหน้า HD)"]
    if hn:
        lines.append(f"HN {hn}")
    if h.get("hn_norm") or h.get("hn"):
        lines.append(f"HN รพ. {h.get('hn_norm') or h.get('hn')}")
    if h.get("name"):
        lines.append(f"ชื่อ {h['name']}")
    if h.get("date"):
        lines.append(f"วันที่ {h['date']}")
    for it in (res or {}).get("items") or []:
        d = f"{it['per_dose']:g} {it.get('unit') or ''}" if it.get("per_dose") is not None else (it.get("dose") or "")
        lines.append(f"• {it.get('drug') or it.get('drug_raw') or ''} {d} {it.get('frequency') or ''}".strip())
    lines.append("รายการยา ขนาดยา วิธีใช้")
    return "\n".join(lines)
