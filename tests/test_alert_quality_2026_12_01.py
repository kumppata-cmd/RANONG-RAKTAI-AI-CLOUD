"""ช (1 ธ.ค. 2569) — คุณภาพการแจ้งเตือนย้อนหลัง: จัดชนิด · เกณฑ์ผิดปกติ · ข้อเสนอ · wiring"""
import os

from hd_module import alert_quality as aq

ROOT = os.path.join(os.path.dirname(__file__), "..")
CFG = {"severe_sbp": 90, "sbp_drop": 20}


def test_kind_of():
    assert aq.kind_of("hypotension", None, "ความดันต่ำวิกฤต — BP 80/50") == "hypotension"
    assert aq.kind_of("clinical", None, "UF เกินเพดาน + เสี่ยง IDH สูง — นาง ก (HN 1) เตียง 2") == "uf_idh"
    assert aq.kind_of(None, None, "Kidney Twin เสี่ยง IDH สูง — x") == "idh_risk"
    assert aq.kind_of(None, "uf_rate_high", None) == "uf_rate_high"
    assert aq.kind_of(None, None, "ไม่มีการบันทึก ESA — นาง ข (HN 9)") == "ไม่มีการบันทึก ESA"   # ไม่มีชื่อ/HN
    assert aq.kind_of(None, None, None) == "อื่น ๆ"


def test_abnormal_and_idh():
    assert aq.abnormal("hypotension", {"sbp": 85}, 140, CFG) is True
    assert aq.abnormal("hypotension", {"sbp": 110}, 140, CFG) is False
    assert aq.abnormal("idh", {"sbp": 118}, 140, CFG) is True          # ลด 22
    assert aq.abnormal("idh", {"sbp": 130}, 140, CFG) is False
    assert aq.abnormal("heart_rate", {"hr": None}, None, CFG) is None
    assert aq.abnormal("spo2", {"spo2": 90}, None, CFG) is True
    assert aq.is_idh({"sbp": 119}, 140, CFG) and not aq.is_idh({"sbp": 125}, 140, CFG)


def _k(**kw):
    base = {"kind": "idh", "label": "ความดันตก (IDH)", "n": 20, "confirm_rate": None, "confirmed": 0, "transient": 0,
            "no_followup_rate": None, "not_needed_rate": None, "useful": 0, "not_needed": 0, "predictive": False,
            "ppv": None, "came_true": 0, "not_true": 0, "per100": 10, "ack_rate": 1.0}
    base.update(kw)
    return base


def test_suggestions():
    s = aq.suggestions([_k(confirm_rate=0.3, confirmed=3, transient=7, no_followup_rate=0.0)], {}, [])
    assert any("วัดซ้ำทันทีก่อนส่ง LINE" in x["text"] for x in s)
    s = aq.suggestions([_k(not_needed_rate=0.5, useful=3, not_needed=3)], {}, [])
    assert any("alert_severe_sbp" in x["text"] for x in s)
    s = aq.suggestions([_k(kind="idh_risk", predictive=True, ppv=0.2, came_true=1, not_true=4)], {}, [])
    assert any("Kidney Twin" in x["text"] for x in s)
    s = aq.suggestions([], {}, [{"session_id": 1}])
    assert s[0]["level"] == "high"
    assert aq.suggestions([_k(n=3, confirm_rate=0.0, confirmed=0, transient=3)], {}, [])[0]["level"] == "ok"   # n น้อย = ไม่เสนอ


def test_wiring():
    bp = open(os.path.join(ROOT, "hd_module", "blueprint.py"), encoding="utf-8").read()
    assert '"/alerts/quality"' in bp and '"/alert-quality"' in bp
    assert "acknowledged_at = COALESCE(acknowledged_at, NOW())" in bp and "ROLLBACK TO SAVEPOINT ack_fb" in bp
    init = open(os.path.join(ROOT, "hd_module", "__init__.py"), encoding="utf-8").read()
    assert "hd_clinical_alerts ADD COLUMN IF NOT EXISTS feedback" in init
    sess = open(os.path.join(ROOT, "hd_module", "templates", "hd_session.html"), encoding="utf-8").read()
    assert "ackAlert(${a.id},'not_needed')" in sess
    al = open(os.path.join(ROOT, "hd_module", "templates", "hd_alerts.html"), encoding="utf-8").read()
    assert "acknowledgeAlert(${a.id},event,'not_needed')" in al
    base = open(os.path.join(ROOT, "hd_module", "templates", "hd_base.html"), encoding="utf-8").read()
    assert 'href="/hd/alert-quality"' in base
