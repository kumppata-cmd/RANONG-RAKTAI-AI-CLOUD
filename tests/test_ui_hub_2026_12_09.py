"""9 ธ.ค. 2569 — ปรับหน้าจอ 8 ข้อ (แพทย์อนุมัติ): สวิตช์ค่าเริ่ม off · ปิด = เหมือนเดิม · ไม่แตะ server.py"""
import os
import re

from hd_module import ui_hub as uh

ROOT = os.path.dirname(os.path.dirname(__file__))


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


class _Cur:
    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, *a):
        pass

    def fetchall(self):
        return self.rows


class _Conn:
    def __init__(self, rows):
        self.rows, self.closed = rows, False

    def cursor(self):
        return _Cur(self.rows)

    def close(self):
        self.closed = True


def test_flags_default_off_and_fail_closed():
    uh.reset_cache()
    assert uh.flags(lambda: None, now=1000.0) == uh.OFF                      # ไม่มี DB = ปิดหมด

    def boom():
        raise RuntimeError("db down")
    uh.reset_cache()
    assert uh.flags(boom, now=1000.0) == uh.OFF                              # DB ล่ม = ปิดหมด (หน้าเดิม)
    uh.reset_cache()
    c = _Conn([("dash_compact", "on"), ("fluid_hub", "OFF"), ("unknown", "on"), ("nav_reports_hub", " True ")])
    f = uh.flags(lambda: c, now=1000.0)
    assert f == {"dash_compact": True, "nav_reports_hub": True, "legacy_pages_redirect": False, "fluid_hub": False} and c.closed
    assert uh.flags(boom, now=1010.0) == f                                   # ภายใน 30 วินาที ใช้ค่าที่จำไว้ ไม่อ่านซ้ำ
    assert uh.flags(lambda: _Conn([]), now=1031.0) == uh.OFF                 # ครบเวลา อ่านใหม่
    uh.reset_cache()


def test_legacy_redirects_only_unlinked_pages():
    assert set(uh.LEGACY_REDIRECTS) == {"bedmap", "radar", "calculator", "lab-sheet-test"}
    for still_used in ("ask", "family", "patient-docs", "ocr-test"):         # ยังมีลิงก์ใช้งานจริง ห้ามพาออก
        assert still_used not in uh.LEGACY_REDIRECTS
    bp = _read("hd_module", "blueprint.py")
    for target in uh.LEGACY_REDIRECTS.values():
        assert f'@hd_web.route("{target[3:]}")' in bp                        # ปลายทางมีจริง
    assert bp.count("_legacy_redirect(") == 5                                # นิยาม 1 + ใช้ 4 หน้า


def test_reports_hub_lists_existing_pages():
    bp = _read("hd_module", "blueprint.py")
    assert len(uh.REPORT_PAGES) == 6
    for p in uh.REPORT_PAGES:
        assert f'@hd_web.route("{p["href"][3:]}")' in bp and p["what"] and p["basis"]
    base = _read("hd_module", "templates", "hd_base.html")
    for href in uh.REPORT_HREFS:                                             # เมนูเดิมยังอยู่ครบในทางเลือก "ปิด"
        assert f'href="{href}"' in base
    assert "ui.nav_reports_hub" in base and 'href="/hd/reports"' in base


def test_dashboard_compact_is_css_scoped():
    d = _read("hd_module", "templates", "hd_dashboard.html")
    i, j = d.index("⚙️ dash_compact"), d.index("</style>")
    for line in d[i:j].splitlines()[1:]:
        line = line.strip()
        if not line or line.startswith(("@media", "}", "/*")):
            continue
        assert line.startswith(("body.dash-compact", ".dc-only")), line       # ทุกกฎผูกกับโหมดกระชับ → ปิดสวิตช์ = ไม่มีผล
    assert "{% if ui is defined and ui and ui.dash_compact %}" in d
    for fn in ("openShiftSummary()", "shiftHandover()", "autoAssignBeds()", "toggleTvMode()", "toggleEndwarnSound()", "selectDay(1)"):
        assert fn in d                                                       # ไม่ตัดปุ่มเดิม
    assert "review-queue?soft=1" in d


def test_force_reset_get_guard_and_blackbox_soft():
    bp = _read("hd_module", "blueprint.py")
    i = bp.index("def hd_force_reset():")
    seg = bp[i:i + 1800]
    assert '"auth_reset_post_only", "off"' in seg and "405" in seg and "_post_only = False" in seg   # อ่านค่าไม่ได้ = รับแบบเดิม
    k = bp.index("def blackbox_review_queue():")
    seg = bp[k:k + 900]
    assert 'request.args.get("soft") == "1"' in seg and '"blackbox_disabled", "enabled": False}), 404' in seg


def test_settings_cards_and_keys():
    bp, st = _read("hd_module", "blueprint.py"), _read("hd_module", "templates", "hd_settings.html")
    for key in ("dash_compact", "nav_reports_hub", "legacy_pages_redirect", "fluid_hub", "auth_reset_post_only"):
        assert f'"{key}"' in bp
        m = re.search(rf'id="setting_{key}">(.*?)</select>', st, flags=re.S)
        assert m and m.group(1).lstrip().startswith('<option value="off">')  # ตัวเลือกแรก = ปิด
    for key in ("patient_lab_notify", "monthly_lab_summary", "weekly_health_tips", "family_summary_push"):
        m = re.search(rf'id="setting_{key}">(.*?)</select>', st, flags=re.S)
        assert m and m.group(1).lstrip().startswith('<option value="on">')   # ค่าเดิม = เปิด → การ์ดไม่เปลี่ยนพฤติกรรม
        assert f'"{key}"' in bp
    assert 'id="settingSearch"' in st and "function settingFilter" in st
    assert "flex-wrap:wrap" in re.search(r"\.esa-tabs\s*\{[^}]*\}", _read("hd_module", "templates", "hd_esa.html")).group(0)


def test_no_server_py_change_and_read_only():
    srv = _read("server.py")
    for k in uh.FLAGS:
        assert k not in srv
    src = _read("hd_module", "ui_hub.py")
    assert not re.search(r"\b(INSERT|UPDATE|DELETE)\b", src) and "push" not in src.lower()
