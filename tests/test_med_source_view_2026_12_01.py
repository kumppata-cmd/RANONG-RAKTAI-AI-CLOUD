"""1 ธ.ค. 2569 — 🖼 ใบยาในกล่องรอหมอเปิดเป็นจอดำ → resolve sheet:<read_id> + ตัวดูกลาง (ขยาย/ลาก/หมุน/บอกเหตุผล)"""
import os

from hd_module import blueprint as bp

ROOT = os.path.join(os.path.dirname(__file__), "..")
T = lambda n: open(os.path.join(ROOT, "hd_module", "templates", n), encoding="utf-8").read()  # noqa: E731


class _Idx:
    _docs = [{"document_id": "aa11bb22ccdd"}, {"document_id": "aa11bb99eeff"}, {"document_id": "cc33dd44eeff"}]

    def _ensure_fresh(self):
        pass


def test_doc_by_ref_exact_prefix_ambiguous():
    di = _Idx()
    assert bp._doc_by_ref(di, "AA11BB22CCDD")["document_id"] == "aa11bb22ccdd"
    assert bp._doc_by_ref(di, "cc33dd44")["document_id"] == "cc33dd44eeff"
    assert bp._doc_by_ref(di, "aa11bb") is None          # กำกวม = ไม่เดา
    assert bp._doc_by_ref(di, "cc33") is None            # สั้นเกิน
    assert bp._doc_by_ref(None, "x") is None


def test_brief_read_hides_patient_name():
    b = bp._brief_read({"form": "hospital", "header": {"name": "นายลับ", "date": "1/12/69"},
                        "items": [{"name": "Losartan", "strength": "100 mg", "sig_text": "pc"}, "junk", {"name": ""}]})
    assert b == {"form": "hospital", "date": "1/12/69", "items": ["Losartan 100 mg pc"]}
    assert bp._brief_read(None) is None


def test_viewer_wired():
    v = T("_doc_viewer.html")
    assert "window.hdDocView" in v and "pointermove" in v and "history.pushState" in v and "application/json" in v
    ib = T("hd_pending_inbox.html")
    assert '{% include "_doc_viewer.html" %}' in ib and "ibMedView(' + m.id + ')" in ib and "function ibMedView" in ib
    db = T("hd_dashboard.html")
    assert '{% include "_doc_viewer.html" %}' in db and "medSrcView(" in db and "window.open(\\'/hd/api/v1/medications/source/" not in db
    src = open(os.path.join(ROOT, "hd_module", "blueprint.py"), encoding="utf-8").read()
    assert '"/medications/source/<path:doc_id>"' in src and 'startswith("sheet:")' in src
