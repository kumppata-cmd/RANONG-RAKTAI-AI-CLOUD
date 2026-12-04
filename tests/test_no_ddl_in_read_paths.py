"""3 ธ.ค. 2569 (แพทย์อนุมัติข้อ 4 · หลังเหตุ 502 ตอน 08:17 / 12:52)
ห้ามคำสั่งสร้าง/แก้โครงตาราง (CREATE TABLE/INDEX · ALTER TABLE) ในทางอ่าน — ตารางใหม่ต้องสร้างตอนบูต
(hd_module/__init__ fixes หรือ migrations) เหตุ: DDL ในคำขออ่านที่ไม่ commit → ตารางไม่เกิดจริง และคำขอพร้อมกัน
รอ lock ของกันและกันจนเธรดหมด → 502

กติกา:
1) ทุก route ที่รับ GET ใน hd_module/blueprint.py ห้ามมี DDL ในตัวฟังก์ชัน — ยกเว้นรายการเดิม KNOWN (หน้าตั้งค่าที่ใช้น้อย
   ตารางมีอยู่แล้ว CREATE IF NOT EXISTS จึงไม่ทำอะไร) · เพิ่ม route GET ใหม่ที่มี DDL = เทสต์ล้ม
2) ฟังก์ชันทางอ่านที่แดชบอร์ด/โพลใช้บ่อย (HOT) ห้ามมี DDL เลย
"""
import ast
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DDL = re.compile(r"\b(CREATE\s+(UNIQUE\s+)?(TABLE|INDEX)|ALTER\s+TABLE)\b", re.I)

# GET routes ที่มี DDL อยู่แล้วก่อน 3 ธ.ค. 2569 (หน้าคุณภาพ/ตั้งค่า ใช้น้อย) — ห้ามเพิ่ม · ย้ายไปบูตแล้วลบออกจากรายการได้
KNOWN = {"get_checklist", "get_staff_registry", "get_equipment", "get_water_quality",
         "get_incidents", "list_sop_files", "get_self_assessment"}

# ทางอ่านที่ถูกเรียกถี่ (แดชบอร์ดเตียง · ป้าย · สรุปเช้า · ลิงก์เช็คอิน)
HOT = [
    ("hd_module/blueprint.py", "_bed_dashboard_impl"),
    ("hd_module/blueprint.py", "bed_dashboard"),
    ("hd_module/attendance.py", "day_map"),
    ("hd_module/attendance.py", "exists"),
    ("hd_module/order_ack.py", "exists"),
    ("hd_module/pre_hd_reminder.py", "link_sent_hns"),
    ("hd_module/order_ack.py", "find_same"),               # 4 ธ.ค. 2569: ทางเช็คอินผู้ป่วย (สาธารณะ)
    ("hd_module/order_ack.py", "run_checkin_reminders"),
    ("hd_module/order_ack.py", "close_by_ref"),
    ("hd_module/checkin_digest.py", "collect"),
    ("hd_module/checkin_board.py", "collect"),               # 4 ธ.ค. 2569: กระดานเช็คอิน (อ่านอย่างเดียว)
]


def _src(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def _functions(src):
    tree = ast.parse(src)
    lines = src.splitlines()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node, "\n".join(lines[node.lineno - 1:node.end_lineno])


def _is_get_route(node):
    for d in node.decorator_list:
        if isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "route":
            methods = [k for k in d.keywords if k.arg == "methods"]
            if not methods:
                return True
            vals = [e.value for e in getattr(methods[0].value, "elts", []) if isinstance(e, ast.Constant)]
            if "GET" in vals:
                return True
    return False


def test_no_new_get_route_runs_ddl():
    offenders = {n.name for n, body in _functions(_src("hd_module/blueprint.py"))
                 if _is_get_route(n) and DDL.search(body)}
    new = offenders - KNOWN
    assert not new, f"GET route ใหม่มี DDL (ย้ายไปสร้างตอนบูต): {sorted(new)}"


def test_hot_read_paths_have_no_ddl():
    for rel, name in HOT:
        bodies = [body for n, body in _functions(_src(rel)) if n.name == name]
        assert bodies, f"ไม่พบ {rel}:{name}"
        for body in bodies:
            assert not DDL.search(body), f"{rel}:{name} มี DDL"
            # ensure()/_ensure_*() = ทางสร้างตาราง (เหตุ 3 ธ.ค.: day_map เรียก ensure()) — ทางอ่านห้ามเรียก
            assert not re.search(r"\b_?ensure\w*\(", body.split("\n", 1)[1]), f"{rel}:{name} เรียก ensure()"


def test_phase2_tables_created_at_boot():
    src = _src("hd_module/__init__.py")
    assert "fixes.extend([_att_sql, _oa_sql, _ls_sql])" in src


def test_detector_catches_ddl():
    assert DDL.search('cur.execute("CREATE TABLE IF NOT EXISTS x (id int)")')
    assert DDL.search("ALTER TABLE hd_sessions ADD COLUMN IF NOT EXISTS y INT")
    assert not DDL.search("SELECT * FROM hd_sessions")
