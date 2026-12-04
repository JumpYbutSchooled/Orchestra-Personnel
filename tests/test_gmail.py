import imaplib
import smtplib
from datetime import datetime

import pytest

from orchestra.emails import EmailError, EmailMessage
from orchestra.gmail import GmailBackend, GmailInbox, clean_app_password, find_ref, parse_message

MSG = EmailMessage(to="ann@x.org", subject="Gala - please reply [ref:ABCD2345]", text="plain body",
                   html="<p>html body</p>", tags={"ref": "ABCD2345"})


class FakeSMTP:
    instances = []

    def __init__(self, fail=None):
        self.fail = fail
        self.logged_in = None
        self.sent = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def login(self, user, pw):
        if self.fail == "auth":
            raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")
        self.logged_in = (user, pw)

    def send_message(self, m):
        if self.fail == "refused":
            raise smtplib.SMTPRecipientsRefused({m["To"]: (550, b"no such user")})
        if self.fail == "limit":
            raise smtplib.SMTPDataError(550, b"5.4.5 Daily user sending limit exceeded")
        self.sent.append(m)
        return {}


def backend(fail=None):
    return GmailBackend("pm@gmail.com", "abcd efgh ijkl mnop", sender_name="Jane Doe",
                        min_interval=0, smtp_factory=lambda: FakeSMTP(fail))


def test_app_password_spaces_removed():
    assert clean_app_password(" abcd efgh\tijkl mnop ") == "abcdefghijklmnop"


def test_send_builds_proper_message():
    FakeSMTP.instances.clear()
    mid = backend().send(MSG)
    smtp = FakeSMTP.instances[-1]
    assert smtp.logged_in == ("pm@gmail.com", "abcdefghijklmnop")
    (m,) = smtp.sent
    assert m["From"] == "Jane Doe <pm@gmail.com>"
    assert m["Reply-To"] == "pm@gmail.com"
    assert m["To"] == "ann@x.org"
    assert "ref-ABCD2345" in m["Message-ID"] and m["Message-ID"] == mid
    assert m.get_body(("plain",)).get_content().strip() == "plain body"
    assert "html body" in m.get_body(("html",)).get_content()


@pytest.mark.parametrize("fail,permanent,config", [("auth", False, True), ("refused", True, False),
                                                    ("limit", False, False)])
def test_send_errors(fail, permanent, config):
    with pytest.raises(EmailError) as e:
        backend(fail).send(MSG)
    assert e.value.permanent is permanent and e.value.config is config


def test_requires_address_and_password():
    with pytest.raises(ValueError):
        GmailBackend("", "x")
    with pytest.raises(ValueError):
        GmailBackend("pm@gmail.com", "")


RAW_REPLY = (b"From: Ann Lee <Ann@X.org>\r\nTo: pm@gmail.com\r\nSubject: Re: Gala - please reply [ref:ABCD2345]\r\n"
             b"Message-ID: <reply1@x.org>\r\nIn-Reply-To: <123.ref-ABCD2345@orchestra-personnel>\r\n"
             b"Date: Thu, 10 Jan 2030 16:00:00 +0000\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n"
             b"Yes please!\r\n\r\nOn Thu, Jan 10, 2030 Jane wrote:\r\n> Gala\r\n")

RAW_EDITED_SUBJECT = RAW_REPLY.replace(b"Subject: Re: Gala - please reply [ref:ABCD2345]", b"Subject: yes")


def test_parse_reply():
    m = parse_message(5, RAW_REPLY, None)
    assert m.from_addr == "ann@x.org"
    assert m.message_id == "<reply1@x.org>"
    assert m.received_at == datetime(2030, 1, 10, 16, 0, 0)
    assert "Yes please!" in m.text
    assert find_ref(m) == "ABCD2345"


def test_ref_found_via_in_reply_to_when_subject_edited():
    m = parse_message(6, RAW_EDITED_SUBJECT, None)
    assert find_ref(m) == "ABCD2345"


class FakeIMAP:
    """Just enough of imaplib.IMAP4_SSL for GmailInbox."""

    def __init__(self, messages, validity=b"42", fail_login=False):
        self.messages = messages      # uid -> raw bytes
        self.validity = validity
        self.fail_login = fail_login
        self.searches = []
        self.readonly = None

    def login(self, user, pw):
        if self.fail_login:
            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")

    def select(self, box, readonly=False):
        self.readonly = readonly
        return "OK", [b"3"]

    def response(self, code):
        return code, [self.validity]

    def uid(self, cmd, *args):
        if cmd == "SEARCH":
            self.searches.append(args)
            crit = args[-1]
            if crit.startswith("UID "):
                lo = int(crit[4:].split(":")[0])
                uids = [u for u in self.messages if u >= lo] or [max(self.messages)]
            else:
                uids = list(self.messages)
            return "OK", [" ".join(map(str, uids)).encode()]
        if cmd == "FETCH":
            out = []
            for u in map(int, args[0].split(",")):
                raw = self.messages[u]
                meta = f'{u} (UID {u} INTERNALDATE "10-Jan-2030 16:05:00 +0000" BODY[] {{{len(raw)}}}'.encode()
                if "HEADER.FIELDS" in args[1]:
                    raw = raw.split(b"\r\n\r\n")[0]
                out.append((meta, raw))
                out.append(b")")
            return "OK", out
        raise AssertionError(cmd)

    def logout(self):
        pass


UNRELATED = (b"From: shop@store.com\r\nSubject: 20% off\r\nMessage-ID: <promo@store>\r\n"
             b"Content-Type: text/plain\r\n\r\nsale\r\n")


def test_inbox_fetches_only_new_reply_messages():
    imap = FakeIMAP({10: UNRELATED, 11: RAW_REPLY})
    box = GmailInbox("pm@gmail.com", "abcdabcdabcdabcd", imap_factory=lambda: imap)
    validity, highest, found = box.fetch_new("", None, datetime(2030, 1, 9))
    assert imap.readonly is True                     # never changes the mailbox
    assert validity == "42" and highest == 11
    assert [m.uid for m in found] == [11]
    assert imap.searches[0][-2:] == ("SINCE", "09-Jan-2030")
    # next time it starts after the last uid, and the always-returned last message is skipped
    validity, highest, found = box.fetch_new("42", 11, datetime(2030, 1, 9))
    assert found == [] and highest == 11
    assert imap.searches[-1][-1] == "UID 12:*"


def test_inbox_rescans_when_uidvalidity_changes():
    imap = FakeIMAP({11: RAW_REPLY}, validity=b"99")
    box = GmailInbox("pm@gmail.com", "abcdabcdabcdabcd", imap_factory=lambda: imap)
    _v, _h, found = box.fetch_new("42", 50, datetime(2030, 1, 9))
    assert len(found) == 1 and imap.searches[0][-2] == "SINCE"


def test_inbox_login_failure_is_config_error():
    box = GmailInbox("pm@gmail.com", "x", imap_factory=lambda: FakeIMAP({}, fail_login=True))
    with pytest.raises(EmailError) as e:
        box.fetch_new("", None, datetime(2030, 1, 9))
    assert e.value.config
