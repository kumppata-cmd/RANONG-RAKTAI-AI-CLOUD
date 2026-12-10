"""🎯 ช (1 ธ.ค. 2569) — วัดคุณภาพการแจ้งเตือนทางคลินิกย้อนหลัง (alert precision) → ข้อเสนอปรับเกณฑ์

อ่านอย่างเดียว ไม่เปลี่ยนเกณฑ์เอง — แพทย์ตัดสินใจและปรับใน ⚙️ (alert_severe_sbp / alert_sbp_drop / Kidney Twin)

วัดอะไร (จากข้อมูลที่มีอยู่แล้วใน hd_clinical_alerts + hd_vital_signs):
  * ต่อชนิด alert: จำนวน · ต่อ 100 รอบฟอก · รับทราบ % · มีคำสั่งแพทย์ % · ทีมกด "ไม่จำเป็น" %
  * alert จากค่า vital: วัดครั้งถัดไป (≤60 นาที) ยัง "ผิดปกติ" = ยืนยัน · "ปกติแล้ว" = ชั่วคราว (อาจวัดคลาด) · ไม่มีวัดซ้ำ
  * alert ทำนาย (Kidney Twin / UF+IDH): เกิด IDH จริงใน 60 นาที = ทำนายถูก
  * ค่าวิกฤตที่ "ไม่มี alert" (หาช่องโหว่ทางบันทึก) · รอบที่เกิด IDH มีเตือนล่วงหน้ากี่ %
ไม่มีชื่อ/HN ในผล (มีเลขรอบฟอกให้กดดู)
"""
import logging
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

FOLLOW_MIN = 60        # วัดซ้ำภายในกี่นาทีจึงนับ
PREDICT_MIN = 60       # alert ทำนาย: เกิดจริงภายในกี่นาที
EARLY_MIN = 10         # เตือนล่วงหน้าอย่างน้อยกี่นาทีจึงนับว่า "ก่อน"
MISS_BEFORE_MIN = 35   # ค่าวิกฤตถือว่ามี alert ถ้ามีชนิดเดียวกันในช่วง -35 นาที (dedupe 30) …
MISS_AFTER_MIN = 240   # … ถึง +240 นาที (ลงย้อนหลังจาก Sheet)
MIN_N = 10             # ข้อเสนอต้องมีตัวอย่างอย่างน้อยเท่านี้

LABEL = {"hypotension": "ความดันต่ำวิกฤต", "idh": "ความดันตก (IDH)", "hypertension": "ความดันสูง",
         "heart_rate": "ชีพจรผิดปกติ", "spo2": "ออกซิเจนต่ำ", "fever": "ไข้",
         "idh_risk": "Kidney Twin เสี่ยง IDH", "uf_idh": "UF เกินเพดาน + เสี่ยง IDH",
         "idh_sym": "ความดันตกมีอาการ / อาการธงแดง", "symptom": "อาการระหว่างฟอก"}
PREDICTIVE = ("idh_risk", "uf_idh")
VITAL_KINDS = ("hypotension", "idh", "hypertension", "heart_rate", "spo2", "fever")
FEEDBACK = ("useful", "not_needed")


def kind_of(alert_type, rule_id, title):
    t = (alert_type or "").strip()
    if t and t != "clinical":
        return t
    tt = (title or "").strip()
    if tt.startswith("UF เกินเพดาน + เสี่ยง IDH"):
        return "uf_idh"
    if tt.startswith("Kidney Twin"):
        return "idh_risk"
    if rule_id:
        return str(rule_id)[:40]
    head = tt.split(" — ")[0].strip()
    return head[:40] if head else "อื่น ๆ"


def abnormal(kind, v, pre_sbp, cfg):
    """v = dict(sbp, hr, spo2, temp) → ยังผิดปกติตามชนิด alert หรือไม่ · None = วัดไม่ครบสำหรับชนิดนี้"""
    sbp, hr, spo2, temp = v.get("sbp"), v.get("hr"), v.get("spo2"), v.get("temp")
    if kind in ("hypotension", "idh"):
        if sbp is None:
            return None
        if sbp < cfg["severe_sbp"]:
            return True
        return kind == "idh" and bool(pre_sbp) and (pre_sbp - sbp) >= cfg["sbp_drop"]
    if kind == "hypertension":
        return None if sbp is None else sbp >= 180
    if kind == "heart_rate":
        return None if hr is None else (hr < 50 or hr > 120)
    if kind == "spo2":
        return None if spo2 is None else spo2 < 92
    if kind == "fever":
        return None if temp is None else temp >= 38.0
    return None


def is_idh(v, pre_sbp, cfg):
    sbp = v.get("sbp")
    return sbp is not None and (sbp < cfg["severe_sbp"] or (bool(pre_sbp) and (pre_sbp - sbp) >= cfg["sbp_drop"]))


CRITICAL = (("hypotension", lambda v, c: v.get("sbp") is not None and v["sbp"] < c["severe_sbp"], ("hypotension", "idh")),
            ("hypertension", lambda v, c: v.get("sbp") is not None and v["sbp"] >= 200, ("hypertension",)),
            ("heart_rate", lambda v, c: v.get("hr") is not None and (v["hr"] < 40 or v["hr"] > 140), ("heart_rate",)),
            ("spo2", lambda v, c: v.get("spo2") is not None and v["spo2"] < 88, ("spo2",)),
            ("fever", lambda v, c: v.get("temp") is not None and v["temp"] >= 39.0, ("fever",)))


def _num(x):
    try:
        return float(x) if x is not None else None
    except (TypeError, ValueError):
        return None


def build(conn, days=30, cfg=None):
    cfg = {"severe_sbp": 90, "sbp_drop": 20, **(cfg or {})}
    since = datetime.utcnow() - timedelta(days=days)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM hd_sessions WHERE session_date >= %s", (since.date(),))
    n_sessions = int((cur.fetchone() or [0])[0] or 0)

    has_fb = True
    try:
        cur.execute("SAVEPOINT aq_fb")
        cur.execute("""SELECT id, session_id, alert_type, rule_id, title, severity::text AS sev, COALESCE(triggered_at, created_at) AS at_ts,
                              (acknowledged OR COALESCE(is_acknowledged, FALSE)) AS acked, acknowledged_at, physician_order IS NOT NULL AS has_order,
                              feedback AS fb
                       FROM hd_clinical_alerts WHERE COALESCE(triggered_at, created_at) >= %s
                       ORDER BY at_ts LIMIT 20000""", (since,))
        raw = cur.fetchall()
        cur.execute("RELEASE SAVEPOINT aq_fb")
    except Exception:
        cur.execute("ROLLBACK TO SAVEPOINT aq_fb")
        has_fb = False
        cur.execute("""SELECT id, session_id, alert_type, rule_id, title, severity::text AS sev, COALESCE(triggered_at, created_at) AS at_ts,
                              (acknowledged OR COALESCE(is_acknowledged, FALSE)) AS acked, acknowledged_at, physician_order IS NOT NULL AS has_order,
                              NULL AS fb
                       FROM hd_clinical_alerts WHERE COALESCE(triggered_at, created_at) >= %s
                       ORDER BY at_ts LIMIT 20000""", (since,))
        raw = cur.fetchall()
    alerts = [{"id": r[0], "sid": r[1], "kind": kind_of(r[2], r[3], r[4]), "sev": r[5], "at": r[6], "ack": bool(r[7]),
               "ack_at": r[8], "order": bool(r[9]), "fb": r[10]} for r in raw]

    # vitals ของรอบในช่วง (intra) — ใช้ทั้งยืนยัน/ทำนาย/หาช่องโหว่
    cur.execute("""SELECT v.session_id, v.recorded_at, v.sbp, v.heart_rate, v.spo2, v.temperature, v.phase::text
                   FROM hd_vital_signs v JOIN hd_sessions s ON s.id = v.session_id
                   WHERE s.session_date >= %s ORDER BY v.session_id, v.recorded_at LIMIT 100000""", (since.date(),))
    vit, pre = {}, {}
    for sid, ts, sbp, hr, spo2, temp, phase in cur.fetchall():
        row = {"at": ts, "sbp": _num(sbp), "hr": _num(hr), "spo2": _num(spo2), "temp": _num(temp)}
        if row["sbp"] is not None and sid not in pre:
            pre[sid] = row["sbp"]               # ค่าแรกของรอบ = ก่อนฟอก (เหมือน vital_alerts.session_context)
        if (phase or "intra") == "intra":
            vit.setdefault(sid, []).append(row)
    cur.close()

    kinds = {}
    for a in alerts:
        k = kinds.setdefault(a["kind"], {"kind": a["kind"], "label": LABEL.get(a["kind"], a["kind"]), "n": 0, "critical": 0,
                                         "sessions": set(), "ack": 0, "order": 0, "useful": 0, "not_needed": 0,
                                         "confirmed": 0, "transient": 0, "no_followup": 0, "came_true": 0, "not_true": 0,
                                         "ack_min": []})
        k["n"] += 1
        k["critical"] += 1 if a["sev"] == "critical" else 0
        if a["sid"]:
            k["sessions"].add(a["sid"])
        k["ack"] += 1 if a["ack"] else 0
        k["order"] += 1 if a["order"] else 0
        if a["fb"] in FEEDBACK:
            k[a["fb"]] += 1
        if a["ack_at"] and a["at"] and a["ack_at"] >= a["at"]:
            k["ack_min"].append((a["ack_at"] - a["at"]).total_seconds() / 60)
        rows = vit.get(a["sid"]) or []
        if not rows or not a["at"]:
            continue
        if a["kind"] in PREDICTIVE:
            win = [r for r in rows if a["at"] < r["at"] <= a["at"] + timedelta(minutes=PREDICT_MIN)]
            if win:
                if any(is_idh(r, pre.get(a["sid"]), cfg) for r in win):
                    k["came_true"] += 1
                else:
                    k["not_true"] += 1
            continue
        if a["kind"] not in VITAL_KINDS:
            continue                                       # ชนิดนี้ไม่ได้มาจากค่า vital
        trig_i = max((i for i, r in enumerate(rows) if r["at"] <= a["at"] + timedelta(minutes=1)), default=None)
        if trig_i is None:
            continue
        nxt = [r for r in rows[trig_i + 1:] if r["at"] <= rows[trig_i]["at"] + timedelta(minutes=FOLLOW_MIN)]
        res = next((abnormal(a["kind"], r, pre.get(a["sid"]), cfg) for r in nxt
                    if abnormal(a["kind"], r, pre.get(a["sid"]), cfg) is not None), None)
        if res is None:
            k["no_followup"] += 1
        elif res:
            k["confirmed"] += 1
        else:
            k["transient"] += 1

    out_kinds = []
    for k in kinds.values():
        n = k["n"]
        fol = k["confirmed"] + k["transient"]
        pred = k["came_true"] + k["not_true"]
        fb = k["useful"] + k["not_needed"]
        am = sorted(k["ack_min"])
        out_kinds.append({
            "kind": k["kind"], "label": k["label"], "n": n, "critical": k["critical"], "sessions": len(k["sessions"]),
            "per100": round(n * 100 / n_sessions, 1) if n_sessions else None,
            "ack_rate": round(k["ack"] / n, 3) if n else None, "order_rate": round(k["order"] / n, 3) if n else None,
            "useful": k["useful"], "not_needed": k["not_needed"],
            "not_needed_rate": round(k["not_needed"] / fb, 3) if fb else None,
            "confirmed": k["confirmed"], "transient": k["transient"], "no_followup": k["no_followup"],
            "confirm_rate": round(k["confirmed"] / fol, 3) if fol else None,
            "no_followup_rate": round(k["no_followup"] / (fol + k["no_followup"]), 3) if (fol + k["no_followup"]) else None,
            "predictive": k["kind"] in PREDICTIVE, "came_true": k["came_true"], "not_true": k["not_true"],
            "ppv": round(k["came_true"] / pred, 3) if pred else None,
            "ack_median_min": round(am[len(am) // 2], 1) if am else None,
        })
    out_kinds.sort(key=lambda x: -x["n"])

    # ค่าวิกฤตที่ไม่มี alert + IDH มีเตือนล่วงหน้า
    by_sess = {}
    for a in alerts:
        if a["sid"] and a["at"]:
            by_sess.setdefault(a["sid"], []).append(a)
    missed = []
    idh_sessions = warned = 0
    for sid, rows in vit.items():
        al = by_sess.get(sid) or []
        for name, test, covers in CRITICAL:
            for r in rows:
                if not test(r, cfg):
                    continue
                ok = any(a["kind"] in covers and r["at"] - timedelta(minutes=MISS_BEFORE_MIN) <= a["at"] <= r["at"] + timedelta(minutes=MISS_AFTER_MIN)
                         for a in al)
                if not ok:
                    missed.append({"session_id": sid, "kind": name, "label": LABEL.get(name, name),
                                   "at": (r["at"] + timedelta(hours=7)).strftime("%d/%m %H:%M"),
                                   "value": {"hypotension": r["sbp"], "hypertension": r["sbp"], "heart_rate": r["hr"],
                                             "spo2": r["spo2"], "fever": r["temp"]}[name]})
        first = next((r for r in rows if is_idh(r, pre.get(sid), cfg)), None)
        if first:
            idh_sessions += 1
            if any(a["kind"] in PREDICTIVE and a["at"] <= first["at"] - timedelta(minutes=EARLY_MIN)
                   and a["at"] >= first["at"] - timedelta(minutes=180) for a in al):
                warned += 1
    total = len(alerts)
    overall = {"alerts": total, "sessions": n_sessions, "per100": round(total * 100 / n_sessions, 1) if n_sessions else None,
               "ack_rate": round(sum(1 for a in alerts if a["ack"]) / total, 3) if total else None,
               "idh_sessions": idh_sessions, "idh_warned": warned,
               "idh_warned_rate": round(warned / idh_sessions, 3) if idh_sessions else None,
               "missed_critical": len(missed), "feedback_on": has_fb}
    return {"days": days, "cfg": cfg, "overall": overall, "kinds": out_kinds, "missed": missed[:50],
            "suggestions": suggestions(out_kinds, overall, missed)}


def suggestions(kinds, overall, missed):
    """ข้อเสนอ (ไม่ทำเอง) — เรียงจากสำคัญสุด"""
    out = []
    if missed:
        out.append({"level": "high", "text": f"พบค่าวิกฤต {len(missed)} ครั้งที่ไม่มีการแจ้งเตือน — ตรวจว่าบันทึกผ่านทางที่ไม่ประเมิน alert หรือไม่ (ดูรายการด้านล่าง)"})
    for k in kinds:
        lab = k["label"]
        if k["n"] < MIN_N:
            continue
        if k["confirm_rate"] is not None and (k["confirmed"] + k["transient"]) >= MIN_N and k["confirm_rate"] < 0.5:
            out.append({"level": "mid", "kind": k["kind"],
                        "text": f"{lab}: วัดซ้ำแล้วปกติ {100 - round(k['confirm_rate'] * 100)}% — พิจารณาให้วัดซ้ำทันทีก่อนส่ง LINE แพทย์ "
                                "(หรือส่งเมื่อผิดปกติ 2 ครั้งติด) เพื่อลดเตือนจากการวัดคลาด"})
        if k["no_followup_rate"] is not None and k["no_followup_rate"] > 0.2:
            out.append({"level": "mid", "kind": k["kind"],
                        "text": f"{lab}: หลังเตือน {round(k['no_followup_rate'] * 100)}% ไม่มีการวัดซ้ำใน {FOLLOW_MIN} นาที — ควรวัดซ้ำทุกครั้ง (คุณภาพการดูแล)"})
        if k["not_needed_rate"] is not None and (k["useful"] + k["not_needed"]) >= 5 and k["not_needed_rate"] >= 0.3:
            hint = " (⚙️ alert_severe_sbp / alert_sbp_drop)" if k["kind"] in ("idh", "hypotension") else ""
            out.append({"level": "mid", "kind": k["kind"],
                        "text": f"{lab}: ทีมกด \"ไม่จำเป็น\" {round(k['not_needed_rate'] * 100)}% — พิจารณาปรับเกณฑ์{hint}"})
        if k["predictive"] and k["ppv"] is not None and (k["came_true"] + k["not_true"]) >= 5 and k["ppv"] < 0.3:
            out.append({"level": "mid", "kind": k["kind"],
                        "text": f"{lab}: เกิด IDH จริงหลังเตือนเพียง {round(k['ppv'] * 100)}% — พิจารณาเพิ่มเกณฑ์คะแนน (หน้า Kidney Twin)"})
        if k["per100"] is not None and k["per100"] > 50 and (k["ack_rate"] or 0) < 0.5:
            out.append({"level": "low", "kind": k["kind"],
                        "text": f"{lab}: เตือน {k['per100']} ครั้ง/100 รอบ แต่รับทราบ {round((k['ack_rate'] or 0) * 100)}% — เสี่ยงเตือนจนชิน (alert fatigue)"})
    if overall.get("idh_sessions", 0) >= 5 and (overall.get("idh_warned_rate") or 0) < 0.3:
        out.append({"level": "low", "text": f"รอบที่เกิด IDH มีเตือนล่วงหน้า ≥{EARLY_MIN} นาทีเพียง {round((overall.get('idh_warned_rate') or 0) * 100)}% "
                                             "— ถ้ายังไม่เปิด Kidney Twin พิจารณาเปิด / ถ้าเปิดแล้วพิจารณาลดเกณฑ์"})
    if not out:
        out.append({"level": "ok", "text": "ยังไม่มีข้อเสนอ — ข้อมูลยังน้อย หรือการแจ้งเตือนทำงานสมเหตุสมผล"})
    return out
