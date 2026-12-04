import pytest
import requests

from orchestra.emails import EmailError, EmailMessage, ResendBackend, make_backend


class FakeResponse:
    def __init__(self, status, body=None, headers=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.headers = headers or {}
        self.text = str(self._body)

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def backend(responses, **kw):
    s = FakeSession(responses)
    b = ResendBackend("re_test_key", "Orchestra <personnel@orch.org>", reply_to="pm@orch.org",
                      min_interval=0, session=s, **kw)
    return b, s


MSG = EmailMessage(to="ann@x.org", subject="Hi", text="plain", html="<p>html</p>",
                   idempotency_key="invite-abc", tags={"kind": "invite"})


def test_sends_expected_request():
    b, s = backend([FakeResponse(200, {"id": "email_123"})])
    assert b.send(MSG) == "email_123"
    (call,) = s.calls
    assert call["url"] == "https://api.resend.com/emails"
    assert call["headers"]["Authorization"] == "Bearer re_test_key"
    assert call["headers"]["Idempotency-Key"] == "invite-abc"
    assert call["json"] == {
        "from": "Orchestra <personnel@orch.org>", "to": ["ann@x.org"], "subject": "Hi",
        "text": "plain", "html": "<p>html</p>", "reply_to": "pm@orch.org",
        "tags": [{"name": "kind", "value": "invite"}],
    }


def test_validation_error_is_permanent():
    b, _ = backend([FakeResponse(422, {"message": "Invalid `to` field"})])
    with pytest.raises(EmailError) as e:
        b.send(MSG)
    assert e.value.permanent and "Invalid" in str(e.value)


@pytest.mark.parametrize("status", [500, 503, 401, 403])
def test_server_and_auth_errors_are_retryable(status):
    b, _ = backend([FakeResponse(status, {"message": "nope"})])
    with pytest.raises(EmailError) as e:
        b.send(MSG)
    assert not e.value.permanent


def test_network_error_is_retryable():
    b, _ = backend([requests.ConnectionError("down")])
    with pytest.raises(EmailError) as e:
        b.send(MSG)
    assert not e.value.permanent


def test_rate_limit_waits_and_retries(monkeypatch):
    monkeypatch.setattr("orchestra.emails.time.sleep", lambda s: None)
    b, s = backend([FakeResponse(429, {}, {"retry-after": "1"}), FakeResponse(200, {"id": "ok"})])
    assert b.send(MSG) == "ok"
    assert len(s.calls) == 2


def test_make_backend_requires_config():
    with pytest.raises(ValueError):
        make_backend({"EMAIL_BACKEND": "resend", "RESEND_API_KEY": "", "EMAIL_FROM": "x@y.org"})
    with pytest.raises(ValueError):
        make_backend({"EMAIL_BACKEND": "resend", "RESEND_API_KEY": "k", "EMAIL_FROM": ""})
    assert type(make_backend({"EMAIL_BACKEND": "resend", "RESEND_API_KEY": "k",
                              "EMAIL_FROM": "x@y.org"})).__name__ == "ResendBackend"
    assert type(make_backend({})).__name__ == "ConsoleBackend"
