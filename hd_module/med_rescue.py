"""💊🩹 Med Sheet Rescue — อ่านซ้ำใบยาจาก LINE ที่ยังไม่มีร่าง (30 พ.ย. 2569 แพทย์อนุมัติ "ทำทั้ง (ก)(ข)(ค)")

ช่องว่างเดิม: รอบ "รูปยาจาก LINE" (ทุก 15 นาที) ดูย้อนหลังแค่ 3 วัน อ่านเฉพาะ jpg/png และข้ามใบที่เก่ากว่า
โดยไม่บันทึกเหตุผล → ใบยาที่ส่งมาก่อนเปิดขั้น 3 (28 พ.ย.) ค้าง "ยังไม่ได้อ่าน" ตลอด ต่างจากฝั่งแล็บที่มี rescue_unread

กติกา (ขนานกับ lab_sync.rescue_unread):
- เดินเมื่อ ⚙️ med_sheet_ai = on เท่านั้น (ปิด = บันทึก 'off' ไว้ให้หน้าตามรอยบอก แล้วไม่อ่าน)
- ผู้สมัคร: เอกสาร rx/medication ที่รู้ HN และ HN อยู่ใน HD ย้อนหลัง 120 วัน ที่ยังไม่มีผลอ่าน (hd_med_sheet_reads) และไม่เคยร่าง (hd_med_doc_seen ≥ 0)
- **อ่านเฉพาะใบล่าสุดของผู้ป่วยแต่ละคน** — ใบเก่ากว่าทำเครื่องหมาย 'superseded' (ร่างยาเก่าจะท่วมกล่องรอหมอ)
- อ่านด้วย line_med_bridge.handle (Med Sheet Reader 2 รอบ · PDF ได้) · ไม่ส่ง LINE หาผู้ส่งเดิม · สรุปกลุ่มพยาบาล 1 ข้อความ/รอบ
- ร่างที่ตรงกับยาปัจจุบันที่ยืนยันแล้ว → ไม่สร้างซ้ำ (skip_active_same)
- รอบละ ≤2 ใบ (scheduler) · AI ล้ม 5 ครั้ง → 'no_values' หยุดลอง · บันทึกใน hd_med_rescue
"""
import logging
import os
from datetime import timedelta

logger = logging.getLogger(__name__)

LOOKBACK_DAYS = 120
MAX_TRIES = 5
TERMINAL = ("read_ok", "no_values", "superseded", "hn_conflict", "no_hn", "unsupported")

RESCUE_SQL = """
CREATE TABLE IF NOT EXISTS hd_med_rescue (
    doc_id TEXT PRIMARY KEY,
    hn TEXT,
    status TEXT,
    tries INTEGER DEFAULT 0,
    note TEXT,
    tried_at TIMESTAMPTZ DEFAULT NOW()
)
"""

STATUS_TH = {
    "read_ok": "อ่านซ้ำสำเร็จ",
    "no_values": "AI อ่านซ้ำแล้วไม่พบรายการยา (ภาพไม่ชัด/ไม่ใช่ใบยา)",
    "ai_fail": "อ่านซ้ำไม่สำเร็จ จะลองอีกรอบถัดไป",
    "off": "รอเปิดสวิตช์ med_sheet_ai แล้วระบบจะอ่านซ้ำให้เอง",
    "superseded": "มีใบยาใหม่กว่าของผู้ป่วยคนนี้ — ระบบอ่านเฉพาะใบล่าสุด",
    "hn_conflict": "ชื่อ/HN บนใบไม่ตรงกับแฟ้ม — ไม่สร้างร่าง รอคนตรวจ",
    "no_hn": "HN ของแฟ้มไม่อยู่ในระบบ HD",
    "unsupported": "ไฟล์ชนิดนี้อ่านซ้ำไม่ได้",
}


def _doc_date(d):
    return (d.get("submitted_at") or d.get("received_at") or d.get("upload_date") or "")[:10]


def _doc_sort_key(d):
    return d.get("submitted_at") or d.get("received_at") or d.get("upload_date") or ""


def newest_rx_by_hn(doc_index):
    """{hn: (doc_id, date)} ของใบยาใหม่สุดต่อผู้ป่วย (ไม่นับใบที่ถูกซ่อน) — ใช้ทั้งที่นี่และหน้าตามรอย"""
    from .lab_sync import _doc_hn
    out = {}
    try:
        docs = list(getattr(doc_index, "_docs", []) or [])
    except Exception:
        return out
    for d in docs:
        if d.get("category") not in ("rx", "medication") or d.get("hidden"):
            continue
        hn = _doc_hn(d)
        doc_id = d.get("document_id") or ""
        if not hn or not doc_id:
            continue
        k = _doc_sort_key(d)
        if hn not in out or k > out[hn][1]:
            out[hn] = (doc_id, k)
    return out


def unread_rx_docs(doc_index, cur, days=LOOKBACK_DAYS):
    """ใบยาที่รู้ HN แต่ยังไม่มีผลอ่าน/ร่าง → [(doc, hn)] ใหม่สุดก่อน · ใบที่เคยร่างแล้ว (hd_med_doc_seen ≥ 0 หรือมี hd_med_sheet_reads) ไม่นับ"""
    from .lab_sync import _doc_hn, _thai_today
    try:
        doc_index._ensure_fresh()
        docs = [d for d in list(doc_index._docs) if d.get("category") in ("rx", "medication") and not d.get("hidden")]
    except Exception:
        return []
    cutoff = (_thai_today() - timedelta(days=days)).isoformat()
    docs.sort(key=_doc_sort_key, reverse=True)
    seen_ok, read_docs = set(), set()
    try:
        cur.execute("SAVEPOINT mr_seen")
        cur.execute("SELECT doc_id FROM hd_med_doc_seen WHERE COALESCE(n_items, 0) >= 0")
        seen_ok = {r[0] for r in cur.fetchall()}
        cur.execute("SELECT source_doc FROM hd_med_sheet_reads WHERE source_doc LIKE 'line:%'")
        read_docs = {(r[0] or "")[5:] for r in cur.fetchall()}
        cur.execute("RELEASE SAVEPOINT mr_seen")
    except Exception:
        cur.execute("ROLLBACK TO SAVEPOINT mr_seen")
    out = []
    for d in docs:
        dd = _doc_date(d)
        if dd and dd < cutoff:
            break
        hn = _doc_hn(d)
        doc_id = d.get("document_id") or ""
        if not hn or not doc_id:
            continue
        if doc_id in seen_ok or doc_id[:8] in read_docs:
            continue
        out.append((d, hn))
    return out


def _mark(cur, doc_id, hn, status, note="", bump=True):
    cur.execute("""INSERT INTO hd_med_rescue (doc_id, hn, status, tries, note) VALUES (%s,%s,%s,%s,%s)
                   ON CONFLICT (doc_id) DO UPDATE SET status = EXCLUDED.status, note = EXCLUDED.note, tried_at = NOW(),
                   tries = hd_med_rescue.tries + %s""", (doc_id, hn, status, 1 if bump else 0, (note or "")[:200], 1 if bump else 0))


def rescue_unread_rx(conn, storage, doc_index, max_docs=4, enabled=None, handle_fn=None, push_fn=None, base_url=""):
    """อ่านซ้ำใบยาค้าง → คืน stats {candidates, read, drafts, no_values, ai_fail, superseded, waiting, skipped}"""
    stats = {"candidates": 0, "read": 0, "drafts": 0, "no_values": 0, "ai_fail": 0, "superseded": 0, "waiting": 0, "skipped": 0}
    if storage is None or doc_index is None:
        return stats
    if enabled is None:
        try:
            from . import line_med_bridge as _lmb
            enabled = _lmb.is_enabled()
        except Exception:
            enabled = False
    with conn.cursor() as cur:
        cur.execute(RESCUE_SQL)
        # 1 ธ.ค. 2569: ล้างผลที่เสียจากบั๊ก lock (QueryCanceled) ให้กลับมาเป็นผู้สมัครใหม่ — idempotent
        cur.execute("DELETE FROM hd_med_rescue WHERE status IN ('ai_fail', 'no_values') AND COALESCE(note, '') LIKE '%%QueryCanceled%%'")
        cands = unread_rx_docs(doc_index, cur)
        stats["candidates"] = len(cands)
        if not cands:
            conn.commit()
            return stats
        cur.execute("SELECT doc_id, status, tries FROM hd_med_rescue")
        state = {r[0]: (r[1], r[2] or 0) for r in cur.fetchall()}
        cur.execute("SELECT hn FROM hd_patient_mapping")
        hd_hns = {str(r[0]).strip().upper() for r in cur.fetchall()}
        newest = newest_rx_by_hn(doc_index)
        # ใบเก่ากว่าใบล่าสุดของคนเดียวกัน → superseded (ไม่อ่าน) · ทำก่อนเช็กสวิตช์เพื่อให้หน้าตามรอยบอกได้ทันที
        work = []
        for d, hn in cands:
            doc_id = d["document_id"]
            st, tries = state.get(doc_id, (None, 0))
            if st in TERMINAL or (st == "ai_fail" and tries >= MAX_TRIES):
                stats["skipped"] += 1
                continue
            top = (newest.get(hn) or ("", ""))[0]
            if top and top != doc_id:
                _mark(cur, doc_id, hn, "superseded", f"ใบใหม่กว่า {top[:8]}", bump=False)
                stats["superseded"] += 1
                continue
            if hn not in hd_hns:
                _mark(cur, doc_id, hn, "no_hn", "HN ไม่อยู่ในทะเบียน HD", bump=False)
                stats["skipped"] += 1
                continue
            work.append((d, hn, tries))
        if not enabled:
            for d, hn, _t in work:
                if d["document_id"] not in state:
                    _mark(cur, d["document_id"], hn, "off", "รอเปิดสวิตช์ med_sheet_ai", bump=False)
            stats["waiting"] = len(work)
            conn.commit()
            return stats
        if handle_fn is None:
            from . import line_med_bridge as _lmb
            handle_fn = _lmb.handle
        done, lines = 0, []
        for d, hn, tries in work:
            if done >= max_docs:
                stats["waiting"] += 1
                continue
            doc_id = d["document_id"]
            path = d.get("gcs_object_path") or ""
            try:
                raw = storage.get(path) if path else None
            except Exception:
                raw = None
            if not raw:
                _mark(cur, doc_id, hn, "ai_fail", "ดึงไฟล์ไม่ได้")
                stats["ai_fail"] += 1
                done += 1
                continue
            done += 1
            # 1 ธ.ค. 2569: ปิด transaction ของเราก่อนเรียก handle() — handle เปิด connection ใหม่และแตะตารางเดียวกัน
            # (hd_med_sheet_reads / hd_med_doc_seen) ถ้าเรายังถือ lock จาก SELECT ข้างบน จะรอกันจน QueryCanceled
            conn.commit()
            try:
                res = handle_fn(path or f"{doc_id}.jpg", doc_id, d.get("patient_hn_folder") or "", "", push_fn=None,
                                base_url=base_url, who="rescue", data=raw, skip_active_same=True) or {}
            except Exception as e:  # noqa: BLE001
                res = {"status": f"error:{type(e).__name__}"}
            st = str(res.get("status") or "")
            if st in ("no_api_key", "no_db", "busy"):
                # AI ไม่พร้อม/คิวเต็ม (เช่น lab rescue กำลังใช้ VISION_SLOTS อยู่) → ไม่นับเป็นความพยายาม รอรอบหน้าเงียบ ๆ
                logger.info("med rescue: %s — จะลองใหม่รอบหน้า", st)
                stats["busy"] = stats.get("busy", 0) + 1
                stats["waiting"] += 1
                break
            if st.startswith("error:QueryCanceled") or st.startswith("error:OperationalError"):
                # DB ล็อก/หลุด — ไม่ใช่ความผิดของภาพ ไม่นับ tries รอรอบหน้า
                logger.warning("med rescue: %s doc %s — ไม่นับ", st, doc_id[:8])
                stats["busy"] = stats.get("busy", 0) + 1
                stats["waiting"] += 1
                continue
            if st in ("drafted", "already_read"):
                n = int(res.get("drafts") or 0)
                note = f"ร่าง {n} รายการ" + (f" · ซ้ำกับยาเดิม {res.get('same_active')} (ไม่ร่าง)" if res.get("same_active") else "") \
                    + (f" · ซ้ำร่างค้าง {res.get('dup_skipped')}" if res.get("dup_skipped") else "")
                _mark(cur, doc_id, hn, "read_ok", note)
                stats["read"] += 1
                stats["drafts"] += n
                lines.append(f"HN {hn}: ร่าง {n} รายการ")
            elif st == "hn_conflict":
                _mark(cur, doc_id, hn, "hn_conflict", "ชื่อ/HN บนใบไม่ตรงแฟ้ม")
                stats["skipped"] += 1
                lines.append(f"HN {hn}: ⚠️ ชื่อ/HN บนใบไม่ตรงแฟ้ม — ตรวจที่หน้าตามรอยเอกสาร")
            elif st in ("no_hn", "hn_not_in_hd"):
                _mark(cur, doc_id, hn, "no_hn", "แฟ้ม/HN ไม่ตรงทะเบียน HD")
                stats["skipped"] += 1
            elif st == "no_pages":
                _mark(cur, doc_id, hn, "unsupported", "แปลงไฟล์ไม่ได้")
                stats["skipped"] += 1
            else:   # unreadable / error:* → ลองใหม่จนครบ 3 ครั้ง
                new_st = "no_values" if tries + 1 >= MAX_TRIES else "ai_fail"
                _mark(cur, doc_id, hn, new_st, f"Med Sheet Reader ไม่ตอบ/ไม่พบรายการ ({st})")
                stats["no_values" if new_st == "no_values" else "ai_fail"] += 1
            conn.commit()
    conn.commit()
    # แจ้งกลุ่มเฉพาะเมื่อมีร่างใหม่ให้ดู — รอบที่อ่านไม่ได้/คิวเต็ม ไม่รบกวนกลุ่ม (ดูเหตุผลได้ที่หน้าตามรอยเอกสาร)
    if push_fn and stats["read"] and stats["drafts"]:
        try:
            msg = (f"💊🩹 อ่านซ้ำใบยาค้างจาก LINE — อ่านได้ {stats['read']} ใบ · ร่าง {stats['drafts']} รายการ"
                   + (f" · อ่านไม่ได้ {stats['no_values']}" if stats["no_values"] else "")
                   )
            if lines:
                msg += "\n" + "\n".join(lines[:6])
            if stats["waiting"]:
                msg += f"\n(เหลืออีก {stats['waiting']} ใบ ระบบทยอยอ่าน 2 ใบทุก 15 นาที)"
            msg += "\n👉 กล่องรอหมอ → ร่างยา → ตรวจกับใบจริงก่อนรับ"
            push_fn(msg)
        except Exception as pe:
            logger.info("med rescue push: %s", type(pe).__name__)
    return stats
