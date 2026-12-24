"""One sign-in with a wrong password reaches the domain once, not once by Kerberos and again by NTLM."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from pypsrp.negotiate import HTTPNegotiateAuth

from app.connect import one_proof
from app.models import RemoteError, Secret, WindowsCredential

HERE = Path(__file__).parent
WRONG = WindowsCredential("svc@CORP.EXAMPLE", Secret("wrong"))


# A small domain controller that refuses every password, and a web server that counts NTLM answers. It runs in a
# program of its own, because the Kerberos library reads its settings once.
DOUBLE = r"""
import base64, json, os, socket, struct, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import spnego

from app.models import RemoteError, Secret, Site, WindowsCredential

seen = {"kerberos": 0, "ntlm": 0}
REALM = b"CORP.EXAMPLE"


def tlv(tag, body):
    size = len(body)
    if size < 128:
        return bytes([tag, size]) + body
    return bytes([tag]) + (bytes([0x81, size]) if size < 256 else b"\x82" + struct.pack(">H", size)) + body


def number(value):
    return tlv(2, bytes([value]))


def text(value):
    return tlv(27, value)


def refusal(code):
    name = tlv(0x30, tlv(0xA0, number(2)) + tlv(0xA1, tlv(0x30, text(b"krbtgt") + text(REALM))))
    now = time.strftime("%Y%m%d%H%M%SZ", time.gmtime()).encode()
    info = tlv(0x30, tlv(0x30, tlv(0xA0, number(18)) + tlv(0xA1, text(REALM + b"svc"))))
    wanted = b"".join(
        tlv(0x30, tlv(0xA1, number(kind)) + tlv(0xA2, tlv(4, value))) for kind, value in ((19, info), (2, b""))
    )
    body = tlv(0xA0, number(5)) + tlv(0xA1, number(30)) + tlv(0xA4, tlv(24, now)) + tlv(0xA5, number(0))
    body += tlv(0xA6, number(code)) + tlv(0xA9, text(REALM)) + tlv(0xAA, name)
    return tlv(0x7E, tlv(0x30, body + tlv(0xAC, tlv(4, tlv(0x30, wanted)))))


def domain_controller(listener):
    while True:
        sock, _ = listener.accept()
        size, data = struct.unpack(">I", sock.recv(4))[0], b""
        while len(data) < size:
            data += sock.recv(size - len(data))
        proof = b"\xa1\x03\x02\x01\x02" in data  # the request holds something made with the password
        seen["kerberos"] += proof
        answer = refusal(24 if proof else 25)
        sock.sendall(struct.pack(">I", len(answer)) + answer)
        sock.close()


class Web(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("content-length", 0)))
        given, offer = self.headers.get("authorization", ""), "Negotiate"
        if given.startswith("Negotiate "):
            token = base64.b64decode(given[10:])
            if b"NTLMSSP\x00\x03" in token:
                seen["ntlm"] += 1
            elif b"NTLMSSP\x00\x01" in token:
                options = spnego.NegotiateOptions.use_negotiate
                server = spnego.server(protocol="negotiate", options=options)
                offer += " " + base64.b64encode(server.step(token)).decode()
        self.send_response(401)
        self.send_header("WWW-Authenticate", offer)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = do_POST


folder, what, user = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
listener = socket.create_server(("127.0.0.1", 0))
threading.Thread(target=domain_controller, args=(listener,), daemon=True).start()
(folder / "krb5.conf").write_text(
    "[libdefaults]\n default_realm = CORP.EXAMPLE\n dns_lookup_kdc = false\n dns_lookup_realm = false\n"
    " rdns = false\n udp_preference_limit = 0\n[realms]\n CORP.EXAMPLE = {\n"
    f"  kdc = 127.0.0.1:{listener.getsockname()[1]}\n }}\n"
)
(folder / "users").write_text("CORP:svc:right")
os.environ |= {"KRB5_CONFIG": str(folder / "krb5.conf"), "NTLM_USER_FILE": str(folder / "users")}
web = ThreadingHTTPServer(("127.0.0.1", 5985 if what == "winrm" else 0), Web)
threading.Thread(target=web.serve_forever, daemon=True).start()
account = WindowsCredential(user, Secret("wrong"))
try:
    if what == "winrm":
        from app.connect.winrm import WinRm

        WinRm(Site(1, "x", "onprem", {}, {}), account).run("localhost", "whoami", {}, 30)
    else:
        from app.connect.odata import ODataClient

        url = f"http://localhost:{web.server_port}/Citrix/Monitor/OData/v4/Data"
        config = {"controllers": ["localhost"], "monitor_url": url}
        list(ODataClient(Site(1, "x", "onprem", config, {}), account).get("Sessions"))
    kind = "accepted"
except RemoteError as err:
    kind = err.kind
print(json.dumps(seen | {"kind": kind}))
"""


@pytest.mark.parametrize("what", ["winrm", "monitor"])
def test_a_wrong_password_reaches_the_domain_once(tmp_path, what):
    done = subprocess.run(
        [sys.executable, "-c", DOUBLE, str(tmp_path), what, WRONG.username],
        cwd=HERE.parent,
        env=os.environ | {"PYTHONPATH": str(HERE.parent)},
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    assert json.loads(done.stdout.splitlines()[-1]) == {"kerberos": 1, "ntlm": 0, "kind": "auth"}


class KerberosError(Exception):
    def __init__(self, code):
        super().__init__("no")
        self.err_code = code


def kerberos_says(monkeypatch, code):
    asked = []

    def ask(*args, **how):
        asked.append(how)
        if code:
            raise KerberosError(code)
        return SimpleNamespace()

    monkeypatch.setattr(one_proof.spnego, "client", ask)
    return asked


@pytest.mark.parametrize("code", sorted(one_proof.NO_DOMAIN_CONTROLLER))
def test_without_a_domain_controller_the_wait_is_paid_once(monkeypatch, code):
    asked = kerberos_says(monkeypatch, code)
    assert one_proof.sign_in_method(WRONG, "srv1", "HTTP") == "ntlm"  # so Kerberos is not looked for again
    assert [how["protocol"] for how in asked] == ["kerberos"]


@pytest.mark.parametrize(
    "code", [None, -1765328378]
)  # accepted; the name is not known, so nothing was counted
def test_other_answers_leave_the_choice_to_negotiate(monkeypatch, code):
    kerberos_says(monkeypatch, code)
    assert one_proof.sign_in_method(WRONG, "srv1", "HTTP") == "negotiate"


def test_a_server_that_offers_only_kerberos_is_asked_for_only_that(monkeypatch):
    asked = kerberos_says(monkeypatch, min(one_proof.NO_DOMAIN_CONTROLLER))
    auth, used = HTTPNegotiateAuth("svc", "wrong"), []
    monkeypatch.setattr(auth, "handle_401", lambda response, **_: used.append(auth.auth_provider))
    one_proof.guard(auth, WRONG)
    for offer in ("Negotiate", "Kerberos", "NTLM"):
        auth.handle_401(SimpleNamespace(url="http://srv1:5985/wsman"), _pypsrp_auth_provider=offer)
    assert used == ["ntlm", "negotiate", "negotiate"] and len(asked) == 1


@pytest.mark.parametrize("code", sorted(one_proof.REFUSED))
def test_a_file_share_is_not_asked_after_the_domain_refused(monkeypatch, code):
    from app.connect import smb

    kerberos_says(monkeypatch, code)
    tried = []
    monkeypatch.setattr(smb.smbclient, "register_session", lambda server, **how: tried.append(server))
    share = smb.SmbShare(WRONG)
    for _ in range(2):  # and the same reader does not ask again
        with pytest.raises(RemoteError) as caught:
            share.check(r"\\files\profiles")
        assert caught.value.kind == "auth"
    assert not tried
