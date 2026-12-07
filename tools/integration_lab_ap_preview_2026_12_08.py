"""8 ธ.ค. 2569 — ซ้อมกฎ Lab→Order (PG จริง): preview() ไม่เขียนอะไร · ผล "new" ต้องตรงกับที่ generate() สร้างจริงทุกหมวด"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
from hd_module import lab_autopilot as la  # noqa: E402
from hd_module import lab_ap_preview as pv  # noqa: E402

today = (datetime.now(timezone.utc) + timedelta(hours=7)).date()
HNS = ["90811", "90812", "90813", "90814", "90815", "90816"]
conn = pgshim.connect()
cur = conn.cursor()
cur.execute(la.CREATE_SQL)
conn.commit()
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def wipe():
    cur.execute("DELETE FROM hd_lab_proposals WHERE hn = ANY(%s)", (HNS,))
    cur.execute("DELETE FROM hd_lab_results WHERE patient_id IN (SELECT id FROM hd_patient_mapping WHERE hn = ANY(%s))", (HNS,))
    cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", (HNS,))
    conn.commit()


def count():
    cur.execute("SELECT COUNT(*), COALESCE(MAX(id),0) FROM hd_lab_proposals")
    r = cur.fetchone()
    conn.commit()
    return tuple(r)


wipe()
LABS = {  # หมวดละคน + คนปกติ 1 คน
    "90811": dict(ferritin=80, tsat=12, hemoglobin=9.0),
    "90812": dict(phosphate=7.5, calcium=9.0, albumin=4.0, ipth=850),
    "90813": dict(vitamin_d=15, calcium=9.0, albumin=4.0),
    "90814": dict(hepatitis_b="negative", anti_hbs="5"),
    "90815": dict(ferritin=900, tsat=45, phosphate=4.5, calcium=10.8, albumin=4.0, ipth=90),
    "90816": dict(ferritin=400, tsat=35, phosphate=4.5, calcium=9.0, albumin=4.0, ipth=300, vitamin_d=40),
}
for hn, labs in LABS.items():
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active) VALUES (%s,%s,TRUE) RETURNING id", (hn, f"ทดสอบ {hn}"))
    pid = cur.fetchone()[0]
    cols = ", ".join(labs)
    cur.execute(f"INSERT INTO hd_lab_results (patient_id, lab_date, {cols}) VALUES (%s,%s,{','.join(['%s'] * len(labs))})",
                (pid, today - timedelta(days=2), *labs.values()))
    if hn == "90812":
        cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, ipth) VALUES (%s,%s,%s)", (pid, today - timedelta(days=90), 620))
conn.commit()

P = {**la.DEFAULTS, **la.TEXT_DEFAULTS, "lab_ap_iron_tiers": "on", "lab_ap_mbd_table": "on", "lab_ap_vitd_table": "on",
     "lab_ap_hbv_table": "on", "lab_ap_pth_tiers": "on", "lab_ap_pth_high": 600.0, "lab_ap_pth_low": 150.0, "lab_ap_tsat_high": 40.0}


def key(x):
    return (x["hn"], x["domain"], x["action"], x["proposed"], x["rationale"], x["trigger_text"], x["priority"], str(x["lab_date"]))


def mine(items):
    return [x for x in items if x["hn"] in HNS]


before = count()
out = pv.preview(pgshim.connect(), P)
after = count()
prev = mine(out["items"])
check("ซ้อมแล้วตาราง hd_lab_proposals ไม่เปลี่ยน (จำนวนแถวและ id สูงสุดเท่าเดิม)", before == after, (before, after))
check("ซ้อมได้การ์ดของผู้ป่วยทดสอบ และทุกใบสถานะ 'new'", len(prev) >= 4 and all(x["status"] == "new" for x in prev), [(x["hn"], x["domain"], x["status"]) for x in prev])
check("คนที่ผลปกติไม่มีการ์ด", not [x for x in prev if x["hn"] == "90816"], [x["domain"] for x in prev if x["hn"] == "90816"])
check("สรุปนับตรงกับรายการ", out["summary"]["cards"] == len(out["items"]) and sum(out["summary"]["by_status"].values()) == len(out["items"]))
check("ระบุว่าอ่านอย่างเดียว", out.get("read_only") is True)

created = mine(la.generate(pgshim.connect(), P))
check("ผลซ้อม 'new' ตรงกับที่ generate() สร้างจริงทุกช่อง (หมวด/คำสั่ง/ข้อความ/เหตุผล/วันที่แล็บ)",
      sorted(map(key, prev)) == sorted(map(key, created)), (len(prev), len(created), set(map(key, prev)) ^ set(map(key, created))))
check("ครอบคลุมหลายหมวด (เหล็ก · Ca/P/PTH · วิตามินดี · HBV)", {"iron", "mbd", "vitd", "hbv"} <= {x["domain"] for x in created}, {x["domain"] for x in created})

again = mine(pv.preview(pgshim.connect(), P)["items"])
check("หลังมีข้อเสนอค้าง: ซ้อมอีกครั้ง → สถานะ 'pending' และข้อความตรงกัน", again and all(x["status"] == "pending" and x["existing"]["same"] for x in again),
      [(x["hn"], x["domain"], x["status"]) for x in again])
P2 = {**P, "lab_ap_iron_regimen": "IRON-NEW-TEXT", "lab_ap_iron_regimen2": "IRON-NEW-TEXT"}
out2 = pv.preview(pgshim.connect(), P2)
diff = [x for x in mine(out2["items"]) if x["existing"] and not x["existing"]["same"]]
check("เปลี่ยนข้อความในค่าตั้ง → ซ้อมชี้ว่าข้อเสนอค้างใช้ข้อความเดิม (ของค้างไม่ถูกแก้)", diff and all(x["domain"] == "iron" for x in diff)
      and out2["summary"]["pending_text_differs"] >= len(diff), [(x["hn"], x["domain"]) for x in diff])
cur.execute("SELECT COUNT(*) FROM hd_lab_proposals WHERE hn = ANY(%s) AND proposed LIKE %s", (HNS, "%IRON-NEW-TEXT%"))
check("ข้อความใหม่ไม่ถูกเขียนลงข้อเสนอค้าง", cur.fetchone()[0] == 0)
conn.commit()

cur.execute("UPDATE hd_lab_proposals SET status = 'approved', decided_at = NOW() WHERE hn = '90813' AND domain = 'vitd'")
conn.commit()
st = {(x["hn"], x["domain"]): x["status"] for x in mine(pv.preview(pgshim.connect(), P)["items"])}
check("ตัดสินใจแล้วไม่นาน → สถานะ 'interval' (เหมือนที่ generate() ข้าม)", st.get(("90813", "vitd")) == "interval", st.get(("90813", "vitd")))
n0 = count()
check("generate() ซ้ำไม่สร้างของผู้ป่วยทดสอบเพิ่ม (ตรงกับผลซ้อมที่ไม่มี 'new')", not mine(la.generate(pgshim.connect(), P)) and "new" not in st.values(), st)
wipe()
print("ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
