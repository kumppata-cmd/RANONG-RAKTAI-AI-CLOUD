"""📋 กระดานเช็คอินก่อนฟอก — รวมคำตอบของทุกคนในหน้าเดียว (แพทย์อนุมัติ "ทำข้อ ก" 4 ธ.ค. 2569 · ข้อยกเว้นช่วงหยุดเพิ่มฟีเจอร์)

หนึ่งแถวต่อผู้ป่วยที่นัดในวันที่เลือก (วันนี้/พรุ่งนี้) แยกตามรอบ: ตอบแล้วหรือยัง · อาการ · การกินยา · น้ำหนักบ้าน
เทียบน้ำหนักแห้ง · มา/ไม่มา/เลื่อน/สาย · ใครรับทราบ
อ่านอย่างเดียว: ไม่มี DDL · ไม่เขียนข้อมูล · ไม่ส่ง LINE · ทุกส่วนเสริมพังได้ไม่กระทบรายชื่อหลัก
น้ำหนักบ้าน = ค่าอ้างอิงเท่านั้น ไม่ใช้คำนวณ UF (กฎ 2 ธ.ค. 2569)
"""
import logging
from datetime import timedelta, timezone

logger = logging.getLogger(__name__)

SHIFTS = ("morning", "afternoon", "evening")
SHIFT_TH = {"morning": "เช้า", "afternoon": "บ่าย", "evening": "ค่ำ", "": "ไม่ระบุรอบ"}
TH = timezone(timedelta(hours=7))


def _q(cur, name, sql, params=None):
    """SELECT ใน savepoint — พัง = [] (ธุรกรรมหลักไม่เสีย)"""
    try:
        cur.execute(f"SAVEPOINT {name}")
    except Exception:
        pass
    try:
        cur.execute(sql, params) if params is not None else cur.execute(sql)
        rows = cur.fetchall()
        try:
            cur.execute(f"RELEASE SAVEPOINT {name}")
        except Exception:
            pass
        return rows
    except Exception as e:  # noqa: BLE001
        try:
            cur.execute(f"ROLLBACK TO SAVEPOINT {name}")
        except Exception:
            pass
        logger.info("checkin board %s: %s", name, type(e).__name__)
        return []


def _hhmm(dt):
    try:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(TH).strftime("%d/%m %H:%M")
    except Exception:
        return ""


# สถานะ "ผูก LINE แล้วหรือยัง" ต้องถามทีละคน (ช้า ~0.1 วิ/คน) → จำไว้ 15 นาที + จำกัดเวลารวมต่อคำขอ
_LINK_CACHE = {}
LINK_TTL_S = 900
LINK_BUDGET_S = 6.0


def linked_map(hns, line_id_fn, budget_s=LINK_BUDGET_S, clock=None):
    """{hn: True/False} เท่าที่หาได้ในเวลาที่กำหนด (ที่เหลือ = ไม่มีในผล → หน้าเว็บแสดง 'ยังไม่ตอบ' ตามเดิม) · ไม่ raise"""
    import time
    clock = clock or time.monotonic
    out, t0 = {}, clock()
    for hn in hns:
        c = _LINK_CACHE.get(hn)
        if c and clock() - c[0] < LINK_TTL_S:
            out[hn] = c[1]
            continue
        if line_id_fn is None or clock() - t0 > budget_s:
            continue
        try:
            v = bool(line_id_fn(hn))
        except Exception:
            continue
        _LINK_CACHE[hn] = (clock(), v)
        out[hn] = v
    return out


def apply_linked(rows, linked):
    for r in rows:
        r["linked"] = linked.get(r["hn"])
    return rows


def weight_note(home, dry):
    """น้ำหนักบ้านเทียบน้ำหนักแห้ง → {"home", "dry", "gain", "pct"} (ค่าอ้างอิง) · ข้อมูลไม่ครบ = เท่าที่มี"""
    out = {"home": home, "dry": dry, "gain": None, "pct": None}
    if home is not None and dry:
        out["gain"] = round(home - dry, 1)
        out["pct"] = round((home - dry) / dry * 100, 1)
    return out


def collect(conn, day):
    from .schedule_days import weekdays
    wd = day.weekday()
    rows = []
    with conn.cursor() as cur:
        pats = _q(cur, "cb_pat", """SELECT hn, patient_name, schedule_days, default_shift, dry_weight
                                    FROM hd_patient_mapping WHERE is_active = TRUE""")
        sess = {str(r[0]): (r[1] or "") for r in _q(cur, "cb_ses", """SELECT p.hn, s.shift FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                                                                       WHERE s.session_date = %s AND s.status <> 'cancelled'""", (day,))}
        for hn, name, sd, shift, dw in pats:
            hn = str(hn)
            if wd in weekdays(sd) or hn in sess:
                sh = sess.get(hn) or (shift or "")
                rows.append({"hn": hn, "name": name or "", "shift": sh if sh in SHIFTS else "",
                             "dry": float(dw) if dw is not None else None})
        hns = [r["hn"] for r in rows]
        ci, att, acks = {}, {}, {}
        if hns:
            for hn, sym, fl, meds, w, at in _q(cur, "cb_ci", """SELECT hn, symptoms, flagged, meds_taken, weight_home, created_at
                                                                FROM hd_prehd_checkins WHERE checkin_date = %s""", (day,)):
                ci[str(hn)] = {"symptoms": sym or "", "flagged": bool(fl), "meds": meds or "",
                               "weight": float(w) if w is not None else None, "at": _hhmm(at) if at else ""}
            try:
                from . import attendance as _att
                cur.execute("SAVEPOINT cb_att")
                att = _att.day_map(cur, day)
                cur.execute("RELEASE SAVEPOINT cb_att")
            except Exception as e:  # noqa: BLE001
                try:
                    cur.execute("ROLLBACK TO SAVEPOINT cb_att")
                except Exception:
                    pass
                logger.info("checkin board attend: %s", type(e).__name__)
            if _q(cur, "cb_oa0", "SELECT to_regclass('hd_order_acks') IS NOT NULL") in ([(True,)], [[True]]):
                for oid, kind, hn, relayed, by, at in _q(cur, "cb_oa", """SELECT id, kind, hn, relayed, ack_by, ack_at FROM hd_order_acks
                        WHERE kind IN ('checkin', 'attend') AND hn = ANY(%s::text[]) AND sent_at >= ((%s::date - 1)::timestamp AT TIME ZONE 'Asia/Bangkok')
                        ORDER BY id""", (hns, day)):
                    acks.setdefault(str(hn), {})[kind] = {"code": f"C{oid}", "relayed": bool(relayed), "by": by or "",
                                                          "at": _hhmm(at) if at else ""}
        conn.rollback()
    for r in rows:
        hn = r["hn"]
        c, a, k = ci.get(hn), att.get(hn), acks.get(hn, {})
        r["linked"] = None          # เติมทีหลังด้วย apply_linked (ช้า — ไม่ทำในรอบแรก)
        r["answered"] = bool(c)
        r["checkin"] = c
        r["weight"] = weight_note(c["weight"], r["dry"]) if c and c.get("weight") is not None else None
        r["attend"] = ({"status": a["status"], "status_th": a["status_th"], "reason": a.get("reason", ""), "wish": a.get("wish", ""),
                        "handled_by": a.get("handled_by") or "", "action": a.get("action") or ""} if a else None)
        r["ack"] = {"checkin": k.get("checkin"), "attend": k.get("attend")}
        r["flagged"] = bool(c and c["flagged"])
    order = {s: i for i, s in enumerate(SHIFTS)}
    rows.sort(key=lambda r: (order.get(r["shift"], 9), not r["flagged"], not r["attend"], not r["answered"], r["name"]))
    return rows


def summarize(rows):
    def one(rs):
        return {"scheduled": len(rs), "answered": sum(1 for r in rs if r["answered"]),
                "flagged": sum(1 for r in rs if r["flagged"]), "attend": sum(1 for r in rs if r["attend"]),
                "absent": sum(1 for r in rs if r["attend"] and r["attend"]["status"] == "absent"),
                "pending": sum(1 for r in rs if not r["answered"] and not r["attend"]),
                "not_linked": sum(1 for r in rs if r["linked"] is False)}
    out = {"all": one(rows), "shifts": []}
    for s in list(SHIFTS) + [""]:
        rs = [r for r in rows if r["shift"] == s]
        if rs:
            out["shifts"].append(dict(one(rs), shift=s, shift_th=SHIFT_TH[s]))
    return out
