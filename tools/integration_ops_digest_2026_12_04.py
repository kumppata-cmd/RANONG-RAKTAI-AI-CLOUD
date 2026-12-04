"""4 ธ.ค. 2569 — ลดข้อความระบบ (ข้อ 5, 7, 9) — PG จริง + Flask จริง (LINE ปลอม)"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ["JWT_SECRET"] = "integration-secret-0123456789abcdef"
from flask import Flask  # noqa: E402

import hd_module  # noqa: E402
from hd_module import blueprint as bp  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

conn = pgshim.connect()
cur = conn.cursor()
KEYS = ("deploy_notify_mode", "night_report_mode", "handover_resend_confirm", "deploy_log", "last_daily_export", "handover_last_push")
cur.execute("SELECT key, value FROM hd_settings WHERE key = ANY(%s)", (list(KEYS) + ["alert_recipients", "last_db_backup"],))
saved = dict(cur.fetchall())


def setting(k, v):
    if v is None:
        cur.execute("DELETE FROM hd_settings WHERE key = %s", (k,))
    else:
        cur.execute("INSERT INTO hd_settings (key, value) VALUES (%s,%s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (k, v))
    conn.commit()
    bp._SETTING_CACHE.clear()


for k in KEYS:
    setting(k, None)
setting("alert_recipients", "Udoc")
direct, group = [], []
app = Flask(__name__, template_folder="../hd_module/templates")
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
app.config["LINE_PUSH_FN"] = lambda to, msg: direct.append((to, msg)) or True
bp.push_nurse_group = lambda msg, fallback_recipients=True: group.append(msg) or {"sent": True, "method": "group", "count": 1, "error": None}
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


TH = timezone(timedelta(hours=7))
today = datetime.now(TH).date()
yday = (today - timedelta(days=1)).isoformat()

# ── ข้อ 5 ──
claims = {"n": 0}
real_claim = hd_module._claim_once
hd_module._claim_once = lambda app_, job, day: True
with app.app_context():
    os.environ["RENDER_GIT_COMMIT"] = "aaa1111222233334444"
    r1 = bp.announce_deploy_once()
    check("ค่าเริ่ม: ส่ง 🚀 Deploy เหมือนเดิม", r1 is True and len(direct) == 1 and "aaa1111" in direct[0][1], (r1, direct))
    setting("deploy_notify_mode", "daily")
    os.environ["RENDER_GIT_COMMIT"] = "bbb2222222233334444"
    r2 = bp.announce_deploy_once()
    check("daily: ไม่ส่งรายครั้ง", r2 is False and len(direct) == 1, (r2, direct))
    cur.execute("SELECT value FROM hd_settings WHERE key = 'deploy_log'")
    log = json.loads(cur.fetchone()[0])
    check("จำ deploy ทั้งสองครั้ง", [x["sha"] for x in log] == ["aaa1111", "bbb2222"], log)
hd_module._claim_once = real_claim

# ── ข้อ 7 + Morning Brief ──
with app.app_context():
    direct.clear()
    setting("night_report_mode", None)
    setting("deploy_notify_mode", None)
    base = bp.run_morning_brief(trigger="test")["message"]
    check("ค่าเริ่ม: Morning Brief ไม่มีบรรทัด 🛠 ระบบ", "🛠 ระบบ" not in base, base[-200:])
    setting("night_report_mode", "fail_only")
    setting("deploy_notify_mode", "daily")
    setting("last_daily_export", None)
    m1 = bp.run_morning_brief(trigger="test")["message"]
    check("fail_only + ไม่พบผลสำเนาเมื่อคืน → ⚠️ ในบรีฟ", "⚠️ สำเนาบันทึก 22:30 เมื่อคืน: ไม่พบผล" in m1, m1[-400:])
    setting("last_daily_export", json.dumps({"date": yday, "ok": 9, "failed": 0, "drive_failed": 0, "error": None}))
    setting("last_db_backup", json.dumps({"at": yday + "T23:00:10+00:00", "gcs": "gs://x", "verify": True, "restore": None}))
    m2 = bp.run_morning_brief(trigger="test")["message"]
    check("ผลเมื่อคืนครบ → ✓ ทั้งสองบรรทัด + บรรทัด deploy", "📦 สำเนาบันทึก 22:30 ✓ 9 ไฟล์" in m2 and "💾 สำรองฐานข้อมูล 23:00 ✓" in m2 and "🚀 ขึ้นระบบใน 24 ชม. 2 เวอร์ชัน" in m2, m2[-400:])
    check("ส่วนอื่นของบรีฟไม่เปลี่ยน", m2.replace(m2[m2.index("\n🛠 ระบบ"):m2.rindex("━━━━━━━━━━━━")], "\n") == base or m2.split("\n🛠 ระบบ")[0].rstrip("\n") == base[:base.rindex("━━━━━━━━━━━━")].rstrip("\n"), "")

# ── ข้อ 9 ──
c = app.test_client()
with app.app_context():
    tok = create_token(1, "nurse1", "nurse")
H = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}
setting("handover_resend_confirm", None)
group.clear()
r = c.post("/hd/api/v1/handover/push", headers=H, json={"shift": "morning"})
d = r.get_json() or {}
has_msg = bool(group)
check("ค่าเริ่ม: กดส่งได้ + รายงานผลถูก (เดิมขึ้น 'ส่งไม่สำเร็จ' เสมอ)", r.status_code == 200 and (d.get("line_sent") is True) == has_msg, (r.status_code, d.get("line_sent"), len(group)))
r = c.post("/hd/api/v1/handover/push", headers=H, json={"shift": "morning"})
check("ค่าเริ่ม: กดซ้ำส่งซ้ำได้เหมือนเดิม ไม่ถาม", "needs_confirm" not in (r.get_json() or {}) and len(group) == (2 if has_msg else 0), len(group))
if has_msg:
    setting("handover_resend_confirm", "on")
    n = len(group)
    r = c.post("/hd/api/v1/handover/push", headers=H, json={"shift": "morning"})
    d = r.get_json() or {}
    check("เปิด: เวรที่ส่งแล้ว → ถามยืนยัน ไม่ส่ง", d.get("needs_confirm") and d.get("already", {}).get("by") == "nurse1" and len(group) == n, d)
    r = c.post("/hd/api/v1/handover/push", headers=H, json={"shift": "morning", "force": True})
    check("ยืนยันแล้ว (force) → ส่ง", (r.get_json() or {}).get("line_sent") is True and len(group) == n + 1)
    r = c.post("/hd/api/v1/handover/push", headers=H, json={"shift": "afternoon"})
    check("เวรอื่นที่ยังไม่ส่ง → ไม่ถาม", "needs_confirm" not in (r.get_json() or {}))
else:
    print("  (ไม่มีข้อความสรุปเวรในฐานทดสอบ — ข้ามส่วนยืนยันส่งซ้ำ)")

for k in list(KEYS) + ["alert_recipients", "last_db_backup"]:
    setting(k, saved.get(k))
print("ALL OK" if ok else "FAILED")
sys.exit(0 if ok else 1)
