"""🗂 ทะเบียนดูแลผู้ป่วย 3 ชุด (แพทย์อนุมัติ 5 ธ.ค. 2569 · ข้อยกเว้นช่วงหยุดเพิ่มฟีเจอร์)

1) 💉 ทะเบียนวัคซีน                  ⚙️ vaccine_register      (ค่าเริ่มต้น ปิด)
2) 🦠 เฝ้าระวังการติดเชื้อเส้นฟอก     ⚙️ access_infection_log  (ค่าเริ่มต้น ปิด)
5) 🫘 สถานะรอปลูกถ่ายไต              ⚙️ transplant_register   (ค่าเริ่มต้น ปิด)

โมดูลแยก: ตารางใหม่ 4 ตาราง (สร้างตอนบูต) · ไม่แตะรอบฟอก · ไม่ส่ง LINE · ไม่แก้ข้อมูลผู้ป่วยเดิม
ไม่มีการลบ: ซ่อนรายการด้วย hidden = TRUE เท่านั้น
ระบบแสดงวันครบกำหนดตามที่เจ้าหน้าที่กรอก (ยกเว้นไข้หวัดใหญ่ = 1 ปีหลังเข็มล่าสุดเมื่อไม่ได้กรอก) — แพทย์เป็นผู้ตัดสินใจ
"""
import logging
from datetime import date, timedelta

logger = logging.getLogger(__name__)

SWITCHES = {"vaccines": "vaccine_register", "infections": "access_infection_log", "transplant": "transplant_register"}

VACCINES = {"hbv": "ไวรัสตับอักเสบบี", "influenza": "ไข้หวัดใหญ่", "pcv": "ปอดอักเสบ PCV", "ppsv23": "ปอดอักเสบ PPSV23",
            "covid": "โควิด-19", "other": "อื่น ๆ"}
CATH_TYPES = {"tunneled": "สายถาวร (Perm cath)", "nontunneled": "สายชั่วคราว (DLC)"}
ACCESS_TYPES = {"tunneled": "สายถาวร (Perm cath)", "nontunneled": "สายชั่วคราว (DLC)", "avf": "AVF", "avg": "AVG"}
INFECTION_TYPES = {"bacteremia": "ติดเชื้อในกระแสเลือด", "exit_site": "ปากแผลสาย", "tunnel": "อุโมงค์สาย",
                   "local": "เฉพาะที่ (AVF/AVG)", "other": "อื่น ๆ"}
INFECTION_OUTCOMES = {"ongoing": "กำลังรักษา", "resolved": "หาย", "removed": "ถอดสาย/ผ่าตัดเส้น", "admitted": "นอนโรงพยาบาล",
                      "unknown": "ไม่ทราบ"}
TX_STATUS = {"not_evaluated": "ยังไม่ได้ประเมิน", "evaluating": "กำลังประเมิน", "listed_active": "ขึ้นทะเบียน (active)",
             "listed_inactive": "ขึ้นทะเบียน (พักชั่วคราว)", "not_candidate": "ไม่เหมาะสม", "declined": "ผู้ป่วยไม่ประสงค์",
             "transplanted": "ปลูกถ่ายแล้ว"}
DUE_SOON_DAYS = 30
FLU_INTERVAL_DAYS = 365

SQL = [
    """CREATE TABLE IF NOT EXISTS hd_vaccinations (
    id SERIAL PRIMARY KEY, patient_id INTEGER NOT NULL, hn VARCHAR(20),
    vaccine VARCHAR(20) NOT NULL, dose_no INTEGER, given_date DATE NOT NULL, next_due DATE,
    place VARCHAR(100), notes VARCHAR(300), recorded_by VARCHAR(100), recorded_at TIMESTAMP DEFAULT NOW(),
    hidden BOOLEAN DEFAULT FALSE, hidden_by VARCHAR(100), hidden_at TIMESTAMP)""",
    "CREATE INDEX IF NOT EXISTS ix_vaccinations_patient ON hd_vaccinations(patient_id, hidden)",
    """CREATE TABLE IF NOT EXISTS hd_catheter_periods (
    id SERIAL PRIMARY KEY, patient_id INTEGER NOT NULL, hn VARCHAR(20),
    cath_type VARCHAR(20) NOT NULL, site VARCHAR(50), inserted_date DATE NOT NULL, removed_date DATE,
    removal_reason VARCHAR(200), notes VARCHAR(300), recorded_by VARCHAR(100), recorded_at TIMESTAMP DEFAULT NOW(),
    hidden BOOLEAN DEFAULT FALSE, hidden_by VARCHAR(100), hidden_at TIMESTAMP)""",
    "CREATE INDEX IF NOT EXISTS ix_catheter_periods_patient ON hd_catheter_periods(patient_id, hidden)",
    """CREATE TABLE IF NOT EXISTS hd_access_infections (
    id SERIAL PRIMARY KEY, patient_id INTEGER NOT NULL, hn VARCHAR(20),
    event_date DATE NOT NULL, access_type VARCHAR(20) NOT NULL, infection_type VARCHAR(20) NOT NULL,
    culture_done BOOLEAN, organism VARCHAR(120), treatment VARCHAR(300), outcome VARCHAR(20),
    notes VARCHAR(300), recorded_by VARCHAR(100), recorded_at TIMESTAMP DEFAULT NOW(),
    hidden BOOLEAN DEFAULT FALSE, hidden_by VARCHAR(100), hidden_at TIMESTAMP)""",
    "CREATE INDEX IF NOT EXISTS ix_access_infections_date ON hd_access_infections(event_date, hidden)",
    """CREATE TABLE IF NOT EXISTS hd_transplant_status (
    id SERIAL PRIMARY KEY, patient_id INTEGER NOT NULL, hn VARCHAR(20),
    status VARCHAR(20) NOT NULL, center VARCHAR(120), listed_date DATE, last_serum_date DATE,
    next_serum_due DATE, next_review_due DATE, notes VARCHAR(300), recorded_by VARCHAR(100), recorded_at TIMESTAMP DEFAULT NOW(),
    hidden BOOLEAN DEFAULT FALSE, hidden_by VARCHAR(100), hidden_at TIMESTAMP)""",
    "CREATE INDEX IF NOT EXISTS ix_transplant_status_patient ON hd_transplant_status(patient_id, hidden)",
]
TABLES = {"vaccines": "hd_vaccinations", "catheters": "hd_catheter_periods", "infections": "hd_access_infections",
          "transplant": "hd_transplant_status"}
KIND_SWITCH = {"vaccines": "vaccines", "catheters": "infections", "infections": "infections", "transplant": "transplant"}


def enabled(get_setting, kind):
    """สวิตช์ของทะเบียน (vaccines / infections / transplant) — อ่านไม่ได้ = ปิด"""
    try:
        return str(get_setting(SWITCHES[kind], "off") or "off").strip().lower() in ("on", "true", "1", "yes")
    except Exception:
        return False


def status(get_setting):
    return {k: enabled(get_setting, k) for k in SWITCHES}


# ── ตัวช่วยตรวจข้อมูล ─────────────────────────────────────────────────────
def _d(v, required=False, label="วันที่", today=None, allow_future=False):
    s = str(v or "").strip()[:10]
    if not s:
        if required:
            raise ValueError(f"ต้องระบุ{label}")
        return None
    try:
        out = date.fromisoformat(s)
    except ValueError:
        raise ValueError(f"{label}ไม่ถูกต้อง")
    if out.year < 1990:
        raise ValueError(f"{label}ไม่ถูกต้อง")
    if not allow_future and today and out > today:
        raise ValueError(f"{label}เป็นวันในอนาคตไม่ได้")
    return out


def _t(v, n):
    s = str(v or "").strip()
    return s[:n] or None


def _choice(v, table, label):
    s = str(v or "").strip().lower()
    if s not in table:
        raise ValueError(f"ต้องเลือก{label}")
    return s


def validate_vaccine(body, today):
    try:
        c = {"vaccine": _choice(body.get("vaccine"), VACCINES, "ชนิดวัคซีน"),
             "given_date": _d(body.get("given_date"), True, "วันที่ฉีด", today),
             "next_due": _d(body.get("next_due"), False, "วันครบกำหนดครั้งถัดไป", today, allow_future=True),
             "place": _t(body.get("place"), 100), "notes": _t(body.get("notes"), 300), "dose_no": None}
        dn = str(body.get("dose_no") or "").strip()
        if dn:
            if not dn.isdigit() or not 1 <= int(dn) <= 10:
                raise ValueError("เข็มที่ ต้องเป็นเลข 1–10")
            c["dose_no"] = int(dn)
        if c["next_due"] and c["next_due"] <= c["given_date"]:
            raise ValueError("วันครบกำหนดครั้งถัดไปต้องอยู่หลังวันที่ฉีด")
        return c, None
    except ValueError as e:
        return None, str(e)


def validate_catheter(body, today):
    try:
        c = {"cath_type": _choice(body.get("cath_type"), CATH_TYPES, "ชนิดสาย"),
             "inserted_date": _d(body.get("inserted_date"), True, "วันที่ใส่สาย", today),
             "removed_date": _d(body.get("removed_date"), False, "วันที่ถอดสาย", today),
             "site": _t(body.get("site"), 50), "removal_reason": _t(body.get("removal_reason"), 200),
             "notes": _t(body.get("notes"), 300)}
        if c["removed_date"] and c["removed_date"] < c["inserted_date"]:
            raise ValueError("วันที่ถอดสายต้องไม่ก่อนวันที่ใส่สาย")
        return c, None
    except ValueError as e:
        return None, str(e)


def validate_infection(body, today):
    try:
        c = {"event_date": _d(body.get("event_date"), True, "วันที่พบการติดเชื้อ", today),
             "access_type": _choice(body.get("access_type"), ACCESS_TYPES, "ชนิดเส้นฟอก"),
             "infection_type": _choice(body.get("infection_type"), INFECTION_TYPES, "ชนิดการติดเชื้อ"),
             "outcome": _choice(body.get("outcome") or "ongoing", INFECTION_OUTCOMES, "ผลลัพธ์"),
             "organism": _t(body.get("organism"), 120), "treatment": _t(body.get("treatment"), 300),
             "notes": _t(body.get("notes"), 300)}
        cd = body.get("culture_done")
        c["culture_done"] = None if cd in (None, "") else str(cd).strip().lower() in ("1", "true", "yes", "on")
        return c, None
    except ValueError as e:
        return None, str(e)


def validate_transplant(body, today):
    try:
        c = {"status": _choice(body.get("status"), TX_STATUS, "สถานะ"),
             "center": _t(body.get("center"), 120),
             "listed_date": _d(body.get("listed_date"), False, "วันที่ขึ้นทะเบียน", today),
             "last_serum_date": _d(body.get("last_serum_date"), False, "วันที่ส่งเลือดล่าสุด", today),
             "next_serum_due": _d(body.get("next_serum_due"), False, "วันครบกำหนดส่งเลือด", today, allow_future=True),
             "next_review_due": _d(body.get("next_review_due"), False, "วันครบกำหนดประเมินซ้ำ", today, allow_future=True),
             "notes": _t(body.get("notes"), 300)}
        return c, None
    except ValueError as e:
        return None, str(e)


# ── ฐานข้อมูล ─────────────────────────────────────────────────────────────
def patient_by_hn(cur, hn):
    """→ (id, hn, name) ของผู้ป่วยในทะเบียน HD หรือ None"""
    cur.execute("SELECT id, hn, patient_name FROM hd_patient_mapping WHERE hn = %s", (str(hn or "").strip(),))
    return cur.fetchone()


def insert(cur, kind, patient, clean, by):
    """เพิ่ม 1 รายการ → id · kind ต้องเป็นคีย์ของ TABLES (ชื่อตาราง/คอลัมน์มาจากโค้ดเท่านั้น)"""
    table = TABLES[kind]
    cols = ["patient_id", "hn"] + list(clean.keys()) + ["recorded_by"]
    vals = [patient[0], patient[1]] + list(clean.values()) + [str(by or "")[:100]]
    cur.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING id", vals)
    return cur.fetchone()[0]


def hide(cur, kind, row_id, by):
    """ซ่อนรายการ (ไม่ลบ) → True เมื่อซ่อนได้ 1 แถว"""
    cur.execute(f"UPDATE {TABLES[kind]} SET hidden = TRUE, hidden_by = %s, hidden_at = NOW() "
                "WHERE id = %s AND hidden = FALSE", (str(by or "")[:100], int(row_id)))
    return cur.rowcount == 1


def vaccine_edit(cur, row_id, clean, by):
    """แก้ไขรายการวัคซีน (7 ธ.ค. 2569 · แพทย์อนุมัติ) — ไม่เขียนทับ: ซ่อนรายการเดิม แล้วเพิ่มรายการใหม่ที่แก้แล้ว
    (ผู้ป่วยคนเดิมเสมอ — เปลี่ยน HN ไม่ได้) → id ใหม่ หรือ None เมื่อไม่พบ/ซ่อนไปแล้ว"""
    cur.execute("SELECT patient_id, hn FROM hd_vaccinations WHERE id = %s AND hidden = FALSE", (int(row_id),))
    r = cur.fetchone()
    if not r:
        return None
    if not hide(cur, "vaccines", row_id, f"{str(by or '')[:80]} (แก้ไข)"):
        return None
    return insert(cur, "vaccines", (r[0], r[1]), clean, by)


def parse_removed(body, today):
    """→ (วันที่ถอดสาย, ข้อความผิดพลาด)"""
    try:
        return _d(body.get("removed_date"), True, "วันที่ถอดสาย", today), None
    except ValueError as e:
        return None, str(e)


def close_catheter(cur, row_id, removed_date, reason):
    cur.execute("""UPDATE hd_catheter_periods SET removed_date = %s, removal_reason = %s
                   WHERE id = %s AND hidden = FALSE AND removed_date IS NULL AND inserted_date <= %s""",
                (removed_date, _t(reason, 200), int(row_id), removed_date))
    return cur.rowcount == 1


def _iso(v):
    return v.isoformat() if v else None


def _active_patients(cur):
    cur.execute("SELECT id, hn, patient_name FROM hd_patient_mapping WHERE is_active = TRUE ORDER BY patient_name NULLS LAST, hn")
    return cur.fetchall()


# ── 1) วัคซีน ─────────────────────────────────────────────────────────────
def due_state(due, today):
    if not due:
        return "none"
    if due < today:
        return "overdue"
    if due <= today + timedelta(days=DUE_SOON_DAYS):
        return "soon"
    return "ok"


def vaccine_status(records, today):
    """records = [{vaccine, given_date, next_due, dose_no}] ของผู้ป่วย 1 คน → {vaccine: {last, doses, due, state}}
    วันครบกำหนด = ค่าที่กรอกในเข็มล่าสุด · ไข้หวัดใหญ่ที่ไม่ได้กรอก = 1 ปีหลังเข็มล่าสุด"""
    out = {}
    for r in sorted(records, key=lambda x: x["given_date"]):
        s = out.setdefault(r["vaccine"], {"doses": 0})
        s["doses"] += 1
        s["last"] = r["given_date"]
        s["due"] = r.get("next_due")
    for v, s in out.items():
        if not s.get("due") and v == "influenza":
            s["due"] = s["last"] + timedelta(days=FLU_INTERVAL_DAYS)
        s["state"] = due_state(s.get("due"), today) if s.get("due") else "ok"
    return out


def vaccine_board(cur, today):
    pts = _active_patients(cur)
    cur.execute("""SELECT id, patient_id, vaccine, dose_no, given_date, next_due, place, notes, recorded_by
                   FROM hd_vaccinations WHERE hidden = FALSE ORDER BY given_date""")
    by_pt = {}
    for r in cur.fetchall():
        by_pt.setdefault(r[1], []).append({"id": r[0], "vaccine": r[2], "dose_no": r[3], "given_date": r[4], "next_due": r[5],
                                           "place": r[6], "notes": r[7], "recorded_by": r[8]})
    rows, summary = [], {"patients": len(pts), "overdue": 0, "soon": 0, "no_flu": 0, "no_hbv": 0}
    for pid, hn, name in pts:
        recs = by_pt.get(pid, [])
        st = vaccine_status(recs, today)
        states = [s["state"] for s in st.values()]
        worst = "overdue" if "overdue" in states else "soon" if "soon" in states else "ok" if states else "none"
        if worst in ("overdue", "soon"):
            summary[worst] += 1
        if "influenza" not in st:
            summary["no_flu"] += 1
        if "hbv" not in st:
            summary["no_hbv"] += 1
        rows.append({"hn": hn, "name": name or "", "worst": worst,
                     "status": {v: {"doses": s["doses"], "last": _iso(s["last"]), "due": _iso(s.get("due")), "state": s["state"]}
                                for v, s in st.items()},
                     "records": [{"id": x["id"], "vaccine": x["vaccine"], "dose_no": x["dose_no"], "given_date": _iso(x["given_date"]),
                                  "next_due": _iso(x["next_due"]), "place": x["place"], "notes": x["notes"],
                                  "recorded_by": x["recorded_by"]} for x in recs]})
    return {"rows": rows, "summary": summary, "vaccines": VACCINES}


# ── 2) ติดเชื้อเส้นฟอก ────────────────────────────────────────────────────
def catheter_days(periods, start, end):
    """จำนวนวันใส่สายในช่วง [start, end] (นับทั้งวันต้นและวันปลาย) · periods = [(inserted_date, removed_date|None)]"""
    total = 0
    for ins, rem in periods:
        a = max(ins, start)
        b = min(rem or end, end)
        if b >= a:
            total += (b - a).days + 1
    return total


def rate_per_1000(events, days):
    """อัตราต่อ 1,000 วันใส่สาย — ไม่มีวันใส่สาย = None (คำนวณไม่ได้)"""
    if not days:
        return None
    return round(events * 1000.0 / days, 2)


def infection_board(cur, today, months=12):
    months = max(1, min(int(months or 12), 36))
    start = today - timedelta(days=round(months * 30.44))
    cur.execute("""SELECT c.id, c.hn, p.patient_name, c.cath_type, c.site, c.inserted_date, c.removed_date, c.removal_reason, c.notes
                   FROM hd_catheter_periods c LEFT JOIN hd_patient_mapping p ON p.id = c.patient_id
                   WHERE c.hidden = FALSE ORDER BY c.removed_date NULLS FIRST, c.inserted_date DESC""")
    caths = cur.fetchall()
    cur.execute("""SELECT i.id, i.hn, p.patient_name, i.event_date, i.access_type, i.infection_type, i.culture_done, i.organism,
                          i.treatment, i.outcome, i.notes, i.recorded_by
                   FROM hd_access_infections i LEFT JOIN hd_patient_mapping p ON p.id = i.patient_id
                   WHERE i.hidden = FALSE AND i.event_date BETWEEN %s AND %s ORDER BY i.event_date DESC""", (start, today))
    evs = cur.fetchall()
    days = catheter_days([(c[5], c[6]) for c in caths], start, today)
    cath_ev = [e for e in evs if e[4] in CATH_TYPES]
    bsi = sum(1 for e in cath_ev if e[5] == "bacteremia")
    by_type = {}
    for e in evs:
        by_type[e[5]] = by_type.get(e[5], 0) + 1
    return {
        "period": {"start": start.isoformat(), "end": today.isoformat(), "months": months},
        "summary": {"events": len(evs), "catheter_events": len(cath_ev), "catheter_bsi": bsi, "catheter_days": days,
                    "open_catheters": sum(1 for c in caths if not c[6]),
                    "bsi_rate_per_1000": rate_per_1000(bsi, days), "any_rate_per_1000": rate_per_1000(len(cath_ev), days),
                    "by_type": by_type},
        "catheters": [{"id": c[0], "hn": c[1], "name": c[2] or "", "cath_type": c[3], "site": c[4], "inserted_date": _iso(c[5]),
                       "removed_date": _iso(c[6]), "removal_reason": c[7], "notes": c[8],
                       "days": catheter_days([(c[5], c[6])], c[5], today)} for c in caths],
        "events": [{"id": e[0], "hn": e[1], "name": e[2] or "", "event_date": _iso(e[3]), "access_type": e[4], "infection_type": e[5],
                    "culture_done": e[6], "organism": e[7], "treatment": e[8], "outcome": e[9], "notes": e[10],
                    "recorded_by": e[11]} for e in evs],
        "labels": {"cath": CATH_TYPES, "access": ACCESS_TYPES, "infection": INFECTION_TYPES, "outcome": INFECTION_OUTCOMES},
        "note": "อัตรา = จำนวนครั้ง ÷ วันใส่สายที่บันทึกไว้ × 1,000 — จะถูกต้องเมื่อบันทึกวันใส่/ถอดสายครบทุกราย",
    }


# ── 5) รอปลูกถ่ายไต ───────────────────────────────────────────────────────
def transplant_board(cur, today):
    pts = _active_patients(cur)
    cur.execute("""SELECT DISTINCT ON (patient_id) patient_id, id, status, center, listed_date, last_serum_date, next_serum_due,
                          next_review_due, notes, recorded_by, recorded_at
                   FROM hd_transplant_status WHERE hidden = FALSE ORDER BY patient_id, recorded_at DESC, id DESC""")
    cur_by = {r[0]: r for r in cur.fetchall()}
    rows, counts, due = [], {k: 0 for k in TX_STATUS}, {"serum_overdue": 0, "serum_soon": 0, "review_overdue": 0, "review_soon": 0}
    counts["unset"] = 0
    for pid, hn, name in pts:
        r = cur_by.get(pid)
        if not r:
            counts["unset"] += 1
            rows.append({"hn": hn, "name": name or "", "status": None})
            continue
        counts[r[2]] = counts.get(r[2], 0) + 1
        listed = r[2] in ("listed_active", "listed_inactive", "evaluating")
        ss = due_state(r[6], today) if listed else "none"
        rs = due_state(r[7], today) if listed else "none"
        for key, st in (("serum", ss), ("review", rs)):
            if st in ("overdue", "soon"):
                due[f"{key}_{st}"] += 1
        rows.append({"hn": hn, "name": name or "", "id": r[1], "status": r[2], "center": r[3], "listed_date": _iso(r[4]),
                     "last_serum_date": _iso(r[5]), "next_serum_due": _iso(r[6]), "serum_state": ss,
                     "next_review_due": _iso(r[7]), "review_state": rs, "notes": r[8], "recorded_by": r[9],
                     "recorded_at": r[10].date().isoformat() if r[10] else None})
    return {"rows": rows, "summary": {"patients": len(pts), "counts": counts, "due": due}, "labels": TX_STATUS}
