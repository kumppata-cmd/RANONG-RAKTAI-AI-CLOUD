"""📉 ลดข้อความระบบถึงแพทย์ (แพทย์อนุมัติ 4 ธ.ค. 2569 ข้อ 5, 7, 9) — ฟังก์ชันล้วน ไม่แตะ DB/LINE เอง

⚙️ deploy_notify_mode   : each (ค่าเริ่ม = "🚀 Deploy สำเร็จ" ทุกครั้งเหมือนเดิม) · daily = ไม่ส่งรายครั้ง รวมเป็นบรรทัดเดียวใน Morning Brief
⚙️ night_report_mode    : always (ค่าเริ่ม = รายงานสำเนา 22:30 ทุกคืนเหมือนเดิม) · fail_only = ส่งเฉพาะเมื่อมีปัญหา
                          + Morning Brief มีบรรทัดผลเมื่อคืนทุกเช้า (ไม่พบผล = เตือน → งานที่ "ไม่ได้รัน" ไม่เงียบ)
⚙️ handover_resend_confirm : off (ค่าเริ่ม) · on = กดส่งสรุปเวรซ้ำของเวรที่ส่งแล้ว ต้องยืนยันก่อน
สถานะเก็บใน hd_settings (ไม่มีตารางใหม่): deploy_log · last_daily_export · last_db_backup (เดิม) · handover_last_push
"""
import json
from datetime import datetime, timedelta, timezone

TH = timezone(timedelta(hours=7))
DEPLOY_KEEP = 30
HANDOVER_KEEP = 12


def _mode(get_setting, key, default, allowed):
    try:
        v = str(get_setting(key, default) or default).strip().lower()
    except Exception:
        return default
    return v if v in allowed else default


def deploy_mode(get_setting):
    return _mode(get_setting, "deploy_notify_mode", "each", ("each", "daily"))


def night_mode(get_setting):
    return _mode(get_setting, "night_report_mode", "always", ("always", "fail_only"))


def handover_confirm_on(get_setting):
    return _mode(get_setting, "handover_resend_confirm", "off", ("off", "on")) == "on"


def _loads(s, kind):
    try:
        v = json.loads(s) if s else None
    except Exception:
        v = None
    return v if isinstance(v, kind) else kind()


def _aware(ts):
    try:
        d = datetime.fromisoformat(str(ts))
    except Exception:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# ── ข้อ 5: deploy ──
def record_deploy(log_json, sha, now=None):
    """เพิ่ม commit ลง log (ไม่ซ้ำ · เก็บ DEPLOY_KEEP รายการล่าสุด) → json ใหม่"""
    now = now or datetime.now(timezone.utc)
    log = [x for x in _loads(log_json, list) if isinstance(x, dict) and x.get("sha") != sha[:7]]
    log.append({"sha": sha[:7], "at": now.isoformat(timespec="seconds")})
    return json.dumps(log[-DEPLOY_KEEP:])


def deploy_line(log_json, now=None, hours=24):
    """บรรทัดสำหรับ Morning Brief: deploy ใน hours ชม.ที่ผ่านมา · ไม่มี = ''"""
    now = now or datetime.now(timezone.utc)
    recent = [x for x in _loads(log_json, list)
              if isinstance(x, dict) and (_aware(x.get("at")) or now - timedelta(days=99)) >= now - timedelta(hours=hours)]
    if not recent:
        return ""
    last = recent[-1]
    at = _aware(last.get("at"))
    return (f"🚀 ขึ้นระบบใน {hours} ชม. {len(recent)} เวอร์ชัน · ล่าสุด {last.get('sha', '?')}"
            + (f" ({at.astimezone(TH):%H:%M} น.)" if at else ""))


# ── ข้อ 7: งานกลางคืน ──
def export_has_problem(res):
    return bool(res.get("error") or res.get("failed") or res.get("drive_failed"))


def export_status(res, day, now=None):
    now = now or datetime.now(timezone.utc)
    return json.dumps({"date": day.isoformat(), "ok": int(res.get("ok") or 0), "failed": int(res.get("failed") or 0),
                       "drive_failed": int(res.get("drive_failed") or 0), "error": (str(res.get("error"))[:120] if res.get("error") else None),
                       "trigger": res.get("trigger"), "at": now.isoformat(timespec="seconds")}, ensure_ascii=False)


def night_lines(export_json, backup_json, today):
    """บรรทัด Morning Brief: ผลงานกลางคืนของ 'เมื่อวาน' (สำเนา 22:30 · สำรอง 23:00) — ไม่พบผล = ⚠️ (งานไม่ได้รัน)"""
    yday = (today - timedelta(days=1)).isoformat()
    ex, bk = _loads(export_json, dict), _loads(backup_json, dict)
    if ex.get("date") != yday:
        e = "⚠️ สำเนาบันทึก 22:30 เมื่อคืน: ไม่พบผล (งานอาจไม่ได้รัน)"
    elif ex.get("error") or ex.get("failed") or ex.get("drive_failed"):
        e = f"⚠️ สำเนาบันทึก 22:30: มีปัญหา (สำเร็จ {ex.get('ok', 0)} · ล้มเหลว {(ex.get('failed') or 0) + (ex.get('drive_failed') or 0)})"
    else:
        e = f"📦 สำเนาบันทึก 22:30 ✓ {ex.get('ok', 0)} ไฟล์"
    restore = bk.get("restore")
    # last_db_backup.at = เวลาไทยที่ db_backup เขียนไว้ (YYYY-MM-DDTHH:MM:SS…) → เทียบ "วันที่" พอ: เมื่อวาน (23:00) หรือวันนี้ (กดเอง)
    if str(bk.get("at") or "")[:10] not in (yday, today.isoformat()):
        b = "⚠️ สำรองฐานข้อมูล 23:00 เมื่อคืน: ไม่พบผล (งานอาจไม่ได้รัน)"
    elif not bk.get("gcs") or not bk.get("verify") or (isinstance(restore, dict) and restore.get("ok") is False):
        b = "⚠️ สำรองฐานข้อมูล 23:00: มีปัญหา — ดูหน้าสถานะระบบ"
    else:
        b = "💾 สำรองฐานข้อมูล 23:00 ✓"
    return [e, b]


def insert_before_footer(msg, lines, footer="━━━━━━━━━━━━"):
    """แทรกบรรทัดก่อนเส้นปิดท้ายของ Morning Brief (ไม่มีเส้น = ต่อท้าย) · ไม่มีบรรทัด = ข้อความเดิมทุกตัวอักษร"""
    lines = [x for x in (lines or []) if x]
    if not lines:
        return msg
    block = "\n🛠 ระบบ\n" + "\n".join(lines)
    i = msg.rfind(footer)
    return msg + block if i < 0 else msg[:i].rstrip("\n") + block + "\n" + msg[i:]


# ── ข้อ 9: สรุปเวร ──
def handover_key(day, shift):
    return f"{day.isoformat()}|{shift}"


def handover_record(log_json, day, shift, by, now=None):
    now = now or datetime.now(timezone.utc)
    log = _loads(log_json, dict)
    log[handover_key(day, shift)] = {"at": now.astimezone(TH).strftime("%H:%M"), "by": (by or "")[:40]}
    keep = sorted(log)[-HANDOVER_KEEP:]
    return json.dumps({k: log[k] for k in keep}, ensure_ascii=False)


def handover_sent(log_json, day, shift):
    """→ {"at", "by"} ถ้าเวรนี้ส่งแล้ว · ยัง = None"""
    v = _loads(log_json, dict).get(handover_key(day, shift))
    return v if isinstance(v, dict) else None
