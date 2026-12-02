"""3 ธ.ค. 2569 (แพทย์อนุมัติข้อ 4): ด่านตรวจ OCR ใบแล็บทางเดิม TypeError ทุกใบ · log lab sync พิมพ์คีย์ผิด"""
import logging
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lab_models import LabReport, LabResult  # noqa: E402
from ocr_safety import OcrSafetyValidator  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _report(values):
    return LabReport(source_document_id="doc12345", specimen_date="2026-12-01", extraction_method="regex_ocr",
                     results=[LabResult(analyte=a, value=v, unit=u, reference_range="", confidence=c,
                                        extraction_method="regex_ocr") for a, v, u, c in values])


def test_old_call_was_the_typeerror():
    rep = _report([("potassium", 4.5, "mmol/L", 0.95)])
    try:
        OcrSafetyValidator().validate_report(rep)
        raised = False
    except TypeError:
        raised = True
    assert raised          # = log "OCR validation error: TypeError" บน Render


def test_new_call_works_and_flags_implausible():
    v = OcrSafetyValidator()
    ok = v.validate_report([r.to_dict() for r in _report([("potassium", 4.5, "mmol/L", 0.95)]).results],
                           specimen_date="2026-12-01")
    assert ok["stats"]["total"] == 1
    bad = v.validate_report([r.to_dict() for r in _report([("potassium", 45.0, "mmol/L", 0.95),
                                                           ("potassium", 4.4, "mmol/L", 0.95)]).results],
                            specimen_date="2026-12-01")
    assert bad["requires_review"] is True and "summary" in bad


def test_server_passes_list_and_reads_real_keys():
    src = open(os.path.join(ROOT, "server.py"), encoding="utf-8").read()
    i = src.index("ocr_validator.validate_report(")
    seg = src[i:i + 700]
    assert "[r.to_dict() for r in lab_report.results]" in seg
    assert 'get("requires_review")' in seg and '_validation.get("flags")' not in seg


def test_lab_sync_log_uses_real_keys(monkeypatch, caplog):
    from hd_module import line_bridge
    src = open(line_bridge.__file__, encoding="utf-8").read()
    assert re.search(r'for k in \("inserted", "skipped"', src)
    assert '("synced", "skipped", "error")' not in src
