"""29 พ.ย. 2569 — ตรวจระบบระหว่างแพทย์เดินทาง: กันบั๊กที่พบกลับมาอีก."""
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
MOD = os.path.join(HERE, "..", "hd_module")
sys.path.insert(0, HERE)
from test_schema_code_consistency import _schema  # noqa: E402


class BedMapUsesLiveEndpoint(unittest.TestCase):
    def test_bedmap_calls_dashboard_beds(self):
        html = open(os.path.join(MOD, "templates", "hd_bedmap.html"), encoding="utf-8").read()
        self.assertIn("/hd/api/v1/dashboard/beds", html)
        self.assertNotIn("/hd/api/v1/dashboard?", html)
        # maps the live payload (status active/pre_hd/done, current_vitals) to what the page renders
        self.assertIn("current_vitals", html)
        self.assertIn("pre_hd", html)


class SingleTableSelectsUseRealColumns(unittest.TestCase):
    """SELECT col, col FROM hd_table (no JOIN / no expressions) must only name columns the schema creates.
    The INSERT/UPDATE guard already exists; this closes the read side for the simple cases
    (the prescription prefill in last-clinical failed silently for weeks because of this)."""

    def test_simple_selects(self):
        tables, code = _schema()
        views = set(re.findall(r"CREATE (?:OR REPLACE )?VIEW (hd_\w+)", code))
        problems = []
        for m in re.finditer(r"SELECT\s+(.*?)\s+FROM\s+(hd_\w+)\s+(?:AS\s+)?(\w+)?\s*(WHERE|ORDER|GROUP|LIMIT|\"|'|\)|;|$)", code, re.S):
            cols_txt, table = m.group(1), m.group(2)
            if table not in tables or table in views or "JOIN" in cols_txt or "(" in cols_txt:
                continue
            for c in cols_txt.replace("\n", " ").split(","):
                c = c.strip()
                if c.startswith(("'", '"')):          # string literal, not a column
                    continue
                if not re.fullmatch(r"(\w+\.)?\w+", c):
                    continue
                name = c.split(".")[-1].lower()
                if name in ("*", "now", "null", "true", "false") or name.isdigit():
                    continue
                if name not in tables[table]:
                    problems.append(f"{table}.{name}")
        self.assertEqual(problems, [], "\n".join(sorted(set(problems))))


if __name__ == "__main__":
    unittest.main()
