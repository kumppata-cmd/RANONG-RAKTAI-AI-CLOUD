"""Minimal DB-API-ish shim over a persistent `psql` process — for LOCAL verification only (no psycopg2 available offline).

Supports what hd_module code uses: conn.cursor() (context manager), cur.execute(sql, params), fetchall/fetchone/rowcount,
conn.commit()/rollback()/close(), SAVEPOINT/ROLLBACK TO/RELEASE inside one transaction. Each cursor.execute wraps the statement
as `WITH q AS (<stmt>) SELECT row_to_json(q)` when it returns rows (SELECT / ... RETURNING) so values come back typed-ish:
ISO dates/timestamps → date/datetime, numbers → int/float, bools, JSON → dict/list.
NOT for production. psycopg2 remains the real driver.
"""
import io
import json
import re
import subprocess
import threading
import uuid
from datetime import date, datetime
from decimal import Decimal

_TS = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?([+-]\d{2}:?\d{2}|Z)?$")
_D = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class Error(Exception):
    pass


class OperationalError(Error):
    pass


def _adapt(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float, Decimal)):
        return str(v)
    if isinstance(v, datetime):
        return "'" + v.isoformat(sep=" ") + "'::timestamp"
    if isinstance(v, date):
        return "'" + v.isoformat() + "'::date"
    if isinstance(v, (list, tuple)):
        return "ARRAY[" + ",".join(_adapt(x) for x in v) + "]"
    if isinstance(v, dict):
        return "'" + json.dumps(v, ensure_ascii=False, default=str).replace("'", "''") + "'::jsonb"
    s = str(v).replace("'", "''")
    return "'" + s + "'"


def _bind(sql, params):
    if params is None:
        return sql.replace("%%", "%")
    if isinstance(params, dict):
        out = sql
        for k, v in params.items():
            out = out.replace(f"%({k})s", _adapt(v))
        return out.replace("%%", "%")
    parts = sql.split("%s")
    if len(parts) - 1 != len(params):
        raise Error(f"param count mismatch: {len(parts) - 1} placeholders vs {len(params)} params")
    out = parts[0]
    for p, rest in zip(params, parts[1:]):
        out += _adapt(p) + rest
    return out.replace("%%", "%")


class _Pairs(list):
    """ผลจาก object_pairs_hook — ชั้นบนสุดใช้เป็นลำดับคอลัมน์ ชั้นในแปลงกลับเป็น dict"""


def _undo_pairs(v):
    if isinstance(v, _Pairs):
        return {k: _undo_pairs(x) for k, x in v}
    if isinstance(v, list):
        return [_undo_pairs(x) for x in v]
    return v


def _conv(v):
    if isinstance(v, str):
        if _TS.match(v):
            try:
                return datetime.fromisoformat(v.replace("Z", "+00:00"))
            except ValueError:
                return v
        if _D.match(v):
            try:
                return date.fromisoformat(v)
            except ValueError:
                return v
    return v


class Cursor:
    def __init__(self, conn):
        self.conn = conn
        self._rows = []
        self.rowcount = -1
        self.description = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        stmt = _bind(sql, params).strip().rstrip(";")
        head = stmt.lstrip("(").split(None, 1)[0].upper() if stmt else ""
        returns = head in ("SELECT", "WITH") or re.search(r"\bRETURNING\b", stmt, re.I) is not None
        if head in ("SELECT", "WITH"):
            wrapped = f"SELECT row_to_json(_rtj_)::text FROM ({stmt}) _rtj_"
        elif returns:
            wrapped = f"WITH _rtj_ AS ({stmt}) SELECT row_to_json(_rtj_)::text FROM _rtj_"
        else:
            wrapped = stmt
        out, err = self.conn._run(wrapped)
        if err:
            raise Error(err)
        self._rows, self.description = [], None
        if returns:
            rows = []
            keys = None
            for line in out:
                if not line.strip():
                    continue
                # 29 พ.ย. 2569 ค่ำ: เก็บคอลัมน์ชื่อซ้ำ (เช่น COUNT(*) FILTER … 3 ตัว) ให้ครบตามลำดับ — เหมือน psycopg2 จริง
                # (เฉพาะชั้นบนสุด · JSONB ซ้อนใน (nested object) ยังเป็น dict ตามเดิม)
                pairs = json.loads(line, object_pairs_hook=_Pairs)
                if keys is None:
                    keys = [k for k, _ in pairs]
                rows.append(tuple(_conv(_undo_pairs(v)) for _, v in pairs))
            self._rows = rows
            self.description = [(k,) for k in (keys or [])]
            self.rowcount = len(rows)
        else:
            m = re.search(r"\b(?:INSERT \d+|UPDATE|DELETE) (\d+)\b", " ".join(out))
            self.rowcount = int(m.group(1)) if m else -1
        return self

    def copy_expert(self, sql, file):
        """30 พ.ย. 2569: COPY … TO STDOUT → เขียนลง file · COPY … FROM STDIN → อ่านจาก file (รองรับ db_backup)"""
        import re as _re
        if _re.search(r"\bTO\s+STDOUT\b", sql, _re.I):
            lines, err = self.conn._raw(sql)
            if err:
                raise Error(err)
            text = ("\n".join(lines) + "\n") if lines else ""
            if hasattr(file, "mode") and "b" in getattr(file, "mode", "") or isinstance(file, (io.BufferedIOBase, io.RawIOBase)):
                file.write(text.encode("utf-8"))
            else:
                try:
                    file.write(text)
                except TypeError:
                    file.write(text.encode("utf-8"))
            self.rowcount = len(lines)
            return
        data = file.read()
        if isinstance(data, bytes):
            data = data.decode("utf-8")
        _, err = self.conn._raw(sql, payload=data)
        if err:
            raise Error(err)

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def close(self):
        pass


class Connection:
    def __init__(self, dsn_args):
        self._lock = threading.Lock()
        self._p = subprocess.Popen(["psql"] + dsn_args + ["-A", "-t", "-X"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, bufsize=1)
        self.autocommit = False
        self._in_tx = False
        self.closed = False
        self._run("\\set ON_ERROR_STOP 0")
        self._run("\\set VERBOSITY terse")

    def _run(self, stmt):
        mark = "__M_" + uuid.uuid4().hex + "__"
        with self._lock:
            if not self.autocommit and not self._in_tx and not stmt.startswith("\\"):
                self._p.stdin.write("BEGIN;\n")
                self._in_tx = True
            self._p.stdin.write(stmt + ("\n" if stmt.startswith("\\") else ";\n"))
            self._p.stdin.write(f"\\echo {mark} :LAST_ERROR_SQLSTATE :LAST_ERROR_MESSAGE\n\\set LAST_ERROR_SQLSTATE 00000\n\\set LAST_ERROR_MESSAGE ''\n")
            self._p.stdin.flush()
            out = []
            while True:
                line = self._p.stdout.readline()
                if not line:
                    raise OperationalError("psql died")
                if line.startswith(mark):
                    rest = line[len(mark):].strip()
                    code = rest.split(" ", 1)[0]
                    msg = rest[len(code):].strip()
                    break
                out.append(line.rstrip("\n"))
        errs = [o for o in out if o.startswith("ERROR:")]
        err = (errs[-1] if errs else "") or ("" if code in ("00000", "") else f"{code} {msg}")
        if err and stmt.startswith(("SAVEPOINT", "RELEASE", "ROLLBACK TO")):
            pass
        data = [o for o in out if not o.startswith(("ERROR:", "DETAIL:", "HINT:", "LINE ", "NOTICE:", "WARNING:", "BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT", "RELEASE", "SET", "CREATE", "ALTER", "DROP"))]
        return data, err

    def _raw(self, stmt, payload=None):
        """30 พ.ย. 2569: รัน statement แล้วคืนทุกบรรทัด (ไม่กรอง) — ใช้กับ COPY · payload = ข้อมูลสำหรับ COPY FROM STDIN (ปิดด้วย \\.)"""
        mark = "__M_" + uuid.uuid4().hex + "__"
        with self._lock:
            if not self.autocommit and not self._in_tx:
                self._p.stdin.write("BEGIN;\n")
                self._in_tx = True
            self._p.stdin.write(stmt.rstrip().rstrip(";") + ";\n")
            if payload is not None:
                self._p.stdin.write(payload if payload.endswith("\n") else payload + "\n")
                self._p.stdin.write("\\.\n")
            self._p.stdin.write(f"\\echo {mark} :LAST_ERROR_SQLSTATE :LAST_ERROR_MESSAGE\n\\set LAST_ERROR_SQLSTATE 00000\n\\set LAST_ERROR_MESSAGE ''\n")
            self._p.stdin.flush()
            out = []
            while True:
                line = self._p.stdout.readline()
                if not line:
                    raise OperationalError("psql died")
                if line.startswith(mark):
                    rest = line[len(mark):].strip()
                    code = rest.split(" ", 1)[0]
                    msg = rest[len(code):].strip()
                    break
                out.append(line.rstrip("\n"))
        errs = [o for o in out if o.startswith("ERROR:")]
        err = (errs[-1] if errs else "") or ("" if code in ("00000", "") else f"{code} {msg}")
        data = [o for o in out if not o.startswith(("ERROR:", "DETAIL:", "HINT:", "LINE ", "NOTICE:", "WARNING:", "BEGIN", "COPY "))]
        return data, err

    def cursor(self, *a, **k):
        return Cursor(self)

    def commit(self):
        if self._in_tx:
            self._run("COMMIT")
            self._in_tx = False

    def rollback(self):
        if self._in_tx:
            self._run("ROLLBACK")
            self._in_tx = False

    def close(self):
        try:
            self.rollback()
            self._p.stdin.write("\\q\n")
            self._p.stdin.flush()
        except Exception:
            pass
        self.closed = True


def connect(dsn=None, connect_timeout=None, **kw):
    args = ["-h", "/tmp/pgtest", "-p", "54329", "-U", "postgres", "-d", "hd"]
    return Connection(args)


def install():
    """Register this shim as `psycopg2` in sys.modules (local tests only)."""
    import sys
    import types
    m = types.ModuleType("psycopg2")
    m.connect = connect
    m.Error = Error
    m.OperationalError = OperationalError
    m.DatabaseError = Error
    m.IntegrityError = Error
    m.ProgrammingError = Error
    ex = types.ModuleType("psycopg2.extras")
    ex.RealDictCursor = object
    ex.Json = lambda x: x
    ex.execute_values = lambda *a, **k: None
    m.extras = ex
    sys.modules["psycopg2"] = m
    sys.modules["psycopg2.extras"] = ex
    return m
