from contextlib import nullcontext

import pytest

from app import judge
from app.connect import winrm
from app.connect.winrm import WinRm, _sign_in_fault, valid_host
from app.models import Cancelled, RemoteError, Secret, Site, WindowsCredential


def test_secret_never_shows():
    assert "hunter2" not in repr(WindowsCredential("a", Secret("hunter2"))) + str(Secret("hunter2"))


@pytest.mark.parametrize("bad", ["", "a b", "a;b", "a'b", "a/b", "-x", "http://a", "a..b"])
def test_bad_host_names(bad):
    assert not valid_host(bad)


@pytest.mark.parametrize("good", ["srv1", "srv-1.corp.example", "10.0.0.5", "fe80::1"])
def test_good_host_names(good):
    assert valid_host(good)


def test_unreachable_server_has_a_reason():
    ps = WinRm(Site(1, "x", "onprem", {}, {}), WindowsCredential("a", Secret("b")))
    with pytest.raises(RemoteError) as err:
        ps.run("no-such-server.invalid", "common")
    assert err.value.kind == "unreachable"
    assert "name could not be found" in str(err.value)


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Preauthentication failed", "auth"),
        ("Client not found in Kerberos database", "auth"),
        ("Clock skew too great", "protocol"),
        ("Cannot find KDC for realm", "protocol"),
        ("anything else", "protocol"),
    ],
)
def test_only_a_rejected_password_counts_as_a_refusal(text, kind):
    assert _sign_in_fault(RuntimeError(text)).kind == kind


def test_limits():
    cpu = judge.high("w", 75, "e", 85)
    assert [cpu(v, {}).status for v in (74, 75, 85)] == ["ok", "warning", "error"]
    disk = judge.low("w", 15, "e", 5)
    assert [disk(v, {}).status for v in (15, 14.9, 5, 4.9, 0)] == [
        "ok",
        "warning",
        "warning",
        "error",
        "error",
    ]
    assert cpu("n/a", {}).status == "unknown"


def test_map_returns_errors_beside_their_item(fake_context):
    ctx, _ = fake_context()

    def read(n):
        if n == 2:
            raise RemoteError("timeout", "slow")
        return n * 10

    got = dict(ctx.map(read, [1, 2, 3]))
    assert got[1] == 10 and got[3] == 30 and isinstance(got[2], RemoteError)


def test_a_running_script_stops_when_the_job_is_cancelled(monkeypatch):
    stopped = []

    class Shell:
        state = winrm.PSInvocationState.RUNNING

        def __init__(self, pool): ...
        def add_script(self, text):
            return self

        def add_parameter(self, name, value): ...
        def begin_invoke(self): ...
        def poll_invoke(self, timeout): ...
        def stop(self):
            stopped.append(True)
            raise OSError("gone")

    def cancelled():
        raise Cancelled

    monkeypatch.setattr(winrm, "PowerShell", Shell)
    monkeypatch.setattr(winrm, "RunspacePool", lambda wsman: nullcontext())
    ps = WinRm(Site(1, "x", "onprem", {}, {}), WindowsCredential("a", Secret("b")))
    monkeypatch.setattr(ps, "_wsman", lambda host: nullcontext())
    ps.check = cancelled
    with pytest.raises(Cancelled):
        ps.run("srv1", "common")
    assert stopped == [True]
