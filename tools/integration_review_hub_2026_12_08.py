"""8 ธ.ค. 2569 — หน้า 🩺 ทบทวนคุณภาพ บน PG จริง: แพทย์ทบทวนรายเดือน + รอบมีเหตุ · ตัวชี้วัดรายเดือน · บันทึกไม่ครบ"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
from hd_module import md_review as mr  # noqa: E402
from hd_module import record_completeness as rc  # noqa: E402
from hd_module import trt_kpi as tk  # noqa: E402

TH = timezone(timedelta(hours=7))
TODAY = datetime.now(TH).date()
M0 = TODAY.replace(day=1)
HNS = ["90761", "90762", "90763", "90764"]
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
        cur.execute("SELECT to_regclass('hd_md_reviews')")
        if cur.fetchone()[0]:
            cur.execute("DELETE FROM hd_md_reviews WHERE patient_id = ANY(%s)", (ids,))
        cur.execute("DELETE FROM hd_lab_results WHERE patient_id = ANY(%s)", (ids,))
        cur.execute("DELETE FROM hd_worksheet_data WHERE session_id IN (SELECT id FROM hd_sessions WHERE patient_id = ANY(%s))", (ids,))
        cur.execute("DELETE FROM hd_vital_signs WHERE session_id IN (SELECT id FROM hd_sessions WHERE patient_id = ANY(%s))", (ids,))
        cur.execute("DELETE FROM hd_sessions WHERE patient_id = ANY(%s)", (ids,))
        cur.execute("DELETE FROM hd_patient_mapping WHERE id = ANY(%s)", (ids,))
    conn.commit()


def patient(hn, esa=None):
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active, dry_weight, esa_drug) VALUES (%s,%s,TRUE,60,%s) RETURNING id",
                (hn, "ทดสอบ " + hn, esa))
    return cur.fetchone()[0]


def session(pid, bed, full=True, ws=None, sbps=(), esa_given=None, status="completed"):
    cur.execute("""INSERT INTO hd_sessions (patient_id, bed_number, session_date, pre_weight, post_weight, uf_goal, actual_uf, status, esa_given)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                (pid, bed, TODAY, 62 if full else None, 60 if full else None, 2 if full else None, 2 if full else None, status, esa_given))
    sid = cur.fetchone()[0]
    if ws is not None:
        cols = ["session_id"] + list(ws)
        cur.execute(f"INSERT INTO hd_worksheet_data ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})", [sid] + [True] * len(ws))
    for i, (phase, v) in enumerate(sbps):
        cur.execute("INSERT INTO hd_vital_signs (session_id, phase, recorded_at, sbp) VALUES (%s,%s,%s,%s)",
                    (sid, phase, datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=10 * i), v))
    return sid


def snapshot():
    cur.execute("""SELECT (SELECT COUNT(*) FROM hd_sessions), (SELECT COUNT(*) FROM hd_patient_mapping),
                          (SELECT COALESCE(SUM(dry_weight),0) FROM hd_patient_mapping), (SELECT COUNT(*) FROM hd_lab_results),
                          (SELECT COUNT(*) FROM hd_worksheet_data), (SELECT COUNT(*) FROM hd_vital_signs)""")
    r = tuple(cur.fetchone())
    conn.commit()
    return r


wipe()
p1, p2, p3, p4 = patient("90761", "Epoetin"), patient("90762", "Epoetin"), patient("90763"), patient("90764")
s1 = session(p1, 1, ws=["comp_hypotension", "comp_muscle_cramp"], sbps=[("pre", 140), ("intra", 85), ("post", 120)], esa_given=True)
s2 = session(p2, 2, ws=["comp_no_complication"], sbps=[("pre", 150), ("intra", 130), ("post", 140)])           # ESA ยังไม่บันทึก
s3 = session(p3, 3, ws=[], sbps=[("pre", 130), ("intra", 80), ("intra", 110)])                                   # SBP ต่ำแต่ไม่ได้ติ๊ก · ไม่มี post BP
s4 = session(p4, 4, full=False)                                                                                  # ไม่มีอะไรเลย
cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, hemoglobin, calcium, phosphate, albumin, ferritin, tsat, kt_v) VALUES (%s,%s,9.0,9.0,6.5,3.0,50,15,1.0)", (p1, TODAY))
cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, hemoglobin, calcium, phosphate, albumin, ferritin, tsat, kt_v) VALUES (%s,%s,11.0,9.0,4.5,4.0,300,30,1.4)", (p2, TODAY))
cur.execute("INSERT INTO hd_lab_results (patient_id, lab_date, hemoglobin) VALUES (%s,%s,8.0)", (p3, TODAY))      # ไม่ได้ ESA → ไม่นับใน Hb
conn.commit()
MINE = {"90761", "90762", "90763", "90764"}

# ── ข้อ 1 + 4 ──
before = snapshot()
b = mr.board(pgshim.connect(), M0)
mine = {p["hn"]: p for p in b["patients"] if p["hn"] in MINE}
check("กระดานทบทวน: เห็นผู้ป่วยทดสอบครบ ยังไม่มีใครทบทวน", len(mine) == 4 and all(p["review"] is None for p in mine.values()))
e1, e2, e3 = mine["90761"]["events"], mine["90762"]["events"], mine["90763"]["events"]
check("รอบมีเหตุ: พยาบาลติ๊ก 2 ข้อ → มีเหตุ 1 รอบ นับแยกข้อ และไม่นับ SBP ซ้ำกับความดันตก",
      e1["eventful"] == 1 and e1["counts"] == {"ความดันตก": 1, "ตะคริว": 1}, e1)
check("รอบที่ติ๊ก \"ไม่มีภาวะแทรกซ้อน\" ไม่นับเป็นมีเหตุ", e2["sessions"] == 1 and e2["eventful"] == 0, e2)
check("SBP ต่ำสุด < 90 แต่ไม่ได้ติ๊ก → มีเหตุ พร้อมบอกว่าไม่ได้ติ๊ก", e3["eventful"] == 1 and "SBP ต่ำสุด < 90 (ไม่ได้ติ๊ก)" in e3["counts"], e3)
check("ลิงก์รอบมีเหตุชี้ไปรอบที่ถูกต้อง", e1["list"][0]["session_id"] == s1)
check("กระดาน = อ่านอย่างเดียว (ข้อมูลไม่เปลี่ยน ไม่สร้างตาราง)", snapshot() == before)
clean, err = mr.validate({"items": {k: "ok" for k in mr.ITEM_KEYS}})
r1 = mr.save(pgshim.connect(), "90761", M0, clean, "dr")
items = {k: "ok" for k in mr.ITEM_KEYS}
items["dw"] = "x"
clean2, err2 = mr.validate({"items": items, "dw_dir": "low", "note": "ลองเพิ่ม DW"})
r2 = mr.save(pgshim.connect(), "90761", M0, clean2, "dr")
cur.execute("SELECT id, hidden, hidden_by, dw_dir FROM hd_md_reviews WHERE patient_id = %s ORDER BY id", (p1,))
rows = [tuple(x) for x in cur.fetchall()]
conn.commit()
check("บันทึกซ้ำ = ซ่อนแถวเดิม + แถวใหม่ (ไม่ลบ)", rows == [(r1, True, "dr", None), (r2, False, None, "low")], rows)
b = mr.board(pgshim.connect(), M0)
m1 = [p for p in b["patients"] if p["hn"] == "90761"][0]["review"]
check("กระดานแสดงบันทึกล่าสุดเท่านั้น", m1 and m1["dw_dir"] == "low" and m1["all_ok"] is False and m1["note"] == "ลองเพิ่ม DW", m1)
check("บันทึกทบทวนไม่แตะ DW / รอบฟอก / แล็บ", snapshot() == before)
check("ผู้ป่วยที่ไม่มี = ไม่บันทึก", mr.save(pgshim.connect(), "9076X", M0, clean, "dr") is None)

# ── ข้อ 2 ──
before = snapshot()
rep = tk.report(pgshim.connect(), TODAY.year, today=TODAY)
check("ตัวชี้วัด = อ่านอย่างเดียว", snapshot() == before)
i = TODAY.month - 1
ind = {x["key"]: x for x in rep["indicators"]}
check("เดือนอนาคตว่าง · ตัวที่ระบบไม่มีข้อมูลว่างทั้งปี (ไม่เติม 0)",
      all(c is None for c in ind["p_ecg"]["cells"]) and all(c is None for c in ind["o_admit"]["cells"])
      and all(ind["q_ktv"]["cells"][j] is None for j in range(i + 1, 12)))
check("เป้าหมายไม่ถูกตั้งแทนแพทย์", all(x["target"] is None for x in rep["indicators"]) and rep["cutoffs_confirmed"] is False)
rep_base = rep

wipe_ids = [p1, p2, p3, p4]
only = set(wipe_ids)
cells = tk.month_cells(tk.cutoffs(), only, {p1, p2}, {}, M0, tk._add_months(M0, 1))
check("ไม่มีแล็บ → ตัวชี้วัดคุณภาพว่าง ไม่ใช่ 0", cells["q_ktv"] is None and cells["p_routine"]["num"] == 0)
cols = tk.LAB_FIELDS + tk.TXT_FIELDS
cur.execute(f"SELECT patient_id, lab_date, {', '.join(cols)} FROM hd_labs WHERE patient_id = ANY(%s) ORDER BY lab_date", (wipe_ids,))
labs = {}
for r in cur.fetchall():
    labs.setdefault(r[0], []).append((r[1], dict(zip(cols, r[2:]))))
conn.commit()
cells = tk.month_cells(tk.cutoffs(), only, {p1, p2}, labs, M0, tk._add_months(M0, 1))
check("Hb ต่ำ นับเฉพาะผู้ป่วยที่ได้ ESA (1 จาก 2 — คนที่ไม่ได้ ESA ไม่อยู่ในตัวหาร)", cells["q_hb_low"] == {"num": 1, "den": 2, "pct": 50.0}, cells["q_hb_low"])
check("P สูง / Albumin ต่ำ / Kt/V ต่ำ: 1 จาก 2 ที่มีผล", all(cells[x] == {"num": 1, "den": 2, "pct": 50.0} for x in ("q_phos", "q_albumin", "q_ktv")), cells)
check("ตรวจแล็บประจำครบ 2 จาก 4 · ตรวจเหล็กครบ 2 จาก 4", cells["p_routine"]["num"] == 2 and cells["p_iron"]["num"] == 2 and cells["p_routine"]["den"] == 4, cells)
hyp, md = ind["o_hypotension"]["cells"][i], ind["p_md"]["cells"][i]
check("ความดันตก: ตัวหารคือรอบที่มี Work Sheet (ไม่รวมรอบที่ไม่ได้กรอก)", hyp and hyp["num"] >= 1 and hyp["den"] < rep["counts"][i]["sessions"] + 1, hyp)
check("แพทย์ทบทวนในเดือน: นับจากบันทึกที่ไม่ถูกซ่อน", md and md["num"] >= 1, md)
rep2 = tk.report(pgshim.connect(), TODAY.year, "phos_high=7, bogus=1, hb_low=abc", "q_phos=20, zz=5", today=TODAY)
i2 = {x["key"]: x for x in rep2["indicators"]}
check("เกณฑ์/เป้าที่แพทย์ตั้ง ใช้ได้ · ค่าที่อ่านไม่ได้ถูกข้าม", rep2["cutoffs"]["phos_high"] == 7 and rep2["cutoffs"]["hb_low"] == 10
      and i2["q_phos"]["target"] == 20 and "7" in i2["q_phos"]["label"] and rep2["cutoffs_confirmed"] is True)
check("ปรับเกณฑ์ P เป็น 7 → จำนวนที่เกินไม่เพิ่ม", i2["q_phos"]["cells"][i]["num"] <= rep_base["indicators"][[x["key"] for x in rep_base["indicators"]].index("q_phos")]["cells"][i]["num"])

# ── ข้อ 6 ──
before = snapshot()
sc = rc.scan(pgshim.connect(), 7, today=TODAY)
check("ตรวจบันทึกไม่ครบ = อ่านอย่างเดียว", snapshot() == before)
it = {x["hn"]: x for x in sc["items"] if x["hn"] in MINE}
check("รอบที่ครบทุกอย่างไม่อยู่ในรายการ", "90761" not in it, it.get("90761"))
check("ผู้ป่วยมียา ESA แต่ยังไม่บันทึก → ขาด ESA อย่างเดียว", it.get("90762", {}).get("missing") == ["esa"], it.get("90762"))
check("Work Sheet มีแต่ไม่ได้ติ๊กช่องภาวะแทรกซ้อน + ไม่มี BP หลังฟอก", it.get("90763", {}).get("missing") == ["post_bp", "complication"], it.get("90763"))
check("รอบที่ไม่มีอะไรเลย: ขาดครบ และไม่ซ้ำ worksheet/complication",
      it.get("90764", {}).get("missing") == ["pre_weight", "post_weight", "uf_goal", "actual_uf", "pre_bp", "post_bp", "worksheet"], it.get("90764"))
check("ยอดรวมตรงกับรายการ", sc["incomplete"] == len(sc["items"]) and sum(d["sessions"] for d in sc["by_day"].values()) == sc["sessions"])
cur.execute("UPDATE hd_sessions SET status = 'scheduled' WHERE id = %s", (s4,))
conn.commit()
sc = rc.scan(pgshim.connect(), 7, today=TODAY)
check("รอบที่ยังไม่ฟอก ไม่ถูกนับว่าบันทึกไม่ครบ", "90764" not in {x["hn"] for x in sc["items"]})
cur.execute("UPDATE hd_worksheet_data SET bp_discharge_sbp = 120 WHERE session_id = %s", (s3,))
conn.commit()
sc = rc.scan(pgshim.connect(), 7, today=TODAY)
it = {x["hn"]: x for x in sc["items"] if x["hn"] in MINE}
check("BP ตอนจำหน่ายใน Work Sheet นับเป็น BP หลังฟอก", it.get("90763", {}).get("missing") == ["complication"], it.get("90763"))
wipe()
print("ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
