"""Clinical alert evaluation for vital signs recorded during HD.

Single source of truth used by both the quick "วัด BP" button on the
dashboard and the full vital-signs form on the session page. It only
*detects and notifies* — it never changes UF, drugs or the machine.

Rules (thresholds come from hd_settings where configurable):
    SBP  < severe_sbp (default 90)          → critical  ความดันต่ำวิกฤต
    SBP  drop ≥ sbp_drop (default 20) vs pre-HD → warning  ความดันตก (IDH)
    SBP  drop ≥ 30 vs previous reading       → warning  ความดันตกเร็ว
    SBP  ≥ 200 / ≥ 180                       → critical / warning ความดันสูง
    HR   < 40 or > 140 / < 50 or > 120       → critical / warning
    SpO2 < 88 / < 92                         → critical / warning
    Temp ≥ 39.0 / ≥ 38.0                     → critical / warning ไข้
"""
import logging
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

SEVERITY_ICON = {"critical": "🔴", "warning": "🟡", "info": "🔵"}
DEDUPE_MINUTES = 30          # same alert_type on same session → don't re-insert
_LAST_PUSH = {}              # (session_id, alert_type, severity) → datetime (per process)
PUSH_COOLDOWN_MINUTES = 15


def _i(v):
    try:
        return int(float(v)) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _f(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def evaluate(sbp=None, dbp=None, hr=None, spo2=None, temp=None,
             pre_sbp=None, prev_sbp=None, severe_sbp=90, sbp_drop=20):
    """Return a list of alert dicts for one set of readings (no DB access)."""
    sbp, dbp, hr, spo2 = _i(sbp), _i(dbp), _i(hr), _i(spo2)
    temp = _f(temp)
    severe_sbp = _i(severe_sbp) or 90
    sbp_drop = _i(sbp_drop) or 20
    alerts = []
    bp_txt = f"BP {sbp}/{dbp if dbp is not None else '-'} mmHg" if sbp is not None else ""

    if sbp is not None:
        if sbp < severe_sbp:
            alerts.append({"alert_type": "hypotension", "severity": "critical",
                           "title": f"ความดันต่ำวิกฤต — {bp_txt}",
                           "message": f"SBP {sbp} < {severe_sbp} mmHg (เกณฑ์วิกฤต)"})
        elif pre_sbp and (pre_sbp - sbp) >= sbp_drop:
            alerts.append({"alert_type": "idh", "severity": "warning",
                           "title": f"ความดันตก (IDH) — {bp_txt}",
                           "message": f"SBP ลดลง {pre_sbp - sbp} mmHg จากก่อนฟอก ({pre_sbp} → {sbp})"})
        elif prev_sbp and (prev_sbp - sbp) >= 30:
            alerts.append({"alert_type": "idh", "severity": "warning",
                           "title": f"ความดันตกเร็ว — {bp_txt}",
                           "message": f"SBP ลดลง {prev_sbp - sbp} mmHg จากครั้งก่อน ({prev_sbp} → {sbp})"})
        if sbp >= 200:
            alerts.append({"alert_type": "hypertension", "severity": "critical",
                           "title": f"ความดันสูงวิกฤต — {bp_txt}", "message": f"SBP {sbp} ≥ 200 mmHg"})
        elif sbp >= 180:
            alerts.append({"alert_type": "hypertension", "severity": "warning",
                           "title": f"ความดันสูง — {bp_txt}", "message": f"SBP {sbp} ≥ 180 mmHg"})

    if hr is not None:
        if hr < 40 or hr > 140:
            alerts.append({"alert_type": "heart_rate", "severity": "critical",
                           "title": f"ชีพจรผิดปกติวิกฤต — HR {hr} bpm", "message": f"HR {hr} (เกณฑ์ <40 หรือ >140)"})
        elif hr < 50 or hr > 120:
            alerts.append({"alert_type": "heart_rate", "severity": "warning",
                           "title": f"ชีพจรผิดปกติ — HR {hr} bpm", "message": f"HR {hr} (เกณฑ์ <50 หรือ >120)"})

    if spo2 is not None:
        if spo2 < 88:
            alerts.append({"alert_type": "spo2", "severity": "critical",
                           "title": f"ออกซิเจนต่ำวิกฤต — SpO2 {spo2}%", "message": f"SpO2 {spo2}% < 88%"})
        elif spo2 < 92:
            alerts.append({"alert_type": "spo2", "severity": "warning",
                           "title": f"ออกซิเจนต่ำ — SpO2 {spo2}%", "message": f"SpO2 {spo2}% < 92%"})

    if temp is not None:
        if temp >= 39.0:
            alerts.append({"alert_type": "fever", "severity": "critical",
                           "title": f"ไข้สูง — {temp:.1f} °C", "message": f"อุณหภูมิ {temp:.1f} °C ≥ 39.0"})
        elif temp >= 38.0:
            alerts.append({"alert_type": "fever", "severity": "warning",
                           "title": f"มีไข้ — {temp:.1f} °C", "message": f"อุณหภูมิ {temp:.1f} °C ≥ 38.0"})
    return alerts


def session_context(cur, session_id):
    """Fetch what the evaluator and the LINE message need. Returns dict or None."""
    cur.execute("""
        SELECT s.id, s.bed_number, s.patient_id, p.hn, p.patient_name, s.status
        FROM hd_sessions s LEFT JOIN hd_patient_mapping p ON p.id = s.patient_id
        WHERE s.id = %s
    """, (session_id,))
    r = cur.fetchone()
    if not r:
        return None
    ctx = {"session_id": r[0], "bed": r[1], "patient_id": r[2], "hn": r[3],
           "name": r[4] or "", "status": r[5], "pre_sbp": None, "prev_sbp": None}
    cur.execute("""SELECT sbp FROM hd_vital_signs WHERE session_id = %s AND sbp IS NOT NULL
                   ORDER BY recorded_at ASC LIMIT 1""", (session_id,))
    row = cur.fetchone()
    ctx["pre_sbp"] = row[0] if row else None
    cur.execute("""SELECT sbp FROM hd_vital_signs WHERE session_id = %s AND sbp IS NOT NULL
                   ORDER BY recorded_at DESC LIMIT 1 OFFSET 1""", (session_id,))
    row = cur.fetchone()
    ctx["prev_sbp"] = row[0] if row else None
    return ctx


def store_alerts(cur, session_id, patient_id, alerts, escalate=None):
    """Insert alerts, skipping duplicates of the same type still open (<30 min).

    Returns the alerts that were actually inserted (with their ids).
    """
    inserted = []
    for a in alerts:
        cur.execute("""
            SELECT id, severity, acknowledged FROM hd_clinical_alerts
            WHERE session_id = %s AND alert_type = %s
              AND created_at > NOW() - INTERVAL '%s minutes'
            ORDER BY created_at DESC LIMIT 1
        """, (session_id, a["alert_type"], DEDUPE_MINUTES))
        dup = cur.fetchone()
        if dup:
            # Skip if same or lower severity exists in window, even if acknowledged
            # Only create new if upgrading warning → critical
            if not (dup[1] == "warning" and a["severity"] == "critical"):
                # 10 ธ.ค. 2569 (⚙️ idh_line_level): escalate=None (ค่าเริ่มต้น) = ข้ามเหมือนเดิมทุกประการ
                if not (escalate and escalate(a)):
                    continue
        cur.execute("""
            INSERT INTO hd_clinical_alerts
                (session_id, patient_id, alert_type, severity, title, message, acknowledged)
            VALUES (%s, %s, %s, %s::hd_alert_severity, %s, %s, FALSE)
            RETURNING id
        """, (session_id, patient_id, a["alert_type"], a["severity"], a["title"], a["message"]))
        a = dict(a, id=cur.fetchone()[0])
        inserted.append(a)
    return inserted


# ── 7 ธ.ค. 2569 (แพทย์อนุมัติ · ⚙️ idh_line_once ค่าเริ่ม off = ส่งเหมือนเดิมทุกครั้ง) ──
# 🟡 ความดันตก (IDH) ของรอบเดียวกัน: ส่ง LINE ครั้งแรก 1 ครั้ง + อีก 1 ครั้งเมื่อ SBP ลงต่ำกว่าเกณฑ์ (ค่าเริ่ม 110) เป็นครั้งแรก
# 🔴 วิกฤตและชนิดอื่นส่งเหมือนเดิม · หน้าเว็บแสดงครบทุกรายการเหมือนเดิม (กรองเฉพาะการส่ง LINE)
IDH_LINE_SWITCH = "idh_line_once"
IDH_LINE_SBP_KEY = "idh_line_sbp"
IDH_LINE_SBP_DEFAULT = 110
_SBP_NOW_RE = __import__("re").compile(r"→\s*(\d{2,3})\s*\)")


def idh_line_enabled(get_setting):
    try:
        return str(get_setting(IDH_LINE_SWITCH, "off") or "off").strip().lower() in ("on", "true", "1", "yes")
    except Exception:
        return False


def idh_line_sbp(get_setting):
    try:
        v = _i(get_setting(IDH_LINE_SBP_KEY, "") or "")
    except Exception:
        v = None
    return v if v is not None and 80 <= v <= 160 else IDH_LINE_SBP_DEFAULT


def _sbp_now(message):
    m = _SBP_NOW_RE.search(message or "")
    return int(m.group(1)) if m else None


def line_filter(cur, session_id, alerts, enabled=False, sbp_floor=IDH_LINE_SBP_DEFAULT):
    """→ รายการที่ควรส่ง LINE · สวิตช์ปิด/ผิดพลาด = ส่งทั้งหมดเหมือนเดิม (ผู้เรียกครอบ SAVEPOINT)"""
    if not enabled or not alerts:
        return alerts
    out = []
    for a in alerts:
        if a.get("alert_type") != "idh" or a.get("severity") != "warning" or not a.get("id"):
            out.append(a)
            continue
        cur.execute("""SELECT message FROM hd_clinical_alerts
                       WHERE session_id = %s AND alert_type = 'idh' AND id <> %s""", (session_id, a["id"]))
        prior = [r[0] for r in cur.fetchall()]
        if not prior:
            out.append(a)                                  # ครั้งแรกของรอบ → ส่ง
            continue
        now_sbp = _sbp_now(a.get("message"))
        if now_sbp is None:
            out.append(a)                                  # อ่านค่าไม่ได้ → ส่ง (ไม่เงียบ)
            continue
        if now_sbp < sbp_floor and not any((_sbp_now(m) or 999) < sbp_floor for m in prior):
            out.append(a)                                  # ลงต่ำกว่าเกณฑ์ครั้งแรก → ส่งอีก 1 ครั้ง
    return out


# ── 10 ธ.ค. 2569 (แพทย์อนุมัติ "แบบ A" · ⚙️ idh_line_level ค่าเริ่ม off = เหมือนเดิมทุกอย่าง) ──
# ข้อมูลจริง 1–10 ธ.ค. (505 รอบ): 🟡 ความดันตก 64% SBP ยัง ≥120 · 75% ของรอบที่ถูกเตือนไม่มีเหตุตามมา
# แบบ A: ส่ง LINE 🟡 เฉพาะเมื่อ SBP < L1 (100) หรือ (SBP < L2 (110) และลด ≥ D (30)) — 1 ครั้งต่อรอบ
# ที่เหลือ = "เฝ้าดู": ขึ้นการ์ดเตียง/หน้ารอบฟอกครบเหมือนเดิม ไม่ส่ง LINE · 🔴 วิกฤตและชนิดอื่นส่งเหมือนเดิม
# เปิดแล้วใช้แทน idh_line_once · อ่านตัวเลขไม่ได้/ตัวกรองพัง = ส่ง (ไม่เงียบ)
LEVEL_SWITCH = "idh_line_level"
LEVEL_CFG_KEY = "idh_level_cfg"
LEVEL_DEFAULT = (100, 110, 30)
_PAIR_RE = __import__("re").compile(r"\((\d{2,3})\s*→\s*(\d{2,3})\s*\)")


def level_enabled(get_setting):
    try:
        return str(get_setting(LEVEL_SWITCH, "off") or "off").strip().lower() in ("on", "true", "1", "yes")
    except Exception:
        return False


def level_cfg(get_setting):
    """'100,110,30' → (L1, L2, D) · ค่าผิดรูป/นอกช่วง = ค่าเริ่มต้น"""
    try:
        parts = [_i(x) for x in str(get_setting(LEVEL_CFG_KEY, "") or "").replace("/", ",").split(",")]
        if len(parts) == 3 and None not in parts:
            l1, l2, d = parts
            if 90 <= l1 <= 130 and l1 <= l2 <= 150 and 20 <= d <= 80:
                return (l1, l2, d)
    except Exception:
        pass
    return LEVEL_DEFAULT


def qualifies(now_sbp, drop, cfg=LEVEL_DEFAULT):
    return now_sbp < cfg[0] or (now_sbp < cfg[1] and drop >= cfg[2])


def _msg_qualifies(message, cfg, pre_sbp=None):
    """ข้อความ alert '(ก่อน → ตอนนี้)' → True/False · None = อ่านไม่ได้"""
    m = _PAIR_RE.search(message or "")
    if not m:
        return None
    a, b = int(m.group(1)), int(m.group(2))
    drop = max(a - b, (int(pre_sbp) - b) if pre_sbp else 0)
    return qualifies(b, drop, cfg)


def _is_idh_warning(a):
    return a.get("alert_type") == "idh" and a.get("severity") == "warning"


def _prior_qualified(cur, session_id, cfg, pre_sbp, exclude_id=None):
    cur.execute("""SELECT id, message FROM hd_clinical_alerts
                   WHERE session_id = %s AND alert_type = 'idh'""", (session_id,))
    return any(_msg_qualifies(m, cfg, pre_sbp) for i, m in cur.fetchall() if i != exclude_id)


def level_escalate(cur, session_id, alert, cfg, pre_sbp=None):
    """ใช้กับ store_alerts(escalate=…): 🟡 ที่เพิ่ง 'เข้าเกณฑ์ส่ง' เป็นครั้งแรกของรอบ ต้องไม่ถูกกันซ้ำ 30 นาที
    โดยรายการ 'เฝ้าดู' ก่อนหน้า — ไม่งั้นข้อความสำคัญจะช้าได้ถึง 30 นาที"""
    try:
        if not _is_idh_warning(alert) or not _msg_qualifies(alert.get("message"), cfg, pre_sbp):
            return False
        return not _prior_qualified(cur, session_id, cfg, pre_sbp)
    except Exception:
        return False


def level_filter(cur, session_id, alerts, cfg=LEVEL_DEFAULT, pre_sbp=None):
    """→ รายการที่ควรส่ง LINE ตามแบบ A (รายการอื่นที่ไม่ใช่ 🟡 ความดันตก ผ่านหมด)"""
    out = []
    for a in alerts or []:
        if not _is_idh_warning(a) or not a.get("id"):
            out.append(a)
            continue
        q = _msg_qualifies(a.get("message"), cfg, pre_sbp)
        if q is None:
            out.append(a)                                  # อ่านค่าไม่ได้ → ส่ง
            continue
        if not q:
            continue                                       # เฝ้าดู: หน้าเว็บเท่านั้น
        if _prior_qualified(cur, session_id, cfg, pre_sbp, exclude_id=a["id"]):
            continue                                       # รอบนี้ส่งระดับนี้ไปแล้ว
        a = dict(a)
        try:                                               # บรรทัดบริบท: แนวโน้ม SBP 3 ค่าล่าสุด + HR
            cur.execute("""SELECT sbp, heart_rate FROM hd_vital_signs WHERE session_id = %s AND sbp IS NOT NULL
                           ORDER BY recorded_at DESC, id DESC LIMIT 3""", (session_id,))
            rows = cur.fetchall()
            if len(rows) >= 2:
                a["context"] = "แนวโน้ม SBP " + " → ".join(str(r[0]) for r in reversed(rows)) + \
                               (f" · HR {rows[0][1]}" if rows[0][1] else "")
        except Exception:
            pass
        out.append(a)
    return out


# ── 10 ธ.ค. 2569 (แพทย์อนุมัติ · ⚙️ intra_symptoms ค่าเริ่ม off): พยาบาลติ๊กอาการตอนวัด BP ระหว่างฟอก ──
# มีอาการ + (SBP ลด ≥ เกณฑ์ หรือ SBP < 110) → 🟡 ส่ง LINE "ความดันตกมีอาการ" · อาการธงแดงอย่างเดียว → ส่ง LINE
# อาการอื่นอย่างเดียว (เช่น ตะคริว) → บันทึก + ขึ้นหน้าเว็บ (info) ไม่ส่ง LINE
SYMPTOM_SWITCH = "intra_symptoms"
SYMPTOMS = ("ตะคริว", "หน้ามืด/เวียนหัว", "คลื่นไส้/อาเจียน", "เหงื่อแตก/ตัวเย็น", "แน่นหน้าอก", "ซึม/ตอบสนองช้า")
RED_SYMPTOMS = ("แน่นหน้าอก", "ซึม/ตอบสนองช้า")
SYMPTOM_SBP = 110


def clean_symptoms(items):
    if not isinstance(items, (list, tuple)):
        return []
    seen = []
    for x in items:
        x = str(x or "").strip()
        if x in SYMPTOMS and x not in seen:
            seen.append(x)
    return seen


def symptom_alert(symptoms, sbp=None, dbp=None, pre_sbp=None, sbp_drop=20):
    """→ alert dict (ยังไม่บันทึก) หรือ None เมื่อไม่มีอาการในรายการ"""
    sym = clean_symptoms(symptoms)
    if not sym:
        return None
    sbp, dbp, pre_sbp = _i(sbp), _i(dbp), _i(pre_sbp)
    sbp_drop = _i(sbp_drop) or 20
    txt = ", ".join(sym)
    bp_txt = f"BP {sbp}/{dbp if dbp is not None else '-'} mmHg" if sbp is not None else "ยังไม่มีค่า BP"
    drop = (pre_sbp - sbp) if (pre_sbp and sbp is not None) else None
    if sbp is not None and ((drop is not None and drop >= sbp_drop) or sbp < SYMPTOM_SBP):
        msg = f"อาการ: {txt}"
        if drop is not None and drop > 0:
            msg += f" · SBP ลดลง {drop} mmHg จากก่อนฟอก ({pre_sbp} → {sbp})"
        return {"alert_type": "idh_sym", "severity": "warning", "title": f"ความดันตกมีอาการ — {bp_txt}", "message": msg}
    if any(x in RED_SYMPTOMS for x in sym):
        return {"alert_type": "idh_sym", "severity": "warning", "title": f"อาการระหว่างฟอก — {txt}",
                "message": f"อาการ: {txt} · {bp_txt}"}
    return {"alert_type": "symptom", "severity": "info", "title": f"อาการระหว่างฟอก — {txt}",
            "message": f"อาการ: {txt} · {bp_txt}"}


def _thai_now_str():
    return (datetime.now(timezone.utc) + timedelta(hours=7)).strftime("%d/%m %H:%M")


def build_line_message(ctx, alert, base_url):
    icon = SEVERITY_ICON.get(alert["severity"], "⚠️")
    level = "วิกฤต" if alert["severity"] == "critical" else "เฝ้าระวัง"
    return (f"{icon} HD ALERT — {level}\n"
            f"━━━━━━━━━━━━\n"
            f"👤 {ctx['name']}  (HN {ctx['hn'] or '-'})\n"
            f"🛏 เตียง {ctx['bed'] or '-'}\n"
            f"⚠️ สาเหตุ: {alert['title']}\n"
            f"📊 {alert['message']}\n"
            + (f"📈 {alert['context']}\n" if alert.get("context") else "")
            + f"🕒 {_thai_now_str()} น.\n"
            f"━━━━━━━━━━━━\n"
            + (f"↩️ ตอบ \"รับทราบ H{alert['id']}\" · \"ไม่จำเป็น H{alert['id']}\"\n" if alert.get("id") else "")
            + f"✍️ สั่งการรักษา / ดูรายละเอียด:\n{base_url}/hd/session/{ctx['session_id']}#alerts")


def notify_physician(push_fn, recipients, ctx, alerts, base_url):
    """Push each new warning/critical alert to the physician(s). Returns count sent."""
    if not push_fn or not recipients:
        return 0
    sent = 0
    now = datetime.now(timezone.utc)
    for a in alerts:
        if a["severity"] not in ("critical", "warning"):
            continue
        key = (ctx["session_id"], a["alert_type"], a["severity"])
        last = _LAST_PUSH.get(key)
        if last and (now - last) < timedelta(minutes=PUSH_COOLDOWN_MINUTES):
            continue
        msg = build_line_message(ctx, a, base_url)
        ok_any = False
        for uid in recipients:
            try:
                # push_message() returns False (and logs) on LINE API failure
                # instead of raising — treat that as not sent so cooldown is
                # not armed and the next reading retries.
                if push_fn(uid, msg) is not False:
                    ok_any = True
                else:
                    logger.warning("alert push to %s returned False (LINE API error / token missing)", str(uid)[:6])
            except Exception as e:   # never let LINE failure break the vital save
                logger.warning("alert push to %s failed: %s", str(uid)[:6], e)
        if ok_any:
            _LAST_PUSH[key] = now
            sent += 1
    return sent
