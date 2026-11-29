"""🗓 เวรแพทย์รับข้อความ 1:1 (29 พ.ย. 2569, แพ็ก 4.1c)

ปัญหา: ข้อความที่ต้องการ "แพทย์คนเดียวตัดสิน" (ข้อเสนอ Autopilot · หมอเงา · Black Box · ยืนยันใบแล็บ/ใบยา · Settings Guard)
ส่งไปที่ ⚙️ physician_line_id ค่าเดียว → วันที่อาจารย์ลา แพทย์อีกท่านไม่เห็น

วิธี: ⚙️ physician_roster = ตารางว่าวันไหนใครรับ · เมื่อเปิด ⚙️ physician_roster_on ทุกจุดที่อ่าน physician_line_id
(20 จุดในระบบ ผ่าน get_setting_value) จะได้ LINE id ของแพทย์เวรวันนั้นแทน — ไม่ต้องแก้ทีละจุด · ปิดสวิตช์ = ค่าเดิม
alert_recipients (แจ้งเตือนวิกฤต/ส่งทุกคน) ไม่ถูกเปลี่ยน

รูปแบบ physician_roster (คั่นด้วย , หรือขึ้นบรรทัดใหม่ · ไม่สนตัวพิมพ์):
    mon=Uxxxx, tue=Uyyyy, wed=Uxxxx, thu=Uyyyy, fri=Uxxxx, sat=Uyyyy, sun=Uxxxx, default=Uxxxx
    จ=Uxxxx, อ=Uyyyy, พ=…, พฤ=…, ศ=…, ส=…, อา=…           (ชื่อวันไทยก็ได้)
    2026-12-05=Uyyyy                                          (ระบุวันที่เจาะจง ชนะทุกอย่าง)
"""
import re
from datetime import datetime, timedelta, timezone

DAY_KEYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
            "จ": 0, "อ": 1, "พ": 2, "พฤ": 3, "ศ": 4, "ส": 5, "อา": 6,
            "จันทร์": 0, "อังคาร": 1, "พุธ": 2, "พฤหัส": 3, "พฤหัสบดี": 3, "ศุกร์": 4, "เสาร์": 5, "อาทิตย์": 6}
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _thai_now():
    return datetime.now(timezone.utc) + timedelta(hours=7)


def parse(text):
    """→ {"days": {0..6: id}, "dates": {"YYYY-MM-DD": id}, "default": id|None, "errors": [...]}"""
    out = {"days": {}, "dates": {}, "default": None, "errors": []}
    for raw in re.split(r"[,\n;]+", text or ""):
        part = raw.strip()
        if not part:
            continue
        if "=" not in part and ":" not in part:
            out["errors"].append(part)
            continue
        k, v = re.split(r"[=:]", part, maxsplit=1)
        k, v = k.strip().lower(), v.strip()
        if not v:
            out["errors"].append(part)
            continue
        if k == "default":
            out["default"] = v
        elif _DATE_RE.match(k):
            out["dates"][k] = v
        elif k in DAY_KEYS:
            out["days"][DAY_KEYS[k]] = v
        else:
            out["errors"].append(part)
    return out


def on_duty(text, now=None):
    """LINE id ของแพทย์เวร ณ เวลา now (เวลาไทย) หรือ None เมื่อไม่มีในตาราง"""
    r = parse(text)
    now = now or _thai_now()
    d = now.date()
    return r["dates"].get(d.isoformat()) or r["days"].get(d.weekday()) or r["default"]


def describe(text, now=None):
    r = parse(text)
    now = now or _thai_now()
    names = ["จ", "อ", "พ", "พฤ", "ศ", "ส", "อา"]
    week = []
    for i in range(7):
        day = (now + timedelta(days=i)).date()
        who = r["dates"].get(day.isoformat()) or r["days"].get(day.weekday()) or r["default"]
        week.append({"date": day.isoformat(), "day": names[day.weekday()], "line_id": who})
    return {"today": on_duty(text, now), "week": week, "errors": r["errors"], "has_default": bool(r["default"])}
