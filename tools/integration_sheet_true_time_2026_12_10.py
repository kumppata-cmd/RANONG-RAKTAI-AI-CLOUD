#!/usr/bin/env python3
"""10 ธ.ค. 2569 (แพทย์แจ้ง) — HD Monitoring Sheet / PDF แสดงค่าตามเวลาที่วัดจริง ไม่ปัดเข้าช่อง 30 นาที ไม่ทับกัน
กรณีจริงที่แพทย์ทดสอบ: วัด BP 19:30 19:31 19:47 19:49 19:51 (80/70) → เดิม Sheet เหลือ 2 แถว (19:30, 20:00)
PG จริง + Flask จริง · ไม่มีสวิตช์ (แก้การแสดงผล) · ไม่แตะข้อมูลที่เก็บ"""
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

HN = "90932"
conn = pgshim.connect()
cur = conn.cursor()
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


cur.execute("DELETE FROM hd_settings WHERE key = 'vital_slot_time'")
conn.commit()
bp._SETTING_CACHE.clear()
uh.reset_cache()
cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = %s", (HN,))
r = cur.fetchone()
if r:
    pid = r[0]
else:
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, dry_weight, is_active, schedule_days) VALUES (%s,'ทดสอบ เวลาจริงใน Sheet',60.0,TRUE,'mon,wed,fri') RETURNING id", (HN,))
    pid = cur.fetchone()[0]
cur.execute("UPDATE hd_sessions SET status = 'completed' WHERE patient_id = %s AND status::text IN ('in_progress','scheduled')", (pid,))
# เริ่มฟอก 19:27 น. (ไทย) เมื่อวาน → ช่องแรกของ Sheet = 19:30
D = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1)).replace(hour=12, minute=27, second=0, microsecond=0)
cur.execute("""INSERT INTO hd_sessions (patient_id, bed_number, status, session_date, shift, uf_goal, started_at, pre_weight)
               VALUES (%s, 33, 'in_progress', %s, 'evening', 500, %s, 62.0) RETURNING id""", (pid, D.date(), D))
sid = cur.fetchone()[0]


def T(hh, mm, day=0):
    """เวลาไทย hh:mm ของวันเริ่มรอบ (+day) → UTC"""
    return D.replace(hour=0, minute=0) + timedelta(days=day, hours=hh - 7, minutes=mm)


def vital(hh, mm, sbp, dbp, hr, phase="intra", day=0):
    cur.execute("INSERT INTO hd_vital_signs (session_id, phase, recorded_at, sbp, dbp, heart_rate) VALUES (%s,%s::hd_vital_phase,%s,%s,%s,%s) RETURNING id",
                (sid, phase, T(hh, mm, day), sbp, dbp, hr))
    return cur.fetchone()[0]


vital(19, 25, 120, 80, 80, "pre")
vital(19, 30, 120, 80, 80)
vital(19, 31, 120, 80, 75)
vital(19, 47, 130, 80, 84)
vital(19, 49, 110, 70, 70)
vital(19, 51, 80, 70, 120)
for slot in ("19:30", "20:00"):       # แถวที่พยาบาลพิมพ์ค่าเครื่องใน Sheet (ไม่มี BP)
    cur.execute("INSERT INTO hd_flowsheet (session_id, slot_time, bfr) VALUES (%s,%s,250)", (sid, slot))
cur.execute("SELECT COUNT(*) FROM hd_vital_signs WHERE session_id = %s", (sid,))
n_before = cur.fetchone()[0]
conn.commit()

app = Flask(__name__)
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
app.config["LINE_PUSH_FN"] = lambda to, msg: True
NUR = {"Authorization": f"Bearer {create_token(2, 'nurse.test', 'nurse')}"}
c = app.test_client()
F = f"/hd/api/v1/sessions/{sid}/flowsheet"


def rows():
    j = c.get(F, headers=NUR).get_json()
    return j["rows"], {r["slot_time"]: r for r in j["rows"]}


def bp_of(r):
    return (r["sbp"], r["dbp"], r["pr"]) if r else None


rs, m = rows()
order = [r["slot_time"] for r in rs]
check("กรณีแพทย์: ทุกค่าที่วัดมีแถวของตัวเองตามเวลาจริง เรียงตามเวลา",
      order == ["19:25", "19:30", "19:31", "19:47", "19:49", "19:51", "20:00"], order)
check("กรณีแพทย์: 19:51 = 80/70 PR 120 (ค่าที่ความดันตก อยู่ที่เวลาจริง)", bp_of(m.get("19:51")) == (80, 70, 120), m.get("19:51"))
check("กรณีแพทย์: 19:47 = 130/80 · 19:49 = 110/70 ไม่ถูกทับ", bp_of(m.get("19:47")) == (130, 80, 84) and bp_of(m.get("19:49")) == (110, 70, 70))
check("กรณีแพทย์: ช่อง 20:00 ไม่มี BP ที่ปัดมาจาก 19:51 · ค่าเครื่อง (BFR 250) อยู่ครบ", m["20:00"]["sbp"] is None and m["20:00"]["bfr"] == 250, m["20:00"])
check("ค่าที่วัดตรงเวลาช่อง (19:30) ลงในช่องนั้น รวมกับค่าเครื่องของแถว Sheet", bp_of(m["19:30"]) == (120, 80, 80) and m["19:30"]["bfr"] == 250 and m["19:30"]["id"] is not None, m["19:30"])
check("ค่าที่วัด 19:31 (ช่อง 19:30 มี BP แล้ว) → แถวของตัวเอง ไม่ทับ", bp_of(m.get("19:31")) == (120, 80, 75))
check("ค่าก่อนฟอก 19:25 = แถวของตัวเอง ติดป้าย 'ก่อนฟอก' (เดิมถูกปัดเข้าช่องแรก)", m["19:25"].get("tag") == "ก่อนฟอก" and bp_of(m["19:25"]) == (120, 80, 80))
check("แถวจากหน้าอื่นติดเครื่องหมาย synced", all(m[t].get("synced") for t in ("19:31", "19:47", "19:49", "19:51")))

# ความดันกลับมาปกติ 20:03 → ลงช่อง 20:00 (ห่าง 3 นาที ช่องว่าง) · ค่าที่ตก 19:51 ต้องยังอยู่
vital(20, 3, 110, 70, 88)
conn.commit()
rs, m = rows()
check("ความดันกลับปกติ 20:03 → ลงช่อง 20:00 (ไม่เกิน 5 นาที) · ค่าที่ตก 19:51 ยังอยู่ ไม่หาย",
      bp_of(m["20:00"]) == (110, 70, 88) and bp_of(m["19:51"]) == (80, 70, 120) and "20:03" not in m, [r["slot_time"] for r in rs])
vital(20, 6, 112, 72, 86)       # ห่าง 6 นาที → แถวของตัวเอง
vital(20, 4, 100, 60, 90)       # ช่อง 20:00 มี BP แล้ว → แถวของตัวเอง
conn.commit()
rs, m = rows()
check("ห่างเกิน 5 นาที (20:06) หรือช่องมี BP แล้ว (20:04) → แถวของตัวเอง", bp_of(m.get("20:06")) == (112, 72, 86) and bp_of(m.get("20:04")) == (100, 60, 90)
      and bp_of(m["20:00"]) == (110, 70, 88), [r["slot_time"] for r in rs])

# ค่าที่พิมพ์ใน Sheet เอง: แสดงครั้งเดียว (vital ที่ผูกไว้ไม่ขึ้นซ้ำ)
r1 = c.post(F, headers=NUR, json={"slot_time": "20:30", "sbp": 118, "dbp": 76, "pr": 82, "bfr": 250})
rs, m = rows()
cur.execute("SELECT vital_id FROM hd_flowsheet WHERE session_id = %s AND slot_time = '20:30'", (sid,))
vlink = cur.fetchone()
conn.commit()
n_bp118 = sum(1 for r in rs if r["sbp"] == 118)
check("พิมพ์ BP ใน Sheet ช่อง 20:30 → ขึ้นแถวเดียว (สำเนาใน vital ไม่ขึ้นซ้ำ)", r1.status_code in (200, 201) and vlink and vlink[0] and n_bp118 == 1 and bp_of(m["20:30"]) == (118, 76, 82), (r1.status_code, vlink, n_bp118))
# รอบเก่าที่ยังไม่ได้ผูก vital_id: แถว Sheet 21:00 = 130/80/70 + vital 21:02 ค่าเดียวกัน → ไม่ขึ้นซ้ำ
cur.execute("INSERT INTO hd_flowsheet (session_id, slot_time, sbp, dbp, pr) VALUES (%s,'21:00',130,80,70)", (sid,))
vital(21, 2, 130, 80, 70)
conn.commit()
rs, m = rows()
check("รอบเก่า (ไม่ได้ผูก): ค่าเดียวกับแถว Sheet ของช่องนั้น → ไม่ขึ้นแถวซ้ำ", "21:02" not in m and bp_of(m["21:00"]) == (130, 80, 70), [r["slot_time"] for r in rs])

# ข้ามเที่ยงคืน: 23:40 และ 00:10 ต้องเรียงต่อกันถูก
vital(23, 40, 125, 75, 80)
vital(0, 10, 122, 74, 79, day=1)
vital(1, 20, 128, 78, 80, "post", day=1)
conn.commit()
rs, m = rows()
order = [r["slot_time"] for r in rs]
check("รอบเย็นข้ามเที่ยงคืน: 23:40 → 00:10 → 01:20 เรียงตามเวลาจริง", order.index("23:40") < order.index("00:10") < order.index("01:20") and order[0] == "19:25", order)
check("ค่าหลังฟอก = แถวของตัวเอง ติดป้าย 'หลังฟอก'", m["01:20"].get("tag") == "หลังฟอก")
check("ไม่มีเวลาซ้ำกันในตาราง", len(order) == len(set(order)), order)

cur.execute("SELECT COUNT(*) FROM hd_vital_signs WHERE session_id = %s", (sid,))
n_after = cur.fetchone()[0]
conn.commit()
check("การเปิดดู Sheet ไม่เขียนข้อมูล (จำนวน vital เปลี่ยนเฉพาะที่ชุดทดสอบเพิ่มเอง)", n_after == n_before + 8, (n_before, n_after))   # 7 ค่าที่ชุดทดสอบเพิ่ม + 1 สำเนาของช่อง 20:30

pdf = c.get(f"/hd/api/v1/sessions/{sid}/record.pdf", headers=NUR)
check("ใบบันทึกประจำวัน PDF สร้างได้ (ใช้ตารางเดียวกัน)", pdf.status_code == 200 and pdf.get_data()[:4] == b"%PDF", pdf.status_code)

# รอบที่ไม่มีค่าจากหน้าอื่น: เหมือนเดิม (มีแต่แถวที่พิมพ์ใน Sheet)
cur.execute("UPDATE hd_sessions SET status = 'completed' WHERE id = %s", (sid,))
cur.execute("""INSERT INTO hd_sessions (patient_id, bed_number, status, session_date, shift, uf_goal, started_at, pre_weight)
               VALUES (%s, 33, 'in_progress', %s, 'evening', 500, %s, 62.0) RETURNING id""", (pid, D.date(), D))
sid2 = cur.fetchone()[0]
conn.commit()
F2 = f"/hd/api/v1/sessions/{sid2}/flowsheet"
c.post(F2, headers=NUR, json={"slot_time": "19:30", "sbp": 120, "dbp": 80, "pr": 80})
c.post(F2, headers=NUR, json={"slot_time": "20:00", "sbp": 118, "dbp": 78, "pr": 78})
j2 = c.get(F2, headers=NUR).get_json()["rows"]
check("พยาบาลที่ลงใน Sheet ทุก 30 นาทีอย่างเดียว: ตารางเหมือนเดิม 2 แถว ไม่มีแถวซ้ำ", [(r["slot_time"], r["sbp"]) for r in j2] == [("19:30", 120), ("20:00", 118)], j2)

# ───────── เก็บกวาด ─────────
for s_ in (sid, sid2):
    for t in ("hd_clinical_alerts", "hd_uf_records", "hd_flowsheet", "hd_vital_signs"):
        cur.execute(f"DELETE FROM {t} WHERE session_id = %s", (s_,))
    cur.execute("DELETE FROM hd_sessions WHERE id = %s", (s_,))
conn.commit()
print("\nผล:", "ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
