"""3 ธ.ค. 2569 (แพทย์อนุมัติ "แก้จุดที่ 1 และ 2")
1) ผู้ป่วยกด "ติดต่อเจ้าหน้าที่" → เดิม find_by_line_hash ไม่มี → เจ้าหน้าที่ไม่เคยได้รับ
2) ตอบกลับ LINE 400 (reply token ใช้ไม่ได้) → log เหตุผล + ส่ง push แทน (⚙️ line_reply_fallback_push)"""
import os
import sys

os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "ci-test-dummy-token")
os.environ.setdefault("LINE_CHANNEL_SECRET", "ci-test-dummy-secret")
os.environ.setdefault("ADMIN_SECRET", "ci-test-admin-secret")
os.environ.setdefault("GCS_BUCKET_NAME", "ci-test-bucket")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import server  # noqa: E402


class _Resp:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload
        self.text = str(payload)

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            err = requests.HTTPError(f"{self.status_code}")
            err.response = self
            raise err


@pytest.fixture
def live(monkeypatch):
    """ปิดโหมดทดสอบของ server ชั่วคราว ให้ทางส่ง LINE ทำงานกับ HTTP ปลอม"""
    monkeypatch.setattr(server, "IS_TESTING", False, raising=False)
    monkeypatch.setattr(server, "LINE_CHANNEL_ACCESS_TOKEN", "x", raising=False)
    pushes = []
    monkeypatch.setattr(server, "push_messages", lambda to, msgs: pushes.append((to, msgs)) or True)
    monkeypatch.setattr(server.app, "config", dict(server.app.config))
    server._REPLY_TARGETS.clear()
    return pushes


def _post_returning(resp):
    calls = []

    def _post(url, headers=None, data=None, timeout=None):
        calls.append(url)
        return resp
    return _post, calls


def test_reply_ok_no_push(monkeypatch, live):
    post, _ = _post_returning(_Resp(200, {}))
    monkeypatch.setattr(server.http_requests, "post", post)
    server._remember_reply_target("tok1", {"type": "user", "userId": "Uabc"})
    server.reply_message("tok1", "สวัสดี")
    assert live == []


def test_invalid_token_falls_back_to_push_same_user(monkeypatch, live):
    post, _ = _post_returning(_Resp(400, {"message": "Invalid reply token"}))
    monkeypatch.setattr(server.http_requests, "post", post)
    server._remember_reply_target("tok2", {"type": "user", "userId": "Uabc"})
    server.reply_message("tok2", "ผลแล็บเข้าแล้ว")
    assert live == [("Uabc", [{"type": "text", "text": "ผลแล็บเข้าแล้ว"}])]


def test_group_token_pushes_to_group(monkeypatch, live):
    post, _ = _post_returning(_Resp(400, {"message": "Invalid reply token"}))
    monkeypatch.setattr(server.http_requests, "post", post)
    server._remember_reply_target("tok3", {"type": "group", "groupId": "Cgrp", "userId": "Unurse"})
    server.reply_line_message("tok3", {"type": "flex", "altText": "x", "contents": {}})
    assert live and live[0][0] == "Cgrp"


def test_other_400_does_not_push(monkeypatch, live):
    post, _ = _post_returning(_Resp(400, {"message": "The request body has 1 error(s)"}))
    monkeypatch.setattr(server.http_requests, "post", post)
    server._remember_reply_target("tok4", {"type": "user", "userId": "Uabc"})
    server.reply_message("tok4", "x")
    assert live == []


def test_switch_off_keeps_old_behaviour(monkeypatch, live):
    post, _ = _post_returning(_Resp(400, {"message": "Invalid reply token"}))
    monkeypatch.setattr(server.http_requests, "post", post)
    server.app.config["HD_SETTING_FN"] = lambda k, d=None: "off" if k == "line_reply_fallback_push" else d
    server._remember_reply_target("tok5", {"type": "user", "userId": "Uabc"})
    server.reply_with_quick_reply("tok5", "x", [{"label": "a", "text": "a"}])
    assert live == []


def test_unknown_token_no_push(monkeypatch, live):
    post, _ = _post_returning(_Resp(400, {"message": "Invalid reply token"}))
    monkeypatch.setattr(server.http_requests, "post", post)
    server.reply_flex_with_quick_reply("never-seen", {"type": "flex", "altText": "x", "contents": {}}, [])
    assert live == []


def test_reply_target_store_is_bounded(monkeypatch):
    server._REPLY_TARGETS.clear()
    monkeypatch.setattr(server, "_REPLY_TARGETS_MAX", 50)
    for i in range(80):
        server._remember_reply_target(f"t{i}", {"userId": f"U{i}"})
    assert len(server._REPLY_TARGETS) <= 50
    assert server._reply_fallback_target("t79") == "U79"
    server._remember_reply_target("", {"userId": "U"})
    server._remember_reply_target("t", None)


def test_line_error_message_has_no_payload_text():
    import requests
    e = requests.HTTPError("400")
    e.response = _Resp(400, {"message": "Invalid reply token"})
    assert server._line_error_message(e) == "Invalid reply token"
    assert server._line_error_message(Exception("x")) == ""


class _P:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def test_contact_staff_label_uses_hn_registry(monkeypatch):
    monkeypatch.setattr(server.hn_registry, "get_by_owner",
                        lambda h: _P(clinic_hn="63202", hospital_hn="", display_name="คุณเอ") if h == "h1" else None)
    monkeypatch.setattr(server.master_registry, "match_hn", lambda hn: _P(patient_name="นายเอ ทดสอบ"))
    assert server._contact_staff_patient_label("h1") == " (นายเอ ทดสอบ HN 63202)"
    assert server._contact_staff_patient_label("nobody") == ""
    assert server._contact_staff_patient_label("") == ""


def test_contact_staff_label_never_raises(monkeypatch):
    def boom(h):
        raise RuntimeError("gcs down")
    monkeypatch.setattr(server.hn_registry, "get_by_owner", boom)
    assert server._contact_staff_patient_label("h1") == ""


def test_old_missing_method_no_longer_called():
    src = open(server.__file__, encoding="utf-8").read()
    assert "master_registry.find_by_line_hash(" not in src
    assert not hasattr(server.master_registry, "find_by_line_hash")


@pytest.mark.parametrize("text", ["ติดต่อเจ้าหน้าที่ ปวดหัวมาก", "ฉุกเฉิน เหนื่อยหอบ"])
def test_contact_staff_end_to_end_reaches_staff(monkeypatch, text):
    sent = []
    monkeypatch.setattr(server, "_staff_line_ids", lambda: ["Ustaff1", "Ustaff2"])
    monkeypatch.setattr(server, "push_message", lambda to, msg: sent.append((to, msg)) or True)
    monkeypatch.setattr(server.hn_registry, "get_by_owner",
                        lambda h: _P(clinic_hn="63202", hospital_hn="", display_name="คุณเอ"))
    monkeypatch.setattr(server.master_registry, "match_hn", lambda hn: None)
    reply = server.handle_search_command(text, "hash-e2e")
    assert reply                                             # ผู้ป่วยได้ข้อความยืนยันเหมือนเดิม
    assert [t for t, _ in sent] == ["Ustaff1", "Ustaff2"]    # เจ้าหน้าที่ได้รับครบ
    assert "HN 63202" in sent[0][1] and "📢 ผู้ป่วยติดต่อ" in sent[0][1]
