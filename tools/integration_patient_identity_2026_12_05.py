"""5 ธ.ค. 2569 — 🪪 เลขบัตร + สิทธิ์การรักษา — PG จริง + Flask จริง · เลขสมมติ"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
from flask import Flask  # noqa: E402

from hd_module import blueprint as bp  # noqa: E402
from hd_module import patient_identity as pi  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

A, B = "90981", "90982"
GOOD, GOOD2 = "1101700230708", "3101700230701"
assert pi.valid_thai_id(GOOD)
t = sum(int(GOOD2[i]) * (13 - i) for i in range(12))
GOOD2 = GOOD2[:12] + str((11 - t % 11) % 10)
conn = pgshim.connect()
cur = conn.cursor()
for s in pi.SQL:
    cur.execute(s)
conn.commit()


def wipe():
    cur.execute("DELETE FROM hd_patient_identity WHERE hn = ANY(%s)", ([A, B],))
    cur.execute("DELETE FROM hd_audit_logs WHERE action LIKE 'patient.identity%%'")
    cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", ([A, B],))
    conn.commit()


wipe()
for hn in (A, B):
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active) VALUES (%s,%s,TRUE)", (hn, "ทดสอบ " + hn))
cur.execute("SELECT md5(string_agg(hn || COALESCE(patient_name,'') || COALESCE(updated_at::text,''), '|' ORDER BY hn)) FROM hd_patient_mapping")
map_before = cur.fetchone()[0]
conn.commit()

SET = {}
bp.get_setting_value = lambda k, d="": SET.get(k, d)
sent = []
app = Flask(__name__)
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
app.config["LINE_PUSH_FN"] = lambda to, msg: sent.append(msg) or True
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


c = app.test_client()
with app.app_context():
    N = {"Authorization": "Bearer " + create_token(2, "nurse1", "nurse")}
    P = {"Authorization": "Bearer " + create_token(1, "doc1", "physician")}
    AUD = {"Authorization": "Bearer " + create_token(3, "aud1", "auditor")}
R = "/hd/api/v1/patients/"

# ── สวิตช์ปิด ──
r = c.get(R + "identity", headers=N)
check("ปิด: รายการ = {on:false} (หน้าทะเบียนเหมือนเดิม)", r.status_code == 200 and r.get_json() == {"on": False}, r.get_json())
check("ปิด: บันทึก/ดูเลขเต็ม → 404", c.post(R + f"hn/{A}/identity", headers=N, json={"scheme": "uc"}).status_code == 404
      and c.get(R + f"hn/{A}/identity/full", headers=P).status_code == 404)
cur.execute("SELECT COUNT(*) FROM hd_patient_identity WHERE hn = ANY(%s)", ([A, B],))
check("ปิด: ไม่มีแถวใหม่", cur.fetchone()[0] == 0)
conn.commit()
before = c.get("/hd/api/v1/patients/with-lab-summary", headers=N)

# ── เปิด ──
SET[pi.SWITCH] = "on"
check("auditor / ไม่ล็อกอิน → เข้าไม่ได้", c.get(R + "identity", headers=AUD).status_code == 403 and c.get(R + "identity").status_code == 401)
r = c.post(R + f"hn/{A}/identity", headers=N, json={"scheme": "sso", "scheme_note": "รพ.ทดสอบ", "national_id": "1-1017-00230-70-8", "id_type": "thai"})
check("พยาบาลบันทึกสิทธิ์ + เลขบัตร", r.status_code == 200 and r.get_json() == {"ok": True}, r.get_json())
check("เลขตรวจสอบผิด → 400 ไม่บันทึก", c.post(R + f"hn/{B}/identity", headers=N, json={"national_id": GOOD[:-1] + "9"}).status_code == 400)
check("สิทธิ์ผิด → 400 · HN ไม่มี → 404", c.post(R + f"hn/{B}/identity", headers=N, json={"scheme": "zzz"}).status_code == 400
      and c.post(R + "hn/nope/identity", headers=N, json={"scheme": "uc"}).status_code == 404)
assert c.post(R + f"hn/{B}/identity", headers=N, json={"scheme": "cash"}).status_code == 200
d = c.get(R + "identity", headers=N).get_json()
a, b = d["rows"].get(A, {}), d["rows"].get(B, {})
check("รายการ: A มีสิทธิ์ + เลขปิดหลัก", a.get("scheme") == "sso" and a.get("scheme_label") == "ประกันสังคม" and a.get("id_masked") == "•" * 9 + "0708" and a.get("has_id") is True, a)
check("รายการ: ไม่มีเลขเต็มที่ใดเลย", GOOD not in c.get(R + "identity", headers=N).get_data(as_text=True) and GOOD not in c.get(R + "identity", headers=P).get_data(as_text=True))
check("B: จ่ายสด ไม่มีเลขบัตร", b.get("scheme") == "cash" and b.get("has_id") is False and b.get("id_masked") == "")
check("พยาบาลดูเลขเต็มไม่ได้ (403)", c.get(R + f"hn/{A}/identity/full", headers=N).status_code == 403)
r = c.get(R + f"hn/{A}/identity/full", headers=P)
check("แพทย์ดูเลขเต็มได้ + ห้าม cache", r.status_code == 200 and r.get_json() == {"national_id": GOOD, "id_type": "thai"} and r.headers.get("Cache-Control") == "no-store", r.get_json())
assert c.post(R + f"hn/{A}/identity", headers=N, json={"scheme": "uc", "scheme_note": ""}).status_code == 200
a2 = c.get(R + "identity", headers=N).get_json()["rows"][A]
check("แก้สิทธิ์อย่างเดียว: เลขบัตรเดิมไม่หาย", a2["scheme"] == "uc" and a2["scheme_note"] is None and a2["id_masked"].endswith("0708"), a2)
assert c.post(R + f"hn/{A}/identity", headers=P, json={"national_id": GOOD2, "id_type": "thai"}).status_code == 200
check("แก้เลขบัตร: สิทธิ์เดิมไม่หาย", c.get(R + "identity", headers=N).get_json()["rows"][A]["scheme"] == "uc"
      and c.get(R + f"hn/{A}/identity/full", headers=P).get_json()["national_id"] == GOOD2)
assert c.post(R + f"hn/{B}/identity", headers=N, json={"national_id": "mc123456", "id_type": "other"}).status_code == 200
check("เอกสารอื่น (หนังสือเดินทาง) บันทึกได้", c.get(R + "identity", headers=N).get_json()["rows"][B]["id_type"] == "other")

# ── เลขบัตรไม่หลุดไปที่อื่น ──
# audit ถูกเขียนลงฐานข้อมูลแบบเบื้องหลัง (ไม่รอ) → ตรวจจากรายการในหน่วยความจำ ซึ่งเป็นข้อมูลชุดเดียวกัน
from hd_module import audit as _audit  # noqa: E402

aud = [(e["action"], (e.get("new_values") or "") + (e.get("old_values") or "")) for e in _audit._audit_store if e["action"].startswith("patient.identity")]
check("audit: มีบันทึกการบันทึก + การดูเลขเต็ม", sum(1 for x in aud if x[0] == "patient.identity_save") == 5 and sum(1 for x in aud if x[0] == "patient.identity_view_full") == 2, [x[0] for x in aud])
check("audit: ไม่มีเลขบัตรในบันทึก", not any(GOOD in x[1] or GOOD2 in x[1] or "MC123456" in x[1] for x in aud))
after = c.get("/hd/api/v1/patients/with-lab-summary", headers=N)
txt = after.get_data(as_text=True)
check("รายชื่อผู้ป่วยเดิม (API เดิม): ไม่มีเลขบัตร/สิทธิ์ปนมา และรูปแบบเท่าเดิม", after.status_code == before.status_code and GOOD2 not in txt and "national_id" not in txt
      and (not after.get_json().get("patients") or set(after.get_json()["patients"][0]) == set(before.get_json()["patients"][0])))
cur.execute("SELECT md5(string_agg(hn || COALESCE(patient_name,'') || COALESCE(updated_at::text,''), '|' ORDER BY hn)) FROM hd_patient_mapping")
check("ไม่แตะตารางผู้ป่วยหลัก", cur.fetchone()[0] == map_before)
conn.commit()
check("ไม่ส่ง LINE", not sent)
# ── นำเข้าเลขบัตรจาก Excel ──
import io  # noqa: E402

import openpyxl  # noqa: E402

C3, D4 = "90983", "90984"
for hn in (C3, D4):
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active) VALUES (%s,%s,TRUE) ON CONFLICT DO NOTHING", (hn, "ทดสอบ " + hn))
conn.commit()


def mk(n):
    t2 = sum(int(n[i]) * (13 - i) for i in range(12))
    return n + str((11 - t2 % 11) % 10)


IDC, IDX = mk("385990006361"), mk("385010003909")
wb = openpyxl.Workbook()
ws = wb.active
ws.title = "ธค 69"
for row in ([None], ["ลำดับ", "ชื่อ-สกุล", None, "HN รพ", " HN clinic", "ID", "Hematocrit"],
            [1, "นาย", "ก", "1", int(A), int(IDX), 30],            # A มีเลขอื่นอยู่แล้ว → ไม่ทับ
            [2, "นาย", "ค", "3", int(C3), int(IDC), 30],           # ใหม่
            [3, "นาย", "ง", "4", int(D4), int(IDC[:-1] + str((int(IDC[-1]) + 1) % 10)), 30],   # เลขตรวจสอบผิด
            [4, "นาย", "จ", "5", 99999, int(IDX), 30]):            # ไม่มีในทะเบียน
    ws.append(row)
buf = io.BytesIO()
wb.save(buf)


def up(hdr, confirm=False):
    return c.post(R + "identity/import" + ("?confirm=1" if confirm else ""), headers=hdr,
                  data={"file": (io.BytesIO(buf.getvalue()), "ข้อมูล.xlsx")}, content_type="multipart/form-data")


check("นำเข้า: พยาบาลทำไม่ได้ (403)", up(N).status_code == 403)
r = up(P)
d = r.get_json() or {}
check("ดูตัวอย่าง: ใหม่ 1 · ชนเลขเดิม 1 · เลขผิด 1 · ไม่พบ HN 1", r.status_code == 200 and d.get("new") == 1 and d.get("conflict") == [A]
      and [b["hn"] for b in d.get("bad", [])] == [D4] and d.get("unmatched") == ["99999"] and "saved" not in d, d)
check("ดูตัวอย่าง: ไม่มีเลขบัตรในคำตอบ + ยังไม่บันทึก", IDC not in r.get_data(as_text=True) and IDX not in r.get_data(as_text=True)
      and C3 not in c.get(R + "identity", headers=N).get_json()["rows"])
r = up(P, confirm=True)
check("ยืนยัน: บันทึก 1 ราย", r.status_code == 200 and r.get_json().get("saved") == 1, r.get_json())
check("C: ได้เลขใหม่ · A: เลขเดิมไม่ถูกทับ + สิทธิ์เดิมอยู่", c.get(R + f"hn/{C3}/identity/full", headers=P).get_json()["national_id"] == IDC
      and c.get(R + f"hn/{A}/identity/full", headers=P).get_json()["national_id"] == GOOD2
      and c.get(R + "identity", headers=N).get_json()["rows"][A]["scheme"] == "uc")
check("นำเข้าซ้ำ: ไม่มีอะไรใหม่ (0 ราย)", up(P, confirm=True).get_json().get("saved") == 0)
imp = [e.get("new_values") or "" for e in _audit._audit_store if e["action"] == "patient.identity_import"]
check("audit นำเข้า: มีแต่จำนวน", len(imp) == 2 and not any(IDC in x or IDX in x for x in imp), imp)
cur.execute("DELETE FROM hd_patient_identity WHERE hn = ANY(%s)", ([C3, D4],))
cur.execute("DELETE FROM hd_patient_mapping WHERE hn = ANY(%s)", ([C3, D4],))
conn.commit()
SET.clear()
check("ปิดสวิตช์กลับ: {on:false} · ข้อมูลยังอยู่", c.get(R + "identity", headers=N).get_json() == {"on": False})
wipe()
print("\nRESULT:", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
