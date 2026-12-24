"""Sends reports by e-mail and results to a syslog server.

A result says what happened. Nothing is called sent unless the server took it, except syslog over UDP,
where nobody can know; the reason then says so.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import smtplib
import socket
import ssl
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from typing import Any

import psycopg

from app import audit, logs, report, settings, sites
from app.report_model import SAMPLE_TEXT, STATUS_TEXT, Report, clean, plural
from app.routes.deps import Caller
from app.runs import RunConflict
from app.settings import Settings
from app.signin import blocked_until, normalise
from app.vault import Vault

__all__ = ["SendResult", "send_report", "send_syslog", "send_test"]

Conn = psycopg.Connection[Any]
log = logging.getLogger("citrix_health.notify")
TIMEOUT = 30.0
MIME = {
    "html": ("text", "html"),
    "docx": ("application", "vnd.openxmlformats-officedocument.wordprocessingml.document"),
}
LARGEST_MAIL = 25 * 1024 * 1024  # most mail servers refuse more

SYSLOG_TIMEOUT = 10.0
MOST_MESSAGES = 2000
MOST_BYTES = 2048  # RFC 5424, 6.1: receivers should accept this much
FACILITY = 16  # local use 0
SEVERITY = {"error": 3, "warning": 4, "unknown": 5, "summary": 6}  # Error, Warning, Notice, Informational
SD_ID = "citrixHealth@32473"  # 32473 is the number set aside for examples and private use


@dataclass(frozen=True)
class SendResult:
    sent: bool
    reason: str
    detail: dict[str, Any] = field(default_factory=dict)


class _Failed(Exception):
    """Not sent. The message is for the person and holds no server text that could repeat a password."""


_SCHEDULER = Caller("scheduler")
_NOT_THE_PASSWORD = {504, 534, 538}  # the way of signing in is not allowed; the password was not judged


class _Refused(_Failed):
    """The mail server refused the user name or password."""


_ONE_SIGN_IN = threading.Lock()  # two reports at once must not both try a wrong password


# Mail ----------------------------------------------------------------------------
def send_report(conn: Conn, _settings: Settings, run_id: uuid.UUID, vault: Vault) -> SendResult:
    stored = settings.stored(conn)
    mail = stored["mail"]
    try:
        _check(mail)
        spec = report.ReportSpec(run_id=run_id, mask_users=bool(stored["report"]["mask_users"]))
        made = report.build(conn, spec)
        kinds = ("html", "docx") if mail["format"] == "both" else (mail["format"],)
        files = {kind: report.to_html(made) if kind == "html" else report.to_docx(made) for kind in kinds}
        message = _message(mail, made.title, _summary(made))
        for kind, content in files.items():
            main, sub = MIME[kind]
            message.add_attachment(content, maintype=main, subtype=sub, filename=f"{made.file_name}.{kind}")
        if sum(map(len, files.values())) * 4 / 3 > LARGEST_MAIL:
            raise _Failed("The report is too large to send by e-mail. Download it from the app.")
        detail = {
            "files": [
                {"name": f"{made.file_name}.{k}", "sha256": hashlib.sha256(c).hexdigest(), "bytes": len(c)}
                for k, c in files.items()
            ]
        }
        # The connection is not kept in a transaction while the mail server takes its time.
        account = _account(conn, mail, vault)
        conn.commit()
        return _deliver(conn, mail, message, account, detail, vault, _SCHEDULER)
    except (_Failed, RunConflict, sites.NotFound) as err:
        return SendResult(False, str(err))


def send_test(conn: Conn, _settings: Settings, vault: Vault, caller: Caller = _SCHEDULER) -> SendResult:
    mail = settings.stored(conn)["mail"]
    try:
        _check(mail)
        message = _message(
            mail,
            "Citrix health: test message",
            "This is a test message from the Citrix health app. Mail works.\n",
        )
        account = _account(conn, mail, vault)
        conn.commit()
        return _deliver(conn, mail, message, account, {}, vault, caller)
    except _Failed as err:
        return SendResult(False, str(err))


def _check(mail: dict[str, Any]) -> None:
    if not (mail["host"] and mail["from"] and mail["to"]):
        raise _Failed("The mail server, the sender or the recipients are not set")
    if mail["tls"] not in ("starttls", "tls", "none"):
        raise _Failed("The mail security setting is not known")
    if mail["use_password"] and mail["tls"] == "none":
        raise _Failed(
            "A password is never sent without TLS. Choose STARTTLS or TLS, or turn the password off."
        )


def _account(conn: Conn, mail: dict[str, Any], vault: Vault) -> tuple[str, Any] | None:
    if not mail["use_password"]:
        return None
    try:
        return sites.mail_account(conn, vault)
    except sites.AccountUnavailable as err:
        raise _Failed(str(err)) from None


def _message(mail: dict[str, Any], subject: str, text: str) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = clean(subject)[:200]
    message["From"] = mail["from"]
    message["To"] = ", ".join(mail["to"])
    message["Date"] = format_datetime(datetime.now(UTC))
    # The default would put the name of this container in the message
    message["Message-ID"] = make_msgid(domain=mail["from"].rsplit("@", 1)[-1])
    message["Auto-Submitted"] = "auto-generated"
    message.set_content(text)
    return message


def _summary(made: Report) -> str:
    lines = [clean(made.title), clean(made.subtitle), "", clean(made.headline), ""]
    if made.sample:
        lines[:0] = [SAMPLE_TEXT, ""]
    lines += [f"{STATUS_TEXT[s]}: {n:,}" for s, n in made.counts.items()]
    return "\n".join([*lines, "", "The full report is attached.", ""])


def _deliver(
    conn: Conn,
    mail: dict[str, Any],
    message: EmailMessage,
    account: tuple[str, Any] | None,
    detail: dict[str, Any],
    vault: Vault,
    caller: Caller,
) -> SendResult:
    where = f"{mail['host']}:{mail['port']}"
    server: smtplib.SMTP | None = None
    start, step, sent = time.perf_counter(), "connecting", False
    try:
        try:
            server = _connect(mail)
        except ssl.SSLCertVerificationError as err:
            raise _Failed(f"The certificate of {where} was not accepted: {err.verify_message}") from None
        except (ssl.SSLError, smtplib.SMTPNotSupportedError):
            raise _Failed(f"{where} does not offer the chosen TLS. Nothing was sent.") from None
        except (OSError, smtplib.SMTPException) as err:
            raise _Failed(f"Could not connect to {where} ({_kind(err)})") from None
        if account:
            step = "signing in"
            _guarded_sign_in(conn, server, mail, account, vault, caller)
        step = "handing over"
        result = _hand_over(server, mail, message, detail)
        sent = result.sent
        return result
    finally:
        # Not the server's own words: those are on the page and in the audit trail.
        logs.note(
            log,
            logging.INFO if sent else logging.WARNING,
            f"E-mail handed to {where}" if sent else f"E-mail through {where} failed while {step}",
            logs.since(start),
            server=where,
            recipients=len(mail["to"]),
            security=mail["tls"],
            account=account[0] if account else None,
        )
        if server:
            _close(server)


def _connect(mail: dict[str, Any]) -> smtplib.SMTP:
    host, port = mail["host"], int(mail["port"])
    context = ssl.create_default_context()
    if mail["tls"] == "tls":
        return smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=context)
    server = smtplib.SMTP(host, port, timeout=TIMEOUT)
    if mail["tls"] == "starttls":
        try:
            code, _ = server.starttls(context=context)
            if code != 220:
                raise smtplib.SMTPNotSupportedError
        except BaseException:
            server.close()
            raise
    return server


def _guarded_sign_in(
    conn: Conn,
    server: smtplib.SMTP,
    mail: dict[str, Any],
    account: tuple[str, Any],
    vault: Vault,
    caller: Caller,
) -> None:
    """Counts a refusal like every other sign-in, so a wrong mail password cannot lock a domain account."""
    user, password = account
    with _ONE_SIGN_IN:
        until = blocked_until(conn, user)
        saved = _account(conn, mail, vault)  # another message may have been refused meanwhile
        conn.commit()
        if until:
            raise _Failed(
                "This account was refused too often. To avoid locking it out, it is not tried again until"
                f" {until:%Y-%m-%d %H:%M} UTC."
            )
        if saved is None or saved[0] != user or saved[1].reveal() != password.reveal():
            raise _Failed("The mail password changed while this message was being made. Send it again.")
        try:
            _sign_in(server, account)
        except _Refused:
            conn.execute("INSERT INTO logon_refusals (account) VALUES (%s)", (normalise(user),))
            sites.mark_mail_refused(conn, vault, user, password)
            audit.record(
                conn,
                "logon.failed",
                client=caller.client,
                operator=caller.operator,
                account=user,
                detail={"target": f"{mail['host']}:{mail['port']}", "purpose": "mail"},
            )
            conn.commit()
            raise


def _use_one_method(server: smtplib.SMTP) -> None:
    """The library tries every method the server offers, so one wrong password would count several times."""
    server.ehlo_or_helo_if_needed()
    offered = server.esmtp_features.get("auth", "").upper().split()
    best = next((m for m in ("PLAIN", "LOGIN", "CRAM-MD5") if m in offered), None)
    if best:
        server.esmtp_features["auth"] = best


def _sign_in(server: smtplib.SMTP, account: tuple[str, Any]) -> None:
    if not isinstance(server.sock, ssl.SSLSocket):  # checked before; this guards against later changes
        raise _Failed("A password is never sent without TLS")
    user, password = account
    try:
        _use_one_method(server)
        server.login(user, password.reveal())
    except smtplib.SMTPAuthenticationError as err:
        if err.smtp_code < 500:
            raise _Failed(
                f"The mail server could not check the password now (code {err.smtp_code}). Try again later."
            ) from None
        if err.smtp_code in _NOT_THE_PASSWORD:
            raise _Failed(
                f"The mail server does not allow this way of signing in (code {err.smtp_code})"
            ) from None
        raise _Refused(f"The mail server refused the user name or password (code {err.smtp_code})") from None
    except smtplib.SMTPNotSupportedError:
        raise _Failed("The mail server does not accept a password. Turn the password off.") from None
    except UnicodeError:
        raise _Failed("The mail server cannot take the characters in this user name or password") from None
    except (OSError, smtplib.SMTPException) as err:
        raise _Failed(f"Signing in to the mail server failed ({_kind(err)})") from None


def _hand_over(
    server: smtplib.SMTP, mail: dict[str, Any], message: EmailMessage, detail: dict[str, Any]
) -> SendResult:
    to = list(mail["to"])
    try:
        refused = server.send_message(message, mail["from"], to)
    except smtplib.SMTPRecipientsRefused as err:
        raise _Failed(f"The mail server refused every recipient: {_answers(err.recipients)}") from None
    except smtplib.SMTPSenderRefused as err:
        raise _Failed(
            f"The mail server refused the sender: {_answer(err.smtp_code, err.smtp_error)}"
        ) from None
    except smtplib.SMTPResponseException as err:
        raise _Failed(
            f"The mail server refused the message: {_answer(err.smtp_code, err.smtp_error)}"
        ) from None
    except (OSError, UnicodeError, smtplib.SMTPException) as err:
        raise _Failed(
            f"The connection broke before the mail server took the message ({_kind(err)})"
        ) from None
    if refused:
        taken = f"Sent to {len(to) - len(refused)} of {plural(len(to), 'recipient')}"
        return SendResult(
            False, f"{taken}. Refused: {_answers(refused)}", detail | {"refused": sorted(refused)}
        )
    return SendResult(True, f"The mail server took the message for {plural(len(to), 'recipient')}", detail)


def _close(server: smtplib.SMTP) -> None:
    try:
        server.quit()
    except (OSError, smtplib.SMTPException):
        server.close()


def _answers(refused: dict[str, tuple[int, bytes]]) -> str:
    return "; ".join(f"{who} ({_answer(code, text)})" for who, (code, text) in refused.items())[:500]


def _answer(code: int, text: bytes | str) -> str:
    said = text.decode("utf-8", "replace") if isinstance(text, bytes) else str(text)
    return f"{code} {clean(said)[:200]}".strip()


def _kind(err: Exception) -> str:
    if isinstance(err, TimeoutError):
        return "no answer in time"
    if isinstance(err, socket.gaierror):
        return "the name is not known"
    if isinstance(err, ConnectionRefusedError):
        return "refused"
    return (err.strerror if isinstance(err, OSError) else None) or type(err).__name__


# Syslog --------------------------------------------------------------------------
def send_syslog(conn: Conn, _settings: Settings, run_id: uuid.UUID) -> SendResult:
    """One message for each error, warning and unknown value, after one with the totals."""
    stored = settings.stored(conn)
    target = stored["syslog"]
    if not target["host"]:
        return SendResult(False, "The syslog server is not set")
    try:
        found = report.findings(conn, run_id, bool(stored["report"]["mask_users"]), MOST_MESSAGES)
    except (RunConflict, sites.NotFound) as err:
        return SendResult(False, str(err))
    conn.commit()
    lines = list(_lines(found, run_id))
    detail = {"count": 0, "protocol": target["protocol"], "problems": found["total"]}
    where = f"{target['host']}:{target['port']}"
    send = _send_tcp if target["protocol"] == "tcp" else _send_udp
    facts = {"server": where, "protocol": target["protocol"], "messages": len(lines)}
    start = time.perf_counter()
    try:
        detail["count"] = send(target["host"], int(target["port"]), lines)
    except OSError as err:
        what = f"Sending to log server {where} failed ({_kind(err)})"
        logs.note(log, logging.WARNING, what, logs.since(start), **facts)
        return SendResult(
            False, f"Sending to {where} failed ({_kind(err)}). Some messages may have arrived.", detail
        )
    logs.note(log, logging.INFO, f"Results handed to log server {where}", logs.since(start), **facts)
    said = f"{plural(len(lines), 'message')} handed to {where} over {target['protocol'].upper()}"
    if target["protocol"] != "tcp":
        said += ". UDP does not tell whether they arrived"
    if len(found["rows"]) < found["total"]:
        said += f". Shortened: {len(found['rows']):,} of {found['total']:,} results are in them"
    return SendResult(True, said, detail)


def _lines(found: dict[str, Any], run_id: uuid.UUID) -> Iterator[bytes]:
    shared = {"site": found["site"], "run": str(run_id)}
    counts = ", ".join(f"{STATUS_TEXT[s]} {n}" for s, n in found["counts"].items())
    shown = len(found["rows"])
    more = f" Only {shown} of {found['total']} problems follow." if shown < found["total"] else ""
    sample = f"{SAMPLE_TEXT} " if found["sample"] else ""
    text = f"{sample}{found['site']}: {found['headline']} {counts}.{more}"
    yield line("summary", "RUN", shared, text, found["at"])
    for row in found["rows"]:
        data = shared | {"check": row["check_id"], "entity": row["entity"], "status": row["status"]}
        text = f"{sample}{STATUS_TEXT[row['status']]}: {row['title']}, {row['entity']}: {row['text']}"
        yield line(row["status"], row["check_id"], data, text, found["at"])


def line(kind: str, message_id: str, data: dict[str, str], text: str, at: datetime) -> bytes:
    """One RFC 5424 message of at most MOST_BYTES."""
    priority = FACILITY * 8 + SEVERITY[kind]
    when = at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    items = " ".join(f'{name}="{_quoted(value)}"' for name, value in data.items())
    head = (
        f"<{priority}>1 {when} {_ascii(socket.gethostname(), 255)} citrix-health {os.getpid()}"
        f" {_ascii(message_id, 32)} [{SD_ID} {items}] "
    ).encode()
    return head + b"\xef\xbb\xbf" + _short(clean(text), MOST_BYTES - len(head) - 3)


def _quoted(value: str) -> str:
    kept = _short(clean(value), 200).decode()
    return re.sub(r'(["\\\]])', r"\\\1", kept)


def _ascii(value: str, most: int) -> str:
    return re.sub(r"[^\x21-\x7e]", "", value)[:most] or "-"


def _short(text: str, most: int) -> bytes:
    """Cut between characters, so the bytes stay valid UTF-8."""
    raw = text.encode()
    if len(raw) <= most:
        return raw
    return raw[: most - 3].decode(errors="ignore").encode() + b"..."


def _send_udp(host: str, port: int, lines: list[bytes]) -> int:
    family, kind, proto, _, address = socket.getaddrinfo(host, port, type=socket.SOCK_DGRAM)[0]
    with socket.socket(family, kind, proto) as sock:
        sock.settimeout(SYSLOG_TIMEOUT)
        sock.connect(address)  # so a refused port is reported here, when the other side says so
        for each in lines:
            sock.send(each)
        _refused(sock)
    return len(lines)


def _refused(sock: socket.socket) -> None:
    """Waits a moment for the answer of a computer where nothing listens on the port."""
    sock.settimeout(0.3)
    try:
        sock.recv(1)
    except TimeoutError:
        return


def _send_tcp(host: str, port: int, lines: list[bytes]) -> int:
    with socket.create_connection((host, port), timeout=SYSLOG_TIMEOUT) as sock:
        for each in lines:
            sock.sendall(b"%d %s" % (len(each), each))  # RFC 6587, 3.4.1: the length comes first
        sock.shutdown(socket.SHUT_WR)
        try:
            while sock.recv(4096):  # until the server closes; a reset raises
                pass
        except TimeoutError:
            pass  # many servers keep the connection open
    return len(lines)
