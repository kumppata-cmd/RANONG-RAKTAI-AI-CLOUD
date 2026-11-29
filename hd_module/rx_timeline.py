"""📜 Prescription Timeline — ใบสั่งฟอกเปลี่ยนเมื่อไร อะไร → อะไร (29 พ.ย. 2569, ปรับปรุงฟีเจอร์เดิม)

แนวคิดจาก "prescription management/history" ของ PDMS ต่างประเทศ: ของเราใบสั่งฟอกจริงอยู่ใน
แต่ละรอบ (hd_sessions: ตัวกรอง/BFR/DFR/ชั่วโมง/heparin/เส้นฟอก/ESA) + ใบสั่งทางการ (hd_prescriptions)
+ DW ที่อนุมัติ (hd_dw_proposals) → สร้าง timeline ของ "การเปลี่ยนแปลง" โดยเทียบรอบต่อรอบ
(ค่าว่าง = ไม่นับว่าเปลี่ยน) · อ่านอย่างเดียว ไม่แก้ข้อมูล · สวิตช์ ⚙️ rx_timeline (ปิด = ไม่มีการ์ด)
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

FIELDS = [  # (คีย์, ป้าย, หน่วย)
    ("dialyzer_type", "ตัวกรอง", ""),
    ("blood_flow_rate", "BFR", " mL/min"),
    ("dialysate_flow_rate", "DFR", " mL/min"),
    ("duration_hours", "เวลาฟอก", " ชม."),
    ("heparin_dose", "Heparin", ""),
    ("access_type", "เส้นฟอก", ""),
    ("esa", "ESA", ""),
]


def _s(v):
    if v is None:
        return None
    if isinstance(v, float):
        return f"{v:g}"
    return str(v).strip() or None


def _hours(started, ended):
    try:
        if started and ended:
            h = (ended - started).total_seconds() / 3600.0
            if 0.5 <= h <= 8:
                return round(h * 2) / 2
    except Exception:
        pass
    return None


def _q(cur, sql, params=()):
    try:
        cur.execute("SAVEPOINT rxtl")
        cur.execute(sql, params)
        rows = cur.fetchall()
        cur.execute("RELEASE SAVEPOINT rxtl")
        return rows
    except Exception as e:  # noqa: BLE001
        try:
            cur.execute("ROLLBACK TO SAVEPOINT rxtl")
        except Exception:
            pass
        logger.info("rx_timeline block skipped: %s", type(e).__name__)
        return []


def build(conn, hn, limit=150):
    """→ {hn, sessions, current:{field:value}, changes:[{date, field, label, from, to, source}], formal:[…]}."""
    with conn.cursor() as cur:
        r = _q(cur, "SELECT id FROM hd_patient_mapping WHERE hn = %s", (hn,))
        if not r:
            return None
        pid = r[0][0]
        rows = _q(cur, """SELECT session_date, dialyzer_type, blood_flow_rate, dialysate_flow_rate, started_at, ended_at,
                                 heparin_dose, access_type, esa_drug_given, esa_dose_given, esa_given
                          FROM hd_sessions WHERE patient_id = %s AND status = 'completed'
                          ORDER BY session_date DESC, id DESC LIMIT %s""", (pid, limit))
        rows = list(reversed(rows))
        changes, cur_vals = [], {}
        for row in rows:
            d = row[0]
            esa = None
            if row[10] and (row[8] or row[9]):
                esa = f"{row[8] or ''} {row[9] or ''}".strip()
            vals = {"dialyzer_type": _s(row[1]), "blood_flow_rate": _s(row[2]), "dialysate_flow_rate": _s(row[3]),
                    "duration_hours": _s(_hours(row[4], row[5])), "heparin_dose": _s(row[6]),
                    "access_type": _s(row[7]), "esa": esa}
            for k, label, unit in FIELDS:
                v = vals.get(k)
                if v is None:
                    continue
                if k in cur_vals and cur_vals[k] != v:
                    changes.append({"date": d.isoformat() if hasattr(d, "isoformat") else str(d), "field": k, "label": label,
                                    "from": cur_vals[k] + unit, "to": v + unit, "source": "รอบฟอก"})
                cur_vals[k] = v
        # DW ที่อนุมัติผ่าน Autopilot
        for r2 in _q(cur, """SELECT decided_at, current_dw, proposed_dw FROM hd_dw_proposals
                              WHERE patient_id = %s AND status = 'approved' AND decided_at IS NOT NULL
                              ORDER BY decided_at DESC LIMIT 30""", (pid,)):
            changes.append({"date": r2[0].date().isoformat() if hasattr(r2[0], "date") else str(r2[0])[:10],
                            "field": "dry_weight", "label": "DW", "from": f"{float(r2[1]):g} kg" if r2[1] is not None else "—",
                            "to": f"{float(r2[2]):g} kg" if r2[2] is not None else "—", "source": "DW Autopilot (อนุมัติ)"})
        # ใบสั่งทางการ (ถ้ามี)
        formal = []
        for r3 in _q(cur, """SELECT effective_date, frequency_per_week, duration_hours, dialyzer_type, blood_flow_rate,
                                    dialysate_flow_rate, heparin_protocol, access_type, dry_weight_target, is_active, notes
                             FROM hd_prescriptions WHERE patient_id = %s ORDER BY effective_date DESC, id DESC LIMIT 20""", (pid,)):
            formal.append({"effective_date": r3[0].isoformat() if hasattr(r3[0], "isoformat") else str(r3[0]),
                           "frequency_per_week": r3[1], "duration_hours": float(r3[2]) if r3[2] is not None else None,
                           "dialyzer_type": r3[3], "blood_flow_rate": r3[4], "dialysate_flow_rate": r3[5],
                           "heparin_protocol": r3[6], "access_type": r3[7],
                           "dry_weight_target": float(r3[8]) if r3[8] is not None else None, "is_active": bool(r3[9]), "notes": r3[10]})
        dw_now = _q(cur, "SELECT dry_weight FROM hd_patient_mapping WHERE id = %s", (pid,))
        if dw_now and dw_now[0][0] is not None:
            cur_vals["dry_weight"] = f"{float(dw_now[0][0]):g}"
    changes.sort(key=lambda c: c["date"], reverse=True)
    stable_since = rows[-1][0].isoformat() if rows and not changes else None
    return {"hn": hn, "sessions": len(rows), "current": cur_vals, "changes": changes[:60], "formal": formal,
            "first_session": rows[0][0].isoformat() if rows else None,
            "last_change": changes[0]["date"] if changes else None, "stable_since": stable_since}
