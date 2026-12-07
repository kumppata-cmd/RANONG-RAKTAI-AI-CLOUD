"""🪞 เงาสอง (Digital Clone of the physician's decision style) — 29 พ.ย. 2569.

The unit already records *every* physician decision in structured form:
ESA-Autopilot proposals (approve/reject + what), Dry-Weight proposals,
Lab-to-Order proposals (iron / binder / PTH / vit D / HBV), หมอเงา findings
(ack / dismiss) and medication orders.  เงาสอง turns those into a personal
"decision signature":

  stage 1  decision ledger  — one row per decision + a clinical snapshot of the
           patient *at that moment* (labs, DW, IDWG, IDH rate, ESA dose …)
  stage 2  similar-case matcher — k-nearest neighbours on per-domain features
           → "normally you do X here (n cases, y % agree)" with the 3 most
           similar past cases as the reason; optional LLM summary of the
           pattern in plain Thai (ai_text, no temperature)
  stage 3  shadow mode — every pending proposal gets a *prediction first*;
           when the physician decides, the prediction is reconciled and the
           agreement % per domain is tracked.  Nothing is shown outside the
           physician page until a domain reaches the gate (default 80 %).

Design rules (same as the rest of the 28–29 Nov set)
- Switch ⚙️ shadow_clone, default off.  Everything is additive: new tables
  only (hd_clone_decisions / hd_clone_predictions / hd_clone_patterns), no
  changes to any existing table or flow, no server.py.
- Suggest-only.  เงาสอง never orders, changes or approves anything.
- Deterministic and explainable: every prediction carries its neighbours.
- Robust: every source query is wrapped in a savepoint; a missing table or
  column skips that source and never aborts the run.
"""
import json
import logging
import math
import re
from datetime import date, datetime, timedelta, timezone

logger = logging.getLogger(__name__)

SETTING_KEY = "shadow_clone"
MIN_CASES_KEY = "shadow_clone_min_cases"
GATE_KEY = "shadow_clone_gate"
PHYSICIAN_KEY = "shadow_clone_physician"
DEFAULT_MIN_CASES = 5
DEFAULT_GATE = 80
K_NEIGHBOURS = 5

DECISIONS_SQL = """
CREATE TABLE IF NOT EXISTS hd_clone_decisions (
    id SERIAL PRIMARY KEY,
    source VARCHAR(40) UNIQUE NOT NULL,
    patient_id INTEGER,
    hn VARCHAR(20),
    domain VARCHAR(30) NOT NULL,
    decision VARCHAR(40) NOT NULL,
    physician VARCHAR(100),
    decided_at TIMESTAMP,
    detail JSONB,
    context JSONB,
    created_at TIMESTAMP DEFAULT NOW()
)"""
PREDICTIONS_SQL = """
CREATE TABLE IF NOT EXISTS hd_clone_predictions (
    id SERIAL PRIMARY KEY,
    source VARCHAR(40) UNIQUE NOT NULL,
    patient_id INTEGER,
    hn VARCHAR(20),
    domain VARCHAR(30) NOT NULL,
    predicted VARCHAR(40),
    confidence NUMERIC(5,1),
    n_cases INTEGER,
    neighbors JSONB,
    context JSONB,
    created_at TIMESTAMP DEFAULT NOW(),
    actual VARCHAR(40),
    matched BOOLEAN,
    physician VARCHAR(100),
    resolved_at TIMESTAMP
)"""
PATTERNS_SQL = """
CREATE TABLE IF NOT EXISTS hd_clone_patterns (
    id SERIAL PRIMARY KEY,
    domain VARCHAR(30) NOT NULL,
    text TEXT NOT NULL,
    n_cases INTEGER,
    model VARCHAR(80),
    created_at TIMESTAMP DEFAULT NOW()
)"""
ALL_SQL = (DECISIONS_SQL, PREDICTIONS_SQL, PATTERNS_SQL,
           "CREATE INDEX IF NOT EXISTS ix_clone_dec_domain ON hd_clone_decisions(domain, decided_at)",
           "CREATE INDEX IF NOT EXISTS ix_clone_pred_domain ON hd_clone_predictions(domain, created_at)")

DOMAIN_TH = {"esa": "ESA (Hb)", "dw": "น้ำหนักแห้ง", "lab:iron": "เหล็ก", "lab:mbd": "Ca/P/PTH", "lab:vitd": "วิตามินดี",
             "lab:hbv": "ไวรัสตับอักเสบบี", "lab:hcv": "ไวรัสตับอักเสบซี", "med": "เริ่มยา", "shadow": "ประเด็นหมอเงา"}
DECISION_TH = {"increase": "เพิ่ม ESA", "decrease": "ลด ESA", "hold": "งด ESA ชั่วคราว", "resume": "กลับมาให้ ESA",
               "review": "ทบทวน ESA", "iron": "ให้เหล็กก่อน (ESA เดิม)", "keep": "คงเดิม / ไม่รับข้อเสนอ",
               "up": "เพิ่ม DW", "down": "ลด DW", "iron_iv": "ให้เหล็ก IV", "iron_hold": "งดเหล็ก", "binder_up": "เพิ่ม/เริ่ม binder",
               "binder_hold": "ลด/งด binder", "ca_review": "ทบทวน Ca", "pth_treat": "รักษา PTH สูง", "vitd_active_hold": "ลด/งด active vit D",
               "vitd_supp": "เสริมวิตามินดี", "vitd_review": "ทบทวนวิตามินดี", "hbv_booster": "ฉีด HBV booster", "hbv_vaccine": "ฉีดวัคซีน HBV (series)",
               "hbv_review": "ทบทวน HBV / anti-HBs ต่ำ", "hbsag_pos": "ทบทวน HBsAg บวก", "hcv_pos": "ส่งต่อ anti-HCV บวก",
               "ack": "รับทราบ", "dismiss": "ปิดประเด็น"}

# per-domain feature → scale (one "unit" of clinical difference).  Only features present
# in BOTH cases are compared; fewer than 2 shared features = not comparable.
FEATURES = {
    "esa": {"hb": 1.0, "hb_delta": 0.8, "tsat": 10.0, "ferritin": 300.0, "esa_iu": 2000.0, "esa_mcg": 30.0, "albumin": 0.5},
    "dw": {"idwg_mean": 1.0, "post_gap": 0.5, "idh_rate": 0.34, "albumin": 0.5, "dw": 15.0},
    "lab:iron": {"tsat": 8.0, "ferritin": 250.0, "hb": 1.0},
    "lab:mbd": {"phos": 1.0, "ca": 0.6, "pth": 300.0},
    "lab:vitd": {"ca": 0.6, "phos": 1.0, "pth": 300.0},
    "lab:hbv": {"hb": 2.0, "albumin": 0.5},
    "lab:hcv": {"hb": 2.0, "albumin": 0.5},
    "med": {"hb": 1.0, "k": 0.5, "phos": 1.0, "ca": 0.6, "pth": 300.0, "tsat": 10.0, "ferritin": 300.0},
    "shadow": {"hb": 1.0, "k": 0.5, "phos": 1.0, "idwg_mean": 1.0, "idh_rate": 0.34},
}
GENERIC_FEATURES = FEATURES["med"]

MED_CLASSES = (("esa", ("epo", "epoetin", "eprex", "epiao", "hema", "erythropoietin", "darbepoetin", "aranesp", "mircera")),
               ("iron", ("iron", "venofer", "ferric", "เหล็ก", "fe ")),
               ("binder", ("sevelamer", "calcium carbonate", "caco3", "lanthanum", "renvela", "calcium acetate", "แคลเซียม")),
               ("vitd", ("calcitriol", "alfacalcidol", "one-alpha", "paricalcitol", "rocaltrol", "vitamin d", "ergocalciferol")),
               ("raas", ("enalapril", "losartan", "valsartan", "candesartan", "telmisartan", "irbesartan", "ramipril", "lisinopril")),
               ("antihypertensive", ("amlodipine", "nifedipine", "manidipine", "carvedilol", "metoprolol", "atenolol", "hydralazine", "doxazosin", "prazosin")),
               ("alkali", ("sodium bicarbonate", "sodamint", "nahco3")),
               ("statin", ("atorvastatin", "simvastatin", "rosuvastatin")),
               ("antiplatelet", ("aspirin", "clopidogrel")))

_DOSE_RE = re.compile(r"(\d[\d,]*\.?\d*)\s*(iu|unit|u|mcg|µg|ug)?", re.I)


# ───────────────────────── helpers ─────────────────────────

def _f(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _thai_now():
    return datetime.now(timezone.utc) + timedelta(hours=7)


def _as_dt(v):
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.replace(tzinfo=None) if v.tzinfo else v
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day, 23, 59)
    try:
        return datetime.fromisoformat(str(v))
    except ValueError:
        return None


def _iso(v):
    if v is None:
        return None
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return str(v)


def is_enabled(get_setting=None):
    try:
        if get_setting is None:
            from .blueprint import get_setting_value as get_setting
        return str(get_setting(SETTING_KEY, "off") or "off").strip().lower() in ("on", "true", "1", "yes")
    except Exception:
        return False


def _q(cur, sql, params=()):
    """Run inside a savepoint; a missing table/column returns [] instead of poisoning the transaction."""
    try:
        cur.execute("SAVEPOINT sc")
        cur.execute(sql, params)
        rows = cur.fetchall()
        cur.execute("RELEASE SAVEPOINT sc")
        return rows
    except Exception as e:  # noqa: BLE001
        logger.info("shadow_clone query skipped: %s", str(e)[:140])
        try:
            cur.execute("ROLLBACK TO SAVEPOINT sc")
        except Exception:
            pass
        return []


def ensure_tables(conn):
    with conn.cursor() as cur:
        for sql in ALL_SQL:
            cur.execute(sql)
    conn.commit()


def parse_esa_dose(text):
    """'4000 IU' → (4000, 'IU'); '40 mcg' → (40, 'mcg'); hold text → (0, 'IU')."""
    if not text:
        return None, ""
    s = str(text)
    if "งด" in s or "hold" in s.lower():
        return 0.0, "IU"
    m = _DOSE_RE.search(s)
    if not m:
        return None, ""
    val = float(m.group(1).replace(",", ""))
    unit = (m.group(2) or "").lower()
    return val, ("mcg" if unit in ("mcg", "µg", "ug") else "IU")


def med_class(drug_name, category=None):
    s = f"{drug_name or ''} {category or ''}".lower()
    for cls, words in MED_CLASSES:
        if any(w in s for w in words):
            return cls
    return (category or "other").lower()[:20] or "other"


# ───────────────────────── stage 1: context snapshot ─────────────────────────

LAB_COLS = ("hb", "k", "phos", "ca", "albumin", "pth", "ferritin", "tsat", "ktv")


def snapshot(labs, sessions, at, dw=None, esa_dose=None, access=None):
    """Clinical context *as of* `at` (datetime).
    labs: [{"lab_date", hb, k, ...}] any order · sessions: [{"date", "pre", "post", "status", "idh"}] any order."""
    at = _as_dt(at) or _thai_now()
    ctx = {"as_of": at.isoformat(timespec="minutes")}
    rows = sorted([r for r in labs if _as_dt(r.get("lab_date")) and _as_dt(r.get("lab_date")) <= at],
                  key=lambda r: _as_dt(r["lab_date"]), reverse=True)
    for col in LAB_COLS:
        vals = [(r["lab_date"], _f(r.get(col))) for r in rows if _f(r.get(col)) is not None]
        if vals:
            ctx[col] = vals[0][1]
            ctx[col + "_date"] = _iso(vals[0][0])[:10]
            if col == "hb" and len(vals) >= 2:
                ctx["hb_delta"] = round(vals[0][1] - vals[1][1], 2)
    ses = sorted([s for s in sessions if s.get("status", "completed") == "completed" and _as_dt(s.get("date"))
                  and _as_dt(s.get("date")) <= at], key=lambda s: _as_dt(s["date"]), reverse=True)[:6]
    dw_f = _f(dw)
    if dw_f:
        ctx["dw"] = dw_f
    gains, gaps, idh = [], [], []
    for s in ses:
        pre, post = _f(s.get("pre")), _f(s.get("post"))
        if dw_f and pre:
            gains.append(pre - dw_f)
        if dw_f and post:
            gaps.append(post - dw_f)
        if s.get("idh") in ("idh", "no_idh"):
            idh.append(1 if s["idh"] == "idh" else 0)
    if gains:
        ctx["idwg_mean"] = round(sum(gains) / len(gains), 2)
    if gaps:
        ctx["post_gap"] = round(sum(gaps) / len(gaps), 2)
    if len(idh) >= 3:
        ctx["idh_rate"] = round(sum(idh) / len(idh), 2)
    ctx["sessions_n"] = len(ses)
    val, unit = parse_esa_dose(esa_dose)
    if val is not None:
        ctx["esa_iu" if unit == "IU" else "esa_mcg"] = val
        ctx["esa_text"] = str(esa_dose)[:40]
    if access:
        ctx["access"] = str(access)[:30]
    return ctx


def _load_patient_history(cur, patient_ids):
    """labs + sessions per patient (last 400 days) in two queries."""
    if not patient_ids:
        return {}, {}
    ids = ",".join(str(int(i)) for i in patient_ids)
    since = (_thai_now() - timedelta(days=400)).date().isoformat()
    labs, sess = {}, {}
    for r in _q(cur, f"""SELECT patient_id, lab_date, hb, k, phos, ca, albumin, pth, ferritin, tsat, ktv FROM hd_labs
                         WHERE patient_id IN ({ids}) AND lab_date >= %s AND COALESCE(verified_status,'') <> 'rejected'""", (since,)):
        labs.setdefault(r[0], []).append(dict(zip(("lab_date",) + LAB_COLS, r[1:])))
    for r in _q(cur, f"""SELECT s.patient_id, s.session_date, s.pre_weight, s.post_weight, s.status::text,
                                (SELECT outcome FROM hd_idh_twin_state t WHERE t.session_id = s.id)
                         FROM hd_sessions s WHERE s.patient_id IN ({ids}) AND s.session_date >= %s""", (since,)):
        sess.setdefault(r[0], []).append({"date": r[1], "pre": r[2], "post": r[3], "status": r[4], "idh": r[5]})
    return labs, sess


def _patients(cur, patient_ids):
    if not patient_ids:
        return {}
    ids = ",".join(str(int(i)) for i in patient_ids)
    return {r[0]: {"hn": r[1], "name": r[2], "dw": _f(r[3]), "esa_dose": r[4], "access": r[5]}
            for r in _q(cur, f"SELECT id, hn, patient_name, dry_weight, esa_dose, vascular_access FROM hd_patient_mapping WHERE id IN ({ids})")}


# ───────────────────────── stage 1: ledger ingest ─────────────────────────

def _normalize(domain_root, status, action):
    """What the physician actually did, as a short token."""
    if status == "rejected":
        return "keep"
    if domain_root == "shadow":
        return "dismiss" if status == "dismissed" else "ack"
    return (action or "approve")[:40]


def collect_raw_decisions(cur, known_sources):
    """Every decided proposal / order / ack not yet in the ledger → list of raw dicts."""
    out = []
    for r in _q(cur, """SELECT id, patient_id, hn, action, proposed_dose, current_dose, hb, status, decided_by, decided_at, note
                        FROM hd_esa_proposals WHERE status IN ('approved','rejected') AND decided_at IS NOT NULL"""):
        src = f"esa:{r[0]}"
        if src in known_sources:
            continue
        out.append({"source": src, "patient_id": r[1], "hn": r[2], "domain": "esa", "decision": _normalize("esa", r[7], r[3]),
                    "physician": r[8], "decided_at": r[9],
                    "detail": {"proposed_action": r[3], "proposed_dose": r[4], "current_dose": r[5], "hb": _f(r[6]), "status": r[7], "note": r[10]},
                    "esa_dose": r[5]})
    for r in _q(cur, """SELECT id, patient_id, hn, direction, current_dw, proposed_dw, status, decided_by, decided_at, note
                        FROM hd_dw_proposals WHERE status IN ('approved','rejected') AND decided_at IS NOT NULL"""):
        src = f"dw:{r[0]}"
        if src in known_sources:
            continue
        out.append({"source": src, "patient_id": r[1], "hn": r[2], "domain": "dw", "decision": _normalize("dw", r[6], r[3]),
                    "physician": r[7], "decided_at": r[8],
                    "detail": {"direction": r[3], "from": _f(r[4]), "to": _f(r[5]), "status": r[6], "note": r[9]}, "dw": _f(r[4])})
    for r in _q(cur, """SELECT id, patient_id, hn, domain, action, proposed, trigger_text, status, decided_by, decided_at, note
                        FROM hd_lab_proposals WHERE status IN ('approved','rejected') AND decided_at IS NOT NULL"""):
        src = f"lab:{r[0]}"
        if src in known_sources:
            continue
        out.append({"source": src, "patient_id": r[1], "hn": r[2], "domain": f"lab:{r[3]}", "decision": _normalize("lab", r[7], r[4]),
                    "physician": r[8], "decided_at": r[9],
                    "detail": {"proposed_action": r[4], "proposed": r[5], "trigger": r[6], "status": r[7], "note": r[10]}})
    for r in _q(cur, """SELECT id, patient_id, hn, rule, severity, status, ack_by, ack_at, text
                        FROM hd_shadow_findings WHERE status IN ('ack','dismissed') AND ack_at IS NOT NULL"""):
        src = f"shadow:{r[0]}"
        if src in known_sources:
            continue
        out.append({"source": src, "patient_id": r[1], "hn": r[2], "domain": "shadow", "decision": _normalize("shadow", r[5], None),
                    "physician": r[6], "decided_at": r[7], "detail": {"rule": r[3], "severity": r[4], "text": (r[8] or "")[:160]}})
    for r in _q(cur, """SELECT o.id, o.patient_id, p.hn, o.drug_name, o.drug_category, o.dose, o.frequency, u.username, o.ordered_at
                        FROM hd_medication_orders o JOIN hd_patient_mapping p ON p.id = o.patient_id
                        LEFT JOIN hd_users u ON u.id = o.ordered_by
                        WHERE o.ordered_by IS NOT NULL AND o.ordered_at IS NOT NULL
                          AND COALESCE(o.verify_status,'confirmed') IN ('confirmed','merged')"""):
        src = f"med:{r[0]}"
        if src in known_sources:
            continue
        out.append({"source": src, "patient_id": r[1], "hn": r[2], "domain": "med", "decision": f"start:{med_class(r[3], r[4])}",
                    "physician": r[7], "decided_at": r[8], "detail": {"drug": r[3], "dose": r[5], "freq": r[6]}})
    return out


def ingest(conn, limit=400):
    """Stage 1: append new decisions (with context snapshot) to hd_clone_decisions. Idempotent. Returns stats."""
    ensure_tables(conn)
    with conn.cursor() as cur:
        known = {r[0] for r in _q(cur, "SELECT source FROM hd_clone_decisions")}
        raw = collect_raw_decisions(cur, known)
        raw.sort(key=lambda d: _as_dt(d.get("decided_at")) or datetime.min)
        raw = raw[-limit:]
        pids = {d["patient_id"] for d in raw if d.get("patient_id")}
        pts = _patients(cur, pids)
        labs, sess = _load_patient_history(cur, pids)
        n = 0
        for d in raw:
            p = pts.get(d["patient_id"], {})
            ctx = snapshot(labs.get(d["patient_id"], []), sess.get(d["patient_id"], []), d.get("decided_at"),
                           dw=d.get("dw") or p.get("dw"), esa_dose=d.get("esa_dose") or p.get("esa_dose"), access=p.get("access"))
            cur.execute("""INSERT INTO hd_clone_decisions (source, patient_id, hn, domain, decision, physician, decided_at, detail, context)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (source) DO NOTHING""",
                        (d["source"], d.get("patient_id"), d.get("hn") or p.get("hn"), d["domain"], d["decision"],
                         (d.get("physician") or "")[:100] or None, _as_dt(d.get("decided_at")),
                         json.dumps(d.get("detail") or {}, ensure_ascii=False, default=str), json.dumps(ctx, ensure_ascii=False, default=str)))
            n += 1
    conn.commit()
    return {"added": n, "known_before": len(known)}


# ───────────────────────── stage 2: similar-case matcher ─────────────────────────

def _features_for(domain):
    return FEATURES.get(domain) or (FEATURES["shadow"] if domain.startswith("shadow") else GENERIC_FEATURES)


def distance(ctx_a, ctx_b, domain):
    """Scaled RMS distance over shared features; None when not comparable (< 2 shared)."""
    feats = _features_for(domain)
    acc, n = 0.0, 0
    for k, scale in feats.items():
        a, b = _f(ctx_a.get(k)), _f(ctx_b.get(k))
        if a is None or b is None:
            continue
        acc += ((a - b) / scale) ** 2
        n += 1
    if n < 2:
        return None
    return math.sqrt(acc / n)


def _ctx_brief(ctx, domain):
    parts = []
    for k in _features_for(domain):
        v = ctx.get(k)
        if v is None:
            continue
        if k == "idh_rate":
            parts.append(f"IDH {int(round(float(v) * 100))}%")
        elif k in ("esa_iu", "esa_mcg"):
            parts.append(f"ESA {ctx.get('esa_text') or v}")
        else:
            parts.append(f"{k.upper() if len(k) <= 4 else k} {v:g}" if isinstance(v, (int, float)) else f"{k} {v}")
    return " · ".join(parts)


def predict_from_cases(ctx, cases, domain, k=K_NEIGHBOURS, min_cases=DEFAULT_MIN_CASES):
    """cases: [{"source","hn","decision","decided_at","context",...}] of the SAME domain.
    → {"predicted", "confidence", "n_cases", "neighbors": [...], "votes": {...}, "reason"}"""
    scored = []
    for c in cases:
        d = distance(ctx, c.get("context") or {}, domain)
        if d is None:
            continue
        scored.append((d, c))
    scored.sort(key=lambda t: t[0])
    if len(scored) < min_cases:
        return {"predicted": None, "confidence": 0.0, "n_cases": len(scored), "neighbors": [], "votes": {},
                "reason": f"ยังเรียนรู้ไม่พอ (เคสเทียบได้ {len(scored)} ต้องการอย่างน้อย {min_cases})"}
    top = scored[:k]
    votes = {}
    for d, c in top:
        w = 1.0 / (d + 0.15)
        votes[c["decision"]] = votes.get(c["decision"], 0.0) + w
    total = sum(votes.values()) or 1.0
    best = max(votes.items(), key=lambda t: t[1])
    neighbors = [{"source": c.get("source"), "hn": c.get("hn"), "decision": c["decision"], "decided_at": _iso(c.get("decided_at")),
                  "distance": round(d, 2), "brief": _ctx_brief(c.get("context") or {}, domain), "physician": c.get("physician")}
                 for d, c in top]
    return {"predicted": best[0], "confidence": round(100.0 * best[1] / total, 1), "n_cases": len(scored), "neighbors": neighbors,
            "votes": {kk: round(100.0 * v / total, 1) for kk, v in votes.items()},
            "reason": f"จาก {len(top)} เคสที่คล้ายที่สุดใน {len(scored)} เคส"}


def load_cases(conn, domain, physician=None, exclude_source=None, before=None, limit=1500):
    sql = "SELECT source, patient_id, hn, decision, physician, decided_at, context, detail FROM hd_clone_decisions WHERE domain = %s"
    params = [domain]
    if physician:
        sql += " AND physician = %s"
        params.append(physician)
    if exclude_source:
        sql += " AND source <> %s"
        params.append(exclude_source)
    if before is not None:
        sql += " AND decided_at < %s"
        params.append(before)
    sql += " ORDER BY decided_at DESC LIMIT %s"
    params.append(limit)
    with conn.cursor() as cur:
        rows = _q(cur, sql, tuple(params))
    out = []
    for r in rows:
        ctx = r[6] if isinstance(r[6], dict) else (json.loads(r[6]) if r[6] else {})
        det = r[7] if isinstance(r[7], dict) else (json.loads(r[7]) if r[7] else {})
        out.append({"source": r[0], "patient_id": r[1], "hn": r[2], "decision": r[3], "physician": r[4], "decided_at": r[5],
                    "context": ctx, "detail": det})
    return out


def backtest(conn, domain, physician=None, min_cases=DEFAULT_MIN_CASES):
    """Honest replay: for each past decision, predict using only EARLIER decisions. → agreement % etc."""
    cases = load_cases(conn, domain, physician=physician)
    cases.sort(key=lambda c: _as_dt(c.get("decided_at")) or datetime.min)
    n = hit = 0
    for i, c in enumerate(cases):
        earlier = cases[:i]
        p = predict_from_cases(c.get("context") or {}, earlier, domain, min_cases=min_cases)
        if not p["predicted"]:
            continue
        n += 1
        hit += 1 if p["predicted"] == c["decision"] else 0
    return {"domain": domain, "evaluated": n, "agree": hit, "agree_pct": round(100.0 * hit / n, 1) if n else None, "total_cases": len(cases)}


# ───────────────────────── stage 3: shadow mode ─────────────────────────

def pending_proposals(cur):
    """Open proposals that the physician has not decided yet → raw dicts (same shape as ledger input)."""
    out = []
    for r in _q(cur, "SELECT id, patient_id, hn, action, proposed_dose, current_dose, hb FROM hd_esa_proposals WHERE status = 'pending'"):
        out.append({"source": f"esa:{r[0]}", "patient_id": r[1], "hn": r[2], "domain": "esa", "esa_dose": r[5],
                    "detail": {"proposed_action": r[3], "proposed_dose": r[4], "current_dose": r[5], "hb": _f(r[6])}})
    for r in _q(cur, "SELECT id, patient_id, hn, direction, current_dw, proposed_dw FROM hd_dw_proposals WHERE status = 'pending'"):
        out.append({"source": f"dw:{r[0]}", "patient_id": r[1], "hn": r[2], "domain": "dw", "dw": _f(r[4]),
                    "detail": {"direction": r[3], "from": _f(r[4]), "to": _f(r[5])}})
    for r in _q(cur, "SELECT id, patient_id, hn, domain, action, proposed, trigger_text FROM hd_lab_proposals WHERE status = 'pending'"):
        out.append({"source": f"lab:{r[0]}", "patient_id": r[1], "hn": r[2], "domain": f"lab:{r[3]}",
                    "detail": {"proposed_action": r[4], "proposed": r[5], "trigger": r[6]}})
    for r in _q(cur, "SELECT id, patient_id, hn, rule, severity, text FROM hd_shadow_findings WHERE status = 'open'"):
        out.append({"source": f"shadow:{r[0]}", "patient_id": r[1], "hn": r[2], "domain": "shadow",
                    "detail": {"rule": r[3], "severity": r[4], "text": (r[5] or "")[:160]}})
    return out


def predict_pending(conn, physician=None, min_cases=DEFAULT_MIN_CASES, now=None):
    """Stage 3a: one prediction per open proposal that has none yet. Returns stats."""
    ensure_tables(conn)
    now = now or _thai_now()
    made = skipped = 0
    with conn.cursor() as cur:
        done = {r[0] for r in _q(cur, "SELECT source FROM hd_clone_predictions")}
        todo = [d for d in pending_proposals(cur) if d["source"] not in done]
        if not todo:
            return {"made": 0, "skipped": 0, "pending": 0}
        pids = {d["patient_id"] for d in todo if d.get("patient_id")}
        pts = _patients(cur, pids)
        labs, sess = _load_patient_history(cur, pids)
    cache = {}
    for d in todo:
        p = pts.get(d["patient_id"], {})
        ctx = snapshot(labs.get(d["patient_id"], []), sess.get(d["patient_id"], []), now,
                       dw=d.get("dw") or p.get("dw"), esa_dose=d.get("esa_dose") or p.get("esa_dose"), access=p.get("access"))
        if d["domain"] not in cache:
            cache[d["domain"]] = load_cases(conn, d["domain"], physician=physician)
        pr = predict_from_cases(ctx, cache[d["domain"]], d["domain"], min_cases=min_cases)
        if not pr["predicted"]:
            skipped += 1
        with conn.cursor() as cur:
            cur.execute("""INSERT INTO hd_clone_predictions (source, patient_id, hn, domain, predicted, confidence, n_cases, neighbors, context, physician)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (source) DO NOTHING""",
                        (d["source"], d.get("patient_id"), d.get("hn") or p.get("hn"), d["domain"], pr["predicted"], pr["confidence"],
                         pr["n_cases"], json.dumps({"neighbors": pr["neighbors"], "votes": pr["votes"], "reason": pr["reason"],
                                                    "proposal": d.get("detail")}, ensure_ascii=False, default=str),
                         json.dumps(ctx, ensure_ascii=False, default=str), physician))
        made += 1
    conn.commit()
    return {"made": made, "skipped": skipped, "pending": len(todo)}


def reconcile(conn):
    """Stage 3b: fill `actual` for predictions whose proposal has since been decided (ledger has the row)."""
    ensure_tables(conn)
    n = 0
    with conn.cursor() as cur:
        rows = _q(cur, """SELECT p.id, p.predicted, d.decision, d.physician, d.decided_at FROM hd_clone_predictions p
                          JOIN hd_clone_decisions d ON d.source = p.source WHERE p.actual IS NULL""")
        for pid, predicted, actual, phys, when in rows:
            cur.execute("""UPDATE hd_clone_predictions SET actual = %s, matched = %s, physician = COALESCE(%s, physician),
                           resolved_at = COALESCE(%s, NOW()) WHERE id = %s""",
                        (actual, (predicted == actual) if predicted else None, phys, _as_dt(when), pid))
            n += 1
    conn.commit()
    return {"reconciled": n}


def run_cycle(conn, physician=None, min_cases=DEFAULT_MIN_CASES):
    """ingest → reconcile → predict pending.  Safe to run any time; idempotent."""
    res = {"ingest": ingest(conn)}
    res["reconcile"] = reconcile(conn)
    res["predict"] = predict_pending(conn, physician=physician, min_cases=min_cases)
    return res


# ───────────────────────── scoreboard / mirror / status ─────────────────────────

def scoreboard(conn, gate=DEFAULT_GATE, days=28):
    """Per-domain live agreement (shadow mode) over the last `days` + all-time, with the gate flag."""
    since = _thai_now() - timedelta(days=days)
    with conn.cursor() as cur:
        rows = _q(cur, """SELECT domain, COUNT(*) FILTER (WHERE matched IS NOT NULL) AS n_all,
                                 COUNT(*) FILTER (WHERE matched) AS hit_all, COUNT(*) FILTER (WHERE actual IS NULL AND predicted IS NOT NULL) AS open_n,
                                 COUNT(*) FILTER (WHERE matched IS NOT NULL AND resolved_at >= %s) AS n_win,
                                 COUNT(*) FILTER (WHERE matched AND resolved_at >= %s) AS hit_win
                          FROM hd_clone_predictions GROUP BY domain ORDER BY domain""", (since, since))
        ledger = {r[0]: r[1] for r in _q(cur, "SELECT domain, COUNT(*) AS n FROM hd_clone_decisions GROUP BY domain")}
    out = []
    seen = set()
    for dom, n_all, hit_all, open_n, n_win, hit_win in rows:
        seen.add(dom)
        pct_all = round(100.0 * hit_all / n_all, 1) if n_all else None
        pct_win = round(100.0 * hit_win / n_win, 1) if n_win else None
        out.append({"domain": dom, "domain_th": DOMAIN_TH.get(dom, dom), "ledger": ledger.get(dom, 0), "resolved": n_all, "agree": hit_all,
                    "agree_pct": pct_all, "window_resolved": n_win, "window_pct": pct_win, "open": open_n,
                    "gate_passed": bool(n_win >= 10 and pct_win is not None and pct_win >= gate)})
    for dom, n in ledger.items():
        if dom not in seen:
            out.append({"domain": dom, "domain_th": DOMAIN_TH.get(dom, dom), "ledger": n, "resolved": 0, "agree": 0, "agree_pct": None,
                        "window_resolved": 0, "window_pct": None, "open": 0, "gate_passed": False})
    out.sort(key=lambda r: -r["ledger"])
    return out


def mirror(conn, days=7, limit=30):
    """กระจกส่องตัวเอง: decisions in the window that went AGAINST the physician's own pattern."""
    since = _thai_now() - timedelta(days=days)
    with conn.cursor() as cur:
        rows = _q(cur, """SELECT source, hn, domain, predicted, actual, confidence, n_cases, resolved_at, neighbors
                          FROM hd_clone_predictions WHERE matched = FALSE AND resolved_at >= %s ORDER BY resolved_at DESC LIMIT %s""", (since, limit))
        tot = _q(cur, "SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE matched) AS hit FROM hd_clone_predictions WHERE matched IS NOT NULL AND resolved_at >= %s", (since,))
    items = []
    for r in rows:
        nb = r[8] if isinstance(r[8], dict) else (json.loads(r[8]) if r[8] else {})
        items.append({"source": r[0], "hn": r[1], "domain": r[2], "domain_th": DOMAIN_TH.get(r[2], r[2]), "predicted": r[3],
                      "predicted_th": DECISION_TH.get(r[3], r[3]), "actual": r[4], "actual_th": DECISION_TH.get(r[4], r[4]),
                      "confidence": _f(r[5]), "n_cases": r[6], "resolved_at": _iso(r[7]), "votes": nb.get("votes", {})})
    n, hit = (tot[0][0], tot[0][1]) if tot else (0, 0)
    return {"days": days, "resolved": n, "agree": hit, "off_pattern": len(items), "items": items}


def list_predictions(conn, status="open", hn=None, limit=100):
    sql = """SELECT p.source, p.hn, m.patient_name, p.domain, p.predicted, p.confidence, p.n_cases, p.neighbors, p.context,
                    p.created_at, p.actual, p.matched, p.resolved_at
             FROM hd_clone_predictions p LEFT JOIN hd_patient_mapping m ON m.id = p.patient_id WHERE 1=1"""
    params = []
    if status == "open":
        sql += " AND p.actual IS NULL"
    elif status == "resolved":
        sql += " AND p.actual IS NOT NULL"
    if hn:
        sql += " AND p.hn = %s"
        params.append(hn)
    sql += " ORDER BY p.created_at DESC LIMIT %s"
    params.append(limit)
    with conn.cursor() as cur:
        rows = _q(cur, sql, tuple(params))
    out = []
    for r in rows:
        nb = r[7] if isinstance(r[7], dict) else (json.loads(r[7]) if r[7] else {})
        ctx = r[8] if isinstance(r[8], dict) else (json.loads(r[8]) if r[8] else {})
        out.append({"source": r[0], "hn": r[1], "name": r[2], "domain": r[3], "domain_th": DOMAIN_TH.get(r[3], r[3]), "predicted": r[4],
                    "predicted_th": DECISION_TH.get(r[4], r[4]) if r[4] else None, "confidence": _f(r[5]), "n_cases": r[6],
                    "neighbors": nb.get("neighbors", []), "votes": nb.get("votes", {}), "reason": nb.get("reason"), "proposal": nb.get("proposal"),
                    "brief": _ctx_brief(ctx, r[3]), "created_at": _iso(r[9]), "actual": r[10], "actual_th": DECISION_TH.get(r[10], r[10]) if r[10] else None,
                    "matched": r[11], "resolved_at": _iso(r[12])})
    return out


def list_ledger(conn, domain=None, hn=None, limit=100):
    sql = """SELECT d.source, d.hn, m.patient_name, d.domain, d.decision, d.physician, d.decided_at, d.detail, d.context
             FROM hd_clone_decisions d LEFT JOIN hd_patient_mapping m ON m.id = d.patient_id WHERE 1=1"""
    params = []
    if domain:
        sql += " AND d.domain = %s"
        params.append(domain)
    if hn:
        sql += " AND d.hn = %s"
        params.append(hn)
    sql += " ORDER BY d.decided_at DESC NULLS LAST LIMIT %s"
    params.append(limit)
    with conn.cursor() as cur:
        rows = _q(cur, sql, tuple(params))
    out = []
    for r in rows:
        det = r[7] if isinstance(r[7], dict) else (json.loads(r[7]) if r[7] else {})
        ctx = r[8] if isinstance(r[8], dict) else (json.loads(r[8]) if r[8] else {})
        out.append({"source": r[0], "hn": r[1], "name": r[2], "domain": r[3], "domain_th": DOMAIN_TH.get(r[3], r[3]), "decision": r[4],
                    "decision_th": DECISION_TH.get(r[4], r[4]), "physician": r[5], "decided_at": _iso(r[6]), "detail": det,
                    "brief": _ctx_brief(ctx, r[3])})
    return out


def patient_view(conn, hn, physician=None, min_cases=DEFAULT_MIN_CASES):
    """For the patient page: open predictions + this patient's own decision history."""
    return {"hn": hn, "predictions": list_predictions(conn, status="open", hn=hn, limit=20),
            "history": list_ledger(conn, hn=hn, limit=30)}


# ───────────────────────── stage 2b: LLM pattern summary ─────────────────────────

PATTERN_SYSTEM = ("คุณเป็นผู้ช่วยสรุป 'แบบแผนการตัดสินใจ' ของอายุรแพทย์โรคไตคนหนึ่งจากบันทึกการตัดสินใจจริงของท่านเอง "
                  "ตอบเป็นภาษาไทย เป็นข้อ ๆ 3–6 ข้อ แต่ละข้อเป็นกฎสั้น ๆ ที่ 'ท่านมักทำ' พร้อมตัวเลขประกอบจากข้อมูล (เช่น 'เมื่อ Hb > 12.5 ท่านงด ESA 7/8 ครั้ง') "
                  "ห้ามอ้างตำราหรือ guideline ห้ามแนะนำสิ่งที่ควรทำ สรุปเฉพาะสิ่งที่ข้อมูลบอก ถ้าข้อมูลน้อยให้บอกตรง ๆ ว่ายังสรุปไม่ได้")


def _case_line(c, domain):
    return f"- {_iso(c.get('decided_at'))[:10] if c.get('decided_at') else '?'} | บริบท: {_ctx_brief(c.get('context') or {}, domain)} | ตัดสิน: {c['decision']}"


def summarize_patterns(conn, domain, post_fn=None, model=None, physician=None, max_cases=80):
    """Ask the LLM for the physician's pattern in this domain; store in hd_clone_patterns. → {"text", "n_cases", "error"}"""
    from . import ai_text
    cases = load_cases(conn, domain, physician=physician, limit=max_cases)
    if len(cases) < 3:
        return {"text": None, "n_cases": len(cases), "error": "too_few"}
    prompt = (f"ขอบเขต: {DOMAIN_TH.get(domain, domain)} ({domain})\nความหมายของรหัสการตัดสิน: " +
              ", ".join(f"{k}={v}" for k, v in DECISION_TH.items() if any(c['decision'] == k for c in cases)) +
              "\nบันทึกการตัดสินใจ (ล่าสุดก่อน):\n" + "\n".join(_case_line(c, domain) for c in cases) +
              "\n\nสรุปแบบแผนของแพทย์ท่านนี้:")
    txt, err = ai_text.ask(prompt, system=PATTERN_SYSTEM, model=model, max_tokens=900, post_fn=post_fn)
    if err or not txt:
        return {"text": None, "n_cases": len(cases), "error": err or "empty"}
    txt = txt.strip()[:4000]
    ensure_tables(conn)
    with conn.cursor() as cur:
        cur.execute("INSERT INTO hd_clone_patterns (domain, text, n_cases, model) VALUES (%s,%s,%s,%s)", (domain, txt, len(cases), (model or "")[:80]))
    conn.commit()
    return {"text": txt, "n_cases": len(cases), "error": None}


def latest_patterns(conn):
    with conn.cursor() as cur:
        rows = _q(cur, """SELECT DISTINCT ON (domain) domain, text, n_cases, created_at FROM hd_clone_patterns
                          ORDER BY domain, created_at DESC""")
    return [{"domain": r[0], "domain_th": DOMAIN_TH.get(r[0], r[0]), "text": r[1], "n_cases": r[2], "created_at": _iso(r[3])} for r in rows]


def status(conn, gate=DEFAULT_GATE, physician=None, min_cases=DEFAULT_MIN_CASES, with_backtest=True):
    ensure_tables(conn)
    board = scoreboard(conn, gate=gate)
    if with_backtest:
        for row in board:
            if row["ledger"] >= min_cases + 1:
                try:
                    row["backtest"] = backtest(conn, row["domain"], physician=physician, min_cases=min_cases)
                except Exception as e:  # noqa: BLE001
                    row["backtest"] = {"error": str(e)[:80]}
    with conn.cursor() as cur:
        phys = [{"physician": r[0], "n": r[1]} for r in _q(cur, "SELECT COALESCE(physician,'?') AS physician, COUNT(*) AS n FROM hd_clone_decisions GROUP BY 1 ORDER BY 2 DESC")]
        tot = _q(cur, "SELECT COUNT(*) AS n, MIN(decided_at) AS d0, MAX(decided_at) AS d1 FROM hd_clone_decisions")
    t = tot[0] if tot else (0, None, None)
    return {"enabled": is_enabled(), "gate": gate, "min_cases": min_cases, "physician_filter": physician or "",
            "ledger_total": t[0], "ledger_from": _iso(t[1]), "ledger_to": _iso(t[2]), "physicians": phys,
            "board": board, "mirror": mirror(conn), "patterns": latest_patterns(conn)}
