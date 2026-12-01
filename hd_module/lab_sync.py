"""Lab results from the document system → hd_lab_docs → bed cards (B6).

Source of truth stays the document pipeline (OCR → lab_extractor →
_lab_results/<doc_id>.json in GCS, status pending_review/approved). This
module only *copies* the clinically relevant analytes per patient into
PostgreSQL so the HD dashboard can show them next to the bed without
re-parsing documents, and flags values the physician wants to see before
a session starts. It never changes the documents or the lab JSON.

Rules (notify, never treat):
    K  ≥ 6.0  → critical  'โพแทสเซียมสูง'      (≥ 5.5 warning)
    Hb < 7.0  → critical  'ซีดมาก'  ; Hb < 9 or > 13 → warning 'ทบทวน ESA'
    P  ≥ 7.0  → warning   'ฟอสเฟตสูง'
    Ca ≥ 10.5 or < 8.0 → warning
    HBsAg / Anti-HCV positive → info flag on the card
"""
import logging
from datetime import date, datetime, timedelta, timezone

logger = logging.getLogger(__name__)

# analyte name (lab_extractor canonical) → column
ANALYTE_COL = {
    "Hemoglobin": "hb", "Hematocrit": "hct", "Potassium": "k", "Sodium": "na",
    "Calcium": "ca", "Phosphate": "phos", "Albumin": "albumin", "PTH": "pth",
    "Ferritin": "ferritin", "TSAT": "tsat", "Kt/V": "ktv", "URR": "urr",
    "Creatinine": "creatinine", "BUN": "bun", "Glucose": "glucose", "FBS": "glucose",
    "HBsAg": "hbsag", "Anti-HCV": "antihcv", "Anti-HBs": "antihbs",
    # 2026-11-22 แพทย์สั่งเพิ่ม: PLT / HCO3 / WBC / Anti-HIV
    "Platelet": "plt", "Bicarbonate": "hco3", "WBC": "wbc", "Anti-HIV": "antihiv",
    # 2026-11-26 Lab Sheet Reader ขั้น 2/3: Iron / TIBC / Vitamin D / Anti-HBc (คอลัมน์เพิ่มใน hd_module/__init__ fixes)
    "Iron": "iron", "TIBC": "tibc", "Vitamin D": "vitd", "Anti-HBc": "antihbc",
}
NUMERIC_COLS = ["hb", "hct", "k", "na", "ca", "phos", "albumin", "pth", "ferritin", "tsat",
                "ktv", "urr", "creatinine", "bun", "glucose", "plt", "hco3", "wbc"]
TEXT_COLS = ["hbsag", "antihcv", "antihbs", "antihiv"]
# คอลัมน์ใหม่ (26 พ.ย. 2569) — ใส่ใน INSERT เฉพาะเมื่อตารางมีจริง (กัน sync ล้มทั้งรอบถ้า migration ยังไม่ผ่าน)
EXTRA_NUMERIC_COLS = ["iron", "tibc", "vitd"]
EXTRA_TEXT_COLS = ["antihbc"]

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS hd_lab_docs (
    id SERIAL PRIMARY KEY,
    patient_id INTEGER REFERENCES hd_patient_mapping(id),
    hn VARCHAR(20) NOT NULL,
    doc_id VARCHAR(80) UNIQUE NOT NULL,
    specimen_date DATE,
    doc_date DATE,
    status VARCHAR(30),
    hb NUMERIC(5,1), hct NUMERIC(5,1), k NUMERIC(4,2), na NUMERIC(5,1), ca NUMERIC(5,2),
    phos NUMERIC(5,2), albumin NUMERIC(4,2), pth NUMERIC(8,1), ferritin NUMERIC(8,1),
    tsat NUMERIC(5,1), ktv NUMERIC(4,2), urr NUMERIC(5,1), creatinine NUMERIC(6,2),
    bun NUMERIC(6,1), glucose NUMERIC(6,1),
    hbsag VARCHAR(20), antihcv VARCHAR(20), antihbs VARCHAR(20),
    plt NUMERIC(7,1), hco3 NUMERIC(4,1), wbc NUMERIC(6,2), antihiv VARCHAR(20),
    synced_at TIMESTAMP DEFAULT NOW(),
    verified_status VARCHAR(20) DEFAULT 'pending',
    verified_by VARCHAR(80),
    verified_at TIMESTAMP,
    delta_flags TEXT
);
CREATE INDEX IF NOT EXISTS ix_hd_lab_docs_hn_date ON hd_lab_docs(hn, specimen_date DESC);
"""


def _thai_today():
    return (datetime.now(timezone.utc) + timedelta(hours=7)).date()


def _parse_date(s):
    if not s or s == "unknown":
        return None
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def _doc_hn(doc):
    """Clinic HN from patient_hn_folder '67398_ชื่อ' (or gcs path segment)."""
    folder = doc.get("patient_hn_folder") or ""
    if not folder:
        parts = (doc.get("gcs_object_path") or "").split("/")
        if len(parts) >= 5:
            folder = parts[3]
    hn = folder.split("_")[0].strip().upper() if folder else ""
    # 28 พ.ย. 2569: แฟ้มสำรองของ pipeline ชื่อ "HN12345" (ไม่มีชื่อ) → HN จริงคือ 12345
    if hn.startswith("HN") and hn[2:].isdigit():
        hn = hn[2:]
    return hn


def report_to_row(report: dict):
    """Flatten a _lab_results JSON into column values."""
    row = {c: None for c in NUMERIC_COLS + TEXT_COLS + EXTRA_NUMERIC_COLS + EXTRA_TEXT_COLS}
    for r in report.get("results", []):
        col = ANALYTE_COL.get(r.get("analyte"))
        if not col:
            continue
        v = r.get("value")
        if col in TEXT_COLS or col in EXTRA_TEXT_COLS:
            raw = (r.get("raw_text") or "").lower()
            if v is None:
                row[col] = "positive" if "pos" in raw or "reactive" in raw else ("negative" if "neg" in raw else None)
            else:
                row[col] = "positive" if float(v) > 0 else "negative"
        else:
            try:
                row[col] = float(v)
            except (TypeError, ValueError):
                pass
    return row


def flags_for(row):
    """Clinical flags (list of dicts) for one lab row. Detect + explain only."""
    f = []
    k, hb, p, ca = row.get("k"), row.get("hb"), row.get("phos"), row.get("ca")
    if k is not None:
        k = float(k)
        if k >= 6.0:
            f.append({"sev": "critical", "code": "k_high", "text": f"K {k:.1f} ≥ 6.0 — โพแทสเซียมสูง ก่อนเริ่มฟอก"})
        elif k >= 5.5:
            f.append({"sev": "warning", "code": "k_high", "text": f"K {k:.1f} ≥ 5.5"})
    if hb is not None:
        hb = float(hb)
        if hb < 7.0:
            f.append({"sev": "critical", "code": "hb_low", "text": f"Hb {hb:.1f} < 7 — ซีดมาก"})
        elif hb < 9.0:
            f.append({"sev": "warning", "code": "hb_low", "text": f"Hb {hb:.1f} < 9 — ทบทวน ESA"})
        elif hb > 13.0:
            f.append({"sev": "warning", "code": "hb_high", "text": f"Hb {hb:.1f} > 13 — ทบทวน ESA"})
    if p is not None and float(p) >= 7.0:
        f.append({"sev": "warning", "code": "phos_high", "text": f"P {float(p):.1f} ≥ 7.0"})
    if ca is not None:
        ca = float(ca)
        if ca >= 10.5:
            f.append({"sev": "warning", "code": "ca_high", "text": f"Ca {ca:.1f} ≥ 10.5"})
        elif ca < 8.0:
            f.append({"sev": "warning", "code": "ca_low", "text": f"Ca {ca:.1f} < 8.0"})
    for col, name in (("hbsag", "HBsAg"), ("antihcv", "Anti-HCV")):
        if (row.get(col) or "") == "positive":
            f.append({"sev": "info", "code": col, "text": f"{name} positive"})
    return f


# ── Precision guards (OCR-suspicion, never auto-treat) ─────────────────
# 1) physiologic plausibility  2) Hb/Hct internal consistency (Hct ≈ 3×Hb)
# 3) delta vs. the patient's previous lab
# Any hit → stored in delta_flags and the row stays "pending" until the
# physician verifies against the source photo.
PLAUSIBLE_RANGE = {
    "hb": (3, 20), "hct": (9, 60), "k": (1.5, 9.0), "na": (110, 170),
    "ca": (4, 16), "phos": (0.5, 15), "albumin": (1, 6),
    "glucose": (20, 1000), "creatinine": (0.5, 30), "bun": (2, 200),
    "plt": (10, 1000), "hco3": (5, 45), "wbc": (1, 60),
}
DELTA_LIMIT = {
    "k": 1.5, "hb": 2.5, "hct": 8.0, "ca": 2.5, "phos": 4.0,
    "na": 10.0, "albumin": 1.5,
}
_LAB_TH = {"hb": "Hb", "hct": "Hct", "k": "K", "na": "Na", "ca": "Ca",
           "phos": "P", "albumin": "Alb", "glucose": "Glucose",
           "creatinine": "Cr", "bun": "BUN",
           "plt": "PLT", "hco3": "HCO3", "wbc": "WBC"}


def precision_flags(row, prev=None):
    """OCR-suspicion flags for one new lab row. Returns list of Thai strings.

    row/prev: dicts with numeric analyte columns (floats or None).
    Pure function — unit-tested in tests/test_lab_verify.py.
    """
    out = []
    for c, (lo, hi) in PLAUSIBLE_RANGE.items():
        v = row.get(c)
        if v is None:
            continue
        v = float(v)
        if v < lo or v > hi:
            out.append(f"{_LAB_TH[c]} {v:g} เกินช่วงที่เป็นไปได้ ({lo:g}–{hi:g}) — สงสัย OCR อ่านพลาด")
    hb, hct = row.get("hb"), row.get("hct")
    if hb is not None and hct is not None and abs(float(hct) - 3.0 * float(hb)) > 6.0:
        out.append(f"Hb {float(hb):g} / Hct {float(hct):g} ไม่สอดคล้องกัน (Hct ควร ≈ 3×Hb) — ตรวจรูปซ้ำ")
    if prev:
        for c, lim in DELTA_LIMIT.items():
            v, p = row.get(c), prev.get(c)
            if v is None or p is None:
                continue
            if abs(float(v) - float(p)) >= lim:
                out.append(f"{_LAB_TH[c]} เปลี่ยน {float(p):g} → {float(v):g} (ต่างเกิน {lim:g}) — ตรวจรูปซ้ำก่อนใช้ค่า")
    return out


def prev_lab_row(cur, patient_id, before_date):
    """Newest non-rejected lab row for the patient before before_date (dict or None)."""
    cols = list(DELTA_LIMIT.keys())
    try:
        cur.execute("SAVEPOINT prev_lab")
    except Exception:
        pass
    try:
        cur.execute(f"""
            SELECT {', '.join(cols)} FROM hd_labs
            WHERE patient_id = %s AND lab_date IS NOT NULL AND lab_date < %s
              AND (verified_status IS DISTINCT FROM 'rejected')
            ORDER BY lab_date DESC LIMIT 1
        """, (patient_id, before_date))
        r = cur.fetchone()
        try:
            cur.execute("RELEASE SAVEPOINT prev_lab")
        except Exception:
            pass
        if not r:
            return None
        return {c: (float(v) if v is not None else None) for c, v in zip(cols, r)}
    except Exception as e:
        try:
            cur.execute("ROLLBACK TO SAVEPOINT prev_lab")
        except Exception:
            pass
        logger.warning("prev_lab_row: %s", e)
        return None


def normalize_units(row):
    """WBC/PLT ที่ใบรายงานเป็นจำนวนต่อ µL (เช่น WBC 12,300 · PLT 250,000) → ×10³/µL (12.3 · 250)
    ตรงกับหน่วยของตาราง/เกณฑ์ PLAUSIBLE_RANGE — เดิมค่าแบบนี้เกินขนาดคอลัมน์ทำให้ทั้งใบบันทึกไม่ได้"""
    out = dict(row)
    for c in ("wbc", "plt"):
        v = out.get(c)
        try:
            if v is not None and float(v) >= 1000:
                out[c] = round(float(v) / 1000.0, 2)
        except (TypeError, ValueError):
            pass
    return out


def fit_numeric(row, limits):
    """1 ธ.ค. 2569: ค่าที่เกินขนาดคอลัมน์ NUMERIC(p,s) (เช่น K 44 ใน NUMERIC(4,2) อ่านพลาดเป็น 440) เคยทำให้
    INSERT ทั้งใบล้มด้วย NumericValueOutOfRange และวนลองใหม่ทุก 5 นาทีไม่จบ
    → ตัดเฉพาะค่านั้นออก (None) เก็บค่าที่เหลือ แล้วติดธงให้แพทย์ตรวจรูป
    limits: {col: (precision, scale)} · คืน (row ใหม่, [ข้อความธง])"""
    out, flags = dict(row), []
    for c, (prec, scale) in (limits or {}).items():
        v = out.get(c)
        if v is None or not prec:
            continue
        try:
            fv = float(v)
        except (TypeError, ValueError):
            out[c] = None
            continue
        sc = int(scale or 0)
        bound = 10 ** (int(prec) - sc)                 # NUMERIC(4,2) → |ค่า| < 100
        if abs(round(fv, sc)) >= bound:
            out[c] = None
            name = _LAB_TH.get(c, c.upper() if len(c) <= 4 else c)
            flags.append(f"{name} {fv:g} เกินขนาดที่บันทึกได้ — ไม่บันทึกค่านี้ (สงสัยอ่านพลาด) ตรวจรูป")
    return out, flags


def sync_labs(conn, storage, doc_index, days=180, max_docs=400):
    """Copy lab JSONs of recent lab documents into hd_lab_docs.

    Returns {"scanned", "inserted", "skipped", "no_hn", "no_json"}.
    """
    stats = {"scanned": 0, "inserted": 0, "skipped": 0, "no_hn": 0, "no_json": 0, "errors": 0,
             "alerts": []}  # ข้อความแจ้ง LINE (22 พ.ย. 2569): serology บวก / ค่าติดธง
    if doc_index is None or storage is None:
        return stats
    import json
    cutoff = (_thai_today() - timedelta(days=days)).isoformat()
    try:
        doc_index._ensure_fresh()
        docs = [d for d in list(doc_index._docs) if d.get("category") == "lab"]
    except Exception as e:
        logger.warning("lab_sync: doc index unavailable: %s", e)
        return stats
    docs.sort(key=lambda d: (d.get("submitted_at") or d.get("received_at") or d.get("upload_date") or ""), reverse=True)
    with conn.cursor() as cur:
        cur.execute(CREATE_SQL)
        cur.execute("SELECT doc_id FROM hd_lab_docs")
        have = {r[0] for r in cur.fetchall()}
        cur.execute("SELECT id, hn FROM hd_patient_mapping")
        pid_by_hn = {str(r[1]).strip().upper(): r[0] for r in cur.fetchall()}
        # คอลัมน์ใหม่ (26 พ.ย. 2569) ใช้เฉพาะที่มีจริงในตาราง
        extra_num, extra_txt = [], []
        try:
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'hd_lab_docs'")
            have_cols = {r[0] for r in cur.fetchall()}
            extra_num = [c for c in EXTRA_NUMERIC_COLS if c in have_cols]
            extra_txt = [c for c in EXTRA_TEXT_COLS if c in have_cols]
        except Exception:
            extra_num, extra_txt = [], []
        all_cols = NUMERIC_COLS + TEXT_COLS + extra_num + extra_txt
        # ขั้นที่ 4 (26 พ.ย. 2569): ใบที่พยาบาลบันทึกค่าในหน้า Lab แล้วส่งรูปมาเก็บเป็นเอกสาร
        # → ค่าอยู่ใน hd_lab_results แล้ว ไม่สร้างแถว hd_lab_docs ซ้ำ
        linked_docs = set()
        try:
            cur.execute("SAVEPOINT lab_linked")
            cur.execute("SELECT sheet_doc_id FROM hd_lab_results WHERE sheet_doc_id IS NOT NULL AND sheet_doc_id <> ''")
            linked_docs = {r[0] for r in cur.fetchall()}
            cur.execute("RELEASE SAVEPOINT lab_linked")
        except Exception:
            try:
                cur.execute("ROLLBACK TO SAVEPOINT lab_linked")
            except Exception:
                pass
            linked_docs = set()
        num_limits = {}
        try:
            cur.execute("SAVEPOINT lab_lim")
            cur.execute("""SELECT column_name, numeric_precision, numeric_scale FROM information_schema.columns
                           WHERE table_name = 'hd_lab_docs' AND data_type = 'numeric'""")
            num_limits = {r[0]: (r[1], r[2]) for r in cur.fetchall() if r[0] in all_cols and r[1]}
            cur.execute("RELEASE SAVEPOINT lab_lim")
        except Exception:
            try:
                cur.execute("ROLLBACK TO SAVEPOINT lab_lim")
            except Exception:
                pass
            num_limits = {}
        for d in docs[:max_docs]:
            doc_id = d.get("document_id") or d.get("doc_id") or ""
            if not doc_id or doc_id in have or doc_id in linked_docs:
                stats["skipped"] += 1
                continue
            ddate = (d.get("submitted_at") or d.get("received_at") or d.get("upload_date") or "")[:10]
            if ddate and ddate < cutoff:
                continue
            stats["scanned"] += 1
            hn = _doc_hn(d)
            if not hn or hn not in pid_by_hn:
                stats["no_hn"] += 1
                continue
            try:
                raw = storage.get(f"_lab_results/{doc_id}.json")
            except Exception:
                raw = None
            if not raw:
                stats["no_json"] += 1
                continue
            try:
                rep = json.loads(raw if isinstance(raw, (str, bytes)) else raw.decode("utf-8"))
                row = normalize_units(report_to_row(rep))
                if all(row[c] is None for c in all_cols):
                    stats["no_json"] += 1
                    continue
                spec_date = _parse_date(rep.get("specimen_date")) or _parse_date(ddate)
                # ── Precision guards: compare with the patient's previous lab ──
                prev = prev_lab_row(cur, pid_by_hn[hn], spec_date or _thai_today())
                pflags = precision_flags(row, prev)
                row, size_flags = fit_numeric(row, num_limits)
                pflags = size_flags + pflags
                # doc-system "approved" = physician already reviewed it there
                v_status = "verified" if rep.get("status") == "approved" and not pflags else "pending"
                v_by = "doc_system" if v_status == "verified" else None
                # 26 พ.ย. 2569: ยืนยันจาก LINE (ปุ่ม "✅ ยืนยันแล็บ") → verified โดยคนที่กด
                if v_status == "verified" and rep.get("verified_via") == "line_quick_confirm":
                    v_by = (rep.get("reviewed_by") or "line")[:80]
                cols = (["patient_id", "hn", "doc_id", "specimen_date", "doc_date", "status"]
                        + all_cols
                        + ["verified_status", "verified_by", "delta_flags"])
                vals = ([pid_by_hn[hn], hn, doc_id, spec_date,
                         _parse_date(ddate), rep.get("status", "")]
                        + [row[c] for c in all_cols]
                        + [v_status, v_by, "; ".join(pflags) if pflags else None])
                cur.execute("SAVEPOINT lab_ins")
                cur.execute(f"INSERT INTO hd_lab_docs ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) "
                            f"ON CONFLICT (doc_id) DO NOTHING", vals)
                cur.execute("RELEASE SAVEPOINT lab_ins")
                stats["inserted"] += 1
                have.add(doc_id)
                # ── แจ้ง LINE (ผ่าน caller): ผลบวก/ค่าติดธงจากใบใหม่ ──
                if row.get("hbsag") == "positive":
                    stats["alerts"].append(f"🔴 HN {hn}: HBsAg+ จากใบแล็บใหม่ — ทบทวนการแยกโซน/เครื่อง")
                if row.get("antihcv") == "positive":
                    stats["alerts"].append(f"🟠 HN {hn}: Anti-HCV+ จากใบแล็บใหม่")
                if row.get("antihiv") == "positive":
                    # ความเป็นส่วนตัว: ไม่ระบุชนิดการตรวจบน LINE — ดูในระบบเท่านั้น
                    stats["alerts"].append(f"🛡 HN {hn}: มีผลซีโรโลยีสำคัญ รอดูในกล่องรอหมอ")
                if pflags:
                    stats["alerts"].append(f"🚨 HN {hn}: ค่าแล็บน่าสงสัย {len(pflags)} จุด — ตรวจรูปซ้ำในกล่องรอหมอ")
            except Exception as e:
                stats["errors"] += 1
                try:
                    cur.execute("ROLLBACK TO SAVEPOINT lab_ins")
                except Exception:
                    pass
                logger.warning("lab_sync: doc %s: %s", doc_id[:8], type(e).__name__)
    try:
        conn.commit()
    except Exception:
        pass
    return stats


def latest_for_patients(cur, patient_ids):
    """{patient_id: {date, status, values…, flags[]}} for the newest lab row each.

    Uses the unified hd_labs VIEW which merges hd_lab_results + hd_lab_docs
    with standardised column names (hb, hct, k, na, ca, phos, pth, ktv, …).
    """
    if not patient_ids:
        return {}
    out = {}
    try:
        # 🧬 26 พ.ย. 2569: แถวใหม่สุดอาจว่างเกือบหมด (เช่น กรอกแค่ serology) → เอา 8 แถวล่าสุดต่อคน
        # แล้ว "เติมค่าแต่ละตัวจากแถวที่ใหม่สุดที่มีค่านั้นจริง" (วันที่หลัก = แถวใหม่สุดที่มี Hb หรือ K)
        cur.execute(f"""
            SELECT patient_id, lab_date, source,
                   {', '.join(NUMERIC_COLS + TEXT_COLS)},
                   verified_status, delta_flags, doc_row_id
            FROM (
                SELECT *, ROW_NUMBER() OVER (PARTITION BY patient_id
                                             ORDER BY lab_date DESC NULLS LAST, doc_row_id DESC NULLS LAST) AS rn
                FROM hd_labs WHERE patient_id = ANY(%s)
                  AND (verified_status IS DISTINCT FROM 'rejected')
            ) t WHERE rn <= 8
            ORDER BY patient_id, lab_date DESC NULLS LAST, doc_row_id DESC NULLS LAST
        """, (list(patient_ids),))
        keys = NUMERIC_COLS + TEXT_COLS + ["verified_status", "delta_flags", "doc_row_id"]
        for r in cur.fetchall():
            pid, lab_date, src = r[0], r[1], r[2]
            row = dict(zip(keys, r[3:]))
            for c in NUMERIC_COLS:
                if row[c] is not None:
                    row[c] = float(row[c])
            has_core = row.get("hb") is not None or row.get("k") is not None
            if pid not in out:
                d_iso = lab_date.isoformat() if lab_date else None
                age = (_thai_today() - lab_date).days if lab_date else None
                row.update({"date": d_iso, "status": src or "unknown", "doc_id": "",
                            "age_days": age, "source": src or "unknown", "_core_dated": has_core})
                out[pid] = row
                continue
            cur_row = out[pid]
            for c in NUMERIC_COLS + TEXT_COLS:
                if cur_row.get(c) is None and row.get(c) is not None:
                    cur_row[c] = row[c]
            if not cur_row.get("_core_dated") and has_core and lab_date:
                cur_row.update({"date": lab_date.isoformat(), "age_days": (_thai_today() - lab_date).days,
                                "status": src or "unknown", "source": src or "unknown", "_core_dated": True,
                                "verified_status": row.get("verified_status"), "doc_row_id": row.get("doc_row_id"),
                                "delta_flags": row.get("delta_flags")})
        for pid, row in out.items():
            row.pop("_core_dated", None)
            row["flags"] = flags_for(row)
    except Exception as e:
        logger.warning("latest_for_patients hd_labs: %s", e)

    return out


# ───────────────────────── 28 พ.ย. 2569: อ่านซ้ำใบแล็บที่ "ไม่มีค่า" (no_json) ─────────────────────────
RESCUE_SQL = """
CREATE TABLE IF NOT EXISTS hd_lab_rescue (
    doc_id TEXT PRIMARY KEY,
    hn TEXT,
    status TEXT,
    tries INTEGER DEFAULT 0,
    note TEXT,
    tried_at TIMESTAMPTZ DEFAULT NOW()
)
"""
RESCUE_MAX_TRIES = 3


def unread_lab_docs(doc_index, storage, days=120):
    """ใบแล็บที่มี HN แต่ไม่มี _lab_results JSON → [(doc dict, hn)] ใหม่สุดก่อน"""
    try:
        doc_index._ensure_fresh()
        docs = [d for d in list(doc_index._docs) if d.get("category") == "lab" and not d.get("hidden")]
    except Exception:
        return []
    cutoff = (_thai_today() - timedelta(days=days)).isoformat()
    docs.sort(key=lambda d: (d.get("submitted_at") or d.get("received_at") or d.get("upload_date") or ""), reverse=True)
    out = []
    for d in docs:
        ddate = (d.get("submitted_at") or d.get("received_at") or d.get("upload_date") or "")[:10]
        if ddate and ddate < cutoff:
            break
        hn = _doc_hn(d)
        if not hn:
            continue
        doc_id = d.get("document_id") or ""
        if not doc_id:
            continue
        try:
            if storage.get(f"_lab_results/{doc_id}.json"):
                continue
        except Exception:
            continue
        out.append((d, hn))
    return out


def rescue_unread(conn, storage, doc_index, max_docs=4, read_fn=None, enabled=None):
    """อ่านซ้ำใบแล็บที่ pipeline อ่านค่าไม่ได้ ด้วย Lab Sheet Reader → เขียน _lab_results/<doc>.json (create-only)
    → sync_labs รอบถัดไปจะคัดลอกเข้า hd_lab_docs (pending) ตามปกติ · บันทึกความพยายามใน hd_lab_rescue"""
    stats = {"candidates": 0, "read": 0, "no_values": 0, "ai_fail": 0, "waiting": 0, "skipped": 0}
    if storage is None or doc_index is None:
        return stats
    import json as _json
    import os
    if enabled is None:
        try:
            from .blueprint import get_setting_value as _gsv
            from . import line_lab_bridge as _llb
            enabled = _llb.is_enabled(_gsv)
        except Exception:
            enabled = False
    cands = unread_lab_docs(doc_index, storage)
    stats["candidates"] = len(cands)
    if not cands:
        return stats
    with conn.cursor() as cur:
        cur.execute(RESCUE_SQL)
        cur.execute("SELECT doc_id, status, tries FROM hd_lab_rescue")
        state = {r[0]: (r[1], r[2] or 0) for r in cur.fetchall()}
        if not enabled:
            for d, hn in cands:
                doc_id = d["document_id"]
                if doc_id not in state:
                    cur.execute("INSERT INTO hd_lab_rescue (doc_id, hn, status, tries, note) VALUES (%s,%s,'off',0,%s) ON CONFLICT (doc_id) DO NOTHING",
                                (doc_id, hn, "รอเปิดสวิตช์ lab_sheet_ai"))
            stats["waiting"] = len(cands)
            conn.commit()
            return stats
        api_key = (os.environ.get("ANTHROPIC_API_KEY", "") or "").strip()
        try:
            from .patient_engage import ai_model
            model_id = ai_model()
        except Exception:
            model_id = ""
        if read_fn is None:
            from . import line_lab_bridge as _llb

            def read_fn(img):  # noqa: E306
                return _llb.read_page(img, api_key, model_id, double=True)
        done = 0
        for d, hn in cands:
            if done >= max_docs:
                stats["waiting"] += 1
                continue
            doc_id = d["document_id"]
            st, tries = state.get(doc_id, (None, 0))
            if st in ("read_ok", "no_values", "unsupported") or (st == "ai_fail" and tries >= RESCUE_MAX_TRIES):
                stats["skipped"] += 1
                continue
            path = d.get("gcs_object_path") or ""
            try:
                raw = storage.get(path) if path else None
            except Exception:
                raw = None
            if not raw:
                cur.execute("""INSERT INTO hd_lab_rescue (doc_id, hn, status, tries, note) VALUES (%s,%s,'ai_fail',1,'ดึงไฟล์ไม่ได้')
                               ON CONFLICT (doc_id) DO UPDATE SET status='ai_fail', tries=hd_lab_rescue.tries+1, note='ดึงไฟล์ไม่ได้', tried_at=NOW()""", (doc_id, hn))
                stats["ai_fail"] += 1
                done += 1
                continue
            pages = [raw]
            if path.lower().endswith(".pdf") or raw[:5] == b"%PDF-":
                try:
                    from .lab_sheet_reader import pdf_pages_to_jpeg
                    pages = pdf_pages_to_jpeg(raw, max_pages=2) or []
                except Exception:
                    pages = []
                if not pages:
                    cur.execute("""INSERT INTO hd_lab_rescue (doc_id, hn, status, tries, note) VALUES (%s,%s,'unsupported',1,'แปลง PDF ไม่ได้')
                                   ON CONFLICT (doc_id) DO UPDATE SET status='unsupported', note='แปลง PDF ไม่ได้', tried_at=NOW()""", (doc_id, hn))
                    done += 1
                    continue
            done += 1
            res = None
            for img in pages:
                try:
                    res = read_fn(img)
                except Exception:
                    res = None
                if res:
                    break
            if not res:
                # แยก "AI ล้ม/คิวเต็ม" (ลองใหม่) กับ "อ่านแล้วไม่มีค่า" ไม่ได้จาก read_page → นับเป็น ai_fail จนครบ 3 ครั้ง แล้วถือว่า no_values
                new_status = "no_values" if tries + 1 >= RESCUE_MAX_TRIES else "ai_fail"
                cur.execute("""INSERT INTO hd_lab_rescue (doc_id, hn, status, tries, note) VALUES (%s,%s,%s,1,%s)
                               ON CONFLICT (doc_id) DO UPDATE SET status=EXCLUDED.status, tries=hd_lab_rescue.tries+1, note=EXCLUDED.note, tried_at=NOW()""",
                            (doc_id, hn, new_status, "Lab Sheet Reader ไม่พบค่า/ไม่ตอบ"))
                stats["ai_fail" if new_status == "ai_fail" else "no_values"] += 1
                continue
            try:
                from . import line_lab_bridge as _llb
                rep = _llb.lab_report(res, doc_id, "lab_sheet_reader_rescue")
                payload = rep.to_json() if rep is not None else None
            except Exception as e:
                payload = None
                logger.info("lab rescue report: %s", type(e).__name__)
            if not payload:
                cur.execute("""INSERT INTO hd_lab_rescue (doc_id, hn, status, tries, note) VALUES (%s,%s,'no_values',1,'อ่านได้แต่ไม่มีค่ามาตรฐาน')
                               ON CONFLICT (doc_id) DO UPDATE SET status='no_values', tries=hd_lab_rescue.tries+1, note='อ่านได้แต่ไม่มีค่ามาตรฐาน', tried_at=NOW()""", (doc_id, hn))
                stats["no_values"] += 1
                continue
            try:
                storage.put(f"_lab_results/{doc_id}.json", payload.encode("utf-8") if isinstance(payload, str) else payload,
                            content_type="application/json", create_only=True)
            except TypeError:
                storage.put(f"_lab_results/{doc_id}.json", payload.encode("utf-8") if isinstance(payload, str) else payload)
            except Exception as e:
                logger.warning("lab rescue put: %s", type(e).__name__)
                cur.execute("""INSERT INTO hd_lab_rescue (doc_id, hn, status, tries, note) VALUES (%s,%s,'ai_fail',1,'เขียน JSON ไม่ได้')
                               ON CONFLICT (doc_id) DO UPDATE SET status='ai_fail', tries=hd_lab_rescue.tries+1, note='เขียน JSON ไม่ได้', tried_at=NOW()""", (doc_id, hn))
                stats["ai_fail"] += 1
                continue
            n_vals = len(res.get("values") or {})
            cur.execute("""INSERT INTO hd_lab_rescue (doc_id, hn, status, tries, note) VALUES (%s,%s,'read_ok',1,%s)
                           ON CONFLICT (doc_id) DO UPDATE SET status='read_ok', tries=hd_lab_rescue.tries+1, note=EXCLUDED.note, tried_at=NOW()""",
                        (doc_id, hn, f"อ่านได้ {n_vals} ค่า"))
            stats["read"] += 1
    conn.commit()
    # คัดลอกเข้า hd_lab_docs ทันที ไม่ต้องรอรอบหน้า
    if stats["read"]:
        try:
            sync_labs(conn, storage, doc_index)
        except Exception as e:
            logger.info("lab rescue sync: %s", type(e).__name__)
    return stats
