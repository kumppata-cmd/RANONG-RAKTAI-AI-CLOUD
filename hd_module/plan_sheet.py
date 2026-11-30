"""🖨 ใบสรุปแผนการรักษาประจำวัน — Autopilot ที่แพทย์อนุมัติ (30 พ.ย. 2569, ปรับปรุงหน้า Autopilot เดิม)

รวมการตัดสินใจของแพทย์ในวันนั้นจาก 3 ทาง (ESA/เหล็ก · Lab→Order · Dry Weight) เป็นกระดาษ 1–2 หน้า
ให้พยาบาลใช้ติ๊ก "ให้แล้ว" หน้าห้องฟอก และเก็บเข้าแฟ้ม · อ่านอย่างเดียว ไม่แก้ข้อมูล
เวลาในฐานข้อมูลเป็น UTC (naive) → เทียบวันไทยด้วย +7 ชม.
"""
from __future__ import annotations

import io
import logging
from datetime import date, datetime, timedelta

logger = logging.getLogger(__name__)

SHIFT_TH = {"morning": "เช้า", "afternoon": "บ่าย", "evening": "ค่ำ"}
SHIFT_ORDER = {"morning": 0, "afternoon": 1, "evening": 2}
ESA_ACT = {"increase": "⬆ เพิ่ม ESA", "decrease": "⬇ ลด ESA", "hold": "⏸ งด ESA ชั่วคราว", "resume": "▶ กลับมาให้ ESA",
           "review": "ทบทวน ESA", "iron": "💉 ให้เหล็ก IV ก่อน (ESA คงเดิม)"}
LAB_DOMAIN = {"iron": "เหล็ก", "mbd": "Ca/P/PTH", "vitd": "วิตามินดี", "hbv": "HBV", "hcv": "HCV"}


def _q(cur, sql, params=()):
    try:
        cur.execute("SAVEPOINT plan")
        cur.execute(sql, params)
        rows = cur.fetchall()
        cur.execute("RELEASE SAVEPOINT plan")
        return rows
    except Exception as e:  # noqa: BLE001
        try:
            cur.execute("ROLLBACK TO SAVEPOINT plan")
        except Exception:
            pass
        logger.info("plan_sheet block skipped: %s", type(e).__name__)
        return []


def _thai(ts):
    if not ts:
        return ""
    try:
        return (ts + timedelta(hours=7)).strftime("%H:%M")
    except Exception:
        return str(ts)[:16]


def _s(v):
    return "" if v is None else (f"{v:g}" if isinstance(v, float) else str(v))


def collect(conn, day: date):
    """→ {"date", "items": [...], "counts": {...}} · item: hn, name, shift, schedule, kind, text, hb, by, at, note."""
    items = []
    with conn.cursor() as cur:
        # กะของผู้ป่วย = กะของรอบล่าสุด (ไว้จัดกลุ่มกระดาษ)
        shift_of = {}
        for pid, sh in _q(cur, """SELECT DISTINCT ON (patient_id) patient_id, shift FROM hd_sessions
                                  WHERE shift IS NOT NULL ORDER BY patient_id, session_date DESC, id DESC"""):
            shift_of[pid] = sh
        for r in _q(cur, """SELECT e.patient_id, e.hn, p.patient_name, p.schedule_days, e.action, e.current_dose, e.proposed_dose,
                                   e.hb, e.hb_date, e.decided_by, e.decided_at, e.note
                            FROM hd_esa_proposals e JOIN hd_patient_mapping p ON p.id = e.patient_id
                            WHERE e.status = 'approved' AND (e.decided_at + INTERVAL '7 hours')::date = %s
                            ORDER BY e.decided_at""", (day,)):
            act = r[4]
            if act == "iron":
                text = ESA_ACT["iron"] + (f" — {r[6]}" if r[6] and "protocol" not in str(r[6]) else "")
            elif act == "hold":
                text = f"{ESA_ACT['hold']} (เดิม {r[5] or '-'})"
            else:
                text = f"{ESA_ACT.get(act, act)}: {r[5] or '-'} → {r[6] or '-'}"
            items.append({"pid": r[0], "hn": r[1], "name": r[2], "schedule": r[3] or "", "shift": shift_of.get(r[0]),
                          "kind": "ESA", "text": text, "hb": (f"{float(r[7]):g}" if r[7] is not None else "") + (f" ({r[8].strftime('%d/%m')})" if r[8] else ""),
                          "by": r[9] or "", "at": _thai(r[10]), "note": r[11] or ""})
        for r in _q(cur, """SELECT l.patient_id, l.hn, p.patient_name, p.schedule_days, l.domain, l.action, l.proposed, l.decided_by, l.decided_at, l.note
                            FROM hd_lab_proposals l JOIN hd_patient_mapping p ON p.id = l.patient_id
                            WHERE l.status = 'approved' AND (l.decided_at + INTERVAL '7 hours')::date = %s
                            ORDER BY l.decided_at""", (day,)):
            items.append({"pid": r[0], "hn": r[1], "name": r[2], "schedule": r[3] or "", "shift": shift_of.get(r[0]),
                          "kind": f"Lab→Order ({LAB_DOMAIN.get(r[4], r[4])})", "text": f"{r[6] or r[5]}", "hb": "",
                          "by": r[7] or "", "at": _thai(r[8]), "note": r[9] or ""})
        for r in _q(cur, """SELECT d.patient_id, d.hn, p.patient_name, p.schedule_days, d.current_dw, d.proposed_dw, d.decided_by, d.decided_at, d.note
                            FROM hd_dw_proposals d JOIN hd_patient_mapping p ON p.id = d.patient_id
                            WHERE d.status = 'approved' AND (d.decided_at + INTERVAL '7 hours')::date = %s
                            ORDER BY d.decided_at""", (day,)):
            items.append({"pid": r[0], "hn": r[1], "name": r[2], "schedule": r[3] or "", "shift": shift_of.get(r[0]),
                          "kind": "Dry Weight", "text": f"DW {_s(float(r[4])) if r[4] is not None else '-'} → {_s(float(r[5])) if r[5] is not None else '-'} kg",
                          "hb": "", "by": r[6] or "", "at": _thai(r[7]), "note": r[8] or ""})
    items.sort(key=lambda x: (SHIFT_ORDER.get(x["shift"], 9), str(x["hn"]), x["kind"]))
    counts = {"ESA": sum(1 for i in items if i["kind"] == "ESA" and "เหล็ก" not in i["text"]),
              "iron": sum(1 for i in items if i["kind"] == "ESA" and "เหล็ก" in i["text"]),
              "lab": sum(1 for i in items if i["kind"].startswith("Lab")),
              "dw": sum(1 for i in items if i["kind"] == "Dry Weight"), "total": len(items),
              "patients": len({i["hn"] for i in items})}
    return {"date": day.isoformat(), "items": items, "counts": counts}


_GLYPH = {"→": "->", "⬆": "เพิ่ม", "⬇": "ลด", "⏸": "งด", "▶": "กลับมา", "💉": "", "≥": ">=", "≤": "<=", "☐": "[  ]"}


def _g(x):
    """ฟอนต์ Loma ไม่มีลูกศร/อีโมจิ/กล่องติ๊ก → แทนด้วยข้อความ (ใช้เฉพาะใน PDF; JSON/หน้าเว็บคงเดิม)."""
    t = "" if x is None else str(x)
    for k, v in _GLYPH.items():
        t = t.replace(k, v)
    return t.replace("  ", " ").strip()


def pdf_bytes(P, clinic_name="คลินิกระนอง รักษ์ไต", shift=None):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    from .daily_records import _styles, register_fonts
    register_fonts()
    st = _styles()
    day = date.fromisoformat(P["date"])
    items = [i for i in P["items"] if not shift or shift == "all" or i["shift"] == shift]
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm, topMargin=10 * mm, bottomMargin=10 * mm,
                            title=f"แผนการรักษา Autopilot {P['date']}")
    th_date = f"{day.day}/{day.month}/{day.year + 543}"
    el = [Paragraph(f"แผนการรักษาที่แพทย์อนุมัติ — {th_date}" + (f" · กะ{SHIFT_TH.get(shift, '')}" if shift and shift != "all" else ""), st["h1"]),
          Paragraph(f"{clinic_name} · ESA / เหล็ก IV / Lab->Order / Dry Weight จาก Autopilot · พิมพ์ {(datetime.utcnow() + timedelta(hours=7)).strftime('%d/%m/%Y %H:%M')} · "
                    f"ใช้ติ๊กช่อง \"ให้แล้ว\" เมื่อปฏิบัติในรอบถัดไป", st["muted"]), Spacer(1, 4)]
    c = P["counts"]
    el.append(Paragraph(f"รวม {len(items)} รายการ · ผู้ป่วย {len({i['hn'] for i in items})} คน · ESA {c['ESA']} · เหล็ก IV {c['iron']} · Lab->Order {c['lab']} · DW {c['dw']}", st["base"]))
    el.append(Spacer(1, 4))
    head = ["#", "HN", "ชื่อ-สกุล", "กะ / วันฟอก", "Hb (วันที่)", "คำสั่งที่อนุมัติ", "อนุมัติโดย / เวลา", "หมายเหตุ", "ให้แล้ว"]
    rows = [head]
    for n, i in enumerate(items, 1):
        sched = f"{SHIFT_TH.get(i['shift'], '-')} / {i['schedule'].replace(',', ' ')}" if i["schedule"] or i["shift"] else "-"
        rows.append([str(n), i["hn"], Paragraph(_g(i["name"]), st["cell"]), Paragraph(_g(sched), st["cell"]), _g(i["hb"]),
                     Paragraph(f"<b>{_g(i['kind'])}</b> · {_g(i['text'])}", st["cell"]), Paragraph(f"{_g(i['by'])}<br/>{_g(i['at'])}", st["cell"]),
                     Paragraph(_g(i["note"]), st["cell"]), "[  ]"])
    if len(rows) == 1:
        rows.append(["", "", "ไม่มีรายการที่อนุมัติในวันนี้", "", "", "", "", "", ""])
    t = Table(rows, colWidths=[8 * mm, 18 * mm, 42 * mm, 30 * mm, 22 * mm, 86 * mm, 30 * mm, 24 * mm, 13 * mm], repeatRows=1)
    sty = [("FONTNAME", (0, 0), (-1, -1), "Loma"), ("FONTSIZE", (0, 0), (-1, -1), 8.5), ("LEADING", (0, 0), (-1, -1), 11),
           ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#b8c2cc")), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
           ("FONTNAME", (0, 0), (-1, 0), "Loma-Bold"), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e3ecf4")),
           ("FONTSIZE", (-1, 1), (-1, -1), 10), ("ALIGN", (-1, 0), (-1, -1), "CENTER"), ("ALIGN", (0, 0), (0, -1), "CENTER"),
           ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]
    for r_i in range(2, len(rows), 2):
        sty.append(("BACKGROUND", (0, r_i), (-1, r_i), colors.HexColor("#f6f8fa")))
    t.setStyle(TableStyle(sty))
    el.append(t)
    el.append(Spacer(1, 8))
    el.append(Paragraph("ขนาดยาที่อนุมัติถูกบันทึกในระบบแล้ว (ESA ในทะเบียน · รายการยาถ้าเปิดสะพาน ap_sync_orders) — กระดาษนี้ใช้ยืนยันการปฏิบัติ ไม่ใช่ใบสั่งยาแทนรายการยา · "
                        "พยาบาลผู้ให้ ลงชื่อ: ______________________", st["muted"]))
    doc.build(el)
    return buf.getvalue()
