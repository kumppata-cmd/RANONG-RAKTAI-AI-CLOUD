"""6 ธ.ค. 2569 (แพทย์แจ้ง) — หมอเงา: กด "รับทราบ" แล้วรายการไม่หายจากหน้า ต้องกด "ปิดประเด็น" ถึงจะหาย
สาเหตุ: หมวดเริ่มต้น "ที่ยังเปิดอยู่" ดึงทั้ง open และ ack → แก้: หมวดเริ่มต้นใหม่ "ยังไม่ได้รับทราบ" (เฉพาะ open)
ต้องคงไว้: การติดตาม/เตือนซ้ำ/หายเอง ของรายการที่รับทราบแล้ว ไม่เปลี่ยน · status=open ของ API ความหมายเดิม"""
import os

from hd_module import shadow_doc as sd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with open(os.path.join(ROOT, "hd_module", "templates", "hd_shadow.html"), encoding="utf-8") as fh:
    PAGE = fh.read()


class Conn:
    def __init__(self):
        self.sql = []
        outer = self

        class C:
            def __enter__(s):
                return s

            def __exit__(s, *a):
                return False

            def execute(s, q, p=None):
                outer.sql.append((" ".join(str(q).split()), p))

            def fetchall(s):
                return []
        self._c = C

    def cursor(self):
        return self._c()

    def commit(self):
        pass


def _where(status):
    c = Conn()
    sd.list_findings(c, status)
    q, p = c.sql[-1]
    return q, p


def test_default_view_shows_only_unacknowledged():
    q, p = _where("unack")
    assert "WHERE f.status = 'open'" in q and "IN ('open','ack')" not in q and p == (300,)


def test_existing_filters_keep_their_meaning():
    q, p = _where("open")
    assert "WHERE f.status IN ('open','ack')" in q and p == (300,)          # ที่ยังติดตามอยู่ทั้งหมด (ความหมายเดิม)
    q, p = _where("ack")
    assert "WHERE f.status = %s" in q and p == ("ack", 300)
    q, p = _where("dismissed")
    assert p == ("dismissed", 300)
    q, p = _where("all")
    assert "WHERE" not in q.split("ORDER BY")[0].split("hd_patient_mapping p ON p.id = f.patient_id")[1] and p == (300,)


def test_page_defaults_to_unack_and_buttons_match_status():
    assert PAGE.index('<option value="unack">') < PAGE.index('<option value="ack">') < PAGE.index('<option value="open">')
    # 6 ธ.ค. 2569: ปุ่มย้ายเข้า sdActs(f) (เพิ่มขั้นให้คะแนน) — เงื่อนไขปุ่มตามสถานะคงเดิม
    assert "if(f.status==='open') h += '<button class=\"sd-btn ok\" onclick=\"sdAct('+f.id+',\\'ack\\')\">" in PAGE
    assert "else if(f.status==='ack') h += '<button class=\"sd-btn\" onclick=\"sdAct('+f.id+',\\'open\\')\">↩ ยกเลิกรับทราบ" in PAGE
    assert PAGE.count("sdAct('+f.id+',\\'ack\\')") == 1                      # รายการที่รับทราบแล้ว ไม่มีปุ่ม "รับทราบ" ซ้ำ
    assert "showToast('ไม่สำเร็จ','error')" in PAGE


def test_tracking_of_acknowledged_findings_untouched():
    src = open(os.path.join(ROOT, "hd_module", "shadow_doc.py"), encoding="utf-8").read()
    assert "WHERE status IN ('open','ack') AND last_seen < %s" in src         # หายเอง ยังครอบรายการที่รับทราบแล้ว
    assert 'if status not in ("ack", "dismissed", "open"):' in src
