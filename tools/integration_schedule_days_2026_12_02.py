"""2 ธ.ค. 2569 — วันนัดฟอกแบบแยกคำ บน PG จริง: ลิงก์เช็คอิน 06:30 · รายชื่อนัดวันนี้ · สรุปเช้าแพทย์ · ตารางพรุ่งนี้ (กลุ่ม)"""
import os
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ["JWT_SECRET"] = "integration-secret-0123456789abcdef"

from flask import Flask  # noqa: E402

from hd_module import blueprint as bp  # noqa: E402
from hd_module import group_assistant as ga  # noqa: E402
from hd_module import morning_brief as mb  # noqa: E402
from hd_module import patient_engage as pe  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

LET = {0: "จ", 1: "อ", 2: "พ", 3: "พฤ", 4: "ศ", 5: "ส", 6: "อา"}
today = bp._thai_today()
wd = today.weekday()
# ผู้ป่วยกับดัก: วันที่ "มีตัวอักษรวันนี้เป็นส่วนหนึ่ง" แต่ไม่ใช่วันนี้ (เช่น วันพุธ → พฤ) — ใช้วันอื่นแทนถ้าวันนี้ไม่มีกับดัก
TRAP = {2: "พฤ", 1: "อา"}
conn = pgshim.connect()
cur = conn.cursor()
cur.execute("DELETE FROM hd_patient_mapping WHERE hn IN ('90991','90992','90993')")
cur.execute("""INSERT INTO hd_patient_mapping (hn, patient_name, is_active, schedule_days) VALUES
               ('90991','วันนี้ จริง',TRUE,%s), ('90992','กับดัก วันคล้าย',TRUE,%s), ('90993','ติดกัน ไม่มีตัวคั่น',TRUE,%s)""",
            (LET[wd] + "/ส", TRAP.get(wd, LET[(wd + 1) % 7]), LET[(wd + 3) % 7] + LET[wd]))
conn.commit()

# 1) ลิงก์เช็คอิน 06:30
sent = []
pe_resolve = bp._resolve_patient_line_id
bp._resolve_patient_line_id = lambda hn: ("U" + hn.rjust(32, "0")) if hn in ("90991", "90992", "90993") else ""
r = pe.send_prehd_checkins(lambda to, m: sent.append(to) or True, "local")
bp._resolve_patient_line_id = pe_resolve
got = {s[-5:] for s in sent}
assert "90991" in got and "90993" in got and "90992" not in got, got
print("✔ 1 ลิงก์เช็คอิน: ได้คนนัดวันนี้ (ทั้งมีตัวคั่น/ติดกัน) · ไม่ได้คนนัดวันคล้าย (พฤ/อา)")

# 2) รายชื่อนัดวันนี้ใน Dashboard
app = Flask(__name__)
app.register_blueprint(bp.hd_bp)
c = app.test_client()
H = {"Authorization": f"Bearer {create_token(2, 'rn.test', 'nurse')}"}
d = c.get(f"/hd/api/v1/dashboard/beds?shift=morning&date={today.isoformat()}", headers=H).get_json()
hns = {p["hn"] for p in d.get("today_patients", [])}
assert {"90991", "90993"} <= hns and "90992" not in hns, hns
print("✔ 2 Dashboard รายชื่อนัดวันนี้ถูกคน")

# 3) สรุปเช้าแพทย์ (นับ) · ตารางพรุ่งนี้ของผู้ช่วยกลุ่ม
cur.execute("SELECT schedule_days FROM hd_patient_mapping WHERE is_active = TRUE AND schedule_days IS NOT NULL")
from hd_module.schedule_days import on_day  # noqa: E402
expect = sum(1 for x in cur.fetchall() if on_day(x[0], wd))
conn.rollback()
assert mb.collect(conn, today)["today_patients"] == expect
yesterday = today - timedelta(days=1)
t = ga._tomorrow(conn.cursor(), yesterday)
assert "วันนี้ จริง" in t and "ติดกัน ไม่มีตัวคั่น" in t and "กับดัก" not in t, t
print("✔ 3 Morning Brief นับถูก · ตารางพรุ่งนี้ (กลุ่ม) ถูกคน")

cur.execute("DELETE FROM hd_patient_mapping WHERE hn IN ('90991','90992','90993')")
conn.commit()
print("ALL OK")
