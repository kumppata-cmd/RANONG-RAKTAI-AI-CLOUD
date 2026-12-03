"""3 ธ.ค. 2569 — แก้ 502 (08:17 / 12:52) 3 ชั้น · PG จริง + Flask จริง · หลายเครื่องรีเฟรชแดชบอร์ดพร้อมกัน
ชั้น 1: ทางอ่านไม่ใช้ DDL (ตารางยังไม่มี = ไม่มีป้าย) · ตารางสร้างตอนบูต
ชั้น 2: single-flight — คำขอพร้อมกันคำนวณครั้งเดียว
ชั้น 3: lock_timeout — คำสั่งที่รอ lock ยอมแพ้เร็ว"""
import os
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ["JWT_SECRET"] = "integration-secret-0123456789abcdef"
from flask import Flask  # noqa: E402

from hd_module import attendance as att  # noqa: E402
from hd_module import blueprint as bp  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

N = 10
conn = pgshim.connect()
cur = conn.cursor()
cur.execute("DROP TABLE IF EXISTS hd_attendance_reports")
cur.execute("INSERT INTO hd_settings (key, value) VALUES ('patient_absent_report','on') ON CONFLICT (key) DO UPDATE SET value='on'")
conn.commit()
bp._SETTING_CACHE.clear()

app = Flask(__name__)
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
H = {"Authorization": "Bearer " + create_token(1, "it_502", "nurse")}
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def burst(n=N, fresh=False):
    out, th = [], []

    def one():
        c = app.test_client()
        t0 = time.time()
        r = c.get("/hd/api/v1/dashboard/beds?shift=morning" + ("&fresh=1" if fresh else ""), headers=H)
        out.append((r.status_code, time.time() - t0, r.headers.get("X-HD-Cache")))
    for _ in range(n):
        t = threading.Thread(target=one)
        th.append(t)
    t0 = time.time()
    for t in th:
        t.start()
    for t in th:
        t.join(120)
    return out, time.time() - t0


def table_exists():
    cur.execute("SELECT to_regclass('public.hd_attendance_reports') IS NOT NULL")
    v = cur.fetchone()[0]
    conn.commit()
    return v


# ── เทียบ: โค้ดเดิม (ensure ใน day_map) ภายใต้คำขอพร้อมกัน — คำนวณทุกคำขอ (ไม่มี cache) ──
saved_ttl, saved_daymap, saved_ensure = bp._beds_cache_ttl, att.day_map, att.ensure


def old_day_map(c, day):
    # จำลองโค้ดเดิมช่วง worker เพิ่งบูต: หลายเธรดเข้ามาก่อน _READY ถูกตั้ง → ทุกคำขอสั่ง CREATE ในธุรกรรมที่ไม่ commit
    # แล้วงานที่เหลือของแดชบอร์ด (ใน production ~1–5 วิผ่านเครือข่าย) ยังถือธุรกรรมไว้ → คำขอถัดไปรอ lock ต่อกันเป็นทอด ๆ
    c.execute(att.SQL)
    c.execute("SELECT id, hn FROM hd_attendance_reports WHERE report_date = %s", (day,))
    time.sleep(1.0)
    return {}


bp._beds_cache_ttl = lambda: 0
att.day_map, att._READY["ok"] = old_day_map, False
res_old, wall_old = burst()
att.day_map = saved_daymap
print(f"  (เดิม) {N} คำขอพร้อมกัน: ช้าสุด {max(x[1] for x in res_old):.1f} วิ · รวม {wall_old:.1f} วิ · ตารางถูกสร้างจริง? {table_exists()}")
cur.execute("DROP TABLE IF EXISTS hd_attendance_reports")
conn.commit()

# ── ชั้น 1: โค้ดใหม่ ไม่มี cache ──
att._READY["ok"] = False
res1, wall1 = burst()
check("ชั้น 1: ทุกคำขอ 200", all(x[0] == 200 for x in res1), res1)
check("ชั้น 1: ทางอ่านไม่สร้างตาราง (ไม่มี DDL ในคำขอ)", table_exists() is False)
print(f"  (ใหม่) {N} คำขอพร้อมกัน: ช้าสุด {max(x[1] for x in res1):.1f} วิ · รวม {wall1:.1f} วิ")
check("ชั้น 1: เดิมคำขอรอกันเป็นทอด ๆ (ยืนยันกลไก 502) · ใหม่ไม่รอ", max(x[1] for x in res_old) > 3 * max(x[1] for x in res1),
      (max(x[1] for x in res_old), max(x[1] for x in res1)))

# ── ตารางสร้างตอนบูต (เหมือน hd_module/__init__ fixes) แล้วป้ายทำงาน ──
from hd_module import order_ack as oa  # noqa: E402
from hd_module import pre_hd_reminder as phr  # noqa: E402
for sql in (att.SQL, oa.SQL, phr.LINK_SENT_SQL):
    cur.execute(sql)
conn.commit()
src = open(os.path.join(os.path.dirname(os.path.dirname(__file__)), "hd_module", "__init__.py"), encoding="utf-8").read()
check("บูตสร้างตารางระยะ 2 ทั้ง 3", "fixes.extend([_att_sql, _oa_sql, _ls_sql])" in src)
att._READY["ok"] = False
res1b, _ = burst(4)
check("ตารางมีแล้ว: แดชบอร์ดปกติ", all(x[0] == 200 for x in res1b) and table_exists())

# ── ชั้น 2: single-flight ──
bp._beds_cache_ttl = saved_ttl
bp._BEDS_CACHE.clear()
calls = []
real_impl = bp._bed_dashboard_impl


def counted():
    calls.append(1)
    time.sleep(1.0)      # จำลอง DB ช้า
    return real_impl()


bp._bed_dashboard_impl = counted
res2, wall2 = burst(fresh=True)
bp._bed_dashboard_impl = real_impl
check("ชั้น 2: ทุกคำขอ 200", all(x[0] == 200 for x in res2), res2)
check(f"ชั้น 2: {N} คำขอพร้อมกัน คำนวณจริง {len(calls)} ครั้ง (≤2)", len(calls) <= 2, len(calls))
check("ชั้น 2: คำขอที่ตามมาได้ผลชุดเดียวกัน (shared)", sum(1 for x in res2 if x[2] == "shared") >= N - 2, [x[2] for x in res2])
check("ชั้น 2: ไม่ค้าง event ค้างคา", not bp._BEDS_INFLIGHT)


def boom():
    raise RuntimeError("db down")


bp._bed_dashboard_impl = boom
c = app.test_client()
try:
    c.get("/hd/api/v1/dashboard/beds?shift=evening&fresh=1", headers=H)
except Exception:
    pass
bp._bed_dashboard_impl = real_impl
check("ชั้น 2: คำนวณล้ม → ปล่อยคิว (ไม่ล็อกค้าง)", not bp._BEDS_INFLIGHT)

# ── ชั้น 3: lock_timeout ยอมแพ้เร็ว (psql จริง ด้วย PGOPTIONS แบบใน Dockerfile) ──
env = dict(os.environ, PGOPTIONS="-c statement_timeout=30000 -c lock_timeout=2000")
holder = subprocess.Popen(["psql", "-q", "-c", "BEGIN; CREATE TABLE IF NOT EXISTS zz_lt (id int); SELECT pg_sleep(6); ROLLBACK;"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(1)
t0 = time.time()
r = subprocess.run(["psql", "-q", "-c", "CREATE TABLE IF NOT EXISTS zz_lt (id int)"], env=env, capture_output=True, text=True)
waited = time.time() - t0
holder.wait()
subprocess.run(["psql", "-q", "-c", "DROP TABLE IF EXISTS zz_lt"], capture_output=True)
check(f"ชั้น 3: รอ lock แล้วยอมแพ้ใน {waited:.1f} วิ (ตั้ง 2 วิในเทสต์ · production 8 วิ)", waited < 4 and "lock timeout" in (r.stderr or ""), r.stderr)
df = open(os.path.join(os.path.dirname(os.path.dirname(__file__)), "Dockerfile"), encoding="utf-8").read()
check("Dockerfile: lock_timeout=8000 + statement_timeout เดิม", 'PGOPTIONS="-c statement_timeout=30000 -c lock_timeout=8000"' in df)

cur.execute("DELETE FROM hd_settings WHERE key = 'patient_absent_report'")
conn.commit()
print("ALL OK" if ok else "FAILED")
sys.exit(0 if ok else 1)
