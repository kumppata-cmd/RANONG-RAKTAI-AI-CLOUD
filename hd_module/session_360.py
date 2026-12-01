"""🔭 Session 360 — "รอบนี้มีอะไรเกิดขึ้น" (1 ธ.ค. 2569, แพทย์อนุมัติ "จ")

ช่องว่างเดิม: ศูนย์กลางข้อมูลเป็น HN ไม่ใช่รอบฟอก — แล็บ/ยาเปลี่ยน/เอกสารจาก LINE/ข้อความถึงผู้ป่วย/ข้อเสนอ AI/เช็กอิน/น้ำหนักบ้าน
ผูกกับผู้ป่วย แต่เปิดรอบฟอกแล้วไม่เห็นว่า "ช่วงรอบนี้" มีอะไรเกิดขึ้นบ้าง

หน้าต่างเวลาของรอบ = ตั้งแต่หลังรอบฟอกครั้งก่อน (00:00 ของวันถัดจากรอบก่อน เวลาไทย; ไม่มีรอบก่อน = 3 วันก่อน) จนถึง 23:59 ของวันฟอก
→ ครอบคลุมช่วง interdialytic (เช็กอิน/น้ำหนักบ้าน/ปรับยาที่บ้าน/แล็บที่ออก) + สิ่งที่เกิดในวันฟอก (alert/M&M/ข้อเสนอ/สรุปถึงผู้ป่วย)

อ่านอย่างเดียว · ทุกแหล่งอยู่ใน SAVEPOINT ของตัวเอง · ไม่ raise · ผู้ป่วย 1 คน query ละไม่กี่ ms"""
import hashlib
import logging
from datetime import datetime, timedelta, date as _date

logger = logging.getLogger(__name__)

TH = timedelta(hours=7)
LAB_COLS = ["hb", "hct", "k", "na", "ca", "phos", "albumin", "pth", "ferritin", "tsat", "ktv", "urr", "bun", "creatinine", "plt", "hco3", "wbc", "iron", "tibc"]
LAB_TH = {"hb": "Hb", "hct": "Hct", "k": "K", "na": "Na", "ca": "Ca", "phos": "P", "albumin": "Alb", "pth": "PTH", "ferritin": "Ferritin",
          "tsat": "TSAT", "ktv": "Kt/V", "urr": "URR", "bun": "BUN", "creatinine": "Cr", "plt": "PLT", "hco3": "HCO3", "wbc": "WBC", "iron": "Fe", "tibc": "TIBC"}
CAT_TH = {"lab": "🧪 แล็บ", "med": "💊 ยา", "doc": "📄 เอกสารจาก LINE", "msg": "📱 ข้อความถึงผู้ป่วย", "proposal": "🤖 ข้อเสนอ AI",
          "checkin": "📝 เช็กอินก่อนฟอก", "weight": "⚖️ น้ำหนักบ้าน", "shadow": "🕵️ หมอเงา", "alert": "🚨 Alert", "mm": "🧪 M&M", "session": "🩸 รอบฟอก"}
DOC_TH = {"lab": "ใบแล็บ", "rx": "ใบยา", "medication": "ใบยา", "dialysis": "ใบฟอก", "review": "รอตรวจ", "other": "อื่น ๆ"}


def _t(ts):
    if not ts:
        return ""
    try:
        return (ts + TH).strftime("%d/%m %H:%M")
    except Exception:
        return str(ts)[:16]


def _q(cur, name, sql, params):
    try:
        cur.execute(f"SAVEPOINT s360_{name}")
        cur.execute(sql, params)
        rows = cur.fetchall()
        cur.execute(f"RELEASE SAVEPOINT s360_{name}")
        return rows
    except Exception as e:
        cur.execute(f"ROLLBACK TO SAVEPOINT s360_{name}")
        logger.info("session_360 %s: %s", name, type(e).__name__)
        return []


def _push_hash(user_id):
    return hashlib.sha256(("rnrk:" + str(user_id or "")).encode()).hexdigest()[:40]


def window_for(cur, session_id):
    """→ (sess dict, start_utc, end_utc, prev_date) · None ถ้าไม่พบรอบ"""
    cur.execute("""SELECT s.id, s.patient_id, p.hn, p.patient_name, s.session_date, s.shift, s.bed_number, s.status, s.started_at, s.ended_at
                   FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id WHERE s.id = %s""", (session_id,))
    r = cur.fetchone()
    if not r:
        return None
    sess = {"id": r[0], "patient_id": r[1], "hn": r[2], "name": r[3], "date": r[4], "shift": r[5], "bed": r[6], "status": r[7],
            "started_at": r[8], "ended_at": r[9]}
    prev = _q(cur, "prev", """SELECT MAX(session_date) FROM hd_sessions WHERE patient_id = %s AND session_date < %s
                               AND status IN ('completed', 'in_progress')""", (sess["patient_id"], sess["date"]))
    prev_date = prev[0][0] if prev and prev[0] and prev[0][0] else None
    start_local = datetime.combine(prev_date + timedelta(days=1), datetime.min.time()) if prev_date else \
        datetime.combine(sess["date"] - timedelta(days=3), datetime.min.time())
    end_local = datetime.combine(sess["date"], datetime.max.time()).replace(microsecond=0)
    return sess, start_local - TH, end_local - TH, prev_date


def build(conn, session_id, doc_index=None, line_id=None):
    """→ {session, window, timeline[], groups{cat:[...]}, counts{cat:n}} · ไม่ raise"""
    with conn.cursor() as cur:
        w = window_for(cur, session_id)
        if not w:
            return None
        sess, start, end, prev_date = w
        pid, hn = sess["patient_id"], sess["hn"]
        ev = []

        def add(cat, ts, text, detail="", link="", level=""):
            detail = " · ".join(x.strip() for x in str(detail or "").split(" · ") if x and x.strip())   # ตัดช่องว่าง/จุดนำหน้าเมื่อส่วนแรกว่าง
            ev.append({"cat": cat, "cat_th": CAT_TH.get(cat, cat), "ts": ts.isoformat() if ts else "", "at": _t(ts),
                       "text": text, "detail": detail, "link": link, "level": level})

        # รอบก่อน/รอบนี้ (จุดอ้างอิง)
        if prev_date:
            add("session", datetime.combine(prev_date, datetime.min.time()) - TH + timedelta(hours=12), f"รอบฟอกครั้งก่อน {prev_date.isoformat()}", "", "")
        # 🧪 แล็บที่ออกในช่วงนี้ (hd_labs view: 1 แถว/วัน/แหล่ง)
        cols = ", ".join(LAB_COLS)
        for r in _q(cur, "lab", f"""SELECT lab_date, source, verified_status, {cols} FROM hd_labs
                                    WHERE patient_id = %s AND lab_date BETWEEN %s AND %s ORDER BY lab_date""",
                    (pid, (start + TH).date(), sess["date"])):
            vals = [f"{LAB_TH[c]} {float(v):g}" for c, v in zip(LAB_COLS, r[3:]) if v is not None]
            if vals:
                add("lab", datetime.combine(r[0], datetime.min.time()) - TH + timedelta(hours=9),
                    " · ".join(vals[:10]) + (" …" if len(vals) > 10 else ""),
                    f"ที่มา {r[1] or '-'} · {('ยืนยันแล้ว' if r[2] == 'verified' else 'รอยืนยัน' if r[2] == 'pending' else r[2] or '')}",
                    f"/hd/patient/{hn}")
        # 💊 ยา: รายการที่สร้าง/แก้/ยืนยันในช่วงนี้
        for r in _q(cur, "med", """SELECT id, drug_name, dose, frequency, verify_status, is_active, source, ordered_at, updated_at, stop_reason
                                   FROM hd_medication_orders WHERE patient_id = %s AND COALESCE(updated_at, ordered_at) BETWEEN %s AND %s
                                   ORDER BY COALESCE(updated_at, ordered_at)""", (pid, start, end)):
            st = {"ai_draft": "ร่างจาก AI รอยืนยัน", "pending": "รอยืนยัน", "confirmed": "ยืนยันแล้ว", "merged": "รวมแล้ว", "rejected": "ปฏิเสธ"}.get(r[4], r[4] or "")
            act = "หยุด" if (r[5] is False and r[9]) else ("ใช้อยู่" if r[5] else "")
            add("med", r[8] or r[7], f"{r[1]} {r[2] or ''} {r[3] or ''}".strip(), f"{st}{' · ' + act if act else ''} · ที่มา {r[6] or '-'}" + (f" · {r[9]}" if r[9] else ""),
                f"/hd/patient/{hn}", "warn" if r[4] in ("ai_draft", "pending") else "")
        # 📄 เอกสารจาก LINE (index ใน GCS)
        if doc_index is not None:
            try:
                from .lab_sync import _doc_hn
                docs = list(getattr(doc_index, "_docs", []) or [])
                for d in docs:
                    if d.get("hidden") or _doc_hn(d) != hn:
                        continue
                    when = (d.get("submitted_at") or d.get("received_at") or d.get("upload_date") or "")[:16]
                    if not when:
                        continue
                    try:
                        ts_local = datetime.fromisoformat(when.replace("T", " ")[:16])
                    except Exception:
                        continue
                    ts = ts_local - TH
                    if start <= ts <= end:
                        cat = d.get("category") or "other"
                        add("doc", ts, f"{DOC_TH.get(cat, cat)} {str(d.get('document_id') or '')[:8]}", "ส่งผ่าน LINE OA", f"/hd/doc-trace?ref={str(d.get('document_id') or '')[:8]}")
            except Exception as e:
                logger.info("session_360 docs: %s", type(e).__name__)
        # 📱 ข้อความถึงผู้ป่วย (hash ของ LINE id — ไม่เก็บ id จริง)
        if line_id:
            for r in _q(cur, "msg", """SELECT sent_at, kind, preview, suppressed FROM hd_patient_push_log
                                       WHERE recipient_hash = %s AND sent_at BETWEEN %s AND %s ORDER BY sent_at""",
                        (_push_hash(line_id), start, end)):
                add("msg", r[0], (r[2] or r[1] or "")[:80], ("❌ ถูกงบกัน (ไม่ได้ส่ง)" if r[3] else "ส่งแล้ว") + f" · ประเภท {r[1]}", "", "warn" if r[3] else "")
        # 🤖 ข้อเสนอ AI: ESA / DW / Lab→Order
        for r in _q(cur, "esa", """SELECT created_at, action, proposed_dose, status, decided_at, hb FROM hd_esa_proposals
                                   WHERE patient_id = %s AND created_at BETWEEN %s AND %s ORDER BY created_at""", (pid, start, end)):
            add("proposal", r[0], f"ESA Autopilot: {r[1] or ''} {r[2] or ''}".strip(), f"Hb {r[5]} · {r[3]}" + (f" · ตัดสิน {_t(r[4])}" if r[4] else ""), "/hd/esa",
                "warn" if r[3] == "pending" else "")
        for r in _q(cur, "dw", """SELECT created_at, direction, proposed_dw, current_dw, status, decided_at FROM hd_dw_proposals
                                  WHERE patient_id = %s AND created_at BETWEEN %s AND %s ORDER BY created_at""", (pid, start, end)):
            add("proposal", r[0], f"Dry Weight: {r[1] or ''} {r[3]} → {r[2]} kg", f"{r[4]}" + (f" · ตัดสิน {_t(r[5])}" if r[5] else ""), "/hd/pending-inbox", "warn" if r[4] == "pending" else "")
        for r in _q(cur, "lp", """SELECT created_at, domain, proposed, status, decided_at FROM hd_lab_proposals
                                  WHERE patient_id = %s AND created_at BETWEEN %s AND %s ORDER BY created_at""", (pid, start, end)):
            add("proposal", r[0], f"Lab→Order ({r[1]}): {(r[2] or '')[:70]}", f"{r[3]}" + (f" · ตัดสิน {_t(r[4])}" if r[4] else ""), "/hd/pending-inbox", "warn" if r[3] == "pending" else "")
        # 📝 เช็กอิน · ⚖️ น้ำหนักบ้าน
        for r in _q(cur, "ci", """SELECT created_at, checkin_date, weight_home, symptoms, meds_taken, flagged FROM hd_prehd_checkins
                                  WHERE hn = %s AND checkin_date BETWEEN %s AND %s ORDER BY created_at""", (hn, (start + TH).date(), sess["date"])):
            add("checkin", r[0], f"เช็กอิน {r[1]}: น้ำหนัก {r[2] or '-'} kg · อาการ {r[3] or '-'} · ยา {r[4] or '-'}", "⚠️ มีธง" if r[5] else "", "", "warn" if r[5] else "")
        for r in _q(cur, "hw", """SELECT recorded_at, weight, idwg_kg, over_limit, via FROM hd_home_weights
                                  WHERE hn = %s AND recorded_at BETWEEN %s AND %s ORDER BY recorded_at""", (hn, start, end)):
            add("weight", r[0], f"น้ำหนักบ้าน {r[1]} kg" + (f" · IDWG {float(r[2]):+.1f}" if r[2] is not None else ""), ("เกินเกณฑ์" if r[3] else "") + (f" · ทาง {r[4]}" if r[4] else ""), "", "warn" if r[3] else "")
        # 🕵️ หมอเงา
        for r in _q(cur, "sd", """SELECT first_seen, last_seen, rule, severity, text, status FROM hd_shadow_findings
                                  WHERE hn = %s AND last_seen BETWEEN %s AND %s ORDER BY last_seen""", (hn, start, end)):
            add("shadow", r[1], (r[4] or r[2] or "")[:90], f"{r[3]} · {r[5]}", "/hd/shadow", "warn" if r[5] in ("open",) else "")
        # 🚨 alert ของรอบนี้ · 🧪 M&M
        for r in _q(cur, "al", """SELECT created_at, severity, title, alert_type, is_acknowledged, physician_order FROM hd_clinical_alerts
                                  WHERE session_id = %s ORDER BY created_at""", (session_id,)):
            add("alert", r[0], f"{r[2] or r[3]}", f"{r[1]} · {'รับทราบ' if r[4] else 'ยังไม่รับทราบ'}" + (f" · คำสั่ง: {r[5][:50]}" if r[5] else ""), "", "crit" if r[1] == "critical" else "warn")
        for r in _q(cur, "mm", "SELECT detected_at, ref, kind, severity, status, title FROM hd_mm_cases WHERE session_id = %s ORDER BY detected_at", (session_id,)):
            add("mm", r[0], f"M&M #{r[1]} {r[5] or r[2]}", f"{r[3]} · {r[4]}", "/hd/mm", "warn")
        ev.sort(key=lambda e: e["ts"])
        groups, counts = {}, {}
        for e in ev:
            groups.setdefault(e["cat"], []).append(e)
            counts[e["cat"]] = counts.get(e["cat"], 0) + 1
        pending = sum(1 for e in ev if e["level"] == "warn" and e["cat"] in ("proposal", "med"))
        return {"session": {"id": sess["id"], "hn": hn, "name": sess["name"], "date": sess["date"].isoformat(), "shift": sess["shift"], "bed": sess["bed"], "status": sess["status"]},
                "window": {"start": (start + TH).strftime("%d/%m %H:%M"), "end": (end + TH).strftime("%d/%m %H:%M"), "prev_date": prev_date.isoformat() if prev_date else None},
                "timeline": ev, "groups": groups, "counts": counts, "pending": pending}


import re as _re
_EMOJI = _re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")


def _plain(t):
    """ฟอนต์ Loma ใน PDF ไม่มี emoji/ลูกศร → ตัดออก/แทน"""
    return _re.sub(r"  +", " ", _EMOJI.sub("", str(t or "")).replace("→", "->").replace("≥", ">=").replace("≤", "<=")).strip()


def summary_lines(data, max_lines=12):
    """บรรทัดสั้นสำหรับ PDF รายรอบ (ไม่มีลิงก์ ไม่มี emoji)"""
    if not data:
        return []
    out = []
    for e in data["timeline"]:
        if e["cat"] == "session":
            continue
        out.append(_plain(f"{e['at']} {e['cat_th']}: {e['text']}" + (f" ({e['detail']})" if e["detail"] else "")))
    if len(out) > max_lines:
        out = out[:max_lines] + [f"... และอีก {len(out) - max_lines} รายการ (ดูในหน้ารอบฟอก -> รอบนี้มีอะไรเกิดขึ้น)"]
    return out
