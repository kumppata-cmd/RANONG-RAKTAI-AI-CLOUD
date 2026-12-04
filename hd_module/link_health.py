"""🔗 สุขภาพการเชื่อม LINE ↔ HD (ระยะ 1 ข้อ 4 · แพทย์อนุมัติ 2 ธ.ค. 2569)

หน้าเดียวตอบ "มีอะไรหลุดระหว่าง LINE กับ HD ไหม" — อ่านอย่างเดียว (แพทย์/แอดมินเท่านั้น · ชื่อมีเฉพาะส่วนทะเบียน)
1. งานซิงก์: lab_sync · med_photo_sync · registry_sync (ครั้งล่าสุด / ผิดพลาด / ค้าง)
2. ใบแล็บจาก LINE ที่ยังไม่เข้า HD (30 วัน) · ใบที่ไม่มี HN
3. ใบยาจาก LINE ที่ยังไม่ได้อ่าน + สถานะ rescue
4. เอกสารที่ HN ไม่ตรงทะเบียน HD (แฟ้มผิด/HN พิมพ์ต่าง)
5. ทะเบียนผู้ป่วย LINE ↔ HD (จาก registry_sync)
6. LINE: ส่งล่าสุด/ผิดพลาด/โควตา · ข้อความถึงผู้ป่วยที่ถูกงบกัน 7 วัน
7. แจ้งเตือน HD ที่ยังไม่รับทราบ > 30 นาที (วันนี้)
แต่ละส่วนพังได้โดยไม่กระทบส่วนอื่น (SAVEPOINT / try)
"""
import logging
from datetime import datetime, timedelta

from .registry_sync import norm_hn

logger = logging.getLogger(__name__)

JOBS = (("lab_sync", "ใบแล็บ LINE → HD (ทุก 5 นาที)"), ("med_photo_sync", "ใบยา LINE → HD (ทุก 15 นาที)"),
        ("registry_sync", "ทะเบียน HD → LINE (ทุก 15 นาที)"))
MAX_LIST = 30


def _sp(cur, sql):
    try:
        cur.execute(sql)
    except Exception:
        pass


def _q(cur, name, sql, params=()):
    _sp(cur, f"SAVEPOINT {name}")
    try:
        if params:
            cur.execute(sql, params)
        else:
            cur.execute(sql)
        rows = cur.fetchall()
        _sp(cur, f"RELEASE SAVEPOINT {name}")
        return rows
    except Exception as e:  # noqa: BLE001
        _sp(cur, f"ROLLBACK TO SAVEPOINT {name}")
        logger.info("link health %s: %s", name, type(e).__name__)
        return None


def _doc_date(d):
    return (d.get("submitted_at") or d.get("received_at") or d.get("upload_date") or "")[:10]


def build(conn, doc_index=None, ops_snap=None, registry_report=None, registry_mode="shadow", days=30, today=None):
    from .lab_sync import _doc_hn
    today = today or (datetime.utcnow() + timedelta(hours=7)).date()
    cutoff = (today - timedelta(days=days)).isoformat()
    out = {"days": days, "sections": {}, "problems": []}
    cur = conn.cursor()

    # 1) งานซิงก์
    jobs = (ops_snap or {}).get("jobs") or {}
    jl = []
    for key, label in JOBS:
        j = jobs.get(key) or {}
        if not j.get("last_run"):
            st = "unknown"
        else:
            st = "ok" if j.get("ok") else "error"
        if key in ((ops_snap or {}).get("stuck_jobs") or []):
            st = "stuck"
        jl.append({"job": key, "label": label, "status": st, "last_run": j.get("last_run"),
                   "duration_s": j.get("duration_s"), "detail": (j.get("detail") or "")[:160]})
        if st in ("error", "stuck"):
            out["problems"].append(f"{label}: {'ค้าง' if st == 'stuck' else 'ผิดพลาดล่าสุด'}")
    out["sections"]["jobs"] = jl

    # รายชื่อ HN ใน HD
    rows = _q(cur, "lh_hn", "SELECT hn, is_active FROM hd_patient_mapping") or []
    hd_hn = {norm_hn(r[0]): bool(r[1]) for r in rows if r[0]}

    # เอกสาร 30 วันจาก DOC_INDEX
    docs = []
    if doc_index is not None:
        try:
            doc_index._ensure_fresh()
        except Exception:
            pass
        try:
            docs = [d for d in list(getattr(doc_index, "_docs", []) or []) if not d.get("hidden") and _doc_date(d) >= cutoff]
        except Exception:
            docs = []

    # 2) ใบแล็บ
    lab_docs = [d for d in docs if d.get("category") == "lab"]
    in_hd = {r[0] for r in (_q(cur, "lh_lab", "SELECT doc_id FROM hd_lab_docs WHERE doc_id IS NOT NULL") or [])}
    in_hd |= {r[0] for r in (_q(cur, "lh_lab2", "SELECT sheet_doc_id FROM hd_lab_results WHERE COALESCE(sheet_doc_id, '') <> ''") or [])}
    in_hd8 = {str(x)[:8] for x in in_hd}
    lres = {r[0]: r[1] for r in (_q(cur, "lh_lres", "SELECT doc_id, status FROM hd_lab_rescue") or [])}
    lab_missing, lab_nohn = [], 0
    for d in lab_docs:
        hn = _doc_hn(d)
        did = d.get("document_id") or ""
        if not hn:
            lab_nohn += 1
            continue
        if did and did not in in_hd and did[:8] not in in_hd8:
            lab_missing.append({"doc": did[:8], "date": _doc_date(d), "hn": hn, "rescue": lres.get(did) or "รอคิว"})
    out["sections"]["lab"] = {"total": len(lab_docs), "in_hd": len(lab_docs) - len(lab_missing) - lab_nohn,
                              "missing": lab_missing[:MAX_LIST], "missing_n": len(lab_missing), "no_hn": lab_nohn}
    if lab_missing:
        out["problems"].append(f"ใบแล็บ {len(lab_missing)} ใบยังไม่เข้า HD")

    # 3) ใบยา — ใช้เกณฑ์เดียวกับตัวอ่านซ้ำ (med_rescue.unread_rx_docs) ไม่คิดใหม่
    rx_docs = [d for d in docs if d.get("category") in ("rx", "medication")]
    rx_nohn = sum(1 for d in rx_docs if not _doc_hn(d))
    resc = {r[0]: r[1] for r in (_q(cur, "lh_resc", "SELECT doc_id, status FROM hd_med_rescue") or [])}
    rx_unread = []
    if doc_index is not None:
        try:
            from .med_rescue import unread_rx_docs
            _sp(cur, "SAVEPOINT lh_rx")
            for d, hn in unread_rx_docs(doc_index, cur, days=days):
                did = d.get("document_id") or ""
                st = resc.get(did) or ""
                if st == "superseded":
                    continue
                rx_unread.append({"doc": did[:8], "date": _doc_date(d), "hn": hn, "rescue": st or "รอคิว"})
            _sp(cur, "RELEASE SAVEPOINT lh_rx")
        except Exception as e:  # noqa: BLE001
            _sp(cur, "ROLLBACK TO SAVEPOINT lh_rx")
            logger.info("link health rx: %s", type(e).__name__)
    by_status = {}
    for st in resc.values():
        by_status[st or "-"] = by_status.get(st or "-", 0) + 1
    out["sections"]["rx"] = {"total": len(rx_docs), "unread": rx_unread[:MAX_LIST], "unread_n": len(rx_unread),
                             "no_hn": rx_nohn, "rescue_status": by_status}
    if rx_unread:
        out["problems"].append(f"ใบยา {len(rx_unread)} ใบยังไม่ได้อ่านเข้า HD")

    # 4) HN ไม่ตรงทะเบียน HD
    mism, unassigned = [], {}
    if hd_hn:
        for d in docs:
            cat = d.get("category") or "other"
            if cat not in ("lab", "rx", "medication", "dialysis"):
                continue
            hn = _doc_hn(d)
            if not hn:
                unassigned[cat] = unassigned.get(cat, 0) + 1
                continue
            if norm_hn(hn) not in hd_hn:
                mism.append({"doc": (d.get("document_id") or "")[:8], "date": _doc_date(d), "hn": hn, "category": cat})
    out["sections"]["hn"] = {"mismatch": mism[:MAX_LIST], "mismatch_n": len(mism), "unassigned": unassigned}
    if mism:
        out["problems"].append(f"เอกสาร {len(mism)} ใบ HN ไม่ตรงทะเบียน HD")

    # 5) ทะเบียน
    rep = registry_report or {}
    c = rep.get("counts") or {}
    out["sections"]["registry"] = {"mode": registry_mode, "report": rep}
    diff_n = sum(int(c.get(k) or 0) for k in ("add", "name", "hospital_hn", "hn_fill"))
    if registry_mode != "off" and diff_n:
        out["problems"].append(f"ทะเบียน LINE ต่างจาก HD {diff_n} จุด" + (" (โหมดเทียบอย่างเดียว)" if registry_mode == "shadow" else ""))

    # 6) LINE
    line = (ops_snap or {}).get("line") or {}
    sup = _q(cur, "lh_sup", """SELECT COUNT(*) FILTER (WHERE suppressed), COUNT(*) FROM hd_patient_push_log
                                WHERE sent_at >= NOW() - INTERVAL '7 days'""")
    out["sections"]["line"] = {"last_ok": line.get("last_ok"), "last_error": (line.get("last_error") or "")[:120],
                               "last_error_at": line.get("last_error_at"), "quota": line.get("quota"),
                               "suppressed_7d": (sup[0][0] if sup else None), "patient_msgs_7d": (sup[0][1] if sup else None)}
    if line.get("last_error") and (line.get("last_error_at") or "") > (line.get("last_ok") or ""):
        out["problems"].append("LINE ส่งไม่สำเร็จล่าสุด")

    # 7) แจ้งเตือนค้าง
    st = (datetime(today.year, today.month, today.day) - timedelta(hours=7))
    un = _q(cur, "lh_ack", """SELECT id, COALESCE(alert_type, ''), severity::text, COALESCE(triggered_at, created_at) FROM hd_clinical_alerts
                               WHERE COALESCE(triggered_at, created_at) >= %s
                                 AND NOT (acknowledged OR COALESCE(is_acknowledged, FALSE))
                                 AND COALESCE(triggered_at, created_at) < NOW() - INTERVAL '30 minutes'
                               ORDER BY 4 DESC LIMIT 30""", (st,)) or []
    out["sections"]["alerts"] = {"unacked": [{"id": r[0], "type": r[1], "severity": r[2],
                                              "at": (r[3] + timedelta(hours=7)).strftime("%H:%M") if r[3] else ""} for r in un]}
    if un:
        out["problems"].append(f"แจ้งเตือน HD ยังไม่รับทราบ {len(un)} รายการ (เกิน 30 นาที)")
    # 9) 🔍 ยาที่ใช้อยู่ซ้ำกันเอง (ชื่อเรียกต่างกัน) — 2 ธ.ค. 2569
    try:
        conn.rollback()
    except Exception:
        pass
    try:
        from .medications import active_duplicates
        pats = _q(cur, "lh_medp", """SELECT DISTINCT p.id, p.hn FROM hd_patient_mapping p
                                     JOIN hd_medication_orders o ON o.patient_id = p.id AND o.is_active = TRUE
                                     WHERE p.is_active = TRUE ORDER BY p.hn""") or []
        dups = []
        for pid, hn in pats:
            _sp(cur, "SAVEPOINT lh_dup")
            try:
                g = active_duplicates(cur, pid)
                _sp(cur, "RELEASE SAVEPOINT lh_dup")
            except Exception:  # noqa: BLE001
                _sp(cur, "ROLLBACK TO SAVEPOINT lh_dup")
                g = []
            for x in g:
                dups.append({"hn": hn, "drugs": [i["drug"] for i in x["items"]]})
        out["sections"]["med_dups"] = {"items": dups[:MAX_LIST], "n": len(dups)}
        if dups:
            out["problems"].append(f"ยาซ้ำในรายการยาปัจจุบัน {len(dups)} จุด (ชื่อเรียกต่างกัน)")
    except Exception as e:  # noqa: BLE001
        logger.info("link health med dups: %s", type(e).__name__)
    # 8) ✍️ คำสั่งแพทย์วันนี้ที่ยังไม่มีผู้รับ (ระยะ 2 ข้อ 5 · มีเมื่อเปิด order_ack แล้วเท่านั้น)
    try:
        conn.rollback()
    except Exception:
        pass
    try:
        reg = _q(cur, "lh_oa", "SELECT to_regclass('hd_order_acks') IS NOT NULL")
        if reg and reg[0][0]:
            from .order_ack import listing
            items = listing(conn, days=1)
            pend = [o for o in items if o["relayed"] and not o["ack_at"]]
            out["sections"]["orders"] = {"total": len(items), "pending": pend[:MAX_LIST], "pending_n": len(pend),
                                         "acked": sum(1 for o in items if o["ack_at"]),
                                         # 4 ธ.ค. 2569: ใครรับทราบ/เมื่อไร + รายการที่ส่งเข้า LINE ไม่สำเร็จ
                                         "done": [o for o in items if o["ack_at"]][:MAX_LIST],
                                         "unsent": [o for o in items if not o["relayed"]][:MAX_LIST]}
            if pend:
                out["problems"].append(f"คำสั่งแพทย์ {len(pend)} รายการยังไม่มีพยาบาลตอบรับ")
    except Exception as e:  # noqa: BLE001
        logger.info("link health orders: %s", type(e).__name__)
    # 9) 📨 จำนวนข้อความถึงผู้ป่วย/ญาติ รายวัน × ประเภท 7 วัน (4 ธ.ค. 2569 · อ่านอย่างเดียวจาก hd_patient_push_log ที่งบข้อความบันทึกไว้)
    try:
        conn.rollback()
    except Exception:
        pass
    try:
        from .msg_budget import week_summary
        _sp(cur, "SAVEPOINT lh_msg")
        try:
            ms = week_summary(cur, 7)
            _sp(cur, "RELEASE SAVEPOINT lh_msg")
        except Exception as e:  # noqa: BLE001
            _sp(cur, "ROLLBACK TO SAVEPOINT lh_msg")
            logger.info("link health msgs: %s", type(e).__name__)
            ms = None
        if ms:
            out["sections"]["msgs"] = ms
    except Exception as e:  # noqa: BLE001
        logger.info("link health msgs: %s", type(e).__name__)
    try:
        conn.rollback()
    except Exception:
        pass
    cur.close()
    out["healthy"] = not out["problems"]
    return out
