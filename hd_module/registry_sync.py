"""👥 ทะเบียนผู้ป่วยเดียว — HD (hd_patient_mapping) เป็นแม่ · ทะเบียนเอกสารฝั่ง LINE (master registry) เป็นสำเนา
(ระยะ 1 ข้อ 1 · แพทย์อนุมัติ 2 ธ.ค. 2569)

ปัญหาเดิม: 3 ทะเบียนไม่ซิงก์กัน (master registry บน GCS · hn_registry ผูก LINE · hd_patient_mapping)
→ แก้ชื่อ/HN รพ./จำหน่ายใน HD ฝั่ง LINE ไม่รู้ · รูปแบบ HN ต่างกัน ("HN12345"/"012345"/"12345") ทำแล็บหาย 28 พ.ย.

ทำอะไร:
- norm_hn: กติกาเดียวทั้งระบบ (ตัด HN/AN/VN นำหน้า · ตัดอักขระพิเศษ · ตัด 0 นำหน้าถ้าเป็นตัวเลขล้วน)
- compare: เทียบ HD กับ master → เพิ่มใหม่ / ชื่อต่าง / HN รพ. ต่าง / รูปแบบ HN ต่าง / มีเฉพาะฝั่ง LINE / จำหน่ายแล้วใน HD
- apply (โหมด on): HD ชนะ — เพิ่มคนที่มีใน HD แต่ไม่มีใน master · แก้ชื่อ/HN รพ. ตาม HD · ไม่ลบอะไร ·
  ไม่เปลี่ยนรูปแบบ HN คลินิกใน master (ชื่อแฟ้มเอกสารเดิมยังใช้ได้) · บันทึกไฟล์ทะเบียนครั้งเดียวต่อรอบ
- inactive_set: HN ที่จำหน่าย/เสียชีวิต/ย้าย ใน HD → ทางส่ง LINE ถึงผู้ป่วยคืน "" (ไม่ส่ง) ทั้งฝั่ง HD และ server.py
- edit_from_line: "แก้ไข <HN> <ชื่อ>" ใน LINE / admin API → เขียน HD ด้วย

โหมด ⚙️ registry_sync: off · shadow (ค่าเริ่มต้น — เทียบและรายงานอย่างเดียว ไม่เขียน) · on (ซิงก์ทุก 5 นาที)
"""
import json
import logging
import re
import threading
import time

logger = logging.getLogger(__name__)

MODES = ("off", "shadow", "on")
REPORT_KEY = "registry_sync_last"
MAX_ROWS = 60

_INACTIVE = {"at": 0.0, "set": frozenset()}
_INACTIVE_TTL = 300
_LOCK = threading.Lock()


def norm_hn(hn):
    """กติกาเดียวกับ patient_master_registry._normalize_hn (แต่ไม่ตัดความยาว <3 ทิ้ง)"""
    if hn is None:
        return ""
    s = re.sub(r"[^0-9A-Za-z]", "", str(hn)).upper()
    s = re.sub(r"^(?:HN|AN|VN|PID)(?=\d)", "", s)
    if s.isdigit():
        s = s.lstrip("0") or "0"
    return s


def _clean_name(n):
    return re.sub(r"\s+", " ", str(n or "")).strip()


def hd_rows(cur):
    cur.execute("""SELECT hn, patient_name, hospital_hn, is_active FROM hd_patient_mapping ORDER BY hn""")
    out = []
    for hn, name, hhn, active in cur.fetchall():
        if not hn:
            continue
        out.append({"hn": str(hn).strip(), "name": _clean_name(name), "hospital_hn": (str(hhn).strip().upper() if hhn else ""),
                    "active": bool(active)})
    return out


def master_rows(master):
    out = []
    for p in (master.list_all() if master else []):
        out.append({"hn": getattr(p, "clinic_hn", "") or "", "name": _clean_name(getattr(p, "patient_name", "")),
                    "hospital_hn": (getattr(p, "hospital_hn", "") or "").upper()})
    return out


def compare(hd, ms):
    """→ dict รายการต่าง (ไม่มีการเขียน)"""
    by_m = {}
    by_m_hosp = {}
    for m in ms:
        if m["hn"]:
            by_m.setdefault(norm_hn(m["hn"]), m)
        if m["hospital_hn"]:
            by_m_hosp.setdefault(norm_hn(m["hospital_hn"]), m)
    seen = set()
    rep = {"add": [], "name": [], "hospital_hn": [], "hn_fill": [], "hn_format": [], "only_line": [], "inactive": []}
    for h in hd:
        k = norm_hn(h["hn"])
        m = by_m.get(k)
        if m is None and h["hospital_hn"]:
            m2 = by_m_hosp.get(norm_hn(h["hospital_hn"]))
            if m2 is not None and not m2["hn"]:
                m = m2      # master มีแต่ HN รพ. → จับคู่ด้วย HN รพ. (โหมด on จะเติม HN คลินิกให้)
                rep["hn_fill"].append({"hn": h["hn"], "hospital_hn": h["hospital_hn"], "name": h["name"]})
        if not h["active"]:
            rep["inactive"].append({"hn": h["hn"], "name": h["name"]})
        if m is None:
            if h["active"]:
                rep["add"].append({"hn": h["hn"], "name": h["name"], "hospital_hn": h["hospital_hn"]})
            continue
        seen.add(id(m))
        if m["hn"] and m["hn"] != h["hn"]:
            rep["hn_format"].append({"hd": h["hn"], "line": m["hn"], "name": h["name"]})
        if h["name"] and h["name"] != m["name"]:
            rep["name"].append({"hn": h["hn"], "hd": h["name"], "line": m["name"]})
        if h["hospital_hn"] and norm_hn(h["hospital_hn"]) != norm_hn(m["hospital_hn"]):
            rep["hospital_hn"].append({"hn": h["hn"], "hd": h["hospital_hn"], "line": m["hospital_hn"]})
    for m in ms:
        if id(m) not in seen:
            rep["only_line"].append({"hn": m["hn"] or m["hospital_hn"], "name": m["name"]})
    rep["counts"] = {k: len(v) for k, v in rep.items() if isinstance(v, list)}
    rep["counts"]["hd"] = len(hd)
    rep["counts"]["line"] = len(ms)
    return rep


def apply(master, rep, hd):
    """โหมด on: เขียน master ตาม HD (ไม่ลบ · ไม่เปลี่ยนรูปแบบ HN คลินิก) · บันทึกครั้งเดียว → (n_changed, error)"""
    if master is None:
        return 0, "no_master"
    want_add = {norm_hn(a["hn"]): a for a in rep.get("add", [])}
    want_name = {norm_hn(x["hn"]): x["hd"] for x in rep.get("name", [])}
    want_hosp = {norm_hn(x["hn"]): x["hd"] for x in rep.get("hospital_hn", [])}
    want_fill = bool(rep.get("hn_fill"))
    if not (want_add or want_name or want_hosp or want_fill):
        return 0, None
    with _LOCK:
        try:
            master._loaded = False      # อ่านจาก GCS ใหม่ก่อนเขียน (หลาย worker)
            master._load()
        except Exception as e:  # noqa: BLE001
            return 0, f"load:{type(e).__name__}"
        changed = 0
        touched = []
        hosp_taken = {norm_hn(p.hospital_hn): p for p in list(master._patients) if getattr(p, "hospital_hn", "")}
        for p in list(master._patients):
            k = norm_hn(p.clinic_hn) if p.clinic_hn else None
            if k is None and p.hospital_hn:
                # master มีแต่ HN รพ. → หา HN คลินิกจาก HD
                for h in hd:
                    if h["hospital_hn"] and norm_hn(h["hospital_hn"]) == norm_hn(p.hospital_hn):
                        k = norm_hn(h["hn"])
                        if not p.clinic_hn:
                            p.clinic_hn = h["hn"].upper()
                            changed += 1
                            touched.append(p)
                        break
            if not k:
                continue
            if k in want_name and want_name[k] and p.patient_name != want_name[k]:
                p.patient_name = want_name[k]
                changed += 1
                touched.append(p)
            if k in want_hosp and want_hosp[k]:
                nh = want_hosp[k].upper()
                other = hosp_taken.get(norm_hn(nh))
                if other is None or other is p:
                    p.hospital_hn = nh
                    changed += 1
                    touched.append(p)
        try:
            from patient_master_registry import MasterPatient, _validate_hn
        except Exception:  # noqa: BLE001
            MasterPatient, _validate_hn = None, None
        if MasterPatient is not None:
            for k, a in want_add.items():
                if any(norm_hn(p.clinic_hn) == k for p in list(master._patients) if p.clinic_hn):
                    continue
                try:
                    if _validate_hn and not _validate_hn(a["hn"]):
                        continue        # รูปแบบ HN ที่ทะเบียน LINE ไม่รับ → คงไว้ในรายงาน ให้แพทย์ดู
                except Exception:  # noqa: BLE001
                    continue
                hh = (a.get("hospital_hn") or "").upper()
                if hh and norm_hn(hh) in hosp_taken:
                    hh = ""
                master._patients.append(MasterPatient(clinic_hn=a["hn"], hospital_hn=hh, patient_name=a["name"],
                                                      registered_by="hd_sync", notes="ซิงก์จาก HD"))
                changed += 1
        if not changed:
            return 0, None
        try:
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc).isoformat()
            for p in touched:
                p.updated_at = now
            master._rebuild_index()
            ok, err = master._save()
        except Exception as e:  # noqa: BLE001
            ok, err = False, f"save:{type(e).__name__}"
        if not ok:
            try:
                master._loaded = False
                master._load()
            except Exception:
                pass
            return 0, str(err)[:120]
        return changed, None


def run(conn, master, mode="shadow", save_report=None):
    """รอบซิงก์ 1 ครั้ง → รายงาน (counts + ตัวอย่างไม่เกิน MAX_ROWS ต่อหมวด)"""
    if mode not in MODES or mode == "off":
        return {"mode": "off"}
    with conn.cursor() as cur:
        hd = hd_rows(cur)
    conn.rollback()
    rep = compare(hd, master_rows(master))
    n, err = (0, None)
    if mode == "on":
        n, err = apply(master, rep, hd)
        if n:
            rep = compare(hd, master_rows(master))     # รายงานหลังเขียน
    out = {"mode": mode, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "applied": n, "error": err,
           "counts": rep["counts"]}
    for k in ("add", "name", "hospital_hn", "hn_fill", "hn_format", "only_line", "inactive"):
        out[k] = rep[k][:MAX_ROWS]
    invalidate_inactive()
    if save_report:
        try:
            save_report(REPORT_KEY, json.dumps(out, ensure_ascii=False))
        except Exception as e:  # noqa: BLE001
            logger.info("registry report save: %s", type(e).__name__)
    return out


# ── ผู้ป่วยที่จำหน่ายแล้ว → ไม่ส่ง LINE ถึงผู้ป่วย ──────────────────────────────────

def invalidate_inactive():
    _INACTIVE["at"] = 0.0


def inactive_set(db_fn, now=None):
    now = now or time.time()
    if now - _INACTIVE["at"] < _INACTIVE_TTL:
        return _INACTIVE["set"]
    s = set()
    try:
        conn = db_fn()
        if conn is None:
            _INACTIVE["at"] = now - _INACTIVE_TTL + 60
            return _INACTIVE["set"]
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT hn FROM hd_patient_mapping WHERE is_active = FALSE")
                s = {norm_hn(r[0]) for r in cur.fetchall() if r[0]}
            conn.rollback()
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.info("inactive set: %s", type(e).__name__)
        _INACTIVE["at"] = now - _INACTIVE_TTL + 60     # DB ล่ม → ลองใหม่ใน 1 นาที (ไม่หน่วงทุกข้อความ)
        return _INACTIVE["set"]          # อ่านไม่ได้ = ใช้ค่าเดิม (ไม่บล็อกเพิ่ม)
    _INACTIVE.update(at=now, set=frozenset(s))
    return _INACTIVE["set"]


def is_patient_active(hn, db_fn):
    """True = ส่งได้ · False = จำหน่าย/เสียชีวิต/ย้ายใน HD (ไม่ส่ง) · ไม่รู้จัก = True (ทางเดิม)"""
    k = norm_hn(hn)
    if not k:
        return True
    return k not in inactive_set(db_fn)


# ── แก้ไขจาก LINE → HD ───────────────────────────────────────────────────────

def edit_from_line(db_fn, hn, new_name="", new_hospital_hn=""):
    """"แก้ไข <HN> <ชื่อ>" ใน LINE / admin API → hd_patient_mapping (จับคู่ด้วย HN แบบ normalize) → ข้อความสั้น หรือ "" """
    new_name = _clean_name(new_name)
    new_hospital_hn = (new_hospital_hn or "").strip().upper()
    if not (new_name or new_hospital_hn):
        return ""
    k = norm_hn(hn)
    if not k:
        return ""
    try:
        conn = db_fn()
    except Exception:
        conn = None
    if conn is None:
        return ""
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, hn FROM hd_patient_mapping")
            ids = [r[0] for r in cur.fetchall() if norm_hn(r[1]) == k]
            if len(ids) != 1:
                conn.rollback()
                return "" if not ids else "⚠️ HD มี HN นี้มากกว่า 1 แถว — ไม่ได้แก้ใน HD"
            sets, params = [], []
            if new_name:
                sets.append("patient_name = %s")
                params.append(new_name[:100])
            if new_hospital_hn:
                sets.append("hospital_hn = %s")
                params.append(new_hospital_hn[:20])
            params.append(ids[0])
            cur.execute(f"UPDATE hd_patient_mapping SET {', '.join(sets)} WHERE id = %s", params)
        conn.commit()
        return "· อัปเดตในระบบ HD แล้ว"
    except Exception as e:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:
            pass
        logger.warning("registry edit_from_line: %s", type(e).__name__)
        return ""
    finally:
        try:
            conn.close()
        except Exception:
            pass
