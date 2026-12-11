"""11 ธ.ค. 2569: ปุ่ม "บันทึกค่ารอบนี้" ลง Sheet ตามเวลาที่วัดจริง (ไม่ปัดเข้าช่อง 30 นาทีเกิน 5 นาที)"""
import os
import pathlib
from datetime import datetime

os.environ.setdefault("JWT_SECRET", "unit-test-secret-0123456789abcdef")
from hd_module.blueprint import _sheet_time_for_record  # noqa: E402

SRC = (pathlib.Path(__file__).resolve().parents[1] / "hd_module" / "blueprint.py").read_text(encoding="utf-8")
START = datetime(2026, 12, 11, 12, 37)      # 19:37 น. ไทย → ช่องแรก 19:30


class _Cur:
    def __init__(self, slot_sbp):
        self.slot_sbp, self.asked = slot_sbp, None

    def execute(self, sql, params=None):
        self.asked = params

    def fetchone(self):
        slot = self.asked[1]
        return (self.slot_sbp[slot],) if slot in self.slot_sbp else None


def _t(hh, mm):
    return datetime(2026, 12, 11, hh - 7, mm)


def test_doctor_case_1938_is_not_rounded_back_to_1930():
    assert _sheet_time_for_record(_Cur({}), 1, START, _t(19, 38)) == "19:38"


def test_within_5_min_of_empty_slot_uses_the_slot():
    assert _sheet_time_for_record(_Cur({}), 1, START, _t(20, 2)) == "20:00"
    assert _sheet_time_for_record(_Cur({"20:00": None}), 1, START, _t(19, 55)) == "20:00"


def test_slot_that_already_has_bp_is_never_overwritten():
    assert _sheet_time_for_record(_Cur({"20:00": 110}), 1, START, _t(20, 4)) == "20:04"


def test_far_from_slot_gets_its_own_row():
    assert _sheet_time_for_record(_Cur({}), 1, START, _t(19, 44)) == "19:44"
    assert _sheet_time_for_record(_Cur({}), 1, START, _t(20, 16)) == "20:16"


def test_intra_record_uses_the_true_time_rule():
    body = SRC.split("def intra_record(session_id):")[1].split("\n@hd_bp.route")[0]
    assert "_sheet_time_for_record(cur, session_id, started, rec_ts)" in body
    assert "_slot_for_started(started, rec_ts)" not in body
