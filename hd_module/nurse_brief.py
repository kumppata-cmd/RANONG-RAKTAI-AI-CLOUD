"""🌅 สรุปเช้าเข้ากลุ่มพยาบาล (ระยะ 2 ข้อ 8 · แพทย์อนุมัติ 2 ธ.ค. 2569)

ข้อความเดียวตอนเช้า (ค่าเริ่ม 08:00 · ⚙️ nurse_brief_hour) ก่อนรอบบ่าย/ระหว่างรอบเช้า:
  นัดวันนี้กี่คน · ตอบเช็คอินแล้ว/ยังไม่ตอบ · 🔴 ต้องดูก่อนเริ่ม (อาการ · น้ำหนักบ้านเกินเกณฑ์ · ยาเช้าไม่ครบ)
  🙋 แจ้งไม่มา/ขอเลื่อน/มาสาย · ✍️ คำสั่งแพทย์ที่ยังไม่มีผู้รับ · ลิงก์ Dashboard
อ่านอย่างเดียว · แต่ละส่วนพังได้ไม่กระทบส่วนอื่น · ไม่มีนัดวันนี้ = ไม่ส่ง
⚙️ nurse_morning_brief: off (ค่าเริ่ม) · on
"""
import logging
import re

logger = logging.getLogger(__name__)

THAI_DAYS = ["จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์", "อาทิตย์"]
THAI_MONTHS = ["", "ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]
DAY_TOKENS = {"จ": 0, "อ": 1, "พ": 2, "พฤ": 3, "ศ": 4, "ส": 5, "อา": 6,
              "จันทร์": 0, "อังคาร": 1, "พุธ": 2, "พฤหัส": 3, "พฤหัสบดี": 3, "ศุกร์": 4, "เสาร์": 5, "อาทิตย์": 6}
MAX_LIST = 12


def enabled(get_setting):
    try:
        return str(get_setting("nurse_morning_brief", "off") or "off").strip().lower() in ("on", "true", "1", "yes")
    except Exception:
        return False


def brief_hour(get_setting):
    try:
        h = int(float(get_setting("nurse_brief_hour", "8") or 8))
        return h if 5 <= h <= 11 else 8
    except Exception:
        return 8


def schedule_weekdays(text):
    """'จ/พ/ศ' → {0, 2, 4} (แยกคำ — 'พ' ไม่ชน 'พฤ', 'อ' ไม่ชน 'อา')"""
    out = set()
    for p in re.split(r"[/,\-\s.]+", str(text or "").strip()):
        if p in DAY_TOKENS:
            out.add(DAY_TOKENS[p])
    return out


def _sp(cur, name, sql, params=None):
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
        logger.info("nurse brief %s: %s", name, type(e).__name__)
        return []


def collect(conn, today, hw_cfg=None, attendance_on=False, orders_on=False):
    from . import home_weight as hw
    wd = today.weekday()
    d = {"today": today, "roster": [], "checkins": {}, "home": {}, "attend": {}, "orders": []}
    with conn.cursor() as cur:
        pats = _sp(cur, "nb_pat", """SELECT hn, patient_name, schedule_days, dry_weight FROM hd_patient_mapping
                                     WHERE is_active = TRUE""")
        sess = {str(r[0]) for r in _sp(cur, "nb_ses", """SELECT DISTINCT p.hn FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                                                         WHERE s.session_date = %s AND s.status <> 'cancelled'""", (today,))}
        roster = []
        for hn, name, sd, dw in pats:
            if wd in schedule_weekdays(sd) or str(hn) in sess:
                roster.append({"hn": str(hn), "name": name or "", "dw": float(dw) if dw is not None else None})
        roster.sort(key=lambda x: x["name"])
        d["roster"] = roster
        hns = [r["hn"] for r in roster]
        if not hns:
            conn.rollback()
            return d
        for hn, sym, fl, meds, w in _sp(cur, "nb_ci", """SELECT hn, symptoms, flagged, meds_taken, weight_home FROM hd_prehd_checkins
                                                          WHERE checkin_date = %s""", (today,)):
            d["checkins"][str(hn)] = {"symptoms": sym or "", "flagged": bool(fl), "meds": meds or "",
                                      "weight": float(w) if w is not None else None}
        try:
            homes = hw.today_for(cur, hns, today)
            dw = {r["hn"]: r["dw"] for r in roster}
            for hn, h in homes.items():
                a = hw.assess(h["weight"], dw.get(hn), hw.scale_offset(cur, hn), None, hw_cfg or {})
                if a:
                    d["home"][hn] = a
        except Exception as e:  # noqa: BLE001
            logger.info("nurse brief home: %s", type(e).__name__)
            try:
                conn.rollback()
            except Exception:
                pass
        if attendance_on:
            try:
                from . import attendance as att
                cur.execute("SAVEPOINT nb_att")
                d["attend"] = att.day_map(cur, today)
                cur.execute("RELEASE SAVEPOINT nb_att")
            except Exception as e:  # noqa: BLE001
                try:
                    cur.execute("ROLLBACK TO SAVEPOINT nb_att")
                except Exception:
                    pass
                logger.info("nurse brief attendance: %s", type(e).__name__)
    conn.rollback()
    if orders_on:
        try:
            from . import order_ack as oa
            d["orders"] = [o for o in oa.listing(conn, days=2) if o["relayed"] and not o["ack_at"]]
        except Exception as e:  # noqa: BLE001
            logger.info("nurse brief orders: %s", type(e).__name__)
    return d


def _who(r):
    return f"{r['name']} (HN {r['hn']})".strip()


def text(d, base=""):
    roster = d["roster"]
    if not roster:
        return ""
    t = d["today"]
    ci, home, att = d["checkins"], d["home"], d["attend"]
    answered = [r for r in roster if r["hn"] in ci]
    pending = [r for r in roster if r["hn"] not in ci and r["hn"] not in att]
    L = [f"🌅 สรุปเช้าพยาบาล — วัน{THAI_DAYS[t.weekday()]}ที่ {t.day} {THAI_MONTHS[t.month]}",
         f"👥 นัดฟอกวันนี้ {len(roster)} คน · ตอบเช็คอินแล้ว {len(answered)} · ยังไม่ตอบ {len(pending)}"]
    att_rows = [(r, att[r["hn"]]) for r in roster if r["hn"] in att]
    if att_rows:
        L.append(f"\n🙋 แจ้งผ่านเช็คอิน ({len(att_rows)})")
        for r, a in att_rows[:MAX_LIST]:
            L.append(f"• {_who(r)} — {a['status_th']}" + (f" · {a['reason']}" if a.get("reason") else "")
                     + (f" · สะดวก {a['wish']}" if a.get("wish") else "") + (" ✔" if a.get("handled") else " (รอโทรยืนยัน)"))
    watch = []
    for r in roster:
        why = []
        c = ci.get(r["hn"])
        if c and c["flagged"]:
            why.append("🚨 " + c["symptoms"])
        elif c and c["symptoms"] and c["symptoms"] != "ไม่มีอาการผิดปกติ":
            why.append("อาการ: " + c["symptoms"])
        h = home.get(r["hn"])
        if h and h.get("level") in ("warn", "alert"):
            why.append(f"{'🔴' if h['level'] == 'alert' else '🟠'} น้ำหนักบ้าน +{h['gain_kg']:g} กก. ({h['gain_pct']:g}% DW)"
                       + (" UF rate เกิน" if h.get("ufr_over") else ""))
        if c and c["meds"] == "ไม่ครบ":
            why.append("ยาเช้าไม่ครบ")
        if why:
            watch.append((r, why))
    if watch:
        L.append(f"\n🔴 ต้องดูก่อนเริ่มฟอก ({len(watch)})")
        for r, why in watch[:MAX_LIST]:
            L.append(f"• {_who(r)} — " + " · ".join(why))
        if len(watch) > MAX_LIST:
            L.append(f"…และอีก {len(watch) - MAX_LIST} คน (ดูใน Dashboard)")
    if pending:
        L.append(f"\n⏳ ยังไม่ตอบเช็คอิน ({len(pending)})")
        L.append(", ".join(r["name"] or r["hn"] for r in pending[:20]) + (f" …+{len(pending) - 20}" if len(pending) > 20 else ""))
    if d.get("orders"):
        L.append(f"\n✍️ คำสั่งแพทย์ที่ยังไม่มีผู้รับ ({len(d['orders'])})")
        for o in d["orders"][:8]:
            L.append(f"• {o['code']} {o['kind_th']}" + (f" เตียง {o['bed']}" if o.get("bed") else "") + f" (ส่ง {o['sent']})"
                     + f" — ตอบ \"รับคำสั่ง {o['code']}\"")
    if not (att_rows or watch or d.get("orders")):
        L.append("\n✅ ยังไม่มีผู้ป่วยที่ต้องดูเป็นพิเศษจากเช็คอิน")
    L.append("\n📏 น้ำหนักบ้าน = ค่าอ้างอิง · UF คำนวณจากน้ำหนักคลินิกที่พยาบาลยืนยันเท่านั้น")
    if base:
        L.append(f"👉 {base}/hd/dashboard")
    return "\n".join(L)
