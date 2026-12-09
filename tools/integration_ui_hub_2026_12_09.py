"""9 ธ.ค. 2569 — ปรับหน้าจอ: สวิตช์ + ภาพรวมน้ำ/DW บน PG จริง (อ่านอย่างเดียว)"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
from hd_module import ui_hub as uh  # noqa: E402

TODAY = datetime.now(timezone(timedelta(hours=7))).date()
HNS = ["90741", "90742", "90743"]
conn = pgshim.connect()
cur = conn.cursor()
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def wipe():
    cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = ANY(%s)", (HNS,))
    ids = [r[0] for r in cur.fetchall()]
    if ids:
        for t in ("hd_dw_proposals", "hd_dw_orders", "hd_fluid_budgets", "hd_fluid_assessments", "hd_sessions"):
            cur.execute(f"DELETE FROM {t} WHERE patient_id = ANY(%s)", (ids,))
        cur.execute("DELETE FROM hd_patient_mapping WHERE id = ANY(%s)", (ids,))
    cur.execute("DELETE FROM hd_settings WHERE key = ANY(%s)", (list(uh.FLAGS),))
    conn.commit()


def tiles():
    return {t["key"]: t for t in uh.fluid_overview(pgshim.connect(), rate_max=13.0, today=TODAY)["tiles"]}


wipe()
uh.reset_cache()
check("ไม่มีค่าตั้ง = สวิตช์ปิดทั้ง 4", uh.flags(pgshim.connect) == uh.OFF)
base = tiles()
check("ภาพรวมอ่านได้ทุกช่อง (ไม่มีช่องไหนเป็น None)", all(t["n"] is not None for t in base.values()), base)
p = []
for hn in HNS:
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active, dry_weight) VALUES (%s,%s,TRUE,50) RETURNING id", (hn, "ทดสอบ " + hn))
    p.append(cur.fetchone()[0])
cur.execute("INSERT INTO hd_sessions (patient_id, bed_number, session_date, uf_goal, status) VALUES (%s,1,%s,4.0,'in_progress')", (p[0], TODAY))   # 20 มล./กก./ชม.
cur.execute("INSERT INTO hd_sessions (patient_id, bed_number, session_date, uf_goal, status) VALUES (%s,2,%s,2.0,'in_progress')", (p[1], TODAY))   # 10
cur.execute("INSERT INTO hd_sessions (patient_id, bed_number, session_date, uf_goal, status) VALUES (%s,3,%s,2000,'completed')", (p[2], TODAY))   # บันทึกเป็น มล. = 10 มล./กก./ชม. ไม่เกิน
cur.execute("INSERT INTO hd_sessions (patient_id, bed_number, session_date, uf_goal, status) VALUES (%s,4,%s,3600,'completed')", (p[2], TODAY))   # 18 มล./กก./ชม. เกิน
cur.execute("INSERT INTO hd_dw_proposals (patient_id, hn, current_dw, proposed_dw, direction, status) VALUES (%s,%s,50,50.5,'up','pending')", (p[0], HNS[0]))
cur.execute("INSERT INTO hd_dw_orders (patient_id, hn, from_dw, to_dw, status) VALUES (%s,%s,50,50.5,'pending')", (p[1], HNS[1]))
cur.execute("INSERT INTO hd_fluid_assessments (patient_id, hn, assessed_at) VALUES (%s,%s,%s)", (p[0], HNS[0], TODAY))
cur.execute("INSERT INTO hd_fluid_assessments (patient_id, hn, assessed_at) VALUES (%s,%s,%s)", (p[1], HNS[1], TODAY - timedelta(days=400)))
cur.execute("INSERT INTO hd_fluid_budgets (patient_id, proposed_kg, approved_kg) VALUES (%s,2.0,2.0)", (p[0],))
cur.execute("INSERT INTO hd_fluid_budgets (patient_id, proposed_kg) VALUES (%s,2.0)", (p[1],))
conn.commit()
cur.execute("SELECT (SELECT COUNT(*) FROM hd_sessions), (SELECT COUNT(*) FROM hd_dw_proposals), (SELECT COUNT(*) FROM hd_dw_orders), (SELECT COALESCE(SUM(dry_weight),0) FROM hd_patient_mapping)")
before = tuple(cur.fetchone())
conn.commit()
t = tiles()
d = {k: t[k]["n"] - base[k]["n"] for k in t}
check("เป้า UF เกินเพดาน: รองรับทั้งลิตรและ มล. (เกิน 2 จาก 4 รอบใหม่: 4 ล. และ 3600 มล.)", d["uf_over"] == 2 and t["uf_over"]["of"] - base["uf_over"]["of"] == 4, d)
check("ข้อเสนอ DW รอแพทย์ +1 · คำสั่ง DW รอพยาบาล +1", d["dw_proposals"] == 1 and d["dw_orders"] == 1, d)
check("BCM: นับเฉพาะผลใน 180 วัน (+1 ไม่ใช่ +2)", d["bcm_recent"] == 1, d)
check("งบน้ำ: นับเฉพาะที่แพทย์อนุมัติแล้ว (+1)", d["budget_approved"] == 1, d)
cur.execute("SELECT (SELECT COUNT(*) FROM hd_sessions), (SELECT COUNT(*) FROM hd_dw_proposals), (SELECT COUNT(*) FROM hd_dw_orders), (SELECT COALESCE(SUM(dry_weight),0) FROM hd_patient_mapping)")
check("ภาพรวม = อ่านอย่างเดียว", tuple(cur.fetchone()) == before)
conn.commit()
check("ทุกช่องมีลิงก์ไปหน้าที่มีจริง", all(x["href"].startswith(("/hd/", "#")) for x in t.values()))
cur.execute("INSERT INTO hd_settings (key, value) VALUES ('dash_compact','on'), ('fluid_hub','off')")
conn.commit()
uh.reset_cache()
f = uh.flags(pgshim.connect)
check("เปิดสวิตช์ 1 ตัว → มีผลเฉพาะตัวนั้น", f == {"dash_compact": True, "nav_reports_hub": False, "legacy_pages_redirect": False, "fluid_hub": False}, f)
wipe()
uh.reset_cache()
print("ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
