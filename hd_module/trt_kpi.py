"""8 ธ.ค. 2569 — 📊 ตารางตัวชี้วัดคุณภาพหน่วยไตเทียมรายเดือน 12 เดือน (แพทย์อนุมัติ 8 ธ.ค. 2569 ข้อ 2)

⚙️ trt_kpi (ค่าเริ่มต้น off) · อ่านอย่างเดียวทั้งหมด ไม่บันทึก ไม่ส่ง LINE ไม่มีข้อมูลรายบุคคลในผลลัพธ์
3 กลุ่ม: กระบวนการ (ตรวจครบตามรอบ) · คุณภาพ (ค่าแล็บเทียบเกณฑ์) · ผลลัพธ์ (ภาวะแทรกซ้อน/เสียชีวิต/ติดเชื้อ)
- ตัวหาร = ผู้ป่วยที่ฟอกเสร็จอย่างน้อย 1 รอบในเดือนนั้น (ผลลัพธ์รายรอบ: ตัวหาร = รอบที่มี Work Sheet)
- ค่าแล็บใช้ "ค่าเฉลี่ยย้อนหลัง 3 เดือนถึงสิ้นเดือน" ของแต่ละคน
- ไม่มีข้อมูล = None (หน้าจอแสดง "ยังไม่มีข้อมูล") — ไม่เดา ไม่เติมศูนย์
⚠ เกณฑ์ตัดตั้งต้น (CUTOFFS) เป็นค่าชั่วคราว รอแพทย์ยืนยันตามเกณฑ์ ตรต. — ปรับได้ที่ ⚙️ trt_kpi_cutoffs
⚠ เป้าหมาย (%) ไม่มีค่าตั้งต้น — ว่างไว้จนกว่าแพทย์จะกรอกที่ ⚙️ trt_kpi_targets
"""
import logging
from datetime import date, datetime, timedelta, timezone

logger = logging.getLogger(__name__)

SWITCH = "trt_kpi"
CUTOFFS = {"hb_low": 10.0, "hb_high": 13.0, "ferritin_low": 100.0, "tsat_low": 20.0, "ca_high": 10.2, "phos_high": 5.5,
           "pth_high": 600.0, "albumin_low": 3.5, "urr_low": 65.0, "ktv_low": 1.2, "cath_days": 90.0,
           "m_routine": 3.0, "m_adequacy": 3.0, "m_pth": 6.0, "m_iron": 3.0, "m_viral": 6.0}
LAB_FIELDS = ["hb", "ferritin", "tsat", "ca", "phos", "pth", "albumin", "ktv", "urr"]
TXT_FIELDS = ["hbsag", "antihcv", "antihbs"]
WS_TICKS = [("o_hypotension", "comp_hypotension", "ความดันตกระหว่างฟอก"), ("o_hypertension", "comp_hypertension", "ความดันสูงระหว่างฟอก"),
            ("o_fever", "comp_fever_chill", "ไข้ / หนาวสั่น"), ("o_cramp", "comp_muscle_cramp", "ตะคริว")]


def enabled(get_setting):
    try:
        return str(get_setting(SWITCH, "off") or "off").strip().lower() in ("on", "1", "true", "yes")
    except Exception:  # noqa: BLE001
        return False


def parse_kv(raw, allowed=None, lo=0.0, hi=100000.0):
    """'hb_low=10, hb_high=13' → {key: float} · ข้ามรายการที่อ่านไม่ได้/อยู่นอกช่วง/ไม่รู้จัก"""
    out = {}
    for part in str(raw or "").replace(";", ",").replace("\n", ",").split(","):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip().lower()
        if allowed is not None and k not in allowed:
            continue
        try:
            f = float(v.strip())
        except ValueError:
            continue
        if lo <= f <= hi:
            out[k] = f
    return out


def cutoffs(raw=None):
    c = dict(CUTOFFS)
    c.update(parse_kv(raw, allowed=set(CUTOFFS), lo=0.01))
    return c


def indicators(c):
    """รายการตัวชี้วัด (ลำดับคงที่) → [{key, group, label, unit, lower_better}]"""
    g = lambda x: f"{x:g}"   # noqa: E731
    P, Q, O = "process", "quality", "outcome"
    return [
        {"key": "p_md", "group": P, "label": "แพทย์โรคไตทบทวนประจำเดือน", "lower_better": False},
        {"key": "p_routine", "group": P, "label": f"ตรวจแล็บประจำ (Hb, Ca, P, Albumin) ภายใน {g(c['m_routine'])} เดือน", "lower_better": False},
        {"key": "p_adequacy", "group": P, "label": f"ตรวจ Kt/V หรือ URR ภายใน {g(c['m_adequacy'])} เดือน", "lower_better": False},
        {"key": "p_pth", "group": P, "label": f"ตรวจ iPTH ภายใน {g(c['m_pth'])} เดือน", "lower_better": False},
        {"key": "p_iron", "group": P, "label": f"ตรวจ Ferritin และ TSAT ภายใน {g(c['m_iron'])} เดือน", "lower_better": False},
        {"key": "p_viral", "group": P, "label": f"ตรวจ HBsAg และ Anti-HCV ภายใน {g(c['m_viral'])} เดือน", "lower_better": False},
        {"key": "p_ecg", "group": P, "label": "ECG ปีละครั้ง", "lower_better": False, "nodata": "ระบบยังไม่ได้เก็บข้อมูลนี้"},
        {"key": "p_cxr", "group": P, "label": "CXR ปีละครั้ง", "lower_better": False, "nodata": "ระบบยังไม่ได้เก็บข้อมูลนี้"},
        {"key": "q_hb_low", "group": Q, "label": f"Hb < {g(c['hb_low'])} (ผู้ป่วยที่ได้ ESA)", "lower_better": True},
        {"key": "q_hb_high", "group": Q, "label": f"Hb > {g(c['hb_high'])} (ผู้ป่วยที่ได้ ESA)", "lower_better": True},
        {"key": "q_ferritin", "group": Q, "label": f"Ferritin < {g(c['ferritin_low'])}", "lower_better": True},
        {"key": "q_tsat", "group": Q, "label": f"TSAT < {g(c['tsat_low'])}%", "lower_better": True},
        {"key": "q_ca", "group": Q, "label": f"Ca > {g(c['ca_high'])}", "lower_better": True},
        {"key": "q_phos", "group": Q, "label": f"P > {g(c['phos_high'])}", "lower_better": True},
        {"key": "q_pth", "group": Q, "label": f"iPTH > {g(c['pth_high'])}", "lower_better": True},
        {"key": "q_albumin", "group": Q, "label": f"Albumin < {g(c['albumin_low'])}", "lower_better": True},
        {"key": "q_urr", "group": Q, "label": f"URR < {g(c['urr_low'])}%", "lower_better": True},
        {"key": "q_ktv", "group": Q, "label": f"Kt/V < {g(c['ktv_low'])}", "lower_better": True},
        {"key": "q_avf", "group": Q, "label": "ใช้ AVF หรือ AVG (เฉพาะเดือนปัจจุบัน)", "lower_better": False},
        {"key": "q_cath", "group": Q, "label": f"สายชั่วคราวนานเกิน {g(c['cath_days'])} วัน", "lower_better": True},
        {"key": "o_hypotension", "group": O, "label": "ความดันตกระหว่างฟอก (% ของรอบ)", "lower_better": True},
        {"key": "o_hypertension", "group": O, "label": "ความดันสูงระหว่างฟอก (% ของรอบ)", "lower_better": True},
        {"key": "o_fever", "group": O, "label": "ไข้ / หนาวสั่น (% ของรอบ)", "lower_better": True},
        {"key": "o_cramp", "group": O, "label": "ตะคริว (% ของรอบ)", "lower_better": True},
        {"key": "o_death", "group": O, "label": "เสียชีวิต (% ของผู้ป่วยในเดือน)", "lower_better": True},
        {"key": "o_va_inf", "group": O, "label": "ติดเชื้อเส้นฟอก (ครั้ง ต่อผู้ป่วย 100 คน)", "lower_better": True},
        {"key": "o_admit", "group": O, "label": "นอนโรงพยาบาล", "lower_better": True, "nodata": "ระบบยังไม่ได้เก็บข้อมูลนี้"},
    ]


def _add_months(d, n):
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return date(y, m + 1, 1)


def cell(num, den):
    """→ {num, den, pct} หรือ None เมื่อไม่มีตัวหาร"""
    if not den:
        return None
    return {"num": int(num), "den": int(den), "pct": round(num * 100.0 / den, 1)}


def month_cells(c, pats, esa, labs, start, nxt):
    """ตัวชี้วัดจากแล็บของ 1 เดือน (ฟังก์ชันบริสุทธิ์)
    pats = set(patient_id ที่ฟอกในเดือน) · esa = set(patient_id ที่มียา ESA) · labs = {pid: [(lab_date, {field: value})]} เรียงวันที่
    → {key: cell}"""
    out = {}
    n = len(pats)

    def has(pid, fields, months, any_of=False):
        lo = _add_months(nxt, -int(months))
        got = set()
        for d, v in labs.get(pid, ()):
            if lo <= d < nxt:
                got.update(f for f in fields if v.get(f) not in (None, ""))
        return bool(got) if any_of else got >= set(fields)

    out["p_routine"] = cell(sum(1 for p in pats if has(p, ["hb", "ca", "phos", "albumin"], c["m_routine"])), n)
    out["p_adequacy"] = cell(sum(1 for p in pats if has(p, ["ktv", "urr"], c["m_adequacy"], any_of=True)), n)
    out["p_pth"] = cell(sum(1 for p in pats if has(p, ["pth"], c["m_pth"])), n)
    out["p_iron"] = cell(sum(1 for p in pats if has(p, ["ferritin", "tsat"], c["m_iron"])), n)
    out["p_viral"] = cell(sum(1 for p in pats if has(p, ["hbsag", "antihcv"], c["m_viral"])), n)

    lo3 = _add_months(nxt, -3)

    def mean(pid, f):
        xs = [float(v[f]) for d, v in labs.get(pid, ()) if lo3 <= d < nxt and v.get(f) is not None]
        if f == "hb":
            xs = [x for x in xs if 3.0 <= x <= 20.0]      # กติกา Hb ชุดเดียว (hb_source): นอกช่วง 3–20 = น่าสงสัย ไม่นำมาคิด
        return sum(xs) / len(xs) if xs else None

    def q(key, f, test, group=None):
        vals = [m for m in (mean(p, f) for p in (group if group is not None else pats)) if m is not None]
        out[key] = cell(sum(1 for m in vals if test(m)), len(vals))

    on_esa = pats & esa
    q("q_hb_low", "hb", lambda m: m < c["hb_low"], on_esa)
    q("q_hb_high", "hb", lambda m: m > c["hb_high"], on_esa)
    q("q_ferritin", "ferritin", lambda m: m < c["ferritin_low"])
    q("q_tsat", "tsat", lambda m: m < c["tsat_low"])
    q("q_ca", "ca", lambda m: m > c["ca_high"])
    q("q_phos", "phos", lambda m: m > c["phos_high"])
    q("q_pth", "pth", lambda m: m > c["pth_high"])
    q("q_albumin", "albumin", lambda m: m < c["albumin_low"])
    q("q_urr", "urr", lambda m: m < c["urr_low"])
    q("q_ktv", "ktv", lambda m: m < c["ktv_low"])
    return out


def access_kind(s):
    """ข้อความเส้นฟอก → 'avf' | 'avg' | 'cath' | None"""
    t = str(s or "").strip().lower()
    if not t:
        return None
    if "avg" in t or "graft" in t:
        return "avg"
    if "avf" in t or "fistula" in t:
        return "avf"
    if "cath" in t or "dlc" in t or "perm" in t or "สาย" in t:
        return "cath"
    return None


def _thai_today():
    return (datetime.now(timezone.utc) + timedelta(hours=7)).date()


def _opt(cur, name, sql, params):
    """อ่านแหล่งข้อมูลเสริมใน SAVEPOINT — ไม่มีตาราง/คอลัมน์ = None (ไม่ล้มทั้งรายงาน)"""
    cur.execute(f"SAVEPOINT {name}")
    try:
        cur.execute(sql, params)
        rows = cur.fetchall()
        cur.execute(f"RELEASE SAVEPOINT {name}")
        return rows
    except Exception as e:  # noqa: BLE001
        cur.execute(f"ROLLBACK TO SAVEPOINT {name}")
        logger.info("trt kpi: %s unavailable: %s", name, type(e).__name__)
        return None


def report(conn, year, cutoff_raw=None, target_raw=None, today=None):
    """ตาราง 12 เดือนของปี → dict · transaction อ่านอย่างเดียว"""
    today = today or _thai_today()
    c = cutoffs(cutoff_raw)
    inds = indicators(c)
    targets = parse_kv(target_raw, allowed={i["key"] for i in inds}, lo=0.0, hi=100.0)
    y0, y1 = date(year, 1, 1), date(year + 1, 1, 1)
    months = [date(year, m, 1) for m in range(1, 13)]
    rows = {i["key"]: [None] * 12 for i in inds}
    counts = [None] * 12
    try:
        with conn.cursor() as cur:
            try:
                cur.execute("SET TRANSACTION READ ONLY")
            except Exception:  # noqa: BLE001
                conn.rollback()
            cur.execute("""SELECT date_trunc('month', session_date)::date, patient_id, COUNT(*) FROM hd_sessions
                           WHERE status = 'completed' AND session_date >= %s AND session_date < %s GROUP BY 1, 2""", (y0, y1))
            by_m = {}
            for m, pid, n in cur.fetchall():
                by_m.setdefault(m, {})[pid] = n
            cur.execute("SELECT id, COALESCE(esa_drug, ''), COALESCE(vascular_access, ''), is_active FROM hd_patient_mapping")
            pm = {r[0]: r for r in cur.fetchall()}
            esa = {pid for pid, r in pm.items() if r[1].strip()}
            cols = LAB_FIELDS + TXT_FIELDS
            lab_rows = _opt(cur, "tk_labs", f"SELECT patient_id, lab_date, {', '.join(cols)} FROM hd_labs "
                            "WHERE lab_date >= %s AND lab_date < %s ORDER BY lab_date", (_add_months(y0, -6), y1)) or []
            labs = {}
            for r in lab_rows:
                if r[1] is None:
                    continue
                labs.setdefault(r[0], []).append((r[1], dict(zip(cols, r[2:]))))
            tick_sql = ", ".join(f"COUNT(*) FILTER (WHERE w.{col})" for _, col, _ in WS_TICKS)
            ws = _opt(cur, "tk_ws", f"""SELECT date_trunc('month', s.session_date)::date, COUNT(*), {tick_sql}
                                        FROM hd_sessions s JOIN hd_worksheet_data w ON w.session_id = s.id
                                        WHERE s.status = 'completed' AND s.session_date >= %s AND s.session_date < %s GROUP BY 1""", (y0, y1))
            deaths = _opt(cur, "tk_death", """SELECT date_trunc('month', event_date)::date, COUNT(*) FROM hd_patient_outcomes
                                             WHERE outcome = 'death' AND COALESCE(reverted, FALSE) = FALSE
                                               AND event_date >= %s AND event_date < %s GROUP BY 1""", (y0, y1))
            infs = _opt(cur, "tk_inf", """SELECT date_trunc('month', event_date)::date, COUNT(*) FROM hd_access_infections
                                         WHERE COALESCE(hidden, FALSE) = FALSE AND event_date >= %s AND event_date < %s GROUP BY 1""", (y0, y1))
            caths = _opt(cur, "tk_cath", """SELECT patient_id, inserted_date, removed_date FROM hd_catheter_periods
                                           WHERE COALESCE(hidden, FALSE) = FALSE AND cath_type = 'nontunneled' AND inserted_date IS NOT NULL""", ())
            md = None
            cur.execute("SELECT to_regclass('hd_md_reviews')")
            if (cur.fetchone() or [None])[0]:
                md = _opt(cur, "tk_md", """SELECT month, COUNT(DISTINCT patient_id) FROM hd_md_reviews
                                          WHERE hidden = FALSE AND month >= %s AND month < %s GROUP BY 1""", (y0, y1))
    finally:
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
    ws_m = {r[0]: r for r in (ws or [])}
    death_m = dict(deaths) if deaths is not None else None
    inf_m = dict(infs) if infs is not None else None
    md_m = dict(md) if md is not None else None
    cur_m = today.replace(day=1)
    for i, m in enumerate(months):
        if m > cur_m:
            continue                                         # เดือนที่ยังมาไม่ถึง = ว่าง
        pats = set(by_m.get(m, {}))
        counts[i] = {"patients": len(pats), "sessions": sum(by_m.get(m, {}).values())}
        if not pats:
            continue
        nxt = _add_months(m, 1)
        for k, v in month_cells(c, pats, esa, labs, m, nxt).items():
            rows[k][i] = v
        if md_m is not None:
            rows["p_md"][i] = cell(md_m.get(m, 0), len(pats))
        w = ws_m.get(m)
        if w:
            for j, (key, _col, _l) in enumerate(WS_TICKS):
                rows[key][i] = cell(w[2 + j] or 0, w[1])
        if death_m is not None:
            rows["o_death"][i] = cell(death_m.get(m, 0), len(pats))
        if inf_m is not None:
            rows["o_va_inf"][i] = cell(inf_m.get(m, 0), len(pats))
        if caths is not None:
            last = min(nxt - timedelta(days=1), today)
            long_ = {pid for pid, ins, rem in caths
                     if pid in pats and ins <= last and (rem is None or rem > last) and (last - ins).days > c["cath_days"]}
            rows["q_cath"][i] = cell(len(long_), len(pats))
        if m == cur_m:                                       # เส้นฟอกมีแต่ค่าปัจจุบัน ไม่มีประวัติรายเดือน
            kinds = [access_kind(pm[p][2]) for p in pats if p in pm]
            known = [k for k in kinds if k]
            rows["q_avf"][i] = cell(sum(1 for k in known if k in ("avf", "avg")), len(known))
    for ind in inds:
        ind["cells"] = rows[ind["key"]]
        ind["target"] = targets.get(ind["key"])
    return {"year": year, "months": [m.isoformat()[:7] for m in months], "counts": counts, "indicators": inds,
            "cutoffs": c, "cutoffs_confirmed": bool(str(cutoff_raw or "").strip()),
            "notes": ["เกณฑ์ตัดเป็นค่าตั้งต้นชั่วคราว รอแพทย์ยืนยันตามเกณฑ์ ตรต." if not str(cutoff_raw or "").strip()
                      else "ใช้เกณฑ์ตัดที่แพทย์ตั้งไว้ในหน้าตั้งค่า",
                      "ค่าแล็บใช้ค่าเฉลี่ยย้อนหลัง 3 เดือนของแต่ละคน · ตัวหารคือผู้ป่วยที่มีผลตรวจ",
                      "ภาวะแทรกซ้อนนับจากช่องติ๊กใน Work Sheet · ตัวหารคือรอบที่มี Work Sheet",
                      "ช่องว่าง = ยังไม่มีข้อมูล (ไม่ได้แปลว่า 0)"]}
