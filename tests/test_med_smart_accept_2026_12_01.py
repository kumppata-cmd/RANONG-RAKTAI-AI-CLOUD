"""1 ธ.ค. 2569 — กล่องรอหมอ: ✅ รับยาเทียบยาเดิม (ไม่สร้างยาซ้ำ) · รับทราบรายการพยาบาลแก้ได้จริง · รับทั้งใบไม่ข้าม "อาจซ้ำ" """
import os

from hd_module.blueprint import _med_hard_flag

ROOT = os.path.join(os.path.dirname(__file__), "..")


def test_hard_flag_ignores_duplicate_only():
    assert _med_hard_flag(None) is False
    assert _med_hard_flag("⚠️ อาจซ้ำซ้อนกับรายการเดิม: Nss 100 ml") is False
    assert _med_hard_flag("พร้อมอาหาร; ⚠️ อาจซ้ำซ้อนกับรายการเดิม: Calcium Carbonate 1500 mg") is False
    assert _med_hard_flag("⚠️ อาจซ้ำซ้อนกับรายการเดิม: Gabapentin 100 mg; ⚠️ ปรับขนาดตามการฟอก") is True
    assert _med_hard_flag("ใบยาระบุหยุด (off/#0)") is True
    assert _med_hard_flag("🚨 ผู้ป่วยแพ้ยา: NSAID — ตรวจก่อนสั่ง!") is True
    assert _med_hard_flag("hold ไว้ก่อน") is True


def test_inbox_wiring():
    t = open(os.path.join(ROOT, "hd_module", "templates", "hd_pending_inbox.html"), encoding="utf-8").read()
    assert "/smart-accept" in t and "dry_run: dry" in t and "IB_DONE" in t
    assert "_ibMedApply(hn, { new: [id] }" not in t          # เดิม: เพิ่มใหม่เสมอ → ยาซ้ำ
    bp = open(os.path.join(ROOT, "hd_module", "blueprint.py"), encoding="utf-8").read()
    assert '"/patients/<hn>/medications/<int:oid>/smart-accept"' in bp
    assert '"flagged": _med_hard_flag(r[10])' in bp
