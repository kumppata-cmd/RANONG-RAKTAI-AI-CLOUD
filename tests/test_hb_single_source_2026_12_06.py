"""6 ธ.ค. 2569 (แพทย์อนุมัติ "ชุดเต็ม") — 🩸 Hb ที่วัดจริง ชุดเดียวทุกหน้าใน HD
ปัญหาจากข้อมูลจริง: หน้ารอบฟอกคัดลอก Hb จากแล็บลงทุกรอบ → ถูกนับเป็นผลตรวจใหม่ · มีค่าลงผิด (24, 93) · ESA/สัปดาห์หาร 4 เสมอ ·
TSAT หายเพราะหยิบใบล่าสุดใบเดียว · ผลเหล็กเก่าไม่มีคำเตือน
ข้อกำหนด: ไม่กระทบของเดิม — ทุกผู้เรียกมีทางถอยไปวิธีเดิม · อ่านอย่างเดียว · ไม่แตะ server.py · ข้อมูลในเทสเป็นข้อมูลสมมติ"""
import os
from datetime import date

from hd_module import anemia
from hd_module import hb_source as hs

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as fh:
        return fh.read()


D = date


def _vals(points):
    return [(p["date"], p["hb"], p["src"].split(":")[0]) for p in points]


def test_session_copies_of_lab_value_are_not_counted():
    labs = [(D(2026, 11, 2), 6.5, 20)]
    sess = [(D(2026, 11, 26), 6.5, 19.5, 1), (D(2026, 11, 28), 6.5, 19.5, 2), (D(2026, 12, 1), 6.5, None, 3), (D(2026, 12, 5), 6.5, None, 4)]
    pts, sus = hs.merge(labs, sess)
    assert _vals(pts) == [(D(2026, 11, 2), 6.5, "lab")] and sus == []      # วันที่ = วันเจาะจริง ไม่ใช่วันฟอกล่าสุด


def test_nurse_typed_new_value_in_session_counts_once():
    labs = [(D(2026, 11, 2), 9.0, None)]
    sess = [(D(2026, 11, 20), 9.0, None, 1), (D(2026, 11, 25), 10.2, None, 2), (D(2026, 11, 27), 10.2, None, 3), (D(2026, 11, 30), 10.2, None, 4)]
    pts, _ = hs.merge(labs, sess)
    assert _vals(pts) == [(D(2026, 11, 2), 9.0, "lab"), (D(2026, 11, 25), 10.2, "session")]
    assert pts[1]["src"] == "session:2"


def test_new_lab_with_same_value_is_still_a_real_measurement():
    pts, _ = hs.merge([(D(2026, 10, 1), 10.0, None), (D(2026, 11, 1), 10.0, None), (D(2026, 12, 1), 10.0, None)], [])
    assert len(pts) == 3


def test_lab_wins_over_session_on_same_day_and_duplicate_lab_rows_collapse():
    pts, _ = hs.merge([(D(2026, 12, 1), 9.8, None), (D(2026, 12, 1), 9.8, None)], [(D(2026, 12, 1), 11.0, None, 9)])
    assert _vals(pts) == [(D(2026, 12, 1), 9.8, "lab")]


def test_implausible_values_are_excluded_and_reported():
    labs = [(D(2026, 10, 5), 24, None), (D(2026, 10, 15), 93, None), (D(2026, 11, 2), 6.5, None), (D(2026, 11, 20), 0.9, None)]
    pts, sus = hs.merge(labs, [(D(2026, 11, 26), 6.5, None, 1)])
    assert _vals(pts) == [(D(2026, 11, 2), 6.5, "lab")]
    assert sorted(s["hb"] for s in sus) == [0.9, 24.0, 93.0]
    assert hs.plausible(3) and hs.plausible(20) and not hs.plausible(2.9) and not hs.plausible(20.1) and not hs.plausible(None)


def test_copy_detection_uses_values_before_the_window():
    # แล็บเก่าก่อนช่วงที่ขอ ยังใช้เป็นฐานตัดสินว่าค่าในรอบฟอกเป็นค่าคัดลอก
    labs = [(D(2026, 8, 1), 8.8, None)]
    sess = [(D(2026, 12, 1), 8.8, None, 1), (D(2026, 12, 3), 8.8, None, 2)]
    pts, _ = hs.merge(labs, sess, since=D(2026, 11, 1))
    assert pts == []                                                       # ไม่มีผลใหม่ในช่วง → ไม่มี Hb (เดิม: ดูเหมือนมีผล 3 ธ.ค.)
    pts, _ = hs.merge(labs, sess, since=D(2026, 7, 1), until=D(2026, 8, 31))
    assert len(pts) == 1


def test_session_only_patient_keeps_first_value():
    pts, _ = hs.merge([], [(D(2026, 12, 1), 9.5, None, 1), (D(2026, 12, 3), 9.5, None, 2)])
    assert _vals(pts) == [(D(2026, 12, 1), 9.5, "session")]


def test_source_key_is_unique_per_lab_date():
    assert hs.source_key({"date": D(2026, 11, 2), "src": "lab"}) == "lab:2026-11-02"
    assert hs.source_key({"date": D(2026, 11, 2), "src": "session:77"}) == "session:77"


def test_slope_real_case_no_longer_extreme():
    # เคสจริง (ตัวเลขเท่านั้น): 24 → 6.5 ×5 เคยให้แนวโน้ม −7.38 และคาดการณ์ −0.9
    pts, _ = hs.merge([(D(2026, 10, 5), 24, None), (D(2026, 11, 2), 6.5, None)],
                      [(D(2026, 11, 26), 6.5, None, 1), (D(2026, 11, 28), 6.5, None, 2), (D(2026, 12, 1), 6.5, None, 3), (D(2026, 12, 5), 6.5, None, 4)])
    a = anemia.assess({"hb": 6.5, "hb_points": [(p["date"], p["hb"]) for p in pts], "ferritin": 8, "tsat": 2, "esa_weekly_iu": 8000, "weight": 60})
    assert a["slope"] is None and a["hb_4w"] is None and a["tag"] == "iron_first"


def test_projection_is_clamped_to_possible_range():
    a = anemia.assess({"hb": 6.0, "hb_points": [(D(2026, 11, 1), 12.0), (D(2026, 11, 29), 6.0)], "ferritin": 500, "tsat": 30})
    assert a["hb_4w"] == 3.0
    a = anemia.assess({"hb": 15.0, "hb_points": [(D(2026, 11, 1), 8.0), (D(2026, 11, 29), 15.0)], "ferritin": 500, "tsat": 30})
    assert a["hb_4w"] == 20.0


def test_stale_iron_is_flagged_without_changing_the_group():
    base = {"hb": 8.0, "hb_points": [], "ferritin": 150, "tsat": 13}
    a0, a1 = anemia.assess(dict(base)), anemia.assess(dict(base, iron_stale=True))
    assert a0["tag"] == a1["tag"] == "iron_first" and a0["priority"] == a1["priority"]
    assert "ผลเหล็กเก่ากว่า 3 เดือน" in a1["reasons"] and "ควรตรวจ iron study ซ้ำ" in a1["recommendation"]
    assert "ผลเหล็กเก่ากว่า 3 เดือน" not in a0["reasons"] and a0["recommendation"] == "Hb ต่ำ + ขาดเหล็ก → ให้เหล็ก IV ก่อน (ยังไม่เพิ่ม ESA)"


def test_assess_unchanged_for_normal_inputs():
    a = anemia.assess({"hb": 10.8, "hb_points": [(D(2026, 10, 1), 10.5), (D(2026, 11, 1), 10.8)], "ferritin": 400, "tsat": 30,
                       "esa_weekly_iu": 8000, "weight": 60})
    assert a["tag"] == "ok" and a["recommendation"] == "คงแผนเดิม" and a["eri"] == round(8000 / 60 / 10.8, 1)


def test_every_consumer_has_a_legacy_fallback():
    an, ea, qr, bp = (_read("hd_module", f) for f in ("anemia.py", "esa_autopilot.py", "quality_report.py", "blueprint.py"))
    assert "_legacy_hb_points(cur, ids, since_long)" in an and "def _legacy_hb_points" in an
    assert "_legacy_latest_hb(cur, since)" in ea and "ROLLBACK TO SAVEPOINT esa_hb" in ea
    assert "measured Hb unavailable — legacy path" in qr
    assert bp.count("_measured_hb_month(cur, month, year)") == 3 and bp.count("_measured_hb_hn(cur, hn, 180)") == 2
    assert bp.count("is not None:") >= 4 and "def _measured_hb_month" in bp and "def _measured_hb_hn" in bp
    for name in ("_measured_hb_month", "_measured_hb_hn"):
        body = bp[bp.index("def " + name):bp.index("def " + name) + 900]
        assert "except Exception" in body and "return None" in body, name


def test_reader_is_read_only_and_server_untouched():
    src = _read("hd_module", "hb_source.py")
    for w in ("INSERT", "UPDATE ", "DELETE", "ALTER", "DROP"):
        assert w not in src, w
    assert "hb_source" not in _read("server.py")


def test_autopilot_does_not_repropose_on_the_same_measurement():
    ea = _read("hd_module", "esa_autopilot.py")
    assert "_hbs.source_key(lst[-1])" in ea
    assert "created_at::date >= %s" in ea and "ABS(hb - %s) < 0.05" in ea
    assert "UNIQUE (patient_id, hb_source)" in ea                         # โครงตารางเดิมไม่เปลี่ยน


def test_anemia_page_shows_real_date_source_and_warnings():
    page = _read("hd_module", "templates", "hd_anemia.html")
    for s in ("i.hb_src==='lab'", "i.hb_suspect", "ผลเหล็กเก่า &gt; 3 เดือน", "i.esa_given_n", "i.fer_date", "i.tsat_date", "/hd/labs/${encodeURIComponent(i.hn)}", "__suspect"):
        assert s in page, s
    assert "(ได้จริง ${i.esa_given_rate}%)" in page                        # ทางถอยของข้อความเดิมยังอยู่ (API รุ่นเก่า)


# ── 6 ธ.ค. 2569 (แพทย์สั่ง "ให้ข้อมูลเป็นชุดเดียวกัน"): ค่าเริ่มต้นใช้เฉพาะผลแล็บ — ชุดเดียวกับหน้าที่อ่าน hd_labs
def test_default_is_lab_only_and_typed_values_are_reported_not_lost():
    pts, _ = hs.merge([(D(2026, 11, 2), 9.5, None)], [(D(2026, 11, 20), 9.5, None, 1), (D(2026, 12, 4), 7.0, 21, 2), (D(2026, 12, 5), 7.0, 21, 3)])
    use, typed = hs.split_typed(pts, include_session=False)
    assert _vals(use) == [(D(2026, 11, 2), 9.5, "lab")]
    assert [(t["date"], t["hb"]) for t in typed] == [(D(2026, 12, 4), 7.0)]      # ค่าคัดลอกไม่ใช่ "ค่าที่พิมพ์"
    use, typed = hs.split_typed(pts, include_session=True)
    assert len(use) == 2 and typed == []


def test_typed_values_older_than_latest_lab_are_not_shown():
    pts, _ = hs.merge([(D(2026, 10, 1), 9.0, None), (D(2026, 12, 1), 10.0, None)], [(D(2026, 11, 10), 9.6, None, 1)])
    use, typed = hs.split_typed(pts, include_session=False)
    assert [p["hb"] for p in use] == [9.0, 10.0] and typed == []


class _SetCur:
    def __init__(self, rows=None, fail=False):
        self.rows, self.fail, self.sql = rows or [], fail, []

    def execute(self, q, p=None):
        self.sql.append(q)
        if self.fail and "hd_settings" in q:
            raise RuntimeError("no table")

    def fetchall(self):
        return self.rows


def test_setting_defaults_to_off_and_never_raises():
    assert hs.count_session_typed(_SetCur([])) is False
    assert hs.count_session_typed(_SetCur([("off",)])) is False
    assert hs.count_session_typed(_SetCur([("on",)])) is True
    assert hs.count_session_typed(_SetCur(fail=True)) is False
    assert '"hb_count_session_typed"' in _read("hd_module", "blueprint.py")


def test_anemia_links_iron_orders_and_pending_esa_read_only():
    an, page = _read("hd_module", "anemia.py"), _read("hd_module", "templates", "hd_anemia.html")
    assert "FROM hd_medication_orders" in an and "is_active = TRUE" in an and "status = 'pending'" in an
    assert "SAVEPOINT an5" in an and "SAVEPOINT an6" in an
    for w in ("INSERT", "UPDATE ", "DELETE"):
        assert w not in an, w
    for s_ in ("i.iron_order", "i.esa_pending", "i.hb_typed"):
        assert s_ in page, s_


def test_line_hb_hook_reads_the_same_lab_source():
    lb = _read("hd_module", "line_bridge.py")
    assert "hb_from_hd" in lb and "hd_labs" in lb                          # LINE ติดตามHb (เมื่อเปิดสวิตช์) = ผลแล็บชุดเดียวกัน
