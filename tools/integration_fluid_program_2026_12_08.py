"""8 ธ.ค. 2569 — ชุดน้ำ/DW บน PG จริง: วิเคราะห์สาเหตุ (อ่านอย่างเดียว) + เตือนช่วงเว้น 2 วัน (ดูตัวอย่าง/ส่งจริง/กันซ้ำ/PDPA)"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
from hd_module import after_hd as ah  # noqa: E402
from hd_module import fluid_audit as fa  # noqa: E402
from hd_module import long_gap as lg  # noqa: E402
from hd_module.patient_summary import DAY_LETTER  # noqa: E402

TH = timezone(timedelta(hours=7))
TODAY = datetime.now(TH).date()
HNS = ["90781", "90782", "90783", "90784", "90785", "90786", "90787", "90788"]
conn = pgshim.connect()
cur = conn.cursor()
for q in ah.SQL:
    cur.execute(q)
conn.commit()
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def wipe():
    cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = ANY(%s)", (HNS,))
    ids = [r[0] for r in cur.fetchall()]
    if ids:
        cur.execute("SELECT to_regclass('hd_long_gap_sends')")
        if cur.fetchone()[0]:
            cur.execute("DELETE FROM hd_long_gap_sends WHERE patient_id = ANY(%s)", (ids,))
        cur.execute("DELETE FROM hd_fluid_budgets WHERE patient_id = ANY(%s)", (ids,))
        cur.execute("DELETE FROM hd_worksheet_data WHERE session_id IN (SELECT id FROM hd_sessions WHERE patient_id = ANY(%s))", (ids,))
        cur.execute("DELETE FROM hd_fluid_assessments WHERE patient_id = ANY(%s)", (ids,))
        cur.execute("DELETE FROM hd_vital_signs WHERE session_id IN (SELECT id FROM hd_sessions WHERE patient_id = ANY(%s))", (ids,))
        cur.execute("DELETE FROM hd_sessions WHERE patient_id = ANY(%s)", (ids,))
        cur.execute("DELETE FROM hd_patient_mapping WHERE id = ANY(%s)", (ids,))
    conn.commit()


def patient(hn, dw, sched=None):
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active, dry_weight, schedule_days) VALUES (%s,%s,TRUE,%s,%s) RETURNING id",
                (hn, "ทดสอบ " + hn, dw, sched))
    return cur.fetchone()[0]


def session(pid, days_ago, pre, post, goal, bed, sbps=(), note=None, status="completed", ws=None, actual=None):
    cur.execute("""INSERT INTO hd_sessions (patient_id, bed_number, session_date, pre_weight, post_weight, uf_goal, actual_uf, status, notes)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""", (pid, bed, TODAY - timedelta(days=days_ago), pre, post, goal, actual, status, note))
    sid = cur.fetchone()[0]
    if ws is not None:
        cols = ["session_id"] + list(ws)
        cur.execute(f"INSERT INTO hd_worksheet_data ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})", [sid] + [True] * len(ws))
    for i, v in enumerate(sbps):
        cur.execute("INSERT INTO hd_vital_signs (session_id, phase, recorded_at, sbp) VALUES (%s,%s,%s,%s)",
                    (sid, "pre" if i == 0 else "intra", datetime.utcnow() - timedelta(days=days_ago, minutes=-10 * i), v))
    return sid


def snapshot():
    cur.execute("SELECT (SELECT COUNT(*) FROM hd_sessions), (SELECT COUNT(*) FROM hd_patient_mapping), (SELECT COALESCE(SUM(dry_weight),0) FROM hd_patient_mapping), (SELECT COUNT(*) FROM hd_fluid_budgets)")
    r = tuple(cur.fetchone())
    conn.commit()
    return r


wipe()
# ── วิเคราะห์สาเหตุ ──
p1 = patient("90781", 50)            # น้ำหนักขึ้นสูง
for i, d in enumerate([20, 18, 15, 13, 11, 8, 6, 4]):
    session(p1, d, 53.6, 50.1, 3500, 1, (150, 140, 135))
p2 = patient("90782", 50)            # DW อาจต่ำไป: ขึ้นน้อยแต่ SBP ต่ำสุด < 90 + พยาบาลติ๊กความดันตก 3 รอบ (2 แหล่ง = น่าจะใช่)
for i, d in enumerate([19, 17, 14, 12, 10]):
    session(p2, d, 51.5, 50.0, 1500, 2, (140, 120, 85), ws=(["comp_hypotension", "nm_trendelenburg"] if i < 3 else []))
p6 = patient("90786", 50)            # ความดันลดจาก 155 เหลือ 120 ทุกครั้ง (เกณฑ์เดิม "ตก ≥ 30" นับเป็นความดันตก) → ต้องไม่เข้ากลุ่ม
for d in [19, 17, 14, 12, 10]:
    session(p6, d, 51.5, 50.0, 1500, 6, (155, 130, 120), ws=[])
p7 = patient("90787", 50)            # น้ำเกิน: พยาบาลติ๊กบวม + BCM น้ำเกินมาก (2 แหล่ง)
for d in [19, 17, 14, 12, 10]:
    session(p7, d, 51.5, 50.0, 1500, 7, (140, 135, 130), ws=["assess_edema"])
cur.execute("INSERT INTO hd_fluid_assessments (patient_id, hn, assessed_at, oh_pre_l, rel_oh_pct, weight_kg) VALUES (%s,'90787',%s,3.4,18.0,52.0)", (p7, TODAY - timedelta(days=30)))
p8 = patient("90788", 50)            # ข้อมูลขัดกัน: ติ๊กทั้งความดันตกและบวม
for d in [19, 17, 14, 12, 10]:
    session(p8, d, 51.5, 50.0, 1500, 8, (140, 135, 130), ws=["comp_hypotension", "assess_edema"])
p3 = patient("90783", 50)            # น้ำค้างสะสม
for d in [19, 17, 14, 12, 10]:
    session(p3, d, 52.5, 51.0, 1500, 3, (150, 145, 140))
p4 = patient("90784", 50)            # ปกติ + รอบเก่านอกช่วง + รอบยกเลิก (ต้องไม่นับ)
for d in [19, 17, 14]:
    session(p4, d, 51.5, 50.0, 1500, 4, (130, 128, 126))
session(p4, 60, 58.0, 50.0, 8000, 4)
session(p4, 12, 58.0, None, 8000, 4, status="cancelled")
conn.commit()

before = snapshot()
out = fa.audit(pgshim.connect(), 21)
after = snapshot()
mine = {c["hn"]: c for c in out["patients"] if c["hn"] in HNS}
check("วิเคราะห์แล้วฐานข้อมูลไม่เปลี่ยน", before == after and out.get("read_only") is True, (before, after))
check("กลุ่ม: น้ำหนักขึ้นสูง", mine["90781"]["primary"] == "gain" and mine["90781"]["idwg_kg"] == 3.5 and mine["90781"]["over_ceiling"] == 8,
      {k: mine["90781"].get(k) for k in ("groups", "idwg_kg", "over_ceiling", "n")})
check("รอบแรกในช่วงใช้น้ำหนักหลังฟอกของรอบก่อนหน้า (ไม่มี = ไม่นับ) และรอบทั้งหมดในช่วงถูกนับ", mine["90781"]["n"] == 8)
check("กลุ่ม: DW อาจต่ำไป ระดับ 'น่าจะใช่' จาก 2 แหล่ง (ช่องติ๊ก Work Sheet + SBP ต่ำสุด < 90)", mine["90782"]["groups"] == ["dw_low"]
      and mine["90782"]["levels"] == {"dw_low": "likely"} and mine["90782"]["idh_nurse"] == 3 and mine["90782"]["idh_sbp"] == 5
      and mine["90782"]["sources_low"] == ["bp", "nurse"], (mine["90782"]["groups"], mine["90782"]["levels"], mine["90782"]["sources_low"]))
check("ความดันลดจาก 155 เหลือ 120 ไม่ถูกนับเป็นความดันตกแล้ว", mine["90786"]["groups"] == ["ok"] and mine["90786"]["evidence_low"] == [], mine["90786"]["groups"])
check("น้ำเกิน: ช่องติ๊กบวม + ผล BCM = 2 แหล่ง", mine["90787"]["levels"] == {"dw_high": "likely"} and mine["90787"]["sources_high"] == ["bcm", "nurse"],
      (mine["90787"]["groups"], mine["90787"]["sources_high"]))
check("ข้อมูลขัดกัน: ระบบไม่สรุปให้", mine["90788"]["groups"] == ["conflict"], mine["90788"]["groups"])
k = out["kpi"]["total"]
check("ตัวชี้วัดความดันตก 2 ค่า + จำนวนรอบที่ไม่ตรงกัน", k["idh_nurse_pct"] is not None and k["idh_sbp_pct"] is not None and k["sbp_low_not_ticked"] >= 2
      and k["ticked_sbp_not_low"] >= 5, {x: k[x] for x in ("idh_nurse_pct", "idh_sbp_pct", "sbp_low_not_ticked", "ticked_sbp_not_low", "n_both")})
check("นับระดับตามกลุ่ม", out["levels"].get("dw_low", {}).get("likely", 0) >= 1 and out["levels"].get("dw_high", {}).get("likely", 0) >= 1, out["levels"])
check("กลุ่ม: น้ำค้างสะสม + แผนกี่รอบ (น้ำหนักแหล่งเดียว = น้ำเกินระดับควรสังเกต)", "carry" in mine["90783"]["groups"]
      and mine["90783"]["levels"] == {"dw_high": "watch"} and mine["90783"]["post_minus_dw"] == 1.0
      and any("รอบ" in t for t in mine["90783"]["suggestions"]), mine["90783"]["groups"])
check("ปกติ: ไม่นับรอบเก่านอกช่วงและรอบที่ยกเลิก", mine["90784"]["groups"] == ["ok"] and mine["90784"]["n"] == 3, (mine["90784"]["groups"], mine["90784"]["n"]))
check("ตัวชี้วัดรวมมีครบและแยกรายสัปดาห์", all(out["kpi"]["total"].get(k) is not None for k in ("over_ceiling_pct", "idwg_pct_mean", "idh_sbp_pct", "reached_dw_pct"))
      and len(out["kpi"]["weeks"]) >= 2, out["kpi"]["total"])
check("จำนวนตามกลุ่มตรงกับรายการ", all(out["groups"][g] == sum(1 for c in out["patients"] if g in c["groups"]) for g in out["groups"]))
check("ช่วงวันถูกจำกัด 7–120", fa.audit(pgshim.connect(), 1)["days"] == 7 and fa.audit(pgshim.connect(), 9999)["days"] == 120)
check("ข้อความสรุปสำหรับผู้ป่วยไม่มี HN", "90781" not in fa.patient_note(mine["90781"]) and fa.patient_note(mine["90781"]) != "")

# ── เตือนช่วงเว้น 2 วัน ──
far = DAY_LETTER[(TODAY + timedelta(days=3)).weekday()]          # รอบถัดไปอีก 3 วัน = ช่วงเว้น 2 วัน
near = DAY_LETTER[(TODAY + timedelta(days=1)).weekday()]
p5 = patient("90785", 60, far)
session(p5, 0, 62.0, 60.0, 2000, 5)
cur.execute("UPDATE hd_patient_mapping SET schedule_days = %s WHERE id = %s", (far, p1))      # มีรอบวันนี้ แต่ยังไม่มีงบที่เห็นชอบ
session(p1, 0, 53.5, 50.0, 3500, 1)
cur.execute("UPDATE hd_patient_mapping SET schedule_days = %s WHERE id = %s", (near, p2))     # มีงบ แต่รอบถัดไปพรุ่งนี้
session(p2, 0, 51.5, 50.0, 1500, 2)
cur.execute("UPDATE hd_patient_mapping SET schedule_days = %s WHERE id = %s", (far, p3))      # มีงบ + เว้นยาว แต่ไม่ได้ผูก LINE
session(p3, 0, 52.5, 51.0, 1500, 3)
cur.execute("UPDATE hd_patient_mapping SET schedule_days = %s WHERE id = %s", (far, p4))      # มีงบ + เว้นยาว แต่ถอนความยินยอม
session(p4, 0, 51.5, 50.0, 1500, 4)
for pid, kg in ((p5, 2.0), (p2, 1.8), (p3, 1.9), (p4, 1.7)):
    cur.execute("INSERT INTO hd_fluid_budgets (patient_id, proposed_kg, basis, approved_kg, approved_by, approved_at, source) VALUES (%s,%s,'personal',%s,'t',NOW(),'personal')", (pid, kg, kg))
conn.commit()
sent = []
IN_WIN = datetime(TODAY.year, TODAY.month, TODAY.day, 11, 0)       # 18:00 น. ไทย
OUT_WIN = datetime(TODAY.year, TODAY.month, TODAY.day, 3, 0)       # 10:00 น. ไทย


def push(lid, text):
    sent.append((lid, text))
    return True


def line_id(hn):
    return {"90785": "U5", "90784": "U4", "90782": "U2", "90781": "U1"}.get(hn, "")


def consent(hn):
    return hn != "90784"


cur.execute("DROP TABLE IF EXISTS hd_long_gap_sends")
conn.commit()
r = lg.run(pgshim.connect(), push, line_id, consent, now_utc=OUT_WIN, dry_run=True)
cur.execute("SELECT to_regclass('hd_long_gap_sends')")
check("ดูตัวอย่าง: ไม่สร้างตาราง ไม่ส่ง และนับถูก (เข้าเงื่อนไข 3 · ส่งได้ 1 · ไม่ผูก LINE 1 · ไม่ยินยอม 1)",
      cur.fetchone()[0] is None and not sent and (r["due"], r["sent"], r["no_line"], r["blocked"]) == (3, 1, 1, 1), r)
conn.commit()
r = lg.run(pgshim.connect(), push, line_id, consent, now_utc=OUT_WIN)
check("นอกช่วง 17:00–20:00 ไม่ส่ง", not sent and r["window"] is False, r)
r = lg.run(pgshim.connect(), push, line_id, consent, now_utc=IN_WIN)
check("ในช่วงเวลา: ส่ง 1 คน (เฉพาะคนที่แพทย์เห็นชอบงบ + เว้นยาว + ผูก LINE + ยินยอม)", len(sent) == 1 and sent[0][0] == "U5" and r["sent"] == 1 and r["no_line"] == 1 and r["blocked"] == 1, (r, [s[0] for s in sent]))
check("ข้อความมีงบของผู้ป่วยและไม่มี HN", sent and "ไม่เกิน 2 กก." in sent[0][1] and "เว้นฟอก 2 วัน" in sent[0][1] and "90785" not in sent[0][1], sent[0][1] if sent else "")
r2 = lg.run(pgshim.connect(), push, line_id, consent, now_utc=IN_WIN)
check("รันซ้ำไม่ส่งซ้ำ", len(sent) == 1 and r2["sent"] == 0 and r2["already"] == 3, r2)
cur.execute("SELECT hn, send_status FROM hd_long_gap_sends WHERE patient_id = ANY(%s) ORDER BY hn", ([p3, p4, p5],))
check("บันทึกสถานะรายคน", [tuple(x) for x in cur.fetchall()] == [("90783", "no_line"), ("90784", "blocked"), ("90785", "sent")])
conn.commit()


def bad_push(lid, text):
    raise RuntimeError("x")


cur.execute("DELETE FROM hd_long_gap_sends WHERE patient_id = %s", (p5,))
conn.commit()
r3 = lg.run(pgshim.connect(), bad_push, line_id, consent, now_utc=IN_WIN)
r4 = lg.run(pgshim.connect(), push, line_id, consent, now_utc=IN_WIN)
check("ส่งล้ม = บันทึก failed และไม่ลองซ้ำ", r3["failed"] == 1 and r4["sent"] == 0 and len(sent) == 1, (r3, r4))
wipe()
print("ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
