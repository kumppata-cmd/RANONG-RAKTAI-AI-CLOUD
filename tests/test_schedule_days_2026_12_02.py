"""2 ธ.ค. 2569 — วันนัดฟอกแบบแยกคำ (บั๊กเดิม LIKE '%พ%' ติดคนนัดวันพฤหัส / '%อ%' ติดวันอาทิตย์)"""
import os

from hd_module.schedule_days import on_day, weekdays

ROOT = os.path.join(os.path.dirname(__file__), "..")


def test_weekdays_forms():
    assert weekdays("จ/พ/ศ") == {0, 2, 4}
    assert weekdays("อ-พฤ-ส") == {1, 3, 5}
    assert weekdays("จพศ") == {0, 2, 4}
    assert weekdays("อพฤส") == {1, 3, 5}
    assert weekdays("อา") == {6}
    assert weekdays("จันทร์ พุธ ศุกร์") == {0, 2, 4}
    assert weekdays("วันอังคาร, วันพฤหัสบดี") == {1, 3}
    assert weekdays("Mon/Wed/Fri") == {0, 2, 4}
    assert weekdays("จ/พ/ศ (3 ครั้ง/สัปดาห์)") == {0, 2, 4}     # 'ส' ใน 'สัปดาห์' ไม่นับ
    assert weekdays("") == set() and weekdays(None) == set()


def test_the_bug():
    assert not on_day("อ/พฤ/ส", 2)        # วันพุธ ≠ คนนัดพฤหัส
    assert not on_day("จ/พ/อา", 1)        # วันอังคาร ≠ คนนัดอาทิตย์
    assert on_day("อ/พฤ/ส", 3) and on_day("จ/พ/อา", 6) and on_day("จ/พ/อา", 2)


def test_no_like_day_letter_left():
    for f in ("patient_engage.py", "morning_brief.py", "group_assistant.py"):
        s = open(os.path.join(ROOT, "hd_module", f), encoding="utf-8").read()
        assert "schedule_days LIKE %s" not in s and "schedule_days ILIKE %s" not in s, f
    b = open(os.path.join(ROOT, "hd_module", "blueprint.py"), encoding="utf-8").read()
    assert b.count("schedule_days ILIKE %s") == 1                # เหลือเฉพาะตัวกรองหน้า "รายชื่อผู้ป่วย" (ค่าเต็ม เช่น จ/พ/ศ)
