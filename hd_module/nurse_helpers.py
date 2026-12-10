"""10 ธ.ค. 2569 — ตัวช่วยพยาบาลจากคำติชมหน้างาน (⚙️ ws_helpers · ค่าเริ่ม off = ไม่มีอะไรเปลี่ยน)

อ่านอย่างเดียวทั้งหมด · ไม่สร้างตาราง (ตารางยังไม่มี = ไม่มีป้าย) · ไม่มีชื่อ/HN ใน log
  • ws_saved   รอบไหนบันทึก Work Sheet แล้ว → ปุ่ม 📋 Work Sheet ขึ้น ✓ (กันกรอกซ้ำ/ลืมกรอก)
  • dw_new     ผู้ป่วยที่แพทย์สั่งปรับ DW: รอพยาบาลยืนยัน หรือยืนยันแล้วภายใน 7 วัน → ป้าย 🎯 บนการ์ดเตียง/หน้า session
               (เดิมเห็นเฉพาะพยาบาลคนที่เปิดฟอร์ม Pre-HD) — นับเฉพาะคำสั่งในระบบสั่งปรับ DW (hd_dw_orders)
  • post_bp    BP หลังฟอกล่าสุดของรอบ → หน้า Work Sheet เติมช่อง "BP ก่อนกลับ" ให้เมื่อช่องยังว่าง (พยาบาลตรวจแล้วกดบันทึกเอง)
"""
import logging
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

SWITCH = "ws_helpers"
DW_DAYS = 7


def _has(cur, table):
    cur.execute("SELECT to_regclass(%s) IS NOT NULL", ("public." + table,))
    r = cur.fetchone()
    return bool(r and r[0])


def ws_saved(cur, sids):
    """→ set ของ session_id ที่มี Work Sheet บันทึกแล้ว"""
    sids = [int(s) for s in (sids or [])]
    if not sids or not _has(cur, "hd_worksheet_data"):
        return set()
    cur.execute("SELECT session_id FROM hd_worksheet_data WHERE session_id = ANY(%s)", (sids,))
    return {r[0] for r in cur.fetchall()}


def dw_news(cur, hns, now=None, days=DW_DAYS):
    """→ {hn: {"status": "pending"|"confirmed", "from": float|None, "to": float, "days": int|None}}
    pending มาก่อน confirmed · confirmed นับเฉพาะที่ยืนยันภายใน `days` วัน และค่า DW เปลี่ยนจริง"""
    hns = [str(h) for h in (hns or []) if h]
    if not hns or not _has(cur, "hd_dw_orders"):
        return {}
    now = now or datetime.now(timezone.utc)
    cur.execute("""SELECT hn, from_dw, to_dw, status, decided_at FROM hd_dw_orders
                   WHERE hn = ANY(%s::text[]) AND status IN ('pending', 'confirmed') AND to_dw IS NOT NULL
                   ORDER BY id DESC""", (hns,))
    out = {}
    for hn, f, t, st, at in cur.fetchall():
        hn = str(hn)
        if st == "confirmed":
            if at is None:
                continue
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
            age = (now - at).total_seconds() / 86400.0
            if age > days or age < -1:
                continue
            if f is not None and float(f) == float(t):
                continue
            item = {"status": "confirmed", "from": float(f) if f is not None else None, "to": float(t), "days": max(0, int(age))}
        else:
            item = {"status": "pending", "from": float(f) if f is not None else None, "to": float(t), "days": None}
        cur_item = out.get(hn)
        if cur_item is None or (cur_item["status"] == "confirmed" and item["status"] == "pending"):
            out[hn] = item          # เรียง id ใหม่→เก่า: เก็บรายการใหม่สุด และให้ "รอยืนยัน" ชนะ
    return out


def post_bp(cur, session_id):
    """BP หลังฟอกล่าสุดของรอบ (phase = post) → {"sbp", "dbp", "at"} หรือ None"""
    cur.execute("""SELECT sbp, dbp, recorded_at FROM hd_vital_signs
                   WHERE session_id = %s AND phase::text = 'post' AND sbp IS NOT NULL
                   ORDER BY recorded_at DESC, id DESC LIMIT 1""", (int(session_id),))
    r = cur.fetchone()
    if not r:
        return None
    return {"sbp": r[0], "dbp": r[1], "at": (r[2].isoformat() + "Z") if r[2] else None}


def attach(cur, beds):
    """ใส่ ws_saved / dw_new ลงการ์ดเตียงที่มีรอบ (แก้ beds ในที่) — ล้มส่วนไหน ส่วนนั้นไม่มีป้าย"""
    live = [b for b in beds if b.get("session_id")]
    if not live:
        return
    try:
        saved = ws_saved(cur, [b["session_id"] for b in live])
        for b in live:
            if b["session_id"] in saved:
                b["ws_saved"] = True
    except Exception as e:  # noqa: BLE001
        logger.warning("nurse_helpers ws_saved: %s", type(e).__name__)
    try:
        news = dw_news(cur, [b.get("patient_hn") for b in live])
        for b in live:
            n = news.get(str(b.get("patient_hn") or ""))
            if n:
                b["dw_new"] = n
    except Exception as e:  # noqa: BLE001
        logger.warning("nurse_helpers dw_news: %s", type(e).__name__)
