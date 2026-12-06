"""6 ธ.ค. 2569 (แพทย์อนุมัติ) — หมอเงา: คะแนนต่อประเด็น + รายงานประจำเดือน PDF/Excel
ข้อกำหนดของแพทย์: PDF มีชื่อผู้ป่วย · ดาวน์โหลดได้เฉพาะแพทย์ · แพทย์ให้คะแนนคนเดียว · ไม่แตะกฎ/การแจ้งเตือน/server.py
ข้อมูลในเทสเป็นข้อมูลสมมติ"""
import io
import os
import re
from datetime import date

from hd_module import shadow_doc as sd
from hd_module import shadow_report as sr

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as fh:
        return fh.read()


BP, PAGE = _read("hd_module", "blueprint.py"), _read("hd_module", "templates", "hd_shadow.html")


def _row(i, rule, verdict=None, status="ack", sev="med", note="", first=date(2026, 12, 1), hn=None):
    return {"id": i, "hn": hn or f"T{i:03d}", "name": f"ผู้ป่วยทดสอบ {i}", "rule": rule, "rule_th": sr.rule_th(rule), "severity": sev,
            "text": f"ข้อความทดสอบ {i}", "first_seen": first, "last_seen": date(2026, 12, 5), "push_count": 1, "status": status,
            "ack_by": "dr", "note": note, "verdict": verdict, "verdict_by": "dr" if verdict else "", "verdict_at": None}


ROWS = [_row(1, "k_high", "useful"), _row(2, "k_high", "known"), _row(3, "k_high", "wrong", note="ผลเลือดเก่า"),
        _row(4, "hb_low", "useful", sev="high"), _row(5, "hb_low", None, status="open", first=date(2026, 11, 1)),
        _row(6, "missed", "wrong", status="dismissed", note="ย้ายรอบ ไม่ได้ขาด"), _row(7, "missed", None, status="resolved", hn="T006")]


def _rep():
    return {"month": "2026-12", "month_th": sr.month_th("2026-12"), "start": date(2026, 12, 1), "end": date(2026, 12, 31),
            "rows": ROWS, "summary": sr.summarize(ROWS, today=date(2026, 12, 6))}


def test_month_bounds_and_thai_label():
    assert sr.month_bounds("2026-12") == (date(2026, 12, 1), date(2026, 12, 31))
    assert sr.month_bounds("2028-02") == (date(2028, 2, 1), date(2028, 2, 29))
    for bad in ("", None, "2026-13", "2026-1", "12-2026", "2026-12-01", "abcd-ef", "1999-01"):
        assert sr.month_bounds(bad) is None, bad
    assert sr.month_th("2026-12") == "ธ.ค. 2569"


def test_summary_counts_only_rated_findings():
    s = sr.summarize(ROWS, today=date(2026, 12, 6))
    assert s["total"] == 7 and s["patients"] == 6 and s["unrated"] == 2
    o = s["overall"]
    assert (o["rated"], o["useful"], o["known"], o["wrong"]) == (5, 2, 1, 2)
    assert o["accuracy_pct"] == 60 and o["useful_pct"] == 40          # (2+1)/5 · 2/5 — ที่ยังไม่ให้คะแนนไม่ถูกนับ
    assert s["by_status"] == {"open": 1, "ack": 4, "dismissed": 1, "resolved": 1}
    assert s["by_severity"] == {"high": 1, "med": 6, "low": 0}
    assert s["stale_open"] == 1                                          # ยังไม่รับทราบ และพบมาเกิน 14 วัน


def test_per_rule_accuracy_and_review_list():
    s = sr.summarize(ROWS, today=date(2026, 12, 6))
    by = {r["rule"]: r for r in s["rules"]}
    assert (by["k_high"]["n"], by["k_high"]["rated"], by["k_high"]["accuracy_pct"]) == (3, 3, 67)
    assert (by["hb_low"]["n"], by["hb_low"]["rated"], by["hb_low"]["accuracy_pct"]) == (2, 1, 100)
    assert (by["missed"]["rated"], by["missed"]["accuracy_pct"]) == (1, 0)
    assert by["missed"]["wrong_notes"] == ["ย้ายรอบ ไม่ได้ขาด"]
    assert [r["rule"] for r in s["review"]] == ["missed", "k_high"]      # เรียงจากแม่นยำต่ำสุด · กฎที่ไม่มี "ไม่ถูก" ไม่อยู่ในรายการ


def test_no_rating_gives_no_accuracy_number():
    s = sr.summarize([_row(1, "k_high"), _row(2, "hb_low")], today=date(2026, 12, 6))
    assert s["overall"]["accuracy_pct"] is None and s["overall"]["rated"] == 0 and s["review"] == []
    assert sr.summarize([], today=date(2026, 12, 6))["total"] == 0


def test_every_rule_has_a_thai_label():
    src = _read("hd_module", "shadow_doc.py")
    rules = set(re.findall(r'\badd\(\s*f?"([a-z0-9_]+)"', src))
    assert len(rules) >= 20, rules
    assert not (rules - set(sr.RULE_TH)), rules - set(sr.RULE_TH)
    assert sr.rule_th("something_new") == "something_new"               # กฎใหม่ที่ยังไม่มีชื่อไทย → แสดงรหัส ไม่พัง


def test_xlsx_has_summary_and_every_finding_with_name():
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(sr.to_xlsx(_rep())))
    assert wb.sheetnames == ["สรุปตามกฎ", "รายการประเด็น"]
    ws = wb["รายการประเด็น"]
    assert ws.max_row == len(ROWS) + 1
    head = [c.value for c in ws[1]]
    for h in ("HN", "ชื่อผู้ป่วย", "กฎ", "ประเด็น", "สถานะ", "ผลประเมิน", "ประเมินโดย", "เหตุผล / หมายเหตุ"):
        assert h in head, h
    vals = [[c.value for c in r] for r in ws.iter_rows(min_row=2)]
    assert any(v[1] == "ผู้ป่วยทดสอบ 3" and v[10] == sr.VERDICTS["wrong"] and v[12] == "ผลเลือดเก่า" for v in vals)
    rules = {r[1].value: r for r in wb["สรุปตามกฎ"].iter_rows(min_row=6)}
    assert rules["k_high"][7].value == 67 and rules["missed"][6].value == 1


def test_pdf_builds_with_thai_and_patient_names():
    data = sr.to_pdf(_rep(), "dr")
    assert data[:5] == b"%PDF-" and len(data) > 3000
    from pypdf import PdfReader
    text = "".join(p.extract_text() for p in PdfReader(io.BytesIO(data)).pages)
    assert "2569" in text and "T003" in text and "60%" in text


def test_pdf_and_xlsx_build_for_empty_month():
    rep = {"month": "2026-01", "month_th": sr.month_th("2026-01"), "start": date(2026, 1, 1), "end": date(2026, 1, 31), "rows": [],
           "summary": sr.summarize([], today=date(2026, 12, 6))}
    assert sr.to_pdf(rep)[:5] == b"%PDF-" and sr.to_xlsx(rep)[:2] == b"PK"


class _Cur:
    def __init__(self, log):
        self.log, self.rowcount = log, 1

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, q, p=None):
        self.log.append((" ".join(str(q).split()), p))

    def fetchall(self):
        return []


class _Conn:
    def __init__(self):
        self.sql = []

    def cursor(self):
        return _Cur(self.sql)

    def commit(self):
        pass


def test_set_verdict_validates_and_never_touches_status():
    sr._ready["ok"] = True
    try:
        c = _Conn()
        assert sr.set_verdict(c, 5, "great", "dr") == (False, "คะแนนไม่ถูกต้อง") and c.sql == []
        assert sr.set_verdict(c, 5, "wrong", "dr", "ผลเก่า") == (True, None)
        q, p = c.sql[-1]
        assert "SET verdict = %s" in q and "status" not in q and p[0] == "wrong" and p[2] is True and p[3] == "ผลเก่า"
        sr.set_verdict(c, 5, "useful", "dr")
        assert c.sql[-1][1][2] is False                                   # ไม่ส่งเหตุผล → ไม่ทับเหตุผลเดิม
        sr.set_verdict(c, 5, "", "dr")
        assert "verdict = NULL" in c.sql[-1][0]
    finally:
        sr._ready["ok"] = False


def test_columns_are_additive_only():
    assert all(q.startswith("ALTER TABLE hd_shadow_findings ADD COLUMN IF NOT EXISTS") for q in sr.VERDICT_SQL)
    assert "verdict" not in sd.TABLE_SQL                                  # ตารางเดิมไม่ถูกแก้นิยาม
    src = _read("hd_module", "shadow_report.py")
    assert "DELETE" not in src and "DROP" not in src and "push" not in src.replace("push_count", "").lower()


def _route(path):
    m = re.search(r'@hd_bp\.route\("' + re.escape(path) + r'"[^\n]*\n@require_role\(([^)]*)\)', BP)
    assert m, path
    return m.group(1)


def test_report_and_downloads_are_physician_and_admin_only():
    # แพทย์สั่ง 6 ธ.ค. 2569: admin ดาวน์โหลดได้ด้วย (admin = แพทย์เจ้าของระบบ) · พยาบาล/ผู้ตรวจสอบ ไม่ได้
    for p in ("/shadow/report", "/shadow/report.pdf", "/shadow/report.xlsx"):
        assert _route(p).split("#")[0].strip() == '"physician", "admin"', p
    assert BP.count('action="shadow_doc.report_export"') == 2            # ดาวน์โหลดไฟล์ที่มีชื่อผู้ป่วย → audit ทุกครั้ง


def test_verdict_is_physician_admin_only_and_old_ack_unchanged():
    body = BP[BP.index("def shadow_ack(fid):"):BP.index("def _shadow_report(month):")]
    assert 'has_verdict and g.get("hd_role") not in ("physician", "admin")' in body and "403" in body
    assert '_sd.ack(conn, fid, body.get("status", "ack")' in body        # ไม่ส่ง verdict → ทำงานเหมือนเดิม
    assert _route("/shadow/findings/<int:fid>") == '"physician", "admin"'
    assert '"can_rate": g.get("hd_role") in ("physician", "admin")' in BP


def test_page_has_rating_and_report_ui():
    for s in ("sdRate(", "sdVerdict(", "sdReport()", "sdDownload('pdf')", "sdDownload('xlsx')", 'id="sdMonth"', "ข้าม", "sdCanRate"):
        assert s in PAGE, s
    assert "if(sdCanRate && status!=='open'" in PAGE                      # ไม่ใช่แพทย์ → ไม่มีขั้นให้คะแนน หน้าทำงานเหมือนเดิม
    assert 'id="sdRepCard" style="margin-bottom:12px;display:none"' in PAGE
    assert "token=" not in PAGE                                           # ไม่ใส่ token ใน URL ของไฟล์ที่มีชื่อผู้ป่วย


def test_server_py_untouched_by_this_work():
    assert "shadow_report" not in _read("server.py")
