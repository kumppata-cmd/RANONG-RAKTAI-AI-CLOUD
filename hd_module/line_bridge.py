"""🔗 สะพาน LINE OA ↔ HD (29 พ.ย. 2569, แพ็ก 4.2 — hook A–E ที่อาจารย์อนุมัติ)

ฝั่ง HD ของ hook ที่ server.py เรียกผ่าน app.config (ทุกตัว try/except ฝั่ง server, คืนค่าปลอดภัยเมื่อปิดสวิตช์):
  A  HD_LAB_SYNC_FN(doc_id)        หลังเขียน _lab_results/<doc>.json → ซิงก์แล็บเข้า HD ภายใน ~15 วิ (แทนรอรอบ 5 นาที)   ⚙️ lab_sync_on_event
  B  HD_HB_HISTORY_FN(hn, limit)   ติดตามHb / พยากรณ์Hb ใน LINE อ่านจาก hd_labs (ค่าที่ยืนยันแล้ว, วันเจาะจริง)            ⚙️ hb_from_hd
  C  HD_MED_CHANGE_FN(...)         "ปรับยา <HN> …" ใน LINE → hd_medication_orders (start/stop/increase/decrease/switch)      ⚙️ line_med_change_to_hd
  D  HD_SETTING_FN(key, default)   ให้ server.py อ่าน ⚙️ ของ HD: legacy_digest_0800 / legacy_backup_0800 = off → ไม่ส่ง/ไม่รัน     (ค่าเริ่มต้น on = เหมือนเดิม)
  E  HD_PORTAL_LINK_FN(hn)         ผู้ป่วยพิมพ์ "ผลเลือด" → ลิงก์ Portal /hd/my/<token> (ไม่ต้อง LIFF)                        ⚙️ portal_link_for_patients
ทางไป (LINE→HD): A, C · ทางกลับ (HD→LINE): B, E · D = ลดข้อความซ้ำ
"""
import logging
import os
import re
import threading
import time

logger = logging.getLogger(__name__)

_KICK = {"pending": False, "lock": threading.Lock()}


def _on(key, default="off"):
    try:
        from .blueprint import _setting_cached
        return str(_setting_cached(key, default) or default).strip().lower() in ("on", "true", "1", "yes")
    except Exception:
        return default == "on"


def _db():
    db_url = os.environ.get("HD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    if not db_url:
        return None
    import psycopg2
    return psycopg2.connect(db_url, connect_timeout=5)


# ── A: ซิงก์แล็บทันทีหลัง LINE อ่านใบแล็บเสร็จ ─────────────────────────────────

def _db_or_none():
    try:
        return _db()
    except Exception:
        return None


def lab_sync_kick(app, doc_id=None, delay=15):
    """Debounced: หลาย doc ติดกัน → รัน run_lab_sync ครั้งเดียวหลัง delay วิ (รอให้ doc index อัปเดตก่อน)"""
    if not _on("lab_sync_on_event"):
        return {"skipped": "off"}
    with _KICK["lock"]:
        if _KICK["pending"]:
            return {"queued": "coalesced"}
        _KICK["pending"] = True

    def _run():
        try:
            time.sleep(delay)
            with app.app_context():
                from .blueprint import run_lab_sync
                st = run_lab_sync()
                logger.info("lab sync (event %s): %s", (doc_id or "")[:8], {k: st.get(k) for k in ("inserted", "skipped", "no_hn", "errors", "error") if isinstance(st, dict) and k in st})   # 3 ธ.ค. 2569: คีย์จริงของ sync_labs (เดิม "synced" = None ตลอด)
        except Exception as e:  # noqa: BLE001
            logger.warning("lab sync kick: %s", e)
        finally:
            with _KICK["lock"]:
                _KICK["pending"] = False
    threading.Thread(target=_run, daemon=True, name="hd-lab-sync-kick").start()
    return {"queued": True, "delay": delay}


# ── B: ประวัติ Hb จาก hd_labs ───────────────────────────────────────────────────

def hb_history(hn, limit=10):
    """→ [{"date": "YYYY-MM-DD", "value": float, "doc_id": "hd_labs"}] เรียงเก่า→ใหม่ · None = ปิดสวิตช์/ไม่มีข้อมูล (ให้ server ใช้ทางเดิม)"""
    if not _on("hb_from_hd"):
        return None
    hn = re.sub(r"^\s*HN\s*", "", str(hn or ""), flags=re.I).strip()
    if not hn:
        return None
    conn = _db()
    if conn is None:
        return None
    try:
        with conn.cursor() as cur:
            cur.execute("""SELECT l.lab_date, l.hb FROM hd_labs l JOIN hd_patient_mapping p ON p.id = l.patient_id
                           WHERE p.hn = %s AND l.hb IS NOT NULL AND COALESCE(l.verified_status,'') <> 'rejected'
                           ORDER BY l.lab_date DESC LIMIT %s""", (hn, int(limit)))
            rows = cur.fetchall()
    except Exception as e:  # noqa: BLE001
        logger.info("hb_history: %s", type(e).__name__)
        return None
    finally:
        conn.close()
    if not rows:
        return None
    out = [{"date": r[0].isoformat() if hasattr(r[0], "isoformat") else str(r[0]), "value": float(r[1]), "doc_id": "hd_labs"} for r in rows]
    out.sort(key=lambda x: x["date"])
    return out


# ── C: ปรับยา ใน LINE → hd_medication_orders ───────────────────────────────────

def _drugkey(s):
    return re.sub(r"[^a-z0-9฀-๿]+", "", (s or "").lower())


def med_change(hn, action, drug_name, old_value="", new_value="", reason="", who=""):
    """→ dict ผล (ไม่ raise) · สวิตช์ line_med_change_to_hd"""
    if not _on("line_med_change_to_hd"):
        return {"skipped": "off"}
    hn = re.sub(r"^\s*HN\s*", "", str(hn or ""), flags=re.I).strip()
    action = (action or "").lower()
    drug = (drug_name or "").strip()
    if not hn or not action:
        return {"skipped": "no hn/action"}
    conn = _db()
    if conn is None:
        return {"skipped": "no db"}
    note = f"LINE ปรับยา โดย {who or '-'}: {action} {drug} {old_value}→{new_value} {('เพราะ ' + reason) if reason else ''}".strip()[:300]
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s LIMIT 1", (hn,))
            r = cur.fetchone()
            if not r:
                return {"skipped": f"HN {hn} ไม่อยู่ใน HD"}
            pid = r[0]
            cur.execute("""SELECT id, drug_name, dose FROM hd_medication_orders WHERE patient_id = %s AND is_active = TRUE
                           AND COALESCE(verify_status,'confirmed') <> 'rejected' ORDER BY id""", (pid,))
            rows = cur.fetchall()
            k = _drugkey(drug)
            match = [x for x in rows if k and (k in _drugkey(x[1]) or _drugkey(x[1]) in k)] if k else []
            if not match and k:      # 2 ธ.ค. 2569: "หยุด Sodamint" เจอ "Sodium bicarbonate" (ชื่อเรียกอื่นของยาเดียวกัน)
                try:
                    from .drug_synonyms import same_drug as _sd
                    match = [x for x in rows if _sd(drug, x[1])]
                except Exception:  # noqa: BLE001
                    match = []
            done, ids = "", []
            if action == "stop":
                for x in match:
                    cur.execute("UPDATE hd_medication_orders SET is_active = FALSE, stop_reason = %s, updated_at = NOW() WHERE id = %s", (note[:200], x[0]))
                    ids.append(x[0])
                done = f"หยุด {len(ids)} รายการ" if ids else f"ไม่พบ {drug} ในรายการยาปัจจุบัน (บันทึกไว้ในประวัติแล้ว)"
            elif action in ("increase", "decrease") and match:
                for x in match:
                    cur.execute("UPDATE hd_medication_orders SET dose = COALESCE(NULLIF(%s,''), dose), notes = %s, updated_at = NOW() WHERE id = %s",
                                (str(new_value or "")[:50], note, x[0]))
                    ids.append(x[0])
                done = f"ปรับขนาด {len(ids)} รายการ → {new_value or '(ดูหมายเหตุ)'}"
            elif action == "switch" and match:
                for x in match:
                    cur.execute("UPDATE hd_medication_orders SET is_active = FALSE, stop_reason = %s, updated_at = NOW() WHERE id = %s", (("เปลี่ยนยา: " + note)[:200], x[0]))
                    ids.append(x[0])
                done = f"ปิดยาเดิม {len(ids)} รายการ — ยาใหม่ให้เพิ่มจากหน้าผู้ป่วย/ใบยา"
            else:
                # start (หรือ increase/decrease/switch ที่ไม่พบยาเดิม) → ร่างรอยืนยัน
                cur.execute("""INSERT INTO hd_medication_orders (patient_id, drug_name, drug_category, dose, route, frequency, is_active,
                                                                 verify_status, source, notes, updated_at)
                               VALUES (%s,%s,'other',%s,'PO','',TRUE,'pending','line_cmd',%s,NOW()) RETURNING id""",
                            (pid, (drug or "ยา (ระบุชื่อ)")[:100], str(new_value or "")[:50], note))
                ids = [cur.fetchone()[0]]
                done = f"สร้างร่าง {drug or '?'} {new_value or ''} (รอยืนยันในกล่องรอหมอ)".strip()
        conn.commit()
        return {"done": done, "ids": ids}
    except Exception as e:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:
            pass
        logger.warning("med_change: %s", e)
        return {"skipped": f"error {type(e).__name__}"}
    finally:
        conn.close()


# ── D: ให้ server.py อ่าน ⚙️ ของ HD ─────────────────────────────────────────────

def setting(key, default=""):
    try:
        from .blueprint import _setting_cached
        return _setting_cached(key, default)
    except Exception:
        return default


# ── E: ลิงก์ Portal ให้ผู้ป่วยที่พิมพ์ "ผลเลือด" ─────────────────────────────────

def portal_link(hn):
    if not _on("portal_link_for_patients"):
        return None
    hn = re.sub(r"^\s*HN\s*", "", str(hn or ""), flags=re.I).strip()
    if not hn:
        return None
    try:
        from .blueprint import portal_token
        base = (os.environ.get("RENDER_EXTERNAL_URL") or "https://ranong-raktai-ai-cloud.onrender.com").rstrip("/")
        return f"{base}/hd/my/{portal_token(hn)}?openExternalBrowser=1"
    except Exception as e:  # noqa: BLE001
        logger.info("portal_link: %s", type(e).__name__)
        return None


# ── F (2 ธ.ค. 2569 ระยะ 1 ข้อ 2): รับทราบแจ้งเตือน HD จาก LINE ─────────────────────
#   ข้อความแจ้งเตือน HD มีรหัส "H<id>" · แพทย์ตอบ "รับทราบ H123" / "ไม่จำเป็น H123" / "แก้ไขแล้ว H123"
#   → hd_clinical_alerts.acknowledged + acknowledged_at + feedback (ป้อนหน้า 🎯 คุณภาพแจ้งเตือน)

ACK_RE = re.compile(r"^\s*(รับทราบ|ack|ไม่จำเป็น|แก้ไขแล้ว|resolve)\s*[Hh#]\s*(\d{1,9})\s*$", re.I)


# ระยะ 2 ข้อ 5 (2 ธ.ค. 2569): "รับคำสั่ง C12" — รหัสคำสั่ง ≤6 หลัก (รหัส hex 8 ตัวของระบบเดิม เช่น c1234567 ไม่ชน)
# 4 ธ.ค. 2569: รับหลายรหัสในข้อความเดียว "รับทราบ C12 C13" (คั่นด้วยเว้นวรรค/จุลภาค · สูงสุด 10)
ORDER_ACK_RE = re.compile(r"^\s*(รับคำสั่ง|รับทราบคำสั่ง|รับทราบ|ack)\s*[Cc]\s*(\d{1,6})((?:[\s,]+[Cc]\s*\d{1,6}){0,9})\s*$", re.I)


def order_ack_ids(text):
    """'รับทราบ C12 C13' → [12, 13] (ไม่ซ้ำ · ตามลำดับ) · ไม่ใช่ = []"""
    mo = ORDER_ACK_RE.match(text or "")
    if not mo:
        return []
    ids = [int(mo.group(2))] + [int(x) for x in re.findall(r"[Cc]\s*(\d{1,6})", mo.group(3) or "")]
    return list(dict.fromkeys(ids))


def parse_hd_ack(text):
    """'รับทราบ H123' → (123, 'ack'|'not_needed'|'resolve') · 'รับคำสั่ง C12' → (12, 'order_ack') · ไม่ใช่ = None"""
    mo = ORDER_ACK_RE.match(text or "")
    if mo:
        return int(mo.group(2)), "order_ack"
    m = ACK_RE.match(text or "")
    if not m:
        return None
    verb = m.group(1).lower()
    act = "not_needed" if verb == "ไม่จำเป็น" else ("resolve" if verb in ("แก้ไขแล้ว", "resolve") else "ack")
    return int(m.group(2)), act


def hd_alert_ack(alert_id, action="ack", who="", conn=None):
    """→ {"ok", "text"} ข้อความตอบกลับใน LINE (ไม่มีข้อมูลผู้ป่วยเกินที่ข้อความแจ้งเตือนเดิมมี)"""
    own = conn is None
    try:
        conn = conn or _db()
    except Exception as e:  # noqa: BLE001
        logger.warning("hd_alert_ack db: %s", type(e).__name__)
        return {"ok": False, "text": "❌ ระบบ HD ไม่พร้อม ลองใหม่อีกครั้ง"}
    try:
        with conn.cursor() as cur:
            cur.execute("""SELECT a.id, a.title, a.alert_type, a.severity::text, a.acknowledged, s.bed_number
                           FROM hd_clinical_alerts a LEFT JOIN hd_sessions s ON s.id = a.session_id WHERE a.id = %s""",
                        (int(alert_id),))
            row = cur.fetchone()
            if not row:
                return {"ok": False, "text": f"❌ ไม่พบแจ้งเตือน H{alert_id}"}
            _id, title, atype, sev, acked, bed = row
            fb = "not_needed" if action == "not_needed" else ("useful" if action == "resolve" else None)
            try:
                cur.execute("SAVEPOINT sp_lack")
                cur.execute("""UPDATE hd_clinical_alerts SET acknowledged = TRUE, is_acknowledged = TRUE,
                                      acknowledged_at = COALESCE(acknowledged_at, NOW()),
                                      feedback = COALESCE(%s, feedback)
                               WHERE id = %s""", (fb, _id))
                cur.execute("RELEASE SAVEPOINT sp_lack")
            except Exception:
                cur.execute("ROLLBACK TO SAVEPOINT sp_lack")
                cur.execute("UPDATE hd_clinical_alerts SET acknowledged = TRUE, acknowledged_at = COALESCE(acknowledged_at, NOW()) WHERE id = %s", (_id,))
            try:
                from .audit import log_action
                log_action(user_id=None, action="alert.ack_line", resource_type="clinical_alert", resource_id=_id,
                           new_values={"action": action, "by": who}, ip_address="line")
            except Exception:
                pass
        conn.commit()
        head = {"not_needed": "👎 บันทึกแล้ว: ไม่จำเป็น", "resolve": "✅ แก้ไขแล้ว", "ack": "✅ รับทราบแล้ว"}[action]
        again = " (เคยรับทราบแล้ว)" if acked else ""
        return {"ok": True, "text": f"{head}{again}\nH{_id} · {title or atype}" + (f" · เตียง {bed}" if bed else "")}
    except Exception as e:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:
            pass
        logger.warning("hd_alert_ack: %s", e)
        return {"ok": False, "text": "❌ บันทึกไม่สำเร็จ ลองใหม่อีกครั้ง"}
    finally:
        if own:
            try:
                conn.close()
            except Exception:
                pass


def hd_alert_ack_line(text, who=""):
    """ทางเข้าเดียวจาก server.py: คืนข้อความตอบ หรือ None ถ้าไม่ใช่คำสั่งนี้"""
    p = parse_hd_ack(text)
    if not p:
        return None
    if p[1] == "order_ack":
        from . import order_ack as _oa
        conn = _db()
        if conn is None:
            return "❌ ระบบ HD ไม่พร้อม ลองใหม่อีกครั้ง"
        try:
            return "\n".join(_oa.ack(conn, i, who) for i in (order_ack_ids(text) or [p[0]]))
        finally:
            conn.close()
    return hd_alert_ack(p[0], p[1], who)["text"]


def make_docs_fn(app):
    def docs(kind, text):
        from . import hd_docs_line as hdl
        try:
            with app.app_context():
                from .blueprint import get_setting_value, _w3_base_url
                if not hdl.enabled(get_setting_value):
                    return None
                if kind == "file":
                    sid = hdl.parse_code(text)
                    if sid is None:
                        return None
                    conn = _db()
                    if conn is None:
                        return None
                    try:
                        return hdl.file_reply(conn, sid, _w3_base_url()) or f"❌ ไม่พบรอบฟอก HD{sid}"
                    finally:
                        conn.close()
                if kind == "search":
                    conn = _db()
                    if conn is None:
                        return None
                    try:
                        return hdl.search_block(hdl.search(conn, text)) or None
                    finally:
                        conn.close()
        except Exception as e:  # noqa: BLE001
            logger.warning("hd docs line %s: %s", kind, type(e).__name__)
        return None
    return docs


def make_contact_fn(app):
    """server.py เรียก fn("open", hn) → ข้อความต่อท้าย (str) + เลขรหัส หรือ None · fn("sent", oid) หลังส่งถึงเจ้าหน้าที่แล้ว
    สวิตช์ปิด / ผิดพลาด = None (server.py ส่งข้อความเดิมทุกตัวอักษร)"""
    def fn(action, arg=None):
        try:
            from . import contact_ack as ca
            with app.app_context():
                from .blueprint import get_setting_value
                if action == "open":
                    oid = ca.open_request(_db_or_none, get_setting_value, arg)
                    return {"id": oid, "suffix": ca.suffix(oid)} if oid else None
                if action == "sent" and arg:
                    return ca.mark_sent(_db_or_none, arg, True)
        except Exception as e:  # noqa: BLE001
            logger.warning("contact ack %s: %s", action, type(e).__name__)
        return None
    return fn


def register(app):
    """เรียกจาก register_hd_module — ลงทะเบียน hook ทั้ง 5 ใน app.config (server.py เรียกเมื่อมี)"""
    app.config["HD_ALERT_ACK_FN"] = hd_alert_ack_line
    app.config["HD_CONTACT_ACK_FN"] = make_contact_fn(app)   # 7 ธ.ค. 2569: 📢 ผู้ป่วยขอติดต่อเจ้าหน้าที่ → รหัส C (⚙️ contact_ack)
    # ระยะ 1 ข้อ 1 (2 ธ.ค. 2569): ทะเบียนเดียว — ผู้ป่วยจำหน่ายใน HD ไม่ได้รับ LINE · แก้ชื่อใน LINE เขียน HD
    from . import registry_sync as _rs

    def _active(hn):
        return _rs.is_patient_active(hn, _db_or_none)

    app.config["HD_PATIENT_ACTIVE_FN"] = _active
    # ระยะ 1 ข้อ 3 (2 ธ.ค. 2569): คำสั่งรายงานใน LINE ตอบจาก HD (คืน None = ทางเดิม)
    from .line_reports import make_report_fn
    app.config["HD_LINE_REPORT_FN"] = make_report_fn(app)
    # ระยะ 2 ข้อ 7 (2 ธ.ค. 2569): เอกสาร HD ค้นได้จาก LINE — ("search", query) → ข้อความต่อท้าย | ("file", text) → ข้อความ/None
    app.config["HD_DOCS_LINE_FN"] = make_docs_fn(app)
    app.config["HD_REGISTRY_EDIT_FN"] = lambda hn, new_name="", new_hospital_hn="": _rs.edit_from_line(_db_or_none, hn, new_name, new_hospital_hn)
    app.config["HD_LAB_SYNC_FN"] = lambda doc_id=None: lab_sync_kick(app, doc_id)
    app.config["HD_HB_HISTORY_FN"] = hb_history
    app.config["HD_MED_CHANGE_FN"] = med_change
    app.config["HD_SETTING_FN"] = setting
    app.config["HD_PORTAL_LINK_FN"] = portal_link
