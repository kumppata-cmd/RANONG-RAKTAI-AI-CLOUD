"""🕵️ หมอเงา — ให้คะแนนประเด็น + รายงานประจำเดือน (PDF / Excel) · แพทย์อนุมัติ 6 ธ.ค. 2569 (พัฒนาฟีเจอร์หมอเงาเดิม)

ทำไม: เดิมระบบรู้แค่ว่าแพทย์ "รับทราบ / ปิดประเด็น" — ไม่รู้ว่าประเด็นนั้น "ถูกหรือไม่" จึงวัดความแม่นยำและปรับกฎไม่ได้

1) คะแนน (verdict) ต่อประเด็น — แพทย์เท่านั้น · ไม่บังคับ · แก้ได้
     useful = ถูกและมีประโยชน์ · known = ถูก แต่รู้อยู่แล้ว · wrong = ไม่ถูก / ไม่เกี่ยว (+ เหตุผลสั้น ๆ)
2) รายงานรายเดือน: ประเด็นที่ "เคลื่อนไหวในเดือนนั้น" (พบครั้งแรก ≤ สิ้นเดือน และพบล่าสุด ≥ ต้นเดือน)
     ความแม่นยำ = (useful + known) ÷ ที่ให้คะแนนแล้ว · มีประโยชน์ = useful ÷ ที่ให้คะแนนแล้ว · ยังไม่ให้คะแนน = ไม่นับ
3) PDF (พิมพ์) และ Excel (ตรวจรายข้อ) — มีชื่อผู้ป่วยตามที่แพทย์สั่ง → ดาวน์โหลดได้เฉพาะแพทย์ (บังคับที่ route)

ไม่แตะ: กฎของหมอเงา · การแจ้งเตือน/ส่ง LINE · การติดตาม/หายเอง · server.py
เพิ่มคอลัมน์ในตารางเดิม 3 ช่อง (verdict, verdict_by, verdict_at) — ว่าง = ทำงานเหมือนเดิมทุกอย่าง
"""
import io
import logging
import re
from datetime import date, timedelta

logger = logging.getLogger(__name__)

VERDICTS = {"useful": "ถูกและมีประโยชน์", "known": "ถูก แต่รู้อยู่แล้ว", "wrong": "ไม่ถูก / ไม่เกี่ยว"}
VERDICT_SHORT = {"useful": "ถูก-มีประโยชน์", "known": "ถูก-รู้แล้ว", "wrong": "ไม่ถูก"}
STATUS_TH = {"open": "ยังไม่ได้รับทราบ", "ack": "รับทราบแล้ว", "dismissed": "ปิดประเด็น", "resolved": "หายเอง"}
SEV_TH = {"high": "สูง", "med": "กลาง", "low": "ต่ำ"}
STALE_DAYS = 14

RULE_TH = {
    "k_rising": "K สูงขึ้นต่อเนื่อง", "k_high": "K สูง", "k_raas": "K สูง + ได้ยากลุ่ม RAAS", "hb_low": "Hb ต่ำ",
    "hb_high_esa": "Hb สูงขณะได้ ESA", "albumin_falling": "Albumin ลดลง", "albumin_low": "Albumin ต่ำ",
    "phos_high": "ฟอสเฟตสูง", "caxp": "Ca × P สูง", "pth_high": "PTH สูง", "pth_low_vitd": "PTH ต่ำขณะได้วิตามินดี",
    "hco3_low": "ไบคาร์บอเนตต่ำ", "ktv_low": "Kt/V ต่ำ", "ktv_access": "Kt/V ต่ำ + ปัญหาเส้นฟอก",
    "idwg_high": "น้ำหนักขึ้นระหว่างรอบมาก", "idh_cluster": "ความดันตกระหว่างฟอกบ่อย", "dw_not_reached": "ลงไม่ถึงน้ำหนักแห้ง",
    "dw_too_high": "น้ำหนักแห้งอาจสูงเกิน", "missed": "ยกเลิก / ขาดฟอก", "va_alert": "สัญญาณเตือนเส้นฟอก",
    "alerts_no_order": "มี alert แต่ยังไม่มีคำสั่งแพทย์", "labs_none": "ไม่มีผลเลือดในระบบ", "labs_overdue": "ผลเลือดเกินกำหนด",
    "antihbs_low": "ภูมิ HBs ต่ำ",
}

VERDICT_SQL = [
    "ALTER TABLE hd_shadow_findings ADD COLUMN IF NOT EXISTS verdict VARCHAR(12)",
    "ALTER TABLE hd_shadow_findings ADD COLUMN IF NOT EXISTS verdict_by VARCHAR(80)",
    "ALTER TABLE hd_shadow_findings ADD COLUMN IF NOT EXISTS verdict_at TIMESTAMPTZ",
]
_ready = {"ok": False}


def ensure_columns(conn):
    """เพิ่มคอลัมน์คะแนน (ครั้งเดียวต่อ process) — ตารางหมอเงาสร้างแบบ lazy จึงสร้างตารางก่อน"""
    if _ready["ok"]:
        return
    from .shadow_doc import TABLE_SQL
    with conn.cursor() as cur:
        cur.execute(TABLE_SQL)
        for q in VERDICT_SQL:
            cur.execute(q)
    conn.commit()
    _ready["ok"] = True


def rule_th(rule):
    return RULE_TH.get(rule or "", rule or "-")


def set_verdict(conn, fid, verdict, who, note=None):
    """ให้/แก้/ล้างคะแนนของประเด็น → (True, None) หรือ (False, ข้อความผิดพลาด)
    verdict: 'useful' | 'known' | 'wrong' | '' (ล้าง) · note (ถ้าส่งมา) เก็บในช่องเหตุผลเดิม (ack_note)"""
    v = str(verdict or "").strip().lower()
    if v and v not in VERDICTS:
        return False, "คะแนนไม่ถูกต้อง"
    ensure_columns(conn)
    with conn.cursor() as cur:
        if v:
            cur.execute("""UPDATE hd_shadow_findings SET verdict = %s, verdict_by = %s, verdict_at = NOW(),
                                  ack_note = CASE WHEN %s THEN %s ELSE ack_note END WHERE id = %s""",
                        (v, (who or "")[:80], note is not None and str(note).strip() != "", str(note or "").strip()[:300], fid))
        else:
            cur.execute("UPDATE hd_shadow_findings SET verdict = NULL, verdict_by = NULL, verdict_at = NULL WHERE id = %s", (fid,))
        ok = cur.rowcount > 0
    conn.commit()
    return (True, None) if ok else (False, "ไม่พบประเด็นนี้")


def verdicts_for(conn, ids):
    """{finding_id: {"verdict", "verdict_th", "verdict_by"}} — ใช้เติมในรายการของหน้าหมอเงา"""
    if not ids:
        return {}
    ensure_columns(conn)
    with conn.cursor() as cur:
        cur.execute("SELECT id, verdict, verdict_by FROM hd_shadow_findings WHERE id = ANY(%s) AND verdict IS NOT NULL", (list(ids),))
        return {r[0]: {"verdict": r[1], "verdict_th": VERDICTS.get(r[1], r[1]), "verdict_by": r[2] or ""} for r in cur.fetchall()}


def month_bounds(month):
    """'YYYY-MM' → (วันแรก, วันสุดท้าย) หรือ None"""
    m = re.fullmatch(r"(\d{4})-(\d{2})", str(month or "").strip())
    if not m:
        return None
    y, mo = int(m.group(1)), int(m.group(2))
    if not (2020 <= y <= 2100 and 1 <= mo <= 12):
        return None
    start = date(y, mo, 1)
    nxt = date(y + (mo == 12), (mo % 12) + 1, 1)
    return start, nxt - timedelta(days=1)


def month_th(month):
    b = month_bounds(month)
    if not b:
        return str(month)
    names = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]
    return f"{names[b[0].month - 1]} {b[0].year + 543}"


def summarize(rows, today=None):
    """rows (dict ต่อประเด็น) → สรุป: ยอดรวม · ต่อกฎ · กฎที่ควรทบทวน · ค้างนาน"""
    today = today or date.today()
    total = len(rows)
    rated = [r for r in rows if r.get("verdict") in VERDICTS]
    cnt = lambda key, val: sum(1 for r in rows if r.get(key) == val)      # noqa: E731

    def acc(rs):
        n = len(rs)
        if not n:
            return {"rated": 0, "useful": 0, "known": 0, "wrong": 0, "accuracy_pct": None, "useful_pct": None}
        u = sum(1 for r in rs if r["verdict"] == "useful")
        k = sum(1 for r in rs if r["verdict"] == "known")
        w = sum(1 for r in rs if r["verdict"] == "wrong")
        return {"rated": n, "useful": u, "known": k, "wrong": w, "accuracy_pct": round((u + k) / n * 100), "useful_pct": round(u / n * 100)}

    by_rule = {}
    for r in rows:
        by_rule.setdefault(r.get("rule") or "-", []).append(r)
    rules = []
    for rule, rs in by_rule.items():
        a = acc([r for r in rs if r.get("verdict") in VERDICTS])
        rules.append({"rule": rule, "rule_th": rule_th(rule), "n": len(rs), **a,
                      "wrong_notes": [r["note"] for r in rs if r.get("verdict") == "wrong" and r.get("note")][:5]})
    rules.sort(key=lambda x: (-x["n"], x["rule"]))
    review = sorted([x for x in rules if x["rated"] and x["wrong"]], key=lambda x: (x["accuracy_pct"], -x["wrong"], x["rule"]))[:5]
    stale = [r for r in rows if r.get("status") == "open" and r.get("first_seen") and (today - r["first_seen"]).days >= STALE_DAYS]
    return {"total": total, "patients": len({r.get("hn") for r in rows}),
            "by_severity": {k: cnt("severity", k) for k in ("high", "med", "low")},
            "by_status": {k: cnt("status", k) for k in ("open", "ack", "dismissed", "resolved")},
            "unrated": total - len(rated), "overall": acc(rated), "rules": rules, "review": review,
            "stale_open": len(stale), "stale_days": STALE_DAYS}


def collect(conn, month, today=None):
    """รายงานของเดือน 'YYYY-MM' → {"month", "month_th", "start", "end", "rows", "summary"} หรือ None ถ้าเดือนผิดรูปแบบ"""
    b = month_bounds(month)
    if not b:
        return None
    ensure_columns(conn)
    with conn.cursor() as cur:
        cur.execute("""SELECT f.id, f.hn, p.patient_name, f.rule, f.severity, f.text, f.first_seen, f.last_seen, f.push_count,
                              f.status, f.ack_by, f.ack_note, f.verdict, f.verdict_by, f.verdict_at
                       FROM hd_shadow_findings f LEFT JOIN hd_patient_mapping p ON p.id = f.patient_id
                       WHERE f.first_seen <= %s AND f.last_seen >= %s
                       ORDER BY p.patient_name NULLS LAST, f.hn, f.first_seen, f.id""", (b[1], b[0]))
        rows = [{"id": r[0], "hn": r[1] or "", "name": r[2] or "", "rule": r[3], "rule_th": rule_th(r[3]), "severity": r[4],
                 "text": r[5] or "", "first_seen": r[6], "last_seen": r[7], "push_count": r[8] or 0, "status": r[9] or "open",
                 "ack_by": r[10] or "", "note": r[11] or "", "verdict": r[12], "verdict_by": r[13] or "",
                 "verdict_at": r[14]} for r in cur.fetchall()]
    return {"month": str(month), "month_th": month_th(month), "start": b[0], "end": b[1], "rows": rows,
            "summary": summarize(rows, today)}


def to_json(rep):
    """แปลงวันที่เป็นข้อความ สำหรับส่งออก API"""
    iso = lambda v: v.isoformat() if hasattr(v, "isoformat") else v      # noqa: E731
    return {**rep, "start": iso(rep["start"]), "end": iso(rep["end"]),
            "rows": [{**r, "first_seen": iso(r["first_seen"]), "last_seen": iso(r["last_seen"]), "verdict_at": iso(r["verdict_at"]),
                      "verdict_th": VERDICTS.get(r["verdict"] or "", ""), "status_th": STATUS_TH.get(r["status"], r["status"])}
                     for r in rep["rows"]]}


def _d(v):
    return f"{v.day}/{v.month}/{v.year + 543}" if v else ""


def _pct(v):
    return "—" if v is None else f"{v}%"


def to_xlsx(rep):
    """Excel 2 แผ่น: สรุปตามกฎ + รายการทุกประเด็น (มีชื่อผู้ป่วย — route จำกัดเฉพาะแพทย์)"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    S = rep["summary"]
    wb = Workbook()
    ws = wb.active
    ws.title = "สรุปตามกฎ"
    bold, head = Font(name="Arial", bold=True), PatternFill("solid", fgColor="1F4E78")
    ws.append([f"หมอเงา — รายงานประจำเดือน {rep['month_th']} · คลินิกระนอง รักษ์ไต"])
    ws["A1"].font = Font(name="Arial", bold=True, size=13)
    ws.append([f"ประเด็นทั้งหมด {S['total']} · ผู้ป่วย {S['patients']} ราย · ให้คะแนนแล้ว {S['overall']['rated']} · ยังไม่ให้คะแนน {S['unrated']} · "
               f"ความแม่นยำ {_pct(S['overall']['accuracy_pct'])} · มีประโยชน์ {_pct(S['overall']['useful_pct'])}"])
    ws.append(["ความแม่นยำ = (ถูกและมีประโยชน์ + ถูกแต่รู้แล้ว) ÷ ที่ให้คะแนนแล้ว · ประเด็นที่ยังไม่ให้คะแนนไม่ถูกนับ"])
    ws.append([])
    hdr = ["กฎ", "รหัสกฎ", "จำนวนประเด็น", "ให้คะแนนแล้ว", "ถูก-มีประโยชน์", "ถูก-รู้แล้ว", "ไม่ถูก", "ความแม่นยำ %", "มีประโยชน์ %", "เหตุผลที่ไม่ถูก (ตัวอย่าง)"]
    ws.append(hdr)
    for c in ws[5]:
        c.font, c.fill, c.alignment = Font(name="Arial", bold=True, color="FFFFFF"), head, Alignment(horizontal="center", wrap_text=True)
    for r in S["rules"]:
        ws.append([r["rule_th"], r["rule"], r["n"], r["rated"], r["useful"], r["known"], r["wrong"], r["accuracy_pct"], r["useful_pct"],
                   " | ".join(r["wrong_notes"])])
    for col, w in zip("ABCDEFGHIJ", (34, 18, 12, 12, 13, 12, 9, 13, 13, 60)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A6"
    w2 = wb.create_sheet("รายการประเด็น")
    hdr2 = ["HN", "ชื่อผู้ป่วย", "กฎ", "ระดับ", "ประเด็น", "พบครั้งแรก", "พบล่าสุด", "ส่ง LINE (ครั้ง)", "สถานะ", "รับทราบโดย",
            "ผลประเมิน", "ประเมินโดย", "เหตุผล / หมายเหตุ"]
    w2.append(hdr2)
    for c in w2[1]:
        c.font, c.fill, c.alignment = Font(name="Arial", bold=True, color="FFFFFF"), head, Alignment(horizontal="center", wrap_text=True)
    red, green = Font(name="Arial", bold=True, color="B91C1C"), Font(name="Arial", bold=True, color="15803D")
    for r in rep["rows"]:
        w2.append([r["hn"], r["name"], r["rule_th"], SEV_TH.get(r["severity"], r["severity"]), r["text"], _d(r["first_seen"]), _d(r["last_seen"]),
                   r["push_count"], STATUS_TH.get(r["status"], r["status"]), r["ack_by"], VERDICTS.get(r["verdict"] or "", ""),
                   r["verdict_by"], r["note"]])
        cell = w2.cell(w2.max_row, 11)
        cell.font = red if r["verdict"] == "wrong" else (green if r["verdict"] else bold)
        w2.cell(w2.max_row, 1).number_format = "@"
        w2.cell(w2.max_row, 5).alignment = Alignment(wrap_text=True, vertical="top")
    for col, w in zip("ABCDEFGHIJKLM", (10, 26, 30, 8, 62, 12, 12, 9, 16, 16, 20, 16, 40)):
        w2.column_dimensions[col].width = w
    w2.freeze_panes = "C2"
    if rep["rows"]:
        w2.auto_filter.ref = f"A1:M{len(rep['rows']) + 1}"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _esc(s):
    return str(s if s is not None else "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def to_pdf(rep, printed_by=""):
    """PDF สำหรับพิมพ์: สรุป + ตารางตามกฎ + กฎที่ควรทบทวน + รายการประเด็นทุกข้อ (มีชื่อผู้ป่วย — route จำกัดเฉพาะแพทย์)"""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from .daily_records import _styles, register_fonts
    register_fonts()
    st = _styles()
    S = rep["summary"]
    O = S["overall"]
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm, topMargin=10 * mm, bottomMargin=10 * mm,
                            title=f"Shadow Doctor report {rep['month']}")
    P = lambda t, s="cell": Paragraph(_esc(t), st[s])      # noqa: E731
    grid = [("GRID", (0, 0), (-1, -1), 0.3, colors.lightgrey), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F4E78")),
            ("VALIGN", (0, 0), (-1, -1), "TOP")]
    hd = lambda cells: [Paragraph(f"<font color='white'><b>{_esc(c)}</b></font>", st["cell"]) for c in cells]      # noqa: E731
    el = [Paragraph(f"หมอเงา — รายงานประจำเดือน {_esc(rep['month_th'])}", st["h1"]),
          Paragraph(f"คลินิกระนอง รักษ์ไต · ช่วง {_d(rep['start'])} – {_d(rep['end'])} · เอกสารมีข้อมูลผู้ป่วย ใช้ภายในเท่านั้น"
                    + (f" · พิมพ์โดย {_esc(printed_by)}" if printed_by else ""), st["muted"]),
          Spacer(1, 4)]
    bs, bv = S["by_status"], S["by_severity"]
    box = [hd(["ประเด็นทั้งหมด", "ผู้ป่วย", "ระดับ สูง / กลาง / ต่ำ", "ยังไม่รับทราบ / รับทราบ / ปิด / หายเอง", "ให้คะแนนแล้ว / ยังไม่ให้",
               "ความแม่นยำ", "มีประโยชน์", f"ค้างเกิน {S['stale_days']} วัน"]),
           [P(S["total"]), P(S["patients"]), P(f"{bv['high']} / {bv['med']} / {bv['low']}"),
            P(f"{bs['open']} / {bs['ack']} / {bs['dismissed']} / {bs['resolved']}"), P(f"{O['rated']} / {S['unrated']}"),
            P(_pct(O["accuracy_pct"])), P(_pct(O["useful_pct"])), P(S["stale_open"])]]
    t = Table(box, colWidths=[28 * mm, 18 * mm, 36 * mm, 62 * mm, 40 * mm, 26 * mm, 26 * mm, 30 * mm])
    t.setStyle(TableStyle(grid))
    el += [t, Paragraph("ความแม่นยำ = (ถูกและมีประโยชน์ + ถูกแต่รู้แล้ว) ÷ ที่ให้คะแนนแล้ว · มีประโยชน์ = ถูกและมีประโยชน์ ÷ ที่ให้คะแนนแล้ว · "
                        "ประเด็นที่ยังไม่ให้คะแนนไม่ถูกนับ · ข้อสังเกตของระบบ ไม่ใช่คำสั่งรักษา", st["small"])]
    if not O["rated"]:
        el.append(Paragraph("ยังไม่มีประเด็นที่ให้คะแนนในเดือนนี้ — จึงยังไม่มีตัวเลขความแม่นยำ", st["base"]))
    el.append(Paragraph("สรุปตามกฎ", st["h2"]))
    data = [hd(["กฎ", "ประเด็น", "ให้คะแนน", "ถูก-มีประโยชน์", "ถูก-รู้แล้ว", "ไม่ถูก", "แม่นยำ", "มีประโยชน์"])]
    for r in S["rules"]:
        data.append([P(r["rule_th"]), P(r["n"]), P(r["rated"]), P(r["useful"]), P(r["known"]), P(r["wrong"]), P(_pct(r["accuracy_pct"])), P(_pct(r["useful_pct"]))])
    if len(data) == 1:
        data.append([P("ไม่มีประเด็นในเดือนนี้")] + [P("")] * 7)
    t = Table(data, colWidths=[86 * mm, 22 * mm, 24 * mm, 34 * mm, 28 * mm, 22 * mm, 24 * mm, 26 * mm], repeatRows=1)
    t.setStyle(TableStyle(grid))
    el.append(t)
    if S["review"]:
        el.append(Paragraph("กฎที่ควรทบทวน (มีประเด็นที่แพทย์ประเมินว่าไม่ถูก — เรียงจากแม่นยำต่ำสุด)", st["h2"]))
        for r in S["review"]:
            el.append(Paragraph(f"• <b>{_esc(r['rule_th'])}</b> — แม่นยำ {_pct(r['accuracy_pct'])} (ไม่ถูก {r['wrong']} จาก {r['rated']} ที่ให้คะแนน)"
                                + (" · เหตุผล: " + _esc(" | ".join(r["wrong_notes"])) if r["wrong_notes"] else ""), st["base"]))
    el.append(Paragraph(f"รายการประเด็น ({len(rep['rows'])} ข้อ)", st["h2"]))
    data = [hd(["ผู้ป่วย (HN)", "กฎ", "ระดับ", "ประเด็น", "พบครั้งแรก", "สถานะ", "ผลประเมิน", "เหตุผล / หมายเหตุ"])]
    for r in rep["rows"]:
        v = VERDICT_SHORT.get(r["verdict"] or "", "")
        data.append([P(f"{r['name']} ({r['hn']})"), P(r["rule_th"]), P(SEV_TH.get(r["severity"], r["severity"])), P(r["text"]), P(_d(r["first_seen"])),
                     P(STATUS_TH.get(r["status"], r["status"])),
                     Paragraph(f"<font color='{'#B91C1C' if r['verdict'] == 'wrong' else '#15803D'}'><b>{_esc(v)}</b></font>" if v else "—", st["cell"]),
                     P(r["note"])])
    if len(data) == 1:
        data.append([P("ไม่มีประเด็นในเดือนนี้")] + [P("")] * 7)
    t = Table(data, colWidths=[46 * mm, 36 * mm, 12 * mm, 84 * mm, 20 * mm, 26 * mm, 24 * mm, 25 * mm], repeatRows=1)
    t.setStyle(TableStyle(grid + [("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F7F9FC")])]))
    el.append(t)
    el.append(Spacer(1, 6))
    el.append(Paragraph("สร้างอัตโนมัติจากข้อมูลในระบบ HD Smart Monitoring — ผลประเมินเป็นของแพทย์ผู้ให้คะแนน ใช้เพื่อปรับปรุงกฎของหมอเงา", st["muted"]))
    doc.build(el)
    return buf.getvalue()
