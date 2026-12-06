"""6 ธ.ค. 2569 — 🕵️ หมอเงา: คะแนน + รายงานประจำเดือน — PG จริง + Flask จริง · ข้อมูลสมมติ ไม่มีข้อมูลผู้ป่วยจริง"""
import io
import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
from flask import Flask  # noqa: E402

from hd_module import blueprint as bp  # noqa: E402
from hd_module import shadow_doc as sd  # noqa: E402
from hd_module import shadow_report as sr  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

HNS = ["90991", "90992", "90993"]
conn = pgshim.connect()
cur = conn.cursor()
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def wipe():
    for sql in ("DELETE FROM hd_shadow_findings WHERE hn = ANY(%s)", "DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)"):
        try:
            cur.execute(sql, (HNS,))
            conn.commit()
        except Exception:  # noqa: BLE001
            conn.rollback()


cur.execute(sd.TABLE_SQL)
conn.commit()
wipe()
sr._ready["ok"] = False
sr.ensure_columns(conn)
sr._ready["ok"] = False
sr.ensure_columns(conn)                                    # รันซ้ำได้ ไม่พัง
check("เพิ่มคอลัมน์คะแนนซ้ำได้ (idempotent)", True)
cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'hd_shadow_findings'")
cols = {r[0] for r in cur.fetchall()}
check("มีคอลัมน์ verdict / verdict_by / verdict_at", {"verdict", "verdict_by", "verdict_at"} <= cols, cols)

T = bp._thai_today()
M0 = T.replace(day=1)
MONTH = T.strftime("%Y-%m")
PREV = (M0 - timedelta(days=1))
PREV_MONTH = PREV.strftime("%Y-%m")
pid = {}
for hn in HNS:
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active) VALUES (%s,%s,TRUE) RETURNING id", (hn, "ทดสอบ " + hn))
    pid[hn] = cur.fetchone()[0]
fid = {}
SPEC = [("a", HNS[0], "k_high", "high", M0, T, "open"), ("b", HNS[0], "hb_low", "med", M0, T, "open"),
        ("c", HNS[1], "k_high", "med", M0, T, "open"), ("d", HNS[1], "missed", "low", M0, T, "open"),
        ("e", HNS[2], "phos_high", "med", PREV.replace(day=1), PREV, "resolved"),           # เดือนก่อนเท่านั้น
        ("f", HNS[2], "ktv_low", "med", PREV.replace(day=1), T, "open")]                     # คร่อม 2 เดือน
for key, hn, rule, sev, fs, ls, st in SPEC:
    cur.execute("""INSERT INTO hd_shadow_findings (patient_id, hn, rule, fingerprint, severity, text, first_seen, last_seen, status)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""", (pid[hn], hn, rule, rule + key, sev, "ประเด็นทดสอบ " + key, fs, ls, st))
    fid[key] = cur.fetchone()[0]
conn.commit()

app = Flask(__name__, template_folder=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hd_module", "templates"))
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
app.register_blueprint(bp.hd_web, url_prefix="/hd")
c = app.test_client()
with app.app_context():
    DOC = {"Authorization": "Bearer " + create_token(1, "doc1", "physician")}
    NUR = {"Authorization": "Bearer " + create_token(2, "nurse1", "nurse")}
    ADM = {"Authorization": "Bearer " + create_token(3, "admin1", "admin")}


def row(key):
    cur.execute("SELECT status, verdict, verdict_by, ack_note, ack_by FROM hd_shadow_findings WHERE id = %s", (fid[key],))
    return cur.fetchone()


def post(key, body, h):
    return c.post(f"/hd/api/v1/shadow/findings/{fid[key]}", json=body, headers=h)


# ── ของเดิมต้องเหมือนเดิม
r = post("a", {"status": "ack"}, ADM)
check("admin รับทราบได้เหมือนเดิม (ไม่ส่ง verdict)", r.status_code == 200 and row("a")[:2] == ("ack", None), row("a"))
r = post("a", {"status": "open"}, DOC)
check("ยกเลิกรับทราบได้เหมือนเดิม", r.status_code == 200 and row("a")[0] == "open")
r = c.post(f"/hd/api/v1/shadow/findings/{fid['a']}", json={}, headers=DOC)
check("body ว่าง = รับทราบ (ค่าเริ่มเดิม)", r.status_code == 200 and row("a")[0] == "ack")
post("a", {"status": "open"}, DOC)

# ── คะแนน: แพทย์เท่านั้น
r = post("a", {"status": "ack", "verdict": "known"}, ADM)
check("admin (แพทย์เจ้าของระบบ) รับทราบ + ให้คะแนนได้", r.status_code == 200 and row("a")[:3] == ("ack", "known", "admin1"), (r.status_code, row("a")))
post("a", {"verdict": ""}, ADM)
post("a", {"status": "open"}, ADM)
r = post("a", {"status": "ack", "verdict": "useful"}, NUR)
check("พยาบาล รับทราบ/ให้คะแนนไม่ได้ และสถานะไม่เปลี่ยน", r.status_code == 403 and row("a")[:2] == ("open", None), (r.status_code, row("a")))
r = post("a", {"verdict": "useful"}, NUR)
check("พยาบาลให้คะแนนไม่ได้ (403)", r.status_code == 403 and row("a")[1] is None, r.status_code)
r = post("a", {"status": "ack", "verdict": "useful"}, DOC)
check("แพทย์ รับทราบ + ให้คะแนน ในครั้งเดียว", r.status_code == 200 and row("a")[:3] == ("ack", "useful", "doc1"), row("a"))
r = post("b", {"status": "ack"}, DOC)
r = post("b", {"verdict": "known"}, DOC)
check("ให้คะแนนอย่างเดียว ไม่เปลี่ยนสถานะ", r.status_code == 200 and row("b")[:2] == ("ack", "known"), row("b"))
r = post("c", {"status": "dismissed", "note": "ปิดเพราะซ้ำ"}, DOC)
r = post("c", {"verdict": "wrong", "note": "ผลเลือดเก่า"}, DOC)
check("ไม่ถูก + เหตุผล → เก็บเหตุผล", row("c")[:2] == ("dismissed", "wrong") and row("c")[3] == "ผลเลือดเก่า", row("c"))
r = post("c", {"verdict": "wrong"}, DOC)
check("แก้คะแนนโดยไม่ส่งเหตุผล → เหตุผลเดิมอยู่", row("c")[3] == "ผลเลือดเก่า", row("c"))
r = post("b", {"verdict": "excellent"}, DOC)
check("คะแนนผิดรูปแบบ → 400 และค่าเดิมอยู่", r.status_code == 400 and row("b")[1] == "known", r.status_code)
r = post("b", {"verdict": ""}, DOC)
check("ล้างคะแนนได้", r.status_code == 200 and row("b")[1] is None and row("b")[0] == "ack", row("b"))
post("b", {"verdict": "known"}, DOC)
r = c.post("/hd/api/v1/shadow/findings/999999999", json={"verdict": "useful"}, headers=DOC)
check("ประเด็นที่ไม่มี → 400 ไม่พัง", r.status_code == 400, r.status_code)

# ── รายการในหน้า
r = c.get("/hd/api/v1/shadow/findings?status=all", headers=DOC)
d = r.get_json()
mine = {f["id"]: f for f in d["findings"] if f["hn"] in HNS}
check("รายการ: แพทย์ can_rate=true + มี verdict + ชื่อกฎไทย", d.get("can_rate") is True and mine[fid["a"]].get("verdict") == "useful"
      and mine[fid["a"]].get("rule_th") == sr.RULE_TH["k_high"] and "verdict" not in mine[fid["d"]], mine[fid["a"]])
r = c.get("/hd/api/v1/shadow/findings?status=all", headers=NUR)
check("รายการ: พยาบาลยังดูได้ แต่ can_rate=false", r.status_code == 200 and r.get_json().get("can_rate") is False)
r = c.get("/hd/api/v1/shadow/findings?status=all", headers=ADM)
check("รายการ: admin can_rate=true (เห็นการ์ดรายงาน)", r.get_json().get("can_rate") is True)
r = c.get("/hd/api/v1/shadow/findings?status=unack", headers=DOC)
ids = {f["id"] for f in r.get_json()["findings"]}
check("หมวด 'ยังไม่ได้รับทราบ' ยังทำงานเหมือนเดิม", fid["d"] in ids and fid["a"] not in ids and fid["c"] not in ids)

# ── รายงาน: แพทย์เท่านั้น
for path in ("/hd/api/v1/shadow/report", "/hd/api/v1/shadow/report.pdf", "/hd/api/v1/shadow/report.xlsx"):
    r = c.get(path + "?month=" + MONTH, headers=NUR)
    check(f"พยาบาล เปิด {path.rsplit('/', 1)[1]} ไม่ได้ (403)", r.status_code == 403, r.status_code)
    r = c.get(path + "?month=" + MONTH, headers=ADM)
    check(f"admin เปิด {path.rsplit('/', 1)[1]} ได้ (200)", r.status_code == 200, r.status_code)
    check(f"ไม่ล็อกอิน เปิด {path.rsplit('/', 1)[1]} ไม่ได้ (401)", c.get(path + "?month=" + MONTH).status_code == 401)
r = c.get("/hd/api/v1/shadow/report?month=2026-13", headers=DOC)
check("เดือนผิดรูปแบบ → 400", r.status_code == 400, r.status_code)

with app.app_context():
    rep = sr.collect(conn, MONTH, T)
mine = [x for x in rep["rows"] if x["hn"] in HNS]
keys = {x["id"] for x in mine}
check("รายงานเดือนนี้: รวมประเด็นคร่อมเดือน ไม่รวมของเดือนก่อน", keys == {fid[k] for k in "abcdf"}, keys)
s = sr.summarize(mine, T)
check("ความแม่นยำ = (1 useful + 1 known) ÷ 3 = 67% · มีประโยชน์ 33% · ยังไม่ให้คะแนน 2",
      (s["overall"]["accuracy_pct"], s["overall"]["useful_pct"], s["unrated"]) == (67, 33, 2), s["overall"])
kh = [x for x in s["rules"] if x["rule"] == "k_high"][0]
check("กฎ K สูง: 2 ประเด็น · ถูก 1 ไม่ถูก 1 · 50% · มีเหตุผลของแพทย์", (kh["n"], kh["accuracy_pct"], kh["wrong_notes"]) == (2, 50, ["ผลเลือดเก่า"]), kh)
with app.app_context():
    prev = [x for x in sr.collect(conn, PREV_MONTH, T)["rows"] if x["hn"] in HNS]
check("รายงานเดือนก่อน: มี 2 ประเด็น (ของเดือนก่อน + คร่อมเดือน)", {x["id"] for x in prev} == {fid["e"], fid["f"]}, prev)

r = c.get("/hd/api/v1/shadow/report?month=" + MONTH, headers=DOC)
d = r.get_json()
check("API สรุป: 200 · มี summary · ไม่ส่งรายชื่อผู้ป่วยมาที่หน้าจอ", r.status_code == 200 and "summary" in d and "rows" not in d and d["month"] == MONTH, list(d))
r = c.get("/hd/api/v1/shadow/report", headers=DOC)
check("ไม่ระบุเดือน = เดือนปัจจุบัน (เวลาไทย)", r.status_code == 200 and r.get_json()["month"] == MONTH)

r = c.get("/hd/api/v1/shadow/report.pdf?month=" + MONTH, headers=DOC)
check("PDF: 200 · เป็น PDF · ชื่อไฟล์มีเดือน", r.status_code == 200 and r.data[:5] == b"%PDF-" and r.mimetype == "application/pdf"
      and MONTH in r.headers.get("Content-Disposition", ""), r.headers.get("Content-Disposition"))
from pypdf import PdfReader  # noqa: E402
txt = "".join(p.extract_text() for p in PdfReader(io.BytesIO(r.data)).pages)
check("PDF: มี HN ของผู้ป่วยในรายงาน (ตามที่แพทย์สั่ง) และไม่มีของเดือนก่อน", HNS[0] in txt and HNS[1] in txt, txt[:200])
r = c.get("/hd/api/v1/shadow/report.xlsx?month=" + MONTH, headers=DOC)
from openpyxl import load_workbook  # noqa: E402
wb = load_workbook(io.BytesIO(r.data))
vals = [[x.value for x in rw] for rw in wb["รายการประเด็น"].iter_rows(min_row=2)]
mine = [v for v in vals if v[0] in HNS]
check("Excel: 200 · 2 แผ่น · ครบ 5 ประเด็นของชุดทดสอบ · มีชื่อ + ผลประเมิน + เหตุผล", r.status_code == 200 and len(wb.sheetnames) == 2 and len(mine) == 5
      and any(v[1] == "ทดสอบ " + HNS[1] and v[10] == sr.VERDICTS["wrong"] and v[12] == "ผลเลือดเก่า" for v in mine), mine)
check("Excel: HN เก็บเป็นข้อความ (เลข 0 นำหน้าไม่หาย)", all(isinstance(v[0], str) for v in mine))
r = c.get("/hd/api/v1/shadow/report.pdf?month=2020-01", headers=DOC)
check("เดือนที่ไม่มีประเด็น: PDF ยังสร้างได้", r.status_code == 200 and r.data[:5] == b"%PDF-")

# ── ของเดิม: หมอเงารันได้ และคะแนนไม่ทำให้การติดตามเปลี่ยน
src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hd_module", "shadow_doc.py"), encoding="utf-8").read()
check("shadow_doc.py ไม่ถูกแก้ (ไม่มีคำว่า verdict)", "verdict" not in src)
cur.execute("UPDATE hd_shadow_findings SET status = 'resolved' WHERE status IN ('open','ack') AND last_seen < %s AND hn = ANY(%s)", (T + timedelta(days=1), HNS))
conn.commit()
check("หายเองแล้ว คะแนนยังอยู่ (ใช้ทำรายงานย้อนหลังได้)", row("a")[:2] == ("resolved", "useful"), row("a"))
r = c.get("/hd/shadow")
html = r.get_data(as_text=True)
check("หน้า /hd/shadow เปิดได้ + มีการ์ดรายงาน (ซ่อนไว้จนรู้ว่าเป็นแพทย์)", r.status_code == 200 and 'id="sdRepCard"' in html and "sdDownload('pdf')" in html)

wipe()
print("\nผลรวม:", "ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
