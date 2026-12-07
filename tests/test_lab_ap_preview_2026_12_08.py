"""8 ธ.ค. 2569 — ซ้อมกฎ Lab→Order: ต้องอ่านอย่างเดียว · สิทธิ์แพทย์/ผู้ดูแล · ไม่แตะทางเดิม"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(__file__))


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def test_preview_module_has_no_write_statements():
    src = _read("hd_module/lab_ap_preview.py")
    code = "\n".join(line.split("#")[0] for line in src.split('"""', 2)[2].splitlines())   # ตัด docstring หัวไฟล์และคอมเมนต์
    for word in ("INSERT", "UPDATE ", "DELETE", "CREATE ", "ALTER ", "DROP "):
        assert word not in code.upper().replace("CREATE_SQL", ""), word
    assert "conn.commit(" not in code
    assert "SET TRANSACTION READ ONLY" in code and "conn.rollback()" in code
    assert "CREATE_SQL" not in code                      # ไม่สร้างตาราง
    assert "push" not in code.lower() and "line_" not in code.lower()      # ไม่ส่ง LINE


def test_preview_uses_the_same_rule_functions():
    src = _read("hd_module/lab_ap_preview.py")
    for fn in ("lap.evaluate(", "lap._latest_labs(", "lap.hbv_context(", "lap._prev_positive(", "lap.iron_tiers_on(",
               "lap.mbd_table_on(", "lap.pth_tiers_on(", "lap.hbv_table_on(", "lap._DOMAIN_KEYS", "_hs.measured("):
        assert fn in src, fn


def test_route_is_get_and_physician_admin_only():
    bp = _read("hd_module/blueprint.py")
    m = re.search(r'@hd_bp\.route\("/lab-ap/preview", methods=\["GET"\]\)\n@require_role\(([^)]*)\)\ndef lab_ap_preview_now', bp)
    assert m and m.group(1) == '"physician", "admin"'
    block = bp[m.end():bp.index('@hd_bp.route("/esa/plan"')]
    assert "run_lab_autopilot" not in block and "generate(" not in block and "log_action" not in block
    assert "LINE_PUSH" not in block and "str(e)" not in block


def test_generate_is_untouched_by_preview():
    la = _read("hd_module/lab_autopilot.py")
    assert "lab_ap_preview" not in la
    assert 'cur.execute("""INSERT INTO hd_lab_proposals' in la


def test_ui_button_is_separate_from_run_button():
    tpl = _read("hd_module/templates/hd_esa.html")
    assert "/hd/api/v1/lab-ap/preview" in tpl and "lpvRun()" in tpl and 'id="lpvBox"' in tpl
    fn = tpl[tpl.index("async function lpvRun"):tpl.index("function lpvClose")]
    assert "method:'POST'" not in fn and "/lab-ap/run" not in fn and "decide" not in fn
    assert "isLab ? '/hd/api/v1/lab-ap/run'" in tpl       # ปุ่มเดิมยังเรียกทางเดิม


def test_status_labels_cover_all_statuses():
    from hd_module import lab_ap_preview as pv
    assert set(pv.STATUS_TH) == {"new", "pending", "interval", "same_lab"}
