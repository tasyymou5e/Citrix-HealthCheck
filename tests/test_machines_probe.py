"""Name lookup, ping and driver version text. Nothing here uses the network."""

from __future__ import annotations

import socket
import struct

import pytest

from app.models import RemoteError
from app.packs import machines_probe
from app.packs.machines_hosts import driver_version


class FakeSocket:
    """Answers each request with the packets that `reply` makes from it."""

    def __init__(self, reply):
        self.reply, self.waiting, self.sent = reply, [], 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def settimeout(self, _):
        return None

    def sendto(self, packet, _):
        self.sent += 1
        self.waiting = list(self.reply(packet))

    def recv(self, _):
        if not self.waiting:
            raise TimeoutError
        return self.waiting.pop(0)


def echo(packet, number=None):
    sent = struct.unpack("!H", packet[6:8])[0]
    return struct.pack("!BBHHH", 0, 0, 0, 0, sent if number is None else number)


@pytest.fixture
def network(monkeypatch):
    def use(reply):
        fake = FakeSocket(reply)
        monkeypatch.setattr(machines_probe.socket, "gethostbyname", lambda host: "10.0.0.1")
        monkeypatch.setattr(machines_probe.socket, "socket", lambda *a: fake)
        return fake

    return use


def test_echo_request_has_a_valid_checksum():
    words = struct.unpack("!12H", machines_probe.echo_request(77))
    total = sum(words)
    total = (total >> 16) + (total & 0xFFFF)
    assert total == 0xFFFF and words[3] == 77


def test_ping_ignores_a_reply_to_another_request(network):
    network(lambda packet: [echo(packet, number=0xFFFF), echo(packet)])
    assert machines_probe.ping("vda1") >= 0


def test_ping_without_a_reply_says_so_after_three_tries(network):
    fake = network(lambda packet: [])
    with pytest.raises(RemoteError, match="No reply to ping"):
        machines_probe.ping("vda1")
    assert fake.sent == machines_probe.PING_TRIES


def test_ping_times_keeps_each_lost_ping(network):
    network(lambda packet: [])
    assert machines_probe.ping_times("vda1", 3, pause=0) == [None, None, None]
    network(lambda packet: [echo(packet)])
    assert all(time is not None for time in machines_probe.ping_times("vda1", 2, pause=0))


def test_ping_that_is_not_allowed(monkeypatch):
    def refuse(*_):
        raise PermissionError

    monkeypatch.setattr(machines_probe.socket, "gethostbyname", lambda host: "10.0.0.1")
    monkeypatch.setattr(machines_probe.socket, "socket", refuse)
    with pytest.raises(RemoteError, match="not allowed to send ping"):
        machines_probe.ping("vda1")


def test_lookup_gives_each_address_once_with_ipv4_first(monkeypatch):
    found = [
        (socket.AF_INET6, 1, 6, "", ("fd00::1", 0, 0, 0)),
        (socket.AF_INET, 1, 6, "", ("10.0.0.1", 0)),
        (socket.AF_INET, 1, 6, "", ("10.0.0.1", 0)),
    ]
    monkeypatch.setattr(machines_probe.socket, "getaddrinfo", lambda *a, **k: found)
    assert machines_probe.resolve("vda1") == ["10.0.0.1", "fd00::1"]


@pytest.mark.parametrize("code, absent", [(socket.EAI_NONAME, True), (socket.EAI_AGAIN, False)])
def test_a_name_that_is_absent_is_not_a_failed_lookup(monkeypatch, code, absent):
    def fail(*_, **__):
        raise socket.gaierror(code, "lookup")

    monkeypatch.setattr(machines_probe.socket, "getaddrinfo", fail)
    if absent:
        assert machines_probe.resolve("vda1") == []
    else:
        with pytest.raises(RemoteError, match="could not be looked up"):
            machines_probe.resolve("vda1")


@pytest.mark.parametrize(
    "text, version",
    [("verDisplayDriver=55161", "551.61"), ("5516100", "551.61"), ("551.61", "551.61"), ("", "")],
)
def test_driver_version(text, version):
    assert driver_version(text) == version
