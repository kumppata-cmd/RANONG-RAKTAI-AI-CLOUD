"""F2: Nurse Shift Handover — สรุปส่งต่อเวรอัตโนมัติ

เมื่อเปลี่ยนเวร → สรุปสถานะทุกเตียง + alerts + vitals ล่าสุด
ส่งผ่าน LINE push ให้พยาบาลเวรถัดไป
"""

import logging
import os
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)


_TH_MONTHS = ["", "ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]


def _thai_now_text(now=None):
    """→ '18:05 น. · 2 ธ.ค. 2569' (เวลาไทย)"""
    t = (now or datetime.now(timezone.utc)).astimezone(timezone.utc) + timedelta(hours=7)
    return f"{t.strftime('%H:%M')} น. · {t.day} {_TH_MONTHS[t.month]} {t.year + 543}"


MAX_ALERT_LINES = 10


def _thai_day_start_utc_naive(now=None):
    """เที่ยงคืนวันนี้ (ไทย) เป็นเวลา UTC แบบ naive — ตรงกับ created_at ที่เก็บใน DB"""
    t = (now or datetime.now(timezone.utc)).astimezone(timezone.utc) + timedelta(hours=7)
    return datetime(t.year, t.month, t.day) - timedelta(hours=7)


def alert_line(a):
    """'⚠️ title — ชื่อ เตียง N' · ถ้าชื่อผู้ป่วยอยู่ใน title แล้ว ไม่ใส่ซ้ำ (2 ธ.ค. 2569)"""
    title = (a.get("title") or "").strip()
    name = (a.get("patient") or "").strip()
    who = "" if (not name or name in title) else f"{name} "
    return f"{title} — {who}เตียง {a.get('bed') if a.get('bed') is not None else '-'}"


def _base_url():
    return (os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("BASE_URL")
            or "https://ranong-raktai-ai-cloud.onrender.com").rstrip("/")


def generate_handover_summary(db_url: str, shift: str = "morning") -> dict:
    """สร้างสรุปส่งต่อเวร

    Returns: {
        "shift": "morning",
        "generated_at": "...",
        "active_beds": [...],
        "completed_beds": [...],
        "pending_alerts": [...],
        "notes": "...",
        "line_message": "..." (formatted for LINE push)
    }
    """
    if not db_url:
        return {"error": "No database", "active_beds": [], "line_message": ""}

    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        result = {
            "shift": shift,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "active_beds": [],
            "completed_beds": [],
            "pending_alerts": [],
        }

        # Active sessions
        with conn.cursor() as cur:
            cur.execute("""
                SELECT s.bed_number, p.patient_name, p.hn, s.status,
                       s.started_at, s.uf_goal, s.id,
                       (SELECT sbp||'/'||dbp FROM hd_vital_signs
                        WHERE session_id=s.id AND sbp>0
                        ORDER BY recorded_at DESC LIMIT 1) as last_bp,
                       (SELECT heart_rate FROM hd_vital_signs
                        WHERE session_id=s.id AND heart_rate>0
                        ORDER BY recorded_at DESC LIMIT 1) as last_hr,
                       p.dry_weight
                FROM hd_sessions s
                JOIN hd_patient_mapping p ON p.id = s.patient_id
                WHERE s.status = 'in_progress'
                ORDER BY s.bed_number
            """)
            for r in cur.fetchall():
                elapsed = ""
                if r[4]:
                    mins = (datetime.now(timezone.utc) - r[4].replace(
                        tzinfo=timezone.utc)).total_seconds() / 60
                    elapsed = f"{int(mins//60)}:{int(mins%60):02d}"
                item = {
                    "bed": r[0], "name": r[1], "hn": r[2],
                    "elapsed": elapsed, "uf_goal": r[5],
                    "last_bp": r[7] or "-", "last_hr": r[8] or "-",
                }
                # UF Watch (สรุปเวรบอกว่าเตียงไหน UF ช้า/ยังไม่บันทึก/อัตราเกิน)
                try:
                    from .uf_watch import evaluate, latest_record, latest_adjustment
                    rem, at = latest_record(cur, r[6])
                    tgt, ext = latest_adjustment(cur, r[6])
                    item["uf"] = evaluate(r[5], rem, r[4], 4.0, r[9], at, target=tgt, extend_min=ext)
                except Exception:
                    item["uf"] = None
                result["active_beds"].append(item)

        # Completed today
        with conn.cursor() as cur:
            cur.execute("""
                SELECT s.bed_number, p.patient_name, p.hn,
                       s.actual_uf, s.notes
                FROM hd_sessions s
                JOIN hd_patient_mapping p ON p.id = s.patient_id
                WHERE s.status = 'completed'
                  AND s.ended_at > NOW() - INTERVAL '12 hours'
                ORDER BY s.ended_at DESC
            """)
            for r in cur.fetchall():
                result["completed_beds"].append({
                    "bed": r[0], "name": r[1], "hn": r[2],
                    "actual_uf": r[3], "notes": r[4] or "",
                })

        # Unacknowledged alerts — 2 ธ.ค. 2569 (แพทย์อนุมัติ): แยก "วันนี้" (รายละเอียดครบ) กับ "ค้างจากวันก่อน" (จำนวน + ลิงก์)
        #   เดิมรวมทุกวัน LIMIT 10 → ตัวเลขปนของเก่า เวรถัดไปไม่รู้ว่าอันไหนเป็นงานวันนี้ · ไม่ซ่อนอะไร
        day_start = _thai_day_start_utc_naive()
        with conn.cursor() as cur:
            cur.execute("""
                SELECT a.severity::text, a.title, p.patient_name, s.bed_number
                FROM hd_clinical_alerts a
                JOIN hd_sessions s ON s.id = a.session_id
                JOIN hd_patient_mapping p ON p.id = s.patient_id
                WHERE a.acknowledged = FALSE AND a.created_at >= %s
                ORDER BY CASE a.severity::text WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END, a.created_at DESC
            """, (day_start,))
            for r in cur.fetchall():
                result["pending_alerts"].append({
                    "severity": r[0], "title": r[1],
                    "patient": r[2], "bed": r[3],
                })
            cur.execute("SELECT COUNT(*) FROM hd_clinical_alerts WHERE acknowledged = FALSE AND created_at < %s", (day_start,))
            result["older_unacked"] = int(cur.fetchone()[0] or 0)

        conn.close()

        # Build LINE message
        shift_names = {"morning": "เช้า", "afternoon": "บ่าย", "evening": "ค่ำ"}
        msg_lines = [
            f"📋 สรุปส่งต่อเวร{shift_names.get(shift, shift)}",
            # 2 ธ.ค. 2569: เดิมแสดงเวลา UTC (18:05 ไทย ขึ้นเป็น "11:05 UTC") → เวลาไทย
            f"⏰ {_thai_now_text()}",
            "",
        ]

        if result["active_beds"]:
            msg_lines.append(f"🟢 กำลังฟอก {len(result['active_beds'])} เตียง:")
            for b in result["active_beds"]:
                msg_lines.append(
                    f"  เตียง {b['bed']}: {b['name']} ({b['hn']})"
                    f" BP {b['last_bp']} HR {b['last_hr']}"
                    f" ⏱{b['elapsed']}"
                )
        else:
            msg_lines.append("🟢 ไม่มีเตียงกำลังฟอก")

        try:
            from .uf_watch import handover_lines
            _wf = False
            try:        # 8 ธ.ค. 2569: ⚙️ uf_watch_worst_first (ค่าเริ่ม off) — อ่านไม่ได้ = แบบเดิม
                import psycopg2 as _pg_wf
                _c_wf = _pg_wf.connect(db_url, connect_timeout=5)
                try:
                    with _c_wf.cursor() as _cur_wf:
                        _cur_wf.execute("SELECT value FROM hd_settings WHERE key = 'uf_watch_worst_first'")
                        _r_wf = _cur_wf.fetchone()
                        _wf = bool(_r_wf) and str(_r_wf[0] or "").strip().lower() == "on"
                finally:
                    _c_wf.close()
            except Exception:  # noqa: BLE001
                _wf = False
            uf_lines = handover_lines(result["active_beds"], worst_first=_wf) if _wf else handover_lines(result["active_beds"])
            if uf_lines:
                msg_lines.append("")
                msg_lines.extend(uf_lines)
        except Exception:
            pass

        if result["completed_beds"]:
            msg_lines.append(f"\n✅ เสร็จแล้ว {len(result['completed_beds'])} เตียง")

        if result["pending_alerts"]:
            pa = result["pending_alerts"]
            msg_lines.append(f"\n🚨 วันนี้ยังไม่ ack: {len(pa)} รายการ")
            for a in pa[:MAX_ALERT_LINES]:
                emoji = "🔴" if a["severity"] == "critical" else "⚠️"
                msg_lines.append(f"  {emoji} {alert_line(a)}")
            if len(pa) > MAX_ALERT_LINES:
                msg_lines.append(f"  …และอีก {len(pa) - MAX_ALERT_LINES} รายการ")
        if result.get("older_unacked"):
            msg_lines.append(f"\n🗂 ค้างจากวันก่อน: {result['older_unacked']} รายการ → {_base_url()}/hd/alerts")

        result["line_message"] = "\n".join(msg_lines)
        return result

    except Exception as e:
        logger.error("handover summary error: %s", e)
        return {"error": str(e), "active_beds": [], "line_message": f"❌ Error: {e}"}
