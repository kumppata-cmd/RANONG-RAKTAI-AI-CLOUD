"""29 พ.ย. 2569 — กันซ้ำ: หน้าใดที่ extends hd_base.html ต้องเรียก hdFetch หลังจาก base นิยามไว้แล้ว
(สคริปต์ของหน้าอยู่ใน {% block extra_js %} ไม่ใช่ใน {% block content %}) — เคส "hdFetch is not defined" บนหน้ารูปอ้างอิงกำยา"""
import glob
import os
import unittest

from jinja2 import Environment, FileSystemLoader, Undefined

TPL = os.path.join(os.path.dirname(__file__), "..", "hd_module", "templates")


class _P(Undefined):
    def __getattr__(self, n):
        return _P()

    def __call__(self, *a, **k):
        return _P()

    def __str__(self):
        return ""

    def __iter__(self):
        return iter([])

    def __bool__(self):
        return False


class ScriptOrder(unittest.TestCase):
    def test_hdfetch_defined_before_first_use(self):
        env = Environment(loader=FileSystemLoader(TPL), undefined=_P)
        bad = []
        for path in sorted(glob.glob(os.path.join(TPL, "*.html"))):
            name = os.path.basename(path)
            src = open(path, encoding="utf-8").read()
            if 'extends "hd_base.html"' not in src or "hdFetch(" not in src:
                continue
            try:
                html = env.get_template(name).render(url_for=lambda *a, **k: "#", g=_P(), session={}, request=_P(),
                                                     patient_hn="1", token="t", valid=True, enabled=True, slot_now="morning", slots=[])
            except Exception as e:  # noqa: BLE001
                bad.append(f"{name}: render {type(e).__name__}")
                continue
            i_def, i_use = html.find("function hdFetch("), html.find("hdFetch(")
            if i_def < 0 or i_use < i_def:
                bad.append(f"{name}: hdFetch used at {i_use} before defined at {i_def} — move page <script> into {{% block extra_js %}}")
        self.assertEqual(bad, [], "\n".join(bad))


if __name__ == "__main__":
    unittest.main()
