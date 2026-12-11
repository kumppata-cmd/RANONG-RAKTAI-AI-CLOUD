#!/usr/bin/env python3
"""11 ธ.ค. 2569 — แดชบอร์ดเตียงช้า: เกณฑ์ UF Watch ต้องอ่านครั้งเดียวต่อคำขอ ไม่ใช่ทุกเตียง
(เดิม: ค่าตั้งค่า 8 ตัว × เปิดการเชื่อมต่อฐานข้อมูลใหม่ทุกตัว × จำนวนเตียงที่กำลังฟอก — log จริง 22 เตียง ≈ 3.5 วิ)
PG จริง + Flask จริง · นับจำนวนการเปิดการเชื่อมต่อใหม่ต่อคำขอ และตรวจว่าผล UF Watch บนการ์ดเท่าเดิม"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ.setdefault("JWT_SECRET", "integration-secret-0123456789abcdef")
import psycopg2  # noqa: E402  (ตัวจำลองที่ install() ลงไว้)
from flask import Flask  # noqa: E402

from hd_module import blueprint as bp  # noqa: E402
from hd_module import ui_hub as uh  # noqa: E402
from hd_module import uf_watch as uw  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

TODAY = datetime.now(timezone(timedelta(hours=7))).date()
NOW = datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None)
HNS = ["9097%d" % i for i in range(1, 9)]
conn = pgshim.connect()
cur = conn.cursor()
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


def wipe():
    cur.execute("SELECT id FROM hd_patient_mapping WHERE hn = ANY(%s)", (HNS,))
    pids = [r[0] for r in cur.fetchall()]
    if pids:
        cur.execute("SELECT id FROM hd_sessions WHERE patient_id = ANY(%s)", (pids,))
        sids = [r[0] for r in cur.fetchall()]
        if sids:
            for t in ("hd_vital_signs", "hd_uf_records", "hd_clinical_alerts", "hd_flowsheet"):
                cur.execute(f"DELETE FROM {t} WHERE session_id = ANY(%s)", (sids,))
        cur.execute("DELETE FROM hd_sessions WHERE patient_id = ANY(%s)", (pids,))
        cur.execute("DELETE FROM hd_patient_mapping WHERE id = ANY(%s)", (pids,))
    conn.commit()
    uh.reset_cache()
    bp._SETTING_CACHE.clear()


wipe()
cur.execute("DELETE FROM hd_sessions WHERE session_date = %s AND shift = 'evening' AND bed_number BETWEEN 11 AND 18 AND status <> 'completed' RETURNING id", (TODAY,))
conn.commit()
P, S = [], []


def add_bed(i):
    cur.execute("INSERT INTO hd_patient_mapping (hn, patient_name, is_active, dry_weight, vascular_access) VALUES (%s,%s,TRUE,%s,'AVF') RETURNING id",
                (HNS[i], "ทดสอบนับการเชื่อมต่อ %d" % i, 50 + i))
    pid = cur.fetchone()[0]
    cur.execute("""INSERT INTO hd_sessions (patient_id, bed_number, session_date, shift, status, started_at, uf_goal, pre_weight)
                   VALUES (%s,%s,%s,'evening','in_progress',%s,%s,%s) RETURNING id""",
                (pid, 11 + i, TODAY, NOW - timedelta(minutes=90 + i * 7), 2000 + i * 150, 52.5 + i))
    sid = cur.fetchone()[0]
    cur.execute("INSERT INTO hd_vital_signs (session_id, phase, recorded_at, sbp, dbp, heart_rate) VALUES (%s,'intra',%s,%s,70,80)", (sid, NOW - timedelta(minutes=20), 130 - i))
    cur.execute("INSERT INTO hd_uf_records (session_id, recorded_at, uf_removed, uf_rate) VALUES (%s,%s,%s,%s)", (sid, NOW - timedelta(minutes=15), 500 + i * 60, 500 + i * 20))
    conn.commit()
    P.append(pid)
    S.append(sid)


for i in range(3):
    add_bed(i)

# หยุดนาฬิกาของ UF Watch (คิดจาก "เวลาปัจจุบัน") เพื่อเทียบผลแบบเท่ากันเป๊ะ — เฉพาะในชุดทดสอบนี้
_FROZEN = datetime.now(timezone.utc)


class _FrozenDT(datetime):
    @classmethod
    def now(cls, tz=None):
        return _FROZEN if tz else _FROZEN.replace(tzinfo=None)

    @classmethod
    def utcnow(cls):
        return _FROZEN.replace(tzinfo=None)


uw.datetime = _FrozenDT

app = Flask(__name__)
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
bp._beds_cache_ttl = lambda: 0
c = app.test_client()
NUR = {"Authorization": "Bearer " + create_token(2, "it_conn_nurse", "nurse")}

_real = psycopg2.connect
_n = {"c": 0}


def _counting(*a, **k):
    _n["c"] += 1
    return _real(*a, **k)


def load():
    """→ (จำนวนการเปิดการเชื่อมต่อใหม่ในคำขอนี้, การ์ดของเตียงทดสอบ)"""
    uh.reset_cache()
    bp._SETTING_CACHE.clear()
    psycopg2.connect = _counting
    _n["c"] = 0
    try:
        r = c.get("/hd/api/v1/dashboard/beds?shift=evening&fresh=1", headers=NUR)
    finally:
        psycopg2.connect = _real
    j = r.get_json()
    return _n["c"], {b["session_id"]: b for b in j["beds"] if b.get("session_id") in S}, r.status_code, j.get("_debug_error")


n3, by3, st, err = load()
check("แดชบอร์ดตอบปกติ 3 เตียง ไม่มี error", st == 200 and not err and len(by3) == 3, (st, err, len(by3)))
for i in range(3, 8):
    add_bed(i)
n8, by8, st, err = load()
check("แดชบอร์ดตอบปกติ 8 เตียง ไม่มี error", st == 200 and not err and len(by8) == 8, (st, err, len(by8)))
print(f"   การเชื่อมต่อใหม่ต่อคำขอ: 3 เตียง = {n3} · 8 เตียง = {n8}")
check("จำนวนการเชื่อมต่อใหม่ไม่เพิ่มตามจำนวนเตียงที่กำลังฟอก (เดิม +8 ต่อเตียง)", n8 == n3, (n3, n8))
check("ทุกเตียงที่กำลังฟอกยังมีผล UF Watch บนการ์ด", all(b.get("uf_watch") for b in by8.values()), [k for k, b in by8.items() if not b.get("uf_watch")])
lim = bp._uf_watch_limits()
same = [sid for sid, b in by8.items() if uw.for_session(cur, sid, lim) != b["uf_watch"]]
conn.commit()
check("ผล UF Watch ของแต่ละเตียง = คำนวณตรงด้วยเกณฑ์ชุดเดียวกัน ทุกช่อง", not same, len(same))
src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hd_module", "blueprint.py"), encoding="utf-8").read()
check("โค้ด: ไม่เรียก _uf_watch_limits() ในบรรทัดเดียวกับการคำนวณรายเตียงอีกแล้ว", "_ufw(cur, sid, _uf_watch_limits())" not in src and "_ufw(cur, sid, _ufw_lim)" in src)
wipe()
print("\nผล:", "ผ่านทั้งหมด" if ok else "มีข้อไม่ผ่าน")
sys.exit(0 if ok else 1)
