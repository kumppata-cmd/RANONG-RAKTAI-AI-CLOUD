"""8 ธ.ค. 2569 — ⚙️ summary_remind_stages: เวลาเตือน "ปล่อยเตียงแล้วยังไม่สรุป Post-HD" (ว่าง = 30,60 แบบเดิม)"""
import os

from hd_module import blueprint as bp

ROOT = os.path.dirname(os.path.dirname(__file__))


def test_default_and_invalid_fall_back_to_old_stages():
    assert bp.SUMMARY_REMIND_STAGES == (30, 60)
    for raw in ("", "   ", "abc", "5", "30,9999", "10,20,30,40", ",,", "-60", "60;120"):
        assert bp.summary_remind_stages(raw) == (30, 60), raw


def test_valid_values():
    assert bp.summary_remind_stages("60") == (60,)
    assert bp.summary_remind_stages(" 120 , 60 ") == (60, 120)
    assert bp.summary_remind_stages("60,60") == (60,)
    assert bp.summary_remind_stages("45.0,90,180") == (45, 90, 180)


def test_setting_read_failure_is_old_behaviour(monkeypatch):
    monkeypatch.setattr(bp, "get_setting_value", lambda k, d="": 1 / 0)
    assert bp.summary_remind_stages() == (30, 60)
    monkeypatch.setattr(bp, "get_setting_value", lambda k, d="": "60")
    assert bp.summary_remind_stages() == (60,)


def test_wiring():
    src = open(os.path.join(ROOT, "hd_module", "blueprint.py"), encoding="utf-8").read()
    fn = src[src.index("def run_pending_summary_reminders"):src.index("def run_morning_brief")]
    assert "stages = summary_remind_stages()" in fn and "SUMMARY_REMIND_STAGES" not in fn
    assert "minutes=stages[0]" in fn and "for s in stages if waited >= s" in fn
    assert "(stage >= 60 or stage == stages[-1])" in fn
    assert '"summary_remind_stages",' in src
    st = open(os.path.join(ROOT, "hd_module", "templates", "hd_settings.html"), encoding="utf-8").read()
    assert 'id="setting_summary_remind_stages" placeholder="30,60"' in st


def test_single_60_skips_the_30_minute_reminder(monkeypatch):
    import sys
    import types
    from datetime import datetime, timedelta
    now = datetime(2026, 12, 8, 3, 0)
    rows_all = [(401, 5, "ก ข", now - timedelta(minutes=35), now.date()), (402, 7, "ค ง", now - timedelta(minutes=75), now.date())]
    seen = {}

    class Cur:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, q, params=()): seen["cut"] = params[0]
        def fetchall(self): return [r for r in rows_all if r[3] <= seen["cut"]]

    class Conn:
        def cursor(self): return Cur()
        def close(self): pass

    monkeypatch.setitem(sys.modules, "psycopg2", types.SimpleNamespace(connect=lambda *a, **k: Conn()))
    monkeypatch.setenv("HD_DATABASE_URL", "postgres://x")
    monkeypatch.setattr(bp, "get_setting_value", lambda k, d="": "60" if k == "summary_remind_stages" else d)
    bp._SUMMARY_REMIND_SENT.clear()
    sent, claimed = [], []
    res = bp.run_pending_summary_reminders(claim_fn=lambda job, day: claimed.append(job) or True, now_utc=now,
                                           push_fn=lambda m: sent.append(m) or True, base_url="https://x.test")
    assert res["sent"] == 1 and claimed == ["sumrem_402_60"]
    assert "เตียง 7" in sent[0] and "75 นาที" in sent[0] and "ปิดรอบอัตโนมัติ" in sent[0]
    bp._SUMMARY_REMIND_SENT.clear()
