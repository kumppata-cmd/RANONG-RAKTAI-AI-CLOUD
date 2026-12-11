#!/usr/bin/env python3
"""11 ธ.ค. 2569 (แพทย์แจ้ง) — ปุ่ม "บันทึกค่ารอบนี้ (Vital + เครื่อง + UF)" ลง Sheet ตามเวลาที่วัดจริง
กรณีจริง: ค่าก่อนฟอก 19:37 · กดบันทึกค่ารอบนี้ 19:38 → เดิมไปขึ้นช่อง 19:30 (ก่อนค่าก่อนฟอก) และทับค่าของช่องเดิม
PG จริง + Flask จริง · ไม่มีสวิตช์ (แก้บั๊กเวลา)"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ.setdefault("JWT_SECRET", "integration-secret-0123456789abcdef")
from flask import Flask  # noqa: E402
from hd_module import blueprint as bp  # noqa: E402
from hd_module import ui_hub as uh  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

HN = "90933"
conn = pgshim.connect()
cur = conn.cursor()
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


bp._SETTING_CACHE.clear()
uh.reset_cache()
cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s", (HN,))
r = cur.fetchone()
if r:
    pid = r[0]
else:
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, is_active, schedule_days) VALUES (%s,'ทดสอบ เวลาปุ่มบันทึกค่ารอบนี้',60.0,TRUE,'mon,wed,fri') RETURNING id", (HN,))
    pid = cur.fetchone()[0]
cur.execute("UPDATE hd_sessions SET status = 'completed' WHERE patient_id = %s AND status::text IN ('in_progress','scheduled')", (pid,))
# เริ่มฟอก 19:37 น. (ไทย) เมื่อวาน → ช่องแรกของ Sheet = 19:30
D = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1)).replace(hour=12, minute=37, second=0, microsecond=0)
cur.execute("""INSERT INTO hd_sessions (patient_id, bed_number, status, session_date, shift, uf_goal, started_at, pre_weight)
               VALUES (%s, 34, 'in_progress', %s, 'evening', 2000, %s, 62.0) RETURNING id""", (pid, D.date(), D))
sid = cur.fetchone()[0]


def T(hh, mm):
    return D.replace(hour=0, minute=0) + timedelta(hours=hh - 7, minutes=mm)


cur.execute("INSERT INTO hd_vital_signs (session_id, phase, recorded_at, sbp, dbp, heart_rate) VALUES (%s,'pre'::hd_vital_phase,%s,100,80,74)", (sid, T(19, 37)))
conn.commit()

# เวลาที่ "กดบันทึก" ถูกกำหนดโดยชุดทดสอบ (แทนนาฬิกาจริง) ผ่านช่อง time ของคำขอ
_orig_parse = bp._parse_entry_time
bp._parse_entry_time = lambda hhmm, anchor_utc=None: (T(int(str(hhmm)[:2]), int(str(hhmm)[3:5])) if hhmm else None)

app = Flask(__name__)
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
app.config["LINE_PUSH_FN"] = lambda to, msg: True
NUR = {"Authorization": f"Bearer {create_token(2, 'nurse.test', 'nurse')}"}
c = app.test_client()
F = f"/hd/api/v1/sessions/{sid}/flowsheet"
_n = [0]


def rec(t, **vals):
    _n[0] += 1
    body = dict(vals, time=t, idempotency_key=f"itt-{sid}-{_n[0]}")
    r_ = c.post(f"/hd/api/v1/sessions/{sid}/intra-record", headers=NUR, json=body)
    return r_.status_code, (r_.get_json() or {})


def rows():
    j = c.get(F, headers=NUR).get_json()
    return j["rows"], {r["slot_time"]: r for r in j["rows"]}


def bp_of(r):
    return (r["sbp"], r["dbp"], r["pr"]) if r else None


# 1) กรณีจริงของแพทย์
st, d = rec("19:38", sbp=120, dbp=70, hr=74, spo2=100, temp=37, bfr=200)
rs, m = rows()
check("กดบันทึกค่ารอบนี้ 19:38 → ระบบตอบช่อง 19:38 (ไม่ปัดเป็น 19:30)", st in (200, 201) and d.get("slot_time") == "19:38", (st, d.get("slot_time")))
check("Sheet: ไม่มีแถว 19:30 ที่มีค่า · แถว 19:38 มี BP และค่าเครื่องครบ",
      ("19:30" not in m or m["19:30"]["sbp"] is None) and bp_of(m.get("19:38")) == (120, 70, 74) and m["19:38"]["bfr"] == 200, [(r["slot_time"], r["sbp"]) for r in rs])
check("ลำดับถูก: ก่อนฟอก 19:37 มาก่อน 19:38 · ไม่มีแถวซ้ำ",
      [r["slot_time"] for r in rs if r["sbp"] is not None] == ["19:37", "19:38"] and m["19:37"].get("tag") == "ก่อนฟอก", [(r["slot_time"], r.get("tag")) for r in rs])

# 2) วัดถี่ ๆ ไม่ทับกัน
rec("19:44", sbp=95, dbp=60, hr=90, bfr=200)
rec("19:50", sbp=88, dbp=55, hr=98, bfr=180)
rs, m = rows()
check("วัดถี่ 19:44 และ 19:50 → 2 แถวแยกกัน ค่าไม่ทับ", bp_of(m.get("19:44")) == (95, 60, 90) and bp_of(m.get("19:50")) == (88, 55, 98) and m["19:50"]["bfr"] == 180, [r["slot_time"] for r in rs])

# 3) ใกล้ช่องครึ่งชั่วโมง
st, d = rec("20:02", sbp=110, dbp=70, hr=80, bfr=200)
check("20:02 (ห่างช่องไม่เกิน 5 นาที · ช่องว่าง) → ลงช่อง 20:00", d.get("slot_time") == "20:00", d.get("slot_time"))
st, d = rec("20:04", sbp=105, dbp=68, hr=82)
rs, m = rows()
check("20:04 (ช่อง 20:00 มี BP แล้ว) → แถวของตัวเอง ไม่ทับช่อง 20:00",
      d.get("slot_time") == "20:04" and bp_of(m.get("20:00")) == (110, 70, 80) and bp_of(m.get("20:04")) == (105, 68, 82), [r["slot_time"] for r in rs])

# 4) UF
st, d = rec("20:28", uf_removed=300, uf_rate=500)
rs, m = rows()
check("UF อย่างเดียว 20:28 → ลงช่อง 20:30 แถวเดียว", d.get("slot_time") == "20:30" and m["20:30"]["total_uf"] == 300 and "20:28" not in m, [(r["slot_time"], r["total_uf"]) for r in rs])
st, d = rec("20:40", sbp=112, dbp=72, hr=78, uf_removed=400, uf_rate=500)
rs, m = rows()
check("BP + UF 20:40 → แถว 20:40 มีทั้ง BP และ UF · ช่อง 20:30 คงเดิม · ไม่มีแถว UF ซ้ำ",
      bp_of(m.get("20:40")) == (112, 72, 78) and m["20:40"]["total_uf"] == 400 and m["20:30"]["total_uf"] == 300
      and [r["slot_time"] for r in rs if r["total_uf"] == 400] == ["20:40"], [(r["slot_time"], r["total_uf"]) for r in rs])
cur.execute("INSERT INTO hd_uf_records (session_id, slot_time, uf_removed, uf_rate, recorded_at) VALUES (%s,'20:47',450,500,%s)", (sid, T(20, 47)))
conn.commit()
rs, m = rows()
check("ปุ่ม UF เดิม 20:47 → แถวของตัวเองตามเวลาจริง (เดิมปัดเป็น 21:00)", m.get("20:47", {}).get("total_uf") == 450 and ("21:00" not in m or m["21:00"]["total_uf"] is None), [(r["slot_time"], r["total_uf"]) for r in rs])

# 5) ข้อมูลรอบเก่า (แถวถูกปัดไว้แล้ว) ต้องไม่เกิดแถวซ้ำ
cur.execute("INSERT INTO hd_flowsheet (session_id, slot_time, recorded_at, sbp, dbp, pr, total_uf) VALUES (%s,'21:30',%s,118,76,80,700)", (sid, T(21, 38)))
cur.execute("INSERT INTO hd_vital_signs (session_id, phase, recorded_at, sbp, dbp, heart_rate) VALUES (%s,'intra'::hd_vital_phase,%s,118,76,80)", (sid, T(21, 38)))
cur.execute("INSERT INTO hd_uf_records (session_id, slot_time, uf_removed, uf_rate, recorded_at) VALUES (%s,'21:38',700,500,%s)", (sid, T(21, 38)))
conn.commit()
rs, m = rows()
check("ข้อมูลแบบเก่า (แถวปัดเป็น 21:30 + สำเนา 21:38): ยังเป็นแถวเดียว ไม่เกิดแถว 21:38 ซ้ำ",
      "21:38" not in m and bp_of(m.get("21:30")) == (118, 76, 80) and m["21:30"]["total_uf"] == 700, [(r["slot_time"], r["sbp"], r["total_uf"]) for r in rs])

# 6) ตารางที่เก็บ + ผลข้างเคียง
cur.execute("SELECT COUNT(*) FROM hd_vital_signs WHERE session_id = %s AND phase::text = 'intra'", (sid,))
check("vital ที่เกิดจากปุ่มนี้ = 1 แถวต่อการกด (6 ครั้งที่มี BP + 1 ที่ชุดทดสอบเพิ่มเอง)", cur.fetchone()[0] == 7)
cur.execute("SELECT slot_time FROM hd_flowsheet WHERE session_id = %s ORDER BY slot_time", (sid,))
stored = [x[0] for x in cur.fetchall()]
check("แถวที่เก็บใน Sheet ตรงกับเวลาจริง", stored == ["19:38", "19:44", "19:50", "20:00", "20:04", "20:30", "20:40", "21:30"], stored)
check("เรียงตามเวลา", [r["slot_time"] for r in rs] == sorted(r["slot_time"] for r in rs), [r["slot_time"] for r in rs])
st2, d2 = c.post(f"/hd/api/v1/sessions/{sid}/intra-record", headers=NUR, json={"time": "19:38", "sbp": 120, "dbp": 70, "hr": 74, "idempotency_key": f"itt-{sid}-1"}).status_code, None
cur.execute("SELECT COUNT(*) FROM hd_flowsheet WHERE session_id = %s", (sid,))
check("ส่งซ้ำด้วยกุญแจเดิม → ไม่สร้างแถวเพิ่ม", st2 in (200, 201) and cur.fetchone()[0] == 8)
pdf = c.get(f"/hd/api/v1/sessions/{sid}/record.pdf", headers=NUR)
check("ใบบันทึกประจำวัน PDF สร้างได้", pdf.status_code == 200 and pdf.get_data()[:4] == b"%PDF", pdf.status_code)

# ───────── เก็บกวาด ─────────
bp._parse_entry_time = _orig_parse
cur.execute("SELECT table_name FROM information_schema.columns WHERE table_schema='public' AND column_name='session_id' AND table_name <> 'hd_sessions'")
for (t,) in cur.fetchall():
    try:
        cur.execute(f"DELETE FROM {t} WHERE session_id = %s", (sid,))
        conn.commit()
    except Exception:
        conn.rollback()
cur.execute("DELETE FROM hd_sessions WHERE id = %s", (sid,))
conn.commit()
print("\nผล:", "ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
