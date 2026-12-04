"""📋 สรุปค่ำเช็คอินก่อนฟอกพรุ่งนี้ → กลุ่มพยาบาล 1 ฉบับ (แพทย์อนุมัติ 4 ธ.ค. 2569)

แทนการส่งคำตอบ "ปกติ" ทีละคน: 20:30 น. สรุปรวม ตอบแล้ว/ปกติ/มีอาการ/แจ้งไม่มา/ยังไม่ตอบ + รหัส C ที่ยังไม่มีผู้รับทราบ
อ่านอย่างเดียว (ไม่มี DDL) · ไม่มีนัดพรุ่งนี้ หรือยังไม่มีใครตอบ = ไม่ส่ง
⚙️ checkin_evening_digest: off (ค่าเริ่ม) · on
"""
import logging
from datetime import timedelta

logger = logging.getLogger(__name__)

DIGEST_HOUR, DIGEST_MINUTE = 20, 30


def enabled(get_setting):
    try:
        return str(get_setting("checkin_evening_digest", "off") or "off").strip().lower() in ("on", "true", "1", "yes")
    except Exception:
        return False


def collect(conn, today):
    """ใช้ตัวเก็บข้อมูลเดียวกับสรุปเช้า (nurse_brief.collect) แต่ของ 'พรุ่งนี้' + รายการ C ของเช็คอินวันนี้"""
    from . import nurse_brief as nb, order_ack as oa
    tomorrow = today + timedelta(days=1)
    d = nb.collect(conn, tomorrow, None, attendance_on=True, orders_on=False)
    d["acks"] = []
    try:
        d["acks"] = [o for o in oa.listing(conn, days=1) if o["kind"] in oa.CHECKIN_KINDS and o["relayed"]]
    except Exception as e:  # noqa: BLE001
        logger.info("checkin digest acks: %s", type(e).__name__)
        try:
            conn.rollback()
        except Exception:
            pass
    return d


def text(d, base=""):
    from .nurse_brief import THAI_DAYS, THAI_MONTHS
    roster = d["roster"]
    if not roster:
        return ""
    ci, att, t = d["checkins"], d["attend"], d["today"]
    hns = {r["hn"] for r in roster}
    answered = [r for r in roster if r["hn"] in ci]
    if not answered and not any(h in att for h in hns):
        return ""
    flagged = [r for r in answered if ci[r["hn"]]["flagged"]]
    att_rows = [r for r in roster if r["hn"] in att]
    normal = [r for r in answered if not ci[r["hn"]]["flagged"] and r["hn"] not in att]
    pending = [r for r in roster if r["hn"] not in ci and r["hn"] not in att]
    acks = d.get("acks") or []
    open_ = [o for o in acks if not o["ack_at"]]
    done = [o for o in acks if o["ack_at"]]
    L = [f"📋 เช็คอินก่อนฟอก — นัดวัน{THAI_DAYS[t.weekday()]}ที่ {t.day} {THAI_MONTHS[t.month]}",
         f"👥 นัด {len(roster)} คน · ตอบแล้ว {len(answered)} · ยังไม่ตอบ {len(pending)}",
         f"✅ ปกติ {len(normal)} · 🚨 มีอาการ {len(flagged)} · 🙋 แจ้งไม่มา/เลื่อน/สาย {len(att_rows)}"]
    for r in flagged[:8]:
        L.append(f"• 🚨 {r['name'] or r['hn']} — {ci[r['hn']]['symptoms'][:60]}")
    for r in att_rows[:8]:
        a = att[r["hn"]]
        L.append(f"• 🙋 {r['name'] or r['hn']} — {a['status_th']}" + (f" · {a['reason'][:40]}" if a.get("reason") else ""))
    if acks:
        L.append(f"✍️ รับทราบแล้ว {len(done)}/{len(acks)} รายการ"
                 + (" · โดย " + ", ".join(dict.fromkeys((o["ack_by"] or "-")[:20] for o in done)) if done else ""))
    if open_:
        codes = " ".join(o["code"] for o in open_[:10])
        L.append(f"⏳ ยังไม่มีผู้รับทราบ: {codes}\n↩️ ตอบ \"รับทราบ {codes}\"")
    if base:
        L.append(f"👉 {base}/hd/dashboard")
    return "\n".join(L)
