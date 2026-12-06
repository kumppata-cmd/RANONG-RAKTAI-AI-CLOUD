"""6 ธ.ค. 2569 (แพทย์อนุมัติ) — 🎯 แพทย์สั่งปรับ Dry weight → พยาบาลยืนยันที่หน้าเริ่มฟอก → ค่าใหม่เข้าทั้งระบบ
แพทย์สั่ง: "ให้ล็อกการเริ่มฟอกจนกว่าพยาบาลจะกดยืนยัน" · สวิตช์ dw_nurse_confirm ค่าเริ่ม off = ทำงานเหมือนเดิมทุกอย่าง"""
import os
import re

from hd_module import dw_order as dwo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as fh:
        return fh.read()


BP = _read("hd_module", "blueprint.py")


def test_switch_defaults_to_off_and_never_raises():
    assert dwo.is_on(lambda k, d=None: d) is False
    assert dwo.is_on(lambda k, d=None: "off") is False
    assert dwo.is_on(lambda k, d=None: "on") is True

    def boom(k, d=None):
        raise RuntimeError("db down")
    assert dwo.is_on(boom) is False
    assert '"dw_nurse_confirm"' in BP and 'id="setting_dw_nurse_confirm"' in _read("hd_module", "templates", "hd_settings.html")


def test_validate_rules():
    assert dwo.validate(61.5, 62.0) == (61.5, None)
    assert dwo.validate("61.5", None) == (61.5, None)                     # ยังไม่มี DW เดิม → ตั้งค่าแรกได้
    assert dwo.validate("abc", 62)[1]["code"] == "invalid"
    assert dwo.validate(16.5, 62)[1]["code"] == "range"                   # พิมพ์ผิด 16.5 แทน 61.5
    assert dwo.validate(250, 62)[1]["code"] == "range"
    assert dwo.validate(62.0, 62.0)[1]["code"] == "same"
    err = dwo.validate(59.5, 62.0)[1]
    assert err["code"] == "need_confirm_large" and err["from"] == 62.0 and err["to"] == 59.5
    assert dwo.validate(59.5, 62.0, confirm_large=True) == (59.5, None)
    assert dwo.validate(60.0, 62.0) == (60.0, None)                       # ต่าง 2.0 พอดี ไม่ต้องยืนยันซ้ำ


def test_order_text_has_no_patient_name():
    t = dwo.order_text({"from_dw": 62.0, "to_dw": 61.5, "note": "บวม", "ordered_by": "dr", "hn": "T1", "name": "ผู้ป่วยทดสอบ"})
    assert t == "แพทย์สั่งปรับ Dry weight 62.0 → 61.5 kg (บวม) · โดย dr" and "ผู้ป่วยทดสอบ" not in t
    assert "ยังไม่มี → 61.5" in dwo.order_text({"from_dw": None, "to_dw": 61.5, "ordered_by": "dr"})


def test_table_is_additive_and_module_never_deletes():
    src = _read("hd_module", "dw_order.py")
    assert all(q.strip().startswith(("CREATE TABLE IF NOT EXISTS", "CREATE INDEX IF NOT EXISTS")) for q in dwo.SQL)
    assert "DELETE" not in src and "DROP" not in src
    assert "from .dw_order import SQL as _dwo_sql" in _read("hd_module", "__init__.py")


def test_confirm_writes_everything_in_one_place():
    src = _read("hd_module", "dw_order.py")
    body = src[src.index("def confirm("):src.index("def sync_downstream(")]
    assert "UPDATE hd_patient_mapping SET dry_weight" in body and "sync_downstream(cur" in body and "status = 'confirmed'" in body
    assert "status = 'in_progress'" in body and "in_progress" in body      # กำลังฟอกอยู่ → ยืนยันไม่ได้
    sync = src[src.index("def sync_downstream("):src.index("def close(")]
    assert "UPDATE hd_prescriptions SET dry_weight_target" in sync and "supersede_stale" in sync


def test_start_lock_only_when_starting_and_fails_open():
    body = BP[BP.index("def create_session():"):BP.index("def create_session():") + 9000]
    i = body.index("dw_order_pending")
    lock = body[body.index('if init_status == "in_progress":'):i + 200]
    assert "_dw_confirm_on()" in lock and "pending_for(cur, patient_id=patient_id)" in lock and "409" in lock
    assert "dw order lock check skipped" in lock and "_dw_pending = None" in lock      # ตรวจไม่ได้ = ปล่อยผ่าน ไม่ล็อกทั้งคลินิก
    assert 'init_status = "scheduled" if is_schedule else "in_progress"' in body          # การจองล่วงหน้าไม่ถูกล็อก


def test_switch_off_paths_are_untouched():
    dec = BP[BP.index("def dw_decide(pid):"):BP.index("def dw_run_now():")]
    assert dec.index("if _dw_confirm_on():") < dec.index('cur.execute("UPDATE hd_patient_mapping SET dry_weight = %s, updated_at = NOW() WHERE id = %s", (new_dw, patient_id))')
    assert "ใช้ตั้งแต่รอบถัดไป" in dec                                      # ข้อความเดิมของทางเดิมยังอยู่
    ed = BP[BP.index("def edit_patient(hn):"):BP.index("def edit_patient(hn):") + 4500]
    assert '_dw_req = updates.pop("dry_weight") if ("dry_weight" in updates' in ed and "_dw_confirm_on()) else None" in ed
    assert 'return jsonify({"ok": True, "hn": hn, "updated": updates})' in ed
    up = BP[BP.index("def update_patient(hn):"):BP.index("def patients_needs_review():")]
    assert 'g.get("hd_role") in ("physician", "admin") and _dw_confirm_on()' in up     # พยาบาลแก้เอง = เหมือนเดิม
    assert 'elif "dry_weight" in data:' in up


def test_routes_and_roles():
    m = re.search(r'@hd_bp\.route\("/dw/orders/<int:oid>/<action>", methods=\["POST"\]\)\n@require_role\(([^)]*)\)', BP)
    assert m and m.group(1) == '"physician", "nurse", "admin"'
    act = BP[BP.index("def dw_order_action(oid, action):"):BP.index("def dw_decide(pid):")]
    assert 'action == "cancel" and role not in ("physician", "admin")' in act
    assert '"code": "same_user"' in act                                    # ผู้ยืนยันต้องไม่ใช่ผู้สั่ง
    assert "_dw_order_notify_physician(o) if action == \"decline\"" in act


def test_pre_hd_page_has_banner_and_handles_lock():
    page = _read("hd_module", "templates", "hd_session.html")
    for s in ('id="dwOrderBox"', "dwOrderConfirm()", "dwOrderDecline()", "dwOrderCheck(hn);", "if(e && e.dw_order){ dwOrderShow(e.dw_order); }",
              "รับทราบและใช้ค่าใหม่", "ยังไม่ใช้ — แจ้งแพทย์"):
        assert s in page, s
    assert 'id="dwOrderBox" style="display:none' in page                    # ไม่มีคำสั่ง/สวิตช์ปิด = ซ่อน


def test_doctor_pages_handle_large_step_and_message():
    for f in ("hd_patient_list.html", "hd_labs_index.html", "hd_esa.html"):
        page = _read("hd_module", "templates", f)
        assert "need_confirm_large" in page and "confirm_large" in page, f
    esa = _read("hd_module", "templates", "hd_esa.html")
    assert 'id="dwOrders"' in esa and "cancelDwOrder(" in esa and "loadDwOrders()" in esa


def test_server_py_untouched():
    assert "dw_order" not in _read("server.py") and "dw_nurse_confirm" not in _read("server.py")
