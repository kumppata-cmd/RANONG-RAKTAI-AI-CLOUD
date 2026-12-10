"""9 ธ.ค. 2569 — ปรับหน้าจอให้ใช้ง่ายขึ้น (แพทย์อนุมัติ 9 ธ.ค. 2569 ข้อ 1, 6, 7, 8 จากรายงานตรวจระบบ 8 ธ.ค.)

สวิตช์ทั้งหมดค่าเริ่มต้น off — ปิดอยู่ = หน้าจอและเมนูเหมือนเดิมทุกอย่าง · ไม่ลบหน้าเดิม · ไม่ส่ง LINE · อ่านอย่างเดียว
  dash_compact           แดชบอร์ดแบบกระชับ (เห็นเตียงเร็วขึ้นบนมือถือ)
  nav_reports_hub        เมนูรายงาน 6 รายการ → รายการเดียว "📈 รายงาน" (หน้ารวมลิงก์ /hd/reports)
  legacy_pages_redirect  หน้าเก่าที่ไม่มีเมนูและไม่มีหน้าไหนลิงก์ถึง → พาไปหน้าที่ใช้แทน
  fluid_hub              แถบภาพรวม "น้ำและ DW" บนหน้า 💧 Fluid Status (ตัวเลขรวม + ลิงก์ไปหน้าที่ทำงานจริง)
  global_search          (9 ธ.ค. ค่ำ) ปุ่ม 🔎 ค้นหาผู้ป่วยบนแถบบนทุกหน้า — ใช้ API รายชื่อผู้ป่วยเดิม อ่านอย่างเดียว
  beds_batch             (10 ธ.ค.) แดชบอร์ดเตียงเร็วขึ้น — รวมคำถามรายเตียงเป็นรอบเดียว (ดู beds_batch.py)
  auth_refresh_on_load   (10 ธ.ค.) ต่ออายุการล็อกอินเมื่อเปิดหน้า (กันหลุดกลางเวร)
  ws_helpers             (10 ธ.ค.) ตัวช่วยพยาบาล: เติม BP ก่อนกลับบ้านจาก BP หลังฟอก · ✓ Work Sheet บันทึกแล้ว · ป้าย 🎯 DW ใหม่
  prehd_start_time       (10 ธ.ค.) ช่อง "เวลาเริ่มฟอกจริง" ตอนกดเริ่ม session
  mobile_bottom_nav      (9 ธ.ค. ค่ำ) แถบเมนูล่าง 4 ปุ่มบนมือถือ (แดชบอร์ด · เริ่มฟอก · ผู้ป่วย · แจ้งเตือน) — เมนูซ้ายเดิมอยู่ครบ
"""
import logging
import time
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

FLAGS = ("dash_compact", "nav_reports_hub", "legacy_pages_redirect", "fluid_hub", "global_search", "mobile_bottom_nav",
         # 10 ธ.ค. 2569 (คำติชมพยาบาล ข้อ 1–5 · แพทย์อนุมัติ): ค่าเริ่ม off ทั้งหมด
         "beds_batch", "auth_refresh_on_load", "ws_helpers", "prehd_start_time",
         "intra_symptoms",   # 10 ธ.ค. 2569 บ่าย: ปุ่มติ๊กอาการตอนวัด BP ระหว่างฟอก
         # 10 ธ.ค. 2569 บ่าย (คำติชมพยาบาลคนที่ 3 · แพทย์อนุมัติ ก1–ก4):
         "vital_slot_time",  # BP จาก Sheet ใช้เวลาของช่อง · แถวระบุเวลาเอง · ช่องเวลาในวัด BP ด่วน
         "weight_edit",      # แก้น้ำหนักก่อน/หลังฟอกหลังบันทึก (เหตุผล + ประวัติ)
         "fluid_given")      # สารน้ำที่ให้ระหว่างฟอก + Net UF
OFF = {k: False for k in FLAGS}
_TTL = 30.0
_cache = {"at": 0.0, "val": dict(OFF)}

# หน้าเก่า → หน้าที่ใช้แทน (เฉพาะหน้าที่ไม่มีเมนู ไม่มีหน้าไหน/LINE ลิงก์ถึง — ตรวจ 9 ธ.ค. 2569)
# ไม่รวม /ask /family /patient-docs /ocr-test เพราะยังมีลิงก์ใช้งานจริง
LEGACY_REDIRECTS = {"bedmap": "/hd/dashboard", "radar": "/hd/dashboard", "calculator": "/hd/adequacy",
                    "lab-sheet-test": "/hd/lab-sheet-accuracy"}

# หน้ารายงานที่รวมไว้ในหน้า /hd/reports — บอกตรง ๆ ว่าแต่ละหน้าวัดอะไร ช่วงไหน (สูตรแต่ละหน้ายังไม่ได้รวมเป็นสูตรเดียว)
REPORT_PAGES = [
    {"href": "/hd/review", "icon": "🩺", "title": "ทบทวนคุณภาพ", "roles": "physician,nurse,admin,auditor",
     "what": "ตัวชี้วัดรายเดือน 12 เดือน · แพทย์ทบทวนรายเดือน · บันทึกไม่ครบ",
     "basis": "ค่าแล็บเฉลี่ย 3 เดือนต่อคน · ตัวหาร = ผู้ป่วยที่ฟอกในเดือน"},
    {"href": "/hd/quality", "icon": "🏥", "title": "ตัวชี้วัดคุณภาพ", "roles": "",
     "what": "5 ตัวชี้วัดของเดือนที่เลือก (Kt/V, Hb, P, Albumin, AVF)",
     "basis": "นับจากค่าแล็บทุกค่าในเดือน (ไม่ได้เฉลี่ยต่อคน) — ตัวเลขจึงอาจต่างจากหน้าทบทวนคุณภาพ"},
    {"href": "/hd/kpi", "icon": "📈", "title": "KPI", "roles": "physician,admin,auditor",
     "what": "ตัวเลขการทำงานของหน่วย (รอบฟอก · alert · IDH)", "basis": "ช่วงวันที่เลือกในหน้า"},
    {"href": "/hd/analytics", "icon": "📊", "title": "Analytics", "roles": "physician,admin,auditor",
     "what": "กราฟแนวโน้ม", "basis": "ช่วงวันที่เลือกในหน้า"},
    {"href": "/hd/srt-report", "icon": "📊", "title": "รายงาน ศ.ร.ต.", "roles": "",
     "what": "แบบรายงานส่ง ศ.ร.ต.", "basis": "ตามแบบฟอร์ม"},
    {"href": "/hd/clinic-profile", "icon": "🏥", "title": "ประวัติคลินิก / ตรต.", "roles": "physician,admin",
     "what": "ข้อมูลหน่วย · บุคลากร · ใบอนุญาต", "basis": "ข้อมูลที่กรอกไว้"},
]
REPORT_HREFS = [p["href"] for p in REPORT_PAGES]


def _truthy(v):
    return str(v or "").strip().lower() in ("on", "1", "true", "yes")


def flags(conn_fn, now=None):
    """อ่านสวิตช์ 4 ตัวด้วย query เดียว · จำไว้ 30 วินาที · อ่านไม่ได้ = ปิดทั้งหมด (หน้าเดิม)"""
    now = time.time() if now is None else now
    if now - _cache["at"] < _TTL:
        return dict(_cache["val"])
    val = dict(OFF)
    conn = None
    try:
        conn = conn_fn()
        if conn:
            with conn.cursor() as cur:
                cur.execute("SELECT key, value FROM hd_settings WHERE key = ANY(%s)", (list(FLAGS),))
                for k, v in cur.fetchall():
                    if k in val:
                        val[k] = _truthy(v)
    except Exception as e:  # noqa: BLE001
        logger.info("ui flags unavailable: %s", type(e).__name__)
        val = dict(OFF)
    finally:
        try:
            if conn:
                conn.close()
        except Exception:  # noqa: BLE001
            pass
    _cache["at"], _cache["val"] = now, val
    return dict(val)


def reset_cache():
    _cache["at"] = 0.0
    _cache["val"] = dict(OFF)


def _thai_today():
    return (datetime.now(timezone.utc) + timedelta(hours=7)).date()


def _one(cur, name, sql, params=()):
    """นับ 1 ค่าใน SAVEPOINT — ไม่มีตาราง = None (หน้าจอแสดง "—" ไม่ใช่ 0)"""
    cur.execute(f"SAVEPOINT {name}")
    try:
        cur.execute(sql, params)
        r = cur.fetchone()
        cur.execute(f"RELEASE SAVEPOINT {name}")
        return r
    except Exception as e:  # noqa: BLE001
        cur.execute(f"ROLLBACK TO SAVEPOINT {name}")
        logger.info("fluid overview: %s unavailable: %s", name, type(e).__name__)
        return None


def fluid_overview(conn, rate_max=13.0, bcm_max_days=180, today=None):
    """ภาพรวมเรื่องน้ำ/DW ของหน่วย — ตัวเลขรวมเท่านั้น ไม่มีรายชื่อ · transaction อ่านอย่างเดียว
    → {"tiles": [{key, label, n, of, href, hint}]} · n = None เมื่ออ่านแหล่งข้อมูลนั้นไม่ได้"""
    today = today or _thai_today()
    t = {}
    try:
        with conn.cursor() as cur:
            try:
                cur.execute("SET TRANSACTION READ ONLY")
            except Exception:  # noqa: BLE001
                conn.rollback()
            a = _one(cur, "fo_act", "SELECT COUNT(*) FROM hd_patient_mapping WHERE is_active = TRUE")
            t["active"] = a[0] if a else None
            r = _one(cur, "fo_dwp", "SELECT COUNT(*) FROM hd_dw_proposals WHERE status = 'pending'")
            t["dw_proposals"] = r[0] if r else None
            r = _one(cur, "fo_dwo", "SELECT COUNT(*) FROM hd_dw_orders WHERE status = 'pending'")
            t["dw_orders"] = r[0] if r else None
            r = _one(cur, "fo_bcm", """SELECT COUNT(DISTINCT a.patient_id) FROM hd_fluid_assessments a
                                       JOIN hd_patient_mapping p ON p.id = a.patient_id AND p.is_active = TRUE
                                       WHERE a.assessed_at >= %s""", (today - timedelta(days=int(bcm_max_days)),))
            t["bcm_recent"] = r[0] if r else None
            r = _one(cur, "fo_bud", """SELECT COUNT(*) FILTER (WHERE b.approved_kg IS NOT NULL), COUNT(*)
                                       FROM hd_fluid_budgets b JOIN hd_patient_mapping p ON p.id = b.patient_id AND p.is_active = TRUE""")
            t["budget_approved"], t["budget_computed"] = (r[0], r[1]) if r else (None, None)
            # เป้า UF ในระบบเก็บเป็น มล. (ค่า < 20 = บันทึกเป็นลิตร — กติกาเดียวกับ fluid_audit._goal_ml) · แก้ 9 ธ.ค.: เดิมคูณ 1000 ทุกค่า → เกินเพดานทุกรอบ
            # รอบของวันนี้ที่เป้า UF ÷ เวลา ÷ น้ำหนักแห้ง เกินเพดาน (ใช้ 4 ชม. เมื่อไม่มีเวลาฟอกในรอบ — เหมือนหน้าตรวจย้อนหลัง)
            r = _one(cur, "fo_uf", """SELECT COUNT(*) FILTER (WHERE s.uf_goal IS NOT NULL AND p.dry_weight > 0
                                                AND ((CASE WHEN s.uf_goal < 20 THEN s.uf_goal * 1000.0 ELSE s.uf_goal END) / 4.0 / p.dry_weight) > %s),
                                             COUNT(*) FILTER (WHERE s.uf_goal IS NOT NULL AND p.dry_weight > 0)
                                      FROM hd_sessions s JOIN hd_patient_mapping p ON p.id = s.patient_id
                                      WHERE s.session_date = %s AND s.status IN ('in_progress', 'completed')""", (float(rate_max), today))
            t["uf_over"], t["uf_sessions"] = (r[0], r[1]) if r else (None, None)
    finally:
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
    act = t.get("active")
    tiles = [
        {"key": "uf_over", "label": "รอบวันนี้ที่เป้า UF เกินเพดาน", "n": t.get("uf_over"), "of": t.get("uf_sessions"),
         "href": "/hd/dashboard", "hint": f"เกิน {rate_max:g} มล./กก./ชม. (คิดที่ 4 ชม.)"},
        {"key": "dw_proposals", "label": "ข้อเสนอปรับ DW รอแพทย์", "n": t.get("dw_proposals"), "of": None,
         "href": "/hd/esa", "hint": "หน้า Autopilot แท็บ Dry Weight"},
        {"key": "dw_orders", "label": "คำสั่ง DW รอพยาบาลยืนยัน", "n": t.get("dw_orders"), "of": None,
         "href": "/hd/esa", "hint": "หน้า Autopilot แท็บ Dry Weight"},
        {"key": "bcm_recent", "label": f"มีผล BCM ใน {int(bcm_max_days)} วัน", "n": t.get("bcm_recent"), "of": act,
         "href": "#stats", "hint": "รายการด้านล่างของหน้านี้"},
        {"key": "budget_approved", "label": "งบน้ำที่แพทย์อนุมัติแล้ว", "n": t.get("budget_approved"), "of": act,
         "href": "/hd/aftercare", "hint": "หน้า ดูแลหลังฟอก แท็บงบน้ำ"},
    ]
    return {"date": today.isoformat(), "tiles": tiles}


def line_coverage(hns, line_id_fn, budget_s=5.0):
    """ยอดผู้ป่วย active ที่ผูก LINE แล้ว — อ่านอย่างเดียว ตัวเลขรวม ไม่มีรายชื่อ
    ทะเบียน LINE↔HN อยู่ฝั่ง LINE OA ต้องถามทีละคน (~0.1 วิ/คน) → ใช้ตัวจำ 15 นาทีของ checkin_board และจำกัดเวลาต่อครั้ง
    → {"available", "active", "checked", "linked", "complete"} · complete = False ให้หน้าจอเรียกซ้ำ (ครั้งถัดไปต่อจากที่จำไว้)"""
    from . import checkin_board as _cb
    hns = [h for h in hns if h]
    if line_id_fn is None:
        return {"available": False, "active": len(hns), "checked": 0, "linked": None, "complete": False}
    m = _cb.linked_map(hns, line_id_fn, budget_s=budget_s)
    return {"available": True, "active": len(hns), "checked": len(m), "linked": sum(1 for v in m.values() if v),
            "complete": len(m) >= len(hns)}
