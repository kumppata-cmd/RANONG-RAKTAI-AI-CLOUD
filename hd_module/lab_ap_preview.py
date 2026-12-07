"""8 ธ.ค. 2569 — ซ้อมกฎ Lab→Order กับผลแล็บที่มีอยู่ (อ่านอย่างเดียว)

ตอบคำถาม "ถ้าระบบออกข้อเสนอตอนนี้ด้วยกฎและค่าตั้งปัจจุบัน จะได้การ์ดอะไรบ้าง"
- ไม่ INSERT/UPDATE อะไรเลย · transaction ถูกตั้งเป็น READ ONLY แล้ว rollback ทิ้งตอนจบ
- ไม่ส่ง LINE · ไม่แตะข้อเสนอที่ค้างอยู่
- ใช้ฟังก์ชันกฎชุดเดียวกับ lab_autopilot.generate() (evaluate / hbv_context / hb_source) —
  tools/integration_lab_ap_preview_2026_12_08.py ตรวจว่าผลซ้อม "new" ตรงกับที่ generate() สร้างจริง
"""
import logging
from datetime import timedelta

from . import lab_autopilot as lap

logger = logging.getLogger(__name__)

STATUS_TH = {
    "new": "จะออกเป็นข้อเสนอใหม่",
    "pending": "มีข้อเสนอค้างอยู่แล้ว (ระบบไม่แก้ของค้าง)",
    "interval": "เพิ่งตัดสินใจไปไม่นาน (ยังไม่ครบระยะเว้น)",
    "same_lab": "ผลแล็บชุดนี้เคยออกข้อเสนอแล้ว",
}


def _iso(d):
    try:
        return d.isoformat() if d else None
    except Exception:
        return str(d) if d else None


def preview(conn, proto=None):
    """→ {"items": [...], "summary": {...}} · ไม่เขียนฐานข้อมูล"""
    p = {**lap.DEFAULTS, **lap.TEXT_DEFAULTS, **(proto or {})}
    today = lap._thai_today()
    since = (today - timedelta(days=int(p["lab_ap_lookback_days"]))).isoformat()
    items, scanned, with_labs = [], 0, 0
    try:
        with conn.cursor() as cur:
            try:
                cur.execute("SET TRANSACTION READ ONLY")      # กันพลาด: คำสั่งเขียนใด ๆ หลังจากนี้จะถูกฐานข้อมูลปฏิเสธ
            except Exception as e:  # noqa: BLE001
                conn.rollback()
                logger.info("lab ap preview: read-only not set: %s", type(e).__name__)
            cur.execute("SELECT to_regclass('hd_lab_proposals')")
            has_tbl = bool((cur.fetchone() or [None])[0])
            cur.execute("SELECT id, hn, patient_name FROM hd_patient_mapping WHERE is_active = TRUE ORDER BY id")
            patients = cur.fetchall()
            hb_by_pid = {}
            if lap.iron_tiers_on(p):
                try:
                    from . import hb_source as _hs
                    _pts, _ = _hs.measured(cur, [x[0] for x in patients], since=since, savepoint=True)
                    hb_by_pid = {k: v[-1]["hb"] for k, v in _pts.items() if v}
                except Exception as e:  # noqa: BLE001
                    logger.info("lab ap preview: hb unavailable: %s", type(e).__name__)
            for pid, hn, name in patients:
                scanned += 1
                try:
                    cur.execute("SAVEPOINT sp_prev_labs")
                    labs, dates = lap._latest_labs(cur, pid, since)
                    cur.execute("RELEASE SAVEPOINT sp_prev_labs")
                except Exception as e:  # noqa: BLE001
                    cur.execute("ROLLBACK TO SAVEPOINT sp_prev_labs")
                    logger.info("lab ap preview: labs unavailable: %s", type(e).__name__)
                    continue
                if not labs:
                    continue
                with_labs += 1
                if pid in hb_by_pid:
                    labs["hb"] = hb_by_pid[pid]
                hb_date = max(dates.values()) if dates else None
                ctx = {}
                if labs.get("hbsag") is not None and hb_date:
                    ctx["prev_hbsag_pos"] = _prev_pos(cur, pid, "hbsag", dates.get("hbsag"))
                if labs.get("antihcv") is not None and hb_date:
                    ctx["prev_antihcv_pos"] = _prev_pos(cur, pid, "antihcv", dates.get("antihcv"))
                if lap.pth_tiers_on(p) and lap.mbd_table_on(p) and labs.get("pth") is not None and dates.get("pth"):
                    try:
                        cur.execute("SAVEPOINT sp_prev_pth")
                        cur.execute("""SELECT pth, lab_date FROM hd_labs WHERE patient_id = %s AND pth IS NOT NULL AND lab_date < %s
                                       AND COALESCE(verified_status,'manual') <> 'rejected' ORDER BY lab_date DESC LIMIT 1""", (pid, dates["pth"]))
                        _pp = cur.fetchone()
                        cur.execute("RELEASE SAVEPOINT sp_prev_pth")
                        if _pp:
                            ctx["pth_prev"] = (_pp[0], _pp[1])
                    except Exception as e:  # noqa: BLE001
                        cur.execute("ROLLBACK TO SAVEPOINT sp_prev_pth")
                        logger.info("lab ap preview: pth trend unavailable: %s", type(e).__name__)
                if lap.hbv_table_on(p) and labs.get("antihbs") is not None:
                    try:
                        cur.execute("SAVEPOINT sp_prev_hbv")
                        ctx.update(lap.hbv_context(cur, pid))
                        cur.execute("RELEASE SAVEPOINT sp_prev_hbv")
                    except Exception as e:  # noqa: BLE001
                        cur.execute("ROLLBACK TO SAVEPOINT sp_prev_hbv")
                        logger.info("lab ap preview: hbv context unavailable: %s", type(e).__name__)
                for prop in lap.evaluate(labs, p, ctx):
                    dom = prop["domain"]
                    lab_date = max((dates[k] for k in dates if k in lap._DOMAIN_KEYS[dom]), default=hb_date)
                    status, old = "new", None
                    if has_tbl:
                        cur.execute("""SELECT status, decided_at, id, action, proposed FROM hd_lab_proposals
                                       WHERE patient_id = %s AND domain = %s ORDER BY id DESC LIMIT 1""", (pid, dom))
                        last = cur.fetchone()
                        if last and last[0] == "pending":
                            status = "pending"
                            old = {"id": last[2], "action": last[3], "action_th": lap.ACTION_TH.get(last[3], last[3]), "proposed": last[4],
                                   "same": (last[3] == prop["action"] and (last[4] or "").strip() == (prop["proposed"] or "").strip())}
                        elif (last and last[1] and (today - last[1].date()).days < int(p["lab_ap_min_interval_days"])
                              and prop["priority"] != "urgent"):
                            status = "interval"
                        else:
                            cur.execute("SELECT 1 FROM hd_lab_proposals WHERE patient_id = %s AND domain = %s AND lab_date = %s", (pid, dom, lab_date))
                            if cur.fetchone():
                                status = "same_lab"
                    items.append({"hn": hn, "name": name, "domain": dom, "domain_th": lap.DOMAIN_TH.get(dom, dom),
                                  "action": prop["action"], "action_th": lap.ACTION_TH.get(prop["action"], prop["action"]),
                                  "proposed": prop["proposed"], "rationale": prop["rationale"], "priority": prop["priority"],
                                  "trigger_text": prop["trigger_text"], "lab_date": _iso(lab_date),
                                  "status": status, "status_th": STATUS_TH[status], "existing": old})
    finally:
        try:
            conn.rollback()                                    # ไม่มีอะไรให้ commit — ปิด transaction อ่านอย่างเดียว
        except Exception:
            pass
    by_status, by_domain, by_action, changed = {}, {}, {}, 0
    for it in items:
        by_status[it["status"]] = by_status.get(it["status"], 0) + 1
        by_domain[it["domain"]] = by_domain.get(it["domain"], 0) + 1
        k = f'{it["domain"]}:{it["action"]}'
        by_action[k] = by_action.get(k, 0) + 1
        if it["existing"] and not it["existing"]["same"]:
            changed += 1
    order = {"new": 0, "pending": 1, "interval": 2, "same_lab": 3}
    items.sort(key=lambda x: (order.get(x["status"], 9), x["priority"] != "urgent", x["domain"], str(x["hn"])))
    return {"items": items,
            "summary": {"patients": scanned, "with_labs": with_labs, "cards": len(items), "by_status": by_status,
                        "by_domain": by_domain, "by_action": by_action, "pending_text_differs": changed},
            "status_th": STATUS_TH, "read_only": True}


def _prev_pos(cur, pid, col, before):
    """เหมือน lab_autopilot._prev_positive แต่ครอบ savepoint (transaction อ่านอย่างเดียวต้องไม่ค้างสถานะ error)"""
    try:
        cur.execute("SAVEPOINT sp_prev_pos")
        r = lap._prev_positive(cur, pid, col, before)
        cur.execute("RELEASE SAVEPOINT sp_prev_pos")
        return r
    except Exception:
        try:
            cur.execute("ROLLBACK TO SAVEPOINT sp_prev_pos")
        except Exception:
            pass
        return False
