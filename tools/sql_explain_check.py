"""29 พ.ย. 2569 — ตรวจ SQL ของ hd_module กับสคีมาจริงด้วย PostgreSQL ท้องถิ่น (EXPLAIN ทุกคำสั่ง)

ใช้: python3 tools/sql_explain_check.py [files...]   (ต้องมี psql + DB ที่โหลดสคีมาแล้ว; ดู env PGHOST/PGPORT/PGUSER/PGDATABASE)
วิธี: ดึง string literal ที่ขึ้นต้นด้วย SELECT/INSERT/UPDATE/DELETE/WITH จากไฟล์ → แทน %s ด้วย NULL (cast ตามบริบทง่าย ๆ) →
      EXPLAIN ผ่าน psql → รายงานเฉพาะ error ที่เป็นคอลัมน์/ตาราง/ไวยากรณ์ (ไม่ใช่ค่าพารามิเตอร์)
"""
import ast
import os
import re
import subprocess
import sys

PG = ["psql", "-h", os.environ.get("PGHOST", "/tmp/pgtest"), "-p", os.environ.get("PGPORT", "54329"),
      "-U", os.environ.get("PGUSER", "postgres"), "-d", os.environ.get("PGDATABASE", "hd"), "-v", "ON_ERROR_STOP=1", "-qAt"]
HEAD = re.compile(r"^\s*(SELECT|INSERT|UPDATE|DELETE|WITH)\b", re.I)
IGNORE = ("could not determine data type of parameter", "operator does not exist: ", "invalid input syntax", "null value", "violates",
          "could not determine polymorphic", "argument of AND must be type boolean, not type text", "cannot cast type")


def literals(path):
    src = open(path, encoding="utf-8").read()
    out = []
    tree = ast.parse(src)
    inner = {id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in n.values}
    for node in ast.walk(tree):
        if id(node) in inner:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and HEAD.match(node.value):
            out.append((node.lineno, node.value))
        elif isinstance(node, ast.JoinedStr):            # f-string SQL (IN ({ids}) etc.)
            parts = []
            for v in node.values:
                if isinstance(v, ast.Constant):
                    parts.append(str(v.value))
                else:
                    parts.append("0")
            s = "".join(parts)
            if HEAD.match(s):
                out.append((node.lineno, s))
    return out


def prep(sql):
    s = sql.replace("%%", "%")
    # casts by light context
    s = re.sub(r"=\s*ANY\(%s\)", "= ANY(ARRAY[0])", s)
    s = re.sub(r"%s\s*\|\|\s*' days'", "'1 days'", s)
    s = s.replace("%s", "NULL")
    return s


def run(sql):
    r = subprocess.run(PG + ["-c", "EXPLAIN " + sql], capture_output=True, text=True)
    return r.returncode == 0, (r.stderr or "").strip()


def main(files):
    bad = 0
    for f in files:
        for ln, sql in literals(f):
            ok, err = run(prep(sql))
            if ok:
                continue
            if any(x in err for x in IGNORE):
                continue
            bad += 1
            print(f"✗ {f}:{ln}: {err.splitlines()[0][:160]}")
            print("   " + " ".join(sql.split())[:200])
    print(f"checked {len(files)} files · problems: {bad}")
    return bad


if __name__ == "__main__":
    fs = sys.argv[1:] or [os.path.join("hd_module", x) for x in ("auto_mm.py", "shadow_clone.py", "order_bridge.py", "msg_budget.py", "line_bridge.py")]
    sys.exit(1 if main(fs) else 0)
