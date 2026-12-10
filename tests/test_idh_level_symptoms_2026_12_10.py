"""10 ธ.ค. 2569 — 🟡 ความดันตก "แบบ A" (⚙️ idh_line_level) + ติ๊กอาการ (⚙️ intra_symptoms) · ค่าเริ่ม off ทั้งคู่"""
import os

from hd_module import ui_hub as uh
from hd_module import vital_alerts as va

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


def _tpl(n):
    return _read("hd_module", "templates", n)


def test_rule_a_thresholds():
    q = va.qualifies
    assert q(99, 5) and q(109, 30) and q(105, 45)
    assert not q(110, 60) and not q(109, 29) and not q(100, 20) and not q(130, 33) and not q(140, 26)
    assert q(118, 20, (110, 120, 20)) and not q(121, 50, (110, 120, 20))


def test_examples_from_the_doctor_screenshots_stay_silent():
    for msg in ("SBP ลดลง 33 mmHg จากก่อนฟอก (163 → 130)", "SBP ลดลง 26 mmHg จากก่อนฟอก (166 → 140)",
                "SBP ลดลง 32 mmHg จากก่อนฟอก (164 → 132)", "SBP ลดลง 56 mmHg จากก่อนฟอก (180 → 124)",
                "SBP ลดลง 30 mmHg จากก่อนฟอก (174 → 144)"):
        assert va._msg_qualifies(msg, va.LEVEL_DEFAULT) is False
    assert va._msg_qualifies("SBP ลดลง 52 mmHg จากก่อนฟอก (164 → 112)", va.LEVEL_DEFAULT) is False
    assert va._msg_qualifies("SBP ลดลง 55 mmHg จากก่อนฟอก (164 → 109)", va.LEVEL_DEFAULT) is True
    assert va._msg_qualifies("SBP ลดลง 30 mmHg จากครั้งก่อน (135 → 105)", va.LEVEL_DEFAULT) is True
    assert va._msg_qualifies("SBP ลดลง 30 mmHg จากครั้งก่อน (128 → 105)", va.LEVEL_DEFAULT, pre_sbp=150) is True
    assert va._msg_qualifies("SBP ลดลง 22 mmHg จากครั้งก่อน (127 → 105)", va.LEVEL_DEFAULT, pre_sbp=130) is False
    assert va._msg_qualifies("อ่านไม่ได้", va.LEVEL_DEFAULT) is None


def test_level_cfg_parsing_and_default():
    g = lambda v: (lambda k, d=None: v if k == va.LEVEL_CFG_KEY else d)   # noqa: E731
    assert va.level_cfg(g("")) == (100, 110, 30) and va.level_cfg(g(None)) == (100, 110, 30)
    assert va.level_cfg(g("105,115,25")) == (105, 115, 25) and va.level_cfg(g("105/115/25")) == (105, 115, 25)
    for bad in ("abc", "100,110", "80,110,30", "120,110,30", "100,160,30", "100,110,10", "100,110,90"):
        assert va.level_cfg(g(bad)) == (100, 110, 30)
    assert va.level_enabled(lambda k, d=None: "on") and not va.level_enabled(lambda k, d=None: d)

    def boom(k, d=None):
        raise RuntimeError
    assert va.level_enabled(boom) is False and va.level_cfg(boom) == (100, 110, 30)


class Cur:
    def __init__(self, prior=(), vit=()):
        self.prior, self.vit, self.rows = list(prior), list(vit), []

    def execute(self, sql, params=None):
        self.rows = list(self.vit) if "hd_vital_signs" in sql else list(self.prior)

    def fetchall(self):
        return list(self.rows)


def _a(i, msg, typ="idh", sev="warning"):
    return {"id": i, "alert_type": typ, "severity": sev, "title": "ความดันตก (IDH)", "message": msg}


def test_level_filter_sends_once_per_session_and_passes_other_alerts():
    watch, hit = _a(1, "x (160 → 133)"), _a(2, "x (160 → 106)")
    crit, hr = _a(3, "SBP 85 < 90", "hypotension", "critical"), _a(4, "HR 130", "heart_rate")
    out = va.level_filter(Cur(prior=[(1, watch["message"])]), 9, [watch, crit, hr])
    assert [x["id"] for x in out] == [3, 4]                                   # เฝ้าดูไม่ส่ง · ชนิดอื่นผ่าน
    out = va.level_filter(Cur(prior=[(1, watch["message"]), (2, hit["message"])], vit=[(106, 84), (124, 80), (133, 78)]), 9, [hit])
    assert len(out) == 1 and out[0]["context"] == "แนวโน้ม SBP 133 → 124 → 106 · HR 84" and "context" not in hit
    again = _a(5, "x (160 → 98)")
    assert va.level_filter(Cur(prior=[(2, hit["message"]), (5, again["message"])]), 9, [again]) == []
    odd = _a(6, "ไม่มีตัวเลข")
    assert va.level_filter(Cur(), 9, [odd]) == [odd]                          # อ่านไม่ได้ → ส่ง
    assert va.level_filter(Cur(), 9, []) == [] and va.level_filter(Cur(), 9, [dict(watch, id=None)])[0]["id"] is None


def test_level_escalate_only_for_first_qualifying_alert():
    hit = _a(None, "x (160 → 106)")
    assert va.level_escalate(Cur(prior=[(1, "x (160 → 133)")]), 9, hit, va.LEVEL_DEFAULT, 160) is True
    assert va.level_escalate(Cur(prior=[(1, "x (160 → 104)")]), 9, hit, va.LEVEL_DEFAULT, 160) is False
    assert va.level_escalate(Cur(), 9, _a(None, "x (160 → 133)"), va.LEVEL_DEFAULT, 160) is False
    assert va.level_escalate(Cur(), 9, _a(None, "HR 130", "heart_rate"), va.LEVEL_DEFAULT, 160) is False

    class Bad:
        def execute(self, *a):
            raise RuntimeError
    assert va.level_escalate(Bad(), 9, hit, va.LEVEL_DEFAULT, 160) is False


def test_store_alerts_default_has_no_escalation():
    src = _read("hd_module", "vital_alerts.py")
    assert "def store_alerts(cur, session_id, patient_id, alerts, escalate=None):" in src
    assert "if not (escalate and escalate(a)):\n                    continue" in src
    bp = _read("hd_module", "blueprint.py")
    i = bp.index("def _process_vital_alerts(")
    body = bp[i:bp.index("# ═══════════ Idempotency", i)]
    assert "_lv = None" in body and "if _va0.level_enabled(get_setting_value):" in body
    assert body.count('created = store_alerts(cur, session_id, ctx["patient_id"], alerts)\n') == 1      # ทางเดิมอยู่ครบ
    assert "elif _va.idh_line_enabled(get_setting_value):" in body
    assert "to_line = created" in body[body.index("sp_idh_level"):body.index("elif _va.idh_line_enabled")]  # ตัวกรองพัง → ส่ง


def test_line_message_unchanged_without_context():
    ctx = {"name": "n", "hn": "1", "bed": 2, "session_id": 5}
    base = va.build_line_message(ctx, {"severity": "warning", "title": "t", "message": "m", "id": 9}, "http://x")
    assert "📈" not in base and "📊 m\n🕒 " in base
    with_ctx = va.build_line_message(ctx, {"severity": "warning", "title": "t", "message": "m", "id": 9, "context": "แนวโน้ม"}, "http://x")
    assert "📊 m\n📈 แนวโน้ม\n🕒 " in with_ctx


def test_symptom_alert_rules():
    f = va.symptom_alert
    assert f([], sbp=90, pre_sbp=150) is None and f(["ไม่มีในรายการ"], sbp=90, pre_sbp=150) is None and f("ตะคริว") is None
    a = f(["ตะคริว", "ตะคริว", "หน้ามืด/เวียนหัว"], sbp=128, dbp=70, pre_sbp=160)
    assert a["alert_type"] == "idh_sym" and a["severity"] == "warning" and a["title"] == "ความดันตกมีอาการ — BP 128/70 mmHg"
    assert a["message"] == "อาการ: ตะคริว, หน้ามืด/เวียนหัว · SBP ลดลง 32 mmHg จากก่อนฟอก (160 → 128)"
    assert f(["ตะคริว"], sbp=105, pre_sbp=110)["alert_type"] == "idh_sym"            # SBP < 110 แม้ลดน้อย
    assert f(["ตะคริว"], sbp=140, pre_sbp=150) == {"alert_type": "symptom", "severity": "info",
                                                  "title": "อาการระหว่างฟอก — ตะคริว", "message": "อาการ: ตะคริว · BP 140/- mmHg"}
    r = f(["แน่นหน้าอก"], sbp=150, pre_sbp=150)
    assert r["alert_type"] == "idh_sym" and r["severity"] == "warning" and r["title"] == "อาการระหว่างฟอก — แน่นหน้าอก"
    assert f(["ซึม/ตอบสนองช้า"])["severity"] == "warning" and f(["ตะคริว"])["severity"] == "info"
    assert f(["ตะคริว"], sbp=135, pre_sbp=160, sbp_drop=30)["alert_type"] == "symptom"
    assert set(va.RED_SYMPTOMS) <= set(va.SYMPTOMS) and len(va.SYMPTOMS) == 6


def test_symptom_ui_is_switched_and_untouched_save_requests():
    assert "intra_symptoms" in uh.FLAGS and uh.OFF["intra_symptoms"] is False
    g = "{% if ui is defined and ui and ui.intra_symptoms %}"
    base = _tpl("hd_base.html")
    assert base.count(g) == 1
    blk = base[base.index(g):]
    blk = blk[:blk.index("{% endif %}")]
    for fn in ("hdSymRender", "hdSymPicked", "hdSymSend", "hdSymPost", "HD_SYMPTOMS"):
        assert fn in blk and fn not in base.replace(blk, "")
    for s in va.SYMPTOMS:
        assert f"'{s}'" in blk                                               # รายการชิปตรงกับฝั่ง server
    assert "if(!sessionId || !sym || !sym.length) return;" in blk             # ไม่ติ๊ก = ไม่ส่งอะไร
    for name, box in (("hd_dashboard.html", "qvSym"), ("hd_sheet.html", "eSym"), ("hd_session.html", "imSym")):
        t = _tpl(name)
        assert t.count(g) == 1 and f'id="{box}"' in t[t.index(g):t.index(g) + 160]
        assert "typeof hdSymRender === 'function'" in t                        # สวิตช์ปิด = ไม่มีฟังก์ชัน → ข้าม
    dash = _tpl("hd_dashboard.html")
    body = dash[dash.index("function submitQuickVital(){"):]
    assert "const data = {\n    sbp: sbp,\n    dbp: dbp || null,\n    hr: hr || null,\n  };" in body   # คำขอบันทึก BP เดิมไม่มีช่องอาการ
    ses = _tpl("hd_session.html")
    save = ses[ses.index("function saveIntraRecord(){"):ses.index("function _imMark(")]
    payload = save[save.index("const p = {"):save.index("⚙️ intra_symptoms")]
    assert "window._imSymPick[p.idempotency_key]" in save and "ymptom" not in payload   # คำขอบันทึกเดิมไม่มีช่องอาการ
    bp = _read("hd_module", "blueprint.py")
    ep = bp[bp.index('@hd_bp.route("/sessions/<int:session_id>/intra-symptoms"'):bp.index("# F12: Quick Vital Entry from Dashboard")]
    assert "if not _ui_flags().get(_va.SYMPTOM_SWITCH):\n        return jsonify({\"enabled\": False})" in ep
    assert '@require_role("physician", "nurse", "admin")' in ep
    assert '"idh_line_level", "idh_level_cfg", "intra_symptoms",' in bp
    st = _tpl("hd_settings.html")
    for k in ("idh_line_level", "idh_level_cfg", "intra_symptoms"):
        assert st.count(f'id="setting_{k}"') == 1 and st.count(f"saveSetting('{k}')") == 1 and st.count(f"'{k}'") >= 2
    for k in ("idh_line_level", "intra_symptoms"):
        sel = st[st.index(f'id="setting_{k}"'):]
        sel = sel[:sel.index("</select>")]
        assert sel.index('value="off"') < sel.index('value="on"')
