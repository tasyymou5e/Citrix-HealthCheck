"""Mail and syslog against small servers on this computer."""

from __future__ import annotations

import base64
import email
import re
import socket
import ssl
import subprocess
import threading
from email import policy

import pytest
from psycopg.types.json import Jsonb
from test_reports_data import add_run, real, sample_rows  # noqa: F401
from test_server_kit import kit  # noqa: F401

from app import notify, sites
from app.models import Secret

# ruff: noqa: F811, S603, S607

PASSWORD = "pässword]1"  # noqa: S105


@pytest.fixture(scope="module")
def certificate(tmp_path_factory):
    folder = tmp_path_factory.mktemp("cert")
    key, cert = folder / "key.pem", folder / "cert.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost"]
        + ["-addext", "subjectAltName=DNS:localhost", "-keyout", str(key), "-out", str(cert)],
        check=True,
        capture_output=True,
    )
    return key, cert


class MailServer(threading.Thread):
    """Enough SMTP for smtplib. `refuse` maps the start of a command to the answer."""

    def __init__(self, certificate, tls="none", offer_tls=True, refuse=None, accept_login=True):
        super().__init__(daemon=True)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(certificate[1], certificate[0])
        self.tls, self.offer_tls, self.refuse, self.accept_login = tls, offer_tls, refuse or {}, accept_login
        self.commands, self.messages, self.logins = [], [], []
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.start()

    def run(self):
        try:
            sock, _ = self.listener.accept()
            if self.tls == "tls":
                sock = self.context.wrap_socket(sock, server_side=True)
            self.talk(sock)
        except (OSError, ValueError):
            pass

    def talk(self, sock):
        file = sock.makefile("rwb")

        def say(text):
            file.write(text.encode() + b"\r\n")
            file.flush()

        secure = self.tls == "tls"
        say("220 fake")
        while raw := file.readline():
            text = raw.decode().strip()
            self.commands.append((text, secure))
            verb = text.upper()
            refused = next((a for start, a in self.refuse.items() if verb.startswith(start.upper())), None)
            if refused:
                say(refused)
            elif verb.startswith("EHLO"):
                extra = ["STARTTLS"] if self.offer_tls and not secure else []
                lines = ["fake", *extra, "AUTH PLAIN", "8BITMIME"]
                for i, line in enumerate(lines):
                    say(f"250{' ' if i == len(lines) - 1 else '-'}{line}")
            elif verb == "STARTTLS":
                say("220 go")
                sock = self.context.wrap_socket(sock, server_side=True)
                file, secure = sock.makefile("rwb"), True
            elif verb.startswith("AUTH PLAIN"):
                self.logins.append(base64.b64decode(text.split()[2]).decode())
                say("235 ok" if self.accept_login else f"535 wrong: {text}")
            elif verb == "DATA":
                say("354 go")
                body = b""
                while (part := file.readline()) != b".\r\n":
                    body += part[1:] if part.startswith(b"..") else part
                self.messages.append(email.message_from_bytes(body, policy=policy.default))
                say("250 taken")
            elif verb == "QUIT":
                say("221 bye")
                return
            else:
                say("250 ok")


@pytest.fixture
def trusted(certificate, monkeypatch):
    """The test certificate is trusted, as an organisation's own certificate authority would be."""
    make = ssl.create_default_context
    monkeypatch.setattr(notify.ssl, "create_default_context", lambda: make(cafile=str(certificate[1])))


def save(kit, key, **value):
    kit.sql(
        "INSERT INTO app_settings (key, value) VALUES (%s, %s)"
        " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        key,
        Jsonb(value),
    )


def mail(kit, port, tls="none", **more):
    save(
        kit,
        "mail",
        **{"enabled": True, "host": "localhost", "port": port, "tls": tls, "from": "app@corp.example"}
        | {"to": ["a@corp.example", "b@corp.example"], "format": "both"}
        | more,
    )


def send(kit, run=None):
    with kit.state.db.connection() as conn:
        if run:
            return notify.send_report(conn, kit.settings, run, kit.state.vault)
        return notify.send_test(conn, kit.settings, kit.state.vault)


@pytest.mark.parametrize("tls", ["none", "starttls", "tls"])
def test_a_report_arrives_with_both_files(real, certificate, trusted, tls):
    server = MailServer(certificate, tls)
    mail(real, server.port, tls)
    result = send(real, add_run(real, sample_rows(), kind="demo"))
    server.join(5)
    assert result.sent, result.reason
    message = server.messages[0]
    names = [a.get_filename() for a in message.iter_attachments()]
    assert [n.rsplit(".")[-1] for n in names] == ["html", "docx"]
    assert [f["name"] for f in result.detail["files"]] == names
    assert "Sample data" in message.get_body().get_content()
    assert message["Message-ID"].endswith("@corp.example>") and message["To"].count("@") == 2
    assert {secure for text, secure in server.commands if text.upper().startswith("MAIL")} == {tls != "none"}


@pytest.mark.parametrize("tls", ["starttls", "tls"])
def test_a_certificate_that_is_not_trusted_stops_everything(real, certificate, tls):
    server = MailServer(certificate, tls)
    mail(real, server.port, tls)
    result = send(real)
    assert not result.sent and "certificate" in result.reason
    assert not server.messages


def test_no_fallback_when_starttls_is_not_offered(real, certificate, trusted):
    server = MailServer(certificate, offer_tls=False)
    mail(real, server.port, "starttls")
    result = send(real)
    assert not result.sent and "does not offer" in result.reason and not server.messages


def test_the_password_goes_only_over_tls(real, certificate, trusted, monkeypatch):
    monkeypatch.setattr(sites, "mail_account", lambda conn, vault: ("app", Secret("secret-1")))
    server = MailServer(certificate)
    mail(real, server.port, "none", use_password=True)
    result = send(real)
    assert not result.sent and "never sent without TLS" in result.reason
    assert not server.commands  # not even connected
    server = MailServer(certificate)
    mail(real, server.port, "starttls", use_password=True)
    assert send(real).sent
    assert server.logins == ["\0app\0secret-1"]
    assert all(secure for text, secure in server.commands if text.upper().startswith("AUTH"))


@pytest.mark.parametrize("password", ["secret-1", PASSWORD])
def test_a_refused_password_is_not_in_the_reason(real, certificate, trusted, monkeypatch, password):
    monkeypatch.setattr(sites, "mail_account", lambda conn, vault: ("app", Secret(password)))
    server = MailServer(certificate, "tls", accept_login=False)
    mail(real, server.port, "tls", use_password=True)
    result = send(real)
    assert not result.sent and not server.messages
    encoded = base64.b64encode(f"\0app\0{password}".encode()).decode()
    assert password not in result.reason and encoded not in result.reason


def test_a_missing_password_is_said(real, certificate):
    mail(real, 1, "tls", use_password=True)
    assert send(real) == notify.SendResult(False, "No mail password is saved")


@pytest.mark.parametrize(
    ("refuse", "said"),
    [
        ({"RCPT TO:<b@": "550 no such person"}, "Sent to 1 of 2 recipients. Refused: b@corp.example"),
        ({"RCPT": "550 closed"}, "refused every recipient"),
        ({"MAIL": "550 not you"}, "refused the sender"),
        ({"DATA": "554 spam"}, "refused the message"),
    ],
)
def test_a_refused_message_is_not_called_sent(real, certificate, refuse, said):
    server = MailServer(certificate, refuse=refuse)
    mail(real, server.port)
    result = send(real)
    assert not result.sent and said in result.reason


def test_no_mail_server_and_no_settings(real):
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    mail(real, port)
    assert not send(real).sent and "Could not connect" in send(real).reason
    save(real, "mail", host="")
    assert "not set" in send(real).reason


# Syslog --------------------------------------------------------------------------
LINE = re.compile(
    r"<(\d+)>1 (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z) (\S+) citrix-health \d+ (\S+)"
    r' \[citrixHealth@32473((?: \w+="(?:[^"\\\]]|\\["\\\]])*")+)\] \ufeff(.*)',
    re.S,
)


def syslog(kit, port, protocol, run):
    save(kit, "syslog", enabled=True, host="127.0.0.1", port=port, protocol=protocol)
    with kit.state.db.connection() as conn:
        return notify.send_syslog(conn, kit.settings, run)


def odd_rows():
    return [*sample_rows(), ("site", "XX-9", 'a"b\\c]d', "error", "bad\nline " + "é" * 3000, 1)]


def test_syslog_over_udp(real):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.settimeout(5)
        result = syslog(real, sock.getsockname()[1], "udp", add_run(real, odd_rows()))
        raw = [sock.recv(65535) for _ in range(5)]
    assert result.sent and "UDP does not tell" in result.reason and result.detail["count"] == 5
    found = [LINE.fullmatch(r.decode()) for r in raw]
    assert all(found) and all(len(r) <= 2048 for r in raw)
    assert [int(m[1]) % 8 for m in found] == [6, 3, 3, 4, 5]
    assert found[0][6].startswith("Main: 2 errors and 1 warning were found.")
    odd = next(m for m in found if m[4] == "XX-9")
    assert 'entity="a\\"b\\\\c\\]d"' in odd[5] and "bad line" in odd[6] and odd[6].endswith("...")


def test_syslog_over_tcp(real):
    got = b""
    with socket.create_server(("127.0.0.1", 0)) as listener:

        def read():
            nonlocal got
            sock, _ = listener.accept()
            with sock:
                while part := sock.recv(4096):
                    got += part

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        result = syslog(real, listener.getsockname()[1], "tcp", add_run(real, odd_rows(), kind="demo"))
        reader.join(5)
    assert result.sent, result.reason
    lines = []
    while got:
        size, _, rest = got.partition(b" ")
        lines.append(rest[: int(size)].decode())
        got = rest[int(size) :]
    assert len(lines) == 5 and all(LINE.fullmatch(line)[6].startswith("Sample data") for line in lines)


def test_syslog_is_shortened_and_masked(real, monkeypatch):
    monkeypatch.setattr(notify, "MOST_MESSAGES", 10)
    save(real, "report", mask_users=True)
    rows = [("network", "NET-01", f"vda1|CORP\\ann|{n}", "error", "slow for ann", None) for n in range(50)]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.settimeout(5)
        result = syslog(real, sock.getsockname()[1], "udp", add_run(real, rows))
        text = " ".join(sock.recv(65535).decode() for _ in range(11))
    assert "Shortened: 10 of 50" in result.reason and "Only 10 of 50 problems follow" in text
    assert not re.search(r"\bann\b", text) and "vda1 | User " in text


@pytest.mark.parametrize("protocol", ["udp", "tcp"])
def test_a_syslog_server_that_is_not_there(real, protocol):
    kind = socket.SOCK_DGRAM if protocol == "udp" else socket.SOCK_STREAM
    with socket.socket(socket.AF_INET, kind) as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    result = syslog(real, port, protocol, add_run(real, sample_rows()))
    assert not result.sent and "refused" in result.reason
