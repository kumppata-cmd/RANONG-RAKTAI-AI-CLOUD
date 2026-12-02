"""3 ธ.ค. 2569 — ⚙️ line_reply_fallback_push ผ่าน API ตั้งค่าจริง (PG จริง + Flask จริง) → ค่าเห็นที่ hook HD_SETTING_FN ของ LINE"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pgshim  # noqa: E402

pgshim.install()
os.environ["HD_DATABASE_URL"] = "local"
os.environ["JWT_SECRET"] = "integration-secret-0123456789abcdef"
from flask import Flask  # noqa: E402

from hd_module import blueprint as bp  # noqa: E402
from hd_module import line_bridge  # noqa: E402
from hd_module.auth import create_token  # noqa: E402

app = Flask(__name__)
app.register_blueprint(bp.hd_bp, url_prefix="/hd/api/v1")
c = app.test_client()
H = {"Authorization": "Bearer " + create_token(1, "it_reply", "physician")}
ok = True


def check(name, cond, extra=""):
    global ok
    print(("✓ " if cond else "✗ ") + name + ("" if cond else f" — {extra}"))
    ok = ok and bool(cond)


conn = pgshim.connect()
cur = conn.cursor()
cur.execute("DELETE FROM hd_settings WHERE key = 'line_reply_fallback_push'")
conn.commit()
bp._SETTING_CACHE.clear()
check("ค่าเริ่ม (ไม่เคยตั้ง) = on", line_bridge.setting("line_reply_fallback_push", "on") == "on")
r = c.post("/hd/api/v1/settings", json={"key": "line_reply_fallback_push", "value": "off"}, headers=H)
check("บันทึก off ผ่าน API ได้", r.status_code == 200, r.data[:200])
bp._SETTING_CACHE.clear()
check("hook เห็น off", line_bridge.setting("line_reply_fallback_push", "on") == "off")
r = c.post("/hd/api/v1/settings", json={"key": "line_reply_fallback_push", "value": "on"}, headers=H)
bp._SETTING_CACHE.clear()
check("กลับเป็น on", r.status_code == 200 and line_bridge.setting("line_reply_fallback_push", "on") == "on")
cur.execute("DELETE FROM hd_settings WHERE key = 'line_reply_fallback_push'")
conn.commit()
print("ALL OK" if ok else "FAILED")
sys.exit(0 if ok else 1)
