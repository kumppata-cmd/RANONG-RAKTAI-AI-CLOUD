"""HD Smart Monitoring — Flask Blueprint.

All routes under /hd/api/v1/.  Completely isolated from server.py.
"""

import json
import logging
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone  # noqa: F401
from flask import (  # noqa: F401
    Blueprint, request, jsonify, g, render_template, redirect, url_for,
    current_app, make_response, Response,
)

from .auth import require_role  # noqa: F401
from .audit import log_action
from .config import HdConfig

logger = logging.getLogger(__name__)

# ── Thai Timezone Helper ─────────────────────────────────
# Render server runs in UTC. All "today" calculations must use Thai time.
_THAI_TZ = timezone(offset=__import__('datetime').timedelta(hours=7))


def push_nurse_group(message, fallback_recipients=True):
    """Send `message` to the nurse LINE group via Messaging API push
    (hd_settings.nurse_group_id = groupId from the 'groupid' command).

    LINE Notify was discontinued on 31 Mar 2025, so this is the only group
    channel. If no group id is set and fallback_recipients is True, the
    message goes to alert_recipients individually instead.
    Returns {"sent": bool, "method": "group"|"push"|None, "count": n, "error": str|None}.
    """
    from flask import current_app
    push_fn = current_app.config.get("LINE_PUSH_FN")
    if not push_fn:
        return {"sent": False, "method": None, "count": 0, "error": "LINE_PUSH_FN not configured"}
    gid = (get_setting_value("nurse_group_id", "") or "").strip()
    if gid:
        try:
            ok = push_fn(gid, message)
            if ok is not False:
                return {"sent": True, "method": "group", "count": 1, "error": None}
            err = "LINE API ปฏิเสธ (OA ยังไม่อยู่ในกลุ่ม หรือ groupId ผิด)"
        except Exception as e:
            err = str(e)
        logger.warning("nurse group push failed: %s", err)
        if not fallback_recipients:
            return {"sent": False, "method": "group", "count": 0, "error": err}
    else:
        err = "ยังไม่ตั้ง nurse_group_id"
    if not fallback_recipients:
        return {"sent": False, "method": None, "count": 0, "error": err}
    ids = get_setting_value("alert_recipients", "") or ""
    n = 0
    for uid in [r.strip() for r in ids.split(",") if r.strip()]:
        try:
            if push_fn(uid, message) is not False:
                n += 1
        except Exception as e:
            logger.warning("nurse fallback push %s: %s", uid[:6], e)
    return {"sent": n > 0, "method": "push", "count": n, "error": None if n else err}


def _relay_failure_detail(err):
    """🛡 26 พ.ย. 2569: ประกอบข้อความสาเหตุที่ส่งเข้ากลุ่มไม่ได้ ให้คนอ่านรู้ว่าต้องแก้อะไร
    — ถ้า LINE เพิ่งตอบ error (ops_status.line.last_error ภายใน 2 นาที) แนบข้อความจริงด้วย."""
    err = err or "ไม่ทราบสาเหตุ"
    try:
        from . import ops_status as ops
        L = ops.snapshot().get("line") or {}
        le, at = L.get("last_error"), L.get("last_error_at")
        if le and at:
            age = (datetime.now(timezone(timedelta(hours=7))) - datetime.fromisoformat(at)).total_seconds()
            if 0 <= age <= 120 and le not in err:
                err = f"{err} · LINE ตอบ: {le[:120]}"
    except Exception:
        pass
    if "nurse_group_id" in err:
        err += " → เปิด ⚙️ ตั้งค่าระบบ ใส่ Group ID กลุ่มพยาบาล"
    elif "'to'" in err or "invalid" in err.lower():
        err += " → Group ID ผิดรูปแบบ (ต้อง C + 32 ตัว) ตรวจใน ⚙️ ตั้งค่าระบบ"
    return err


def _notify_physician_relay_failed(bed, hn, err):
    """🛡 26 พ.ย. 2569: push 1:1 ถึงแพทย์ทันทีเมื่อคำสั่งแพทย์ไม่ถึงกลุ่มพยาบาล
    (เหตุการณ์ 25–26 พ.ย.: เงียบ 16 ชม. โดยไม่มีใครรู้). ไม่ส่งซ้ำถี่กว่า 10 นาที."""
    from flask import current_app
    push_fn = current_app.config.get("LINE_PUSH_FN")
    pid = (get_setting_value("physician_line_id", "") or get_setting_value("alert_recipients", "") or "").split(",")[0].strip()
    if not push_fn or not pid:
        return False
    now = time.time()
    if now - _RELAY_FAIL_NOTIFIED.get("at", 0) < 600:
        return False
    _RELAY_FAIL_NOTIFIED["at"] = now
    msg = (f"⚠️ คำสั่งแพทย์ เตียง {bed or '-'} (HN {hn or '-'}) บันทึกแล้ว "
           f"แต่ยังไม่ถึง LINE กลุ่มพยาบาล\nสาเหตุ: {err}\n"
           f"👉 แจ้งพยาบาลทางอื่นก่อน แล้วแก้ใน ⚙️ ตั้งค่าระบบ")
    return push_fn(pid, msg) is not False


_RELAY_FAIL_NOTIFIED = {}


def _hd_conn():
    import os
    import psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    return psycopg2.connect(db_url, connect_timeout=5)


def _relay_order(kind, ref_id, hn, bed, summary, who, msg, fallback_recipients=False):
    """✍️ ระยะ 2 ข้อ 5 (2 ธ.ค. 2569): ส่งคำสั่งแพทย์เข้ากลุ่มพยาบาล + รหัส C<เลข> ให้ตอบรับ
    ⚙️ order_ack ปิด = push_nurse_group(msg) เดิมทุกตัวอักษร"""
    from . import order_ack as _oa
    return _oa.relay(_hd_conn, lambda m: push_nurse_group(m, fallback_recipients=fallback_recipients),
                     get_setting_value, kind, ref_id, hn, bed, summary, who, msg)


def _relay_checkin(kind, ref_id, hn, summary, msg):
    """4 ธ.ค. 2569 (⚙️ checkin_ack เปิดแล้วเท่านั้นจึงเรียก): อาการเตือน/แจ้งไม่มา จากเช็คอิน → กลุ่มพยาบาล + รหัส C ให้รับทราบ
    กลุ่มส่งไม่ได้ → ส่งผู้รับแจ้งเตือนรายคน · ผู้ป่วยกดส่งซ้ำเนื้อหาเดิม → ไม่ส่งซ้ำ → dict {"sent", ...} | {"duplicate": รหัส}"""
    from . import order_ack as _oa
    if ref_id:
        dup = _oa.find_same(_hd_conn, kind, ref_id, summary)
        if dup:
            return {"sent": False, "duplicate": f"C{dup}"}
    return _oa.relay(_hd_conn, lambda m: push_nurse_group(m, fallback_recipients=True), get_setting_value,
                     kind, ref_id, hn, None, summary, "เช็คอินผู้ป่วย", msg, force=True, suffix_fn=_oa.checkin_suffix)


def _safe_int(val):
    """Return int or None — prevents 'invalid input syntax for type integer'."""
    if val is None:
        return None
    try:
        return int(val)
    except (ValueError, TypeError):
        return None


def _content_disposition(filename, fallback="file"):
    """Build a Content-Disposition header safe for non-ASCII (Thai) filenames.

    HTTP headers must be Latin-1; a Thai filename in the plain `filename=`
    parameter makes the server reject the response (400/502). RFC 5987
    `filename*=UTF-8''...` carries the real name; an ASCII fallback keeps
    old clients working.
    """
    import re as _re
    from urllib.parse import quote
    name = (filename or fallback).replace('"', "")
    ext = ("." + name.rsplit(".", 1)[1]) if "." in name else ""
    ascii_name = _re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_") or (fallback + ext)
    return f"inline; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"


def _thai_now():
    """Current datetime in Thai timezone (UTC+7)."""
    return datetime.now(_THAI_TZ)


def _thai_today():
    """Today's date in Thai timezone (UTC+7)."""
    return _thai_now().date()

hd_bp = Blueprint(
    "hd", __name__,
    url_prefix="/hd/api/v1",
    template_folder="templates",
)

# ── Web UI (template) routes ─────────────────────────────
# Mounted at /hd/* via a second Blueprint so the API prefix
# doesn't collide with page URLs.

hd_web = Blueprint(
    "hd_web", __name__,
    url_prefix="/hd",
    template_folder="templates",
    static_folder="static",
    static_url_path="/static",
)


@hd_web.context_processor
def inject_total_beds():
    """ส่ง total_beds ให้ทุก template อัตโนมัติ — ไม่ต้องใส่รายหน้า."""
    return {"total_beds": HdConfig.TOTAL_BEDS}


@hd_web.route("/")
def hd_index():
    """Redirect root to login."""
    return redirect(url_for("hd_web.hd_login_page"))


@hd_web.route("/login")
def hd_login_page():
    """Render login page."""
    return render_template("hd_login.html")


@hd_web.route("/dashboard")
def hd_dashboard_page():
    """Render 30-bed dashboard."""
    resp = make_response(render_template("hd_dashboard.html", config=HdConfig, total_beds=HdConfig.TOTAL_BEDS))
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    return resp


@hd_web.route("/bedmap")
def hd_bedmap_page():
    """Smart Bed Map — แผนผังห้องฟอกจริง."""
    return render_template("hd_bedmap.html", total_beds=HdConfig.TOTAL_BEDS)


@hd_web.route("/session/new")
def hd_session_new():
    """Render new HD session form (Pre/Intra/Post tabs)."""
    # Pre-load patients for dropdown (server-side)
    patients = []
    db_err = ""
    try:
        import os, psycopg2
        db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
        if db_url:
            conn = psycopg2.connect(db_url, connect_timeout=5)
            with conn.cursor() as cur:
                cur.execute("SELECT hn, patient_name, vascular_access, schedule_days FROM hd_patient_mapping WHERE is_active=TRUE ORDER BY patient_name LIMIT 200")
                patients = [{"hn": r[0], "name": r[1] or "", "va": r[2] or "", "sched": r[3] or ""} for r in cur.fetchall()]
            conn.close()
        else:
            db_err = "no_db_url"
    except Exception as e:
        db_err = str(e)
        logger.warning("session_new patient preload error: %s", e)
    resp = make_response(render_template("hd_session.html", server_patients=patients, db_err=db_err))
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    resp.headers['Pragma'] = 'no-cache'
    return resp


@hd_web.route("/session/<int:session_id>")
def hd_session_detail(session_id):
    """Render existing HD session — loads data via JS."""
    # Pre-load patients for dropdown
    patients = []
    try:
        import os, psycopg2
        db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
        if db_url:
            conn = psycopg2.connect(db_url, connect_timeout=5)
            with conn.cursor() as cur:
                cur.execute("SELECT hn, patient_name, vascular_access, schedule_days FROM hd_patient_mapping WHERE is_active=TRUE ORDER BY patient_name LIMIT 200")
                patients = [{"hn": r[0], "name": r[1] or "", "va": r[2] or "", "sched": r[3] or ""} for r in cur.fetchall()]
            conn.close()
    except Exception:
        pass
    resp = make_response(render_template("hd_session.html", session_id=session_id, server_patients=patients, db_err=""))
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    return resp


@hd_web.route("/patients")
def hd_patient_list_page():
    """Render patient list."""
    return render_template("hd_patient_list.html")


@hd_web.route("/patient/<hn>")
def hd_patient_detail(hn):
    """Patient detail page with history."""
    return render_template("hd_patient_detail.html", patient_hn=hn)


@hd_web.route("/alerts")
def hd_alerts_page():
    """Render clinical alerts page."""
    return render_template("hd_alerts.html")


@hd_web.route("/kpi")
def hd_kpi_page():
    """Render KPI dashboard page."""
    return render_template("hd_kpi.html")


@hd_web.route("/checkin")
def hd_checkin_page():
    """QR Check-in V2 — auto-identify patient from schedule, show history, approve."""
    from .qr_checkin import verify_qr_token
    bed = request.args.get("bed", type=int)
    token = request.args.get("token", "")
    if not bed or not token or not verify_qr_token(bed, token):
        return "<h2>❌ QR Code ไม่ถูกต้องหรือหมดอายุ</h2><a href='/hd/dashboard'>กลับ Dashboard</a>", 400
    return render_template("hd_checkin.html", bed_number=bed, qr_token=token)


@hd_web.route("/calculator")
def hd_calculator_page():
    """Kt/V Calculator page."""
    return render_template("hd_calculator.html")


@hd_web.route("/analytics")
def hd_analytics_page():
    """Render analytics dashboard."""
    return render_template("hd_analytics.html")


@hd_web.route("/settings")
def hd_settings_page():
    """Render admin settings page."""
    return render_template("hd_settings.html")


@hd_web.route("/labs")
def hd_labs_index():
    """Lab Results — หน้ารวมเลือกคนไข้."""
    # Pre-load patients + latest lab server-side — ไม่ต้องพึ่ง API + token
    patients = []
    try:
        import os, psycopg2
        from datetime import date as _date
        db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
        if db_url:
            conn = psycopg2.connect(db_url, connect_timeout=5)
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("SELECT id, hn, patient_name, vascular_access, schedule_days, hospital_hn, dry_weight, default_shift FROM hd_patient_mapping WHERE is_active = TRUE ORDER BY patient_name LIMIT 300")
                prows = cur.fetchall()
                # ดึง Lab ล่าสุดแต่ละคน — ลอง hd_labs VIEW ก่อน, fallback ไป hd_lab_results
                lab_map = {}  # patient_id → {hb, k, ktv, lab_date}
                pids = [r[0] for r in prows]
                if pids:
                    for _lab_sql in [
                        """SELECT DISTINCT ON (patient_id) patient_id, hb, k, ktv, lab_date
                           FROM hd_labs WHERE patient_id = ANY(%s)
                           ORDER BY patient_id, lab_date DESC NULLS LAST""",
                        """SELECT DISTINCT ON (patient_id) patient_id,
                                  hemoglobin, potassium, kt_v, lab_date
                           FROM hd_lab_results WHERE patient_id = ANY(%s)
                           ORDER BY patient_id, lab_date DESC NULLS LAST""",
                    ]:
                        try:
                            cur.execute(_lab_sql, (pids,))
                            for lr in cur.fetchall():
                                _today = _thai_today()
                                _ld = lr[4]
                                lab_map[lr[0]] = {
                                    "hb": float(lr[1]) if lr[1] else None,
                                    "k": float(lr[2]) if lr[2] else None,
                                    "ktv": float(lr[3]) if lr[3] else None,
                                    "lab_date": _ld.isoformat() if _ld else None,
                                    "lab_age": (_today - _ld).days if _ld else None,
                                }
                            break  # สำเร็จ → ไม่ต้อง fallback
                        except Exception:
                            continue  # ลอง query ถัดไป
                hct_map = {}   # 5 ธ.ค. 2569: Hct ล่าสุดที่มีค่าจริง — ล้ม = ไม่มีป้าย Hct (ส่วนอื่นเหมือนเดิม)
                if pids:
                    try:
                        cur.execute("""SELECT DISTINCT ON (patient_id) patient_id, hct FROM hd_labs
                                       WHERE patient_id = ANY(%s) AND hct IS NOT NULL
                                       ORDER BY patient_id, lab_date DESC NULLS LAST""", (pids,))
                        hct_map = {x[0]: float(x[1]) for x in cur.fetchall()}
                    except Exception:
                        hct_map = {}
                meas = {}      # 5 ธ.ค. 2569: ค่าวัดจริงล่าสุดของ Hb/K/Kt/V — ล้ม = ใช้ค่าจากแถวล่าสุดตามเดิม
                try:
                    meas = _latest_measured_labs(cur, pids)
                except Exception:
                    meas = {}
                for r in prows:
                    lb = dict(lab_map.get(r[0], {}))
                    for _k, (_v, _d) in (meas.get(r[0]) or {}).items():
                        lb[_k] = _v
                        if _d and _d.isoformat() != lb.get("lab_date"):
                            lb[_k + "_date"] = _d.isoformat()
                    patients.append({
                        "hn": r[1], "name": r[2] or "", "va": r[3] or "", "sched": r[4] or "", "hct": hct_map.get(r[0]),
                        "hosp_hn": r[5] or "", "dw": float(r[6]) if r[6] is not None else None, "shift": r[7] or None,
                        "hb_date": lb.get("hb_date"), "k_date": lb.get("k_date"), "ktv_date": lb.get("ktv_date"),
                        "hb": lb.get("hb"), "k": lb.get("k"), "ktv": lb.get("ktv"),
                        "lab_date": lb.get("lab_date"), "lab_age": lb.get("lab_age"),
                    })
            conn.close()
    except Exception as e:
        logger.warning("labs_index preload: %s", e)
    import json
    resp = make_response(render_template("hd_labs_index.html", server_patients=json.dumps(patients, ensure_ascii=False)))
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    return resp


@hd_web.route("/labs/<hn>")
def hd_labs_page(hn):
    """Lab Results page for a patient."""
    return render_template("hd_labs.html", patient_hn=hn)


@hd_web.route("/sheet/<int:session_id>")
def hd_sheet_page(session_id):
    """HD Monitoring Sheet page."""
    return render_template("hd_sheet.html", session_id=session_id)


@hd_web.route("/blackbox/<int:session_id>")
def hd_blackbox_page(session_id):
    """📼 ย้อนรอบฟอก (Kidney Black Box) — อ่านอย่างเดียว · flag blackbox_enabled (24 พ.ย. 2569)"""
    from .blackbox import enabled as _bb_on
    if not _bb_on():
        return render_template("hd_blackbox.html", session_id=session_id, disabled=True)
    return render_template("hd_blackbox.html", session_id=session_id, disabled=False)


@hd_bp.route("/blackbox/status", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def blackbox_status():
    from .blackbox import enabled as _bb_on
    return jsonify({"enabled": bool(_bb_on())})


@hd_bp.route("/sessions/<int:session_id>/blackbox", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def session_blackbox(session_id):
    """เส้นเวลารวมทุกตาราง + ข้อเท็จจริง/ข้อมูลที่ขาด/ข้อสันนิษฐาน(กฎ) — ไม่เขียนอะไร"""
    import os
    from .blackbox import enabled as _bb_on, build as _bb_build, rule_limits as _bb_limits
    if not _bb_on():
        return jsonify({"error": "blackbox_disabled", "hint": "ตั้งค่า blackbox_enabled=1 ใน ⚙️ settings"}), 404
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            tl = _bb_build(conn, session_id, _bb_limits(get_setting_value))
        finally:
            conn.close()
        if not tl:
            return jsonify({"error": "ไม่พบรอบฟอก"}), 404
        log_action(user_id=g.get("hd_user_id"), action="blackbox.view", resource_type="session",
                   resource_id=session_id, ip_address=request.remote_addr or "")
        return jsonify(tl)
    except Exception as e:
        logger.error("blackbox error: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_web.route("/ocr-test")
def hd_ocr_test_page():
    """🧪 ทดสอบอ่านจอเครื่องหลายรูป (calibration) — ไม่ผูกผู้ป่วย ไม่บันทึกค่า"""
    return render_template("hd_ocr_test.html")


@hd_web.route("/lab-sheet-accuracy")
def hd_lab_sheet_accuracy_page():
    """📄📊 ความแม่นตัวอ่านใบแล็บ (AI vs พยาบาล) — ขั้น 2"""
    return render_template("hd_lab_sheet_accuracy.html")


@hd_web.route("/lab-sheet-test")
def hd_lab_sheet_test_page():
    """🧪 ทดสอบอ่านใบแล็บ รพ.ระนอง (Lab Sheet Reader ขั้นที่ 1) — ไม่บันทึกค่า ไม่แตะทางเดิน LINE เดิม"""
    return render_template("hd_lab_sheet_test.html")


@hd_web.route("/doc-classify-test")
def hd_doc_classify_test_page():
    """🧭 ทดสอบ AI ตัดสินประเภทเอกสาร (ใบยา/ใบฟอก/ใบแล็บ) — ไม่บันทึก ไม่แตะทางเดิน LINE เดิม"""
    return render_template("hd_doc_classify_test.html")


@hd_web.route("/ocr-accuracy")
def hd_ocr_accuracy_page():
    """📷📊 ความแม่นการอ่านจอเครื่องรายรุ่น (Magic Camera 2.0)"""
    return render_template("hd_ocr_accuracy.html")


@hd_web.route("/alert-quality")
def hd_alert_quality_page():
    """🎯 คุณภาพการแจ้งเตือนย้อนหลัง (ช 1 ธ.ค. 2569)"""
    return render_template("hd_alert_quality.html")


@hd_web.route("/doc/session/<token>")
def hd_doc_session_link(token):
    """📁 ระยะ 2 ข้อ 7: PDF รอบฟอกจากลิงก์ใน LINE (token 24 ชม. · ส่งให้แพทย์/แอดมิน 1:1 เท่านั้น)"""
    from . import hd_docs_line as hdl
    from .daily_records import load_session_record, session_pdf, session_filename
    if not hdl.enabled(get_setting_value):
        return "ปิดใช้งาน", 404
    sid = hdl.parse_link_token(token)
    if not sid:
        return "ลิงก์หมดอายุ — พิมพ์ ขอไฟล์ HD<เลขรอบ> ใน LINE ใหม่", 403
    conn = _hd_conn()
    conn.autocommit = True
    try:
        rec = load_session_record(conn, sid)
    finally:
        conn.close()
    if not rec:
        return "ไม่พบรอบฟอก", 404
    data = session_pdf(rec, get_setting_value("clinic_name", "") or "คลินิกระนอง รักษ์ไต")
    log_action(user_id=None, action="session.pdf_line_link", resource_type="session", resource_id=sid,
               ip_address=request.remote_addr or "")
    return _pdf_response(data, session_filename(rec["hn"], rec["name"], rec["bed"], rec["shift"]))


@hd_web.route("/checkins")
def hd_checkins_page():
    """📋 กระดานเช็คอินก่อนฟอก (4 ธ.ค. 2569 · แพทย์อนุมัติ) — หน้าอ่านอย่างเดียว · API ตรวจสิทธิ์"""
    return render_template("hd_checkins.html")


@hd_web.route("/registers")
def hd_registers_page():
    """🗂 ทะเบียนดูแลผู้ป่วย: วัคซีน · ติดเชื้อเส้นฟอก · รอปลูกถ่ายไต (5 ธ.ค. 2569) — API ตรวจสิทธิ์และสวิตช์"""
    return render_template("hd_registers.html")


@hd_web.route("/link-health")
def hd_link_health_page():
    """🔗 สุขภาพการเชื่อม LINE ↔ HD (2 ธ.ค. 2569 ระยะ 1 ข้อ 4)"""
    return render_template("hd_link_health.html")


@hd_web.route("/blackbox/quality")
def hd_blackbox_quality_page():
    from .blackbox import enabled as _bb_on
    return render_template("hd_blackbox_quality.html", disabled=not _bb_on())


@hd_bp.route("/sessions/<int:session_id>/blackbox/incident-draft", methods=["GET"])
@require_role("physician", "nurse", "admin")
def session_blackbox_incident_draft(session_id):
    """ร่าง incident จากเส้นเวลา — คืนข้อมูลให้เติมฟอร์ม ไม่บันทึกอะไร"""
    import os
    from .blackbox import enabled as _bb_on, build as _bb_build, rule_limits as _bb_limits, incident_draft as _bb_draft
    if not _bb_on():
        return jsonify({"error": "blackbox_disabled"}), 404
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            tl = _bb_build(conn, session_id, _bb_limits(get_setting_value))
        finally:
            conn.close()
        if not tl:
            return jsonify({"error": "ไม่พบรอบฟอก"}), 404
        return jsonify(_bb_draft(tl, _safe_int(request.args.get("alert_id"))))
    except Exception as e:
        logger.error("blackbox draft: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/sessions/<int:session_id>/blackbox/narrative", methods=["POST"])
@require_role("physician", "admin")
def session_blackbox_narrative(session_id):
    """ชั้น AI เรียบเรียง 'ข้อสันนิษฐาน' — flag แยก (blackbox_ai_enabled) · แพทย์/แอดมินเท่านั้น · ไม่ส่งชื่อ/HN"""
    import os
    from .blackbox import enabled as _bb_on, ai_enabled as _ai_on, build as _bb_build, rule_limits as _bb_limits, ai_narrative as _ai
    if not _bb_on():
        return jsonify({"error": "blackbox_disabled"}), 404
    if not _ai_on():
        return jsonify({"error": "ai_disabled", "hint": "ตั้งค่า blackbox_ai_enabled=1 ใน ⚙️ settings"}), 404
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            tl = _bb_build(conn, session_id, _bb_limits(get_setting_value))
        finally:
            conn.close()
        if not tl:
            return jsonify({"error": "ไม่พบรอบฟอก"}), 404
        res = _ai(tl)
        log_action(user_id=g.get("hd_user_id"), action="blackbox.ai_narrative", resource_type="session",
                   resource_id=session_id, new_values={"ok": "text" in res}, ip_address=request.remote_addr or "")
        return jsonify(res), (200 if "text" in res else 502)
    except Exception as e:
        logger.error("blackbox narrative: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/blackbox/quality", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def blackbox_quality():
    """ตัวชี้วัดคุณภาพรายเดือนระดับหน่วย (SQL ล้วน) ?month=YYYY-MM"""
    import os
    from .blackbox import enabled as _bb_on, quality_metrics as _qm, rule_limits as _bb_limits
    if not _bb_on():
        return jsonify({"error": "blackbox_disabled"}), 404
    m = (request.args.get("month") or _thai_today().strftime("%Y-%m")).strip()
    try:
        y, mo = int(m[:4]), int(m[5:7])
    except ValueError:
        return jsonify({"error": "month=YYYY-MM"}), 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            out = _qm(conn, y, mo, _bb_limits(get_setting_value))
        finally:
            conn.close()
        return jsonify(out)
    except Exception as e:
        logger.error("blackbox quality: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/blackbox/review-queue", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def blackbox_review_queue():
    """รอบของวัน (?date=YYYY-MM-DD, ค่าเริ่มต้น = เมื่อวาน) ที่มีจุดที่ควรทบทวน/ช่องว่างข้อมูล"""
    import os
    from datetime import timedelta as _td
    from .blackbox import enabled as _bb_on, review_queue as _rq, rule_limits as _bb_limits
    if not _bb_on():
        return jsonify({"error": "blackbox_disabled", "enabled": False}), 404
    ds = (request.args.get("date") or "").strip()
    try:
        day = datetime.strptime(ds, "%Y-%m-%d").date() if ds else (_thai_today() - _td(days=1))
    except ValueError:
        return jsonify({"error": "date=YYYY-MM-DD"}), 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            out = _rq(conn, day, _bb_limits(get_setting_value))
        finally:
            conn.close()
        return jsonify(out)
    except Exception as e:
        logger.error("blackbox review queue: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/blackbox/audit-hash", methods=["GET", "POST"])
@require_role("physician", "admin", "auditor")
def blackbox_audit_hash():
    """GET ?date= → ตรวจว่า audit log ของวันนั้นตรงกับ hash ที่เก็บไว้ · POST {date} → คำนวณ+เก็บตอนนี้ (admin)"""
    import os
    from datetime import timedelta as _td
    from flask import current_app
    from .blackbox import audit_hash_verify as _verify, audit_hash_run as _run
    ds = ((request.get_json(silent=True) or {}).get("date") if request.method == "POST" else request.args.get("date")) or ""
    try:
        day = datetime.strptime(ds, "%Y-%m-%d").date() if ds else (_thai_today() - _td(days=1))
    except ValueError:
        return jsonify({"error": "date=YYYY-MM-DD"}), 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            if request.method == "POST":
                if g.get("hd_role") not in ("admin", "physician"):
                    return jsonify({"error": "forbidden"}), 403
                bucket = getattr(current_app.config.get("STORAGE_OBJ"), "_bucket", None)
                out = _run(conn, day, bucket)
                log_action(user_id=g.get("hd_user_id"), action="blackbox.audit_hash", resource_type="audit",
                           new_values={"date": day.isoformat(), "rows": out["rows"]}, ip_address=request.remote_addr or "")
            else:
                out = _verify(conn, day)
        finally:
            conn.close()
        return jsonify(out)
    except Exception as e:
        logger.error("blackbox audit hash: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_web.route("/worksheet/<int:session_id>")
def hd_worksheet_page(session_id):
    """HD Work Sheet Interactive — พยาบาลกรอก checklist."""
    return render_template("hd_worksheet.html", session_id=session_id)


@hd_web.route("/epo-dashboard/<hn>")
def hd_epo_dashboard_page(hn):
    """EPO Response Dashboard page."""
    return render_template("hd_epo_dashboard.html", patient_hn=hn)


@hd_web.route("/quality")
def hd_quality_page():
    """Quality indicators page."""
    return render_template("hd_quality.html")


@hd_web.route("/checklist/page")
def checklist_page():
    """Render the daily checklist page — auth handled by JS/API."""
    return render_template("hd_checklist.html")


@hd_web.route("/morning-brief")
def morning_brief_page():
    """Render the Morning Brief web page — auth handled by JS/API."""
    return render_template("hd_morning_brief.html")


@hd_web.route("/clinic-profile")
def clinic_profile_page():
    """Clinic Profile & Accreditation — 10 tabs."""
    return render_template("hd_clinic_profile.html")


@hd_web.route("/water-ro")
def water_ro_page():
    """ตรวจระบบน้ำ RO ประจำวัน — ปฏิทิน/รายการ/กรอกเอง."""
    return render_template("hd_water_ro.html")


@hd_web.route("/handover")
def hd_handover_page():
    """Shift Handover — สรุปส่งต่อเวรดิจิทัล."""
    return render_template("hd_handover.html")


@hd_web.route("/radar")
def hd_radar_page():
    """ข้อ 5 (17 พ.ย. 2569): เรดาร์หัวหน้าเวร — ทุกเตียงเรียงตามความเร่งด่วน"""
    return render_template("hd_radar.html")


@hd_web.route("/tv")
def hd_tv_page():
    """Nurse Station TV mode — standalone, dark, auto-refresh, no nav (ว้าว #6)."""
    resp = make_response(render_template("hd_tv.html"))
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    return resp


@hd_web.after_request
def _no_cache_sw(resp):
    """Service worker + manifest must never be cached by the browser/CDN, or a broken SW lingers for days."""
    try:
        if request.path.endswith(("/static/sw.js", "/static/manifest.json")):
            resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            resp.headers["Service-Worker-Allowed"] = "/hd/"
    except Exception:
        pass
    return resp


@hd_web.route("/patient-card/<hn>")
def patient_card_page(hn):
    """Printable patient card (name + schedule + portal QR) — staff page."""
    return render_template("hd_patient_card.html", patient_hn=hn)


@hd_web.route("/my/<token>")
def patient_portal_page(token):
    """Patient Portal — mobile-friendly page for the patient to view their own HD results."""
    return render_template("hd_patient_portal.html", token=token)


@hd_web.route("/weekly")
def weekly_page():
    """ตารางฟอกรายสัปดาห์ 7 วัน × 3 รอบ — for the unit wall / TV."""
    return render_template("hd_weekly.html")


@hd_web.route("/fluid")
def fluid_page():
    """Fluid Status Center — BCM quarterly assessments vs dry weight."""
    return render_template("hd_fluid.html")


@hd_web.route("/patient/<hn>/trends")
def patient_trends_page(hn):
    """Patient Trend Dashboard — กราฟ Hb, Kt/V, น้ำหนัก, BP 6 เดือน."""
    return render_template("hd_trends.html", patient_hn=hn)


@hd_web.route("/patient/<hn>/360")
def patient_360_page(hn):
    """Patient 360 — one timeline of sessions, alerts, labs, ESA, drugs, incidents."""
    return render_template("hd_patient_360.html", patient_hn=hn)


@hd_web.route("/privacy")
def privacy_page():
    """Public privacy notice (no patient data). Linked from patient-facing messages."""
    from .pdpa import NOTICE_VERSION, notice_text
    txt = notice_text(get_setting_value("clinic_name", "") or "คลินิกระนอง รักษ์ไต", get_setting_value("clinic_phone", "") or "")
    return render_template("hd_privacy.html", notice=txt, version=NOTICE_VERSION)


@hd_web.route("/consents")
def consents_page():
    return render_template("hd_consents.html")


@hd_web.route("/scheduler")
def scheduler_page():
    """Smart Bed Scheduler — week plan with HBV/HCV zones and machine status."""
    return render_template("hd_scheduler.html")


@hd_web.route("/clinic-pulse")
def clinic_pulse_page():
    """🫀 Live Clinic Pulse — ชีพจรคลินิก real-time."""
    return render_template("hd_clinic_pulse.html")


@hd_web.route("/ai")
def ai_chat_page():
    """🤖 AI Assistant — ถามอะไรก็ตอบจากข้อมูลจริง."""
    return render_template("hd_ai_chat.html")


@hd_web.route("/srt-report")
def srt_report_page():
    """ศ.ร.ต. Auto Report — รายงานคุณภาพรายเดือน."""
    return render_template("hd_srt_report.html")


@hd_web.route("/adequacy")
def adequacy_page():
    """Adequacy Guardian — Kt/V per patient with levers to reach target."""
    return render_template("hd_adequacy.html")


@hd_web.route("/anemia")
def anemia_page():
    """Anemia Command Center — iron + ESA + Hb trajectory for every patient."""
    return render_template("hd_anemia.html")


@hd_web.route("/va-watch")
def va_watch_page():
    """VA Watch — vascular access trend per patient."""
    return render_template("hd_va_watch.html")


@hd_web.route("/esa")
def esa_autopilot_page():
    """ESA Autopilot — proposals waiting for the physician."""
    return render_template("hd_esa.html")


@hd_web.route("/daily")
def daily_log_page():
    """ทะเบียนประจำวัน — every session of a date, grouped by shift."""
    return render_template("hd_daily_log.html")


# ── Daily log (ทะเบียนประจำวัน) ───────────────────────────

_DAILY_LOG_SQL = """
    SELECT s.id, s.shift, s.bed_number, s.status,
           p.hn, p.patient_name, p.vascular_access,
           s.started_at, s.ended_at,
           s.pre_weight, s.post_weight, p.dry_weight, s.uf_goal, s.actual_uf,
           s.esa_given, s.esa_drug_given, s.esa_dose_given, s.esa_route, s.esa_skip_reason,
           s.hb_value, s.hct_value, s.notes,
           (SELECT COUNT(*) FROM hd_vital_signs v WHERE v.session_id = s.id AND v.sbp IS NOT NULL),
           (SELECT COUNT(*) FROM hd_clinical_alerts a WHERE a.session_id = s.id),
           (SELECT COUNT(*) FROM hd_clinical_alerts a WHERE a.session_id = s.id AND a.severity::text = 'critical'),
           (SELECT sbp || '/' || dbp FROM hd_vital_signs v WHERE v.session_id = s.id AND v.sbp IS NOT NULL
              ORDER BY v.recorded_at ASC LIMIT 1),
           (SELECT sbp || '/' || dbp FROM hd_vital_signs v WHERE v.session_id = s.id AND v.sbp IS NOT NULL
              ORDER BY v.recorded_at DESC LIMIT 1),
           (SELECT MIN(sbp) FROM hd_vital_signs v WHERE v.session_id = s.id)
    FROM hd_sessions s
    JOIN hd_patient_mapping p ON p.id = s.patient_id
    WHERE s.session_date = %s
    ORDER BY CASE COALESCE(s.shift,'morning') WHEN 'morning' THEN 0 WHEN 'afternoon' THEN 1 ELSE 2 END,
             s.bed_number, s.id
"""

_DAILY_LOG_COLS = ["session_id", "shift", "bed", "status", "hn", "patient_name", "vascular_access",
                   "started_at", "ended_at", "pre_weight", "post_weight", "dry_weight", "uf_goal",
                   "actual_uf", "esa_given", "esa_drug", "esa_dose", "esa_route", "esa_skip_reason",
                   "hb", "hct", "notes", "vital_count", "alert_count", "critical_count",
                   "pre_bp", "post_bp", "min_sbp"]


def _daily_log_rows(date_str):
    import os
    import psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return []
    conn = psycopg2.connect(db_url, connect_timeout=5)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(_DAILY_LOG_SQL, (date_str,))
            rows = cur.fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        d = dict(zip(_DAILY_LOG_COLS, r))
        for k in ("started_at", "ended_at"):
            d[k] = (d[k].isoformat() + "Z") if d[k] else None
        for k in ("pre_weight", "post_weight", "dry_weight", "uf_goal", "actual_uf", "hb", "hct"):
            d[k] = float(d[k]) if d[k] is not None else None
        d["shift"] = d["shift"] or "morning"
        if d["actual_uf"] is None and d["pre_weight"] and d["post_weight"]:
            d["actual_uf"] = round((d["pre_weight"] - d["post_weight"]) * 1000)
        out.append(d)
    return out


def _parse_date_arg(default_today=True):
    from datetime import date as _d
    s = (request.args.get("date") or "").strip()
    if s:
        try:
            return _d.fromisoformat(s)
        except ValueError:
            pass
    return _thai_today() if default_today else None


@hd_bp.route("/daily-log", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def daily_log():
    """All sessions of one date (default: today, Thai time), grouped by shift."""
    day = _parse_date_arg()
    try:
        rows = _daily_log_rows(day.isoformat())
    except Exception as e:
        logger.error("daily_log error: %s", e)
        return jsonify({"date": day.isoformat(), "error": str(e), "shifts": {}, "total": 0}), 500
    shifts = {"morning": [], "afternoon": [], "evening": []}
    for r in rows:
        shifts.setdefault(r["shift"], []).append(r)
    completed = [r for r in rows if r["status"] == "completed"]
    summary = {
        "total": len(rows),
        "completed": len(completed),
        "in_progress": sum(1 for r in rows if r["status"] == "in_progress"),
        "cancelled": sum(1 for r in rows if r["status"] == "cancelled"),
        "esa_given": sum(1 for r in completed if r["esa_given"] is True),
        "with_alerts": sum(1 for r in rows if r["alert_count"]),
        "total_uf_ml": round(sum(r["actual_uf"] or 0 for r in completed)),
    }
    return jsonify({"date": day.isoformat(), "shifts": shifts, "summary": summary, "total": len(rows)})


def _daily_log_csv_bytes(day, rows):
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["วันที่", "รอบ", "เตียง", "สถานะ", "HN", "ชื่อ-สกุล", "VA", "เริ่ม", "สิ้นสุด",
                "นน.ก่อน", "นน.หลัง", "DW", "UF เป้า", "UF จริง", "BP ก่อน", "BP หลัง", "SBP ต่ำสุด",
                "ESA ฉีด", "ชนิด ESA", "ขนาด", "ทาง", "เหตุผลงด", "Hb", "Hct",
                "Vital ครั้ง", "Alert", "Critical", "หมายเหตุ", "session_id"])
    th = {"morning": "เช้า", "afternoon": "บ่าย", "evening": "ค่ำ"}
    for r in rows:
        def t(ts):
            if not ts:
                return ""
            from datetime import datetime, timedelta
            return (datetime.fromisoformat(ts.replace("Z", "")) + timedelta(hours=7)).strftime("%H:%M")
        w.writerow([day.isoformat(), th.get(r["shift"], r["shift"]), r["bed"], r["status"], r["hn"],
                    r["patient_name"], r["vascular_access"] or "", t(r["started_at"]), t(r["ended_at"]),
                    r["pre_weight"] or "", r["post_weight"] or "", r["dry_weight"] or "",
                    r["uf_goal"] or "", r["actual_uf"] or "", r["pre_bp"] or "", r["post_bp"] or "",
                    r["min_sbp"] or "",
                    {True: "ฉีด", False: "งด"}.get(r["esa_given"], ""), r["esa_drug"] or "",
                    r["esa_dose"] or "", r["esa_route"] or "", r["esa_skip_reason"] or "",
                    r["hb"] or "", r["hct"] or "", r["vital_count"], r["alert_count"],
                    r["critical_count"], (r["notes"] or "").replace("\n", " "), r["session_id"]])
    return ("﻿" + buf.getvalue()).encode("utf-8")


def _pdf_response(data, fname):
    resp = Response(data, mimetype="application/pdf")
    resp.headers["Content-Disposition"] = _content_disposition(fname, "record.pdf")
    return resp


@hd_bp.route("/daily-log.csv", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def daily_log_csv():
    """CSV export of one day (UTF-8 BOM so Excel shows Thai correctly)."""
    day = _parse_date_arg()
    rows = _daily_log_rows(day.isoformat())
    data = _daily_log_csv_bytes(day, rows)
    fname = f"HD-{day.isoformat()}.csv"
    resp = Response(data, mimetype="text/csv; charset=utf-8")
    resp.headers["Content-Disposition"] = _content_disposition(fname, fname)
    log_action(user_id=g.get("hd_user_id"), action="daily_log.export", resource_type="daily_log",
               new_values={"date": day.isoformat(), "rows": len(rows)}, ip_address=request.remote_addr or "")
    return resp


@hd_bp.route("/daily-log/<shift>.pdf", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def daily_log_shift_pdf(shift):
    """PDF table of one shift (เช้า/บ่าย/ค่ำ) of one day."""
    from .daily_records import shift_pdf, SHIFT_TH
    if shift not in SHIFT_TH:
        return jsonify({"error": "shift must be morning/afternoon/evening"}), 400
    day = _parse_date_arg()
    rows = [r for r in _daily_log_rows(day.isoformat()) if r["shift"] == shift]
    data = shift_pdf(day, shift, rows, get_setting_value("clinic_name", "") or "คลินิกระนอง รักษ์ไต")
    return _pdf_response(data, f"HD-{day.isoformat()}-{SHIFT_TH[shift]}.pdf")


@hd_bp.route("/sessions/<int:session_id>/record.pdf", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def session_record_pdf(session_id):
    """Per-session PDF: summary page + Monitoring Sheet page."""
    import os
    import psycopg2
    from .daily_records import load_session_record, session_pdf, session_filename
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "Database not configured"}), 500
    conn = psycopg2.connect(db_url, connect_timeout=5)
    conn.autocommit = True
    try:
        rec = load_session_record(conn, session_id)
    finally:
        conn.close()
    if not rec:
        return jsonify({"error": "session not found"}), 404
    data = session_pdf(rec, get_setting_value("clinic_name", "") or "คลินิกระนอง รักษ์ไต")
    log_action(user_id=g.get("hd_user_id"), action="session.pdf", resource_type="session",
               resource_id=session_id, ip_address=request.remote_addr or "")
    return _pdf_response(data, session_filename(rec["hn"], rec["name"], rec["bed"], rec["shift"]))


# ── Work Sheet Interactive API ─────────────────────────────

_WS_BOOL_COLS = [
    "assess_anxiety", "assess_sleep_disturbance", "assess_dyspnea", "assess_orthopnea",
    "assess_crepitation", "assess_jvp_engorged", "assess_arrhythmia", "assess_fever",
    "assess_headache", "assess_nausea_vomiting", "assess_anorexia", "assess_weakness",
    "assess_prolong_bleeding", "assess_pale", "assess_edema", "assess_itching",
    "assess_constipation", "assess_urine",
    "test_leak", "va_thrill", "va_bruit",
    "comp_hypotension", "comp_hypertension", "comp_muscle_cramp", "comp_chest_pain",
    "comp_headache", "comp_fever_chill", "comp_arrhythmia", "comp_va_problem",
    "comp_dialyzer", "comp_cardiac_arrest", "comp_dds", "comp_air_embolism", "comp_no_complication",
    "tech_blood_leak", "tech_clot_dialyzer", "tech_clotted_bloodline",
    "tech_machine_problem", "tech_needle_gt2", "tech_no_complication",
    # Nursing Management
    "nm_monitor_vs", "nm_psycho_support", "nm_oxygen", "nm_trendelenburg",
    "nm_decrease_ufr", "nm_decrease_bfr", "nm_hypertonic", "nm_access_flow",
    "nm_hot_compress", "nm_cold_compress", "nm_aspirate",
    "nm_chang_dialyzer", "nm_chang_bloodline", "nm_post_hd_care",
    # Health Education
    "he_nutrition", "he_vascular_access", "he_exercise", "he_personal_hygiene",
    "he_medication", "he_fluid_control", "he_kt",
]
_WS_TEXT_COLS = ["disinfectant", "va_type", "va_site", "nursing_dx",
                 "nursing_note", "doctor_order", "health_ed",
                 # Doctor Note interactive
                 "dx_fever", "dx_dyspnea", "dx_chest_pain", "dx_headache", "dx_cramp",
                 "post_dyspnea", "post_bleeding",
                 "discharge_type", "discharge_mobility",
                 "nurse_start_name", "nurse_end_name"]
_WS_INT_COLS = ["nurse_start_id", "nurse_end_id", "bp_discharge_sbp", "bp_discharge_dbp"]
_WS_ALL_COLS = _WS_BOOL_COLS + _WS_TEXT_COLS + _WS_INT_COLS


@hd_bp.route("/sessions/<int:session_id>/worksheet-data", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def get_worksheet_data(session_id):
    """Load Work Sheet checklist data for a session."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "Database not configured"}), 500
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        _ensure_ws_table(conn)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(f"SELECT {', '.join(_WS_ALL_COLS)}, updated_at FROM hd_worksheet_data WHERE session_id = %s", (session_id,))
            row = cur.fetchone()
            if not row:
                return jsonify({"data": None, "saved": False})
            d = {}
            for i, col in enumerate(_WS_ALL_COLS):
                d[col] = row[i]
            d["updated_at"] = row[-1].isoformat() if row[-1] else None
            return jsonify({"data": d, "saved": True})
    except Exception as e:
        logger.error("get_worksheet_data: %s", e)
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


_WS_CREATE_SQL = """CREATE TABLE IF NOT EXISTS hd_worksheet_data (
    id SERIAL PRIMARY KEY,
    session_id INTEGER NOT NULL UNIQUE REFERENCES hd_sessions(id),
    assess_anxiety BOOLEAN, assess_sleep_disturbance BOOLEAN,
    assess_dyspnea BOOLEAN, assess_orthopnea BOOLEAN,
    assess_crepitation BOOLEAN, assess_jvp_engorged BOOLEAN,
    assess_arrhythmia BOOLEAN, assess_fever BOOLEAN,
    assess_headache BOOLEAN, assess_nausea_vomiting BOOLEAN,
    assess_anorexia BOOLEAN, assess_weakness BOOLEAN,
    assess_prolong_bleeding BOOLEAN, assess_pale BOOLEAN,
    assess_edema BOOLEAN, assess_itching BOOLEAN,
    assess_constipation BOOLEAN, assess_urine BOOLEAN,
    test_leak BOOLEAN, disinfectant VARCHAR(30),
    va_type VARCHAR(20), va_thrill BOOLEAN, va_bruit BOOLEAN, va_site VARCHAR(50),
    nursing_dx TEXT,
    comp_hypotension BOOLEAN, comp_hypertension BOOLEAN, comp_muscle_cramp BOOLEAN,
    comp_chest_pain BOOLEAN, comp_headache BOOLEAN, comp_fever_chill BOOLEAN,
    comp_arrhythmia BOOLEAN, comp_va_problem BOOLEAN, comp_dialyzer BOOLEAN,
    comp_cardiac_arrest BOOLEAN, comp_dds BOOLEAN, comp_air_embolism BOOLEAN,
    comp_no_complication BOOLEAN,
    tech_blood_leak BOOLEAN, tech_clot_dialyzer BOOLEAN, tech_clotted_bloodline BOOLEAN,
    tech_machine_problem BOOLEAN, tech_needle_gt2 BOOLEAN, tech_no_complication BOOLEAN,
    nursing_note TEXT, doctor_order TEXT, health_ed TEXT,
    nurse_start_id INTEGER, nurse_end_id INTEGER,
    created_at TIMESTAMP DEFAULT NOW(), updated_at TIMESTAMP DEFAULT NOW(),
    updated_by INTEGER
)"""


_WS_ALTER_SQLS = [
    # Doctor Note
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS dx_fever VARCHAR(10)",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS dx_dyspnea VARCHAR(10)",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS dx_chest_pain VARCHAR(10)",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS dx_headache VARCHAR(10)",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS dx_cramp VARCHAR(10)",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS post_dyspnea VARCHAR(10)",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS post_bleeding VARCHAR(10)",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS discharge_type VARCHAR(20)",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS discharge_mobility VARCHAR(20)",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS bp_discharge_sbp INTEGER",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS bp_discharge_dbp INTEGER",
    # Nursing Management
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS nm_monitor_vs BOOLEAN",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS nm_psycho_support BOOLEAN",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS nm_oxygen BOOLEAN",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS nm_trendelenburg BOOLEAN",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS nm_decrease_ufr BOOLEAN",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS nm_decrease_bfr BOOLEAN",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS nm_hypertonic BOOLEAN",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS nm_access_flow BOOLEAN",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS nm_hot_compress BOOLEAN",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS nm_cold_compress BOOLEAN",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS nm_aspirate BOOLEAN",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS nm_chang_dialyzer BOOLEAN",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS nm_chang_bloodline BOOLEAN",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS nm_post_hd_care BOOLEAN",
    # Health Education
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS he_nutrition BOOLEAN",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS he_vascular_access BOOLEAN",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS he_exercise BOOLEAN",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS he_personal_hygiene BOOLEAN",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS he_medication BOOLEAN",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS he_fluid_control BOOLEAN",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS he_kt BOOLEAN",
    # Nurse signature names
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS nurse_start_name VARCHAR(100)",
    "ALTER TABLE hd_worksheet_data ADD COLUMN IF NOT EXISTS nurse_end_name VARCHAR(100)",
]


def _ensure_ws_table(conn):
    """Ensure hd_worksheet_data table + all columns exist."""
    try:
        old_ac = conn.autocommit
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(_WS_CREATE_SQL)
            for sql in _WS_ALTER_SQLS:
                try:
                    cur.execute(sql)
                except Exception:
                    pass
        conn.autocommit = old_ac
    except Exception as e:
        logger.debug("_ensure_ws_table: %s", e)
        try:
            conn.rollback()
        except Exception:
            pass


@hd_bp.route("/sessions/<int:session_id>/worksheet-data", methods=["POST"])
@require_role("physician", "nurse", "admin")
def save_worksheet_data(session_id):
    """Save or update Work Sheet checklist data."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "Database not configured"}), 500
    body = request.get_json(silent=True) or {}
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        # Ensure table exists (autocommit mode — won't break main transaction)
        _ensure_ws_table(conn)

        with conn.cursor() as cur:
            # Auto-fill nurse name from logged-in user
            user_id = g.get("hd_user_id")
            user_role = g.get("hd_role", "")
            nurse_name_auto = None
            if user_id and user_role in ("nurse", "admin"):
                try:
                    cur.execute("SELECT full_name FROM hd_users WHERE id = %s", (user_id,))
                    nr = cur.fetchone()
                    if nr:
                        nurse_name_auto = nr[0]
                except Exception:
                    pass

            # Build values
            vals = {}
            for col in _WS_BOOL_COLS:
                v = body.get(col)
                vals[col] = bool(v) if v is not None else None
            for col in _WS_TEXT_COLS:
                vals[col] = body.get(col) or None
            for col in _WS_INT_COLS:
                v = body.get(col)
                vals[col] = int(v) if v else None

            # Auto-fill nurse names if not explicitly set
            if nurse_name_auto:
                if not vals.get("nurse_start_name"):
                    vals["nurse_start_name"] = nurse_name_auto
                vals["nurse_end_name"] = nurse_name_auto  # always update end nurse
                vals["nurse_end_id"] = user_id

            cols = list(vals.keys())
            placeholders = ", ".join(["%s"] * len(cols))
            update_set = ", ".join([f"{c} = EXCLUDED.{c}" for c in cols])
            sql = f"""INSERT INTO hd_worksheet_data (session_id, {', '.join(cols)}, updated_at, updated_by)
                      VALUES (%s, {placeholders}, NOW(), %s)
                      ON CONFLICT (session_id) DO UPDATE SET {update_set},
                          updated_at = NOW(), updated_by = EXCLUDED.updated_by
                      RETURNING id"""
            params = [session_id] + [vals[c] for c in cols] + [g.get("hd_user_id")]
            cur.execute(sql, params)
            rid = cur.fetchone()[0]
        conn.commit()
        log_action(user_id=g.get("hd_user_id"), action="worksheet.save", resource_type="hd_worksheet_data",
                   resource_id=session_id, ip_address=request.remote_addr or "")
        return jsonify({"id": rid, "saved": True}), 200
    except Exception as e:
        logger.error("save_worksheet_data: %s", e)
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@hd_bp.route("/sessions/<int:session_id>/worksheet.pdf", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def session_worksheet_pdf(session_id):
    """PDF ใบบันทึกรอบฟอก (Hemodialysis Work Sheet) ตามแบบฟอร์มคลินิก."""
    import os
    import psycopg2
    from .hd_worksheet import load_and_build
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "Database not configured"}), 500
    conn = psycopg2.connect(db_url, connect_timeout=5)
    conn.autocommit = True
    try:
        mode = request.args.get("mode", "draw")  # draw=แบบB (default), overlay=แบบA

        # Debug: if ?debug_ws=1, return ws_data as JSON instead of PDF
        if request.args.get("debug_ws"):
            from .hd_worksheet import load_and_build as _lab
            # Load ws_data the same way as load_and_build
            try:
                conn_dbg = psycopg2.connect(db_url, connect_timeout=5)
                conn_dbg.autocommit = True
                with conn_dbg.cursor() as cur_dbg:
                    cur_dbg.execute("SELECT * FROM hd_worksheet_data WHERE session_id = %s", (session_id,))
                    ws_row_dbg = cur_dbg.fetchone()
                    if ws_row_dbg:
                        col_names_dbg = [desc[0] for desc in cur_dbg.description]
                        ws_data_dbg = dict(zip(col_names_dbg, ws_row_dbg))
                        non_null = {k: v for k, v in ws_data_dbg.items() if v is not None}
                        return jsonify({"ws_data_found": True, "non_null_count": len(non_null),
                                        "sample": {k: v for k, v in list(non_null.items())[:15]}})
                    else:
                        return jsonify({"ws_data_found": False, "session_id": session_id})
                conn_dbg.close()
            except Exception as dbg_err:
                return jsonify({"debug_error": str(dbg_err)})

        data, fname = load_and_build(conn, session_id,
                                     get_setting_value("clinic_name", "") or "ระนอง รักษ์ไต",
                                     mode=mode)
    finally:
        conn.close()
    if not data:
        return jsonify({"error": "session not found"}), 404
    log_action(user_id=g.get("hd_user_id"), action="session.worksheet_pdf", resource_type="session",
               resource_id=session_id, ip_address=request.remote_addr or "")
    return _pdf_response(data, fname)


@hd_bp.route("/worksheets/batch.pdf", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def batch_worksheets_pdf():
    """ข้อ 5: Batch print — รวม Work Sheet ทั้งเวร/วัน เป็น PDF เดียว.
    ?date=YYYY-MM-DD&shift=morning|afternoon|evening (optional)"""
    import os
    import psycopg2
    from .hd_worksheet import load_and_build

    day = request.args.get("date", _thai_today().isoformat())
    shift = request.args.get("shift")

    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "Database not configured"}), 500

    conn = psycopg2.connect(db_url, connect_timeout=5)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            sql = "SELECT id FROM hd_sessions WHERE session_date = %s AND status = 'completed'"
            params = [day]
            if shift:
                sql += " AND shift = %s"
                params.append(shift)
            sql += " ORDER BY bed_number, started_at"
            cur.execute(sql, params)
            ids = [r[0] for r in cur.fetchall()]

        if not ids:
            return jsonify({"error": f"No completed sessions on {day}"}), 404

        # Merge all PDFs
        from pypdf import PdfReader, PdfWriter
        import io as _io
        writer = PdfWriter()
        clinic = get_setting_value("clinic_name", "") or "ระนอง รักษ์ไต"

        for sid in ids:
            pdf_bytes, _ = load_and_build(conn, sid, clinic, mode="draw")
            if pdf_bytes:
                reader = PdfReader(_io.BytesIO(pdf_bytes))
                for page in reader.pages:
                    writer.add_page(page)
    finally:
        conn.close()

    if len(writer.pages) == 0:
        return jsonify({"error": "No worksheets generated"}), 404

    out = _io.BytesIO()
    writer.write(out)
    shift_th = {"morning": "เช้า", "afternoon": "บ่าย", "evening": "ค่ำ"}.get(shift or "", "ทั้งวัน")
    fname = f"HD-WorkSheets-{day}-{shift_th}.pdf"
    log_action(user_id=g.get("hd_user_id"), action="session.batch_worksheets", resource_type="batch",
               resource_id=day, ip_address=request.remote_addr or "")
    return _pdf_response(out.getvalue(), fname)



def run_daily_export(day, trigger="manual", user=None):
    """Render CSV + shift PDFs + session PDFs for `day` and upload to GCS
    (HD-Records/YYYY/YYYY-MM/YYYY-MM-DD/). Pushes a LINE summary to the
    physician. Returns the manifest. Used by the 22:30 scheduler and the
    '📦 ส่งสำเนา' button."""
    import os
    import psycopg2
    from flask import current_app
    from .daily_records import export_day, gcs_upload_fn, drive_upload_fn, combined_upload_fn, record_folder
    storage_obj = current_app.config.get("STORAGE_OBJ")
    gcs_up = gcs_upload_fn(storage_obj)
    _wire_drive_token()
    drive_up = drive_upload_fn()
    upload = combined_upload_fn(gcs_up, drive_up) if (gcs_up or drive_up) else None
    bucket_name = getattr(storage_obj, "bucket_name", None) or os.environ.get("GCS_BUCKET_NAME", "")
    if upload is None:
        res = {"ok": 0, "failed": 0, "files": [], "folder": record_folder(day), "date": day.isoformat(),
               "error": "GCS ไม่พร้อม (storage ไม่ได้เชื่อมต่อ) — ไฟล์ยังดาวน์โหลดจากหน้าทะเบียนได้"}
    else:
        db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
        conn = psycopg2.connect(db_url, connect_timeout=5)
        conn.autocommit = True
        try:
            rows = _daily_log_rows(day.isoformat())
            csv_bytes = _daily_log_csv_bytes(day, rows)
            res = export_day(conn, day, rows, csv_bytes, upload,
                             get_setting_value("clinic_name", "") or "คลินิกระนอง รักษ์ไต")
        finally:
            conn.close()
        res["bucket"] = bucket_name
        res["drive_enabled"] = drive_up is not None
        res["drive_ok"] = sum(1 for f in res["files"] if f.get("drive") is True)
        res["drive_failed"] = sum(1 for f in res["files"] if "drive" in f and f.get("drive") is not True)
    res["trigger"] = trigger
    log_action(user_id=user, action="daily_log.gcs_export", resource_type="daily_log",
               new_values={"date": day.isoformat(), "ok": res["ok"], "failed": res["failed"],
                           "trigger": trigger, "error": res.get("error")}, ip_address="")
    # 4 ธ.ค. 2569 (ข้อ 7): จำผลรอบอัตโนมัติไว้ให้ Morning Brief ตรวจทุกเช้า · ⚙️ night_report_mode = fail_only → สำเร็จไม่ส่ง LINE
    _quiet_ok = False
    try:
        from . import ops_digest as _od
        if trigger == "scheduled":
            _set_setting("last_daily_export", _od.export_status(res, day))
            _quiet_ok = _od.night_mode(get_setting_value) == "fail_only" and not _od.export_has_problem(res)
    except Exception as _e:  # noqa: BLE001
        logger.warning("daily export status: %s", type(_e).__name__)
    # LINE the physician (success or failure) so a silent failure never goes unnoticed
    try:
        push_fn = current_app.config.get("LINE_PUSH_FN")
        ids = get_setting_value("alert_recipients", "") or get_setting_value("physician_line_id", "")
        if push_fn and ids and not _quiet_ok:
            if res.get("error"):
                msg = f"⚠️ สำเนาบันทึก HD {day.isoformat()} ส่งไม่ได้\n{res['error']}"
            elif res["failed"]:
                msg = (f"⚠️ สำเนาบันทึก HD {day.isoformat()}: สำเร็จ {res['ok']} ไฟล์ ล้มเหลว {res['failed']} ไฟล์\n"
                       f"gs://{bucket_name}/{res['folder']}")
            else:
                drive_line = ""
                if res.get("drive_enabled"):
                    drive_line = (f"\n📁 Google Drive: {res.get('drive_ok', 0)} ไฟล์"
                                  + (f" (ล้มเหลว {res['drive_failed']})" if res.get("drive_failed") else " ✓"))
                msg = (f"📦 สำเนาบันทึก HD {day.isoformat()} เรียบร้อย {res['ok']} ไฟล์\n"
                       f"gs://{bucket_name}/{res['folder']}{drive_line}\n"
                       f"({'อัตโนมัติ 22:30' if trigger == 'scheduled' else 'กดส่งเอง'})")
            for uid in [r.strip() for r in ids.split(",") if r.strip()]:
                push_fn(uid, msg)
    except Exception as e:
        logger.warning("daily export LINE notify failed: %s", e)
    return res


# ── 25 พ.ย. 2569: เตือน "รอสรุป Post-HD ค้าง" (แบบ C ปล่อยเตียงแล้วลืมสรุป → ปิดอัตโนมัติ 8 ชม. ข้อมูลหาย) ──
SUMMARY_REMIND_STAGES = (30, 60)          # นาทีหลังปล่อยเตียง — เตือนแค่ 2 ครั้ง ไม่รบกวน
_SUMMARY_REMIND_SENT = {}                 # (session_id, stage) → utc (กันซ้ำใน process; ข้าม restart ใช้ claim_fn)


def run_pending_summary_reminders(claim_fn=None, now_utc=None, push_fn=None, base_url=""):
    """รอบ in_progress ที่ bed_released_at ไว้แล้ว ≥30/≥60 นาทีและยังไม่ปิด → push กลุ่มพยาบาล 1 ข้อความต่อ stage.
    claim_fn(job, day) → True ถ้ายังไม่เคยส่ง (เช่น _claim_once ของ __init__) · ไม่มี → กันซ้ำในหน่วยความจำอย่างเดียว"""
    import os
    now = now_utc or datetime.utcnow()
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return {"checked": 0, "sent": 0}
    import psycopg2
    base_url = (base_url or os.environ.get("RENDER_EXTERNAL_URL", "https://ranong-raktai-ai-cloud.onrender.com")).rstrip("/")
    out = {"checked": 0, "sent": 0, "items": []}
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""SELECT s.id, s.bed_number, p.patient_name, s.bed_released_at, s.session_date
                           FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                           WHERE s.status = 'in_progress' AND s.bed_released_at IS NOT NULL
                             AND s.bed_released_at <= %s
                           ORDER BY s.bed_released_at""", (now - timedelta(minutes=SUMMARY_REMIND_STAGES[0]),))
            rows = cur.fetchall()
        conn.close()
    except Exception as e:
        logger.warning("pending summary reminders query: %s", e)
        return {"checked": 0, "sent": 0, "error": str(e)[:120]}
    for sid, bed, name, rel, sday in rows:
        out["checked"] += 1
        waited = int((now - rel).total_seconds() // 60)
        stage = max([s for s in SUMMARY_REMIND_STAGES if waited >= s] or [0])
        if not stage:
            continue
        # เตือนเฉพาะ stage ปัจจุบัน (ข้าม stage ที่เลยมาแล้วตอน restart) และไม่เกิน 6 ชม. (หลังนั้นระบบปิดเองที่ 8 ชม.)
        if waited > 6 * 60:
            continue
        key = (sid, stage)
        if key in _SUMMARY_REMIND_SENT:
            continue
        if claim_fn is not None:
            try:
                if not claim_fn(f"sumrem_{sid}_{stage}", sday or _thai_today()):
                    _SUMMARY_REMIND_SENT[key] = now
                    continue
            except Exception as e:
                logger.warning("summary reminder claim: %s", e)
        first = (name or "").strip().split(" ")[0] if name else ""
        msg = (f"🕓 เตียง {bed}{(' (' + first + ')') if first else ''} ปล่อยเตียงแล้ว {waited} นาที ยังไม่สรุป Post-HD\n"
               + ("⚠️ ถ้าไม่สรุป ระบบจะปิดรอบอัตโนมัติเมื่อครบ 8 ชม. โดยไม่มีข้อมูลหลังฟอก\n" if stage >= 60 else "")
               + f"👉 {base_url}/hd/session/{sid} → แท็บ Post-HD → เสร็จสิ้น")
        try:
            res = push_nurse_group(msg) if push_fn is None else {"sent": push_fn(msg) is not False}
            if res.get("sent"):
                out["sent"] += 1
            _SUMMARY_REMIND_SENT[key] = now
            out["items"].append({"session_id": sid, "stage": stage, "waited": waited, "sent": bool(res.get("sent"))})
        except Exception as e:
            logger.warning("summary reminder push: %s", e)
    # ล้าง key เก่า (รอบที่ปิดแล้ว) กันโต
    if len(_SUMMARY_REMIND_SENT) > 500:
        for k in list(_SUMMARY_REMIND_SENT)[:250]:
            _SUMMARY_REMIND_SENT.pop(k, None)
    return out


def run_morning_brief(trigger="manual", user=None):
    """Build the physician Morning Brief and push it to alert_recipients."""
    import os
    import psycopg2
    from flask import current_app
    from .morning_brief import send_morning_brief
    push_fn = current_app.config.get("LINE_PUSH_FN")
    ids = get_setting_value("alert_recipients", "") or get_setting_value("physician_line_id", "")
    recipients = [r.strip() for r in ids.split(",") if r.strip()]
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return {"sent": 0, "error": "no database"}
    base_url = (os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("BASE_URL")
                or "https://ranong-raktai-ai-cloud.onrender.com").rstrip("/")
    # 4 ธ.ค. 2569 (ข้อ 5, 7): บรรทัด "🛠 ระบบ" — มีเฉพาะเมื่อเปิดโหมดลดข้อความ (ค่าเริ่ม = ไม่มีบรรทัดเพิ่ม ข้อความเดิมทุกตัวอักษร)
    extra = []
    try:
        from . import ops_digest as _od
        if _od.night_mode(get_setting_value) == "fail_only":
            extra += _od.night_lines(_get_setting_raw("last_daily_export", ""), _get_setting_raw("last_db_backup", ""), _thai_today())
        if _od.deploy_mode(get_setting_value) == "daily":
            extra.append(_od.deploy_line(_get_setting_raw("deploy_log", "")))
    except Exception as _e:  # noqa: BLE001
        logger.warning("morning brief ops lines: %s", type(_e).__name__)
        extra = []
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        sent, msg = send_morning_brief(conn, push_fn, recipients if push_fn else [], base_url, extra_lines=extra)
    finally:
        conn.close()
    log_action(user_id=user, action="morning_brief.push", resource_type="morning_brief",
               new_values={"sent": sent, "recipients": len(recipients), "trigger": trigger}, ip_address="")
    return {"sent": sent, "recipients": len(recipients), "trigger": trigger, "message": msg,
            "error": None if (push_fn and recipients) else "LINE ไม่พร้อม หรือยังไม่ตั้ง alert_recipients"}


@hd_bp.route("/morning-brief/push", methods=["POST"])
@require_role("physician", "admin")
def morning_brief_push_now():
    """Send the Morning Brief to the physician now (same text as the 07:30 job)."""
    try:
        res = run_morning_brief(trigger="manual", user=g.get("hd_user_id"))
    except Exception as e:
        logger.error("morning brief push error: %s", e)
        return jsonify({"sent": 0, "error": str(e)}), 500
    return jsonify(res), (200 if not res.get("error") else 503)


def _set_setting(key, value, user_id=None, description=""):
    import os
    import psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return False
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO hd_settings (key, value, description, updated_at, updated_by)
                VALUES (%s, %s, %s, NOW(), %s)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value,
                    updated_at = NOW(), updated_by = EXCLUDED.updated_by
            """, (key, value, description, user_id))
        conn.commit()
        return True
    finally:
        conn.close()


def _wire_drive_token():
    """Let google_drive_sync read the physician's OAuth refresh token from hd_settings."""
    try:
        import google_drive_sync as gds
        if gds._refresh_token_getter is None:
            gds.set_refresh_token_getter(lambda: get_setting_value("drive_refresh_token", ""))
    except Exception as e:
        logger.warning("wire drive token: %s", e)


def _drive_oauth_redirect_uri():
    import os
    base = (os.environ.get("RENDER_EXTERNAL_URL") or "https://ranong-raktai-ai-cloud.onrender.com").rstrip("/")
    return f"{base}/hd/api/v1/drive/oauth/callback"


@hd_bp.route("/drive/status", methods=["GET"])
@require_role("physician", "admin")
def drive_status():
    """Is Google Drive export going to work? (mode, folder, OAuth connected?)"""
    try:
        import google_drive_sync as gds
        _wire_drive_token()
        info = {"enabled": gds.DRIVE_ENABLED, "folder_id_set": bool(gds.DRIVE_FOLDER_ID),
                "oauth_client_configured": gds.oauth_configured(),
                "connected_as_user": bool(gds.oauth_configured() and gds._oauth_refresh_token()),
                "mode": gds.drive_mode(), "redirect_uri": _drive_oauth_redirect_uri()}
        if info["connected_as_user"]:
            st = gds.get_status()
            info["folder_name"] = st.get("folder_name")
            info["ok"] = bool(st.get("connected"))
            info["error"] = st.get("error")
        else:
            info["ok"] = False
            info["error"] = ("ยังไม่ได้ตั้ง GOOGLE_DRIVE_OAUTH_CLIENT_ID/SECRET บน Render" if not info["oauth_client_configured"]
                             else "ยังไม่ได้เชื่อมบัญชี Google ของหมอ — กดปุ่มเชื่อม")
        return jsonify(info)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@hd_bp.route("/drive/oauth/start", methods=["GET"])
@require_role("physician", "admin")
def drive_oauth_start():
    """Redirect the physician to Google consent (scope drive.file only)."""
    import urllib.parse
    import google_drive_sync as gds
    if not gds.oauth_configured():
        return jsonify({"error": "GOOGLE_DRIVE_OAUTH_CLIENT_ID / SECRET ยังไม่ได้ตั้งบน Render"}), 400
    import jwt as pyjwt
    from .config import HdConfig
    from datetime import datetime, timedelta, timezone
    state = pyjwt.encode({"uid": g.get("hd_user_id"), "exp": datetime.now(timezone.utc) + timedelta(minutes=10),
                          "purpose": "drive_oauth"}, HdConfig.JWT_SECRET, algorithm=HdConfig.JWT_ALGORITHM)
    params = {
        "client_id": gds.OAUTH_CLIENT_ID, "redirect_uri": _drive_oauth_redirect_uri(),
        "response_type": "code", "scope": " ".join(gds.OAUTH_SCOPES),
        "access_type": "offline", "prompt": "consent", "include_granted_scopes": "true", "state": state,
    }
    return redirect("https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params))


@hd_bp.route("/drive/oauth/callback", methods=["GET"])
def drive_oauth_callback():
    """Google sends the code here; exchange for a refresh token and keep it in hd_settings."""
    import requests as req
    import jwt as pyjwt
    import google_drive_sync as gds
    from .config import HdConfig
    code = request.args.get("code", "")
    state = request.args.get("state", "")
    err = request.args.get("error", "")
    if err:
        return redirect(f"/hd/settings?drive=error&msg={err}")
    try:
        claims = pyjwt.decode(state, HdConfig.JWT_SECRET, algorithms=[HdConfig.JWT_ALGORITHM])
        if claims.get("purpose") != "drive_oauth":
            raise ValueError("bad state")
    except Exception:
        return redirect("/hd/settings?drive=error&msg=state")
    try:
        r = req.post("https://oauth2.googleapis.com/token", data={
            "code": code, "client_id": gds.OAUTH_CLIENT_ID, "client_secret": gds.OAUTH_CLIENT_SECRET,
            "redirect_uri": _drive_oauth_redirect_uri(), "grant_type": "authorization_code",
        }, timeout=15)
        tok = r.json()
        rt = tok.get("refresh_token")
        if not rt:
            logger.warning("drive oauth: no refresh_token in response (%s)", list(tok.keys()))
            return redirect("/hd/settings?drive=error&msg=no_refresh_token")
        _set_setting("drive_refresh_token", rt, claims.get("uid"), "Google Drive OAuth refresh token (physician account)")
        gds.set_refresh_token_getter(lambda: get_setting_value("drive_refresh_token", ""))
        log_action(user_id=claims.get("uid"), action="drive.oauth_connected", resource_type="settings", ip_address=request.remote_addr or "")
        return redirect("/hd/settings?drive=connected")
    except Exception as e:
        logger.error("drive oauth callback: %s", e)
        return redirect("/hd/settings?drive=error&msg=exchange")


@hd_bp.route("/drive/disconnect", methods=["POST"])
@require_role("physician", "admin")
def drive_disconnect():
    import google_drive_sync as gds
    _set_setting("drive_refresh_token", "", g.get("hd_user_id"))
    gds.reset_service()
    return jsonify({"ok": True})


# ── B12: orphan files in hd_sop_files ─────────────────────

def cleanup_orphan_files(conn):
    """Delete hd_sop_files rows whose owner record no longer exists:
    water_quality_<id> with no hd_water_quality row. Returns count."""
    with conn.cursor() as cur:
        cur.execute("""
            DELETE FROM hd_sop_files f
            WHERE f.sop_key LIKE 'water_quality_%%'
              AND NOT EXISTS (
                  SELECT 1 FROM hd_water_quality w
                  WHERE w.id::text = SUBSTRING(f.sop_key FROM 15))
        """)
        n = cur.rowcount
    conn.commit()
    return n


@hd_bp.route("/clinic-profile/orphan-files", methods=["GET", "POST"])
@require_role("physician", "admin")
def orphan_files():
    """GET = count + list; POST = delete them."""
    import os
    import psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no db"}), 500
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        if request.method == "POST":
            n = cleanup_orphan_files(conn)
            log_action(user_id=g.get("hd_user_id"), action="sop_files.cleanup", resource_type="sop_files",
                       new_values={"removed": n}, ip_address=request.remote_addr or "")
            return jsonify({"ok": True, "removed": n})
        with conn.cursor() as cur:
            cur.execute("""
                SELECT f.id, f.sop_key, f.filename, f.file_size, f.uploaded_at FROM hd_sop_files f
                WHERE f.sop_key LIKE 'water_quality_%%'
                  AND NOT EXISTS (SELECT 1 FROM hd_water_quality w WHERE w.id::text = SUBSTRING(f.sop_key FROM 15))
                ORDER BY f.id DESC LIMIT 200""")
            rows = [{"id": r[0], "sop_key": r[1], "filename": r[2], "size": r[3],
                     "uploaded_at": (r[4].isoformat() + "Z") if r[4] else None} for r in cur.fetchall()]
        return jsonify({"count": len(rows), "files": rows})
    finally:
        conn.close()


@hd_bp.route("/sessions/<int:session_id>/idh-risk", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def session_idh_risk(session_id):
    import os
    import psycopg2
    from .idh_predictor import features_for, score as idh_score
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no db"}), 500
    conn = psycopg2.connect(db_url, connect_timeout=5)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            f = features_for(cur, session_id)
    finally:
        conn.close()
    if not f:
        return jsonify({"error": "not found"}), 404
    # ว้าว รอบ 2 #5: "ถ้า…จะ…" simulator — override planned inputs (nothing is saved)
    simulated = False
    for k in ("uf_goal", "duration_hours", "pre_weight"):
        v = request.args.get(k)
        if v not in (None, ""):
            try:
                f[k] = float(v)
                simulated = True
            except ValueError:
                pass
    out = idh_score(f)
    out["simulated"] = simulated
    out["features"] = {k: (float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v)
                       for k, v in f.items() if k != "sbp_series"}
    out["features"]["sbp_series"] = f.get("sbp_series")
    # 🧬 ว้าว พิเศษ (27 พ.ย. 2569): ลายนิ้วมือ IDH ส่วนตัว + เทียบเป้า UF กับซองปลอดภัยของผู้ป่วยรายนี้
    try:
        from .idh_fingerprint import fingerprint_for, plan_check, summary_text
        conn = psycopg2.connect(db_url, connect_timeout=5)
        conn.autocommit = True
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT patient_id FROM hd_sessions WHERE id = %s", (session_id,))
                pr = cur.fetchone()
                fp = fingerprint_for(cur, pr[0], exclude_session=session_id) if pr else {"enough": False}
        finally:
            conn.close()
        out["fingerprint"] = fp
        out["fingerprint_text"] = summary_text(fp)
        out["plan_check"] = plan_check(fp, f.get("uf_goal"))
    except Exception as e:  # noqa: BLE001
        logger.debug("idh fingerprint: %s", e)
    return jsonify(out)


# ── สรุปผลเลือดรายเดือน (Monthly Lab Summary Push) ──────────────

@hd_bp.route("/monthly-summary/run", methods=["POST"])
@require_role("physician", "admin")
def run_monthly_summary():
    """Manual trigger for monthly lab summary push."""
    import os, psycopg2
    from .monthly_summary import run_monthly_push
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no database"}), 500
    push_fn = current_app.config.get("LINE_PUSH_FN")
    if not push_fn:
        return jsonify({"error": "LINE_PUSH_FN not configured"}), 500

    def _resolve(hn):
        return _resolve_patient_line_id(hn)

    try:
        conn = psycopg2.connect(db_url, connect_timeout=10)
        try:
            result = run_monthly_push(conn, push_fn, _resolve, get_setting_value, log_action)
        finally:
            conn.close()
        return jsonify(result)
    except Exception as e:
        logger.warning("monthly_summary run: %s", e)
        return jsonify({"error": str(e)}), 500


# ── ตรวจระบบน้ำ RO ประจำวัน (Hardness / Free Cl / Total Cl) ──

@hd_bp.route("/water-ro", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def water_ro_list():
    import os
    import psycopg2
    from .water_check import CREATE_SQL, limits_from
    days = min(int(request.args.get("days", 120) or 120), 730)
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute(CREATE_SQL)
            conn.commit()
            cur.execute("""SELECT id, check_date, shift, sample_point, hardness_ppm, hardness_text, free_cl, total_cl, status,
                                  fails, tester_name, source, note, photos, drive, created_at, raw_text
                           FROM hd_water_daily WHERE check_date >= CURRENT_DATE - %s AND deleted_at IS NULL
                           ORDER BY check_date DESC, id DESC""", (days,))
            items = [{"id": r[0], "date": r[1].isoformat(), "shift": r[2], "sample_point": r[3],
                      "hardness": float(r[4]) if r[4] is not None else None, "hardness_text": r[5],
                      "free_cl": float(r[6]) if r[6] is not None else None, "total_cl": float(r[7]) if r[7] is not None else None,
                      "status": r[8], "fails": r[9], "tester": r[10], "source": r[11], "note": r[12],
                      "photos": r[13] or [], "drive": r[14] or [], "created_at": (r[15].isoformat() + "Z") if r[15] else None,
                      "raw_text": r[16]} for r in cur.fetchall()]
    finally:
        conn.close()
    return jsonify({"items": items, "limits": limits_from(get_setting_value), "days": days})


@hd_bp.route("/water-ro", methods=["POST"])
@require_role("physician", "nurse", "admin")
def water_ro_add():
    """Entry from the web page: JSON, or multipart with up to 8 photos (phone camera/gallery).
    Photos go to GCS + Drive like the LINE flow; the result is pushed to the nurse group."""
    import os
    import psycopg2
    from datetime import date as _d
    from flask import current_app
    from .water_check import evaluate, limits_from, save_record, archive, reply_text
    photos = []
    if request.content_type and request.content_type.startswith("multipart/"):
        data = {k: request.form.get(k) for k in request.form}
        data["hardness_gt"] = (request.form.get("hardness_gt") or "").lower() in ("1", "true", "on")
        for f in request.files.getlist("photos")[:8]:
            blob = f.read()
            if blob and len(blob) <= 8 * 1024 * 1024 and (f.mimetype or "").startswith("image/"):
                photos.append(blob)
    else:
        data = request.get_json(silent=True) or {}
    vals = {"hardness": data.get("hardness"), "hardness_gt": bool(data.get("hardness_gt")), "free": data.get("free_cl"),
            "total": data.get("total_cl"), "note": (data.get("note") or "")[:200], "point": data.get("sample_point")}
    for k in ("hardness", "free", "total"):
        if vals[k] in ("", None):
            vals[k] = None
        else:
            try:
                vals[k] = float(vals[k])
            except (TypeError, ValueError):
                return jsonify({"error": f"{k} ต้องเป็นตัวเลข"}), 400
    if vals["hardness"] is None and vals["free"] is None and vals["total"] is None:
        return jsonify({"error": "ต้องระบุอย่างน้อย 1 ค่า"}), 400
    try:
        cd = _d.fromisoformat(data["date"]) if data.get("date") else None
    except ValueError:
        return jsonify({"error": "วันที่ไม่ถูกต้อง"}), 400
    lim = limits_from(get_setting_value)
    ev = evaluate(vals, lim)
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        rec = save_record(conn, vals, ev, tester_name=g.get("hd_username") or "", tester_hash=None, raw_text="web",
                          source="web", sample_point=vals["point"] or lim["water_sample_point"], check_date=cd,
                          shift=data.get("shift"))
        drive_up = None
        try:
            from .daily_records import drive_upload_fn
            drive_up = drive_upload_fn()
        except Exception:
            pass
        stored, drive_out = archive(conn, current_app.config.get("STORAGE_OBJ"), rec, vals, ev, drive_upload=drive_up,
                                    tester_name=g.get("hd_username") or "", extra_photos=photos)
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="water.check_recorded", resource_type="water", resource_id=rec["id"],
               new_values={"status": ev["status"], "fails": ev["fails"], "source": "web", "photos": len(photos),
                           "drive": len(drive_out)}, ip_address=request.remote_addr or "")
    # LINE: nurse group always (so the record is visible in the OA/group); physician too when failing
    msg = reply_text(rec, ev, g.get("hd_username") or "", len(photos), bool(drive_out)) + "\n(บันทึกจากหน้าเว็บ — ดูรูปที่ /hd/water-ro)"
    try:
        if ev["status"] == "fail":
            push_nurse_group("🚨 ตรวจน้ำ RO ไม่ผ่านเกณฑ์\n" + msg, fallback_recipients=True)
            ids = get_setting_value("alert_recipients", "") or get_setting_value("physician_line_id", "")
            push_fn = current_app.config.get("LINE_PUSH_FN")
            for uid in [x.strip() for x in ids.split(",") if x.strip()]:
                if push_fn:
                    push_fn(uid, "🚨 ตรวจน้ำ RO ไม่ผ่านเกณฑ์\n" + msg)
        else:
            push_nurse_group(msg, fallback_recipients=False)
    except Exception as e:
        logger.warning("water web push: %s", e)
    return jsonify({"ok": True, "id": rec["id"], "status": ev["status"], "fails": ev["fails"], "lines": ev["lines"],
                    "photos": len(photos), "drive": len(drive_out)})


@hd_bp.route("/water-ro/<int:rid>/photos", methods=["POST"])
@require_role("physician", "nurse", "admin")
def water_ro_add_photos(rid):
    """Add up to 8 more photos to an existing record (multipart 'photos')."""
    from flask import current_app
    from .water_check import add_photos
    import os
    import psycopg2
    blobs = []
    for f in request.files.getlist("photos")[:8]:
        b = f.read()
        if b and len(b) <= 8 * 1024 * 1024 and (f.mimetype or "").startswith("image/"):
            blobs.append(b)
    if not blobs:
        return jsonify({"error": "ไม่มีรูป"}), 400
    drive_up = None
    try:
        from .daily_records import drive_upload_fn
        drive_up = drive_upload_fn()
    except Exception:
        pass
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        photos = add_photos(conn, current_app.config.get("STORAGE_OBJ"), rid, blobs, drive_upload=drive_up)
    finally:
        conn.close()
    if photos is None:
        return jsonify({"error": "not found"}), 404
    log_action(user_id=g.get("hd_user_id"), action="water.photos_added", resource_type="water", resource_id=rid,
               new_values={"added": len(blobs)}, ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "photos": sum(1 for p in photos if p.endswith(".jpg"))})


@hd_bp.route("/water-ro/<int:rid>/photo/<int:idx>", methods=["DELETE"])
@require_role("physician", "nurse", "admin")
def water_ro_remove_photo(rid, idx):
    """Unlink one photo from the record. The file is kept (ห้ามลบไฟล์ต้นฉบับ) — only hidden from the record."""
    from .water_check import remove_photo
    import os
    import psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        r = remove_photo(conn, rid, idx)
    finally:
        conn.close()
    if r is None:
        return jsonify({"error": "not found"}), 404
    if r is False:
        return jsonify({"error": "ไม่มีรูปนี้"}), 404
    log_action(user_id=g.get("hd_user_id"), action="water.photo_removed", resource_type="water", resource_id=rid,
               new_values={"idx": idx}, ip_address=request.remote_addr or "")
    return jsonify({"ok": True})


@hd_bp.route("/water-ro/<int:rid>", methods=["DELETE"])
@require_role("physician", "nurse", "admin")
def water_ro_delete(rid):
    """Soft-delete a record (hidden from lists/brief; row and files are kept for audit)."""
    import os
    import psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE hd_water_daily SET deleted_at = NOW(), deleted_by = %s WHERE id = %s AND deleted_at IS NULL RETURNING id",
                        (g.get("hd_username") or str(g.get("hd_user_id") or ""), rid))
            ok = cur.fetchone() is not None
        conn.commit()
    finally:
        conn.close()
    if not ok:
        return jsonify({"error": "not found"}), 404
    log_action(user_id=g.get("hd_user_id"), action="water.record_deleted", resource_type="water", resource_id=rid,
               ip_address=request.remote_addr or "")
    return jsonify({"ok": True})


@hd_bp.route("/water-ro/<int:rid>/photo/<int:idx>", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def water_ro_photo(rid, idx):
    """Serve one archived photo through the app (signed-in staff only; no public URL)."""
    import os
    import psycopg2
    from flask import Response, current_app
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT photos FROM hd_water_daily WHERE id = %s", (rid,))
            r = cur.fetchone()
    finally:
        conn.close()
    photos = [p for p in (r[0] if r else []) if p.endswith(".jpg")]
    if idx < 0 or idx >= len(photos):
        return jsonify({"error": "not found"}), 404
    bucket = getattr(current_app.config.get("STORAGE_OBJ"), "_bucket", None)
    if bucket is None:
        return jsonify({"error": "no storage"}), 503
    data = bucket.blob(photos[idx]).download_as_bytes()
    return Response(data, mimetype="image/jpeg", headers={"Cache-Control": "private, max-age=600"})


# ── ว้าว #5: Patient 360 timeline ──

@hd_bp.route("/patients/<int:patient_id>/timeline", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def patient_timeline(patient_id):
    import os
    import psycopg2
    from .patient360 import build
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    days = min(int(request.args.get("days", 365) or 365), 1095)
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        data = build(conn, patient_id, days=days)
    finally:
        conn.close()
    if data is None:
        return jsonify({"error": "not found"}), 404
    log_action(user_id=g.get("hd_user_id"), action="patient.timeline_view", resource_type="patient",
               resource_id=patient_id, ip_address=request.remote_addr or "")
    return jsonify(data)


@hd_bp.route("/patients/by-hn/<hn>/id", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def patient_id_by_hn(hn):
    import os
    import psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM hd_patient_mapping WHERE UPPER(hn) = %s", (hn.strip().upper(),))
            r = cur.fetchone()
    finally:
        conn.close()
    if not r:
        return jsonify({"error": "not found"}), 404
    return jsonify({"id": r[0]})


# ── ว้าว #2: VA Watch (vascular access surveillance from flowsheet) ──

@hd_bp.route("/va-watch", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def va_watch_list():
    import os
    import psycopg2
    from .va_watch import collect
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"items": []})
    days = min(int(request.args.get("days", 120) or 120), 365)
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        items = collect(conn, days=days)
    finally:
        conn.close()
    return jsonify({"items": items, "days": days,
                    "counts": {lv: sum(1 for i in items if i["level"] == lv) for lv in ("alert", "watch", "ok")}})


# ── ว้าว #3: ESA Autopilot (propose → physician approves) ──

def _esa_protocol():
    from .esa_autopilot import DEFAULTS
    out = {}
    for k, dv in DEFAULTS.items():
        v = get_setting_value(k, "")
        try:
            out[k] = float(v) if v not in ("", None) else dv
        except ValueError:
            out[k] = dv
    return out


def run_esa_autopilot(trigger="scheduled"):
    """Generate proposals from new Hb values and LINE the physician once per batch."""
    import os
    import psycopg2
    from flask import current_app
    from .esa_autopilot import generate, line_summary
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return {"created": 0}
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        created = generate(conn, _esa_protocol())
    finally:
        conn.close()
    sent = 0
    if created:
        push_fn = current_app.config.get("LINE_PUSH_FN")
        ids = get_setting_value("alert_recipients", "") or get_setting_value("physician_line_id", "")
        base = (os.environ.get("RENDER_EXTERNAL_URL") or "https://ranong-raktai-ai-cloud.onrender.com").rstrip("/")
        msg = line_summary(created, base)
        for uid in [r.strip() for r in ids.split(",") if r.strip()]:
            try:
                if push_fn and push_fn(uid, msg) is not False:
                    sent += 1
            except Exception as e:
                logger.warning("esa autopilot push: %s", e)
        log_action(user_id=None, action="esa.proposals_created", resource_type="esa",
                   new_values={"count": len(created), "trigger": trigger, "line_sent": sent}, ip_address="")
    return {"created": len(created), "line_sent": sent, "items": created}


@hd_bp.route("/esa/proposals", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def esa_proposals():
    import os
    import psycopg2
    from .esa_autopilot import CREATE_SQL
    status = request.args.get("status", "pending")
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"items": [], "protocol": _esa_protocol()})
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute(CREATE_SQL)
            conn.commit()
            q = """SELECT e.id, e.patient_id, e.hn, p.patient_name, e.hb, e.hb_date, e.hb_source, e.current_drug,
                          e.current_dose, e.action, e.proposed_dose, e.rationale, e.status, e.created_at,
                          e.decided_by, e.decided_at, e.note, p.esa_drug, p.esa_dose
                   FROM hd_esa_proposals e JOIN hd_patient_mapping p ON p.id = e.patient_id"""
            if status == "all":
                cur.execute(q + " ORDER BY e.id DESC LIMIT 200")
            else:
                cur.execute(q + " WHERE e.status = %s ORDER BY e.hb ASC, e.id DESC LIMIT 200", (status,))
            items = []
            for r in cur.fetchall():
                items.append({"id": r[0], "patient_id": r[1], "hn": r[2], "name": r[3], "hb": float(r[4]),
                              "hb_date": r[5].isoformat() if r[5] else None, "hb_source": r[6],
                              "current_drug": r[7], "current_dose": r[8], "action": r[9], "proposed_dose": r[10],
                              "rationale": r[11], "status": r[12],
                              "created_at": (r[13].isoformat() + "Z") if r[13] else None,
                              "decided_by": r[14], "decided_at": (r[15].isoformat() + "Z") if r[15] else None,
                              "note": r[16], "now_drug": r[17], "now_dose": r[18]})
    finally:
        conn.close()
    return jsonify({"items": items, "protocol": _esa_protocol()})


@hd_bp.route("/esa/proposals/<int:pid>/decide", methods=["POST"])
@require_role("physician", "admin")
def esa_decide(pid):
    """Physician approves (applies the dose to the patient record) or rejects."""
    import os
    import psycopg2
    data = request.get_json(silent=True) or {}
    decision = data.get("decision")
    note = (data.get("note") or "").strip()[:300]
    override_dose = (data.get("dose") or "").strip()[:50]
    if decision not in ("approve", "reject"):
        return jsonify({"error": "decision must be approve|reject"}), 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    who = g.get("hd_username") or str(g.get("hd_user_id") or "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT patient_id, action, proposed_dose, current_dose, status, hn FROM hd_esa_proposals WHERE id = %s", (pid,))
            r = cur.fetchone()
            if not r:
                return jsonify({"error": "not found"}), 404
            if r[4] != "pending":
                return jsonify({"error": f"already {r[4]}"}), 409
            patient_id, action, proposed, current, _, hn = r
            applied = None
            if decision == "approve":
                new_dose = override_dose or proposed
                if action == "hold":
                    cur.execute("UPDATE hd_patient_mapping SET esa_dose = %s, updated_at = NOW() WHERE id = %s",
                                (f"งดชั่วคราว (เดิม {current or '-'})", patient_id))
                    applied = "hold"
                elif action in ("increase", "decrease", "resume") and new_dose:
                    cur.execute("UPDATE hd_patient_mapping SET esa_dose = %s, updated_at = NOW() WHERE id = %s",
                                (new_dose, patient_id))
                    applied = new_dose
                elif action == "review" and new_dose:
                    cur.execute("UPDATE hd_patient_mapping SET esa_dose = %s, updated_at = NOW() WHERE id = %s",
                                (new_dose, patient_id))
                    applied = new_dose
                elif action == "iron":
                    applied = "iron"          # ESA dose unchanged; physician orders iron
            cur.execute("""UPDATE hd_esa_proposals SET status = %s, decided_by = %s, decided_at = NOW(), note = %s,
                           proposed_dose = COALESCE(NULLIF(%s, ''), proposed_dose) WHERE id = %s""",
                        ("approved" if decision == "approve" else "rejected", who, note, override_dose, pid))
        # 29 พ.ย. 2569 (แพ็ก 4.1b): สะพาน → hd_medication_orders ให้ Passport/กำยา/หมอเงา/เงาสอง เห็นขนาดเดียวกัน (สวิตช์ ap_sync_orders)
        bridge = None
        if decision == "approve" and applied and applied != "iron":
            try:
                from . import order_bridge as _ob
                if _ob.is_enabled():
                    with conn.cursor() as cur2:
                        cur2.execute("SELECT esa_drug FROM hd_patient_mapping WHERE id = %s", (patient_id,))
                        _ed = (cur2.fetchone() or [None])[0]
                    bridge = _ob.sync_esa(conn, patient_id, action, (override_dose or proposed) if action != "hold" else None, current, who, esa_drug=_ed)
            except Exception as _obe:  # noqa: BLE001
                logger.info("order bridge esa: %s", _obe)
        elif decision == "approve" and applied == "iron":
            # 30 พ.ย. 2569 (ปรับปรุง): "ให้เหล็ก IV ก่อน" → สร้าง/แก้แถวเหล็ก IV ในรายการยาแบบรอยืนยัน ผ่านสะพานเดิมทาง Lab→Order
            # (เดิมส่งแค่ข้อความ พยาบาลต้องลงเอง) · สวิตช์ ap_sync_orders ปิด = เหมือนเดิม
            try:
                from . import order_bridge as _ob
                if _ob.is_enabled():
                    _txt = (override_dose or "").strip() or "Iron sucrose 100 mg IV ทุกรอบฟอก (ตาม protocol)"
                    bridge = _ob.sync_lab_ap(conn, patient_id, "iron_iv", _txt, who)
            except Exception as _obe:  # noqa: BLE001
                logger.info("order bridge iron: %s", _obe)
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action=f"esa.{decision}", resource_type="esa", resource_id=pid,
               new_values={"hn": hn, "action": action, "applied": applied, "note": note, "orders": bridge}, ip_address=request.remote_addr or "")
    # tell the nurse group so the next session uses the new dose
    if decision == "approve" and applied:
        try:
            cur_txt = (f"ให้เหล็ก IV ก่อน (ESA คงเดิม): HN {hn}" if applied == "iron" else
                       f"ESA ปรับแล้ว: HN {hn} → {'งด ESA ชั่วคราว' if applied == 'hold' else applied}") + (f" ({note})" if note else "")
            # 30 พ.ย. 2569: ท้ายข้อความให้ตรงบริบท (เหล็ก ≠ "ขนาดใหม่") + บอกว่าเข้ารายการยาแล้วหรือไม่
            if applied == "iron":
                tail = "ให้เหล็ก IV ตั้งแต่รอบถัดไป · ESA ขนาดเดิม"
            elif applied == "hold":
                tail = "งด ESA ตั้งแต่รอบถัดไป"
            else:
                tail = "ใช้ขนาดใหม่ตั้งแต่รอบถัดไป"
            if bridge and bridge.get("ids"):
                tail += " · เข้ารายการยาแล้ว (รอยืนยัน)"
            _relay_order("esa", pid, hn, None, cur_txt, who, f"💊 {cur_txt}\nโดย {who} — {tail}")
        except Exception as e:
            logger.warning("esa nurse push: %s", e)
    return jsonify({"ok": True, "decision": decision, "applied": applied, "orders": bridge})


# ── ว้าว พิเศษ (27 พ.ย. 2569): 🧬 IDH Fingerprint — จุดหักส่วนตัวของผู้ป่วย ──

@hd_bp.route("/patients/hn/<hn>/idh-fingerprint", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def patient_idh_fingerprint(hn):
    import os
    import psycopg2
    from .idh_fingerprint import fingerprint_for, summary_text
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s AND is_active = TRUE", (hn,))
            r = cur.fetchone()
            if not r:
                return jsonify({"error": "ไม่พบผู้ป่วย"}), 404
            fp = fingerprint_for(cur, r[0], limit=int(request.args.get("limit", 12) or 12))
    finally:
        conn.close()
    return jsonify({"hn": hn, "fingerprint": fp, "text": summary_text(fp)})


# ── ว้าว D (27 พ.ย. 2569): 🔧 Machine Drift Radar — อ่านอย่างเดียว ──

@hd_bp.route("/drift-radar", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def drift_radar_api():
    import os
    import psycopg2
    from . import drift_radar as dr
    days = max(7, min(int(request.args.get("days", 28) or 28), 180))
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        data = dr.collect(conn, days)
    finally:
        conn.close()
    return jsonify(data)


@hd_web.route("/drift-radar")
def drift_radar_page():
    """🔧 เครื่องไหนกำลังจะมีปัญหา — จาก TMP/VP/AP/Cond ที่บันทึกอยู่แล้ว"""
    return render_template("hd_drift_radar.html")


# ── 27 พ.ย. 2569: cache ค่าตั้งค่าสั้น ๆ สำหรับ hook ที่ถูกเรียกทุกครั้งที่พยาบาลบันทึก
#    (get_setting_value เปิด DB connection ทุกครั้ง — hook ใหม่ห้ามเพิ่มภาระนั้นต่อทุก request) ──
_SETTING_CACHE = {}
_SETTING_CACHE_TTL = 30.0


def _setting_cached(key, default=""):
    import time as _t
    now = _t.time()
    hit = _SETTING_CACHE.get(key)
    if hit and now - hit[0] < _SETTING_CACHE_TTL:
        return hit[1]
    try:
        v = get_setting_value(key, default)
    except Exception:
        v = hit[1] if hit else default
    _SETTING_CACHE[key] = (now, v)
    return v


# ── ว้าว A (27 พ.ย. 2569): 🩸 Kidney Twin — IDH early warning, event-driven ──

import re as _re_twin
_TWIN_PATH_RE = _re_twin.compile(r"^/hd/api/v1/sessions/(\d+)/(vitals|uf|flowsheet|intra-record)$")


def _twin_push(text):
    from . import ops_status as _ops
    with _ops.critical():
        return push_nurse_group(text)


def _twin_log(session_id, hn, res, reason, trigger):
    log_action(user_id=None, action="idh_twin.alert", resource_type="session", resource_id=session_id,
               new_values={"hn": hn, "score": res["score"], "reason": reason, "trigger": trigger,
                           "factors": [x["text"] for x in res["factors"][:5]]}, ip_address="")


def _twin_kick(session_id, trigger):
    """คำนวณ Kidney Twin ใน thread แยกหลังบันทึกสำเร็จ — ไม่ทำให้ request ช้า/ล้ม"""
    import os
    import threading
    from flask import current_app
    from . import idh_twin as twin
    if not twin.is_enabled(_setting_cached):
        return
    cfg = twin.config(_setting_cached)
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return
    app = current_app._get_current_object()

    def _run():
        with app.app_context():
            try:
                import psycopg2
                conn = psycopg2.connect(db_url, connect_timeout=5)
                try:
                    r = twin.evaluate(conn, session_id, trigger, cfg, push_fn=_twin_push, log_fn=_twin_log)
                finally:
                    conn.close()
                if r.get("alerted"):
                    logger.info("Kidney Twin alert session %s score %s (%s)", session_id, r.get("score"), r.get("reason"))
            except Exception as e:  # noqa: BLE001
                logger.warning("idh twin kick: %s", e)
    threading.Thread(target=_run, daemon=True, name=f"idh-twin-{session_id}").start()


@hd_bp.after_request
def _twin_after_request(resp):
    """hook เดียว ครอบ 4 endpoint บันทึกระหว่างรอบ (vitals / uf / flowsheet / intra-record) — เฉพาะ POST ที่สำเร็จ"""
    try:
        if request.method == "POST" and 200 <= resp.status_code < 300:
            m = _TWIN_PATH_RE.match(request.path)
            if m:
                _twin_kick(int(m.group(1)), m.group(2))
    except Exception as e:  # noqa: BLE001
        logger.debug("twin after_request: %s", e)
    return resp


@hd_bp.route("/sessions/<int:session_id>/idh-twin", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def session_idh_twin(session_id):
    """คะแนนสดของรอบนี้ (คำนวณใหม่ตอนเรียก ไม่เตือน ไม่บันทึก)"""
    import os
    import psycopg2
    from . import idh_twin as twin
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            f = twin.live_features(cur, session_id)
            res = twin.score_live(f) if f else None
            st = None
            try:
                cur.execute(twin.CREATE_SQL)
                st = twin._load_state(cur, session_id)
            except Exception:
                conn.rollback()
        conn.commit()
    finally:
        conn.close()
    return jsonify({"enabled": twin.is_enabled(get_setting_value), "risk": res, "state": st, "features": f})


@hd_bp.route("/idh-twin/stats", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def idh_twin_stats():
    import os
    import psycopg2
    from . import idh_twin as twin
    days = max(1, min(int(request.args.get("days", 30) or 30), 365))
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        twin.record_outcomes(conn)
        st = twin.stats(conn, days)
        with conn.cursor() as cur:
            cur.execute("""SELECT t.session_id, p.hn, p.patient_name, s.session_date, s.bed_number, t.peak_score, t.alert_count,
                                  t.alerted_at, t.outcome, t.outcome_detail, t.last_factors
                           FROM hd_idh_twin_state t JOIN hd_sessions s ON s.id = t.session_id JOIN hd_patient_mapping p ON p.id = s.patient_id
                           WHERE t.updated_at >= NOW() - (%s || ' days')::interval
                           ORDER BY t.updated_at DESC LIMIT 100""", (str(days),))
            rows = [{"session_id": r[0], "hn": r[1], "name": r[2], "date": r[3].isoformat() if r[3] else None, "bed": r[4],
                     "peak_score": r[5], "alert_count": r[6], "alerted_at": (r[7] + timedelta(hours=7)).strftime("%d/%m %H:%M") if r[7] else None,
                     "outcome": r[8], "outcome_detail": r[9], "factors": r[10]} for r in cur.fetchall()]
        conn.commit()
    finally:
        conn.close()
    return jsonify({"enabled": twin.is_enabled(get_setting_value), "config": twin.config(get_setting_value), "stats": st, "recent": rows})


def run_idh_twin_outcomes():
    """scheduler รายชั่วโมง: บันทึกผลจริงของรอบที่จบแล้ว (ใช้วัดความแม่น)"""
    import os
    from . import idh_twin as twin
    if not twin.is_enabled(get_setting_value):
        return {"recorded": 0, "enabled": False}
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return {"recorded": 0}
    import psycopg2
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        return {"recorded": twin.record_outcomes(conn), "enabled": True}
    finally:
        conn.close()


# ── 💊📄 Med Sheet Reader ขั้น 1–2 (28 พ.ย. 2569 แพทย์อนุมัติ) ──
_MED_READS = {}   # read_id → (ts, result) ต่อ worker (cache) — ของจริงอยู่ใน DB hd_med_sheet_reads (28 พ.ย. 2569)
_MED_READS_SQL = """
CREATE TABLE IF NOT EXISTS hd_med_sheet_reads (
    read_id VARCHAR(20) PRIMARY KEY,
    hn VARCHAR(20),
    sheet_hn VARCHAR(20),
    form VARCHAR(12),
    n_items INTEGER,
    result JSONB,
    created_by VARCHAR(80),
    created_at TIMESTAMPTZ DEFAULT NOW()
);
"""


def _med_remember(read_id, res, who=None):
    """cache ใน worker + บันทึกลง DB (ไม่มีรูป มีแต่ผลอ่าน) → เห็นข้ามเครื่อง/ข้าม worker และใช้สร้างร่างได้ภายหลัง"""
    import json as _json
    import os
    import time as _t
    now = _t.time()
    for k in [k for k, (ts, _) in _MED_READS.items() if now - ts > 1800]:
        _MED_READS.pop(k, None)
    _MED_READS[read_id] = (now, res)
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            with conn.cursor() as cur:
                cur.execute(_MED_READS_SQL)
                pt = res.get("patient") or {}
                cur.execute("""INSERT INTO hd_med_sheet_reads (read_id, hn, sheet_hn, form, n_items, result, created_by)
                               VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (read_id) DO NOTHING""",
                            (read_id, (pt.get("hn") or None), ((res.get("header") or {}).get("hn_norm") or None)[:20] if (res.get("header") or {}).get("hn_norm") else None,
                             (res.get("form") or "")[:12], len(res.get("items") or []), _json.dumps(res, ensure_ascii=False, default=str), (who or "")[:80]))
            conn.commit()
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.info("med read persist: %s", e)


def _med_recall(read_id):
    import os
    hit = _MED_READS.get(read_id)
    if hit:
        return hit[1]
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url or not read_id:
        return None
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            with conn.cursor() as cur:
                cur.execute(_MED_READS_SQL)
                cur.execute("SELECT result FROM hd_med_sheet_reads WHERE read_id = %s AND created_at >= NOW() - INTERVAL '7 days'", (read_id,))
                r = cur.fetchone()
            conn.commit()
        finally:
            conn.close()
        return r[0] if r else None
    except Exception as e:  # noqa: BLE001
        logger.info("med read recall: %s", e)
        return None


@hd_bp.route("/med-sheet/reads", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def med_sheet_reads():
    """ผลอ่านล่าสุด (24 ชม., 12 ใบ) จาก DB — หน้าอ่านใบยากู้คืนได้ทุกเครื่อง"""
    import os
    import psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute(_MED_READS_SQL)
            cur.execute("""SELECT read_id, result, created_at FROM hd_med_sheet_reads
                           WHERE created_at >= NOW() - INTERVAL '24 hours' ORDER BY created_at DESC LIMIT 12""")
            rows = [{"read_id": r[0], "page": r[1], "at": (r[2] + timedelta(hours=7)).strftime("%H:%M") if r[2] else ""} for r in cur.fetchall()]
        conn.commit()
    finally:
        conn.close()
    return jsonify({"reads": rows})


@hd_bp.route("/med-sheet/read", methods=["POST"])
@require_role("physician", "nurse", "admin")
def med_sheet_read():
    """อ่านใบยา (jpg/png/pdf ≤12 MB) 2 รอบ → รายการ + สิ่งที่ไม่แน่ใจ + จับคู่ผู้ป่วย · ไม่บันทึกอะไร"""
    import os
    import psycopg2
    from . import med_sheet_reader as msr
    from .lab_sheet_reader import pdf_pages_to_jpeg, match_patient
    from .patient_engage import ai_model
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "no file"}), 400
    ext = os.path.splitext(f.filename or "")[1].lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".pdf"):
        return jsonify({"error": "รองรับ jpg/png/pdf"}), 400
    data = f.read()
    if len(data) > 12 * 1024 * 1024:
        return jsonify({"error": "ไฟล์ใหญ่เกิน 12 MB"}), 400
    api_key = (os.environ.get("ANTHROPIC_API_KEY", "") or "").strip()
    if not api_key:
        return jsonify({"error": "ไม่มี ANTHROPIC_API_KEY"}), 503
    double = (request.form.get("double") or "1") != "0"
    pages = pdf_pages_to_jpeg(data, max_pages=3) if ext == ".pdf" else [data]
    if not pages:
        return jsonify({"error": "แปลง PDF ไม่ได้"}), 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    out = []
    for i, img in enumerate(pages, start=1):
        try:
            res = msr.read_sheet(img, api_key, ai_model(), double=double)
        except RuntimeError:
            return jsonify({"error": "AI กำลังอ่านรูปอื่นอยู่ — รอ 10 วิ แล้วลองใหม่"}), 429
        if res is None:
            out.append({"page": i, "error": "AI อ่านไม่สำเร็จ"})
            continue
        patient = None
        if db_url:
            try:
                conn = psycopg2.connect(db_url, connect_timeout=5)
                try:
                    with conn.cursor() as cur:
                        patient = match_patient(cur, res["header"])
                finally:
                    conn.close()
            except Exception as e:  # noqa: BLE001
                logger.info("med-sheet match: %s", e)
        res["patient"] = patient
        res["drafts"] = msr.to_drafts(res)
        res["summary"] = msr.summary_lines(res, patient)
        res["page"] = i
        _med_remember(res["read_id"], res, g.get("hd_username") or str(g.get("hd_user_id") or ""))
        out.append(res)
    log_action(user_id=g.get("hd_user_id"), action="med_sheet.read", resource_type="document",
               new_values={"pages": len(out), "items": sum(len(p.get("items") or []) for p in out)}, ip_address=request.remote_addr or "")
    return jsonify({"pages": out})


@hd_bp.route("/med-sheet/drafts", methods=["POST"])
@require_role("physician", "nurse", "admin")
def med_sheet_drafts():
    """{read_id, hn, include_uncertain?, allergies?} → สร้างร่าง ai_draft ของ HN นั้น (ทางเดียวกับรูปยาจาก LINE)
    → ไปยืนยันต่อในกล่องรอยืนยัน (reconcile/apply เดิม) · แพ้ยาใหม่ → อัปเดต patient mapping เฉพาะแพทย์/admin"""
    import os
    import psycopg2
    from . import med_sheet_reader as msr
    from .medications import med_warnings, ST_AI
    data = request.get_json(silent=True) or {}
    res = _med_recall(str(data.get("read_id") or ""))
    hn = str(data.get("hn") or "").strip()
    if not res or not hn:
        return jsonify({"error": "ไม่พบผลอ่าน (หมดอายุ 30 นาที) หรือไม่ระบุ HN — อ่านใหม่"}), 400
    drafts = msr.to_drafts(res, include_uncertain=bool(data.get("include_uncertain")))
    if not drafts:
        return jsonify({"error": "ไม่มีรายการยาที่อ่านได้"}), 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    ids, allergy_note = [], None
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, allergies FROM hd_patient_mapping WHERE hn = %s AND is_active = TRUE", (hn,))
            pr = cur.fetchone()
            if not pr:
                return jsonify({"error": f"ไม่พบ HN {hn}"}), 404
            pid, cur_allergy = pr
            src_doc = f"sheet:{res['read_id']}"
            from .medications import find_pending_duplicate as _fpd
            ins_drafts, n_dup = [], 0
            for d in drafts:
                if _fpd(cur, pid, d["drug"], d.get("dose"), d.get("frequency")):   # 28 พ.ย. 2569: กันร่างซ้ำ
                    n_dup += 1
                    continue
                ins_drafts.append(d)
                warns = []
                try:
                    warns = med_warnings(cur, pid, d["drug"])
                except Exception:
                    pass
                notes = "; ".join(x for x in ([d.get("notes") or ""] + list(warns or [])) if x)[:300] or None
                cur.execute("""INSERT INTO hd_medication_orders
                                   (patient_id, drug_name, dose, route, frequency, drug_category, is_active, verify_status,
                                    source, notes, updated_at, source_doc, ordered_by)
                               VALUES (%s,%s,%s,%s,%s,'other',FALSE,%s,'hd_sheet',%s,NOW(),%s,%s) RETURNING id""",
                            (pid, d["drug"][:100], (d.get("dose") or "")[:50], d.get("route") or "PO", (d.get("frequency") or "")[:50],
                             ST_AI, notes, src_doc, g.get("hd_user_id")))
                ids.append(cur.fetchone()[0])
            msr.record_samples(cur, res["read_id"], res.get("form"), hn, ins_drafts, ids)
            new_allergy = [a for a in (res.get("header") or {}).get("allergies") or [] if a and a.lower() not in (cur_allergy or "").lower()]
            if new_allergy and data.get("apply_allergies") and g.get("hd_role") in ("physician", "admin"):
                merged = ", ".join(x for x in ([cur_allergy.strip()] if cur_allergy else []) + new_allergy)[:300]
                cur.execute("UPDATE hd_patient_mapping SET allergies = %s, updated_at = NOW() WHERE id = %s", (merged, pid))
                allergy_note = f"อัปเดตแพ้ยา: {merged}"
            # จำ hospital_hn เมื่อจับคู่ด้วยชื่อ
            pt = res.get("patient") or {}
            if pt.get("status") == "matched_by_name" and pt.get("sheet_hn") and data.get("confirm_hospital_hn"):
                cur.execute("UPDATE hd_patient_mapping SET hospital_hn = %s WHERE id = %s AND COALESCE(hospital_hn,'') = ''", (pt["sheet_hn"], pid))
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="med_sheet.drafts", resource_type="patient", resource_id=hn,
               new_values={"read_id": res["read_id"], "form": res.get("form"), "drafts": len(ids), "allergies": allergy_note},
               ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "hn": hn, "drafts": len(ids), "dup_skipped": n_dup, "order_ids": ids, "allergy": allergy_note,
                    "new_allergies": [a for a in (res.get("header") or {}).get("allergies") or []],
                    "next": f"/hd/pending-inbox"})


@hd_bp.route("/med-sheet/accuracy", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def med_sheet_accuracy():
    import os
    import psycopg2
    from . import med_sheet_reader as msr
    days = max(1, min(int(request.args.get("days", 30) or 30), 365))
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            try:
                fixed = msr.reclassify_duplicates(cur, max(days, 60))   # 28 พ.ย. 2569: ร่างซ้ำของเดิม = อ่านถูก
            except Exception as _rd:
                logger.info("med sheet reclassify: %s", _rd)
                conn.rollback()
                fixed = 0
            rep = msr.accuracy_report(cur, days)
            rep["reclassified_duplicates"] = fixed
        conn.commit()
    finally:
        conn.close()
    return jsonify(rep)


@hd_bp.route("/med-sheet/recent", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def med_sheet_recent():
    """ใบยาที่อ่านแล้วสร้างร่างใน 14 วัน: ต่อใบ → HN, ฟอร์ม, จำนวน, สถานะร่างตอนนี้ (ค้าง/รับแล้ว/ปิด) — ตามรอยได้ว่า 18 รายการไปไหน"""
    import os
    import psycopg2
    from . import med_sheet_reader as msr
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute(msr.SAMPLES_SQL)
            cur.execute("""SELECT s.read_id, MIN(s.created_at), MAX(s.form), MAX(s.hn), MAX(p.patient_name), COUNT(*),
                                  SUM(CASE WHEN o.verify_status = 'ai_draft' THEN 1 ELSE 0 END),
                                  SUM(CASE WHEN o.verify_status = 'confirmed' AND o.is_active THEN 1 ELSE 0 END),
                                  SUM(CASE WHEN o.verify_status IN ('merged','rejected') OR (o.verify_status = 'confirmed' AND NOT o.is_active) THEN 1 ELSE 0 END),
                                  SUM(CASE WHEN o.id IS NULL THEN 1 ELSE 0 END)
                           FROM hd_med_sheet_samples s
                           LEFT JOIN hd_medication_orders o ON o.id = s.order_id
                           LEFT JOIN hd_patient_mapping p ON p.hn = s.hn
                           WHERE s.created_at >= NOW() - INTERVAL '14 days'
                           GROUP BY s.read_id ORDER BY MIN(s.created_at) DESC LIMIT 30""")
            rows = [{"read_id": r[0], "at": (r[1] + timedelta(hours=7)).strftime("%d/%m %H:%M") if r[1] else None, "form": r[2],
                     "hn": r[3], "name": r[4], "items": int(r[5] or 0), "draft": int(r[6] or 0), "accepted": int(r[7] or 0),
                     "closed": int(r[8] or 0), "deleted": int(r[9] or 0)} for r in cur.fetchall()]
        conn.commit()
    finally:
        conn.close()
    return jsonify({"reads": rows})


@hd_web.route("/med-sheet-test")
def hd_med_sheet_test_page():
    """💊📄 ทดสอบอ่านใบยา (ขั้น 1) + สร้างร่างให้ผู้ป่วย (ขั้น 2)"""
    return render_template("hd_med_sheet_test.html")


# ── ว้าว B ระยะ 1 (27 พ.ย. 2569): Lab-to-Order Autopilot — แล็บอื่น ๆ (เหล็ก / Ca-P-PTH / VitD / HBV / HCV) ──

def _lab_ap_protocol():
    from .lab_autopilot import protocol
    return protocol(get_setting_value)


def run_lab_autopilot(trigger="scheduled"):
    """สร้างข้อเสนอจากผลแล็บล่าสุด + LINE แพทย์ 1 ข้อความต่อชุด · สวิตช์ปิด → ไม่ทำอะไร"""
    import os
    from flask import current_app
    from . import lab_autopilot as lap
    if not lap.is_enabled(get_setting_value):
        return {"created": 0, "enabled": False}
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return {"created": 0}
    import psycopg2
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        created = lap.generate(conn, _lab_ap_protocol())
    finally:
        conn.close()
    sent = 0
    if created:
        push_fn = current_app.config.get("LINE_PUSH_FN")
        push_qr = current_app.config.get("LINE_PUSH_QR_FN")   # ระยะ 2: ปุ่มอนุมัติ/ไม่ปรับใน LINE (ถ้า server.py ลงทะเบียน)
        ids = get_setting_value("alert_recipients", "") or get_setting_value("physician_line_id", "")
        base = (os.environ.get("RENDER_EXTERNAL_URL") or "https://ranong-raktai-ai-cloud.onrender.com").rstrip("/")
        msg = lap.line_summary(created, base)
        items = lap.quick_reply_items(created)
        for uid in [r.strip() for r in ids.split(",") if r.strip()]:
            try:
                ok = False
                if push_qr and items:
                    try:
                        ok = push_qr(uid, msg, items) is not False
                    except Exception as e:  # noqa: BLE001
                        logger.info("lab autopilot quick-reply push failed, fallback text: %s", e)
                        ok = False
                if not ok and push_fn:
                    ok = push_fn(uid, msg) is not False
                if ok:
                    sent += 1
            except Exception as e:
                logger.warning("lab autopilot push: %s", e)
        log_action(user_id=None, action="lab_ap.proposals_created", resource_type="lab_ap",
                   new_values={"count": len(created), "trigger": trigger, "line_sent": sent,
                               "domains": sorted({c["domain"] for c in created})}, ip_address="")
    return {"created": len(created), "line_sent": sent, "items": created, "enabled": True}


def _lab_ap_kick(trigger):
    """เรียกหลังยืนยันแล็บ — รันใน thread แยก ไม่ให้ช้า/ล้มทางเดิม"""
    import threading
    from flask import current_app
    if str(_setting_cached("lab_autopilot", "off") or "off").lower() != "on":
        return
    app = current_app._get_current_object()

    def _run():
        with app.app_context():
            try:
                r = run_lab_autopilot(trigger=trigger)
                if r.get("created"):
                    logger.info("lab autopilot (%s): %s proposals", trigger, r["created"])
            except Exception as e:  # noqa: BLE001
                logger.warning("lab autopilot kick failed: %s", e)
    threading.Thread(target=_run, daemon=True, name="lab-ap-kick").start()


@hd_bp.route("/lab-ap/proposals", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def lab_ap_proposals():
    import os
    import psycopg2
    from . import lab_autopilot as lap
    status = request.args.get("status", "pending")
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute(lap.CREATE_SQL)
            conn.commit()
            q = """SELECT l.id, l.patient_id, l.hn, p.patient_name, l.domain, l.lab_date, l.trigger_text, l.action, l.proposed,
                          l.rationale, l.priority, l.status, l.created_at, l.decided_by, l.decided_at, l.note, l.relayed
                   FROM hd_lab_proposals l JOIN hd_patient_mapping p ON p.id = l.patient_id"""
            if status == "pending":
                cur.execute(q + " WHERE l.status = 'pending' ORDER BY (l.priority = 'urgent') DESC, l.created_at DESC")
            else:
                cur.execute(q + " ORDER BY l.created_at DESC LIMIT 200")
            rows = cur.fetchall()
    finally:
        conn.close()
    items = [{"id": r[0], "patient_id": r[1], "hn": r[2], "name": r[3], "domain": r[4], "domain_th": lap.DOMAIN_TH.get(r[4], r[4]),
              "lab_date": r[5].isoformat() if r[5] else None, "trigger_text": r[6], "action": r[7],
              "action_th": lap.ACTION_TH.get(r[7], r[7]), "proposed": r[8], "rationale": r[9], "priority": r[10],
              "status": r[11], "created_at": r[12].isoformat() if r[12] else None, "decided_by": r[13],
              "decided_at": r[14].isoformat() if r[14] else None, "note": r[15], "relayed": bool(r[16])} for r in rows]
    return jsonify({"items": items, "enabled": lap.is_enabled(get_setting_value), "protocol": _lab_ap_protocol()})


def lab_ap_apply_decision(pid, decision, who, note="", override="", relay=True, user_id=None, ip=""):
    """แกนการตัดสิน (ใช้ทั้งหน้าเว็บและคำสั่ง LINE) → (payload, http_status)
    อนุมัติ → อัปเดตสถานะ + ส่งคำสั่งเข้ากลุ่มพยาบาลผ่านท่อ physician_order เดิม"""
    import os
    import psycopg2
    from . import lab_autopilot as lap
    note = (note or "").strip()[:300]
    override = (override or "").strip()[:400]
    if decision not in ("approve", "reject"):
        return {"error": "decision must be approve|reject"}, 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    row = None
    try:
        with conn.cursor() as cur:
            cur.execute("""SELECT l.id, l.hn, p.patient_name, l.domain, l.trigger_text, l.action, l.proposed, l.rationale, l.status
                           FROM hd_lab_proposals l JOIN hd_patient_mapping p ON p.id = l.patient_id WHERE l.id = %s""", (int(pid),))
            r = cur.fetchone()
            if not r:
                return {"error": "not found"}, 404
            if r[8] != "pending":
                return {"error": f"already {r[8]}", "status": r[8], "hn": r[1], "name": r[2]}, 409
            row = {"id": r[0], "hn": r[1], "name": r[2], "domain": r[3], "trigger_text": r[4], "action": r[5],
                   "proposed": override or r[6], "rationale": r[7]}
            cur.execute("""UPDATE hd_lab_proposals SET status = %s, decided_by = %s, decided_at = NOW(), note = %s,
                           proposed = COALESCE(NULLIF(%s, ''), proposed) WHERE id = %s""",
                        ("approved" if decision == "approve" else "rejected", (who or "")[:100], note, override, int(pid)))
            cur.execute("SELECT patient_id FROM hd_lab_proposals WHERE id = %s", (int(pid),))
            _pid_row = cur.fetchone()
        # 29 พ.ย. 2569 (แพ็ก 4.1b): สะพาน → hd_medication_orders (สวิตช์ ap_sync_orders) — ใช้ทั้งหน้าเว็บและคำสั่ง LINE เพราะผ่านแกนนี้
        bridge = None
        if decision == "approve" and _pid_row:
            try:
                from . import order_bridge as _ob
                if _ob.is_enabled():
                    bridge = _ob.sync_lab_ap(conn, _pid_row[0], row["action"], row["proposed"], who)
            except Exception as _obe:  # noqa: BLE001
                logger.info("order bridge lab_ap: %s", _obe)
        conn.commit()
    finally:
        conn.close()
    row["orders"] = bridge
    log_action(user_id=user_id, action=f"lab_ap.{decision}", resource_type="lab_ap", resource_id=int(pid),
               new_values={"hn": row["hn"], "domain": row["domain"], "action": row["action"], "proposed": row["proposed"],
                           "note": note, "by": who, "orders": bridge}, ip_address=ip or "")
    relayed = {"sent": False}
    if decision == "approve" and relay:
        try:
            txt = lap.nurse_order_text(row, who) + (f"\nหมายเหตุ: {note}" if note else "")
            relayed = _relay_order("lab_ap", row.get("id") or pid, row.get("hn"), None, row.get("proposed") or "", who, txt) or {"sent": False}
            if relayed.get("sent"):
                conn = psycopg2.connect(db_url, connect_timeout=5)
                try:
                    with conn.cursor() as cur:
                        cur.execute("UPDATE hd_lab_proposals SET relayed = TRUE WHERE id = %s", (int(pid),))
                    conn.commit()
                finally:
                    conn.close()
        except Exception as e:  # noqa: BLE001
            logger.warning("lab_ap nurse push: %s", e)
            relayed = {"sent": False, "error": str(e)[:120]}
    return {"ok": True, "decision": decision, "relayed_to_nurses": bool(relayed.get("sent")),
            "relay_error": relayed.get("error"), "hn": row["hn"], "name": row["name"], "proposed": row["proposed"],
            "action_th": lap.ACTION_TH.get(row["action"], row["action"]), "orders": bridge}, 200


@hd_bp.route("/lab-ap/proposals/<int:pid>/decide", methods=["POST"])
@require_role("physician", "admin")
def lab_ap_decide(pid):
    """แพทย์อนุมัติ (แก้ข้อความได้) / ไม่ปรับ · อนุมัติแล้วส่งเข้ากลุ่มพยาบาลผ่านท่อ physician_order เดิม"""
    data = request.get_json(silent=True) or {}
    who = g.get("hd_username") or str(g.get("hd_user_id") or "")
    body, status = lab_ap_apply_decision(pid, data.get("decision"), who, note=data.get("note"), override=data.get("proposed"),
                                         relay=data.get("relay", True), user_id=g.get("hd_user_id"), ip=request.remote_addr or "")
    return jsonify(body), status


def lab_ap_line_command(text, who_label):
    """ว้าว B ระยะ 2 (27 พ.ย. 2569): คำสั่ง LINE 'อนุมัติแล็บ <id>' / 'ไม่ปรับแล็บ <id>' จากแพทย์ → ข้อความตอบ"""
    import re as _re
    from . import lab_autopilot as lap
    m = lap.LINE_CMD_RE.match(text or "")
    if not m:
        return None
    decision = "approve" if m.group(1).lower() in ("อนุมัติแล็บ", "labyes") else "reject"
    pid = int(m.group(2))
    body, status = lab_ap_apply_decision(pid, decision, who_label, relay=True)
    if status == 404:
        return f"❌ ไม่พบข้อเสนอ #{pid}"
    if status == 409:
        return f"ℹ️ ข้อเสนอ #{pid} ({body.get('name', '')}) ถูกตัดสินไปแล้ว: {body.get('status')}"
    if status != 200:
        return f"❌ {body.get('error', 'ไม่สำเร็จ')}"
    if decision == "approve":
        tail = "📨 ส่งเข้ากลุ่มพยาบาลแล้ว" if body.get("relayed_to_nurses") else "⚠️ ยังไม่ถึงกลุ่มพยาบาล — โปรดแจ้งเอง"
        return f"✅ อนุมัติ #{pid} {body.get('name', '')} (HN {body.get('hn')})\n{body.get('action_th')}: {body.get('proposed')}\n{tail}"
    return f"✓ บันทึก \"ไม่ปรับ\" #{pid} {body.get('name', '')} (HN {body.get('hn')}) แล้ว"


@hd_bp.route("/lab-ap/run", methods=["POST"])
@require_role("physician", "admin")
def lab_ap_run_now():
    try:
        return jsonify(run_lab_autopilot(trigger="manual"))
    except Exception as e:  # noqa: BLE001
        logger.error("lab autopilot run: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/esa/plan", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def esa_plan_json():
    """🖨 30 พ.ย. 2569: รายการที่แพทย์อนุมัติในวัน (ESA/เหล็ก · Lab→Order · DW) — ?date=YYYY-MM-DD (ค่าเริ่มต้นวันนี้ไทย)."""
    import os, psycopg2
    from . import plan_sheet
    try:
        day = date.fromisoformat(request.args.get("date") or "") if request.args.get("date") else _thai_today()
    except ValueError:
        return jsonify({"error": "date ไม่ถูกต้อง"}), 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        return jsonify(plan_sheet.collect(conn, day))
    finally:
        conn.close()


@hd_bp.route("/esa/plan.pdf", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def esa_plan_pdf():
    """🖨 30 พ.ย. 2569: ใบสรุปแผนการรักษาประจำวัน (PDF แนวนอน) — ?date=&shift=all|morning|afternoon|evening."""
    import os, psycopg2
    from flask import Response
    from . import plan_sheet
    try:
        day = date.fromisoformat(request.args.get("date") or "") if request.args.get("date") else _thai_today()
    except ValueError:
        return jsonify({"error": "date ไม่ถูกต้อง"}), 400
    shift = request.args.get("shift") or "all"
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        P = plan_sheet.collect(conn, day)
    finally:
        conn.close()
    pdf = plan_sheet.pdf_bytes(P, shift=shift)
    log_action(user_id=g.get("hd_user_id"), action="esa.plan_pdf", resource_type="esa", resource_id=0,
               new_values={"date": day.isoformat(), "shift": shift, "n": len(P["items"])}, ip_address=request.remote_addr or "")
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": _content_disposition(f"HD-Plan-{day.isoformat()}-{shift}.pdf")})


@hd_bp.route("/esa/run", methods=["POST"])
@require_role("physician", "admin")
def esa_run_now():
    try:
        return jsonify(run_esa_autopilot(trigger="manual"))
    except Exception as e:
        logger.error("esa run: %s", e)
        return jsonify({"error": str(e)}), 500


# ── ว้าว รอบ 2 #3: Smart Bed Scheduler ──

def _sched_ctx(conn):
    from .bed_scheduler import load_context
    # คลินิก: เตียงโซน HBV = เตียง 28 เตียงเดียว (เปลี่ยน 18 พ.ย. 2569) — เปลี่ยนได้ใน ⚙️ hbv_beds
    return load_context(conn, HdConfig.TOTAL_BEDS, get_setting_value("hbv_beds", "") or "28", get_setting_value("hcv_beds", ""))


@hd_bp.route("/scheduler/week", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def scheduler_week():
    import os
    import psycopg2
    from datetime import date as _d
    from .bed_scheduler import plan_week
    start = request.args.get("start")
    try:
        start = _d.fromisoformat(start) if start else _thai_today()
    except ValueError:
        return jsonify({"error": "start ไม่ถูกต้อง"}), 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        ctx = _sched_ctx(conn)
        plan = plan_week(ctx, start)
        # mark beds that already have a scheduled/in-progress session (so the UI shows "already booked")
        with conn.cursor() as cur:
            cur.execute("""SELECT session_date, COALESCE(shift,'morning'), bed_number, p.patient_name, s.status FROM hd_sessions s
                           JOIN hd_patient_mapping p ON p.id = s.patient_id
                           WHERE session_date BETWEEN %s AND %s AND status IN ('scheduled','in_progress','completed')""",
                        (start.isoformat(), (start + timedelta(days=6)).isoformat()))
            booked = {}
            for d, sh, bed, name, st in cur.fetchall():
                booked.setdefault(d.isoformat(), {}).setdefault(sh, {})[bed] = {"name": name, "status": st}
        plan["booked"] = booked
        plan["patients_detail"] = [{"id": p["id"], "hn": p["hn"], "name": p["name"], "hbv": p["hbv"], "hcv": p["hcv"],
                                    "usual_shift": p["usual_shift"], "usual_bed": p["usual_bed"], "days": p["days"]} for p in ctx["patients"]]
        plan["bad_beds"] = ctx["bad_beds"]
    finally:
        conn.close()
    return jsonify(plan)


@hd_bp.route("/scheduler/check", methods=["POST"])
@require_role("physician", "nurse", "admin")
def scheduler_check():
    """{patient_id, bed} → warnings (drag/drop validation)."""
    import os
    import psycopg2
    from .bed_scheduler import check_bed
    data = request.get_json(silent=True) or {}
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        ctx = _sched_ctx(conn)
    finally:
        conn.close()
    p = next((x for x in ctx["patients"] if x["id"] == data.get("patient_id")), None)
    if not p:
        return jsonify({"error": "patient not found"}), 404
    try:
        bed = int(data.get("bed"))
    except (TypeError, ValueError):
        return jsonify({"error": "bed"}), 400
    # does an HBsAg+ patient dialyse in that date+shift? (planned ones + the one being moved)
    hbv_in_shift = True
    try:
        from datetime import date as _d
        from .bed_scheduler import plan_day
        if data.get("date") and data.get("shift"):
            dp = plan_day(ctx, _d.fromisoformat(data["date"]))
            hbv_in_shift = any(a["hbv"] for a in dp["shifts"].get(data["shift"], [])) or p["hbv"]
    except Exception:
        pass
    return jsonify({"warnings": check_bed(ctx, p, bed, hbv_in_shift=hbv_in_shift),
                    "patient": {"name": p["name"], "hbv": p["hbv"], "hcv": p["hcv"]}})


@hd_bp.route("/scheduler/apply", methods=["POST"])
@require_role("physician", "nurse", "admin")
def scheduler_apply():
    """Create scheduled sessions for one date + shift from the plan (with optional manual overrides {bed: patient_id})."""
    import os
    import psycopg2
    from datetime import date as _d
    from .bed_scheduler import apply_day, check_bed, plan_day
    data = request.get_json(silent=True) or {}
    try:
        day = _d.fromisoformat(data.get("date"))
    except (TypeError, ValueError):
        return jsonify({"error": "date"}), 400
    shift = data.get("shift", "morning")
    if shift not in ("morning", "afternoon", "evening"):
        return jsonify({"error": "shift"}), 400
    overrides = {int(k): int(v) for k, v in (data.get("overrides") or {}).items()}
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        ctx = _sched_ctx(conn)
        plan = plan_day(ctx, day)
        if overrides:
            by_id = {p["id"]: p for p in ctx["patients"]}
            rows = [a for a in plan["shifts"][shift] if a["patient_id"] not in overrides.values() and a["bed"] not in overrides]
            hbv_in_shift = any(a["hbv"] for a in rows) or any(by_id[pid]["hbv"] for pid in overrides.values() if pid in by_id)
            for bed, pid in overrides.items():
                p = by_id.get(pid)
                if p:
                    rows.append({"bed": bed, "patient_id": pid, "hn": p["hn"], "name": p["name"], "hbv": p["hbv"], "hcv": p["hcv"],
                                 "warnings": check_bed(ctx, p, bed, hbv_in_shift=hbv_in_shift)})
            plan["shifts"][shift] = sorted(rows, key=lambda a: a["bed"])
        res = apply_day(conn, plan, shift, nurse_id=g.get("hd_user_id"))
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="scheduler.apply", resource_type="schedule", resource_id=None,
               new_values={"date": day.isoformat(), "shift": shift, **res, "overrides": len(overrides)}, ip_address=request.remote_addr or "")
    return jsonify({"ok": True, **res})


@hd_bp.route("/scheduler/push", methods=["POST"])
@require_role("physician", "nurse", "admin")
def scheduler_push():
    """Send one day's plan to the nurse group."""
    import os
    import psycopg2
    from datetime import date as _d
    from .bed_scheduler import line_text, plan_day
    data = request.get_json(silent=True) or {}
    try:
        day = _d.fromisoformat(data.get("date")) if data.get("date") else _thai_today() + timedelta(days=1)
    except ValueError:
        return jsonify({"error": "date"}), 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        plan = plan_day(_sched_ctx(conn), day)
    finally:
        conn.close()
    base = (os.environ.get("RENDER_EXTERNAL_URL") or "https://ranong-raktai-ai-cloud.onrender.com").rstrip("/")
    ok = push_nurse_group(line_text(plan, base), fallback_recipients=True)
    return jsonify({"ok": bool(ok), "date": day.isoformat()})


def push_tomorrow_schedule():
    """18:00 tick: tomorrow's bed plan → nurse group (skipped when nobody is scheduled)."""
    import os
    import psycopg2
    from .bed_scheduler import line_text, plan_day
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url or (get_setting_value("scheduler_push_1800", "on") or "on").lower() == "off":
        return False
    day = _thai_today() + timedelta(days=1)
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        plan = plan_day(_sched_ctx(conn), day)
    finally:
        conn.close()
    if not any(plan["shifts"].values()):
        return False
    base = (os.environ.get("RENDER_EXTERNAL_URL") or "https://ranong-raktai-ai-cloud.onrender.com").rstrip("/")
    return push_nurse_group(line_text(plan, base), fallback_recipients=False)


# ── ว้าว รอบ 2 #2: Adequacy Guardian + monthly quality report ──

def _ym(arg):
    from datetime import date as _d
    today = (datetime.now(timezone.utc) + timedelta(hours=7)).date()
    if arg:
        y, m = arg.split("-")[:2]
        return int(y), int(m)
    prev = (today.replace(day=1) - timedelta(days=1))
    return prev.year, prev.month


def run_quality_report(year=None, month=None, trigger="scheduled", send_line=True):
    """Build the month's quality report → GCS reports/quality + Drive 'รายงานคุณภาพ' + LINE summary."""
    import os
    import psycopg2
    from flask import current_app
    from .quality_report import collect_month, line_text, pdf_bytes
    if year is None or month is None:
        year, month = _ym(None)
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        D = collect_month(conn, year, month)
        _attach_targets(conn, D, year, month)
    finally:
        conn.close()
    pdf = pdf_bytes(D)
    name = f"HD-Quality-{year}-{month:02d}.pdf"
    stored, drive_ok = [], False
    try:
        bucket = getattr(current_app.config.get("STORAGE_OBJ"), "_bucket", None)
        if bucket is not None:
            gp = f"reports/quality/{year}/{name}"
            try:
                bucket.blob(gp).upload_from_string(pdf, content_type="application/pdf")
            except Exception:
                gp = f"reports/quality/{year}/{name[:-4]}.v{datetime.now(timezone.utc).strftime('%H%M')}.pdf"
                bucket.blob(gp).upload_from_string(pdf, content_type="application/pdf")
            stored.append(gp)
    except Exception as e:
        logger.warning("quality report gcs: %s", e)
    try:
        from .daily_records import drive_upload_fn
        up = drive_upload_fn()
        if up:
            up(f"รายงานคุณภาพ/{year}/{name}", pdf, "application/pdf")
            drive_ok = True
    except Exception as e:
        logger.warning("quality report drive: %s", str(e)[:80])
    sent = 0
    if send_line:
        base = (os.environ.get("RENDER_EXTERNAL_URL") or "https://ranong-raktai-ai-cloud.onrender.com").rstrip("/")
        msg = line_text(D, base)
        push_fn = current_app.config.get("LINE_PUSH_FN")
        ids = get_setting_value("alert_recipients", "") or get_setting_value("physician_line_id", "")
        for uid in [r.strip() for r in ids.split(",") if r.strip()]:
            try:
                if push_fn and push_fn(uid, msg) is not False:
                    sent += 1
            except Exception as e:
                logger.warning("quality report push: %s", e)
    log_action(user_id=None, action="quality.report_generated", resource_type="report", resource_id=None,
               new_values={"month": f"{year}-{month:02d}", "trigger": trigger, "gcs": stored, "drive": drive_ok, "line_sent": sent}, ip_address="")
    return {"month": f"{year}-{month:02d}", "gcs": stored, "drive": drive_ok, "line_sent": sent, "data": D}


@hd_bp.route("/adequacy", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def adequacy_list():
    import os
    import psycopg2
    from .quality_report import adequacy
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        items = adequacy(conn, min(int(request.args.get("days", 90) or 90), 365))
    finally:
        conn.close()
    return jsonify({"items": items, "counts": {"low": sum(1 for i in items if i["adequate"] is False),
                                              "ok": sum(1 for i in items if i["adequate"] is True),
                                              "unknown": sum(1 for i in items if i["adequate"] is None),
                                              "measured": sum(1 for i in items if i["source"] == "measured")}})


def _attach_targets(conn, D, y, m):
    """🎯 29 พ.ย. 2569: ใส่ D["targets"] เมื่อสวิตช์ quality_targets เปิด (ปิด = ไม่มีคีย์ → รายงานเหมือนเดิม)."""
    try:
        if get_setting_value("quality_targets", "off") == "on":
            from .quality_report import target_scorecard
            D["targets"] = target_scorecard(conn, y, m)
    except Exception as e:  # noqa: BLE001
        logger.info("quality targets skipped: %s", type(e).__name__)


@hd_bp.route("/quality-report", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def quality_report_json():
    import os
    import psycopg2
    from .quality_report import collect_month, line_text
    y, m = _ym(request.args.get("month"))
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        D = collect_month(conn, y, m)
        _attach_targets(conn, D, y, m)
    finally:
        conn.close()
    D["text"] = line_text(D, "")
    return jsonify(D)


@hd_bp.route("/quality-report.pdf", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def quality_report_pdf():
    import os
    import psycopg2
    from flask import Response
    from .quality_report import collect_month, pdf_bytes
    y, m = _ym(request.args.get("month"))
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        D = collect_month(conn, y, m)
        _attach_targets(conn, D, y, m)
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="quality.report_pdf", resource_type="report", resource_id=None,
               new_values={"month": f"{y}-{m:02d}"}, ip_address=request.remote_addr or "")
    return Response(pdf_bytes(D), mimetype="application/pdf",
                    headers={"Content-Disposition": _content_disposition(f"HD-Quality-{y}-{m:02d}.pdf")})


@hd_bp.route("/quality-report/send", methods=["POST"])
@require_role("physician", "admin")
def quality_report_send():
    y, m = _ym((request.get_json(silent=True) or {}).get("month"))
    try:
        r = run_quality_report(y, m, trigger="manual")
        r.pop("data", None)
        return jsonify(r)
    except Exception as e:
        logger.error("quality report: %s", e)
        return jsonify({"error": str(e)}), 500


# ── ว้าว รอบ 2 #4: Anemia Command Center ──

def _anemia_limits():
    from .anemia import DEFAULTS
    out = {}
    for k, dv in DEFAULTS.items():
        v = get_setting_value(k, "")
        try:
            out[k] = float(v) if v not in ("", None) else dv
        except ValueError:
            out[k] = dv
    return out


@hd_bp.route("/anemia", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def anemia_center():
    import os
    import psycopg2
    from .anemia import collect
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        items = collect(conn, _anemia_limits())
    finally:
        conn.close()
    try:        # 5 ธ.ค. 2569 (ESA ระบบเดียว): ข้อความ ESA รูปแบบเดียวกับทุกหน้า — แสดงผลอย่างเดียว ไม่แตะการคำนวณของ Anemia Center
        from hd_module import esa_catalog as _esa_cat
        for i in items:
            _t = _esa_cat.describe(i.get("esa_drug"), i.get("esa_dose"))["text"]
            i["esa_text"] = _t if _t != "-" else ""
    except Exception as _esa_e:  # noqa: BLE001
        logger.info("anemia: ESA text skipped (%s)", type(_esa_e).__name__)
    counts = {}
    for i in items:
        counts[i["tag"]] = counts.get(i["tag"], 0) + 1
    return jsonify({"items": items, "counts": counts, "limits": _anemia_limits()})


# ── ว้าว รอบ 2 #1: Dry Weight Autopilot + UF Planner ──

def _dw_limits():
    from .dw_autopilot import DEFAULTS
    out = {}
    for k, dv in DEFAULTS.items():
        v = get_setting_value(k, "")
        try:
            out[k] = float(v) if v not in ("", None) else dv
        except ValueError:
            out[k] = dv
    return out


def run_dw_autopilot(trigger="scheduled"):
    import os
    import psycopg2
    from flask import current_app
    from .dw_autopilot import generate, line_summary
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return {"created": 0}
    conn = psycopg2.connect(db_url, connect_timeout=5)
    stats = {}
    try:
        created = generate(conn, _dw_limits(), stats=stats)
    finally:
        conn.close()
    sent = 0
    if created:
        push_fn = current_app.config.get("LINE_PUSH_FN")
        ids = get_setting_value("alert_recipients", "") or get_setting_value("physician_line_id", "")
        base = (os.environ.get("RENDER_EXTERNAL_URL") or "https://ranong-raktai-ai-cloud.onrender.com").rstrip("/")
        msg = line_summary(created, base)
        for uid in [r.strip() for r in ids.split(",") if r.strip()]:
            try:
                if push_fn and push_fn(uid, msg) is not False:
                    sent += 1
            except Exception as e:
                logger.warning("dw autopilot push: %s", e)
        log_action(user_id=None, action="dw.proposals_created", resource_type="dw",
                   new_values={"count": len(created), "trigger": trigger, "line_sent": sent}, ip_address="")
    return {"created": len(created), "line_sent": sent, "items": created, "stats": stats}


def _fluid_for_session(session_id):
    """Latest BCM for the session's patient + a plain-Thai hint (None when unavailable)."""
    try:
        from . import fluid_status as fs
        conn = _fluid_conn()
        if not conn:
            return None
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT patient_id FROM hd_sessions WHERE id = %s", (session_id,))
                r = cur.fetchone()
                if not r:
                    return None
                lim = _fluid_limits()
                latest = fs.latest_for(cur, r[0], lim)
        finally:
            conn.close()
        if not latest:
            return None
        latest["hint"] = fs.uf_hint(latest, lim)
        return latest
    except Exception as e:
        logger.debug("fluid for session: %s", e)
        return None


@hd_bp.route("/uf-plan", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def uf_plan():
    """UF Planner: ?pre_weight=&dry_weight=&hours=  or ?session_id= (reads the session + prescription)."""
    import os
    import psycopg2
    from .dw_autopilot import plan_uf
    lim = _dw_limits()
    pre, dw, hours = request.args.get("pre_weight"), request.args.get("dry_weight"), request.args.get("hours")
    sid = request.args.get("session_id")
    if sid:
        db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            with conn.cursor() as cur:
                cur.execute("""SELECT s.pre_weight, p.dry_weight,
                                      COALESCE((SELECT r.duration_hours FROM hd_prescriptions r WHERE r.patient_id = s.patient_id
                                                AND r.is_active = TRUE ORDER BY r.id DESC LIMIT 1), 4.0), s.uf_goal
                               FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id WHERE s.id = %s""", (sid,))
                r = cur.fetchone()
        finally:
            conn.close()
        if not r:
            return jsonify({"error": "not found"}), 404
        pre = pre or r[0]; dw = dw or r[1]; hours = hours or r[2]
        plan = plan_uf(pre, dw, hours, lim)
        plan["uf_goal_set"] = float(r[3]) if r[3] is not None else None
        plan["fluid"] = _fluid_for_session(sid)
        return jsonify(plan)
    return jsonify(plan_uf(pre, dw, hours or 4, lim))


@hd_bp.route("/dw/proposals", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def dw_proposals():
    import os
    import psycopg2
    from .dw_autopilot import CREATE_SQL
    status = request.args.get("status", "pending")
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute(CREATE_SQL)
            conn.commit()
            q = """SELECT d.id, d.patient_id, d.hn, p.patient_name, d.current_dw, d.proposed_dw, d.direction, d.rationale,
                          d.evidence, d.sessions_used, d.status, d.created_at, d.decided_by, d.decided_at, d.note, p.dry_weight
                   FROM hd_dw_proposals d JOIN hd_patient_mapping p ON p.id = d.patient_id"""
            if status == "all":
                cur.execute(q + " ORDER BY d.id DESC LIMIT 200")
            else:
                cur.execute(q + " WHERE d.status = %s ORDER BY d.id DESC LIMIT 200", (status,))
            items = [{"id": r[0], "patient_id": r[1], "hn": r[2], "name": r[3], "current_dw": float(r[4]) if r[4] is not None else None,
                      "proposed_dw": float(r[5]) if r[5] is not None else None, "direction": r[6], "rationale": r[7],
                      "evidence": r[8] or {}, "sessions_used": r[9], "status": r[10],
                      "created_at": (r[11].isoformat() + "Z") if r[11] else None, "decided_by": r[12],
                      "decided_at": (r[13].isoformat() + "Z") if r[13] else None, "note": r[14],
                      "now_dw": float(r[15]) if r[15] is not None else None,
                      "stale": bool(r[10] == "pending" and abs((float(r[4]) if r[4] is not None else -1) - (float(r[15]) if r[15] is not None else -1)) > 0.05)}
                     for r in cur.fetchall()]
    finally:
        conn.close()
    return jsonify({"items": items, "limits": _dw_limits()})


@hd_bp.route("/dw/proposals/<int:pid>/decide", methods=["POST"])
@require_role("physician", "admin")
def dw_decide(pid):
    """Approve (optionally with a different value) → updates hd_patient_mapping.dry_weight; or reject."""
    import os
    import psycopg2
    data = request.get_json(silent=True) or {}
    decision = data.get("decision")
    note = (data.get("note") or "").strip()[:300]
    override = data.get("dry_weight")
    if decision not in ("approve", "reject"):
        return jsonify({"error": "decision must be approve|reject"}), 400
    who = g.get("hd_username") or str(g.get("hd_user_id") or "")
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    applied = None
    try:
        with conn.cursor() as cur:
            cur.execute("""SELECT d.patient_id, d.proposed_dw, d.current_dw, d.status, d.hn, p.dry_weight
                           FROM hd_dw_proposals d JOIN hd_patient_mapping p ON p.id = d.patient_id WHERE d.id = %s""", (pid,))
            r = cur.fetchone()
            if not r:
                return jsonify({"error": "not found"}), 404
            if r[3] != "pending":
                return jsonify({"error": f"already {r[3]}"}), 409
            patient_id, proposed, current, _, hn, live_dw = r
            cur_f = float(current) if current is not None else -1
            live_f = float(live_dw) if live_dw is not None else -1
            if decision == "approve" and abs(cur_f - live_f) > 0.05:
                from .dw_autopilot import supersede_stale
                supersede_stale(cur)
                conn.commit()
                return jsonify({"error": "ข้อเสนอนี้ทำไว้ตอน DW " + (f"{cur_f:.1f}" if cur_f >= 0 else "ยังไม่มี") +
                                f" kg แต่ตอนนี้ DW ในระบบเป็น {live_f:.1f} kg แล้ว — ระบบยกเลิกข้อเสนอเก่าให้ กด 'ทบทวน Dry Weight ตอนนี้' เพื่อประเมินใหม่"}), 409
            current = live_dw if live_dw is not None else current
            if decision == "approve":
                try:
                    new_dw = float(override) if override not in (None, "") else float(proposed)
                except (TypeError, ValueError):
                    return jsonify({"error": "dry_weight ต้องเป็นตัวเลข"}), 400
                if not (20 <= new_dw <= 200):
                    return jsonify({"error": "dry_weight อยู่นอกช่วงที่สมเหตุสมผล"}), 400
                cur.execute("UPDATE hd_patient_mapping SET dry_weight = %s, updated_at = NOW() WHERE id = %s", (new_dw, patient_id))
                cur.execute("UPDATE hd_prescriptions SET dry_weight_target = %s, updated_at = NOW() WHERE patient_id = %s AND is_active = TRUE",
                            (new_dw, patient_id))
                applied = new_dw
            cur.execute("""UPDATE hd_dw_proposals SET status = %s, decided_by = %s, decided_at = NOW(), note = %s,
                           proposed_dw = COALESCE(%s, proposed_dw) WHERE id = %s""",
                        ("approved" if decision == "approve" else "rejected", who, note, applied, pid))
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action=f"dw.{decision}", resource_type="dw", resource_id=pid,
               new_values={"hn": hn, "from": float(current) if current is not None else None, "to": applied, "note": note},
               ip_address=request.remote_addr or "")
    if applied is not None:
        try:
            _dw_txt = (f"🎯 ปรับน้ำหนักแห้ง: HN {hn} {(f'{float(current):.1f}' if current is not None else 'ยังไม่มี')} → {applied:.1f} kg" + (f" ({note})" if note else "") +
                       f"\nโดย {who} — ใช้ตั้งแต่รอบถัดไป")
            _relay_order("dw", pid, hn, None, f"น้ำหนักแห้ง → {applied:.1f} kg", who, _dw_txt)
        except Exception as e:
            logger.warning("dw nurse push: %s", e)
    return jsonify({"ok": True, "decision": decision, "applied": applied})


@hd_bp.route("/dw/run", methods=["POST"])
@require_role("physician", "admin")
def dw_run_now():
    try:
        return jsonify(run_dw_autopilot(trigger="manual"))
    except Exception as e:
        logger.error("dw run: %s", e)
        return jsonify({"error": str(e)}), 500


# ── Go-Live R4: PDPA — consent registry, privacy notice, consent form ──

@hd_bp.route("/consents", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def consents_list():
    import os
    import psycopg2
    from .pdpa import CONSENT_TYPES, CREATE_INDEX_SQL, CREATE_SQL, NOTICE_VERSION, overview, status_for
    hn = request.args.get("hn")
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute(CREATE_SQL)
            cur.execute(CREATE_INDEX_SQL)
            conn.commit()
            if hn:
                return jsonify({"hn": hn, "consents": status_for(cur, hn), "types": CONSENT_TYPES, "version": NOTICE_VERSION})
            items = overview(cur)
    finally:
        conn.close()
    n = len(items)
    given = sum(1 for i in items if i["consents"].get("data_processing", {}).get("status") == "given")
    line_ok = sum(1 for i in items if i["consents"].get("line_messaging", {}).get("status") == "given")
    return jsonify({"items": items, "types": CONSENT_TYPES, "version": NOTICE_VERSION,
                    "counts": {"patients": n, "data_processing": given, "line_messaging": line_ok},
                    "require_consent_for_push": (get_setting_value("patient_push_requires_consent", "off") or "off").lower() == "on"})


@hd_bp.route("/consents", methods=["POST"])
@require_role("physician", "nurse", "admin")
def consents_record():
    """{hn, types: [..] or type, status: given|withdrawn, via: paper|web|line, note}"""
    import os
    import psycopg2
    from .pdpa import CONSENT_TYPES, CREATE_SQL, record
    data = request.get_json(silent=True) or {}
    hn = (data.get("hn") or "").strip()
    types = data.get("types") or ([data.get("type")] if data.get("type") else [])
    status = data.get("status", "given")
    via = data.get("via", "paper")
    if not hn or not types or any(t not in CONSENT_TYPES for t in types) or status not in ("given", "withdrawn"):
        return jsonify({"error": "hn/types/status ไม่ถูกต้อง"}), 400
    who = g.get("hd_username") or str(g.get("hd_user_id") or "")
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute(CREATE_SQL)
            ids = [record(cur, hn, t, status, via, who, data.get("note") or "") for t in types]
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action=f"consent.{status}", resource_type="consent", resource_id=ids[0],
               new_values={"hn": hn, "types": types, "via": via}, ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "ids": ids})


@hd_bp.route("/consents/form.pdf", methods=["GET"])
@require_role("physician", "nurse", "admin")
def consents_form_pdf():
    import os
    import psycopg2
    from flask import Response
    from .pdpa import consent_form_pdf
    hn = request.args.get("hn", "")
    name = ""
    if hn:
        db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT patient_name FROM hd_patient_mapping WHERE UPPER(hn) = %s", (hn.upper(),))
                r = cur.fetchone()
                name = r[0] if r else ""
        finally:
            conn.close()
    pdf = consent_form_pdf(get_setting_value("clinic_name", "") or "คลินิกระนอง รักษ์ไต", name, hn)
    return Response(pdf, mimetype="application/pdf", headers={"Content-Disposition": _content_disposition(f"consent_{hn or 'blank'}.pdf")})


def patient_withdraw_consent(hn, via="line"):
    """Called from the LINE webhook when a linked patient types ถอนความยินยอม."""
    import os
    import psycopg2
    from .pdpa import CREATE_SQL, withdraw_all
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute(CREATE_SQL)
            withdraw_all(cur, hn, via)
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=None, action="consent.withdrawn", resource_type="consent", resource_id=None,
               new_values={"hn": hn, "types": ["line_messaging"], "via": via}, ip_address="")
    try:
        push_nurse_group(f"ℹ️ ผู้ป่วย HN {hn} ถอนความยินยอมรับข้อความ LINE (PDPA) — ระบบหยุดส่งสรุป/แจ้งเตือนให้แล้ว", fallback_recipients=True)
    except Exception:
        pass


# ── Go-Live R1: nightly full DB backup (GCS + Drive) + verify + weekly restore test ──

def run_db_backup(trigger="scheduled", restore_test=False, send_line=True):
    import os
    import psycopg2
    from flask import current_app
    from . import db_backup as dbb
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return {"error": "no database"}
    # 25 Nov 2026: the whole archive used to live in RAM (dump → bytes → verify → upload), and the
    # 23:00 run tipped a long-running 512 MB worker into OOM (Instance failed 23:02). The archive now
    # streams to a temp file on disk; GCS uploads from the file; only Drive / restore-test (which
    # need bytes) read the compressed archive back, and the spool is dropped right after.
    import gc
    import tempfile
    spool = tempfile.TemporaryFile()
    conn = psycopg2.connect(db_url, connect_timeout=10)
    try:
        _, man = dbb.dump(conn, app_version=(os.environ.get("RENDER_GIT_COMMIT") or "")[:7], out=spool)
        restore = None
        if restore_test:
            try:
                restore = dbb.restore_to_schema(conn, spool)
                dbb.drop_restore_schema(conn, restore["schema"])
            except Exception as e:
                conn.rollback()
                restore = {"ok": False, "error": str(e)[:120], "restored": {}}
    finally:
        conn.close()
    verify_ok, problems = dbb.verify(spool)
    name = dbb.archive_name()
    now = datetime.now(timezone.utc) + timedelta(hours=7)
    gcs_path = ""
    try:
        bucket = getattr(current_app.config.get("STORAGE_OBJ"), "_bucket", None)
        if bucket is not None:
            gcs_path = f"{dbb.GCS_PREFIX}/{now.year}/{now.month:02d}/{name}"
            spool.seek(0)
            bucket.blob(gcs_path).upload_from_file(spool, content_type="application/gzip", rewind=True)
    except Exception as e:
        logger.error("db backup gcs: %s", e)
        gcs_path = ""
    drive_ok = False
    drive_err = ""
    try:
        from .daily_records import drive_upload_fn
        up = drive_upload_fn()
        if up:
            spool.seek(0)
            blob = spool.read()          # compressed archive only, and only when Drive is on
            up(f"{dbb.DRIVE_DIR}/{now.year}/{now.month:02d}/{name}", blob, "application/gzip")
            del blob
            drive_ok = True
        else:
            drive_err = "ไม่ได้เปิดใช้ Google Drive"
    except Exception as e:
        drive_err = str(e)[:120]
        logger.warning("db backup drive: %s", drive_err)
    try:
        spool.close()
    except Exception:
        pass
    gc.collect()
    status = {"name": name, "gcs": gcs_path, "drive": drive_ok, "drive_error": drive_err, "verify": verify_ok, "problems": problems,
              "tables": man.get("table_count"), "rows": man.get("row_total"), "bytes": man.get("archive_bytes"),
              "restore": {k: v for k, v in (restore or {}).items() if k != "restored"} if restore else None,
              "at": man["created_at"], "trigger": trigger}
    try:
        _set_setting("last_db_backup", json.dumps(status, ensure_ascii=False, default=str))
    except Exception:
        pass
    log_action(user_id=None, action="db.backup", resource_type="backup", resource_id=None,
               new_values={k: v for k, v in status.items() if k != "problems"}, ip_address="")
    if send_line:
        ok_all = bool(gcs_path) and verify_ok and (restore is None or restore.get("ok"))
        msg = dbb.line_text(man, gcs_path, drive_ok, verify_ok, problems, restore)
        if drive_err:
            msg += f"\nℹ️ Drive: {drive_err}"
        if not ok_all:
            msg = "🚨 สำรองฐานข้อมูลมีปัญหา\n" + msg
        push_fn = current_app.config.get("LINE_PUSH_FN")
        ids = get_setting_value("alert_recipients", "") or get_setting_value("physician_line_id", "")
        # quiet success: only on Monday (weekly restore test) or on any problem
        if not ok_all or restore_test or trigger == "manual":
            from . import ops_status as ops
            import contextlib
            with (ops.critical() if not ok_all else contextlib.nullcontext()):
                for uid in [r.strip() for r in ids.split(",") if r.strip()]:
                    try:
                        push_fn and push_fn(uid, msg)
                    except Exception as e:
                        logger.warning("db backup push: %s", e)
    return status


@hd_bp.route("/ops/backup/run", methods=["POST"])
@require_role("physician", "admin")
def ops_backup_run():
    data = request.get_json(silent=True) or {}
    try:
        st = run_db_backup(trigger="manual", restore_test=bool(data.get("restore_test")), send_line=True)
        return jsonify(st), (200 if st.get("gcs") else 500)
    except Exception as e:
        logger.error("backup run: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/ops/tv-link", methods=["GET", "POST"])
@require_role("physician", "admin")
def ops_tv_link():
    """📺 ลิงก์สำหรับจอ TV: token อ่านอย่างเดียว (role=display) อายุ 90 วัน ใช้ได้เฉพาะ TV Mode
    POST สร้างลิงก์ใหม่ (?revoke=1 ยกเลิกลิงก์เก่าทั้งหมดก่อน) · GET ดูสถานะ"""
    import os
    from .auth import create_token
    gen = int(get_setting_value("tv_link_generation", "1") or 1)
    base = (os.environ.get("RENDER_EXTERNAL_URL") or request.url_root.rstrip("/")).rstrip("/")
    if request.method == "GET":
        return jsonify({"generation": gen, "issued_at": get_setting_value("tv_link_issued_at", ""), "days": 90})
    if request.args.get("revoke") == "1":
        gen += 1
        _set_setting("tv_link_generation", str(gen))
    name = (request.get_json(silent=True) or {}).get("name") or "TV"
    import jwt as pyjwt
    from .config import HdConfig
    payload = {"user_id": g.get("hd_user_id"), "username": f"display:{name}"[:50], "role": "display", "gen": gen,
               "exp": datetime.now(timezone.utc) + timedelta(days=90), "iat": datetime.now(timezone.utc)}
    token = pyjwt.encode(payload, HdConfig.JWT_SECRET, algorithm=HdConfig.JWT_ALGORITHM) if pyjwt else create_token(g.get("hd_user_id"), f"display:{name}", "display", 90 * 24 * 60)
    url = f"{base}/hd/tv?token={token}"
    now = (datetime.now(timezone.utc) + timedelta(hours=7)).isoformat(timespec="minutes")
    _set_setting("tv_link_issued_at", now)
    qr = None
    try:
        import io
        import segno
        buf = io.BytesIO()
        segno.make(url, error="m").save(buf, kind="png", scale=6, border=2)
        import base64
        qr = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:
        pass
    log_action(user_id=g.get("hd_user_id"), action="ops.tv_link", resource_type="ops", resource_id=None,
               new_values={"generation": gen, "name": name, "revoked_previous": request.args.get("revoke") == "1"},
               ip_address=request.remote_addr or "")
    return jsonify({"url": url, "qr": qr, "generation": gen, "expires_days": 90, "issued_at": now})


@hd_bp.route("/ops/status", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def ops_status_api():
    """กระดานสถานะงานอัตโนมัติ + LINE (ops watchdog)."""
    import os
    from . import ops_status as ops
    try:
        ops.set_reserve(int(get_setting_value("line_quota_reserve", "") or ops.QUOTA_RESERVE_DEFAULT))
    except Exception:
        pass
    if request.args.get("refresh_quota"):
        ops.check_line_quota(os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "").strip())
    # 🛡 26 พ.ย. 2569: ตรวจค่าตั้งค่าสำคัญสดทุกครั้งที่เปิดกระดาน (3 query เล็ก ๆ)
    try:
        from . import settings_guard as sg
        ops.set_config_problems(sg.check_all(lambda k: get_setting_value(k, "")))
    except Exception as e:
        logger.info("settings guard: %s", e)
    s = ops.snapshot()
    s["text"] = ops.line_text(s)
    return jsonify(s)


def _registry_sync_mode():
    from .registry_sync import MODES
    m = str(get_setting_value("registry_sync", "shadow") or "shadow").strip().lower()
    return m if m in MODES else "shadow"


def run_registry_sync(mode=None):
    """👥 ระยะ 1 ข้อ 1 (2 ธ.ค. 2569): ทะเบียน HD (ตัวหลัก) → ทะเบียนเอกสาร LINE
    shadow (ค่าเริ่ม) = เทียบ + บันทึกรายงาน ไม่เขียน · on = เพิ่ม/แก้ชื่อ/HN รพ. ตาม HD (ไม่ลบ ไม่เปลี่ยนรูปแบบ HN) · off = ไม่ทำ"""
    import os
    import psycopg2
    from flask import current_app
    from . import registry_sync as rs
    mode = mode or _registry_sync_mode()
    if mode == "off":
        return {"mode": "off"}
    master = current_app.config.get("MASTER_REGISTRY")
    if master is None:
        return {"error": "no master registry"}
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return {"error": "no database"}
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        rep = rs.run(conn, master, mode=mode,
                     save_report=lambda k, v: _set_setting(k, v, None, "👥 รายงานทะเบียน HD↔LINE ล่าสุด (อัตโนมัติ)"))
    finally:
        conn.close()
    c = rep.get("counts") or {}
    return {"mode": rep.get("mode"), "applied": rep.get("applied"), "error": rep.get("error"),
            **{k: c.get(k) for k in ("add", "name", "hospital_hn", "hn_fill", "hn_format", "only_line", "inactive")}}


def _registry_report():
    import json as _json
    try:
        return _json.loads(get_setting_value("registry_sync_last", "") or "{}")
    except Exception:
        return {}


@hd_bp.route("/link-health", methods=["GET"])
@require_role("physician", "admin")
def link_health_api():
    """🔗 ระยะ 1 ข้อ 4: สุขภาพการเชื่อม LINE ↔ HD — อ่านอย่างเดียว ?days=30"""
    import os
    from flask import current_app
    from . import link_health as lh, ops_status as ops
    days = min(max(_safe_int(request.args.get("days")) or 30, 1), 90)
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no database"}), 500
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            rep = lh.build(conn, doc_index=current_app.config.get("DOC_INDEX"), ops_snap=ops.snapshot(),
                           registry_report=_registry_report(), registry_mode=_registry_sync_mode(), days=days)
        finally:
            conn.close()
        return jsonify(rep)
    except Exception as e:
        logger.warning("link health: %s", type(e).__name__)
        return jsonify({"error": "โหลดไม่สำเร็จ"}), 500


@hd_bp.route("/link-health/registry", methods=["POST"])
@require_role("physician", "admin")
def link_health_registry():
    """👥 ตั้งโหมดทะเบียน (off/shadow/on) และ/หรือ "รันเดี๋ยวนี้" — บันทึก audit"""
    from . import registry_sync as rs
    data = request.get_json(silent=True) or {}
    mode = str(data.get("mode") or "").strip().lower()
    uid = g.get("hd_user_id")
    if mode:
        if mode not in rs.MODES:
            return jsonify({"error": "mode ต้องเป็น off/shadow/on"}), 400
        old = _registry_sync_mode()
        _set_setting("registry_sync", mode, uid, "👥 ทะเบียนเดียว HD → LINE: off/shadow/on")
        try:
            log_action(user_id=uid, action="registry_sync.mode", resource_type="settings",
                       old_values={"mode": old}, new_values={"mode": mode})
        except Exception:
            pass
    out = {"mode": _registry_sync_mode()}
    if data.get("run_now"):
        try:
            out["result"] = run_registry_sync()
        except Exception as e:
            logger.warning("registry run now: %s", type(e).__name__)
            return jsonify({"error": "รันไม่สำเร็จ", **out}), 500
    out["report"] = _registry_report()
    return jsonify(out)


def run_order_reminders():
    """✍️ ระยะ 2 ข้อ 5: คำสั่งแพทย์ยังไม่มีผู้รับ 30/60 นาที → เตือนกลุ่ม (+แพทย์ 1:1 ครั้งที่ 2) · สวิตช์ปิด = ไม่ทำ"""
    from flask import current_app
    from . import order_ack as oa
    _ord_on, _ck_on = oa.enabled(get_setting_value), oa.checkin_enabled(get_setting_value)
    if not _ord_on and not _ck_on:
        return {"off": True}
    push_fn = current_app.config.get("LINE_PUSH_FN")

    def _phys(msg):
        pid = (get_setting_value("physician_line_id", "") or get_setting_value("alert_recipients", "") or "").split(",")[0].strip()
        if push_fn and pid:
            push_fn(pid, msg)
    conn = _hd_conn()
    try:
        out = oa.run_reminders(conn, lambda m: push_nurse_group(m, fallback_recipients=False), _phys) if _ord_on else {"off": True}
        if _ck_on:   # 4 ธ.ค. 2569: อาการ/แจ้งไม่มา จากเช็คอิน — เตือนรวมข้อความเดียว · งดเตือน 22:00–06:00
            try:
                out = dict(out, checkin=oa.run_checkin_reminders(conn, lambda m: push_nurse_group(m, fallback_recipients=False), _phys))
            except Exception as _e:  # noqa: BLE001
                try:
                    conn.rollback()
                except Exception:
                    pass
                logger.warning("checkin reminders: %s", type(_e).__name__)
        return out
    finally:
        conn.close()


def _checkin_digest_text():
    from . import checkin_digest as cd
    conn = _hd_conn()
    try:
        d = cd.collect(conn, _thai_today())
    finally:
        conn.close()
    return cd.text(d, _w3_base_url()), len(d["roster"])


def run_checkin_digest():
    """📋 4 ธ.ค. 2569: สรุปค่ำเช็คอินก่อนฟอกพรุ่งนี้ → กลุ่มพยาบาล 1 ฉบับ (scheduler 20:30 · ⚙️ checkin_evening_digest)"""
    from . import checkin_digest as cd
    if not cd.enabled(get_setting_value):
        return {"off": True}
    txt, n = _checkin_digest_text()
    if not txt:
        return {"sent": False, "roster": n}
    r = push_nurse_group(txt, fallback_recipients=False) or {}
    return {"sent": bool(r.get("sent")), "roster": n, "error": r.get("error")}


@hd_bp.route("/checkins/board", methods=["GET"])
@require_role("physician", "nurse", "admin")
def checkin_board_api():
    """📋 คำตอบเช็คอินก่อนฟอกของทุกคนในวันที่เลือก (day=today|tomorrow) — อ่านอย่างเดียว"""
    from . import checkin_board as cb
    which = "tomorrow" if (request.args.get("day") or "").strip().lower() == "tomorrow" else "today"
    day = _thai_today() + timedelta(days=1 if which == "tomorrow" else 0)
    try:
        conn = _hd_conn()
        try:
            rows = cb.collect(conn, day)
        finally:
            conn.close()
    except Exception as e:
        logger.warning("checkin board: %s", type(e).__name__)
        return jsonify({"error": "โหลดข้อมูลเช็คอินไม่สำเร็จ"}), 500
    # สถานะผูก LINE ถามทีละคน (ช้า) → ทำเฉพาะเมื่อหน้าเว็บขอรอบสอง (?linked=1) · จำ 15 นาที · จำกัด 6 วิ/คำขอ
    with_linked = (request.args.get("linked") or "") == "1"
    if with_linked:
        try:
            cb.apply_linked(rows, cb.linked_map([r["hn"] for r in rows if not r["answered"] and not r["attend"]], _resolve_patient_line_id))
        except Exception as e:  # noqa: BLE001
            logger.info("checkin board linked: %s", type(e).__name__)
    return jsonify({"day": which, "date": day.isoformat(), "rows": rows, "summary": cb.summarize(rows), "linked": with_linked,
                    "note": "น้ำหนักบ้านเป็นค่าอ้างอิงเท่านั้น ไม่ใช้คำนวณ UF"})


# ── 🪪 เลขบัตรประชาชน + สิทธิ์การรักษา (5 ธ.ค. 2569 · แพทย์อนุมัติ) — ตารางแยก hd_patient_identity ──
#    ⚙️ patient_identity_fields ค่าเริ่มต้นปิด · เลขบัตร: รายการรวม = ปิดหลัก · เลขเต็มเฉพาะแพทย์/แอดมิน + audit · ไม่เข้า log/LINE
def _pid_run(fn, write=False):
    from . import patient_identity as pi
    if not pi.enabled(get_setting_value):
        return jsonify({"on": False, "error": "ปิดใช้งาน — เปิดได้ที่ ⚙️ ตั้งค่า"}), 404
    try:
        conn = _hd_conn()
        try:
            with conn.cursor() as cur:
                out = fn(cur, pi)
            if write:
                conn.commit()
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("patient identity: %s", type(e).__name__)
        return jsonify({"error": "ทำรายการไม่สำเร็จ ลองใหม่อีกครั้ง"}), 500
    if isinstance(out, tuple):
        return jsonify(out[0]), out[1]
    return jsonify(out)


@hd_bp.route("/patients/identity", methods=["GET"])
@require_role("physician", "nurse", "admin")
def patients_identity_map():
    """สิทธิ์การรักษา + เลขบัตรแบบปิดหลัก ของทุกคน (ไม่มีเลขเต็ม)"""
    from . import patient_identity as _pi
    if not _pi.enabled(get_setting_value):
        return jsonify({"on": False})          # ปิด = หน้าทะเบียนทำงานเหมือนเดิม (ไม่ใช่ข้อผิดพลาด)
    return _pid_run(lambda cur, pi: {"on": True, "rows": pi.masked_map(cur), "schemes": pi.SCHEMES, "id_types": pi.ID_TYPES})


@hd_bp.route("/patients/hn/<hn>/identity", methods=["POST"])
@require_role("physician", "nurse", "admin")
def patients_identity_save(hn):
    body = request.get_json(silent=True) or {}
    who = g.get("hd_username") or str(g.get("hd_user_id") or "")
    done = {}

    def run(cur, pi):
        data, err = pi.clean(body)
        if err:
            return {"error": err}, 400
        pt = pi.patient_by_hn(cur, hn)
        if not pt:
            return {"error": "ไม่พบผู้ป่วยในทะเบียน HD"}, 404
        pi.upsert(cur, pt, data, who)
        done.update(pid=pt[0], fields=sorted(data.keys()))
        return {"ok": True}
    resp = _pid_run(run, write=True)
    try:
        if done:
            log_action(user_id=g.get("hd_user_id"), action="patient.identity_save", resource_type="patient", resource_id=done["pid"],
                       new_values={"fields": done["fields"]}, ip_address=request.remote_addr or "")   # ชื่อช่องเท่านั้น ไม่มีค่า
    except Exception:
        pass
    return resp


@hd_bp.route("/patients/hn/<hn>/identity/full", methods=["GET"])
@require_role("physician", "admin")
def patients_identity_full(hn):
    """เลขบัตรเต็มของผู้ป่วย 1 คน — แพทย์/แอดมิน เท่านั้น · บันทึก audit ทุกครั้ง (ไม่มีเลขใน audit)"""
    seen = {}

    def run(cur, pi):
        pt = pi.patient_by_hn(cur, hn)
        if not pt:
            return {"error": "ไม่พบผู้ป่วยในทะเบียน HD"}, 404
        nid, typ = pi.full_id(cur, pt[0])
        seen["pid"] = pt[0]
        return {"national_id": nid or "", "id_type": typ or ""}
    resp = _pid_run(run)
    try:
        if seen:
            log_action(user_id=g.get("hd_user_id"), action="patient.identity_view_full", resource_type="patient",
                       resource_id=seen["pid"], ip_address=request.remote_addr or "")
    except Exception:
        pass
    if not isinstance(resp, tuple):
        resp.headers["Cache-Control"] = "no-store"
    return resp


@hd_bp.route("/patients/identity/import", methods=["POST"])
@require_role("physician", "admin")
def patients_identity_import():
    """นำเข้าเลขบัตรจาก Excel (แพทย์/แอดมิน) · ?confirm=1 = บันทึก · ไม่ใส่ = ดูตัวอย่าง (ไม่เขียน)
    เติมเฉพาะคนที่ยังไม่มีเลข · ไม่เขียนทับ · คำตอบไม่มีเลขบัตร (มีเฉพาะจำนวน + HN ที่ต้องตรวจ)"""
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "ไม่มีไฟล์"}), 400
    data = f.read()
    if len(data) > 10 * 1024 * 1024:
        return jsonify({"error": "ไฟล์ใหญ่เกิน 10 MB"}), 400
    confirm = str(request.args.get("confirm") or "") == "1"
    who = g.get("hd_username") or str(g.get("hd_user_id") or "")
    done = {}

    def run(cur, pi):
        from . import lab_import as li
        try:
            parsed = pi.parse_id_sheets(li.read_sheets(f.filename, data))
        except Exception:
            return {"error": "อ่านไฟล์ไม่ได้ — รองรับเฉพาะ .xlsx"}, 400
        if parsed["errors"] and not parsed["ids"] and not parsed["bad"]:
            return {"error": "; ".join(parsed["errors"])}, 400
        plan = pi.plan_import(cur, parsed["ids"])
        saved = pi.apply_import(cur, plan, who) if confirm else None
        rep = pi.import_report(parsed, plan, saved)
        done.update(saved=saved, new=rep["new"], bad=len(parsed["bad"]), conflict=len(plan["conflict"]))
        return rep
    resp = _pid_run(run, write=confirm)
    try:
        if confirm and done.get("saved") is not None:
            log_action(user_id=g.get("hd_user_id"), action="patient.identity_import", resource_type="patient", resource_id=None,
                       new_values={"saved": done["saved"], "bad": done["bad"], "conflict": done["conflict"]},
                       ip_address=request.remote_addr or "")      # จำนวนเท่านั้น
    except Exception:
        pass
    return resp


# ── 🗂 ทะเบียนดูแลผู้ป่วย: วัคซีน · ติดเชื้อเส้นฟอก · รอปลูกถ่ายไต (5 ธ.ค. 2569 · แพทย์อนุมัติ) ──
#    สวิตช์ 3 ตัว ค่าเริ่มต้นปิด (ปิด = ทุก route ตอบ 404 "ปิดใช้งาน") · ไม่ส่ง LINE · ไม่ลบ (ซ่อนเท่านั้น)
def _reg_call(kind, fn, write=False):
    """เปิด connection → fn(cur) → jsonify · สวิตช์ปิด = 404 · ผิดพลาด = 500 (ไม่ใส่ข้อมูลผู้ป่วยใน log)"""
    from . import care_registers as cr
    if not cr.enabled(get_setting_value, cr.KIND_SWITCH[kind]):
        return jsonify({"error": "ปิดใช้งาน — เปิดได้ที่ ⚙️ ตั้งค่า"}), 404
    try:
        conn = _hd_conn()
        try:
            with conn.cursor() as cur:
                out = fn(cur, cr)
            if write:
                conn.commit()
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("care register %s: %s", kind, type(e).__name__)
        return jsonify({"error": "ทำรายการไม่สำเร็จ ลองใหม่อีกครั้ง"}), 500
    if isinstance(out, tuple):
        return jsonify(out[0]), out[1]
    return jsonify(out)


def _reg_add(kind, validator_name, action):
    """POST เพิ่มรายการ: ตรวจข้อมูล → หา HN ในทะเบียน HD → บันทึก + audit (ไม่มีชื่อ/HN ใน audit)"""
    body = request.get_json(silent=True) or {}
    who = g.get("hd_username") or str(g.get("hd_user_id") or "")

    def run(cur, cr):
        clean, err = getattr(cr, validator_name)(body, _thai_today())
        if err:
            return {"error": err}, 400
        pt = cr.patient_by_hn(cur, body.get("hn"))
        if not pt:
            return {"error": "ไม่พบ HN นี้ในทะเบียนผู้ป่วย HD"}, 404
        return {"ok": True, "id": cr.insert(cur, kind, pt, clean, who), "_pid": pt[0]}
    resp = _reg_call(kind, run, write=True)
    try:
        if not isinstance(resp, tuple):
            d = resp.get_json() or {}
            log_action(user_id=g.get("hd_user_id"), action=action, resource_type="patient", resource_id=d.get("_pid"),
                       ip_address=request.remote_addr or "")
    except Exception:
        pass
    return resp


@hd_bp.route("/registers/status", methods=["GET"])
@require_role("physician", "nurse", "admin")
def registers_status():
    from . import care_registers as cr
    return jsonify(cr.status(get_setting_value))


@hd_bp.route("/registers/vaccines", methods=["GET"])
@require_role("physician", "nurse", "admin")
def registers_vaccines():
    return _reg_call("vaccines", lambda cur, cr: cr.vaccine_board(cur, _thai_today()))


@hd_bp.route("/registers/vaccines", methods=["POST"])
@require_role("physician", "nurse", "admin")
def registers_vaccines_add():
    return _reg_add("vaccines", "validate_vaccine", "register.vaccine_add")


@hd_bp.route("/registers/infections", methods=["GET"])
@require_role("physician", "nurse", "admin")
def registers_infections():
    try:
        months = int(request.args.get("months") or 12)
    except ValueError:
        months = 12
    return _reg_call("infections", lambda cur, cr: cr.infection_board(cur, _thai_today(), months))


@hd_bp.route("/registers/infections", methods=["POST"])
@require_role("physician", "nurse", "admin")
def registers_infections_add():
    return _reg_add("infections", "validate_infection", "register.infection_add")


@hd_bp.route("/registers/catheters", methods=["POST"])
@require_role("physician", "nurse", "admin")
def registers_catheters_add():
    return _reg_add("catheters", "validate_catheter", "register.catheter_add")


@hd_bp.route("/registers/catheters/<int:row_id>/remove", methods=["POST"])
@require_role("physician", "nurse", "admin")
def registers_catheters_remove(row_id):
    body = request.get_json(silent=True) or {}

    def run(cur, cr):
        rd, err = cr.parse_removed(body, _thai_today())
        if err:
            return {"error": err}, 400
        if not cr.close_catheter(cur, row_id, rd, body.get("removal_reason")):
            return {"error": "บันทึกไม่ได้ — รายการนี้ถอดแล้ว หรือวันที่ถอดอยู่ก่อนวันที่ใส่"}, 400
        return {"ok": True}
    resp = _reg_call("catheters", run, write=True)
    try:
        if not isinstance(resp, tuple):
            log_action(user_id=g.get("hd_user_id"), action="register.catheter_remove", resource_type="register",
                       resource_id=row_id, ip_address=request.remote_addr or "")
    except Exception:
        pass
    return resp


@hd_bp.route("/registers/transplant", methods=["GET"])
@require_role("physician", "nurse", "admin")
def registers_transplant():
    return _reg_call("transplant", lambda cur, cr: cr.transplant_board(cur, _thai_today()))


@hd_bp.route("/registers/transplant", methods=["POST"])
@require_role("physician", "nurse", "admin")
def registers_transplant_add():
    return _reg_add("transplant", "validate_transplant", "register.transplant_set")


@hd_bp.route("/registers/<kind>/<int:row_id>/hide", methods=["POST"])
@require_role("physician", "admin")
def registers_hide(kind, row_id):
    """ซ่อนรายการที่กรอกผิด (ไม่ลบ) — แพทย์/แอดมิน"""
    from . import care_registers as _cr
    if kind not in _cr.TABLES:
        return jsonify({"error": "ไม่พบทะเบียน"}), 404
    who = g.get("hd_username") or str(g.get("hd_user_id") or "")

    def run(cur, cr):
        if not cr.hide(cur, kind, row_id, who):
            return {"error": "ไม่พบรายการ หรือซ่อนไปแล้ว"}, 404
        return {"ok": True}
    resp = _reg_call(kind, run, write=True)
    try:
        if not isinstance(resp, tuple):
            log_action(user_id=g.get("hd_user_id"), action=f"register.{kind}_hide", resource_type="register",
                       resource_id=row_id, ip_address=request.remote_addr or "")
    except Exception:
        pass
    return resp


@hd_bp.route("/checkin-digest", methods=["GET"])
@require_role("physician", "nurse", "admin")
def checkin_digest_preview():
    """📋 ดูตัวอย่างสรุปค่ำ (ไม่ส่ง)"""
    from . import checkin_digest as cd
    try:
        txt, n = _checkin_digest_text()
    except Exception as e:
        logger.warning("checkin digest preview: %s", type(e).__name__)
        return jsonify({"error": "สร้างสรุปไม่สำเร็จ"}), 500
    return jsonify({"text": txt, "roster": n, "enabled": cd.enabled(get_setting_value)})


def _nurse_brief_text():
    from . import nurse_brief as nb, attendance as _att, order_ack as _oa
    conn = _hd_conn()
    try:
        d = nb.collect(conn, _thai_today(), _home_weight_cfg(), attendance_on=_att.enabled(get_setting_value),
                       orders_on=_oa.enabled(get_setting_value) or _oa.checkin_enabled(get_setting_value))
    finally:
        conn.close()
    return nb.text(d, _w3_base_url()), len(d["roster"])


def run_nurse_brief():
    """🌅 ระยะ 2 ข้อ 8: สรุปเช้าเข้ากลุ่มพยาบาล (scheduler · ⚙️ nurse_morning_brief)"""
    from . import nurse_brief as nb
    if not nb.enabled(get_setting_value):
        return {"off": True}
    txt, n = _nurse_brief_text()
    if not txt:
        return {"sent": False, "roster": 0}
    r = push_nurse_group(txt, fallback_recipients=False) or {}
    return {"sent": bool(r.get("sent")), "roster": n, "error": r.get("error")}


@hd_bp.route("/nurse-brief", methods=["GET"])
@require_role("physician", "nurse", "admin")
def nurse_brief_preview():
    """🌅 ดูตัวอย่างสรุปเช้า (ไม่ส่ง)"""
    from . import nurse_brief as nb
    try:
        txt, n = _nurse_brief_text()
    except Exception as e:
        logger.warning("nurse brief preview: %s", type(e).__name__)
        return jsonify({"error": "สร้างสรุปไม่สำเร็จ"}), 500
    return jsonify({"text": txt, "roster": n, "enabled": nb.enabled(get_setting_value), "hour": nb.brief_hour(get_setting_value)})


@hd_bp.route("/nurse-brief/send", methods=["POST"])
@require_role("physician", "admin")
def nurse_brief_send():
    """🌅 ส่งสรุปเช้าเข้ากลุ่มเดี๋ยวนี้ (ทดสอบ/ส่งซ้ำ) — ไม่ขึ้นกับสวิตช์"""
    txt, n = _nurse_brief_text()
    if not txt:
        return jsonify({"sent": False, "roster": 0, "error": "ไม่มีผู้ป่วยนัดวันนี้"}), 400
    r = push_nurse_group(txt, fallback_recipients=False) or {}
    log_action(user_id=g.get("hd_user_id"), action="nurse_brief.send", resource_type="nurse_brief",
               ip_address=request.remote_addr or "")
    return jsonify({"sent": bool(r.get("sent")), "roster": n, "error": r.get("error")})


@hd_bp.route("/orders", methods=["GET"])
@require_role("physician", "nurse", "admin")
def orders_list():
    """✍️ คำสั่งแพทย์วันนี้ + สถานะตอบรับ ?days=1..7"""
    from . import order_ack as oa
    days = min(max(_safe_int(request.args.get("days")) or 1, 1), 7)
    try:
        conn = _hd_conn()
        try:
            items = oa.listing(conn, days=days)
        finally:
            conn.close()
    except Exception as e:
        logger.warning("orders list: %s", type(e).__name__)
        return jsonify({"items": [], "enabled": oa.enabled(get_setting_value), "error": "โหลดไม่สำเร็จ"}), 500
    return jsonify({"items": items, "enabled": oa.enabled(get_setting_value),
                    "pending": sum(1 for x in items if x["relayed"] and not x["ack_at"])})


@hd_bp.route("/orders/<int:oid>/ack", methods=["POST"])
@require_role("physician", "nurse", "admin")
def orders_ack(oid):
    from . import order_ack as oa
    who = (g.get("hd_username") or str(g.get("hd_user_id") or "")) + " (HD)"
    conn = _hd_conn()
    try:
        ok = oa.ack_web(conn, oid, who)
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="order.ack", resource_type="order", resource_id=oid,
               ip_address=request.remote_addr or "")
    return jsonify({"ok": ok, "code": f"C{oid}"}) if ok else (jsonify({"error": "ไม่พบ หรือมีผู้รับแล้ว"}), 409)


@hd_bp.route("/ops/status/test-line", methods=["POST"])
@require_role("physician", "admin")
def ops_status_test_line():
    """ส่งข้อความทดสอบถึง alert_recipients แล้วรายงานผลจริงจาก LINE API."""
    from flask import current_app
    push_fn = current_app.config.get("LINE_PUSH_FN")
    ids = [r.strip() for r in (get_setting_value("alert_recipients", "") or get_setting_value("physician_line_id", "")).split(",") if r.strip()]
    if not push_fn or not ids:
        return jsonify({"ok": False, "error": "LINE ไม่พร้อม หรือยังไม่ตั้ง alert_recipients"}), 400
    from . import ops_status as ops
    now = (datetime.now(timezone.utc) + timedelta(hours=7)).strftime("%d/%m %H:%M")
    with ops.critical():
        sent = sum(1 for u in ids if push_fn(u, f"📨 ทดสอบระบบแจ้งเตือน {now} — ถ้าได้รับข้อความนี้ แสดงว่า LINE ส่งได้ปกติ"))
    snap = ops.snapshot()
    log_action(user_id=g.get("hd_user_id"), action="ops.test_line", resource_type="ops", resource_id=None,
               new_values={"sent": sent, "recipients": len(ids)}, ip_address=request.remote_addr or "")
    return jsonify({"ok": sent > 0, "sent": sent, "recipients": len(ids), "line_last_error": snap["line"].get("last_error")})


@hd_bp.route("/ops/backup/status", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def ops_backup_status():
    import os
    from flask import current_app
    raw = get_setting_value("last_db_backup", "")
    try:
        last = json.loads(raw) if raw else None
    except Exception:
        last = None
    recent = []
    try:
        bucket = getattr(current_app.config.get("STORAGE_OBJ"), "_bucket", None)
        if bucket is not None:
            from . import db_backup as dbb
            blobs = sorted(bucket.list_blobs(prefix=dbb.GCS_PREFIX + "/"), key=lambda b: b.name)[-14:]
            recent = [{"name": b.name.split("/")[-1], "bytes": b.size, "updated": b.updated.isoformat() if b.updated else None} for b in blobs]
    except Exception as e:
        logger.info("backup list: %s", e)
    return jsonify({"last": last, "recent": recent[::-1]})


# ── B11: CI / deploy status → physician LINE ──────────────

@hd_bp.route("/ops/ci-status", methods=["POST"])
def ops_ci_status():
    """GitHub Actions posts here when CI fails (shared secret CI_NOTIFY_TOKEN).
    Without it Render silently skips the deploy and nobody notices."""
    import hmac
    import os
    from flask import current_app
    expected = os.environ.get("CI_NOTIFY_TOKEN", "").strip()
    got = (request.headers.get("X-CI-Token") or "").strip()
    if not expected or not got or not hmac.compare_digest(expected, got):
        return jsonify({"error": "unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    sha = str(data.get("sha", ""))[:7]
    msg = (f"❌ CI ล้ม — Render จะไม่ deploy commit นี้\n"
           f"commit {sha} ({data.get('branch', '')}): {str(data.get('message', ''))[:120]}\n"
           f"job ที่ล้ม: {data.get('failed_jobs') or '-'}\n"
           f"{data.get('run_url', '')}\n"
           f"production ยังเป็นเวอร์ชันก่อนหน้า — ต้องแก้แล้ว push ใหม่")
    push_fn = current_app.config.get("LINE_PUSH_FN")
    ids = get_setting_value("alert_recipients", "") or get_setting_value("physician_line_id", "")
    sent = 0
    for uid in [r.strip() for r in ids.split(",") if r.strip()]:
        try:
            if push_fn and push_fn(uid, msg) is not False:
                sent += 1
        except Exception as e:
            logger.warning("ci-status push: %s", e)
    log_action(user_id=None, action="ops.ci_failed", resource_type="ops",
               new_values={"sha": sha, "failed_jobs": data.get("failed_jobs")}, ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "sent": sent})


def announce_deploy_once():
    """After boot: tell the physician which commit is live (once per commit,
    GCS marker so several workers / restarts do not repeat it)."""
    import os
    from flask import current_app
    sha = (os.environ.get("RENDER_GIT_COMMIT") or "").strip()
    if not sha:
        return False
    from . import _claim_once
    from datetime import date as _d
    # 25 พ.ย. 2569: ครั้งเดียวต่อ commit (เดิมผูกกับวันที่ UTC → รีสตาร์ทข้ามเที่ยงคืน UTC = 07:00 ไทย ส่งซ้ำ
    # ทำให้เข้าใจผิดว่ามี deploy ใหม่) · marker: _markers/hd_deploy_<sha>_2000-01-01.json
    if not _claim_once(current_app, f"deploy_{sha[:7]}", _d(2000, 1, 1)):
        return False
    # 4 ธ.ค. 2569 (ข้อ 5): จำทุก deploy · ⚙️ deploy_notify_mode = daily → ไม่ส่งรายครั้ง (รวมเป็นบรรทัดเดียวใน Morning Brief)
    try:
        from . import ops_digest as _od
        _set_setting("deploy_log", _od.record_deploy(_get_setting_raw("deploy_log", ""), sha))
        if _od.deploy_mode(get_setting_value) == "daily":
            return False
    except Exception as _e:  # noqa: BLE001
        logger.warning("deploy log: %s", type(_e).__name__)
    push_fn = current_app.config.get("LINE_PUSH_FN")
    ids = get_setting_value("alert_recipients", "") or get_setting_value("physician_line_id", "")
    msg = (f"🚀 Deploy สำเร็จ — production เป็นเวอร์ชัน {sha[:7]} แล้ว\n"
           f"{(os.environ.get('RENDER_EXTERNAL_URL') or 'https://ranong-raktai-ai-cloud.onrender.com')}/hd/dashboard")
    n = 0
    for uid in [r.strip() for r in ids.split(",") if r.strip()]:
        try:
            if push_fn and push_fn(uid, msg) is not False:
                n += 1
        except Exception as e:
            logger.warning("deploy announce: %s", e)
    return n > 0


# ── B6: Lab results → bed card ─────────────────────────────

def run_med_photo_sync():
    """รูปยาจาก LINE (หมวด rx/medication) → AI อ่าน → ร่างยารอแพทย์ยืนยัน + แจ้งกลุ่ม."""
    import os
    import psycopg2
    from flask import current_app
    from .medications import sync_med_photos
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return {"error": "no database"}
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        def _push(msg):
            return push_nurse_group(msg)
        st = sync_med_photos(conn, current_app.config.get("STORAGE_OBJ"),
                             current_app.config.get("DOC_INDEX"), push_fn=_push)
        # 30 พ.ย. 2569 (อนุมัติ ก): ใบยาที่รอบรูปยาข้าม (เก่ากว่า 3 วัน / PDF / ก่อนเปิดขั้น 3) → อ่านซ้ำด้วย Med Sheet Reader เมื่อเปิด med_sheet_ai
        try:
            from .med_rescue import rescue_unread_rx
            rs = rescue_unread_rx(conn, current_app.config.get("STORAGE_OBJ"), current_app.config.get("DOC_INDEX"),
                                  max_docs=2, push_fn=_push, base_url=_w3_base_url())   # 2 ใบ/รอบ (อ่าน 2 รอบ ≤3 หน้า) ให้จบใน timeout 300 วิ ของ run_guarded
            if rs.get("read") or rs.get("no_values") or rs.get("waiting") or rs.get("superseded"):
                st["rescue"] = rs
        except Exception as _re:
            try:
                conn.rollback()
            except Exception:
                pass
            logger.info("med rescue: %s", type(_re).__name__)
        return st
    finally:
        conn.close()


@hd_bp.route("/sessions/<int:sid>/uf-goal", methods=["PUT"])
@require_role("physician", "nurse", "admin")
def update_session_uf_goal(sid):
    """แก้เป้า UF กลางรอบ (22 พ.ย. 2569) — รับ 0 ได้ (ไม่ดึงน้ำ). audit ครบ."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    data = request.get_json(silent=True) or {}
    try:
        n = int(round(float(data.get("uf_goal"))))
    except (TypeError, ValueError):
        return jsonify({"error": "ค่าเป้า UF ไม่ถูกต้อง"}), 400
    if n < 0 or n > 8000:
        return jsonify({"error": "เป้า UF ต้องอยู่ระหว่าง 0–8000 mL"}), 400
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT uf_goal FROM hd_sessions WHERE id = %s", (sid,))
            row = cur.fetchone()
            if not row:
                conn.close()
                return jsonify({"error": "ไม่พบรอบฟอก"}), 404
            old = float(row[0]) if row[0] is not None else None
            cur.execute("UPDATE hd_sessions SET uf_goal = %s WHERE id = %s", (n, sid))
        conn.commit()
        conn.close()
        log_action(user_id=g.get("hd_user_id"), action="session.uf_goal", resource_type="session",
                   resource_id=sid, old_values={"uf_goal": old}, new_values={"uf_goal": n},
                   ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "uf_goal": n})
    except Exception as e:
        logger.error("uf-goal update: %s", e)
        return jsonify({"error": str(e)}), 500


# ═══════════════════════════════════════════════════════════════════════════
# 📁 แฟ้มเอกสารผู้ป่วย — จัดการใบผิดคน/ใบซ้ำ (22 พ.ย. 2569, แพทย์อนุมัติ)
# ═══════════════════════════════════════════════════════════════════════════

@hd_web.route("/patient-docs")
def patient_docs_page():
    """หน้า UI แฟ้มเอกสารผู้ป่วย (?hn=... เปิดโหลดทันที)."""
    return render_template("hd_patient_docs.html",
                           hn=(request.args.get("hn") or "").strip())


@hd_bp.route("/patients/<hn>/documents", methods=["GET"])
@require_role("physician", "nurse", "admin")
def patient_documents_list(hn):
    """เอกสารทุกใบของ HN จากดัชนีเอกสารกลาง + ธงสงสัยซ้ำ."""
    from flask import current_app
    di = current_app.config.get("DOC_INDEX")
    if di is None:
        return jsonify({"error": "ระบบเอกสารยังไม่พร้อม"}), 503
    from .patient_docs import list_patient_docs
    docs = list_patient_docs(di, hn)
    name = None
    try:
        import os as _os
        import psycopg2 as _pg
        _db = _os.environ.get("HD_DATABASE_URL", "") or _os.environ.get("DATABASE_URL", "")
        c = _pg.connect(_db, connect_timeout=5)
        with c.cursor() as cur:
            cur.execute("SELECT patient_name FROM hd_patient_mapping WHERE hn = %s", (hn,))
            r = cur.fetchone()
            name = r[0] if r else None
        c.close()
    except Exception:
        pass
    return jsonify({"hn": hn, "patient_name": name, "documents": docs,
                    "dup_suspects": sum(1 for d in docs if d.get("dup_suspect"))})


@hd_bp.route("/documents/<ref>/image", methods=["GET"])
@require_role("physician", "nurse", "admin")
def document_image(ref):
    """รูปเอกสารตามรหัส 8 ตัว — ใช้กับ <img src=...?token=> (auth เดิมรองรับ)."""
    from flask import current_app, Response
    from .patient_docs import srv
    try:
        s = srv()
        doc, err = s._find_doc_by_prefix(ref)
    except Exception:
        doc, err = None, "ระบบเอกสารยังไม่พร้อม"
    if doc is None:
        return jsonify({"error": err}), 404
    storage = current_app.config.get("STORAGE_OBJ")
    path = doc.get("gcs_object_path") or ""
    raw = None
    if storage and path:
        try:
            raw = storage.get(path)
        except Exception:
            raw = None
    if not raw:
        return jsonify({"error": "อ่านไฟล์ไม่สำเร็จ"}), 404
    low = path.lower()
    mt = ("image/png" if low.endswith(".png")
          else "application/pdf" if low.endswith(".pdf") else "image/jpeg")
    return Response(raw, mimetype=mt, headers={"Cache-Control": "private, max-age=600"})


@hd_bp.route("/documents/<ref>/refile", methods=["POST"])
@require_role("physician", "admin")
def document_refile(ref):
    """↪️ ย้ายไป HN อื่น (ใบผิดคน) — เรียกฟังก์ชันเดียวกับคำสั่ง LINE 'ย้ายเอกสาร'."""
    import os
    from .patient_docs import srv, doc_hn, log_cleanup
    data = request.get_json(silent=True) or {}
    hn_to = (data.get("hn") or "").strip()
    new_cat = (data.get("category") or "").strip() or None
    if not hn_to:
        return jsonify({"error": "ต้องระบุ HN ปลายทาง"}), 400
    if new_cat and new_cat not in ("lab", "rx", "dialysis"):
        return jsonify({"error": "หมวดต้องเป็น lab / rx / dialysis"}), 400
    try:
        s = srv()
        doc, err = s._find_doc_by_prefix(ref)
        if doc is None:
            return jsonify({"error": err}), 404
        old_hn, old_cat = doc_hn(doc), doc.get("category", "")
        old_path = doc.get("gcs_object_path", "")
        actor = f"hd_user:{g.get('hd_user_id')}"
        r = s._move_document_to_patient(ref, hn_to, actor, new_cat=new_cat)
        if r.get("error"):
            return jsonify(r), 400
        db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
        log_cleanup(db_url, doc_id=(doc.get("document_id") or "")[:8], action="refile",
                    hn_from=old_hn, hn_to=hn_to, category_from=old_cat,
                    category_to=new_cat or old_cat, path_left=old_path,
                    reason=(data.get("reason") or "")[:300], user_id=g.get("hd_user_id"))
        return jsonify(r)
    except Exception as e:
        logger.error("doc refile: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/documents/<ref>/category", methods=["POST"])
@require_role("physician", "admin")
def document_change_category(ref):
    """🏷 เปลี่ยนหมวด (คนเดิม) — เรียกฟังก์ชันเดียวกับคำสั่ง LINE 'เปลี่ยนประเภท'."""
    import os
    from .patient_docs import srv, doc_hn, log_cleanup
    data = request.get_json(silent=True) or {}
    cat = (data.get("category") or "").strip()
    if cat not in ("lab", "rx", "dialysis"):
        return jsonify({"error": "หมวดต้องเป็น lab / rx / dialysis"}), 400
    try:
        s = srv()
        doc, err = s._find_doc_by_prefix(ref)
        if doc is None:
            return jsonify({"error": err}), 404
        old_hn, old_cat = doc_hn(doc), doc.get("category", "")
        old_path = doc.get("gcs_object_path", "")
        actor = f"hd_user:{g.get('hd_user_id')}"
        r = s._change_document_category(ref, cat, old_hn, actor)
        if r.get("error"):
            return jsonify(r), 400
        db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
        log_cleanup(db_url, doc_id=(doc.get("document_id") or "")[:8], action="category",
                    hn_from=old_hn, hn_to=old_hn, category_from=old_cat, category_to=cat,
                    path_left=old_path, reason="", user_id=g.get("hd_user_id"))
        return jsonify(r)
    except Exception as e:
        logger.error("doc category: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/documents/<ref>/unfile", methods=["POST"])
@require_role("physician", "admin")
def document_unfile(ref):
    """🚫 เอาออกจากแฟ้ม (ใบซ้ำ/ใบขยะ) → กองกลาง 'รอตรวจสอบ' — ไม่ลบจริง ย้อนกลับได้."""
    import os
    from .patient_docs import unfile_document
    data = request.get_json(silent=True) or {}
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        r = unfile_document(ref, data.get("reason") or "", f"hd_user:{g.get('hd_user_id')}", db_url)
        return (jsonify(r), 400) if r.get("error") else jsonify(r)
    except Exception as e:
        logger.error("doc unfile: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/documents/cleanup-report", methods=["GET"])
@require_role("physician", "nurse", "admin")
def documents_cleanup_report():
    """🧹 รายงานไฟล์ตกค้าง — สำเนาเก่าในคอม/Drive ไม่ถูกลบอัตโนมัติ ต้องลบมือ."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            from .patient_docs import CLEANUP_SQL
            cur.execute(CLEANUP_SQL)
            cur.execute("""SELECT doc_id, action, hn_from, hn_to, category_from,
                                  category_to, path_left, reason, created_at
                           FROM hd_doc_cleanup_log ORDER BY created_at DESC LIMIT 200""")
            rows = [{"doc8": r[0], "action": r[1], "hn_from": r[2], "hn_to": r[3],
                     "cat_from": r[4], "cat_to": r[5], "path_left": r[6],
                     "reason": r[7], "at": r[8].isoformat()[:16] if r[8] else None}
                    for r in cur.fetchall()]
        conn.close()
        return jsonify({"items": rows})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ═══════════════════════════════════════════════════════════════════════════
# 🗂 กล่องรอหมอ — รวมทุกอย่างที่รอยืนยันไว้ที่เดียว (22 พ.ย. 2569, แพทย์อนุมัติ)
#    ① ร่างยา (ai_draft/pending) ② ค่าแล็บ OCR รอยืนยัน ③ เอกสารกองกลางรอย้าย
# ═══════════════════════════════════════════════════════════════════════════

@hd_web.route("/pending-inbox")
def pending_inbox_page():
    """หน้า UI กล่องรอหมอ."""
    return render_template("hd_pending_inbox.html")


@hd_bp.route("/pending-inbox", methods=["GET"])
@require_role("physician", "nurse", "admin")
def pending_inbox():
    """ทุกรายการที่รอคนยืนยัน — ?counts=1 เอาเฉพาะตัวเลขไปทำ badge."""
    import os, psycopg2
    from flask import current_app
    counts_only = (request.args.get("counts") or "") == "1"
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    out = {"meds": [], "labs": [], "review_docs": [],
           "counts": {"med": 0, "lab": 0, "review": 0, "total": 0}}
    # ① + ② จากฐานข้อมูล
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        conn.autocommit = True
        with conn.cursor() as cur:
            # 28 พ.ย. 2569: รวมร่างยาที่ซ้ำกันก่อนแสดง (ยา+ขนาด+ความถี่เดียวกัน ของคนเดียวกัน) — กันกรณีใบเดิมถูกอ่าน 2 ทาง
            if not counts_only:
                try:
                    from .medications import dedup_pending_drafts as _ddp
                    _merged = _ddp(cur)
                    if _merged:
                        out["dedup_merged"] = _merged
                except Exception as _de:
                    logger.info("inbox dedup: %s", type(_de).__name__)
            cur.execute("""SELECT m.id, p.hn, p.patient_name, m.drug_name, m.dose,
                                  m.frequency, m.verify_status, m.source_doc, m.updated_at, m.source, m.notes
                           FROM hd_medication_orders m
                           JOIN hd_patient_mapping p ON p.id = m.patient_id
                           WHERE m.verify_status IN ('ai_draft', 'pending')
                           ORDER BY p.hn, m.id DESC LIMIT 300""")
            med_rows = cur.fetchall()
            out["counts"]["med"] = len(med_rows)
            if not counts_only:
                out["meds"] = [{"id": r[0], "hn": r[1], "name": r[2] or "",
                                "drug": r[3], "dose": r[4] or "", "freq": r[5] or "",
                                "status": r[6], "source_doc": r[7] or "",
                                "at": r[8].isoformat()[:16] if r[8] else None,
                                "source": r[9] or "", "notes": r[10] or "",
                                "flagged": _med_hard_flag(r[10]), "dup": "อาจซ้ำซ้อนกับรายการเดิม" in (r[10] or "")}
                               for r in med_rows]
            cur.execute("""SELECT d.id, d.hn, p.patient_name, d.specimen_date, d.delta_flags,
                                  d.hb, d.hct, d.k, d.na, d.ca, d.phos, d.doc_id,
                                  d.plt, d.hco3, d.hbsag, d.antihcv, d.antihiv
                           FROM hd_lab_docs d
                           LEFT JOIN hd_patient_mapping p ON p.id = d.patient_id
                           WHERE COALESCE(d.verified_status, 'pending') = 'pending'
                             AND COALESCE(d.specimen_date, d.doc_date) >= CURRENT_DATE - 180
                           ORDER BY d.specimen_date DESC NULLS LAST LIMIT 300""")
            lab_rows = cur.fetchall()
            out["counts"]["lab"] = len(lab_rows)
            if not counts_only:
                def _f(v):
                    return float(v) if v is not None else None
                out["labs"] = [{"id": r[0], "hn": r[1], "name": r[2] or "",
                                "date": r[3].isoformat() if r[3] else None,
                                "flags": r[4] or "", "hb": _f(r[5]), "hct": _f(r[6]),
                                "k": _f(r[7]), "na": _f(r[8]), "ca": _f(r[9]),
                                "phos": _f(r[10]), "doc8": (r[11] or "")[:8],
                                "plt": _f(r[12]), "hco3": _f(r[13]),
                                "sero": [s for s, v in (("HBsAg", r[14]), ("Anti-HCV", r[15]),
                                                        ("Anti-HIV", r[16])) if v == "positive"],
                                "has_values": any(x is not None for x in (r[5], r[6], r[7], r[8], r[9], r[10], r[12], r[13]))
                                              or any(v for v in (r[14], r[15], r[16]))}
                               for r in lab_rows]
        conn.close()
    except Exception as e:
        logger.warning("pending_inbox db: %s", e)
        out["db_error"] = str(e)
    # ③ เอกสารกองกลาง (06_AI_REVIEW) จากดัชนีเอกสารกลาง
    try:
        di = current_app.config.get("DOC_INDEX")
        if di is not None:
            di._ensure_fresh()
            rev = [d for d in list(di._docs) if (d.get("category") or "") == "review"]
            rev.sort(key=lambda d: (d.get("submitted_at") or d.get("received_at")
                                    or d.get("upload_date") or ""), reverse=True)
            out["counts"]["review"] = len(rev)
            if not counts_only:
                items = []
                for d in rev[:100]:
                    doc_id = d.get("document_id") or d.get("doc_id") or ""
                    path = d.get("gcs_object_path") or ""
                    low = path.lower()
                    items.append({"doc8": doc_id[:8],
                                  "date": (d.get("submitted_at") or d.get("received_at")
                                           or d.get("upload_date") or "")[:10],
                                  "filename": (d.get("original_filename") or path.rsplit("/", 1)[-1])[:60],
                                  "is_image": low.endswith((".jpg", ".jpeg", ".png"))})
                out["review_docs"] = items
    except Exception as e:
        logger.warning("pending_inbox review: %s", e)
    out["counts"]["total"] = out["counts"]["med"] + out["counts"]["lab"] + out["counts"]["review"]
    if counts_only:
        return jsonify({"counts": out["counts"]})
    return jsonify(out)


def _med_sheet_read_row(read_id):
    """hd_med_sheet_reads → (source_doc, result) ของผลอ่านใบยา · ไม่มี DB/ไม่พบ = (None, None)"""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url or not read_id:
        return None, None
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'hd_med_sheet_reads' AND column_name = 'source_doc'")
                has_src = bool(cur.fetchone())
                cur.execute(("SELECT source_doc, result FROM hd_med_sheet_reads WHERE read_id = %s" if has_src
                             else "SELECT NULL, result FROM hd_med_sheet_reads WHERE read_id = %s"), (read_id[:20],))
                r = cur.fetchone()
        finally:
            conn.close()
        if not r:
            return None, None
        res = r[1]
        if isinstance(res, str):
            import json as _json
            try:
                res = _json.loads(res)
            except Exception:
                res = None
        return r[0], res
    except Exception as e:
        logger.info("med sheet read row: %s", type(e).__name__)
        return None, None


def _doc_by_ref(di, ref):
    """document_id เต็ม หรือคำนำหน้า ≥ 6 ตัว (ไม่กำกวม) → doc · ไม่พบ = None"""
    ref = (ref or "").strip().lower()
    if not ref or not di:
        return None
    try:
        di._ensure_fresh()
    except Exception:
        pass
    docs = list(getattr(di, "_docs", []) or [])
    hit = next((d for d in docs if (d.get("document_id") or "").lower() == ref), None)
    if hit or len(ref) < 6:
        return hit
    m = [d for d in docs if (d.get("document_id") or "").lower().startswith(ref)]
    return m[0] if len(m) == 1 else None


def _brief_read(res):
    """ผลอ่านใบยา → รายการสั้น ๆ (ไม่มีชื่อผู้ป่วย) ไว้แสดงแทนรูปเมื่อไม่มีรูปต้นฉบับ"""
    if not isinstance(res, dict):
        return None
    items = []
    for it in (res.get("items") or [])[:40]:
        if not isinstance(it, dict):
            continue
        items.append(" ".join(str(it.get(k) or "").strip() for k in ("name", "strength", "sig_text", "sig_code", "qty") if it.get(k)).strip()[:160])
    return {"form": res.get("form"), "date": ((res.get("header") or {}).get("date") if isinstance(res.get("header"), dict) else None),
            "items": [x for x in items if x]}


@hd_bp.route("/medications/source/<path:doc_id>", methods=["GET"])
@require_role("physician", "nurse", "admin")
def medication_source_image(doc_id):
    """ข้อ 1 (แพทย์สั่ง): รูปใบยาต้นฉบับของร่างยา — เปิดเทียบตอนยืนยัน.
    1 ธ.ค. 2569: ร่างจากใบยา AI เก็บ source_doc = "sheet:<read_id>" (ไม่ใช่รหัสเอกสาร) → เดิมหาไม่เจอ 404 = จอดำ
    → ตาม read_id ไปที่ hd_med_sheet_reads.source_doc ("line:<doc8>") แล้วหาเอกสาร · PDF ส่งเป็น application/pdf ·
    ไม่มีรูปจริง (อ่านจากกล้องหน้า HD ไม่ได้เก็บแฟ้ม) → 404 พร้อมรายการที่ AI อ่าน (read) ให้หน้าเว็บแสดงแทน"""
    from flask import current_app, Response
    di = current_app.config.get("DOC_INDEX")
    storage = current_app.config.get("STORAGE_OBJ")
    ref = (doc_id or "").strip()
    read_brief = None
    if ref.lower().startswith("sheet:"):
        src, res = _med_sheet_read_row(ref.split(":", 1)[1])
        read_brief = _brief_read(res)
        ref = (src or "").split(":", 1)[1] if (src or "").startswith("line:") else ""
        if not ref:
            return jsonify({"error": "ใบยานี้อ่านจากกล้องในหน้า HD และยังไม่ได้เก็บเข้าแฟ้มผู้ป่วย — ไม่มีรูปต้นฉบับ",
                            "read": read_brief}), 404
    elif ref.lower().startswith("line:"):
        ref = ref.split(":", 1)[1]
    if not di or not storage:
        return jsonify({"error": "ระบบเอกสารยังไม่พร้อม", "read": read_brief}), 503
    doc = _doc_by_ref(di, ref)
    if not doc:
        return jsonify({"error": "ไม่พบรูปต้นฉบับ (เอกสารอาจถูกย้าย/ซ่อน)", "read": read_brief}), 404
    path = doc.get("gcs_object_path") or ""
    try:
        raw = storage.get(path)
    except Exception:
        raw = None
    if not raw:
        return jsonify({"error": "อ่านไฟล์ไม่สำเร็จ", "read": read_brief}), 404
    low = path.lower()
    mt = "image/png" if low.endswith(".png") else ("application/pdf" if low.endswith(".pdf") else "image/jpeg")
    return Response(raw, mimetype=mt, headers={"Cache-Control": "private, max-age=600",
                                               "X-Doc-Ref": (doc.get("document_id") or "")[:8]})


@hd_bp.route("/patients/<hn>/medications/reconcile", methods=["GET"])
@require_role("physician", "nurse", "admin")
def medication_reconcile_view(hn):
    """ข้อ 2: เทียบร่างยาจากใบใหม่กับรายการปัจจุบัน (new/changed/same/missing)."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s", (hn,))
            pr = cur.fetchone()
            if not pr:
                conn.close()
                return jsonify({"error": f"ไม่พบ HN {hn}"}), 404
            from .medications import reconcile
            out = reconcile(cur, pr[0])
        conn.close()
        return jsonify(out)
    except Exception as e:
        logger.error("med reconcile: %s", e)
        return jsonify({"error": str(e)}), 500


def _med_hard_flag(notes):
    """ธงที่ต้องให้แพทย์ดูเอง (แพ้ยา/หยุด/hold/off/ขนาดผิดปกติ ฯลฯ) — ไม่นับ "อาจซ้ำซ้อนกับรายการเดิม"
    เพราะปุ่มรับยา/รับทั้งใบเทียบกับยาเดิมให้แล้ว (1 ธ.ค. 2569)"""
    t = notes or ""
    parts = [x.strip() for x in t.split(";")]
    rest = "; ".join(x for x in parts if x and "อาจซ้ำซ้อนกับรายการเดิม" not in x)
    return ("⚠️" in rest) or ("🚨" in rest) or ("หยุด" in rest) or ("hold" in rest.lower())


@hd_bp.route("/medications/duplicates", methods=["GET"])
@require_role("physician", "admin")
def medications_duplicates_all():
    """🔍 ตรวจยาซ้ำทั้งคลินิก (2 ธ.ค. 2569): ผู้ป่วย active ที่มียาใช้อยู่ซ้ำกันเอง (รวมชื่อเรียกต่างกัน) — อ่านอย่างเดียว"""
    from .medications import active_duplicates
    out = []
    try:
        conn = _hd_conn()
        try:
            with conn.cursor() as cur:
                cur.execute("""SELECT DISTINCT p.id, p.hn, p.patient_name FROM hd_patient_mapping p
                               JOIN hd_medication_orders o ON o.patient_id = p.id AND o.is_active = TRUE
                               WHERE p.is_active = TRUE ORDER BY p.hn""")
                pats = cur.fetchall()
                for pid, hn, name in pats:
                    g = active_duplicates(cur, pid)
                    if g:
                        out.append({"hn": hn, "name": name or "", "groups": [x["items"] for x in g]})
            conn.rollback()
        finally:
            conn.close()
    except Exception as e:
        logger.warning("med duplicates all: %s", type(e).__name__)
        return jsonify({"patients": [], "error": "โหลดไม่สำเร็จ"}), 500
    return jsonify({"patients": out, "n": len(out)})


@hd_bp.route("/patients/<hn>/medications/<int:oid>/smart-accept", methods=["POST"])
@require_role("physician", "admin")
def medication_smart_accept(hn, oid):
    """✅ รับยา 1 รายการจากกล่องรอหมอ แบบเทียบกับยาเดิมก่อน (1 ธ.ค. 2569)
    - ร่าง AI ตรงกับยาเดิม (ชื่อ/ขนาด/วิธีใช้) → ปิดร่าง ยาเดิมใช้ต่อ (ไม่สร้างรายการซ้ำ)
    - ร่าง AI ชื่อเดียวกันแต่ขนาด/วิธีใช้ต่าง → แก้รายการเดิมตามใบใหม่ (ไม่สร้างรายการซ้ำ)
    - ร่าง AI ยาใหม่ → เพิ่มเป็นยาปัจจุบัน (เหมือนเดิม)
    - รายการที่พยาบาลเพิ่ม/แก้ (pending) → แพทย์รับทราบ (สถานะ active/หยุด คงเดิม) — เดิมปุ่มนี้ไม่บันทึกอะไรเลย
    body: {dry_run: true} = บอกว่าจะทำอะไร (ยังไม่บันทึก)"""
    import os
    from .medications import reconcile, ST_AI, ST_PENDING, ST_OK
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    data = request.get_json(silent=True) or {}
    dry = bool(data.get("dry_run"))
    uid = g.get("hd_user_id")
    who = g.get("hd_username") or str(uid or "")

    def _fmt(x):
        return " ".join(v for v in (x.get("drug") or "", x.get("dose") or "", x.get("frequency") or "") if v).strip()
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            with conn.cursor() as cur:
                cur.execute("""SELECT o.id, o.patient_id, o.drug_name, o.dose, o.frequency, o.verify_status, o.is_active
                               FROM hd_medication_orders o JOIN hd_patient_mapping p ON p.id = o.patient_id
                               WHERE o.id = %s AND p.hn = %s""", (oid, hn))
                row = cur.fetchone()
                if not row:
                    return jsonify({"error": "ไม่พบรายการยา (อาจถูกจัดการไปแล้ว)"}), 404
                _id, pid, drug, dose, freq, vstat, active = row
                me = {"drug": drug, "dose": dose or "", "frequency": freq or ""}
                if vstat == ST_PENDING:
                    plan = {"action": "ack", "message": f"รับทราบรายการที่พยาบาลเพิ่ม/แก้: {_fmt(me)}"
                                                       + ("" if active else " (สถานะหยุดยา — คงหยุดไว้)")}
                    if not dry:
                        cur.execute("UPDATE hd_medication_orders SET verify_status = %s, updated_at = NOW(), updated_by = %s WHERE id = %s",
                                    (ST_OK, uid, oid))
                elif vstat == ST_AI:
                    rec = reconcile(cur, pid)
                    same = next((x for x in rec.get("same") or [] if x["draft"]["id"] == oid), None)
                    chg = next((x for x in rec.get("changed") or [] if x["draft"]["id"] == oid), None)
                    if same:
                        c = same["current"]
                        plan = {"action": "same", "target": c["id"],
                                "message": f"ตรงกับยาเดิม: {_fmt(c)} → ปิดร่างนี้ ยาเดิมใช้ต่อ (ไม่สร้างรายการซ้ำ)"}
                        if not dry:
                            cur.execute("""UPDATE hd_medication_orders SET verify_status = 'merged', updated_at = NOW(), updated_by = %s,
                                               notes = LEFT(CONCAT_WS('; ', NULLIF(notes,''), %s), 300)
                                           WHERE id = %s AND verify_status = %s""", (uid, f"ตรงกับรายการเดิม #{c['id']}", oid, ST_AI))
                    elif chg:
                        c = chg["current"]
                        plan = {"action": "changed", "target": c["id"],
                                "message": f"ยาเดิม: {_fmt(c)}\nใบใหม่: {_fmt(me)}\n→ แก้รายการเดิมตามใบใหม่ (ไม่สร้างรายการซ้ำ)"}
                        if not dry:
                            cur.execute("""SELECT drug_name, dose, frequency, route, source_doc FROM hd_medication_orders
                                           WHERE id = %s AND verify_status = %s""", (oid, ST_AI))
                            dr = cur.fetchone()
                            if dr:
                                cur.execute("""UPDATE hd_medication_orders
                                               SET drug_name = %s, dose = %s, frequency = %s, route = COALESCE(NULLIF(%s,''), route),
                                                   source_doc = COALESCE(%s, source_doc), verify_status = %s, updated_at = NOW(), updated_by = %s
                                               WHERE id = %s AND patient_id = %s""",
                                            (dr[0], dr[1], dr[2], dr[3] or "", dr[4], ST_OK, uid, c["id"], pid))
                                cur.execute("""UPDATE hd_medication_orders SET verify_status = 'merged', updated_at = NOW(), updated_by = %s,
                                                   notes = LEFT(CONCAT_WS('; ', NULLIF(notes,''), %s), 300)
                                               WHERE id = %s""", (uid, f"ปรับรายการเดิม #{c['id']} ตามใบใหม่", oid))
                    else:
                        plan = {"action": "new", "message": f"ยาใหม่ (ไม่มีในรายการปัจจุบัน): {_fmt(me)} → เพิ่มเป็นยาปัจจุบัน"}
                        if not dry:
                            cur.execute("""UPDATE hd_medication_orders SET is_active = TRUE, verify_status = %s, updated_at = NOW(), updated_by = %s
                                           WHERE id = %s AND verify_status = %s""", (ST_OK, uid, oid, ST_AI))
                else:
                    return jsonify({"error": "รายการนี้ถูกจัดการไปแล้ว", "status": vstat}), 409
                if not dry and vstat == ST_AI:
                    try:
                        from .med_sheet_reader import mark_outcome
                        cur.execute("SAVEPOINT sa_mo")
                        mark_outcome(cur, [oid], "duplicate" if plan["action"] == "same" else "accepted", who)
                        cur.execute("RELEASE SAVEPOINT sa_mo")
                    except Exception as _mo:  # noqa: BLE001
                        cur.execute("ROLLBACK TO SAVEPOINT sa_mo")
                        logger.debug("smart accept outcome: %s", _mo)
            if dry:
                conn.rollback()
            else:
                conn.commit()
        finally:
            conn.close()
        if not dry:
            log_action(user_id=uid, action="med.smart_accept", resource_type="medication", resource_id=oid,
                       new_values={"hn": hn, "drug": drug, **plan}, ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "dry_run": dry, **plan})
    except Exception as e:
        logger.error("med smart accept: %s", e)
        return jsonify({"error": str(e)[:200]}), 500


@hd_bp.route("/patients/<hn>/medications/reconcile/apply", methods=["POST"])
@require_role("physician", "admin")
def medication_reconcile_apply(hn):
    """ยืนยันผลเทียบทั้งชุด (แพทย์/แอดมินเท่านั้น):
    new=[draft_id] รับยาใหม่ · changed=[[draft_id,target_id]] ปรับตามใบใหม่
    · missing_stop=[order_id] หยุดยาที่หายไปจากใบ · dismiss=[draft_id] ปิดร่างซ้ำ."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    data = request.get_json(silent=True) or {}
    uid = g.get("hd_user_id")
    n = {"new": 0, "changed": 0, "stopped": 0, "dismissed": 0}
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s", (hn,))
            pr = cur.fetchone()
            if not pr:
                conn.close()
                return jsonify({"error": f"ไม่พบ HN {hn}"}), 404
            pid = pr[0]
            for did in (data.get("new") or [])[:50]:
                cur.execute("""UPDATE hd_medication_orders
                               SET is_active = TRUE, verify_status = 'confirmed',
                                   updated_at = NOW(), updated_by = %s
                               WHERE id = %s AND patient_id = %s AND verify_status = 'ai_draft'""",
                            (uid, int(did), pid))
                n["new"] += cur.rowcount
            for pair in (data.get("changed") or [])[:50]:
                try:
                    did, tid = int(pair[0]), int(pair[1])
                except (TypeError, ValueError, IndexError):
                    continue
                cur.execute("""SELECT drug_name, dose, frequency, route, source_doc
                               FROM hd_medication_orders
                               WHERE id = %s AND patient_id = %s AND verify_status = 'ai_draft'""",
                            (did, pid))
                dr = cur.fetchone()
                if not dr:
                    continue
                cur.execute("""UPDATE hd_medication_orders
                               SET drug_name = %s, dose = %s, frequency = %s, route = %s,
                                   source_doc = COALESCE(%s, source_doc),
                                   verify_status = 'confirmed', updated_at = NOW(), updated_by = %s
                               WHERE id = %s AND patient_id = %s""",
                            (dr[0], dr[1], dr[2], dr[3], dr[4], uid, tid, pid))
                cur.execute("""UPDATE hd_medication_orders SET verify_status = 'merged',
                               updated_at = NOW(), updated_by = %s WHERE id = %s AND patient_id = %s""",
                            (uid, did, pid))
                n["changed"] += 1
            for oid in (data.get("missing_stop") or [])[:50]:
                cur.execute("""UPDATE hd_medication_orders
                               SET is_active = FALSE, stop_reason = 'ไม่อยู่ในใบยาล่าสุด (เทียบใบยา)',
                                   verify_status = 'confirmed', updated_at = NOW(), updated_by = %s
                               WHERE id = %s AND patient_id = %s""", (uid, int(oid), pid))
                n["stopped"] += cur.rowcount
            for did in (data.get("dismiss") or [])[:50]:
                cur.execute("""UPDATE hd_medication_orders SET verify_status = 'merged',
                               updated_at = NOW(), updated_by = %s
                               WHERE id = %s AND patient_id = %s AND verify_status = 'ai_draft'""",
                            (uid, int(did), pid))
                n["dismissed"] += cur.rowcount
        conn.commit()
        conn.close()
        # 💊📄 Med Sheet Reader (28 พ.ย. 2569): บันทึกผลตัดสินของร่างจากใบยา เพื่อวัดความแม่น (ล้มเงียบ ไม่กระทบทางเดิม)
        try:
            from .med_sheet_reader import mark_outcome
            conn2 = psycopg2.connect(db_url, connect_timeout=5)
            try:
                with conn2.cursor() as c2:
                    who = g.get("hd_username") or str(uid or "")
                    mark_outcome(c2, [int(x) for x in (data.get("new") or [])], "accepted", who)
                    mark_outcome(c2, [int(p[0]) for p in (data.get("changed") or []) if isinstance(p, (list, tuple)) and p], "accepted", who)
                    # 28 พ.ย. 2569: ร่างที่ปิดเพราะ "ซ้ำของเดิม" = AI อ่านถูก → นับเป็น duplicate ไม่ใช่ผิด
                    _dis = [int(x) for x in (data.get("dismiss") or [])]
                    _same_ids = set()
                    try:
                        from .medications import reconcile as _rec
                        _same_ids = {int(x["draft"]["id"]) for x in (_rec(c2, pid).get("same") or [])}
                    except Exception:
                        pass
                    mark_outcome(c2, [x for x in _dis if x in _same_ids], "duplicate", who)
                    mark_outcome(c2, [x for x in _dis if x not in _same_ids], "rejected", who)
                conn2.commit()
            finally:
                conn2.close()
        except Exception as _mo:  # noqa: BLE001
            logger.debug("med sheet outcome: %s", _mo)
        log_action(user_id=uid, action="med.reconcile", resource_type="patient",
                   new_values={"hn": hn, **n}, ip_address=request.remote_addr or "")
        return jsonify({"ok": True, **n})
    except Exception as e:
        logger.error("med reconcile apply: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/medications/sync-selftest", methods=["GET"])
def medications_sync_selftest():
    """ตรวจ med-photo-sync บน production (ADMIN_SECRET gate เหมือน food/selftest):
    รัน sync จริง 1 รอบ แล้วรายงานสถิติ + เอกสารที่เพิ่งเห็น + ร่างยาที่รอยืนยัน."""
    import os
    if not os.environ.get("ADMIN_SECRET") or \
            request.args.get("secret", "") != os.environ.get("ADMIN_SECRET", ""):
        return jsonify({"error": "forbidden"}), 403
    out = {}
    # ?reset_empty=1 — ลบรอยจำของใบที่อ่านได้ 0/ผิดพลาด เพื่อให้รอบนี้อ่านซ้ำ
    # (ใช้ตอนปรับปรุง prompt แล้วอยากให้ AI ลองใบเดิมอีกครั้ง — ไม่แตะใบที่อ่านสำเร็จ)
    if request.args.get("reset_empty") == "1":
        try:
            import psycopg2 as _pg
            _db = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
            _c = _pg.connect(_db, connect_timeout=5)
            with _c.cursor() as _cu:
                _cu.execute("DELETE FROM hd_med_doc_seen WHERE n_items <= 0")
                out["reset_empty"] = _cu.rowcount
            _c.commit()
            _c.close()
        except Exception as _re:
            out["reset_empty_error"] = str(_re)
    try:
        out["sync"] = run_med_photo_sync()
    except Exception as e:
        out["sync"] = {"error": str(e)}
    try:
        import psycopg2
        db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""SELECT LEFT(doc_id,8), hn, n_items, created_at
                           FROM hd_med_doc_seen ORDER BY created_at DESC LIMIT 10""")
            out["recent_docs"] = [{"doc": r[0], "hn": r[1], "items": r[2],
                                   "at": r[3].isoformat()[:16] if r[3] else None} for r in cur.fetchall()]
            cur.execute("""SELECT p.hn, COUNT(*) FROM hd_medication_orders o
                           JOIN hd_patient_mapping p ON p.id = o.patient_id
                           WHERE o.verify_status = 'ai_draft' GROUP BY p.hn ORDER BY 2 DESC LIMIT 10""")
            out["drafts_waiting"] = [{"hn": r[0], "n": r[1]} for r in cur.fetchall()]
            # หมวดเอกสารยาใน index (ให้รู้ว่า classifier เห็นกี่ใบ)
            try:
                from flask import current_app
                di = current_app.config.get("DOC_INDEX")
                if di:
                    di._ensure_fresh()
                    cats = {}
                    for d in list(di._docs):
                        c = d.get("category", "other")
                        cats[c] = cats.get(c, 0) + 1
                    out["doc_categories"] = cats
            except Exception as de:
                out["doc_categories"] = {"error": str(de)}
        conn.close()
    except Exception as e:
        out["db_error"] = str(e)
    return jsonify(out)


@hd_bp.route("/medications/sync-photos", methods=["POST"])
@require_role("physician", "nurse", "admin")
def medications_sync_photos_now():
    """ปุ่ม 'ดึงรูปยาจาก LINE ตอนนี้' — รัน sync ทันทีไม่ต้องรอรอบ 15 นาที."""
    # 3 ธ.ค. 2569: ส่ง {"hn": ...} มาจากแผงยา → อ่านใบยาจาก LINE ของผู้ป่วยคนนี้ (ย้อนหลัง 120 วัน) + สถานะทุกใบ
    # ไม่ส่ง hn = รอบรวมทุก HN แบบเดิมทุกอย่าง
    data = request.get_json(silent=True) or {}
    hn = str(data.get("hn") or "").strip()
    if hn:
        import os
        import psycopg2
        from flask import current_app
        from .medications import sync_med_photos_for_hn
        db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
        if not db_url:
            return jsonify({"error": "no database"}), 500
        try:
            conn = psycopg2.connect(db_url, connect_timeout=5)
            try:
                st = sync_med_photos_for_hn(conn, current_app.config.get("STORAGE_OBJ"), current_app.config.get("DOC_INDEX"),
                                            hn, doc_id=str(data.get("doc_id") or "").strip() or None)
            finally:
                conn.close()
            if st.get("read"):
                try:
                    log_action(g.get("hd_user_id"), "med.line_photo_hn", resource_type="patient", resource_id=hn,
                               new_values={"hn": hn, "doc": st.get("target"), "drafted": st.get("drafted"),
                                           "dup": st.get("dup_skipped"), "same_active": st.get("same_active")})
                except Exception:
                    pass
            return jsonify(st)
        except Exception as e:
            logger.error("med sync hn: %s", e)
            return jsonify({"error": f"ดึงรูปยาไม่สำเร็จ: {type(e).__name__}"}), 500
    try:
        st = run_med_photo_sync()
        return jsonify(st)
    except Exception as e:
        logger.error("med sync now: %s", e)
        return jsonify({"error": str(e)}), 500


def run_lab_sync():
    """Copy recent lab documents' extracted results into hd_lab_docs."""
    import os
    import psycopg2
    from flask import current_app
    from .lab_sync import sync_labs
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return {"error": "no database"}
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        st = sync_labs(conn, current_app.config.get("STORAGE_OBJ"), current_app.config.get("DOC_INDEX"))
        # 28 พ.ย. 2569: ซ่อมใบที่ถูก "ปิดเป็นชุด" ทั้งที่มีค่า (บั๊กเดิม) — idempotent
        try:
            with conn.cursor() as cur:
                fixed = repair_wrong_bulk_rejects(cur)
            conn.commit()
            if fixed:
                st["restored_wrong_rejects"] = fixed
        except Exception as _rp:
            conn.rollback()
            logger.info("lab repair: %s", type(_rp).__name__)
        # 28 พ.ย. 2569: ใบแล็บที่ "อ่านค่าไม่ได้" → อ่านซ้ำด้วย Lab Sheet Reader (เมื่อเปิด lab_sheet_ai) แทนปล่อยหายเงียบ
        try:
            from .lab_sync import rescue_unread
            rs = rescue_unread(conn, current_app.config.get("STORAGE_OBJ"), current_app.config.get("DOC_INDEX"), max_docs=4)
            if rs.get("read") or rs.get("no_values") or rs.get("waiting"):
                st["rescue"] = rs
        except Exception as _re:
            conn.rollback()
            logger.info("lab rescue: %s", type(_re).__name__)
        return st
    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════════════════
# Fluid Status Center — BCM quarterly assessments (14 Nov 2026)
# ═══════════════════════════════════════════════════════════════════════════
def _fluid_limits():
    from .fluid_status import limits_from
    return limits_from(get_setting_value)


def _fluid_conn():
    import os
    import psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return None
    return psycopg2.connect(db_url, connect_timeout=5)


@hd_bp.route("/fluid/import/preview", methods=["POST"])
@require_role("physician", "nurse", "admin")
def fluid_import_preview():
    """อัปโหลด .zip ของ PDF BCM / .pdf / .xlsx → อ่านค่า + จับคู่ HN → แสดงก่อนบันทึก (ไม่เขียนอะไร)."""
    from . import fluid_status as fs
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "ไม่มีไฟล์"}), 400
    data = f.read()
    if len(data) > 60 * 1024 * 1024:
        return jsonify({"error": "ไฟล์ใหญ่เกิน 60 MB"}), 400
    try:
        recs = fs.read_upload(f.filename, data)
    except Exception as e:
        return jsonify({"error": f"อ่านไฟล์ไม่ได้: {e}"}), 400
    conn = _fluid_conn()
    if not conn:
        return jsonify({"error": "No database"}), 503
    try:
        with conn.cursor() as cur:
            rows = fs.match(cur, recs)
    finally:
        conn.close()
    lim = _fluid_limits()
    for r in rows:
        r["flags"] = fs.flags(r, lim)
        r["flags_th"] = [fs.FLAG_TH[x] for x in r["flags"]]
    return jsonify({"filename": f.filename, "rows": rows, "limits": lim,
                    "matched": sum(1 for r in rows if r["patient_id"]), "unmatched": sum(1 for r in rows if not r["patient_id"]),
                    "duplicates": sum(1 for r in rows if r["duplicate"]),
                    "review": sum(1 for r in rows if r["how"] in ("name_fuzzy", "eng_name"))})


@hd_bp.route("/fluid/import/commit", methods=["POST"])
@require_role("physician", "nurse", "admin")
def fluid_import_commit():
    """บันทึกแถวที่ยืนยัน (แก้ HN ในหน้าจอได้ → ส่ง hn ใหม่มา) + จำ BCM ID ↔ ผู้ป่วย."""
    from . import fluid_status as fs
    body = request.get_json(silent=True) or {}
    rows = body.get("rows") or []
    if not rows:
        return jsonify({"error": "ไม่มีแถว"}), 400
    conn = _fluid_conn()
    if not conn:
        return jsonify({"error": "No database"}), 503
    try:
        with conn.cursor() as cur:
            # rows whose HN was edited by the nurse: resolve patient_id again
            fix = [r for r in rows if r.get("hn") and (not r.get("patient_id") or r.get("hn_edited"))]
            if fix:
                cur.execute("SELECT id, UPPER(hn) FROM hd_patient_mapping WHERE UPPER(hn) = ANY(%s)",
                            ([str(r["hn"]).upper() for r in fix],))
                m = {hn: pid for pid, hn in cur.fetchall()}
                for r in fix:
                    pid = m.get(str(r["hn"]).upper())
                    if pid:
                        r["patient_id"], r["how"], r["duplicate"] = pid, "manual", False
                    else:
                        r["patient_id"] = None
            res = fs.insert(cur, rows, confirmed_by=g.get("hd_username") or "", source_file=body.get("filename") or "")
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="fluid.import", resource_type="hd_fluid_assessments", resource_id=None,
               new_values={"file": (body.get("filename") or "")[:80], **res}, ip_address=request.remote_addr or "")
    return jsonify({"ok": True, **res})


@hd_bp.route("/fluid/overview", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def fluid_overview():
    from . import fluid_status as fs
    conn = _fluid_conn()
    if not conn:
        return jsonify({"error": "No database"}), 503
    try:
        with conn.cursor() as cur:
            ov = fs.overview(cur, _fluid_limits())
    finally:
        conn.close()
    for p in ov["patients"]:
        p["flags_th"] = [fs.FLAG_TH[x] for x in p["flags"]]
    ov["text"] = fs.line_text(ov)
    return jsonify(ov)


@hd_bp.route("/fluid/push", methods=["POST"])
@require_role("physician", "admin")
def fluid_push():
    """ส่งสรุปสารน้ำเข้ากลุ่มพยาบาล (ข้อความเดียว)."""
    from . import fluid_status as fs
    conn = _fluid_conn()
    try:
        with conn.cursor() as cur:
            ov = fs.overview(cur, _fluid_limits())
    finally:
        conn.close()
    r = push_nurse_group(fs.line_text(ov))
    return jsonify(r)


@hd_bp.route("/patients/<hn>/fluid", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def fluid_for_patient(hn):
    from . import fluid_status as fs
    conn = _fluid_conn()
    if not conn:
        return jsonify({"error": "No database"}), 503
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, dry_weight FROM hd_patient_mapping WHERE UPPER(hn) = %s", (hn.upper(),))
            r = cur.fetchone()
            if not r:
                return jsonify({"error": "ไม่พบ HN"}), 404
            lim = _fluid_limits()
            latest = fs.latest_for(cur, r[0], lim)
            series = fs.series_for(cur, r[0])
    finally:
        conn.close()
    return jsonify({"hn": hn, "dry_weight": float(r[1]) if r[1] is not None else None, "latest": latest, "series": series,
                    "hint": fs.uf_hint(latest, lim), "limits": lim})


@hd_bp.route("/labs/import/preview", methods=["POST"])
@require_role("physician", "nurse", "admin")
def labs_import_preview():
    """อัปโหลดไฟล์ Excel/CSV ผลแล็บทั้งหน่วย → จับคู่ HN + ตรวจซ้ำ → แสดงก่อนบันทึก (ยังไม่เขียนอะไร)."""
    import os
    from . import lab_import as li
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "ไม่มีไฟล์"}), 400
    data = f.read()
    if len(data) > 10 * 1024 * 1024:
        return jsonify({"error": "ไฟล์ใหญ่เกิน 10 MB"}), 400
    try:
        parsed = li.parse_workbook(li.read_sheets(f.filename, data), today=_thai_today())   # 5 ธ.ค. 2569: รองรับสมุดงานรายเดือน (แผ่นชื่อเดือน)
    except Exception as e:
        return jsonify({"error": f"อ่านไฟล์ไม่ได้: {e}"}), 400
    if not parsed["rows"]:
        return jsonify({"error": "; ".join(parsed["errors"]) or "ไม่พบข้อมูลผู้ป่วยในไฟล์"}), 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    import psycopg2
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            matched, unmatched = li.match_patients(cur, parsed["rows"])
    finally:
        conn.close()
    return jsonify({"filename": f.filename, "fields": parsed["fields"], "default_date": parsed["default_date"],
                    "errors": parsed["errors"], "matched": matched, "unmatched": unmatched, "sheets": parsed.get("sheets") or [],
                    "duplicates": sum(1 for r in matched if r["duplicate"]), "summary": li.summary(matched)})


@hd_bp.route("/labs/import/commit", methods=["POST"])
@require_role("physician", "nurse", "admin")
def labs_import_commit():
    """บันทึกแถวที่ยืนยันแล้วลง hd_lab_results (source=import:<file>) — ไม่แก้/ลบของเดิม."""
    import os
    from . import lab_import as li
    body = request.get_json(silent=True) or {}
    rows = [r for r in (body.get("rows") or []) if r.get("patient_id") and r.get("lab_date")]
    if not rows:
        return jsonify({"error": "ไม่มีแถวที่จะบันทึก"}), 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    import psycopg2
    source = "import:" + (body.get("filename") or "file")[:40]
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            res = li.insert_rows(cur, rows, source)
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="labs.import", resource_type="hd_lab_results", resource_id=None,
               new_values={"source": source, **res, "fields": body.get("fields")}, ip_address=request.remote_addr or "")
    # ผล Hb ใหม่ → ESA Autopilot จะเสนอในรอบถัดไปเอง (ทุกชั่วโมง 06–20 น.)
    # แจ้งผู้ป่วยที่ผูก LINE ว่ามีผลใหม่ (เฉพาะแถวที่บันทึกจริง ไม่ใช่แถวซ้ำ)
    notified = notify_patients_new_results([r.get("hn") for r in rows if r.get("hn") and not r.get("duplicate")])
    return jsonify({"ok": True, **res, "source": source, "patient_notify": notified})


@hd_bp.route("/labs/import/template", methods=["GET"])
@require_role("physician", "nurse", "admin")
def labs_import_template():
    """แม่แบบ Excel สำหรับกรอกผลแล็บ — เติม HN+ชื่อคนไข้ทุกคนให้แล้ว เจ้าหน้าที่กรอกแค่ตัวเลข.
    หัวคอลัมน์ตรงกับ parser ของระบบนำเข้า → กรอกเสร็จอัปโหลดกลับได้ทันที. NEW — ไม่แตะของเดิม."""
    import os, io, psycopg2
    from flask import send_file
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    patients = []
    if db_url:
        try:
            conn = psycopg2.connect(db_url, connect_timeout=5)
            with conn.cursor() as cur:
                cur.execute("""SELECT hn, patient_name FROM hd_patient_mapping
                               WHERE is_active = TRUE ORDER BY patient_name""")
                patients = cur.fetchall()
            conn.close()
        except Exception as e:
            logger.warning("labs_import_template patients: %s", e)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "ผลแล็บ"
    headers = ["HN", "ชื่อ-สกุล", "วันที่ตรวจ", "Hb(g/dL)", "Hct(%)", "K", "Na", "Ca", "P",
               "Alb", "iPTH", "Ferritin", "TSAT", "BUN", "Cr", "Kt/V", "URR", "HBsAg", "Anti-HCV"]
    ws.append(headers)
    hdr_fill = PatternFill("solid", fgColor="1F6FB2")
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = hdr_fill
        c.alignment = Alignment(horizontal="center")
    today_str = _thai_today().strftime("%d/%m/%Y")
    for hn, name in patients:
        ws.append([hn, name, today_str] + [None] * (len(headers) - 3))
    ws.column_dimensions["A"].width = 10
    ws.column_dimensions["B"].width = 28
    ws.column_dimensions["C"].width = 12
    for col in "DEFGHIJKLMNOPQRS":
        ws.column_dimensions[col].width = 9
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    fname = f"lab_template_{_thai_today().isoformat()}.xlsx"
    return send_file(buf, as_attachment=True, download_name=fname,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@hd_bp.route("/labs/import/history", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def labs_import_history():
    """ประวัติการนำเข้าผลแล็บ (group ตาม source) — ไฟล์ไหน เมื่อไหร่ กี่รายการ. NEW — ไม่แตะของเดิม."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"imports": []})
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""SELECT source, COUNT(*), MIN(lab_date), MAX(lab_date), MAX(created_at),
                                  COUNT(DISTINCT patient_id)
                           FROM hd_lab_results
                           WHERE source LIKE 'import:%%' OR source = 'excel_import'
                           GROUP BY source ORDER BY MAX(created_at) DESC NULLS LAST LIMIT 20""")
            rows = cur.fetchall()
        conn.close()
        return jsonify({"imports": [{
            "source": r[0], "rows": r[1],
            "lab_date_from": r[2].isoformat() if r[2] else None,
            "lab_date_to": r[3].isoformat() if r[3] else None,
            "imported_at": r[4].isoformat() if r[4] else None,
            "patients": r[5],
        } for r in rows]})
    except Exception as e:
        logger.error("labs_import_history: %s", e)
        return jsonify({"imports": [], "error": str(e)})


# ── Lab Unified (1+2+3): ลงครั้งเดียวเห็นทุกหน้า · อ่านจากรูปถ่าย · กันซ้ำข้ามแหล่ง ──
_UNIFIED_COLS = ["hb", "hct", "k", "na", "ca", "phos", "albumin", "pth", "ferritin", "tsat",
                 "ktv", "urr", "bun", "creatinine", "hbsag", "antihcv",
                 "plt", "hco3", "wbc", "antihbs", "antihiv"]
_UNIFIED_TO_TEMPLATE = {"hb": "hemoglobin", "hct": "hematocrit", "k": "potassium", "na": "sodium",
                        "ca": "calcium", "phos": "phosphate", "albumin": "albumin", "pth": "ipth",
                        "ferritin": "ferritin", "tsat": "tsat", "ktv": "kt_v", "urr": "urr",
                        "bun": "bun", "creatinine": "creatinine", "hbsag": "hep_b", "antihcv": "hep_c",
                        "plt": "plt", "hco3": "hco3", "wbc": "wbc",
                        "antihbs": "anti_hbs", "antihiv": "anti_hiv",
                        "iron": "iron", "tibc": "tibc", "vitd": "vitamin_d", "antihbc": "anti_hbc"}
# 📄 ขั้น 2 (26 พ.ย. 2569): คอลัมน์ใหม่ใน VIEW — ลองก่อน ถ้า VIEW ยังไม่อัปเดต ถอยไปชุดเดิม (ไม่ทำหน้าพัง)
_UNIFIED_EXTRA = ["iron", "tibc", "vitd", "antihbc"]


@hd_bp.route("/patients/hn/<hn>/labs-unified", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def get_patient_labs_unified(hn):
    """(1) ประวัติแล็บรวมทุกแหล่ง — กรอกมือ/Excel + รูปถ่าย LINE — จาก hd_labs VIEW.
    NEW endpoint: หน้าเดิมที่ใช้ /labs ยังอยู่ครบ."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"labs": []})
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        conn.autocommit = True
        cols = _UNIFIED_COLS + _UNIFIED_EXTRA
        rows = None
        for attempt_cols in (cols, _UNIFIED_COLS):
            try:
                with conn.cursor() as cur:
                    # _table DESC → lab_results (กรอกมือ) มาก่อน lab_docs (รูปถ่าย) ในวันเดียวกัน
                    cur.execute(f"""SELECT l.lab_date, l._table, l.source, {', '.join('l.' + c for c in attempt_cols)},
                                           l.verified_status, l.doc_row_id
                                    FROM hd_labs l JOIN hd_patient_mapping p ON p.id = l.patient_id
                                    WHERE p.hn = %s AND l.lab_date IS NOT NULL
                                      AND (l.verified_status IS DISTINCT FROM 'rejected')
                                    ORDER BY l.lab_date DESC, l._table DESC, l.doc_row_id DESC NULLS LAST
                                    LIMIT 80""", (hn,))
                    rows = cur.fetchall()
                cols = attempt_cols
                break
            except Exception as col_err:
                if attempt_cols is _UNIFIED_COLS:
                    raise
                logger.info("labs-unified: extra cols unavailable (%s) — using base cols", type(col_err).__name__)
        conn.close()
        labs, seen = [], set()
        ncol = len(cols)
        for r in rows:
            # ยุบแถวซ้ำ: วันที่ + ค่าทุกตัวเหมือนกัน → แสดงครั้งเดียว (เช่น กดบันทึกซ้ำ / รูปถ่ายของชุดเดียวกัน)
            key = (r[0],) + tuple(str(v) for v in r[3:3 + ncol])
            if key in seen:
                continue
            seen.add(key)
            entry = {"date": r[0].isoformat() if r[0] else None,
                     "source_type": "photo" if r[1] == "lab_docs" else "manual",
                     "source": r[2] or "",
                     "verified_status": r[3 + ncol], "doc_row_id": r[4 + ncol]}
            for i, c in enumerate(cols):
                v = r[3 + i]
                entry[_UNIFIED_TO_TEMPLATE[c]] = (float(v) if v is not None and c not in ("hbsag", "antihcv", "antihbs", "antihiv", "antihbc") else v)
            labs.append(entry)
            if len(labs) >= 48:
                break
        # 🧬 26 พ.ย. 2569: "1 ชุดต่อ 1 วัน" (LINE OA + HD รวมกัน) + ค่าล่าสุดที่มีจริงของแต่ละตัว
        from . import lab_merge as _lm
        merged = _lm.merge_by_date(labs)[:24]
        latest = _lm.latest_by_analyte(labs)
        return jsonify({"labs": merged, "total": len(merged), "raw_rows": len(labs), "latest": latest})
    except Exception as e:
        logger.error("labs-unified: %s", e)
        return jsonify({"labs": [], "error": str(e)})


# ═══════════════ SEROLOGY UNIT SUMMARY (2026-11-22, แพทย์สั่ง) ═══════════════


@hd_web.route("/serology")
def serology_page():
    """🛡 หน้าสรุป serology ทั้งหน่วยไตเทียม."""
    return render_template("hd_serology.html")


@hd_bp.route("/serology/summary", methods=["GET"])
@require_role("physician", "nurse", "admin")
def serology_summary():
    """สถานะ HBsAg/Anti-HBs/Anti-HCV/Anti-HIV ล่าสุดทุกราย + หมวดที่ต้องสนใจ."""
    import os, psycopg2
    from .serology import unit_summary
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        conn.autocommit = True
        with conn.cursor() as cur:
            data = unit_summary(cur)
        conn.close()
        return jsonify(data)
    except Exception as e:
        logger.error("serology_summary: %s", e)
        return jsonify({"error": str(e)}), 500


_SERO_TH = {"hbsag": "HBsAg", "antihbs": "Anti-HBs", "antihcv": "Anti-HCV", "antihiv": "Anti-HIV"}
_SERO_GROUP_TH = {"hbsag_pos": "HBsAg+", "antihcv_pos": "Anti-HCV+", "antihiv_pos": "Anti-HIV+",
                  "no_immunity": "ภูมิ HBs ยังไม่ขึ้น", "annual_due": "ครบกำหนดตรวจประจำปี",
                  "never_tested": "ไม่เคยมีผลในระบบ"}


@hd_bp.route("/serology/export", methods=["GET"])
@require_role("physician", "nurse", "admin")
def serology_export():
    """📥 Export ตาราง serology ทั้งหน่วยเป็น Excel (.xlsx)."""
    import io as _io
    import os, psycopg2
    from flask import Response
    from datetime import date as _date
    from .serology import unit_summary, SERO_FIELDS
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        conn.autocommit = True
        with conn.cursor() as cur:
            data = unit_summary(cur)
        conn.close()
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        wb = Workbook()
        ws = wb.active
        ws.title = "Serology"
        head = ["HN", "ชื่อ"]
        for f in SERO_FIELDS:
            head += [_SERO_TH[f], "วันที่"]
        head += ["ตรวจล่าสุด", "หมวดที่ต้องสนใจ"]
        ws.append(head)
        bold = Font(bold=True)
        red = Font(bold=True, color="B91C1C")
        fill = PatternFill("solid", fgColor="FDE8E8")
        for c in ws[1]:
            c.font = bold
        for p in data.get("patients", []):
            row = [p["hn"], p["name"]]
            for f in SERO_FIELDS:
                v = p.get(f)
                row += ["+" if v == "positive" else ("-" if v == "negative" else "?"),
                        p.get(f + "_date") or ""]
            row += [p.get("last_test") or "",
                    " · ".join(_SERO_GROUP_TH.get(g, g) for g in p.get("groups", []))]
            ws.append(row)
            for i, f in enumerate(SERO_FIELDS):
                if p.get(f) == "positive":
                    cell = ws.cell(row=ws.max_row, column=3 + i * 2)
                    cell.font, cell.fill = red, fill
        widths = [12, 26] + [10, 12] * len(SERO_FIELDS) + [12, 40]
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w
        buf = _io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        fname = f"serology_{_date.today().isoformat()}.xlsx"
        return Response(buf.read(),
                        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f"attachment; filename={fname}"})
    except Exception as e:
        logger.error("serology_export: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/serology/manual", methods=["POST"])
@require_role("physician", "nurse", "admin")
def serology_manual():
    """✍️ กรอกผล serology เอง (ไม่มีใบแล็บ/ผลจากที่อื่น).

    {hn, date?, hbsag?, antihbs?, antihcv?, antihiv?} ค่า positive|negative
    แพทย์/แอดมิน → verified ทันที · พยาบาล → pending เข้ากล่องรอหมอให้แพทย์ยืนยัน."""
    import os, time, psycopg2
    from .serology import normalize, SERO_FIELDS
    data = request.get_json(silent=True) or {}
    hn = (data.get("hn") or "").strip()
    if not hn:
        return jsonify({"error": "ต้องระบุ HN"}), 400
    vals = {}
    for f in SERO_FIELDS:
        v = normalize(data.get(f))
        if v is not None:
            vals[f] = v
    if not vals:
        return jsonify({"error": "ต้องกรอกผลอย่างน้อย 1 รายการ (positive/negative)"}), 400
    from datetime import date as _date
    d = (data.get("date") or "").strip()[:10] or _date.today().isoformat()
    role = g.get("hd_role") or ""
    uid = g.get("hd_user_id")
    v_status = "verified" if role in ("physician", "admin") else "pending"
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s", (hn,))
            pr = cur.fetchone()
            if not pr:
                conn.close()
                return jsonify({"error": f"ไม่พบ HN {hn}"}), 404
            doc_id = f"manual:{hn}:{int(time.time())}"
            cols = ["patient_id", "hn", "doc_id", "specimen_date", "doc_date", "status",
                    "verified_status", "verified_by"] + list(vals.keys())
            ph = ["%s"] * len(cols)
            cur.execute(f"INSERT INTO hd_lab_docs ({', '.join(cols)}) VALUES ({', '.join(ph)})",
                        [pr[0], hn, doc_id, d, d, "manual_entry", v_status,
                         f"hd_user:{uid}"] + list(vals.values()))
            conn.commit()
        conn.close()
        return jsonify({"ok": True, "hn": hn, "saved": vals, "verified_status": v_status,
                        "message": ("บันทึกและยืนยันแล้ว" if v_status == "verified"
                                    else "บันทึกแล้ว — รอแพทย์ยืนยันในกล่องรอหมอ")})
    except Exception as e:
        logger.error("serology_manual: %s", e)
        return jsonify({"error": str(e)}), 500


# ═══════════════ LAB VERIFY GATE (2026-11-22) ═══════════════
# ค่าแล็บจากรูปถ่าย (OCR) ต้องให้แพทย์/แอดมินยืนยันก่อนถือเป็นค่าที่เชื่อถือได้
# — เหมือนด่านยืนยันยา: verify = ✅ ใช้ได้ · reject = ❌ อ่านผิด ซ่อนจาก bed card



def _lab_doc_numeric_cols(cur):
    """คอลัมน์ตัวเลขของ hd_lab_docs ที่มีอยู่จริง (ใช้ตัดสิน 'ไม่มีค่าตัวเลข' อย่างปลอดภัย)"""
    from .lab_sync import NUMERIC_COLS, EXTRA_NUMERIC_COLS
    try:
        cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'hd_lab_docs'")
        have = {r[0] for r in cur.fetchall()}
    except Exception:
        have = set(NUMERIC_COLS)
    return [c for c in NUMERIC_COLS + EXTRA_NUMERIC_COLS if c in have]


def repair_wrong_bulk_rejects(cur, who="system"):
    """28 พ.ย. 2569: คืนสถานะ 'pending' ให้ใบที่ถูก 'ปิดเป็นชุด' ทั้งที่มีค่าตัวเลขอยู่ (ผลจากบั๊กเงื่อนไขย่อ) · คืนจำนวนที่แก้"""
    num_cols = _lab_doc_numeric_cols(cur)
    if not num_cols:
        return 0
    has_any = " OR ".join(f"{c} IS NOT NULL" for c in num_cols)
    cur.execute(f"""UPDATE hd_lab_docs SET verified_status = 'pending', verified_by = NULL, verified_at = NULL,
                       delta_flags = TRIM(BOTH '; ' FROM COALESCE(delta_flags,'') || '; คืนสถานะอัตโนมัติ (ถูกปิดเป็นชุดทั้งที่มีค่า)')
                   WHERE verified_status = 'rejected' AND COALESCE(delta_flags,'') LIKE '%%ปิดเป็นชุดโดยแพทย์%%'
                     AND ({has_any}) RETURNING id""")
    return len(cur.fetchall())

@hd_bp.route("/labs/doc-rows/bulk", methods=["POST"])
@require_role("physician", "admin")
def labs_doc_rows_bulk():
    """28 พ.ย. 2569: ยืนยัน/ปฏิเสธหลายแถวในคลิกเดียว {action: verify|reject, ids: [...], reason?} (แพทย์/แอดมิน)
    หรือ {action: 'reject_empty'} = ปิดทุกแถว pending ที่ไม่มีค่าตัวเลขและไม่มี serology เลย"""
    import os
    import psycopg2
    data = request.get_json(silent=True) or {}
    action = (data.get("action") or "").strip()
    if action not in ("verify", "reject", "reject_empty"):
        return jsonify({"error": "action ต้องเป็น verify | reject | reject_empty"}), 400
    ids = [int(x) for x in (data.get("ids") or []) if str(x).isdigit()][:300]
    if action in ("verify", "reject") and not ids:
        return jsonify({"error": "ไม่มีรายการ"}), 400
    reason = (data.get("reason") or ("ไม่มีค่าตัวเลขในใบ" if action == "reject_empty" else "ปฏิเสธเป็นชุด")).strip()[:200]
    uid = g.get("hd_user_id")
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            if action == "reject_empty":
                # 28 พ.ย. 2569 (แก้บั๊ก): เงื่อนไข "ไม่มีค่าตัวเลข" ต้องครอบคลุมทุกคอลัมน์ตัวเลขที่มีจริง
                # เดิมอ้างคอลัมน์ 'cr' ที่ไม่มี → ล้ม → ไปใช้เงื่อนไขย่อ (เช็กแค่ 8 ค่า) → ใบที่มี BUN/Cr/Alb/PTH/Glu/WBC ถูกปิดทิ้ง
                num_cols = _lab_doc_numeric_cols(cur)
                cond = " AND ".join(f"{c} IS NULL" for c in num_cols) or "TRUE"
                cur.execute(f"""UPDATE hd_lab_docs SET verified_status = 'rejected', verified_by = %s, verified_at = NOW(),
                                   delta_flags = TRIM(BOTH '; ' FROM COALESCE(delta_flags,'') || %s)
                               WHERE COALESCE(verified_status, 'pending') = 'pending'
                                 AND {cond}
                                 AND COALESCE(hbsag,'') <> 'positive' AND COALESCE(antihcv,'') <> 'positive' AND COALESCE(antihiv,'') <> 'positive'
                                 AND COALESCE(antihbs,'') = ''
                               RETURNING id""", (f"hd_user:{uid}", f"; ปิดเป็นชุดโดยแพทย์: {reason}"))
            elif action == "verify":
                cur.execute("""UPDATE hd_lab_docs SET verified_status = 'verified', verified_by = %s, verified_at = NOW()
                               WHERE id = ANY(%s) AND COALESCE(verified_status, 'pending') = 'pending' RETURNING id""", (f"hd_user:{uid}", ids))
            else:
                cur.execute("""UPDATE hd_lab_docs SET verified_status = 'rejected', verified_by = %s, verified_at = NOW(),
                                   delta_flags = TRIM(BOTH '; ' FROM COALESCE(delta_flags,'') || %s)
                               WHERE id = ANY(%s) AND COALESCE(verified_status, 'pending') = 'pending' RETURNING id""",
                            (f"hd_user:{uid}", f"; ปฏิเสธโดยแพทย์: {reason}", ids))
            done = [r[0] for r in cur.fetchall()]
        conn.commit()
    except Exception as e:  # noqa: BLE001
        conn.rollback()
        conn.close()
        return jsonify({"error": str(e)[:200]}), 500
    finally:
        try:
            conn.close()
        except Exception:
            pass
    log_action(user_id=uid, action=f"lab_doc.bulk_{action}", resource_type="lab_doc", new_values={"count": len(done), "reason": reason},
               ip_address=request.remote_addr or "")
    if action == "verify" and done:
        try:
            _lab_ap_kick("verify")
        except Exception:
            pass
    return jsonify({"ok": True, "count": len(done), "ids": done})


@hd_bp.route("/labs/doc-rows/<int:row_id>/verify", methods=["POST"])
@require_role("physician", "admin")
def lab_doc_verify(row_id):
    """ยืนยันหรือปฏิเสธค่าแล็บ OCR หนึ่งชุด: {action: 'verify'|'reject', reason?}.

    reject → แถวถูกซ่อนจาก bed card/ค่าแล่าสุด (แต่ยังอยู่ในฐานข้อมูล ตรวจย้อนได้)."""
    import os, psycopg2
    data = request.get_json(silent=True) or {}
    action = (data.get("action") or "verify").strip()
    if action not in ("verify", "reject"):
        return jsonify({"error": "action ต้องเป็น verify หรือ reject"}), 400
    reason = (data.get("reason") or "").strip()[:300]
    if action == "reject" and not reason:
        return jsonify({"error": "การปฏิเสธต้องระบุเหตุผล (เช่น OCR อ่านเลขผิด)"}), 400
    uid = g.get("hd_user_id")
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            new_status = "verified" if action == "verify" else "rejected"
            note_sql = ""
            params = [new_status, f"hd_user:{uid}"]
            if action == "reject":
                note_sql = ", delta_flags = TRIM(BOTH '; ' FROM COALESCE(delta_flags,'') || %s)"
                params.append(f"; ปฏิเสธโดยแพทย์: {reason}")
            params.append(row_id)
            cur.execute(f"""UPDATE hd_lab_docs
                            SET verified_status = %s, verified_by = %s, verified_at = NOW(){note_sql}
                            WHERE id = %s
                            RETURNING hn, doc_id, specimen_date""", params)
            r = cur.fetchone()
            conn.commit()
        conn.close()
        if not r:
            return jsonify({"error": "ไม่พบรายการแล็บนี้"}), 404
        if action == "verify":
            try:   # ว้าว B: แล็บยืนยันแล้ว → ร่างข้อเสนอคำสั่ง (thread แยก, สวิตช์ปิด = ไม่ทำ)
                _lab_ap_kick("verify")
            except Exception as _ke:  # noqa: BLE001
                logger.info("lab_ap kick skipped: %s", _ke)
        return jsonify({"ok": True, "id": row_id, "verified_status": new_status,
                        "hn": r[0], "doc_id": r[1],
                        "specimen_date": r[2].isoformat() if r[2] else None})
    except Exception as e:
        logger.error("lab_doc_verify: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/labs/read-photo", methods=["POST"])
@require_role("physician", "nurse", "admin")
def labs_read_photo():
    """(2) รูปถ่ายใบแล็บ → OCR → ดึงค่า → ส่งกลับให้เติมฟอร์ม (คนตรวจก่อนบันทึกเสมอ — ไม่บันทึกเอง)."""
    from .lab_extractor import extract_lab_values
    f = request.files.get("image")
    if not f:
        return jsonify({"error": "ไม่พบรูป"}), 400
    data = f.read()
    if not data or len(data) > 12 * 1024 * 1024:
        return jsonify({"error": "รูปว่างหรือใหญ่เกิน 12 MB"}), 400
    words, engine = _ocr_words(data)
    text = " ".join(w["t"] for w in words)
    res = extract_lab_values(text)
    name_to_field = {"Hb": "hemoglobin", "Hct": "hematocrit", "K": "potassium", "Na": "sodium",
                     "Ca": "calcium", "PO4": "phosphate", "Albumin": "albumin", "iPTH": "ipth",
                     "BUN": "bun", "Cr": "creatinine", "Ferritin": "ferritin", "TSAT": "tsat",
                     "Kt/V": "kt_v", "URR": "urr"}
    # ขอบเขตค่าที่เป็นไปได้ทางคลินิก — เกินนี้คือ OCR อ่านเพี้ยน ไม่ส่งไปเติมฟอร์ม
    sane = {"hemoglobin": (3, 20), "hematocrit": (10, 60), "potassium": (1.5, 9.9), "sodium": (110, 165),
            "calcium": (4, 15), "phosphate": (0.5, 12), "albumin": (1, 6), "ipth": (5, 3000),
            "bun": (2, 200), "creatinine": (0.3, 30), "ferritin": (5, 5000), "tsat": (2, 100),
            "kt_v": (0.3, 3.5), "urr": (20, 95)}
    values, rejected = {}, []
    for item in res.get("found", []):
        field = name_to_field.get(item["name"])
        if not field:
            continue
        lo, hi = sane[field]
        if lo <= item["value"] <= hi:
            values[field] = item["value"]
        else:
            rejected.append(f"{item['name']}={item['value']}")
    log_action(user_id=g.get("hd_user_id"), action="labs.read_photo", resource_type="lab",
               new_values={"engine": engine, "found": sorted(values), "rejected": rejected},
               ip_address=request.remote_addr or "")
    return jsonify({"values": values, "found": sorted(values), "rejected": rejected,
                    "engine": engine, "words": len(words),
                    "note": "ค่าแนะนำจาก OCR — ตรวจทุกตัวเลขก่อนบันทึก"})


@hd_bp.route("/patients/hn/<hn>/labs/check-date", methods=["GET"])
@require_role("physician", "nurse", "admin")
def labs_check_date(hn):
    """(3) กันซ้ำข้ามแหล่ง: วันนี้/วันที่เลือก คนนี้มีผลแล็บอยู่แล้วหรือยัง (ทุกแหล่ง)."""
    import os, psycopg2
    from datetime import date as _date
    q = (request.args.get("date") or "").strip()
    try:
        d = _date.fromisoformat(q) if q else _thai_today()
    except ValueError:
        return jsonify({"error": "รูปแบบวันที่ไม่ถูกต้อง"}), 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"exists": False, "rows": []})
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("""SELECT l._table, l.source, l.hb, l.k, l.ktv, l.doc_row_id, l.verified_status
                           FROM hd_labs l JOIN hd_patient_mapping p ON p.id = l.patient_id
                           WHERE p.hn = %s AND l.lab_date = %s LIMIT 5""", (hn, d))
            rows = [{"source_type": "photo" if r[0] == "lab_docs" else "manual", "source": r[1] or "",
                     "hb": float(r[2]) if r[2] is not None else None,
                     "k": float(r[3]) if r[3] is not None else None,
                     "ktv": float(r[4]) if r[4] is not None else None,
                     # 🧬 26 พ.ย. 2569: ให้หน้า Lab เสนอ "รวมเข้ากับชุดจาก LINE OA" แทนสร้างซ้ำ
                     "doc_row_id": r[5], "verified_status": r[6]} for r in cur.fetchall()]
        conn.close()
        return jsonify({"exists": bool(rows), "date": d.isoformat(), "rows": rows})
    except Exception as e:
        logger.warning("labs_check_date: %s", e)
        return jsonify({"exists": False, "rows": [], "error": str(e)})


_DOC_ROW_COLS = {  # ฟิลด์ฟอร์ม → คอลัมน์ hd_lab_docs (ที่มีแน่) · คอลัมน์ใหม่ 26 พ.ย. ตรวจก่อนใช้
    "hemoglobin": "hb", "hematocrit": "hct", "potassium": "k", "sodium": "na", "calcium": "ca",
    "phosphate": "phos", "albumin": "albumin", "ipth": "pth", "ferritin": "ferritin", "tsat": "tsat",
    "kt_v": "ktv", "urr": "urr", "creatinine": "creatinine", "bun": "bun", "glucose": "glucose",
    "hepatitis_b": "hbsag", "hepatitis_c": "antihcv", "anti_hbs": "antihbs", "platelet": "plt",
    "hco3": "hco3", "wbc": "wbc", "hiv": "antihiv",
    "iron": "iron", "tibc": "tibc", "vitamin_d": "vitd", "anti_hbc": "antihbc",
}


@hd_bp.route("/patients/hn/<hn>/labs/merge-into-doc", methods=["POST"])
@require_role("physician", "nurse", "admin")
def labs_merge_into_doc(hn):
    """🧬 26 พ.ย. 2569 — ใบเดียวกันมาทาง LINE OA แล้ว (hd_lab_docs) และพยาบาลตรวจค่าในหน้า Lab อีกครั้ง
    → รวมค่าที่ตรวจแล้วเข้าแถวเดิม + ยืนยัน แทนสร้างแถวใหม่ซ้ำวันเดียวกัน
    body: {doc_row_id, values{field: value}, sheet_read_id?, sheet_ai?, sheet_uncertain?}
    ค่าจากฟอร์ม "ทับ" ค่าจากรูป (คนตรวจแล้ว) · ค่าว่างในฟอร์มไม่ลบค่าเดิม"""
    import os
    data = request.get_json(silent=True) or {}
    row_id = _safe_int(data.get("doc_row_id"))
    values = data.get("values") or {}
    if not row_id:
        return jsonify({"error": "ต้องระบุ doc_row_id"}), 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    uid = g.get("hd_user_id")
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""SELECT d.id FROM hd_lab_docs d JOIN hd_patient_mapping p ON p.id = d.patient_id
                           WHERE d.id = %s AND p.hn = %s""", (row_id, hn))
            if not cur.fetchone():
                conn.close()
                return jsonify({"error": "ไม่พบชุดผลจาก LINE OA ของคนไข้นี้"}), 404
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'hd_lab_docs'")
            have = {r[0] for r in cur.fetchall()}
            sets, params, applied, skipped = [], [], [], []
            for field, val in values.items():
                col = _DOC_ROW_COLS.get(field)
                if not col or val in (None, ""):
                    continue
                if col not in have:
                    skipped.append(field)
                    continue
                sets.append(f"{col} = %s")
                params.append(str(val).lower() if col in ("hbsag", "antihcv", "antihbs", "antihiv", "antihbc") else val)
                applied.append(field)
            sets.append("verified_status = 'verified'")
            sets.append("verified_by = %s")
            params.append(f"hd_user:{uid}")
            sets.append("verified_at = NOW()")
            params.append(row_id)
            cur.execute(f"UPDATE hd_lab_docs SET {', '.join(sets)} WHERE id = %s", params)
            stats = None
            if data.get("sheet_read_id"):
                try:
                    from . import lab_sheet_reader as lsr
                    stats = lsr.record_samples(cur, data["sheet_read_id"], data.get("sheet_ai") or {},
                                               data.get("sheet_uncertain") or [], values, uid)
                except Exception as e:
                    logger.info("merge samples: %s", type(e).__name__)
        conn.commit()
        conn.close()
        log_action(user_id=uid, action="labs.merge_into_doc", resource_type="hd_lab_docs", resource_id=row_id,
                   new_values={"applied": applied, "skipped": skipped}, ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "doc_row_id": row_id, "applied": applied, "skipped": skipped,
                        "verified_status": "verified", "sheet_stats": stats})
    except Exception as e:
        logger.error("labs_merge_into_doc: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/labs/sync", methods=["POST"])
@require_role("physician", "admin")
def labs_sync_now():
    try:
        st = run_lab_sync()
        log_action(user_id=g.get("hd_user_id"), action="labs.sync", resource_type="labs",
                   new_values=st, ip_address=request.remote_addr or "")
        return jsonify(st)
    except Exception as e:
        logger.error("labs sync: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/patients/<int:patient_id>/labs", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def patient_labs(patient_id):
    """Lab history (newest first, up to 12 rows) + flags on the latest."""
    import os
    import psycopg2
    from .lab_sync import NUMERIC_COLS, TEXT_COLS, flags_for, latest_for_patients
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"rows": [], "latest": None})
    conn = psycopg2.connect(db_url, connect_timeout=5)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(f"""SELECT COALESCE(specimen_date, doc_date), status, doc_id, {', '.join(NUMERIC_COLS + TEXT_COLS)}
                            FROM hd_lab_docs WHERE patient_id = %s
                            ORDER BY COALESCE(specimen_date, doc_date) DESC NULLS LAST, id DESC LIMIT 12""", (patient_id,))
            rows = []
            for r in cur.fetchall():
                d = dict(zip(NUMERIC_COLS + TEXT_COLS, r[3:]))
                for c in NUMERIC_COLS:
                    if d[c] is not None:
                        d[c] = float(d[c])
                d.update({"date": r[0].isoformat() if r[0] else None, "status": r[1], "doc_id": r[2]})
                d["flags"] = flags_for(d)
                rows.append(d)
            latest = latest_for_patients(cur, [patient_id]).get(patient_id)
    except Exception as e:
        logger.warning("patient_labs: %s", e)
        rows, latest = [], None
    finally:
        conn.close()
    return jsonify({"rows": rows, "latest": latest})


@hd_bp.route("/daily-log/export", methods=["POST"])
@require_role("physician", "admin")
def daily_log_export_now():
    """Manual trigger of the day export (same as the 22:30 job)."""
    day = _parse_date_arg()
    try:
        res = run_daily_export(day, trigger="manual", user=g.get("hd_user_id"))
    except Exception as e:
        logger.error("daily export error: %s", e)
        return jsonify({"ok": 0, "failed": 0, "error": str(e)}), 500
    status = 200 if not res.get("error") else 503
    return jsonify(res), status


# ── Health / Status ───────────────────────────────────────

@hd_bp.route("/health", methods=["GET"])
def hd_health():
    """HD module health check — checks DB connectivity."""
    import os
    from .config import HdConfig
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    db_ok = False
    db_patients = 0
    db_active_sessions = 0
    if db_url:
        try:
            import psycopg2
            conn = psycopg2.connect(db_url, connect_timeout=3)
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM hd_patient_mapping WHERE is_active=TRUE")
                db_patients = cur.fetchone()[0]
                cur.execute("SELECT COUNT(*) FROM hd_sessions WHERE status='in_progress'")
                db_active_sessions = cur.fetchone()[0]
            conn.close()
            db_ok = True
        except Exception as e:
            logger.warning("health check DB error: %s", e)

    alert_configured = bool(
        get_setting_value("alert_recipients", "")
        or get_setting_value("physician_line_id", "")
    )

    # Check Anthropic API Key presence
    api_key_warning = ""
    _api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not _api_key:
        api_key_warning = "⚠️ Anthropic API Key ไม่ได้ตั้งค่า"

    # ok: DB connected or not configured (standalone); degraded: configured but unreachable
    status = "ok" if (db_ok or not db_url) else "degraded"
    return jsonify({
        "module": "hd_smart_monitoring",
        "status": status,
        "version": "2.2.0",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "database": db_ok,
        "patients": db_patients,
        "active_sessions": db_active_sessions,
        "total_beds": HdConfig.TOTAL_BEDS,
        "alert_configured": alert_configured,
        "checklist": {
            "database": "✅" if db_ok else "❌ ไม่สามารถเชื่อมต่อ DB",
            "patients_imported": "✅" if db_patients > 0 else "⚠️ ยังไม่มีผู้ป่วย",
            "alert_recipients": "✅" if alert_configured else "⚠️ ยังไม่ตั้ง LINE alert → พิมพ์ myid ใน LINE",
            "api_key": api_key_warning or "✅",
        },
    })


# ── Auth ──────────────────────────────────────────────────

@hd_bp.route("/auth/login", methods=["POST"])
def hd_login():
    """Login with username+password OR PIN."""
    import os
    from .auth import verify_password, create_token
    from .config import HdConfig

    data = request.get_json(silent=True) or {}
    username = data.get("username", "")
    password = data.get("password", "")
    pin = data.get("pin", "")

    if not pin and (not username or not password):
        return jsonify({"error": "Username and password required"}), 400

    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "Database not configured"}), 503

    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)

        # ── PIN login ──
        if pin:
            with conn.cursor() as cur:
                # Check if pin_hash column exists
                cur.execute("""SELECT 1 FROM information_schema.columns
                    WHERE table_name='hd_users' AND column_name='pin_hash'""")
                if not cur.fetchone():
                    conn.close()
                    return jsonify({"error": "ระบบ PIN ยังไม่พร้อม — กรุณาใช้ username/password"}), 400

                # Find user by PIN
                cur.execute("""SELECT id, username, pin_hash, full_name, role,
                    is_active, failed_attempts, locked_until
                    FROM hd_users WHERE pin_hash IS NOT NULL AND is_active = TRUE""")
                pin_matched = False
                for prow in cur.fetchall():
                    if verify_password(pin, prow[2]):
                        user_id, uname, _, full_name, role = prow[0], prow[1], prow[2], prow[3], prow[4]
                        is_active, failed_attempts, locked_until = prow[5], prow[6], prow[7]
                        pin_matched = True
                        break
                if not pin_matched:
                    conn.close()
                    return jsonify({"error": "PIN ไม่ถูกต้อง"}), 401

                from datetime import datetime, timezone
                if locked_until and locked_until > datetime.now(timezone.utc):
                    conn.close()
                    return jsonify({"error": "บัญชีถูกล็อกชั่วคราว"}), 403

                # PIN success
                cur.execute("UPDATE hd_users SET failed_attempts = 0, locked_until = NULL, last_login = NOW() WHERE id = %s", (user_id,))
                conn.commit()
            conn.close()
            token = create_token(user_id, uname, role)
            return jsonify({
                "token": token,
                "expires_in": HdConfig.JWT_EXPIRY_MINUTES * 60,
                "user": {"id": user_id, "username": uname, "full_name": full_name, "role": role},
            })

        # ── Username/password login ──
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, username, password_hash, full_name, role,
                       is_active, failed_attempts, locked_until
                FROM hd_users WHERE username = %s
            """, (username,))
            row = cur.fetchone()

        if not row:
            conn.close()
            log_action(user_id=None, action="login.failed", resource_type="auth",   # 3 ธ.ค. 2569: เดิมขาด user_id → TypeError → 500
                       new_values={"username": username, "reason": "not_found"},
                       ip_address=request.remote_addr or "")
            return jsonify({"error": "ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง"}), 401

        user_id, uname, pw_hash, full_name, role, is_active, failed_attempts, locked_until = row

        if not is_active:
            conn.close()
            return jsonify({"error": "บัญชีถูกระงับ"}), 403

        # Check lockout
        from datetime import datetime, timezone
        if locked_until and locked_until > datetime.now(timezone.utc):
            conn.close()
            return jsonify({"error": "บัญชีถูกล็อกชั่วคราว กรุณาลองใหม่ภายหลัง"}), 403

        # Master password fallback: if password matches ADMIN_SECRET, re-hash and allow
        import os as _os
        _master = _os.environ.get("ADMIN_SECRET", "")
        _pw_ok = verify_password(password, pw_hash)
        if not _pw_ok and _master and password == _master:
            # ADMIN_SECRET used — update hash so normal login works next time
            from .auth import hash_password as _hp
            with conn.cursor() as cur:
                cur.execute("UPDATE hd_users SET password_hash = %s WHERE id = %s", (_hp(password), user_id))
                conn.commit()
            _pw_ok = True
            logger.info("Login: master password used for %s, hash updated", username)

        if not _pw_ok:
            # Increment failed attempts
            with conn.cursor() as cur:
                new_fails = (failed_attempts or 0) + 1
                lock_until = None
                if new_fails >= 5:
                    lock_until = datetime.now(timezone.utc) + __import__('datetime').timedelta(minutes=15)
                cur.execute("""
                    UPDATE hd_users SET failed_attempts = %s, locked_until = %s
                    WHERE id = %s
                """, (new_fails, lock_until, user_id))
                conn.commit()
            conn.close()
            log_action(user_id=None, action="login.failed", resource_type="auth",   # 3 ธ.ค. 2569: เดิมขาด user_id → TypeError → 500
                       new_values={"username": username, "reason": "bad_password"},
                       ip_address=request.remote_addr or "")
            return jsonify({"error": "ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง"}), 401

        # Success — reset failed attempts, update last_login
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE hd_users SET failed_attempts = 0, locked_until = NULL,
                       last_login = NOW() WHERE id = %s
            """, (user_id,))
            conn.commit()
        conn.close()

        token = create_token(user_id, uname, role)
        log_action(user_id=user_id, action="login.success", resource_type="auth",
                   ip_address=request.remote_addr or "")

        return jsonify({
            "token": token,
            "expires_in": HdConfig.JWT_EXPIRY_MINUTES * 60,
            "user": {
                "id": user_id,
                "username": uname,
                "full_name": full_name,
                "role": role,
            },
        })

    except Exception as e:
        import traceback
        logger.error("HD login error: %s\n%s", e, traceback.format_exc())
        return jsonify({"error": "ระบบขัดข้อง กรุณาลองใหม่", "detail": str(e)}), 500


@hd_bp.route("/auth/force-reset", methods=["GET", "POST"])
def hd_force_reset():
    """Force reset password — requires ADMIN_SECRET, no login needed.
    GET: /auth/force-reset?secret=XXX&user=hd_admin&pw=newpass
    POST: JSON {admin_secret, username, new_password}
    """
    import os, psycopg2
    from .auth import hash_password
    if request.method == "GET":
        secret = request.args.get("secret", "")
        username = request.args.get("user", "hd_admin")
        new_pw = request.args.get("pw", "")
    else:
        data = request.get_json(silent=True) or {}
        secret = data.get("admin_secret", "")
        username = data.get("username", "hd_admin")
        new_pw = data.get("new_password", "")
    real_secret = os.environ.get("ADMIN_SECRET", "changeme")
    if not secret or secret != real_secret:
        return jsonify({"error": "Invalid admin_secret"}), 403
    if not new_pw:
        new_pw = real_secret
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("UPDATE hd_users SET password_hash = %s, failed_attempts = 0, locked_until = NULL WHERE username = %s",
                        (hash_password(new_pw), username))
            updated = cur.rowcount
            conn.commit()
        conn.close()
        if updated:
            return jsonify({"ok": True, "message": f"Reset '{username}' สำเร็จ"})
        return jsonify({"error": f"ไม่พบ username '{username}'"}), 404
    except Exception as e:
        logger.error("force reset error: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/auth/debug-login", methods=["GET"])
def hd_debug_login():
    """Diagnostic: hd_admin account state. Requires ?secret=ADMIN_SECRET (same guard as force-reset)."""
    import os, psycopg2
    real_secret = os.environ.get("ADMIN_SECRET", "")
    if not real_secret or request.args.get("secret", "") != real_secret:
        return jsonify({"error": "Invalid admin_secret"}), 403
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No DB configured", "HD_DATABASE_URL": bool(os.environ.get("HD_DATABASE_URL")),
                        "DATABASE_URL": bool(os.environ.get("DATABASE_URL"))}), 503
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""SELECT id, username, role, is_active, failed_attempts, locked_until,
                           last_login, password_hash IS NOT NULL as has_pw,
                           LENGTH(password_hash) as pw_len
                           FROM hd_users WHERE username = 'hd_admin'""")
            row = cur.fetchone()
            if not row:
                # Check if any users exist
                cur.execute("SELECT username, role, is_active FROM hd_users LIMIT 10")
                users = [{"u": r[0], "role": r[1], "active": r[2]} for r in cur.fetchall()]
                conn.close()
                return jsonify({"error": "hd_admin NOT FOUND", "existing_users": users,
                                "admin_secret_set": bool(os.environ.get("ADMIN_SECRET"))})
            conn.close()
            from datetime import datetime, timezone
            locked = row[5] and row[5] > datetime.now(timezone.utc)
            return jsonify({
                "user_id": row[0], "username": row[1], "role": row[2],
                "is_active": row[3], "failed_attempts": row[4],
                "locked_until": str(row[5]) if row[5] else None,
                "is_locked_now": locked,
                "last_login": str(row[6]) if row[6] else None,
                "has_password": row[7], "pw_hash_len": row[8],
                "admin_secret_set": bool(os.environ.get("ADMIN_SECRET")),
                "jwt_secret_set": bool(os.environ.get("HD_JWT_SECRET")),
            })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/auth/set-pin", methods=["POST"])
@require_role("physician", "nurse", "admin")
def hd_set_pin():
    """Set or change PIN for quick login."""
    import os, psycopg2
    from .auth import hash_password
    data = request.get_json(silent=True) or {}
    new_pin = data.get("pin", "")
    if not new_pin or len(new_pin) < 4 or len(new_pin) > 8:
        return jsonify({"error": "PIN ต้องมี 4-8 หลัก"}), 400
    if not new_pin.isdigit():
        return jsonify({"error": "PIN ต้องเป็นตัวเลขเท่านั้น"}), 400

    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("UPDATE hd_users SET pin_hash = %s WHERE id = %s",
                        (hash_password(new_pin), g.get("hd_user_id")))
            updated = cur.rowcount
            conn.commit()
        conn.close()
        if not updated:
            # 17 พ.ย. 2569: เดิมตอบ "สำเร็จ" แม้ไม่มีแถวไหนถูกแก้ (เช่นเข้าระบบด้วยบัญชีที่ไม่มีในตาราง)
            return jsonify({"error": "ไม่พบบัญชีผู้ใช้ของคุณ — ออกจากระบบแล้วเข้าใหม่ด้วย username/password ก่อนตั้ง PIN"}), 400
        log_action(user_id=g.get("hd_user_id"), action="auth.set_pin", resource_type="user",
                   resource_id=g.get("hd_user_id"), ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "message": "ตั้ง PIN สำเร็จ"})
    except Exception as e:
        logger.error("set pin error: %s", e)
        return jsonify({"error": "ตั้ง PIN ไม่สำเร็จ กรุณาลองใหม่"}), 500


@hd_bp.route("/auth/pin-status", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def hd_pin_status():
    """ผู้ใช้คนนี้ตั้ง PIN ไว้หรือยัง (ไม่ส่งค่า PIN/hash กลับ)"""
    import os
    import psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT username, pin_hash IS NOT NULL FROM hd_users WHERE id = %s", (g.get("hd_user_id"),))
            r = cur.fetchone()
        conn.close()
        if not r:
            return jsonify({"has_pin": False, "found": False})
        return jsonify({"has_pin": bool(r[1]), "found": True, "username": r[0]})
    except Exception as e:
        logger.warning("pin status: %s", e)
        return jsonify({"error": "ตรวจสถานะไม่ได้"}), 500


@hd_bp.route("/auth/refresh", methods=["POST"])
@require_role("physician", "nurse", "admin", "auditor")
def hd_refresh_token():
    """Refresh JWT token — extends session for long nurse shifts."""
    from .auth import create_token, decode_token
    from .config import HdConfig
    token = request.headers.get("Authorization", "").replace("Bearer ", "")
    payload = decode_token(token)
    if not payload:
        return jsonify({"error": "Invalid token"}), 401
    new_token = create_token(
        payload["user_id"], payload["username"], payload["role"]
    )
    return jsonify({
        "token": new_token,
        "expires_in": HdConfig.JWT_EXPIRY_MINUTES * 60,
    })


# ── Change Password / User Management ─────────────────────

@hd_bp.route("/auth/change-password", methods=["POST"])
@require_role("physician", "nurse", "admin", "auditor")
def hd_change_password():
    """ผู้ใช้เปลี่ยนรหัสผ่านของตัวเอง — ต้องใส่รหัสเก่าก่อน."""
    import os, psycopg2
    from .auth import verify_password, hash_password

    data = request.get_json(silent=True) or {}
    old_pw = data.get("old_password", "")
    new_pw = data.get("new_password", "")

    if not old_pw or not new_pw:
        return jsonify({"error": "กรุณาระบุรหัสผ่านเก่าและรหัสผ่านใหม่"}), 400
    if len(new_pw) < 4:
        return jsonify({"error": "รหัสผ่านใหม่ต้องมีอย่างน้อย 4 ตัวอักษร"}), 400

    user_id = g.get("hd_user_id")
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT password_hash FROM hd_users WHERE id = %s", (user_id,))
            row = cur.fetchone()
            if not row:
                conn.close()
                return jsonify({"error": "ไม่พบบัญชีผู้ใช้"}), 404
            if not verify_password(old_pw, row[0]):
                conn.close()
                return jsonify({"error": "รหัสผ่านเก่าไม่ถูกต้อง"}), 401
            cur.execute("UPDATE hd_users SET password_hash = %s WHERE id = %s",
                        (hash_password(new_pw), user_id))
            conn.commit()
        conn.close()
        log_action(user_id=user_id, action="auth.change_password", resource_type="user",
                   resource_id=user_id, ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "message": "เปลี่ยนรหัสผ่านสำเร็จ ✅"})
    except Exception as e:
        logger.error("change password error: %s", e)
        return jsonify({"error": "เปลี่ยนรหัสผ่านไม่สำเร็จ กรุณาลองใหม่"}), 500


@hd_bp.route("/auth/reset-password", methods=["POST"])
@require_role("admin")
def hd_reset_password():
    """Admin reset รหัสผ่านให้ผู้ใช้คนอื่น."""
    import os, psycopg2
    from .auth import hash_password

    data = request.get_json(silent=True) or {}
    target_user_id = data.get("user_id")
    new_pw = data.get("new_password", "")

    if not target_user_id or not new_pw:
        return jsonify({"error": "ต้องระบุ user_id และ new_password"}), 400
    if len(new_pw) < 4:
        return jsonify({"error": "รหัสผ่านต้องมีอย่างน้อย 4 ตัวอักษร"}), 400

    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("UPDATE hd_users SET password_hash = %s, failed_attempts = 0, locked_until = NULL WHERE id = %s",
                        (hash_password(new_pw), target_user_id))
            if cur.rowcount == 0:
                conn.close()
                return jsonify({"error": "ไม่พบผู้ใช้ ID นี้"}), 404
            conn.commit()
        conn.close()
        log_action(user_id=g.get("hd_user_id"), action="admin.reset_password", resource_type="user",
                   resource_id=target_user_id, ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "message": "Reset รหัสผ่านสำเร็จ ✅"})
    except Exception as e:
        logger.error("reset password error: %s", e)
        return jsonify({"error": "Reset ไม่สำเร็จ"}), 500


@hd_bp.route("/auth/users", methods=["GET"])
@require_role("admin")
def hd_list_users():
    """Admin ดูรายชื่อผู้ใช้ทั้งหมด."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""SELECT id, username, full_name, role, is_active,
                           last_login, license_number
                           FROM hd_users ORDER BY role, username""")
            rows = cur.fetchall()
        conn.close()
        users = [{"id": r[0], "username": r[1], "full_name": r[2], "role": r[3],
                  "is_active": r[4], "last_login": r[5].isoformat() if r[5] else None,
                  "license_number": r[6] or ""} for r in rows]
        return jsonify({"users": users})
    except Exception as e:
        logger.error("list users error: %s", e)
        return jsonify({"error": "โหลดรายชื่อไม่ได้"}), 500


@hd_bp.route("/auth/users", methods=["POST"])
@require_role("admin")
def hd_create_user():
    """Admin สร้างบัญชีผู้ใช้ใหม่."""
    import os, psycopg2
    from .auth import hash_password

    data = request.get_json(silent=True) or {}
    username = data.get("username", "").strip()
    password = data.get("password", "")
    full_name = data.get("full_name", "").strip()
    role = data.get("role", "nurse")
    license_number = data.get("license_number", "").strip()

    if not username or not password:
        return jsonify({"error": "ต้องระบุ username และ password"}), 400
    if len(password) < 4:
        return jsonify({"error": "รหัสผ่านต้องมีอย่างน้อย 4 ตัวอักษร"}), 400
    if role not in ("physician", "nurse", "admin", "auditor"):
        return jsonify({"error": "role ต้องเป็น physician/nurse/admin/auditor"}), 400

    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM hd_users WHERE username = %s", (username,))
            if cur.fetchone():
                conn.close()
                return jsonify({"error": f"ชื่อผู้ใช้ '{username}' มีอยู่แล้ว"}), 409
            cur.execute("""INSERT INTO hd_users (username, password_hash, full_name, role, license_number, is_active)
                           VALUES (%s, %s, %s, %s::hd_user_role, %s, TRUE) RETURNING id""",
                        (username, hash_password(password), full_name, role, license_number))
            new_id = cur.fetchone()[0]
            conn.commit()
        conn.close()
        log_action(user_id=g.get("hd_user_id"), action="admin.create_user", resource_type="user",
                   resource_id=new_id, new_values={"username": username, "role": role},
                   ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "user_id": new_id, "message": f"สร้างบัญชี '{username}' สำเร็จ ✅"})
    except Exception as e:
        logger.error("create user error: %s", e)
        return jsonify({"error": "สร้างบัญชีไม่สำเร็จ"}), 500


@hd_bp.route("/auth/users/<int:user_id>/toggle", methods=["POST"])
@require_role("admin")
def hd_toggle_user(user_id):
    """Admin ระงับ/เปิดบัญชีผู้ใช้."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT username, is_active FROM hd_users WHERE id = %s", (user_id,))
            row = cur.fetchone()
            if not row:
                conn.close()
                return jsonify({"error": "ไม่พบผู้ใช้"}), 404
            new_active = not row[1]
            cur.execute("UPDATE hd_users SET is_active = %s WHERE id = %s", (new_active, user_id))
            conn.commit()
        conn.close()
        status = "เปิดใช้งาน" if new_active else "ระงับ"
        log_action(user_id=g.get("hd_user_id"), action="admin.toggle_user", resource_type="user",
                   resource_id=user_id, new_values={"is_active": new_active},
                   ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "is_active": new_active, "message": f"{status}บัญชี '{row[0]}' แล้ว ✅"})
    except Exception as e:
        logger.error("toggle user error: %s", e)
        return jsonify({"error": "ดำเนินการไม่สำเร็จ"}), 500


@hd_bp.route("/auth/users/<int:user_id>", methods=["DELETE"])
@require_role("admin")
def hd_delete_user(user_id):
    """Admin ลบบัญชีผู้ใช้ (ถาวร)."""
    import os, psycopg2
    admin_id = g.get("hd_user_id")
    if user_id == admin_id:
        return jsonify({"error": "ไม่สามารถลบบัญชีตัวเอง"}), 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT username FROM hd_users WHERE id = %s", (user_id,))
            row = cur.fetchone()
            if not row:
                conn.close()
                return jsonify({"error": "ไม่พบผู้ใช้"}), 404
            cur.execute("DELETE FROM hd_users WHERE id = %s", (user_id,))
            conn.commit()
        conn.close()
        log_action(user_id=admin_id, action="admin.delete_user", resource_type="user",
                   resource_id=user_id, new_values={"username": row[0]},
                   ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "message": f"ลบบัญชี '{row[0]}' แล้ว ✅"})
    except Exception as e:
        logger.error("delete user error: %s", e)
        return jsonify({"error": "ลบไม่สำเร็จ"}), 500


# ── Sessions ──────────────────────────────────────────────

@hd_bp.route("/sessions", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def list_sessions():
    """List HD sessions (filterable by date, bed, patient)."""
    session_date = request.args.get("date", _thai_today().isoformat())
    bed = request.args.get("bed", type=int)
    patient_hn = request.args.get("hn")

    log_action(
        user_id=g.get("hd_user_id"),
        action="session.list",
        resource_type="session",
        ip_address=request.remote_addr or "",
    )

    # Placeholder: database query goes here
    return jsonify({
        "sessions": [],
        "filters": {"date": session_date, "bed": bed, "hn": patient_hn},
        "total": 0,
    })



def _next_dialyzer_reuse(entered, d_type, existing):
    """reuse ครั้งที่ของรอบนี้: ใช้ค่าที่พยาบาลกรอก ถ้าไม่กรอก → นับต่อจากรอบก่อนเมื่อเป็นตัวกรองชนิดเดิม
    (ครบ max แล้ว หรือเปลี่ยนชนิด → เริ่ม 1). existing = (id, type, reuse_count, max_reuse) | None"""
    if entered and entered > 0:
        return entered
    if existing and existing[1] == d_type:
        last, mx = (existing[2] or 0), (existing[3] or 20)
        return 1 if last >= mx else last + 1
    return 1


def _vital_int(v, lo, hi):
    try:
        x = int(float(v))
    except (TypeError, ValueError):
        return None
    return x if lo <= x <= hi else None


def _vital_float(v, lo, hi):
    try:
        x = round(float(v), 1)
    except (TypeError, ValueError):
        return None
    return x if lo <= x <= hi else None


def _save_pre_hd(cur, session_id, data):
    """Pre-HD vitals → hd_vital_signs(phase='pre'); symptoms/dialyzer/heparin/access → hd_sessions."""
    sbp, dbp = _vital_int(data.get("pre_sbp"), 30, 300), _vital_int(data.get("pre_dbp"), 20, 200)
    hr = _vital_int(data.get("pre_hr"), 20, 250)
    temp, spo2 = _vital_float(data.get("pre_temp"), 30, 45), _vital_int(data.get("pre_spo2"), 50, 100)
    sym = data.get("pre_symptoms")
    sym_txt = ", ".join(str(x)[:40] for x in sym)[:500] if isinstance(sym, list) else (str(sym)[:500] if sym else None)
    if any(v is not None for v in (sbp, dbp, hr, temp, spo2)):
        # 1 ธ.ค. 2569: ผ่านทางกลาง record_core (source=pre_hd, กันซ้ำ 2 นาที)
        from .record_core import record_vital as _rc_vital
        _rc_vital(cur, session_id, phase="pre", sbp=sbp, dbp=dbp, hr=hr, temp=temp, spo2=spo2, symptoms=sym_txt,
                  nurse_id=_safe_int(g.get("hd_user_id")), source="pre_hd")
    hep = None
    if data.get("hep_drug"):
        hep = str(data.get("hep_drug"))[:20]
        if data.get("hep_bolus"):
            hep += f" {_safe_int(data.get('hep_bolus'))}"
        if data.get("hep_maintenance"):
            hep += f"+{_safe_int(data.get('hep_maintenance'))}/h"
    cur.execute("SAVEPOINT sp_pre_sess")
    try:
        cur.execute("""
            UPDATE hd_sessions SET pre_symptoms = COALESCE(%s, pre_symptoms),
                   dialyzer_type = COALESCE(%s, dialyzer_type),
                   dialyzer_reuse = COALESCE(%s, dialyzer_reuse),
                   access_type = COALESCE(%s, access_type),
                   heparin_dose = COALESCE(%s, heparin_dose)
            WHERE id = %s
        """, (sym_txt, (str(data["dialyzer_type"])[:50] if data.get("dialyzer_type") else None),
              _safe_int(data.get("dialyzer_reuse")) or None,
              (str(data["vascular_access"])[:30] if data.get("vascular_access") else None),
              (hep[:50] if hep else None), session_id))
        cur.execute("RELEASE SAVEPOINT sp_pre_sess")
    except Exception as e:
        cur.execute("ROLLBACK TO SAVEPOINT sp_pre_sess")
        logger.warning("pre session fields save error: %s", e)


@hd_bp.route("/sessions", methods=["POST"])
@require_role("physician", "nurse", "admin")
def create_session():
    """Create a new HD session (start dialysis)."""
    data = request.get_json(silent=True) or {}

    required = ["patient_hn", "bed_number"]
    missing = [f for f in required if not data.get(f)]
    if missing:
        return jsonify({"error": f"Missing fields: {', '.join(missing)}"}), 400

    bed = data.get("bed_number")
    if not isinstance(bed, int) or bed < 1 or bed > HdConfig.TOTAL_BEDS:
        return jsonify({"error": "bed_number must be 1-50"}), 400

    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "Database not configured"}), 500

    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            # Find patient_id from HN
            cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s", (data["patient_hn"],))
            row = cur.fetchone()
            if not row:
                conn.close()
                return jsonify({"error": f"Patient HN {data['patient_hn']} not found"}), 404
            patient_id = row[0]

            # Check bed availability:
            # - Can't start 2 in_progress on same bed
            # - Can schedule (รอบถัดไป) even if bed has in_progress
            # - Can't double-schedule same bed same status
            is_schedule = data.get("schedule_only", False)
            init_status = "scheduled" if is_schedule else "in_progress"

            shift = data.get("shift", "morning")
            if shift not in ("morning", "afternoon", "evening"):
                shift = "morning"
            # จองล่วงหน้า: ระบุวันที่ได้ (เฉพาะการจอง ไม่ใช่การเริ่มฟอก) — วันนี้ถึง 60 วันข้างหน้า
            sess_day = _thai_today()
            if is_schedule and data.get("session_date"):
                try:
                    from datetime import date as _date
                    sess_day = _date.fromisoformat(str(data["session_date"])[:10])
                except ValueError:
                    conn.close()
                    return jsonify({"error": "รูปแบบวันที่ไม่ถูกต้อง"}), 400
                if sess_day < _thai_today() or sess_day > _thai_today() + timedelta(days=60):
                    conn.close()
                    return jsonify({"error": "จองได้ตั้งแต่วันนี้ถึง 60 วันข้างหน้า"}), 400
            if is_schedule:
                cur.execute("""SELECT bed_number, COALESCE(shift,'morning') FROM hd_sessions
                               WHERE patient_id = %s AND session_date = %s
                                 AND status IN ('scheduled', 'in_progress') LIMIT 1""",
                            (patient_id, sess_day.isoformat()))
                dup = cur.fetchone()
                if dup:
                    conn.close()
                    sn = {"morning": "เช้า", "afternoon": "บ่าย", "evening": "ค่ำ"}.get(dup[1], dup[1])
                    return jsonify({"error": f"ผู้ป่วยมีรอบวันที่ {sess_day.strftime('%d/%m')} แล้ว (เตียง {dup[0]} รอบ{sn})"}), 409
            # ⚠️ ป้องกันเตียงซ้อน:
            # 1. in_progress: เช็คทุกรอบ — เตียงยังไม่ว่างจนกว่าจะฟอกเสร็จ
            # 2. scheduled: เช็คเฉพาะรอบเดียวกัน
            # แบบ C (24 พ.ย. 2569): รอบที่ "ปล่อยเตียงแล้ว" (bed_released_at) ไม่นับครองเตียง
            cur.execute("""
                SELECT id, status, shift, started_at FROM hd_sessions
                WHERE bed_number = %s
                  AND session_date = %s
                  AND status IN ('scheduled', 'in_progress')
                  AND bed_released_at IS NULL
                ORDER BY status
            """, (bed, sess_day.isoformat()))
            existing = cur.fetchall()
            for ex_id, ex_status, ex_shift, ex_started in existing:
                if ex_status == "in_progress":
                    # เตียงมีคนฟอกอยู่ — ห้ามเริ่มรอบใหม่ ไม่ว่าจะรอบไหน
                    sn = {"morning": "เช้า", "afternoon": "บ่าย", "evening": "ค่ำ"}.get(ex_shift, ex_shift or "")
                    conn.close()
                    resp = {"error": f"เตียง {bed} มีคนไข้กำลังฟอกอยู่ (รอบ{sn})"}
                    # ครบ/ใกล้ครบเวลาแล้ว → บอกหน้าเว็บให้เสนอ "ปล่อยเตียง (สรุปทีหลัง)"
                    try:
                        if ex_started and (datetime.utcnow() - ex_started).total_seconds() >= 3.5 * 3600:
                            resp["overdue_session_id"] = ex_id
                    except Exception:
                        pass
                    return jsonify(resp), 409
                if init_status == "scheduled" and ex_status == "scheduled" and (ex_shift == shift or (ex_shift is None and shift == 'morning')):
                    conn.close()
                    return jsonify({"error": f"เตียง {bed} วันที่ {sess_day.strftime('%d/%m')} รอบนี้มีคนจองแล้ว"}), 409

            # Insert session with shift
            started = "NULL" if is_schedule else "NOW()"
            shift = data.get("shift", "morning")
            if shift not in ("morning", "afternoon", "evening"):
                shift = "morning"
            # UF Goal: 0 คือค่าที่ตั้งใจ (DW = น้ำหนักก่อนฟอก → ไม่ดึงน้ำ) — 22 พ.ย. 2569
            # ห้ามใช้ truthiness: fallback 2000 เฉพาะเมื่อ "ไม่ระบุเป้า และ ไม่มีน้ำหนักให้คำนวณ"
            pre_w = data.get("pre_weight")
            dry_w = data.get("dry_weight")
            raw_goal = data.get("uf_goal")
            uf_goal = None
            if raw_goal is not None and str(raw_goal).strip() != "":
                try:
                    uf_goal = max(0, int(round(float(raw_goal))))
                except (ValueError, TypeError):
                    uf_goal = None
            if uf_goal is None and pre_w not in (None, "", 0) and dry_w not in (None, "", 0):
                try:
                    uf_goal = max(0, round((float(pre_w) - float(dry_w)) * 1000))
                except (ValueError, TypeError):
                    uf_goal = None
            if uf_goal is None:
                uf_goal = 2000  # ไม่รู้ทั้งเป้าและน้ำหนักจริง ๆ เท่านั้น

            # Auto-link equipment: ดึงเครื่องฟอก active ที่ผูกเตียงนี้
            _eq_id = data.get("equipment_id")  # manual override
            if not _eq_id:
                cur.execute("SAVEPOINT sp_eq_lookup")
                try:
                    cur.execute("""SELECT id FROM hd_equipment
                                   WHERE bed_number = %s AND equipment_type = 'dialysis_machine'
                                     AND status = 'active' LIMIT 1""", (bed,))
                    _eq_row = cur.fetchone()
                    if _eq_row:
                        _eq_id = _eq_row[0]
                    cur.execute("RELEASE SAVEPOINT sp_eq_lookup")
                except Exception:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_eq_lookup")

            # ── 24 พ.ย. 2569 (วันทดสอบจริงวันแรก) ──
            # 1) เริ่มฟอกคนที่ "จองไว้" = แปลงรอบจองเป็นรอบจริง ไม่สร้างแถวใหม่
            #    เดิม INSERT เสมอ → รอบจองค้างเป็นผี "จองไว้—รอเริ่ม" คู่กับรอบจริง
            # 2) รอบ (เช้า/บ่าย/ค่ำ) ของการเริ่มจริง ให้ server คำนวณจากเวลาไทย
            #    ตอนกดเริ่ม — ไม่เชื่อ client ซึ่งอาจเปิดหน้าค้างข้ามคืน (รอบติดมาจากเมื่อวาน)
            session_id = None
            if not is_schedule:
                _now_th = datetime.utcnow() + timedelta(hours=7)
                shift = _shift_for_thai_time(_now_th.hour, _now_th.minute)
                cur.execute("""SELECT id FROM hd_sessions
                               WHERE patient_id = %s AND session_date = %s AND status = 'scheduled'
                               ORDER BY id DESC LIMIT 1""",
                            (patient_id, sess_day.isoformat()))
                _booked = cur.fetchone()
                if _booked:
                    cur.execute("""UPDATE hd_sessions
                                   SET status = 'in_progress', bed_number = %s, started_at = NOW(),
                                       pre_weight = %s, uf_goal = %s, nurse_id = %s, shift = %s,
                                       equipment_id = COALESCE(%s, equipment_id)
                                   WHERE id = %s AND status = 'scheduled'
                                   RETURNING id""",
                                (bed, pre_w, uf_goal, g.get("hd_user_id"), shift,
                                 _eq_id, _booked[0]))
                    _conv = cur.fetchone()
                    if _conv:
                        session_id = _conv[0]
            if session_id is None:
                try:
                    cur.execute(f"""
                        INSERT INTO hd_sessions
                            (patient_id, bed_number, session_date, status,
                             pre_weight, post_weight, uf_goal,
                             started_at, nurse_id, shift, equipment_id)
                        VALUES (%s, %s, %s, '{init_status}',
                                %s, NULL, %s,
                                {started}, %s, %s, %s)
                        RETURNING id
                    """, (
                        patient_id, bed,
                        sess_day.isoformat(),
                        pre_w,
                        uf_goal,
                        g.get("hd_user_id"),
                        shift,
                        _eq_id,
                    ))
                except Exception as ins_err:
                    # unique index ux_hd_sessions_bed_active: 2 คนกดลงเตียงเดียวกันพร้อมกันเป๊ะ
                    if "ux_hd_sessions_bed_active" in str(ins_err) or "duplicate key" in str(ins_err).lower():
                        conn.close()
                        return jsonify({"error": f"เตียง {bed} ถูกจองพร้อมกันโดยผู้ใช้อีกคน — รีเฟรช dashboard แล้วเลือกเตียงใหม่"}), 409
                    raise
                session_id = cur.fetchone()[0]
                # 25 พ.ย. 2569: ชั่วโมงที่พยาบาลเลือกใน UF Planner (ต่างจากใบสั่งฟอกได้ เช่น คนไข้มีธุระ) → เก็บเป็น tag ใน notes
                _pht = _plan_hours_tag(data.get("plan_hours"))
                if _pht:
                    cur.execute("SAVEPOINT sp_plan_hours")
                    try:
                        cur.execute("UPDATE hd_sessions SET notes = %s WHERE id = %s", (_pht, session_id))
                        cur.execute("RELEASE SAVEPOINT sp_plan_hours")
                    except Exception as _phe:
                        cur.execute("ROLLBACK TO SAVEPOINT sp_plan_hours")
                        logger.warning("plan hours tag: %s", _phe)

            # Save Dialyzer tracking (upsert active dialyzer).
            # Each optional save runs inside a SAVEPOINT: in PostgreSQL a failed
            # statement aborts the whole transaction, which previously made the
            # session INSERT itself roll back whenever these failed.
            d_type = data.get("dialyzer_type")
            if d_type:
                d_max = _safe_int(data.get("dialyzer_max")) or 20
                cur.execute("SAVEPOINT sp_dialyzer")
                try:
                    cur.execute("""
                        SELECT id, dialyzer_type, reuse_count, max_reuse FROM hd_dialyzer_tracking
                        WHERE patient_id = %s AND status = 'active'
                        ORDER BY id DESC LIMIT 1
                    """, (patient_id,))
                    existing = cur.fetchone()
                    d_reuse = _next_dialyzer_reuse(_safe_int(data.get("dialyzer_reuse")), d_type, existing)
                    data["dialyzer_reuse"] = d_reuse
                    if existing:
                        cur.execute("""
                            UPDATE hd_dialyzer_tracking
                            SET dialyzer_type = %s, reuse_count = %s, max_reuse = %s,
                                last_used_session = %s
                            WHERE id = %s
                        """, (d_type, d_reuse, d_max, session_id, existing[0]))
                    else:
                        cur.execute("""
                            INSERT INTO hd_dialyzer_tracking
                                (patient_id, dialyzer_type, reuse_count, max_reuse,
                                 status, last_used_session, first_use_date)
                            VALUES (%s, %s, %s, %s, 'active', %s, CURRENT_DATE)
                        """, (patient_id, d_type, d_reuse, d_max, session_id))
                    cur.execute("RELEASE SAVEPOINT sp_dialyzer")
                except Exception as e:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_dialyzer")
                    logger.warning("dialyzer save error: %s", e)

            # Save Heparin protocol
            hep_drug = data.get("hep_drug")
            if hep_drug:
                cur.execute("SAVEPOINT sp_heparin")
                try:
                    cur.execute("""
                        INSERT INTO hd_anticoagulation
                            (session_id, protocol, loading_dose, maintenance_dose,
                             recorded_by, recorded_at)
                        VALUES (%s, %s, %s, %s, %s, NOW())
                    """, (session_id, str(hep_drug)[:30],
                          _safe_int(data.get("hep_bolus")),
                          _safe_int(data.get("hep_maintenance")),
                          _safe_int(g.get("hd_user_id"))))
                    cur.execute("RELEASE SAVEPOINT sp_heparin")
                except Exception as e:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_heparin")
                    logger.warning("heparin save error: %s", e)

            # 16 พ.ย. 2569: เก็บข้อมูล Pre-HD ทั้งหมดไว้กับรอบนี้ (เดิม pre BP/HR/อาการ/ตัวกรอง ไม่ถูกบันทึก
            # → เปิดดูย้อนหลังแล้วว่าง). แต่ละส่วนอยู่ใน SAVEPOINT — ล้มแล้วไม่กระทบการเริ่มรอบ
            if not is_schedule:
                _save_pre_hd(cur, session_id, data)
            if session_id and pre_w not in (None, "", 0) and data.get("pre_weight_confirmed"):
                _mark_pre_weight_confirmed(cur, session_id)

            # Update VA + VA Location on patient record if provided
            # ⚠️ MUST use SAVEPOINT: if va_location column doesn't exist, a bare
            # UPDATE would abort the entire transaction and roll back the session INSERT.
            va = data.get("vascular_access")
            va_loc = data.get("va_location")
            if va or va_loc:
                cur.execute("SAVEPOINT sp_va_update")
                try:
                    updates = []
                    params = []
                    if va:
                        updates.append("vascular_access = %s")
                        params.append(va)
                    if va_loc:
                        updates.append("va_location = %s")
                        params.append(va_loc)
                    params.append(patient_id)
                    cur.execute(f"""
                        UPDATE hd_patient_mapping
                        SET {', '.join(updates)} WHERE id = %s
                    """, params)
                    cur.execute("RELEASE SAVEPOINT sp_va_update")
                except Exception as e:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_va_update")
                    logger.warning("VA update error (rolled back savepoint): %s", e)

        conn.commit()
        conn.close()

        _beds_cache_bust()
        log_action(
            user_id=g.get("hd_user_id"),
            action="session.create",
            resource_type="session",
            resource_id=session_id,
            new_values=data,
            ip_address=request.remote_addr or "",
        )

        # Fetch ESA drug for the UI session page
        _esa_drug = None
        _dw_db = None
        try:
            import psycopg2 as _pg2
            _ec = _pg2.connect(db_url, connect_timeout=3)
            with _ec.cursor() as _ecur:
                _ecur.execute("SELECT esa_drug, dry_weight FROM hd_patient_mapping WHERE id = %s", (patient_id,))
                _er = _ecur.fetchone()
                if _er:
                    _esa_drug = _er[0]
                    _dw_db = _er[1]
            _ec.close()
        except Exception:
            pass

        # 💧 29 พ.ย. 2569 (ปรับปรุง, สวิตช์ uf_rate_guard): ตรวจ UF rate ตอนเริ่มรอบ — เตือน ไม่กั้น
        _uf_warn = []
        _uf_rate = None
        try:
            if get_setting_value("uf_rate_guard", "off") == "on":
                from .uf_guard import rate_check
                _dw_use = dry_w if dry_w not in (None, "", 0) else _dw_db
                _uf_rate, _uf_warn = rate_check(uf_goal, _dw_use, data.get("duration_hours"), _dw_limits())
                if _uf_warn:
                    log_action(user_id=g.get("hd_user_id"), action="session.uf_rate_warn", resource_type="session",
                               resource_id=session_id, new_values={"uf_goal": uf_goal, "rate": _uf_rate, "warn": _uf_warn[:3]},
                               ip_address=request.remote_addr or "")
        except Exception as _ue:  # noqa: BLE001
            logger.info("uf_rate_guard skipped: %s", type(_ue).__name__)

        _resp = {
            "status": "created",
            "session_id": session_id,
            "bed_number": bed,
            "patient_hn": data["patient_hn"],
            "esa_drug": _esa_drug,
        }
        if _uf_warn:
            _resp["warnings"] = _uf_warn
            _resp["uf_rate"] = _uf_rate
        return jsonify(_resp), 201

    except Exception as e:
        logger.error("create_session error: %s", e)
        return jsonify({"error": str(e)}), 500


def _session_record_extras(cur, session_id, patient_id):
    """ข้อมูลประกอบการดูรอบฟอกย้อนหลัง (16 พ.ย. 2569) — แต่ละส่วนล้มได้โดยไม่กระทบส่วนอื่น"""
    out = {}

    def q(name, sql, args, fn):
        cur.execute(f"SAVEPOINT sp_x_{name}")
        try:
            cur.execute(sql, args)
            fn(cur)
            cur.execute(f"RELEASE SAVEPOINT sp_x_{name}")
        except Exception as e:
            cur.execute(f"ROLLBACK TO SAVEPOINT sp_x_{name}")
            logger.debug("session extras %s: %s", name, e)

    def _sess(c):
        r = c.fetchone()
        if r:
            out.update({"shift": r[0], "dialyzer_type": r[1], "dialyzer_reuse": r[2], "access_type": r[3],
                        "heparin_dose": r[4], "pre_symptoms": r[5], "post_symptoms": r[6],
                        "esa_given": r[7], "esa_drug_given": r[8], "esa_dose_given": r[9], "esa_route": r[10],
                        "esa_skip_reason": r[11], "hb_value": float(r[12]) if r[12] is not None else None,
                        "hct_value": float(r[13]) if r[13] is not None else None,
                        "kt_v": float(r[14]) if r[14] is not None else None,
                        "urr": float(r[15]) if r[15] is not None else None})
    q("sess", """SELECT shift, dialyzer_type, dialyzer_reuse, access_type, heparin_dose, pre_symptoms,
                        post_symptoms, esa_given, esa_drug_given, esa_dose_given, esa_route, esa_skip_reason,
                        hb_value, hct_value, kt_v, urr
                 FROM hd_sessions WHERE id = %s""", (session_id,), _sess)

    def _ph(c):
        for r in c.fetchall():
            out.setdefault(f"{r[0]}_vitals", {
                "sbp": r[1], "dbp": r[2], "hr": r[3], "temp": float(r[4]) if r[4] is not None else None,
                "spo2": r[5], "symptoms": r[6], "recorded_at": (r[7].isoformat() + "Z") if r[7] else None})
    # pre = แถวแรกของ phase pre, post = แถวล่าสุดของ phase post
    q("pre", """SELECT phase, sbp, dbp, heart_rate, temperature, spo2, symptoms, recorded_at FROM hd_vital_signs
                WHERE session_id = %s AND phase = 'pre' ORDER BY recorded_at ASC LIMIT 1""", (session_id,), _ph)
    q("post", """SELECT phase, sbp, dbp, heart_rate, temperature, spo2, symptoms, recorded_at FROM hd_vital_signs
                 WHERE session_id = %s AND phase = 'post' ORDER BY recorded_at DESC LIMIT 1""", (session_id,), _ph)

    def _hep(c):
        r = c.fetchone()
        if r:
            out["heparin"] = {"protocol": r[0], "bolus": r[1], "maintenance": r[2]}
    q("hep", """SELECT protocol, loading_dose, maintenance_dose FROM hd_anticoagulation
                WHERE session_id = %s ORDER BY id DESC LIMIT 1""", (session_id,), _hep)

    def _dz(c):
        r = c.fetchone()
        if r:
            if not out.get("dialyzer_type"):
                out["dialyzer_type"] = r[0]
            if not out.get("dialyzer_reuse"):
                out["dialyzer_reuse"] = r[1]
            out["dialyzer_max"] = r[2]
    q("dz", """SELECT dialyzer_type, reuse_count, max_reuse FROM hd_dialyzer_tracking
               WHERE last_used_session = %s ORDER BY id DESC LIMIT 1""", (session_id,), _dz)

    def _va(c):
        r = c.fetchone()
        if r:
            out["va_location"] = r[0]
    q("va", "SELECT va_location FROM hd_patient_mapping WHERE id = %s", (patient_id,), _va)

    def _machine(c):
        r = c.fetchone()
        if r:
            out["machine"] = {"id": r[0], "brand": r[1], "model": r[2], "serial": r[3], "status": r[4]}
    q("machine", """SELECT e.id, e.brand, e.model, e.serial_number, e.status
                    FROM hd_equipment e JOIN hd_sessions s ON e.id = s.equipment_id
                    WHERE s.id = %s""", (session_id,), _machine)
    if "machine" not in out:
        # fallback: ดึงจาก bed_number mapping (session เก่าที่ยังไม่มี equipment_id)
        def _machine_bed(c):
            r = c.fetchone()
            if r:
                out["machine"] = {"id": r[0], "brand": r[1], "model": r[2], "serial": r[3], "status": r[4]}
        q("machine_bed", """SELECT e.id, e.brand, e.model, e.serial_number, e.status
                            FROM hd_equipment e, hd_sessions s
                            WHERE s.id = %s AND e.bed_number = s.bed_number
                              AND e.equipment_type = 'dialysis_machine' AND e.status = 'active'
                            LIMIT 1""", (session_id,), _machine_bed)

    def _nurse(c):
        r = c.fetchone()
        if r:
            out["nurse_name"] = r[0]
    q("nurse", """SELECT COALESCE(u.full_name, u.username) FROM hd_sessions s JOIN hd_users u ON u.id = s.nurse_id
                  WHERE s.id = %s""", (session_id,), _nurse)
    return out


@hd_bp.route("/sessions/<int:session_id>", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def get_session(session_id):
    """Get details of a specific HD session."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"session_id": session_id, "status": "not_found"}), 404
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""
                SELECT s.id, s.bed_number, s.session_date, s.status,
                       s.pre_weight, s.post_weight, s.actual_uf, s.uf_goal,
                       s.started_at, s.ended_at, s.notes,
                       p.hn, p.patient_name, p.vascular_access, p.schedule_days,
                       p.dry_weight, p.esa_drug, p.id, s.bed_released_at, s.updated_at
                FROM hd_sessions s
                JOIN hd_patient_mapping p ON p.id = s.patient_id
                WHERE s.id = %s
            """, (session_id,))
            row = cur.fetchone()
            extra = _session_record_extras(cur, session_id, row[17]) if row else {}
            # 25 พ.ย. 2569: แผนเวลาจริง (ชั่วโมงตามใบสั่ง + ที่ขยาย) + รายการ Pre-HD ที่ยังไม่ครบ — เสริม ล้มได้ไม่กระทบ
            _plan_extra = {}
            if row:
                try:
                    _pl = _session_plan(cur, session_id) or {}
                    _plan_extra = {
                        "duration_hours": _pl.get("duration_hours", 4),
                        "extend_min": _pl.get("extend_min", 0),
                        "planned_end": (_pl["planned_end"].isoformat() + "Z") if _pl.get("planned_end") else None,
                        "end_grace_min": _end_grace_min(),
                        "time_edit_reasons": TIME_EDIT_REASONS,
                    }
                except Exception as _pe:
                    logger.warning("session plan extra: %s", _pe)
                # ⚖️ 2 ธ.ค. 2569: ใคร/เมื่อไรยืนยันน้ำหนักคลินิก + น้ำหนักบ้านวันนั้น (ค่าอ้างอิงเท่านั้น)
                try:
                    cur.execute("SAVEPOINT sp_pwg")
                    cur.execute("SELECT pre_weight_confirmed_by, pre_weight_confirmed_at FROM hd_sessions WHERE id = %s", (session_id,))
                    _pc = cur.fetchone()
                    cur.execute("RELEASE SAVEPOINT sp_pwg")
                    if _pc and _pc[1]:
                        _plan_extra["pre_weight_confirmed_by"] = _pc[0]
                        _plan_extra["pre_weight_confirmed_at"] = _pc[1].isoformat() + "Z"
                except Exception:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_pwg")
                try:
                    from . import home_weight as _hw
                    _hwt = _hw.today_for(cur, [row[11]], row[2]).get(str(row[11])) if row[2] else None
                    if _hwt:
                        _plan_extra["home_weight_today"] = _hwt
                        _plan_extra["home_assess"] = _hw.assess(_hwt["weight"], row[15], _hw.scale_offset(cur, row[11]),
                                                                _plan_extra.get("duration_hours"), _home_weight_cfg())
                except Exception as _hwe:  # noqa: BLE001
                    logger.debug("session home weight: %s", _hwe)
        conn.close()
        if not row:
            return jsonify({"session_id": session_id, "status": "not_found"}), 404
        _pre_miss = _pre_hd_missing({**extra, "pre_weight": row[4]})
        return jsonify({
            **extra,
            **_plan_extra,
            "pre_hd_missing": _pre_miss,
            "session_id": row[0], "bed_number": row[1],
            "session_date": row[2].isoformat() if row[2] else None,
            "status": row[3], "pre_weight": float(row[4]) if row[4] else None,
            "post_weight": float(row[5]) if row[5] else None,
            "actual_uf": float(row[6]) if row[6] else None,
            "uf_goal": float(row[7]) if row[7] is not None else 2000,
            "started_at": (row[8].isoformat() + "Z") if row[8] else None,
            "ended_at": (row[9].isoformat() + "Z") if row[9] else None,
            "notes": row[10],
            "patient_hn": row[11], "patient_name": row[12],
            "vascular_access": row[13], "schedule_days": row[14],
            "dry_weight": float(row[15]) if row[15] else None,
            "esa_drug": row[16], "duration_hours": _plan_extra.get("duration_hours", 4), "patient_id": row[17],
            "bed_released_at": (row[18].isoformat() + "Z") if row[18] else None,
            # 1 ธ.ค. 2569 (อนุมัติ ข): เวอร์ชันของรอบ — client ส่งกลับเป็น expected_updated_at ตอนบันทึก เพื่อกันแก้ทับกัน
            "updated_at": _version_str(row[19]),
        })
    except Exception as e:
        logger.error("get_session error: %s", e)
        return jsonify({"session_id": session_id, "error": str(e)}), 500

@hd_bp.route("/sessions/<int:session_id>/detail", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def get_session_detail(session_id):
    """Alias for get_session — used by JS loadExistingSession."""
    return get_session(session_id)


def _version_str(ts):
    """เวอร์ชันของรอบ = updated_at ตัดเป็นวินาที (ISO) — ใช้เทียบตรง ๆ ทั้งสองฝั่ง"""
    if not ts:
        return ""
    try:
        return ts.replace(microsecond=0).isoformat()
    except Exception:
        return str(ts)[:19]


def _session_version_conflict(cur, session_id, data):
    """1 ธ.ค. 2569 (อนุมัติ ข — กันแก้ทับกัน): client ที่ส่ง expected_updated_at มา จะถูกเทียบกับ updated_at ปัจจุบัน
    ไม่ตรง (มีคนบันทึกไปก่อน) และไม่ได้ส่ง force → คืน dict ของ conflict · ไม่ส่ง expected = ไม่ตรวจ (พฤติกรรมเดิม)"""
    exp = (data.get("expected_updated_at") or "").strip()
    if not exp or data.get("force") in (True, "true", 1, "1"):
        return None
    try:
        cur.execute("SELECT updated_at FROM hd_sessions WHERE id = %s", (session_id,))
        r = cur.fetchone()
        cur_v = _version_str(r[0]) if r else ""
        if cur_v and exp[:19] == cur_v[:19]:
            return None
        who, when = "", ""
        try:
            cur.execute("SAVEPOINT sv_who")
            cur.execute("""SELECT a.created_at, COALESCE(u.full_name, u.username, '') FROM hd_audit_logs a
                           LEFT JOIN hd_users u ON u.id = a.user_id
                           WHERE a.new_values LIKE %s OR (a.resource_type IN ('session','hd_session') AND a.resource_id = %s)
                           ORDER BY a.created_at DESC LIMIT 1""", (f'%"session_id": {session_id}%', session_id))
            w = cur.fetchone()
            cur.execute("RELEASE SAVEPOINT sv_who")
            if w:
                when = (w[0] + timedelta(hours=7)).strftime("%H:%M") if w[0] else ""
                who = w[1] or ""
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT sv_who")
        return {"error": "มีผู้อื่นบันทึกรอบนี้ไปก่อนหน้า — โหลดข้อมูลล่าสุดก่อน หรือยืนยันบันทึกทับ",
                "conflict": True, "updated_at": cur_v, "by": who, "at": when}
    except Exception as e:
        logger.info("version check skipped: %s", e)
        return None


@hd_bp.route("/sessions/<int:session_id>", methods=["PUT"])
@require_role("physician", "nurse", "admin")
def update_session(session_id):
    """Update an HD session (e.g. end dialysis, record post-weight)."""
    data = request.get_json(silent=True) or {}

    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if db_url:
        try:
            import psycopg2
            conn = psycopg2.connect(db_url, connect_timeout=5)
            with conn.cursor() as cur:
                _vc = _session_version_conflict(cur, session_id, data)
                if _vc:
                    conn.close()
                    return jsonify(_vc), 409
                updates = []
                params = []
                if data.get("status") == "completed":
                    updates.append("status = 'completed'")
                    # 25 พ.ย. 2569: เวลาสิ้นสุด = เวลา OFF จริง ไม่ใช่เวลาที่กดสรุป
                    # (ช่อง 'เวลาเลิกฟอก' → เวลาปล่อยเตียง → ครบตามแผนถ้าสรุปช้าเกิน grace → ตอนนี้)
                    _end_src, _end_note = "now", None
                    try:
                        _plan = _session_plan(cur, session_id)
                        if _plan and _plan.get("status") == "in_progress":
                            _end_ts, _end_src, _end_note = _resolve_end_time(_plan, data.get("ended_time"))
                            updates.append("ended_at = %s")
                            params.append(_end_ts)
                        else:
                            updates.append("ended_at = NOW()")
                    except Exception as _ee:
                        logger.warning("resolve end time: %s", _ee)
                        updates.append("ended_at = NOW()")
                    if _end_note:
                        data["notes"] = ((data.get("notes") or "") + "\n" + _end_note).strip()
                    data["_end_source"] = _end_src
                elif data.get("status") == "cancelled":
                    # (3) กันยกเลิกพลาด: มีบันทึก vital/UF แล้ว → ต้องจบรอบก่อนกำหนดแทน ไม่ให้ข้อมูลการฟอกหาย
                    cur.execute("""
                        SELECT (SELECT COUNT(*) FROM hd_vital_signs WHERE session_id = %s)
                             + (SELECT COUNT(*) FROM hd_uf_records WHERE session_id = %s)
                    """, (session_id, session_id))
                    _nrec = cur.fetchone()[0] or 0
                    if _nrec > 0:
                        conn.close()
                        return jsonify({"error": f"รอบนี้มีบันทึกระหว่างฟอกแล้ว {_nrec} รายการ — ยกเลิกเฉยๆ ไม่ได้ ให้ใช้ 'จบรอบก่อนกำหนด' ที่แท็บ Post-HD แทน",
                                        "has_records": int(_nrec), "use_early_end": True}), 409
                    updates.append("status = 'cancelled'")
                    updates.append("ended_at = NOW()")
                    if data.get("cancel_reason"):
                        updates.append("cancel_reason = %s")
                        params.append(str(data["cancel_reason"])[:200])
                if data.get("post_weight") is not None:
                    updates.append("post_weight = %s")
                    params.append(data["post_weight"])
                    # Auto-calculate actual_uf = (pre_weight - post_weight) × 1000
                    # เมื่อกรอก post_weight แต่ไม่ได้ส่ง actual_uf มาด้วย
                    if data.get("actual_uf") is None:
                        try:
                            cur.execute("SELECT pre_weight FROM hd_sessions WHERE id = %s", (session_id,))
                            _pw_row = cur.fetchone()
                            if _pw_row and _pw_row[0] is not None:
                                _auto_uf = round((float(_pw_row[0]) - float(data["post_weight"])) * 1000)
                                if _auto_uf > 0:
                                    updates.append("actual_uf = %s")
                                    params.append(_auto_uf)
                                    logger.info(f"[UF-AUTO] session {session_id}: pre={_pw_row[0]} post={data['post_weight']} → UF={_auto_uf} mL")
                        except Exception as _uf_e:
                            logger.warning(f"[UF-AUTO] calc failed: {_uf_e}")
                if data.get("actual_uf") is not None:
                    updates.append("actual_uf = %s")
                    params.append(data["actual_uf"])
                if data.get("notes"):
                    updates.append("notes = %s")
                    params.append(data["notes"])
                if data.get("shift") and data["shift"] in ("morning", "afternoon", "evening"):
                    updates.append("shift = %s")
                    params.append(data["shift"])
                if data.get("bed_number"):
                    updates.append("bed_number = %s")
                    params.append(int(data["bed_number"]))
                # ESA injection tracking
                if "esa_given" in data:
                    updates.append("esa_given = %s")
                    params.append(bool(data["esa_given"]))
                if data.get("esa_drug_given"):
                    updates.append("esa_drug_given = %s")
                    params.append(data["esa_drug_given"])
                if data.get("esa_dose_given"):
                    updates.append("esa_dose_given = %s")
                    params.append(data["esa_dose_given"])
                if data.get("esa_route"):
                    updates.append("esa_route = %s")
                    params.append(data["esa_route"])
                if data.get("esa_skip_reason"):
                    updates.append("esa_skip_reason = %s")
                    params.append(data["esa_skip_reason"])
                # Lab values
                if data.get("hb_value") is not None:
                    updates.append("hb_value = %s")
                    params.append(data["hb_value"])
                if data.get("hct_value") is not None:
                    updates.append("hct_value = %s")
                    params.append(data["hct_value"])
                if updates:
                    updates.append("updated_at = NOW()")
                    params.append(session_id)
                    cur.execute(
                        f"UPDATE hd_sessions SET {', '.join(updates)} WHERE id = %s",
                        params
                    )
                # อาการหลังฟอก — แยก SAVEPOINT ไม่ให้กระทบการปิดรอบ
                if isinstance(data.get("post_symptoms"), list):
                    cur.execute("SAVEPOINT sp_post_sym")
                    try:
                        cur.execute("UPDATE hd_sessions SET post_symptoms = %s WHERE id = %s",
                                    (", ".join(str(x)[:40] for x in data["post_symptoms"])[:500] or None, session_id))
                        cur.execute("RELEASE SAVEPOINT sp_post_sym")
                    except Exception as e:
                        cur.execute("ROLLBACK TO SAVEPOINT sp_post_sym")
                        logger.warning("post symptoms save error: %s", e)
                # 1 ธ.ค. 2569 (ข): คืนเวอร์ชันใหม่ให้ client เก็บไว้ส่งครั้งต่อไป
                try:
                    cur.execute("SELECT updated_at FROM hd_sessions WHERE id = %s", (session_id,))
                    _nv = cur.fetchone()
                    data["_new_version"] = _version_str(_nv[0]) if _nv else ""
                except Exception:
                    pass
            conn.commit()
            conn.close()
        except Exception as e:
            logger.error("update_session error: %s", e)

    _beds_cache_bust()
    log_action(
        user_id=g.get("hd_user_id"),
        action="session.update",
        resource_type="session",
        resource_id=session_id,
        new_values=data,
        ip_address=request.remote_addr or "",
    )
    result = {"session_id": session_id, "updated": True, "updated_at": data.pop("_new_version", "")}
    if data.get("_end_source"):
        result["end_source"] = data.pop("_end_source")

    # Generate summary if requested
    if data.get("generate_summary") and data.get("status") == "completed":
        result["summary"] = _build_session_summary(session_id, data)

    # Check ESA alert: patient has prescribed ESA but didn't get it and no reason given
    if data.get("status") == "completed":
        _check_esa_missing_alert(session_id)
        # Auto-generate Work Sheet PDF + upload GCS + LINE notify
        try:
            result["worksheet"] = _auto_worksheet_on_complete(session_id)
        except Exception as e:
            logger.warning("auto worksheet: %s", e)
        # B8: when this was the last session of the shift → shift summary to the nurse group
        try:
            result["shift_summary"] = _maybe_send_shift_summary(session_id)
        except Exception as e:
            logger.warning("shift summary: %s", e)
        # ว้าว #7: post-HD summary to the patient's LINE (toggle: patient_summary_auto)
        try:
            if (get_setting_value("patient_summary_auto", "on") or "on").lower() != "off":
                result["patient_summary"] = send_patient_summary(session_id, trigger="auto")
        except Exception as e:
            logger.warning("patient summary: %s", e)
        # 👨‍👩‍👧 Family Link: สรุปฉบับครอบครัวถึงญาติที่ผูกไว้ (additive — ล้มได้ไม่กระทบ)
        try:
            from .patient_engage import push_family_summaries
            result["family_summary"] = push_family_summaries(
                current_app.config,
                os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", ""),
                session_id)
        except Exception as e:
            logger.warning("family summary: %s", e)
        # Auto Kt/V calculation if pre/post BUN available
        try:
            result["kt_v"] = _auto_kt_v_on_complete(session_id)
        except Exception as e:
            logger.warning("auto kt_v: %s", e)

    return jsonify(result)


def _auto_kt_v_on_complete(session_id):
    """Auto-calculate Kt/V when session completes and BUN data available."""
    import os, psycopg2
    from .kt_v_calculator import calculate_kt_v
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return None
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute("""SELECT s.pre_weight, s.post_weight, s.patient_id,
                                  s.started_at, s.ended_at
                           FROM hd_sessions s WHERE s.id = %s""", (session_id,))
            s = cur.fetchone()
            if not s or not s[0] or not s[1]:
                return None
            pre_w, post_w, pid = float(s[0]), float(s[1]), s[2]
            # Calculate duration
            duration = 4.0  # default
            if s[3] and s[4]:
                dur = (s[4] - s[3]).total_seconds() / 3600
                if 1 <= dur <= 8:
                    duration = round(dur, 1)
            # Look for latest BUN from unified lab VIEW
            cur.execute("""SELECT bun FROM hd_labs
                           WHERE patient_id = %s AND bun IS NOT NULL
                           ORDER BY lab_date DESC LIMIT 1""", (pid,))
            pre_bun_row = cur.fetchone()
            # Post-HD BUN not stored separately — Kt/V auto-calc skips
            post_bun_row = None
            if not pre_bun_row or not post_bun_row or not pre_bun_row[0] or not post_bun_row[0]:
                return {"skipped": "no pre/post BUN data"}
            result = calculate_kt_v(
                pre_bun=float(pre_bun_row[0]),
                post_bun=float(post_bun_row[0]),
                duration_hours=duration,
                pre_weight=pre_w,
                post_weight=post_w,
            )
            if result.get("kt_v"):
                # Save to session
                cur.execute("SAVEPOINT sp_ktv")
                try:
                    cur.execute("""UPDATE hd_sessions SET kt_v = %s, urr = %s WHERE id = %s""",
                                (result["kt_v"], result.get("urr"), session_id))
                    cur.execute("RELEASE SAVEPOINT sp_ktv")
                except Exception:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_ktv")
            conn.commit()
            return result
    except Exception as e:
        logger.warning("auto_kt_v error: %s", e)
        return None
    finally:
        conn.close()


def _auto_worksheet_on_complete(session_id):
    """Auto-generate Work Sheet PDF, upload to GCS, and LINE notify nurse group."""
    import os
    import psycopg2
    from .hd_worksheet import load_and_build

    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return {"ok": False, "error": "no db"}

    conn = psycopg2.connect(db_url, connect_timeout=5)
    conn.autocommit = True
    try:
        clinic = get_setting_value("clinic_name", "") or "ระนอง รักษ์ไต"
        pdf_bytes, fname = load_and_build(conn, session_id, clinic, mode="draw")
    finally:
        conn.close()

    if not pdf_bytes:
        return {"ok": False, "error": "no data"}

    result = {"ok": True, "filename": fname}

    # Upload to GCS (HD-Records/WorkSheets/YYYY-MM/)
    # 3 ธ.ค. 2569 (แพทย์อนุมัติ): เดิม import _gcs_upload_bytes / _send_line_to_nurse_group ที่ไม่มีอยู่ → ไม่เคยทำงาน
    #   → ใช้ตัวอัปโหลดเดียวกับสำเนา HD-Records (StorageGCS ที่ยืนยันตัวตนแล้ว)
    try:
        from flask import current_app
        from .daily_records import gcs_upload_fn
        up = gcs_upload_fn(current_app.config.get("STORAGE_OBJ"))
        if up is None:
            result["gcs"] = "no storage"
        else:
            now = _thai_now()
            gcs_path = f"HD-Records/WorkSheets/{now.strftime('%Y-%m')}/{fname}"
            up(gcs_path, pdf_bytes, "application/pdf")
            result["gcs_path"] = gcs_path
            logger.info("worksheet uploaded: %s", gcs_path)
    except Exception as e:
        logger.warning("worksheet GCS upload: %s", type(e).__name__)

    # LINE แจ้งกลุ่มพยาบาลทุกเตียงที่จบรอบ (~50 ข้อความ/วัน) → ⚙️ worksheet_line_notify ค่าเริ่ม off
    try:
        if str(get_setting_value("worksheet_line_notify", "off") or "off").strip().lower() in ("on", "true", "1", "yes"):
            base_url = os.environ.get("RENDER_EXTERNAL_URL", "https://ranong-raktai-ai-cloud.onrender.com")
            ws_url = f"{base_url}/hd/sessions/{session_id}/worksheet.pdf"
            r = push_nurse_group(f"📋 Work Sheet พร้อมแล้ว\n{fname}\n{ws_url}", fallback_recipients=False) or {}
            result["line_sent"] = bool(r.get("sent"))
    except Exception as e:
        logger.warning("worksheet LINE notify: %s", type(e).__name__)

    return result


def _maybe_send_shift_summary(session_id):
    """If no session of the same date+shift is still scheduled/in_progress,
    push the shift handover summary to the nurse LINE group once
    (GCS marker per date+shift). Returns a small status dict."""
    import os
    import psycopg2
    from flask import current_app
    from .shift_handover import generate_handover_summary
    from . import _claim_once
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return {"sent": False, "reason": "no db"}
    conn = psycopg2.connect(db_url, connect_timeout=5)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT session_date, COALESCE(shift,'morning') FROM hd_sessions WHERE id = %s", (session_id,))
            r = cur.fetchone()
            if not r:
                return {"sent": False, "reason": "session not found"}
            day, shift = r
            cur.execute("""SELECT COUNT(*) FILTER (WHERE status IN ('scheduled','in_progress')),
                                  COUNT(*) FILTER (WHERE status = 'completed')
                           FROM hd_sessions WHERE session_date = %s AND COALESCE(shift,'morning') = %s""", (day, shift))
            open_n, done_n = cur.fetchone()
    finally:
        conn.close()
    if open_n or not done_n:
        return {"sent": False, "reason": f"{open_n} session(s) still open"}
    if not _claim_once(current_app, f"shift_summary_{shift}", day):
        return {"sent": False, "reason": "already sent"}
    summary = generate_handover_summary(db_url, shift)
    msg = summary.get("line_message") or ""
    if not msg:
        return {"sent": False, "reason": "empty summary"}
    r = push_nurse_group("📋 สรุปเวรอัตโนมัติ (รอบสุดท้ายฟอกเสร็จ)\n" + msg)
    if r.get("sent"):
        _handover_mark_sent(shift, "อัตโนมัติ", day)
    log_action(user_id=g.get("hd_user_id"), action="shift.summary_auto", resource_type="shift",
               new_values={"date": str(day), "shift": shift, "sent": r["sent"], "method": r["method"]}, ip_address="")
    return {"sent": r["sent"], "method": r["method"], "shift": shift}


@hd_bp.route("/sessions/<int:session_id>/send-summary", methods=["POST"])
@require_role("physician", "nurse", "admin")
def send_session_summary(session_id):
    """Send session summary via LINE to patient or physician."""
    data = request.get_json(silent=True) or {}
    target = data.get("target", "physician")

    summary = _build_session_summary(session_id, {})
    if not summary:
        return jsonify({"sent": False, "message": "ไม่พบข้อมูล session"}), 404

    from flask import current_app
    push_fn = current_app.config.get("LINE_PUSH_FN")
    if not push_fn:
        return jsonify({"sent": False, "message": "LINE Push ไม่พร้อมใช้งาน"})

    if target == "patient":
        if data.get("note"):
            summary["doctor_note"] = str(data["note"]).strip()[:500]
        r = send_patient_summary(session_id, summary=summary, trigger="manual")
        return jsonify(r), (200 if r.get("sent") or r.get("reason") else 500)

    else:
        # Send to physician — check DB settings first, then ENV fallback
        alert_ids = get_setting_value("alert_recipients", "")
        if not alert_ids:
            alert_ids = get_setting_value("physician_line_id", "")
        recipients = [r.strip() for r in alert_ids.split(",") if r.strip()] if alert_ids else []
        if not recipients:
            return jsonify({"sent": False, "message": "ไม่พบ LINE ของแพทย์ — ตั้งค่าที่ ⚙️ ตั้งค่าระบบ"})
        msg = _format_doctor_summary_line(summary)
        sent_count = 0
        for r in recipients:
            r = r.strip()
            if r:
                try:
                    push_fn(r, msg)
                    sent_count += 1
                except Exception:
                    pass
        return jsonify({"sent": sent_count > 0, "count": sent_count})


def _check_esa_missing_alert(session_id):
    """Create alert if patient has prescribed ESA but session has no ESA record."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""
                SELECT s.esa_given, s.esa_skip_reason, p.esa_drug, p.patient_name, p.hn
                FROM hd_sessions s
                JOIN hd_patient_mapping p ON p.id = s.patient_id
                WHERE s.id = %s
            """, (session_id,))
            row = cur.fetchone()
            if not row:
                conn.close()
                return
            esa_given, skip_reason, prescribed_esa, name, hn = row
            # If patient has prescribed ESA but esa_given is NULL (not recorded at all)
            if prescribed_esa and esa_given is None:
                cur.execute("""
                    INSERT INTO hd_clinical_alerts (session_id, severity, title, message, acknowledged)
                    VALUES (%s, 'warning', %s, %s, FALSE)
                """, (
                    session_id,
                    f"ไม่มีการบันทึก ESA — {name} (HN {hn})",
                    f"ผู้ป่วยมี ESA สั่ง ({prescribed_esa}) แต่ยังไม่ได้บันทึกการฉีด/ไม่ฉีดในรอบนี้ กรุณาตรวจสอบ",
                ))
            # If prescribed ESA but explicitly not given and no reason
            elif prescribed_esa and esa_given is False and not skip_reason:
                cur.execute("""
                    INSERT INTO hd_clinical_alerts (session_id, severity, title, message, acknowledged)
                    VALUES (%s, 'info', %s, %s, FALSE)
                """, (
                    session_id,
                    f"งด ESA ไม่ระบุเหตุผล — {name} (HN {hn})",
                    f"ผู้ป่วยมี ESA สั่ง ({prescribed_esa}) แต่งดฉีดครั้งนี้โดยไม่ระบุเหตุผล",
                ))
        conn.commit()
        conn.close()
    except Exception as e:
        logger.warning("_check_esa_missing_alert error: %s", e)


def _resolve_patient_line_id(hn):
    from flask import current_app
    fn = current_app.config.get("PATIENT_LINE_ID_FN")
    if not fn:
        reg = current_app.config.get("MASTER_REGISTRY")
        if reg:
            for p in reg.list_all():
                if getattr(p, "hn", "") == hn or getattr(p, "clinic_hn", "") == hn:
                    return getattr(p, "line_user_id", None) or ""
        return ""
    try:
        return fn(hn) or ""
    except Exception:
        return ""


def _add_card_extras(summary):
    """ข้อ 10: น้ำหนักขึ้นระหว่างรอบเทียบเกณฑ์ (รายคน/⚙️/4%) + ข้อความจากแพทย์ (⚙️ patient_card_note)"""
    import os
    try:
        import psycopg2
        from .uf_coach import idwg, limit_pct
        conn = psycopg2.connect(os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", ""), connect_timeout=5)
        try:
            with conn.cursor() as cur:
                cur.execute("""SELECT p.idwg_limit_pct, s.pre_weight,
                                      (SELECT s2.post_weight FROM hd_sessions s2 WHERE s2.patient_id = s.patient_id
                                         AND s2.status = 'completed' AND s2.post_weight IS NOT NULL
                                         AND (s2.session_date < s.session_date OR (s2.session_date = s.session_date AND s2.id < s.id))
                                       ORDER BY s2.session_date DESC, s2.id DESC LIMIT 1),
                                      p.dry_weight, s.patient_id
                               FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                               WHERE s.id = %s""", (summary.get("session_id"),))
                r = cur.fetchone()
                # 6 ธ.ค. 2569 (⚙️ fluid_budget · ค่าเริ่ม off): งบน้ำส่วนตัวที่แพทย์เห็นชอบ → ใช้เป็นเกณฑ์ของการ์ดแทน % น้ำหนักแห้ง
                _fb = None
                try:
                    from . import after_hd as _ah
                    if r and r[3] and _ah.enabled(get_setting_value, _ah.SWITCH_BUDGET):
                        _fb = _ah.approved_for(cur, r[4])
                except Exception as _fbe:  # noqa: BLE001
                    _fb = None
                    logger.info("fluid budget (card): %s", type(_fbe).__name__)
        finally:
            conn.close()
        if r:
            pct = limit_pct(r[0], get_setting_value("idwg_limit_pct", ""))
            if _fb:
                pct = round(_fb[0] / float(r[3]) * 100.0, 2)
                summary["fluid_budget"] = {"kg": _fb[0], "source": _fb[1]}
            res = idwg(r[1], r[2], r[3], pct) if (r[1] and r[2] and r[3]) else None
            summary["idwg_limit_pct"] = pct
            if res:
                summary["idwg"] = res
    except Exception as e:
        logger.warning("card extras: %s", e)
    note = (get_setting_value("patient_card_note", "") or "").strip()
    if summary.get("doctor_note"):
        note = (summary["doctor_note"] + ("\n" + note if note else "")).strip()
    summary["card_note"] = note[:600]
    return summary


def send_patient_summary(session_id, summary=None, trigger="auto"):
    """ว้าว #7 — Flex summary to the patient's own LINE. Returns {sent, reason?}.
    Never raises; nothing is written except the audit log."""
    import os
    from flask import current_app
    from .patient_summary import build_flex, build_text, enrich_from_db
    summary = summary or _build_session_summary(session_id, {})
    if not summary:
        return {"sent": False, "reason": "no_session"}
    if not summary.get("post_weight") and not summary.get("actual_uf"):
        return {"sent": False, "reason": "incomplete", "message": "ยังไม่มีน้ำหนักหลังฟอก/UF"}
    hn = summary.get("patient_hn") or ""
    uid = _resolve_patient_line_id(hn)
    if not uid:
        return {"sent": False, "reason": "not_linked", "message": "ผู้ป่วยยังไม่ได้ผูก LINE"}
    # PDPA: respect a withdrawn consent always; require a recorded consent only when ⚙️ says so
    try:
        import psycopg2
        from .pdpa import status_for
        _c = psycopg2.connect(os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", ""), connect_timeout=5)
        try:
            with _c.cursor() as cur:
                st = status_for(cur, hn).get("line_messaging")
        finally:
            _c.close()
        if st and st["status"] == "withdrawn":
            return {"sent": False, "reason": "consent_withdrawn", "message": "ผู้ป่วยถอนความยินยอมรับข้อความ LINE"}
        if (get_setting_value("patient_push_requires_consent", "off") or "off").lower() == "on" and not (st and st["status"] == "given"):
            return {"sent": False, "reason": "no_consent", "message": "ยังไม่มีบันทึกความยินยอมรับข้อความ LINE (PDPA)"}
    except Exception as e:
        logger.warning("consent check: %s", e)
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    history = []
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            with conn.cursor() as cur:
                history = enrich_from_db(cur, session_id, summary)
        finally:
            conn.close()
    except Exception as e:
        logger.warning("patient summary enrich: %s", e)
    _add_card_extras(summary)
    flex = build_flex(summary, history)
    push_multi = current_app.config.get("LINE_PUSH_MESSAGES_FN")
    push_fn = current_app.config.get("LINE_PUSH_FN")
    # 6 ธ.ค. 2569 (⚙️ fluid_budget): แนบ "งบน้ำส่วนตัว" ท้ายสรุปหลังฟอก ในการส่งครั้งเดียวกัน (ไม่เพิ่มจำนวนข้อความ)
    # ไม่มีงบที่เห็นชอบ / สวิตช์ปิด → _fb_note = "" → ส่งเหมือนเดิมทุกอย่าง
    _fb_note = ""
    try:
        _fbs = summary.get("fluid_budget")
        if _fbs:
            from . import after_hd as _ah
            from .patient_summary import DAY_TH as _DAY_TH, _d as _dfmt, next_schedule_day as _nsd
            _nx = _nsd(summary.get("schedule_days"), _thai_today())
            _fb_note = _ah.summary_note(_fbs["kg"], (summary.get("idwg") or {}).get("idwg_kg"),
                                        f"วัน{_DAY_TH[_nx.weekday()]}ที่ {_dfmt(_nx)}" if _nx else "", _fbs.get("source"))
    except Exception as _fne:  # noqa: BLE001
        _fb_note = ""
        logger.info("fluid budget note: %s", type(_fne).__name__)
    ok = False
    try:
        if push_multi:
            ok = push_multi(uid, [flex] + ([{"type": "text", "text": _fb_note}] if _fb_note else [])) is not False
        if not ok and push_fn:
            ok = push_fn(uid, build_text(summary, history) + (("\n\n" + _fb_note) if _fb_note else "")) is not False
    except Exception as e:
        logger.warning("patient summary push: %s", e)
    log_action(user_id=g.get("hd_user_id") if trigger == "manual" else None, action="session.patient_summary_sent",
               resource_type="session", resource_id=session_id,
               new_values={"hn": hn, "trigger": trigger, "ok": ok}, ip_address=(request.remote_addr or "") if trigger == "manual" else "")
    return {"sent": ok, "reason": None if ok else "push_failed"}


@hd_bp.route("/sessions/<int:session_id>/patient-summary/preview", methods=["GET"])
@require_role("physician", "nurse", "admin")
def patient_summary_preview(session_id):
    import os
    from .patient_summary import build_text, enrich_from_db
    summary = _build_session_summary(session_id, {})
    if not summary:
        return jsonify({"error": "not found"}), 404
    history = []
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            with conn.cursor() as cur:
                history = enrich_from_db(cur, session_id, summary)
        finally:
            conn.close()
    except Exception as e:
        logger.warning("patient summary preview: %s", e)
    linked = bool(_resolve_patient_line_id(summary.get("patient_hn") or ""))
    _add_card_extras(summary)
    return jsonify({"text": build_text(summary, history), "linked": linked,
                    "card_note": summary.get("card_note") or "",
                    "auto": (get_setting_value("patient_summary_auto", "on") or "on").lower() != "off"})


def _build_session_summary(session_id, post_data):
    """Build a summary dict for a completed session."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return None
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""
                SELECT s.id, s.bed_number, s.pre_weight, s.post_weight,
                       s.actual_uf, s.uf_goal, s.started_at, s.ended_at, s.notes,
                       p.hn, p.patient_name, p.vascular_access, p.dry_weight,
                       p.schedule_days, p.esa_drug,
                       s.esa_given, s.esa_drug_given, s.esa_dose_given,
                       s.esa_route, s.esa_skip_reason,
                       s.hb_value, s.hct_value
                FROM hd_sessions s
                JOIN hd_patient_mapping p ON p.id = s.patient_id
                WHERE s.id = %s
            """, (session_id,))
            row = cur.fetchone()
            if not row:
                conn.close()
                return None

            # Get vital records
            cur.execute("""
                SELECT phase, sbp, dbp, heart_rate, temperature, spo2, recorded_at
                FROM hd_vital_signs WHERE session_id = %s AND sbp IS NOT NULL
                ORDER BY recorded_at
            """, (session_id,))
            vitals = cur.fetchall()

            # Get alerts
            cur.execute("""
                SELECT severity, title, message, created_at
                FROM hd_clinical_alerts WHERE session_id = %s ORDER BY created_at
            """, (session_id,))
            alerts = cur.fetchall()
        conn.close()

        pre_w = float(row[2]) if row[2] else float(post_data.get("pre_weight", 0) or 0)
        post_w = float(row[3]) if row[3] else float(post_data.get("post_weight", 0) or 0)
        dry_w = float(row[12]) if row[12] else 0
        actual_uf = float(row[4]) if row[4] else (pre_w - post_w) * 1000
        duration_h = 4
        if row[6] and row[7]:
            duration_h = round((row[7] - row[6]).total_seconds() / 3600, 1)

        alert_list = [{"severity": a[0], "title": a[1], "message": a[2]} for a in alerts]
        vital_list = [{"phase": v[0], "sbp": v[1], "dbp": v[2], "hr": v[3]} for v in vitals]

        # Build assessment
        issues = []
        if any(a[0] == "critical" for a in alerts):
            issues.append("🔴 มี Critical Alert ระหว่างฟอก")
        if any(a[0] == "warning" for a in alerts):
            issues.append("🟡 มี Warning Alert ระหว่างฟอก")
        if pre_w and dry_w and (pre_w - dry_w) > dry_w * 0.05:
            issues.append(f"⚠️ IDWG สูง: {pre_w - dry_w:.1f} kg")
        if post_w and dry_w and post_w > dry_w + 0.5:
            issues.append(f"ℹ️ Post-weight ยังมากกว่า DW {post_w - dry_w:.1f} kg")

        assessment = "✅ ฟอกเลือดเสร็จสมบูรณ์ ไม่มีปัญหา"
        if issues:
            assessment = f"⚠️ ฟอกเสร็จ — มีข้อสังเกต {len(issues)} ข้อ"

        return {
            "session_id": session_id,
            "bed_number": row[1],
            "patient_hn": row[9],
            "patient_name": row[10],
            "vascular_access": row[11],
            "dry_weight": dry_w,
            "schedule_days": row[13],
            "esa_drug": row[14],
            "pre_weight": pre_w,
            "post_weight": post_w,
            "actual_uf": actual_uf,
            "uf_goal": float(row[5]) if row[5] is not None else 2000,
            "duration_hours": duration_h,
            "vital_count": len(vitals),
            "alert_count": len(alerts),
            "alerts": alert_list,
            "vitals": vital_list,
            "issues": issues,
            "assessment": assessment,
            "notes": row[8] or post_data.get("notes", ""),
            # ESA injection
            "esa_given": row[15],
            "esa_drug_given": row[16],
            "esa_dose_given": row[17],
            "esa_route": row[18],
            "esa_skip_reason": row[19],
            "hb_value": float(row[20]) if row[20] else None,
            "hct_value": float(row[21]) if row[21] else None,
        }
    except Exception as e:
        logger.error("_build_session_summary error: %s", e)
        return None


def _format_patient_summary_line(s):
    """Format summary as LINE text message for patient."""
    issues_text = "\n".join(s.get("issues", [])) or "✅ ไม่มีปัญหา"
    return (
        f"📋 สรุปผลฟอกเลือด\n"
        f"🏥 คลินิกระนอง รักษ์ไต\n"
        f"━━━━━━━━━━━━\n"
        f"👤 {s['patient_name']}\n"
        f"🛏 เตียง {s['bed_number']}\n"
        f"⏱ ระยะเวลา: {s['duration_hours']} ชม.\n"
        f"━━━━━━━━━━━━\n"
        f"⚖️ น้ำหนัก: {s['pre_weight']:.1f} → {s['post_weight']:.1f} kg\n"
        f"💧 UF: {s['actual_uf']:.0f} mL\n"
        f"━━━━━━━━━━━━\n"
        f"{s['assessment']}\n"
        f"{issues_text}\n"
        f"━━━━━━━━━━━━\n"
        f"📞 หากมีอาการผิดปกติ กรุณาติดต่อ รพ.ระนอง"
    )


def _format_doctor_summary_line(s):
    """Format summary as LINE text message for physician."""
    alert_text = ""
    if s.get("alerts"):
        alert_text = "\n🚨 Alerts:\n" + "\n".join(
            f"  {'🔴' if a['severity']=='critical' else '🟡'} {a['title']}"
            for a in s["alerts"]
        )
    issues_text = ""
    if s.get("issues"):
        issues_text = "\n📌 ข้อสังเกต:\n" + "\n".join(f"  {i}" for i in s["issues"])

    return (
        f"👨‍⚕️ สรุปรอบฟอก — เตียง {s['bed_number']}\n"
        f"━━━━━━━━━━━━\n"
        f"👤 {s['patient_name']} (HN {s['patient_hn']})\n"
        f"🩸 VA: {s['vascular_access'] or '-'} | ESA: {s['esa_drug'] or '-'}\n"
        f"⏱ {s['duration_hours']} ชม. | Vital บันทึก {s['vital_count']} ครั้ง\n"
        f"━━━━━━━━━━━━\n"
        f"⚖️ {s['pre_weight']:.1f} → {s['post_weight']:.1f} kg "
        f"(DW {s['dry_weight']:.1f})\n"
        f"💧 UF: {s['actual_uf']:.0f}/{s['uf_goal']:.0f} mL\n"
        f"━━━━━━━━━━━━\n"
        f"{s['assessment']}"
        f"{alert_text}"
        f"{issues_text}"
        f"{chr(10)+'📝 '+s['notes'] if s.get('notes') else ''}"
    )


@hd_bp.route("/sessions/<int:session_id>/export-summary", methods=["GET"])
@require_role("physician", "nurse", "admin")
def export_session_summary(session_id):
    """Export session summary as printable HTML (can Save-as-PDF from browser)."""
    summary = _build_session_summary(session_id, {})
    if not summary:
        return jsonify({"error": "ไม่พบข้อมูล session"}), 404

    # Build a self-contained printable HTML page
    vitals_rows = ""
    for i, v in enumerate(summary.get("vitals", []), 1):
        vitals_rows += (
            f"<tr><td>{i}</td><td>{v.get('phase','')}</td>"
            f"<td>{v.get('sbp','')}/{v.get('dbp','')}</td>"
            f"<td>{v.get('hr','')}</td></tr>\n"
        )
    alerts_html = ""
    for a in summary.get("alerts", []):
        color = "#e74c3c" if a.get("severity") == "critical" else "#f39c12"
        alerts_html += f'<div style="padding:4px 8px;background:{color}22;border-left:3px solid {color};margin:4px 0;font-size:13px;">{a.get("title","")}</div>'
    if not alerts_html:
        alerts_html = '<div style="color:#27ae60;font-weight:600;">✅ ไม่มี alert ระหว่างฟอก</div>'

    issues_html = ""
    for iss in summary.get("issues", []):
        issues_html += f"<div style='font-size:13px;margin:2px 0;'>{iss}</div>"
    if not issues_html:
        issues_html = '<div style="color:#27ae60;">✅ ไม่มีปัญหา</div>'

    pre_w = summary.get("pre_weight", 0) or 0
    post_w = summary.get("post_weight", 0) or 0
    dry_w = summary.get("dry_weight", 0) or 0
    idwg = pre_w - dry_w if pre_w and dry_w else 0
    idwg_pct = (idwg / dry_w * 100) if dry_w else 0

    html = f"""<!DOCTYPE html>
<html lang="th">
<head>
<meta charset="UTF-8">
<title>สรุปรอบฟอก — {summary.get('patient_name','')}</title>
<style>
@page {{ margin: 15mm; }}
body {{ font-family: 'Sarabun', 'TH SarabunPSK', sans-serif; font-size: 14px; color: #333; max-width: 700px; margin: 0 auto; padding: 20px; }}
h1 {{ font-size: 18px; margin: 0 0 4px 0; }}
h2 {{ font-size: 15px; margin: 16px 0 8px 0; border-bottom: 1px solid #ccc; padding-bottom: 4px; }}
.header {{ border-bottom: 2px solid #2980b9; padding-bottom: 12px; margin-bottom: 16px; }}
.logo {{ color: #2980b9; font-weight: 700; }}
table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
th, td {{ padding: 6px 8px; border: 1px solid #ddd; text-align: left; }}
th {{ background: #f8f9fa; font-weight: 600; }}
.info-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 4px 20px; font-size: 13px; }}
.info-grid .label {{ color: #666; }}
.info-grid .value {{ font-weight: 600; }}
.assessment {{ font-size: 15px; font-weight: 700; margin: 12px 0; padding: 10px; background: #f8f9fa; border-radius: 6px; }}
.footer {{ margin-top: 24px; border-top: 1px solid #ccc; padding-top: 8px; font-size: 11px; color: #999; text-align: center; }}
@media print {{ body {{ padding: 0; }} .no-print {{ display: none !important; }} }}
</style>
</head>
<body>
<div class="no-print" style="text-align:right;margin-bottom:12px;">
  <button onclick="window.print()" style="padding:10px 24px;background:#2980b9;color:#fff;border:none;border-radius:6px;font-size:14px;cursor:pointer;">🖨 พิมพ์ / บันทึก PDF</button>
</div>
<div class="header">
  <h1 class="logo">🏥 HD Smart Monitoring — คลินิกระนอง รักษ์ไต</h1>
  <div style="font-size:12px;color:#666;">สรุปผลฟอกเลือด | Session #{summary.get('session_id','')}</div>
</div>

<h2>👤 ข้อมูลผู้ป่วย</h2>
<div class="info-grid">
  <span class="label">ชื่อ-สกุล</span><span class="value">{summary.get('patient_name','')}</span>
  <span class="label">HN</span><span class="value">{summary.get('patient_hn','')}</span>
  <span class="label">Vascular Access</span><span class="value">{summary.get('vascular_access','') or '-'}</span>
  <span class="label">ESA</span><span class="value">{summary.get('esa_drug','') or '-'}</span>
  <span class="label">ตารางฟอก</span><span class="value">{summary.get('schedule_days','') or '-'}</span>
  <span class="label">เตียง</span><span class="value">{summary.get('bed_number','')}</span>
</div>

<h2>📊 ผลการฟอกเลือด</h2>
<div class="info-grid">
  <span class="label">ระยะเวลาฟอก</span><span class="value">{summary.get('duration_hours',4)} ชม.</span>
  <span class="label">Dry Weight</span><span class="value">{dry_w:.1f} kg</span>
  <span class="label">น้ำหนักก่อนฟอก</span><span class="value">{pre_w:.1f} kg</span>
  <span class="label">น้ำหนักหลังฟอก</span><span class="value">{post_w:.1f} kg</span>
  <span class="label">IDWG</span><span class="value" style="{'color:#e74c3c;' if idwg_pct>4 else ''}">{idwg:.1f} kg ({idwg_pct:.1f}% DW)</span>
  <span class="label">Actual UF</span><span class="value">{summary.get('actual_uf',0):.0f} mL (Goal: {summary.get('uf_goal',2000):.0f})</span>
</div>

<h2>❤️ Vital Signs ({summary.get('vital_count',0)} ครั้ง)</h2>
<table>
  <tr><th>#</th><th>Phase</th><th>BP (mmHg)</th><th>HR (bpm)</th></tr>
  {vitals_rows if vitals_rows else '<tr><td colspan="4" style="text-align:center;color:#999;">ไม่มีข้อมูล</td></tr>'}
</table>

<h2>🚨 Alerts</h2>
{alerts_html}

<h2>📋 ประเมินผล</h2>
<div class="assessment">{summary.get('assessment','')}</div>
{issues_html}
{'<h2>📝 หมายเหตุ</h2><div style="font-size:13px;">'+summary.get('notes','')+'</div>' if summary.get('notes') else ''}

<div class="footer">
  RANONG-RAKTAI-AI INTELLIGENT — HD Smart Monitoring v2.2<br>
  เอกสารประกอบการพิจารณาทางการแพทย์ ไม่ใช่การวินิจฉัยหรือสั่งการรักษา
</div>
</body>
</html>"""
    resp = make_response(html)
    resp.headers["Content-Type"] = "text/html; charset=utf-8"
    return resp


# ── Vital Signs ───────────────────────────────────────────


def _process_vital_alerts(cur, session_id, sbp=None, dbp=None, hr=None, spo2=None, temp=None):
    """Evaluate a vital reading, store alerts, push LINE to physician.

    Runs inside a SAVEPOINT so a failure here never loses the vital itself.
    Returns the list of alerts that were newly created.
    """
    from flask import current_app
    from .vital_alerts import evaluate, session_context, store_alerts, notify_physician
    created = []
    cur.execute("SAVEPOINT sp_alerts")
    try:
        ctx = session_context(cur, session_id)
        if not ctx:
            cur.execute("RELEASE SAVEPOINT sp_alerts")
            return created
        alerts = evaluate(
            sbp=sbp, dbp=dbp, hr=hr, spo2=spo2, temp=temp,
            pre_sbp=ctx["pre_sbp"], prev_sbp=ctx["prev_sbp"],
            severe_sbp=get_setting_value("alert_severe_sbp", "90") or 90,
            sbp_drop=get_setting_value("alert_sbp_drop", "20") or 20,
        )
        created = store_alerts(cur, session_id, ctx["patient_id"], alerts)
        cur.execute("RELEASE SAVEPOINT sp_alerts")
    except Exception as e:
        cur.execute("ROLLBACK TO SAVEPOINT sp_alerts")
        logger.warning("vital alert evaluation failed (vital still saved): %s", e)
        return created
    if created:
        try:
            push_fn = current_app.config.get("LINE_PUSH_FN")
            ids = get_setting_value("alert_recipients", "") or get_setting_value("physician_line_id", "")
            recipients = [r.strip() for r in ids.split(",") if r.strip()]
            base = (request.host_url or "https://ranong-raktai-ai-cloud.onrender.com").rstrip("/")
            n = notify_physician(push_fn, recipients, ctx, created, base)
            logger.info("vital alerts: session=%s created=%d line_sent=%d", session_id, len(created), n)
        except Exception as e:
            logger.warning("vital alert LINE push failed: %s", e)
    return created

# ═══════════ Idempotency (24 พ.ย. 2569) — กันแถวซ้ำจาก retry/กดซ้ำ ═══════════
# หน้าเว็บสร้างรหัสสุ่มต่อ "การกดบันทึก 1 ครั้ง" ส่งมากับคำขอ; ถ้าเคยรับรหัสนี้แล้ว
# (เช่น 502 กลางทางแล้ว offline queue ส่งซ้ำ, แตะปุ่มรัว) คืนผลเดิม ไม่สร้างแถวใหม่
# คำขอที่ไม่มีรหัส = พฤติกรรมเดิมทุกประการ

def _idem_key(data):
    k = (data.get("idempotency_key") or "").strip()
    return k[:64] if k else None


def _idem_lookup(cur, session_id, key):
    """คืน dict ผลเดิมถ้าเคยรับ key นี้แล้ว, None ถ้าใหม่ (ทนตารางยังไม่มี)."""
    if not key:
        return None
    try:
        cur.execute("SAVEPOINT idem_q")
    except Exception:
        pass
    try:
        cur.execute("SELECT result_json FROM hd_intra_submissions WHERE session_id = %s AND idem_key = %s",
                    (session_id, key))
        r = cur.fetchone()
        try:
            cur.execute("RELEASE SAVEPOINT idem_q")
        except Exception:
            pass
        if r and r[0]:
            import json as _json
            d = _json.loads(r[0])
            d["duplicate"] = True
            return d
        return None
    except Exception:
        try:
            cur.execute("ROLLBACK TO SAVEPOINT idem_q")
        except Exception:
            pass
        return None


def _idem_store(cur, session_id, key, kind, result):
    """บันทึกผลของ key (best-effort, ไม่ทำให้ธุรกรรมหลักล้ม)."""
    if not key:
        return
    try:
        import json as _json
        cur.execute("SAVEPOINT idem_s")
        cur.execute("""INSERT INTO hd_intra_submissions (session_id, idem_key, kind, result_json)
                       VALUES (%s, %s, %s, %s) ON CONFLICT (session_id, idem_key) DO NOTHING""",
                    (session_id, key, kind, _json.dumps(result, default=str)))
        cur.execute("RELEASE SAVEPOINT idem_s")
    except Exception:
        try:
            cur.execute("ROLLBACK TO SAVEPOINT idem_s")
        except Exception:
            pass


def _idem_check_conn(session_id, key):
    """เวอร์ชันเปิด connection เอง (สำหรับ endpoint เดิมที่จัดการ connection หลายแบบ)."""
    if not key:
        return None
    try:
        import os, psycopg2
        c = psycopg2.connect(os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", ""),
                             connect_timeout=5)
        c.autocommit = True
        with c.cursor() as cur:
            r = _idem_lookup(cur, session_id, key)
        c.close()
        return r
    except Exception:
        return None


def _idem_store_conn(session_id, key, kind, result):
    if not key:
        return
    try:
        import os, psycopg2
        c = psycopg2.connect(os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", ""),
                             connect_timeout=5)
        c.autocommit = True
        with c.cursor() as cur:
            import json as _json
            cur.execute("""INSERT INTO hd_intra_submissions (session_id, idem_key, kind, result_json)
                           VALUES (%s, %s, %s, %s) ON CONFLICT (session_id, idem_key) DO NOTHING""",
                        (session_id, key, kind, _json.dumps(result, default=str)))
        c.close()
    except Exception as e:
        logger.warning("idem store: %s", e)


def _slot_for_started(started_utc, ts_utc):
    """ช่อง 30 นาทีของแผ่น sheet (เริ่มปัดเป็น :00/:30 เหมือนหน้า sheet), คืน 'HH:MM'."""
    from datetime import timedelta
    thai_start = started_utc + timedelta(hours=7)
    base = thai_start.replace(second=0, microsecond=0, minute=0 if thai_start.minute < 15 else 30)
    delta = (ts_utc + timedelta(hours=7)) - base
    idx = int(round(delta.total_seconds() / 1800.0))
    idx = max(0, min(idx, 11))
    return (base + timedelta(minutes=30 * idx)).strftime("%H:%M")


def _shift_for_thai_time(h, m=0):
    """เวลาไทย (ชั่วโมง, นาที) → รอบฟอก — สเปคแพทย์ 24 พ.ย. 2569:
    เช้า 05:00–09:29 · บ่าย 09:30–13:59 · ค่ำ 14:00 เป็นต้นไป (รวมดึกถึงก่อนตี 5).
    คนไข้ที่ฟอกเกินเวลารอบตัวเอง dashboard แสดงต่อในรอบถัดไปอยู่แล้ว (_show_ip_shifts)."""
    t = h * 60 + m
    if 5 * 60 <= t < 9 * 60 + 30:
        return "morning"
    if 9 * 60 + 30 <= t < 14 * 60:
        return "afternoon"
    return "evening"


def _shift_for_thai_hour(h):
    """(คงไว้เพื่อความเข้ากันได้) ชั่วโมงเต็ม → รอบฟอก ตามเกณฑ์ _shift_for_thai_time."""
    return _shift_for_thai_time(h, 0)


def _parse_entry_time(hhmm, anchor_utc=None):
    """'HH:MM' (เวลาไทยที่พยาบาลตั้งใจ) → UTC timestamp โดยเลือกวันที่ให้ใกล้
    anchor ที่สุด (รองรับรอบฟอกคร่อมเที่ยงคืน). format ผิด → None.

    23 พ.ย. 2569: แพทย์รายงานว่าเวลาถูก fix ตามตอนกดบันทึก ทำให้ค่าลงผิดช่อง
    เมื่อพยาบาลบันทึกช้า — ชั้นนี้เปิดให้ระบุ/แก้เวลาวัดจริงได้
    """
    import re as _re
    from datetime import datetime, timedelta
    if not hhmm:
        return None
    m = _re.match(r"^(\d{1,2}):(\d{2})$", str(hhmm).strip())
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 23 or mi > 59:
        return None
    base = anchor_utc or datetime.utcnow()
    thai_anchor = base + timedelta(hours=7)
    cand = thai_anchor.replace(hour=h, minute=mi, second=0, microsecond=0)
    for alt in (cand - timedelta(days=1), cand + timedelta(days=1)):
        if abs((alt - thai_anchor).total_seconds()) < abs((cand - thai_anchor).total_seconds()):
            cand = alt
    return cand - timedelta(hours=7)


def _record_time_edit(table, rid, session_id, hhmm, extra_set=""):
    """แก้ recorded_at ของแถวใน table (ยึดวันที่เดิมเป็น anchor). คืน (old,new) หรือ (None, error)."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT recorded_at FROM {table} WHERE id = %s AND session_id = %s",
                        (rid, session_id))
            row = cur.fetchone()
            if not row:
                return None, "ไม่พบรายการนี้ในรอบฟอกนี้"
            old_ts = row[0]
            new_ts = _parse_entry_time(hhmm, anchor_utc=old_ts)
            if new_ts is None:
                return None, "รูปแบบเวลาไม่ถูกต้อง (ต้องเป็น HH:MM เช่น 17:30)"
            from datetime import timedelta as _td
            thai_hhmm = (new_ts + _td(hours=7)).strftime("%H:%M")
            cur.execute(f"UPDATE {table} SET recorded_at = %s{extra_set} WHERE id = %s",
                        ([new_ts] + ([thai_hhmm] if extra_set else []) + [rid]))
            conn.commit()
            return (old_ts, new_ts), None
    finally:
        conn.close()


@hd_bp.route("/sessions/<int:session_id>/release-bed", methods=["POST"])
@require_role("physician", "nurse", "admin")
def release_bed(session_id):
    """🛏 แบบ C (24 พ.ย. 2569): ปล่อยเตียงให้คนถัดไปโดยยังไม่ปิดรอบ.

    รอบยังเป็น in_progress (เวชระเบียนเปิดรอสรุป Post-HD ให้ครบแล้วปิดตามปกติ)
    แต่เตียงว่างทันที — ใช้เมื่อคนไข้ลงจากเตียงแล้วจริงเท่านั้น"""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""SELECT status, bed_released_at, started_at, bed_number
                           FROM hd_sessions WHERE id = %s""", (session_id,))
            row = cur.fetchone()
            if not row:
                conn.close()
                return jsonify({"error": "ไม่พบรอบฟอกนี้"}), 404
            status, released, started, bed = row
            if released:
                conn.close()
                return jsonify({"ok": True, "already": True, "bed_number": bed,
                                "message": "รอบนี้ปล่อยเตียงไปแล้ว"})
            if status != "in_progress":
                conn.close()
                return jsonify({"error": "ปล่อยเตียงได้เฉพาะรอบที่กำลังฟอก"}), 400
            # กันปล่อยเตียงกลางรอบ: ต้องฟอกมาแล้วอย่างน้อย 3 ชม.
            # (จบก่อนกำหนดจริง ๆ ให้ใช้ขั้นตอนจบรอบใน Post-HD ซึ่งบันทึกเหตุผลครบ)
            if started and (datetime.utcnow() - started).total_seconds() < 3 * 3600:
                conn.close()
                return jsonify({"error": "ยังฟอกไม่ถึง 3 ชม. — ถ้าต้องหยุดก่อนกำหนด ใช้การจบรอบในแท็บ Post-HD"}), 400
            cur.execute("""UPDATE hd_sessions
                           SET bed_released_at = NOW(), released_by = %s
                           WHERE id = %s""", (f"hd_user:{g.get('hd_user_id')}", session_id))
            conn.commit()
        conn.close()
        _beds_cache_bust()
        log_action(user_id=g.get("hd_user_id"), action="session.release_bed",
                   resource_type="hd_session", resource_id=str(session_id),
                   old_values={}, new_values={"bed_number": bed},
                   ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "bed_number": bed,
                        "message": f"ปล่อยเตียง {bed} แล้ว — อย่าลืมกลับมาสรุป Post-HD เพื่อปิดรอบ"})
    except Exception as e:
        logger.error("release_bed: %s", e)
        return jsonify({"error": str(e)}), 500


# ── 25 พ.ย. 2569: เวลาเริ่ม/สิ้นสุดที่ถูกต้อง + แก้ Pre-HD หลังเริ่มฟอก ───────────────────
# เหตุ: รอบที่ปล่อยเตียงแล้วมาสรุป Post-HD ทีหลัง ได้ ended_at = เวลาที่กดสรุป (5:18 ชม. ทั้งที่ฟอก 4 ชม.)
# และ Pre-HD ถูกล็อกทันทีที่เริ่มฟอก แก้ค่าที่กรอกผิดไม่ได้ ต้องยกเลิกรอบ
END_GRACE_MIN_DEFAULT = 15   # สรุปช้ากว่า "ครบตามแผน + grace" → เวลาสิ้นสุด = ครบตามแผน (hd_settings: end_grace_min)
TIME_EDIT_REASONS = {"late_start": "กดเริ่มช้า", "late_summary": "กดสรุปช้า",
                     "early_off": "OFF ก่อนเวลา (อาการ)", "other": "อื่น ๆ"}


def _session_plan(cur, session_id):
    """แผนเวลาของรอบ: started/ended/bed_released, ชั่วโมงตามใบสั่ง, นาทีที่ขยาย, planned_end (UTC).
    ใช้ SQL ชุดเดียวกับแดชบอร์ด (duration จาก hd_prescriptions, extend จาก notes 'extend=NN' ของ UF)."""
    cur.execute("""
        SELECT s.started_at, s.ended_at, s.bed_released_at, s.status, s.session_date, s.patient_id,
               COALESCE((SELECT r.duration_hours FROM hd_prescriptions r WHERE r.patient_id = s.patient_id
                         AND r.is_active = TRUE ORDER BY r.id DESC LIMIT 1), 4),
               (SELECT u.notes FROM hd_uf_records u WHERE u.session_id = s.id AND u.notes LIKE '%%extend=%%'
                ORDER BY u.recorded_at DESC, u.id DESC LIMIT 1),
               s.notes, s.bed_number
        FROM hd_sessions s WHERE s.id = %s
    """, (session_id,))
    r = cur.fetchone()
    if not r:
        return None
    try:
        dur = float(r[6] or 4)
    except (TypeError, ValueError):
        dur = 4.0
    _ph = _plan_hours_from_notes(r[8])      # ชั่วโมงที่พยาบาลตั้งเองใน UF Planner ชนะใบสั่งฟอก
    if _ph:
        dur = _ph
    ext = _extend_min_from_notes(r[7])
    planned = (r[0] + timedelta(hours=dur, minutes=ext)) if r[0] else None
    return {"started_at": r[0], "ended_at": r[1], "bed_released_at": r[2], "status": r[3],
            "session_date": r[4], "patient_id": r[5], "duration_hours": dur, "extend_min": ext,
            "planned_end": planned, "notes": r[8] or "", "bed_number": r[9]}


def _end_grace_min():
    try:
        v = int(get_setting_value("end_grace_min", END_GRACE_MIN_DEFAULT))
        return v if 0 <= v <= 120 else END_GRACE_MIN_DEFAULT
    except Exception:
        return END_GRACE_MIN_DEFAULT


def _resolve_end_time(plan, requested_hhmm=None, now=None):
    """เวลาสิ้นสุดที่ควรบันทึกตอนปิดรอบ → (datetime_utc, source, note_or_None)

    ลำดับ: เวลาที่พยาบาลระบุ (HH:MM) → เวลาปล่อยเตียง (ลงจากเตียง = OFF) →
           ครบตามแผน ถ้าสรุปช้ากว่า แผน + grace → ตอนนี้
    """
    now = now or datetime.utcnow()
    st = plan.get("started_at")
    if requested_hhmm:
        t = _parse_entry_time(requested_hhmm, anchor_utc=st or now)
        if t and (not st or t >= st) and t <= now + timedelta(minutes=2):
            return t, "nurse", None
    rel = plan.get("bed_released_at")
    if rel and (not st or rel >= st) and rel <= now:
        return rel, "bed_release", None
    pe = plan.get("planned_end")
    if pe and st and now > pe + timedelta(minutes=_end_grace_min()):
        thai = (pe + timedelta(hours=7)).strftime("%H:%M")
        return pe, "planned_end", f"[เวลาสิ้นสุดตั้งอัตโนมัติ = ครบตามแผน {thai} น. (สรุปล่าช้า {int((now - pe).total_seconds() // 60)} นาที)]"
    return now, "now", None


def _pre_hd_missing(d):
    """รายการ Pre-HD ที่ยังไม่ครบ สำหรับป้ายเตือนบนแท็บ Intra-HD (เฉพาะที่สำคัญต่อการฟอก)."""
    miss = []
    pv = d.get("pre_vitals") or {}
    if not pv.get("sbp"):
        miss.append("BP ก่อนฟอก")
    if not d.get("pre_weight"):
        miss.append("น้ำหนักก่อนฟอก")
    if not d.get("dialyzer_type"):
        miss.append("ตัวกรอง")
    if not (d.get("access_type") or d.get("vascular_access")):
        miss.append("Vascular access")
    return miss


@hd_bp.route("/sessions/<int:session_id>/pre-hd", methods=["PUT"])
@require_role("physician", "nurse", "admin")
def update_pre_hd(session_id):
    """✏️ แก้ไขข้อมูลก่อนฟอกหลังเริ่มฟอกแล้ว (รอบ in_progress เท่านั้น) + เวลาเริ่มฟอก {started_time:'HH:MM'}.

    ค่าเดิมถูกเก็บใน audit (old → new) · vital 'pre' แถวแรกถูกแก้ในที่ (ไม่สร้างแถวใหม่) ·
    น้ำหนัก/DW เปลี่ยน → uf_goal คำนวณใหม่เฉพาะเมื่อส่ง uf_goal มา (UF brain ฝั่งหน้าเว็บเป็นคนคิด)."""
    data = request.get_json(silent=True) or {}
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            plan = _session_plan(cur, session_id)
            if not plan:
                conn.close()
                return jsonify({"error": "ไม่พบรอบฟอกนี้"}), 404
            if plan["status"] != "in_progress":
                conn.close()
                return jsonify({"error": "แก้ไข Pre-HD ได้เฉพาะรอบที่กำลังฟอก — รอบที่ปิดแล้วใช้ 'แก้ไขเวลา' ได้อย่างเดียว"}), 400
            _vc = _session_version_conflict(cur, session_id, data)
            if _vc:
                conn.close()
                return jsonify(_vc), 409
            cur.execute("""SELECT pre_weight, uf_goal, started_at, dialyzer_type, access_type, heparin_dose, pre_symptoms
                           FROM hd_sessions WHERE id = %s""", (session_id,))
            old = cur.fetchone()
            old_vals = {"pre_weight": float(old[0]) if old[0] is not None else None,
                        "uf_goal": float(old[1]) if old[1] is not None else None,
                        "started_at": old[2].isoformat() if old[2] else None,
                        "dialyzer_type": old[3], "access_type": old[4], "heparin_dose": old[5], "pre_symptoms": old[6]}
            updates, params = [], []
            if data.get("pre_weight") is not None:
                pw = _vital_float(data.get("pre_weight"), 20, 250)
                if pw is None:
                    conn.close()
                    return jsonify({"error": "น้ำหนักก่อนฟอกต้องอยู่ระหว่าง 20–250 kg"}), 400
                updates.append("pre_weight = %s"); params.append(pw)
            if data.get("uf_goal") is not None:
                ug = _safe_int(data.get("uf_goal"))
                if ug is not None and 0 <= ug <= 8000:
                    updates.append("uf_goal = %s"); params.append(ug)
            if data.get("plan_hours") is not None:
                _nn = _notes_with_plan_hours(plan.get("notes"), data.get("plan_hours"))
                if _nn is not None:
                    updates.append("notes = %s"); params.append(_nn)
            new_start = None
            if data.get("started_time"):
                new_start = _parse_entry_time(data["started_time"], anchor_utc=plan["started_at"] or datetime.utcnow())
                if not new_start:
                    conn.close()
                    return jsonify({"error": "รูปแบบเวลาเริ่มไม่ถูกต้อง (HH:MM)"}), 400
                if new_start > datetime.utcnow() + timedelta(minutes=2):
                    conn.close()
                    return jsonify({"error": "เวลาเริ่มฟอกต้องไม่อยู่ในอนาคต"}), 400
                # ต้องไม่หลังบันทึกแรกระหว่างฟอก (vital/UF ที่ไม่ใช่ pre)
                cur.execute("""SELECT MIN(t) FROM (
                                 SELECT MIN(recorded_at) t FROM hd_vital_signs WHERE session_id = %s AND phase <> 'pre'
                                 UNION ALL SELECT MIN(recorded_at) FROM hd_uf_records WHERE session_id = %s) x""",
                            (session_id, session_id))
                first_rec = (cur.fetchone() or [None])[0]
                if first_rec and new_start > first_rec:
                    conn.close()
                    return jsonify({"error": f"เวลาเริ่มต้องไม่หลังบันทึกแรกระหว่างฟอก ({(first_rec + timedelta(hours=7)).strftime('%H:%M')} น.)"}), 400
                updates.append("started_at = %s"); params.append(new_start)
            # 1 ธ.ค. 2569 (ข): การแก้ Pre-HD ทุกครั้ง = เวอร์ชันใหม่ของรอบ (แม้แก้เฉพาะ vital/อาการ) ให้เครื่องอื่นรู้ว่ามีคนแก้ก่อน
            updates.append("updated_at = NOW()")
            if updates:
                params.append(session_id)
                cur.execute(f"UPDATE hd_sessions SET {', '.join(updates)} WHERE id = %s", params)
            if data.get("pre_weight") is not None and data.get("pre_weight_confirmed"):
                _mark_pre_weight_confirmed(cur, session_id)
            elif (data.get("pre_weight") is not None and old_vals.get("pre_weight") is not None
                  and _vital_float(data.get("pre_weight"), 20, 250) != old_vals.get("pre_weight")):
                # ค่าเปลี่ยนโดยไม่ได้กดยืนยัน → ล้างการยืนยันเดิม (ค่าที่ยืนยันไว้ไม่ใช่ค่านี้แล้ว)
                cur.execute("SAVEPOINT sp_pwc0")
                try:
                    cur.execute("""UPDATE hd_sessions SET pre_weight_confirmed_by = NULL, pre_weight_confirmed_at = NULL
                                   WHERE id = %s""", (session_id,))
                    cur.execute("RELEASE SAVEPOINT sp_pwc0")
                except Exception:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_pwc0")
            # Dry weight อยู่ที่ทะเบียนผู้ป่วย (เหมือนตอนเริ่มฟอก)
            if data.get("dry_weight") is not None:
                dw = _vital_float(data.get("dry_weight"), 20, 250)
                if dw is not None:
                    cur.execute("SAVEPOINT sp_dw")
                    try:
                        cur.execute("UPDATE hd_patient_mapping SET dry_weight = %s WHERE id = %s", (dw, plan["patient_id"]))
                        cur.execute("RELEASE SAVEPOINT sp_dw")
                    except Exception as e:
                        cur.execute("ROLLBACK TO SAVEPOINT sp_dw")
                        logger.warning("pre-hd dw update: %s", e)
            # Vital 'pre' แถวแรก: แก้ในที่ ถ้าไม่มีให้สร้าง (ผ่าน _save_pre_hd)
            sbp, dbp = _vital_int(data.get("pre_sbp"), 30, 300), _vital_int(data.get("pre_dbp"), 20, 200)
            hr = _vital_int(data.get("pre_hr"), 20, 250)
            temp, spo2 = _vital_float(data.get("pre_temp"), 30, 45), _vital_int(data.get("pre_spo2"), 50, 100)
            sym = data.get("pre_symptoms")
            sym_txt = ", ".join(str(x)[:40] for x in sym)[:500] if isinstance(sym, list) else None
            if any(v is not None for v in (sbp, dbp, hr, temp, spo2)):
                cur.execute("""SELECT id FROM hd_vital_signs WHERE session_id = %s AND phase = 'pre'
                               ORDER BY recorded_at ASC LIMIT 1""", (session_id,))
                vrow = cur.fetchone()
                if vrow:
                    cur.execute("""UPDATE hd_vital_signs SET sbp = COALESCE(%s, sbp), dbp = COALESCE(%s, dbp),
                                   heart_rate = COALESCE(%s, heart_rate), temperature = COALESCE(%s, temperature),
                                   spo2 = COALESCE(%s, spo2), symptoms = COALESCE(%s, symptoms)
                                   WHERE id = %s""", (sbp, dbp, hr, temp, spo2, sym_txt, vrow[0]))
                    data = {k: v for k, v in data.items() if not k.startswith("pre_") or k == "pre_symptoms"}
            _save_pre_hd(cur, session_id, data)   # symptoms/dialyzer/access/heparin (+vital ถ้ายังไม่มีแถว pre)
            # VA ที่ทะเบียนผู้ป่วย (เหมือนตอนเริ่มฟอก)
            if data.get("vascular_access") or data.get("va_location"):
                cur.execute("SAVEPOINT sp_va2")
                try:
                    if data.get("vascular_access"):
                        cur.execute("UPDATE hd_patient_mapping SET vascular_access = %s WHERE id = %s",
                                    (str(data["vascular_access"])[:30], plan["patient_id"]))
                    if data.get("va_location"):
                        cur.execute("UPDATE hd_patient_mapping SET va_location = %s WHERE id = %s",
                                    (str(data["va_location"])[:60], plan["patient_id"]))
                    cur.execute("RELEASE SAVEPOINT sp_va2")
                except Exception as e:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_va2")
                    logger.warning("pre-hd va update: %s", e)
            conn.commit()
        conn.close()
        _beds_cache_bust()
        new_vals = {k: v for k, v in data.items() if k in ("pre_weight", "dry_weight", "uf_goal", "started_time", "pre_sbp", "pre_dbp",
                                                           "pre_hr", "pre_temp", "pre_spo2", "pre_symptoms", "dialyzer_type",
                                                           "dialyzer_reuse", "vascular_access", "va_location", "hep_drug",
                                                           "hep_bolus", "hep_maintenance", "reason")}
        log_action(user_id=g.get("hd_user_id"), action="session.pre_hd_edit",
                   resource_type="hd_session", resource_id=str(session_id),
                   old_values=old_vals, new_values=new_vals, ip_address=request.remote_addr or "")
        _nv = ""
        try:
            _c2 = psycopg2.connect(db_url, connect_timeout=5)
            with _c2.cursor() as _cu:
                _cu.execute("SELECT updated_at FROM hd_sessions WHERE id = %s", (session_id,))
                _r = _cu.fetchone()
                _nv = _version_str(_r[0]) if _r else ""
            _c2.close()
        except Exception:
            pass
        return jsonify({"ok": True, "session_id": session_id, "updated_at": _nv,
                        "started_at": (new_start.isoformat() + "Z") if new_start else old_vals["started_at"],
                        "message": "บันทึกการแก้ไข Pre-HD แล้ว"})
    except Exception as e:
        logger.error("update_pre_hd: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/sessions/<int:session_id>/times", methods=["PUT"])
@require_role("physician", "nurse", "admin")
def session_times_edit(session_id):
    """🕐 แก้เวลาเริ่ม/สิ้นสุดย้อนหลัง {started_time?:'HH:MM', ended_time?:'HH:MM', reason:'late_start|late_summary|early_off|other', reason_text?}
    ใช้ได้ทั้งรอบที่กำลังฟอกและปิดแล้ว · พยาบาลแก้ได้ภายใน 7 วัน เก่ากว่านั้นแพทย์/admin · ลง audit พร้อมเหตุผล"""
    data = request.get_json(silent=True) or {}
    reason = str(data.get("reason") or "").strip()
    if reason not in TIME_EDIT_REASONS:
        return jsonify({"error": "กรุณาเลือกเหตุผลการแก้เวลา", "reasons": TIME_EDIT_REASONS}), 400
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            plan = _session_plan(cur, session_id)
            if not plan:
                conn.close()
                return jsonify({"error": "ไม่พบรอบฟอกนี้"}), 404
            if plan["status"] not in ("in_progress", "completed"):
                conn.close()
                return jsonify({"error": "แก้เวลาได้เฉพาะรอบที่กำลังฟอกหรือปิดแล้ว"}), 400
            sd = plan["session_date"]
            if sd and (_thai_today() - sd).days > 7 and g.get("hd_role") == "nurse":
                conn.close()
                return jsonify({"error": "รอบเก่ากว่า 7 วัน — ให้แพทย์หรือ admin เป็นผู้แก้เวลา"}), 403
            st, en = plan["started_at"], plan["ended_at"]
            anchor = st or datetime.utcnow()
            new_st = _parse_entry_time(data.get("started_time"), anchor_utc=anchor) if data.get("started_time") else None
            new_en = _parse_entry_time(data.get("ended_time"), anchor_utc=(en or st or anchor)) if data.get("ended_time") else None
            if data.get("started_time") and not new_st:
                conn.close()
                return jsonify({"error": "รูปแบบเวลาเริ่มไม่ถูกต้อง (HH:MM)"}), 400
            if data.get("ended_time") and not new_en:
                conn.close()
                return jsonify({"error": "รูปแบบเวลาสิ้นสุดไม่ถูกต้อง (HH:MM)"}), 400
            if not new_st and not new_en:
                conn.close()
                return jsonify({"error": "ไม่มีเวลาที่จะแก้"}), 400
            if new_en and plan["status"] != "completed":
                conn.close()
                return jsonify({"error": "เวลาสิ้นสุดแก้ได้เมื่อปิดรอบแล้ว (ตอนปิดรอบระบุช่อง 'เวลาเลิกฟอก' ได้)"}), 400
            f_st, f_en = new_st or st, new_en or en
            now = datetime.utcnow()
            if f_st and f_st > now + timedelta(minutes=2):
                conn.close()
                return jsonify({"error": "เวลาเริ่มต้องไม่อยู่ในอนาคต"}), 400
            if f_en and f_en > now + timedelta(minutes=2):
                conn.close()
                return jsonify({"error": "เวลาสิ้นสุดต้องไม่อยู่ในอนาคต"}), 400
            if f_st and f_en:
                dur_min = (f_en - f_st).total_seconds() / 60
                if dur_min < 30 or dur_min > 10 * 60:
                    conn.close()
                    return jsonify({"error": f"ระยะเวลาฟอกต้องอยู่ระหว่าง 30 นาที – 10 ชม. (ที่ระบุ = {int(dur_min)} นาที)"}), 400
            updates, params = [], []
            if new_st:
                updates.append("started_at = %s"); params.append(new_st)
            if new_en:
                updates.append("ended_at = %s"); params.append(new_en)
            # จดเหตุผลไว้ใน notes ของรอบ (ไม่แทนที่ของเดิม)
            tag = TIME_EDIT_REASONS[reason] + (f": {str(data.get('reason_text'))[:80]}" if data.get("reason_text") else "")
            thai = lambda t: (t + timedelta(hours=7)).strftime("%H:%M") if t else "-"
            line = f"[แก้เวลา {('เริ่ม '+thai(st)+'→'+thai(new_st)) if new_st else ''}{' ' if new_st and new_en else ''}{('สิ้นสุด '+thai(en)+'→'+thai(new_en)) if new_en else ''} — {tag}]"
            updates.append("notes = CASE WHEN COALESCE(notes,'') = '' THEN %s ELSE notes || E'\\n' || %s END")
            params.extend([line, line])
            params.append(session_id)
            cur.execute(f"UPDATE hd_sessions SET {', '.join(updates)} WHERE id = %s", params)
            conn.commit()
        conn.close()
        _beds_cache_bust()
        log_action(user_id=g.get("hd_user_id"), action="session.time_edit",
                   resource_type="hd_session", resource_id=str(session_id),
                   old_values={"started_at": st.isoformat() if st else None, "ended_at": en.isoformat() if en else None},
                   new_values={"started_at": (new_st or st).isoformat() if (new_st or st) else None,
                               "ended_at": (new_en or en).isoformat() if (new_en or en) else None,
                               "reason": reason, "reason_text": str(data.get("reason_text") or "")[:80]},
                   ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "session_id": session_id,
                        "started_at": ((new_st or st).isoformat() + "Z") if (new_st or st) else None,
                        "ended_at": ((new_en or en).isoformat() + "Z") if (new_en or en) else None,
                        "note": line})
    except Exception as e:
        logger.error("session_times_edit: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/sessions/<int:session_id>/vitals/<int:vital_id>/time", methods=["PUT"])
@require_role("physician", "nurse", "admin")
def vital_time_edit(session_id, vital_id):
    """🕐 แก้เวลาวัด vital ย้อนหลัง {time: 'HH:MM'} — ช่องในแผ่น sheet ขยับตามอัตโนมัติ."""
    data = request.get_json(silent=True) or {}
    try:
        res, err = _record_time_edit("hd_vital_signs", vital_id, session_id, data.get("time", ""))
        if err:
            return jsonify({"error": err}), 400
        old_ts, new_ts = res
        log_action(user_id=g.get("hd_user_id"), action="vital.time_edit",
                   resource_type="vital_sign", resource_id=str(vital_id),
                   old_values={"recorded_at": old_ts.isoformat()},
                   new_values={"recorded_at": new_ts.isoformat()},
                   ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "id": vital_id,
                        "old": old_ts.isoformat(), "new": new_ts.isoformat()})
    except Exception as e:
        logger.error("vital_time_edit: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/sessions/<int:session_id>/uf/<int:rec_id>/time", methods=["PUT"])
@require_role("physician", "nurse", "admin")
def uf_time_edit(session_id, rec_id):
    """🕐 แก้เวลาบันทึก UF ย้อนหลัง {time: 'HH:MM'} — อัปเดต slot_time ให้ตรงกันด้วย."""
    data = request.get_json(silent=True) or {}
    try:
        res, err = _record_time_edit("hd_uf_records", rec_id, session_id,
                                     data.get("time", ""), extra_set=", slot_time = %s")
        if err:
            return jsonify({"error": err}), 400
        old_ts, new_ts = res
        log_action(user_id=g.get("hd_user_id"), action="uf.time_edit",
                   resource_type="uf_record", resource_id=str(rec_id),
                   old_values={"recorded_at": old_ts.isoformat()},
                   new_values={"recorded_at": new_ts.isoformat()},
                   ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "id": rec_id,
                        "old": old_ts.isoformat(), "new": new_ts.isoformat()})
    except Exception as e:
        logger.error("uf_time_edit: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/sessions/<int:session_id>/intra-record", methods=["POST"])
@require_role("physician", "nurse", "admin")
def intra_record(session_id):
    """📝 บันทึกรอบเดียวครบทุกค่า (24 พ.ย. 2569, แพทย์สั่งจากปัญหาพยาบาลกดหลายปุ่ม/ข้อมูลไม่ครบ)

    body: {idempotency_key, time?: 'HH:MM',
           sbp, dbp, hr, rr, spo2, temp,
           bfr, dfr, ap, vp, tmp, conductivity, dialysate_temp,
           uf_rate, uf_removed, uf_remaining?, remark?}

    เขียนลง "ตารางเดิม" ทั้ง 3 ใน transaction เดียว — ไม่มีชุดข้อมูลแยก:
      hd_vital_signs  → alert/dashboard/PDF เดิมทำงานตามปกติ
      hd_uf_records   → UF brain/กราฟเดิม
      hd_flowsheet    → HD Monitoring Sheet (ค่าเครื่องครบ)
    idempotency_key ซ้ำ → คืนผลเดิม ไม่สร้างแถวใหม่
    """
    import os, psycopg2
    data = request.get_json(silent=True) or {}
    key = _idem_key(data)

    def _num(k, cast):
        v = data.get(k)
        if v in (None, ""):
            return None
        try:
            return cast(v)
        except (TypeError, ValueError):
            return None

    sbp, dbp, hr, rr = _num("sbp", int), _num("dbp", int), _num("hr", int), _num("rr", int)
    spo2, temp = _num("spo2", int), _num("temp", float)
    bfr, dfr, ap, vp, tmp = (_num("bfr", int), _num("dfr", int), _num("ap", int),
                             _num("vp", int), _num("tmp", int))
    cond, dtemp = _num("conductivity", float), _num("dialysate_temp", float)
    uf_rate, uf_removed, uf_remaining = (_num("uf_rate", float), _num("uf_removed", float),
                                         _num("uf_remaining", float))
    remark = (data.get("remark") or "").strip()[:500] or None
    has_vital = any(v is not None for v in (sbp, dbp, hr, rr, spo2, temp))
    has_machine = any(v is not None for v in (bfr, dfr, ap, vp, tmp, cond, dtemp))
    has_uf = uf_removed is not None or uf_rate is not None
    if not (has_vital or has_machine or has_uf or remark):
        return jsonify({"error": "ไม่มีค่าให้บันทึก"}), 400
    # ช่วงที่ฐานข้อมูลยอมรับ (CHECK constraints) — ตอบเป็นภาษาคนก่อนถึง DB
    if sbp is not None and not 30 <= sbp <= 300:
        return jsonify({"error": "SBP ต้องอยู่ระหว่าง 30–300"}), 400
    if dbp is not None and not 20 <= dbp <= 200:
        return jsonify({"error": "DBP ต้องอยู่ระหว่าง 20–200"}), 400
    if hr is not None and not 20 <= hr <= 250:
        return jsonify({"error": "PR ต้องอยู่ระหว่าง 20–250"}), 400

    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    uid = g.get("hd_user_id")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            dup = _idem_lookup(cur, session_id, key)
            if dup:
                conn.close()
                return jsonify(dup), 200
            cur.execute("SELECT status, started_at, uf_goal FROM hd_sessions WHERE id = %s", (session_id,))
            srow = cur.fetchone()
            if not srow:
                conn.close()
                return jsonify({"error": "ไม่พบรอบฟอกนี้"}), 404
            status, started, uf_goal = srow
            if status != "in_progress":
                conn.close()
                return jsonify({"error": "รอบนี้ไม่ได้อยู่ระหว่างฟอก (บันทึกได้เฉพาะรอบที่กำลังฟอก)"}), 400
            rec_ts = _parse_entry_time(data.get("time")) or datetime.utcnow()
            result = {"session_id": session_id, "recorded_at": rec_ts.isoformat() + "Z",
                      "vital_id": None, "uf_id": None, "flowsheet_id": None,
                      "slot_time": None, "alerts": []}
            from .record_core import record_vital as _rc_vital, record_uf as _rc_uf, norm_source as _rc_src
            _src = _rc_src(data.get("source") or "intra_record")
            if has_vital:
                # 1 ธ.ค. 2569: ทางกลาง — ค่าเดิมภายใน 2 นาที = ซ้ำ (ไม่แทรก ไม่ประเมิน alert ซ้ำ)
                _rv = _rc_vital(cur, session_id, phase="intra", sbp=sbp, dbp=dbp, hr=hr, temp=temp, spo2=spo2, rr=rr,
                                nurse_id=uid, recorded_at=rec_ts, source=_src)
                result["vital_id"] = _rv["id"]
                if _rv["duplicate_of"]:
                    result["duplicate"] = True
                elif _rv["created"]:
                    try:
                        result["alerts"] = _process_vital_alerts(cur, session_id, sbp=sbp, dbp=dbp,
                                                                 hr=hr, spo2=spo2, temp=temp) or []
                    except Exception as ae:
                        logger.warning("intra_record alerts: %s", ae)
            if has_uf:
                if uf_remaining is None and uf_removed is not None and uf_goal is not None:
                    uf_remaining = max(0.0, float(uf_goal) - uf_removed)
                from datetime import timedelta as _td
                # เป้า/เวลาที่ตั้งบนเครื่องหลังปรึกษาแพทย์ — เข้ารหัสใน notes แบบเดียวกับปุ่ม UF เดิม
                try:
                    _mt = int(float(data.get("machine_target") or 0))
                    _ex = int(float(data.get("extend_min") or 0))
                except (TypeError, ValueError):
                    _mt, _ex = 0, 0
                _uf_notes = ";".join(x for x in (f"target={_mt}" if 0 < _mt <= 10000 else "",
                                                 f"extend={_ex}" if 0 < _ex <= 240 else "") if x) or None
                _ru = _rc_uf(cur, session_id, uf_removed=uf_removed, uf_rate=uf_rate, uf_remaining=uf_remaining,
                             recorded_at=rec_ts, slot_time=(rec_ts + _td(hours=7)).strftime("%H:%M"),
                             notes=_uf_notes, nurse_id=uid, source=_src)
                result["uf_id"] = _ru["id"]
                if _ru["duplicate_of"]:
                    result["duplicate"] = True
                if uf_removed is not None:
                    cur.execute("UPDATE hd_sessions SET actual_uf = %s WHERE id = %s",
                                (uf_removed, session_id))
                try:  # UF Watch + IDH predictor เหมือนปุ่ม UF เดิม
                    from .uf_watch import for_session as _ufw
                    result["watch"] = _ufw(cur, session_id, _uf_watch_limits())
                    result["idh_alert_sent"] = _uf_idh_alert(cur, session_id, result["watch"])
                except Exception as we:
                    logger.warning("intra_record uf watch: %s", we)
            if started:
                slot = _slot_for_started(started, rec_ts)
                params = {"sbp": sbp, "dbp": dbp, "pr": hr, "rr": rr, "temp": temp, "spo2": spo2,
                          "bfr": bfr, "dfr": dfr, "vp": vp, "tmp": tmp, "ap": ap,
                          "conductivity": cond, "dialysate_temp": dtemp,
                          "ufr": int(uf_rate) if uf_rate is not None else None,
                          "total_uf": int(uf_removed) if uf_removed is not None else None,
                          "remark": remark}
                cur.execute("SELECT id FROM hd_flowsheet WHERE session_id = %s AND slot_time = %s",
                            (session_id, slot))
                ex = cur.fetchone()
                if ex:
                    sets, vals = [], []
                    for k, v in params.items():
                        if v is not None:
                            sets.append(f"{k} = %s")
                            vals.append(v)
                    if sets:
                        sets.append("recorded_at = %s")
                        vals.extend([rec_ts, ex[0]])
                        cur.execute(f"UPDATE hd_flowsheet SET {', '.join(sets)} WHERE id = %s", vals)
                    result["flowsheet_id"] = ex[0]
                else:
                    cols = ["session_id", "slot_time", "recorded_at", "nurse_id"] + list(params.keys())
                    vals = [session_id, slot, rec_ts, uid] + list(params.values())
                    cur.execute(f"""INSERT INTO hd_flowsheet ({', '.join(cols)})
                                    VALUES ({', '.join(['%s'] * len(cols))}) RETURNING id""", vals)
                    result["flowsheet_id"] = cur.fetchone()[0]
                result["slot_time"] = slot
            _idem_store(cur, session_id, key, "intra", result)
            conn.commit()
        conn.close()
        try:
            log_action(user_id=uid, action="session.intra_record",
                       resource_type="hd_session", resource_id=str(session_id),
                       old_values={}, new_values={k: v for k, v in result.items() if k != "alerts"},
                       ip_address=request.remote_addr or "")
        except Exception:
            pass
        return jsonify(result), 201
    except Exception as e:
        logger.error("intra_record: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/sessions/<int:session_id>/vitals", methods=["POST"])
@require_role("physician", "nurse", "admin")
def record_vital(session_id):
    """Record vital signs for a session."""
    data = request.get_json(silent=True) or {}

    required = ["phase"]
    missing = [f for f in required if not data.get(f)]
    if missing:
        return jsonify({"error": f"Missing: {', '.join(missing)}"}), 400

    phase = data.get("phase")
    if phase not in ("pre", "intra", "post"):
        return jsonify({"error": "phase must be pre, intra, or post"}), 400

    # 24 พ.ย. 2569: idempotency — คำขอซ้ำ (retry หลัง 502 / กดรัว) คืนผลเดิม ไม่สร้างแถวใหม่
    _ikey = _idem_key(data)
    _dup = _idem_check_conn(session_id, _ikey)
    if _dup:
        return jsonify(_dup), 201
    from .record_core import vital_range_error as _vre   # 3 ธ.ค. 2569: นอกช่วง = บอกพยาบาล (เดิมล้มเงียบ)
    _verr = _vre(data.get("sbp"), data.get("dbp"), data.get("hr"))
    if _verr:
        return jsonify({"error": _verr}), 400

    log_action(
        user_id=g.get("hd_user_id"),
        action="vital.record",
        resource_type="vital_sign",
        new_values=data,
        ip_address=request.remote_addr or "",
    )

    # Get patient_id from session
    patient_id = data.get("patient_id", 0)
    if not patient_id:
        import os
        db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
        if db_url:
            try:
                import psycopg2
                conn = psycopg2.connect(db_url, connect_timeout=5)
                with conn.cursor() as cur:
                    cur.execute("SELECT patient_id FROM hd_sessions WHERE id = %s", (session_id,))
                    row = cur.fetchone()
                    if row:
                        patient_id = row[0]
                conn.close()
            except Exception:
                pass

    # 23 พ.ย. 2569: พยาบาลระบุเวลาวัดจริงได้ (เว้นว่าง = ตอนนี้)
    entry_ts = _parse_entry_time(data.get("time"))

    def _apply_entry_ts(vid):
        """best-effort: ตั้ง recorded_at ตามเวลาที่พยาบาลระบุ."""
        if entry_ts is None or not vid:
            return
        try:
            import os
            import psycopg2 as _pg
            _c = _pg.connect(os.environ.get("HD_DATABASE_URL", "")
                             or os.environ.get("DATABASE_URL", ""), connect_timeout=5)
            with _c.cursor() as _cu:
                _cu.execute("UPDATE hd_vital_signs SET recorded_at = %s WHERE id = %s",
                            (entry_ts, vid))
                _c.commit()
            _c.close()
        except Exception as _te:
            logger.warning("vital entry time set: %s", _te)

    # Use VitalRecorder for real-time recording + alert evaluation
    from flask import current_app
    recorder = current_app.config.get("HD_VITAL_RECORDER")
    if recorder:
        result = recorder.record_vitals(
            session_id=session_id,
            patient_id=patient_id,
            phase=phase,
            sbp=data.get("sbp"),
            dbp=data.get("dbp"),
            hr=data.get("hr"),
            temp=data.get("temp"),
            spo2=data.get("spo2"),
            uf_rate=data.get("uf_rate"),
            weight=data.get("weight"),
            notes=data.get("notes", ""),
            recorded_by=str(g.get("hd_user_id", "")),
        )
        _apply_entry_ts(result.get("vital_id"))
        _resp = {
            "session_id": session_id,
            "phase": phase,
            "recorded": True,
            "vital_id": result.get("vital_id"),
            "alerts": result.get("alerts", []),
            "alert_count": result.get("alert_count", 0),
        }
        _idem_store_conn(session_id, _ikey, "vital", _resp)
        return jsonify(_resp), 201

    # Fallback: direct INSERT if no VitalRecorder
    import os
    db_url_fb = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if db_url_fb:
        try:
            import psycopg2
            conn_fb = psycopg2.connect(db_url_fb, connect_timeout=5)
            with conn_fb.cursor() as cur_fb:
                # 1 ธ.ค. 2569: ทางกลาง record_core (source=vital_modal / ที่ client ระบุ) — กันซ้ำ 2 นาที
                from .record_core import record_vital as _rc_vital, norm_source as _rc_src
                _rv = _rc_vital(cur_fb, session_id, phase=phase, sbp=data.get("sbp"), dbp=data.get("dbp"), hr=data.get("hr"),
                                temp=data.get("temp"), spo2=data.get("spo2"), nurse_id=_safe_int(g.get("hd_user_id")),
                                recorded_at=entry_ts, source=_rc_src(data.get("source") or "vital_modal"))
                vid = _rv["id"]
                new_alerts = []
                if _rv["created"]:
                    new_alerts = _process_vital_alerts(
                        cur_fb, session_id, sbp=data.get("sbp"), dbp=data.get("dbp"),
                        hr=data.get("hr"), spo2=data.get("spo2"), temp=data.get("temp"))
                conn_fb.commit()
            conn_fb.close()
            _resp = {"session_id": session_id, "phase": phase, "recorded": True,
                            "vital_id": vid, "alerts": new_alerts,
                            "alert_count": len(new_alerts), "duplicate": bool(_rv.get("duplicate_of"))}
            _idem_store_conn(session_id, _ikey, "vital", _resp)
            return jsonify(_resp), 201
        except Exception as ve:
            logger.error("vital fallback error: %s", ve)
    return jsonify({"session_id": session_id, "phase": phase, "recorded": True}), 201


@hd_bp.route("/sessions/<int:session_id>/vitals", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def list_vitals(session_id):
    """List vital signs for a session."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"session_id": session_id, "vitals": []})
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, phase, sbp, dbp, heart_rate, temperature, spo2, recorded_at
                FROM hd_vital_signs WHERE session_id = %s
                ORDER BY recorded_at
            """, (session_id,))
            vitals = [{
                "id": r[0], "phase": r[1],
                "sbp": r[2], "dbp": r[3], "heart_rate": r[4], "hr": r[4],
                "temp": float(r[5]) if r[5] else None, "spo2": r[6],
                "recorded_at": (r[7].isoformat() + "Z") if r[7] else None,
            } for r in cur.fetchall()]
        conn.close()
        return jsonify({"session_id": session_id, "vitals": vitals, "count": len(vitals)})
    except Exception as e:
        logger.error("list_vitals error: %s", e)
        return jsonify({"session_id": session_id, "vitals": [], "error": str(e)})


# ── UF Records ────────────────────────────────────────────

def _extend_min_from_notes(notes):
    """'target=1777;extend=75' → 75 (นาที); ไม่มี/ผิดรูป → 0 — ใช้บอกเวลาครบฟอกจริงบนแดชบอร์ด"""
    try:
        from .uf_watch import parse_adjust
        _t, ext = parse_adjust(notes or "")
        ext = int(ext or 0)
        return ext if 0 < ext <= 240 else 0
    except Exception:
        return 0


PLAN_HOURS_RE = __import__("re").compile(r"\[แผนฟอก ([\d.]+) ชม\.\]")


def _plan_hours_from_notes(notes):
    """'[แผนฟอก 4.5 ชม.]' ใน notes ของรอบ → 4.5 (ชั่วโมงที่พยาบาลตั้งเองใน UF Planner ตอนเริ่ม/แก้ Pre-HD)
    ไม่มี/ผิดรูป/นอกช่วง 2–8 → None (ใช้ใบสั่งฟอกตามเดิม) — 25 พ.ย. 2569"""
    try:
        m = PLAN_HOURS_RE.search(notes or "")
        if not m:
            return None
        h = float(m.group(1))
        return h if 2 <= h <= 8 else None
    except Exception:
        return None


def _plan_hours_tag(hours):
    try:
        h = float(hours)
    except (TypeError, ValueError):
        return None
    if not 2 <= h <= 8:
        return None
    return f"[แผนฟอก {h:g} ชม.]"


def _notes_with_plan_hours(notes, hours):
    """แทนที่ tag เดิม (ถ้ามี) หรือเติมท้าย — คืน None ถ้าไม่ต้องแก้"""
    tag = _plan_hours_tag(hours)
    if not tag:
        return None
    cur = notes or ""
    if PLAN_HOURS_RE.search(cur):
        return PLAN_HOURS_RE.sub(tag, cur, count=1)
    return (cur + "\n" + tag).strip() if cur else tag


def _home_weight_cfg():
    """⚖️ เกณฑ์ป้ายน้ำหนักบ้าน (2 ธ.ค. 2569) — % ของ DW จาก ⚙️ (ค่าเริ่ม 3/5) + เพดาน UFR จาก ⚙️ เดิม"""
    from .home_weight import WARN_PCT, ALERT_PCT, UFR_MAX
    cfg = {"warn_pct": WARN_PCT, "alert_pct": ALERT_PCT, "ufr_max": UFR_MAX}
    for k, key in (("warn_pct", "home_weight_warn_pct"), ("alert_pct", "home_weight_alert_pct")):
        try:
            v = float(get_setting_value(key, "") or 0)
            if 0.5 <= v <= 20:
                cfg[k] = v
        except (TypeError, ValueError):
            pass
    try:
        cfg["ufr_max"] = float(_dw_limits().get("uf_rate_max", UFR_MAX) or UFR_MAX)
    except Exception:
        pass
    return cfg


def _mark_pre_weight_confirmed(cur, session_id):
    """⚖️ น้ำหนักก่อนฟอกที่พยาบาลกด "✔ ยืนยันน้ำหนักคลินิก" → ใคร/เมื่อไร (ไม่มีคอลัมน์ = ข้าม)"""
    cur.execute("SAVEPOINT sp_pwc")
    try:
        cur.execute("""UPDATE hd_sessions SET pre_weight_confirmed_by = %s, pre_weight_confirmed_at = NOW()
                       WHERE id = %s AND pre_weight IS NOT NULL""",
                    ((g.get("hd_username") or str(g.get("hd_user_id") or ""))[:80], session_id))
        cur.execute("RELEASE SAVEPOINT sp_pwc")
    except Exception as e:  # noqa: BLE001
        cur.execute("ROLLBACK TO SAVEPOINT sp_pwc")
        logger.debug("pre weight confirm: %s", e)


def _uf_watch_limits():
    from .uf_watch import DEFAULTS
    out = dict(DEFAULTS)
    try:
        lim = _dw_limits()
        out["uf_max"] = float(lim.get("uf_rate_max", out["uf_max"]))
        out["uf_caution"] = float(lim.get("uf_rate_caution", out["uf_caution"]))
        v = get_setting_value("uf_record_every_min", "")
        if v:
            out["record_every_min"] = int(v)
        v2 = get_setting_value("uf_goal_allowance_ml", "")   # 30 พ.ย. 2569: เผื่อน้ำล้าง/กินระหว่างฟอก (DW มาก่อนเป้า)
        if v2:
            out["goal_allowance_ml"] = float(v2)
    except Exception:
        pass
    return out


def _uf_idh_alert(cur, session_id, uf):
    """ข้อ 3: อัตรา UF ที่ต้องใช้เกินเพดาน + ผู้ป่วยเสี่ยง IDH สูง → clinical alert (critical) + LINE หัวหน้าเวร/กลุ่ม
    ครั้งเดียวต่อรอบ. คืน True เมื่อส่ง."""
    if not uf or uf.get("flag") != "high_rate":
        return False
    try:
        from .idh_predictor import features_for, score as idh_score
        feats = features_for(cur, session_id)
        risk = idh_score(feats) if feats else None
    except Exception as e:
        logger.debug("uf idh alert features: %s", e)
        risk = None
    if not risk or risk.get("level") != "high":
        return False
    title_prefix = "UF เกินเพดาน + เสี่ยง IDH สูง"
    cur.execute("SELECT 1 FROM hd_clinical_alerts WHERE session_id = %s AND title LIKE %s LIMIT 1", (session_id, title_prefix + "%"))
    if cur.fetchone():
        return False
    cur.execute("""SELECT p.patient_name, p.hn, s.bed_number FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                   WHERE s.id = %s""", (session_id,))
    r = cur.fetchone()
    name, hn, bed = (r[0], r[1], r[2]) if r else ("", "", None)
    msg = (f"{uf['text']} · คะแนนเสี่ยง IDH {risk['score']} (สูง) — พิจารณายืดเวลา/ลดเป้า UF ก่อนเร่งอัตรา "
           f"และวัด BP ทุก 15 นาที (ข้อเสนอจากระบบ แพทย์ตัดสินใจ)")
    cur.execute("""INSERT INTO hd_clinical_alerts (session_id, severity, title, message, acknowledged)
                   VALUES (%s, 'critical', %s, %s, FALSE) RETURNING id""", (session_id, f"{title_prefix} — {name} (HN {hn}) เตียง {bed}", msg))
    _aid = (cur.fetchone() or [None])[0]
    try:
        from . import ops_status as ops
        line = f"🚨 เตียง {bed} {name} (HN {hn})\n{title_prefix}\n{msg}"
        if _aid:   # 2 ธ.ค. 2569: ตอบรับทราบในกลุ่มได้ → HD
            line += f"\n↩️ ตอบ \"รับทราบ H{_aid}\" · \"ไม่จำเป็น H{_aid}\""
        with ops.critical():
            push_nurse_group(line)
    except Exception as e:
        logger.warning("uf idh alert push: %s", e)
    return True


@hd_bp.route("/sessions/<int:session_id>/uf", methods=["GET", "POST"])
@require_role("physician", "nurse", "admin")
def record_uf(session_id):
    """Record or list UF data for a session."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503

    if request.method == "GET":
        # Return all UF records for this session
        try:
            import psycopg2
            conn = psycopg2.connect(db_url, connect_timeout=5)
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT id, recorded_at, slot_time, uf_removed, uf_rate,
                           uf_remaining, notes
                    FROM hd_uf_records WHERE session_id = %s
                    ORDER BY recorded_at
                """, (session_id,))
                rows = cur.fetchall()
                # Also get session's uf_goal
                cur.execute("SELECT uf_goal, status FROM hd_sessions WHERE id = %s", (session_id,))
                srow = cur.fetchone()
                # 16 พ.ย. 2569: สถานะ UF Watch + เป้า/เวลาที่ปรับบนเครื่อง ตั้งแต่เปิดหน้า (ไม่ต้องรอบันทึกใหม่)
                watch = None
                try:
                    if not srow or srow[1] != "in_progress":
                        raise LookupError("not running")  # รอบย้อนหลัง/จบแล้ว — ไม่ประเมินเทียบเวลาปัจจุบัน
                    from .uf_watch import for_session as _ufw
                    watch = _ufw(cur, session_id, _uf_watch_limits())
                except Exception as we:
                    logger.debug("uf watch (GET): %s", we)
            conn.close()
            records = [{
                "id": r[0],
                "recorded_at": (r[1].isoformat() + "Z") if r[1] else None,
                "slot_time": r[2],
                # 17 พ.ย. 2569: NUMERIC → Decimal → JSON เป็น string ("800.0") ทำให้หน้าเว็บเทียบแบบตัวอักษร
                # ('800.0' > '2400.0') → UF Progress แสดง 800 แทน 2400 → ส่งเป็นตัวเลขเสมอ
                "uf_removed": float(r[3]) if r[3] is not None else None,
                "uf_rate": float(r[4]) if r[4] is not None else None,
                "uf_remaining": float(r[5]) if r[5] is not None else None, "notes": r[6],
            } for r in rows]
            return jsonify({
                "records": records,
                "uf_goal": int(srow[0]) if srow and srow[0] is not None else 2000,
                "watch": watch,
            })
        except Exception as e:
            logger.error("get UF records error: %s", e)
            return jsonify({"records": [], "error": str(e)})

    # POST: Save new UF record
    data = request.get_json(silent=True) or {}
    # 24 พ.ย. 2569: idempotency — คำขอซ้ำคืนผลเดิม ไม่สร้างแถวใหม่
    _ikey = _idem_key(data)
    _dup = _idem_check_conn(session_id, _ikey)
    if _dup:
        return jsonify(_dup), 201
    uf_removed = data.get("uf_removed", 0)
    uf_rate = data.get("uf_rate", 0)
    uf_remaining = data.get("uf_remaining", 0)
    slot_time = data.get("slot_time", "")
    notes = (data.get("notes") or "")[:120]
    # เป้า/เวลาที่พยาบาลตั้งบนเครื่องหลังปรึกษาแพทย์ (ปุ่ม "คงอัตราปลอดภัย" / "ยืดเวลา") — บันทึกไว้ให้
    # UF Watch ประเมินตามจริง ระบบไม่ปรับเครื่องหรือแก้ใบสั่งเอง
    try:
        _mt = int(float(data.get("machine_target") or 0))
        _ex = int(float(data.get("extend_min") or 0))
    except (TypeError, ValueError):
        _mt, _ex = 0, 0
    _adj = ";".join(x for x in (f"target={_mt}" if 0 < _mt <= 10000 else "",
                                f"extend={_ex}" if 0 < _ex <= 240 else "") if x)
    if _adj:
        notes = f"{_adj};{notes}" if notes else _adj

    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            # Insert UF record — 23 พ.ย. 2569: ระบุเวลาวัดจริงได้ ("time": HH:MM)
            _uf_ts = _parse_entry_time(data.get("time"))
            if _uf_ts is not None:
                from datetime import timedelta as _td
                slot_time = (_uf_ts + _td(hours=7)).strftime("%H:%M")
            # 1 ธ.ค. 2569: ทางกลาง record_core — 1 ช่องเวลา = 1 แถว, ค่าเดิมภายใน 2 นาที = ซ้ำ
            from .record_core import record_uf as _rc_uf, norm_source as _rc_src
            _ru = _rc_uf(cur, session_id, uf_removed=uf_removed, uf_rate=uf_rate, uf_remaining=uf_remaining,
                         recorded_at=_uf_ts, slot_time=slot_time or None, notes=notes or None,
                         nurse_id=_safe_int(g.get("hd_user_id")), source=_rc_src(data.get("source") or "vital_modal"))
            rec_id = _ru["id"]
            if rec_id is None:
                conn.rollback()
                conn.close()
                return jsonify({"error": "บันทึก UF ไม่สำเร็จ"}), 400

            # Update session's actual_uf to latest cumulative value
            cur.execute("""
                UPDATE hd_sessions SET actual_uf = %s WHERE id = %s
            """, (uf_removed, session_id))
            # UF Watch + ข้อ 3: เชื่อม IDH Predictor
            watch, alerted = None, False
            try:
                from .uf_watch import for_session as _ufw
                watch = _ufw(cur, session_id, _uf_watch_limits())
                alerted = _uf_idh_alert(cur, session_id, watch)
            except Exception as we:
                logger.warning("uf watch: %s", we)
        conn.commit()
        conn.close()

        log_action(
            user_id=g.get("hd_user_id"),
            action="uf.record",
            resource_type="uf_record",
            resource_id=rec_id,
            new_values=data,
            ip_address=request.remote_addr or "",
        )
        _resp = {
            "id": rec_id,
            "session_id": session_id,
            "uf_removed": uf_removed,
            "uf_rate": uf_rate,
            "uf_recorded": True,
            "watch": watch,
            "idh_alert_sent": alerted,
        }
        _idem_store_conn(session_id, _ikey, "uf", _resp)
        return jsonify(_resp), 201
    except Exception as e:
        logger.error("record_uf error: %s", e)
        return jsonify({"error": str(e)}), 500


# ── Alerts ────────────────────────────────────────────────

@hd_bp.route("/alerts", methods=["GET"])
@require_role("physician", "nurse", "admin")
def list_alerts():
    """List clinical alerts from DB."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"alerts": [], "total": 0})
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            only_active = request.args.get("active", "true") == "true"
            if only_active:
                cur.execute("""
                    SELECT a.id, a.session_id, a.severity, a.title, a.message,
                           a.acknowledged, a.created_at,
                           p.hn, p.patient_name, s.bed_number
                    FROM hd_clinical_alerts a
                    JOIN hd_sessions s ON s.id = a.session_id
                    JOIN hd_patient_mapping p ON p.id = s.patient_id
                    WHERE a.acknowledged = FALSE
                    ORDER BY a.created_at DESC LIMIT 50
                """)
            else:
                cur.execute("""
                    SELECT a.id, a.session_id, a.severity, a.title, a.message,
                           a.acknowledged, a.created_at,
                           p.hn, p.patient_name, s.bed_number
                    FROM hd_clinical_alerts a
                    JOIN hd_sessions s ON s.id = a.session_id
                    JOIN hd_patient_mapping p ON p.id = s.patient_id
                    ORDER BY a.created_at DESC LIMIT 100
                """)
            rows = cur.fetchall()
        conn.close()
        alerts = [{
            "id": r[0], "session_id": r[1], "severity": r[2],
            "title": r[3], "message": r[4], "acknowledged": r[5],
            "created_at": r[6].isoformat() if r[6] else None,
            "hn": r[7], "patient_name": r[8], "bed_number": r[9],
        } for r in rows]
        return jsonify({"alerts": alerts, "total": len(alerts)})
    except Exception as e:
        logger.error("list_alerts error: %s", e)
        return jsonify({"alerts": [], "total": 0, "error": str(e)})



@hd_bp.route("/sessions/<int:session_id>/alerts", methods=["GET"])
@require_role("physician", "nurse", "admin")
def session_alerts(session_id):
    """Alerts for one session with physician orders (for the session page panel)."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"alerts": []})
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""
                SELECT a.id, a.severity::text, a.title, a.message, a.acknowledged, a.created_at,
                       a.physician_order, a.order_by, a.order_at, p.patient_name, p.hn, s.bed_number
                FROM hd_clinical_alerts a
                JOIN hd_sessions s ON s.id = a.session_id
                LEFT JOIN hd_patient_mapping p ON p.id = s.patient_id
                WHERE a.session_id = %s
                ORDER BY a.acknowledged ASC,
                         CASE a.severity::text WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END,
                         a.created_at DESC
                LIMIT 30
            """, (session_id,))
            rows = cur.fetchall()
        conn.close()
        return jsonify({"alerts": [{
            "id": r[0], "severity": r[1], "title": r[2], "message": r[3], "acknowledged": r[4],
            "created_at": (r[5].isoformat() + "Z") if r[5] else None,
            "physician_order": r[6], "order_by": r[7],
            "order_at": (r[8].isoformat() + "Z") if r[8] else None,
            "patient_name": r[9], "hn": r[10], "bed_number": r[11],
        } for r in rows]})
    except Exception as e:
        logger.warning("session_alerts: %s", e)
        return jsonify({"alerts": [], "error": str(e)})


@hd_bp.route("/alerts/<int:alert_id>/order", methods=["POST"])
@require_role("physician", "admin")
def physician_order(alert_id):
    """Physician records a treatment order on an alert (free text, by a human).

    The system never generates orders itself — it only stores what the
    physician typed and relays it to the nursing team.
    """
    import os, psycopg2
    data = request.get_json(silent=True) or {}
    order = (data.get("order") or "").strip()
    if not order:
        return jsonify({"error": "กรุณาพิมพ์คำสั่งการรักษา"}), 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no db"}), 503
    who = g.get("hd_username") or str(g.get("hd_user_id") or "")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE hd_clinical_alerts
                SET physician_order = %s, order_by = %s, order_at = NOW()
                WHERE id = %s
                RETURNING session_id, title
            """, (order[:1000], who[:100], alert_id))
            r = cur.fetchone()
            if not r:
                conn.close()
                return jsonify({"error": "ไม่พบ alert"}), 404
            session_id, title = r
            cur.execute("""
                SELECT p.patient_name, p.hn, s.bed_number FROM hd_sessions s
                LEFT JOIN hd_patient_mapping p ON p.id = s.patient_id WHERE s.id = %s
            """, (session_id,))
            pr = cur.fetchone() or ("", "", None)
            conn.commit()
        conn.close()
        log_action(user_id=g.get("hd_user_id"), action="alert.physician_order",
                   resource_type="alert", resource_id=alert_id,
                   new_values={"order": order[:200]}, ip_address=request.remote_addr or "")

        # Relay to the nursing team LINE group (Messaging API); never fatal
        relayed = False
        relay_method = None
        relay_error = None
        try:
            msg = (f"✍️ คำสั่งแพทย์ ({who})\n👤 {pr[0]} (HN {pr[1]}) เตียง {pr[2] or '-'}\n"
                   f"⚠️ {title}\n📝 {order}\n"
                   f"👉 รับทราบใน HD Smart Monitoring → เตียง {pr[2] or '-'}")
            r = _relay_order("alert", alert_id, pr[1], pr[2], order, who, msg)
            relayed, relay_method = r["sent"], r.get("method")
            relay_error = r.get("error")
        except Exception as e:
            logger.warning("order relay: %s", e)
            relay_error = str(e)
        # 🛡 26 พ.ย. 2569: ส่งเข้ากลุ่มไม่ได้ต้อง "ไม่เงียบ" — แนบ error จริงจาก LINE
        #    ให้หน้าเว็บขึ้นเตือนแดง และ push หาแพทย์ 1:1 ทันที (คนละช่องทางกับกลุ่ม)
        if not relayed:
            relay_error = _relay_failure_detail(relay_error)
            logger.warning("physician order %s NOT relayed to nurse group: %s", alert_id, relay_error)
            try:
                _notify_physician_relay_failed(pr[2], pr[1], relay_error)
            except Exception as e:
                logger.warning("relay-failure notify: %s", e)
        return jsonify({"ok": True, "alert_id": alert_id, "relayed_to_nurses": relayed,
                        "relay_method": relay_method, "relay_error": relay_error})
    except Exception as e:
        logger.error("physician_order: %s", e)
        return jsonify({"error": str(e)}), 500

@hd_bp.route("/alerts/<int:alert_id>/acknowledge", methods=["POST"])
@require_role("physician", "nurse", "admin")
def acknowledge_alert(alert_id):
    """Acknowledge a clinical alert — update DB."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    data = request.get_json(silent=True) or {}
    fb = data.get("feedback") if data.get("feedback") in ("useful", "not_needed") else None
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            # ช (1 ธ.ค. 2569): เก็บเวลารับทราบ (เดิมไม่เคยตั้ง → Black Box/BI วัดเวลารับทราบไม่ได้) + ความเห็นทีม (ถ้ามี)
            row = None
            try:
                cur.execute("SAVEPOINT ack_fb")
                cur.execute("""
                    UPDATE hd_clinical_alerts SET acknowledged = TRUE,
                           acknowledged_at = COALESCE(acknowledged_at, NOW()),
                           feedback = COALESCE(%s, feedback)
                    WHERE id = %s RETURNING id
                """, (fb, alert_id))
                row = cur.fetchone()
                cur.execute("RELEASE SAVEPOINT ack_fb")
            except Exception:
                cur.execute("ROLLBACK TO SAVEPOINT ack_fb")
                cur.execute("""
                    UPDATE hd_clinical_alerts SET acknowledged = TRUE
                    WHERE id = %s RETURNING id
                """, (alert_id,))
                row = cur.fetchone()
            if not row:
                conn.close()
                return jsonify({"error": "Alert not found"}), 404
        conn.commit()
        conn.close()
        log_action(
            user_id=g.get("hd_user_id"),
            action="alert.acknowledge",
            resource_type="alert",
            resource_id=alert_id,
            new_values=data,
            ip_address=request.remote_addr or "",
        )
        return jsonify({"alert_id": alert_id, "acknowledged": True, "feedback": fb})
    except Exception as e:
        logger.error("acknowledge_alert error: %s", e)
        return jsonify({"error": str(e)}), 500


# ── Import DOB + BFR from Excel ────────────────────────────

@hd_bp.route("/alerts/quality", methods=["GET"])
@require_role("physician", "admin", "auditor")
def alerts_quality():
    """🎯 ช (1 ธ.ค. 2569): คุณภาพการแจ้งเตือนย้อนหลัง ?days=30 — อ่านอย่างเดียว ไม่มีชื่อ/HN"""
    import os
    from . import alert_quality as aq
    days = min(max(_safe_int(request.args.get("days")) or 30, 1), 180)
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"days": days, "kinds": [], "overall": {}, "suggestions": [], "missed": []})
    cfg = {"severe_sbp": _safe_int(get_setting_value("alert_severe_sbp", "90")) or 90,
           "sbp_drop": _safe_int(get_setting_value("alert_sbp_drop", "20")) or 20}
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            rep = aq.build(conn, days=days, cfg=cfg)
            conn.rollback()
        finally:
            conn.close()
        return jsonify(rep)
    except Exception as e:
        logger.warning("alerts quality: %s", type(e).__name__)
        return jsonify({"days": days, "kinds": [], "overall": {}, "suggestions": [], "missed": [], "error": "โหลดไม่สำเร็จ"}), 500


@hd_bp.route("/patients/import-dob-bfr", methods=["POST"])
@require_role("physician", "admin")
def import_dob_bfr():
    """Batch update date_of_birth + bfr for patients from Excel data."""
    import os, psycopg2
    from datetime import date as _date
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "Database not configured"}), 500
    body = request.get_json(silent=True) or {}
    patients = body.get("patients", [])
    if not patients:
        return jsonify({"error": "No patients data"}), 400

    conn = psycopg2.connect(db_url, connect_timeout=10)
    conn.autocommit = True
    updated = 0
    skipped = 0
    errors = []
    try:
        with conn.cursor() as cur:
            # Ensure bfr column exists
            try:
                cur.execute("ALTER TABLE hd_patient_mapping ADD COLUMN IF NOT EXISTS bfr INTEGER DEFAULT 0")
            except Exception:
                pass
            for p in patients:
                hn = str(p.get("hn", "")).strip()
                if not hn:
                    skipped += 1
                    continue
                # Parse DOB: "18/08/2515" (Buddhist Era) → 1972-08-18
                dob = None
                dob_raw = str(p.get("dob", "")).strip()
                if dob_raw:
                    try:
                        parts = dob_raw.split("/")
                        if len(parts) == 3:
                            d, m, y = int(parts[0]), int(parts[1]), int(parts[2])
                            if y > 2400:
                                y -= 543  # Buddhist Era → CE
                            dob = _date(y, m, d)
                    except Exception:
                        pass
                bfr = p.get("bfr")
                if bfr:
                    try:
                        bfr = int(bfr)
                    except Exception:
                        bfr = None
                try:
                    sets = []
                    vals = []
                    if dob:
                        sets.append("date_of_birth = %s")
                        vals.append(dob)
                    if bfr:
                        sets.append("bfr = %s")
                        vals.append(bfr)
                    if not sets:
                        skipped += 1
                        continue
                    vals.append(hn)
                    cur.execute(f"UPDATE hd_patient_mapping SET {', '.join(sets)} WHERE hn = %s", vals)
                    if cur.rowcount > 0:
                        updated += 1
                    else:
                        skipped += 1
                except Exception as e:
                    errors.append(f"HN {hn}: {e}")
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()

    log_action(user_id=g.get("hd_user_id"), action="patients.import_dob_bfr",
               resource_type="batch", resource_id=None,
               ip_address=request.remote_addr or "",
               details=f"updated={updated} skipped={skipped}")
    return jsonify({"updated": updated, "skipped": skipped, "errors": errors[:10]})


# ── Patients ──────────────────────────────────────────────

@hd_bp.route("/patients", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def list_patients():
    """List HD patients with last HD date and alert count."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"patients": [], "total": 0})
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        search = request.args.get("q", "").strip()
        schedule = request.args.get("schedule", "").strip()
        access = request.args.get("access", "").strip()
        shift_q = request.args.get("shift", "").strip()
        with conn.cursor() as cur:
            # Join with hd_sessions to get last_hd date + unacked alert count
            sql = """SELECT p.id, p.hn, p.hospital_hn, p.patient_name,
                            p.vascular_access, p.dry_weight, p.schedule_days,
                            p.esa_drug, p.esa_dose, p.primary_diagnosis, p.is_active,
                            MAX(s.started_at)::date AS last_hd,
                            COALESCE(SUM(CASE WHEN a.acknowledged = FALSE THEN 1 ELSE 0 END), 0) AS unacked_alerts,
                            p.default_shift
                     FROM hd_patient_mapping p
                     LEFT JOIN hd_sessions s ON s.patient_id = p.id
                     LEFT JOIN hd_clinical_alerts a ON a.session_id = s.id AND a.acknowledged = FALSE
                     WHERE p.is_active = TRUE"""
            params = []
            if search:
                sql += " AND (p.patient_name ILIKE %s OR p.hn ILIKE %s OR p.hospital_hn ILIKE %s)"
                params.extend([f"%{search}%", f"%{search}%", f"%{search}%"])
            if schedule:
                sql += " AND p.schedule_days ILIKE %s"
                params.append(f"%{schedule}%")
            if access:
                sql += " AND UPPER(p.vascular_access) LIKE UPPER(%s)"
                params.append(f"%{access}%")
            if shift_q:
                sql += " AND p.default_shift = %s"
                params.append(shift_q)
            sql += """ GROUP BY p.id, p.hn, p.hospital_hn, p.patient_name,
                               p.vascular_access, p.dry_weight, p.schedule_days,
                               p.esa_drug, p.esa_dose, p.primary_diagnosis, p.is_active, p.default_shift
                       ORDER BY p.hn LIMIT 300"""
            cur.execute(sql, params)
            rows = cur.fetchall()
            try:
                from .serology import latest_for as _sero_latest
                sero = _sero_latest(cur, [r[0] for r in rows])
            except Exception as se:
                logger.warning("list_patients serology: %s", se)
                sero = {}
        conn.close()
        patients = []
        alert_count = 0
        for r in rows:
            unacked = int(r[12]) if r[12] else 0
            if unacked > 0:
                alert_count += 1
            patients.append({
                "id": r[0], "hn": r[1], "hospital_hn": r[2],
                "patient_name": r[3], "vascular_access": r[4],
                "dry_weight": float(r[5]) if r[5] else None,
                "schedule_days": r[6], "esa_drug": r[7], "esa_dose": r[8],
                "primary_diagnosis": r[9], "is_active": r[10],
                "last_hd": str(r[11]) if r[11] else None,
                "unacked_alerts": unacked,
                "default_shift": r[13] if len(r) > 13 else None,
                "serology": sero.get(r[0]),
            })
        # Collect unique schedule and access values for dynamic filters
        schedules = sorted(set(p["schedule_days"] for p in patients if p.get("schedule_days")))
        accesses = sorted(set(p["vascular_access"] for p in patients if p.get("vascular_access")))
        return jsonify({
            "patients": patients, "total": len(patients),
            "alert_count": alert_count,
            "filter_options": {"schedules": schedules, "accesses": accesses},
        })
    except Exception as e:
        logger.error("list_patients error: %s", e)
        return jsonify({"patients": [], "total": 0, "error": str(e)})


# ── Patient Management: CRUD + Lab Summary ────────────────

@hd_bp.route("/patients/<hn>/deactivate", methods=["POST"])
@require_role("physician", "admin")
def deactivate_patient(hn):
    """Soft-delete: is_active = FALSE. ข้อมูลยังอยู่ กู้คืนได้.
    29 พ.ย. 2569 (อนุมัติ): ต้องระบุผลลัพธ์ + วันที่ (เสียชีวิต → หมวดสาเหตุ/สถานที่) → hd_patient_outcomes เพื่อสถิติรายปี"""
    import os, psycopg2
    from . import patient_outcomes as _po
    body = request.get_json(silent=True) or {}
    clean, err = _po.validate(body)
    if err:
        return jsonify({"error": err, "need_outcome": True, "outcomes": _po.OUTCOMES, "causes": _po.CAUSES, "places": _po.PLACES}), 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE hd_patient_mapping SET is_active = FALSE WHERE hn = %s RETURNING id, patient_name", (hn,))
            r = cur.fetchone()
            if not r:
                return jsonify({"error": "ไม่พบ HN"}), 404
        oid = _po.record(conn, r[0], hn, clean, g.get("hd_username") or str(g.get("hd_user_id") or ""))
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="patient.deactivate", resource_type="patient", resource_id=hn,
               new_values={"name": r[1], "outcome": clean["outcome"], "event_date": clean["event_date"].isoformat(),
                           "cause": clean["cause_category"], "place": clean["place"], "outcome_id": oid}, ip_address=request.remote_addr)
    return jsonify({"ok": True, "hn": hn, "name": r[1], "outcome_id": oid,
                    "message": f"ระงับ {r[1]} (HN {hn}) — {_po.OUTCOMES[clean['outcome']]} {clean['event_date'].isoformat()}"})


@hd_bp.route("/patients/<hn>/outcome", methods=["POST"])
@require_role("physician", "admin")
def set_patient_outcome(hn):
    """เติม/แก้ผลลัพธ์ให้ผู้ป่วยที่ระงับไว้แล้ว (เช่น ระงับก่อน 29 พ.ย. โดยไม่มีเหตุผล) — ไม่เปลี่ยน is_active"""
    import os, psycopg2
    from . import patient_outcomes as _po
    clean, err = _po.validate(request.get_json(silent=True) or {})
    if err:
        return jsonify({"error": err}), 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, patient_name, is_active FROM hd_patient_mapping WHERE hn = %s", (hn,))
            r = cur.fetchone()
            if not r:
                return jsonify({"error": "ไม่พบ HN"}), 404
            if r[2]:
                cur.execute("UPDATE hd_patient_mapping SET is_active = FALSE WHERE id = %s", (r[0],))
        oid = _po.record(conn, r[0], hn, clean, g.get("hd_username") or str(g.get("hd_user_id") or ""))
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="patient.outcome", resource_type="patient", resource_id=hn,
               new_values={"outcome": clean["outcome"], "event_date": clean["event_date"].isoformat(), "cause": clean["cause_category"]}, ip_address=request.remote_addr)
    return jsonify({"ok": True, "outcome_id": oid})


@hd_bp.route("/patients/outcomes/options", methods=["GET"])
@require_role("physician", "admin", "nurse")
def patient_outcome_options():
    from . import patient_outcomes as _po
    return jsonify({"outcomes": _po.OUTCOMES, "causes": _po.CAUSES, "places": _po.PLACES})


@hd_bp.route("/patients/outcomes/yearly", methods=["GET"])
@require_role("physician", "admin", "nurse", "auditor")
def patient_outcomes_yearly():
    from . import patient_outcomes as _po
    try:
        year = int(request.args.get("year") or (datetime.now(timezone.utc) + timedelta(hours=7)).year)
    except ValueError:
        return jsonify({"error": "year"}), 400
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        st = _po.yearly_stats(conn, year)
    finally:
        conn.close()
    if request.args.get("format") == "csv":
        from flask import Response
        return Response(_po.csv_export(st), mimetype="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f"attachment; filename=outcomes-{year}.csv"})
    return jsonify(st)


@hd_bp.route("/patients/<hn>/reactivate", methods=["POST"])
@require_role("physician", "admin")
def reactivate_patient(hn):
    """กู้คืนคนไข้ที่ระงับ."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    with conn.cursor() as cur:
        cur.execute("UPDATE hd_patient_mapping SET is_active = TRUE WHERE hn = %s RETURNING id, patient_name", (hn,))
        r = cur.fetchone()
        if not r:
            conn.close()
            return jsonify({"error": "ไม่พบ HN"}), 404
        try:  # 29 พ.ย. 2569: กู้คืน = ยกเลิกผลลัพธ์ที่บันทึกไว้ (เก็บประวัติเป็น reverted)
            from . import patient_outcomes as _po
            _po.revert(conn, r[0])
        except Exception as _poe:  # noqa: BLE001
            logger.info("outcome revert: %s", _poe)
        conn.commit()
    conn.close()
    log_action(user_id=g.get("hd_user_id"), action="patient.reactivate", resource_type="patient", resource_id=hn,
               new_values={"name": r[1]}, ip_address=request.remote_addr)
    return jsonify({"ok": True, "hn": hn, "name": r[1], "message": f"กู้คืน {r[1]} (HN {hn}) แล้ว"})


@hd_bp.route("/patients/<hn>/edit", methods=["POST"])
@require_role("physician", "admin")
def edit_patient(hn):
    """แก้ไขชื่อ, hospital_hn, vascular_access, schedule, DW, shift."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    data = request.get_json(silent=True) or {}
    allowed = {"patient_name", "hospital_hn", "vascular_access", "schedule_days",
               "dry_weight", "default_shift", "esa_drug", "esa_dose", "primary_diagnosis"}
    updates = {k: v for k, v in data.items() if k in allowed and v is not None}
    # 5 ธ.ค. 2569 (แพทย์อนุมัติ — ESA ระบบเดียว): ฟอร์ม ESA 4 ช่องส่งมาเป็น data["esa"] → แปลงเป็นรูปแบบที่เก็บด้วยพจนานุกรมกลาง
    # ไม่ส่ง "esa" = ไม่แตะข้อมูล ESA (ทางเดิม esa_drug/esa_dose ยังใช้ได้เหมือนเดิม)
    if isinstance(data.get("esa"), dict):
        from hd_module import esa_catalog
        esa_fields, esa_err = esa_catalog.from_form(data["esa"])
        if esa_err:
            return jsonify({"error": esa_err}), 400
        updates.pop("esa_drug", None)
        updates.pop("esa_dose", None)
        updates.update(esa_fields)          # esa_per_week อาจเป็น None (ไม่ได้รับ ESA) → เขียน NULL
    if not updates:
        return jsonify({"error": "ไม่มีข้อมูลที่จะแก้"}), 400
    conn = psycopg2.connect(db_url, connect_timeout=5)
    with conn.cursor() as cur:
        sets = ", ".join(f"{k} = %s" for k in updates)
        vals = list(updates.values()) + [hn]
        cur.execute(f"UPDATE hd_patient_mapping SET {sets} WHERE hn = %s RETURNING id, patient_name", vals)
        r = cur.fetchone()
        if not r:
            conn.close()
            return jsonify({"error": "ไม่พบ HN"}), 404
        conn.commit()
    conn.close()
    log_action(user_id=g.get("hd_user_id"), action="patient.edit", resource_type="patient", resource_id=hn,
               new_values=updates, ip_address=request.remote_addr)
    return jsonify({"ok": True, "hn": hn, "updated": updates})


@hd_bp.route("/patients/create", methods=["POST"])
@require_role("physician", "nurse", "admin")
def create_patient():
    """เพิ่มคนไข้ใหม่."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    data = request.get_json(silent=True) or {}
    hn = (data.get("hn") or "").strip()
    name = (data.get("patient_name") or "").strip()
    if not hn or not name:
        return jsonify({"error": "ต้องระบุ HN และชื่อ-สกุล"}), 400
    conn = psycopg2.connect(db_url, connect_timeout=5)
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s", (hn,))
        if cur.fetchone():
            conn.close()
            return jsonify({"error": f"HN {hn} มีอยู่แล้ว"}), 409
        cur.execute("""INSERT INTO hd_patient_mapping (hn, patient_name, hospital_hn, vascular_access,
                       schedule_days, dry_weight, default_shift, is_active)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE) RETURNING id""",
                    (hn, name, data.get("hospital_hn", ""), data.get("vascular_access", ""),
                     data.get("schedule_days", ""), data.get("dry_weight"), data.get("default_shift", "morning")))
        pid = cur.fetchone()[0]
        conn.commit()
    conn.close()
    log_action(user_id=g.get("hd_user_id"), action="patient.create", resource_type="patient", resource_id=hn,
               new_values={"name": name, "id": pid}, ip_address=request.remote_addr)
    return jsonify({"ok": True, "id": pid, "hn": hn, "patient_name": name}), 201


@hd_bp.route("/patients/inactive", methods=["GET"])
@require_role("physician", "admin")
def list_inactive_patients():
    """รายชื่อคนไข้ที่ระงับ — สำหรับกู้คืน."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    from . import patient_outcomes as _po
    try:
        items = _po.inactive_list(conn)   # 29 พ.ย. 2569: พร้อมผลลัพธ์ (เสียชีวิต/ย้าย/…) และรายการที่ยังไม่ระบุเหตุผล
    finally:
        conn.close()
    return jsonify({"patients": items, "total": len(items), "missing_outcome": sum(1 for x in items if not x.get("outcome")),
                    "outcomes": _po.OUTCOMES, "causes": _po.CAUSES, "places": _po.PLACES})


@hd_bp.route("/patients/simple-list", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def patients_simple_list():
    """รายชื่อคนไข้แบบง่ายที่สุด — ไม่ JOIN, ไม่ใช้ VIEW, ไม่มีทาง crash."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"patients": []})
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT hn, patient_name, vascular_access, schedule_days FROM hd_patient_mapping WHERE is_active = TRUE ORDER BY patient_name LIMIT 300")
            rows = cur.fetchall()
        conn.close()
        return jsonify({"patients": [{"hn": r[0], "name": r[1], "va": r[2], "sched": r[3]} for r in rows]})
    except Exception as e:
        logger.error("patients_simple_list: %s", e)
        return jsonify({"patients": [], "error": str(e)})


def _latest_measured_labs(cur, pids):
    """5 ธ.ค. 2569 (แพทย์อนุมัติ): ค่าวัดจริงล่าสุดของ Hb / K / Kt/V รายคน → {patient_id: {"hb": (ค่า, วันที่), "k": ..., "ktv": ...}}
    เดิมหน้ารวม Lab ใช้ค่าจาก "แถววันที่ล่าสุด" แถวเดียว → แถวที่มีแต่ Hct (นำเข้ารายเดือน) ทำให้ Hb/K/Kt/V ที่มีอยู่หายจากการ์ด
    ล้ม = ผู้เรียกจับข้อผิดพลาดแล้วใช้ค่าจากแถวล่าสุดตามเดิม"""
    out = {}
    if not pids:
        return out
    queries = (
        ("hb", """SELECT DISTINCT ON (patient_id) patient_id, hb, lab_date FROM hd_labs
                  WHERE patient_id = ANY(%s) AND hb IS NOT NULL ORDER BY patient_id, lab_date DESC NULLS LAST"""),
        ("k", """SELECT DISTINCT ON (patient_id) patient_id, k, lab_date FROM hd_labs
                 WHERE patient_id = ANY(%s) AND k IS NOT NULL ORDER BY patient_id, lab_date DESC NULLS LAST"""),
        ("ktv", """SELECT DISTINCT ON (patient_id) patient_id, ktv, lab_date FROM hd_labs
                   WHERE patient_id = ANY(%s) AND ktv IS NOT NULL ORDER BY patient_id, lab_date DESC NULLS LAST"""),
    )
    for col, sql in queries:
        cur.execute(sql, (list(pids),))
        for pid, v, d in cur.fetchall():
            out.setdefault(pid, {})[col] = (float(v), d)
    return out


def _esa_profile_map(cur):
    """{patient_id: {"esa_drug", "esa_dose", "esa_per_week", "esa": รูปแบบแสดงผลจากพจนานุกรมกลาง}} ของคนไข้ที่ยังใช้งาน"""
    from hd_module import esa_catalog
    cur.execute("SELECT id, esa_drug, esa_dose, esa_per_week FROM hd_patient_mapping WHERE is_active = TRUE")
    out = {}
    for pid, drug, dose, epw in cur.fetchall():
        epw_f = float(epw) if epw is not None else None
        out[pid] = {"esa_drug": drug or "", "esa_dose": dose or "", "esa_per_week": epw_f,
                    "esa": esa_catalog.describe(drug, dose, epw_f)}
    return out


@hd_bp.route("/patients/with-lab-summary", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def patients_with_lab_summary():
    """รายชื่อคนไข้ + ค่า Lab ล่าสุด (Hb, K+, Kt/V) สำหรับหน้า Lab Index."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"patients": []})
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        conn.autocommit = True  # each query independent — one fail doesn't break the rest
        with conn.cursor() as cur:
            # Try full query with hd_labs VIEW first
            rows = None
            try:
                cur.execute("""SELECT p.hn, p.patient_name, p.vascular_access, p.schedule_days,
                                      p.is_active, p.default_shift,
                                      lb.lab_date, lb.hb, lb.k, lb.ktv, hc.hct, hc.lab_date, p.id, p.hospital_hn, p.dry_weight
                               FROM hd_patient_mapping p
                               LEFT JOIN LATERAL (
                                   SELECT lab_date, hb, k, ktv FROM hd_labs
                                   WHERE patient_id = p.id ORDER BY lab_date DESC NULLS LAST LIMIT 1
                               ) lb ON TRUE
                               LEFT JOIN LATERAL (   -- 5 ธ.ค. 2569: Hct ล่าสุดที่มีค่าจริง (แสดงบนการ์ดหน้ารวม Lab)
                                   SELECT hct, lab_date FROM hd_labs
                                   WHERE patient_id = p.id AND hct IS NOT NULL ORDER BY lab_date DESC NULLS LAST LIMIT 1
                               ) hc ON TRUE
                               WHERE p.is_active = TRUE
                               ORDER BY lb.lab_date ASC NULLS FIRST, p.patient_name""")
                rows = cur.fetchall()
            except Exception as view_err:
                logger.warning("with-lab-summary: hd_labs VIEW failed (%s), falling back to basic query", view_err)
            # Fallback: just patient list without lab data
            if rows is None:
                try:
                    cur.execute("""SELECT hn, patient_name, vascular_access, schedule_days,
                                         is_active, NULL::VARCHAR,
                                         NULL::DATE, NULL::NUMERIC, NULL::NUMERIC, NULL::NUMERIC, NULL::NUMERIC, NULL::DATE, id, hospital_hn, dry_weight
                                  FROM hd_patient_mapping WHERE is_active = TRUE
                                  ORDER BY patient_name""")
                    rows = cur.fetchall()
                except Exception as e2:
                    logger.error("with-lab-summary fallback also failed: %s", e2)
                    rows = []
            esa_map = {}
            try:        # 5 ธ.ค. 2569: ESA ของคนไข้ (แยกคำสั่งอ่าน — พลาดก็ไม่กระทบรายชื่อ/ผล Lab)
                esa_map = _esa_profile_map(cur)
            except Exception as esa_err:  # noqa: BLE001
                logger.warning("lab summary: ESA profile failed (%s) — ไม่แสดง ESA", type(esa_err).__name__)
                esa_map = {}
            meas = {}
            try:
                meas = _latest_measured_labs(cur, [r[12] for r in rows])
            except Exception as m_err:  # noqa: BLE001
                logger.warning("lab summary: latest measured labs failed (%s) — ใช้ค่าจากแถวล่าสุดตามเดิม", type(m_err).__name__)
                meas = {}
        conn.close()
        patients = []
        for r in rows:
            lab_date = r[6].isoformat() if r[6] else None
            lab_age = (_thai_today() - r[6]).days if r[6] else None
            m = meas.get(r[12]) or {}

            def _pick(key, row_val):
                """→ (ค่า, วันที่ของค่า ถ้าไม่ใช่แถวล่าสุด) — ไม่มีค่าวัดจริง = ค่าจากแถวล่าสุดตามเดิม"""
                if key in m:
                    v, d = m[key]
                    return v, (d.isoformat() if d and d != r[6] else None)
                return (float(row_val) if row_val else None), None
            hb, hb_d = _pick("hb", r[7])
            k, k_d = _pick("k", r[8])
            ktv, ktv_d = _pick("ktv", r[9])
            patients.append({
                "hn": r[0], "patient_name": r[1], "vascular_access": r[2],
                "schedule_days": r[3], "is_active": r[4], "default_shift": r[5],
                "lab_date": lab_date, "lab_age_days": lab_age,
                "hb": hb, "k": k, "ktv": ktv,
                "hb_date": hb_d, "k_date": k_d, "ktv_date": ktv_d,       # มีค่าเมื่อค่านั้นมาจากวันที่เก่ากว่าแถวล่าสุด
                "hct": float(r[10]) if r[10] is not None else None,
                "hct_date": r[11].isoformat() if r[11] else None,
                # 5 ธ.ค. 2569: ให้กล่อง "แก้ไขข้อมูลคนไข้" ของหน้า Lab แสดงค่าจริง (เดิมว่าง → กดบันทึกแล้วเขียนค่าว่างทับ)
                "hospital_hn": r[13] or "", "dry_weight": float(r[14]) if r[14] is not None else None,
                # 5 ธ.ค. 2569: ESA ที่เก็บจริง + รูปแบบแสดงผลเดียวทั้งระบบ (กล่องแก้ไขในทะเบียนคนไข้เดิมว่าง → บันทึกแล้วเขียนค่าว่างทับ)
                **(esa_map.get(r[12]) or {"esa_drug": "", "esa_dose": "", "esa_per_week": None, "esa": None}),
            })
        return jsonify({"patients": patients, "total": len(patients)})
    except Exception as e:
        logger.error("patients_with_lab_summary: %s", e)
        return jsonify({"patients": [], "error": str(e)})


@hd_bp.route("/labs/snapshot", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def labs_snapshot():
    """ผล Lab ของทุกคน ณ วันที่เลือก (?date=YYYY-MM-DD) — ค่า Lab ล่าสุดที่ไม่เกินวันนั้น
    + รายการวันที่ที่มีผล Lab (สำหรับ dropdown เลือกย้อนหลัง). NEW endpoint — ไม่แตะของเดิม."""
    import os, psycopg2
    from datetime import date as _date
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"patients": [], "dates": []})
    q_date = (request.args.get("date") or "").strip()
    try:
        as_of = _date.fromisoformat(q_date) if q_date else _thai_today()
    except ValueError:
        return jsonify({"error": f"รูปแบบวันที่ไม่ถูกต้อง: {q_date} (ใช้ YYYY-MM-DD)"}), 400
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        conn.autocommit = True
        dates, rows = [], []
        with conn.cursor() as cur:
            try:
                cur.execute("""SELECT DISTINCT lab_date FROM hd_labs
                               WHERE lab_date IS NOT NULL ORDER BY lab_date DESC LIMIT 48""")
                dates = [r[0].isoformat() for r in cur.fetchall()]
            except Exception as e:
                logger.warning("labs_snapshot dates: %s", e)
            try:
                cur.execute("""SELECT p.hn, p.patient_name, p.vascular_access, p.schedule_days,
                                      lb.lab_date, lb.hb, lb.k, lb.ktv
                               FROM hd_patient_mapping p
                               LEFT JOIN LATERAL (
                                   SELECT lab_date, hb, k, ktv FROM hd_labs
                                   WHERE patient_id = p.id AND lab_date <= %s
                                   ORDER BY lab_date DESC NULLS LAST LIMIT 1
                               ) lb ON TRUE
                               WHERE p.is_active = TRUE
                               ORDER BY p.patient_name""", (as_of,))
                rows = cur.fetchall()
            except Exception as e:
                logger.error("labs_snapshot query: %s", e)
        conn.close()
        patients = [{
            "hn": r[0], "patient_name": r[1], "vascular_access": r[2], "schedule_days": r[3],
            "lab_date": r[4].isoformat() if r[4] else None,
            "lab_age_days": (as_of - r[4]).days if r[4] else None,
            "hb": float(r[5]) if r[5] is not None else None,
            "k": float(r[6]) if r[6] is not None else None,
            "ktv": float(r[7]) if r[7] is not None else None,
        } for r in rows]
        return jsonify({"as_of": as_of.isoformat(), "patients": patients,
                        "total": len(patients), "dates": dates})
    except Exception as e:
        logger.error("labs_snapshot: %s", e)
        return jsonify({"patients": [], "dates": [], "error": str(e)})


WEEK_DAYS = ["จ", "อ", "พ", "พฤ", "ศ", "ส", "อา"]
SHIFT_ORDER = ["morning", "afternoon", "evening"]


@hd_bp.route("/patients/weekly-grid", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor", "display")
def patients_weekly_grid():
    """Who dialyses on which day and round: 7 days × 3 shifts from the roster
    (hd_patient_mapping.schedule_days / default_shift). Read-only; capacity = TOTAL_BEDS."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    grid = {d: {sh: [] for sh in SHIFT_ORDER + ["unknown"]} for d in WEEK_DAYS}
    no_days, total = [], 0
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""SELECT hn, patient_name, schedule_days, default_shift, vascular_access, hd_per_week, id
                           FROM hd_patient_mapping WHERE is_active = TRUE ORDER BY patient_name""")
            prow = cur.fetchall()
            from .serology import latest_for as _sero_latest
            sero = _sero_latest(cur, [r[6] for r in prow])
            for hn, name, days, shift, va, hdw, pid in prow:
                total += 1
                sr = sero.get(pid) or {}
                item = {"hn": hn, "name": name, "va": va or "", "shift": shift or "", "hd_per_week": hdw,
                        "hbsag": sr.get("hbsag"), "antihcv": sr.get("antihcv")}
                parts = [x.strip() for x in str(days or "").replace("/", ",").split(",") if x.strip()]
                parts = [x for x in parts if x in WEEK_DAYS]
                if not parts:
                    no_days.append(item)
                    continue
                for d in parts:
                    grid[d][shift if shift in SHIFT_ORDER else "unknown"].append(item)
        conn.close()
    except Exception as e:
        logger.error("weekly_grid error: %s", e)
        return jsonify({"error": str(e)}), 500
    counts = {d: {sh: len(grid[d][sh]) for sh in grid[d]} for d in WEEK_DAYS}
    return jsonify({"days": WEEK_DAYS, "shifts": SHIFT_ORDER, "capacity": HdConfig.TOTAL_BEDS, "grid": grid,
                    "counts": counts, "no_days": no_days, "total": total,
                    "generated_at": (datetime.now(timezone.utc) + timedelta(hours=7)).isoformat(timespec="minutes")})


def notify_patients_new_results(hns, kind="ผลเลือด"):
    """ว้าว: push "ผลใหม่มาแล้ว" to LINE-linked patients after a confirmed import.

    Quota-guarded by LINE_PUSH_FN (monthly-quota check lives inside push_message),
    PDPA-aware (withdrawn always blocks; required consent per ⚙️), never raises.
    → {"notified": n, "no_line": n, "blocked": n, "off": bool}"""
    import os
    out = {"notified": 0, "no_line": 0, "blocked": 0, "off": False}
    try:
        if (get_setting_value("patient_lab_notify", "on") or "on").lower() in ("off", "0", "false"):
            out["off"] = True
            return out
        push_fn = current_app.config.get("LINE_PUSH_FN")
        if not push_fn:
            return out
        require_consent = (get_setting_value("patient_push_requires_consent", "off") or "off").lower() == "on"
        consent = {}
        try:
            import psycopg2
            from .pdpa import status_for
            _c = psycopg2.connect(os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", ""), connect_timeout=5)
            try:
                with _c.cursor() as cur:
                    for hn in set(hns):
                        consent[hn] = (status_for(cur, hn).get("line_messaging") or {}).get("status")
            finally:
                _c.close()
        except Exception as e:
            logger.warning("notify consent lookup: %s", e)
        liff_id = os.environ.get("LIFF_ID", "")
        base = (os.environ.get("RENDER_EXTERNAL_URL") or "https://ranong-raktai-ai-cloud.onrender.com").rstrip("/")
        url = f"https://liff.line.me/{liff_id}/hd-labs" if liff_id else f"{base}/liff/hd-labs"
        msg = ("🩸 " + kind + "ใหม่ของคุณมาแล้ว\n"
               "━━━━━━━━━━━━\n"
               "แตะดูค่าเลือด กราฟแนวโน้ม และคำแนะนำ:\n" + url +
               "\n\n(ข้อความอัตโนมัติจากคลินิกระนอง รักษ์ไต)")
        # 🌟 WOW: แล็บฉบับภาษาบ้านรายคน (rule-based) + ลิงก์โค้ชอาหาร — ล้มเหลว = ใช้ข้อความเดิม
        friendly = {}
        try:
            import psycopg2
            from .patient_engage import build_lab_friendly_message, make_token
            from datetime import datetime as _dtf, timezone as _tzf, timedelta as _tdf
            _day = _dtf.now(_tzf(_tdf(hours=7))).strftime("%Y%m%d")
            _cf = psycopg2.connect(os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", ""), connect_timeout=5)
            try:
                with _cf.cursor() as cur:
                    for hn in set(hns):
                        fm = build_lab_friendly_message(cur, hn, kind=kind)
                        if fm:
                            food_url = f"{base}/hd/food/{make_token('food', hn, _day)}?openExternalBrowser=1"
                            friendly[hn] = fm + f"\n\n🔎 ดูกราฟแนวโน้ม: {url}\n🍲 ไม่แน่ใจว่ามื้อไหนกินได้ไหม? ถ่ายรูปถามโค้ชอาหาร: {food_url}"
            finally:
                _cf.close()
        except Exception as e:
            logger.warning("friendly lab msg: %s", e)
        for hn in sorted(set(hns)):
            st = consent.get(hn)
            if st == "withdrawn" or (require_consent and st != "given"):
                out["blocked"] += 1
                continue
            lid = _resolve_patient_line_id(hn)
            if not lid:
                out["no_line"] += 1
                continue
            try:
                if push_fn(lid, (friendly.get(hn) or msg)[:4900]) is not False:
                    out["notified"] += 1
            except Exception as e:
                logger.warning("notify patient %s: %s", hn, e)
        if out["notified"]:
            log_action(user_id=g.get("hd_user_id"), action="labs.patient_notify", resource_type="labs",
                       new_values={"kind": kind, **out}, ip_address=(request.remote_addr or "") if request else "")
    except Exception as e:
        logger.warning("notify_patients_new_results: %s", e)
    return out


@hd_bp.route("/patients/<hn>/goal", methods=["GET", "POST"])
@require_role("physician", "nurse", "admin")
def patient_goal(hn):
    """🎯 เป้าหมายจากแพทย์ รายคน — shown on the patient's own portal.

    GET → current goal. POST {goal} (physician only) sets it; empty goal clears.
    Setting a goal pushes one LINE message to the linked patient (quota/PDPA-guarded)."""
    import os
    import psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        if request.method == "GET":
            with conn.cursor() as cur:
                cur.execute("SELECT patient_goal, goal_set_by, goal_set_at FROM hd_patient_mapping WHERE hn = %s", (hn,))
                r = cur.fetchone()
            if not r:
                return jsonify({"error": "ไม่พบผู้ป่วย"}), 404
            return jsonify({"hn": hn, "goal": r[0] or "", "set_by": r[1],
                            "set_at": r[2].isoformat() if r[2] else None})
        if g.get("hd_role") != "physician" and g.get("hd_role") != "admin":
            return jsonify({"error": "เฉพาะแพทย์เท่านั้นที่ตั้งเป้าหมายได้"}), 403
        data = request.get_json(silent=True) or {}
        goal = (data.get("goal") or "").strip()[:300]
        who = g.get("hd_username") or str(g.get("hd_user_id") or "")
        with conn.cursor() as cur:
            cur.execute("""UPDATE hd_patient_mapping SET patient_goal = %s,
                           goal_set_by = CASE WHEN %s <> '' THEN %s ELSE NULL END,
                           goal_set_at = CASE WHEN %s <> '' THEN NOW() ELSE NULL END,
                           updated_at = NOW() WHERE hn = %s RETURNING id""",
                        (goal or None, goal, who, goal, hn))
            if not cur.fetchone():
                return jsonify({"error": "ไม่พบผู้ป่วย"}), 404
        conn.commit()
        log_action(user_id=g.get("hd_user_id"), action="patient.goal_set", resource_type="patient", resource_id=hn,
                   new_values={"goal": goal}, ip_address=request.remote_addr or "")
        pushed = {}
        if goal:
            pushed = notify_patients_new_results([hn], kind="🎯 เป้าหมายจากแพทย์")
        return jsonify({"ok": True, "goal": goal, "pushed": pushed.get("notified", 0)})
    finally:
        conn.close()


@hd_bp.route("/patients/<hn>/bookings", methods=["GET"])
@require_role("physician", "nurse", "admin")
def patient_bookings(hn):
    """รอบที่จองไว้ล่วงหน้าของผู้ป่วย (วันนี้เป็นต้นไป) — ใช้ในหน้าต่างจองรอบ."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"items": []})
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute("""SELECT s.id, s.session_date, COALESCE(s.shift,'morning'), s.bed_number
                           FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                           WHERE p.hn = %s AND s.status = 'scheduled' AND s.session_date >= %s
                           ORDER BY s.session_date, s.shift LIMIT 20""", (hn, _thai_today().isoformat()))
            items = [{"session_id": r[0], "date": r[1].isoformat(), "shift": r[2], "bed": r[3]} for r in cur.fetchall()]
    finally:
        conn.close()
    return jsonify({"items": items})


@hd_bp.route("/schedule/bed-availability", methods=["GET"])
@require_role("physician", "nurse", "admin")
def bed_availability():
    """เตียงที่ถูกใช้/จองแล้วในวัน+รอบที่ระบุ — ?date=YYYY-MM-DD&shift=morning."""
    import os, psycopg2
    from datetime import date as _date
    try:
        day = _date.fromisoformat((request.args.get("date") or _thai_today().isoformat())[:10])
    except ValueError:
        return jsonify({"error": "รูปแบบวันที่ไม่ถูกต้อง"}), 400
    shift = request.args.get("shift", "morning")
    if shift not in ("morning", "afternoon", "evening"):
        shift = "morning"
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    taken = {}
    if db_url:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            with conn.cursor() as cur:
                cur.execute("""SELECT s.bed_number, p.patient_name FROM hd_sessions s
                               JOIN hd_patient_mapping p ON p.id = s.patient_id
                               WHERE s.session_date = %s AND COALESCE(s.shift,'morning') = %s
                                 AND s.status IN ('scheduled', 'in_progress')""", (day.isoformat(), shift))
                taken = {int(r[0]): r[1] for r in cur.fetchall() if r[0]}
        finally:
            conn.close()
    return jsonify({"date": day.isoformat(), "shift": shift, "total_beds": HdConfig.TOTAL_BEDS,
                    "taken": [{"bed": b, "name": n} for b, n in sorted(taken.items())]})


@hd_bp.route("/patients/<hn>/portal-link", methods=["GET"])
@require_role("physician", "nurse", "admin")
def patient_portal_link(hn):
    """Signed Patient-Portal link for one patient (staff hands it to the patient / prints QR)."""
    import os
    base = (os.environ.get("RENDER_EXTERNAL_URL") or "https://ranong-raktai-ai-cloud.onrender.com").rstrip("/")
    url = f"{base}/hd/my/{portal_token(hn)}"
    qr = None
    try:
        import io as _io

        import segno
        buf = _io.BytesIO()
        segno.make(url).save(buf, kind="png", scale=5)
        import base64 as _b64
        qr = "data:image/png;base64," + _b64.b64encode(buf.getvalue()).decode()
    except Exception:
        pass
    log_action(user_id=g.get("hd_user_id"), action="patient.portal_link", resource_type="patient", resource_id=hn,
               ip_address=request.remote_addr or "")
    return jsonify({"hn": hn, "url": url, "qr": qr})


# ══════════════════════════════════════════════════════════
# 🪪 Dialysis Passport — บัตรฟอกไตฉุกเฉินสำหรับ ER/รพ.อื่น (ว้าว C, 27 พ.ย. 2569)
# ══════════════════════════════════════════════════════════

def _passport_db():
    import os
    import psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return None
    return psycopg2.connect(db_url, connect_timeout=5)


def _passport_qr(url):
    try:
        import base64 as _b64
        import io as _io
        import segno
        buf = _io.BytesIO()
        segno.make(url, error="m").save(buf, kind="png", scale=6, border=2)
        return "data:image/png;base64," + _b64.b64encode(buf.getvalue()).decode()
    except Exception:
        return None


def _passport_issue_response(hn, created_by, via):
    """ออกลิงก์ + QR (ใช้ร่วมกันระหว่างเจ้าหน้าที่และ Portal) → (json, status)"""
    import os
    from . import passport as pp
    if not pp.is_enabled():
        return {"error": "ฟีเจอร์บัตรฟอกไตฉุกเฉินยังไม่เปิดใช้ (⚙️ ตั้งค่า → Dialysis Passport)", "code": "disabled"}, 403
    conn = _passport_db()
    if not conn:
        return {"error": "ระบบไม่พร้อม"}, 503
    try:
        with conn.cursor() as cur:
            pp.ensure_schema(cur)
            cur.execute("SELECT 1 FROM hd_patient_mapping WHERE hn = %s AND is_active = TRUE", (str(hn),))
            if not cur.fetchone():
                return {"error": "ไม่พบผู้ป่วย"}, 404
            row = pp.issue(cur, hn, created_by, via=via, hours=pp.ttl_hours())
        conn.commit()
    finally:
        conn.close()
    base = (os.environ.get("RENDER_EXTERNAL_URL") or "https://ranong-raktai-ai-cloud.onrender.com").rstrip("/")
    url = f"{base}/hd/passport/{row['token']}"
    exp = row["expires_at"] + timedelta(hours=7)
    return {"hn": hn, "url": url, "qr": _passport_qr(url), "token_id": row["id"],
            "expires_at": exp.strftime("%Y-%m-%d %H:%M"), "ttl_hours": pp.ttl_hours(), "via": via}, 200


@hd_bp.route("/patients/hn/<hn>/passport", methods=["POST"])
@require_role("physician", "nurse", "admin")
def passport_issue_staff(hn):
    """เจ้าหน้าที่สร้างบัตรฉุกเฉินให้ผู้ป่วย (แสดง QR ให้สแกน/พิมพ์)"""
    body, status = _passport_issue_response(hn, f"hd_user:{g.get('hd_user_id')}", "staff")
    if status == 200:
        log_action(user_id=g.get("hd_user_id"), action="passport.issue", resource_type="patient", resource_id=hn,
                   new_values={"token_id": body["token_id"], "via": "staff"}, ip_address=request.remote_addr or "")
    return jsonify(body), status


@hd_bp.route("/patients/hn/<hn>/passport", methods=["GET"])
@require_role("physician", "nurse", "admin")
def passport_list_staff(hn):
    from . import passport as pp
    conn = _passport_db()
    if not conn:
        return jsonify({"error": "ระบบไม่พร้อม"}), 503
    try:
        with conn.cursor() as cur:
            pp.ensure_schema(cur)
            rows = pp.active_for(cur, hn)
        conn.commit()
    finally:
        conn.close()
    out = []
    for r in rows:
        out.append({"id": r["id"], "via": r["created_via"], "views": r["views"],
                    "created_at": (r["created_at"] + timedelta(hours=7)).strftime("%Y-%m-%d %H:%M") if r["created_at"] else None,
                    "expires_at": (r["expires_at"] + timedelta(hours=7)).strftime("%Y-%m-%d %H:%M"),
                    "last_viewed_at": (r["last_viewed_at"] + timedelta(hours=7)).strftime("%Y-%m-%d %H:%M") if r["last_viewed_at"] else None})
    return jsonify({"hn": hn, "enabled": pp.is_enabled(), "active": out})


@hd_bp.route("/passport/<int:token_id>/revoke", methods=["POST"])
@require_role("physician", "nurse", "admin")
def passport_revoke_staff(token_id):
    from . import passport as pp
    conn = _passport_db()
    if not conn:
        return jsonify({"error": "ระบบไม่พร้อม"}), 503
    try:
        with conn.cursor() as cur:
            ok = pp.revoke(cur, token_id)
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="passport.revoke", resource_type="passport", resource_id=str(token_id),
               ip_address=request.remote_addr or "")
    return jsonify({"revoked": ok})


@hd_bp.route("/my/<token>/passport", methods=["POST"])
def passport_issue_portal(token):
    """ผู้ป่วยกดสร้างเองจาก Patient Portal (ลิงก์ HMAC ของผู้ป่วย) = ความยินยอม · ใช้ token เดิมถ้ายัง active"""
    hn = _portal_hn_from_token(token)
    if not hn:
        return jsonify({"error": "ลิงก์ไม่ถูกต้อง"}), 404
    body, status = _passport_issue_response(hn, "patient_portal", "portal")
    if status == 200:
        log_action(user_id=None, action="passport.issue", resource_type="patient", resource_id=hn,
                   new_values={"token_id": body["token_id"], "via": "portal"}, ip_address=request.remote_addr or "")
    return jsonify(body), status


@hd_bp.route("/my/<token>/passport/revoke", methods=["POST"])
def passport_revoke_portal(token):
    """ผู้ป่วยเพิกถอนบัตรฉุกเฉินของตัวเองทั้งหมด"""
    from . import passport as pp
    hn = _portal_hn_from_token(token)
    if not hn:
        return jsonify({"error": "ลิงก์ไม่ถูกต้อง"}), 404
    conn = _passport_db()
    if not conn:
        return jsonify({"error": "ระบบไม่พร้อม"}), 503
    n = 0
    try:
        with conn.cursor() as cur:
            pp.ensure_schema(cur)
            for r in pp.active_for(cur, hn):
                n += 1 if pp.revoke(cur, r["id"], hn) else 0
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=None, action="passport.revoke_all", resource_type="patient", resource_id=hn,
               new_values={"count": n}, ip_address=request.remote_addr or "")
    return jsonify({"revoked": n})


_PASSPORT_VIEWS = {}   # ip → [timestamps] กันยิงเดา token (ต่อ worker)


def _passport_rate_ok(ip, limit=30, window=300):
    import time as _t
    now = _t.time()
    hist = [t for t in _PASSPORT_VIEWS.get(ip, []) if now - t < window]
    hist.append(now)
    _PASSPORT_VIEWS[ip] = hist
    if len(_PASSPORT_VIEWS) > 5000:
        _PASSPORT_VIEWS.clear()
    return len(hist) <= limit


@hd_web.route("/passport/<token>")
def passport_public_page(token):
    """🪪 หน้าสาธารณะอ่านอย่างเดียว (ไม่ต้อง login) — ER/รพ.อื่นเปิดจาก QR · noindex · นับการเปิด"""
    from . import passport as pp
    lang = "en" if (request.args.get("lang") or "").lower() == "en" else "th"
    ip = request.remote_addr or ""
    def _page(st, code, **kw):
        r = make_response(render_template("hd_passport.html", status=st, lang=lang, token=token,
                                          data=kw.get("data"), access_warn=kw.get("access_warn"), expires_at=kw.get("expires_at")), code)
        r.headers["X-Robots-Tag"] = "noindex, nofollow"
        r.headers["Cache-Control"] = "no-store"
        r.headers["Referrer-Policy"] = "no-referrer"
        return r
    if not _passport_rate_ok(ip):
        return _page("rate", 429)
    if not pp.is_enabled():
        return _page("disabled", 404)
    conn = _passport_db()
    if not conn:
        return _page("unavailable", 503)
    status, row, data = "missing", None, None
    try:
        with conn.cursor() as cur:
            pp.ensure_schema(cur)
            status, row = pp.lookup(cur, token)
            if status == "active":
                data = pp.assemble(cur, row["hn"])
                pp.record_view(cur, row["id"])
        conn.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning("passport page: %s", e)
        status = "unavailable"
    finally:
        conn.close()
    if status == "active" and row:
        log_action(user_id=None, action="passport.view", resource_type="passport", resource_id=str(row["id"]),
                   new_values={"hn": row["hn"], "lang": lang}, ip_address=ip)
    if status == "active" and not data:
        status = "missing"
    warn = pp.access_warning((data or {}).get("profile", {}).get("vascular_access")) if data else None
    exp = (row["expires_at"] + timedelta(hours=7)).strftime("%d/%m/%Y %H:%M") if row else None
    return _page(status, 200 if status == "active" else (410 if status in ("expired", "revoked") else 404),
                 data=data, access_warn=warn, expires_at=exp)


@hd_bp.route("/patients/<hn>/card.pdf", methods=["GET"])
@require_role("physician", "nurse", "admin")
def patient_card_pdf(hn):
    """บัตรผู้ป่วย + QR เป็น PDF — พิมพ์ได้จากมือถือทุกเครื่อง (window.print ใช้ไม่ได้บนมือถือหลายรุ่น)."""
    import os, psycopg2
    from flask import Response
    from .patient_card_pdf import card_pdf
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no database"}), 503
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute("""SELECT patient_name, hospital_hn, schedule_days, default_shift, vascular_access, dry_weight
                           FROM hd_patient_mapping WHERE hn = %s""", (hn,))
            r = cur.fetchone()
    finally:
        conn.close()
    if not r:
        return jsonify({"error": "ไม่พบผู้ป่วย"}), 404
    p = {"hn": hn, "name": r[0], "hospital_hn": r[1], "schedule_days": r[2], "default_shift": r[3],
         "vascular_access": r[4], "dry_weight": r[5]}
    base = (os.environ.get("RENDER_EXTERNAL_URL") or "https://ranong-raktai-ai-cloud.onrender.com").rstrip("/")
    pdf = card_pdf(p, f"{base}/hd/my/{portal_token(hn)}")
    log_action(user_id=g.get("hd_user_id"), action="patient.card_pdf", resource_type="patient", resource_id=hn,
               ip_address=request.remote_addr or "")
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="patient-card-{hn}.pdf"',
                             "Cache-Control": "no-store"})


@hd_bp.route("/labs/serology/import", methods=["POST"])
@require_role("physician", "nurse", "admin")
def serology_import():
    """Upload CSV/XLSX of HN · ชื่อ · HBsAg · Anti-HCV · วันที่. form confirm=1 writes; otherwise preview only.
    Rows are matched by HN and the first name must agree with the registry — mismatches are listed, never written."""
    import os
    import psycopg2
    from .lab_import import parse_date as _pd
    from .serology import apply as _sero_apply, parse_import
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "ไม่มีไฟล์"}), 400
    confirm = request.form.get("confirm") == "1"
    default_date = _pd(request.form.get("date", ""), None)
    try:
        rows, errors = parse_import(f.filename, f.read(), default_date)
    except Exception as e:
        return jsonify({"error": f"อ่านไฟล์ไม่ได้: {e}"}), 400
    if not rows:
        return jsonify({"error": "ไม่พบแถวข้อมูล", "errors": errors}), 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=10)
        with conn.cursor() as cur:
            res = _sero_apply(cur, rows, confirm=confirm, source="import:" + (f.filename or "serology")[:40])
        if confirm:
            conn.commit()
        conn.close()
    except Exception as e:
        logger.error("serology import: %s", e)
        return jsonify({"error": str(e)}), 500
    res["errors"] = errors
    res["confirmed"] = confirm
    if confirm:
        log_action(user_id=g.get("hd_user_id"), action="labs.import_serology", resource_type="labs",
                   new_values={"written": res["written"], "pos_hbsag": res["pos_hbsag"], "pos_antihcv": res["pos_antihcv"],
                               "file": (f.filename or "")[:80]}, ip_address=request.remote_addr or "")
        if res.get("written"):
            res["patient_notify"] = notify_patients_new_results(
                [m["hn"] for m in res.get("matched", []) if not m.get("duplicate")])
    return jsonify(res)


@hd_bp.route("/patients/import-roster", methods=["POST"])
@require_role("physician", "admin")
def import_patient_roster():
    """Import the annual Excel roster (VA / BFR / HD-wk / schedule / ESA).

    multipart: file=<xlsx>, confirm=0|1. confirm=0 (default) only previews.
    """
    import os, psycopg2
    from .registry_import import parse_roster, apply_roster
    f = request.files.get("file")
    if not f or not f.filename.lower().endswith((".xlsx", ".xlsm")):
        return jsonify({"error": "กรุณาเลือกไฟล์ Excel (.xlsx)"}), 400
    data = f.read()
    if len(data) > 5 * 1024 * 1024:
        return jsonify({"error": "ไฟล์ใหญ่เกิน 5 MB"}), 400
    confirm = request.form.get("confirm", "0") == "1"
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "Database not configured"}), 503
    try:
        rows, skipped = parse_roster(data)
    except Exception as e:
        return jsonify({"error": f"อ่านไฟล์ไม่ได้: {e}"}), 400
    # วันที่ของคอลัมน์ Hematocrit ในไฟล์ (ค่าเริ่มต้น = วันนี้) — ผล iPTH/Ferritin ใช้เดือนจากหัวคอลัมน์
    from .lab_import import parse_date as _pd
    hct_date = _pd(request.form.get("hct_date", ""), None) or date.today()
    try:
        conn = psycopg2.connect(db_url, connect_timeout=10)
        summary = apply_roster(conn, rows, confirm=confirm, hct_date=hct_date, source="import:" + f.filename[:40])
        if confirm:
            try:
                from .dw_autopilot import CREATE_SQL as _DW_SQL, supersede_stale
                with conn.cursor() as cur:
                    cur.execute(_DW_SQL)
                    summary["dw_proposals_superseded"] = supersede_stale(cur)
                conn.commit()
            except Exception as e:  # never fail the import over this
                logger.warning("roster import supersede dw: %s", e)
        conn.close()
    except Exception as e:
        logger.error("roster import: %s", e)
        return jsonify({"error": str(e)}), 500
    summary["skipped"] = skipped
    if confirm:
        log_action(user_id=g.get("hd_user_id"), action="patients.import_roster",
                   resource_type="patient",
                   new_values={"file": f.filename, "matched": summary["matched"],
                               "written": summary["written"], "unmatched": len(summary["unmatched"]),
                               "rx_written": summary["rx_written"], "rx_created": summary["rx_created"],
                               "labs_written": summary["labs_written"]},
                   ip_address=request.remote_addr or "")
        logger.info("roster import by %s: matched=%d written=%d unmatched=%d",
                    g.get("hd_username"), summary["matched"], summary["written"],
                    len(summary["unmatched"]))
        if summary.get("labs_written"):
            summary["patient_notify"] = notify_patients_new_results(
                [d["hn"] for d in summary.get("details", []) if d.get("labs")])
    return jsonify(summary)


# ── 17 พ.ย. 2569: UF coach (ข้อ 1, 9) + อ่านหน้าจอเครื่องฟอก (ข้อ 8) ──

@hd_bp.route("/patients/<hn>/uf-coach", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def patient_uf_coach(hn):
    """เพดาน UF เฉพาะราย + เกณฑ์น้ำหนักขึ้นระหว่างรอบ + น้ำหนักที่ผู้ป่วยส่งจากบ้าน (read-only)"""
    import os
    import psycopg2
    from .uf_coach import (limit_pct, patient_context, recent_home_weights, sessions_for_tolerance,
                           tolerance_from_sessions)
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    try:
        ceiling = float(get_setting_value("uf_rate_max", "13") or 13)
    except ValueError:
        ceiling = 13.0
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            pc = patient_context(cur, hn)
            if not pc:
                return jsonify({"error": "ไม่พบผู้ป่วย"}), 404
            tol = tolerance_from_sessions(sessions_for_tolerance(cur, hn), ceiling=ceiling)
            setting_pct = get_setting_value("idwg_limit_pct", "")
            pct = limit_pct(pc["patient_pct"], setting_pct)
            home = recent_home_weights(cur, hn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"hn": hn, "tolerance": tol, "idwg_limit_pct": pct, "idwg_patient_pct": pc["patient_pct"],
                    "idwg_default_pct": limit_pct(None, setting_pct), "dry_weight": pc["dw"],
                    "idwg_limit_kg": round(pc["dw"] * pct / 100, 1) if pc["dw"] else None,
                    "last_post_weight": pc["prev_post"], "home_weights": home})


def _preprocess_machine_image(img_bytes):
    """ปรับภาพเครื่องฟอกให้ OCR อ่านง่ายขึ้น:
    1. EXIF transpose
    2. Resize ถ้าใหญ่เกิน
    3. Enhance contrast (CLAHE) สำหรับหน้าจอเรืองแสง
    4. Sharpen ถ้าเบลอ
    5. Return enhanced bytes (PNG) + PIL image for Tesseract
    """
    import io
    from PIL import Image, ImageOps, ImageEnhance, ImageFilter
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(img_bytes)))
    # Resize if too large (keep aspect)
    if img.width > 2000:
        ratio = 2000 / img.width
        img = img.resize((2000, int(img.height * ratio)), Image.LANCZOS)
    # Sharpen slightly (helps blurry photos)
    img = img.filter(ImageFilter.SHARPEN)
    # Enhance contrast (machine screens are often washed out in photos)
    enhancer = ImageEnhance.Contrast(img)
    img = enhancer.enhance(1.5)
    # Enhance brightness slightly
    enhancer = ImageEnhance.Brightness(img)
    img = enhancer.enhance(1.1)
    # Convert to PNG bytes for Vision API
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    enhanced_bytes = buf.getvalue()
    # Grayscale + threshold for Tesseract
    gray = img.convert("L")
    # Adaptive-like threshold: boost contrast more
    enhancer = ImageEnhance.Contrast(gray)
    gray = enhancer.enhance(2.0)
    return enhanced_bytes, gray


def _ocr_words(img_bytes):
    """รูป → [{t,x,y,w,h}] : Google Vision (มีตำแหน่งคำ) → สำรอง Tesseract image_to_data
    รูปหน้าจอเครื่องไม่ถูกเก็บ — ประมวลผลในหน่วยความจำแล้วทิ้ง"""
    words = []
    # Preprocess image for better OCR
    try:
        enhanced_bytes, gray_img = _preprocess_machine_image(img_bytes)
    except Exception as e:
        logger.info("machine-screen preprocess: %s", type(e).__name__)
        enhanced_bytes, gray_img = img_bytes, None
    # 1. Google Vision (best accuracy)
    try:
        from google.cloud import vision
        client = vision.ImageAnnotatorClient()
        resp = client.document_text_detection(image=vision.Image(content=enhanced_bytes))
        if not resp.error.message and resp.full_text_annotation:
            for page in resp.full_text_annotation.pages:
                for block in page.blocks:
                    for para in block.paragraphs:
                        for w in para.words:
                            t = "".join(sym.text for sym in w.symbols)
                            xs = [v.x for v in w.bounding_box.vertices]
                            ys = [v.y for v in w.bounding_box.vertices]
                            words.append({"t": t, "x": min(xs), "y": min(ys), "w": max(xs) - min(xs), "h": max(ys) - min(ys)})
            if words:
                return words, "vision"
    except Exception as e:
        logger.info("machine-screen vision: %s", type(e).__name__)
    # 2. Tesseract fallback with preprocessed grayscale
    try:
        import pytesseract
        ocr_img = gray_img
        if ocr_img is None:
            import io
            from PIL import Image, ImageOps
            ocr_img = ImageOps.exif_transpose(Image.open(io.BytesIO(img_bytes))).convert("L")
        if ocr_img.width > 1600:
            ocr_img = ocr_img.resize((1600, int(ocr_img.height * 1600 / ocr_img.width)))
        # Try multiple PSM modes: 11 (sparse) then 6 (block) — pick whichever finds more
        best_words = []
        for psm in ("11", "6"):
            try:
                d = pytesseract.image_to_data(ocr_img, config=f"--psm {psm}", output_type=pytesseract.Output.DICT, timeout=20)
                wds = []
                for i, t in enumerate(d["text"]):
                    if t and t.strip():
                        wds.append({"t": t.strip(), "x": d["left"][i], "y": d["top"][i], "w": d["width"][i], "h": d["height"][i]})
                if len(wds) > len(best_words):
                    best_words = wds
            except Exception:
                pass
        words = best_words
    except Exception as e:
        logger.info("machine-screen tesseract: %s", type(e).__name__)
    return words, "tesseract"


def _machine_ai_read(img_bytes):
    """อ่านหน้าจอเครื่องฟอกด้วย Claude Vision — ตัวเลข 7-segment ที่ OCR ปกติอ่านไม่ออก.
    คืน dict ค่าที่อ่านได้ หรือ None เมื่อไม่มี key/อ่านไม่ได้. รูปไม่ถูกเก็บ."""
    import os, json as _json, base64, io
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        return None
    # ย่อรูปให้พอดีกับ API (ด้านยาว ≤1568px, JPEG) — เร็วขึ้นและไม่เกิน limit
    try:
        from PIL import Image, ImageOps
        im = ImageOps.exif_transpose(Image.open(io.BytesIO(img_bytes))).convert("RGB")
        if max(im.size) > 1568:
            im.thumbnail((1568, 1568))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        img_bytes = buf.getvalue()
    except Exception:
        pass
    import requests as _rq
    prompt = (
        "นี่คือรูปหน้าจอเครื่องฟอกไต (Nikkiso/Fresenius) อ่านตัวเลขบนจอแล้วตอบเป็น JSON เท่านั้น:\n"
        '{"uf_removed": <mL หรือ null>, "uf_rate": <mL/hr หรือ null>, "uf_goal": <mL หรือ null>, '
        '"time_left_min": <นาทีที่เหลือ หรือ null>, "sbp": <หรือ null>, "dbp": <หรือ null>, "bfr": <mL/min หรือ null>}\n'
        "กติกา: UF REMOVED/VOLUME คือที่ดึงไปแล้ว, UF GOAL/TARGET คือเป้า, UF RATE คืออัตรา — "
        "ถ้าจอแสดง UF เป็นลิตร (เช่น 2.50) ให้คูณ 1000 เป็น mL. เวลาที่เหลือรูป H:MM ให้แปลงเป็นนาที. "
        "อ่านไม่ชัดให้ใส่ null ห้ามเดา. ตอบ JSON อย่างเดียว"
    )
    from .patient_engage import ai_model as _ai_model
    body = _json.dumps({
        "model": _ai_model(),
        "max_tokens": 1500,
        "messages": [{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                         "data": base64.b64encode(img_bytes).decode()}},
            {"type": "text", "text": prompt},
        ]}],
    }).encode("utf-8")
    resp = _rq.post("https://api.anthropic.com/v1/messages",
                    headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                             "content-type": "application/json"},
                    data=body, timeout=45)
    if resp.status_code != 200:
        logger.info("machine-screen claude HTTP %s", resp.status_code)
        return None
    txt = "".join(x.get("text", "") for x in (resp.json().get("content") or [])
                  if x.get("type") == "text").strip()
    if txt.startswith("```"):
        txt = txt.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    raw = _json.loads(txt)
    # sanity-check ขอบเขตที่เป็นไปได้ — ค่าเพี้ยนตัดทิ้ง
    sane = {"uf_removed": (0, 8000), "uf_rate": (0, 3000), "uf_goal": (0, 8000),
            "time_left_min": (0, 600), "sbp": (50, 260), "dbp": (20, 160), "bfr": (50, 500)}
    out = {}
    for k, (lo, hi) in sane.items():
        v = raw.get(k)
        if v is None:
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        if lo <= v <= hi:
            out[k] = int(v) if k != "uf_rate" or v == int(v) else v
    return out or None


@hd_bp.route("/machine-screen/read", methods=["POST"])
@require_role("physician", "nurse", "admin")
def read_machine_screen():
    """📷 รูปหน้าจอเครื่องฟอก → ค่าของ Sheet ทั้งชุด (Magic Camera 2.0 — รู้รุ่นเครื่อง, confidence รายค่า)
    form: image, session_id?, model? (รหัสรุ่น เช่น nikkiso_dbb27) · ผลเป็นค่าแนะนำ พยาบาลตรวจก่อนบันทึกเสมอ — ไม่บันทึกอะไรเอง
    ตอบ: values (ใส่ช่องได้), confidence, uncertain (AI ไม่มั่นใจ — แสดงให้ดูแต่ไม่ใส่ช่อง), dropped, model_seen, model_mismatch, read_id"""
    import os
    from . import machine_ocr as mo
    from .uf_coach import parse_machine_text, parse_machine_words
    f = request.files.get("image")
    if not f:
        return jsonify({"error": "ไม่พบรูป"}), 400
    data = f.read()
    if not data or len(data) > 12 * 1024 * 1024:
        return jsonify({"error": "รูปว่างหรือใหญ่เกิน 12 MB"}), 400
    model = (request.form.get("model") or "").strip().lower() or None
    sid = _safe_int(request.form.get("session_id"))
    read_id = mo.new_read_id()
    try:   # ฉ (1 ธ.ค.): เกณฑ์มั่นใจรายช่องที่แพทย์ตั้งจากผลวัดจริง · ว่าง = 0.70 ทุกช่องเหมือนเดิม
        mo.set_overrides(get_setting_value("mc_conf_overrides", "") or "")
    except Exception:
        pass

    # 1) Claude Vision (รู้รุ่น) — จำกัดพร้อมกัน 2 คำขอ, timeout 25 วิ — กัน thread ค้างจนเป็น 502
    res = None
    try:
        from .patient_engage import ai_model as _ai_model
        res = mo.read_with_claude(data, model, os.environ.get("ANTHROPIC_API_KEY", "").strip(), _ai_model())
    except RuntimeError as e:
        if str(e) == "busy":
            return jsonify({"error": "มีคนกำลังอ่านรูปพร้อมกันอยู่ 2 คน — รอ 10 วินาทีแล้วลองใหม่ หรือกรอกเอง", "busy": True}), 429
        logger.info("machine-screen claude: %s", e)
    except Exception as e:
        logger.info("machine-screen claude: %s", type(e).__name__)
    if res and (res["values"] or res["uncertain"]):
        found = list(res["values"].keys())
        log_action(user_id=g.get("hd_user_id"), action="machine_screen.read", resource_type="session",
                   resource_id=sid, new_values={"engine": "claude-vision", "model": model, "found": found,
                                                "uncertain": [u["field"] for u in res["uncertain"]],
                                                "model_seen": res.get("model_seen"), "read_id": read_id},
                   ip_address=request.remote_addr or "")
        prof = mo.profile_for(model)
        return jsonify({**res, "engine": "claude-vision", "found": found, "model": model, "read_id": read_id,
                        "profile_label": prof["label"] if prof else None,
                        "bargraph": prof["bargraph"] if prof else [], "words": 0})

    # 2) fallback: OCR คำ (ของเดิม) — ได้แค่ UF/BP และเชื่อถือน้อยกว่า → ส่งเป็น "ไม่แน่ใจ" ทั้งหมด ไม่ใส่ช่องเอง
    #    (26 พ.ย. 2569: เคยส่งเป็น values ตรง ๆ → เลขมั่ว เช่น uf_goal 500 / blood_flow โผล่ในตาราง)
    words, engine = _ocr_words(data)
    vals = parse_machine_words(words)
    if not any(k in vals for k in ("uf_removed", "uf_rate", "uf_goal")):
        alt = parse_machine_text(" ".join(w["t"] for w in words))
        vals = {**alt, **{k: v for k, v in vals.items() if k != "raw"}}
    unc = []
    for k in ("uf_removed", "uf_rate", "uf_goal", "time_left_min", "sbp", "dbp", "bfr"):
        v = vals.get(k)
        if v is None:
            continue
        try:
            unc.append({"field": k, "value": float(v), "confidence": 0.4})
        except (TypeError, ValueError):
            pass
    found = []
    log_action(user_id=g.get("hd_user_id"), action="machine_screen.read", resource_type="session",
               resource_id=sid, new_values={"engine": engine, "model": model, "found": found,
                                            "uncertain": [u["field"] for u in unc], "read_id": read_id,
                                            "claude_failed": True},
               ip_address=request.remote_addr or "")
    return jsonify({"values": {}, "confidence": {}, "uncertain": unc, "dropped": [], "engine": engine + "-fallback",
                    "found": found, "model": model, "read_id": read_id, "words": len(words), "claude_failed": True,
                    "reason": (res or {}).get("reason") or "AI อ่านรูปไม่สำเร็จ — ลองถ่ายใหม่ให้ตรงจอ/ชัด หรือกรอกเอง"})


@hd_bp.route("/lab-sheet/read", methods=["POST"])
@require_role("physician", "nurse", "admin")
def lab_sheet_read():
    """📄 Lab Sheet Reader (26 พ.ย. 2569, ขั้นที่ 1): รูป/PDF ใบแล็บ รพ.ระนอง → ค่ารายแถว + หัวใบ + ธงตรวจสอบ
    form: file (jpg/png/pdf ≤ 12 MB), double=1 (อ่าน 2 รอบ, ค่าเริ่มต้น) · ไม่บันทึกอะไรเอง · ไม่เก็บรูป
    ตอบ: pages[{values, uncertain, problems, header, patient, computed, summary}] · 429 เมื่อคิวอ่านเต็ม"""
    import os
    from . import lab_sheet_reader as lsr
    f = request.files.get("file") or request.files.get("image")
    if not f:
        return jsonify({"error": "ไม่พบไฟล์"}), 400
    data = f.read()
    if not data or len(data) > 12 * 1024 * 1024:
        return jsonify({"error": "ไฟล์ว่างหรือใหญ่เกิน 12 MB"}), 400
    double = (request.form.get("double") or "1") not in ("0", "false", "no")
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        return jsonify({"error": "ANTHROPIC_API_KEY ไม่ได้ตั้งบน Render"}), 503
    from .patient_engage import ai_model as _ai_model
    is_pdf = data[:5] == b"%PDF-" or (f.filename or "").lower().endswith(".pdf")
    try:
        images = lsr.pdf_pages_to_jpeg(data) if is_pdf else [data]
    except Exception as e:
        return jsonify({"error": f"เปิด PDF ไม่ได้: {type(e).__name__}"}), 400
    pages = []
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    for idx, img in enumerate(images):
        try:
            res = lsr.read_sheet(img, api_key, _ai_model(), double=double)
        except RuntimeError as e:
            if str(e) == "busy":
                return jsonify({"error": "มีคนกำลังอ่านรูปพร้อมกันอยู่ 2 คน — รอ 10 วินาทีแล้วลองใหม่", "busy": True}), 429
            res = None
        except Exception as e:
            logger.info("lab-sheet read: %s", type(e).__name__)
            res = None
        if res is None:
            pages.append({"page": idx + 1, "failed": True, "reason": "AI อ่านใบไม่สำเร็จ — ลองถ่ายใหม่ให้ตรง/ชัด"})
            continue
        patient = None
        if db_url and res.get("header"):
            try:
                import psycopg2
                conn = psycopg2.connect(db_url, connect_timeout=5)
                with conn.cursor() as cur:
                    patient = lsr.match_patient(cur, res["header"])
                conn.close()
            except Exception as e:
                logger.info("lab-sheet match: %s", type(e).__name__)
        res["patient"] = patient
        res["form"] = lsr.form_payload(res)
        res["form_uncertain"] = sorted({lsr.FORM_FIELDS[u["key"]] for u in (res.get("uncertain") or []) if u["key"] in lsr.FORM_FIELDS})
        res["summary"] = lsr.summary_lines(res, patient)
        res["page"] = idx + 1
        pages.append(res)
    read_id = lsr.new_read_id()
    for p in pages:
        p["read_id"] = f"{read_id}-{p.get('page', 1)}"
        if not p.get("failed"):
            try:   # เก็บผลไว้ 30 นาที — ถ้าพยาบาลบันทึก จะส่งรูปมาเก็บเป็นเอกสาร (ขั้นที่ 4) โดยใช้ค่าชุดเดียวกัน
                from . import line_lab_bridge as _llb
                _llb.remember(p["read_id"], p)
            except Exception:
                pass
    log_action(user_id=g.get("hd_user_id"), action="lab_sheet.read", resource_type="lab_sheet", resource_id=None,
               new_values={"pages": len(pages), "double": double, "pdf": is_pdf, "read_id": read_id,
                           "found": [len((p.get("values") or {})) for p in pages],
                           "uncertain": [len((p.get("uncertain") or [])) for p in pages],
                           "matched": [((p.get("patient") or {}).get("status")) for p in pages]},
               ip_address=request.remote_addr or "")
    return jsonify({"pages": pages, "profile": lsr.PROFILE_ID, "double": double, "read_id": read_id})


@hd_bp.route("/lab-sheet/file", methods=["POST"])
@require_role("physician", "nurse", "admin")
def lab_sheet_file():
    """📄 ขั้นที่ 4 (26 พ.ย. 2569): หลังพยาบาลบันทึกค่าจากปุ่ม 📄 → ส่งรูป/PDF ใบนั้นมาเก็บเป็นเอกสาร
    ในระบบเดียวกับ LINE OA (แฟ้มผู้ป่วย, LIFF, ค้นหา) — form: file, hn, read_id, lab_result_id?
    ค่าใน _lab_results JSON = ค่าจากตัวอ่าน (สถานะ approved เพราะพยาบาลตรวจแล้ว) · ไฟล์ซ้ำ → ชี้เอกสารเดิม"""
    import os
    from flask import current_app
    from . import line_lab_bridge as llb
    fn = current_app.config.get("HD_FILE_LAB_SHEET_FN")
    if not fn:
        return jsonify({"error": "ระบบเอกสารไม่พร้อม (ไม่มี HD_FILE_LAB_SHEET_FN)"}), 503
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "ไม่พบไฟล์"}), 400
    data = f.read()
    if not data or len(data) > 12 * 1024 * 1024:
        return jsonify({"error": "ไฟล์ว่างหรือใหญ่เกิน 12 MB"}), 400
    hn = (request.form.get("hn") or "").strip()
    read_id = (request.form.get("read_id") or "").strip()
    lab_result_id = _safe_int(request.form.get("lab_result_id"))
    ext = os.path.splitext(f.filename or "")[1].lower() or (".pdf" if data[:5] == b"%PDF-" else ".jpg")
    res = llb.recall(read_id) if read_id else None
    try:
        out = fn(data, ext, str(g.get("hd_user_id") or ""), hn, res, approved_by=str(g.get("hd_username") or g.get("hd_user_id") or ""))
    except Exception as e:
        logger.warning("lab-sheet file: %s", type(e).__name__)
        return jsonify({"error": "เก็บเอกสารไม่สำเร็จ"}), 500
    if out.get("error"):
        return jsonify(out), 500
    # ผูก doc_id กับแถวที่พยาบาลบันทึก → lab_sync ไม่สร้างแถวซ้ำจากเอกสารนี้
    linked = False
    if lab_result_id and out.get("doc_id"):
        db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
        try:
            import psycopg2
            conn = psycopg2.connect(db_url, connect_timeout=5)
            with conn.cursor() as cur:
                cur.execute("UPDATE hd_lab_results SET sheet_doc_id = %s WHERE id = %s", (out["doc_id"][:80], lab_result_id))
                linked = cur.rowcount == 1
            conn.commit()
            conn.close()
        except Exception as e:
            logger.info("lab-sheet link: %s", type(e).__name__)
    log_action(user_id=g.get("hd_user_id"), action="lab_sheet.file", resource_type="document",
               resource_id=None, new_values={"doc8": (out.get("doc_id") or "")[:8], "existing": out.get("existing"),
                                             "linked": linked, "has_values": bool(res)},
               ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "doc_id": out.get("doc_id"), "doc8": (out.get("doc_id") or "")[:8],
                    "existing": bool(out.get("existing")), "folder": out.get("folder", ""), "linked": linked})


@hd_bp.route("/med-sheet/file", methods=["POST"])
@require_role("physician", "nurse", "admin")
def med_sheet_file():
    """💊📁 (30 พ.ย. 2569, อนุมัติ ค): ใบยาที่อ่านจากหน้า 'อ่านใบยา (AI)' แล้วสร้างร่าง → ส่งรูป/PDF ใบนั้นมาเก็บเป็นเอกสาร rx
    ในระบบเดียวกับ LINE OA (แฟ้มผู้ป่วย / LIFF / ค้นหา) — ปิดช่อง HD→LINE ของใบยา (ใบแล็บมีอยู่แล้ว)
    form: file, hn, read_id?, n_drafts? · ไฟล์ซ้ำ → ชี้เอกสารเดิม · ทำเครื่องหมาย hd_med_doc_seen/hd_med_rescue กันรอบรูปยา/อ่านซ้ำมาร่างซ้ำ"""
    import os
    from flask import current_app
    from . import line_med_bridge as _lmb
    fn = current_app.config.get("HD_FILE_LAB_SHEET_FN")
    if not fn:
        return jsonify({"error": "ระบบเอกสารไม่พร้อม (ไม่มี HD_FILE_LAB_SHEET_FN)"}), 503
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "ไม่พบไฟล์"}), 400
    data = f.read()
    if not data or len(data) > 12 * 1024 * 1024:
        return jsonify({"error": "ไฟล์ว่างหรือใหญ่เกิน 12 MB"}), 400
    hn = (request.form.get("hn") or "").strip()
    if not hn:
        return jsonify({"error": "ต้องระบุ HN"}), 400
    read_id = (request.form.get("read_id") or "").strip()
    n_drafts = _safe_int(request.form.get("n_drafts")) or 0
    ext = os.path.splitext(f.filename or "")[1].lower() or (".pdf" if data[:5] == b"%PDF-" else ".jpg")
    res = _med_recall(read_id) if read_id else None
    text = _lmb.page_text(res, hn) if res else f"ใบสั่งยา / รายการยา (จากหน้าอ่านใบยา HD)\nHN {hn}\nรายการยา ขนาดยา วิธีใช้"
    try:
        out = fn(data, ext, str(g.get("hd_user_id") or ""), hn, None, category="rx", text=text)
    except TypeError:
        return jsonify({"error": "ระบบเอกสารรุ่นนี้ยังไม่รับใบยา (ต้อง deploy server.py ใหม่)"}), 503
    except Exception as e:
        logger.warning("med-sheet file: %s", type(e).__name__)
        return jsonify({"error": "เก็บเอกสารไม่สำเร็จ"}), 500
    if out.get("error"):
        return jsonify(out), 500
    doc_id = out.get("doc_id") or ""
    marked = False
    if doc_id:
        db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
        try:
            import psycopg2
            from .medications import MED_SEEN_SQL
            from .med_rescue import RESCUE_SQL
            conn = psycopg2.connect(db_url, connect_timeout=5)
            with conn.cursor() as cur:
                cur.execute(MED_SEEN_SQL)
                cur.execute("INSERT INTO hd_med_doc_seen (doc_id, hn, n_items) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", (doc_id, hn, n_drafts))
                cur.execute(RESCUE_SQL)
                cur.execute("""INSERT INTO hd_med_rescue (doc_id, hn, status, tries, note) VALUES (%s,%s,'read_ok',0,'อ่านที่หน้า HD แล้วเก็บเข้าแฟ้ม')
                               ON CONFLICT (doc_id) DO UPDATE SET status='read_ok', note='อ่านที่หน้า HD แล้วเก็บเข้าแฟ้ม', tried_at=NOW()""", (doc_id, hn))
                if read_id:
                    cur.execute("ALTER TABLE hd_med_sheet_reads ADD COLUMN IF NOT EXISTS source_doc VARCHAR(40)")
                    cur.execute("UPDATE hd_med_sheet_reads SET source_doc = %s WHERE read_id = %s AND COALESCE(source_doc,'') = ''",
                                (f"line:{doc_id[:8]}", read_id))
            conn.commit()
            conn.close()
            marked = True
        except Exception as e:
            logger.info("med-sheet file mark: %s", type(e).__name__)
    log_action(user_id=g.get("hd_user_id"), action="med_sheet.file", resource_type="document", resource_id=None,
               new_values={"doc8": doc_id[:8], "existing": out.get("existing"), "hn": hn, "read_id": read_id, "marked": marked},
               ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "doc_id": doc_id, "doc8": doc_id[:8], "existing": bool(out.get("existing")), "folder": out.get("folder", "")})


@hd_bp.route("/doc-classify/read", methods=["POST"])
@require_role("physician", "admin")
def doc_classify_read():
    """🧭 ทดสอบ AI ตัดสินประเภทเอกสาร 1 หน้า (jpg/png/pdf ≤12 MB) — ไม่บันทึก ไม่เก็บรูป
    คืน {"ai": {...}, "keyword": {...}|null, "decision": {...}} · keyword มาจาก server.py ถ้าลงทะเบียน DOC_KEYWORD_CLASSIFY_FN"""
    import os
    import tempfile
    from . import doc_classifier_ai as dca
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "no file"}), 400
    ext = os.path.splitext(f.filename or "")[1].lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".pdf"):
        return jsonify({"error": "รองรับ jpg/png/pdf"}), 400
    data = f.read()
    if len(data) > 12 * 1024 * 1024:
        return jsonify({"error": "ไฟล์ใหญ่เกิน 12 MB"}), 400
    api_key, model_id = dca._api()
    if not api_key or not model_id:
        return jsonify({"error": "ไม่มี ANTHROPIC_API_KEY / รุ่น AI"}), 503
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as fh:
            fh.write(data)
            tmp = fh.name
        img = dca.image_for(tmp)
        if not img:
            return jsonify({"error": "แปลงรูปไม่ได้"}), 400
        keyword = None
        kw_fn = current_app.config.get("DOC_KEYWORD_CLASSIFY_FN")
        if kw_fn:
            try:
                kw = kw_fn(tmp) or {}
                keyword = {"category": kw.get("category"), "confidence": kw.get("confidence"),
                           "reason": kw.get("reason"), "ambiguous_with": kw.get("ambiguous_with")}
            except Exception as e:  # noqa: BLE001
                keyword = {"error": str(e)[:120]}
        try:
            ai = dca.classify_image(img, api_key, model_id,
                                    hint_from=(keyword or {}).get("category"), hint_with=(keyword or {}).get("ambiguous_with"))
        except RuntimeError:
            return jsonify({"error": "AI กำลังอ่านรูปอื่นอยู่ — รอ 10 วิ"}), 429
        decision = None
        if keyword and "category" in keyword:
            res, changed, note = dca.decide({k: v for k, v in keyword.items() if v is not None}, ai)
            decision = {"category": res.get("category"), "changed": changed, "note": note,
                        "would_apply": bool(keyword.get("ambiguous_with"))}
        log_action(user_id=g.get("hd_user_id"), action="doc_classify.test", resource_type="document",
                   new_values={"keyword": (keyword or {}).get("category"), "ai": (ai or {}).get("category")})
        return jsonify({"ai": ai, "keyword": keyword, "decision": decision, "enabled": dca.is_enabled(),
                        "accept_conf": dca.ACCEPT_CONF, "stats": dca.stats()})
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


@hd_bp.route("/doc-classify/stats", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def doc_classify_stats():
    from . import doc_classifier_ai as dca
    return jsonify({"enabled": dca.is_enabled(), "stats": dca.stats()})


@hd_bp.route("/lab-sheet/accuracy", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def lab_sheet_accuracy():
    """📄📊 ความแม่นตัวอ่านใบแล็บ: AI อ่าน vs พยาบาลบันทึกจริง (hd_lab_sheet_samples) รายค่า · ?days=30"""
    import os
    from . import lab_sheet_reader as lsr
    days = _safe_int(request.args.get("days")) or 30
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no db"}), 503
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            rep = lsr.accuracy_report(cur, days)
        conn.close()
        return jsonify(rep)
    except Exception as e:
        logger.info("lab-sheet accuracy: %s", type(e).__name__)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/machine-screen/models", methods=["GET"])
@require_role("physician", "nurse", "admin")
def machine_screen_models():
    """รายการรุ่นเครื่องที่มี profile + รุ่นที่เดาได้จากทะเบียนเครื่องของเตียง (?session_id=)"""
    import os
    from . import machine_ocr as mo
    guess, eq_label = None, None
    sid = _safe_int(request.args.get("session_id"))
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if sid and db_url:
        try:
            import psycopg2
            conn = psycopg2.connect(db_url, connect_timeout=5)
            with conn.cursor() as cur:
                cur.execute("""SELECT e.brand, e.model FROM hd_sessions s
                               LEFT JOIN hd_equipment e ON e.id = s.equipment_id
                                    OR (s.equipment_id IS NULL AND e.bed_number = s.bed_number
                                        AND e.equipment_type = 'dialysis_machine' AND e.status = 'active')
                               WHERE s.id = %s LIMIT 1""", (sid,))
                r = cur.fetchone()
                if r and (r[0] or r[1]):
                    eq_label = f"{r[0] or ''} {r[1] or ''}".strip()
                    guess = mo.guess_model(r[0], r[1])
            conn.close()
        except Exception as e:
            logger.info("machine models guess: %s", e)
    return jsonify({"models": mo.model_choices(), "guess": guess, "equipment": eq_label, "conf_min": mo.CONF_MIN})


@hd_bp.route("/machine-screen/confirm", methods=["POST"])
@require_role("physician", "nurse", "admin")
def machine_screen_confirm():
    """พยาบาลกดบันทึกค่าหลังอ่านรูป → เก็บ AI อ่าน vs ค่าที่บันทึกจริง (ตัวเลขอย่างเดียว) เป็นตัวอย่างวัดความแม่นรายรุ่น
    body: {session_id, model, read_id, ai: {field: value}, confidence: {field: c}, final: {field: value}}"""
    import os
    from . import machine_ocr as mo
    data = request.get_json(silent=True) or {}
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"ok": False, "saved": 0})
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            n = mo.record_samples(cur, _safe_int(data.get("session_id")), data.get("model"), data.get("ai") or {},
                                  data.get("confidence") or {}, data.get("final") or {}, data.get("read_id"),
                                  _safe_int(g.get("hd_user_id")),
                                  filled=(data.get("filled") if isinstance(data.get("filled"), list) else None))
        conn.commit()
        conn.close()
        return jsonify({"ok": True, "saved": n})
    except Exception as e:
        logger.warning("machine confirm: %s", e)
        return jsonify({"ok": False, "saved": 0, "error": str(e)[:120]})


@hd_bp.route("/machine-screen/accuracy", methods=["GET"])
@require_role("physician", "admin", "auditor")
def machine_screen_accuracy():
    """📊 ความแม่นการอ่านจอรายรุ่นรายฟิลด์ จากที่พยาบาลยืนยันจริง ?days=30"""
    import os
    from . import machine_ocr as mo
    days = _safe_int(request.args.get("days")) or 30
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"days": days, "models": {}})
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            mo.set_overrides(get_setting_value("mc_conf_overrides", "") or "")
        except Exception:
            pass
        with conn.cursor() as cur:
            rep = mo.accuracy_report(cur, days=min(max(days, 1), 365))
        conn.close()
        rep["fields"] = {k: v["label"] for k, v in mo.FIELDS.items()}
        return jsonify(rep)
    except Exception as e:
        logger.warning("machine accuracy: %s", e)
        return jsonify({"days": days, "models": {}, "error": str(e)[:120]})


@hd_bp.route("/machine-screen/thresholds", methods=["POST"])
@require_role("physician", "admin")
def machine_screen_thresholds():
    """ฉ (1 ธ.ค. 2569): ตั้งเกณฑ์มั่นใจรายรุ่นรายช่อง (ต่ำกว่าเกณฑ์ = ไม่ใส่ช่อง ให้พยาบาลแตะเลือกเอง)
    body: {set: {"<model>:<field>": 0.8}, remove: ["<model>:<field>"], reset: bool}
    ค่าอยู่ใน 0.50–0.97 · reset = ลบทั้งหมด กลับเป็น 0.70 ทุกช่อง (เหมือนก่อนมีฟีเจอร์นี้)"""
    import json as _json
    from . import machine_ocr as mo
    data = request.get_json(silent=True) or {}
    cur_ov = {} if data.get("reset") else mo.parse_overrides(get_setting_value("mc_conf_overrides", "") or "")
    for k in (data.get("remove") or []):
        cur_ov.pop(str(k).strip().lower(), None)
    cur_ov.update(mo.parse_overrides(data.get("set") or {}))
    try:
        _set_setting("mc_conf_overrides", _json.dumps(cur_ov, ensure_ascii=False), _safe_int(g.get("hd_user_id")),
                     "Magic Camera: เกณฑ์มั่นใจรายรุ่นรายช่อง (ว่าง = 0.70)")
    except Exception as e:
        logger.warning("mc thresholds: %s", type(e).__name__)
        return jsonify({"ok": False, "error": "บันทึกไม่สำเร็จ"}), 500
    mo.set_overrides(cur_ov)
    log_action(user_id=g.get("hd_user_id"), action="machine_screen.thresholds", resource_type="setting",
               resource_id=None, new_values={"overrides": cur_ov, "reset": bool(data.get("reset"))},
               ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "overrides": cur_ov})


@hd_bp.route("/patients/<hn>", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def get_patient(hn):
    """Get HD patient details from PostgreSQL."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"hn": hn, "status": "not_found"}), 404
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, hn, hospital_hn, patient_name, date_of_birth,
                       gender, blood_type, allergies, vascular_access,
                       dry_weight, schedule_days, esa_drug, esa_dose,
                       primary_diagnosis, is_active, created_at,
                       COALESCE(bfr, 0) as bfr
                FROM hd_patient_mapping WHERE hn = %s
            """, (hn,))
            row = cur.fetchone()
            # Get va_location separately (column may not exist yet)
            va_loc = None
            sero = None
            dshift = None
            outcome_cur = None
            if row:
                if not row[14]:
                    try:
                        from . import patient_outcomes as _po
                        outcome_cur = _po.current(conn, row[0])
                    except Exception:
                        outcome_cur = None
                try:
                    cur.execute("SELECT va_location, default_shift FROM hd_patient_mapping WHERE hn = %s", (hn,))
                    vr = cur.fetchone()
                    if vr:
                        va_loc, dshift = vr[0], vr[1]
                except Exception:
                    pass  # column doesn't exist yet
                try:
                    from .serology import latest_for as _sero_latest
                    sero = _sero_latest(cur, [row[0]]).get(row[0])
                except Exception:
                    sero = None
        # 5 ธ.ค. 2569 (ESA ระบบเดียว): ข้อความ ESA รูปแบบเดียวกับทุกหน้า — อ่านแยก พลาดก็ไม่กระทบหน้าคนไข้
        esa_view, esa_pw = None, None
        if row:
            try:
                from hd_module import esa_catalog as _esa_cat
                with conn.cursor() as _ecur2:
                    _ecur2.execute("SELECT esa_per_week FROM hd_patient_mapping WHERE id = %s", (row[0],))
                    _epr = _ecur2.fetchone()
                esa_pw = float(_epr[0]) if _epr and _epr[0] is not None else None
                esa_view = _esa_cat.describe(row[11], row[12], esa_pw)
            except Exception as _esa_e:  # noqa: BLE001
                logger.info("patient detail: ESA view skipped (%s)", type(_esa_e).__name__)
        conn.close()
        if not row:
            return jsonify({"hn": hn, "status": "not_found"}), 404
        return jsonify({
            "id": row[0], "hn": row[1], "hospital_hn": row[2],
            "patient_name": row[3],
            "date_of_birth": row[4].isoformat() if row[4] else None,
            "gender": row[5], "blood_type": row[6], "allergies": row[7],
            "vascular_access": row[8],
            "va_location": va_loc,
            "dry_weight": float(row[9]) if row[9] else None,
            "schedule_days": row[10], "esa_drug": row[11], "esa_dose": row[12],
            "esa_per_week": esa_pw, "esa": esa_view,
            "primary_diagnosis": row[13], "is_active": row[14],
            "created_at": row[15].isoformat() if row[15] else None,
            "bfr": row[16] if row[16] else None,
            "serology": sero,
            "default_shift": dshift,
            "outcome": outcome_cur,   # 29 พ.ย. 2569: ⚫ ผลลัพธ์ (เสียชีวิต/ย้าย/…) ถ้าถูกระงับ — ป้ายบนหัวหน้าผู้ป่วย
        })
    except Exception as e:
        logger.error("get_patient error: %s", e)
        return jsonify({"hn": hn, "error": str(e)}), 500


@hd_bp.route("/patients/<hn>/last-clinical", methods=["GET"])
@require_role("physician", "nurse", "admin")
def get_patient_last_clinical(hn):
    """Get last session's dialyzer, heparin, VA for auto-fill."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    result = {}
    if not db_url:
        return jsonify(result)
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            # Get patient_id
            cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s", (hn,))
            row = cur.fetchone()
            if not row:
                conn.close()
                return jsonify(result)
            pid = row[0]

            # Last active dialyzer
            cur.execute("""
                SELECT dialyzer_type, reuse_count, max_reuse
                FROM hd_dialyzer_tracking
                WHERE patient_id = %s AND status = 'active'
                ORDER BY id DESC LIMIT 1
            """, (pid,))
            d = cur.fetchone()
            if d:
                result["dialyzer_type"] = d[0]
                result["dialyzer_reuse"] = d[1]
                result["dialyzer_max"] = d[2]

            # Last heparin protocol from most recent session
            cur.execute("""
                SELECT a.protocol, a.loading_dose, a.maintenance_dose
                FROM hd_anticoagulation a
                JOIN hd_sessions s ON s.id = a.session_id
                WHERE s.patient_id = %s
                ORDER BY a.recorded_at DESC LIMIT 1
            """, (pid,))
            h = cur.fetchone()
            if h:
                result["hep_drug"] = h[0]
                result["hep_bolus"] = h[1]
                result["hep_maintenance"] = h[2]

            # VA + ตำแหน่ง + วันที่ + น้ำหนักหลังฟอกครั้งก่อน + เครื่องฟอก
            cur.execute("SAVEPOINT sp_lc_va")
            try:
                cur.execute("SELECT vascular_access, va_location FROM hd_patient_mapping WHERE id = %s", (pid,))
                v = cur.fetchone()
                if v:
                    result["access_type"], result["va_location"] = v[0], v[1]
                cur.execute("""SELECT session_date, post_weight, bed_number FROM hd_sessions WHERE patient_id = %s
                               AND status = 'completed' AND post_weight IS NOT NULL
                               ORDER BY session_date DESC, id DESC LIMIT 1""",
                            (pid,))
                ld = cur.fetchone()
                if ld:
                    if ld[0]:
                        result["last_date"] = ld[0].isoformat()
                    if ld[1] is not None:
                        result["prev_post_weight"] = float(ld[1])
                else:
                    # ไม่มีรอบ completed → ดูรอบล่าสุดแทน (อาจเป็น in_progress)
                    cur.execute("""SELECT session_date FROM hd_sessions WHERE patient_id = %s
                                   AND status IN ('completed', 'in_progress')
                                   ORDER BY session_date DESC, id DESC LIMIT 1""", (pid,))
                    ld2 = cur.fetchone()
                    if ld2 and ld2[0]:
                        result["last_date"] = ld2[0].isoformat()
                cur.execute("RELEASE SAVEPOINT sp_lc_va")
            except Exception as e:
                cur.execute("ROLLBACK TO SAVEPOINT sp_lc_va")
                logger.debug("last-clinical va: %s", e)

            # BFR default from patient mapping
            cur.execute("SAVEPOINT sp_lc_bfr")
            try:
                cur.execute("SELECT bfr FROM hd_patient_mapping WHERE id = %s", (pid,))
                bfr_row = cur.fetchone()
                if bfr_row and bfr_row[0]:
                    result["default_bfr"] = bfr_row[0]
                cur.execute("RELEASE SAVEPOINT sp_lc_bfr")
            except Exception:
                cur.execute("ROLLBACK TO SAVEPOINT sp_lc_bfr")

            # Dialysate defaults from latest prescription
            cur.execute("SAVEPOINT sp_lc_rx")
            try:
                # 29 พ.ย. 2569: ใช้คอลัมน์ที่มีจริงใน hd_prescriptions (เดิมอ้าง dialysate_k/…/blood_flow/prescribed_date
                # ซึ่งไม่มีในสคีมา → query ล้มเงียบใน savepoint ทุกครั้ง ค่าเริ่มต้นจากใบสั่งฟอกจึงไม่เคยถูกใช้)
                cur.execute("""SELECT duration_hours, dialysate_flow_rate, blood_flow_rate, dialyzer_type, uf_max
                               FROM hd_prescriptions
                               WHERE patient_id = %s AND is_active = TRUE
                               ORDER BY effective_date DESC, id DESC LIMIT 1""", (pid,))
                rx = cur.fetchone()
                if rx:
                    result["rx_duration"] = float(rx[0]) if rx[0] else None
                    result["rx_dialysate_flow"] = float(rx[1]) if rx[1] else None
                    result["rx_blood_flow"] = float(rx[2]) if rx[2] else None
                    result["rx_dialyzer_type"] = rx[3]
                    result["rx_uf_max"] = float(rx[4]) if rx[4] else None
                    # Use rx blood_flow as BFR default if patient mapping BFR is empty
                    if not result.get("default_bfr") and rx[2]:
                        result["default_bfr"] = int(rx[2])
                    if not result.get("dialyzer_type") and rx[3]:
                        result["dialyzer_type"] = rx[3]
                cur.execute("RELEASE SAVEPOINT sp_lc_rx")
            except Exception as rx_e:
                cur.execute("ROLLBACK TO SAVEPOINT sp_lc_rx")
                logger.debug("last-clinical rx: %s", rx_e)

            # เครื่องฟอก (Machine) ที่ผูกเตียง — ดึงจาก bed_number ล่าสุดหรือเตียงที่เลือก
            cur.execute("SAVEPOINT sp_lc_machine")
            try:
                bed_param = request.args.get("bed")
                if bed_param:
                    cur.execute("""SELECT e.id, e.brand, e.model, e.serial_number, e.status
                                   FROM hd_equipment e
                                   WHERE e.bed_number = %s AND e.equipment_type = 'dialysis_machine'
                                     AND e.status = 'active' LIMIT 1""", (int(bed_param),))
                    mr = cur.fetchone()
                    if mr:
                        result["machine"] = {"id": mr[0], "brand": mr[1], "model": mr[2], "serial": mr[3], "status": mr[4]}
                cur.execute("RELEASE SAVEPOINT sp_lc_machine")
            except Exception as e:
                cur.execute("ROLLBACK TO SAVEPOINT sp_lc_machine")
                logger.debug("last-clinical machine: %s", e)

            # ⚖️ 2 ธ.ค. 2569 (แพทย์สั่ง): น้ำหนักบ้าน = ค่าอ้างอิง/เตือนล่วงหน้าเท่านั้น — ไม่เติมช่องน้ำหนักก่อนฟอกแล้ว
            #    UF คำนวณจากน้ำหนักที่ชั่งที่คลินิกและพยาบาลกดยืนยันเท่านั้น
            try:
                from . import home_weight as _hw
                hw = _hw.today_for(cur, [hn], _thai_today()).get(str(hn))
                if hw:
                    result["home_weight_today"] = hw
                    off = _hw.scale_offset(cur, hn)
                    dwv = result.get("dry_weight")
                    if dwv is None:
                        cur.execute("SELECT dry_weight FROM hd_patient_mapping WHERE hn = %s", (hn,))
                        _r = cur.fetchone()
                        dwv = float(_r[0]) if _r and _r[0] is not None else None
                    result["home_assess"] = _hw.assess(hw["weight"], dwv, off, None, _home_weight_cfg())
            except Exception as e:  # noqa: BLE001
                logger.debug("last-clinical home weight: %s", e)

        conn.close()
    except Exception as e:
        logger.warning("last-clinical error: %s", e)
    return jsonify(result)


@hd_bp.route("/patients/<hn>/history", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def get_patient_history(hn):
    """Get patient's HD session history + vital trends."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"sessions": [], "vitals": []})
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s", (hn,))
            row = cur.fetchone()
            if not row:
                conn.close()
                return jsonify({"sessions": [], "vitals": [],
                                "error": "patient not found"}), 404
            pid = row[0]

        # Last 30 sessions
        sessions = []
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, bed_number, status, started_at, ended_at,
                       pre_weight, post_weight, actual_uf, notes
                FROM hd_sessions
                WHERE patient_id = %s
                ORDER BY started_at DESC LIMIT 30
            """, (pid,))
            for r in cur.fetchall():
                sessions.append({
                    "id": r[0], "bed": r[1], "status": r[2],
                    "started_at": (r[3].isoformat() + "Z") if r[3] else None,
                    "ended_at": (r[4].isoformat() + "Z") if r[4] else None,
                    "pre_weight": float(r[5]) if r[5] else None,
                    "post_weight": float(r[6]) if r[6] else None,
                    "actual_uf": float(r[7]) if r[7] else None,
                    "notes": r[8],
                })

        # Last 100 vital signs across all sessions
        vitals = []
        with conn.cursor() as cur:
            cur.execute("""
                SELECT v.id, v.session_id, v.phase, v.sbp, v.dbp,
                       v.heart_rate, v.temperature, v.spo2, v.recorded_at
                FROM hd_vital_signs v
                JOIN hd_sessions s ON s.id = v.session_id
                WHERE s.patient_id = %s AND v.sbp IS NOT NULL
                ORDER BY v.recorded_at DESC LIMIT 100
            """, (pid,))
            for r in cur.fetchall():
                vitals.append({
                    "id": r[0], "session_id": r[1], "phase": r[2],
                    "sbp": r[3], "dbp": r[4], "hr": r[5],
                    "temp": float(r[6]) if r[6] else None,
                    "spo2": r[7],
                    "recorded_at": (r[8].isoformat() + "Z") if r[8] else None,
                })
        conn.close()
        return jsonify({"sessions": sessions, "vitals": vitals})
    except Exception as e:
        logger.error("patient_history error: %s", e)
        return jsonify({"sessions": [], "vitals": [], "error": str(e)})


# ── Dashboard ─────────────────────────────────────────────

# ── 25 พ.ย. 2569: cache ผลแดชบอร์ดสั้น ๆ ต่อ (วัน, รอบ) — DB อยู่บน 0.1 CPU; แดชบอร์ด 4–6 เครื่องโพลทุก 15 วิ
#    ทำให้ CPU ของ DB ชน 100% → ทุก query ต่อคิว → health check ล้ม → 502 · cache 8 วิ ลด query ลง ~5 เท่า
#    การเปลี่ยนสถานะรอบ (เริ่ม/ปล่อยเตียง/อัปเดต/intra) ล้าง cache ของ worker นั้นทันที · ?fresh=1 ข้าม cache
_BEDS_CACHE = {}
_BEDS_CACHE_LOCK = threading.Lock()
_BEDS_INFLIGHT = {}            # key → threading.Event ของคำขอที่กำลังคำนวณ (single-flight · 3 ธ.ค. 2569)
_BEDS_FOLLOW_WAIT_S = 20.0     # คำขอที่ตามมารอผลได้นานสุด แล้วคำนวณเอง (ไม่ค้างเกินคำขอแรก)


def _beds_cache_ttl():
    try:
        return float(os.environ.get("HD_BEDS_CACHE_TTL", "8") or 8)
    except ValueError:
        return 8.0


def _beds_cache_bust():
    try:
        with _BEDS_CACHE_LOCK:
            _BEDS_CACHE.clear()
    except Exception:
        pass


@hd_bp.route("/dashboard/beds", methods=["GET"])
@require_role("physician", "nurse", "admin", "display")
def bed_dashboard():
    """25-bed real-time dashboard with active sessions, filtered by shift (cached a few seconds)."""
    import time as _t
    key = (request.args.get("shift", "morning"), request.args.get("date", ""))
    ttl = _beds_cache_ttl()
    if ttl > 0 and request.args.get("fresh") != "1":
        hit = _BEDS_CACHE.get(key)
        if hit and _t.time() - hit[0] < ttl:
            resp = jsonify(hit[1])
            resp.headers["X-HD-Cache"] = "hit"
            return resp
    # 3 ธ.ค. 2569 (502 ตอน 08:17 / 12:52 · แพทย์อนุมัติแก้ 3 ชั้น — ชั้น 2): แดชบอร์ดหลายเครื่องรีเฟรชพร้อมกัน
    # (log: 9–12 คำขอในวินาทีเดียว) เดิมคำนวณทุกคำขอ → เธรดหมดเมื่อ DB ช้า · ตอนนี้คำขอแรกคำนวณ คำขอที่มาพร้อมกัน
    # รอรับผลชุดเดียวกัน (ต่อ worker · รอได้ ≤ _BEDS_FOLLOW_WAIT_S แล้วคำนวณเองเหมือนเดิม) · ttl ≤ 0 = แบบเดิม
    leader, ev = True, None
    if ttl > 0:
        with _BEDS_CACHE_LOCK:
            ev = _BEDS_INFLIGHT.get(key)
            leader = ev is None
            if leader:
                ev = threading.Event()
                _BEDS_INFLIGHT[key] = ev
        if not leader:
            ev.wait(_BEDS_FOLLOW_WAIT_S)
            hit = _BEDS_CACHE.get(key)
            if hit and _t.time() - hit[0] < max(ttl, _BEDS_FOLLOW_WAIT_S + 1):
                resp = jsonify(hit[1])
                resp.headers["X-HD-Cache"] = "shared"
                return resp
    try:
        payload = _bed_dashboard_impl()
        if ttl > 0 and isinstance(payload, dict) and not payload.get("_debug_error"):
            with _BEDS_CACHE_LOCK:
                _BEDS_CACHE[key] = (_t.time(), payload)
    finally:
        if ttl > 0 and leader and ev is not None:
            with _BEDS_CACHE_LOCK:
                if _BEDS_INFLIGHT.get(key) is ev:
                    _BEDS_INFLIGHT.pop(key, None)
            ev.set()
    resp = jsonify(payload)
    resp.headers["X-HD-Cache"] = "miss"
    return resp


class _PhaseTimer:
    """4 ธ.ค. 2569 (แพทย์อนุมัติ): จับเวลาแต่ละช่วงของคำขอที่ช้า → log บรรทัดเดียว (ไม่มีชื่อ/HN) เพื่อหาว่าช้าที่ query ไหน
    ไม่เปลี่ยนผลลัพธ์ · ไม่ raise · log เฉพาะคำขอ ≥ SLOW_S วิ และไม่เกิน 1 บรรทัด/10 วิ ต่อ process (≥5 วิ log เสมอ)"""
    SLOW_S = 1.5
    _last_log = [0.0]

    def __init__(self):
        import time as _t
        self._t = _t
        self._t0 = self._prev = _t.monotonic()
        self.phases = []

    def mark(self, name):
        try:
            now = self._t.monotonic()
            self.phases.append((name, now - self._prev))
            self._prev = now
        except Exception:
            pass

    def total(self):
        return self._t.monotonic() - self._t0

    def line(self, label, **info):
        return (f"{label} timing total={self.total():.2f}s " + " ".join(f"{n}={d:.2f}" for n, d in self.phases)
                + "".join(f" {k}={v}" for k, v in info.items()))

    def log(self, label, **info):
        try:
            tot = self.total()
            now = self._t.monotonic()
            if tot < self.SLOW_S or (tot < 5 and now - self._last_log[0] < 10):
                return False
            self._last_log[0] = now
            logger.info(self.line(label, **info))
            return True
        except Exception:
            return False


def _bed_dashboard_impl():
    """25-bed real-time dashboard with active sessions, filtered by shift."""
    import os
    from .config import HdConfig
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    current_shift = request.args.get("shift", "morning")
    _pt = _PhaseTimer()   # 4 ธ.ค. 2569: จับเวลาแต่ละช่วง (log อย่างเดียว ไม่เปลี่ยนผลลัพธ์)
    pending_summary = []  # แบบ C: ถาดรอสรุป — ต้องมีค่าเสมอแม้ query ล้ม
    # Allow date override for day-of-week navigation (YYYY-MM-DD)
    date_str = request.args.get("date", "")
    if date_str:
        try:
            from datetime import date as _dt_date
            target_date = _dt_date.fromisoformat(date_str)
        except (ValueError, TypeError):
            target_date = _thai_today()
    else:
        target_date = _thai_today()

    beds = []
    completed_sessions = []
    cancelled_sessions = []
    for i in range(1, HdConfig.TOTAL_BEDS + 1):
        beds.append({
            "bed_number": i,
            "status": "available",
            "patient": None,
            "current_vitals": None,
            "alerts": [],
        })

    # Fill beds from active sessions
    _dash_error = ""
    if db_url:
        try:
            import psycopg2
            conn = psycopg2.connect(db_url, connect_timeout=5)
            conn.autocommit = True   # read-only: one failed lookup must not abort the rest
            with conn.cursor() as cur:
                # Show ALL active sessions (in_progress, scheduled, completed)
                # Priority: in_progress > completed > scheduled on same bed
                # กฎแสดงเตียง:
                # - รอบเดียวกัน: แสดงทุก status (scheduled, in_progress, completed)
                # - in_progress จากรอบก่อนหน้า: แสดงด้วย (เตียงยังไม่ว่าง)
                #   เช้า→ดูบ่าย=เห็นเช้าที่ค้าง, บ่าย→ดูค่ำ=เห็นบ่ายที่ค้าง
                # - in_progress จากรอบหลัง: ไม่แสดง (ดูบ่าย ไม่เห็นค่ำ)
                _SHIFT_ORDER = {'morning': 0, 'afternoon': 1, 'evening': 2}
                _cur_ord = _SHIFT_ORDER.get(current_shift, 0)
                # Shifts ที่จะแสดง in_progress: รอบปัจจุบัน + รอบก่อนหน้า
                _show_ip_shifts = [current_shift]
                if current_shift == 'afternoon':
                    _show_ip_shifts.append('morning')
                elif current_shift == 'evening':
                    _show_ip_shifts.extend(['morning', 'afternoon'])

                cur.execute("""
                    SELECT s.bed_number, s.id as session_id, s.status,
                           p.hn, p.patient_name, p.vascular_access,
                           p.dry_weight, p.esa_drug,
                           s.started_at,
                           -- 24 พ.ย. 2569: ชั่วโมงตามใบสั่งฟอกล่าสุด (เดิมคงที่ 4) — ใช้จับเวลา/เตือนใกล้ครบเวลาบนแดชบอร์ด
                           COALESCE((SELECT r.duration_hours FROM hd_prescriptions r WHERE r.patient_id = s.patient_id
                                     AND r.is_active = TRUE ORDER BY r.id DESC LIMIT 1), 4) as duration_hours,
                           s.esa_given, s.esa_drug_given,
                           s.shift as saved_shift,
                           s.ended_at, s.pre_weight, s.post_weight, s.actual_uf,
                           (SELECT COUNT(*) FROM hd_clinical_alerts a WHERE a.session_id = s.id) AS n_alerts,
                           p.default_shift, p.schedule_days, p.esa_dose,
                           s.cancel_reason,
                           -- เวลาที่ยืดบนเครื่องล่าสุด (notes 'extend=NN' จากปุ่มบันทึก UF ทุกหน้า) — คอลัมน์ท้ายสุด ไม่ขยับ index เดิม
                           (SELECT u.notes FROM hd_uf_records u WHERE u.session_id = s.id AND u.notes LIKE '%%extend=%%'
                            ORDER BY u.recorded_at DESC, u.id DESC LIMIT 1) AS extend_notes,
                           s.notes AS session_notes,   -- 25 พ.ย. 2569: '[แผนฟอก X ชม.]' จาก UF Planner
                           p.allergies                 -- 28 พ.ย. 2569: ป้ายแพ้ยาบนการ์ดเตียง (ท้ายสุด index 24 ไม่ขยับของเดิม)
                    FROM hd_sessions s
                    JOIN hd_patient_mapping p ON p.id = s.patient_id
                    WHERE s.session_date = %s
                      AND (
                        -- รอบเดียวกัน: ทุก status
                        (s.shift = %s OR (s.shift IS NULL AND %s = 'morning'))
                        OR
                        -- in_progress จากรอบก่อนหน้า (ฟอกยังไม่เสร็จ)
                        (s.status = 'in_progress' AND COALESCE(s.shift,'morning') = ANY(%s))
                      )
                      -- แบบ C: รอบที่ปล่อยเตียงแล้วไม่ครองการ์ดเตียง (ไปอยู่ถาด 🕓 รอสรุป)
                      AND NOT (s.status = 'in_progress' AND s.bed_released_at IS NOT NULL)
                    ORDER BY s.bed_number,
                             CASE s.status
                               WHEN 'scheduled' THEN 0
                               WHEN 'completed' THEN 1
                               WHEN 'in_progress' THEN 2
                             END
                """, (target_date.isoformat(), current_shift, current_shift, _show_ip_shifts))
                rows = cur.fetchall()
                logger.info("bed_dashboard: date=%s shift=%s rows=%d",
                            target_date.isoformat(), current_shift, len(rows))
                _pt.mark("sessions")
                # แบบ C: ถาด 🕓 รอสรุป — ปล่อยเตียงแล้วแต่ยังไม่ปิดรอบ (Post-HD ค้าง)
                try:
                    cur.execute("""SELECT s.id, s.bed_number, p.hn, p.patient_name,
                                          s.started_at, s.bed_released_at
                                   FROM hd_sessions s
                                   JOIN hd_patient_mapping p ON p.id = s.patient_id
                                   WHERE s.session_date = %s AND s.status = 'in_progress'
                                     AND s.bed_released_at IS NOT NULL
                                   ORDER BY s.bed_released_at""", (target_date.isoformat(),))
                    _now_utc = datetime.utcnow()
                    pending_summary = [{"session_id": r[0], "bed_number": r[1], "hn": r[2],
                                        "name": r[3] or "",
                                        "started_at": (r[4].isoformat() + "Z") if r[4] else None,
                                        "released_at": (r[5].isoformat() + "Z") if r[5] else None,
                                        # 25 พ.ย. 2569: นาทีที่รอสรุป (ถาดแสดงสีเขียว/เหลือง/แดง)
                                        "waited_min": int(max(0, (_now_utc - r[5]).total_seconds()) // 60) if r[5] else 0}
                                       for r in cur.fetchall()]
                except Exception as _pse:
                    logger.warning("pending_summary list: %s", _pse)
                    pending_summary = []
                session_ids = []
                for row in rows:
                    bed_num = row[0]
                    if 1 <= bed_num <= HdConfig.TOTAL_BEDS:
                        db_status = row[2]
                        if db_status == "completed":
                            # Finished sessions release the bed so the next
                            # round can start; they are listed separately and
                            # stay in the daily log / session page forever.
                            completed_sessions.append({
                                "session_id": row[1], "bed_number": bed_num,
                                "patient_hn": row[3], "patient_name": row[4],
                                "vascular_access": row[5],
                                "start_time": (row[8].isoformat() + "Z") if row[8] else None,
                                "end_time": (row[13].isoformat() + "Z") if row[13] else None,
                                "pre_weight": float(row[14]) if row[14] else None,
                                "post_weight": float(row[15]) if row[15] else None,
                                "actual_uf": float(row[16]) if row[16] else None,
                                "esa_given": row[10], "esa_drug_given": row[11],
                                "alert_count": int(row[17] or 0),
                            })
                            continue
                        if db_status == "cancelled":
                            # ยกเลิกแล้ว = ปล่อยเตียงสมบูรณ์ — แยกไปแถบ "ยกเลิกวันนี้" (กดเอากลับได้)
                            cancelled_sessions.append({
                                "session_id": row[1], "bed_number": bed_num,
                                "patient_hn": row[3], "patient_name": row[4],
                                "reason": row[21] if len(row) > 21 else None,
                            })
                            continue
                        js_status = {"in_progress": "active", "scheduled": "pre_hd", "completed": "done"}.get(db_status, db_status)
                        # Priority: in_progress > completed > scheduled on same bed
                        current_bed = beds[bed_num - 1]
                        cur_st = current_bed.get("status")
                        if cur_st == "active" and js_status in ("pre_hd", "done"):
                            # Bed already active — mark next_scheduled instead
                            beds[bed_num - 1]["next_scheduled"] = row[4]  # patient_name
                            beds[bed_num - 1]["next_scheduled_hn"] = row[3]
                            continue
                        beds[bed_num - 1] = {
                            "bed_number": bed_num,
                            "status": js_status,
                            "session_id": row[1],
                            "patient_name": row[4],
                            "patient_hn": row[3],
                            "vascular_access": row[5],
                            "patient": {
                                "hn": row[3],
                                "name": row[4],
                                "vascular_access": row[5],
                                "dry_weight": float(row[6]) if row[6] else None,
                                "esa_drug": row[7],
                                "esa_dose": row[20] if len(row) > 20 else None,
                            },
                            "start_time": (row[8].isoformat() + "Z") if row[8] else None,
                            "duration_hours": (_plan_hours_from_notes(row[23]) if len(row) > 23 else None) or (float(row[9]) if row[9] else 4),
                            "extend_min": _extend_min_from_notes(row[22] if len(row) > 22 else None),
                            "allergies": (row[24] or "").strip() if len(row) > 24 and row[24] else "",
                            "esa_given": row[10],
                            "esa_drug_given": row[11],
                            "current_vitals": None,
                            "alerts": [],
                            # regular shift/days from the roster — flag when today's round differs
                            "usual_shift": row[18] if len(row) > 18 else None,
                            "schedule_days": row[19] if len(row) > 19 else None,
                            "shift_mismatch": bool(len(row) > 18 and row[18] and row[18] != current_shift),
                        }
                        session_ids.append((row[1], bed_num))

                _pt.mark("pending_tray")
                # Fetch latest vitals for active sessions
                for sid, bnum in session_ids:
                    try:
                        cur.execute("""
                            SELECT sbp, dbp, heart_rate, temperature, spo2, recorded_at
                            FROM hd_vital_signs
                            WHERE session_id = %s AND sbp IS NOT NULL
                            ORDER BY recorded_at DESC LIMIT 1
                        """, (sid,))
                        vrow = cur.fetchone()
                        if vrow and 1 <= bnum <= len(beds):
                            beds[bnum - 1]["current_vitals"] = {
                                "sbp": vrow[0], "dbp": vrow[1],
                                "hr": vrow[2], "temp": vrow[3], "spo2": vrow[4],
                            }
                            beds[bnum - 1]["last_vital_at"] = (vrow[5].isoformat() + "Z") if vrow[5] else None
                        # SBP trend (oldest → newest, last 6) for the mini sparkline
                        cur.execute("""
                            SELECT sbp FROM (
                                SELECT sbp, recorded_at FROM hd_vital_signs
                                WHERE session_id = %s AND sbp IS NOT NULL
                                ORDER BY recorded_at DESC LIMIT 6
                            ) t ORDER BY recorded_at ASC
                        """, (sid,))
                        if 1 <= bnum <= len(beds):
                            beds[bnum - 1]["sbp_trend"] = [r[0] for r in cur.fetchall()]
                    except Exception:
                        pass

                # UF progress + pre-HD checklist flags (what the nurse decides on)
                for sid, bnum in session_ids:
                    if not (1 <= bnum <= len(beds)):
                        continue
                    b = beds[bnum - 1]
                    try:
                        cur.execute("SELECT uf_goal, pre_weight, post_weight FROM hd_sessions WHERE id = %s", (sid,))
                        srow = cur.fetchone()
                        if srow:
                            b["uf_goal"] = float(srow[0]) if srow[0] is not None else None
                            b["pre_weight_recorded"] = srow[1] is not None
                            b["post_weight_recorded"] = srow[2] is not None
                        cur.execute("""SELECT MAX(uf_removed) FROM hd_uf_records WHERE session_id = %s""", (sid,))
                        urow = cur.fetchone()
                        b["uf_removed"] = float(urow[0]) if urow and urow[0] is not None else None
                        # UF Watch (14 พ.ย. 2569): ตามแผน / ช้า / ยังไม่บันทึก / อัตราเกินเพดาน — แสดงบนการ์ดเตียงและ TV
                        if b.get("status") in ("active", "warning", "critical"):
                            from .uf_watch import for_session as _ufw
                            b["uf_watch"] = _ufw(cur, sid, _uf_watch_limits())
                    except Exception:
                        try:
                            conn.rollback()
                        except Exception:
                            pass

                # ⚖️ 2 ธ.ค. 2569: น้ำหนักบ้านวันนี้บนการ์ดเตียง (ค่าเตือนล่วงหน้า · คู่กับน้ำหนักคลินิกที่ยืนยัน)
                try:
                    from . import home_weight as _hw
                    _bhn = [b.get("patient_hn") for b in beds if b.get("patient_hn") and b.get("session_id")]
                    _hws = _hw.today_for(cur, _bhn, _thai_today()) if _bhn else {}
                    if _hws:
                        cur.execute("SELECT hn, dry_weight FROM hd_patient_mapping WHERE hn = ANY(%s::text[])", (list(_hws.keys()),))
                        _dws = {str(r[0]): r[1] for r in cur.fetchall()}
                        _cfg = _home_weight_cfg()
                        for b in beds:
                            _h = _hws.get(str(b.get("patient_hn") or ""))
                            if _h and b.get("session_id"):
                                b["home"] = _hw.assess(_h["weight"], _dws.get(str(b["patient_hn"])),
                                                       _hw.scale_offset(cur, b["patient_hn"]), None, _cfg)
                                b["home"]["via"] = _h["via"]
                    if _bhn:
                        _hw._sp(cur, "SAVEPOINT sp_bed_ci")
                        try:
                            cur.execute("""SELECT hn, symptoms, flagged, meds_taken, weight_home FROM hd_prehd_checkins
                                           WHERE checkin_date = %s AND hn = ANY(%s::text[])""", (_thai_today(), _bhn))
                            _bci = {str(r[0]): {"symptoms": r[1], "flagged": bool(r[2]), "meds": r[3],
                                                "weight_home": float(r[4]) if r[4] is not None else None} for r in cur.fetchall()}
                            _hw._sp(cur, "RELEASE SAVEPOINT sp_bed_ci")
                            for b in beds:
                                if b.get("session_id") and str(b.get("patient_hn") or "") in _bci:
                                    b["checkin"] = _bci[str(b["patient_hn"])]
                        except Exception:
                            _hw._sp(cur, "ROLLBACK TO SAVEPOINT sp_bed_ci")
                except Exception as _hw_e:  # noqa: BLE001
                    logger.warning("bed home weight: %s", _hw_e)
                    try:
                        conn.rollback()
                    except Exception:
                        pass

                # ว้าว #1: IDH risk score for active sessions (advisory only)
                try:
                    from .idh_predictor import features_for, score as idh_score
                    # ว้าว A (27 พ.ย. 2569): Kidney Twin เปิด → ใช้ข้อมูลสด (flowsheet/UF/เวลา) แทนคะแนนตั้งต้น
                    _twin_on = False
                    try:
                        from . import idh_twin as _twin
                        _twin_on = _twin.is_enabled(get_setting_value)
                    except Exception:
                        _twin_on = False
                    for sid, bnum in session_ids:
                        if 1 <= bnum <= len(beds) and beds[bnum - 1].get("status") in ("active", "warning", "critical"):
                            if _twin_on:
                                feats = _twin.live_features(cur, sid)
                                if feats:
                                    beds[bnum - 1]["idh_risk"] = _twin.score_live(feats)
                                    beds[bnum - 1]["idh_risk"]["live"] = True
                                continue
                            feats = features_for(cur, sid)
                            if feats:
                                beds[bnum - 1]["idh_risk"] = idh_score(feats)
                except Exception as ie:
                    logger.warning("idh predictor: %s", ie)
                    try:
                        conn.rollback()
                    except Exception:
                        pass

                _pt.mark("vitals_uf_home")
                # B6: latest lab per patient on a bed (from hd_lab_results)
                try:
                    from .lab_sync import latest_for_patients
                    cur.execute("SELECT id, patient_id FROM hd_sessions WHERE id = ANY(%s)", ([sid for sid, _ in session_ids],))
                    pid_by_sid = {r[0]: r[1] for r in cur.fetchall()}
                    labs = latest_for_patients(cur, list({p for p in pid_by_sid.values() if p}))
                    for sid, bnum in session_ids:
                        lab = labs.get(pid_by_sid.get(sid))
                        if lab and 1 <= bnum <= len(beds):
                            beds[bnum - 1]["labs"] = lab
                    from .serology import latest_for as _sero_latest
                    sero = _sero_latest(cur, list({p for p in pid_by_sid.values() if p}))
                    for sid, bnum in session_ids:
                        sr = sero.get(pid_by_sid.get(sid))
                        if sr and 1 <= bnum <= len(beds):
                            beds[bnum - 1]["serology"] = sr
                except Exception as le:
                    logger.warning("bed labs: %s", le)
                    try:
                        conn.rollback()
                    except Exception:
                        pass

                _pt.mark("labs")
                # Attach open (unacknowledged) alerts → bed status warning/critical
                for sid, bnum in session_ids:
                    try:
                        cur.execute("""
                            SELECT id, severity::text, title, message, created_at, physician_order
                            FROM hd_clinical_alerts
                            WHERE session_id = %s AND acknowledged = FALSE
                            ORDER BY CASE severity::text WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END,
                                     created_at DESC
                            LIMIT 5
                        """, (sid,))
                        arows = cur.fetchall()
                        if arows and 1 <= bnum <= len(beds):
                            b = beds[bnum - 1]
                            b["alerts"] = [{
                                "id": r[0], "severity": r[1], "title": r[2], "message": r[3],
                                "created_at": (r[4].isoformat() + "Z") if r[4] else None,
                                "physician_order": r[5],
                            } for r in arows]
                            worst = arows[0][1]
                            if b.get("status") == "active" and worst in ("critical", "warning"):
                                b["status"] = worst
                                b["alert_reason"] = arows[0][2]
                    except Exception as ae:
                        logger.warning("bed alerts fetch: %s", ae)

                # Fetch dialyzer info for each patient on a bed
                try:
                    if conn.get_transaction_status() == 3:  # INERROR → เคลียร์ก่อน (GET อ่านอย่างเดียว)
                        conn.rollback()
                except Exception:
                    pass
                for sid, bnum in session_ids:
                    try:
                        patient_id_q = """
                            SELECT patient_id FROM hd_sessions WHERE id = %s
                        """
                        cur.execute(patient_id_q, (sid,))
                        pid_row = cur.fetchone()
                        if pid_row and pid_row[0]:
                            cur.execute("""
                                SELECT dialyzer_type, reuse_count, max_reuse
                                FROM hd_dialyzer_tracking
                                WHERE patient_id = %s AND status = 'active'
                                ORDER BY id DESC LIMIT 1
                            """, (pid_row[0],))
                            drow = cur.fetchone()
                            if drow and 1 <= bnum <= len(beds):
                                beds[bnum - 1]["dialyzer_type"] = drow[0]
                                beds[bnum - 1]["dialyzer_reuse"] = drow[1]
                                beds[bnum - 1]["dialyzer_max"] = drow[2]
                    except Exception:
                        pass

                # Fetch anticoagulation protocol for active sessions
                # 16 พ.ย. 2569: SAVEPOINT ต่อเตียง (เดิม query ก่อนหน้าล้ม → transaction ค้าง → Heparin ไม่ขึ้นทุกเตียง)
                # + สำรองจาก hd_sessions.heparin_dose เมื่อไม่มีแถวใน hd_anticoagulation
                try:
                    if conn.get_transaction_status() == 3:  # INERROR (query ตัวกรองล้ม)
                        conn.rollback()
                except Exception:
                    pass
                for sid, bnum in session_ids:
                    if not (1 <= bnum <= len(beds)):
                        continue
                    try:   # conn เป็น autocommit — ห้ามใช้ SAVEPOINT (ล้มทั้ง loop เมื่อ 16 พ.ย. 2569)
                        cur.execute("""
                            SELECT protocol, loading_dose, maintenance_dose
                            FROM hd_anticoagulation
                            WHERE session_id = %s
                            ORDER BY recorded_at DESC, id DESC LIMIT 1
                        """, (sid,))
                        arow = cur.fetchone()
                        if arow:
                            beds[bnum - 1]["anticoag_drug"] = arow[0]
                            beds[bnum - 1]["anticoag_bolus"] = arow[1]
                            beds[bnum - 1]["anticoag_maintenance"] = arow[2]
                        else:
                            cur.execute("SELECT heparin_dose FROM hd_sessions WHERE id = %s", (sid,))
                            hrow = cur.fetchone()
                            if hrow and hrow[0]:
                                beds[bnum - 1]["anticoag_text"] = hrow[0]
                    except Exception as he:
                        logger.warning("bed heparin fetch: %s", he)

                _pt.mark("alerts_meds")
                # Machine-Bed Mapping: เครื่องฟอกที่ผูกแต่ละเตียง
                try:
                    cur.execute("""SELECT id, brand, model, serial_number, bed_number, status
                                   FROM hd_equipment
                                   WHERE equipment_type = 'dialysis_machine' AND bed_number IS NOT NULL""")
                    for mr in cur.fetchall():
                        mb = mr[4]
                        if 1 <= mb <= len(beds):
                            beds[mb - 1]["machine"] = {
                                "id": mr[0], "brand": mr[1], "model": mr[2],
                                "serial": mr[3], "status": mr[5],
                            }
                            if mr[5] in ("repair", "retired"):
                                beds[mb - 1].setdefault("machine_warning", f"เครื่อง {mr[5]}")
                except Exception as me:
                    logger.warning("bed machine map: %s", me)

            conn.close()
        except Exception as e:
            import traceback
            _dash_error = f"DB: {e}"
            logger.error("bed_dashboard DB error: %s\n%s", e, traceback.format_exc())

    _pt.mark("machines")
    # Get today's scheduled patients from DB
    today_count = 0
    today_patients = []
    meds_map = {}
    if db_url:
        try:
            import psycopg2
            day_map = {0: "จ", 1: "อ", 2: "พ", 3: "พฤ", 4: "ศ", 5: "ส", 6: "อา"}
            today_th = day_map.get(target_date.weekday(), "")
            if today_th:
                conn2 = psycopg2.connect(db_url, connect_timeout=5)
                with conn2.cursor() as cur:
                    # 2 ธ.ค. 2569: แยกคำวัน (เดิม ILIKE '%พ%' ติดคนนัดวันพฤหัส · '%อ%' ติดวันอาทิตย์)
                    from .schedule_days import on_day as _on_day
                    cur.execute("""
                        SELECT hn, patient_name, vascular_access, schedule_days
                        FROM hd_patient_mapping
                        WHERE is_active = TRUE AND schedule_days IS NOT NULL
                        ORDER BY hn
                    """)
                    for row in cur.fetchall():
                        if not _on_day(row[3], target_date.weekday()):
                            continue
                        today_patients.append({
                            "hn": row[0], "name": row[1],
                            "va": row[2], "schedule": row[3],
                        })
                    # 🙅 ป้ายขาดฟอกบ่อย: no-show 90 วันย้อนหลังต่อคน (additive — ล้มได้ไม่กระทบ)
                    try:
                        cur.execute("""
                            SELECT p.hn, COUNT(*) FROM hd_sessions s
                            JOIN hd_patient_mapping p ON p.id = s.patient_id
                            WHERE s.status = 'cancelled' AND s.cancel_reason LIKE %s
                              AND s.session_date >= CURRENT_DATE - 90
                            GROUP BY p.hn
                        """, ('%ไม่มา%',))
                        _ns = dict(cur.fetchall())
                        for tp in today_patients:
                            if _ns.get(tp["hn"]):
                                tp["noshow_90d"] = _ns[tp["hn"]]
                    except Exception as _ns_e:
                        logger.warning("noshow badge query: %s", _ns_e)
                    # 🌅 Pre-HD Check-in ของวันนี้ (additive — ล้มได้ไม่กระทบ)
                    try:
                        cur.execute("""SELECT hn, weight_home, symptoms, flagged, meds_taken
                                       FROM hd_prehd_checkins WHERE checkin_date = %s""", (_thai_today(),))
                        _ci = {r[0]: {"weight_home": float(r[1]) if r[1] is not None else None,
                                      "symptoms": r[2], "flagged": bool(r[3]), "meds": r[4]} for r in cur.fetchall()}
                        for tp in today_patients:
                            if tp["hn"] in _ci:
                                tp["checkin"] = _ci[tp["hn"]]
                    except Exception as _ci_e:
                        logger.warning("checkin badge query: %s", _ci_e)
                    # 🙋 2 ธ.ค. 2569 (ระยะ 2 ข้อ 6): ผู้ป่วยแจ้งไม่มา/ขอเลื่อน/มาสาย จากเช็คอิน
                    try:
                        from . import attendance as _att
                        from .home_weight import _sp as _hsp
                        if _att.enabled(get_setting_value):
                            _hsp(cur, "SAVEPOINT sp_att")
                            _am = _att.day_map(cur, _thai_today())
                            _hsp(cur, "RELEASE SAVEPOINT sp_att")
                            for tp in today_patients:
                                if tp["hn"] in _am:
                                    tp["attend"] = _am[tp["hn"]]
                    except Exception as _at_e:  # noqa: BLE001
                        try:
                            from .home_weight import _sp as _hsp2
                            _hsp2(cur, "ROLLBACK TO SAVEPOINT sp_att")
                        except Exception:
                            pass
                        logger.warning("attendance badge query: %s", type(_at_e).__name__)
                    # ⚖️ 2 ธ.ค. 2569: น้ำหนักบ้านวันนี้ → ป้ายเตือนล่วงหน้า (ไม่ใช่ค่าที่ใช้คำนวณ UF)
                    try:
                        from . import home_weight as _hw
                        _hws = _hw.today_for(cur, [tp["hn"] for tp in today_patients], _thai_today())
                        if _hws:
                            cur.execute("SELECT hn, dry_weight FROM hd_patient_mapping WHERE hn = ANY(%s::text[])", (list(_hws.keys()),))
                            _dws = {str(r[0]): r[1] for r in cur.fetchall()}
                            _cfg = _home_weight_cfg()
                            for tp in today_patients:
                                _h = _hws.get(str(tp["hn"]))
                                if _h:
                                    tp["home"] = _hw.assess(_h["weight"], _dws.get(str(tp["hn"])), _hw.scale_offset(cur, tp["hn"]), None, _cfg)
                                    tp["home"]["via"] = _h["via"]
                    except Exception as _hw_e:  # noqa: BLE001
                        logger.warning("home weight badge: %s", _hw_e)
                    # 💊 แผนที่ยาต่อ HN (additive — ล้มได้ไม่กระทบ): ใช้กับแท็บ "ยา" บนแดชบอร์ด
                    try:
                        cur.execute("""
                            SELECT p.hn, COALESCE(a.n,0), COALESCE(a.intra,0), COALESCE(a.pending,0),
                                   COALESCE(p.drug_allergies,'')
                            FROM hd_patient_mapping p
                            LEFT JOIN (
                                SELECT patient_id,
                                       COUNT(*) FILTER (WHERE is_active) AS n,
                                       COUNT(*) FILTER (WHERE is_active AND intra_hd) AS intra,
                                       COUNT(*) FILTER (WHERE COALESCE(verify_status,'confirmed') IN ('pending','ai_draft')) AS pending
                                FROM hd_medication_orders GROUP BY patient_id
                            ) a ON a.patient_id = p.id
                            WHERE a.patient_id IS NOT NULL
                               OR (p.drug_allergies IS NOT NULL AND p.drug_allergies <> '')
                        """)
                        meds_map = {r[0]: {"n": r[1], "intra": r[2], "pending": r[3],
                                           "allergy": r[4]} for r in cur.fetchall()}
                    except Exception as _md_e:
                        logger.warning("meds map query: %s", _md_e)
                        meds_map = {}
                conn2.close()
                today_count = len(today_patients)
        except Exception as e:
            logger.warning("today_patients query error: %s", e)

    _pt.mark("today_patients")
    # Fallback: count from master registry if DB had no results
    if not today_patients and current_app.config.get("MASTER_REGISTRY"):
        try:
            day_map = {0: "จ", 1: "อ", 2: "พ", 3: "พฤ", 4: "ศ", 5: "ส", 6: "อา"}
            today_th = day_map.get(target_date.weekday(), "")
            reg = current_app.config["MASTER_REGISTRY"]
            for p in reg.list_all():
                sched = getattr(p, "dialysis_schedule", "") or ""
                from .schedule_days import on_day as _on_day
                if today_th and _on_day(sched, target_date.weekday()):
                    today_count += 1
        except Exception:
            pass

    active_count = sum(1 for b in beds if b.get("status") not in ("available", None))

    # DEBUG: Also count total sessions today (all shifts) to confirm DB has data
    debug_total = 0
    debug_detail = ''
    if db_url:
        try:
            import psycopg2
            dconn = psycopg2.connect(db_url, connect_timeout=5)
            with dconn.cursor() as dcur:
                dcur.execute("""
                    SELECT COUNT(*), string_agg(
                        COALESCE(shift,'NULL') || ':' || status || ':bed' || COALESCE(bed_number::text,'?'), ', '
                    )
                    FROM hd_sessions WHERE session_date = %s
                """, (target_date.isoformat(),))
                drow = dcur.fetchone()
                debug_total = drow[0] if drow else 0
                debug_detail = drow[1] if drow and drow[1] else ''
            dconn.close()
        except Exception as de:
            debug_detail = 'db_error: ' + str(de)

    _pt.mark("count")
    _pt.log("bed_dashboard", shift=current_shift, active=active_count, today=today_count)
    return {
        "beds": beds,
        "pending_summary": pending_summary,
        "total": HdConfig.TOTAL_BEDS,
        "shift": current_shift,
        "date": target_date.isoformat(),
        "active_in_shift": active_count,
        "completed_sessions": completed_sessions,
        "cancelled_sessions": cancelled_sessions,
        "completed_in_shift": len(completed_sessions),
        "today_scheduled": today_count,
        "today_patients": today_patients,
        "meds": meds_map,
        "_debug_sessions_today": debug_total,
        "_debug_detail": debug_detail,
        "_debug_error": _dash_error,
    }



# ── AI UF Coach — Real-time Recommendation ───────────────

@hd_bp.route("/sessions/<int:session_id>/uf-coach", methods=["GET"])
@require_role("physician", "nurse", "admin")
def session_uf_coach(session_id):
    """AI UF Coach: วิเคราะห์ UF + BP trend → แนะนำปรับ UF rate.

    ⚠️ ข้อเสนอแนะเท่านั้น — ไม่ปรับเครื่องอัตโนมัติ แพทย์ตัดสินใจ
    """
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            # Session info
            cur.execute("""SELECT s.patient_id, s.uf_goal, s.started_at, s.pre_weight, s.actual_uf,
                                  p.dry_weight, p.hn, p.patient_name
                           FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                           WHERE s.id = %s""", (session_id,))
            s = cur.fetchone()
            if not s:
                conn.close()
                return jsonify({"error": "Session not found"}), 404
            pid, uf_goal, started, pre_w, actual_uf, dry_w, hn, name = s

            # Latest vitals (last 3 readings)
            cur.execute("""SELECT sbp, dbp, heart_rate, recorded_at
                           FROM hd_vital_signs WHERE session_id = %s AND sbp > 0
                           ORDER BY recorded_at DESC LIMIT 5""", (session_id,))
            vitals = [{"sbp": r[0], "dbp": r[1], "hr": r[2],   # 2 ธ.ค. 2569: เวลาไทย (เดิม UTC)
                       "time": (r[3].replace(tzinfo=None) + timedelta(hours=7)).strftime("%H:%M") if r[3] else ""} for r in cur.fetchall()]
            vitals.reverse()  # oldest first

            # Latest flowsheet UF
            cur.execute("""SELECT bfr, ufr, total_uf, slot_time
                           FROM hd_flowsheet WHERE session_id = %s
                           ORDER BY recorded_at DESC LIMIT 1""", (session_id,))
            flow = cur.fetchone()
            current_bfr = flow[0] if flow else None
            current_ufr = flow[1] if flow else None
            current_total_uf = flow[2] if flow else actual_uf

            # UF watch evaluation
            try:
                from .uf_watch import for_session
                uf_eval = for_session(cur, session_id)
            except Exception:
                uf_eval = None

            # IDH predictor
            try:
                from .idh_predictor import predict_idh_risk
                idh = predict_idh_risk(cur, session_id)
            except Exception:
                idh = None

            # Personal UF tolerance
            tol = None
            try:
                from .uf_coach import sessions_for_tolerance, tolerance_from_sessions
                _ss = sessions_for_tolerance(cur, hn)
                if _ss:
                    tol = tolerance_from_sessions(_ss)
            except Exception:
                pass

        conn.close()

        # === AI Analysis (rule-based, no external AI) ===
        recommendations = []
        risk_level = "normal"  # normal, caution, warning, danger

        # 1. BP trend analysis
        if len(vitals) >= 2:
            latest_sbp = vitals[-1]["sbp"]
            prev_sbp = vitals[-2]["sbp"]
            sbp_drop = prev_sbp - latest_sbp

            if latest_sbp < 90:
                risk_level = "danger"
                recommendations.append({
                    "icon": "🔴", "priority": 1,
                    "action": "ลด UF rate ทันที หรือหยุด UF ชั่วคราว",
                    "reason": f"SBP ต่ำมาก ({latest_sbp} mmHg) — เสี่ยง IDH",
                })
            elif latest_sbp < 100 or sbp_drop > 30:
                risk_level = "warning"
                recommendations.append({
                    "icon": "🟠", "priority": 2,
                    "action": "ลด UF rate 200-300 mL/hr",
                    "reason": f"SBP ลดลง {sbp_drop} mmHg ({prev_sbp}→{latest_sbp})",
                })
            elif sbp_drop > 20:
                risk_level = "caution"
                recommendations.append({
                    "icon": "🟡", "priority": 3,
                    "action": "เฝ้าระวัง — วัด BP ถี่ขึ้น ทุก 15 นาที",
                    "reason": f"SBP ลดลง {sbp_drop} mmHg — แนวโน้มลดต่อ",
                })

        # 2. UF pace analysis
        if uf_eval and isinstance(uf_eval, dict):
            pace = uf_eval.get("pace")
            if pace == "behind":
                recommendations.append({
                    "icon": "⏱", "priority": 4,
                    "action": "เพิ่ม UF rate เล็กน้อย (ถ้า BP ยังดี)",
                    "reason": "UF ช้ากว่ากำหนด — อาจดึงน้ำไม่ครบ",
                })
            elif pace == "ahead":
                recommendations.append({
                    "icon": "💧", "priority": 4,
                    "action": "ลด UF rate ลงเล็กน้อย",
                    "reason": "UF เร็วกว่ากำหนด — เสี่ยง IDH",
                })

        # 3. IDH risk
        if idh and isinstance(idh, dict) and idh.get("score", 0) >= 60:
            if risk_level == "normal":
                risk_level = "caution"
            recommendations.append({
                "icon": "🩸", "priority": 2,
                "action": "เตรียมพร้อม — เสี่ยงความดันตก",
                "reason": f"IDH score {idh.get('score')}/100 ({idh.get('label', '')})",
            })

        # 4. Personal tolerance
        if tol and isinstance(tol, dict) and tol.get("ceiling") and current_ufr:
            try:
                if float(current_ufr) > float(tol["ceiling"]) * 1000:
                    recommendations.append({
                        "icon": "⚡", "priority": 2,
                        "action": f"UFR ปัจจุบันเกินเพดานส่วนตัว ({tol['ceiling']} L/hr)",
                        "reason": "คนไข้คนนี้เคยความดันตกเมื่อ UFR สูงกว่านี้",
                    })
            except (ValueError, TypeError):
                pass

        # Default: all good
        if not recommendations:
            recommendations.append({
                "icon": "✅", "priority": 10,
                "action": "ทุกอย่างปกติ — ดำเนินการตามปกติ",
                "reason": "BP คงที่, UF ตามเป้า",
            })

        recommendations.sort(key=lambda r: r["priority"])

        return jsonify({
            "session_id": session_id,
            "patient": {"hn": hn, "name": name},
            "risk_level": risk_level,
            "recommendations": recommendations,
            "vitals_summary": {
                "latest_sbp": vitals[-1]["sbp"] if vitals else None,
                "trend": "dropping" if len(vitals) >= 2 and vitals[-1]["sbp"] < vitals[-2]["sbp"] else "stable",
                "readings": len(vitals),
            },
            "uf_summary": {
                "goal": uf_goal,
                "removed": current_total_uf,
                "current_ufr": current_ufr,
                "pace": uf_eval.get("pace") if isinstance(uf_eval, dict) else None,
            },
            "idh_score": idh.get("score") if isinstance(idh, dict) else None,
            "tolerance": tol,
            "disclaimer": "⚠️ ข้อเสนอแนะจาก AI เท่านั้น — แพทย์ตัดสินใจ ไม่ปรับเครื่องอัตโนมัติ",
        })
    except Exception as e:
        logger.error("uf-coach error: %s", e)
        return jsonify({"error": str(e)}), 500


# ── Upgrade #3: AI Predictive Alert — เตือนก่อนเกิด ───────

@hd_bp.route("/sessions/<int:session_id>/predict-alert", methods=["GET"])
@require_role("physician", "nurse", "admin")
def predict_alert(session_id):
    """AI Predictive Alert — ทำนาย BP drop ก่อนเกิด 15-30 นาที.

    วิเคราะห์ BP trend ของ session ปัจจุบัน + pattern จาก Digital Twin
    → แจ้งเตือน BEFORE the event, not after.
    """
    import os, psycopg2
    from datetime import timedelta
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        predictions = []
        with conn.cursor() as cur:
            cur.execute("""SELECT s.patient_id, s.started_at, s.uf_goal, s.pre_weight,
                                  p.dry_weight, p.hn
                           FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                           WHERE s.id = %s""", (session_id,))
            s = cur.fetchone()
            if not s:
                conn.close()
                return jsonify({"predictions": [], "risk": "unknown"})
            pid, started, uf_goal, pre_w, dw, hn = s

            # Current session vitals (chronological)
            cur.execute("""SELECT sbp, dbp, heart_rate, recorded_at
                           FROM hd_vital_signs WHERE session_id = %s AND sbp > 0
                           ORDER BY recorded_at ASC""", (session_id,))
            vitals = cur.fetchall()

            if len(vitals) < 2:
                conn.close()
                return jsonify({"predictions": [{"type": "info", "icon": "ℹ️",
                    "message": "ต้องมี vital signs อย่างน้อย 2 ครั้งเพื่อทำนาย"}], "risk": "insufficient_data"})

            now = _thai_now()
            elapsed_min = (now.replace(tzinfo=None) - started.replace(tzinfo=None)).total_seconds() / 60 if started else 0

            # 1. LINEAR TREND: extrapolate SBP 15-30 min ahead
            sbps = [(v[3], v[0]) for v in vitals]
            recent = sbps[-3:]  # last 3 readings
            if len(recent) >= 2:
                # Simple linear regression on last readings
                times = [(r[0] - recent[0][0]).total_seconds() / 60 for r in recent]
                vals = [r[1] for r in recent]
                n = len(times)
                if n >= 2 and (max(times) - min(times)) > 0:
                    x_mean = sum(times) / n
                    y_mean = sum(vals) / n
                    num = sum((times[i] - x_mean) * (vals[i] - y_mean) for i in range(n))
                    den = sum((times[i] - x_mean) ** 2 for i in range(n))
                    if den > 0:
                        slope = num / den  # mmHg per minute
                        current_sbp = vals[-1]

                        # Predict 15 and 30 min ahead
                        pred_15 = round(current_sbp + slope * 15)
                        pred_30 = round(current_sbp + slope * 30)

                        if pred_15 < 90:
                            predictions.append({"type": "critical", "icon": "🔴",
                                "time": "15 นาที", "predicted_sbp": pred_15,
                                "message": f"⚠️ คาดว่า SBP จะลงถึง {pred_15} mmHg ใน 15 นาที",
                                "action": "ลด UF rate ทันที / เตรียม NSS / วัด BP ทุก 5 นาที",
                                "slope": round(slope, 2)})
                        elif pred_15 < 100:
                            predictions.append({"type": "warning", "icon": "🟠",
                                "time": "15 นาที", "predicted_sbp": pred_15,
                                "message": f"แนวโน้ม SBP จะลงถึง {pred_15} mmHg ใน 15 นาที",
                                "action": "เฝ้าระวังใกล้ชิด วัด BP ทุก 10 นาที",
                                "slope": round(slope, 2)})

                        if pred_30 < 90 and pred_15 >= 90:
                            predictions.append({"type": "warning", "icon": "🟡",
                                "time": "30 นาที", "predicted_sbp": pred_30,
                                "message": f"แนวโน้ม SBP จะลงถึง {pred_30} mmHg ใน 30 นาที",
                                "action": "พิจารณาลด UF rate ล่วงหน้า",
                                "slope": round(slope, 2)})

            # 2. PATTERN MATCH: Digital Twin — ชั่วโมงนี้คนไข้คนนี้เคย BP ตกไหม
            if started and elapsed_min > 30:
                cur.execute("""SELECT s.id FROM hd_sessions s
                               WHERE s.patient_id = %s AND s.status = 'completed' AND s.id != %s
                               ORDER BY s.session_date DESC LIMIT 10""", (pid, session_id))
                past_ids = [r[0] for r in cur.fetchall()]
                drop_at_this_hour = 0
                total_past = len(past_ids)
                current_hour = elapsed_min / 60

                for psid in past_ids:
                    cur.execute("""SELECT sbp, recorded_at FROM hd_vital_signs
                                   WHERE session_id = %s AND sbp > 0 ORDER BY recorded_at""", (psid,))
                    pvitals = cur.fetchall()
                    if len(pvitals) < 3:
                        continue
                    # Find if BP dropped below 100 at similar elapsed time
                    cur.execute("SELECT started_at FROM hd_sessions WHERE id = %s", (psid,))
                    ps = cur.fetchone()
                    if not ps or not ps[0]:
                        continue
                    for pv in pvitals:
                        pv_elapsed = (pv[1] - ps[0]).total_seconds() / 3600
                        if abs(pv_elapsed - current_hour) < 0.5 and pv[0] < 100:
                            drop_at_this_hour += 1
                            break

                if total_past >= 3 and drop_at_this_hour > 0:
                    pct = round(drop_at_this_hour / total_past * 100)
                    if pct >= 50:
                        predictions.append({"type": "pattern", "icon": "🧬",
                            "message": f"Digital Twin: คนไข้คนนี้เคย BP ตก ณ ชั่วโมงที่ {current_hour:.1f} ใน {pct}% ของรอบที่ผ่านมา ({drop_at_this_hour}/{total_past})",
                            "action": "เตรียมพร้อม — pattern ซ้ำจากประวัติ",
                            "confidence": pct})

            # 3. HR TREND: ถ้า HR เพิ่มขึ้นเร็ว → compensatory → BP กำลังจะตก
            hrs = [v[2] for v in vitals if v[2] and v[2] > 0]
            if len(hrs) >= 3:
                hr_rise = hrs[-1] - hrs[-3]
                if hr_rise > 15:
                    predictions.append({"type": "warning", "icon": "💓",
                        "message": f"HR เพิ่มขึ้น {hr_rise} bpm ใน 3 readings ({hrs[-3]}→{hrs[-1]}) — ร่างกายชดเชยความดันตก",
                        "action": "ตรวจ BP ทันที — HR สูงขึ้นมักนำหน้า BP drop"})

        conn.close()

        if not predictions:
            predictions.append({"type": "safe", "icon": "✅",
                "message": "ไม่พบสัญญาณเตือน — BP trend คงที่"})

        risk = "critical" if any(p["type"] == "critical" for p in predictions) else \
               "warning" if any(p["type"] in ("warning", "pattern") for p in predictions) else "safe"

        return jsonify({
            "session_id": session_id,
            "predictions": predictions,
            "risk": risk,
            "analyzed_at": now.strftime("%H:%M:%S"),
            "vitals_count": len(vitals),
            "elapsed_min": round(elapsed_min),
        })
    except Exception as e:
        logger.error("predict-alert error: %s", e)
        return jsonify({"error": str(e)}), 500


# ── AI Dialysis Twin — ฝาแฝดดิจิทัล ─────────────────────

@hd_bp.route("/patients/<hn>/twin", methods=["GET"])
@require_role("physician", "nurse", "admin")
def patient_dialysis_twin(hn):
    """AI Dialysis Twin — ทำนายจาก pattern ย้อนหลังของคนไข้คนนี้.

    วิเคราะห์:
    1. BP drop pattern — ชั่วโมงที่กี่มักตก + ปัจจัยเสี่ยง
    2. IDWG pattern — น้ำหนักมักขึ้นเท่าไร
    3. Best UF rate — อัตราที่ไม่เคย IDH
    4. Optimal duration — เวลาที่ Kt/V ถึงเป้า
    5. Risk prediction สำหรับรอบถัดไป
    """
    import os, psycopg2
    from datetime import timedelta
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT id, patient_name, dry_weight, vascular_access FROM hd_patient_mapping WHERE hn = %s", (hn,))
            p = cur.fetchone()
            if not p:
                conn.close()
                return jsonify({"error": "ไม่พบผู้ป่วย"}), 404
            pid, name, dw, va = p

            # Collect last 20 completed sessions
            cur.execute("""SELECT s.id, s.session_date, s.pre_weight, s.post_weight,
                                  s.actual_uf, s.started_at, s.ended_at, s.kt_v
                           FROM hd_sessions s WHERE s.patient_id = %s AND s.status = 'completed'
                           ORDER BY s.session_date DESC, s.id DESC LIMIT 20""", (pid,))
            sessions = cur.fetchall()
            n = len(sessions)

            twin = {
                "hn": hn, "name": name, "sessions_analyzed": n,
                "predictions": [], "insights": [], "risk_score": 0,
            }

            if n < 3:
                twin["message"] = f"ต้องมีข้อมูลอย่างน้อย 3 รอบ (มี {n} รอบ) เพื่อสร้าง Digital Twin"
                conn.close()
                return jsonify(twin)

            # 1. IDWG Pattern
            idwg_list = []
            for s in sessions:
                if s[2] and dw and dw > 0:
                    idwg_kg = float(s[2]) - float(dw)
                    idwg_pct = idwg_kg / float(dw) * 100
                    idwg_list.append({"kg": round(idwg_kg, 1), "pct": round(idwg_pct, 1)})
            if idwg_list:
                avg_idwg = round(sum(x["kg"] for x in idwg_list) / len(idwg_list), 1)
                max_idwg = max(x["kg"] for x in idwg_list)
                twin["idwg_pattern"] = {
                    "avg_kg": avg_idwg, "max_kg": max_idwg,
                    "avg_pct": round(sum(x["pct"] for x in idwg_list) / len(idwg_list), 1),
                    "over_5pct_count": sum(1 for x in idwg_list if x["pct"] > 5),
                }
                if avg_idwg > 3:
                    twin["insights"].append({"icon": "⚖️", "text": f"น้ำหนักมักขึ้นเฉลี่ย {avg_idwg} kg — แนะนำควบคุมน้ำ/เกลือ"})
                twin["predictions"].append({"icon": "⚖️", "label": "น้ำหนักรอบหน้า",
                    "value": f"~{float(dw) + avg_idwg:.1f} kg (ขึ้น ~{avg_idwg} kg)", "confidence": min(n*5, 85)})

            # 2. BP Drop Pattern
            bp_drops = []
            idh_sessions = 0
            for s in sessions:
                cur.execute("""SELECT sbp, dbp, recorded_at FROM hd_vital_signs
                               WHERE session_id = %s AND sbp > 0 ORDER BY recorded_at""", (s[0],))
                vitals = cur.fetchall()
                if len(vitals) >= 2:
                    first_sbp = vitals[0][0]
                    min_sbp = min(v[0] for v in vitals)
                    drop = first_sbp - min_sbp
                    if drop > 20:
                        # Find which hour the drop happened
                        start = s[5]
                        min_v = min(vitals, key=lambda v: v[0])
                        if start and min_v[2]:
                            hour = (min_v[2] - start).total_seconds() / 3600
                            bp_drops.append({"drop": drop, "hour": round(hour, 1), "nadir": min_sbp})
                    if min_sbp < 90:
                        idh_sessions += 1

            if bp_drops:
                avg_hour = round(sum(d["hour"] for d in bp_drops) / len(bp_drops), 1)
                avg_drop = round(sum(d["drop"] for d in bp_drops) / len(bp_drops))
                twin["bp_pattern"] = {
                    "drops_in_sessions": len(bp_drops), "total_sessions": n,
                    "avg_drop_hour": avg_hour, "avg_drop_mmhg": avg_drop,
                    "idh_sessions": idh_sessions, "idh_rate": round(idh_sessions/n*100, 1),
                }
                twin["predictions"].append({"icon": "💓", "label": "BP มักตก",
                    "value": f"ชั่วโมงที่ {avg_hour} (ลง ~{avg_drop} mmHg)", "confidence": min(len(bp_drops)*10, 80)})
                if idh_sessions > 0:
                    twin["insights"].append({"icon": "🔴",
                        "text": f"IDH เกิด {idh_sessions}/{n} รอบ ({round(idh_sessions/n*100)}%) — ระวังชั่วโมงที่ {avg_hour}"})

            # 3. Best UF rate (rate ที่ไม่เคย IDH)
            uf_rates = []
            for s in sessions:
                if s[4] and s[5] and s[6]:
                    dur = (s[6] - s[5]).total_seconds() / 3600
                    if dur > 0:
                        rate = float(s[4]) / dur / 1000  # L/hr
                        cur.execute("SELECT MIN(sbp) FROM hd_vital_signs WHERE session_id = %s AND sbp > 0", (s[0],))
                        min_sbp = (cur.fetchone() or [None])[0]
                        uf_rates.append({"rate": round(rate, 1), "min_sbp": min_sbp, "idh": min_sbp and min_sbp < 90})
            safe_rates = [r["rate"] for r in uf_rates if not r["idh"]]
            if safe_rates:
                max_safe = max(safe_rates)
                avg_safe = round(sum(safe_rates) / len(safe_rates), 1)
                twin["uf_pattern"] = {"max_safe_rate": max_safe, "avg_safe_rate": avg_safe}
                twin["predictions"].append({"icon": "💧", "label": "UF rate ปลอดภัย",
                    "value": f"≤{max_safe} L/hr (เฉลี่ย {avg_safe})", "confidence": min(len(safe_rates)*8, 85)})

            # 4. Kt/V pattern
            ktvs = [float(s[7]) for s in sessions if s[7]]
            if ktvs:
                avg_ktv = round(sum(ktvs) / len(ktvs), 2)
                twin["ktv_pattern"] = {"avg": avg_ktv, "min": round(min(ktvs), 2), "max": round(max(ktvs), 2)}
                if avg_ktv < 1.2:
                    twin["insights"].append({"icon": "🧮", "text": f"Kt/V เฉลี่ย {avg_ktv} (ต่ำกว่าเป้า 1.2) — พิจารณาเพิ่มเวลาฟอกหรือ BFR"})

            # 5. Risk score (0-100)
            risk = 0
            if twin.get("bp_pattern", {}).get("idh_rate", 0) > 20:
                risk += 30
            elif twin.get("bp_pattern", {}).get("idh_rate", 0) > 10:
                risk += 15
            if twin.get("idwg_pattern", {}).get("avg_pct", 0) > 5:
                risk += 20
            elif twin.get("idwg_pattern", {}).get("avg_pct", 0) > 3:
                risk += 10
            if ktvs and sum(ktvs)/len(ktvs) < 1.0:
                risk += 25
            elif ktvs and sum(ktvs)/len(ktvs) < 1.2:
                risk += 10
            twin["risk_score"] = min(risk, 100)
            twin["risk_level"] = "high" if risk >= 50 else ("moderate" if risk >= 25 else "low")

            if not twin["insights"]:
                twin["insights"].append({"icon": "✅", "text": "ผู้ป่วยรายนี้ฟอกสม่ำเสมอ ไม่มีปัญหาที่ต้องระวังเป็นพิเศษ"})

        conn.close()
        return jsonify(twin)
    except Exception as e:
        logger.error("twin error: %s", e)
        return jsonify({"error": str(e)}), 500


# ── AI Assistant (Chat + LINE) ─────────────────────────────

def _ai_fallback_claude(question):
    """ถามนอกแพทเทิร์น → Claude ตอบจาก snapshot ข้อมูลคลินิก (ไม่เดา ไม่สั่งการรักษา).
    คืน str หรือ None เมื่อไม่มี key/ตอบไม่ได้. ใช้ API เดียวกับ doc classifier/lab OCR."""
    import os, re as _re, json as _json, psycopg2
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not key or not db_url:
        return None
    ctx = []
    conn = psycopg2.connect(db_url, connect_timeout=5)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM hd_patient_mapping WHERE is_active = TRUE")
            ctx.append(f"ผู้ป่วย active {cur.fetchone()[0]} ราย")
            cur.execute("""SELECT COUNT(*) FILTER (WHERE status='in_progress'),
                                  COUNT(*) FILTER (WHERE status='completed'),
                                  COUNT(*) FILTER (WHERE status='cancelled'), COUNT(*)
                           FROM hd_sessions WHERE session_date = CURRENT_DATE""")
            r = cur.fetchone()
            ctx.append(f"วันนี้: กำลังฟอก {r[0]} · เสร็จ {r[1]} · ยกเลิก {r[2]} · รวม {r[3]} รอบ")
            cur.execute("""SELECT COUNT(*) FROM hd_clinical_alerts a JOIN hd_sessions s ON s.id = a.session_id
                           WHERE a.acknowledged = FALSE AND s.session_date >= CURRENT_DATE - 1""")
            ctx.append(f"alert รอตอบรับ {cur.fetchone()[0]} รายการ")
            # ถ้าคำถามพาดพิงคนไข้ (HN หรือชื่อ) → เติมข้อมูลย่อของคนนั้น
            hn = None
            m = _re.search(r"\b(\d{4,7})\b", question)
            if m:
                hn = m.group(1)
                cur.execute("SELECT id, hn, patient_name, vascular_access, dry_weight FROM hd_patient_mapping WHERE hn = %s", (hn,))
            else:
                toks = [t for t in _re.split(r"\s+", question) if len(t) >= 3][:4]
                row = None
                for t in toks:
                    cur.execute("SELECT id, hn, patient_name, vascular_access, dry_weight FROM hd_patient_mapping WHERE patient_name ILIKE %s LIMIT 1", (f"%{t}%",))
                    row = cur.fetchone()
                    if row:
                        break
                if row is None:
                    cur.execute("SELECT NULL WHERE FALSE")
            prow = cur.fetchone() if hn else (row if not hn else None)
            if prow:
                pid = prow[0]
                ctx.append(f"คนไข้ที่ถามถึง: {prow[2]} (HN {prow[1]}) VA={prow[3] or '-'} DW={prow[4] or '-'}")
                cur.execute("""SELECT session_date, status, pre_weight, post_weight, actual_uf
                               FROM hd_sessions WHERE patient_id = %s ORDER BY session_date DESC LIMIT 3""", (pid,))
                for s in cur.fetchall():
                    ctx.append(f"  รอบ {s[0]}: {s[1]} pre={s[2] or '-'} post={s[3] or '-'} UF={s[4] or '-'}")
                try:
                    cur.execute("""SELECT lab_date, hb, k, ktv, phos FROM hd_labs
                                   WHERE patient_id = %s AND lab_date IS NOT NULL
                                   ORDER BY lab_date DESC LIMIT 2""", (pid,))
                    for l in cur.fetchall():
                        ctx.append(f"  แล็บ {l[0]}: Hb={l[1] or '-'} K={l[2] or '-'} Kt/V={l[3] or '-'} PO4={l[4] or '-'}")
                except Exception:
                    pass
    finally:
        conn.close()
    import requests as _rq
    from .patient_engage import ai_model as _ai_model
    prompt = (
        "คุณคือผู้ช่วยข้อมูลของหน่วยไตเทียม 'คลินิกระนอง รักษ์ไต' ตอบคำถามเจ้าหน้าที่เป็นภาษาไทย กระชับ\n"
        "กติกาเด็ดขาด: ตอบจากข้อมูลด้านล่างเท่านั้น ห้ามเดาตัวเลขหรือแต่งข้อมูลคนไข้ "
        "ห้ามให้คำสั่งการรักษา/ปรับยา (ชี้ให้ปรึกษาแพทย์แทน) "
        "ถ้าข้อมูลที่ให้มาไม่พอจะตอบ ให้บอกตรงๆ ว่าไม่มีข้อมูลในระบบสำหรับคำถามนี้ และแนะนำปุ่มที่ใกล้เคียง (สรุป/เตียง/Hb ต่ำ/ขาดนัด)\n"
        "ความรู้ทั่วไปด้านไตเทียมตอบได้ แต่ระบุว่าเป็นความรู้ทั่วไป\n\n"
        f"ข้อมูลคลินิกตอนนี้:\n" + "\n".join(ctx) + f"\n\nคำถาม: {question}"
    )
    resp = _rq.post("https://api.anthropic.com/v1/messages",
                    headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                             "content-type": "application/json"},
                    data=_json.dumps({"model": _ai_model(), "max_tokens": 1500,
                                      "messages": [{"role": "user", "content": prompt}]}).encode("utf-8"),
                    timeout=30)
    if resp.status_code != 200:
        logger.info("ai fallback HTTP %s", resp.status_code)
        return None
    txt = "".join(x.get("text", "") for x in (resp.json().get("content") or [])
                  if x.get("type") == "text").strip()
    return txt or None


@hd_bp.route("/ai/ask", methods=["POST"])
@require_role("physician", "nurse", "admin")
def ai_assistant_ask():
    """AI Assistant — ถามอะไรก็ตอบจาก DB (rule-based, no external AI).

    รองรับ:
    - สรุปคนไข้ HN/ชื่อ
    - ใครKt/Vไม่ถึง / Hbต่ำ / ขาดนัด
    - เตียงว่าง / วันนี้ / พรุ่งนี้
    - เปรียบเทียบ / สถิติ
    """
    import os, psycopg2, re
    from .group_assistant import answer as ga_answer, match as ga_match
    data = request.get_json(silent=True) or {}
    question = data.get("question", "").strip()
    if not question:
        return jsonify({"error": "กรุณาพิมพ์คำถาม"}), 400

    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503

    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        # Try group_assistant first (handles: เตียง, วันนี้, alert, esa, น้ำ, HN/name)
        reply = ga_answer(conn, question)

        # Extended queries not in group_assistant
        low = question.lower()
        extended = None

        if any(w in low for w in ("kt/v ไม่ถึง", "ktv ต่ำ", "adequacy", "ใครยัง")):
            with conn.cursor() as cur:
                cur.execute("""SELECT p.patient_name, p.hn, s.kt_v, s.session_date
                               FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                               WHERE s.status = 'completed' AND s.kt_v IS NOT NULL AND s.kt_v < 1.2
                               AND s.session_date >= CURRENT_DATE - INTERVAL '30 days'
                               ORDER BY s.kt_v ASC LIMIT 15""")
                rows = cur.fetchall()
            if rows:
                extended = f"🧮 Kt/V < 1.2 (30 วัน) — {len(rows)} คน:\n" + \
                    "\n".join(f"• {r[0]} (HN {r[1]}) Kt/V={float(r[2]):.2f} ({r[3].strftime('%d/%m')})" for r in rows)
            else:
                extended = "✅ ทุกคน Kt/V ≥ 1.2 ใน 30 วันที่ผ่านมา"

        elif any(w in low for w in ("hb ต่ำ", "ซีด", "anemia", "โลหิตจาง")):
            with conn.cursor() as cur:
                cur.execute("""SELECT p.patient_name, p.hn, l.hb, l.lab_date
                               FROM hd_labs l JOIN hd_patient_mapping p ON p.id = l.patient_id
                               WHERE l.hb IS NOT NULL AND l.hb < 10
                               AND l.lab_date >= CURRENT_DATE - INTERVAL '60 days'
                               ORDER BY l.hb ASC LIMIT 15""")
                rows = cur.fetchall()
            if rows:
                extended = f"🩸 Hb < 10 (60 วัน) — {len(rows)} คน:\n" + \
                    "\n".join(f"• {r[0]} (HN {r[1]}) Hb={float(r[2]):.1f} ({r[3].strftime('%d/%m')})" for r in rows)
            else:
                extended = "✅ ทุกคน Hb ≥ 10 ใน 60 วันที่ผ่านมา"

        elif any(w in low for w in ("ขาดนัด", "ไม่มาฟอก", "no show", "miss")):
            with conn.cursor() as cur:
                cur.execute("""SELECT p.patient_name, p.hn, s.session_date
                               FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                               WHERE s.status = 'cancelled'
                               AND s.session_date >= CURRENT_DATE - INTERVAL '14 days'
                               ORDER BY s.session_date DESC LIMIT 15""")
                rows = cur.fetchall()
            if rows:
                extended = f"❌ ขาดนัด/ยกเลิก (14 วัน) — {len(rows)} รอบ:\n" + \
                    "\n".join(f"• {r[0]} (HN {r[1]}) วันที่ {r[2].strftime('%d/%m')}" for r in rows)
            else:
                extended = "✅ ไม่มีผู้ขาดนัดใน 14 วัน"

        elif any(w in low for w in ("สรุป", "สถิติ", "ภาพรวม", "overview", "summary")):
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM hd_patient_mapping WHERE is_active = TRUE")
                total = cur.fetchone()[0]
                cur.execute("SELECT COUNT(*) FROM hd_sessions WHERE session_date = CURRENT_DATE")
                today_sessions = cur.fetchone()[0]
                cur.execute("SELECT COUNT(*) FROM hd_sessions WHERE status = 'in_progress'")
                active = cur.fetchone()[0]
                cur.execute("""SELECT COUNT(*) FROM hd_clinical_alerts a
                               JOIN hd_sessions s ON s.id = a.session_id
                               WHERE a.acknowledged = FALSE AND s.session_date >= CURRENT_DATE - INTERVAL '1 day'""")
                alerts = cur.fetchone()[0]
            extended = f"📊 สรุประบบ HD\n• ผู้ป่วยทั้งหมด: {total} ราย\n• รอบวันนี้: {today_sessions} รอบ\n• กำลังฟอก: {active} เตียง\n• Alert รอตอบรับ: {alerts} รายการ"

        elif any(w in low for w in ("น้ำหนักเกิน", "idwg เกิน", "น้ำหนักขึ้นเกิน")):
            with conn.cursor() as cur:
                cur.execute("""SELECT p.patient_name, p.hn,
                                      s.pre_weight, p.dry_weight,
                                      ROUND(((s.pre_weight - p.dry_weight) / p.dry_weight * 100)::numeric, 1) as pct
                               FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                               WHERE s.status = 'completed' AND s.pre_weight IS NOT NULL AND p.dry_weight > 0
                                 AND s.session_date >= CURRENT_DATE - INTERVAL '7 days'
                                 AND ((s.pre_weight - p.dry_weight) / p.dry_weight * 100) > 5
                               ORDER BY pct DESC LIMIT 15""")
                rows = cur.fetchall()
            if rows:
                extended = f"⚖️ IDWG > 5% (7 วัน) — {len(rows)} คน:\n" + \
                    "\n".join(f"• {r[0]} (HN {r[1]}) {float(r[2]):.1f}/{float(r[3]):.1f} kg (+{r[4]}%)" for r in rows)
            else:
                extended = "✅ ไม่มีผู้ป่วย IDWG > 5% ใน 7 วัน"

        conn.close()

        if extended:
            reply = extended

        source = "rule-based (no external AI)"
        # 29 พ.ย. 2569 (รวมหน้าถาม AI): rule-based จนมุม → ใช้ "ถามชาร์ต" (SQL อ่านอย่างเดียวจากข้อมูลจริง, บันทึก log,
        # ทางเดียวกับ LINE @รักษ์ไต) ก่อน — เฉพาะเมื่อเปิดสวิตช์ ask_chart และผู้ถามเป็นแพทย์/แอดมิน; ปิดสวิตช์ = เส้นทางเดิมทุกประการ
        sql_used = None
        if (not extended) and isinstance(reply, str) and reply.startswith("ไม่พบ ") and (g.get("hd_role") in ("physician", "admin")):
            try:
                from . import ask_chart as _ac_u
                if _ac_u.is_enabled():
                    _conn2 = _w3_db()
                    if _conn2 is not None:
                        try:
                            _res = _ac_u.answer(_conn2, question, who=g.get("hd_username") or str(g.get("hd_user_id") or ""), channel="web")
                        finally:
                            _conn2.close()
                        if _res and not _res.get("error") and _res.get("text"):
                            reply = _res["text"]
                            sql_used = _res.get("sql")
                            source = "ask-chart (SQL on live data)"
            except Exception as _ace:  # noqa: BLE001
                logger.info("ai ask-chart path: %s", type(_ace).__name__)
        # 🤖 Claude fallback: rule-based จนมุม ("ไม่พบ ...") → Claude ตอบจาก snapshot จริง ไม่เดา
        if (not extended) and source == "rule-based (no external AI)" and isinstance(reply, str) and reply.startswith("ไม่พบ "):
            try:
                _ai_ans = _ai_fallback_claude(question)
                if _ai_ans:
                    reply = _ai_ans + "\n\n— 🤖 ตอบโดย Claude AI จากข้อมูลสรุปของระบบ · โปรดตรวจกับข้อมูลจริงก่อนใช้ตัดสินใจรักษา"
                    source = "claude-fallback"
            except Exception as _cf_e:
                logger.info("ai fallback failed: %s", type(_cf_e).__name__)

        log_action(user_id=g.get("hd_user_id"), action="ai.ask", resource_type="ai_assistant",
                   new_values={"q": question[:100], "source": source}, ip_address=request.remote_addr or "")

        return jsonify({"question": question, "answer": reply, "source": source, "sql": sql_used})
    except Exception as e:
        logger.error("ai ask error: %s", e)
        return jsonify({"error": str(e)}), 500


# ── ทีเด็ด #1: AI Clinical Narrator — เล่าเรื่องคนไข้ ──

@hd_bp.route("/patients/<hn>/narrator", methods=["GET"])
@require_role("physician", "nurse", "admin")
def patient_narrator(hn):
    """AI Clinical Narrator — สรุปสถานะคนไข้เป็น 'เรื่องเล่า' ภาษาไทย.

    ไม่ใช่แค่ตัวเลข — เขียนเป็นข้อความที่หมออ่านแล้วเข้าใจทันที 1 นาที
    เหมือนมีแพทย์ประจำบ้านสรุปให้ทุกเช้า

    Rule-based narrative generation (no external AI).
    """
    import os, psycopg2
    from datetime import timedelta
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        today = _thai_today()
        with conn.cursor() as cur:
            cur.execute("""SELECT id, patient_name, hn, dry_weight, vascular_access, schedule_days,
                                  esa_drug, esa_dose, date_of_birth, gender, allergies
                           FROM hd_patient_mapping WHERE hn = %s""", (hn,))
            p = cur.fetchone()
            if not p:
                conn.close()
                return jsonify({"error": "ไม่พบผู้ป่วย"}), 404
            pid, name, _, dw, va, sched, esa_drug, esa_dose, dob, gender, allergies = p
            age = None
            if dob:
                age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))

            # Collect data
            # Last 5 sessions
            cur.execute("""SELECT session_date, pre_weight, post_weight, actual_uf, kt_v,
                                  started_at, ended_at, hb_value
                           FROM hd_sessions WHERE patient_id = %s AND status = 'completed'
                           ORDER BY session_date DESC, id DESC LIMIT 5""", (pid,))
            sessions = cur.fetchall()

            # Latest labs
            cur.execute("""SELECT hb, hct, bun, creatinine, k, albumin, lab_date
                           FROM hd_labs WHERE patient_id = %s
                           ORDER BY lab_date DESC LIMIT 1""", (pid,))
            lab = cur.fetchone()

            # Unack alerts
            cur.execute("""SELECT COUNT(*) FROM hd_clinical_alerts a
                           JOIN hd_sessions s ON s.id = a.session_id
                           WHERE s.patient_id = %s AND a.acknowledged = FALSE""", (pid,))
            alert_count = cur.fetchone()[0]

            # ESA proposals pending
            cur.execute("""SELECT action, proposed_dose FROM hd_esa_proposals
                           WHERE patient_id = %s AND status = 'pending' LIMIT 1""", (pid,))
            esa_pending = cur.fetchone()

            # BP trend (last 5 sessions pre-HD)
            bp_list = []
            for s in sessions[:5]:
                cur.execute("""SELECT sbp, dbp FROM hd_vital_signs
                               WHERE session_id IN (SELECT id FROM hd_sessions WHERE patient_id = %s AND session_date = %s LIMIT 1)
                               AND phase = 'pre' AND sbp > 0 ORDER BY recorded_at LIMIT 1""",
                            (pid, s[0].isoformat() if s[0] else today.isoformat()))
                bp = cur.fetchone()
                if bp:
                    bp_list.append({"sbp": bp[0], "dbp": bp[1]})

        conn.close()

        # === Generate Narrative ===
        paras = []
        emoji_risk = "🟢"

        # Opening
        gender_th = "ผู้ป่วยหญิง" if gender == "F" else "ผู้ป่วยชาย" if gender == "M" else "ผู้ป่วย"
        opening = f"{gender_th} {name}"
        if age:
            opening += f" อายุ {age} ปี"
        if va:
            opening += f" เส้นฟอก {va}"
        if sched:
            opening += f" ฟอกวัน {sched}"
        paras.append(opening)

        # Sessions summary
        if sessions:
            n = len(sessions)
            last_date = sessions[0][0]
            days_ago = (today - last_date).days if last_date else None
            if days_ago is not None:
                if days_ago == 0:
                    paras.append(f"ฟอกครั้งล่าสุด: วันนี้")
                elif days_ago == 1:
                    paras.append(f"ฟอกครั้งล่าสุด: เมื่อวาน")
                elif days_ago > 7:
                    paras.append(f"⚠️ ฟอกครั้งล่าสุด {days_ago} วันก่อน — ห่างเกินไป")
                    emoji_risk = "🟡"
                else:
                    paras.append(f"ฟอกครั้งล่าสุด: {days_ago} วันก่อน")

            # Weight & UF
            weights = [float(s[1]) for s in sessions if s[1]]
            post_weights = [float(s[2]) for s in sessions if s[2]]
            if weights and dw:
                avg_pre = round(sum(weights)/len(weights), 1)
                avg_idwg = round(avg_pre - float(dw), 1)
                idwg_pct = round(avg_idwg / float(dw) * 100, 1)
                txt = f"น้ำหนักก่อนฟอกเฉลี่ย {avg_pre} kg (DW {dw} kg, IDWG เฉลี่ย {avg_idwg} kg = {idwg_pct}%)"
                if idwg_pct > 5:
                    txt += " — ⚠️ เกิน 5% ควรแนะนำควบคุมน้ำ/เกลือ"
                    emoji_risk = "🟡"
                elif idwg_pct > 3:
                    txt += " — อยู่ในเกณฑ์ที่ต้องเฝ้าระวัง"
                else:
                    txt += " — ✅ อยู่ในเกณฑ์ดี"
                paras.append(txt)

            # Kt/V
            ktvs = [float(s[4]) for s in sessions if s[4]]
            if ktvs:
                avg_ktv = round(sum(ktvs)/len(ktvs), 2)
                if avg_ktv >= 1.2:
                    paras.append(f"Kt/V เฉลี่ย {avg_ktv} — ✅ ประสิทธิภาพการฟอกเพียงพอ (เป้า ≥1.2)")
                else:
                    paras.append(f"Kt/V เฉลี่ย {avg_ktv} — ❌ ไม่ถึงเป้า 1.2 ควรพิจารณาเพิ่ม BFR หรือเวลาฟอก")
                    emoji_risk = "🔴"
        else:
            paras.append("ยังไม่มีประวัติฟอกในระบบ")

        # Lab interpretation
        if lab:
            hb, hct, bun, cr, k, alb, lab_date = lab
            lab_parts = []
            if hb is not None:
                hb = float(hb)
                if hb < 10:
                    lab_parts.append(f"Hb {hb:.1f} ⬇️ (ต่ำกว่าเป้า 10-12)")
                    emoji_risk = "🟡" if emoji_risk == "🟢" else emoji_risk
                elif hb > 13:
                    lab_parts.append(f"Hb {hb:.1f} ⬆️ (สูงเกิน — พิจารณาลด/งด ESA)")
                else:
                    lab_parts.append(f"Hb {hb:.1f} ✅")
            if k is not None:
                k = float(k)
                if k > 5.5:
                    lab_parts.append(f"K+ {k:.1f} ⬆️ (สูง — ระวังหัวใจเต้นผิดจังหวะ)")
                    emoji_risk = "🔴"
                elif k < 3.5:
                    lab_parts.append(f"K+ {k:.1f} ⬇️ (ต่ำ)")
                else:
                    lab_parts.append(f"K+ {k:.1f} ✅")
            if alb is not None:
                alb = float(alb)
                if alb < 3.5:
                    lab_parts.append(f"Albumin {alb:.1f} ⬇️ (ภาวะโภชนาการบกพร่อง)")
                else:
                    lab_parts.append(f"Albumin {alb:.1f} ✅")
            if lab_parts:
                days = (today - lab_date).days if lab_date else None
                prefix = f"ผลเลือดล่าสุด"
                if days is not None:
                    prefix += f" ({days} วันก่อน)"
                    if days > 30:
                        prefix += " ⚠️ เก่าเกิน 1 เดือน"
                paras.append(prefix + ": " + " · ".join(lab_parts))

        # BP
        if bp_list:
            avg_sbp = round(sum(b["sbp"] for b in bp_list) / len(bp_list))
            avg_dbp = round(sum(b["dbp"] for b in bp_list) / len(bp_list))
            bp_txt = f"BP ก่อนฟอกเฉลี่ย {avg_sbp}/{avg_dbp} mmHg"
            if avg_sbp > 160:
                bp_txt += " — ⚠️ ความดันสูง ควรทบทวนยาลดความดัน"
            elif avg_sbp < 100:
                bp_txt += " — ⚠️ ความดันต่ำ ระวัง IDH"
            else:
                bp_txt += " — อยู่ในเกณฑ์"
            paras.append(bp_txt)

        # ESA
        if esa_drug:
            esa_txt = f"ยา ESA: {esa_drug} {esa_dose or ''}"
            if esa_pending:
                act = {"increase": "เพิ่มขนาด", "decrease": "ลดขนาด", "hold": "งดชั่วคราว", "resume": "กลับมาให้"}.get(esa_pending[0], esa_pending[0])
                esa_txt += f" — 💊 รออนุมัติ: {act} {esa_pending[1] or ''}"
            paras.append(esa_txt)

        # Allergies
        if allergies:
            paras.append(f"⚠️ แพ้: {allergies}")

        # Alerts
        if alert_count > 0:
            paras.append(f"🚨 มี {alert_count} alert ที่ยังไม่ได้ตอบรับ")
            emoji_risk = "🔴" if alert_count >= 3 else ("🟡" if emoji_risk == "🟢" else emoji_risk)

        # Closing recommendation
        if emoji_risk == "🔴":
            paras.append("\n📌 สรุป: ต้องเฝ้าระวังใกล้ชิด — มีประเด็นที่ต้องแก้ไข")
        elif emoji_risk == "🟡":
            paras.append("\n📌 สรุป: มีบางจุดที่ต้องติดตาม แต่ภาพรวมยังไม่วิกฤต")
        else:
            paras.append("\n📌 สรุป: สถานะดี ฟอกสม่ำเสมอ ค่าแล็บอยู่ในเกณฑ์")

        narrative = "\n\n".join(paras)

        return jsonify({
            "hn": hn, "name": name,
            "risk_emoji": emoji_risk,
            "narrative": narrative,
            "generated_at": _thai_now().strftime("%d/%m/%Y %H:%M"),
            "disclaimer": "สร้างจากข้อมูลในระบบ — ไม่ใช่การวินิจฉัย",
        })
    except Exception as e:
        logger.error("narrator error: %s", e)
        return jsonify({"error": str(e)}), 500


# ── ทีเด็ด #2: Live Clinic Pulse — ชีพจรคลินิก real-time ──

@hd_bp.route("/clinic-pulse", methods=["GET"])
@require_role("physician", "nurse", "admin")
def clinic_pulse():
    """Live Clinic Pulse — สถานะทุกอย่างในคลินิกแบบ real-time snapshot."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    today = _thai_today()
    now = _thai_now()
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        pulse = {"timestamp": now.strftime("%H:%M:%S"), "date": today.isoformat()}
        with conn.cursor() as cur:
            # Active beds
            cur.execute("""SELECT s.bed_number, p.patient_name, p.hn, s.started_at, s.uf_goal, s.actual_uf,
                                  s.id as session_id
                           FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                           WHERE s.status = 'in_progress' ORDER BY s.bed_number""")
            active_beds = []
            critical_beds = []
            for r in cur.fetchall():
                bed = {"bed": r[0], "name": r[1], "hn": r[2], "session_id": r[6]}
                # Elapsed time
                if r[3]:
                    mins = (now.replace(tzinfo=None) - r[3].replace(tzinfo=None)).total_seconds() / 60
                    bed["elapsed_min"] = int(mins)
                    bed["elapsed"] = f"{int(mins//60)}:{int(mins%60):02d}"
                # UF progress
                bed["uf_goal"] = r[4]
                bed["uf_removed"] = r[5] or 0
                if r[4] and r[4] > 0:
                    bed["uf_pct"] = round((r[5] or 0) / r[4] * 100)
                # Latest BP
                cur.execute("""SELECT sbp, dbp, heart_rate, recorded_at
                               FROM hd_vital_signs WHERE session_id = %s AND sbp > 0
                               ORDER BY recorded_at DESC LIMIT 1""", (r[6],))
                bp = cur.fetchone()
                if bp:
                    bed["sbp"] = bp[0]
                    bed["dbp"] = bp[1]
                    bed["hr"] = bp[2]
                    bp_age = (now.replace(tzinfo=None) - bp[3].replace(tzinfo=None)).total_seconds() / 60 if bp[3] else 999
                    bed["bp_age_min"] = int(bp_age)
                    # Critical detection
                    if bp[0] < 90:
                        bed["critical"] = "🔴 SBP < 90"
                        critical_beds.append(bed)
                    elif bp[0] < 100:
                        bed["warning"] = "🟠 SBP < 100"
                    if bp_age > 45:
                        bed["stale_bp"] = True  # BP ไม่ได้วัดเกิน 45 นาที

                active_beds.append(bed)

            pulse["active_beds"] = active_beds
            pulse["active_count"] = len(active_beds)
            pulse["critical_beds"] = critical_beds
            pulse["critical_count"] = len(critical_beds)

            # Stale BP (ไม่ได้วัดเกิน 30 นาที)
            pulse["stale_bp_count"] = sum(1 for b in active_beds if b.get("stale_bp"))

            # Today stats
            cur.execute("""SELECT
                COUNT(*) FILTER (WHERE status = 'completed'),
                COUNT(*) FILTER (WHERE status = 'scheduled'),
                COUNT(*) FILTER (WHERE status = 'cancelled')
                FROM hd_sessions WHERE session_date = %s""", (today.isoformat(),))
            st = cur.fetchone()
            pulse["today"] = {"completed": st[0], "scheduled": st[1], "cancelled": st[2]}

            # Unack alerts
            cur.execute("""SELECT COUNT(*), COUNT(*) FILTER (WHERE a.severity::text = 'critical')
                           FROM hd_clinical_alerts a JOIN hd_sessions s ON s.id = a.session_id
                           WHERE s.session_date = %s AND a.acknowledged = FALSE""", (today.isoformat(),))
            al = cur.fetchone()
            pulse["alerts"] = {"unack": al[0], "critical_unack": al[1]}

            # Overall health score
            score = 100
            if len(critical_beds) > 0:
                score -= 30 * len(critical_beds)
            if pulse["stale_bp_count"] > 0:
                score -= 10 * pulse["stale_bp_count"]
            if al[1] > 0:
                score -= 20
            pulse["health_score"] = max(0, min(100, score))
            pulse["health_level"] = "critical" if score < 40 else ("warning" if score < 70 else "healthy")

        conn.close()
        return jsonify(pulse)
    except Exception as e:
        logger.error("clinic pulse error: %s", e)
        return jsonify({"error": str(e)}), 500


# ── Medication Reconciliation ─────────────────────────────

@hd_bp.route("/patients/<hn>/med-check", methods=["GET"])
@require_role("physician", "nurse", "admin")
def patient_med_check(hn):
    """ตรวจยาคนไข้ไตเทียม — ยาที่ต้องปรับ/ห้าม/ระวัง."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT id, patient_name, vascular_access FROM hd_patient_mapping WHERE hn = %s", (hn,))
            p = cur.fetchone()
            if not p:
                conn.close()
                return jsonify({"error": "ไม่พบผู้ป่วย"}), 404
            pid, name = p[0], p[1]

            # Get latest lab values
            cur.execute("""SELECT k, creatinine, bun, hb, albumin
                           FROM hd_labs WHERE patient_id = %s
                           ORDER BY lab_date DESC LIMIT 1""", (pid,))
            lab = cur.fetchone()
            k_val = float(lab[0]) if lab and lab[0] else None
            cr_val = float(lab[1]) if lab and lab[1] else None

            # Get prescriptions/medications from notes
            cur.execute("""SELECT notes FROM hd_sessions WHERE patient_id = %s
                           AND notes IS NOT NULL AND notes != ''
                           ORDER BY session_date DESC LIMIT 5""", (pid,))
            notes = [r[0] for r in cur.fetchall()]

            # Get ESA info
            cur.execute("""SELECT esa_drug_given, esa_dose_given FROM hd_sessions
                           WHERE patient_id = %s AND esa_given = TRUE
                           ORDER BY session_date DESC LIMIT 1""", (pid,))
            esa = cur.fetchone()

            # Heparin info
            cur.execute("""SELECT protocol, loading_dose, maintenance_dose
                           FROM hd_anticoagulation a JOIN hd_sessions s ON s.id = a.session_id
                           WHERE s.patient_id = %s ORDER BY a.recorded_at DESC LIMIT 1""", (pid,))
            hep = cur.fetchone()

        conn.close()

        # HD-specific medication alerts (rule-based)
        alerts = []

        # 1. K+ related
        if k_val:
            if k_val > 6.0:
                alerts.append({"level": "danger", "icon": "🔴", "drug": "Potassium",
                    "message": f"K+ = {k_val} mEq/L (สูงมาก)",
                    "action": "ห้าม KCl supplement, ระวัง ACEi/ARB/Spironolactone, แนะนำ Kayexalate"})
            elif k_val > 5.5:
                alerts.append({"level": "warning", "icon": "🟠", "drug": "Potassium",
                    "message": f"K+ = {k_val} mEq/L (สูง)",
                    "action": "ทบทวนยาที่เพิ่ม K+: ACEi, ARB, Spironolactone, NSAIDs"})

        # 2. ESA check
        if esa:
            alerts.append({"level": "info", "icon": "💉", "drug": f"ESA ({esa[0] or 'EPO'})",
                "message": f"Dose: {esa[1] or '-'}",
                "action": "ให้หลังฟอก (ไม่ถูกดึงออก) · ตรวจ Hb ทุก 2-4 สัปดาห์"})

        # 3. Heparin check
        if hep:
            proto = hep[0] or "Heparin"
            alerts.append({"level": "info", "icon": "💊", "drug": proto,
                "message": f"Loading {hep[1] or '-'} / Maint {hep[2] or '-'}",
                "action": "หยุด Heparin 30 นาทีก่อนถอดเข็ม" + (" · ระวัง HIT" if "heparin" in proto.lower() else "")})

        # 4. Dialysis-specific drug warnings
        hd_drug_rules = [
            {"drug": "NSAIDs (Ibuprofen, Diclofenac, Naproxen)", "level": "danger", "icon": "🔴",
             "message": "ห้ามใช้ในคนไข้ไตเทียม", "action": "เปลี่ยนเป็น Paracetamol · NSAIDs ทำไตเสื่อมเพิ่ม + เลือดออก GI"},
            {"drug": "Metformin", "level": "danger", "icon": "🔴",
             "message": "ห้ามใช้ใน GFR <30 / ไตเทียม", "action": "เสี่ยง Lactic acidosis · ถูกดึงออกบางส่วนตอนฟอก"},
            {"drug": "Gabapentin / Pregabalin", "level": "warning", "icon": "🟠",
             "message": "ต้องลดขนาด 50-75%", "action": "ให้หลังฟอก (ถูกดึงออก) · Gabapentin 100-300mg หลังฟอก"},
            {"drug": "Vancomycin", "level": "warning", "icon": "🟠",
             "message": "ให้ระหว่างฟอกชั่วโมงสุดท้าย", "action": "ไม่ต้อง dose ทุกวัน · ตรวจ trough level ก่อนฟอกครั้งต่อไป"},
            {"drug": "Gentamicin / Amikacin", "level": "warning", "icon": "🟠",
             "message": "ให้หลังฟอก · ลดขนาด", "action": "ตรวจ level · ถูกดึงออกตอนฟอก"},
            {"drug": "Enoxaparin (LMWH)", "level": "warning", "icon": "🟠",
             "message": "ห้ามใช้ใน CrCl <30", "action": "ใช้ Unfractionated Heparin แทน · LMWH สะสมในไตวาย"},
            {"drug": "Spironolactone", "level": "warning", "icon": "🟠",
             "message": "ระวัง Hyperkalemia", "action": "ตรวจ K+ ทุกสัปดาห์ · หยุดถ้า K+ >5.5"},
            {"drug": "ACEi / ARB", "level": "info", "icon": "🟡",
             "message": "ใช้ได้แต่ระวัง K+ + ความดันตก", "action": "ไม่ให้ก่อนฟอก (เสี่ยง IDH) · ตรวจ K+ สม่ำเสมอ"},
            {"drug": "Phosphate Binders (CaCO3, Sevelamer)", "level": "info", "icon": "💊",
             "message": "ให้พร้อมอาหาร", "action": "CaCO3: ระวัง Ca สูง ถ้าใช้ Calcitriol ด้วย"},
            {"drug": "Calcitriol / Alfacalcidol", "level": "info", "icon": "💊",
             "message": "Vitamin D active form", "action": "ตรวจ Ca, PO4, iPTH ทุก 1-3 เดือน"},
        ]
        alerts.extend(hd_drug_rules)

        return jsonify({
            "hn": hn, "name": name,
            "lab": {"k": k_val, "cr": cr_val, "hb": float(lab[3]) if lab and lab[3] else None} if lab else None,
            "alerts": alerts,
            "total_alerts": len(alerts),
            "danger_count": sum(1 for a in alerts if a["level"] == "danger"),
            "warning_count": sum(1 for a in alerts if a["level"] == "warning"),
        })
    except Exception as e:
        logger.error("med-check error: %s", e)
        return jsonify({"error": str(e)}), 500


# ── Upgrade #4: AI Drug Advisor — ครบทุกยาไต ─────────────

@hd_bp.route("/patients/<hn>/drug-advisor", methods=["GET"])
@require_role("physician", "nurse", "admin")
def patient_drug_advisor(hn):
    """AI Drug Advisor — วิเคราะห์ยาครบทุกตัวสำหรับคนไข้ไตเทียม.

    ใช้ lab จริง (Hb, Ferritin, TSAT, iPTH, PO4, Ca, K+, Alb) + prescription
    → แนะนำ: ESA, IV Iron, Phosphate binder, Calcitriol, Anti-HT, Anti-K+
    """
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT id, patient_name FROM hd_patient_mapping WHERE hn = %s", (hn,))
            p = cur.fetchone()
            if not p:
                conn.close()
                return jsonify({"error": "ไม่พบผู้ป่วย"}), 404
            pid, name = p

            # Latest labs
            cur.execute("""SELECT hb, hct, k, phos, ca, albumin,
                                  ferritin, tsat, pth, lab_date
                           FROM hd_labs WHERE patient_id = %s
                           ORDER BY lab_date DESC LIMIT 1""", (pid,))
            lab = cur.fetchone()

            # ESA info
            cur.execute("""SELECT esa_drug_given, esa_dose_given FROM hd_sessions
                           WHERE patient_id = %s AND esa_given = TRUE
                           ORDER BY session_date DESC LIMIT 1""", (pid,))
            esa = cur.fetchone()

        conn.close()

        advisories = []
        if not lab:
            return jsonify({"hn": hn, "name": name, "advisories": [
                {"category": "info", "icon": "ℹ️", "drug": "Lab", "message": "ยังไม่มีผลเลือด — ต้องมี lab ก่อนแนะนำยา"}
            ]})

        hb = float(lab[0]) if lab[0] else None
        k = float(lab[2]) if lab[2] else None
        po4 = float(lab[3]) if lab[3] else None
        ca = float(lab[4]) if lab[4] else None
        alb = float(lab[5]) if lab[5] else None
        ferritin = float(lab[6]) if lab[6] else None
        tsat = float(lab[7]) if lab[7] else None
        pth = float(lab[8]) if lab[8] else None
        lab_date = lab[9]
        lab_age = (_thai_today() - lab_date).days if lab_date else None

        # === 1. ESA (EPO/Darbepoetin) ===
        if hb is not None:
            if hb < 10:
                dose_txt = "เริ่ม/เพิ่ม ESA"
                if esa:
                    advisories.append({"category": "esa", "icon": "💉", "drug": f"ESA ({esa[0] or 'EPO'})",
                        "current": f"Dose {esa[1] or '-'}", "lab": f"Hb {hb:.1f}",
                        "advice": "⬆️ เพิ่มขนาด 25% (Hb ต่ำกว่าเป้า 10-12)",
                        "target": "Hb 10-12 g/dL", "priority": "high"})
                else:
                    advisories.append({"category": "esa", "icon": "💉", "drug": "ESA",
                        "advice": "🆕 เริ่มให้ ESA — Hb ต่ำ ({:.1f})".format(hb),
                        "target": "Hb 10-12 g/dL", "priority": "high"})
            elif hb > 13:
                advisories.append({"category": "esa", "icon": "💉", "drug": "ESA",
                    "lab": f"Hb {hb:.1f}", "advice": "⏸ งด ESA ชั่วคราว (Hb > 13)",
                    "target": "กลับมาให้เมื่อ Hb < 11", "priority": "high"})
            elif hb >= 10:
                advisories.append({"category": "esa", "icon": "💉", "drug": "ESA",
                    "lab": f"Hb {hb:.1f}", "advice": "✅ Hb ในเป้า — คงขนาด ESA เดิม",
                    "priority": "low"})

        # === 2. IV Iron ===
        if ferritin is not None or tsat is not None:
            iron_needed = False
            reason = []
            if ferritin is not None and ferritin < 200:
                iron_needed = True
                reason.append(f"Ferritin {ferritin:.0f} (ต่ำ <200)")
            if tsat is not None and tsat < 20:
                iron_needed = True
                reason.append(f"TSAT {tsat:.0f}% (ต่ำ <20%)")
            if iron_needed:
                advisories.append({"category": "iron", "icon": "🩸", "drug": "IV Iron (Ferric carboxymaltose / Iron sucrose)",
                    "lab": " · ".join(reason),
                    "advice": "💊 ให้ IV Iron — KDIGO: Ferritin 200-500, TSAT 20-30%",
                    "dosing": "Iron sucrose 100mg IV ระหว่างฟอกชั่วโมงสุดท้าย × 10 ครั้ง หรือ Ferinject 500-1000mg",
                    "priority": "high"})
            elif ferritin and ferritin > 800:
                advisories.append({"category": "iron", "icon": "🩸", "drug": "IV Iron",
                    "lab": f"Ferritin {ferritin:.0f}",
                    "advice": "⏸ งด IV Iron — Ferritin สูง >800 (เสี่ยง Iron overload)",
                    "priority": "medium"})
            else:
                advisories.append({"category": "iron", "icon": "🩸", "drug": "IV Iron",
                    "lab": f"Ferritin {ferritin or '-'} · TSAT {tsat or '-'}%",
                    "advice": "✅ เหล็กเพียงพอ — ตรวจซ้ำ 3 เดือน",
                    "priority": "low"})

        # === 3. Phosphate Binder ===
        if po4 is not None:
            if po4 > 5.5:
                advisories.append({"category": "phosphate", "icon": "💊", "drug": "Phosphate Binder",
                    "lab": f"PO4 {po4:.1f} mg/dL (สูง)",
                    "advice": "⬆️ เพิ่ม/เริ่ม Phosphate binder — กินพร้อมอาหารทุกมื้อ",
                    "options": "CaCO3 500-1000mg หรือ Sevelamer 800mg ก่อนอาหาร" + (" · ⚠️ ระวัง Ca สูงถ้าใช้ CaCO3 + Calcitriol" if ca and ca > 10 else ""),
                    "target": "PO4 3.5-5.5 mg/dL", "priority": "high"})
            elif po4 < 3.5:
                advisories.append({"category": "phosphate", "icon": "💊", "drug": "Phosphate Binder",
                    "lab": f"PO4 {po4:.1f}", "advice": "⬇️ ลด/หยุด Phosphate binder — PO4 ต่ำ",
                    "priority": "medium"})
            else:
                advisories.append({"category": "phosphate", "icon": "💊", "drug": "Phosphate",
                    "lab": f"PO4 {po4:.1f}", "advice": "✅ PO4 ในเป้า",
                    "priority": "low"})

        # === 4. Calcitriol / Vitamin D ===
        if pth is not None:
            if pth > 600:
                advisories.append({"category": "vitd", "icon": "☀️", "drug": "Calcitriol",
                    "lab": f"iPTH {pth:.0f} pg/mL (สูงมาก)",
                    "advice": "⬆️ เพิ่ม Calcitriol 0.25-0.5 mcg/วัน หรือหลังฟอก",
                    "target": "iPTH 150-600 pg/mL (KDIGO)" + (f" · ⚠️ Ca {ca:.1f} สูง — ใช้ Cinacalcet แทน" if ca and ca > 10.2 else ""),
                    "priority": "high"})
            elif pth > 300:
                advisories.append({"category": "vitd", "icon": "☀️", "drug": "Calcitriol",
                    "lab": f"iPTH {pth:.0f}", "advice": "คงขนาด Calcitriol — iPTH อยู่ในเกณฑ์สูง",
                    "priority": "medium"})
            elif pth < 150:
                advisories.append({"category": "vitd", "icon": "☀️", "drug": "Calcitriol",
                    "lab": f"iPTH {pth:.0f}", "advice": "⬇️ ลด/หยุด Calcitriol — iPTH ต่ำ (เสี่ยง Adynamic bone)",
                    "priority": "medium"})

        # === 5. Potassium Management ===
        if k is not None:
            if k > 6.0:
                advisories.append({"category": "potassium", "icon": "⚡", "drug": "K+ Management",
                    "lab": f"K+ {k:.1f} mEq/L (อันตราย!)",
                    "advice": "🚨 K+ สูงมาก — Kayexalate 15-30g + ตรวจ ECG + ฟอก urgent",
                    "priority": "critical"})
            elif k > 5.5:
                advisories.append({"category": "potassium", "icon": "⚡", "drug": "K+ Management",
                    "lab": f"K+ {k:.1f}", "advice": "⬆️ Kayexalate + ทบทวนยาที่เพิ่ม K+ (ACEi/ARB/Spironolactone)",
                    "priority": "high"})

        # === 6. Albumin / Nutrition ===
        if alb is not None and alb < 3.5:
            advisories.append({"category": "nutrition", "icon": "🥩", "drug": "Nutrition",
                "lab": f"Albumin {alb:.1f} g/dL (ต่ำ)",
                "advice": "แนะนำเพิ่มโปรตีน 1.0-1.2 g/kg/วัน · พิจารณา Oral supplement",
                "priority": "medium"})

        # Lab age warning
        if lab_age and lab_age > 30:
            advisories.append({"category": "info", "icon": "⏰", "drug": "Lab",
                "advice": f"ผลเลือดเก่า {lab_age} วัน — ควรตรวจซ้ำเพื่อปรับยาให้แม่นยำ",
                "priority": "medium"})

        # Sort by priority
        pri_order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
        advisories.sort(key=lambda a: pri_order.get(a.get("priority", "low"), 9))

        return jsonify({
            "hn": hn, "name": name,
            "advisories": advisories,
            "lab_summary": {
                "hb": hb, "ferritin": ferritin, "tsat": tsat, "pth": pth,
                "po4": po4, "ca": ca, "k": k, "alb": alb,
                "date": lab_date.isoformat() if lab_date else None, "age_days": lab_age,
            },
            "total": len(advisories),
            "critical_count": sum(1 for a in advisories if a.get("priority") == "critical"),
            "high_count": sum(1 for a in advisories if a.get("priority") == "high"),
        })
    except Exception as e:
        logger.error("drug-advisor error: %s", e)
        return jsonify({"error": str(e)}), 500


# ── Patient Trend Dashboard ───────────────────────────────

@hd_bp.route("/patients/<hn>/trends", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def patient_trends(hn):
    """6-month trend data: Hb, Kt/V, weight, BP, UF for charts."""
    import os, psycopg2
    from datetime import timedelta
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    months = min(int(request.args.get("months", 6) or 6), 24)
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s", (hn,))
            row = cur.fetchone()
            if not row:
                conn.close()
                return jsonify({"error": "patient not found"}), 404
            pid = row[0]
            cutoff = (_thai_today() - timedelta(days=months * 30)).isoformat()

            # Sessions: weight, UF, Kt/V, BP
            cur.execute("""SELECT session_date, pre_weight, post_weight, uf_goal, actual_uf,
                                  kt_v, urr
                           FROM hd_sessions WHERE patient_id = %s AND session_date >= %s
                           ORDER BY session_date, id""", (pid, cutoff))
            sessions = []
            for r in cur.fetchall():
                sessions.append({
                    "date": r[0].isoformat() if r[0] else None,
                    "pre_weight": float(r[1]) if r[1] else None,
                    "post_weight": float(r[2]) if r[2] else None,
                    "uf_goal": r[3], "actual_uf": r[4],
                    "kt_v": float(r[5]) if r[5] else None,
                    "urr": float(r[6]) if r[6] else None,
                })

            # BP trends from vital signs (pre-HD)
            cur.execute("""SELECT v.recorded_at::date, v.sbp, v.dbp, v.heart_rate
                           FROM hd_vital_signs v
                           JOIN hd_sessions s ON s.id = v.session_id
                           WHERE s.patient_id = %s AND v.phase = 'pre'
                             AND v.recorded_at::date >= %s
                           ORDER BY v.recorded_at""", (pid, cutoff))
            bp_data = [{"date": r[0].isoformat(), "sbp": r[1], "dbp": r[2], "hr": r[3]}
                       for r in cur.fetchall()]

            # Lab trends: Hb, Hct, BUN, Cr, K, Albumin
            cur.execute("""SELECT lab_date, hb, hct, bun, creatinine, k, albumin
                           FROM hd_labs WHERE patient_id = %s AND lab_date >= %s
                           ORDER BY lab_date""", (pid, cutoff))
            labs = [{"date": r[0].isoformat() if r[0] else None,
                     "hb": float(r[1]) if r[1] else None,
                     "hct": float(r[2]) if r[2] else None,
                     "bun": float(r[3]) if r[3] else None,
                     "cr": float(r[4]) if r[4] else None,
                     "k": float(r[5]) if r[5] else None,
                     "alb": float(r[6]) if r[6] else None}
                    for r in cur.fetchall()]

            # ESA history
            cur.execute("""SELECT s.session_date, s.esa_drug_given, s.esa_dose_given
                           FROM hd_sessions s
                           WHERE s.patient_id = %s AND s.session_date >= %s
                             AND s.esa_given = TRUE
                           ORDER BY s.session_date""", (pid, cutoff))
            esa = [{"date": r[0].isoformat() if r[0] else None,
                    "drug": r[1], "dose": r[2]}
                   for r in cur.fetchall()]

        conn.close()
        return jsonify({
            "hn": hn, "months": months,
            "sessions": sessions, "bp": bp_data,
            "labs": labs, "esa": esa,
        })
    except Exception as e:
        logger.error("patient trends error: %s", e)
        return jsonify({"error": str(e)}), 500


# ── Shift Handover ────────────────────────────────────────

@hd_bp.route("/handover", methods=["GET"])
@require_role("physician", "nurse", "admin")
def handover_summary():
    """สรุปส่งต่อเวร — ข้อมูลทุกเตียง + alerts."""
    import os
    from .shift_handover import generate_handover_summary
    shift = request.args.get("shift", "morning")
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    result = generate_handover_summary(db_url, shift)
    return jsonify(result)


@hd_bp.route("/handover/push", methods=["POST"])
@require_role("physician", "nurse", "admin")
def handover_push():
    """ส่งสรุปส่งต่อเวรผ่าน LINE."""
    import os
    from .shift_handover import generate_handover_summary
    data = request.get_json(silent=True) or {}
    shift = data.get("shift", "morning")
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    # 4 ธ.ค. 2569 (ข้อ 9 · ⚙️ handover_resend_confirm): เวรนี้ส่งแล้ว (อัตโนมัติ/กดเอง) → ให้ยืนยันก่อนส่งซ้ำ
    from . import ops_digest as _od
    try:
        if _od.handover_confirm_on(get_setting_value) and not data.get("force"):
            prev = _od.handover_sent(_get_setting_raw("handover_last_push", ""), _thai_today(), str(shift))
            if prev:
                return jsonify({"needs_confirm": True, "already": prev, "line_sent": False})
    except Exception as _e:  # noqa: BLE001
        logger.info("handover confirm: %s", type(_e).__name__)
    result = generate_handover_summary(db_url, shift)
    msg = result.get("line_message", "")
    if msg:
        r = push_nurse_group(msg)
        # 4 ธ.ค. 2569: push_nurse_group คืน {"sent": …} — เดิมอ่านคีย์ "ok" จึงขึ้น "ส่งไม่สำเร็จ" ทุกครั้งแม้ส่งถึง (ทำให้กดซ้ำ)
        result["line_sent"] = bool(r.get("sent", r.get("ok", False))) if isinstance(r, dict) else bool(r)
        if result["line_sent"]:
            _handover_mark_sent(shift, g.get("hd_username") or "พยาบาล")
    return jsonify(result)


def _handover_mark_sent(shift, by, day=None):
    """จำว่าสรุปเวรนี้ส่งเข้ากลุ่มแล้ว (ใช้ถามยืนยันก่อนส่งซ้ำ) — ล้มได้ไม่กระทบการส่ง"""
    try:
        from . import ops_digest as _od
        _set_setting("handover_last_push", _od.handover_record(_get_setting_raw("handover_last_push", ""), day or _thai_today(), str(shift), by))
    except Exception as _e:  # noqa: BLE001
        logger.info("handover mark sent: %s", type(_e).__name__)


# ── KPI Dashboard ─────────────────────────────────────────

@hd_bp.route("/kpi", methods=["GET"])
@require_role("physician", "admin", "auditor")
def hd_kpi():
    """HD KPI Dashboard API."""
    import os
    from .kpi_engine import KpiEngine

    period = request.args.get("period", "monthly")
    days = {"weekly": 7, "monthly": 30, "quarterly": 90}.get(period, 30)

    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    registry = current_app.config.get("MASTER_REGISTRY")
    engine = KpiEngine(master_registry=registry, db_url=db_url)
    report = engine.generate_report(period=period, days=days)

    log_action(user_id=g.get("hd_user_id"), action="kpi.view",
               resource_type="kpi", ip_address=request.remote_addr or "")

    return jsonify(report.to_dict())


# ── Monthly Report ────────────────────────────────────────

@hd_bp.route("/report/monthly", methods=["GET"])
@require_role("physician", "admin")
def hd_monthly_report():
    """Redirect to monthly-summary (F8) — consolidated endpoint."""
    return redirect(url_for("hd.monthly_summary_report",
                            month=request.args.get("month", ""),
                            year=request.args.get("year", "")))


# ── BI Reports ────────────────────────────────────────────

@hd_bp.route("/report/ha", methods=["GET"])
@require_role("physician", "admin")
def hd_ha_report():
    """Redirect to quality-indicators (F13) — consolidated endpoint."""
    return redirect(url_for("hd.quality_indicators_report",
                            month=request.args.get("month", ""),
                            year=request.args.get("year", "")))


@hd_bp.route("/report/trt", methods=["GET"])
@require_role("physician", "admin")
def hd_trt_report():
    """TRT Registry export (anonymized)."""
    import os
    from .bi_reporting import BiReportEngine

    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    registry = current_app.config.get("MASTER_REGISTRY")
    engine = BiReportEngine(master_registry=registry, db_url=db_url)
    records = engine.generate_trt_records()

    log_action(user_id=g.get("hd_user_id"), action="report.trt",
               resource_type="report", ip_address=request.remote_addr or "")
    return jsonify({"records": records, "total": len(records), "format": "TRT_Registry"})


@hd_bp.route("/export/patients", methods=["GET"])
@require_role("physician", "admin")
def hd_export_patients():
    """Export patient list as JSON (for Excel/CSV conversion)."""
    import os
    from .bi_reporting import BiReportEngine

    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    registry = current_app.config.get("MASTER_REGISTRY")
    engine = BiReportEngine(master_registry=registry, db_url=db_url)
    rows = engine.export_patient_list_json()

    log_action(user_id=g.get("hd_user_id"), action="export.patients",
               resource_type="export", ip_address=request.remote_addr or "")
    return jsonify({"patients": rows, "total": len(rows)})


# ── HIS Integration Webhook ──────────────────────────────

@hd_bp.route("/his/webhook", methods=["POST"])
def his_webhook():
    """Receive data push from Hospital HIS (FHIR R4)."""
    import os
    from .his_adapter import HisConfig, handle_his_webhook

    config = HisConfig.from_env()
    if not config.enabled:
        return jsonify({"error": "HIS integration disabled"}), 503

    # Verify webhook source (API key in header)
    api_key = request.headers.get("X-HIS-API-Key", "")
    if api_key != config.api_key:
        return jsonify({"error": "Unauthorized"}), 401

    payload = request.get_json(silent=True)
    if not payload:
        return jsonify({"error": "Empty payload"}), 400

    result = handle_his_webhook(payload, request.remote_addr or "")
    return jsonify(result)


@hd_bp.route("/his/status", methods=["GET"])
@require_role("admin")
def his_status():
    """Check HIS integration status."""
    from .his_adapter import HisAdapter
    adapter = HisAdapter()
    return jsonify(adapter.status)


# ── Audit ─────────────────────────────────────────────────

@hd_bp.route("/audit", methods=["GET"])
@require_role("admin", "auditor")
def list_audit_logs():
    """Query audit trail."""
    from .audit import query_audit_log
    logs = query_audit_log(
        user_id=request.args.get("user_id", type=int),
        action=request.args.get("action"),
        limit=request.args.get("limit", 50, type=int),
    )
    return jsonify({"logs": logs, "total": len(logs)})


# ── Settings (runtime configuration via DB) ──────────────

@hd_bp.route("/settings", methods=["GET"])
@require_role("physician", "admin")
def get_settings():
    """Get all HD settings from database."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"settings": {}})
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""
                SELECT key, value, description, updated_at
                FROM hd_settings ORDER BY key
            """)
            settings = {}
            for r in cur.fetchall():
                settings[r[0]] = {
                    "value": r[1], "description": r[2],
                    "updated_at": r[3].isoformat() if r[3] else None,
                }
        conn.close()
        if "drive_refresh_token" in settings:   # secret — never return it to the page
            settings["drive_refresh_token"]["value"] = "••••••••" if settings["drive_refresh_token"]["value"] else ""
        # Merge with ENV fallbacks
        env_alert = os.environ.get("HD_ALERT_RECIPIENTS", "")
        if "alert_recipients" not in settings and env_alert:
            settings["alert_recipients"] = {
                "value": env_alert, "description": "จาก ENV",
                "updated_at": None,
            }
        return jsonify({"settings": settings})
    except Exception as e:
        logger.error("get_settings error: %s", e)
        return jsonify({"settings": {}, "error": str(e)})


@hd_bp.route("/settings/test-line", methods=["POST"])
@require_role("physician", "admin")
def test_line_push():
    """Send a test LINE push to the alert recipients so the physician can
    verify the whole chain (token → Messaging API → userId) without entering
    a vital on a real patient."""
    import os
    from flask import current_app
    push_fn = current_app.config.get("LINE_PUSH_FN")
    ids = get_setting_value("alert_recipients", "") or get_setting_value("physician_line_id", "")
    recipients = [r.strip() for r in ids.split(",") if r.strip()]
    checks = {
        "push_fn": bool(push_fn),
        "channel_token": bool(os.environ.get("LINE_CHANNEL_ACCESS_TOKEN")),
        "recipients": len(recipients),
    }
    if not push_fn:
        return jsonify({"ok": False, "checks": checks, "error": "LINE_PUSH_FN ไม่ได้ตั้งค่าใน server"}), 500
    if not checks["channel_token"]:
        return jsonify({"ok": False, "checks": checks, "error": "ไม่มี LINE_CHANNEL_ACCESS_TOKEN บน Render"}), 500
    if not recipients:
        return jsonify({"ok": False, "checks": checks, "error": "ยังไม่ตั้งค่า alert_recipients"}), 400
    msg = (f"🧪 ทดสอบระบบแจ้งเตือน HD Smart Monitoring\n"
           f"ส่งโดย {g.get('hd_username') or 'HD'} · {_thai_now().strftime('%d/%m %H:%M')} น.\n"
           f"ถ้าเห็นข้อความนี้ = alert ความดันตก/วิกฤตจะส่งถึงคุณได้")
    results = {}
    for uid in recipients:
        try:
            results[uid[:6] + "…"] = push_fn(uid, msg) is not False
        except Exception as e:
            results[uid[:6] + "…"] = f"error: {e}"
    ok = any(v is True for v in results.values())
    return jsonify({"ok": ok, "checks": checks, "results": results,
                    "hint": None if ok else "LINE API ปฏิเสธ — ดู Render log บรรทัด [PUSH] (token หมดอายุ / userId ไม่ได้ add เพื่อน OA)"})


@hd_bp.route("/settings", methods=["POST"])
@require_role("physician", "admin")
def update_settings():
    """Update HD settings in database."""
    import os
    from . import settings_guard as sg
    data = request.get_json(silent=True) or {}
    key = data.get("key", "").strip()
    value = data.get("value", "").strip()

    allowed_keys = [
        "alert_recipients",        # LINE userId for alerts
        "physician_line_id",       # physician LINE userId (raw, for push)
        "nurse_group_id",          # LINE groupId of the nurse group (Messaging API push; 'groupid' command)
        "line_notify_token",       # legacy — LINE Notify discontinued 31 Mar 2025 (ignored)
        "nurse_group_token",       # legacy — ignored
        "clinic_name",             # clinic display name
        "default_duration_hours",  # default dialysis duration
        "alert_sbp_drop",          # IDH SBP drop threshold
        "alert_severe_sbp",        # severe IDH threshold
        "patient_summary_auto",    # ว้าว #7: on/off auto LINE summary to patient
        "patient_lab_notify",      # push "ผลเลือดใหม่" to linked patients after an import (on/off)
        "water_total_cl_max", "water_free_cl_max", "water_hardness_max",   # RO water daily check limits
        "water_interval_days", "water_sample_point",
        "uf_rate_max", "uf_rate_caution", "dw_review_every", "dw_step_kg", "dw_min_interval_days",   # DW Autopilot
        "anemia_ferritin_low", "anemia_tsat_low", "anemia_ferritin_high", "anemia_eri_high", "anemia_eri_mod",
        "hbv_beds", "hcv_beds", "scheduler_push_1800",   # Smart Bed Scheduler
        "patient_push_requires_consent", "clinic_phone",   # PDPA
        "esa_target_low", "esa_target_high", "esa_hold_above",   # ESA Autopilot protocol
        "esa_step_pct", "esa_min_interval_days", "esa_resume_below",
        "monthly_lab_summary",       # push สรุปผลเลือดรายเดือนให้ผู้ป่วย (on/off)
        "weekly_health_tips",        # push tip สุขภาพไตรายสัปดาห์ให้ผู้ป่วย (on/off)
        "idwg_limit_pct",            # 17 พ.ย. 2569: เกณฑ์น้ำหนักขึ้นระหว่างรอบ (% DW) ค่าเริ่มต้น 4
        "patient_weight_coach",      # ตอบผู้ป่วยที่ส่ง "น้ำหนัก xx" ทาง LINE (on/off)
        "lab_sheet_ai",              # 26 พ.ย. 2569: LINE OA ใช้ตัวอ่านใบแล็บ AI (ขั้นที่ 3) on/off — default off
        "doc_classify_ai",           # 26 พ.ย. 2569: ใบที่ตัวจัดประเภทไม่แน่ใจ (ใบยา/ใบฟอก) → ถาม Claude Vision on/off — default off
        "passport_enabled",          # 27 พ.ย. 2569: 🪪 Dialysis Passport (บัตรฟอกไตฉุกเฉิน) on/off — default off
        "passport_ttl_hours",        # อายุลิงก์บัตรฉุกเฉิน (ชั่วโมง) default 72
        "lab_autopilot",             # 27 พ.ย. 2569: 🧪→💊 Lab-to-Order Autopilot on/off — default off
        "idh_twin", "idh_twin_channel", "idh_twin_high", "idh_twin_realert_min", "idh_twin_realert_rise",   # 27 พ.ย. 2569: 🩸 Kidney Twin
        "lab_ap_tsat_high", "lab_ap_p_high", "lab_ap_p_low", "lab_ap_ca_high", "lab_ap_ca_low",
        "lab_ap_pth_high", "lab_ap_pth_low", "lab_ap_vitd_low", "lab_ap_antihbs_low",
        "lab_ap_min_interval_days", "lab_ap_lookback_days",
        "lab_ap_iron_regimen", "lab_ap_binder_regimen", "lab_ap_pth_regimen", "lab_ap_vitd_regimen", "lab_ap_hbv_regimen",
        "tpl_weight_reply",          # ข้อความตอบน้ำหนัก (แก้ได้ มีตัวแปร {weight} {gain} ...)
        "patient_card_note",         # ข้อความจากแพทย์ต่อท้ายการ์ดสรุปหลังฟอกทุกใบ
        "family_liff_id",            # 21 พ.ย. 2569: LIFF ID ของหน้า Family Link (ญาติรับสรุปหลังฟอก)
        "ai_vision_model",           # 21 พ.ย. 2569: รุ่น Claude ของ hd_module (default ใน patient_engage)
        "family_summary_push",       # ส่งสรุปจบรอบให้ญาติที่ผูกไว้ (on/off, default on)
        "shadow_doc", "shadow_doc_hour", "shadow_doc_quiet_days",   # 28 พ.ย. 2569: 🕵️ หมอเงา
        "ask_chart", "ask_chart_group", "ask_chart_model",          # 28 พ.ย. 2569: 💬 ถามชาร์ตได้
        "pill_check",                                                # 28 พ.ย. 2569: 💊 ตรวจกำยา
        "med_sheet_ai",                                              # 28 พ.ย. 2569: 💊📄 ใบยาจาก LINE → ร่าง (ขั้น 3 อนุมัติ)
        "bruit_check",                                               # 28 พ.ย. 2569: 🩺 ฟังเสียงเส้นฟอก
        "shadow_clone", "shadow_clone_min_cases", "shadow_clone_gate", "shadow_clone_physician",   # 29 พ.ย. 2569: 🪞 เงาสอง
        "ap_sync_orders",                                            # 29 พ.ย. 2569: 🌉 Autopilot → รายการยา
        "patient_msg_budget", "patient_msg_budget_max", "patient_msg_budget_exempt",   # 29 พ.ย. 2569: 📨 งบข้อความผู้ป่วย
        "physician_roster_on", "physician_roster",                  # 29 พ.ย. 2569: 🗓 เวรแพทย์รับ 1:1
        "prehd_single_message",                                      # 29 พ.ย. 2569: รวมเตือนฟอก 18:00 + เช็กอิน 06:30
        "lab_sync_on_event", "hb_from_hd", "line_med_change_to_hd", "legacy_digest_0800", "legacy_backup_0800",
        "portal_link_for_patients",                                  # 29 พ.ย. 2569: 🔗 hook LINE↔HD A–E
        "auto_mm", "auto_mm_line",                                   # 29 พ.ย. 2569: 🎬 Auto-M&M
        "lab_anti_error", "uf_rate_guard", "quality_targets", "rx_timeline",   # 29 พ.ย. 2569 ค่ำ: ชุดปรับปรุงจากโปรแกรมอื่น (อนุมัติ 1–4)
        "mm_idh_nadir_min",                                           # 30 พ.ย. 2569: Auto-M&M — SBP ต่ำสุด ≥ ค่านี้ (ไม่มีอาการ) = ความดันลดมาก ไม่ใช่ IDH
        "uf_goal_allowance_ml",                                       # 30 พ.ย. 2569: UF Watch — เผื่อน้ำล้าง/กินระหว่างฟอก (ค่าเริ่มต้น 300)
        "registry_sync",                                              # 2 ธ.ค. 2569 ระยะ 1: ทะเบียนเดียว HD → LINE (off/shadow/on) default shadow
        "line_reports_hd",                                            # 2 ธ.ค. 2569 ระยะ 1: คำสั่งรายงาน LINE ตอบจาก HD (on/off) default on
        "deploy_notify_mode", "night_report_mode", "handover_resend_confirm",   # 4 ธ.ค. 2569: ลดข้อความระบบถึงแพทย์ (ข้อ 5, 7, 9 · ค่าเริ่ม = แบบเดิม)
        "post_hd_recovery", "post_hd_recovery_delay_h",   # 6 ธ.ค. 2569: 🌿 คำถามหลังฟอก (ค่าเริ่ม off)
        "fluid_budget",              # 6 ธ.ค. 2569: 🎯 งบน้ำส่วนตัว (ค่าเริ่ม off)
        "patient_identity_fields",   # 5 ธ.ค. 2569: 🪪 เลขบัตรประชาชน + สิทธิ์การรักษา (ค่าเริ่มต้นปิด)
        "vaccine_register", "access_infection_log", "transplant_register",   # 5 ธ.ค. 2569: 🗂 ทะเบียนดูแลผู้ป่วย 3 ชุด (ค่าเริ่มต้นปิด)
        "checkin_ack", "checkin_evening_digest",                      # 4 ธ.ค. 2569: คำตอบเช็คอิน (อาการ/แจ้งไม่มา) มีรหัส C ให้รับทราบ + สรุปค่ำ 20:30 (default off)
        "order_ack",                                                  # 2 ธ.ค. 2569 ระยะ 2 ข้อ 5: คำสั่งแพทย์มีรหัส C ให้ตอบรับ + เตือนซ้ำ (default off)
        "patient_absent_report",                                      # 2 ธ.ค. 2569 ระยะ 2 ข้อ 6: เช็คอินมีข้อ "วันนี้มาฟอกได้ไหม" (default off)
        "nurse_morning_brief", "nurse_brief_hour",                    # 2 ธ.ค. 2569 ระยะ 2 ข้อ 8: สรุปเช้ากลุ่มพยาบาล (default off · 08)
        "hd_docs_to_line",                                            # 2 ธ.ค. 2569 ระยะ 2 ข้อ 7: ค้นหา/ขอไฟล์ PDF รอบฟอก HD จาก LINE (default off)
        "worksheet_line_notify",                                      # 3 ธ.ค. 2569: แจ้งกลุ่มพยาบาลเมื่อ Work Sheet พร้อม (ทุกเตียง · default off)
        "line_reply_fallback_push",                                   # 3 ธ.ค. 2569: ตอบกลับ LINE ล้ม (token หมดอายุ) → ส่ง push แทน (default on · แพทย์อนุมัติ)
    ]
    if key not in allowed_keys:
        return jsonify({"error": f"Invalid setting key: {key}"}), 400

    # 🛡 26 พ.ย. 2569 (เหตุการณ์ค่าหาย 25 พ.ย. 17:52): ค่าสำคัญ 3 ตัว
    #   • ห้ามบันทึกค่าว่างทับ เว้นแต่ส่ง confirm_clear:true (หน้าเว็บถามยืนยันก่อน)
    #   • ตรวจรูปแบบ LINE ID (C/U + 32 ตัว) ก่อนบันทึก — กัน "ขาด 1 ตัว" แบบเช้า 26 พ.ย.
    if sg.is_critical(key):
        value = sg.normalize(key, value)
        if not value and not data.get("confirm_clear"):
            return jsonify({"error": f"ช่อง {sg.LABELS.get(key, key)} ว่าง — ไม่บันทึกทับค่าเดิม "
                                     f"(ถ้าต้องการล้างค่าจริง ให้ยืนยัน 'ล้างค่า')",
                            "code": "empty_critical", "key": key}), 400
        ok, err = sg.validate(key, value)
        if not ok:
            return jsonify({"error": err, "code": "invalid_format", "key": key}), 400

    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "Database not configured"}), 500

    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO hd_settings (key, value, description, updated_at, updated_by)
                VALUES (%s, %s, %s, NOW(), %s)
                ON CONFLICT (key) DO UPDATE SET
                    value = EXCLUDED.value,
                    updated_at = NOW(),
                    updated_by = EXCLUDED.updated_by
            """, (key, value, data.get("description", ""), g.get("hd_user_id")))
        conn.commit()
        conn.close()
        log_action(
            user_id=g.get("hd_user_id"), action="settings.update",
            resource_type="settings", new_values={"key": key, "value": value},
            ip_address=request.remote_addr or "",
        )
        return jsonify({"status": "saved", "key": key})
    except Exception as e:
        logger.error("update_settings error: %s", e)
        return jsonify({"error": str(e)}), 500


def get_setting_value(key, default=""):
    """Helper: get a setting from DB, fallback to ENV, then default.
    29 พ.ย. 2569 (แพ็ก 4.1c): key == "physician_line_id" + ⚙️ physician_roster_on → คืน LINE id ของแพทย์เวรวันนี้
    (physician_roster) แทน — ทุกจุดที่ส่ง 1:1 ถึงแพทย์ได้ผลทันทีโดยไม่แก้ทีละจุด · ปิดสวิตช์/ไม่มีเวรวันนี้ = ค่าเดิม"""
    if key == "physician_line_id":
        try:
            if str(_get_setting_raw("physician_roster_on", "off") or "off").strip().lower() in ("on", "true", "1", "yes"):
                from . import physician_roster as _pr
                who = _pr.on_duty(_get_setting_raw("physician_roster", ""))
                if who:
                    return who
        except Exception:
            pass
    return _get_setting_raw(key, default)


def _get_setting_raw(key, default=""):
    """ค่าดิบจาก DB → ENV → default (ไม่ผ่านตารางเวร)"""
    import os
    env_map = {
        "alert_recipients": "HD_ALERT_RECIPIENTS",
        "physician_line_id": "HD_PHYSICIAN_LINE_ID",
    }
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if db_url:
        try:
            import psycopg2
            conn = psycopg2.connect(db_url, connect_timeout=3)
            with conn.cursor() as cur:
                cur.execute("SELECT value FROM hd_settings WHERE key = %s", (key,))
                row = cur.fetchone()
            conn.close()
            if row and row[0]:
                return row[0]
        except Exception:
            pass
    # Fallback to ENV
    env_key = env_map.get(key)
    if env_key:
        return os.environ.get(env_key, default)
    return default


# ── Monitoring API ────────────────────────────────────────

@hd_bp.route("/monitoring/errors", methods=["GET"])
@require_role("physician", "admin")
def get_error_summary():
    """ดู error summary — สำหรับ admin."""
    from .monitoring import error_tracker, get_uptime
    return jsonify({
        "uptime": get_uptime(),
        "errors": error_tracker.get_summary(),
        "recent_errors": error_tracker.get_recent_errors(20),
    })


# ── PDPA API ──────────────────────────────────────────────

@hd_bp.route("/pdpa/status", methods=["GET"])
@require_role("physician", "admin")
def pdpa_status():
    """สรุปสถานะ PDPA compliance."""
    from .pdpa import get_pdpa_status
    return jsonify(get_pdpa_status())


@hd_bp.route("/pdpa/patient-report/<hn>", methods=["GET"])
@require_role("physician", "admin")
def pdpa_patient_report(hn):
    """สร้างรายงานข้อมูลผู้ป่วย (Right to Access)."""
    import os
    from .pdpa import generate_data_access_report
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    report = generate_data_access_report(db_url, hn)
    return jsonify(report)


# ── N4: Lab Extract API ───────────────────────────────────

@hd_bp.route("/lab/extract", methods=["POST"])
@require_role("physician", "nurse", "admin")
def extract_lab_from_text():
    """ดึงค่าแล็บจาก OCR text อัตโนมัติ."""
    from .lab_extractor import extract_lab_values, format_lab_summary_th, format_lab_summary_en
    data = request.get_json(silent=True) or {}
    text = data.get("text", "")
    lang = data.get("lang", "th")
    if not text:
        return jsonify({"error": "text required"}), 400
    lab_data = extract_lab_values(text)
    summary = format_lab_summary_en(lab_data) if lang == "en" else format_lab_summary_th(lab_data)
    return jsonify({**lab_data, "summary": summary, "lang": lang})


# ── N5: Language API ──────────────────────────────────────

@hd_bp.route("/i18n/translate", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def get_translations():
    """ดึง translations ทั้งหมดสำหรับ frontend."""
    from .i18n import TRANSLATIONS
    lang = request.args.get("lang", "th")
    result = {}
    for key, entry in TRANSLATIONS.items():
        result[key] = entry.get(lang, entry.get("th", key))
    return jsonify({"lang": lang, "translations": result})


# ── N1: Analytics API — UF goal vs actual, BP trend ───────

@hd_bp.route("/analytics/clinic", methods=["GET"])
@require_role("physician", "admin", "auditor")
def clinic_analytics():
    """Clinic-wide analytics: UF achievement, BP trends, session stats."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    days = int(request.args.get("days", "30"))
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        result = {}

        # Session stats
        with conn.cursor() as cur:
            cur.execute("""
                SELECT COUNT(*), COUNT(CASE WHEN status='completed' THEN 1 END),
                       AVG(actual_uf) FILTER (WHERE actual_uf > 0),
                       AVG(uf_goal) FILTER (WHERE uf_goal > 0)
                FROM hd_sessions
                WHERE started_at > NOW() - INTERVAL '%s days'
            """ % days)
            r = cur.fetchone()
            result["sessions"] = {
                "total": r[0], "completed": r[1],
                "avg_actual_uf": round(r[2] or 0), "avg_uf_goal": round(r[3] or 0),
                "uf_achievement_pct": round((r[2] or 0) / (r[3] or 1) * 100, 1),
            }

        # Daily BP trends (avg SBP per day, last N days)
        with conn.cursor() as cur:
            cur.execute("""
                SELECT DATE(recorded_at) as d, AVG(sbp)::int, AVG(dbp)::int,
                       AVG(heart_rate)::int, COUNT(*)
                FROM hd_vital_signs
                WHERE recorded_at > NOW() - INTERVAL '%s days' AND sbp > 0
                GROUP BY DATE(recorded_at) ORDER BY d
            """ % days)
            bp_trend = []
            for r in cur.fetchall():
                bp_trend.append({
                    "date": r[0].isoformat(), "avg_sbp": r[1],
                    "avg_dbp": r[2], "avg_hr": r[3], "readings": r[4],
                })
            result["bp_trend"] = bp_trend

        # UF goal vs actual per day
        with conn.cursor() as cur:
            cur.execute("""
                SELECT DATE(started_at) as d,
                       AVG(uf_goal)::int, AVG(actual_uf)::int, COUNT(*)
                FROM hd_sessions
                WHERE started_at > NOW() - INTERVAL '%s days'
                  AND status = 'completed' AND uf_goal > 0
                GROUP BY DATE(started_at) ORDER BY d
            """ % days)
            uf_trend = []
            for r in cur.fetchall():
                uf_trend.append({
                    "date": r[0].isoformat(), "avg_goal": r[1],
                    "avg_actual": r[2], "sessions": r[3],
                })
            result["uf_trend"] = uf_trend

        # Alert summary
        with conn.cursor() as cur:
            cur.execute("""
                SELECT severity, COUNT(*) FROM hd_clinical_alerts
                WHERE created_at > NOW() - INTERVAL '%s days'
                GROUP BY severity
            """ % days)
            alert_counts = {}
            for r in cur.fetchall():
                alert_counts[r[0]] = r[1]
            result["alerts"] = alert_counts

        conn.close()
        return jsonify(result)
    except Exception as e:
        logger.error("clinic_analytics error: %s", e)
        return jsonify({"error": str(e)}), 500


# ── N3: Auto-schedule — จัดคิวเตียงอัตโนมัติตามตาราง ──────

@hd_bp.route("/schedule/auto-assign", methods=["POST"])
@require_role("physician", "nurse", "admin")
def auto_assign_beds():
    """Auto-assign today's scheduled patients to beds.

    ดึงผู้ป่วยที่มีตารางฟอกวันนี้ → จัดเตียงอัตโนมัติ → สร้าง scheduled sessions
    Shift: "morning" (เช้า 07-15), "afternoon" (บ่าย 13-21), "evening" (ค่ำ 17-01)
    """
    import os
    data = request.get_json(silent=True) or {}
    shift = data.get("shift", "morning")
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503

    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)

        # วันนี้ภาษาไทย
        day_map = {0: "จ", 1: "อ", 2: "พ", 3: "พฤ", 4: "ศ", 5: "ส", 6: "อา"}
        _wd_auto = _thai_today().weekday()
        today_th = day_map.get(_wd_auto, "")
        if not today_th:
            conn.close()
            return jsonify({"assigned": 0, "message": "ไม่มีรอบฟอกวันนี้"})

        # ดึงผู้ป่วยที่มีตารางวันนี้
        with conn.cursor() as cur:
            # 2 ธ.ค. 2569: แยกคำวัน (เดิม ILIKE จัดเตียงให้คนนัดวันพฤหัสในวันพุธ / คนนัดวันอาทิตย์ในวันอังคาร)
            from .schedule_days import on_day as _on_day
            cur.execute("""
                SELECT id, hn, patient_name, vascular_access, schedule_days
                FROM hd_patient_mapping
                WHERE is_active = TRUE AND schedule_days IS NOT NULL
                ORDER BY hn
            """)
            patients = [r[:4] for r in cur.fetchall() if _on_day(r[4], _wd_auto)]

        # ดึงเตียงที่ถูกใช้แล้ว
        with conn.cursor() as cur:
            cur.execute("""
                SELECT bed_number FROM hd_sessions
                WHERE status IN ('scheduled', 'in_progress') AND session_date = CURRENT_DATE
            """)
            used_beds = {r[0] for r in cur.fetchall()}

        # จัดเตียง
        available_beds = [b for b in range(1, HdConfig.TOTAL_BEDS + 1) if b not in used_beds]
        assigned = []
        skipped = []

        for pid, hn, name, va in patients:
            # เช็คว่ามี session อยู่แล้วหรือไม่
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT id FROM hd_sessions
                    WHERE patient_id = %s AND status IN ('scheduled', 'in_progress')
                      AND session_date = CURRENT_DATE
                """, (pid,))
                if cur.fetchone():
                    skipped.append({"hn": hn, "name": name, "reason": "มี session อยู่แล้ว"})
                    continue

            if not available_beds:
                skipped.append({"hn": hn, "name": name, "reason": "เตียงเต็ม"})
                continue

            bed = available_beds.pop(0)
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO hd_sessions (patient_id, bed_number, status,
                                             session_date, shift, uf_goal)
                    VALUES (%s, %s, 'scheduled', CURRENT_DATE, %s, 2000)
                    RETURNING id
                """, (pid, bed, shift))
                sid = cur.fetchone()[0]
                assigned.append({"hn": hn, "name": name, "bed": bed, "session_id": sid})

        conn.commit()
        conn.close()

        return jsonify({
            "assigned": len(assigned),
            "skipped": len(skipped),
            "shift": shift,
            "today": today_th,
            "patients": assigned,
            "skipped_details": skipped,
        })
    except Exception as e:
        logger.error("auto_assign_beds error: %s", e)
        return jsonify({"error": str(e)}), 500


# ── N2: LINE Group Notify — ส่ง alert กลุ่มพยาบาล ────────

@hd_bp.route("/alerts/notify-group", methods=["POST"])
@require_role("physician", "nurse", "admin")
def notify_nurse_group():
    """Send a message to the nurse LINE group (Messaging API push to
    hd_settings.nurse_group_id); falls back to alert_recipients one by one."""
    data = request.get_json(silent=True) or {}
    message = data.get("message", "")
    if not message:
        return jsonify({"error": "message required"}), 400
    r = push_nurse_group(f"🚨 แจ้งเตือน HD\n{message}")
    status = 200 if r["sent"] else 400
    return jsonify({"sent": r["sent"], "method": r["method"], "count": r["count"],
                    "message": r["error"] or "ส่งแล้ว"}), status


# ── F2: Shift Handover ────────────────────────────────────

# ═══════════ Patient Engagement: Pre-HD Check-in + Food Coach (ไม่แตะ server.py) ═══════════

@hd_web.route("/checkin/<token>")
def prehd_checkin_page(token):
    """หน้าเช็คอิน 3 ข้อสำหรับผู้ป่วย — เข้าจากลิงก์ใน LINE, token HMAC ไม่ต้อง login."""
    from .patient_engage import parse_token, EVENING_FROM_HOUR, _THAI_TZ
    from datetime import datetime as _dt_ci
    # 3 ธ.ค. 2569: ลิงก์ของวันนัดเปิดได้ตั้งแต่เย็นวันก่อน (ข้อความรวม 18:00) → หน้าแบบ "เย็นก่อนวันฟอก"
    hn, day = parse_token("checkin", token, max_age_days=1, evening_from_hour=EVENING_FROM_HOUR)
    evening = bool(hn) and day > _dt_ci.now(_THAI_TZ).date()
    try:   # 🙋 ระยะ 2 ข้อ 6 (2 ธ.ค. 2569): ข้อ "วันนี้มาฟอกได้ไหม" เมื่อเปิด ⚙️ patient_absent_report
        from . import attendance as _att
        attend_on = _att.enabled(get_setting_value)
        reasons = _att.REASONS
    except Exception:
        attend_on, reasons = False, ()
    return render_template("hd_checkin_form.html", token=token, valid=bool(hn), hn=hn or "",
                           attend_on=attend_on, attend_reasons=reasons, evening=evening)


@hd_bp.route("/prehd/submit", methods=["POST"])
def prehd_submit():
    """รับคำตอบเช็คอิน (token-verified, no JWT) — บันทึก + red flag แจ้งกลุ่มพยาบาลทันที."""
    import os, psycopg2
    from .patient_engage import parse_token, checkin_is_flagged, DISCLAIMER, EVENING_FROM_HOUR, _THAI_TZ
    from datetime import datetime as _dt_ci
    data = request.get_json(silent=True) or {}
    hn, day = parse_token("checkin", str(data.get("token", "")), max_age_days=1, evening_from_hour=EVENING_FROM_HOUR)
    if not hn:
        return jsonify({"error": "ลิงก์หมดอายุ — ใช้ลิงก์ล่าสุดจาก LINE ของวันนี้"}), 403
    evening = day > _dt_ci.now(_THAI_TZ).date()    # 3 ธ.ค. 2569: ตอบตั้งแต่เย็นก่อนวันฟอก
    wt = data.get("weight_home")
    try:
        wt = float(wt) if wt not in (None, "") else None
        if wt is not None and not (20 <= wt <= 250):
            wt = None
    except (TypeError, ValueError):
        wt = None
    symptoms = ", ".join(str(s)[:40] for s in (data.get("symptoms") or [])[:8]) or "ไม่มีอาการผิดปกติ"
    meds = str(data.get("meds_taken") or "")[:40]
    flagged = checkin_is_flagged(symptoms)
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute("""INSERT INTO hd_prehd_checkins (hn, checkin_date, weight_home, symptoms, meds_taken, flagged)
                           VALUES (%s, %s, %s, %s, %s, %s)
                           ON CONFLICT (hn, checkin_date) DO UPDATE
                           SET weight_home = EXCLUDED.weight_home, symptoms = EXCLUDED.symptoms,
                               meds_taken = EXCLUDED.meds_taken, flagged = EXCLUDED.flagged,
                               created_at = NOW()""", (hn, day, wt, symptoms, meds, flagged))
            cur.execute("SELECT patient_name FROM hd_patient_mapping WHERE hn = %s", (hn,))
            pr = cur.fetchone()
        conn.commit()
        # 4 ธ.ค. 2569 (⚙️ checkin_ack · ค่าเริ่ม off = ไม่ทำส่วนนี้): เลขอ้างอิงสำหรับรหัส C — ล้มได้ไม่กระทบเช็คอิน
        _ck_on, _ck_ref, _att_ref = False, None, None
        try:
            from . import order_ack as _oa_ck
            _ck_on = _oa_ck.checkin_enabled(get_setting_value)
            if _ck_on:
                with conn.cursor() as cur:
                    cur.execute("SELECT id FROM hd_prehd_checkins WHERE hn = %s AND checkin_date = %s", (hn, day))
                    _r = cur.fetchone()
                    _ck_ref = _r[0] if _r else None
                conn.rollback()
        except Exception as _cke:  # noqa: BLE001
            try:
                conn.rollback()
            except Exception:
                pass
            logger.warning("checkin ack ref: %s", type(_cke).__name__)
        # 🙋 ระยะ 2 ข้อ 6: แจ้งไม่มา/ขอเลื่อน/มาสาย (เฉพาะเมื่อฟอร์มส่งข้อนี้มา + สวิตช์เปิด) — ล้มได้ไม่กระทบเช็คอินเดิม
        att = None
        if "attend" in data:
            try:
                from . import attendance as _att
                if _att.enabled(get_setting_value):
                    a_st, a_rs, a_nt, a_wd = _att.parse(data)
                    with conn.cursor() as cur:
                        a_res = _att.save(cur, hn, day, a_st, a_rs, a_nt, a_wd)
                    conn.commit()
                    att = {"status": a_st, "reason": a_rs, "note": a_nt, "wish": a_wd, "result": a_res}
                    if _ck_on and a_res == "saved":
                        with conn.cursor() as cur:
                            cur.execute("SELECT id FROM hd_attendance_reports WHERE hn = %s AND report_date = %s", (hn, day))
                            _r = cur.fetchone()
                            _att_ref = _r[0] if _r else None
                        conn.rollback()
            except Exception as _ae:  # noqa: BLE001
                try:
                    conn.rollback()
                except Exception:
                    pass
                logger.warning("attendance save: %s", type(_ae).__name__)
    finally:
        conn.close()
    pname = (pr[0] if pr else "") or hn
    if att and att["result"] == "saved":
        try:
            from . import attendance as _att
            _att_msg = _att.group_text(pname, hn, att["status"], att["reason"], att["note"], att["wish"], _w3_base_url(),
                                       for_tomorrow=evening)
            if _ck_on:
                _relay_checkin("attend", _att_ref, hn,
                               f"{pname} (HN {hn}) — {_att.STATUS_TH.get(att['status'], att['status'])}"
                               + (f" · {att['reason']}" if att.get("reason") else ""), _att_msg)
            else:
                push_nurse_group(_att_msg, fallback_recipients=False)
        except Exception as _ape:  # noqa: BLE001
            logger.warning("attendance push: %s", type(_ape).__name__)
    # 🚨 red flag → แจ้งกลุ่มพยาบาลทันที (ก่อนคนไข้ถึงคลินิก)
    if flagged:
        try:
            push_fn = current_app.config.get("LINE_PUSH_FN")
            gid = (get_setting_value("nurse_group_id", "") or "").strip()
            _flag_msg = (f"🚨 Pre-HD Check-in{' (ตอบตั้งแต่เย็น · นัดฟอกพรุ่งนี้)' if evening else ''}: {pname} (HN {hn}) แจ้งอาการ: {symptoms}"
                         f"{' · น้ำหนักบ้าน ' + str(wt) + ' กก.' if wt else ''}\n"
                         f"{'โปรดโทรติดตามอาการ — ถ้ารุนแรงแนะนำไปโรงพยาบาลทันที' if evening else 'โปรดเตรียมรับ/โทรติดตามก่อนมาถึง'}")
            if _ck_on:
                _relay_checkin("checkin", _ck_ref, hn, f"{pname} (HN {hn}) — {symptoms}", _flag_msg)
            elif push_fn and gid:
                push_fn(gid, _flag_msg)
        except Exception as e:
            logger.warning("checkin flag push: %s", e)
    log_action(user_id=None, action="prehd.checkin", resource_type="patient",
               new_values={"hn": hn, "flagged": flagged, **({"attend": att["status"]} if att else {})},
               ip_address=request.remote_addr or "")
    _eve_tail = ""
    if evening:
        _eve_tail = ("\n⚠️ ถ้าอาการรุนแรงตอนนี้ (เจ็บอก หอบ นอนราบไม่ได้) ไปโรงพยาบาลทันที / โทร 1669" if flagged
                     else "\n⚖️ พรุ่งนี้เช้าชั่งน้ำหนักแล้ว กดลิงก์เดิมเพื่อใส่น้ำหนักได้")
    if att and att["result"] == "saved":
        from . import attendance as _att
        return jsonify({"ok": True, "flagged": flagged, "attend": att["status"], "message": _att.patient_reply(att["status"]) + _eve_tail})
    return jsonify({"ok": True, "flagged": flagged,
                    "message": ("ขอบคุณค่ะ/ครับ 💚 พยาบาลได้รับข้อมูลแล้ว" +
                                (" และจะดูแลอาการที่แจ้งเป็นพิเศษ" if flagged else " แล้วพบกันที่คลินิก") + _eve_tail)})


@hd_bp.route("/attendance/<int:rid>/handle", methods=["POST"])
@require_role("physician", "nurse", "admin")
def attendance_handle(rid):
    """🙋 พยาบาลจัดการรายการแจ้งไม่มา: action noted | cancel_session"""
    from . import attendance as _att
    data = request.get_json(silent=True) or {}
    action = str(data.get("action") or "noted")
    who = g.get("hd_username") or str(g.get("hd_user_id") or "")
    conn = _hd_conn()
    try:
        res = _att.handle(conn, rid, who, action)
    finally:
        conn.close()
    if not res.get("ok"):
        return jsonify(res), 400
    try:   # 4 ธ.ค. 2569: รับทราบบนแดชบอร์ด = ปิดรหัส C ของเรื่องเดียวกัน (ไม่เตือนซ้ำ) — พังได้ไม่กระทบการรับทราบ
        from . import order_ack as _oa
        _c = _hd_conn()
        try:
            _oa.close_by_ref(_c, "attend", rid, (who or "") + " (HD)")
        finally:
            _c.close()
    except Exception as _ce:  # noqa: BLE001
        logger.info("attendance close order_ack: %s", type(_ce).__name__)
    log_action(user_id=g.get("hd_user_id"), action=f"attendance.{action}", resource_type="attendance", resource_id=rid,
               new_values={"hn": res.get("hn"), "cancelled": res.get("cancelled")}, ip_address=request.remote_addr or "")
    return jsonify(res)


@hd_bp.route("/prehd/send", methods=["POST"])
@require_role("physician", "nurse", "admin")
def prehd_send_now():
    """ส่งลิงก์เช็คอินเช้านี้ด้วยมือ (ทดสอบ/ส่งซ้ำ) — ตัวจริงรันอัตโนมัติ 06:30."""
    import os
    push_fn = current_app.config.get("LINE_PUSH_FN")
    if not push_fn:
        return jsonify({"error": "LINE push ยังไม่พร้อม"}), 503
    from .patient_engage import send_prehd_checkins
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    return jsonify(send_prehd_checkins(push_fn, db_url))


# ═══════════ 🌿 ดูแลหลังฟอก: คำถามหลังฟอก + งบน้ำส่วนตัว (6 ธ.ค. 2569 · แพทย์อนุมัติ · สวิตช์ปิดเป็นค่าเริ่มต้น · ไม่แตะ server.py) ═══════════

def _ah_consent_ok(hn):
    """PDPA สำหรับข้อความถึงผู้ป่วย: ถอนความยินยอม = ไม่ส่งเสมอ · ⚙️ patient_push_requires_consent = ต้องมีบันทึกยินยอม — อ่านไม่ได้ = ส่งได้ (เหมือนสรุปหลังฟอก)"""
    try:
        from .pdpa import status_for
        conn = _hd_conn()
        try:
            with conn.cursor() as cur:
                st = status_for(cur, hn).get("line_messaging")
        finally:
            conn.close()
        if st and st["status"] == "withdrawn":
            return False
        if (get_setting_value("patient_push_requires_consent", "off") or "off").lower() == "on" and not (st and st["status"] == "given"):
            return False
    except Exception as e:  # noqa: BLE001
        logger.info("aftercare consent check: %s", type(e).__name__)
    return True


def run_recovery_cycle(dry_run=False):
    """ส่งคำถามหลังฟอกให้รอบที่ถึงเวลา (scheduler ทุก 5 นาที เมื่อ ⚙️ post_hd_recovery เปิด) — คืนสถิติ"""
    from . import after_hd as _ah
    from .patient_engage import make_token
    push_fn = current_app.config.get("LINE_PUSH_FN")
    if not push_fn and not dry_run:
        return {"error": "LINE push ยังไม่พร้อม"}
    conn = _hd_conn()
    try:
        return _ah.send_due(conn, push_fn, _resolve_patient_line_id, get_setting_value, _w3_base_url(), make_token,
                            dry_run=dry_run, consent_fn=_ah_consent_ok)
    finally:
        conn.close()


def recovery_track_switch(on):
    """scheduler เรียกทุกรอบ: จำ/ล้างเวลาที่สวิตช์คำถามหลังฟอกถูกเปิด (ถามเฉพาะรอบที่จบหลังเปิด)"""
    from . import after_hd as _ah
    conn = _hd_conn()
    try:
        return _ah.track_switch(conn, bool(on))
    finally:
        conn.close()


def run_fluid_budget_refresh():
    """คำนวณค่าที่เสนอของงบน้ำใหม่ทั้งหน่วย (สัปดาห์ละครั้ง เมื่อ ⚙️ fluid_budget เปิด) — ไม่แตะค่าที่แพทย์เห็นชอบ"""
    from . import after_hd as _ah
    conn = _hd_conn()
    try:
        return _ah.refresh(conn)
    finally:
        conn.close()


@hd_web.route("/aftercare")
def aftercare_page():
    """🌿 หน้าเจ้าหน้าที่: คำตอบหลังฟอก + งบน้ำส่วนตัว"""
    return render_template("hd_aftercare.html")


@hd_web.route("/recovery/<int:session_id>/<token>")
def recovery_form_page(session_id, token):
    """หน้าตอบ 2 ข้อของผู้ป่วย — เข้าจากลิงก์ใน LINE, token HMAC ไม่ต้อง login"""
    from . import after_hd as _ah
    from .patient_engage import parse_token
    hn, _day = parse_token(_ah.token_kind(session_id), token, max_age_days=_ah.TOKEN_DAYS)
    return render_template("hd_recovery_form.html", valid=bool(hn), token=token, session_id=session_id,
                           bands=_ah.BANDS, symptoms=_ah.SYMPTOMS, red=_ah.RED_SYMPTOMS, emergency=_ah.EMERGENCY_LINE)


@hd_bp.route("/recovery/submit", methods=["POST"])
def recovery_submit():
    """รับคำตอบหลังฟอก (token-verified, no JWT) — บันทึก + อาการอันตรายแจ้งกลุ่มพยาบาล"""
    from . import after_hd as _ah
    from .patient_engage import parse_token
    data = request.get_json(silent=True) or {}
    try:
        sid = int(data.get("session_id") or 0)
    except (TypeError, ValueError):
        sid = 0
    hn, _day = parse_token(_ah.token_kind(sid), str(data.get("token", "")), max_age_days=_ah.TOKEN_DAYS) if sid else (None, None)
    if not hn:
        return jsonify({"error": "ลิงก์หมดอายุแล้ว — ขอบคุณที่ตั้งใจตอบ ครั้งหน้าระบบจะส่งลิงก์ใหม่หลังฟอก"}), 403
    ans, err = _ah.parse_answer(data)
    if err:
        return jsonify({"error": err}), 400
    conn = _hd_conn()
    try:
        with conn.cursor() as cur:
            rid = _ah.save_answer(cur, sid, hn, ans)
            cur.execute("SELECT patient_name FROM hd_patient_mapping WHERE UPPER(hn) = %s", (str(hn).upper(),))
            pr = cur.fetchone()
        conn.commit()
    finally:
        conn.close()
    if not rid:
        return jsonify({"error": "ไม่พบรายการของรอบฟอกนี้"}), 404
    if ans["flagged"]:
        try:
            push_nurse_group(_ah.flag_text((pr[0] if pr else "") or hn, hn, ans), fallback_recipients=False)
        except Exception as e:  # noqa: BLE001
            logger.warning("recovery flag push: %s", type(e).__name__)
    log_action(user_id=None, action="recovery.answer", resource_type="session", resource_id=sid,
               new_values={"band": ans["band"], "flagged": ans["flagged"]}, ip_address=request.remote_addr or "")
    msg = "ขอบคุณค่ะ/ครับ 💚 ทีมดูแลได้รับคำตอบแล้ว"
    if ans["flagged"]:
        msg += "\n\n" + _ah.EMERGENCY_LINE
    return jsonify({"ok": True, "flagged": ans["flagged"], "message": msg})


@hd_bp.route("/aftercare/status", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def aftercare_status():
    from . import after_hd as _ah
    return jsonify({"recovery_on": _ah.enabled(get_setting_value, _ah.SWITCH_RECOVERY),
                    "budget_on": _ah.enabled(get_setting_value, _ah.SWITCH_BUDGET),
                    "delay_h": _ah.delay_hours(get_setting_value),
                    "can_approve": g.get("hd_role") in ("physician", "admin")})


@hd_bp.route("/aftercare/recovery", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def aftercare_recovery_list():
    from . import after_hd as _ah
    try:
        days = max(1, min(90, int(request.args.get("days", 14))))
    except (TypeError, ValueError):
        days = 14
    conn = _hd_conn()
    try:
        with conn.cursor() as cur:
            return jsonify(_ah.recent_reports(cur, days))
    finally:
        conn.close()


@hd_bp.route("/aftercare/recovery/<int:rid>/handled", methods=["POST"])
@require_role("physician", "nurse", "admin")
def aftercare_recovery_handled(rid):
    who = (g.get("hd_username") or str(g.get("hd_user_id") or ""))[:80]
    conn = _hd_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE hd_recovery_reports SET handled_by = %s, handled_at = NOW() WHERE id = %s AND handled_at IS NULL RETURNING id",
                        (who, rid))
            ok = cur.fetchone()
        conn.commit()
    finally:
        conn.close()
    if ok:
        log_action(user_id=g.get("hd_user_id"), action="recovery.handled", resource_type="recovery", resource_id=rid,
                   ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "updated": bool(ok)})


@hd_bp.route("/aftercare/recovery/run", methods=["POST"])
@require_role("physician", "admin")
def aftercare_recovery_run():
    """ดูว่าตอนนี้จะส่งถึงใครบ้าง (dry_run ค่าเริ่มต้น) · ส่งจริงได้เฉพาะเมื่อสวิตช์เปิด"""
    from . import after_hd as _ah
    data = request.get_json(silent=True) or {}
    dry = data.get("dry_run", True) is not False
    if not dry and not _ah.enabled(get_setting_value, _ah.SWITCH_RECOVERY):
        return jsonify({"error": "สวิตช์คำถามหลังฟอกยังปิดอยู่ — เปิดที่ ⚙️ ตั้งค่า ก่อนส่งจริง"}), 400
    res = run_recovery_cycle(dry_run=dry)
    if not dry:
        log_action(user_id=g.get("hd_user_id"), action="recovery.run", resource_type="recovery", new_values=res,
                   ip_address=request.remote_addr or "")
    return jsonify(res)


@hd_bp.route("/aftercare/budgets", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def aftercare_budgets():
    from . import after_hd as _ah
    conn = _hd_conn()
    try:
        with conn.cursor() as cur:
            return jsonify(_ah.budgets_list(cur))
    finally:
        conn.close()


@hd_bp.route("/aftercare/budgets/refresh", methods=["POST"])
@require_role("physician", "admin")
def aftercare_budgets_refresh():
    res = run_fluid_budget_refresh()
    log_action(user_id=g.get("hd_user_id"), action="fluid_budget.refresh", resource_type="fluid_budget", new_values=res,
               ip_address=request.remote_addr or "")
    return jsonify(res)


def _ah_patient_id(cur, hn):
    cur.execute("SELECT id FROM hd_patient_mapping WHERE UPPER(hn) = %s", (str(hn).upper(),))
    r = cur.fetchone()
    return r[0] if r else None


@hd_bp.route("/aftercare/budgets/hn/<hn>/approve", methods=["POST"])
@require_role("physician", "admin")
def aftercare_budget_approve(hn):
    """แพทย์เห็นชอบงบน้ำ: ไม่ส่ง kg = ใช้ค่าที่ระบบเสนอ · ส่ง kg = กำหนดเอง"""
    from . import after_hd as _ah
    data = request.get_json(silent=True) or {}
    who = (g.get("hd_username") or str(g.get("hd_user_id") or ""))[:80]
    conn = _hd_conn()
    try:
        with conn.cursor() as cur:
            pid = _ah_patient_id(cur, hn)
            if not pid:
                return jsonify({"error": "ไม่พบ HN"}), 404
            val, err = _ah.approve(cur, pid, who, data.get("kg"))
            if err:
                conn.rollback()
                return jsonify({"error": err}), 400
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="fluid_budget.approve", resource_type="patient", resource_id=hn,
               new_values={"kg": val, "manual": data.get("kg") not in (None, "")}, ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "approved_kg": val})


@hd_bp.route("/aftercare/budgets/hn/<hn>/revoke", methods=["POST"])
@require_role("physician", "admin")
def aftercare_budget_revoke(hn):
    from . import after_hd as _ah
    conn = _hd_conn()
    try:
        with conn.cursor() as cur:
            pid = _ah_patient_id(cur, hn)
            if not pid:
                return jsonify({"error": "ไม่พบ HN"}), 404
            n = _ah.revoke(cur, pid)
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="fluid_budget.revoke", resource_type="patient", resource_id=hn,
               ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "updated": n})


@hd_bp.route("/aftercare/budgets/approve-all", methods=["POST"])
@require_role("physician", "admin")
def aftercare_budget_approve_all():
    """เห็นชอบค่าที่ระบบเสนอทั้งชุด — เฉพาะคนที่ยังไม่มีค่าเห็นชอบ · basis: 'personal' (ค่าเริ่ม) หรือ 'all'"""
    from . import after_hd as _ah
    data = request.get_json(silent=True) or {}
    basis = "all" if data.get("basis") == "all" else "personal"
    who = (g.get("hd_username") or str(g.get("hd_user_id") or ""))[:80]
    n = 0
    conn = _hd_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("""SELECT b.patient_id FROM hd_fluid_budgets b JOIN hd_patient_mapping p ON p.id = b.patient_id
                           WHERE p.is_active = TRUE AND b.proposed_kg IS NOT NULL AND b.approved_kg IS NULL
                             AND (%s = 'all' OR b.basis = 'personal')""", (basis,))
            for (pid,) in cur.fetchall():
                val, err = _ah.approve(cur, pid, who)
                n += 0 if err else 1
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="fluid_budget.approve_all", resource_type="fluid_budget",
               new_values={"count": n, "basis": basis}, ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "approved": n, "basis": basis})


@hd_web.route("/family")
def family_link_page():
    """👨‍👩‍👧 หน้าผูกญาติ — เปิดผ่าน LIFF (liff.line.me/<family_liff_id>?code=...)."""
    import os
    liff_id = (get_setting_value("family_liff_id", "") or os.environ.get("HD_FAMILY_LIFF_ID", "")
               or "2012225688-BPqtXCLI").strip()  # LIFF "ครอบครัวรักษ์ไต" สร้าง 21 พ.ย. 2026
    return render_template("hd_family_link.html", liff_id=liff_id,
                           code=(request.args.get("code") or "").strip()[:8],
                           liff_state=(request.args.get("liff.state") or ""))


@hd_bp.route("/family/register", methods=["POST"])
def family_register():
    """ผูกญาติด้วยรหัส + LINE userId จาก LIFF (no JWT — รหัสคือการยืนยัน)."""
    import os, psycopg2
    from .patient_engage import register_family
    data = request.get_json(silent=True) or {}
    code = str(data.get("code") or "").strip()
    uid = str(data.get("user_id") or "").strip()
    if not (code and uid.startswith("U") and len(uid) == 33):
        return jsonify({"error": "ข้อมูลไม่ครบ — เปิดหน้านี้ผ่านลิงก์ใน LINE และใส่รหัสจากเจ้าหน้าที่"}), 400
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            ok, msg = register_family(cur, conn, code, uid,
                                      display_name=str(data.get("display_name") or ""),
                                      label=str(data.get("label") or ""))
    finally:
        conn.close()
    if not ok:
        return jsonify({"error": msg}), 400
    log_action(user_id=None, action="family.register", resource_type="patient",
               new_values={"code": code[:6]}, ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "message": msg})


@hd_web.route("/food/<token>")
def food_coach_page(token):
    """🍲 โค้ชอาหาร — ถ่ายรูปมื้ออาหาร AI แนะนำตามค่าเลือดของตัวเอง (ลิงก์จาก LINE)."""
    from .patient_engage import parse_token, FOOD_TOKEN_DAYS
    hn, _ = parse_token("food", token, max_age_days=FOOD_TOKEN_DAYS)
    return render_template("hd_food_coach.html", token=token, valid=bool(hn))


@hd_bp.route("/food/analyze", methods=["POST"])
def food_analyze():
    """รูปอาหาร (token-verified) → Claude Vision + แล็บล่าสุดรายคน → คำแนะนำ."""
    import os, psycopg2
    from .patient_engage import parse_token, analyze_food_photo, DISCLAIMER, FOOD_TOKEN_DAYS
    hn, _ = parse_token("food", str(request.form.get("token", "")), max_age_days=FOOD_TOKEN_DAYS)
    if not hn:
        return jsonify({"error": "ลิงก์หมดอายุ — ขอลิงก์ใหม่จากข้อความผลแล็บใน LINE หรือพิมพ์ "
                                 "'@รักษ์ไต ลิงก์อาหาร <HN>' ในกลุ่มพยาบาล"}), 403
    f = request.files.get("image")
    if not f:
        return jsonify({"error": "ไม่พบรูป"}), 400
    data = f.read()
    if not data or len(data) > 10 * 1024 * 1024:
        return jsonify({"error": "รูปว่างหรือใหญ่เกิน 10 MB"}), 400
    labs = {}
    try:
        db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
        conn = psycopg2.connect(db_url, connect_timeout=5)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("""SELECT l.k, l.phos, l.hb, l.lab_date FROM hd_labs l
                           JOIN hd_patient_mapping p ON p.id = l.patient_id
                           WHERE p.hn = %s AND l.lab_date IS NOT NULL
                             AND (l.k IS NOT NULL OR l.phos IS NOT NULL)
                           ORDER BY l.lab_date DESC LIMIT 1""", (hn,))
            r = cur.fetchone()
            if r:
                labs = {"K": float(r[0]) if r[0] is not None else None,
                        "P": float(r[1]) if r[1] is not None else None,
                        "Hb": float(r[2]) if r[2] is not None else None,
                        "วันที่ตรวจ": r[3].isoformat() if r[3] else None}
        conn.close()
    except Exception as e:
        logger.warning("food labs lookup: %s", e)
    try:
        ans, err = analyze_food_photo(data, labs, detail=True)
    except Exception as e:
        logger.warning("food analyze: %s", e)
        ans, err = None, f"exc:{type(e).__name__}"
    if not ans:
        logger.warning("food analyze fail hn=%s err=%s bytes=%d", hn, err, len(data))
        if err == "no_credit":
            msg = "ระบบ AI ไม่พร้อมใช้งานชั่วคราว — แจ้งเจ้าหน้าที่คลินิกให้เติมเครดิตระบบ AI"
        elif err == "no_api_key":
            msg = "ระบบ AI ยังไม่ได้ตั้งค่า — แจ้งเจ้าหน้าที่คลินิก (รหัส: no_api_key)"
        elif err in ("api:429", "api:529"):
            msg = "ระบบ AI คิวเต็มชั่วคราว รอสักครู่แล้วกด 'ลองอีกครั้ง'"
        elif err and err.startswith("net:"):
            msg = "เชื่อมต่อระบบ AI ไม่ได้ชั่วคราว — กด 'ลองอีกครั้ง' ได้เลย"
        else:
            # empty และอื่น ๆ: ระบบ AI ตอบไม่ทันรอบนี้ — รูปไม่ผิด กดซ้ำมักผ่าน
            msg = "ระบบตอบไม่ทันในรอบนี้ (รูปของคุณไม่มีปัญหา) — กด 'ลองอีกครั้ง' ด้วยรูปเดิมได้เลย"
        return jsonify({"error": msg}), 502
    log_action(user_id=None, action="food.coach", resource_type="patient",
               new_values={"hn": hn, "labs": bool(labs)}, ip_address=request.remote_addr or "")
    return jsonify({"answer": ans + DISCLAIMER})


@hd_web.route("/r/<token>")
def session_record_view(token):
    """📱 ใบฟอกดิจิทัล — QR บน Hemodialysis work sheet เปิดหน้านี้ (ไม่ต้อง login).
    token HMAC ผูกกับรอบฟอกใบนั้นใบเดียว: ผู้ถือใบ (ผู้ป่วย) เห็นของตัวเองเท่านั้น
    เจ้าหน้าที่มีลิงก์ต่อไปหน้ารอบฟอก Real-time (ต้อง login ตามสิทธิ์เดิม)."""
    import os
    from .patient_engage import parse_token
    sid, _ = parse_token("rec", token, max_age_days=400)
    try:
        sid = int(sid) if sid else None
    except (TypeError, ValueError):
        sid = None
    rec = None
    uf_total = None
    vit_rows = []
    if sid:
        db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
        try:
            import psycopg2
            from .daily_records import load_session_record
            conn = psycopg2.connect(db_url, connect_timeout=5)
            conn.autocommit = True
            try:
                rec = load_session_record(conn, sid)
            finally:
                conn.close()
        except Exception as e:
            logger.warning("record view %s: %s", sid, e)
            rec = None
    meds = []
    allergies = ""
    if rec:
        from .hd_worksheet import _sheet_total_uf, _thai_time, _thai_date
        uf_total = _sheet_total_uf(rec) or (int(rec["actual_uf"]) if rec.get("actual_uf") else None)
        # 💊 ยาปัจจุบัน (ยืนยันแล้วเท่านั้น) — อ่านอย่างเดียว
        try:
            import psycopg2 as _pg2
            conn = _pg2.connect(db_url, connect_timeout=5)
            with conn.cursor() as cur:
                cur.execute("""SELECT o.drug_name, o.dose, o.frequency, o.intra_hd, p.drug_allergies
                               FROM hd_medication_orders o JOIN hd_patient_mapping p ON p.id = o.patient_id
                               WHERE p.hn = %s AND o.is_active = TRUE
                                 AND COALESCE(o.verify_status,'confirmed') = 'confirmed'
                               ORDER BY o.intra_hd DESC, o.drug_name""", (rec.get("hn"),))
                rows = cur.fetchall()
                meds = [{"drug": r[0], "dose": r[1] or "", "freq": r[2] or "",
                         "intra": bool(r[3])} for r in rows]
                allergies = rows[0][4] if rows and rows[0][4] else ""
                if not allergies:
                    cur.execute("SELECT drug_allergies FROM hd_patient_mapping WHERE hn = %s", (rec.get("hn"),))
                    ar = cur.fetchone()
                    allergies = (ar[0] or "") if ar else ""
            conn.close()
        except Exception as me:
            logger.warning("record view meds: %s", me)
        for v in (rec.get("vitals") or []):
            vit_rows.append({
                "time": _thai_time(v[6]) if v[6] else "",
                "phase": {"pre": "ก่อนฟอก", "intra": "ระหว่างฟอก", "post": "หลังฟอก"}.get(v[0], v[0] or ""),
                "bp": f"{v[1]}/{v[2]}" if v[1] else "-",
                "hr": v[3] or "-",
                "temp": (f"{float(v[4]):.1f}" if v[4] is not None else "-"),
                "spo2": v[5] or "-",
            })
        rec["_date_th"] = _thai_date(rec.get("date"))
        rec["_t_start"] = _thai_time(rec.get("started_at"))
        rec["_t_end"] = _thai_time(rec.get("ended_at"))
    return render_template("hd_record_view.html", rec=rec, sid=sid,
                           uf_total=uf_total, vit_rows=vit_rows,
                           meds=meds, allergies=allergies)


@hd_bp.route("/food/selftest", methods=["GET"])
def food_selftest():
    """ตรวจสุขภาพ Food Coach บน production (ADMIN_SECRET gate เหมือน force-reset):
    ส่งรูปสังเคราะห์เข้า AI จริง — ไม่มีข้อมูลผู้ป่วย. GET /food/selftest?secret=XXX"""
    import os
    if not os.environ.get("ADMIN_SECRET") or \
            request.args.get("secret", "") != os.environ.get("ADMIN_SECRET", ""):
        return jsonify({"error": "forbidden"}), 403
    import io
    from .patient_engage import analyze_food_photo
    try:
        from PIL import Image, ImageDraw
        im = Image.new("RGB", (640, 480), (245, 238, 220))
        d = ImageDraw.Draw(im)
        d.ellipse((140, 90, 500, 390), fill=(250, 250, 250), outline=(200, 200, 200), width=4)
        d.ellipse((230, 160, 410, 320), fill=(235, 235, 235))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        img = buf.getvalue()
    except Exception as e:
        return jsonify({"ok": False, "err": f"pil:{type(e).__name__}"}), 500
    ans, err = analyze_food_photo(img, {"K": 4.2, "P": 4.8}, detail=True, debug=True)
    return jsonify({"ok": bool(ans), "err": err, "answer": (ans or "")[:400]})


@hd_bp.route("/stats/cancellations", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def stats_cancellations():
    """📊 สถิติขาดฟอก/ยกเลิก/ส่งต่อ — รายเดือนแยกเหตุผล + Top no-show 90 วัน. NEW — อ่านอย่างเดียว."""
    import os, psycopg2
    months = max(1, min(12, _safe_int(request.args.get("months")) or 3))
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"months": [], "top_noshow": []})
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        conn.autocommit = True
        out_months, top_noshow = [], []
        c90 = {"noshow": 0, "referral": 0, "postpone": 0, "other": 0, "total": 0}
        with conn.cursor() as cur:
            cur.execute("""
                SELECT to_char(date_trunc('month', session_date), 'YYYY-MM') AS ym,
                       COALESCE(NULLIF(TRIM(cancel_reason), ''), 'ไม่ระบุเหตุผล') AS reason,
                       COUNT(*)
                FROM hd_sessions
                WHERE status = 'cancelled'
                  AND session_date >= date_trunc('month', CURRENT_DATE) - (%s || ' months')::interval
                GROUP BY 1, 2 ORDER BY 1 DESC, 3 DESC
            """, (months - 1,))
            bym = {}
            for ym, reason, n in cur.fetchall():
                bym.setdefault(ym, {"month": ym, "by_reason": {}, "total": 0})
                bym[ym]["by_reason"][reason] = n
                bym[ym]["total"] += n
            out_months = sorted(bym.values(), key=lambda x: x["month"], reverse=True)

            cur.execute("""
                SELECT COALESCE(NULLIF(TRIM(cancel_reason), ''), 'ไม่ระบุเหตุผล'), COUNT(*)
                FROM hd_sessions
                WHERE status = 'cancelled' AND session_date >= CURRENT_DATE - 90
                GROUP BY 1
            """)
            for reason, n in cur.fetchall():
                c90["total"] += n
                if "ไม่มา" in reason: c90["noshow"] += n
                elif "ส่งต่อ" in reason: c90["referral"] += n
                elif "เลื่อน" in reason: c90["postpone"] += n
                else: c90["other"] += n

            cur.execute("""
                SELECT p.hn, p.patient_name, COUNT(*) AS n, MAX(s.session_date)
                FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                WHERE s.status = 'cancelled' AND s.cancel_reason LIKE %s
                  AND s.session_date >= CURRENT_DATE - 90
                GROUP BY p.hn, p.patient_name
                ORDER BY n DESC, 4 DESC LIMIT 10
            """, ('%ไม่มา%',))
            top_noshow = [{"hn": r[0], "name": r[1], "count": r[2],
                           "last_date": r[3].isoformat() if r[3] else None} for r in cur.fetchall()]
        conn.close()
        return jsonify({"months": out_months, "top_noshow": top_noshow, "last_90d": c90})
    except Exception as e:
        logger.error("stats_cancellations: %s", e)
        return jsonify({"months": [], "top_noshow": [], "error": str(e)})


@hd_bp.route("/sessions/<int:session_id>/restore", methods=["POST"])
@require_role("physician", "nurse", "admin")
def restore_cancelled_session(session_id):
    """↩️ เอากลับ: คืน session ที่ยกเลิกไปเป็น 'พร้อมฟอก' (กรณีกดยกเลิกผิดคน). NEW — ไม่แตะของเดิม."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            try:
                cur.execute("""UPDATE hd_sessions
                               SET status = 'scheduled', ended_at = NULL, cancel_reason = NULL
                               WHERE id = %s AND status = 'cancelled'
                               RETURNING bed_number""", (session_id,))
                row = cur.fetchone()
            except Exception as e:
                conn.rollback()
                conn.close()
                if "ux_hd_sessions_bed_active" in str(e) or "duplicate key" in str(e).lower():
                    return jsonify({"error": "เตียงนี้มีคนไข้รายอื่นลงไปแล้ว — เอากลับไม่ได้ ให้ลงเตียงใหม่"}), 409
                raise
            if not row:
                conn.close()
                return jsonify({"error": "ไม่พบรายการที่ยกเลิก หรือถูกเอากลับไปแล้ว"}), 404
            conn.commit()
        conn.close()
        _beds_cache_bust()
        log_action(user_id=g.get("hd_user_id"), action="session.restore", resource_type="session",
                   resource_id=session_id, new_values={"bed": row[0]}, ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "bed_number": row[0], "message": f"คืนสถานะสำเร็จ — เตียง {row[0]} พร้อมฟอก"})
    except Exception as e:
        logger.error("restore session: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/shift/handover", methods=["POST"])
@require_role("physician", "nurse", "admin")
def shift_handover():
    """สร้างสรุปส่งต่อเวร + ส่ง LINE (optional)."""
    import os
    from .shift_handover import generate_handover_summary
    data = request.get_json(silent=True) or {}
    shift = data.get("shift", "morning")
    send_line = data.get("send_line", False)

    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    summary = generate_handover_summary(db_url, shift)

    if send_line and summary.get("line_message"):
        recipients = get_setting_value("alert_recipients", "")
        push_fn = current_app.config.get("LINE_PUSH_FN")
        if push_fn and recipients:
            for uid in recipients.split(","):
                uid = uid.strip()
                if uid:
                    try:
                        push_fn(uid, summary["line_message"])
                    except Exception as e:
                        logger.warning("handover LINE push failed: %s", e)
            summary["line_sent"] = True

    return jsonify(summary)


# ── Patient Edit (update info) ────────────────────────────

@hd_bp.route("/patients/<hn>", methods=["PUT", "PATCH"])
@require_role("physician", "nurse", "admin")
def update_patient(hn):
    """Update patient info (schedule, VA, dry weight, ESA, etc.)."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    data = request.get_json(silent=True) or {}
    if not data:
        return jsonify({"error": "No data"}), 400

    allowed = {"patient_name", "schedule_days", "vascular_access", "dry_weight",
               "esa_drug", "esa_dose", "primary_diagnosis", "needs_review", "is_active", "default_shift",
               "idwg_limit_pct"}
    if "idwg_limit_pct" in data and data["idwg_limit_pct"] not in ("", None):
        try:
            if not (1.0 <= float(data["idwg_limit_pct"]) <= 10.0):
                raise ValueError
        except (TypeError, ValueError):
            return jsonify({"error": "เกณฑ์น้ำหนักขึ้นต้องอยู่ระหว่าง 1–10 % ของ DW"}), 400
    if "default_shift" in data and data["default_shift"] not in ("", None, "morning", "afternoon", "evening"):
        return jsonify({"error": "default_shift ต้องเป็น morning / afternoon / evening"}), 400
    updates = []
    params = []
    for key in allowed:
        if key in data:
            if key in ("dry_weight", "idwg_limit_pct"):
                updates.append(f"{key} = %s")
                params.append(float(data[key]) if data[key] not in ("", None) else None)
            elif key in ("needs_review", "is_active"):
                updates.append(f"{key} = %s")
                params.append(bool(data[key]))
            else:
                updates.append(f"{key} = %s")
                params.append(data[key])

    if not updates:
        return jsonify({"error": "No valid fields to update"}), 400

    # If schedule_days is being set, clear needs_review
    if "schedule_days" in data and data["schedule_days"]:
        if "needs_review" not in data:
            updates.append("needs_review = FALSE")

    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            sql = f"UPDATE hd_patient_mapping SET {', '.join(updates)} WHERE hn = %s RETURNING id"
            params.append(hn)
            cur.execute(sql, params)
            row = cur.fetchone()
            if not row:
                conn.close()
                return jsonify({"error": f"ไม่พบ HN {hn}"}), 404
            if "dry_weight" in data:
                # keep the active prescription in step and retire DW proposals made against the old value
                try:
                    cur.execute("UPDATE hd_prescriptions SET dry_weight_target = %s, updated_at = NOW() WHERE patient_id = %s AND is_active = TRUE",
                                (float(data["dry_weight"]) if data["dry_weight"] else None, row[0]))
                    from .dw_autopilot import CREATE_SQL as _DW_SQL, supersede_stale
                    cur.execute(_DW_SQL)
                    supersede_stale(cur)
                except Exception as e:
                    logger.warning("patient.update dw sync: %s", e)
        conn.commit()
        conn.close()

        log_action(user_id=g.get("hd_user_id"), action="patient.update",
                   resource_type="patient", resource_id=hn,
                   ip_address=request.remote_addr or "")
        return jsonify({"success": True, "hn": hn, "updated": list(data.keys())})
    except Exception as e:
        logger.error("update_patient error: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/patients/needs-review", methods=["GET"])
@require_role("physician", "nurse", "admin")
def patients_needs_review():
    """List patients that need data review (incomplete info)."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"patients": []})
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""
                SELECT hn, patient_name, schedule_days, vascular_access,
                       dry_weight, esa_drug, registered_by, needs_review
                FROM hd_patient_mapping
                WHERE is_active = TRUE
                  AND (needs_review = TRUE
                       OR schedule_days IS NULL OR schedule_days = ''
                       OR vascular_access IS NULL OR vascular_access = '')
                ORDER BY hn
            """)
            rows = cur.fetchall()
        conn.close()

        patients = []
        for r in rows:
            missing = []
            if not r[2]:
                missing.append("ตารางฟอก")
            if not r[3]:
                missing.append("Vascular Access")
            if not r[4]:
                missing.append("Dry Weight")
            if not r[5]:
                missing.append("ESA")
            patients.append({
                "hn": r[0], "name": r[1],
                "schedule_days": r[2], "vascular_access": r[3],
                "dry_weight": float(r[4]) if r[4] else None,
                "esa_drug": r[5],
                "registered_by": r[6],
                "missing_fields": missing,
            })
        return jsonify({"patients": patients, "total": len(patients)})
    except Exception as e:
        logger.error("patients_needs_review error: %s", e)
        return jsonify({"patients": [], "error": str(e)})


# ── ESA History for Patient ───────────────────────────────

@hd_bp.route("/patients/<hn>/esa-history", methods=["GET"])
@require_role("physician", "nurse", "admin")
def patient_esa_history(hn):
    """Get last 10 ESA injection + Hb/Hct records for a patient."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"records": [], "prescribed": {}})
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            # Get prescribed ESA info
            cur.execute(
                "SELECT esa_drug, esa_dose FROM hd_patient_mapping WHERE hn = %s",
                (hn,)
            )
            prow = cur.fetchone()
            prescribed = {"esa_drug": prow[0] if prow else None,
                          "esa_dose": prow[1] if prow else None}
            # 5 ธ.ค. 2569 (ESA ระบบเดียว): ชื่อยา + ขนาดต่อครั้ง จากพจนานุกรมกลาง → หน้ารอบฟอกเลือกยา/ขนาดได้ถูกแม้ค่าที่เก็บเป็นรหัส
            # ช่องเดิม esa_drug / esa_dose ไม่เปลี่ยน · อ่านไม่ได้ = ไม่ใส่ ("esa": None) หน้ารอบฟอกทำงานแบบเดิม
            prescribed["esa"] = None
            if prow:
                try:
                    from hd_module import esa_catalog as _esa_cat
                    cur.execute("SELECT esa_per_week FROM hd_patient_mapping WHERE hn = %s", (hn,))
                    _epr = cur.fetchone()
                    prescribed["esa"] = _esa_cat.describe(
                        prow[0], prow[1], float(_epr[0]) if _epr and _epr[0] is not None else None)
                except Exception as _esa_e:  # noqa: BLE001
                    conn.rollback()
                    logger.info("esa history: ESA view skipped (%s)", type(_esa_e).__name__)

            # Get last 10 sessions with ESA/lab data
            cur.execute("""
                SELECT s.session_date, s.esa_given, s.esa_drug_given,
                       s.esa_dose_given, s.esa_route, s.esa_skip_reason,
                       s.hb_value, s.hct_value, s.shift
                FROM hd_sessions s
                JOIN hd_patient_mapping p ON p.id = s.patient_id
                WHERE p.hn = %s AND s.status = 'completed'
                ORDER BY s.session_date DESC, s.started_at DESC
                LIMIT 10
            """, (hn,))
            rows = cur.fetchall()

            # Hb/Hct ล่าสุดจากระบบแล็บรวมทุกแหล่ง (hd_labs VIEW) — สำหรับ auto-fill (additive, ล้มได้ไม่กระทบของเดิม)
            latest_lab = None
            try:
                cur.execute("""SELECT l.lab_date, l.hb, l.hct
                               FROM hd_labs l JOIN hd_patient_mapping p ON p.id = l.patient_id
                               WHERE p.hn = %s AND (l.hb IS NOT NULL OR l.hct IS NOT NULL)
                               ORDER BY l.lab_date DESC NULLS LAST LIMIT 1""", (hn,))
                lr = cur.fetchone()
                if lr:
                    latest_lab = {"date": lr[0].isoformat() if lr[0] else None,
                                  "hb": float(lr[1]) if lr[1] is not None else None,
                                  "hct": float(lr[2]) if lr[2] is not None else None}
            except Exception as _ll_err:
                logger.warning("esa-history latest_lab: %s", _ll_err)

            # ข้อเสนอปรับ dose ที่ค้างอยู่จาก ESA Autopilot (additive — ล้มได้ไม่กระทบของเดิม)
            pending_proposal = None
            try:
                cur.execute("""SELECT e.action, e.proposed_dose, e.current_dose, e.rationale, e.hb, e.hb_date
                               FROM hd_esa_proposals e JOIN hd_patient_mapping p ON p.id = e.patient_id
                               WHERE p.hn = %s AND e.status = 'pending'
                               ORDER BY e.created_at DESC LIMIT 1""", (hn,))
                pp = cur.fetchone()
                if pp:
                    pending_proposal = {"action": pp[0], "proposed_dose": pp[1], "current_dose": pp[2],
                                        "rationale": pp[3],
                                        "hb": float(pp[4]) if pp[4] is not None else None,
                                        "hb_date": pp[5].isoformat() if pp[5] else None}
            except Exception as _pp_err:
                logger.warning("esa-history pending_proposal: %s", _pp_err)
        conn.close()

        records = []
        for r in rows:
            records.append({
                "date": str(r[0]) if r[0] else None,
                "esa_given": r[1],
                "esa_drug": r[2], "esa_dose": r[3],
                "esa_route": r[4], "esa_skip_reason": r[5],
                "hb": float(r[6]) if r[6] else None,
                "hct": float(r[7]) if r[7] else None,
                "shift": r[8],
            })
        return jsonify({"records": records, "prescribed": prescribed, "latest_lab": latest_lab,
                        "pending_proposal": pending_proposal})
    except Exception as e:
        logger.error("patient_esa_history error: %s", e)
        return jsonify({"records": [], "prescribed": {}, "error": str(e)})


# ══════════════════════════════════════════════════════════
# HD FLOWSHEET — Full HD Monitoring Sheet
# ══════════════════════════════════════════════════════════

def flowsheet_entries(conn, session_id):
    """Sheet rows + vitals/UF recorded elsewhere, merged into 30-min slots.

    Shared by GET /flowsheet and the daily-record PDF. Returns (entries, srow)
    where srow = (uf_goal, pre_hd_note, started_at, patient_name, hn, va).
    """
    if True:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, slot_time, recorded_at,
                       sbp, dbp, pr, rr, temp, spo2,
                       bfr, vp, tmp, ap, conductivity, dialysate_temp,
                       ufr, total_uf, remark, dfr
                FROM hd_flowsheet
                WHERE session_id = %s
                ORDER BY slot_time, recorded_at
            """, (session_id,))
            rows = cur.fetchall()
            # Get session info
            cur.execute("""
                SELECT s.uf_goal, s.pre_hd_note, s.started_at,
                       p.patient_name, p.hn, p.vascular_access
                FROM hd_sessions s
                JOIN hd_patient_mapping p ON p.id = s.patient_id
                WHERE s.id = %s
            """, (session_id,))
            srow = cur.fetchone()
            # duration_hours จากใบสั่งฟอกล่าสุด — เสริมเท่านั้น ห้ามทำให้หน้า Sheet ล้ม
            # (ไม่ใช้ SAVEPOINT เพราะ route PDF เรียกด้วย conn.autocommit=True)
            if srow is not None:
                dur_h = 4.0
                try:
                    cur.execute("""SELECT r.duration_hours FROM hd_prescriptions r
                                   JOIN hd_sessions s ON s.patient_id = r.patient_id AND s.id = %s
                                   WHERE r.is_active = TRUE ORDER BY r.id DESC LIMIT 1""", (session_id,))
                    dr = cur.fetchone()
                    if dr and dr[0]:
                        dur_h = float(dr[0])
                except Exception as de:
                    try:
                        conn.rollback()   # อ่านอย่างเดียว — เคลียร์ transaction ที่พังเท่านั้น
                    except Exception:
                        pass
                    logger.warning("flowsheet duration lookup failed: %s", de)
                # 25 พ.ย. 2569: ชั่วโมงที่พยาบาลตั้งเองใน UF Planner ('[แผนฟอก X ชม.]' ใน notes) ชนะใบสั่งฟอก
                try:
                    cur.execute("SELECT notes FROM hd_sessions WHERE id = %s", (session_id,))
                    _nr = cur.fetchone()
                    _ph = _plan_hours_from_notes(_nr[0] if _nr else None)
                    if _ph:
                        dur_h = _ph
                except Exception:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                srow = tuple(srow) + (dur_h,)
                # 24 พ.ย. 2569: น้ำหนักแห้ง + สถานะรอบ ให้ Sheet ใช้สมอง UF ตัวเดียวกับหน้ารอบฟอก (index 7, 8)
                dw_v, st_v = None, None
                try:
                    cur.execute("""SELECT p.dry_weight, s.status FROM hd_sessions s
                                   JOIN hd_patient_mapping p ON p.id = s.patient_id WHERE s.id = %s""", (session_id,))
                    xr = cur.fetchone()
                    if xr:
                        dw_v = float(xr[0]) if xr[0] is not None else None
                        st_v = xr[1]
                except Exception as xe:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    logger.warning("flowsheet dw lookup failed: %s", xe)
                srow = srow + (dw_v, st_v)
            # Everything recorded elsewhere for this session (session page,
            # quick "วัด BP" on the dashboard, UF button) — merged into slots below
            cur.execute("""SELECT sbp, dbp, heart_rate, temperature, spo2, recorded_at
                           FROM hd_vital_signs WHERE session_id = %s AND recorded_at IS NOT NULL
                           ORDER BY recorded_at""", (session_id,))
            vrows = cur.fetchall()
            try:
                cur.execute("""SELECT uf_removed, uf_rate, recorded_at FROM hd_uf_records
                               WHERE session_id = %s AND recorded_at IS NOT NULL ORDER BY recorded_at""",
                            (session_id,))
                urows = cur.fetchall()
            except Exception:
                conn.rollback()
                urows = []

        entries = []
        for r in rows:
            entries.append({
                "id": r[0], "slot_time": r[1],
                "recorded_at": (r[2].isoformat() + "Z") if r[2] else None,
                "sbp": r[3], "dbp": r[4], "pr": r[5], "rr": r[6],
                "temp": float(r[7]) if r[7] else None,
                "spo2": r[8],
                "bfr": r[9], "vp": r[10], "tmp": r[11], "ap": r[12],
                "conductivity": float(r[13]) if r[13] else None,
                "dialysate_temp": float(r[14]) if r[14] else None,
                "ufr": r[15], "total_uf": r[16],
                "remark": r[17],
                "dfr": r[18] if len(r) > 18 else None,
            })

        # ── Merge: vitals / UF recorded on the session page land in the sheet ──
        started = srow[2] if srow else None
        if started:
            from datetime import timedelta
            by_slot = {e["slot_time"]: e for e in entries}

            def slot_for(ts):
                """Same 30-min grid the sheet page draws: start rounded (<15 → :00, else :30)."""
                thai_start = started + timedelta(hours=7)
                base = thai_start.replace(second=0, microsecond=0,
                                          minute=0 if thai_start.minute < 15 else 30)
                delta = (ts + timedelta(hours=7)) - base
                idx = int(round(delta.total_seconds() / 1800.0))
                idx = max(0, min(idx, 11))
                t = base + timedelta(minutes=30 * idx)
                return t.strftime("%H:%M")

            for sbp, dbp, hr, temp, spo2, rec in vrows:
                st = slot_for(rec)
                e = by_slot.get(st)
                if e is None:
                    e = {"id": None, "slot_time": st, "recorded_at": rec.isoformat() + "Z",
                         "sbp": None, "dbp": None, "pr": None, "rr": None, "temp": None, "spo2": None,
                         "bfr": None, "vp": None, "tmp": None, "ap": None, "conductivity": None,
                         "dialysate_temp": None, "ufr": None, "total_uf": None, "remark": None, "dfr": None}
                    by_slot[st] = e
                    entries.append(e)
                # latest reading in the slot wins for fields the sheet row doesn't have
                if sbp is not None:
                    e["sbp"], e["dbp"] = sbp, dbp
                if hr is not None:
                    e["pr"] = hr
                if temp is not None and e.get("temp") is None:
                    e["temp"] = float(temp)
                if spo2 is not None and e.get("spo2") is None:
                    e["spo2"] = spo2
                e["synced"] = True
            for uf_removed, uf_rate, rec in urows:
                st = slot_for(rec)
                e = by_slot.get(st)
                if e is None:
                    e = {"id": None, "slot_time": st, "recorded_at": rec.isoformat() + "Z",
                         "sbp": None, "dbp": None, "pr": None, "rr": None, "temp": None, "spo2": None,
                         "bfr": None, "vp": None, "tmp": None, "ap": None, "conductivity": None,
                         "dialysate_temp": None, "ufr": None, "total_uf": None, "remark": None, "dfr": None}
                    by_slot[st] = e
                    entries.append(e)
                if uf_removed is not None and (e.get("total_uf") is None or uf_removed > (e.get("total_uf") or 0)):
                    e["total_uf"] = int(uf_removed)
                if uf_rate is not None and e.get("ufr") is None:
                    e["ufr"] = int(uf_rate)
                e["synced"] = True
            entries.sort(key=lambda e: e["slot_time"])
        return entries, srow


@hd_bp.route("/sessions/<int:session_id>/flowsheet", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def get_flowsheet(session_id):
    """Get all flowsheet entries for a session."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"rows": []})
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        try:
            entries, srow = flowsheet_entries(conn, session_id)
            # เป้า/เวลาที่ปรับบนเครื่องล่าสุด (จากปุ่มบันทึก UF ทุกหน้า) — Sheet แสดงบรรทัดแผนเดียวกัน
            uf_adj = None
            try:
                from .uf_watch import latest_adjustment as _lat
                with conn.cursor() as _c:
                    _t, _e = _lat(_c, session_id)
                if _t or _e:
                    uf_adj = {"target": int(_t) if _t else None, "extend": int(_e or 0)}
            except Exception as ae:
                try:
                    conn.rollback()
                except Exception:
                    pass
                logger.debug("flowsheet uf_adj: %s", ae)
        finally:
            conn.close()

        return jsonify({
            "rows": entries,
            "session": {
                "uf_goal": int(srow[0]) if srow and srow[0] is not None else 2000,
                "pre_hd_note": srow[1] if srow else None,
                "started_at": srow[2].isoformat() if srow and srow[2] else None,
                "patient_name": srow[3] if srow else None,
                "hn": srow[4] if srow else None,
                "va": srow[5] if srow else None,
                "duration_hours": float(srow[6]) if srow and len(srow) > 6 and srow[6] else 4,
                "dry_weight": srow[7] if srow and len(srow) > 7 else None,
                "status": srow[8] if srow and len(srow) > 8 else None,
                "uf_adj": uf_adj,
            } if srow else {},
        })
    except Exception as e:
        logger.error("get_flowsheet error: %s", e)
        return jsonify({"rows": [], "error": str(e)})


@hd_bp.route("/sessions/<int:session_id>/flowsheet", methods=["POST"])
@require_role("physician", "nurse", "admin")
def save_flowsheet_row(session_id):
    """Save one flowsheet row (insert or update by slot_time)."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503

    data = request.get_json(silent=True) or {}
    slot_time = data.get("slot_time", "")
    if not slot_time:
        return jsonify({"error": "slot_time required"}), 400
    # 1 ธ.ค. 2569 (อนุมัติ ค): idempotency — คิว offline ส่งซ้ำ/กดซ้ำ → คืนผลเดิม ไม่ประมวลผลซ้ำ
    _ikey = _idem_key(data)
    _dup = _idem_check_conn(session_id, _ikey)
    if _dup:
        return jsonify(_dup), 201
    # (หลังเช็คส่งซ้ำ: คำขอซ้ำคืนผลเดิมเสมอ)
    # 3 ธ.ค. 2569: ค่า BP/PR นอกช่วงที่ฐานข้อมูลรับ → แจ้งพยาบาลทันที (เดิมบันทึก Sheet ได้แต่ BP ไม่เข้าไทม์ไลน์/แจ้งเตือน แบบเงียบ)
    from .record_core import vital_range_error as _vre
    _verr = _vre(data.get("sbp"), data.get("dbp"), data.get("pr"))
    if _verr:
        return jsonify({"error": _verr}), 400

    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            # Check if row exists for this slot_time
            # 1 ธ.ค. 2569: อ่านค่า BP/PR เดิม + vital_id ที่ผูกไว้ เพื่อให้การแก้ช่องเดิม "แก้แถว vital เดิม" ไม่แทรกซ้ำ
            cur.execute("SAVEPOINT sp_sheet_lookup")
            try:
                cur.execute("""SELECT id, sbp, dbp, pr, vital_id FROM hd_flowsheet
                               WHERE session_id = %s AND slot_time = %s""", (session_id, slot_time))
                existing = cur.fetchone()
                cur.execute("RELEASE SAVEPOINT sp_sheet_lookup")
            except Exception:   # ยังไม่มีคอลัมน์ vital_id (ก่อน boot-fix) → แบบเดิม
                cur.execute("ROLLBACK TO SAVEPOINT sp_sheet_lookup")
                cur.execute("""SELECT id, sbp, dbp, pr, NULL FROM hd_flowsheet
                               WHERE session_id = %s AND slot_time = %s""", (session_id, slot_time))
                existing = cur.fetchone()
            prev_bp = (existing[1], existing[2], existing[3]) if existing else (None, None, None)
            linked_vital = existing[4] if existing else None

            params = {
                "sbp": data.get("sbp"), "dbp": data.get("dbp"),
                "pr": data.get("pr"), "rr": data.get("rr"),
                "temp": data.get("temp"), "spo2": data.get("spo2"),
                "bfr": data.get("bfr"), "vp": data.get("vp"),
                "tmp": data.get("tmp"), "ap": data.get("ap"),
                "conductivity": data.get("conductivity"),
                "dialysate_temp": data.get("dialysate_temp"),
                "ufr": data.get("ufr"), "total_uf": data.get("total_uf"),
                "remark": data.get("remark"),
                "dfr": data.get("dfr"),
            }

            if existing:
                # Update — only non-null fields
                sets = []
                vals = []
                for k, v in params.items():
                    if v is not None:
                        sets.append(f"{k} = %s")
                        vals.append(v)
                if sets:
                    sets.append("recorded_at = NOW()")
                    vals.append(existing[0])
                    cur.execute(
                        f"UPDATE hd_flowsheet SET {', '.join(sets)} WHERE id = %s",
                        vals
                    )
                row_id = existing[0]
            else:
                # Insert
                cur.execute("""
                    INSERT INTO hd_flowsheet
                        (session_id, slot_time, sbp, dbp, pr, rr, temp, spo2,
                         bfr, vp, tmp, ap, conductivity, dialysate_temp,
                         ufr, total_uf, remark, nurse_id, dfr)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    RETURNING id
                """, (
                    session_id, slot_time,
                    params["sbp"], params["dbp"], params["pr"], params["rr"],
                    params["temp"], params["spo2"],
                    params["bfr"], params["vp"], params["tmp"], params["ap"],
                    params["conductivity"], params["dialysate_temp"],
                    params["ufr"], params["total_uf"],
                    params["remark"], g.get("hd_user_id"), params["dfr"],
                ))
                row_id = cur.fetchone()[0]

            # Also update session actual_uf to latest total_uf
            if params["total_uf"]:
                cur.execute(
                    "UPDATE hd_sessions SET actual_uf = %s WHERE id = %s",
                    (params["total_uf"], session_id)
                )

            # Mirror to hd_vital_signs so the session page timeline + dashboard see it
            # 1 ธ.ค. 2569: 1 ช่องเวลา = 1 แถว vital — แก้ช่องเดิม (เติม BFR/UF ทีหลัง หรือแก้ BP) → UPDATE แถวที่ผูกไว้
            # เดิม INSERT ใหม่ทุกครั้งที่บันทึกช่องที่มี SBP → BP ซ้ำหลายแถวเวลาใกล้กัน (พยาบาลแจ้ง 1 ธ.ค.)
            alert = None
            def _bpn(v):
                try:
                    return int(float(v)) if v not in (None, "") else None
                except (TypeError, ValueError):
                    return v
            bp_changed = tuple(_bpn(x) for x in (params["sbp"], params["dbp"], params["pr"])) != tuple(_bpn(x) for x in prev_bp)
            if params["sbp"]:
                cur.execute("SAVEPOINT sp_sheet_vital")
                try:
                    from .record_core import record_vital as _rc_vital, update_vital as _rc_update, norm_source as _rc_src
                    _src = _rc_src(data.get("source") or "sheet")
                    vid = None
                    if linked_vital and _rc_update(cur, linked_vital, session_id, sbp=params["sbp"], dbp=params["dbp"], hr=params["pr"],
                                                   temp=params["temp"], spo2=params["spo2"], source=_src):
                        vid = linked_vital
                    if vid is None:
                        _rv = _rc_vital(cur, session_id, phase="intra", sbp=params["sbp"], dbp=params["dbp"], hr=params["pr"],
                                        temp=params["temp"], spo2=params["spo2"], nurse_id=_safe_int(g.get("hd_user_id")), source=_src)
                        vid = _rv["id"]
                        bp_changed = bool(_rv["created"])
                        try:
                            cur.execute("UPDATE hd_flowsheet SET vital_id = %s WHERE id = %s", (vid, row_id))
                        except Exception:
                            pass   # คอลัมน์ยังไม่มี → ครั้งหน้าแทรกใหม่แบบเดิม
                    cur.execute("RELEASE SAVEPOINT sp_sheet_vital")
                except Exception as ve:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_sheet_vital")
                    logger.warning("sheet→vital mirror failed: %s", ve)
                # Same rules + LINE as the session page / quick BP — เฉพาะเมื่อค่า BP/PR เปลี่ยน (ไม่เตือนซ้ำตอนเติมค่าเครื่อง)
                if bp_changed:
                    new_alerts = _process_vital_alerts(cur, session_id, sbp=params["sbp"], dbp=params["dbp"],
                                                       hr=params["pr"], spo2=params["spo2"], temp=params["temp"])
                    if new_alerts:
                        worst = sorted(new_alerts, key=lambda a: 0 if a["severity"] == "critical" else 1)[0]
                        alert = {"severity": worst["severity"], "title": worst["title"]}

            # Mirror UF to hd_uf_records so the session page UF progress updates
            # 16 พ.ย. 2569: ใช้ค่ารวมของแถวช่องเวลานั้น (ไม่ใช่เฉพาะช่องที่เพิ่งพิมพ์) และ 1 ช่องเวลา = 1 record
            # เดิมบันทึกแค่ UFR → แทรก UF removed = 0, แก้ช่องเดิมซ้ำ → แทรกเพิ่ม → กราฟขึ้นลง + เตือนอัตราเกินผิด
            uf_watch = None
            if params["total_uf"] is not None or params["ufr"] is not None:
                cur.execute("SAVEPOINT sp_sheet_uf")
                try:
                    cur.execute("SELECT total_uf, ufr FROM hd_flowsheet WHERE id = %s", (row_id,))
                    fr = cur.fetchone()
                    tot = fr[0] if fr else None
                    if tot is not None and float(tot) > 0:
                        removed = int(float(tot))
                        rate = int(float(fr[1])) if fr[1] is not None else 0
                        cur.execute("SELECT uf_goal, started_at, status FROM hd_sessions WHERE id = %s", (session_id,))
                        gr = cur.fetchone()
                        goal = int(gr[0]) if gr and gr[0] else 0
                        # 24 พ.ย. 2569: ระบบ UF เดียวกันทั้ง 3 หน้า —
                        #  • "เหลือ" ที่พยาบาลกรอก/ระบบคำนวณ ใช้ค่านั้น (ไม่ใช่ goal−removed เสมอ)
                        #  • เวลาบันทึก = เวลาของช่อง (ไม่ใช่เวลากดบันทึก) → กราฟ/ไทม์ไลน์หน้ารอบฟอกตรงช่อง
                        #  • เป้า/เวลาที่ปรับบนเครื่อง (target=/extend=) เก็บใน notes ให้ UF Watch เหมือนปุ่มบันทึก UF
                        try:
                            rem_ml = int(float(data.get("uf_remaining")))
                            if rem_ml < 0:
                                raise ValueError
                        except (TypeError, ValueError):
                            rem_ml = max(goal - removed, 0) if goal else 0
                        slot_ts = _parse_entry_time(slot_time, anchor_utc=(gr[1] if gr else None))
                        try:
                            _mt = int(float(data.get("machine_target") or 0))
                            _ex = int(float(data.get("extend_min") or 0))
                        except (TypeError, ValueError):
                            _mt, _ex = 0, 0
                        _adj = ";".join(x for x in (f"target={_mt}" if 0 < _mt <= 10000 else "",
                                                    f"extend={_ex}" if 0 < _ex <= 240 else "") if x)
                        notes_v = f"sheet;{_adj}" if _adj else "sheet"
                        # 1 ธ.ค. 2569: ทางกลาง record_core — 1 ช่องเวลา = 1 แถว (UPDATE ถ้ามี)
                        from .record_core import record_uf as _rc_uf
                        _rc_uf(cur, session_id, uf_removed=removed, uf_rate=rate, uf_remaining=rem_ml, recorded_at=slot_ts,
                               slot_time=slot_time, notes=notes_v, nurse_id=_safe_int(g.get("hd_user_id")),
                               source=(data.get("source") or "sheet"))
                        # actual_uf = ค่าสะสมสูงสุดของรอบ (แก้ช่องเก่าไม่ทำให้ถอยหลัง) — กติกาเดียวกับ UF Watch
                        cur.execute("""UPDATE hd_sessions SET actual_uf = (SELECT MAX(uf_removed) FROM hd_uf_records
                                       WHERE session_id = %s AND uf_removed > 0) WHERE id = %s""", (session_id, session_id))
                        if gr and gr[2] == "in_progress":
                            try:
                                from .uf_watch import for_session as _ufw
                                uf_watch = _ufw(cur, session_id, _uf_watch_limits())
                                _uf_idh_alert(cur, session_id, uf_watch)
                            except Exception as we:
                                logger.warning("sheet uf watch: %s", we)
                    cur.execute("RELEASE SAVEPOINT sp_sheet_uf")
                except Exception as ue:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_sheet_uf")
                    logger.warning("sheet→uf mirror failed: %s", ue)

        conn.commit()
        conn.close()

        # Return the previous row for auto-fill
        prev_row = None
        try:
            conn2 = psycopg2.connect(db_url, connect_timeout=5)
            with conn2.cursor() as cur2:
                cur2.execute("""
                    SELECT bfr, vp, tmp, ap, conductivity, dialysate_temp, ufr
                    FROM hd_flowsheet
                    WHERE session_id = %s AND slot_time < %s
                    ORDER BY slot_time DESC LIMIT 1
                """, (session_id, slot_time))
                pr = cur2.fetchone()
                if pr:
                    prev_row = {"bfr": pr[0], "vp": pr[1], "tmp": pr[2],
                                "ap": pr[3], "conductivity": float(pr[4]) if pr[4] else None,
                                "dialysate_temp": float(pr[5]) if pr[5] else None,
                                "ufr": pr[6]}
            conn2.close()
        except Exception:
            pass

        log_action(user_id=g.get("hd_user_id"), action="flowsheet.save",
                   resource_type="flowsheet", resource_id=row_id,
                   new_values={"session_id": session_id, "slot_time": slot_time},
                   ip_address=request.remote_addr or "")

        _resp = {
            "id": row_id, "slot_time": slot_time,
            "saved": True, "alert": alert,
            "prev_row": prev_row,
            "watch": uf_watch,
        }
        _idem_store_conn(session_id, _ikey, "flowsheet", _resp)
        return jsonify(_resp), 201
    except Exception as e:
        logger.error("save_flowsheet error: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/sessions/<int:session_id>/pre-hd-note", methods=["PUT"])
@require_role("physician", "nurse", "admin")
def save_pre_hd_note(session_id):
    """Save Pre-HD Note."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    data = request.get_json(silent=True) or {}
    note = data.get("note", "")
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("UPDATE hd_sessions SET pre_hd_note = %s WHERE id = %s",
                        (note, session_id))
        conn.commit()
        conn.close()
        return jsonify({"saved": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ── F3: Kt/V Calculator ──────────────────────────────────

@hd_bp.route("/calculator/kt-v", methods=["POST"])
@require_role("physician", "nurse", "admin")
def calculate_kt_v_endpoint():
    """คำนวณ Kt/V + URR จาก Pre/Post BUN + weights."""
    from .kt_v_calculator import calculate_kt_v
    data = request.get_json(silent=True) or {}
    result = calculate_kt_v(
        pre_bun=float(data.get("pre_bun", 0)),
        post_bun=float(data.get("post_bun", 0)),
        duration_hours=float(data.get("duration_hours", 4)),
        pre_weight=float(data.get("pre_weight", 0)),
        post_weight=float(data.get("post_weight", 0)),
    )
    return jsonify(result)


# ── F4: EPO Response — redirects to full epo_dashboard ───

@hd_bp.route("/epo/response/<hn>", methods=["GET"])
@require_role("physician", "admin")
def epo_response(hn):
    """Redirect to full EPO dashboard (F10)."""
    return redirect(url_for("hd.epo_dashboard", hn=hn))


# ── F5: QR Check-in ──────────────────────────────────────

@hd_bp.route("/qr/beds", methods=["GET"])
def qr_all_beds():
    """สร้างหน้าพิมพ์ QR Code ทุกเตียง — no auth needed (page is for printing)."""
    from .qr_checkin import generate_all_bed_qr_page
    html = generate_all_bed_qr_page(HdConfig.TOTAL_BEDS)
    return make_response(html)


@hd_bp.route("/qr/bed/<int:bed_number>", methods=["GET"])
@require_role("physician", "nurse", "admin")
def qr_single_bed(bed_number):
    """สร้าง QR data สำหรับเตียงเดียว."""
    from .qr_checkin import generate_bed_qr_data
    return jsonify(generate_bed_qr_data(bed_number))


@hd_bp.route("/qr/checkin-data/<int:bed_number>", methods=["GET"])
@require_role("physician", "nurse", "admin")
def qr_checkin_data(bed_number):
    """QR Check-in V2: ดึงข้อมูลคนไข้ที่นัดเตียงนี้วันนี้ + ประวัติฟอกครั้งก่อน."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    today = _thai_today()
    shift = request.args.get("shift", "")
    if not shift:
        h = _thai_now().hour
        shift = "morning" if h < 12 else ("afternoon" if h < 18 else "evening")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        result = {"bed": bed_number, "today": today.isoformat(), "shift": shift, "patient": None, "last_session": None}
        with conn.cursor() as cur:
            # 1. Find scheduled/in_progress session for this bed today
            cur.execute("""SELECT s.id, s.status, s.patient_id, p.hn, p.patient_name,
                                  p.vascular_access, p.dry_weight, p.date_of_birth, p.schedule_days,
                                  p.gender, p.allergies
                           FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                           WHERE s.bed_number = %s AND s.session_date = %s
                             AND (s.shift = %s OR s.shift IS NULL)
                             AND s.status IN ('scheduled', 'in_progress')
                           ORDER BY CASE s.status WHEN 'in_progress' THEN 0 ELSE 1 END
                           LIMIT 1""", (bed_number, today.isoformat(), shift))
            row = cur.fetchone()

            if not row:
                # Try any shift
                cur.execute("""SELECT s.id, s.status, s.patient_id, p.hn, p.patient_name,
                                      p.vascular_access, p.dry_weight, p.date_of_birth, p.schedule_days,
                                      p.gender, p.allergies
                               FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                               WHERE s.bed_number = %s AND s.session_date = %s
                                 AND s.status IN ('scheduled', 'in_progress')
                               LIMIT 1""", (bed_number, today.isoformat()))
                row = cur.fetchone()

            if row:
                sid, status, pid, hn, name = row[0], row[1], row[2], row[3], row[4]
                age = None
                if row[7] and today:
                    dob = row[7]
                    age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))

                result["patient"] = {
                    "session_id": sid, "status": status, "hn": hn, "name": name,
                    "va": row[5], "dry_weight": float(row[6]) if row[6] else None,
                    "age": age, "gender": row[9], "schedule": row[8], "allergies": row[10],
                }

                # 2. Last completed session for this patient
                cur.execute("""SELECT s.session_date, s.pre_weight, s.post_weight, s.actual_uf,
                                      s.hb_value, s.kt_v, s.bed_number,
                                      (SELECT sbp||'/'||dbp FROM hd_vital_signs
                                       WHERE session_id=s.id AND phase='pre' AND sbp>0
                                       ORDER BY recorded_at LIMIT 1) as pre_bp
                               FROM hd_sessions s
                               WHERE s.patient_id = %s AND s.status = 'completed'
                               ORDER BY s.session_date DESC, s.id DESC LIMIT 1""", (pid,))
                last = cur.fetchone()
                if last:
                    result["last_session"] = {
                        "date": last[0].isoformat() if last[0] else None,
                        "pre_weight": float(last[1]) if last[1] else None,
                        "post_weight": float(last[2]) if last[2] else None,
                        "actual_uf": last[3], "hb": float(last[4]) if last[4] else None,
                        "kt_v": float(last[5]) if last[5] else None,
                        "bed": last[6], "pre_bp": last[7],
                    }

                # 3. Active dialyzer
                cur.execute("""SELECT dialyzer_type, reuse_count, max_reuse
                               FROM hd_dialyzer_tracking
                               WHERE patient_id = %s AND status = 'active'
                               ORDER BY id DESC LIMIT 1""", (pid,))
                dz = cur.fetchone()
                if dz:
                    result["dialyzer"] = {"type": dz[0], "reuse": dz[1], "max": dz[2]}

                # 4. Last heparin
                cur.execute("""SELECT a.protocol, a.loading_dose, a.maintenance_dose
                               FROM hd_anticoagulation a
                               JOIN hd_sessions s ON s.id = a.session_id
                               WHERE s.patient_id = %s ORDER BY a.recorded_at DESC LIMIT 1""", (pid,))
                hep = cur.fetchone()
                if hep:
                    result["heparin"] = {"protocol": hep[0], "loading": hep[1], "maintenance": hep[2]}

                # 5. Machine on this bed
                cur.execute("""SELECT brand, model, serial_number
                               FROM hd_equipment WHERE bed_number = %s
                                 AND equipment_type = 'dialysis_machine' AND status = 'active'
                               LIMIT 1""", (bed_number,))
                mc = cur.fetchone()
                if mc:
                    result["machine"] = {"brand": mc[0], "model": mc[1], "serial": mc[2]}

        conn.close()
        return jsonify(result)
    except Exception as e:
        logger.error("checkin-data error: %s", e)
        return jsonify({"error": str(e)}), 500


# ── F8: Monthly Report ───────────────────────────────────

@hd_bp.route("/report/monthly-summary", methods=["GET"])
@require_role("physician", "admin")
def monthly_summary_report():
    """สร้างรายงานประจำเดือน."""
    import os
    from datetime import timedelta
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503

    month = request.args.get("month")  # YYYY-MM format
    if not month:
        # Default: last month
        now = datetime.now(timezone.utc)
        first_of_month = now.replace(day=1)
        last_month = first_of_month - timedelta(days=1)
        month = last_month.strftime("%Y-%m")

    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        report = {"month": month}

        # Total sessions
        with conn.cursor() as cur:
            cur.execute("""
                SELECT COUNT(*),
                       COUNT(CASE WHEN status='completed' THEN 1 END),
                       COUNT(CASE WHEN status='cancelled' THEN 1 END),
                       AVG(actual_uf) FILTER (WHERE actual_uf>0),
                       COUNT(DISTINCT patient_id)
                FROM hd_sessions
                WHERE TO_CHAR(started_at, 'YYYY-MM') = %s
            """, (month,))
            r = cur.fetchone()
            report["sessions"] = {
                "total": r[0], "completed": r[1], "cancelled": r[2],
                "avg_uf": round(r[3] or 0), "unique_patients": r[4],
            }

        # Alert stats
        with conn.cursor() as cur:
            cur.execute("""
                SELECT severity, COUNT(*)
                FROM hd_clinical_alerts
                WHERE TO_CHAR(created_at, 'YYYY-MM') = %s
                GROUP BY severity
            """, (month,))
            alerts = {}
            for r in cur.fetchall():
                alerts[r[0]] = r[1]
            report["alerts"] = alerts

        # Vital signs summary
        with conn.cursor() as cur:
            cur.execute("""
                SELECT AVG(sbp)::int, AVG(dbp)::int, AVG(heart_rate)::int,
                       MIN(sbp), MAX(sbp), COUNT(*)
                FROM hd_vital_signs v
                JOIN hd_sessions s ON s.id = v.session_id
                WHERE TO_CHAR(s.started_at, 'YYYY-MM') = %s AND sbp > 0
            """, (month,))
            r = cur.fetchone()
            report["vitals"] = {
                "avg_sbp": r[0], "avg_dbp": r[1], "avg_hr": r[2],
                "min_sbp": r[3], "max_sbp": r[4], "total_readings": r[5],
            }

        # IDH rate (SBP < 90 during session)
        with conn.cursor() as cur:
            cur.execute("""
                SELECT COUNT(DISTINCT v.session_id)
                FROM hd_vital_signs v
                JOIN hd_sessions s ON s.id = v.session_id
                WHERE TO_CHAR(s.started_at, 'YYYY-MM') = %s
                  AND v.phase = 'intra' AND v.sbp < 90
            """, (month,))
            idh_sessions = cur.fetchone()[0]
            total = report["sessions"]["total"] or 1
            report["idh_rate"] = {
                "sessions_with_idh": idh_sessions,
                "rate_pct": round(idh_sessions / total * 100, 1),
            }

        conn.close()

        # LINE message format
        s = report["sessions"]
        a = report["alerts"]
        v = report["vitals"]
        total_alerts = sum(a.values())
        report["line_message"] = (
            f"📊 รายงานประจำเดือน {month}\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"🏥 รอบฟอก: {s['total']} ({s['completed']} สำเร็จ)\n"
            f"👥 ผู้ป่วย: {s['unique_patients']} คน\n"
            f"💧 UF เฉลี่ย: {s['avg_uf']} mL\n"
            f"❤️ BP เฉลี่ย: {v['avg_sbp']}/{v['avg_dbp']} mmHg\n"
            f"🚨 Alerts: {total_alerts}"
            f" (🔴{a.get('critical',0)} ⚠️{a.get('warning',0)})\n"
            f"📉 IDH rate: {report['idh_rate']['rate_pct']}%"
            f" ({idh_sessions} รอบ)\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"HD Smart Monitoring — คลินิกระนอง รักษ์ไต"
        )

        return jsonify(report)
    except Exception as e:
        logger.error("monthly_summary error: %s", e)
        return jsonify({"error": str(e)}), 500


# ══════════════════════════════════════════════════════════
# F15: Medication Orders
# ══════════════════════════════════════════════════════════

@hd_bp.route("/patients/<hn>/medications", methods=["GET"])
@require_role("physician", "nurse", "admin")
def get_patient_medications(hn):
    """Get standing medication orders for a patient."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"orders": []})
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            show_all = request.args.get("all") == "1"
            cur.execute("""
                SELECT o.id, o.drug_name, o.drug_category, o.dose, o.route,
                       o.frequency, o.is_standing, o.is_active, o.notes, o.ordered_at,
                       o.verify_status, o.intra_hd, o.stop_reason, o.source, o.updated_at,
                       p.drug_allergies, o.source_doc
                FROM hd_medication_orders o
                JOIN hd_patient_mapping p ON p.id = o.patient_id
                WHERE p.hn = %s """ + ("" if show_all else "AND (o.is_active = TRUE OR o.verify_status = 'ai_draft')") + """
                ORDER BY o.is_active DESC, o.drug_category, o.drug_name
            """, (hn,))
            rows = cur.fetchall()
        conn.close()
        orders = [{"id": r[0], "drug": r[1], "category": r[2], "dose": r[3],
                   "route": r[4], "frequency": r[5], "standing": r[6],
                   "active": r[7], "notes": r[8],
                   "ordered_at": r[9].isoformat() if r[9] else None,
                   "verify_status": r[10] or "confirmed", "intra_hd": bool(r[11]),
                   "stop_reason": r[12], "source": r[13] or "manual",
                   "updated_at": r[14].isoformat() if r[14] else None,
                   "source_doc": r[16] if len(r) > 16 else None} for r in rows]
        allergies = rows[0][15] if rows else None
        if allergies is None:
            try:
                conn = psycopg2.connect(db_url, connect_timeout=5)
                with conn.cursor() as cur:
                    cur.execute("SELECT drug_allergies FROM hd_patient_mapping WHERE hn = %s", (hn,))
                    ar = cur.fetchone()
                    allergies = ar[0] if ar else None
                conn.close()
            except Exception:
                allergies = None
        # 🔍 2 ธ.ค. 2569: ยาที่ใช้อยู่ซ้ำกันเอง (รวมชื่อเรียกต่างกัน เช่น CaCO3 = Calcium carbonate)
        dup_groups = []
        try:
            from .medications import _drugkey as _dk
            _g = {}
            for o in orders:
                if o["active"] and o["verify_status"] not in ("rejected", "merged", "ai_draft"):
                    k = _dk(o["drug"])
                    if k:
                        _g.setdefault(k, []).append({"id": o["id"], "drug": o["drug"], "dose": o["dose"], "frequency": o["frequency"]})
            dup_groups = [v for v in _g.values() if len(v) > 1]
        except Exception as _dge:  # noqa: BLE001
            logger.info("med dup groups: %s", type(_dge).__name__)
        return jsonify({"orders": orders, "allergies": allergies or "", "dup_groups": dup_groups,
                        "pending": sum(1 for o in orders if o["verify_status"] in ("pending", "ai_draft"))})
    except Exception as e:
        logger.error("get_medications error: %s", e)
        return jsonify({"orders": [], "error": str(e)})


@hd_bp.route("/patients/<hn>/medications", methods=["POST"])
@require_role("physician", "nurse", "admin")
def create_medication_order(hn):
    """Create a new medication order.
    22 พ.ย. 2569 (แพทย์สั่ง): พยาบาลเพิ่มได้ — มีผลทันทีแต่ติดสถานะ 'pending' รอแพทย์รับทราบ."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    data = request.get_json(silent=True) or {}
    drug = data.get("drug_name", "").strip()
    if not drug:
        return jsonify({"error": "ต้องระบุชื่อยา"}), 400
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s", (hn,))
            pr = cur.fetchone()
            if not pr:
                conn.close()
                return jsonify({"error": f"ไม่พบ HN {hn}"}), 404
            from .medications import med_warnings, ST_PENDING, ST_OK
            vstat = ST_OK if g.get("hd_role") in ("physician", "admin") else ST_PENDING
            warns = med_warnings(cur, pr[0], drug)
            cur.execute("""
                INSERT INTO hd_medication_orders
                    (patient_id, drug_name, drug_category, dose, route, frequency,
                     is_standing, ordered_by, notes, verify_status, intra_hd, source, updated_at, updated_by)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW(),%s) RETURNING id
            """, (pr[0], drug, data.get("category", "other"),
                  data.get("dose"), data.get("route", "PO"),
                  data.get("frequency"), data.get("standing", False),
                  g.get("hd_user_id"), data.get("notes"), vstat,
                  bool(data.get("intra_hd")), "manual", g.get("hd_user_id")))
            oid = cur.fetchone()[0]
        conn.commit()
        conn.close()
        log_action(user_id=g.get("hd_user_id"), action="med.create", resource_type="medication",
                   resource_id=oid, new_values={"hn": hn, "drug": drug, "status": vstat},
                   ip_address=request.remote_addr or "")
        return jsonify({"id": oid, "drug": drug, "verify_status": vstat, "warnings": warns}), 201
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _med_touch(data, role, user_id):
    """ฟิลด์ update ร่วม: พยาบาล → pending, แพทย์/แอดมิน → confirmed."""
    from .medications import ST_PENDING, ST_OK
    return (ST_OK if role in ("physician", "admin") else ST_PENDING), user_id


@hd_bp.route("/patients/<hn>/medications/<int:oid>", methods=["PUT"])
@require_role("physician", "nurse", "admin")
def update_medication_order(hn, oid):
    """แก้ไขยา (ขนาด/วิธี/หมายเหตุ/ระหว่างฟอก) — พยาบาลแก้ได้ ติดสถานะรอแพทย์รับทราบ."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    data = request.get_json(silent=True) or {}
    allowed = {k: data[k] for k in ("drug_name", "dose", "route", "frequency", "notes",
                                    "drug_category", "intra_hd") if k in data}
    if not allowed:
        return jsonify({"error": "ไม่มีฟิลด์ให้แก้"}), 400
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""SELECT o.id, o.patient_id, o.drug_name, o.dose, o.frequency, o.notes
                           FROM hd_medication_orders o JOIN hd_patient_mapping p ON p.id = o.patient_id
                           WHERE o.id = %s AND p.hn = %s""", (oid, hn))
            row = cur.fetchone()
            if not row:
                conn.close()
                return jsonify({"error": "ไม่พบรายการยา"}), 404
            old = {"drug": row[2], "dose": row[3], "frequency": row[4], "notes": row[5]}
            vstat, uid = _med_touch(data, g.get("hd_role"), g.get("hd_user_id"))
            sets, vals = [], []
            for k, v in allowed.items():
                sets.append(f"{k} = %s")
                vals.append(bool(v) if k == "intra_hd" else v)
            sets += ["verify_status = %s", "updated_at = NOW()", "updated_by = %s"]
            vals += [vstat, uid, oid]
            cur.execute(f"UPDATE hd_medication_orders SET {', '.join(sets)} WHERE id = %s", vals)
            from .medications import med_warnings
            warns = med_warnings(cur, row[1], allowed.get("drug_name", row[2]), exclude_id=oid)
        conn.commit()
        conn.close()
        log_action(user_id=uid, action="med.update", resource_type="medication", resource_id=oid,
                   old_values=old, new_values=allowed, ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "verify_status": vstat, "warnings": warns})
    except Exception as e:
        logger.error("update med: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/patients/<hn>/medications/<int:oid>/stop", methods=["POST"])
@hd_bp.route("/patients/<hn>/medications/<int:oid>/resume", methods=["POST"])
@hd_bp.route("/patients/<hn>/medications/<int:oid>/ack", methods=["POST"])
@require_role("physician", "nurse", "admin")
def medication_action(hn, oid):
    """หยุดยา (พร้อมเหตุผล) / กลับมาใช้ / แพทย์รับทราบ-ยืนยัน (ack: แพทย์/แอดมินเท่านั้น)."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    action = request.path.rstrip("/").rsplit("/", 1)[-1]
    role = g.get("hd_role")
    if action == "ack" and role not in ("physician", "admin"):
        return jsonify({"error": "เฉพาะแพทย์/แอดมินเท่านั้นที่ยืนยันได้"}), 403
    data = request.get_json(silent=True) or {}
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""SELECT o.id, o.drug_name, o.verify_status FROM hd_medication_orders o
                           JOIN hd_patient_mapping p ON p.id = o.patient_id
                           WHERE o.id = %s AND p.hn = %s""", (oid, hn))
            row = cur.fetchone()
            if not row:
                conn.close()
                return jsonify({"error": "ไม่พบรายการยา"}), 404
            from .medications import ST_PENDING, ST_OK
            uid = g.get("hd_user_id")
            if action == "stop":
                vstat = ST_OK if role in ("physician", "admin") else ST_PENDING
                cur.execute("""UPDATE hd_medication_orders SET is_active = FALSE, stop_reason = %s,
                               verify_status = %s, updated_at = NOW(), updated_by = %s WHERE id = %s""",
                            ((data.get("reason") or "")[:200], vstat, uid, oid))
            elif action == "resume":
                vstat = ST_OK if role in ("physician", "admin") else ST_PENDING
                cur.execute("""UPDATE hd_medication_orders SET is_active = TRUE, stop_reason = NULL,
                               verify_status = %s, updated_at = NOW(), updated_by = %s WHERE id = %s""",
                            (vstat, uid, oid))
            else:  # ack — ยืนยันร่าง AI / รับทราบการแก้ของพยาบาล
                vstat = ST_OK
                cur.execute("""UPDATE hd_medication_orders SET verify_status = %s, is_active = TRUE,
                               updated_at = NOW(), updated_by = %s WHERE id = %s""", (vstat, uid, oid))
            # 💊📄 Med Sheet Reader: ร่างจากใบยาที่ถูกรับ (ack) / หยุดทิ้ง (stop) → บันทึกผลวัดความแม่น
            try:
                if row[2] == "ai_draft":
                    from .med_sheet_reader import mark_outcome
                    mark_outcome(cur, [oid], "accepted" if action in ("ack", "resume") else "rejected",
                                 g.get("hd_username") or str(uid or ""))
            except Exception as _mo:  # noqa: BLE001
                logger.debug("med sheet outcome(action): %s", _mo)
        conn.commit()
        conn.close()
        log_action(user_id=g.get("hd_user_id"), action=f"med.{action}", resource_type="medication",
                   resource_id=oid, new_values={"hn": hn, "drug": row[1], "reason": data.get("reason")},
                   ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "verify_status": vstat})
    except Exception as e:
        logger.error("med action %s: %s", action, e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/patients/<hn>/allergies", methods=["PUT"])
@require_role("physician", "nurse", "admin")
def update_allergies(hn):
    """ข้อ 1: บันทึก/แก้ยาที่แพ้ (คั่นด้วย , ) — โชว์ป้ายแดงทุกหน้า."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    data = request.get_json(silent=True) or {}
    val = (data.get("allergies") or "").strip()[:500]
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("UPDATE hd_patient_mapping SET drug_allergies = %s WHERE hn = %s RETURNING id",
                        (val, hn))
            if not cur.fetchone():
                conn.close()
                return jsonify({"error": f"ไม่พบ HN {hn}"}), 404
        conn.commit()
        conn.close()
        log_action(user_id=g.get("hd_user_id"), action="med.allergies", resource_type="patient",
                   new_values={"hn": hn, "allergies": val}, ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "allergies": val})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/medications/read-photo", methods=["POST"])
@require_role("physician", "nurse", "admin")
def medications_read_photo():
    """AI อ่านรูปซองยา/ใบรายการยา → สร้างรายการ 'ai_draft' รอแพทย์ยืนยันทีละตัว.
    form: hn, image. ร่างยังไม่นับเป็นยาปัจจุบันจนกว่าจะกดยืนยัน."""
    import os
    hn = (request.form.get("hn") or "").strip()
    f = request.files.get("image")
    if not hn or not f:
        return jsonify({"error": "ต้องระบุ HN และรูป"}), 400
    data = f.read()
    if len(data) > 10 * 1024 * 1024:
        return jsonify({"error": "รูปใหญ่เกิน 10MB"}), 413
    from .medications import read_meds_photo, med_warnings, ST_AI
    items, err = read_meds_photo(data)
    if items is None:
        msg = {"no_api_key": "ระบบ AI ยังไม่ได้ตั้งค่า — แจ้งแอดมิน",
               "no_credit": "ระบบ AI ไม่พร้อม — เครดิตหมด แจ้งแอดมิน"}.get(
            err, "อ่านรูปไม่สำเร็จ ลองถ่ายใหม่ให้ชัด/สว่างขึ้น")
        return jsonify({"error": msg, "code": err}), 502
    if not items:
        return jsonify({"items": [], "message": "ไม่พบรายการยาในรูป — ถ่ายให้เห็นฉลาก/ชื่อยาชัด ๆ"}), 200
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s", (hn,))
            pr = cur.fetchone()
            if not pr:
                conn.close()
                return jsonify({"error": f"ไม่พบ HN {hn}"}), 404
            out = []
            from .medications import find_pending_duplicate as _fpd2
            for it in items:
                if _fpd2(cur, pr[0], it["drug"], it.get("dose"), it.get("frequency")):   # 28 พ.ย. 2569: กันร่างซ้ำ
                    it["duplicate"] = True
                    out.append(it)
                    continue
                warns = med_warnings(cur, pr[0], it["drug"])
                cur.execute("""
                    INSERT INTO hd_medication_orders
                        (patient_id, drug_name, dose, route, frequency, drug_category,
                         is_active, verify_status, source, ordered_by, updated_at, updated_by)
                    VALUES (%s,%s,%s,%s,%s,'other',FALSE,%s,'photo',%s,NOW(),%s) RETURNING id
                """, (pr[0], it["drug"], it["dose"], it["route"], it["frequency"],
                      ST_AI, g.get("hd_user_id"), g.get("hd_user_id")))
                it["id"] = cur.fetchone()[0]
                it["warnings"] = warns
                out.append(it)
        conn.commit()
        conn.close()
        log_action(user_id=g.get("hd_user_id"), action="med.ocr", resource_type="patient",
                   new_values={"hn": hn, "n": len(out)}, ip_address=request.remote_addr or "")
        return jsonify({"items": out,
                        "message": f"อ่านได้ {len(out)} รายการ — เป็นฉบับร่าง รอแพทย์กดยืนยันทีละรายการ"})
    except Exception as e:
        logger.error("meds read-photo: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/patients/<hn>/medications/pdf", methods=["GET"])
@require_role("physician", "nurse", "admin")
def medications_pdf(hn):
    """ข้อ 4: ใบรายการยาปัจจุบัน (PDF) — เฉพาะยา active ที่ยืนยันแล้ว."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""SELECT p.patient_name, p.drug_allergies FROM hd_patient_mapping p WHERE p.hn = %s""", (hn,))
            pr = cur.fetchone()
            if not pr:
                conn.close()
                return jsonify({"error": f"ไม่พบ HN {hn}"}), 404
            cur.execute("""SELECT o.drug_name, o.dose, o.frequency, o.notes, o.intra_hd
                           FROM hd_medication_orders o JOIN hd_patient_mapping p ON p.id = o.patient_id
                           WHERE p.hn = %s AND o.is_active = TRUE AND COALESCE(o.verify_status,'confirmed') = 'confirmed'
                           ORDER BY o.intra_hd DESC, o.drug_name""", (hn,))
            orders = [{"drug": r[0], "dose": r[1], "frequency": r[2], "notes": r[3],
                       "intra_hd": bool(r[4])} for r in cur.fetchall()]
        conn.close()
        from .medications import build_med_list_pdf
        pdf = build_med_list_pdf({"name": pr[0], "hn": hn}, orders, pr[1] or "")
        from flask import Response
        return Response(pdf, mimetype="application/pdf",
                        headers={"Content-Disposition": f"inline; filename=meds_{hn}.pdf"})
    except Exception as e:
        logger.error("meds pdf: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/sessions/<int:sid>/medications", methods=["GET", "POST"])
@require_role("physician", "nurse", "admin")
def session_medications(sid):
    """GET: list meds given this session. POST: record a med given."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"given": []} if request.method == "GET" else {"error": "No DB"}), 200 if request.method == "GET" else 503
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        if request.method == "GET":
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT id, drug_name, dose_given, route, given_at, slot_time, notes
                    FROM hd_medication_given WHERE session_id = %s ORDER BY given_at
                """, (sid,))
                rows = cur.fetchall()
                # 💊 ข้อ 2: ยาระหว่างฟอกที่ "ถึงกำหนดวันนี้" = คำสั่งยืนที่ติ๊ก intra_hd
                # และยังไม่ถูกบันทึกว่าให้แล้วในรอบนี้ (additive — ล้มได้ไม่กระทบ)
                due = []
                try:
                    cur.execute("""
                        SELECT o.id, o.drug_name, o.dose, o.route
                        FROM hd_medication_orders o
                        JOIN hd_sessions s ON s.patient_id = o.patient_id
                        WHERE s.id = %s AND o.is_active = TRUE AND o.intra_hd = TRUE
                          AND COALESCE(o.verify_status,'confirmed') = 'confirmed'
                          AND o.id NOT IN (SELECT COALESCE(order_id, -1)
                                           FROM hd_medication_given WHERE session_id = %s)
                        ORDER BY o.drug_name
                    """, (sid, sid))
                    due = [{"order_id": r[0], "drug": r[1], "dose": r[2], "route": r[3]}
                           for r in cur.fetchall()]
                except Exception as _de:
                    logger.warning("meds due query: %s", _de)
            conn.close()
            return jsonify({"given": [{"id": r[0], "drug": r[1], "dose": r[2],
                "route": r[3], "time": r[4].isoformat() if r[4] else None,
                "slot": r[5], "notes": r[6]} for r in rows], "due": due})
        # POST
        data = request.get_json(silent=True) or {}
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO hd_medication_given
                    (session_id, order_id, drug_name, dose_given, route, given_by, slot_time, notes)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id
            """, (sid, data.get("order_id"), data.get("drug_name", ""),
                  data.get("dose"), data.get("route", "IV"),
                  g.get("hd_user_id"), data.get("slot_time"), data.get("notes")))
            mid = cur.fetchone()[0]
        conn.commit()
        conn.close()
        return jsonify({"id": mid, "recorded": True}), 201
    except Exception as e:
        logger.error("session_medications error: %s", e)
        return jsonify({"error": str(e)}), 500


# ══════════════════════════════════════════════════════════
# F16: Lab Results Viewer
# ══════════════════════════════════════════════════════════

_LAB_NORMAL_RANGES = {
    "bun": (7, 20, "mg/dL"), "creatinine": (0.6, 1.2, "mg/dL"),
    "potassium": (3.5, 5.0, "mEq/L"), "sodium": (136, 145, "mEq/L"),
    "calcium": (8.5, 10.5, "mg/dL"), "phosphate": (2.5, 4.5, "mg/dL"),
    "albumin": (3.5, 5.0, "g/dL"), "ipth": (150, 600, "pg/mL"),
    "hemoglobin": (10, 12, "g/dL"), "hematocrit": (30, 36, "%"),
    "ferritin": (200, 500, "ng/mL"), "tsat": (20, 50, "%"),
}


@hd_bp.route("/patients/hn/<hn>/labs", methods=["GET"])
@hd_bp.route("/patients/<hn>/labs", methods=["GET"])
@require_role("physician", "nurse", "admin")
def get_patient_labs(hn):
    """Get lab results history with abnormal flags.

    Two URL patterns:
      /patients/hn/<hn>/labs   — explicit HN lookup (preferred)
      /patients/<hn>/labs      — legacy (caution: numeric HN may match <int:patient_id> route)
    """
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"labs": []})
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""
                SELECT l.id, l.lab_date, l.bun, l.creatinine, l.potassium, l.sodium,
                       l.calcium, l.phosphate, l.albumin, l.ipth,
                       l.hemoglobin, l.hematocrit, l.ferritin, l.tsat,
                       l.iron, l.tibc, l.wbc, l.platelet, l.hba1c,
                       l.uric_acid, l.ast, l.alt,
                       l.hepatitis_b, l.hepatitis_c, l.hiv,
                       l.notes, l.source, l.kt_v, l.urr
                FROM hd_lab_results l
                JOIN hd_patient_mapping p ON p.id = l.patient_id
                WHERE p.hn = %s
                ORDER BY l.lab_date DESC LIMIT 20
            """, (hn,))
            rows = cur.fetchall()
        conn.close()
        cols = ["id","date","bun","creatinine","potassium","sodium","calcium",
                "phosphate","albumin","ipth","hemoglobin","hematocrit","ferritin",
                "tsat","iron","tibc","wbc","platelet","hba1c","uric_acid",
                "ast","alt","hep_b","hep_c","hiv","notes","source","kt_v","urr"]
        labs = []
        for r in rows:
            entry = {}
            for i, c in enumerate(cols):
                v = r[i]
                if c == "date" and v:
                    v = v.isoformat()
                elif isinstance(v, (int, float)):
                    v = float(v) if not isinstance(v, int) else v
                entry[c] = v
            # Add flags
            flags = {}
            for key, (lo, hi, unit) in _LAB_NORMAL_RANGES.items():
                val = entry.get(key)
                if val is not None:
                    if val < lo:
                        flags[key] = "low"
                    elif val > hi:
                        flags[key] = "high"
            entry["flags"] = flags
            labs.append(entry)
        return jsonify({"labs": labs, "normal_ranges": _LAB_NORMAL_RANGES})
    except Exception as e:
        logger.error("get_labs error: %s", e)
        return jsonify({"labs": [], "error": str(e)})


@hd_bp.route("/patients/hn/<hn>/labs", methods=["POST"])
@hd_bp.route("/patients/<hn>/labs", methods=["POST"])
@require_role("physician", "nurse", "admin")
def save_lab_result(hn):
    """Save a lab result entry."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    data = request.get_json(silent=True) or {}
    if not data.get("lab_date"):
        return jsonify({"error": "ต้องระบุวันที่ lab"}), 400
    # 🛡 29 พ.ย. 2569 (ปรับปรุง): Lab Anti-Error — อ่านสวิตช์ก่อนเปิด connection หลัก · ปิด = ไม่ตรวจ บันทึกตรงเหมือนเดิม
    try:
        _guard_on = str(get_setting_value("lab_anti_error", "off") or "off").strip().lower() == "on"
    except Exception:
        _guard_on = False
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s", (hn,))
            pr = cur.fetchone()
            if not pr:
                conn.close()
                return jsonify({"error": f"ไม่พบ HN {hn}"}), 404
            guard_flags = []
            if _guard_on:
                try:
                    from . import lab_guard as _lg
                    guard_flags = _lg.check(data, _lg.prev_values(cur, pr[0], data["lab_date"]))
                    if _lg.needs_confirm(guard_flags) and not data.get("confirm_warnings"):
                        conn.rollback()
                        conn.close()
                        return jsonify({"needs_confirm": True, "warnings": guard_flags,
                                        "note": "ค่าบางตัวน่าสงสัย — ตรวจอีกครั้ง ถ้าถูกต้องกดยืนยันเพื่อบันทึก"}), 409
                except Exception as _ge:  # noqa: BLE001 — ด่านตรวจล้มต้องไม่ขวางการบันทึก
                    logger.info("lab_guard skipped: %s", type(_ge).__name__)
                    guard_flags = []
            lab_cols = ["bun","creatinine","potassium","sodium","calcium","phosphate",
                        "albumin","ipth","hemoglobin","hematocrit","ferritin","tsat",
                        "iron","tibc","wbc","platelet","hba1c","uric_acid","ast","alt",
                        "hepatitis_b","hepatitis_c","hiv","notes","source","kt_v","urr"]
            # 📄 Lab Sheet Reader ขั้น 2 (26 พ.ย. 2569): คอลัมน์ใหม่ — ใส่เฉพาะเมื่อส่งมา (ฟอร์มเก่าส่งไม่มา = เหมือนเดิมทุกประการ)
            for extra in ("vitamin_d", "anti_hbs", "anti_hbc", "hco3", "glucose", "sheet_read_id"):
                if data.get(extra) is not None:
                    lab_cols.append(extra)
            if data.get("sheet_read_id") and not data.get("source"):
                data["source"] = "lab_sheet_ai"
            vals = [data.get(c) for c in lab_cols]
            placeholders = ", ".join(["%s"] * (len(lab_cols) + 2))
            col_str = ", ".join(["patient_id", "lab_date"] + lab_cols)
            cur.execute(
                f"INSERT INTO hd_lab_results ({col_str}) VALUES ({placeholders}) RETURNING id",
                [pr[0], data["lab_date"]] + vals
            )
            lid = cur.fetchone()[0]
            # 📄 ขั้น 2: ตัวอย่างเฉลย AI vs พยาบาล (ไม่มี HN/ชื่อ) + จำ HN รพ. เมื่อพยาบาลยืนยัน
            sheet_stats = None
            if data.get("sheet_read_id"):
                try:
                    from . import lab_sheet_reader as lsr
                    sheet_stats = lsr.record_samples(cur, data["sheet_read_id"], data.get("sheet_ai") or {},
                                                     data.get("sheet_uncertain") or [], data, g.get("hd_user_id"))
                except Exception as e:
                    logger.info("lab-sheet samples: %s", type(e).__name__)
            if data.get("confirm_hospital_hn"):
                try:
                    cur.execute("""UPDATE hd_patient_mapping SET hospital_hn = %s
                                   WHERE id = %s AND COALESCE(hospital_hn, '') = ''""",
                                (str(data["confirm_hospital_hn"])[:20], pr[0]))
                    log_action(user_id=g.get("hd_user_id"), action="patient.hospital_hn_confirm", resource_type="patient",
                               resource_id=pr[0], new_values={"hospital_hn_set": cur.rowcount == 1},
                               ip_address=request.remote_addr or "")
                except Exception as e:
                    logger.info("hospital_hn confirm: %s", type(e).__name__)
        conn.commit()
        conn.close()
        if guard_flags:   # 🛡 บันทึกไว้ใน audit ว่าแพทย์/พยาบาลยืนยันค่าที่ติดธง
            try:
                log_action(user_id=g.get("hd_user_id"), action="lab.anti_error_confirmed" if data.get("confirm_warnings") else "lab.anti_error_info",
                           resource_type="lab", resource_id=lid,
                           new_values={"hn": hn, "flags": [f.get("code") for f in guard_flags][:20]},
                           ip_address=request.remote_addr or "")
            except Exception:
                pass
        out = {"id": lid, "saved": True, "sheet_stats": sheet_stats}
        if guard_flags:
            out["warnings"] = guard_flags
        return jsonify(out), 201
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/patients/hn/<hn>/rx-timeline", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def rx_timeline(hn):
    """📜 29 พ.ย. 2569: ใบสั่งฟอกเปลี่ยนเมื่อไร (อ่านอย่างเดียว) — สวิตช์ rx_timeline ปิด → {enabled:false}."""
    import os, psycopg2
    if get_setting_value("rx_timeline", "off") != "on":
        return jsonify({"enabled": False})
    from . import rx_timeline as _rx
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        out = _rx.build(conn, hn)
    finally:
        conn.close()
    if out is None:
        return jsonify({"error": "ไม่พบผู้ป่วย"}), 404
    out["enabled"] = True
    return jsonify(out)


@hd_bp.route("/patients/hn/<hn>/labs/check", methods=["POST"])
@require_role("physician", "nurse", "admin")
def lab_guard_check(hn):
    """🛡 29 พ.ย. 2569: ตรวจค่าแล็บก่อนบันทึก (ไม่บันทึก) — {lab_date, hemoglobin, …} → {enabled, warnings[], prev_date}.

    ฟอร์มเรียกตอนกดบันทึกเพื่อแสดงธงก่อน · สวิตช์ปิด → enabled:false, warnings:[] (ฟอร์มทำงานเหมือนเดิม)."""
    import os, psycopg2
    from . import lab_guard as _lg
    data = request.get_json(silent=True) or {}
    if get_setting_value("lab_anti_error", "off") != "on":
        return jsonify({"enabled": False, "warnings": []})
    prev = None
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if db_url and data.get("lab_date"):
        try:
            conn = psycopg2.connect(db_url, connect_timeout=5)
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s", (hn,))
                pr = cur.fetchone()
                if pr:
                    prev = _lg.prev_values(cur, pr[0], data["lab_date"])
            conn.close()
        except Exception as e:  # noqa: BLE001
            logger.info("lab_guard_check prev: %s", type(e).__name__)
    flags = _lg.check(data, prev)
    return jsonify({"enabled": True, "warnings": flags, "needs_confirm": _lg.needs_confirm(flags),
                    "prev_date": (prev or {}).get("_date")})


# ══════════════════════════════════════════════════════════
# F17: Vascular Access Log
# ══════════════════════════════════════════════════════════

@hd_bp.route("/sessions/<int:sid>/va-assessment", methods=["GET", "POST"])
@require_role("physician", "nurse", "admin")
def va_assessment(sid):
    """VA assessment per session."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"assessment": None} if request.method == "GET" else {"error": "No DB"}), 200 if request.method == "GET" else 503
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        if request.method == "GET":
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT va_type, site, thrill, bruit, needle_gauge,
                           needle_site_a, needle_site_v, cannulation_ease,
                           complications, appearance, notes
                    FROM hd_va_assessments WHERE session_id = %s
                    ORDER BY assessed_at DESC LIMIT 1
                """, (sid,))
                r = cur.fetchone()
            conn.close()
            if not r:
                return jsonify({"assessment": None})
            return jsonify({"assessment": {
                "va_type": r[0], "site": r[1], "thrill": r[2], "bruit": r[3],
                "needle_gauge": r[4], "needle_a": r[5], "needle_v": r[6],
                "ease": r[7], "complications": r[8], "appearance": r[9], "notes": r[10],
            }})
        # POST
        data = request.get_json(silent=True) or {}
        with conn.cursor() as cur:
            # Get patient_id from session
            cur.execute("SELECT patient_id FROM hd_sessions WHERE id = %s", (sid,))
            sr = cur.fetchone()
            if not sr:
                conn.close()
                return jsonify({"error": "Session not found"}), 404
            cur.execute("""
                INSERT INTO hd_va_assessments
                    (session_id, patient_id, va_type, site, thrill, bruit,
                     needle_gauge, needle_site_a, needle_site_v, cannulation_ease,
                     complications, appearance, assessed_by, notes)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id
            """, (sid, sr[0], data.get("va_type"), data.get("site"),
                  data.get("thrill"), data.get("bruit"), data.get("needle_gauge"),
                  data.get("needle_a"), data.get("needle_v"), data.get("ease"),
                  data.get("complications"), data.get("appearance"),
                  g.get("hd_user_id"), data.get("notes")))
            vid = cur.fetchone()[0]
        conn.commit()
        conn.close()
        return jsonify({"id": vid, "saved": True}), 201
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/patients/<hn>/va-history", methods=["GET"])
@require_role("physician", "nurse", "admin")
def va_history(hn):
    """VA assessment history for a patient."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"history": []})
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""
                SELECT v.assessed_at, v.va_type, v.thrill, v.bruit,
                       v.complications, v.needle_gauge, v.cannulation_ease, v.notes
                FROM hd_va_assessments v
                JOIN hd_patient_mapping p ON p.id = v.patient_id
                WHERE p.hn = %s
                ORDER BY v.assessed_at DESC LIMIT 30
            """, (hn,))
            rows = cur.fetchall()
        conn.close()
        return jsonify({"history": [{"date": r[0].isoformat() if r[0] else None,
            "va_type": r[1], "thrill": r[2], "bruit": r[3],
            "complications": r[4], "gauge": r[5], "ease": r[6], "notes": r[7]}
            for r in rows]})
    except Exception as e:
        return jsonify({"history": [], "error": str(e)})


# ══════════════════════════════════════════════════════════
# F18: Anticoagulation Protocol
# ══════════════════════════════════════════════════════════

@hd_bp.route("/sessions/<int:sid>/anticoagulation", methods=["GET", "POST"])
@require_role("physician", "nurse", "admin")
def session_anticoagulation(sid):
    """Anticoagulation protocol per session."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"protocol": None} if request.method == "GET" else {"error": "No DB"}), 200 if request.method == "GET" else 503
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        if request.method == "GET":
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT protocol, loading_dose, loading_unit, maintenance_dose,
                           maintenance_unit, total_dose, heparin_free_reason,
                           act_pre, act_post, notes
                    FROM hd_anticoagulation WHERE session_id = %s
                    ORDER BY recorded_at DESC LIMIT 1
                """, (sid,))
                r = cur.fetchone()
            conn.close()
            if not r:
                return jsonify({"protocol": None})
            return jsonify({"protocol": {
                "type": r[0], "loading": r[1], "loading_unit": r[2],
                "maintenance": r[3], "maintenance_unit": r[4],
                "total": r[5], "hep_free_reason": r[6],
                "act_pre": r[7], "act_post": r[8], "notes": r[9],
            }})
        # POST
        data = request.get_json(silent=True) or {}
        protocol = data.get("protocol", "standard_heparin")
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO hd_anticoagulation
                    (session_id, protocol, loading_dose, loading_unit,
                     maintenance_dose, maintenance_unit, total_dose,
                     heparin_free_reason, act_pre, act_post, notes, recorded_by)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id
            """, (sid, protocol, data.get("loading_dose"), data.get("loading_unit", "IU"),
                  data.get("maintenance_dose"), data.get("maintenance_unit", "IU/hr"),
                  data.get("total_dose"), data.get("hep_free_reason"),
                  data.get("act_pre"), data.get("act_post"),
                  data.get("notes"), g.get("hd_user_id")))
            aid = cur.fetchone()[0]
        conn.commit()
        conn.close()
        return jsonify({"id": aid, "saved": True}), 201
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ══════════════════════════════════════════════════════════
# F19: Dialyzer Reuse Tracking
# ══════════════════════════════════════════════════════════

@hd_bp.route("/patients/<hn>/dialyzer", methods=["GET"])
@require_role("physician", "nurse", "admin")
def get_dialyzer(hn):
    """Get active dialyzer for a patient."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"dialyzer": None})
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""
                SELECT d.id, d.dialyzer_type, d.dialyzer_serial, d.first_use_date,
                       d.reuse_count, d.max_reuse, d.tcv_initial, d.tcv_current,
                       d.status, d.visual_pass, d.notes
                FROM hd_dialyzer_tracking d
                JOIN hd_patient_mapping p ON p.id = d.patient_id
                WHERE p.hn = %s AND d.status = 'active'
                ORDER BY d.first_use_date DESC LIMIT 1
            """, (hn,))
            r = cur.fetchone()
        conn.close()
        if not r:
            return jsonify({"dialyzer": None})
        pct_used = round(r[4] / r[5] * 100) if r[5] else 0
        return jsonify({"dialyzer": {
            "id": r[0], "type": r[1], "serial": r[2],
            "first_use": r[3].isoformat() if r[3] else None,
            "reuse_count": r[4], "max_reuse": r[5],
            "tcv_initial": float(r[6]) if r[6] else None,
            "tcv_current": float(r[7]) if r[7] else None,
            "status": r[8], "visual_pass": r[9], "notes": r[10],
            "pct_used": pct_used,
            "near_limit": r[4] >= r[5] - 2 if r[5] else False,
        }})
    except Exception as e:
        return jsonify({"dialyzer": None, "error": str(e)})


@hd_bp.route("/patients/<hn>/dialyzer", methods=["POST"])
@require_role("physician", "nurse", "admin")
def register_dialyzer(hn):
    """Register a new dialyzer or record reuse."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    data = request.get_json(silent=True) or {}
    action = data.get("action", "new")  # "new" or "reuse"
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s", (hn,))
            pr = cur.fetchone()
            if not pr:
                conn.close()
                return jsonify({"error": f"ไม่พบ HN {hn}"}), 404
            if action == "reuse":
                # Increment reuse count of active dialyzer
                cur.execute("""
                    UPDATE hd_dialyzer_tracking
                    SET reuse_count = reuse_count + 1,
                        tcv_current = COALESCE(%s, tcv_current),
                        visual_pass = %s,
                        last_used_session = %s,
                        last_reprocessed_at = NOW()
                    WHERE patient_id = %s AND status = 'active'
                    RETURNING id, reuse_count, max_reuse
                """, (data.get("tcv"), data.get("visual_pass", True),
                      data.get("session_id"), pr[0]))
                r = cur.fetchone()
                if not r:
                    conn.close()
                    return jsonify({"error": "ไม่พบ dialyzer active"}), 404
                alert = None
                if r[1] >= r[2]:
                    alert = f"⚠️ Dialyzer ครบ {r[2]} ครั้ง — ต้องเปลี่ยนตัวใหม่"
                    cur.execute("UPDATE hd_dialyzer_tracking SET status = 'expired' WHERE id = %s", (r[0],))
                conn.commit()
                conn.close()
                return jsonify({"reuse_count": r[1], "max": r[2], "alert": alert})
            else:
                # Deactivate old dialyzer
                cur.execute("""
                    UPDATE hd_dialyzer_tracking SET status = 'retired'
                    WHERE patient_id = %s AND status = 'active'
                """, (pr[0],))
                # Create new
                cur.execute("""
                    INSERT INTO hd_dialyzer_tracking
                        (patient_id, dialyzer_type, dialyzer_serial, first_use_date,
                         reuse_count, max_reuse, tcv_initial, tcv_current, visual_pass)
                    VALUES (%s,%s,%s,CURRENT_DATE,1,%s,%s,%s,TRUE) RETURNING id
                """, (pr[0], data.get("type", ""), data.get("serial"),
                      data.get("max_reuse", 20),
                      data.get("tcv"), data.get("tcv")))
                did = cur.fetchone()[0]
            conn.commit()
            conn.close()
            return jsonify({"id": did, "action": action}), 201
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ══════════════════════════════════════════════════════════
# Session Shift Management
# ══════════════════════════════════════════════════════════

@hd_bp.route("/sessions/<int:session_id>/change-shift", methods=["POST"])
@require_role("physician", "nurse", "admin")
def change_session_shift(session_id):
    """Change shift of a scheduled/active session (e.g. morning → afternoon)."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    data = request.get_json(silent=True) or {}
    new_shift = data.get("shift", "")
    if new_shift not in ("morning", "afternoon", "evening"):
        return jsonify({"error": "shift ต้องเป็น morning/afternoon/evening"}), 400

    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE hd_sessions SET shift = %s
                WHERE id = %s AND status IN ('scheduled', 'in_progress')
                RETURNING id, bed_number, shift
            """, (new_shift, session_id))
            row = cur.fetchone()
            if not row:
                conn.close()
                return jsonify({"error": "ไม่พบ session หรือ session จบแล้ว"}), 404
        conn.commit()
        conn.close()
        shift_names = {"morning": "เช้า", "afternoon": "บ่าย", "evening": "ค่ำ"}
        return jsonify({
            "session_id": row[0], "bed": row[1], "shift": row[2],
            "message": f"เปลี่ยนเป็นรอบ{shift_names.get(new_shift, new_shift)}สำเร็จ",
        })
    except Exception as e:
        logger.error("change_session_shift error: %s", e)
        return jsonify({"error": str(e)}), 500


# ══════════════════════════════════════════════════════════
# F9: Pre-HD LINE Reminder
# ══════════════════════════════════════════════════════════

@hd_bp.route("/reminder/pre-hd", methods=["POST"])
@require_role("physician", "nurse", "admin")
def trigger_pre_hd_reminder():
    """Manually trigger pre-HD reminders (also called by daily scheduler)."""
    import os
    from .pre_hd_reminder import send_pre_hd_reminders, format_nurse_summary

    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503

    push_fn = current_app.config.get("LINE_PUSH_FN")
    registry = current_app.config.get("MASTER_REGISTRY")

    result = send_pre_hd_reminders(push_fn, db_url, registry)

    # Also send nurse group summary
    if result.get("total_scheduled", 0) > 0:
        nurse_msg = format_nurse_summary(result)
        try:
            from .blueprint import notify_nurse_group as _nng
        except ImportError:
            pass
        # Nurse group via Messaging API (group id from the 'groupid' command)
        try:
            result["nurse_group"] = push_nurse_group(nurse_msg, fallback_recipients=False)
        except Exception as e:
            logger.warning("Nurse summary group push failed: %s", e)

    log_action(user_id=g.get("hd_user_id"), action="reminder.pre_hd",
               resource_type="reminder", ip_address=request.remote_addr or "")
    return jsonify(result)


@hd_bp.route("/reminder/pre-hd/preview", methods=["GET"])
@require_role("physician", "nurse", "admin")
def preview_pre_hd_reminder():
    """Preview tomorrow's scheduled patients without sending."""
    import os
    from .pre_hd_reminder import get_tomorrow_patients

    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"patients": [], "error": "No database"})

    try:
        patients, tomorrow = get_tomorrow_patients(db_url)
        return jsonify({"patients": patients, "tomorrow": str(tomorrow),
                        "total": len(patients)})
    except Exception as e:
        return jsonify({"patients": [], "error": str(e)})


# ══════════════════════════════════════════════════════════
# F10: EPO Response Dashboard
# ══════════════════════════════════════════════════════════

@hd_bp.route("/epo/dashboard/<hn>", methods=["GET"])
@require_role("physician", "nurse", "admin")
def epo_dashboard(hn):
    """Hb/Hct trend + ESA dose history for a patient (last 6 months)."""
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            # Patient info
            cur.execute("""
                SELECT patient_name, esa_drug, esa_dose, vascular_access, dry_weight
                FROM hd_patient_mapping WHERE hn = %s
            """, (hn,))
            prow = cur.fetchone()
            if not prow:
                conn.close()
                return jsonify({"error": f"ไม่พบ HN {hn}"}), 404

            # Last 6 months of sessions with Hb/Hct + ESA
            cur.execute("""
                SELECT session_date, hb_value, hct_value,
                       esa_given, esa_drug_given, esa_dose_given,
                       esa_route, esa_skip_reason, shift
                FROM hd_sessions s
                JOIN hd_patient_mapping p ON p.id = s.patient_id
                WHERE p.hn = %s AND s.status = 'completed'
                  AND s.session_date >= CURRENT_DATE - INTERVAL '180 days'
                ORDER BY s.session_date, s.started_at
            """, (hn,))
            rows = cur.fetchall()
        conn.close()

        # Build trend data
        hb_trend = []
        esa_history = []
        for r in rows:
            entry = {"date": str(r[0]) if r[0] else None, "shift": r[8]}
            if r[1]:
                hb_trend.append({
                    "date": entry["date"], "hb": float(r[1]),
                    "hct": float(r[2]) if r[2] else None,
                })
            if r[3] is not None:
                esa_history.append({
                    "date": entry["date"], "given": r[3],
                    "drug": r[4], "dose": r[5], "route": r[6],
                    "skip_reason": r[7],
                })

        # Calculate stats
        hb_values = [h["hb"] for h in hb_trend]
        avg_hb = round(sum(hb_values) / len(hb_values), 1) if hb_values else None
        in_target = sum(1 for h in hb_values if 10 <= h <= 12)
        target_pct = round(in_target / len(hb_values) * 100) if hb_values else 0

        esa_given_count = sum(1 for e in esa_history if e["given"])
        esa_skip_count = sum(1 for e in esa_history if not e["given"])
        skip_reasons = {}
        for e in esa_history:
            if not e["given"] and e.get("skip_reason"):
                skip_reasons[e["skip_reason"]] = skip_reasons.get(e["skip_reason"], 0) + 1

        return jsonify({
            "patient": {
                "hn": hn, "name": prow[0],
                "prescribed_esa": prow[1], "prescribed_dose": prow[2],
                "va": prow[3], "dw": float(prow[4]) if prow[4] else None,
            },
            "hb_trend": hb_trend,
            "esa_history": esa_history,
            "stats": {
                "avg_hb": avg_hb,
                "hb_in_target_pct": target_pct,
                "total_sessions": len(rows),
                "esa_given": esa_given_count,
                "esa_skipped": esa_skip_count,
                "top_skip_reasons": sorted(skip_reasons.items(), key=lambda x: -x[1])[:3],
            },
        })
    except Exception as e:
        logger.error("epo_dashboard error: %s", e)
        return jsonify({"error": str(e)}), 500


# ══════════════════════════════════════════════════════════
# F11: Monthly ESA Report
# ══════════════════════════════════════════════════════════

@hd_bp.route("/report/esa-monthly", methods=["GET"])
@require_role("physician", "admin")
def esa_monthly_report():
    """Monthly ESA usage and Hb summary."""
    import os
    from datetime import date as dt_date
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503

    month = request.args.get("month", type=int, default=_thai_today().month)
    year = request.args.get("year", type=int, default=_thai_today().year)

    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            # Sessions in month with ESA data
            cur.execute("""
                SELECT p.hn, p.patient_name, p.esa_drug, p.esa_dose,
                       s.esa_given, s.esa_drug_given, s.esa_dose_given,
                       s.esa_skip_reason, s.hb_value, s.hct_value,
                       s.session_date
                FROM hd_sessions s
                JOIN hd_patient_mapping p ON p.id = s.patient_id
                WHERE s.status = 'completed'
                  AND EXTRACT(MONTH FROM s.session_date) = %s
                  AND EXTRACT(YEAR FROM s.session_date) = %s
                ORDER BY p.hn, s.session_date
            """, (month, year))
            rows = cur.fetchall()

            # Count active patients with ESA prescribed
            cur.execute("""
                SELECT COUNT(*) FROM hd_patient_mapping
                WHERE is_active = TRUE AND esa_drug IS NOT NULL AND esa_drug != ''
            """)
            total_esa_patients = cur.fetchone()[0]
        conn.close()

        # Aggregate per patient
        patient_data = {}
        all_hb = []
        skip_reasons_all = {}
        total_given = 0
        total_skipped = 0
        total_no_record = 0

        for r in rows:
            hn = r[0]
            if hn not in patient_data:
                patient_data[hn] = {
                    "hn": hn, "name": r[1],
                    "prescribed": r[2], "prescribed_dose": r[3],
                    "sessions": 0, "esa_given": 0, "esa_skipped": 0,
                    "no_record": 0, "hb_values": [], "hb_latest": None,
                }
            pd = patient_data[hn]
            pd["sessions"] += 1
            if r[4] is True:
                pd["esa_given"] += 1
                total_given += 1
            elif r[4] is False:
                pd["esa_skipped"] += 1
                total_skipped += 1
                reason = r[7] or "ไม่ระบุเหตุผล"
                skip_reasons_all[reason] = skip_reasons_all.get(reason, 0) + 1
            else:
                pd["no_record"] += 1
                total_no_record += 1
            if r[8]:
                hb = float(r[8])
                pd["hb_values"].append(hb)
                pd["hb_latest"] = hb
                all_hb.append(hb)

        # Summary
        avg_hb = round(sum(all_hb) / len(all_hb), 1) if all_hb else None
        hb_in_target = sum(1 for h in all_hb if 10 <= h <= 12)
        hb_target_pct = round(hb_in_target / len(all_hb) * 100) if all_hb else 0

        # Per-patient summary
        patients_list = []
        for pd in sorted(patient_data.values(), key=lambda x: x["hn"]):
            avg = round(sum(pd["hb_values"]) / len(pd["hb_values"]), 1) if pd["hb_values"] else None
            patients_list.append({
                "hn": pd["hn"], "name": pd["name"],
                "prescribed_esa": pd["prescribed"],
                "sessions": pd["sessions"],
                "esa_given": pd["esa_given"],
                "esa_skipped": pd["esa_skipped"],
                "no_record": pd["no_record"],
                "avg_hb": avg,
                "latest_hb": pd["hb_latest"],
            })

        top_skip = sorted(skip_reasons_all.items(), key=lambda x: -x[1])[:5]

        report = {
            "month": month, "year": year,
            "total_esa_patients": total_esa_patients,
            "patients_with_sessions": len(patient_data),
            "summary": {
                "total_sessions": len(rows),
                "esa_given": total_given,
                "esa_skipped": total_skipped,
                "no_esa_record": total_no_record,
                "avg_hb": avg_hb,
                "hb_in_target_pct": hb_target_pct,
                "top_skip_reasons": top_skip,
            },
            "patients": patients_list,
        }

        # Generate LINE message if requested
        if request.args.get("send_line") == "true":
            line_msg = _format_esa_monthly_line(report)
            push_fn = current_app.config.get("LINE_PUSH_FN")
            physician_id = _get_physician_line_id(db_url)
            if push_fn and physician_id:
                try:
                    push_fn(physician_id, line_msg)
                    report["line_sent"] = True
                except Exception as e:
                    report["line_sent"] = False
                    report["line_error"] = str(e)

        return jsonify(report)
    except Exception as e:
        logger.error("esa_monthly_report error: %s", e)
        return jsonify({"error": str(e)}), 500


def _format_esa_monthly_line(report):
    """Format ESA monthly report for LINE."""
    s = report["summary"]
    thai_months = ["", "ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.",
                   "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]
    month_name = thai_months[report["month"]] if 1 <= report["month"] <= 12 else str(report["month"])

    # Top skip reasons text
    skip_text = ""
    if s["top_skip_reasons"]:
        skip_text = "\n".join(f"  • {r}: {c} ครั้ง" for r, c in s["top_skip_reasons"][:3])

    return (
        f"📊 รายงาน ESA ประจำเดือน {month_name} {report['year'] + 543}\n"
        f"━━━━━━━━━━━━\n"
        f"👥 ผู้ป่วยมี ESA: {report['total_esa_patients']} คน\n"
        f"📋 Sessions ทั้งหมด: {s['total_sessions']} รอบ\n"
        f"━━━━━━━━━━━━\n"
        f"💉 ฉีด ESA: {s['esa_given']} ครั้ง\n"
        f"❌ งด ESA: {s['esa_skipped']} ครั้ง\n"
        f"⚠️ ไม่บันทึก: {s['no_esa_record']} ครั้ง\n"
        f"━━━━━━━━━━━━\n"
        f"🔬 Hb เฉลี่ย: {s['avg_hb'] or '-'} g/dL\n"
        f"🎯 Hb ในเป้า (10-12): {s['hb_in_target_pct']}%\n"
        f"━━━━━━━━━━━━\n"
        f"📌 เหตุผลงด ESA:\n{skip_text or '  ไม่มี'}\n"
        f"━━━━━━━━━━━━\n"
        f"HD Smart Monitoring — คลินิกระนอง รักษ์ไต"
    )


def _get_physician_line_id(db_url):
    """Get physician LINE ID from settings."""
    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT value FROM hd_settings WHERE key='physician_line_id'")
            r = cur.fetchone()
        conn.close()
        return r[0] if r else None
    except Exception:
        return None


# ══════════════════════════════════════════════════════════
# F12: Quick Vital Entry from Dashboard
# ══════════════════════════════════════════════════════════

@hd_bp.route("/sessions/<int:session_id>/quick-vital", methods=["POST"])
@require_role("physician", "nurse", "admin")
def quick_vital_entry(session_id):
    """Quick BP/HR entry without opening the full session page."""
    data = request.get_json(silent=True) or {}
    sbp = data.get("sbp")
    dbp = data.get("dbp")
    hr = data.get("hr")

    if not sbp:
        return jsonify({"error": "ต้องระบุ SBP"}), 400

    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503

    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            # Verify session exists and is active
            cur.execute("SELECT status FROM hd_sessions WHERE id = %s", (session_id,))
            row = cur.fetchone()
            if not row:
                conn.close()
                return jsonify({"error": "ไม่พบ session"}), 404
            if row[0] != "in_progress":
                conn.close()
                return jsonify({"error": "Session ไม่อยู่ระหว่างฟอก"}), 400

            # 1 ธ.ค. 2569: ทางกลาง record_core (source=quick) — กันซ้ำ 2 นาที, alert เฉพาะแถวใหม่
            from .record_core import record_vital as _rc_vital
            _rv = _rc_vital(cur, session_id, phase="intra", sbp=sbp, dbp=dbp, hr=hr, nurse_id=_safe_int(g.get("hd_user_id")), source="quick")
            vital_id = _rv["id"]
            if vital_id is None:
                conn.rollback()
                conn.close()
                return jsonify({"error": _rv.get("error") or "บันทึกไม่สำเร็จ (ค่าอยู่นอกช่วงที่รับได้?)"}), 400

            # Evaluate alert rules (shared with the session page) + LINE physician
            new_alerts = _process_vital_alerts(cur, session_id, sbp=sbp, dbp=dbp, hr=hr) if _rv["created"] else []
            alert = None
            if new_alerts:
                worst = sorted(new_alerts, key=lambda a: 0 if a["severity"] == "critical" else 1)[0]
                alert = {"severity": worst["severity"], "title": worst["title"]}

        conn.commit()
        conn.close()

        log_action(user_id=g.get("hd_user_id"), action="vital.quick_entry",
                   resource_type="vital", resource_id=vital_id,
                   ip_address=request.remote_addr or "")

        return jsonify({
            "vital_id": vital_id,
            "sbp": sbp, "dbp": dbp, "hr": hr,
            "alert": alert,
            "alerts": new_alerts,
            "message": f"บันทึก BP {sbp}/{dbp or '-'} HR {hr or '-'} สำเร็จ",
        })
    except Exception as e:
        logger.error("quick_vital_entry error: %s", e)
        return jsonify({"error": str(e)}), 500


# ══════════════════════════════════════════════════════════
# F13: HA/สปสช Quality Indicators
# ══════════════════════════════════════════════════════════

@hd_bp.route("/report/quality-indicators", methods=["GET"])
@require_role("physician", "admin")
def quality_indicators_report():
    """Auto-generate HA/สปสช quality indicators."""
    import os
    from datetime import date as dt_date
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503

    month = request.args.get("month", type=int, default=_thai_today().month)
    year = request.args.get("year", type=int, default=_thai_today().year)

    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            # 1. Kt/V adequacy (≥1.2)
            cur.execute("""
                SELECT COUNT(*) FILTER (WHERE kt_v >= 1.2),
                       COUNT(*) FILTER (WHERE kt_v IS NOT NULL AND kt_v > 0),
                       COUNT(*)
                FROM hd_sessions
                WHERE status = 'completed'
                  AND EXTRACT(MONTH FROM session_date) = %s
                  AND EXTRACT(YEAR FROM session_date) = %s
            """, (month, year))
            kt_row = cur.fetchone()
            ktv_adequate = kt_row[0] or 0
            ktv_measured = kt_row[1] or 0
            total_sessions = kt_row[2] or 0

            # 2. Hb in target (10-12 g/dL)
            cur.execute("""
                SELECT COUNT(*) FILTER (WHERE hb_value >= 10 AND hb_value <= 12),
                       COUNT(*) FILTER (WHERE hb_value IS NOT NULL)
                FROM hd_sessions
                WHERE status = 'completed'
                  AND EXTRACT(MONTH FROM session_date) = %s
                  AND EXTRACT(YEAR FROM session_date) = %s
            """, (month, year))
            hb_row = cur.fetchone()
            hb_target = hb_row[0] or 0
            hb_measured = hb_row[1] or 0

            # 3. ESA coverage
            cur.execute("""
                SELECT COUNT(DISTINCT s.patient_id)
                       FILTER (WHERE s.esa_given = TRUE),
                       COUNT(DISTINCT s.patient_id)
                FROM hd_sessions s
                JOIN hd_patient_mapping p ON p.id = s.patient_id
                WHERE s.status = 'completed'
                  AND p.esa_drug IS NOT NULL AND p.esa_drug != ''
                  AND EXTRACT(MONTH FROM s.session_date) = %s
                  AND EXTRACT(YEAR FROM s.session_date) = %s
            """, (month, year))
            esa_row = cur.fetchone()
            esa_received = esa_row[0] or 0
            esa_prescribed = esa_row[1] or 0

            # 4. Intradialytic Hypotension (SBP < 90)
            cur.execute("""
                SELECT COUNT(DISTINCT v.session_id), %s
                FROM hd_vital_signs v
                JOIN hd_sessions s ON s.id = v.session_id
                WHERE s.status = 'completed'
                  AND v.phase = 'intra' AND v.sbp < 90
                  AND EXTRACT(MONTH FROM s.session_date) = %s
                  AND EXTRACT(YEAR FROM s.session_date) = %s
            """, (total_sessions, month, year))
            idh_row = cur.fetchone()
            idh_sessions = idh_row[0] or 0

            # 5. VA infection (from alerts with infection keyword)
            cur.execute("""
                SELECT COUNT(DISTINCT a.session_id)
                FROM hd_clinical_alerts a
                JOIN hd_sessions s ON s.id = a.session_id
                WHERE s.status = 'completed'
                  AND (a.title ILIKE '%%infection%%' OR a.title ILIKE '%%ติดเชื้อ%%'
                       OR a.message ILIKE '%%infection%%')
                  AND EXTRACT(MONTH FROM s.session_date) = %s
                  AND EXTRACT(YEAR FROM s.session_date) = %s
            """, (month, year))
            infection_row = cur.fetchone()
            infection_count = infection_row[0] or 0

            # 6. Unique patients
            cur.execute("""
                SELECT COUNT(DISTINCT patient_id) FROM hd_sessions
                WHERE status = 'completed'
                  AND EXTRACT(MONTH FROM session_date) = %s
                  AND EXTRACT(YEAR FROM session_date) = %s
            """, (month, year))
            unique_patients = cur.fetchone()[0] or 0

        conn.close()

        def pct(a, b):
            return round(a / b * 100, 1) if b > 0 else 0

        indicators = {
            "month": month, "year": year,
            "total_sessions": total_sessions,
            "unique_patients": unique_patients,
            "indicators": [
                {
                    "code": "HD-KTV",
                    "name": "Kt/V Adequacy (≥1.2)",
                    "numerator": ktv_adequate, "denominator": ktv_measured,
                    "value_pct": pct(ktv_adequate, ktv_measured),
                    "target_pct": 65, "unit": "%",
                    "status": "pass" if pct(ktv_adequate, ktv_measured) >= 65 else "fail",
                },
                {
                    "code": "HD-HB",
                    "name": "Hb in Target (10-12 g/dL)",
                    "numerator": hb_target, "denominator": hb_measured,
                    "value_pct": pct(hb_target, hb_measured),
                    "target_pct": 50, "unit": "%",
                    "status": "pass" if pct(hb_target, hb_measured) >= 50 else "fail",
                },
                {
                    "code": "HD-ESA",
                    "name": "ESA Coverage",
                    "numerator": esa_received, "denominator": esa_prescribed,
                    "value_pct": pct(esa_received, esa_prescribed),
                    "target_pct": 80, "unit": "%",
                    "status": "pass" if pct(esa_received, esa_prescribed) >= 80 else "fail",
                },
                {
                    "code": "HD-IDH",
                    "name": "Intradialytic Hypotension Rate",
                    "numerator": idh_sessions, "denominator": total_sessions,
                    "value_pct": pct(idh_sessions, total_sessions),
                    "target_pct": 10, "unit": "%",
                    "status": "pass" if pct(idh_sessions, total_sessions) <= 10 else "fail",
                    "lower_is_better": True,
                },
                {
                    "code": "HD-INF",
                    "name": "VA Infection Rate",
                    "numerator": infection_count, "denominator": total_sessions,
                    "value_pct": pct(infection_count, total_sessions),
                    "target_pct": 2, "unit": "%",
                    "status": "pass" if pct(infection_count, total_sessions) <= 2 else "fail",
                    "lower_is_better": True,
                },
            ],
        }

        # 🎯 29 พ.ย. 2569 (ปรับปรุง, สวิตช์ quality_targets): scorecard มาตรฐาน CKD-MBD/โภชนาการ/เหล็ก ต่อท้าย
        try:
            if get_setting_value("quality_targets", "off") == "on":
                from .quality_report import target_scorecard
                conn2 = psycopg2.connect(db_url, connect_timeout=5)
                try:
                    indicators["indicators"].extend(target_scorecard(conn2, year, month))
                    indicators["targets_on"] = True
                finally:
                    conn2.close()
        except Exception as _te:  # noqa: BLE001
            logger.info("quality_targets skipped: %s", type(_te).__name__)

        # LINE summary if requested
        if request.args.get("send_line") == "true":
            line_msg = _format_qi_line(indicators)
            push_fn = current_app.config.get("LINE_PUSH_FN")
            physician_id = _get_physician_line_id(db_url)
            if push_fn and physician_id:
                try:
                    push_fn(physician_id, line_msg)
                    indicators["line_sent"] = True
                except Exception:
                    indicators["line_sent"] = False

        return jsonify(indicators)
    except Exception as e:
        logger.error("quality_indicators error: %s", e)
        return jsonify({"error": str(e)}), 500


def _format_qi_line(qi):
    """Format quality indicators for LINE."""
    thai_months = ["", "ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.",
                   "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]
    month_name = thai_months[qi["month"]] if 1 <= qi["month"] <= 12 else str(qi["month"])
    lines = [
        f"📊 ตัวชี้วัดคุณภาพ HD — {month_name} {qi['year'] + 543}",
        "━━━━━━━━━━━━",
        f"👥 ผู้ป่วย: {qi['unique_patients']} คน | Sessions: {qi['total_sessions']} รอบ",
        "━━━━━━━━━━━━",
    ]
    for ind in qi["indicators"]:
        if ind.get("status") == "na":   # 🎯 scorecard มาตรฐาน: ยังไม่มีผลแล็บในช่วง
            lines.append(f"⬜ {ind['name']}: ยังไม่มีผล")
            continue
        icon = "✅" if ind["status"] == "pass" else "❌"
        lower = ind.get("lower_is_better", False)
        target_label = f"≤{ind['target_pct']}%" if lower else f"≥{ind['target_pct']}%"
        lines.append(f"{icon} {ind['name']}: {ind['value_pct']}% (เป้า {target_label})")
        lines.append(f"   ({ind['numerator']}/{ind['denominator']})")
    lines.extend([
        "━━━━━━━━━━━━",
        "HD Smart Monitoring — คลินิกระนอง รักษ์ไต",
    ])
    return "\n".join(lines)


# ══════════════════════════════════════════════════════════
# F14: Patient Self-View (ผลฟอก + Hb trend)
# ══════════════════════════════════════════════════════════

def _portal_sign(hn):
    """HMAC signature binding a portal link to one HN (no expiry — revoke by rotating JWT_SECRET)."""
    import hashlib
    import hmac as _hmac
    key = (HdConfig.JWT_SECRET or "hd-portal").encode()
    return _hmac.new(key, ("portal:" + str(hn).upper()).encode(), hashlib.sha256).hexdigest()[:16]


def portal_token(hn):
    """Signed portal token for one patient: '<HN>.<sig>'."""
    return f"{hn}.{_portal_sign(hn)}"


def _portal_hn_from_token(token):
    """'<HN>.<sig>' → HN when the signature matches, else None. A bare HN is rejected."""
    import hmac as _hmac
    if "." not in (token or ""):
        return None
    hn, sig = token.rsplit(".", 1)
    if hn and sig and _hmac.compare_digest(sig, _portal_sign(hn)):
        return hn
    return None


@hd_bp.route("/my/<token>", methods=["GET"])
def patient_portal_api(token):
    """Patient Portal JSON API — full data for the patient-facing web page.

    token is the HMAC-signed '<HN>.<sig>' from portal_token(); a bare HN 404s,
    so the link staff hand out is the only way in (same data as the LIFF flow,
    which authenticates with LINE instead)."""
    import os
    import psycopg2
    from .patient_portal import portal_data
    hn = _portal_hn_from_token(token)
    if not hn:
        return jsonify({"error": "ลิงก์ไม่ถูกต้อง — ขอลิงก์ใหม่จากเจ้าหน้าที่คลินิก"}), 404
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "ระบบไม่พร้อม"}), 503
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        data = portal_data(conn, hn)
        conn.close()
        if not data:
            return jsonify({"error": "ไม่พบข้อมูลผู้ป่วย"}), 404
        return jsonify(data)
    except Exception as e:
        logger.error("patient_portal_api: %s", e)
        return jsonify({"error": str(e)}), 500


# ── Upgrade #5: AI Health Coach — Patient Chat API ───────────

@hd_bp.route("/my/<token>/ask", methods=["POST"])
def patient_health_coach(token):
    """AI Health Coach — ผู้ป่วยถามเรื่องสุขภาพผ่าน Portal.

    Rule-based (ไม่ใช้ External AI): วิเคราะห์จาก lab + sessions + profile
    ตอบเป็นภาษาไทยง่ายๆ ไม่เปิดเผยข้อมูลทางการแพทย์ที่ซับซ้อน
    """
    import os, psycopg2
    from datetime import datetime, timedelta, timezone

    hn = _portal_hn_from_token(token)
    if not hn:
        return jsonify({"error": "ลิงก์ไม่ถูกต้อง"}), 404

    data = request.get_json(silent=True) or {}
    question = (data.get("question") or "").strip()
    if not question or len(question) > 500:
        return jsonify({"answer": "กรุณาพิมพ์คำถามสั้นๆ (ไม่เกิน 500 ตัวอักษร) ค่ะ"})

    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"answer": "ระบบไม่พร้อมชั่วคราว กรุณาลองใหม่ค่ะ"})

    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        from .patient_portal import portal_data
        pd = portal_data(conn, hn)
        conn.close()
        if not pd:
            return jsonify({"answer": "ไม่พบข้อมูลของท่านในระบบค่ะ"})

        answer = _health_coach_answer(question, pd)
        return jsonify({"answer": answer})
    except Exception as e:
        logger.error("health-coach: %s", e)
        return jsonify({"answer": "ขออภัย ระบบขัดข้องชั่วคราว กรุณาลองใหม่ค่ะ"})


def _health_coach_answer(q, pd):
    """Rule-based AI Health Coach — ตอบคำถามผู้ป่วยจาก portal data."""
    q_lower = q.lower().replace(" ", "")
    profile = pd.get("profile", {})
    latest = pd.get("latest", {})
    interp = pd.get("interpretations", {})
    sessions = pd.get("sessions", [])
    tips = pd.get("tips", [])
    fluid = pd.get("fluid")
    idwg_list = pd.get("idwg", [])
    name = profile.get("name", "คุณ")
    # Short name
    short = name.split(" ")[0] if name else "คุณ"

    # ── Category: นัดฟอก / ตารางฟอก ──
    if any(k in q_lower for k in ["นัด", "ฟอกครั้งถัดไป", "ฟอกวันไหน", "ตารางฟอก", "วันฟอก", "รอบฟอก", "เมื่อไหร่"]):
        nd = profile.get("next_dialysis")
        sched = profile.get("schedule") or "-"
        shift = profile.get("shift") or ""
        if nd:
            return (f"📅 นัดฟอกครั้งถัดไปของ{short}: {nd['text']}\n"
                    f"ตารางประจำ: {sched} {shift}\n\n"
                    f"💡 ก่อนฟอก: จำกัดน้ำ, หลีกเลี่ยงเกลือ\n"
                    f"อย่าลืมชั่งน้ำหนักก่อนมาฟอกด้วยนะคะ")
        return f"ตารางฟอกของ{short}: {sched} {shift}"

    # ── Category: ผลเลือด / lab / เลือดจาง / Hb ──
    if any(k in q_lower for k in ["ผลเลือด", "แล็บ", "lab", "เลือดจาง", "hb", "hemoglobin", "ค่าเลือด", "โลหิตจาง"]):
        parts = []
        if "hb" in interp:
            parts.append(interp["hb"]["text"])
        if "ktv" in interp:
            parts.append(interp["ktv"]["text"])
        if "ferritin" in interp:
            parts.append(interp["ferritin"]["text"])
        if parts:
            header = f"🩺 สรุปผลเลือดล่าสุดของ{short}:\n\n"
            return header + "\n".join(f"• {p}" for p in parts) + "\n\n💡 ถ้ามีข้อสงสัย แจ้งแพทย์ในรอบฟอกถัดไปได้เลยค่ะ"
        return "ยังไม่มีผลเลือดในระบบค่ะ แจ้งเจ้าหน้าที่เพื่อบันทึกผลเลือดได้"

    # ── Category: น้ำหนัก / IDWG / DW ──
    if any(k in q_lower for k in ["น้ำหนัก", "idwg", "dw", "น้ำหนักแห้ง", "น้ำหนักขึ้น", "อ้วน", "ผอม"]):
        dw = profile.get("dry_weight")
        if idwg_list:
            last_idwg = idwg_list[-1]
            msg = f"⚖️ น้ำหนักแห้ง (DW) ของ{short}: {dw:.1f} kg\n\n" if dw else ""
            msg += f"น้ำหนักที่ขึ้นระหว่างรอบฟอกล่าสุด: {last_idwg['kg']:.1f} kg"
            if last_idwg.get("pct") is not None:
                msg += f" ({last_idwg['pct']:.0f}% ของ DW)"
                if last_idwg["pct"] > 5:
                    msg += "\n\n⚠️ เกินเป้า 5% — ควรจำกัดน้ำ < 1 ลิตร/วัน ลดเกลือ และหลีกเลี่ยงผลไม้ที่มีน้ำมาก"
                elif last_idwg["pct"] <= 3:
                    msg += "\n\n✅ ดีมาก! ควบคุมน้ำได้ดี"
                else:
                    msg += "\n\n👍 อยู่ในเกณฑ์ — พยายามรักษาไว้นะคะ"
            return msg
        if dw:
            return f"⚖️ น้ำหนักแห้ง (DW) ของ{short}: {dw:.1f} kg\nยังไม่มีข้อมูล IDWG ค่ะ"
        return "ยังไม่มีข้อมูลน้ำหนักในระบบค่ะ"

    # ── Category: น้ำ / สารน้ำ / BCM / บวม ──
    if any(k in q_lower for k in ["น้ำ", "สารน้ำ", "bcm", "บวม", "fluid", "ดื่มน้ำ", "กินน้ำ"]):
        if fluid:
            oh = fluid.get("oh", 0)
            msg = f"💧 สถานะน้ำในร่างกายของ{short}:\n{fluid['text']}\n(OH {'+' if oh>0 else ''}{oh:.1f} L)\n\n"
            if oh > 2:
                msg += "⚠️ มีน้ำเกินมาก:\n• จำกัดน้ำ < 500-750 mL/วัน\n• ลดเกลือให้มากที่สุด\n• อมน้ำแข็งแทนดื่มน้ำ"
            elif oh > 1:
                msg += "คำแนะนำ:\n• จำกัดน้ำ < 1 ลิตร/วัน\n• ลดเกลือ, หลีกเลี่ยงน้ำจิ้ม, ของหมักดอง"
            else:
                msg += "✅ น้ำในร่างกายอยู่ในเกณฑ์ดี — รักษาระดับนี้ไว้นะคะ"
            return msg
        return "💧 คำแนะนำทั่วไป:\n• จำกัดน้ำ < 1 ลิตร/วัน ในวันหยุดฟอก\n• ลดเกลือช่วยลดการกระหายน้ำ\n• อมน้ำแข็งก้อนเล็กแทนดื่มน้ำ\n• ชั่งน้ำหนักทุกวันเช้า"

    # ── Category: อาหาร / กิน / ทาน / diet ──
    if any(k in q_lower for k in ["อาหาร", "กิน", "ทาน", "diet", "โปรตีน", "ผลไม้", "ห้ามกิน", "กินอะไร"]):
        msg = f"🍽️ คำแนะนำอาหารสำหรับ{short}:\n\n"
        msg += "✅ ควรทาน:\n• โปรตีนสูง: ไข่ขาว, เนื้อปลา, อกไก่\n• ผักต้ม: ผักบุ้ง, แตงกวา, ฟักทอง\n\n"
        msg += "❌ หลีกเลี่ยง:\n• ผลไม้โพแทสเซียมสูง: กล้วย, ส้ม, มะละกอ, ทุเรียน\n• ของเค็ม: ปลาเค็ม, น้ำปลา, ซีอิ๊ว\n• ถั่ว, ช็อกโกแลต, โกโก้ (ฟอสฟอรัสสูง)\n"
        # Personalize from labs
        if latest.get("hb") and float(latest["hb"]) < 10:
            msg += "\n💡 Hb ต่ำ: เพิ่มเนื้อแดง, ตับ เพื่อเสริมธาตุเหล็ก"
        return msg

    # ── Category: ยา / ESA / เม็ดเลือด ──
    if any(k in q_lower for k in ["ยา", "esa", "epo", "เม็ดเลือด", "ฉีดยา", "เสริมเหล็ก", "iron"]):
        esa_drug = profile.get("esa_drug") or "-"
        esa_dose = profile.get("esa_dose") or ""
        msg = f"💊 ยาของ{short}:\n• กระตุ้นเม็ดเลือดแดง: {esa_drug} {esa_dose}\n\n"
        msg += "⚠️ สิ่งสำคัญ:\n• ฉีดยาตามแพทย์สั่ง อย่าปรับขนาดเอง\n• ถ้ามีอาการข้างเคียง (ปวดหัว, ความดันสูง) แจ้งแพทย์\n"
        msg += "• ไม่ควรหยุดยาเองเพราะอาจทำให้เลือดจางกลับมา"
        return msg

    # ── Category: ออกกำลังกาย ──
    if any(k in q_lower for k in ["ออกกำลัง", "exercise", "เดิน", "วิ่ง", "กีฬา", "สุขภาพ"]):
        return (f"🏃 การออกกำลังกายสำหรับผู้ป่วยฟอกเลือดอย่าง{short}:\n\n"
                "✅ แนะนำ:\n• เดินเร็ว 20-30 นาที/วัน ในวันที่ไม่ฟอก\n• ยืดเหยียดกล้ามเนื้อ\n• ปั่นจักรยาน (เบาๆ)\n\n"
                "❌ หลีกเลี่ยง:\n• ออกกำลังกายหนักในวันฟอก\n• ยกน้ำหนักด้วยแขนที่มี AVF/AVG\n• ว่ายน้ำถ้ายังมีสายฟอก (catheter)\n\n"
                "💡 เริ่มจากน้อยๆ เพิ่มทีละนิด สม่ำเสมอดีกว่าหนักแล้วหยุด")

    # ── Category: ผลฟอก / session ──
    if any(k in q_lower for k in ["ผลฟอก", "รอบฟอก", "session", "ฟอกล่าสุด", "ครั้งล่าสุด"]):
        if sessions:
            s = sessions[0]
            msg = f"📋 ผลฟอกล่าสุดของ{short} ({s['date']}):\n\n"
            if s.get("pre_weight"):
                msg += f"• น้ำหนักก่อนฟอก: {s['pre_weight']:.1f} kg\n"
            if s.get("post_weight"):
                msg += f"• น้ำหนักหลังฟอก: {s['post_weight']:.1f} kg\n"
            if s.get("uf"):
                msg += f"• UF (น้ำที่ดึงออก): {s['uf']:.0f} mL\n"
            if s.get("duration"):
                msg += f"• เวลาฟอก: {s['duration']:.1f} ชั่วโมง\n"
            msg += f"\nรวมฟอกในระบบ: {len(sessions)} รอบล่าสุด"
            return msg
        return "ยังไม่มีข้อมูลผลฟอกในระบบค่ะ"

    # ── Category: เส้นฟอก / AVF / catheter ──
    if any(k in q_lower for k in ["เส้นฟอก", "avf", "avg", "catheter", "สายฟอก", "เส้นเลือด", "fistula"]):
        va = profile.get("va") or "ไม่ระบุ"
        msg = f"🩸 เส้นฟอกเลือดของ{short}: {va}\n\n"
        if "avf" in va.lower() or "fistula" in va.lower():
            msg += "ดูแล AVF:\n• คลำ thrill (สั่น) ทุกวัน\n• ไม่วัดความดัน/เจาะเลือดแขนข้างนี้\n• ไม่สวมนาฬิกา/สร้อยรัด\n• ถ้าเลือดไม่หยุดหลังฟอก กดนาน 15 นาที"
        elif "catheter" in va.lower() or "perm" in va.lower():
            msg += "ดูแลสายฟอก:\n• อย่าเปิดผ้าปิดแผลเอง\n• ไม่แช่น้ำ/ว่ายน้ำ\n• ถ้าปวด บวม แดง มีไข้ แจ้งทันที"
        return msg

    # ── Category: สวัสดี / ทักทาย ──
    if any(k in q_lower for k in ["สวัสดี", "หวัดดี", "hello", "hi", "ดีจ้า", "สวัสดีค่ะ", "สวัสดีครับ"]):
        nd = profile.get("next_dialysis")
        greeting = f"สวัสดีค่ะ {short} 😊\n\n"
        if nd:
            greeting += f"📅 นัดฟอกถัดไป: {nd['text']}\n"
        if tips:
            greeting += f"\n💡 {tips[0].get('text', '')}"
        greeting += "\n\nพิมพ์ถามได้เลยค่ะ เช่น:\n• ผลเลือด\n• นัดฟอก\n• น้ำหนัก\n• อาหาร\n• ออกกำลังกาย"
        return greeting

    # ── Category: ขอบคุณ ──
    if any(k in q_lower for k in ["ขอบคุณ", "ขอบใจ", "thankyou", "thanks"]):
        return f"ยินดีค่ะ {short} 😊 ถ้ามีอะไรสงสัยถามได้ตลอดนะคะ ดูแลสุขภาพด้วยค่ะ 💪"

    # ── Default: แนะนำสิ่งที่ถามได้ ──
    return (f"ขอโทษค่ะ {short} ไม่แน่ใจว่าถามเรื่องอะไร 😅\n\n"
            "ลองถามเรื่องเหล่านี้ได้ค่ะ:\n"
            "📅 \"นัดฟอกครั้งถัดไป\"\n"
            "🩺 \"ผลเลือดล่าสุด\"\n"
            "⚖️ \"น้ำหนักของฉัน\"\n"
            "💧 \"ดื่มน้ำเท่าไหร่\"\n"
            "🍽️ \"กินอะไรดี\"\n"
            "💊 \"ยาของฉัน\"\n"
            "🏃 \"ออกกำลังกาย\"\n"
            "📋 \"ผลฟอกล่าสุด\"\n"
            "🩸 \"ดูแลเส้นฟอก\"")


@hd_bp.route("/my-results/<token>", methods=["GET"])
def patient_self_view(token):
    """Patient-facing page to view own HD results.

    Token = HN encrypted or simple HMAC-based token linked to LINE userId.
    For now: token = HN (will be upgraded to HMAC in production).
    """
    import os
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return "<h2>ระบบไม่พร้อมใช้งาน</h2>", 503

    # Decode token → HN (simple for now, upgrade to HMAC later)
    hn = token

    try:
        import psycopg2
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            # Patient info
            cur.execute("""
                SELECT patient_name, vascular_access, schedule_days, dry_weight
                FROM hd_patient_mapping WHERE hn = %s AND is_active = TRUE
            """, (hn,))
            prow = cur.fetchone()
            if not prow:
                conn.close()
                return "<h2>ไม่พบข้อมูล</h2>", 404

            # Last 10 sessions
            cur.execute("""
                SELECT session_date, pre_weight, post_weight, actual_uf,
                       hb_value, hct_value, esa_given, esa_drug_given,
                       notes, started_at, ended_at
                FROM hd_sessions s
                JOIN hd_patient_mapping p ON p.id = s.patient_id
                WHERE p.hn = %s AND s.status = 'completed'
                ORDER BY s.session_date DESC, s.started_at DESC
                LIMIT 10
            """, (hn,))
            sessions = cur.fetchall()

            # Hb trend (last 6 months)
            cur.execute("""
                SELECT session_date, hb_value
                FROM hd_sessions s
                JOIN hd_patient_mapping p ON p.id = s.patient_id
                WHERE p.hn = %s AND s.status = 'completed' AND s.hb_value IS NOT NULL
                ORDER BY s.session_date
                LIMIT 20
            """, (hn,))
            hb_data = cur.fetchall()
        conn.close()

        # Build SVG Hb trend chart
        hb_svg = _build_hb_trend_svg(hb_data)

        # Session rows
        session_rows = ""
        for s in sessions:
            dt = s[0].strftime("%d/%m") if s[0] else "-"
            duration = "-"
            if s[9] and s[10]:
                h = (s[10] - s[9]).total_seconds() / 3600
                duration = f"{h:.1f} ชม."
            uf = f"{int(s[3])} mL" if s[3] else "-"
            hb_str = f"{float(s[4]):.1f}" if s[4] else "-"
            esa_str = "💉" if s[6] else ("❌" if s[6] is False else "-")
            session_rows += f"""
            <tr>
              <td>{dt}</td>
              <td>{s[1] or '-'}→{s[2] or '-'}</td>
              <td>{uf}</td>
              <td>{hb_str}</td>
              <td>{esa_str}</td>
            </tr>"""

        return f"""<!DOCTYPE html>
<html lang="th">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ผลฟอกเลือด — {prow[0]}</title>
<style>
  *{{box-sizing:border-box;margin:0;padding:0}}
  body{{font-family:-apple-system,sans-serif;background:#f5f7fa;color:#2c3e50;padding:16px;max-width:480px;margin:0 auto}}
  .card{{background:#fff;border-radius:12px;padding:16px;margin-bottom:12px;box-shadow:0 1px 3px rgba(0,0,0,.08)}}
  .header{{text-align:center;padding:20px 0;}}
  .header h1{{font-size:1.2rem;color:#2980b9}}
  .header .name{{font-size:1.4rem;font-weight:800;margin-top:4px}}
  .info-row{{display:flex;justify-content:space-between;padding:8px 0;border-bottom:1px solid #eee;font-size:.9rem}}
  .info-row:last-child{{border:none}}
  .label{{color:#7f8c8d}}.value{{font-weight:600}}
  table{{width:100%;border-collapse:collapse;font-size:.8rem}}
  th{{background:#2980b9;color:#fff;padding:8px 6px;text-align:left}}
  td{{padding:8px 6px;border-bottom:1px solid #eee}}
  .chart-title{{font-size:.9rem;font-weight:700;margin-bottom:8px;color:#2c3e50}}
  .target-band{{font-size:.75rem;color:#27ae60;margin-top:4px}}
  .footer{{text-align:center;font-size:.75rem;color:#bdc3c7;margin-top:20px;padding:12px}}
</style>
</head>
<body>
  <div class="header">
    <h1>🏥 คลินิกระนอง รักษ์ไต</h1>
    <div class="name">{prow[0]}</div>
  </div>

  <div class="card">
    <div class="info-row"><span class="label">HN</span><span class="value">{hn}</span></div>
    <div class="info-row"><span class="label">ตารางฟอก</span><span class="value">{prow[2] or '-'}</span></div>
    <div class="info-row"><span class="label">Vascular Access</span><span class="value">{prow[1] or '-'}</span></div>
    <div class="info-row"><span class="label">Dry Weight</span><span class="value">{float(prow[3]):.1f} kg</span></div>
  </div>

  <div class="card">
    <div class="chart-title">📈 Hb Trend (เป้าหมาย 10-12 g/dL)</div>
    {hb_svg}
    <div class="target-band">🟢 เขียว = อยู่ในเป้าหมาย KDOQI</div>
  </div>

  <div class="card">
    <div class="chart-title">📋 ผลฟอกเลือดล่าสุด</div>
    <table>
      <tr><th>วันที่</th><th>น้ำหนัก</th><th>UF</th><th>Hb</th><th>ESA</th></tr>
      {session_rows}
    </table>
  </div>

  <div class="footer">
    HD Smart Monitoring v2.3<br>
    ข้อมูลนี้เป็นข้อมูลส่วนบุคคล กรุณาไม่เผยแพร่
  </div>
</body>
</html>"""
    except Exception as e:
        logger.error("patient_self_view error: %s", e)
        return f"<h2>เกิดข้อผิดพลาด</h2><p>{e}</p>", 500


def _build_hb_trend_svg(hb_data):
    """Build inline SVG Hb trend chart."""
    if not hb_data:
        return '<p style="color:#bdc3c7;text-align:center;padding:20px;">ยังไม่มีข้อมูล Hb</p>'

    w, h = 340, 160
    margin = {"t": 20, "r": 10, "b": 30, "l": 35}
    pw = w - margin["l"] - margin["r"]
    ph = h - margin["t"] - margin["b"]

    values = [float(r[1]) for r in hb_data]
    dates = [r[0].strftime("%d/%m") for r in hb_data]
    min_v = min(min(values) - 1, 8)
    max_v = max(max(values) + 1, 14)
    rng = max_v - min_v or 1

    # Target band (10-12)
    y_10 = margin["t"] + ph - ((10 - min_v) / rng * ph)
    y_12 = margin["t"] + ph - ((12 - min_v) / rng * ph)

    points = []
    dots = []
    for i, v in enumerate(values):
        x = margin["l"] + (i / max(len(values) - 1, 1)) * pw
        y = margin["t"] + ph - ((v - min_v) / rng * ph)
        points.append(f"{x:.1f},{y:.1f}")
        color = "#27ae60" if 10 <= v <= 12 else ("#e74c3c" if v < 10 else "#f39c12")
        dots.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{color}" stroke="#fff" stroke-width="1.5"/>')
        if i % max(1, len(values) // 5) == 0 or i == len(values) - 1:
            dots.append(f'<text x="{x:.1f}" y="{h - 5}" text-anchor="middle" font-size="9" fill="#7f8c8d">{dates[i]}</text>')
            dots.append(f'<text x="{x:.1f}" y="{y - 8:.1f}" text-anchor="middle" font-size="9" fill="{color}" font-weight="600">{v:.1f}</text>')

    polyline = " ".join(points)

    # Y-axis labels
    y_labels = ""
    for v in range(int(min_v), int(max_v) + 1, 2):
        y = margin["t"] + ph - ((v - min_v) / rng * ph)
        y_labels += f'<text x="{margin["l"]-5}" y="{y + 3:.1f}" text-anchor="end" font-size="9" fill="#7f8c8d">{v}</text>'
        y_labels += f'<line x1="{margin["l"]}" y1="{y:.1f}" x2="{w-margin["r"]}" y2="{y:.1f}" stroke="#ecf0f1" stroke-dasharray="3"/>'

    return f"""<svg viewBox="0 0 {w} {h}" style="width:100%;height:auto;">
  {y_labels}
  <rect x="{margin["l"]}" y="{y_12:.1f}" width="{pw}" height="{y_10 - y_12:.1f}" fill="rgba(39,174,96,0.08)" rx="2"/>
  <line x1="{margin["l"]}" y1="{y_10:.1f}" x2="{w-margin["r"]}" y2="{y_10:.1f}" stroke="#27ae60" stroke-dasharray="4" opacity=".4"/>
  <line x1="{margin["l"]}" y1="{y_12:.1f}" x2="{w-margin["r"]}" y2="{y_12:.1f}" stroke="#27ae60" stroke-dasharray="4" opacity=".4"/>
  <polyline points="{polyline}" fill="none" stroke="#3498db" stroke-width="2" stroke-linejoin="round"/>
  {"".join(dots)}
</svg>"""


# ── Daily Checklist ──────────────────────────────────────

# Standard checklist items
_CHECKLIST_ITEMS = {
    "pre_shift": [
        ("check_water_system", "ตรวจระบบน้ำ RO/DI"),
        ("check_dialysate", "ตรวจน้ำยาไตเทียม Dialysate"),
        ("check_machines", "ตรวจเครื่องฟอกเลือดทุกเครื่อง"),
        ("prepare_supplies", "เตรียมอุปกรณ์/เวชภัณฑ์"),
        ("check_emergency", "ตรวจเครื่องมือฉุกเฉิน (Defibrillator/O2)"),
        ("check_medications", "เตรียมยาประจำรอบ"),
        ("patient_list_ready", "ตรวจสอบรายชื่อผู้ป่วยนัดฟอก"),
    ],
    "during_shift": [
        ("vital_signs_recorded", "บันทึก Vital Signs ครบทุกราย"),
        ("uf_monitoring", "ติดตาม UF Goal ตามแผน"),
        ("machine_alarms_checked", "ตอบสนอง Machine Alarm ทันเวลา"),
        ("anticoag_given", "ให้ Anticoagulant ตามแผน"),
        ("esa_given_per_plan", "ฉีด ESA ตามแผนการรักษา"),
        ("complications_documented", "บันทึกภาวะแทรกซ้อน (ถ้ามี)"),
    ],
    "post_shift": [
        ("machines_cleaned", "ทำความสะอาดเครื่องฟอก"),
        ("supplies_restocked", "เติมอุปกรณ์/เวชภัณฑ์"),
        ("waste_disposed", "กำจัดขยะติดเชื้อ"),
        ("documentation_complete", "บันทึกข้อมูลครบถ้วน"),
        ("handover_done", "ส่งเวรเรียบร้อย"),
        ("area_cleaned", "ทำความสะอาดพื้นที่"),
    ],
}


@hd_bp.route("/checklist", methods=["GET"])
@require_role("physician", "nurse", "admin")
def get_checklist():
    """Get daily checklist status for a date+shift."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    current_shift = request.args.get("shift", "morning")
    date_str = request.args.get("date", _thai_today().isoformat())

    items = {}
    for cat, cat_items in _CHECKLIST_ITEMS.items():
        items[cat] = []
        for key, label in cat_items:
            items[cat].append({
                "key": key, "label": label,
                "checked": False, "checked_by": None, "checked_at": None, "notes": "",
            })

    if db_url:
        try:
            conn = psycopg2.connect(db_url, connect_timeout=5)
            with conn.cursor() as cur:
                # Auto-create table if not exists
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS hd_daily_checklist (
                        id SERIAL PRIMARY KEY,
                        checklist_date DATE NOT NULL,
                        shift VARCHAR(20) NOT NULL DEFAULT 'morning',
                        category VARCHAR(30) NOT NULL,
                        item_key VARCHAR(60) NOT NULL,
                        item_label VARCHAR(200) NOT NULL,
                        checked BOOLEAN NOT NULL DEFAULT FALSE,
                        checked_by INTEGER REFERENCES hd_users(id),
                        checked_at TIMESTAMP,
                        notes VARCHAR(300),
                        created_at TIMESTAMP DEFAULT NOW(),
                        UNIQUE(checklist_date, shift, item_key)
                    )
                """)
                conn.commit()

                cur.execute("""
                    SELECT item_key, checked, checked_at, notes
                    FROM hd_daily_checklist
                    WHERE checklist_date = %s AND shift = %s
                """, (date_str, current_shift))
                db_items = {r[0]: {"checked": r[1], "checked_at": (r[2].isoformat() + "Z") if r[2] else None, "notes": r[3]} for r in cur.fetchall()}

                for cat in items:
                    for item in items[cat]:
                        if item["key"] in db_items:
                            item["checked"] = db_items[item["key"]]["checked"]
                            item["checked_at"] = db_items[item["key"]]["checked_at"]
                            item["notes"] = db_items[item["key"]]["notes"] or ""
            conn.close()
        except Exception as e:
            logger.warning("checklist GET error: %s", e)

    total = sum(len(v) for v in items.values())
    done = sum(1 for cat in items.values() for it in cat if it["checked"])

    return jsonify({
        "date": date_str, "shift": current_shift,
        "items": items, "total": total, "done": done,
        "progress": round(done / total * 100) if total else 0,
    })


@hd_bp.route("/checklist", methods=["POST"])
@require_role("physician", "nurse", "admin")
def update_checklist():
    """Toggle a checklist item."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database configured"}), 503

    data = request.get_json(force=True, silent=True) or {}
    item_key = data.get("item_key")
    checked = data.get("checked", True)
    shift = data.get("shift", "morning")
    date_str = data.get("date", _thai_today().isoformat())
    notes = data.get("notes", "")

    if not item_key:
        return jsonify({"error": "item_key required"}), 400

    # Find the label
    label = item_key
    category = ""
    for cat, cat_items in _CHECKLIST_ITEMS.items():
        for k, l in cat_items:
            if k == item_key:
                label = l
                category = cat
                break

    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO hd_daily_checklist (checklist_date, shift, category, item_key, item_label, checked, checked_by, checked_at, notes)
                VALUES (%s, %s, %s, %s, %s, %s, %s, NOW(), %s)
                ON CONFLICT (checklist_date, shift, item_key) DO UPDATE
                SET checked = EXCLUDED.checked, checked_by = EXCLUDED.checked_by,
                    checked_at = NOW(), notes = EXCLUDED.notes
            """, (date_str, shift, category, item_key, label, checked, g.get("hd_user_id"), notes))
        conn.commit()
        conn.close()
        return jsonify({"saved": True, "item_key": item_key, "checked": checked})
    except Exception as e:
        logger.error("checklist POST error: %s", e)
        return jsonify({"error": str(e)}), 500


# Page routes are on hd_web (prefix /hd), not hd_bp (prefix /hd/api/v1)
# See below — checklist_page and morning_brief_page registered on hd_web


@hd_bp.route("/morning-brief/data", methods=["GET"])
@require_role("physician", "nurse", "admin")
def morning_brief_data():
    """Morning Brief JSON: today's summary for all shifts."""
    import os, psycopg2
    from .config import HdConfig
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    today = _thai_today()

    result = {
        "date": today.isoformat(),
        "date_thai": "",
        "shifts": {"morning": 0, "afternoon": 0, "evening": 0},
        "total_beds": HdConfig.TOTAL_BEDS,
        "today_patients": 0,
        "alerts": [],
        "dialyzer_warnings": [],
        "lab_abnormal": [],
        "checklist_progress": {},
    }

    # Thai date format
    thai_days = ["จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์", "อาทิตย์"]
    thai_months = ["", "ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.",
                   "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]
    result["date_thai"] = f"วัน{thai_days[today.weekday()]}ที่ {today.day} {thai_months[today.month]} {today.year + 543}"

    if not db_url:
        return jsonify(result)

    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            # Count sessions per shift today
            for shift in ["morning", "afternoon", "evening"]:
                cur.execute("""
                    SELECT COUNT(*) FROM hd_sessions
                    WHERE session_date = %s AND COALESCE(shift, 'morning') = %s
                      AND status IN ('scheduled', 'in_progress', 'completed')
                """, (today.isoformat(), shift))
                result["shifts"][shift] = cur.fetchone()[0]

            # Count today's scheduled patients
            day_map = {0: "จ", 1: "อ", 2: "พ", 3: "พฤ", 4: "ศ", 5: "ส", 6: "อา"}
            today_th = day_map.get(today.weekday(), "")
            if today_th:
                from .schedule_days import on_day as _on_day
                cur.execute("""
                    SELECT schedule_days FROM hd_patient_mapping
                    WHERE is_active = TRUE AND schedule_days IS NOT NULL
                """)
                result["today_patients"] = sum(1 for r in cur.fetchall() if _on_day(r[0], today.weekday()))

            # Pending alerts
            try:
                cur.execute("""
                    SELECT title, severity, created_at
                    FROM hd_clinical_alerts
                    WHERE created_at >= %s AND created_at < %s AND acknowledged = FALSE
                    ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END
                    LIMIT 10
                """, (datetime(today.year, today.month, today.day) - timedelta(hours=7),
                      datetime(today.year, today.month, today.day) + timedelta(hours=17)))
                # 2 ธ.ค. 2569: created_at เก็บ UTC — เดิมกรองวันแบบ UTC (ตี 0–7 น. ไทยตกวันก่อน) และแสดงเวลา UTC
                result["alerts"] = [{"title": r[0], "severity": r[1],
                                     "time": (r[2].replace(tzinfo=None) + timedelta(hours=7)).strftime("%H:%M") if r[2] else ""}
                                    for r in cur.fetchall()]
            except Exception:
                pass

            # Dialyzers near max reuse
            try:
                cur.execute("""
                    SELECT d.dialyzer_type, d.reuse_count, d.max_reuse, p.patient_name, p.hn
                    FROM hd_dialyzer_tracking d
                    JOIN hd_patient_mapping p ON p.id = d.patient_id
                    WHERE d.status = 'active' AND d.reuse_count >= d.max_reuse * 0.8
                    ORDER BY d.reuse_count DESC LIMIT 10
                """)
                result["dialyzer_warnings"] = [
                    {"patient": r[3], "hn": r[4], "type": r[0], "use": r[1], "max": r[2]}
                    for r in cur.fetchall()
                ]
            except Exception:
                pass

            # Checklist progress per shift
            for shift in ["morning", "afternoon", "evening"]:
                try:
                    cur.execute("""
                        SELECT COUNT(*) FILTER (WHERE checked = TRUE), COUNT(*)
                        FROM hd_daily_checklist
                        WHERE checklist_date = %s AND shift = %s
                    """, (today.isoformat(), shift))
                    row = cur.fetchone()
                    if row and row[1]:
                        result["checklist_progress"][shift] = {
                            "done": row[0], "total": row[1],
                            "pct": round(row[0] / row[1] * 100),
                        }
                except Exception:
                    pass

        conn.close()
    except Exception as e:
        logger.warning("morning_brief_data error: %s", e)

    return jsonify(result)


# ── Clinic Profile API ────────────────────────────────────

@hd_bp.route("/clinic-profile", methods=["GET"])
@require_role("physician", "nurse", "admin")
def get_clinic_profile():
    """Get all clinic profile data grouped by section."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    sections = {}
    if not db_url:
        return jsonify({"sections": sections})
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            # Table created by migration; schema fixed by boot script
            cur.execute("SELECT section, item_key, item_value, file_url, expires_at FROM hd_clinic_profile ORDER BY section, id")
            for r in cur.fetchall():
                sec = r[0]
                if sec not in sections:
                    sections[sec] = []
                sections[sec].append({
                    "key": r[1], "value": r[2], "file_url": r[3],
                    "expires_at": r[4].isoformat() if r[4] else None,
                })
        conn.close()
    except Exception as e:
        logger.warning("clinic_profile GET: %s", e)
    return jsonify({"sections": sections})


@hd_bp.route("/clinic-profile", methods=["POST"])
@require_role("physician", "admin")
def save_clinic_profile():
    """Save/update a clinic profile item."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    data = request.get_json(force=True, silent=True) or {}
    section = data.get("section")
    key = data.get("key")
    value = data.get("value", "")
    file_url = data.get("file_url")
    expires = data.get("expires_at")
    if not section or not key:
        return jsonify({"error": "section and key required"}), 400
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO hd_clinic_profile (section, item_key, item_value, file_url, expires_at, updated_by, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, NOW())
                ON CONFLICT (section, item_key) DO UPDATE
                SET item_value = EXCLUDED.item_value, file_url = EXCLUDED.file_url,
                    expires_at = EXCLUDED.expires_at, updated_by = EXCLUDED.updated_by, updated_at = NOW()
            """, (section, key, value, file_url, expires, g.get("hd_username") or str(g.get("hd_user_id") or "")))
        conn.commit()
        conn.close()
        return jsonify({"saved": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/clinic-profile/staff", methods=["GET"])
@require_role("physician", "nurse", "admin")
def get_staff_registry():
    """Get staff registry."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    staff = []
    if not db_url:
        return jsonify({"staff": staff})
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS hd_staff_registry (
                id SERIAL PRIMARY KEY, user_id INTEGER, full_name VARCHAR(200) NOT NULL,
                role VARCHAR(30) NOT NULL, license_number VARCHAR(50), license_expiry DATE,
                specialty VARCHAR(100), hd_training_course VARCHAR(200), hd_training_year INTEGER,
                cme_hours_this_year NUMERIC(5,1) DEFAULT 0, hbv_vaccine_status VARCHAR(30),
                phone VARCHAR(20), is_active BOOLEAN DEFAULT TRUE, created_at TIMESTAMP DEFAULT NOW())""")
            conn.commit()
            cur.execute("""SELECT id, full_name, role, license_number, license_expiry, specialty,
                           hd_training_course, hd_training_year, cme_hours_this_year, hbv_vaccine_status, phone, is_active
                    FROM hd_staff_registry WHERE is_active = TRUE ORDER BY role, full_name""")
            for r in cur.fetchall():
                staff.append({
                    "id": r[0], "name": r[1], "role": r[2], "license": r[3],
                    "license_expiry": r[4].isoformat() if r[4] else None,
                    "specialty": r[5], "training": r[6], "training_year": r[7],
                    "cme_hours": float(r[8]) if r[8] else 0, "hbv_status": r[9],
                    "phone": r[10], "active": r[11],
                })
        conn.close()
    except Exception as e:
        logger.warning("staff_registry GET: %s", e)
    return jsonify({"staff": staff})


@hd_bp.route("/clinic-profile/staff", methods=["POST"])
@require_role("physician", "admin")
def save_staff():
    """Add/update staff member."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "No database"}), 503
    data = request.get_json(force=True, silent=True) or {}
    name = data.get("name")
    role = data.get("role")
    if not name or not role:
        return jsonify({"error": "name and role required"}), 400
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            staff_id = data.get("id")
            if staff_id:
                cur.execute("""UPDATE hd_staff_registry SET full_name=%s, role=%s, license_number=%s,
                    license_expiry=%s, specialty=%s, hd_training_course=%s, hd_training_year=%s,
                    cme_hours_this_year=%s, hbv_vaccine_status=%s, phone=%s WHERE id=%s""",
                    (name, role, data.get("license"), data.get("license_expiry"),
                     data.get("specialty"), data.get("training"), data.get("training_year"),
                     data.get("cme_hours", 0), data.get("hbv_status"), data.get("phone"), staff_id))
            else:
                cur.execute("""INSERT INTO hd_staff_registry (full_name, role, license_number, license_expiry,
                    specialty, hd_training_course, hd_training_year, cme_hours_this_year, hbv_vaccine_status, phone)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                    (name, role, data.get("license"), data.get("license_expiry"),
                     data.get("specialty"), data.get("training"), data.get("training_year"),
                     data.get("cme_hours", 0), data.get("hbv_status"), data.get("phone")))
                staff_id = cur.fetchone()[0]
        conn.commit()
        conn.close()
        return jsonify({"saved": True, "id": staff_id})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/clinic-profile/staff/<int:staff_id>", methods=["DELETE"])
@require_role("physician", "admin")
def delete_staff(staff_id):
    """Delete staff member by ID."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no db"}), 500
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("DELETE FROM hd_staff_registry WHERE id = %s", (staff_id,))
            conn.commit()
        conn.close()
        return jsonify({"ok": True})
    except Exception as e:
        logger.warning("staff DELETE: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/clinic-profile/equipment", methods=["GET"])
@require_role("physician", "nurse", "admin")
def get_equipment():
    """Get equipment registry."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    equipment = []
    if not db_url:
        return jsonify({"equipment": equipment})
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS hd_equipment (
                id SERIAL PRIMARY KEY, equipment_type VARCHAR(30) NOT NULL, brand VARCHAR(100),
                model VARCHAR(100), serial_number VARCHAR(100), bed_number INTEGER,
                purchase_date DATE, status VARCHAR(20) DEFAULT 'active', last_pm_date DATE,
                next_pm_date DATE, pm_interval_days INTEGER DEFAULT 90, notes VARCHAR(300),
                created_at TIMESTAMP DEFAULT NOW())""")
            conn.commit()
            cur.execute("""SELECT id, equipment_type, brand, model, serial_number, bed_number,
                    purchase_date, status, last_pm_date, next_pm_date, notes, purchase_year, contract_end, contract_vendor
                    FROM hd_equipment ORDER BY equipment_type, bed_number""")
            today = (datetime.now(timezone.utc) + timedelta(hours=7)).date()
            for r in cur.fetchall():
                ce = r[12]
                equipment.append({
                    "id": r[0], "type": r[1], "brand": r[2], "model": r[3], "serial": r[4],
                    "bed": r[5], "purchase_date": r[6].isoformat() if r[6] else None,
                    "status": r[7], "last_pm": r[8].isoformat() if r[8] else None,
                    "next_pm": r[9].isoformat() if r[9] else None, "notes": r[10],
                    "purchase_year": r[11], "contract_end": ce.isoformat() if ce else None, "contract_vendor": r[13],
                    "contract_days_left": (ce - today).days if ce else None,
                })
        conn.close()
    except Exception as e:
        logger.warning("equipment GET: %s", e)
    return jsonify({"equipment": equipment})


@hd_bp.route("/clinic-profile/equipment", methods=["POST"])
@require_role("physician", "nurse", "admin")
def save_equipment():
    """Add or update equipment."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no db"}), 500
    data = request.get_json(force=True)
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS hd_equipment (
                id SERIAL PRIMARY KEY, equipment_type VARCHAR(30) NOT NULL, brand VARCHAR(100),
                model VARCHAR(100), serial_number VARCHAR(100), bed_number INTEGER,
                purchase_date DATE, status VARCHAR(20) DEFAULT 'active', last_pm_date DATE,
                next_pm_date DATE, pm_interval_days INTEGER DEFAULT 90, notes VARCHAR(300),
                created_at TIMESTAMP DEFAULT NOW())""")
            eid = data.get("id")
            py = data.get("purchase_year")
            try:
                py = int(py) if py not in (None, "") else None
                if py and py > 2400:
                    py -= 543          # พ.ศ. → ค.ศ.
            except (TypeError, ValueError):
                py = None
            if eid:
                cur.execute("""UPDATE hd_equipment SET equipment_type=%s, brand=%s, model=%s,
                    serial_number=%s, bed_number=%s, status=%s, last_pm_date=%s, next_pm_date=%s, notes=%s,
                    purchase_year=%s, contract_end=%s, contract_vendor=%s
                    WHERE id=%s""",
                    (data.get("type","dialysis_machine"), data.get("brand"), data.get("model"),
                     data.get("serial"), data.get("bed"), data.get("status","active"),
                     data.get("last_pm") or None, data.get("next_pm") or None,
                     data.get("notes"), py, data.get("contract_end") or None, data.get("contract_vendor") or None, eid))
            else:
                cur.execute("""INSERT INTO hd_equipment (equipment_type, brand, model, serial_number,
                    bed_number, status, last_pm_date, next_pm_date, notes, purchase_year, contract_end, contract_vendor)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                    (data.get("type","dialysis_machine"), data.get("brand"), data.get("model"),
                     data.get("serial"), data.get("bed"), data.get("status","active"),
                     data.get("last_pm") or None, data.get("next_pm") or None,
                     data.get("notes"), py, data.get("contract_end") or None, data.get("contract_vendor") or None))
                eid = cur.fetchone()[0]
            conn.commit()
        conn.close()
        return jsonify({"ok": True, "id": eid})
    except Exception as e:
        logger.warning("equipment POST: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/clinic-profile/equipment/import", methods=["POST"])
@require_role("physician", "admin")
def import_equipment():
    """นำเข้าทะเบียนเครื่องจากไฟล์ CSV/XLSX (คอลัมน์: เครื่องที่/เตียง, ยี่ห้อ, รุ่น, รหัสเครื่อง/S/N, ปีที่ซื้อ, สัญญาสิ้นสุด[, ประเภท, สถานะ]).
    จับคู่ด้วย Serial Number: มีอยู่แล้ว → อัปเดต, ไม่มี → เพิ่ม · ?dry_run=1 แสดงผลก่อน"""
    import os
    import psycopg2
    from .equipment_import import parse_file
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "ไม่มีไฟล์"}), 400
    try:
        rows, errors = parse_file(f.filename, f.read())
    except Exception as e:
        return jsonify({"error": f"อ่านไฟล์ไม่ได้: {e}"}), 400
    if not rows:
        return jsonify({"error": "; ".join(errors) or "ไม่พบแถวเครื่องในไฟล์"}), 400
    dry = request.args.get("dry_run") == "1"
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    conn = psycopg2.connect(db_url, connect_timeout=5)
    ins = upd = 0
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, serial_number FROM hd_equipment WHERE serial_number IS NOT NULL")
            by_sn = {str(sn).strip().upper(): eid for eid, sn in cur.fetchall()}
            for r in rows:
                eid = by_sn.get(r["serial"].upper()) if r.get("serial") else None
                r["action"] = "update" if eid else "insert"
                if dry:
                    continue
                if eid:
                    cur.execute("""UPDATE hd_equipment SET brand=%s, model=%s, bed_number=%s, purchase_year=%s, contract_end=%s,
                                   contract_vendor=COALESCE(%s, contract_vendor), equipment_type=%s,
                                   status=COALESCE(%s, status), notes=COALESCE(%s, notes) WHERE id=%s""",
                                (r["brand"], r["model"], r["bed"], r["purchase_year"], r["contract_end"], r.get("vendor"),
                                 r["type"], r.get("status"), r.get("notes"), eid))
                    upd += 1
                else:
                    cur.execute("""INSERT INTO hd_equipment (equipment_type, brand, model, serial_number, bed_number, status,
                                   purchase_year, contract_end, contract_vendor, notes)
                                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                                (r["type"], r["brand"], r["model"], r["serial"], r["bed"], r.get("status") or "active",
                                 r["purchase_year"], r["contract_end"], r.get("vendor"), r.get("notes")))
                    ins += 1
            if not dry:
                conn.commit()
    finally:
        conn.close()
    if not dry:
        log_action(user_id=g.get("hd_user_id"), action="equipment.import", resource_type="equipment", resource_id=None,
                   new_values={"file": f.filename, "inserted": ins, "updated": upd}, ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "dry_run": dry, "rows": rows, "inserted": ins, "updated": upd,
                    "to_insert": sum(1 for r in rows if r["action"] == "insert"), "to_update": sum(1 for r in rows if r["action"] == "update"),
                    "errors": errors})


@hd_bp.route("/clinic-profile/equipment/<int:equip_id>", methods=["DELETE"])
@require_role("physician", "admin")
def delete_equipment(equip_id):
    """Delete equipment by ID."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no db"}), 500
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("DELETE FROM hd_equipment WHERE id = %s", (equip_id,))
            conn.commit()
        conn.close()
        return jsonify({"ok": True})
    except Exception as e:
        logger.warning("equipment DELETE: %s", e)
        return jsonify({"error": str(e)}), 500


# ═══ Machine-Bed Mapping API (18 พ.ย. 2569) ═══════════════════

@hd_bp.route("/bed-machines", methods=["GET"])
@require_role("physician", "nurse", "admin")
def get_bed_machines():
    """ดึง mapping เตียง ↔ เครื่องฟอก (เฉพาะ dialysis_machine ที่ active)."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    mapping = {}  # {bed_number: {id, brand, model, serial, status}}
    if not db_url:
        return jsonify({"mapping": mapping, "total_beds": HdConfig.TOTAL_BEDS})
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""SELECT id, brand, model, serial_number, bed_number, status
                           FROM hd_equipment
                           WHERE equipment_type = 'dialysis_machine' AND bed_number IS NOT NULL
                           ORDER BY bed_number""")
            for r in cur.fetchall():
                mapping[str(r[4])] = {"id": r[0], "brand": r[1], "model": r[2],
                                      "serial": r[3], "bed": r[4], "status": r[5]}
        conn.close()
    except Exception as e:
        logger.warning("bed-machines GET: %s", e)
    return jsonify({"mapping": mapping, "total_beds": HdConfig.TOTAL_BEDS})


@hd_bp.route("/bed-machines/<int:bed_number>", methods=["PUT"])
@require_role("physician", "admin")
def set_bed_machine(bed_number):
    """ผูก/ถอดเครื่องฟอกกับเตียง. Body: {equipment_id: N} หรือ {equipment_id: null} เพื่อถอด."""
    import os, psycopg2
    if bed_number < 1 or bed_number > HdConfig.TOTAL_BEDS:
        return jsonify({"error": f"เตียงต้องอยู่ระหว่าง 1-{HdConfig.TOTAL_BEDS}"}), 400
    data = request.get_json(silent=True) or {}
    eq_id = data.get("equipment_id")
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no db"}), 500
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            if eq_id is None:
                # ถอดเครื่องออกจากเตียง
                cur.execute("UPDATE hd_equipment SET bed_number = NULL WHERE bed_number = %s AND equipment_type = 'dialysis_machine'", (bed_number,))
            else:
                # ตรวจว่าเครื่องมีอยู่จริง
                cur.execute("SELECT id, bed_number FROM hd_equipment WHERE id = %s AND equipment_type = 'dialysis_machine'", (eq_id,))
                eq = cur.fetchone()
                if not eq:
                    conn.close()
                    return jsonify({"error": "ไม่พบเครื่องฟอกนี้ในทะเบียน"}), 404
                # ถอดเครื่องเดิมออกจากเตียงนี้
                cur.execute("UPDATE hd_equipment SET bed_number = NULL WHERE bed_number = %s AND equipment_type = 'dialysis_machine'", (bed_number,))
                # ย้ายเครื่องใหม่มาเตียงนี้
                cur.execute("UPDATE hd_equipment SET bed_number = %s WHERE id = %s", (bed_number, eq_id))
            conn.commit()
        conn.close()
        log_action(user_id=g.get("hd_user_id"), action="bed_machine.set",
                   resource_type="bed", resource_id=bed_number,
                   new_values={"equipment_id": eq_id}, ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "bed": bed_number, "equipment_id": eq_id})
    except Exception as e:
        logger.warning("bed-machine PUT: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/clinic-profile/water-quality/<int:wq_id>", methods=["DELETE"])
@require_role("physician", "admin")
def delete_water_quality(wq_id):
    """Delete water quality log by ID."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no db"}), 500
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("DELETE FROM hd_water_quality WHERE id = %s", (wq_id,))
            # B12: the attached result file lives in hd_sop_files (sop_key water_quality_<id>) — remove it too
            try:
                cur.execute("SAVEPOINT wq_files")
                cur.execute("DELETE FROM hd_sop_files WHERE sop_key = %s", (f"water_quality_{wq_id}",))
                removed = cur.rowcount
                cur.execute("RELEASE SAVEPOINT wq_files")
            except Exception as fe:
                cur.execute("ROLLBACK TO SAVEPOINT wq_files")
                removed = 0
                logger.warning("water_quality DELETE files: %s", fe)
            conn.commit()
        conn.close()
        log_action(user_id=g.get("hd_user_id"), action="water_quality.delete", resource_type="water_quality",
                   resource_id=wq_id, new_values={"files_removed": removed}, ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "files_removed": removed})
    except Exception as e:
        logger.warning("water_quality DELETE: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/clinic-profile/incidents/<int:inc_id>", methods=["DELETE"])
@require_role("physician", "admin")
def delete_incident(inc_id):
    """Delete incident by ID."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no db"}), 500
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("DELETE FROM hd_incidents WHERE id = %s", (inc_id,))
            conn.commit()
        conn.close()
        return jsonify({"ok": True})
    except Exception as e:
        logger.warning("incidents DELETE: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/clinic-profile/water-quality", methods=["GET"])
@require_role("physician", "nurse", "admin")
def get_water_quality():
    """Get water quality test logs."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    logs = []
    if not db_url:
        return jsonify({"logs": logs})
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS hd_water_quality (
                id SERIAL PRIMARY KEY, test_date DATE NOT NULL, test_type VARCHAR(30) NOT NULL,
                parameter VARCHAR(100), result_value VARCHAR(100), unit VARCHAR(30),
                pass_fail VARCHAR(10) DEFAULT 'pass', method VARCHAR(100),
                tested_by VARCHAR(100), notes VARCHAR(300),
                created_at TIMESTAMP DEFAULT NOW())""")
            conn.commit()
            # Check which columns exist
            cur.execute("""SELECT column_name FROM information_schema.columns
                WHERE table_name='hd_water_quality'""")
            existing_cols = {r[0] for r in cur.fetchall()}

            # Build SELECT dynamically from what actually exists
            col_list = ['id', 'test_date', 'test_type']
            # These may or may not exist depending on migration version
            for c in ['parameter','result_value','unit','pass_fail','method','tested_by',
                       'lab_name','notes','send_date','file_name']:
                if c in existing_cols:
                    col_list.append(c)

            cur.execute(f"SELECT {','.join(col_list)} FROM hd_water_quality ORDER BY test_date DESC LIMIT 50")
            wq_rows = cur.fetchall()

            # Check which water_quality IDs have files in hd_sop_files
            file_map = {}
            try:
                cur.execute("""SELECT sop_key, filename FROM hd_sop_files WHERE sop_key LIKE 'water_quality_%'""")
                for fr in cur.fetchall():
                    wq_id_str = fr[0].replace('water_quality_', '')
                    try:
                        file_map[int(wq_id_str)] = fr[1]
                    except ValueError:
                        pass
            except Exception:
                pass

            for r in wq_rows:
                row = dict(zip(col_list, r))
                wq_id = row.get('id')
                entry = {
                    "id": wq_id,
                    "date": row['test_date'].isoformat() if row.get('test_date') else None,
                    "type": row.get('test_type'),
                    "parameter": row.get('parameter',''),
                    "value": row.get('result_value',''),
                    "unit": row.get('unit',''),
                    "pass_fail": row.get('pass_fail','pass'),
                    "method": row.get('method',''),
                    "tested_by": row.get('tested_by') or row.get('lab_name',''),
                    "notes": row.get('notes',''),
                    "send_date": row['send_date'].isoformat() if row.get('send_date') else None,
                    "file_id": wq_id if wq_id in file_map else None,
                    "file_name": file_map.get(wq_id),
                }
                logs.append(entry)
        conn.close()
    except Exception as e:
        logger.warning("water_quality GET: %s", e)
    return jsonify({"logs": logs})


@hd_bp.route("/clinic-profile/water-quality", methods=["POST"])
@require_role("physician", "nurse", "admin")
def save_water_quality():
    """Add water quality test result (supports JSON or multipart with file)."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no db"}), 500

    # Handle both JSON and FormData
    if request.content_type and 'multipart' in request.content_type:
        data = request.form.to_dict()
    else:
        data = request.get_json(force=True) or {}

    uploaded_file = request.files.get("file")
    has_file = False

    try:
        # Schema fixed by boot script in __init__.py
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            # Check actual columns
            cur.execute("""SELECT column_name FROM information_schema.columns
                WHERE table_name='hd_water_quality'""")
            existing = {r[0] for r in cur.fetchall()}
            logger.info("water_quality columns: %s", existing)

            # Build INSERT with only existing columns
            col_map = [
                ('test_date', data.get("date")),
                ('test_type', data.get("type", "bacteria")),
            ]
            # Use whatever columns exist
            if 'result_value' in existing:
                col_map.append(('result_value', data.get("value")))
            if 'unit' in existing:
                col_map.append(('unit', data.get("unit")))
            if 'pass_fail' in existing:
                col_map.append(('pass_fail', data.get("pass_fail", "pass")))
            if 'lab_name' in existing:
                col_map.append(('lab_name', data.get("tested_by")))
            if 'notes' in existing:
                col_map.append(('notes', data.get("notes")))
            # These columns may or may not exist
            if 'parameter' in existing:
                col_map.append(('parameter', data.get("parameter")))
            if 'method' in existing:
                col_map.append(('method', data.get("method")))
            if 'tested_by' in existing:
                col_map.append(('tested_by', data.get("tested_by")))
            if 'send_date' in existing:
                col_map.append(('send_date', data.get("send_date") or None))

            cols_str = ', '.join(c[0] for c in col_map)
            vals_str = ', '.join(['%s'] * len(col_map))
            vals = tuple(c[1] for c in col_map)

            cur.execute(f"INSERT INTO hd_water_quality ({cols_str}) VALUES ({vals_str}) RETURNING id", vals)
            new_id = cur.fetchone()[0]
            conn.commit()

            # Save file separately in hd_sop_files (reuse as general file storage)
            if uploaded_file and uploaded_file.filename:
                file_data_bin = uploaded_file.read()
                if len(file_data_bin) > 10 * 1024 * 1024:
                    return jsonify({"error": "ไฟล์ใหญ่เกิน 10 MB"}), 400
                cur.execute("""CREATE TABLE IF NOT EXISTS hd_sop_files (
                    id SERIAL PRIMARY KEY, sop_key VARCHAR(80) NOT NULL,
                    filename VARCHAR(255) NOT NULL, content_type VARCHAR(100),
                    file_size INTEGER, file_data BYTEA NOT NULL,
                    uploaded_by VARCHAR(100), uploaded_at TIMESTAMP DEFAULT NOW())""")
                cur.execute("""INSERT INTO hd_sop_files (sop_key, filename, content_type, file_size, file_data, uploaded_by)
                    VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
                    (f"water_quality_{new_id}", uploaded_file.filename, uploaded_file.content_type,
                     len(file_data_bin), psycopg2.Binary(file_data_bin), data.get("tested_by","")))
                file_id = cur.fetchone()[0]
                conn.commit()
                has_file = True
                logger.info("water_quality file saved: wq_id=%d file_id=%d name=%s", new_id, file_id, uploaded_file.filename)

            logger.info("water_quality saved: id=%d has_file=%s", new_id, has_file)
        conn.close()
        return jsonify({"ok": True, "id": new_id, "has_file": has_file})
    except Exception as e:
        logger.warning("water_quality POST: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/clinic-profile/water-quality/<int:wq_id>/file", methods=["GET"])
def download_water_quality_file(wq_id):
    """Download water quality file — no auth required (clinic admin docs, not patient data)."""
    import os, psycopg2
    from flask import Response
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no db"}), 500
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            # Files stored in hd_sop_files with sop_key = 'water_quality_<id>'
            cur.execute("""SELECT filename, content_type, file_data FROM hd_sop_files
                WHERE sop_key = %s ORDER BY id DESC LIMIT 1""", (f"water_quality_{wq_id}",))
            r = cur.fetchone()
        conn.close()
        if not r or not r[2]:
            return jsonify({"error": "ไม่พบไฟล์"}), 404
        resp = Response(bytes(r[2]), content_type=r[1] or 'application/octet-stream')
        resp.headers["Content-Disposition"] = _content_disposition(r[0], "water_quality")
        resp.headers["Content-Length"] = str(len(bytes(r[2])))
        return resp
    except Exception as e:
        logger.warning("water_quality file download: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/clinic-profile/incidents", methods=["GET"])
@require_role("physician", "nurse", "admin")
def get_incidents():
    """Get incident reports."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    incidents = []
    if not db_url:
        return jsonify({"incidents": incidents})
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS hd_incidents (
                id SERIAL PRIMARY KEY, incident_date TIMESTAMP NOT NULL,
                incident_type VARCHAR(30) NOT NULL, severity VARCHAR(20) DEFAULT 'minor',
                description TEXT, action_taken TEXT, reported_by VARCHAR(100),
                status VARCHAR(20) DEFAULT 'open', resolved_at TIMESTAMP,
                created_at TIMESTAMP DEFAULT NOW())""")
            conn.commit()
            cur.execute("""SELECT id, incident_date, incident_type, severity, description,
                action_taken, reported_by, status, resolved_at
                FROM hd_incidents ORDER BY incident_date DESC LIMIT 50""")
            for r in cur.fetchall():
                incidents.append({
                    "id": r[0], "date": r[1].isoformat()+"Z" if r[1] else None,
                    "type": r[2], "severity": r[3], "description": r[4],
                    "action": r[5], "reported_by": r[6], "status": r[7],
                    "resolved_at": r[8].isoformat()+"Z" if r[8] else None,
                })
        conn.close()
    except Exception as e:
        logger.warning("incidents GET: %s", e)
    return jsonify({"incidents": incidents})


@hd_bp.route("/clinic-profile/incidents", methods=["POST"])
@require_role("physician", "nurse", "admin")
def save_incident():
    """Report new incident."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no db"}), 500
    data = request.get_json(force=True)
    try:
        inc_date = data.get("date") or _thai_today().isoformat()
        reported_name = data.get("reported_by", "")

        # Use only columns that exist (boot script adds missing ones)
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""SELECT column_name FROM information_schema.columns
                WHERE table_name='hd_incidents'""")
            cols = {r[0] for r in cur.fetchall()}

            col_map = [('incident_date', inc_date),
                       ('incident_type', data.get("type", "other")),
                       ('severity', data.get("severity", "minor")),
                       ('status', 'open')]
            if 'description' in cols:
                col_map.append(('description', data.get("description")))
            if 'action_taken' in cols:
                col_map.append(('action_taken', data.get("action")))
            if 'reported_by' in cols:
                col_map.append(('reported_by', reported_name))
            # 25 พ.ย. 2569 (📼 Black Box): ผูก incident กับผู้ป่วย เพื่อให้โผล่ในเส้นเวลาของรอบนั้น
            if 'patient_hn' in cols and data.get("hn"):
                col_map.append(('patient_hn', str(data.get("hn"))[:20]))

            col_names = ', '.join(c[0] for c in col_map)
            placeholders = ', '.join(['%s'] * len(col_map))
            values = tuple(c[1] for c in col_map)
            cur.execute(f"INSERT INTO hd_incidents ({col_names}) VALUES ({placeholders}) RETURNING id", values)
            new_id = cur.fetchone()[0]
            conn.commit()
        conn.close()

        # ── Send LINE alert ──
        try:
            sev_map = {"minor": "🟢 เล็กน้อย", "moderate": "🟡 ปานกลาง",
                       "major": "🔴 รุนแรง", "sentinel": "🚨 Sentinel"}
            type_map = {"needle_stick": "เข็มตำ", "blood_spill": "เลือดหก",
                        "idh": "IDH", "fall": "พลัดตก", "air_embolism": "Air Embolism",
                        "dialyzer_rupture": "Dialyzer Rupture", "blood_leak": "Blood Leak",
                        "clotting": "Clotting", "allergic": "แพ้ยา", "infection": "ติดเชื้อ"}
            msg = (f"\n🛡 รายงานอุบัติการณ์ HD\n"
                   f"━━━━━━━━━━━\n"
                   f"ประเภท: {type_map.get(data.get('type'), data.get('type','อื่นๆ'))}\n"
                   f"ความรุนแรง: {sev_map.get(data.get('severity'), data.get('severity'))}\n"
                   f"รายละเอียด: {data.get('description','')[:100]}\n"
                   f"จัดการ: {data.get('action','')[:100]}\n"
                   f"ผู้รายงาน: {data.get('reported_by','')}\n"
                   f"━━━━━━━━━━━")
            sent = False
            line_err = ""
            # Method 1: LINE Push (if configured via LINE Messaging API)
            from flask import current_app
            push_fn = current_app.config.get("LINE_PUSH_FN")
            if push_fn:
                alert_ids = get_setting_value("alert_recipients", "")
                if not alert_ids:
                    alert_ids = get_setting_value("physician_line_id", "")
                if not alert_ids:
                    # Hardcoded fallback — Dr. Kamphon
                    alert_ids = "U1b1068cde88a06e88e53c014d1b83824"
                recipients = [r.strip() for r in alert_ids.split(",") if r.strip()] if alert_ids else []
                logger.info("incident LINE push: push_fn=%s, recipients=%d", bool(push_fn), len(recipients))
                for r in recipients:
                    try:
                        result = push_fn(r, msg)
                        logger.info("incident LINE push to %s: result=%s", r[:10], result)
                        sent = True
                    except Exception as pe:
                        line_err = str(pe)
                        logger.warning("incident LINE push failed: %s", pe)
            else:
                line_err = "LINE_PUSH_FN not configured"
                logger.warning("incident LINE: push_fn not available")
            # Also post to the nurse group (Messaging API) when configured
            try:
                gr = push_nurse_group(msg, fallback_recipients=False)
                if gr["sent"]:
                    sent = True
            except Exception as ne:
                logger.warning("incident nurse group: %s", ne)
            logger.info("incident LINE alert sent=%s", sent)
        except Exception as e2:
            logger.warning("incident LINE notify: %s", e2)

        return jsonify({"ok": True, "id": new_id, "line_sent": sent, "line_err": line_err if not sent else ""})
    except Exception as e:
        logger.warning("incidents POST: %s", e)
        return jsonify({"error": str(e)}), 500


# ── SOP Files (upload/download) ─────────────────────────

@hd_bp.route("/clinic-profile/sop-files", methods=["GET"])
@require_role("physician", "nurse", "admin")
def list_sop_files():
    """List SOP files, optionally filtered by sop_key."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    files = []
    if not db_url:
        return jsonify({"files": files})
    sop_key = request.args.get("sop_key", "")
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS hd_sop_files (
                id SERIAL PRIMARY KEY, sop_key VARCHAR(80) NOT NULL,
                filename VARCHAR(255) NOT NULL, content_type VARCHAR(100),
                file_size INTEGER, file_data BYTEA NOT NULL,
                uploaded_by VARCHAR(100), uploaded_at TIMESTAMP DEFAULT NOW())""")
            conn.commit()
            if sop_key:
                cur.execute("""SELECT id, sop_key, filename, content_type, file_size, uploaded_by, uploaded_at
                    FROM hd_sop_files WHERE sop_key = %s ORDER BY uploaded_at DESC""", (sop_key,))
            else:
                cur.execute("""SELECT id, sop_key, filename, content_type, file_size, uploaded_by, uploaded_at
                    FROM hd_sop_files ORDER BY uploaded_at DESC""")
            for r in cur.fetchall():
                files.append({
                    "id": r[0], "sop_key": r[1], "filename": r[2],
                    "content_type": r[3], "size": r[4], "uploaded_by": r[5],
                    "uploaded_at": r[6].isoformat() + "Z" if r[6] else None,
                })
        conn.close()
    except Exception as e:
        logger.warning("sop_files GET: %s", e)
    return jsonify({"files": files})


@hd_bp.route("/clinic-profile/sop-files", methods=["POST"])
@require_role("physician", "admin")
def upload_sop_file():
    """Upload a file for an SOP."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no db"}), 500

    sop_key = request.form.get("sop_key", "")
    uploaded_by = request.form.get("uploaded_by", "")
    f = request.files.get("file")
    if not f or not sop_key:
        return jsonify({"error": "sop_key and file required"}), 400

    filename = f.filename or "unknown"
    content_type = f.content_type or "application/octet-stream"
    file_data = f.read()
    file_size = len(file_data)

    # Limit 10 MB
    if file_size > 10 * 1024 * 1024:
        return jsonify({"error": "ไฟล์ใหญ่เกิน 10 MB"}), 400

    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS hd_sop_files (
                id SERIAL PRIMARY KEY, sop_key VARCHAR(80) NOT NULL,
                filename VARCHAR(255) NOT NULL, content_type VARCHAR(100),
                file_size INTEGER, file_data BYTEA NOT NULL,
                uploaded_by VARCHAR(100), uploaded_at TIMESTAMP DEFAULT NOW())""")
            cur.execute("""INSERT INTO hd_sop_files (sop_key, filename, content_type, file_size, file_data, uploaded_by)
                VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
                (sop_key, filename, content_type, file_size, psycopg2.Binary(file_data), uploaded_by))
            new_id = cur.fetchone()[0]
            conn.commit()
        conn.close()
        return jsonify({"ok": True, "id": new_id, "filename": filename, "size": file_size})
    except Exception as e:
        logger.warning("sop_files POST: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/clinic-profile/sop-files/<int:file_id>/download", methods=["GET"])
def download_sop_file(file_id):
    """Download SOP file — no auth required (clinic admin docs, not patient data)."""
    import os, psycopg2
    from flask import Response
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no db"}), 500
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT filename, content_type, file_data FROM hd_sop_files WHERE id = %s", (file_id,))
            r = cur.fetchone()
        conn.close()
        if not r:
            return jsonify({"error": "not found"}), 404
        filename, ctype, data = r[0], r[1], bytes(r[2])
        resp = Response(data, content_type=ctype)
        resp.headers["Content-Disposition"] = _content_disposition(filename, "sop_file")
        resp.headers["Content-Length"] = str(len(data))
        return resp
    except Exception as e:
        logger.warning("sop_files download: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/clinic-profile/sop-files/<int:file_id>", methods=["DELETE"])
@require_role("physician", "admin")
def delete_sop_file(file_id):
    """Delete a SOP file."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no db"}), 500
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("DELETE FROM hd_sop_files WHERE id = %s", (file_id,))
            conn.commit()
        conn.close()
        return jsonify({"ok": True})
    except Exception as e:
        logger.warning("sop_files DELETE: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/clinic-profile/self-assessment", methods=["GET"])
@require_role("physician", "nurse", "admin")
def get_self_assessment():
    """Get self-assessment checklist data.
    29 พ.ย. 2569: ใช้ตาราง hd_srt_self_check — ของเดิมชื่อชน hd_self_assessment ใน migrations (คนละสคีมา: ไม่มีคอลัมน์ checked) ทำให้อ่าน/บันทึกล้มเงียบมาตลอด"""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    items = []
    if not db_url:
        return jsonify({"items": items})
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS hd_srt_self_check (
                id SERIAL PRIMARY KEY, category VARCHAR(100) NOT NULL,
                item_key VARCHAR(100) NOT NULL, checked BOOLEAN DEFAULT FALSE,
                evidence TEXT, assessed_by VARCHAR(100), assessed_at TIMESTAMP,
                UNIQUE(category, item_key))""")
            conn.commit()
            cur.execute("SELECT category, item_key, checked, evidence, assessed_by, assessed_at FROM hd_srt_self_check ORDER BY id")
            for r in cur.fetchall():
                items.append({"category": r[0], "key": r[1], "checked": r[2], "evidence": r[3], "assessed_by": r[4],
                              "assessed_at": (r[5].isoformat() + "Z") if r[5] else None})
        conn.close()
    except Exception as e:
        logger.warning("self_assessment GET: %s", e)
    return jsonify({"items": items})


@hd_bp.route("/clinic-profile/self-assessment", methods=["POST"])
@require_role("physician", "nurse", "admin")
def save_self_assessment():
    """Save self-assessment checklist."""
    import os, psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no db"}), 500
    data = request.get_json(force=True)
    items = data.get("items", [])
    try:
        conn = psycopg2.connect(db_url, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS hd_srt_self_check (
                id SERIAL PRIMARY KEY, category VARCHAR(100) NOT NULL,
                item_key VARCHAR(100) NOT NULL, checked BOOLEAN DEFAULT FALSE,
                evidence TEXT, assessed_by VARCHAR(100), assessed_at TIMESTAMP,
                UNIQUE(category, item_key))""")
            who = g.get("hd_username") or str(g.get("hd_user_id") or "")
            for item in items:
                cur.execute("""INSERT INTO hd_srt_self_check (category, item_key, checked, assessed_by, assessed_at)
                    VALUES (%s, %s, %s, %s, NOW())
                    ON CONFLICT (category, item_key) DO UPDATE SET checked = EXCLUDED.checked,
                        assessed_by = EXCLUDED.assessed_by, assessed_at = NOW()""",
                    (item.get("category"), item.get("key"), bool(item.get("checked", False)), who))
            conn.commit()
        conn.close()
        log_action(user_id=g.get("hd_user_id"), action="self_assessment.save", resource_type="clinic_profile",
                   new_values={"items": len(items), "checked": sum(1 for i in items if i.get("checked"))},
                   ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "saved": len(items)})
    except Exception as e:
        logger.warning("self_assessment POST: %s", e)
        return jsonify({"error": str(e)}), 500


# ═══════════════════════════════════════════════════════════════════════════════
# 28 พ.ย. 2569 — ชุด "ว้าว 3 โลก": 🕵️ หมอเงา · 💬 ถามชาร์ต · 💊 ตรวจกำยา · 🩺 ฟังเสียงเส้น · ⏳ Time Machine
# ทั้งหมด additive · สวิตช์ ⚙️ ปิดเป็นค่าเริ่มต้น · ไม่แตะเส้นทางเดิม
# ═══════════════════════════════════════════════════════════════════════════════

def _w3_db():
    import os
    import psycopg2
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return None
    return psycopg2.connect(db_url, connect_timeout=5)


def _w3_base_url():
    import os
    return (os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("BASE_URL") or "https://ranong-raktai-ai-cloud.onrender.com").rstrip("/")


def _w3_physician_ids():
    ids = get_setting_value("alert_recipients", "") or get_setting_value("physician_line_id", "")
    return [r.strip() for r in (ids or "").split(",") if r.strip()]


# ── 🕵️ หมอเงา ─────────────────────────────────────────────────────────────────

def run_shadow_doc(trigger="manual", user=None, dry_run=False):
    """รอบเช้า (หรือกดเอง): อ่านผู้ป่วยทุกคน → บันทึก findings → push แพทย์ 1:1 (เฉพาะเมื่อเปิดสวิตช์ หรือ dry_run)."""
    from flask import current_app
    from . import shadow_doc as _sd
    conn = _w3_db()
    if conn is None:
        return {"error": "no database"}
    try:
        push_fn = current_app.config.get("LINE_PUSH_FN") if not dry_run else None
        quiet = int(float(get_setting_value(_sd.QUIET_KEY, str(_sd.DEFAULT_QUIET_DAYS)) or _sd.DEFAULT_QUIET_DAYS))
        res = _sd.run(conn, push_fn=push_fn, recipients=_w3_physician_ids() if push_fn else None, base_url=_w3_base_url(),
                      quiet_days=quiet, dry_run=dry_run)
    finally:
        conn.close()
    if not dry_run:
        try:
            log_action(user_id=user, action="shadow_doc.run", resource_type="shadow_doc",
                       new_values={k: v for k, v in res.items() if k != "message"} | {"trigger": trigger}, ip_address="")
        except Exception:
            pass
    return res


def shadow_doc_scheduled():
    """เรียกจาก scheduler รายชั่วโมง — ทำงานเฉพาะชั่วโมงที่ตั้ง (ค่าเริ่มต้น 06:xx ไทย) และเมื่อเปิดสวิตช์"""
    from . import shadow_doc as _sd
    if not _sd.is_enabled():
        return {"skipped": "off"}
    return run_shadow_doc(trigger="scheduled")


@hd_bp.route("/shadow/findings", methods=["GET"])
@require_role("physician", "nurse", "admin")
def shadow_findings():
    from . import shadow_doc as _sd
    conn = _w3_db()
    if conn is None:
        return jsonify({"findings": [], "error": "no db"})
    try:
        return jsonify({"findings": _sd.list_findings(conn, request.args.get("status", "open")), "enabled": _sd.is_enabled()})
    finally:
        conn.close()


@hd_bp.route("/shadow/run", methods=["POST"])
@require_role("physician", "admin")
def shadow_run():
    body = request.get_json(silent=True) or {}
    dry = bool(body.get("dry_run"))
    res = run_shadow_doc(trigger="manual", user=g.get("hd_user_id"), dry_run=dry)
    return jsonify(res)


@hd_bp.route("/shadow/findings/<int:fid>", methods=["POST"])
@require_role("physician", "admin")
def shadow_ack(fid):
    from . import shadow_doc as _sd
    body = request.get_json(silent=True) or {}
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        ok = _sd.ack(conn, fid, body.get("status", "ack"), g.get("hd_username") or str(g.get("hd_user_id") or ""), body.get("note", ""))
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="shadow_doc.ack", resource_type="shadow_finding", resource_id=str(fid),
               new_values={"status": body.get("status", "ack")}, ip_address=request.remote_addr or "")
    return jsonify({"ok": ok})


@hd_web.route("/shadow")
def shadow_page():
    return render_template("hd_shadow.html")


# ── 💬 ถามชาร์ตได้ ─────────────────────────────────────────────────────────────

@hd_bp.route("/ask", methods=["POST"])
@require_role("physician", "admin")
def ask_chart_api():
    from . import ask_chart as _ac
    if not _ac.is_enabled():
        return jsonify({"error": "ยังไม่เปิดใช้ — ⚙️ ตั้งค่า → ask_chart"}), 409
    body = request.get_json(silent=True) or {}
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        res = _ac.answer(conn, body.get("question", ""), who=g.get("hd_username") or str(g.get("hd_user_id") or ""), channel="web")
    finally:
        conn.close()
    return jsonify(res)


@hd_bp.route("/ask/history", methods=["GET"])
@require_role("physician", "admin")
def ask_chart_history():
    from . import ask_chart as _ac
    conn = _w3_db()
    if conn is None:
        return jsonify({"items": []})
    try:
        return jsonify({"items": _ac.history(conn), "enabled": _ac.is_enabled(), "schema": _ac.schema_card()})
    finally:
        conn.close()


@hd_web.route("/ask")
def ask_chart_page():
    return render_template("hd_ask_chart.html")


def ask_chart_line(question, who_label="physician", channel="line"):
    """ทางเข้าจาก LINE 1:1 ของแพทย์/แอดมิน (server.py hook) — ลองคำสั่งสำเร็จรูปของ @รักษ์ไต ก่อน
    (เตียง/วันนี้/HN/ยา/ลิงก์…) ถ้าไม่เข้ากฎ → 💬 ถามชาร์ต (AI, อ่านอย่างเดียว) · คืน None เมื่อปิดสวิตช์ทั้งคู่"""
    from . import ask_chart as _ac
    from .group_assistant import answer as _ga_answer
    conn = _w3_db()
    if conn is None:
        return "ฐานข้อมูลไม่พร้อม"
    try:
        try:
            rule = _ga_answer(conn, question, base_url=_w3_base_url(), ai_fallback=False)
        except Exception as e:
            logger.info("ask_chart_line rules: %s", type(e).__name__)
            rule = None
        if rule and not rule.startswith("ไม่พบ \""):
            return rule
        if not _ac.is_enabled():
            return rule
        return _ac.answer(conn, question, who=who_label, channel=channel, base_url=_w3_base_url()).get("text") or rule
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ── 💊 ตรวจกำยา ──────────────────────────────────────────────────────────────

def _pill_hn_from_token(token):
    from .patient_engage import parse_token
    from . import pill_check as _pc
    hn, _ = parse_token(_pc.TOKEN_KIND, str(token or ""), max_age_days=_pc.TOKEN_DAYS)
    return hn


@hd_web.route("/pill/<token>")
def pill_page(token):
    from . import pill_check as _pc
    hn = _pill_hn_from_token(token)
    return render_template("hd_pill_check.html", token=token, valid=bool(hn) and _pc.is_enabled(), enabled=_pc.is_enabled(),
                           slot_now=_pc.slot_now(), slots=[(s, _pc.SLOT_TH[s]) for s in _pc.SLOTS])


@hd_bp.route("/pill/expected", methods=["GET"])
def pill_expected():
    """ผู้ป่วย (token) ดูว่ามื้อนี้คลินิกจัดอะไรไว้ + มีรูปอ้างอิงไหม"""
    from . import pill_check as _pc
    hn = _pill_hn_from_token(request.args.get("token", ""))
    if not hn or not _pc.is_enabled():
        return jsonify({"error": "ลิงก์หมดอายุหรือยังไม่เปิดใช้"}), 403
    slot = request.args.get("slot") or _pc.slot_now()
    if slot not in _pc.SLOTS:
        slot = _pc.slot_now()
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        with conn.cursor() as cur:
            exp = _pc.expected_for(cur, hn, slot)
            ref = _pc.get_reference(cur, hn, slot, with_image=False)
        conn.rollback()
    finally:
        conn.close()
    return jsonify({"slot": slot, "slot_th": _pc.SLOT_TH[slot], "expected": [{"drug": e["drug"], "dose": e["dose"], "tabs": e["tabs"]} for e in exp],
                    "has_reference": bool(ref), "reference_at": (ref or {}).get("created_at")})


@hd_bp.route("/pill/analyze", methods=["POST"])
def pill_analyze():
    from . import pill_check as _pc
    hn = _pill_hn_from_token(request.form.get("token", ""))
    if not hn or not _pc.is_enabled():
        return jsonify({"error": "ลิงก์หมดอายุหรือยังไม่เปิดใช้ — ขอลิงก์ใหม่จากคลินิก"}), 403
    slot = request.form.get("slot") or _pc.slot_now()
    if slot not in _pc.SLOTS:
        slot = _pc.slot_now()
    f = request.files.get("image")
    if not f:
        return jsonify({"error": "ไม่พบรูป"}), 400
    data = f.read()
    if not data or len(data) > _pc.MAX_IMG:
        return jsonify({"error": "รูปว่างหรือใหญ่เกิน 6 MB"}), 400
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        with conn.cursor() as cur:
            exp = _pc.expected_for(cur, hn, slot)
            ref = _pc.get_reference(cur, hn, slot, with_image=True)
        res = _pc.analyze(data, exp, ref_img=(ref or {}).get("image"), slot=slot)
        if res.get("error"):
            err = res["error"]
            msg = {"busy": "ระบบ AI กำลังยุ่ง รอ 10 วินาทีแล้วกด 'ลองอีกครั้ง'", "no_credit": "ระบบ AI ไม่พร้อม — แจ้งคลินิก",
                   "no_api_key": "ระบบ AI ยังไม่ตั้งค่า — แจ้งคลินิก"}.get(err, "ระบบตอบไม่ทันรอบนี้ กด 'ลองอีกครั้ง' ด้วยรูปเดิมได้")
            if str(err).startswith("api:4"):   # 401/403/404 = คีย์/รุ่น AI มีปัญหา — ลองซ้ำไม่ช่วย
                msg = "ระบบ AI ไม่พร้อม — แจ้งคลินิก"
            # 2 ธ.ค. 2569: บอกรหัสเล็ก ๆ ให้เจ้าหน้าที่/ผู้ดูแลระบบรู้สาเหตุ (เดิมเห็นแค่ "ตอบไม่ทัน" ทุกกรณี)
            msg = f"{msg} (รหัส {str(err)[:24]})"
            logger.warning("pill analyze failed: %s", err)
            return jsonify({"error": msg, "code": err}), 502
        text = _pc.patient_text(res, slot, exp, bool(ref))
        with conn.cursor() as cur:
            cid = _pc.record_check(cur, hn, slot, res, text, bool(ref))
        conn.commit()
    finally:
        conn.close()
    return jsonify({"check_id": cid, "verdict": res["verdict"], "text": text, "pills_seen": res.get("pills_seen"),
                    "missing": res.get("missing"), "extra": res.get("extra"), "has_reference": bool(ref), "slot_th": _pc.SLOT_TH[slot]})


@hd_bp.route("/pill/notify", methods=["POST"])
def pill_notify():
    """ผู้ป่วยกด 'แจ้งพยาบาล' → ข้อความอย่างเดียวเข้ากลุ่มพยาบาล (ไม่มีรูป)"""
    from . import pill_check as _pc
    body = request.get_json(silent=True) or {}
    hn = _pill_hn_from_token(body.get("token", ""))
    if not hn or not _pc.is_enabled():
        return jsonify({"error": "ลิงก์หมดอายุ"}), 403
    cid = body.get("check_id")
    conn = _w3_db()
    name, text, slot_th = "", "", ""
    if conn is not None:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT patient_name FROM hd_patient_mapping WHERE hn = %s", (hn,))
                r = cur.fetchone()
                name = r[0] if r else ""
                if cid:
                    cur.execute("SELECT text, slot FROM hd_pill_checks WHERE id = %s AND hn = %s", (cid, hn))
                    r = cur.fetchone()
                    if r:
                        text, slot_th = r[0] or "", _pc.SLOT_TH.get(r[1], r[1] or "")
                    cur.execute("UPDATE hd_pill_checks SET notified = TRUE WHERE id = %s AND hn = %s", (cid, hn))
            conn.commit()
        finally:
            conn.close()
    msg = (f"💊 ผู้ป่วย {name or ''} (HN {hn}) ตรวจกำยามื้อ{slot_th}จากบ้าน แล้วกดแจ้งพยาบาล\n" +
           (text.split("\n")[0] if text else "") + f"\nโทรกลับ/ตรวจรายการยาให้ด้วย · {_w3_base_url()}/hd/pill-board")
    res = push_nurse_group(msg)
    return jsonify({"ok": bool(res.get("sent")), "method": res.get("method")})


@hd_bp.route("/patients/hn/<hn>/pill-refs", methods=["GET"])
@require_role("physician", "nurse", "admin")
def pill_refs_list(hn):
    from . import pill_check as _pc
    conn = _w3_db()
    if conn is None:
        return jsonify({"refs": [], "expected": {}, "checks": [], "error": "no db"}), 503
    refs, exp, checks, errs = [], {}, [], []
    try:
        with conn.cursor() as cur:
            # แต่ละส่วนแยก savepoint — ส่วนใดล้มให้บอกชื่อส่วนนั้น ไม่ให้ทั้งหน้าว่าง (28 พ.ย. 2569)
            for name, fn in (("refs", lambda: _pc.list_references(cur, hn)),
                             ("expected", lambda: {s_: _pc.expected_for(cur, hn, s_) for s_ in _pc.SLOTS}),
                             ("checks", lambda: _pc.recent_checks(cur, hn, days=30))):
                try:
                    cur.execute("SAVEPOINT pr")
                    val = fn()
                    cur.execute("RELEASE SAVEPOINT pr")
                    if name == "refs":
                        refs = val
                    elif name == "expected":
                        exp = val
                    else:
                        checks = val
                except Exception as e:  # noqa: BLE001
                    try:
                        cur.execute("ROLLBACK TO SAVEPOINT pr")
                    except Exception:
                        pass
                    logger.warning("pill-refs %s: %s: %s", name, type(e).__name__, str(e)[:160])
                    errs.append(f"{name}: {type(e).__name__}: {str(e)[:120]}")
        conn.commit()
    except Exception as e:  # noqa: BLE001
        errs.append(f"db: {type(e).__name__}: {str(e)[:120]}")
    finally:
        try:
            conn.close()
        except Exception:
            pass
    link = None
    try:
        link = _pc.link_for(hn, _w3_base_url()) if _pc.is_enabled() else None
    except Exception as e:  # noqa: BLE001
        errs.append(f"link: {type(e).__name__}")
    return jsonify({"refs": refs, "expected": {s_: [{"drug": e["drug"], "dose": e["dose"], "tabs": e["tabs"]} for e in v] for s_, v in exp.items()},
                    "checks": checks, "link": link, "enabled": _pc.is_enabled(), "errors": errs})


@hd_bp.route("/patients/hn/<hn>/pill-refs", methods=["POST"])
@require_role("physician", "nurse", "admin")
def pill_refs_save(hn):
    from . import pill_check as _pc
    slot = request.form.get("slot", "")
    f = request.files.get("image")
    if slot not in _pc.SLOTS or not f:
        return jsonify({"error": "ต้องระบุมื้อและรูป"}), 400
    data = f.read()
    if not data or len(data) > _pc.MAX_IMG:
        return jsonify({"error": "รูปว่างหรือใหญ่เกิน 6 MB"}), 400
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        with conn.cursor() as cur:
            items = _pc.expected_for(cur, hn, slot)
            rid = _pc.save_reference(cur, hn, slot, data, items=[{"drug": e["drug"], "dose": e["dose"], "tabs": e["tabs"]} for e in items],
                                     note=request.form.get("note", ""), who=g.get("hd_username") or str(g.get("hd_user_id") or ""))
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="pill_ref.save", resource_type="patient", resource_id=hn,
               new_values={"slot": slot, "ref_id": rid}, ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "id": rid, "slot": slot})


@hd_bp.route("/patients/hn/<hn>/pill-refs/<int:rid>/delete", methods=["POST"])
@require_role("physician", "nurse", "admin")
def pill_ref_delete(hn, rid):
    """ลบรูปอ้างอิง (soft: active=FALSE) — ถ่ายผิด/ไม่ชัด/อัปโหลดผิด · ไม่ลบไฟล์ทิ้ง เพื่อตรวจย้อนหลังได้"""
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE hd_pill_reference SET active = FALSE, note = LEFT(CONCAT_WS(' · ', NULLIF(note,''), %s), 300) WHERE id = %s AND hn = %s AND active = TRUE RETURNING slot",
                        (f"ลบโดย {g.get('hd_username') or g.get('hd_user_id')}", rid, hn))
            r = cur.fetchone()
        conn.commit()
    finally:
        conn.close()
    if not r:
        return jsonify({"error": "ไม่พบรูป หรือถูกลบไปแล้ว"}), 404
    log_action(user_id=g.get("hd_user_id"), action="pill_ref.delete", resource_type="patient", resource_id=hn,
               new_values={"ref_id": rid, "slot": r[0]}, ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "slot": r[0]})


@hd_bp.route("/patients/hn/<hn>/pill-refs/<int:rid>/image", methods=["GET"])
@require_role("physician", "nurse", "admin")
def pill_ref_image(hn, rid):
    from flask import Response
    conn = _w3_db()
    if conn is None:
        return "no db", 503
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT image, mime FROM hd_pill_reference WHERE id = %s AND hn = %s", (rid, hn))
            r = cur.fetchone()
    finally:
        conn.close()
    if not r:
        return "not found", 404
    return Response(bytes(r[0]), mimetype=r[1] or "image/jpeg", headers={"Cache-Control": "private, max-age=300"})


@hd_bp.route("/pill/board", methods=["GET"])
@require_role("physician", "nurse", "admin")
def pill_board():
    from . import pill_check as _pc
    conn = _w3_db()
    if conn is None:
        return jsonify({"checks": []})
    try:
        with conn.cursor() as cur:
            checks = _pc.recent_checks(cur, None, days=int(request.args.get("days", 14)))
        conn.commit()
    finally:
        conn.close()
    return jsonify({"checks": checks, "enabled": _pc.is_enabled()})


@hd_web.route("/pill-ref/<hn>")
def pill_ref_page(hn):
    return render_template("hd_pill_ref.html", patient_hn=hn)


@hd_web.route("/pill-board")
def pill_board_page():
    return render_template("hd_pill_board.html")


# ── 🩺 ฟังเสียงเส้นฟอก ──────────────────────────────────────────────────────────

def _bruit_hn_from_token(token):
    from .patient_engage import parse_token
    from . import bruit_check as _bc
    hn, _ = parse_token(_bc.TOKEN_KIND, str(token or ""), max_age_days=_bc.TOKEN_DAYS)
    return hn


@hd_web.route("/bruit/<token>")
def bruit_page(token):
    from . import bruit_check as _bc
    hn = _bruit_hn_from_token(token)
    return render_template("hd_bruit.html", token=token, valid=bool(hn) and _bc.is_enabled(), enabled=_bc.is_enabled())


@hd_bp.route("/bruit/record", methods=["POST"])
def bruit_record():
    from . import bruit_check as _bc
    body = request.get_json(silent=True) or {}
    hn = _bruit_hn_from_token(body.get("token", ""))
    if not hn or not _bc.is_enabled():
        return jsonify({"error": "ลิงก์หมดอายุหรือยังไม่เปิดใช้ — ขอลิงก์ใหม่จากคลินิก"}), 403
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        with conn.cursor() as cur:
            res = _bc.record(cur, hn, body.get("features") or {}, source="patient")
            cur.execute("SELECT patient_name FROM hd_patient_mapping WHERE hn = %s", (hn,))
            r = cur.fetchone()
            name = r[0] if r else ""
            if res.get("notify"):
                try:
                    pr = push_nurse_group(_bc.nurse_text(hn, name, res, _w3_base_url()))
                    if pr.get("sent"):
                        cur.execute("UPDATE hd_bruit_records SET notified = TRUE WHERE id = %s", (res["id"],))
                        res["notified"] = True
                except Exception as e:
                    logger.warning("bruit notify: %s", type(e).__name__)
        conn.commit()
    finally:
        conn.close()
    return jsonify({k: v for k, v in res.items() if k != "va_level"})


@hd_bp.route("/bruit/notify", methods=["POST"])
def bruit_notify():
    from . import bruit_check as _bc
    body = request.get_json(silent=True) or {}
    hn = _bruit_hn_from_token(body.get("token", ""))
    if not hn or not _bc.is_enabled():
        return jsonify({"error": "ลิงก์หมดอายุ"}), 403
    conn = _w3_db()
    name = ""
    last = {}
    if conn is not None:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT patient_name FROM hd_patient_mapping WHERE hn = %s", (hn,))
                r = cur.fetchone()
                name = r[0] if r else ""
                h = _bc.history(cur, hn, limit=1)
                last = h[0] if h else {}
        finally:
            conn.close()
    res = push_nurse_group(f"🩺 ผู้ป่วย {name} (HN {hn}) กดแจ้งพยาบาลจากหน้า 'ฟังเสียงเส้นฟอก' — ผลล่าสุด: "
                           f"{_bc.LEVEL_TH.get(last.get('level'), last.get('level') or '-')}\nโทรกลับสอบถาม thrill/ปวด/บวม · {_w3_base_url()}/hd/bruit")
    return jsonify({"ok": bool(res.get("sent"))})


@hd_bp.route("/bruit/board", methods=["GET"])
@require_role("physician", "nurse", "admin")
def bruit_board():
    from . import bruit_check as _bc
    conn = _w3_db()
    if conn is None:
        return jsonify({"rows": []})
    try:
        with conn.cursor() as cur:
            rows = _bc.board(cur, days=int(request.args.get("days", 90)))
        conn.commit()
    finally:
        conn.close()
    return jsonify({"rows": rows, "enabled": _bc.is_enabled()})


@hd_bp.route("/patients/hn/<hn>/bruit", methods=["GET"])
@require_role("physician", "nurse", "admin")
def bruit_history_api(hn):
    from . import bruit_check as _bc
    conn = _w3_db()
    if conn is None:
        return jsonify({"items": []})
    try:
        with conn.cursor() as cur:
            items = _bc.history(cur, hn, limit=60)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"items": items, "link": _bc.link_for(hn, _w3_base_url()) if _bc.is_enabled() else None, "enabled": _bc.is_enabled()})


@hd_bp.route("/patients/hn/<hn>/bruit/reset-baseline", methods=["POST"])
@require_role("physician", "admin")
def bruit_reset_baseline(hn):
    from . import bruit_check as _bc
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        with conn.cursor() as cur:
            n = _bc.reset_baseline(cur, hn)
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="bruit.reset_baseline", resource_type="patient", resource_id=hn,
               new_values={"cleared": n}, ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "cleared": n})


@hd_bp.route("/patients/hn/<hn>/bruit/hide", methods=["POST"])
@require_role("physician", "admin")
def bruit_hide(hn):
    """30 พ.ย. 2569: เอาชื่อออกจากกระดานเสียงเส้นฟอก (ซ่อน ไม่ลบ · อัดครั้งใหม่จะกลับมาแสดง)."""
    from . import bruit_check as _bc
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        with conn.cursor() as cur:
            n = _bc.hide_from_board(cur, hn)
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="bruit.hide", resource_type="patient", resource_id=hn,
               new_values={"hidden": n}, ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "hidden": n})


@hd_web.route("/bruit")
def bruit_board_page():
    return render_template("hd_bruit_board.html")


# ── ⏳ Kidney Time Machine ──────────────────────────────────────────────────────

@hd_bp.route("/patients/hn/<hn>/time-machine", methods=["GET"])
@require_role("physician", "nurse", "admin")
def time_machine_api(hn):
    from . import time_machine as _tm
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        data = _tm.build(conn, hn, days=int(request.args.get("days", 548)))
        conn.rollback()
    finally:
        conn.close()
    if not data:
        return jsonify({"error": "ไม่พบผู้ป่วย"}), 404
    return jsonify(data)


@hd_bp.route("/patients/hn/<hn>/time-machine/what-if", methods=["POST"])
@require_role("physician", "nurse", "admin")
def time_machine_whatif(hn):
    from . import time_machine as _tm
    body = request.get_json(silent=True) or {}
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        data = _tm.build(conn, hn)
        conn.rollback()
    finally:
        conn.close()
    if not data:
        return jsonify({"error": "ไม่พบผู้ป่วย"}), 404
    return jsonify(_tm.what_if(data, body))


@hd_web.route("/patient/<hn>/time-machine")
def time_machine_page(hn):
    return render_template("hd_time_machine.html", patient_hn=hn)


# ── 🗑 28 พ.ย. 2569: ทิ้งเอกสารกองกลางที่ไม่ใช่เอกสารผู้ป่วย (รูปอาหาร/ของทั่วไปที่ส่งผิด) ──
# ใช้ "ซ่อน" ของดัชนีเอกสารเดิม (logical delete — ไฟล์ใน GCS ไม่ถูกลบ, SA ไม่มีสิทธิ์ลบอยู่แล้ว)
# กู้คืนได้ที่ถังขยะ หรือคำสั่ง LINE 'เลิกซ่อน <รหัส>' เดิม · เฉพาะแพทย์/แอดมิน · ลง audit + hd_doc_cleanup_log
_DISCARD_PREFIX = "not_document"


@hd_bp.route("/documents/<ref>/discard", methods=["POST"])
@require_role("physician", "admin")
def document_discard(ref):
    import os
    from .patient_docs import srv, doc_hn, log_cleanup
    data = request.get_json(silent=True) or {}
    reason = (data.get("reason") or "ไม่ใช่เอกสารผู้ป่วย")[:80]
    try:
        s = srv()
        doc, err = s._find_doc_by_prefix(ref)
        if doc is None:
            return jsonify({"error": err}), 404
        if (doc.get("category") or "") != "review" and not data.get("force"):
            return jsonify({"error": "ทิ้งได้เฉพาะเอกสารกองกลาง (ยังไม่มีเจ้าของ) — ใบในแฟ้มผู้ป่วยให้ใช้ย้าย/เปลี่ยนหมวดแทน"}), 400
        di = current_app.config.get("DOC_INDEX")
        if di is None:
            return jsonify({"error": "document index ไม่พร้อม"}), 503
        full_id = doc.get("document_id") or ""
        who = g.get("hd_username") or str(g.get("hd_user_id") or "")
        ok = di.set_hidden(full_id, True, reason=f"{_DISCARD_PREFIX}: {reason} (โดย {who})")
        if not ok:
            return jsonify({"error": "ซ่อนไม่สำเร็จ"}), 500
        log_cleanup(os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", ""),
                    doc_id=full_id[:8], action="discard", hn_from=doc_hn(doc), hn_to="", category_from=doc.get("category", ""),
                    category_to="trash", path_left=doc.get("gcs_object_path", ""), reason=reason, user_id=g.get("hd_user_id"))
        log_action(user_id=g.get("hd_user_id"), action="document.discard", resource_type="document", resource_id=full_id[:8],
                   new_values={"reason": reason, "path": doc.get("gcs_object_path", "")}, ip_address=request.remote_addr or "")
        return jsonify({"ok": True, "doc8": full_id[:8], "restorable": True})
    except Exception as e:
        logger.error("doc discard: %s", e)
        return jsonify({"error": str(e)}), 500


@hd_bp.route("/documents/trash", methods=["GET"])
@require_role("physician", "nurse", "admin")
def document_trash_list():
    di = current_app.config.get("DOC_INDEX")
    if di is None:
        return jsonify({"items": []})
    try:
        di._ensure_fresh()
    except Exception:
        pass
    items = []
    for d in list(getattr(di, "_doc_map", {}).values()):
        if d.get("hidden") and str(d.get("hidden_reason") or "").startswith(_DISCARD_PREFIX):
            doc_id = d.get("document_id") or ""
            path = d.get("gcs_object_path") or ""
            items.append({"doc8": doc_id[:8], "hidden_at": (d.get("hidden_at") or "")[:16].replace("T", " "),
                          "reason": d.get("hidden_reason"), "filename": (d.get("original_filename") or path.rsplit("/", 1)[-1])[:60],
                          "is_image": path.lower().endswith((".jpg", ".jpeg", ".png")),
                          "date": (d.get("submitted_at") or d.get("received_at") or d.get("upload_date") or "")[:10]})
    items.sort(key=lambda x: x["hidden_at"], reverse=True)
    return jsonify({"items": items[:200], "count": len(items)})


@hd_bp.route("/documents/<ref>/restore", methods=["POST"])
@require_role("physician", "admin")
def document_restore(ref):
    di = current_app.config.get("DOC_INDEX")
    if di is None:
        return jsonify({"error": "document index ไม่พร้อม"}), 503
    try:
        di._ensure_fresh()
    except Exception:
        pass
    prefix = (ref or "").strip().lower()
    matches = [d for d in getattr(di, "_doc_map", {}).values() if d.get("hidden") and (d.get("document_id") or "").lower().startswith(prefix)]
    if len(prefix) < 6 or not matches:
        return jsonify({"error": "ไม่พบรายการในถังขยะ"}), 404
    if len(matches) > 1:
        return jsonify({"error": "รหัสกำกวม ระบุให้ยาวขึ้น"}), 400
    full_id = matches[0].get("document_id") or ""
    if not di.set_hidden(full_id, False):
        return jsonify({"error": "กู้คืนไม่สำเร็จ"}), 500
    log_action(user_id=g.get("hd_user_id"), action="document.restore", resource_type="document", resource_id=full_id[:8],
               new_values={}, ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "doc8": full_id[:8]})


# ── 💊📄 Med Sheet Reader ขั้นที่ 3 (28 พ.ย. 2569 — "อนุมัติขั้น3เลยครับ") ──────────────────
def med_sheet_line_hook(filepath, doc_id, patient_hn_folder, line_user_id):
    """เรียกจาก server.py หลังใบถูกจัดเป็น 'rx' และเก็บแฟ้มแล้ว (ใน thread ของ process_file_async) ·
    ปิดสวิตช์ med_sheet_ai = ไม่ทำอะไร · ไม่ raise"""
    import threading
    from flask import current_app
    from . import line_med_bridge as _lmb
    if not _lmb.is_enabled():
        return {"status": "off"}
    try:
        push_fn = current_app.config.get("LINE_PUSH_FN")
    except Exception:
        push_fn = None
    try:
        with open(filepath, "rb") as fh:
            data = fh.read()
    except Exception as e:
        return {"status": f"no_file:{type(e).__name__}"}
    base = _w3_base_url()
    # อ่าน 2 รอบใช้เวลา 20–40 วิ → ทำใน thread แยก ไม่ถ่วงคำตอบ "เก็บเอกสารแล้ว" ของทางเดิม
    t = threading.Thread(target=_lmb.handle, args=(filepath, doc_id, patient_hn_folder, line_user_id),
                         kwargs={"push_fn": push_fn, "base_url": base, "who": "line", "data": data},
                         name=f"med-sheet-{(doc_id or '')[:8]}", daemon=True)
    t.start()
    return {"status": "queued", "bytes": len(data)}


# ── 🔎 28 พ.ย. 2569: ตามรอยเอกสาร LINE → HD (ทำไมค่าไม่โผล่ในหน้า Lab/ยา) ──────────────────
def _trace_doc(d, storage, cur, ctx=None):
    """คืน dict อธิบายเส้นทางของเอกสาร 1 ใบ: ประเภท → แฟ้ม/HN → ผลอ่าน → แถวใน HD → สถานะยืนยัน + ข้อแนะนำ
    ctx (30 พ.ย. 2569): {"newest_rx": {hn: (doc_id, date)}} จาก med_rescue.newest_rx_by_hn — บอกว่าใบยานี้มีใบใหม่กว่าไหม"""
    from .lab_sync import _doc_hn
    doc_id = d.get("document_id") or ""
    cat = d.get("category") or ""
    hn = _doc_hn(d)
    folder = d.get("patient_hn_folder") or ""
    when = (d.get("submitted_at") or d.get("received_at") or d.get("upload_date") or "")[:16].replace("T", " ")
    t = {"doc8": doc_id[:8], "category": cat, "folder": folder, "hn": hn, "when": when, "hidden": bool(d.get("hidden")),
         "steps": [], "verdict": "", "fix": ""}
    steps = t["steps"]
    steps.append({"ok": True, "text": f"รับจาก LINE {when} · ประเภท {cat or '?'}"})
    if d.get("hidden"):
        steps.append({"ok": False, "text": f"ถูกซ่อน/ทิ้ง ({d.get('hidden_reason') or ''})"})
        t["verdict"] = "ถูกซ่อน — ไม่เข้าระบบ HD"
        t["fix"] = "กู้คืนจากถังขยะในกล่องรอหมอถ้าต้องการ"
        return t
    if cat == "review" or not hn:
        steps.append({"ok": False, "text": "ยังไม่รู้ว่าเป็นของใคร (อยู่ในเอกสารกองกลาง) — HD ต้องรู้ HN ก่อนจึงจะลิงก์ค่า"})
        t["verdict"] = "ค้างที่กองกลาง"
        t["fix"] = "กล่องรอหมอ → เอกสารกองกลาง → ↪️ ย้ายเข้า HN แล้วรอ ≤5 นาที"
        return t
    cur.execute("SELECT id, patient_name FROM hd_patient_mapping WHERE hn = %s", (hn,))
    pr = cur.fetchone()
    if not pr:
        steps.append({"ok": False, "text": f"แฟ้ม {folder} → HN {hn} แต่ HN นี้ไม่อยู่ในทะเบียน HD"})
        t["verdict"] = "HN ไม่อยู่ใน HD"
        t["fix"] = "เพิ่มผู้ป่วยใน HD (ทะเบียนผู้ป่วย) ด้วย HN เดียวกัน หรือย้ายเอกสารเข้า HN ที่ถูก"
        return t
    pid, pname = pr
    steps.append({"ok": True, "text": f"แฟ้ม {folder} → HN {hn} {pname or ''} (อยู่ใน HD)"})
    if cat == "lab":
        raw = None
        try:
            raw = storage.get(f"_lab_results/{doc_id}.json") if storage else None
        except Exception:
            raw = None
        if not raw:
            rs = None
            try:
                cur.execute("SAVEPOINT tr_rs")
                cur.execute("SELECT status, tries, note, tried_at FROM hd_lab_rescue WHERE doc_id = %s", (doc_id,))
                rs = cur.fetchone()
                cur.execute("RELEASE SAVEPOINT tr_rs")
            except Exception:
                cur.execute("ROLLBACK TO SAVEPOINT tr_rs")
            steps.append({"ok": False, "text": "ไม่มีผลอ่านค่าตอนรับจาก LINE — OCR/regex อ่านตัวเลขไม่ได้ และ Lab Sheet Reader ไม่ได้อ่าน (สวิตช์ lab_sheet_ai ปิดตอนส่ง หรือคิวเต็ม)"})
            if rs:
                st_th = {"read_ok": "อ่านซ้ำสำเร็จ → รอซิงก์เข้า HD", "no_values": "AI อ่านซ้ำแล้วไม่พบค่าแล็บในรูป (อาจไม่ใช่ใบแล็บ/ภาพไม่ชัด)",
                         "ai_fail": f"อ่านซ้ำไม่สำเร็จ (ลองแล้ว {rs[1]} ครั้ง) จะลองอีกรอบถัดไป", "off": "รอเปิดสวิตช์ lab_sheet_ai แล้วระบบจะอ่านซ้ำให้เอง",
                         "unsupported": "ไฟล์ชนิดนี้อ่านซ้ำไม่ได้"}.get(rs[0], rs[0])
                steps.append({"ok": rs[0] == "read_ok", "text": f"ระบบอ่านซ้ำอัตโนมัติ: {st_th}" + (f" — {rs[2]}" if rs[2] else "")})
            else:
                steps.append({"ok": False, "text": "รอระบบอ่านซ้ำอัตโนมัติ (รอบละ ≤4 ใบ ทุก 5 นาที เมื่อเปิด lab_sheet_ai)"})
            t["verdict"] = "อ่านค่าไม่ได้ตอนรับ → ระบบจะอ่านซ้ำด้วย AI ให้เอง"
            t["fix"] = "เปิด ⚙️ lab_sheet_ai แล้วรอ/กด 'ซิงก์ตอนนี้' · ถ้า AI ยังอ่านไม่ได้: กรอกที่หน้า Lab → 'เพิ่มผล Lab' หรือถ่ายใหม่ให้ชัด"
            return t
        try:
            import json as _j
            rep = _j.loads(raw if isinstance(raw, str) else raw.decode("utf-8"))
            n = len(rep.get("results") or [])
        except Exception:
            n = -1
        steps.append({"ok": n > 0, "text": f"ผลอ่านค่า: {n} รายการ" + (" (สถานะ approved ในระบบเอกสาร)" if (rep or {}).get("status") == "approved" else "")})
        cur.execute("SELECT id, verified_status, COALESCE(specimen_date, doc_date), verified_by, delta_flags FROM hd_lab_docs WHERE doc_id = %s", (doc_id,))
        row = cur.fetchone()
        if not row:
            steps.append({"ok": False, "text": "ยังไม่ถูกคัดลอกเข้า hd_lab_docs — รอบซิงก์ทุก 5 นาที (เดิม 30 นาที) หรือไม่มีค่าตัวเลขเลย"})
            t["verdict"] = "รอซิงก์"
            t["fix"] = "กด 'ซิงก์ตอนนี้' ด้านบน แล้วดูใหม่"
            return t
        rid, vs, ld, vby, dflags = row
        steps.append({"ok": True, "text": f"อยู่ใน HD แล้ว (แถว #{rid}, วันที่ {ld}) · สถานะ {vs or 'pending'}" + (f" โดย {vby}" if vby else "") + (f" · {dflags}" if dflags else "")})
        t["doc_row_id"] = rid
        if (vs or "pending") == "pending":
            t["verdict"] = "อยู่ใน HD แต่ 'รอยืนยัน' — หน้า Lab แสดงเป็น ⏳ และไม่ถือเป็นค่าทางการจนกว่าจะยืนยัน"
            t["fix"] = "กล่องรอหมอ → แล็บรอยืนยัน → เทียบรูป → ✅ (หรือ 'ยืนยันทั้งชุด')"
        elif vs == "rejected":
            t["verdict"] = "ถูกปฏิเสธในกล่องรอหมอ — ไม่แสดง"
            t["fix"] = "ถ้าปฏิเสธผิด กรอกใหม่ที่หน้า Lab"
        else:
            t["verdict"] = "ลิงก์สำเร็จ — แสดงในหน้า Lab แล้ว"
        return t
    if cat in ("rx", "medication"):
        rd = []
        try:
            cur.execute("SAVEPOINT tr_rd")
            cur.execute("SELECT read_id, n_items FROM hd_med_sheet_reads WHERE source_doc = %s", (f"line:{doc_id[:8]}",))
            rd = cur.fetchall()
            cur.execute("RELEASE SAVEPOINT tr_rd")
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT tr_rd")
        # ร่างจากใบนี้: รอบรูปยา (source_doc = doc_id) · ขั้น 3/HD (source_doc = sheet:<read_id> ของผลอ่านที่ผูกกับ doc นี้)
        src_keys = [f"sheet:{x[0]}" for x in rd if x and x[0]]
        cur.execute("""SELECT COUNT(*), SUM(CASE WHEN verify_status='ai_draft' THEN 1 ELSE 0 END),
                              SUM(CASE WHEN verify_status IN ('confirmed','merged') THEN 1 ELSE 0 END)
                       FROM hd_medication_orders WHERE patient_id = %s AND (source_doc LIKE %s OR source_doc = %s OR source_doc = ANY(%s::text[]))""",
                    (pid, f"%{doc_id[:8]}%", doc_id, src_keys))
        c = cur.fetchone() or (0, 0, 0)
        seen = None
        try:
            cur.execute("SAVEPOINT tr_sn")
            cur.execute("SELECT n_items FROM hd_med_doc_seen WHERE doc_id = %s", (doc_id,))
            seen = cur.fetchone()
            cur.execute("RELEASE SAVEPOINT tr_sn")
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT tr_sn")
        rs = None
        try:
            cur.execute("SAVEPOINT tr_mr")
            cur.execute("SELECT status, tries, note, tried_at FROM hd_med_rescue WHERE doc_id = %s", (doc_id,))
            rs = cur.fetchone()
            cur.execute("RELEASE SAVEPOINT tr_mr")
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT tr_mr")
        if rd:
            steps.append({"ok": True, "text": f"Med Sheet Reader (ขั้น 3) อ่านแล้ว {len(rd)} หน้า · รายการ {sum(x[1] or 0 for x in rd)}"})
        if seen and (seen[0] or 0) < 0:
            why = {-1: "ไม่รู้ HN", -2: "ไม่ใช่รูป (PDF) — รอบรูปยาเดิมอ่านเฉพาะ jpg/png", -3: "ดึงไฟล์ไม่ได้", -4: "AI อ่านไม่ได้"}.get(seen[0], "?")
            steps.append({"ok": False, "text": f"รอบ 'รูปยาจาก LINE' ข้ามใบนี้: {why}"})
        if c[0]:
            steps.append({"ok": True, "text": f"ร่างยา {c[0]} รายการ · รอยืนยัน {c[1] or 0} · รับแล้ว {c[2] or 0}"})
            t["verdict"] = "ลิงก์สำเร็จ" + (" — ยังรอยืนยันในกล่องรอหมอ" if (c[1] or 0) else "")
            t["fix"] = "กล่องรอหมอ → ร่างยา → รับทั้งใบ" if (c[1] or 0) else ""
            return t
        # ── ยังไม่มีร่าง: บอกเหตุผลจริง (30 พ.ย. 2569, อนุมัติ ข) ──
        from .med_rescue import STATUS_TH as _MR_TH
        newest = ((ctx or {}).get("newest_rx") or {}).get(hn)
        if newest and newest[0] and newest[0] != doc_id and not (rs and rs[0] == "read_ok"):
            steps.append({"ok": False, "text": f"มีใบยาใหม่กว่าของผู้ป่วยคนนี้ ({newest[0][:8]} · {str(newest[1])[:10]}) — ระบบอ่านซ้ำเฉพาะใบล่าสุด"})
            t["verdict"] = "ไม่อ่านซ้ำ (มีใบใหม่กว่า)"
            t["fix"] = "ถ้าต้องการรายการจากใบนี้: หน้า 'อ่านใบยา (AI)' → อ่าน → กดสร้างร่าง"
            return t
        if rd:
            steps.append({"ok": False, "text": "อ่านได้แต่ไม่ได้สร้างร่าง — รายการตรงกับยาที่มีอยู่/ร่างค้าง หรือยังไม่รู้ว่าใบของใคร"})
            t["verdict"] = "อ่านแล้ว — ไม่มีร่างใหม่"
            t["fix"] = "ดูผลอ่านที่หน้า 'อ่านใบยา (AI)' (ผลเก็บ 7 วัน) แล้วกดสร้างร่างถ้าต้องการ"
            return t
        if rs:
            steps.append({"ok": rs[0] == "read_ok", "text": "ระบบอ่านซ้ำอัตโนมัติ: " + (_MR_TH.get(rs[0], rs[0]) + (f" (ลองแล้ว {rs[1]} ครั้ง)" if rs[0] == "ai_fail" else ""))
                          + (f" — {rs[2]}" if rs[2] else "")})
            if rs[0] == "read_ok":
                t["verdict"] = "อ่านซ้ำแล้ว — ไม่มีร่างใหม่ (รายการซ้ำกับยาเดิม/ร่างค้าง)"
                t["fix"] = ""
            elif rs[0] == "off":
                t["verdict"] = "รอเปิดสวิตช์ med_sheet_ai"
                t["fix"] = "⚙️ ตั้งค่า → อ่านใบยา (AI) ขั้น 3 = เปิด แล้วกด 'ซิงก์ตอนนี้' หรือรอรอบ 15 นาที"
            elif rs[0] in ("ai_fail",):
                t["verdict"] = "อ่านซ้ำยังไม่สำเร็จ — จะลองอีก"
                t["fix"] = "รอรอบถัดไป หรืออ่านที่หน้า 'อ่านใบยา (AI)' แล้วกดสร้างร่าง"
            elif rs[0] == "no_values":
                t["verdict"] = "AI อ่านซ้ำแล้วไม่พบรายการยา"
                t["fix"] = "ถ่ายใหม่ให้ชัดแล้วส่งอีกครั้ง หรือเพิ่มยาที่แท็บ 💊 ยา"
            elif rs[0] == "hn_conflict":
                t["verdict"] = "ชื่อ/HN บนใบไม่ตรงกับแฟ้ม"
                t["fix"] = "กล่องรอหมอ → แฟ้มเอกสาร → ↪️ ย้ายเข้า HN ที่ถูก แล้วระบบจะอ่านซ้ำให้"
            else:
                t["verdict"] = _MR_TH.get(rs[0], rs[0])
                t["fix"] = "อ่านที่หน้า 'อ่านใบยา (AI)' แล้วกดสร้างร่าง"
            return t
        from datetime import timedelta as _td
        old = False
        try:
            from .lab_sync import _thai_today as _tt
            old = bool(when[:10]) and when[:10] < (_tt() - _td(days=3)).isoformat()
        except Exception:
            old = False
        if old:
            steps.append({"ok": False, "text": "เก่ากว่า 3 วัน — รอบ 'รูปยาจาก LINE' ไม่อ่านใบเก่า · รอระบบอ่านซ้ำอัตโนมัติ (รอบละ ≤2 ใบ ทุก 15 นาที เมื่อเปิด med_sheet_ai)"})
        else:
            steps.append({"ok": False, "text": "ยังไม่มีร่างยาจากใบนี้ — รอรอบ 'รูปยาจาก LINE'/อ่านซ้ำอัตโนมัติ (ทุก 15 นาที)"})
        t["verdict"] = "ยังไม่ได้อ่าน → ระบบจะอ่านซ้ำด้วย AI ให้เอง"
        t["fix"] = "เปิด ⚙️ med_sheet_ai แล้วรอ/กด 'ซิงก์ตอนนี้' · หรืออ่านที่หน้า 'อ่านใบยา (AI)' แล้วกดสร้างร่าง"
        return t
    if cat == "dialysis":
        steps.append({"ok": False, "text": "ใบฟอกเลือดจาก LINE ถูกเก็บเป็นเอกสารเท่านั้น — ยังไม่มีตัวอ่านค่าเข้า session/worksheet ของ HD"})
        t["verdict"] = "ยังไม่มีการลิงก์อัตโนมัติ (ตามออกแบบปัจจุบัน)"
        t["fix"] = "ค่าฟอกบันทึกในหน้า HD (Magic Camera/ใบงาน) · ถ้าต้องการ 'Dialysis Sheet Reader' ต้องออกแบบเพิ่ม"
        return t
    t["verdict"] = f"ประเภท {cat} ไม่มีการลิงก์เข้า HD"
    return t


@hd_bp.route("/documents/trace", methods=["GET"])
@require_role("physician", "nurse", "admin")
def documents_trace():
    """?hn=<HN> หรือ ?ref=<doc8> · ล่าสุด 30 ใบ (lab/rx/dialysis/review) พร้อมคำอธิบายทีละขั้น"""
    di = current_app.config.get("DOC_INDEX")
    storage = current_app.config.get("STORAGE_OBJ")
    if di is None:
        return jsonify({"items": [], "error": "document index ไม่พร้อม"})
    try:
        di._ensure_fresh()
    except Exception:
        pass
    from .lab_sync import _doc_hn
    hn = (request.args.get("hn") or "").strip()
    ref = (request.args.get("ref") or "").strip().lower()
    docs = []
    for d in list(getattr(di, "_doc_map", {}).values()) or list(getattr(di, "_docs", [])):
        if ref and not (d.get("document_id") or "").lower().startswith(ref):
            continue
        if hn and _doc_hn(d) != hn.upper():
            continue
        if not ref and not hn and (d.get("category") or "") not in ("lab", "rx", "dialysis", "review"):
            continue
        docs.append(d)
    docs.sort(key=lambda d: (d.get("submitted_at") or d.get("received_at") or d.get("upload_date") or ""), reverse=True)
    conn = _w3_db()
    out = []
    if conn is None:
        return jsonify({"items": [], "error": "no db"})
    ctx = {}
    try:
        from .med_rescue import newest_rx_by_hn
        ctx["newest_rx"] = newest_rx_by_hn(di)
    except Exception:
        ctx["newest_rx"] = {}
    try:
        with conn.cursor() as cur:
            for d in docs[:30]:
                try:
                    cur.execute("SAVEPOINT tr")
                    out.append(_trace_doc(d, storage, cur, ctx))
                    cur.execute("RELEASE SAVEPOINT tr")
                except Exception as e:
                    try:
                        cur.execute("ROLLBACK TO SAVEPOINT tr")
                    except Exception:
                        pass
                    out.append({"doc8": (d.get("document_id") or "")[:8], "category": d.get("category"), "verdict": f"ตรวจไม่ได้: {type(e).__name__}", "steps": [], "fix": ""})
        conn.rollback()
    finally:
        conn.close()
    return jsonify({"items": out, "count": len(docs)})


@hd_bp.route("/documents/sync-now", methods=["POST"])
@require_role("physician", "nurse", "admin")
def documents_sync_now():
    """ซิงก์แล็บ + รูปยา ทันที (แทนการรอรอบ 5/15 นาที)"""
    res = {}
    try:
        res["lab"] = run_lab_sync()
    except Exception as e:
        res["lab"] = {"error": str(e)[:120]}
    try:
        res["med_photo"] = run_med_photo_sync()
    except Exception as e:
        res["med_photo"] = {"error": str(e)[:120]}
    if isinstance(res.get("lab"), dict):
        res["lab"].pop("alerts", None)
    return jsonify(res)


@hd_web.route("/doc-trace")
def doc_trace_page():
    return render_template("hd_doc_trace.html")


# ── 🧭 ตามรอยรอบฟอก (1 ธ.ค. 2569, อนุมัติ ง) ──
@hd_web.route("/session/<int:session_id>/trace")
def session_trace_page(session_id):
    return render_template("hd_session_trace.html", session_id=session_id)


@hd_bp.route("/sessions/<int:session_id>/360", methods=["GET"])
@require_role("physician", "nurse", "admin", "auditor")
def session_360_api(session_id):
    """🔭 รอบนี้มีอะไรเกิดขึ้น (1 ธ.ค. 2569, อนุมัติ จ): แล็บ/ยา/เอกสาร LINE/ข้อความ/ข้อเสนอ AI/เช็กอิน/น้ำหนักบ้าน/หมอเงา/alert/M&M
    ในหน้าต่างเวลาของรอบ (หลังรอบก่อน → 23:59 วันฟอก) — อ่านอย่างเดียว"""
    from flask import current_app
    from .session_360 import build as _s360
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        with conn.cursor() as _c:
            _c.execute("SELECT p.hn FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id WHERE s.id = %s", (session_id,))
            _r = _c.fetchone()
        lid = None
        if _r:
            try:
                lid = _resolve_patient_line_id(_r[0])
            except Exception:
                lid = None
        out = _s360(conn, session_id, doc_index=current_app.config.get("DOC_INDEX"), line_id=lid)
    except Exception as e:
        logger.warning("session 360: %s", e)
        out = None
        try:
            conn.rollback()
        except Exception:
            pass
    finally:
        conn.close()
    if out is None:
        return jsonify({"error": "ไม่พบรอบฟอกนี้"}), 404
    return jsonify(out)


@hd_bp.route("/sessions/<int:session_id>/trace", methods=["GET"])
@require_role("physician", "nurse", "admin")
def session_trace_api(session_id):
    """ค่าทุกตัวของรอบนี้มาจากทางไหน/ใคร/เมื่อไร + ถึงปลายทางไหนแล้ว — อ่านอย่างเดียว"""
    from flask import current_app
    from .session_trace import build as _st_build
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        out = _st_build(conn, session_id, storage=current_app.config.get("STORAGE_OBJ"))
    except Exception as e:
        logger.warning("session trace: %s", e)
        out = None
        try:
            conn.rollback()
        except Exception:
            pass
    finally:
        conn.close()
    if out is None:
        return jsonify({"error": "ไม่พบรอบฟอกนี้"}), 404
    return jsonify(out)


@hd_bp.route("/labs/doc-rows/<int:rid>/unreject", methods=["POST"])
@require_role("physician", "admin")
def lab_doc_unreject(rid):
    """คืนสถานะ 'รอยืนยัน' ให้ใบที่ถูกปฏิเสธ (ปฏิเสธผิด/บั๊กปิดเป็นชุด) — ไม่ลบอะไร"""
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        with conn.cursor() as cur:
            cur.execute("""UPDATE hd_lab_docs SET verified_status = 'pending', verified_by = NULL, verified_at = NULL,
                               delta_flags = TRIM(BOTH '; ' FROM COALESCE(delta_flags,'') || %s)
                           WHERE id = %s AND verified_status = 'rejected' RETURNING id""",
                        (f"; คืนสถานะโดย {g.get('hd_username') or g.get('hd_user_id')}", rid))
            ok = cur.fetchone() is not None
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="lab_doc.unreject", resource_type="lab_doc", resource_id=str(rid), new_values={}, ip_address=request.remote_addr or "")
    return jsonify({"ok": ok})


@hd_bp.route("/labs/repair-bulk-rejects", methods=["POST"])
@require_role("physician", "admin")
def lab_repair_bulk_rejects():
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        with conn.cursor() as cur:
            n = repair_wrong_bulk_rejects(cur, g.get("hd_username") or "")
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="lab_doc.repair_bulk_rejects", resource_type="lab_doc", new_values={"restored": n}, ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "restored": n})


@hd_bp.route("/medications/dedup-drafts", methods=["POST"])
@require_role("physician", "nurse", "admin")
def medications_dedup_drafts():
    """28 พ.ย. 2569: รวมร่างยาที่ซ้ำกัน (ยา+ขนาด+ความถี่เดียวกัน ของผู้ป่วยเดียวกัน) — เก็บตัวเก่าสุด ที่เหลือปิดเป็น merged
    body {hn?} ไม่ระบุ = ทุกคน · ทำซ้ำได้ ไม่กระทบรายการยาจริง"""
    from .medications import dedup_pending_drafts
    data = request.get_json(silent=True) or {}
    hn = (data.get("hn") or "").strip()
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        with conn.cursor() as cur:
            pid = None
            if hn:
                cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s", (hn,))
                r = cur.fetchone()
                if not r:
                    return jsonify({"error": f"ไม่พบ HN {hn}"}), 404
                pid = r[0]
            n = dedup_pending_drafts(cur, pid, g.get("hd_username") or "")
        conn.commit()
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="med.dedup_drafts", resource_type="patient", resource_id=hn or "all",
               new_values={"merged": n}, ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "merged": n})


# ── 🪞 เงาสอง — Digital Clone ของวิธีตัดสินใจของแพทย์ (29 พ.ย. 2569, อนุมัติ 28 พ.ย. 23:5x) ───────
# แนะนำเท่านั้น ไม่สั่ง ไม่เปลี่ยนอะไร · ตารางใหม่ 3 ตาราง · สวิตช์ shadow_clone (ปิดเป็นค่าเริ่มต้น)

def _clone_opts():
    from . import shadow_clone as _sc
    try:
        min_cases = int(float(get_setting_value(_sc.MIN_CASES_KEY, str(_sc.DEFAULT_MIN_CASES)) or _sc.DEFAULT_MIN_CASES))
    except (TypeError, ValueError):
        min_cases = _sc.DEFAULT_MIN_CASES
    try:
        gate = float(get_setting_value(_sc.GATE_KEY, str(_sc.DEFAULT_GATE)) or _sc.DEFAULT_GATE)
    except (TypeError, ValueError):
        gate = _sc.DEFAULT_GATE
    phys = (get_setting_value(_sc.PHYSICIAN_KEY, "") or "").strip() or None
    return {"min_cases": max(3, min_cases), "gate": gate, "physician": phys}


def run_shadow_clone(trigger="manual", user=None):
    """รอบเรียนรู้: เก็บคำตัดสินใหม่ → เทียบคำทำนายเก่ากับของจริง → ทำนายข้อเสนอที่ยังค้าง (ทำซ้ำได้ ไม่มีผลข้างเคียง)."""
    from . import shadow_clone as _sc
    conn = _w3_db()
    if conn is None:
        return {"error": "no database"}
    try:
        o = _clone_opts()
        res = _sc.run_cycle(conn, physician=o["physician"], min_cases=o["min_cases"])
    finally:
        conn.close()
    try:
        log_action(user_id=user, action="shadow_clone.run", resource_type="shadow_clone", new_values=res | {"trigger": trigger}, ip_address="")
    except Exception:
        pass
    return res


def shadow_clone_scheduled():
    """เรียกจาก scheduler ทุกชั่วโมง — ทำงานเฉพาะเมื่อเปิดสวิตช์ shadow_clone"""
    from . import shadow_clone as _sc
    if not _sc.is_enabled():
        return {"skipped": "off"}
    return run_shadow_clone(trigger="scheduled")


@hd_bp.route("/clone/status", methods=["GET"])
@require_role("physician", "admin")
def clone_status():
    from . import shadow_clone as _sc
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        o = _clone_opts()
        return jsonify(_sc.status(conn, gate=o["gate"], physician=o["physician"], min_cases=o["min_cases"],
                                  with_backtest=request.args.get("backtest", "1") != "0"))
    finally:
        conn.close()


@hd_bp.route("/clone/run", methods=["POST"])
@require_role("physician", "admin")
def clone_run():
    """กด 'เรียนรู้ตอนนี้' — ทำได้แม้สวิตช์ยังปิด (ไม่ส่งอะไรออกไปไหน)"""
    return jsonify(run_shadow_clone(trigger="manual", user=g.get("hd_user_id")))


@hd_bp.route("/clone/predictions", methods=["GET"])
@require_role("physician", "admin")
def clone_predictions():
    from . import shadow_clone as _sc
    conn = _w3_db()
    if conn is None:
        return jsonify({"predictions": []})
    try:
        _sc.ensure_tables(conn)
        return jsonify({"predictions": _sc.list_predictions(conn, status=request.args.get("status", "open"), hn=request.args.get("hn") or None,
                                                             limit=min(300, int(request.args.get("limit", 100) or 100)))})
    finally:
        conn.close()


@hd_bp.route("/clone/ledger", methods=["GET"])
@require_role("physician", "admin")
def clone_ledger():
    from . import shadow_clone as _sc
    conn = _w3_db()
    if conn is None:
        return jsonify({"ledger": []})
    try:
        _sc.ensure_tables(conn)
        return jsonify({"ledger": _sc.list_ledger(conn, domain=request.args.get("domain") or None, hn=request.args.get("hn") or None,
                                                  limit=min(500, int(request.args.get("limit", 100) or 100)))})
    finally:
        conn.close()


@hd_bp.route("/clone/patterns", methods=["POST"])
@require_role("physician", "admin")
def clone_patterns():
    """ให้ AI สรุปแบบแผนของแพทย์ในขอบเขตหนึ่งเป็นภาษาคน (เก็บไว้ดูย้อนหลัง) body {domain}"""
    from . import shadow_clone as _sc
    body = request.get_json(silent=True) or {}
    domain = (body.get("domain") or "").strip()[:30]
    if not domain:
        return jsonify({"error": "domain required"}), 400
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        o = _clone_opts()
        model = (get_setting_value("ask_chart_model", "") or get_setting_value("ai_vision_model", "") or "").strip() or None
        res = _sc.summarize_patterns(conn, domain, model=model, physician=o["physician"])
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="shadow_clone.patterns", resource_type="shadow_clone", resource_id=domain,
               new_values={"n_cases": res.get("n_cases"), "error": res.get("error")}, ip_address=request.remote_addr or "")
    return jsonify(res), (200 if not res.get("error") else 502)


@hd_bp.route("/clone/backtest/<path:domain>", methods=["GET"])
@require_role("physician", "admin")
def clone_backtest(domain):
    from . import shadow_clone as _sc
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        o = _clone_opts()
        _sc.ensure_tables(conn)
        return jsonify(_sc.backtest(conn, domain, physician=o["physician"], min_cases=o["min_cases"]))
    finally:
        conn.close()


@hd_bp.route("/patients/hn/<hn>/clone", methods=["GET"])
@require_role("physician", "admin")
def clone_patient(hn):
    from . import shadow_clone as _sc
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        _sc.ensure_tables(conn)
        return jsonify(_sc.patient_view(conn, hn))
    finally:
        conn.close()


@hd_web.route("/clone")
def clone_page():
    return render_template("hd_clone.html")


# ── 📨 งบข้อความผู้ป่วย + 🗓 เวรแพทย์ (29 พ.ย. 2569, แพ็ก 4.1c) ───────────────────────

@hd_bp.before_app_request
def _hd_msg_budget_wrap():
    """ห่อ LINE_PUSH_FN แบบ idempotent ในทุก worker (server ตั้งค่า fn หลัง register_hd_module จึงห่อตอน request แรก)"""
    try:
        from flask import current_app as _ca
        from . import msg_budget as _mb
        _mb.ensure_wrapped(_ca)
    except Exception:
        pass


@hd_bp.route("/patients/push-budget/today", methods=["GET"])
@require_role("physician", "admin", "nurse")
def push_budget_today():
    from . import msg_budget as _mb
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        return jsonify(_mb.today_summary(conn))
    finally:
        conn.close()


@hd_bp.route("/physician-roster/preview", methods=["GET"])
@require_role("physician", "admin")
def physician_roster_preview():
    from . import physician_roster as _pr
    raw = _get_setting_raw("physician_roster", "")
    d = _pr.describe(raw)
    d["enabled"] = str(_get_setting_raw("physician_roster_on", "off") or "off").lower() in ("on", "true", "1", "yes")
    d["fallback"] = _get_setting_raw("physician_line_id", "")
    return jsonify(d)


# ── 🎬 Auto-M&M (29 พ.ย. 2569, ฟีเจอร์ประกวด — ขั้น 1) ─────────────────────────────

def run_auto_mm(trigger="manual", since_days=3, force_line=None):
    from flask import current_app
    from . import auto_mm as _mm
    conn = _w3_db()
    if conn is None:
        return {"error": "no database"}
    try:
        line_on = (str(get_setting_value(_mm.LINE_KEY, "off") or "off").lower() in ("on", "true", "1", "yes")) if force_line is None else bool(force_line)
        res = _mm.run_cycle(conn, push_fn=current_app.config.get("LINE_PUSH_FN"), physician_ids=_w3_physician_ids(), base_url=_w3_base_url(),
                            since_days=since_days, line_enabled=line_on)
    finally:
        conn.close()
    try:
        log_action(user_id=None, action="auto_mm.run", resource_type="auto_mm", new_values={"trigger": trigger, "built": res.get("built"), "line_sent": res.get("line_sent")}, ip_address="")
    except Exception:
        pass
    return res


def auto_mm_scheduled():
    from . import auto_mm as _mm
    if not _mm.is_enabled():
        return {"skipped": "off"}
    return run_auto_mm(trigger="scheduled", since_days=2)


@hd_bp.route("/mm/cases", methods=["GET"])
@require_role("physician", "admin", "nurse", "auditor")
def mm_cases():
    from . import auto_mm as _mm
    conn = _w3_db()
    if conn is None:
        return jsonify({"cases": []})
    try:
        _mm.ensure_tables(conn)
        return jsonify({"enabled": _mm.is_enabled(), "cases": _mm.list_cases(conn, status=request.args.get("status") or None, kind=request.args.get("kind") or None,
                                                                              days=int(request.args.get("days", 60) or 60), hn=request.args.get("hn") or None), "board": _mm.board(conn)})
    finally:
        conn.close()


@hd_bp.route("/mm/cases/<int:cid>", methods=["GET"])
@require_role("physician", "admin", "nurse", "auditor")
def mm_case(cid):
    from . import auto_mm as _mm
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        c = _mm.get_case(conn, cid)
        if not c:
            return jsonify({"error": "not found"}), 404
        if not c.get("summary") and request.args.get("build", "1") != "0":
            try:
                _mm.build_case(conn, cid)
                c = _mm.get_case(conn, cid)
            except Exception as e:  # noqa: BLE001
                logger.warning("mm build on view: %s", e)
        return jsonify(c)
    finally:
        conn.close()


@hd_bp.route("/mm/cases/<int:cid>/rebuild", methods=["POST"])
@require_role("physician", "admin")
def mm_case_rebuild(cid):
    from . import auto_mm as _mm
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        d = _mm.build_case(conn, cid)
        return jsonify({"ok": d is not None})
    finally:
        conn.close()


@hd_bp.route("/mm/cases/<int:cid>/review", methods=["POST"])
@require_role("physician", "admin")
def mm_case_review(cid):
    from . import auto_mm as _mm
    body = request.get_json(silent=True) or {}
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        ok = _mm.review(conn, cid, body.get("status") or "reviewed", body.get("root_cause"), body.get("lesson"), g.get("hd_username") or str(g.get("hd_user_id") or ""))
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="auto_mm.review", resource_type="auto_mm", resource_id=cid,
               new_values={"status": body.get("status"), "has_lesson": bool(body.get("lesson"))}, ip_address=request.remote_addr or "")
    return jsonify({"ok": ok})


@hd_bp.route("/mm/scan", methods=["POST"])
@require_role("physician", "admin")
def mm_scan():
    """กดสแกนเอง (ทำได้แม้สวิตช์ปิด · ไม่ส่ง LINE เว้นแต่ body.line=true)"""
    body = request.get_json(silent=True) or {}
    return jsonify(run_auto_mm(trigger="manual", since_days=min(60, int(body.get("days", 7) or 7)), force_line=bool(body.get("line", False))))


@hd_web.route("/mm")
def mm_page():
    return render_template("hd_mm.html")


@hd_web.route("/mm/<int:cid>")
def mm_case_page(cid):
    return render_template("hd_mm_case.html", case_id=cid)


# ── 🎬 Auto-M&M ขั้น 2: PDF + บทเรียนรายเดือน (29 พ.ย. 2569) ──────────────────────

@hd_bp.route("/mm/cases/<int:cid>/pdf", methods=["GET"])
@require_role("physician", "admin", "nurse", "auditor")
def mm_case_pdf(cid):
    from flask import Response
    from . import auto_mm as _mm
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        c = _mm.get_case(conn, cid)
        if not c:
            return jsonify({"error": "not found"}), 404
        if not c.get("summary"):
            _mm.build_case(conn, cid)
            c = _mm.get_case(conn, cid)
        pdf = _mm.case_pdf(c)
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="auto_mm.pdf", resource_type="auto_mm", resource_id=cid, ip_address=request.remote_addr or "")
    return Response(pdf, mimetype="application/pdf", headers={"Content-Disposition": f"inline; filename=auto-mm-{cid}.pdf"})


@hd_bp.route("/mm/monthly", methods=["GET"])
@require_role("physician", "admin", "nurse", "auditor")
def mm_monthly_list():
    from . import auto_mm as _mm
    conn = _w3_db()
    if conn is None:
        return jsonify({"items": []})
    try:
        return jsonify({"items": _mm.list_monthly(conn)})
    finally:
        conn.close()


@hd_bp.route("/mm/monthly/draft", methods=["POST"])
@require_role("physician", "admin")
def mm_monthly_draft():
    """AI ร่างบทเรียนของเดือน (ยังไม่บันทึก) body {month: 'YYYY-MM'}"""
    from . import auto_mm as _mm
    body = request.get_json(silent=True) or {}
    month = (body.get("month") or "").strip()[:7]
    if len(month) != 7:
        return jsonify({"error": "month YYYY-MM"}), 400
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        model = (get_setting_value("ask_chart_model", "") or get_setting_value("ai_vision_model", "") or "").strip() or None
        res = _mm.monthly_lessons(conn, month, model=model)
    finally:
        conn.close()
    return jsonify(res), (200 if not res.get("error") else 502)


@hd_bp.route("/mm/monthly", methods=["POST"])
@require_role("physician", "admin")
def mm_monthly_save():
    from . import auto_mm as _mm
    body = request.get_json(silent=True) or {}
    month = (body.get("month") or "").strip()[:7]
    text = (body.get("lessons") or "").strip()
    if len(month) != 7 or not text:
        return jsonify({"error": "month + lessons required"}), 400
    conn = _w3_db()
    if conn is None:
        return jsonify({"error": "no db"}), 503
    try:
        _mm.save_monthly(conn, month, text, g.get("hd_username") or str(g.get("hd_user_id") or ""), body.get("n_cases"))
    finally:
        conn.close()
    log_action(user_id=g.get("hd_user_id"), action="auto_mm.monthly", resource_type="auto_mm", resource_id=month, new_values={"len": len(text)}, ip_address=request.remote_addr or "")
    return jsonify({"ok": True})


# ── ⚙️ ชุดฟีเจอร์แนะนำ 29 พ.ย. 2569 — เปิด/ปิดเป็นชุดด้วยคลิกเดียว (แพทย์/แอดมิน) ──

PRESET_2026_11_29 = {
    "safe": {"label": "ชุดปลอดภัย (แนะนำเปิดก่อน)", "keys": ["lab_sync_on_event", "hb_from_hd", "ap_sync_orders", "auto_mm", "portal_link_for_patients", "shadow_clone"]},
    "bridge": {"label": "ชุดเชื่อม LINE→HD เพิ่ม", "keys": ["line_med_change_to_hd", "auto_mm_line", "prehd_single_message", "patient_msg_budget"]},
    "legacy_off": {"label": "ปิดข้อความ/งานซ้ำของระบบเดิม", "keys_off": ["legacy_digest_0800", "legacy_backup_0800"]},
    # 29 พ.ย. 2569 ค่ำ: ชุดปรับปรุงฟีเจอร์เดิมจากจุดแข็งโปรแกรมอื่น (Lab Anti-Error · UF rate · scorecard · ใบสั่งฟอก)
    "improve": {"label": "ชุดปรับปรุง 4 ข้อ (29 พ.ย. ค่ำ)", "keys": ["lab_anti_error", "uf_rate_guard", "quality_targets", "rx_timeline"]},
    # 2 ธ.ค. 2569: ระยะ 2 ปิดวงจรสื่อสาร LINE ↔ HD (แพทย์อนุมัติ)
    "phase2": {"label": "ระยะ 2 ปิดวงจรสื่อสาร LINE↔HD (2 ธ.ค.)", "keys": ["order_ack", "patient_absent_report", "nurse_morning_brief", "hd_docs_to_line"]},
}


@hd_bp.route("/settings/preset", methods=["GET"])
@require_role("physician", "admin")
def settings_preset_get():
    out = {}
    for name, p in PRESET_2026_11_29.items():
        keys = p.get("keys", []) + p.get("keys_off", [])
        out[name] = {"label": p["label"], "keys": keys, "current": {k: get_setting_value(k, "") for k in keys}}
    return jsonify(out)


@hd_bp.route("/settings/preset", methods=["POST"])
@require_role("physician", "admin")
def settings_preset_apply():
    """body {preset: safe|bridge|legacy_off, action: apply|revert}"""
    import os
    import psycopg2
    body = request.get_json(silent=True) or {}
    p = PRESET_2026_11_29.get(body.get("preset") or "")
    if not p:
        return jsonify({"error": "unknown preset"}), 400
    revert = (body.get("action") == "revert")
    changes = {}
    for k in p.get("keys", []):
        changes[k] = "off" if revert else "on"
    for k in p.get("keys_off", []):
        changes[k] = "on" if revert else "off"
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return jsonify({"error": "no db"}), 503
    conn = psycopg2.connect(db_url, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            for k, v in changes.items():
                cur.execute("""INSERT INTO hd_settings (key, value, updated_at) VALUES (%s, %s, NOW())
                               ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()""", (k, v))
        conn.commit()
    finally:
        conn.close()
    try:
        _SETTING_CACHE.clear()
    except Exception:
        pass
    log_action(user_id=g.get("hd_user_id"), action="settings.preset", resource_type="settings", resource_id=body.get("preset"),
               new_values={"revert": revert, "changes": changes}, ip_address=request.remote_addr or "")
    return jsonify({"ok": True, "changes": changes})
