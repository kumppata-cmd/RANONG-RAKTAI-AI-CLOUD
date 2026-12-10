"""10 ธ.ค. 2569 — แดชบอร์ดเตียงเร็วขึ้น (⚙️ beds_batch · ค่าเริ่ม off = ทำงานแบบเดิมทุกอย่าง)

ปัญหา (วัดจริง 10 ธ.ค.): /dashboard/beds ใช้ ~3.3 วิ เมื่อมี 19 เตียง เพราะถามฐานข้อมูล "ทีละเตียง"
หลายสิบคำถามต่อเตียง (ความดัน, UF, IDH, ลายนิ้วมือ IDH, alert, ตัวกรอง, heparin …) — หลายร้อยรอบต่อคำขอ

วิธีแก้: ไม่แตะตรรกะเดิมเลย — ครอบ cursor ด้วย BatchCursor
  • โค้ดเดิมยังเรียก cur.execute(sql, (session_id,)) เหมือนเดิมทุกบรรทัด
  • ครั้งแรกที่เห็น sql หนึ่ง ๆ ตัวครอบจะรัน sql "ตัวเดิม" ให้ครบทุกเตียงในรอบเดียว
    (JOIN LATERAL — ฐานข้อมูลรัน query เดิมทีละเตียงเอง จึงได้ผลเท่าเดิมทั้ง ORDER BY / LIMIT)
    แล้วเก็บผลไว้ตอบครั้งถัดไปจากหน่วยความจำ
  • คีย์ของผลที่เก็บ = (sql, ค่าพารามิเตอร์ครบชุด) → ตอบจากที่เก็บเฉพาะเมื่อ "คำถามเดียวกันเป๊ะ"
    เดารูปแบบผิด = แค่ไม่ได้เร็วขึ้น ไม่มีทางได้คำตอบของเตียงอื่น
  • รวมรอบไม่ได้/ล้ม = ส่งต่อ cursor จริงตามเดิม (สาย autocommit — ล้มแล้วไม่ค้าง transaction)

อ่านอย่างเดียว · ไม่มีชื่อ/HN ใน log
"""
import logging
import re

logger = logging.getLogger(__name__)

SWITCH = "beds_batch"
MAX_BATCH_TRIES = 2          # ต่อ 1 sql — กันวนรวมรอบซ้ำ ๆ เมื่อเดารูปแบบไม่ตรง
_PH = re.compile(r"%%|%s|%\(")
# query หลักของลายนิ้วมือ IDH: คอลัมน์แรก = รหัสรอบเก่าที่จะถูกถามต่อทีละรอบ → เก็บเป็นชุดคีย์ชุดที่สอง
_PAST_MARK = "s.status = 'completed' AND (%s IS NULL OR s.id <> %s)"


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _build(sql, kinds):
    """แทน %s ตามลำดับด้วยคอลัมน์ของชุดคีย์ (kinds: 's' | 'p' | 'k' | None=ค่าคงที่ คง %s ไว้) → sql ใน LATERAL หรือ None"""
    out, i, pos = [], 0, 0
    for m in _PH.finditer(sql):
        tok = m.group(0)
        if tok == "%(":
            return None
        out.append(sql[pos:m.start()])
        pos = m.end()
        if tok == "%%":
            out.append("%%")
            continue
        if i >= len(kinds):
            return None
        k = kinds[i]
        out.append("%s" if k is None else "_b." + k)
        i += 1
    if i != len(kinds):
        return None
    out.append(sql[pos:])
    return "".join(out)


class BatchCursor:
    """ครอบ cursor ของ psycopg2 — ดูคำอธิบายหัวไฟล์ · ใช้ได้เฉพาะสาย autocommit"""

    def __init__(self, cur, pairs):
        """pairs: [(session_id, patient_id|None)] ของเตียงที่มีรอบ"""
        self._cur = cur
        self._pairs = [(int(s), (int(p) if p is not None else None)) for s, p in pairs]
        self._pid = dict(self._pairs)
        self._past = []                 # รหัสรอบเก่า (ลายนิ้วมือ IDH)
        self._past_set = set()
        self._cache = {}                # (sql, params) → [rows]
        self._tries = {}                # sql → จำนวนครั้งที่รวมรอบ
        self._dead = set()              # sql ที่รวมรอบไม่ได้
        self._buf = None                # ผลที่กำลังตอบจากที่เก็บ (None = ใช้ cursor จริง)
        self._i = 0
        self.real = 0                   # จำนวนรอบที่ไปถึงฐานข้อมูลจริง
        self.served = 0                 # จำนวนคำถามที่ตอบจากที่เก็บ

    # ── ส่วนที่โค้ดเดิมเรียก ──
    def execute(self, sql, params=None):
        key = self._key(sql, params)
        if key is not None:
            rows = self._cache.get(key)
            if rows is None and self._batch(sql, key[1]):
                rows = self._cache.get(key)
            if rows is not None:
                self._buf, self._i = rows, 0
                self.served += 1
                return None
        self._buf = None
        self.real += 1
        if params is None:
            return self._cur.execute(sql)
        return self._cur.execute(sql, params)

    def fetchone(self):
        if self._buf is None:
            return self._cur.fetchone()
        if self._i < len(self._buf):
            self._i += 1
            return self._buf[self._i - 1]
        return None

    def fetchall(self):
        if self._buf is None:
            return self._cur.fetchall()
        out = list(self._buf[self._i:])
        self._i = len(self._buf)
        return out

    def fetchmany(self, size=None):
        if self._buf is None:
            return self._cur.fetchmany(size) if size is not None else self._cur.fetchmany()
        n = size or 1
        out = list(self._buf[self._i:self._i + n])
        self._i += len(out)
        return out

    def __iter__(self):
        if self._buf is None:
            return iter(self._cur)
        return iter(self.fetchall())

    @property
    def rowcount(self):
        return self._cur.rowcount if self._buf is None else len(self._buf)

    def __getattr__(self, name):        # อย่างอื่นทั้งหมด = cursor จริง
        return getattr(self._cur, name)

    # ── ภายใน ──
    def _key(self, sql, params):
        try:
            if not isinstance(sql, str) or not isinstance(params, (tuple, list)) or not params or len(params) > 6:
                return None
            if sql in self._dead or not sql.lstrip()[:6].upper() == "SELECT" or ";" in sql or "_b." in sql:
                return None
            if not any(_is_int(v) for v in params):
                return None
            for v in params:
                if not (v is None or _is_int(v) or isinstance(v, (str, float))):
                    return None
            return (sql, tuple(params))
        except Exception:  # noqa: BLE001
            return None

    def _plan(self, params, retry=False):
        """→ (kinds, universe) หรือ None · universe 'sp' = ทุกเตียง (รหัสรอบ, รหัสผู้ป่วย) · 'k' = รหัสรอบเก่า"""
        ints = [v for v in params if _is_int(v)]
        sid = next((v for v in ints if v in self._pid), None)
        if sid is not None and retry and len(params) == 1 and any(p == sid for _, p in self._pairs):
            sid = None                  # ครั้งแรกตีความเป็นรหัสรอบแล้วไม่ตรง → ลองเป็นรหัสผู้ป่วย
        if sid is not None:
            pid = self._pid.get(sid)
            kinds = []
            for v in params:
                if _is_int(v) and v == sid:
                    kinds.append("s")
                elif _is_int(v) and pid is not None and v == pid:
                    kinds.append("p")
                else:
                    kinds.append(None)
            return kinds, "sp"
        # ถามด้วยรหัสผู้ป่วยอย่างเดียว (เช่น ตัวกรอง) — ใช้ได้เมื่อรหัสนั้นเป็นของเตียงใดเตียงหนึ่ง
        pids = {p for _, p in self._pairs if p is not None}
        if len(params) == 1 and params[0] in pids:
            return ["p"], "sp"
        if len(params) == 1 and params[0] in self._past_set:
            return ["k"], "k"
        return None

    def _batch(self, sql, params):
        if self._tries.get(sql, 0) >= MAX_BATCH_TRIES:
            return False
        plan = self._plan(params, retry=self._tries.get(sql, 0) > 0)
        if not plan:
            return False
        kinds, uni = plan
        self._tries[sql] = self._tries.get(sql, 0) + 1
        inner = _build(sql.strip(), kinds)
        if not inner:
            self._dead.add(sql)
            return False
        consts = [v for v, k in zip(params, kinds) if k is None]
        try:
            if uni == "sp":
                keys = self._pairs
                head = "unnest(%s::bigint[], %s::bigint[]) WITH ORDINALITY AS _b(s, p, o)"
                args = [[s for s, _ in keys], [p for _, p in keys]]
            else:
                keys = [(k,) for k in self._past]
                head = "unnest(%s::bigint[]) WITH ORDINALITY AS _b(k, o)"
                args = [[k for (k,) in keys]]
            self.real += 1
            self._cur.execute(
                "SELECT _b.o, _t.* FROM " + head +
                " CROSS JOIN LATERAL (SELECT ROW_NUMBER() OVER () AS _rn, _q.* FROM (" + inner + ") _q) _t"
                " ORDER BY _b.o, _t._rn", args + consts)
            got = {}
            for r in self._cur.fetchall():
                got.setdefault(int(r[0]), []).append(tuple(r[2:]))
            for idx, kv in enumerate(keys, start=1):
                if uni == "sp":
                    s, p = kv
                    it = iter(consts)
                    full = tuple(s if k == "s" else p if k == "p" else next(it) for k in kinds)
                else:
                    full = (kv[0],)
                self._cache[(sql, full)] = got.get(idx, [])
            if uni == "sp" and _PAST_MARK in sql:
                for rows in got.values():
                    for r in rows:
                        if r and _is_int(r[0]) and r[0] not in self._past_set and r[0] not in self._pid:
                            self._past_set.add(r[0])
                            self._past.append(r[0])
            return True
        except Exception as e:  # noqa: BLE001 — รวมรอบไม่ได้ = ถามทีละเตียงตามเดิม
            self._dead.add(sql)
            logger.warning("beds_batch: fall back to per-bed query (%s)", type(e).__name__)
            return False


class CountCursor:
    """ไม่รวมรอบ — แค่นับจำนวนรอบ (ใช้ตอนเทียบแบบเดิมกับแบบใหม่)"""

    def __init__(self, cur):
        self._cur = cur
        self.real = 0
        self.served = 0

    def execute(self, sql, params=None):
        self.real += 1
        if params is None:
            return self._cur.execute(sql)
        return self._cur.execute(sql, params)

    def __iter__(self):
        return iter(self._cur)

    def __getattr__(self, name):
        return getattr(self._cur, name)


def wrap(cur, conn, session_ids):
    """→ BatchCursor หรือ cur เดิม (เมื่อไม่มีเตียง / สายไม่ใช่ autocommit / อ่านรหัสผู้ป่วยไม่ได้)"""
    try:
        sids = [int(s) for s, _ in session_ids]
        if len(sids) < 2 or not getattr(conn, "autocommit", False):
            return cur
        cur.execute("SELECT id, patient_id FROM hd_sessions WHERE id = ANY(%s)", (sids,))
        pid = {r[0]: r[1] for r in cur.fetchall()}
        return BatchCursor(cur, [(s, pid.get(s)) for s in sids])
    except Exception as e:  # noqa: BLE001
        logger.warning("beds_batch: wrap failed (%s)", type(e).__name__)
        return cur


def diff_paths(a, b, path="", out=None, limit=40):
    """ตำแหน่งที่ต่างกันของ 2 ผลลัพธ์ (เฉพาะชื่อช่อง ไม่มีค่า → ไม่มีข้อมูลผู้ป่วย)"""
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b), key=str):
            if k not in a or k not in b:
                out.append(f"{path}.{k} (มีฝั่งเดียว)")
            else:
                diff_paths(a[k], b[k], f"{path}.{k}", out, limit)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(f"{path} (จำนวนต่าง)")
        else:
            for i, (x, y) in enumerate(zip(a, b)):
                diff_paths(x, y, f"{path}[{i}]", out, limit)
    elif a != b:
        out.append(path or "(root)")
    return out
