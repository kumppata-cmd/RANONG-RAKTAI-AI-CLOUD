"""3 ธ.ค. 2569 — แพทย์แจ้ง "เปิดดูใบรายการยาไม่ได้ · ดึงรูปยาจาก LINE ไม่ได้" """
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hd_module import medications as meds  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TPL = os.path.join(ROOT, "hd_module", "templates")


def _read(name):
    with open(os.path.join(TPL, name), encoding="utf-8") as fh:
        return fh.read()


def test_med_list_pdf_button_sends_token():
    s = _read("hd_dashboard.html")
    assert "medications/pdf\\',\\'_blank\\')" not in s          # ปุ่มเดิมที่ไม่มี token
    m = re.search(r"function openMedListPdf\(\)\{(.*?)\n\}", s, re.S)
    assert m and "medications/pdf?token=" in m.group(1) and "getHdToken()" in m.group(1)
    assert 'onclick="openMedListPdf()"' in s


def test_sync_button_sends_hn_and_keeps_report():
    s = _read("hd_dashboard.html")
    m = re.search(r"function syncMedPhotos\(docId\)\{(.*?)\n\}", s, re.S)
    assert m
    body = m.group(1)
    assert "body = {hn: hn}" in body and "doc_id" in body
    assert "_medDone" not in body                                  # เดิมข้อความหายใน 0.4 วิ


def test_other_api_links_carry_token():
    assert "quality-report.pdf?month='+month+'&token=" in _read("hd_srt_report.html")
    assert "format=csv&token=" in _read("hd_quality.html")
    assert "/image?token='+encodeURIComponent(getHdToken()" in _read("hd_pill_ref.html")


def test_no_window_open_to_protected_api_without_token():
    for name in os.listdir(TPL):
        if not name.endswith(".html"):
            continue
        for line in _read(name).splitlines():
            if re.search(r"window\.open\(\s*\\?'/hd/api/v1/", line):
                assert "token" in line, f"{name}: {line.strip()[:120]}"


def test_thai_when():
    assert meds._thai_when("2026-12-02T17:14:53+00:00") == "2026-12-03 00:14"
    assert meds._thai_when("2026-12-02T03:00:00") == "2026-12-02 10:00"      # naive = UTC (เครื่อง Render)
    assert meds._thai_when("2026-12-02") == "2026-12-02"
    assert meds._thai_when("") == ""


def test_photo_pages_image_and_unknown():
    assert meds._photo_pages("a/b.jpg", b"\xff\xd8abc") == [b"\xff\xd8abc"]
    assert meds._photo_pages("a/b.PNG", b"\x89PNGx") == [b"\x89PNGx"]


def test_photo_pages_bad_pdf_is_empty():
    assert meds._photo_pages("a/b.pdf", b"not a pdf") == []


class _DI:
    def __init__(self, docs):
        self._docs = docs

    def _ensure_fresh(self):
        pass


def test_patient_rx_docs_filters():
    from datetime import datetime, timedelta
    t = lambda d: (datetime.now() - timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%S")  # noqa: E731
    docs = [
        {"document_id": "a1", "category": "rx", "patient_hn_folder": "123_x", "submitted_at": t(1)},
        {"document_id": "a2", "category": "medication", "patient_hn_folder": "HN123", "submitted_at": t(5)},
        {"document_id": "a3", "category": "lab", "patient_hn_folder": "123_x", "submitted_at": t(1)},
        {"document_id": "a4", "category": "rx", "patient_hn_folder": "999_y", "submitted_at": t(1)},
        {"document_id": "a5", "category": "rx", "patient_hn_folder": "123_x", "submitted_at": t(1), "hidden": True},
        {"document_id": "a6", "category": "rx", "patient_hn_folder": "123_x", "submitted_at": t(200)},
    ]
    got = [d["document_id"] for d in meds.patient_rx_docs(_DI(docs), "123")]
    assert got == ["a1", "a2"]
    assert meds.patient_rx_docs(None, "123") == []
    assert meds.patient_rx_docs(_DI(docs), "") == []


def test_no_storage_returns_thai_error():
    out = meds.sync_med_photos_for_hn(None, None, None, "123")
    assert out["error"] and out["read"] == 0
