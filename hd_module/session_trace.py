"""🧭 ตามรอยรอบฟอก (1 ธ.ค. 2569, แพทย์อนุมัติ "ง")

คำถามที่ตอบ: ค่าแต่ละตัวในรอบนี้ "มาจากทางไหน ใครบันทึก เมื่อไร" และ "ไปถึงปลายทางไหนแล้ว"
(ทะเบียนประจำวัน · PDF รายรอบ · สำเนา HD-Records 22:30 · M&M · สรุปถึงผู้ป่วย · Alert → LINE)

อ่านอย่างเดียว ไม่แก้ข้อมูล · ใช้คอลัมน์ source ที่ record_core ใส่ (แถวเก่าก่อน 1 ธ.ค. = "ไม่ระบุ")"""
import json
import logging
from datetime import timedelta

logger = logging.getLogger(__name__)

SOURCE_TH = {
    "pre_hd": "ฟอร์ม Pre-HD", "post_hd": "ฟอร์ม Post-HD", "intra_record": "บันทึกระหว่างฟอก", "vital_modal": "ปุ่ม Vital/UF หน้ารอบ",
    "sheet": "HD Monitoring Sheet", "quick": "Quick BP (แดชบอร์ด)", "magic_camera": "📷 Magic Camera", "voice": "🎤 พูดค่า",
    "machine": "เครื่องฟอก", "import": "นำเข้า", None: "ไม่ระบุ (ก่อน 1 ธ.ค.)", "": "ไม่ระบุ (ก่อน 1 ธ.ค.)", "unknown": "ไม่ระบุ",
}
PHASE_TH = {"pre": "ก่อนฟอก", "intra": "ระหว่างฟอก", "post": "หลังฟอก"}


def _t(ts):
    """UTC naive → 'HH:MM' ไทย"""
    if not ts:
        return ""
    try:
        return (ts + timedelta(hours=7)).strftime("%d/%m %H:%M")
    except Exception:
        return str(ts)


def _users(cur, ids):
    ids = [i for i in set(ids) if i]
    if not ids:
        return {}
    try:
        cur.execute("SAVEPOINT st_u")
        cur.execute("SELECT id, COALESCE(full_name, username) FROM hd_users WHERE id = ANY(%s::int[])", (ids,))
        out = {r[0]: r[1] for r in cur.fetchall()}
        cur.execute("RELEASE SAVEPOINT st_u")
        return out
    except Exception:
        cur.execute("ROLLBACK TO SAVEPOINT st_u")
        return {}


def _q(cur, name, sql, params):
    try:
        cur.execute(f"SAVEPOINT st_{name}")
        cur.execute(sql, params)
        rows = cur.fetchall()
        cur.execute(f"RELEASE SAVEPOINT st_{name}")
        return rows
    except Exception as e:
        cur.execute(f"ROLLBACK TO SAVEPOINT st_{name}")
        logger.info("session_trace %s: %s", name, type(e).__name__)
        return []


def build(conn, session_id, storage=None):
    """→ dict {session, events[], destinations[], counts} · ไม่ raise"""
    with conn.cursor() as cur:
        cur.execute("""SELECT s.id, s.patient_id, p.hn, p.patient_name, s.session_date, s.shift, s.bed_number, s.status,
                              s.started_at, s.ended_at, s.created_at, s.updated_at, s.nurse_id, s.uf_goal, s.actual_uf,
                              s.pre_weight, s.post_weight, s.bed_released_at, s.released_by
                       FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id WHERE s.id = %s""", (session_id,))
        r = cur.fetchone()
        if not r:
            return None
        sess = {"id": r[0], "patient_id": r[1], "hn": r[2], "name": r[3], "date": r[4].isoformat() if r[4] else "", "shift": r[5],
                "bed": r[6], "status": r[7], "started": _t(r[8]), "ended": _t(r[9]), "created": _t(r[10]), "updated": _t(r[11]),
                "nurse_id": r[12], "uf_goal": r[13], "actual_uf": float(r[14]) if r[14] is not None else None,
                "pre_weight": float(r[15]) if r[15] is not None else None, "post_weight": float(r[16]) if r[16] is not None else None,
                "bed_released": _t(r[17]), "released_by": r[18]}
        events, uids = [], [sess["nurse_id"]]
        vit = _q(cur, "v", """SELECT id, phase, recorded_at, sbp, dbp, heart_rate, spo2, temperature, nurse_id, created_at,
                                     COALESCE(source, '') FROM hd_vital_signs WHERE session_id = %s ORDER BY recorded_at""", (session_id,))
        if not vit:   # ก่อน boot-fix (ไม่มีคอลัมน์ source)
            vit = [tuple(x) + ("",) for x in _q(cur, "v2", """SELECT id, phase, recorded_at, sbp, dbp, heart_rate, spo2, temperature, nurse_id, created_at
                                                              FROM hd_vital_signs WHERE session_id = %s ORDER BY recorded_at""", (session_id,))]
        for v in vit:
            uids.append(v[8])
            events.append({"kind": "vital", "id": v[0], "at": _t(v[2]), "ts": v[2].isoformat() if v[2] else "", "phase": PHASE_TH.get(v[1], v[1]),
                           "text": f"BP {v[3] or '-'}/{v[4] or '-'} HR {v[5] or '-'}" + (f" SpO2 {v[6]}" if v[6] else "") + (f" T {v[7]}" if v[7] else ""),
                           "source": SOURCE_TH.get(v[10], v[10]), "source_key": v[10], "by": v[8], "saved": _t(v[9]),
                           "late": bool(v[9] and v[2] and (v[9] - v[2]) > timedelta(minutes=10))})
        ufs = _q(cur, "u", """SELECT id, slot_time, recorded_at, uf_removed, uf_rate, uf_remaining, nurse_id, created_at, notes,
                                     COALESCE(source, '') FROM hd_uf_records WHERE session_id = %s ORDER BY recorded_at""", (session_id,))
        if not ufs:
            ufs = [tuple(x) + ("",) for x in _q(cur, "u2", """SELECT id, slot_time, recorded_at, uf_removed, uf_rate, uf_remaining, nurse_id, created_at, notes
                                                              FROM hd_uf_records WHERE session_id = %s ORDER BY recorded_at""", (session_id,))]
        for u in ufs:
            uids.append(u[6])
            src = u[9] or ("sheet" if (u[8] or "").startswith("sheet") else "")
            events.append({"kind": "uf", "id": u[0], "at": _t(u[2]), "ts": u[2].isoformat() if u[2] else "", "phase": f"ช่อง {u[1]}" if u[1] else "",
                           "text": f"UF {int(u[3]) if u[3] is not None else '-'} mL" + (f" · อัตรา {int(u[4])}" if u[4] else "") + (f" · เหลือ {int(u[5])}" if u[5] is not None else ""),
                           "source": SOURCE_TH.get(src, src), "source_key": src, "by": u[6], "saved": _t(u[7]), "late": False})
        fs = _q(cur, "f", """SELECT id, slot_time, recorded_at, nurse_id, sbp, dbp, pr, bfr, vp, tmp, total_uf, vital_id
                                    FROM hd_flowsheet WHERE session_id = %s ORDER BY slot_time""", (session_id,))
        if not fs:
            fs = [tuple(x) + (None,) for x in _q(cur, "f2", """SELECT id, slot_time, recorded_at, nurse_id, sbp, dbp, pr, bfr, vp, tmp, total_uf
                                                            FROM hd_flowsheet WHERE session_id = %s ORDER BY slot_time""", (session_id,))]
        for f in fs:
            uids.append(f[3])
            parts = [x for x in (f"BP {f[4]}/{f[5]}" if f[4] else "", f"PR {f[6]}" if f[6] else "", f"BFR {f[7]}" if f[7] else "",
                                 f"VP {f[8]}" if f[8] else "", f"TMP {f[9]}" if f[9] else "", f"UF {int(f[10])}" if f[10] else "") if x]
            events.append({"kind": "sheet", "id": f[0], "at": _t(f[2]), "ts": f[2].isoformat() if f[2] else "", "phase": f"ช่อง {f[1]}",
                           "text": " · ".join(parts) or "(ว่าง)", "source": "HD Monitoring Sheet", "source_key": "sheet", "by": f[3], "saved": _t(f[2]),
                           "link": f"vital #{f[11]}" if f[11] else "", "late": False})
        al = _q(cur, "a", """SELECT id, alert_type, severity, title, created_at, is_acknowledged, acknowledged_at, physician_order, order_by, order_at
                                    FROM hd_clinical_alerts WHERE session_id = %s ORDER BY created_at""", (session_id,))
        for x in al:
            events.append({"kind": "alert", "id": x[0], "at": _t(x[4]), "ts": x[4].isoformat() if x[4] else "", "phase": x[2] or "",
                           "text": f"{x[3] or x[1]}" + (" · รับทราบ " + _t(x[6]) if x[5] else " · ยังไม่รับทราบ")
                                   + (f" · คำสั่งแพทย์: {x[7][:60]}" if x[7] else ""),
                           "source": "กฎ alert อัตโนมัติ", "source_key": "alert", "by": None, "saved": _t(x[4]), "late": False})
        au = _q(cur, "l", """SELECT id, user_id, action, resource_type, resource_id, new_values, created_at FROM hd_audit_logs
                                    WHERE (resource_type IN ('session', 'hd_session') AND resource_id = %s)
                                       OR (new_values LIKE %s) ORDER BY created_at DESC LIMIT 200""",
               (session_id, f'%"session_id": {session_id}%'))
        for x in au:
            uids.append(x[1])
            try:
                nv = json.loads(x[5]) if x[5] else {}
            except Exception:
                nv = {}
            keys = [k for k in nv.keys() if k != "session_id"][:6]
            events.append({"kind": "audit", "id": x[0], "at": _t(x[6]), "ts": x[6].isoformat() if x[6] else "", "phase": "",
                           "text": f"{x[2]}" + (f" ({', '.join(keys)})" if keys else ""), "source": "บันทึกการแก้ไข", "source_key": "audit",
                           "by": x[1], "saved": _t(x[6]), "late": False})
        names = _users(cur, uids)
        for e in events:
            e["by_name"] = names.get(e.get("by"), "") if e.get("by") else ("ระบบ" if e["kind"] in ("alert",) else "")
        events.sort(key=lambda e: e["ts"] or "")
        # ── ปลายทาง ──
        dest = []
        d = sess["date"]
        dest.append({"name": "📒 ทะเบียนประจำวัน", "ok": True, "note": f"วันที่ {d}", "url": f"/hd/daily?date={d}"})
        dest.append({"name": "📄 PDF รายรอบ", "ok": True, "note": "สร้างสดจากข้อมูลปัจจุบัน", "url": f"/hd/api/v1/sessions/{session_id}/record.pdf"})
        copied = None
        if storage is not None and sess["status"] in ("completed", "cancelled"):
            try:
                from .daily_records import record_folder, session_filename
                from datetime import date as _date
                day = _date.fromisoformat(d)
                path = f"{record_folder(day)}/sessions/{session_filename(sess['hn'], sess['name'], sess['bed'], sess['shift'])}"
                copied = bool(storage.get(path))
                dest.append({"name": "☁️ สำเนา HD-Records 22:30 (GCS + Drive)", "ok": copied,
                             "note": "มีไฟล์ใน GCS แล้ว" if copied else "ยังไม่มี — งาน 22:30 ของวันนั้น หรือกด 📦 ส่งสำเนาวันนี้ในทะเบียน"})
            except Exception as e:
                dest.append({"name": "☁️ สำเนา HD-Records 22:30", "ok": None, "note": f"ตรวจไม่ได้ ({type(e).__name__})"})
        else:
            dest.append({"name": "☁️ สำเนา HD-Records 22:30", "ok": None, "note": "ส่งหลังปิดรอบ (งาน 22:30)"})
        mm = _q(cur, "m", "SELECT ref, kind, status FROM hd_mm_cases WHERE session_id = %s ORDER BY id", (session_id,))
        dest.append({"name": "🧪 Auto-M&M", "ok": bool(mm) if mm else None,
                     "note": " · ".join(f"#{m[0]} {m[1]} ({m[2]})" for m in mm) if mm else "ไม่มีเหตุการณ์เข้าเกณฑ์ (ปกติ)",
                     "url": "/hd/mm" if mm else ""})
        ps = _q(cur, "p", """SELECT created_at FROM hd_audit_logs WHERE action = 'session.patient_summary_sent'
                                    AND (resource_id = %s OR new_values LIKE %s) ORDER BY created_at DESC LIMIT 1""", (session_id, f'%"session_id": {session_id}%'))
        dest.append({"name": "📱 สรุปหลังฟอกถึงผู้ป่วย (LINE)", "ok": bool(ps) if ps else None,
                     "note": f"ส่งแล้ว {_t(ps[0][0])}" if ps else ("ยังไม่พบบันทึกการส่ง (ส่งอัตโนมัติเมื่อปิดรอบ ถ้าผู้ป่วยผูก LINE)" if sess["status"] == "completed" else "ส่งเมื่อปิดรอบ")})
        n_alert = len(al)
        n_crit = sum(1 for x in al if (x[2] or "") == "critical")
        dest.append({"name": "🚨 Alert → LINE แพทย์", "ok": True if n_alert else None,
                     "note": f"{n_alert} รายการ (วิกฤต {n_crit}) · ยังไม่รับทราบ {sum(1 for x in al if not x[5])}" if n_alert else "ไม่มี alert ในรอบนี้"})
        counts = {"vital": len(vit), "uf": len(ufs), "sheet": len(fs), "alert": n_alert, "audit": len(au),
                  "no_source": sum(1 for v in vit if not v[10]) + sum(1 for u in ufs if not u[9])}
        by_src = {}
        for e in events:
            if e["kind"] in ("vital", "uf"):
                by_src[e["source"]] = by_src.get(e["source"], 0) + 1
        return {"session": sess, "events": events, "destinations": dest, "counts": counts, "by_source": by_src}
