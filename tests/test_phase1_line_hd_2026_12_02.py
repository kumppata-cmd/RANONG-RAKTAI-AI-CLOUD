"""2 ธ.ค. 2569 — ระยะ 1 เชื่อม LINE ↔ HD (แพทย์อนุมัติ "ระยะ 1 สมบูรณ์ 100%")"""
import os

from hd_module import line_bridge as lb
from hd_module.vital_alerts import build_line_message

ROOT = os.path.join(os.path.dirname(__file__), "..")


def test_parse_hd_ack():
    assert lb.parse_hd_ack("รับทราบ H123") == (123, "ack")
    assert lb.parse_hd_ack("  ไม่จำเป็น h7 ") == (7, "not_needed")
    assert lb.parse_hd_ack("แก้ไขแล้ว #9") == (9, "resolve")
    assert lb.parse_hd_ack("รับทราบ a1b2c3d4") is None        # รหัสระบบแจ้งเตือนเดิม → ทางเดิม
    assert lb.parse_hd_ack("รับทราบ") is None


def test_alert_message_has_code():
    m = build_line_message({"name": "x", "hn": "1", "bed": 2, "session_id": 3},
                           {"severity": "critical", "title": "t", "message": "m", "id": 55}, "https://b")
    assert 'รับทราบ H55' in m
    m2 = build_line_message({"name": "x", "hn": "1", "bed": 2, "session_id": 3},
                            {"severity": "critical", "title": "t", "message": "m"}, "https://b")
    assert "รับทราบ H" not in m2


def test_server_hook_before_legacy_ack():
    src = open(os.path.join(ROOT, "server.py"), encoding="utf-8").read()
    i = src.find('_hd_ack_fn = app.config.get("HD_ALERT_ACK_FN")')
    j = src.find("elif _parse_alert_ack(text) is not None:")
    assert 0 < i < j
    assert 'app.config["HD_ALERT_ACK_FN"] = hd_alert_ack_line' in open(os.path.join(ROOT, "hd_module", "line_bridge.py"), encoding="utf-8").read()


# ── ข้อ 1: ทะเบียนเดียว (HD เป็นตัวหลัก) ──────────────────────────────────────
from hd_module import registry_sync as rs  # noqa: E402


class _P:
    def __init__(self, clinic_hn="", hospital_hn="", patient_name=""):
        self.clinic_hn, self.hospital_hn, self.patient_name = clinic_hn, hospital_hn, patient_name
        self.updated_at = ""


class _Master:
    def __init__(self, pts, save_ok=True):
        self._patients = list(pts)
        self._loaded = True
        self.saves = 0
        self.save_ok = save_ok

    def _load(self):
        self._loaded = True

    def list_all(self):
        return list(self._patients)

    def _rebuild_index(self):
        pass

    def _save(self):
        self.saves += 1
        return (True, "") if self.save_ok else (False, "gcs")


def _hd(hn, name, hhn="", active=True):
    return {"hn": hn, "name": name, "hospital_hn": hhn, "active": active}


def test_norm_hn():
    assert rs.norm_hn("HN-0007567") == "7567"
    assert rs.norm_hn(" 80802 ") == "80802"
    assert rs.norm_hn(None) == ""
    assert rs.norm_hn("a12") == "A12"


def test_compare_categories():
    hd = [_hd("80802", "นาย ก", "123"), _hd("80803", "นาง ข"), _hd("80804", "นาย ค", "999"),
          _hd("80805", "นาย ง", active=False), _hd("80806", "นาย จ", "555")]
    ms = rs.master_rows(_Master([_P("80802", "", "นาย ก เดิม"), _P("080803", "", "นาง ข"),
                                 _P("", "999", "นาย ค"), _P("77777", "", "คนเฉพาะ LINE")]))
    rep = rs.compare(hd, ms)
    c = rep["counts"]
    assert [x["hn"] for x in rep["name"]] == ["80802"]
    assert [x["hn"] for x in rep["hospital_hn"]] == ["80802"]
    assert rep["hn_format"][0] == {"hd": "80803", "line": "080803", "name": "นาง ข"}
    assert [x["hn"] for x in rep["hn_fill"]] == ["80804"]
    assert [x["hn"] for x in rep["add"]] == ["80806"]            # จำหน่ายแล้ว (80805) ไม่เพิ่ม
    assert [x["hn"] for x in rep["inactive"]] == ["80805"]
    assert [x["hn"] for x in rep["only_line"]] == ["77777"]
    assert c["hd"] == 5 and c["line"] == 4


def test_shadow_never_writes():
    class _Cur:
        def __init__(self):
            self.rows = [("80806", "นาย จ", None, True)]

        def execute(self, *a):
            pass

        def fetchall(self):
            return self.rows

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class _Conn:
        def cursor(self):
            return _Cur()

        def rollback(self):
            pass

    m = _Master([])
    saved = {}
    out = rs.run(_Conn(), m, mode="shadow", save_report=lambda k, v: saved.update({k: v}))
    assert out["counts"]["add"] == 1 and out["applied"] == 0 and m.saves == 0 and not m._patients
    assert rs.REPORT_KEY in saved
    assert rs.run(_Conn(), m, mode="off") == {"mode": "off"}


def test_apply_on_hd_wins_no_delete():
    hd = [_hd("80802", "นาย ก", "123"), _hd("80804", "นาย ค", "999"), _hd("80806", "นาย จ", "555")]
    m = _Master([_P("80802", "", "นาย ก เดิม"), _P("", "999", "นาย ค"), _P("77777", "", "คนเฉพาะ LINE")])
    rep = rs.compare(hd, rs.master_rows(m))
    n, err = rs.apply(m, rep, hd)
    assert err is None and n >= 4 and m.saves == 1
    by = {p.clinic_hn: p for p in m._patients}
    assert by["80802"].patient_name == "นาย ก" and by["80802"].hospital_hn == "123"
    assert by["80804"].hospital_hn == "999"                      # เติม HN คลินิก
    assert "80806" in by and by["80806"].hospital_hn == "555"     # เพิ่มใหม่
    assert "77777" in by                                         # ไม่ลบ
    rep2 = rs.compare(hd, rs.master_rows(m))
    assert not (rep2["add"] or rep2["name"] or rep2["hospital_hn"] or rep2["hn_fill"])
    assert rs.apply(m, rep2, hd) == (0, None) and m.saves == 1   # ไม่มีอะไรเปลี่ยน = ไม่บันทึก


def test_apply_hospital_hn_conflict_kept():
    hd = [_hd("80802", "นาย ก", "123")]
    m = _Master([_P("80802", "", "นาย ก"), _P("90000", "123", "คนอื่น")])
    rep = rs.compare(hd, rs.master_rows(m))
    rs.apply(m, rep, hd)
    assert m._patients[0].hospital_hn == ""                      # HN รพ. ซ้ำคนอื่น → ไม่แก้


def test_apply_save_fail_reports_error():
    hd = [_hd("80806", "นาย จ")]
    m = _Master([], save_ok=False)
    n, err = rs.apply(m, rs.compare(hd, []), hd)
    assert n == 0 and err


class _FakeDB:
    def __init__(self, rows):
        self.rows = rows
        self.updates = []
        self.closed = 0

    def __call__(self):
        db = self

        class C:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params=None):
                self.sql = sql
                if sql.startswith("UPDATE"):
                    db.updates.append((sql, params))

            def fetchall(self):
                if "is_active = FALSE" in self.sql:
                    return [(r[1],) for r in db.rows if not r[2]]
                return [(r[0], r[1]) for r in db.rows]

        class K:
            def cursor(self):
                return C()

            def commit(self):
                pass

            def rollback(self):
                pass

            def close(self):
                db.closed += 1
        return K()


def test_inactive_gate():
    rs.invalidate_inactive()
    db = _FakeDB([(1, "80802", True), (2, "080805", False)])
    assert rs.is_patient_active("80805", db) is False
    assert rs.is_patient_active("HN-80802", db) is True
    assert rs.is_patient_active("99999", db) is True               # ไม่รู้จัก = ทางเดิม
    assert rs.is_patient_active("", db) is True
    rs.invalidate_inactive()

    def boom():
        raise RuntimeError("x")
    assert rs.is_patient_active("80805", boom) is False            # อ่านไม่ได้ = ใช้รายชื่อเดิม
    rs._INACTIVE.update(at=0.0, set=frozenset())
    assert rs.is_patient_active("80805", boom) is True             # ไม่เคยอ่านได้ = ไม่บล็อก (ทางเดิม)
    assert rs._INACTIVE["at"] > 0                                  # ไม่ลองซ้ำทุกข้อความ
    rs._INACTIVE.update(at=0.0, set=frozenset())


def test_edit_from_line():
    db = _FakeDB([(1, "80802", True), (2, "80803", True)])
    assert rs.edit_from_line(db, "080802", "นาย ก  ใหม่") == "· อัปเดตในระบบ HD แล้ว"
    sql, params = db.updates[0]
    assert "patient_name" in sql and params == ["นาย ก ใหม่", 1]
    assert rs.edit_from_line(db, "99999", "x") == ""
    assert rs.edit_from_line(db, "80802", "") == ""
    dup = _FakeDB([(1, "80802", True), (2, "080802", True)])
    assert "มากกว่า 1" in rs.edit_from_line(dup, "80802", "x")


def test_server_registry_hooks_guarded():
    src = open(os.path.join(ROOT, "server.py"), encoding="utf-8").read()
    assert src.count('app.config.get("HD_PATIENT_ACTIVE_FN")') >= 2
    assert src.count('app.config.get("HD_REGISTRY_EDIT_FN")') >= 2


def test_link_health_registered():
    src = open(os.path.join(ROOT, "hd_module", "blueprint.py"), encoding="utf-8").read()
    assert '@hd_bp.route("/link-health", methods=["GET"])' in src
    assert '"registry_sync",' in src
    assert 'get_setting_value("registry_sync", "shadow")' in src
    base = open(os.path.join(ROOT, "hd_module", "templates", "hd_base.html"), encoding="utf-8").read()
    assert 'href="/hd/link-health"' in base


# ── ข้อ 3: คำสั่งรายงาน LINE ตอบจาก HD ─────────────────────────────────────────
def test_line_report_hooks_staff_only_and_fallback():
    src = open(os.path.join(ROOT, "server.py"), encoding="utf-8").read()
    for kind in ('"kpi"', '"ha"', '"monthly"', '"nephro"'):
        assert f"_hd_line_report({kind}, user_hash=user_hash)" in src
    assert '_hd_line_report("lab_trend", period, user_hash=user_hash)' in src
    i = src.find("def _hd_line_report(")
    body = src[i:i + 900]
    assert "is_admin_user(user_hash) or is_physician_user(user_hash)" in body
    assert "return None" in body
    # ทางเดิมยังอยู่ครบหลัง hook
    j = src.find('_hd_line_report("kpi", user_hash=user_hash)')
    assert src.find("KpiEngine(master_registry=master_registry", j) > j


def test_line_reports_fn_returns_none_without_db(monkeypatch):
    from flask import Flask
    from hd_module import line_reports as lr
    monkeypatch.delenv("HD_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    fn = lr.make_report_fn(Flask(__name__))
    for k in lr.KINDS:
        assert fn(k, "monthly") is None
    assert fn("unknown") is None
