"""ฉ (1 ธ.ค. 2569) — วัดความแม่น Magic Camera แล้วปรับเกณฑ์จากผลจริง
* เกณฑ์มั่นใจรายรุ่นรายช่อง (ว่าง = 0.70 ทุกช่อง เหมือนเดิม)
* ตัวอย่างบอกได้ว่า AI "ใส่ช่องเอง" หรือ "แค่แนะนำ" (filled) · client เก่า = NULL
* รายงาน: ภาพรวม · ช่วงความมั่นใจ · เกณฑ์ที่แนะนำ · ชนิดความผิด · รายสัปดาห์
"""
import os
from datetime import datetime, timedelta

import pytest

from hd_module import machine_ocr as mo

ROOT = os.path.join(os.path.dirname(__file__), "..")
MC = os.path.join(ROOT, "hd_module", "templates", "_magic_camera.html")
SESS = os.path.join(ROOT, "hd_module", "templates", "hd_session.html")
SHEET = os.path.join(ROOT, "hd_module", "templates", "hd_sheet.html")
PAGE = os.path.join(ROOT, "hd_module", "templates", "hd_ocr_accuracy.html")


@pytest.fixture(autouse=True)
def _reset():
    mo.set_overrides("")
    yield
    mo.set_overrides("")


class TestThresholds:
    def test_parse_validates_keys_and_bounds(self):
        ov = mo.parse_overrides('{"nikkiso_dbb27:uf_rate": 0.85, "vp": 0.2, "bogus": 0.9, "fake_model:vp": 0.8, "bfr": "x"}')
        assert ov == {"nikkiso_dbb27:uf_rate": 0.85, "vp": 0.5}
        assert mo.parse_overrides("not json") == {} and mo.parse_overrides("") == {}
        assert mo.parse_overrides({"tmp": 1.5}) == {"tmp": 0.97}

    def test_conf_min_for_prefers_model_then_field_then_default(self):
        mo.set_overrides('{"nikkiso_dbb27:vp": 0.9, "vp": 0.8}')
        assert mo.conf_min_for("vp", "nikkiso_dbb27") == 0.9
        assert mo.conf_min_for("vp", "fresenius_4008b") == 0.8
        assert mo.conf_min_for("bfr", "nikkiso_dbb27") == mo.CONF_MIN

    def test_sanitize_uses_override_and_empty_is_unchanged(self):
        raw = {"values": {"vp": 185, "bfr": 300}, "confidence": {"vp": 0.82, "bfr": 0.82}}
        base = mo.sanitize(raw, "nikkiso_dbb27")
        assert base["values"] == {"vp": 185, "bfr": 300}          # 0.70 เดิม
        mo.set_overrides('{"nikkiso_dbb27:vp": 0.9}')
        r = mo.sanitize(raw, "nikkiso_dbb27")
        assert r["values"] == {"bfr": 300}
        assert r["uncertain"] == [{"field": "vp", "value": 185, "confidence": 0.82}]


class TestSuggestAndErrors:
    def test_suggest_threshold(self):
        pairs = [(0.95, True)] * 12 + [(0.75, False)] * 4 + [(0.75, True)] * 4
        sg = mo.suggest_threshold(pairs)
        assert sg["threshold"] == 0.8 and sg["precision"] == 1.0 and sg["n"] == 12
        assert mo.suggest_threshold([(0.9, True)] * 5) is None                 # ตัวอย่างไม่พอ
        assert mo.suggest_threshold([(0.99, False)] * 20) is None              # ไม่มีเกณฑ์ไหนถึง 95%

    def test_error_kind(self):
        assert mo.error_kind("uf_rate", 880, 800) == "digit"
        assert mo.error_kind("uf_removed", 2.38, 2380) == "scale"
        assert mo.error_kind("tmp", -9, 9) == "sign"
        assert mo.error_kind("vp", 120, 185) == "other"


class _Cur:
    """cursor ปลอม: เก็บ INSERT · ตอบ query รายงานจาก rows ที่เก็บ"""

    def __init__(self, has_filled=True):
        self.rows, self.has_filled, self._sql, self._params = [], has_filled, "", None

    def execute(self, sql, params=None):
        s = sql.strip()
        self._sql, self._params = s, params
        if s.startswith("INSERT"):
            if "filled" in s and not self.has_filled:
                raise RuntimeError("column filled does not exist")
            p = list(params) + ([None] if len(params) == 9 else [])
            self.rows.append(p)

    def _ts(self):
        return datetime.utcnow() - timedelta(days=1)

    def fetchall(self):
        if "COUNT(DISTINCT read_id)" in self._sql:
            return [(m, 1) for m in {r[1] for r in self.rows}]
        if "GROUP BY 1, 2, 3" in self._sql:
            agg = {}
            for r in self.rows:
                agg[(r[1], r[2], r[6])] = agg.get((r[1], r[2], r[6]), 0) + 1
            return [(m, f, o, n) for (m, f, o), n in agg.items()]
        if "ORDER BY created_at" in self._sql:
            return [(r[1], r[2], r[3], r[4], r[5], r[6], self._ts()) for r in self.rows]
        return []

    def fetchone(self):
        f = [r for r in self.rows if r[9] is True]
        return (len(f), sum(1 for r in f if r[6] == "ok"), sum(1 for r in self.rows if r[9] is not None))


class TestSamplesAndReport:
    def test_filled_recorded_and_old_schema_fallback(self):
        cur = _Cur()
        n = mo.record_samples(cur, 1, "nikkiso_dbb27", {"uf_removed": 990, "vp": 185}, {"uf_removed": .9, "vp": .6},
                              {"uf_removed": 990, "vp": 185}, "r1", 3, filled=["uf_removed"])
        assert n == 2
        by = {r[2]: r for r in cur.rows}
        assert by["uf_removed"][9] is True and by["vp"][9] is False and by["vp"][4] == .6
        cur2 = _Cur(has_filled=False)
        assert mo.record_samples(cur2, 1, "nikkiso_dbb27", {"vp": 185}, {}, {"vp": 185}, "r2") == 1
        assert cur2.rows[0][9] is None
        cur3 = _Cur()
        mo.record_samples(cur3, 1, "nikkiso_dbb27", {"vp": 185}, {}, {"vp": 185}, "r3")   # client เก่า
        assert cur3.rows[0][9] is None

    def test_report_overall_suggest_errors_trend(self):
        cur = _Cur()
        for i in range(12):
            mo.record_samples(cur, 1, "nikkiso_dbb27", {"uf_rate": 440}, {"uf_rate": 0.95}, {"uf_rate": 440}, f"a{i}", filled=["uf_rate"])
        for i in range(4):
            mo.record_samples(cur, 1, "nikkiso_dbb27", {"uf_rate": 880}, {"uf_rate": 0.75}, {"uf_rate": 800}, f"b{i}", filled=["uf_rate"])
        mo.record_samples(cur, 1, "nikkiso_dbb27", {}, {}, {"bfr": 300}, "c1", filled=[])
        rep = mo.accuracy_report(cur, days=30)
        o = rep["overall"]
        assert o["n"] == 17 and o["ok"] == 12 and o["wrong"] == 4 and o["blank"] == 1
        assert o["filled_precision"] == 0.75 and o["filled_n"] == 16
        f = rep["models"]["nikkiso_dbb27"]["fields"]["uf_rate"]
        assert f["errors"] == {"digit": 4}
        assert f["bands"]["≥90%"]["precision"] == 1.0 and f["bands"]["70–79%"]["ok"] == 0
        assert f["threshold_now"] == 0.7 and f["threshold_suggest"]["threshold"] == 0.8
        assert rep["suggest"] and rep["suggest"][0]["model"] == "nikkiso_dbb27" and rep["suggest"][0]["threshold"] == 0.8
        assert len(rep["trend"]) == 1 and rep["trend"][0]["wrong"] == 4
        mo.set_overrides('{"nikkiso_dbb27:uf_rate": 0.8}')
        rep2 = mo.accuracy_report(cur, days=30)
        assert rep2["suggest"] == [] and rep2["overrides"] == {"nikkiso_dbb27:uf_rate": 0.8}


class TestWiring:
    def test_client_snapshot_and_filled(self):
        mc = open(MC, encoding="utf-8").read()
        assert "function mcSnap(map)" in mc and "L.final || _mcFinal(map)" in mc and "filled: L.filled || []" in mc
        sess = open(SESS, encoding="utf-8").read()
        assert "mcSnap(MC_MAP_IM)" in sess and "mcSnap(MC_MAP_UF)" in sess
        sheet = open(SHEET, encoding="utf-8").read()
        assert "mcSnap(MC_MAP_E)" in sheet

    def test_routes_and_page(self):
        bp = open(os.path.join(ROOT, "hd_module", "blueprint.py"), encoding="utf-8").read()
        assert '/machine-screen/thresholds' in bp and 'mc_conf_overrides' in bp
        init = open(os.path.join(ROOT, "hd_module", "__init__.py"), encoding="utf-8").read()
        assert "hd_ocr_samples ADD COLUMN IF NOT EXISTS filled" in init
        page = open(PAGE, encoding="utf-8").read()
        assert "oaApply" in page and "oaReset" in page and "oaTrend" in page
