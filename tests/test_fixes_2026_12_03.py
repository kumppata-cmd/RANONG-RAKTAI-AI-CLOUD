"""3 ธ.ค. 2569 — แก้จาก log Render หลังขึ้นระบบ (แพทย์อนุมัติ "อนุมัติทั้งหมดแก้ไขให้ครบถ้วน")"""
import ast
import glob
import os

from hd_module.record_core import record_vital, vital_range_error

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _src(*p):
    return open(os.path.join(ROOT, *p), encoding="utf-8").read()


def test_every_log_action_has_user_id():
    """ล็อกอินผิด → 500: log_action(action=...) ขาด user_id (positional ที่จำเป็น)"""
    bad = []
    for f in glob.glob(os.path.join(ROOT, "hd_module", "*.py")) + [os.path.join(ROOT, "server.py")]:
        for n in ast.walk(ast.parse(open(f, encoding="utf-8").read())):
            if isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", None)) == "log_action":
                if not n.args and not any(k.arg in ("user_id", None) for k in n.keywords):
                    bad.append(f"{os.path.basename(f)}:{n.lineno}")
    assert not bad, bad


def test_vital_range_error():
    assert vital_range_error(110, 70, 80) is None
    assert vital_range_error(None, None, None) is None
    e = vital_range_error(1100, 70, 80)
    assert "SBP 1100" in e and "30–300" in e
    assert "DBP 15" in vital_range_error(120, 15, 80)
    assert "PR 300" in vital_range_error(120, 70, 300)


class _Cur:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append(sql)


def test_record_vital_rejects_before_db():
    cur = _Cur()
    out = record_vital(cur, 1, sbp=1100, dbp=70, hr=80, source="sheet")
    assert out["id"] is None and "SBP 1100" in out["error"] and not cur.sql      # ไม่ส่งถึง DB


def test_sheet_readers_max_tokens():
    for f in ("lab_sheet_reader.py", "med_sheet_reader.py"):
        s = _src("hd_module", f)
        assert '"max_tokens": 12000' in s and "VISION_TIMEOUT_S = 55" in s and "out_tokens=" in s


def test_worksheet_uses_real_uploader_and_switch():
    s = _src("hd_module", "blueprint.py")
    i = s.find("def _auto_worksheet_on_complete(")
    body = s[i:i + 3500]
    assert "from . import _gcs_upload_bytes" not in body and "from . import _send_line_to_nurse_group" not in body
    assert "gcs_upload_fn(current_app.config.get(\"STORAGE_OBJ\"))" in body
    assert 'get_setting_value("worksheet_line_notify", "off")' in body
    assert '"worksheet_line_notify",' in s


def test_backup_cleanup_separate():
    s = _src("hd_module", "__init__.py")
    assert "cleanup of old backups skipped" in s


def test_sheet_page_shows_server_error():
    s = _src("hd_module", "templates", "hd_sheet.html")
    assert "(await r.json()).error" in s


def test_requirements_upgraded():
    s = _src("requirements.txt")
    assert "PyJWT==2.15.0" in s and "pypdf==6.21.4" in s
