"""2 ธ.ค. 2569 — ตรวจยาซ้ำที่ใช้ชื่อต่างกัน (CaCO3 = Calcium carbonate ฯลฯ)"""
from hd_module import medications as m
from hd_module.drug_synonyms import canon, same_drug, strengths


def test_synonyms_match():
    assert canon("CaCO3") == canon("Calcium Carbonate 1500 mg") == "calcium carbonate"
    assert canon("Sodamint 300 mg") == canon("NaHCO3") == canon("Sodium bicarbonate") == canon("โซดามิ้นท์ 300 มก.")
    assert same_drug("Lasix 40 mg", "Furosemide 500")
    assert same_drug("Eprex 4000 u", "Epiao 4,000 IU") and same_drug("Hema-plus", "epoetin alfa")
    assert same_drug("Losec MUPS 20", "Omeprazole 20 mg")


def test_no_false_merge():
    assert canon("Calcium acetate 667") == "calcium acetate"          # คนละเกลือกับ CaCO3
    assert canon("Calcium gluconate") is None
    assert canon("Ferrous sulfate") is None and canon("Insulin RI") is None and canon("Mixtard") is None
    assert not same_drug("Recormon", "Eprex")                         # epoetin beta ≠ alfa
    assert not same_drug("unknown a", "unknown a")                   # ไม่รู้จัก = ใช้วิธีเดิม


def test_strengths_ignore_formula_digits():
    assert strengths("CaCO3") == () and strengths("CaCO3 1500") == (1500.0,)
    assert strengths("Calciferol (D2) 20,000 u.") == (20000.0,)


def test_medication_keys():
    assert m._drugkey("CaCO3 1500") == m._drugkey("Calcium carbonate 1500 mg")
    assert m._drugkey("Amlodipine 5 mg") == m._drugkey("Amlodipine 10 mg")          # เดิม
    assert m._drugkey("Some Unknown 5 mg") == "someunknown"                           # เดิม
    assert m.same_name("CaCO3 1500", "Calcium carbonate 1500 mg")
    assert not m.same_name("CaCO3 1000", "Calcium carbonate 1500 mg")                 # ขนาดต่าง = ปรับยา
    assert m.same_name("Amlodipine 5 mg", "amlodipine 5 mg")


class _Cur:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, *a):
        pass

    def fetchall(self):
        return self.rows


def test_active_duplicates_and_warning():
    g = m.active_duplicates(_Cur([(1, "CaCO3 1500", "1 tab", "tid"), (2, "Calcium carbonate 1500 mg", "1 tab", "tid"),
                                  (3, "Amlodipine 10 mg", "1", "od")]), 9)
    assert len(g) == 1 and {x["id"] for x in g[0]["items"]} == {1, 2}

    class C2(_Cur):
        def execute(self, sql, params=None):
            self.rows = [(5, "Furosemide 500 mg")] if "drug_name FROM" in sql else [("",)]

        def fetchone(self):
            return ("",)
    w = m.med_warnings(C2([]), 9, "Lasix 40 mg")
    assert any("อาจซ้ำซ้อนกับรายการเดิม: Furosemide" in x for x in w), w
