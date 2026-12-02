"""2 ธ.ค. 2569 — ตรวจกำยาจากบ้าน: "ระบบตอบไม่ทัน" ทุกครั้ง → max_tokens 1200 ไม่พอกับรุ่นใหม่ (JSON ขาด)"""
import json

from hd_module import pill_check as pc


class _R:
    def __init__(self, payload, code=200):
        self.status_code, self._p, self.text = code, payload, json.dumps(payload)

    def json(self):
        return self._p


def test_uses_4000_tokens_and_parses():
    seen = {}

    def post(b):
        seen["body"] = json.loads(b)
        return _R({"content": [{"type": "text", "text": '{"verdict":"ok","pills_seen":2,"confidence":0.9}'}], "stop_reason": "end_turn"})
    r = pc.analyze(b"\xff\xd8fake", [{"drug": "Losartan", "dose": "50 mg", "tabs": 1}], post_fn=post, api_key="k", model_id="m")
    assert seen["body"]["max_tokens"] == 4000
    assert r.get("verdict") == "ok" and r.get("pills_seen") == 2, r


def test_truncated_reported_separately():
    r = pc.analyze(b"\xff\xd8fake", [], post_fn=lambda b: _R({"content": [{"type": "text", "text": '{"verdict":"o'}], "stop_reason": "max_tokens"}),
                   api_key="k", model_id="m")
    assert r == {"error": "truncated"}
    r = pc.analyze(b"\xff\xd8fake", [], post_fn=lambda b: _R({"error": {"type": "authentication_error"}}, 401), api_key="k", model_id="m")
    assert r == {"error": "api:401"}
