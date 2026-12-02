"""📁 เอกสาร HD ค้นได้จาก LINE (ระยะ 2 ข้อ 7 · แพทย์อนุมัติ 2 ธ.ค. 2569)

แพทย์/แอดมินพิมพ์ "ค้นหา <HN หรือชื่อ>" ใน LINE → ต่อท้ายผลค้นหาเดิมด้วยรอบฟอกล่าสุดใน HD (รหัส HD<เลขรอบ>)
"ขอไฟล์ HD123" → ลิงก์ PDF รอบฟอก (สรุป + Monitoring Sheet — ไฟล์เดียวกับปุ่ม PDF ในหน้า HD) อายุ 24 ชม.
PDF สร้างสดจากฐานข้อมูล HD ทุกครั้ง (ไม่ต้องรอสำเนา 22:30) · ไม่มีผล Anti-HIV ใน PDF นี้
ไม่แตะดัชนีเอกสาร LINE เดิม · ผู้ใช้อื่น (allowlist มีผู้ป่วย) = ทางเดิม
⚙️ hd_docs_to_line: off (ค่าเริ่ม) · on
"""
import logging
import re
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

SHIFT_TH = {"morning": "เช้า", "afternoon": "บ่าย", "evening": "ค่ำ"}
CODE_RE = re.compile(r"^\s*HD\s*(\d{1,9})\s*$", re.I)
TOKEN_KIND = "hdpdf"
MAX_ITEMS = 5


def enabled(get_setting):
    try:
        return str(get_setting("hd_docs_to_line", "off") or "off").strip().lower() in ("on", "true", "1", "yes")
    except Exception:
        return False


def parse_code(text):
    m = CODE_RE.match(text or "")
    return int(m.group(1)) if m else None


def _norm(hn):
    from .registry_sync import norm_hn
    return norm_hn(hn)


def search(conn, query, limit=MAX_ITEMS):
    """HN (≥3 ตัวเลข) หรือชื่อ (≥2 ตัวอักษร) → รอบฟอกล่าสุด [{code, date, shift, bed, hn, name, status}]"""
    q = " ".join(str(query or "").split())
    if len(q) < 2:
        return []
    with conn.cursor() as cur:
        cur.execute("SELECT id, hn, patient_name FROM hd_patient_mapping")
        pats = cur.fetchall()
        hit = []
        for tok in q.split():                       # "ผลแล็บ 80802" → ใช้คำที่เป็น HN
            if len(re.sub(r"\D", "", tok)) >= 3:
                k = _norm(tok)
                hit += [p for p in pats if _norm(p[1]) == k and p not in hit]
        if not hit:
            ql = q.lower()
            hit = [p for p in pats if p[2] and ql in str(p[2]).lower()]
        hit = hit[:3]
        if not hit:
            conn.rollback()
            return []
        cur.execute("""SELECT s.id, s.session_date, s.shift, s.bed_number, s.status::text, s.patient_id
                       FROM hd_sessions s
                       WHERE s.patient_id = ANY(%s) AND s.status IN ('completed', 'in_progress')
                       ORDER BY s.session_date DESC, s.id DESC LIMIT %s""", ([p[0] for p in hit], int(limit)))
        rows = cur.fetchall()
    conn.rollback()
    by = {p[0]: p for p in hit}
    return [{"code": f"HD{r[0]}", "session_id": r[0], "date": r[1].strftime("%d/%m/%Y") if r[1] else "",
             "shift": SHIFT_TH.get(r[2], r[2] or ""), "bed": r[3], "status": r[4],
             "hn": by[r[5]][1], "name": by[r[5]][2] or ""} for r in rows]


def search_block(items):
    if not items:
        return ""
    L = ["", "📁 เอกสารระบบ HD (รอบฟอก · PDF สรุป + Monitoring Sheet)"]
    for it in items:
        L.append(f"• {it['date']} รอบ{it['shift']} เตียง {it['bed'] or '-'} — {it['name']} (HN {it['hn']})"
                 + (" · กำลังฟอก" if it["status"] == "in_progress" else "") + f"\n   ↳ ขอไฟล์ {it['code']}")
    return "\n".join(L)


def link_for(session_id, base, now=None):
    from .patient_engage import make_token
    day = (now or datetime.now(timezone.utc)) + timedelta(hours=7)
    return f"{base}/hd/doc/session/{make_token(TOKEN_KIND, str(int(session_id)), day.strftime('%Y%m%d'))}"


def parse_link_token(token):
    from .patient_engage import parse_token
    sid, _ = parse_token(TOKEN_KIND, token, max_age_days=1)
    try:
        return int(sid) if sid else None
    except (TypeError, ValueError):
        return None


def file_reply(conn, session_id, base):
    """"ขอไฟล์ HD123" → ข้อความพร้อมลิงก์ หรือ None (ไม่พบรอบ)"""
    with conn.cursor() as cur:
        cur.execute("""SELECT s.session_date, s.shift, s.bed_number, p.hn, p.patient_name FROM hd_sessions s
                       JOIN hd_patient_mapping p ON p.id = s.patient_id WHERE s.id = %s""", (int(session_id),))
        r = cur.fetchone()
    conn.rollback()
    if not r:
        return None
    d = r[0].strftime("%d/%m/%Y") if r[0] else ""
    return (f"📄 รอบฟอก HD{session_id}\n{r[4] or ''} (HN {r[3]}) · {d} รอบ{SHIFT_TH.get(r[1], r[1] or '')} เตียง {r[2] or '-'}\n"
            f"⬇️ PDF (สรุป + Monitoring Sheet):\n{link_for(session_id, base)}\n"
            "⏳ ลิงก์ใช้ได้ถึงพรุ่งนี้ · ห้ามส่งต่อนอกทีมรักษา")
