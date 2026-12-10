"""10 ธ.ค. 2569 — คำติชมพยาบาลคนที่ 3 (ก1–ก4 · แพทย์อนุมัติ): สวิตช์ค่าเริ่ม off · ปิด = เหมือนเดิม"""
import os
import re

from hd_module import fluid_given as fg
from hd_module import ui_hub as uh

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NEW = ("vital_slot_time", "weight_edit", "fluid_given")


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


def _tpl(n):
    return _read("hd_module", "templates", n)


BP = _read("hd_module", "blueprint.py")


def _g(flag):
    return "{% if ui is defined and ui and ui." + flag + " %}"


def test_switches_default_off_saveable_and_grouped():
    assert set(NEW) <= set(uh.FLAGS) and all(uh.OFF[k] is False for k in NEW)
    assert '"vital_slot_time", "weight_edit", "fluid_given",' in BP
    st = _tpl("hd_settings.html")
    for k in NEW:
        assert st.count(f'id="setting_{k}"') == 1 and st.count(f"saveSetting('{k}')") == 1 and st.count(f"'{k}'") >= 2
        sel = st[st.index(f'id="setting_{k}"'):]
        sel = sel[:sel.index("</select>")]
        assert sel.index('value="off"') < sel.index('value="on"')


# ── ก1 ──
def test_vital_entry_ts_is_inert_when_switch_off_and_guards_alert_path():
    fn = BP[BP.index("def _vital_entry_ts(cur, session_id, hhmm):"):BP.index("def _process_vital_alerts(")]
    assert fn.index('if not hhmm or not _ui_flags().get("vital_slot_time"):\n            return None, False') < fn.index("cur.execute(")
    assert "SAVEPOINT sp_vts" in fn and "ROLLBACK TO SAVEPOINT sp_vts" in fn        # ไม่ทำให้ transaction ของการบันทึกพัง
    assert "if ts > now + timedelta(minutes=2):" in fn and "pre_ts + timedelta(minutes=1)" in fn
    assert "VITAL_BACKFILL_MIN = 30" in BP
    pv = BP[BP.index("def _process_vital_alerts("):BP.index("# ═══════════ Idempotency")]
    assert "def _process_vital_alerts(cur, session_id, sbp=None, dbp=None, hr=None, spo2=None, temp=None, _line=True):" in pv
    assert pv.index("if created and not _line:") < pv.index("elif created:\n        to_line = created")
    assert "store_alerts(" in pv[:pv.index("if created and not _line:")]                # ย้อนหลัง: ยังสร้างแจ้งเตือนบนหน้าเว็บ
    # Sheet: เวลาช่องส่งเข้าทางกลาง · ปิดสวิตช์ = None (เวลาที่กด)
    assert "_slot_rec, _slot_back = _vital_entry_ts(cur, session_id, slot_time)" in BP
    assert BP.count("recorded_at=_slot_rec)") == 1 and BP.count("_line=not _slot_back)") == 1
    assert BP.count("recorded_at=_qv_ts)") == 1 and BP.count("_line=not _qv_back)") == 1


# ── ก2 ──
def test_sheet_extra_rows_and_quick_bp_time_are_switched():
    sh = _tpl("hd_sheet.html")
    g = _g("vital_slot_time")
    assert sh.count(g) == 2                                                             # การ์ด "เพิ่มแถวระบุเวลาเอง" + openEntryAt
    for name in ("function openEntryAt(){", 'id="extraSlotTime"'):
        i = sh.index(name)
        assert sh.rfind(g, 0, i) > sh.rfind("{% endif %}", 0, i), name                 # อยู่ในบล็อกสวิตช์
    # 10 ธ.ค. เย็น (แพทย์สั่ง: แก้การแสดงผล ไม่มีสวิตช์): แถวเวลาจริง + การเรียง ใช้เสมอ
    for name in ("function sheetSort(){", "std.has(r.slot_time)"):
        i = sh.index(name)
        assert sh.rfind("{% endif %}", 0, i) >= sh.rfind("{% if ", 0, i), name        # ไม่อยู่ในบล็อกสวิตช์ใด
    assert sh.count("sheetData = slots.map(t=>{") == 1
    dash = _tpl("hd_dashboard.html")
    assert dash.count(_g("vital_slot_time")) == 1 and 'id="qvTime"' in dash
    assert "if(_qt && _qt.value) data.time = _qt.value;" in dash                         # เว้นว่าง = คำขอเดิม
    assert "const data = {\n    sbp: sbp,\n    dbp: dbp || null,\n    hr: hr || null,\n  };" in dash


def test_sheet_sort_crosses_midnight():
    # จำลองสูตรเรียงเดียวกับหน้าเว็บ: ช่องหลังเที่ยงคืนต้องมาหลังช่องก่อนเที่ยงคืน
    def mins(t, base):
        h, m = (int(x) for x in t.split(":"))
        v, (bh, bm) = h * 60 + m, (int(x) for x in base.split(":"))
        return v + 1440 if v < bh * 60 + bm - 120 else v
    rows = ["23:30", "00:10", "22:30", "23:42", "00:00", "22:37"]
    assert sorted(rows, key=lambda t: mins(t, "22:30")) == ["22:30", "22:37", "23:30", "23:42", "00:00", "00:10"]
    sh = _tpl("hd_sheet.html")
    assert "if(m < bm - 120) m += 1440;" in sh


# ── ก3 ──
def test_weight_edit_endpoint_guards():
    ep = BP[BP.index('@hd_bp.route("/sessions/<int:session_id>/weights", methods=["PUT"])'):BP.index("def _fluid_table_exists(")]
    assert '@require_role("physician", "nurse", "admin")' in ep
    assert ep.index('if not _ui_flags().get("weight_edit"):') < ep.index("request.get_json")
    assert 'if len(reason) < 3:' in ep and 'if status != "completed":' in ep and "FOR UPDATE" in ep
    assert '(_thai_today() - sd).days > 7 and g.get("hd_role") == "nurse"' in ep
    assert 'action="session.weight_edit"' in ep and "old_values=" in ep and "DELETE" not in ep
    assert "abs(old_uf - derived_old) <= 1" in ep                                        # ค่าจากเครื่องไม่ถูกแตะ
    ses = _tpl("hd_session.html")
    g = _g("weight_edit")
    assert ses.count(g) == 1
    blk = ses[ses.index(g):]
    blk = blk[:blk.index("{% endif %}")]
    for fn in ("function weightEditRender(d){", "function weightEditSave(){", "function weightEditOpen(){"):
        assert fn in blk and fn not in ses.replace(blk, "")
    assert "if(typeof weightEditRender === 'function') weightEditRender(d);" in ses
    assert "if(reason.length < 3)" in blk and "d.status !== 'completed'" in blk


# ── ก4 ──
def test_fluid_clean_and_limits():
    assert fg.clean("NSS", 100) == ("NSS", 100, None, None)
    assert fg.clean(" 50% Glucose ", "50.4", " ตะคริว ") == ("50% Glucose", 50, "ตะคริว", None)
    for bad in ((None, 100), ("", 100), ("NSS", None), ("NSS", "x"), ("NSS", 9), ("NSS", 2001), ("NSS", -5)):
        assert fg.clean(*bad)[3]
    assert fg.clean("ก" * 80, 100)[0] == "ก" * 40 and len(fg.clean("NSS", 100, "น" * 400)[2]) == 200
    assert fg.SWITCH == "fluid_given" and "NSS" in fg.TYPES and "50% Glucose" in fg.TYPES


class Cur:
    def __init__(self, items, uf, goal=None, pre=None, post=None):
        self.items, self.sess, self.sql, self.out = items, (uf, goal, pre, post), [], []

    def execute(self, sql, params=None):
        self.sql.append(sql)
        self.out = list(self.items) if "FROM hd_fluid_given" in sql else [self.sess]

    def fetchall(self):
        return list(self.out)

    def fetchone(self):
        return self.out[0] if self.out else None


def test_fluid_summary_net_uf():
    from datetime import datetime
    t = datetime(2026, 12, 10, 2, 0)
    s = fg.summary(Cur([(1, "NSS", 200, t, "ความดันตก", "in"), (2, "50% Glucose", 50, t, None, "in")], 1800), 7)
    assert s["total_ml"] == 250 and s["uf_ml"] == 1800 and s["net_uf_ml"] == 1550
    assert s["items"][0] == {"id": 1, "type": "NSS", "ml": 200, "at": "2026-12-10T02:00:00Z", "note": "ความดันตก"}
    s = fg.summary(Cur([(1, "NSS", 200, t, None, "in")], 0), 7)
    assert s["uf_ml"] is None and s["net_uf_ml"] is None                                  # ไม่มี UF = ไม่เดา (None ไม่ใช่ 0)
    s = fg.summary(Cur([], 2500), 7)
    assert s["items"] == [] and s["total_ml"] == 0 and s["net_uf_ml"] == 2500 and s["has_any"] is False
    c = Cur([], 0)
    fg.summary(c, 7)
    assert "hidden = FALSE" in c.sql[0]                                                    # รายการที่ยกเลิกไม่นับ
    assert "actual_uf" not in c.sql[1] and "hd_uf_records" in c.sql[1] and "hd_flowsheet" in c.sql[1]   # Total UF เครื่อง = ค่าจากเครื่องเท่านั้น


def test_fluid_doctor_formula_conn_in_out():
    """สูตรแพทย์ 10 ธ.ค.: Total UF เครื่อง = Net UF goal + น้ำเข้า − น้ำออก · ต่อแบบคู่ 200 / ต่อทีละสาย 0 (ค่าตายตัว)"""
    from datetime import datetime
    t = datetime(2026, 12, 10, 2, 0)
    assert fg.CONN == {"paired": 200, "single": 0}
    # ตัวอย่างที่ส่งแพทย์: ต่อแบบคู่ ตั้งเครื่อง 3200 ให้ NSS 200 → น้ำเข้า 400 · Net 2800
    s = fg.summary(Cur([(9, "paired", 200, t, None, "conn"), (1, "NSS", 200, t, None, "in")], 3200, 3200), 7)
    assert (s["conn"], s["base_ml"], s["extra_ml"], s["in_ml"], s["net_uf_ml"], s["net_goal_ml"]) == ("paired", 200, 200, 400, 2800, 2800)
    assert [i["id"] for i in s["items"]] == [1]                                            # แถววิธีต่อสายไม่ปนในรายการน้ำที่ให้เพิ่ม
    # ต่อทีละสาย ตั้งเครื่อง 3000 ให้ NSS 200 → น้ำเข้า 200 · Net 2800
    s = fg.summary(Cur([(9, "single", 0, t, None, "conn"), (1, "NSS", 200, t, None, "in")], 3000, 3000), 7)
    assert (s["conn"], s["base_ml"], s["in_ml"], s["net_uf_ml"]) == ("single", 0, 200, 2800)
    # น้ำออก (ปัสสาวะ 150) บวกกลับ
    s = fg.summary(Cur([(9, "paired", 200, t, None, "conn"), (1, "NSS", 200, t, None, "in"), (2, "ปัสสาวะ", 150, t, None, "out")], 3200, 3200), 7)
    assert s["out_ml"] == 150 and s["net_uf_ml"] == 2950 and [i["type"] for i in s["outs"]] == ["ปัสสาวะ"]
    # เทียบน้ำหนักที่ลดจริง: ต่างเกิน 300 mL → ขึ้นหมายเหตุ · ไม่เกิน → ไม่ขึ้น
    s = fg.summary(Cur([(9, "paired", 200, t, None, "conn")], 3200, 3200, 65.0, 62.5), 7)
    assert s["net_uf_ml"] == 3000 and s["weight_loss_ml"] == 2500 and s["weight_gap_ml"] == -500 and s["weight_flag"] is True
    s = fg.summary(Cur([(9, "paired", 200, t, None, "conn")], 3200, 3200, 65.0, 62.2), 7)
    assert s["weight_gap_ml"] == -200 and s["weight_flag"] is False
    s = fg.summary(Cur([(9, "paired", 200, t, None, "conn")], 0, 3200, 65.0, 62.5), 7)
    assert s["net_uf_ml"] is None and s["weight_flag"] is False                            # ไม่มีค่าจากเครื่อง = ไม่เทียบ
    assert fg.clean_direction(None) == "in" and fg.clean_direction("OUT") == "out" and fg.clean_direction("conn") is None
    ls = dict(fg.lines(fg.summary(Cur([(9, "paired", 200, t, None, "conn"), (1, "NSS", 200, t, None, "in")], 3200, 3200), 7)))
    assert ls["Total UF เครื่อง"] == "3200 mL" and ls["น้ำเข้าระหว่างฟอก"] == "400 mL (ต่อแบบคู่ 200 + NSS 200)" and ls["Net UF"] == "2800 mL"
    assert fg.lines(fg.summary(Cur([], 2500), 7)) == []                                    # ไม่มีอะไรบันทึก = ใบสรุปเหมือนเดิม


def test_fluid_never_deletes_and_never_touches_session_numbers():
    src = _read("hd_module", "fluid_given.py")
    assert "DELETE" not in src.upper().replace("ON DELETE", "") and "UPDATE hd_sessions" not in src
    assert "hidden = TRUE" in src and "hidden_reason" in src
    for route in ('"/sessions/<int:session_id>/fluids", methods=["GET"]', '"/sessions/<int:session_id>/fluids", methods=["POST"]',
                  '"/sessions/<int:session_id>/fluids/<int:fluid_id>/hide", methods=["PUT"]'):
        i = BP.index("@hd_bp.route(" + route)
        assert "_ui_flags().get(_fg.SWITCH)" in BP[i:i + 700]
    ses = _tpl("hd_session.html")
    g = _g("fluid_given")
    assert ses.count(g) == 2 and 'id="fgCard"' in ses and 'id="fgPostLine"' in ses
    assert "if(!sid || !document.getElementById('fgCard')) return;" in ses                # สวิตช์ปิด = ไม่มีการ์ด → ไม่เรียก API
    fn = ses[ses.index("function fgRender(d){"):ses.index("function fgLoad(sid){")]
    assert "esc(it.type)" in fn and "esc(it.note)" in fn                                   # ข้อความพยาบาลพิมพ์ ต้อง escape
    ex = BP[BP.index("def export_session_summary(session_id):"):BP.index("def _vital_entry_ts(")]
    assert 'fluid_html = ""' in ex and 'if _ui_flags().get("fluid_given"):' in ex and "{fluid_html}\n</div>" in ex
    assert "_html.escape(_k)" in ex and "_html.escape(_v)" in ex and "_fg.lines(_fs)" in ex
    i = BP.index('@hd_bp.route("/sessions/<int:session_id>/fluids/conn", methods=["PUT"])')
    assert "_ui_flags().get(_fg.SWITCH)" in BP[i:i + 700] and "UPDATE hd_sessions" not in BP[i:BP.index("def session_fluid_hide(")]
    dash = _tpl("hd_dashboard.html")
    assert dash.count(g) == 2 and 'id="qvFluid"' in dash and "function qvFluidAdd(type, ml){" in dash
    assert "hint" in fn and "set_to_keep" in fn and "net_if_unchanged" in fn             # บอกผล 2 ทาง ไม่ตัดสินใจแทน
