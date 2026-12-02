"""📊 คำสั่งรายงานใน LINE ตอบจาก HD (ระยะ 1 ข้อ 3 · แพทย์อนุมัติ 2 ธ.ค. 2569)

เดิม: kpihd/ha/สรุปเดือน ใช้เครื่องคิดชุดเก่า (นับผู้ป่วยจากทะเบียนเอกสาร LINE · นับรับทราบผิดคอลัมน์)
      KPIไต/แนวโน้มแล็บ อ่านเฉพาะใบแล็บที่ผู้ใช้คนนั้นอัปโหลด → ค่าที่กรอกในหน้า Lab ของ HD ไม่ขึ้น
ใหม่: ตอบด้วยตัวเลขชุดเดียวกับหน้า HD + ลิงก์หน้านั้น
  kpi       → KpiEngine (หน้า /hd/kpi)
  ha        → /report/quality-indicators (หน้า /hd/quality)
  monthly   → /report/monthly-summary (หน้า /hd/quality)
  nephro    → scorecard มาตรฐาน CKD-MBD/โภชนาการ/เหล็ก + Hb + Kt/V จาก hd_labs (หน้า /hd/labs)
  lab_trend → % ผู้ป่วยในเป้า ช่วงนี้ เทียบ ช่วงก่อน (ยาวเท่ากัน) จาก hd_labs
คืน None = ใช้ทางเดิม (สวิตช์ ⚙️ line_reports_hd = off · DB ไม่พร้อม · ยังไม่มีข้อมูลใน HD · error)
ไม่มีชื่อ/HN ในข้อความ (สถิติรวม)
"""
import logging
import os
from datetime import timedelta

logger = logging.getLogger(__name__)

KINDS = ("kpi", "ha", "monthly", "nephro", "lab_trend")
PERIOD_DAYS = {"monthly": 30, "quarterly": 90, "semi_annual": 180, "annual": 365}
PERIOD_TH = {"monthly": "1 เดือน", "quarterly": "3 เดือน", "semi_annual": "6 เดือน", "annual": "1 ปี"}
FOOT = "\n⚕️ สถิติรวมจาก HD Smart Monitoring — ไม่ใช่ข้อมูลเฉพาะบุคคล"

# (ชื่อ, คอลัมน์ hd_labs, ในเป้า(v))
TREND_TESTS = [
    ("Hb 10–12", "hb", lambda v: 10 <= v <= 12),
    ("Phosphate ≤5.5", "phos", lambda v: v <= 5.5),
    ("Calcium 8.4–10.2", "ca", lambda v: 8.4 <= v <= 10.2),
    ("Albumin ≥3.5", "albumin", lambda v: v >= 3.5),
    ("K 3.5–5.5", "k", lambda v: 3.5 <= v <= 5.5),
    ("iPTH 150–600", "pth", lambda v: 150 <= v <= 600),
    ("Kt/V ≥1.2", "ktv", lambda v: v >= 1.2),
]


def _db_url():
    return os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")


def _connect():
    import psycopg2
    return psycopg2.connect(_db_url(), connect_timeout=5)


def _base():
    from .blueprint import _w3_base_url
    return _w3_base_url()


def _link(path, label):
    return f"\n🔗 {label}: {_base()}{path}"


def _call_view(app, view, path, query=None):
    """เรียก API ของหน้า HD ตรง ๆ (ข้ามด่านสิทธิ์เว็บ — ผู้เรียกผ่านด่านสิทธิ์ LINE มาแล้ว) → dict หรือ None"""
    with app.test_request_context(path, query_string=query or {}):
        rv = view.__wrapped__()
        status = 200
        if isinstance(rv, tuple):
            rv, status = rv[0], rv[1]
        if status != 200:
            return None
        return rv.get_json()


# ── kpi ──
def kpi_text(app):
    from .kpi_engine import KpiEngine, format_kpi_for_line
    rep = KpiEngine(master_registry=app.config.get("MASTER_REGISTRY"), db_url=_db_url()).generate_report(period="monthly", days=30)
    if getattr(rep, "source", "") != "hd":
        return None
    return format_kpi_for_line(rep) + _link("/hd/kpi", "ดูกราฟในหน้า KPI")


# ── ha ──
def ha_text(app):
    from .blueprint import quality_indicators_report, _format_qi_line
    d = _call_view(app, quality_indicators_report, "/hd/api/v1/report/quality-indicators")
    if not d or not d.get("indicators"):
        return None
    for ind in d["indicators"]:
        if not ind.get("denominator"):
            ind["status"] = "na"          # 0/0 = ยังไม่มีข้อมูล (ไม่ใช่ ❌)
    return _format_qi_line(d) + _link("/hd/quality", "รายละเอียด/พิมพ์รายงาน")


# ── monthly ──
def monthly_text(app):
    from .blueprint import monthly_summary_report
    d = _call_view(app, monthly_summary_report, "/hd/api/v1/report/monthly-summary")
    if not d or not d.get("line_message"):
        return None
    return d["line_message"] + _link("/hd/quality", "รายงานฉบับเต็ม")


# ── nephro (KPIไต) ──
def _latest(cur, col, first, last):
    from .quality_report import _latest_per_patient
    return _latest_per_patient(cur, col, first, last)


def nephro_text(conn, today=None):
    from .lab_sync import _thai_today
    from .quality_report import target_scorecard
    today = today or _thai_today()
    rows = target_scorecard(conn, today.year, today.month)
    first = today - timedelta(days=90)
    extra = []
    with conn.cursor() as cur:
        for name, col, fn, unit_pct in (("Hb 10–12 g/dL", "hb", lambda v: 10 <= v <= 12, 50),
                                        ("Kt/V ≥ 1.2 (จากผลแล็บ)", "ktv", lambda v: v >= 1.2, 65)):
            vals = _latest(cur, col, first, today)
            d = len(vals)
            n = sum(1 for v in vals.values() if fn(v))
            pct = round(n / d * 100, 1) if d else 0.0
            extra.append({"name": name, "numerator": n, "denominator": d, "value_pct": pct, "target_pct": unit_pct,
                          "status": "pass" if d and pct >= unit_pct else ("na" if not d else "fail")})
    conn.rollback()
    allr = extra + rows
    if not any(r.get("denominator") for r in allr):
        return None
    lines = ["🎯 KPI ไต — ผู้ป่วยฟอกเลือดที่อยู่ในเป้า", "━━━━━━━━━━━━",
             "ค่าล่าสุดต่อคน 90 วัน (รวมค่าที่กรอกใน HD + ใบแล็บจาก LINE)"]
    for r in allr:
        if not r.get("denominator"):
            lines.append(f"⬜ {r['name']}: ยังไม่มีผล")
            continue
        icon = "✅" if r["status"] == "pass" else "❌"
        lines.append(f"{icon} {r['name']}: {r['value_pct']:g}% ({r['numerator']}/{r['denominator']}) · เกณฑ์หน่วย ≥{r['target_pct']}%")
    return "\n".join(lines) + FOOT + _link("/hd/labs", "ดูรายคนในหน้า Lab")


# ── lab_trend (แนวโน้มแล็บ <ช่วง>) ──
def trend_text(conn, period, today=None):
    from .lab_sync import _thai_today
    days = PERIOD_DAYS.get(period)
    if not days:
        return None
    today = today or _thai_today()
    cur_first = today - timedelta(days=days)
    prev_last = cur_first - timedelta(days=1)
    prev_first = prev_last - timedelta(days=days)
    out = []
    with conn.cursor() as cur:
        for name, col, fn in TREND_TESTS:
            now_v = _latest(cur, col, cur_first, today)
            pre_v = _latest(cur, col, prev_first, prev_last)
            out.append((name, now_v, pre_v, fn))
    conn.rollback()
    if not any(n for _, n, _, _ in out):
        return None
    lines = [f"📈 แนวโน้มแล็บ HD — {PERIOD_TH[period]} ล่าสุด เทียบช่วงก่อนหน้า", "━━━━━━━━━━━━",
             "% ผู้ป่วยที่อยู่ในเป้า (ค่าล่าสุดต่อคนในแต่ละช่วง)"]
    for name, now_v, pre_v, fn in out:
        if not now_v:
            lines.append(f"⬜ {name}: ยังไม่มีผลช่วงนี้")
            continue
        p1 = round(sum(1 for v in now_v.values() if fn(v)) / len(now_v) * 100)
        avg = sum(now_v.values()) / len(now_v)
        txt = f"{name}: {p1}% ({len(now_v)} คน · เฉลี่ย {avg:.1f})"
        if pre_v:
            p0 = round(sum(1 for v in pre_v.values() if fn(v)) / len(pre_v) * 100)
            arrow = "↗️" if p1 > p0 + 2 else ("↘️" if p1 < p0 - 2 else "➡️")
            txt = f"{arrow} {txt} · ก่อนหน้า {p0}%"
        else:
            txt = f"• {txt}"
        lines.append(txt)
    return "\n".join(lines) + FOOT + _link("/hd/labs", "ดูกราฟรายคนในหน้า Lab")


def enabled():
    try:
        from .blueprint import get_setting_value
        return str(get_setting_value("line_reports_hd", "on") or "on").strip().lower() not in ("off", "false", "0", "no")
    except Exception:
        return True


def make_report_fn(app):
    """→ fn(kind, arg=None) → ข้อความ หรือ None (ใช้ทางเดิม) · ไม่โยน error"""
    def report(kind, arg=None):
        if kind not in KINDS or not _db_url():
            return None
        try:
            with app.app_context():
                if not enabled():
                    return None
                if kind == "kpi":
                    return kpi_text(app)
                if kind == "ha":
                    return ha_text(app)
                if kind == "monthly":
                    return monthly_text(app)
                conn = _connect()
                try:
                    if kind == "nephro":
                        return nephro_text(conn)
                    return trend_text(conn, arg)
                finally:
                    conn.close()
        except Exception as e:  # noqa: BLE001
            logger.warning("line report %s: %s", kind, type(e).__name__)
            return None
    return report
