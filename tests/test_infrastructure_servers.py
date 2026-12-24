"""Shared server readings, and the packs for controllers, connectors and StoreFront."""

from __future__ import annotations

import socket
import threading

import pytest

from app.models import RemoteError
from app.packs import server_facts
from app.packs.infrastructure import CHECKS, PACKS
from app.packs.server_facts import collect_server_facts

BY_ID = {check.id: check for check in CHECKS}
PACK = {pack.id: pack for pack in PACKS}
DOWN = RemoteError("unreachable", "The server did not answer")
FACTS = [
    {"key": "cpu", "value": 12.5},
    {"key": "logical_processors", "value": 4},
    {"key": "sockets", "value": 2},
    {"key": "cores_per_socket", "value": 2},
    {"key": "os_caption", "value": "Microsoft Windows Server 2022 Standard"},
    {"key": "os_build", "value": "10.0.20348"},
    {"key": "uptime", "value": 12.3},
    {"key": "memory_percent", "value": 40.0},
    {"key": "memory_gb", "value": 16},
    {"row": "disk", "drive": "C:", "value": 50.0},
    {"row": "disk", "drive": "D:", "value": 4.0},
    {"key": "services", "value": {"CitrixA": "Running"}},
    {"key": "crowdstrike_service", "value": "Running"},
    {"key": "crowdstrike_driver", "value": "Running"},
    {"key": "crowdstrike_registry", "value": {"agent_id": "AB12", "customer_id": "", "tags": "prod"}},
    {"key": "crowdstrike_version", "value": "7.10"},
]
SITE_ROWS = [
    {"key": "site", "value": {"Name": "Paris"}},
    {
        "row": "controller", "DNSName": "ddc1.corp.test", "MachineName": "CORP\\DDC1", "ControllerVersion": "7.42",
        "State": "Active", "DesktopsRegistered": 0, "ActiveSiteServices": None,
    },
]  # fmt: skip


def got(sink, check, entity):
    found = [o for o in sink.observations if (o.check, o.entity) == (check, entity)]
    assert len(found) == 1, f"{check} {entity}: {len(found)} observations"
    return found[0]


def status(sink, check, entity):
    found = got(sink, check, entity)
    if found.read != "ok":
        return found.read
    return BY_ID[check].judge(found.value, BY_ID[check].thresholds).status


def replaced(key, **row):
    return [r for r in FACTS if r.get("key") != key] + [{"key": key, **row}]


def assert_unique(sink):
    keys = [(o.check, o.entity) for o in sink.observations]
    assert len(keys) == len(set(keys))


@pytest.fixture(autouse=True)
def local(monkeypatch):
    monkeypatch.setattr(server_facts, "addresses", lambda host: ["10.0.0.1"])
    monkeypatch.setattr(server_facts, "ping", lambda host: "Success")
    monkeypatch.setattr(server_facts, "xdping", lambda host: "HTTP/1.1 100 Continue")


# Shared readings -------------------------------------------------------------
def test_only_mapped_facts_are_read(fake_context):
    ctx, sink = fake_context({"server_facts": FACTS})
    collect_server_facts(ctx, ["a", "A"], (), {"cpu": "X-1", "service:Spooler": "X-2"})
    assert {(o.check, o.read) for o in sink.observations} == {("X-1", "ok"), ("X-2", "failed")}
    [(host, script, params)] = ctx.ps.calls
    assert (host, script, params["groups"]) == ("a", "server_facts", ["cpu", "services"])
    assert params["services"] == ["Spooler"]


def test_unknown_fact_is_a_programming_error(fake_context):
    with pytest.raises(ValueError, match="cpuu"):
        collect_server_facts(fake_context()[0], ["a"], (), {"cpuu": "X-1"})


def test_no_windows_account_still_reads_the_address(fake_context):
    ctx, sink = fake_context({"server_facts": FACTS})
    ctx.windows = None
    collect_server_facts(ctx, ["a"], (), {"ipv4": "X-1", "cpu": "X-2"})
    assert (got(sink, "X-1", "a").read, got(sink, "X-2", "a").read) == ("ok", "not_applicable")
    assert ctx.ps.calls == []


def test_name_not_found_is_a_failed_reading(fake_context, monkeypatch):
    monkeypatch.undo()

    def missing(*_args):
        raise socket.gaierror("no such name")

    monkeypatch.setattr(socket, "getaddrinfo", missing)
    ctx, sink = fake_context()
    collect_server_facts(ctx, ["a"], (), {"ipv4": "X-1", "ping": "X-2", "xdping": "X-3"})
    assert {(o.read, o.reason) for o in sink.observations} == {("failed", server_facts.NAME_NOT_FOUND)}


def test_disks_that_cannot_be_read_fail_once(fake_context):
    rows = [{"key": "disks", "error": "Access denied"}]
    ctx, sink = fake_context({"server_facts": rows})
    collect_server_facts(ctx, ["a"], (), {"disks": "X-1"})
    assert got(sink, "X-1", "a").reason == "Access denied"


def answer_once(reply: bytes) -> int:
    server = socket.create_server(("127.0.0.1", 0))

    def serve():
        with server, server.accept()[0] as client:
            client.recv(4096)
            client.sendall(reply)

    threading.Thread(target=serve, daemon=True).start()
    return server.getsockname()[1]


def test_xdping_reads_the_first_line(monkeypatch):
    monkeypatch.undo()
    port = answer_once(b"HTTP/1.1 100 Continue\r\n\r\nmore")
    assert server_facts.xdping("127.0.0.1", port) == "HTTP/1.1 100 Continue"
    assert server_facts.xdping("127.0.0.1", answer_once(b"")) == "Connection closed"
    with socket.create_server(("127.0.0.1", 0)) as spare:
        port = spare.getsockname()[1]
    assert server_facts.xdping("127.0.0.1", port) == "Connection refused"


def test_ping_reaches_this_machine(monkeypatch):
    monkeypatch.undo()
    assert server_facts.ping("127.0.0.1") == "Success"


def test_ping_without_a_reply_is_not_a_value(monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(server_facts, "_echo", lambda *_args: False)
    with pytest.raises(RemoteError, match="No reply"):
        server_facts.ping("127.0.0.1")


# Controllers -----------------------------------------------------------------
def controllers(fake_context, facts=FACTS, site=SITE_ROWS, entered=("ddc1.corp.test",)):
    ctx, sink = fake_context({"infra_farm": site, "server_facts": facts}, controllers=list(entered))
    PACK["controllers"].collect(ctx)
    assert_unique(sink)
    return ctx, sink


def test_healthy_controller(fake_context):
    _, sink = controllers(fake_context)
    assert {o.check for o in sink.observations} == set(PACK["controllers"].checks)
    assert {o.read for o in sink.observations} == {"ok"}
    host = "ddc1.corp.test"
    assert got(sink, "DDC-06", host).value == 0
    assert got(sink, "DDC-07", host).value == []
    assert got(sink, "DDC-08", host).value == {"service": "Running", "driver": "Running", "agent_id": True}
    assert got(sink, "DDC-11", host).value == ""
    assert got(sink, "DDC-12", host).value == "AB12"
    assert got(sink, "DDC-23", host).value == "Paris"
    assert status(sink, "DDC-19", f"{host}|C:") == "ok"
    assert status(sink, "DDC-19", f"{host}|D:") == "error"


def test_one_field_that_errors_leaves_the_others(fake_context):
    _, sink = controllers(fake_context, replaced("cpu", error="No counters"))
    assert got(sink, "DDC-13", "ddc1.corp.test").reason == "No counters"
    assert status(sink, "DDC-17", "ddc1.corp.test") == "ok"


def test_unreadable_sensor_is_not_a_missing_sensor(fake_context):
    _, sink = controllers(fake_context, replaced("crowdstrike_driver", error="Denied"))
    assert got(sink, "DDC-08", "ddc1.corp.test").reason == "Denied"
    rows = [r for r in FACTS if r.get("key") not in ("crowdstrike_service", "crowdstrike_driver")]
    rows += [{"key": f"crowdstrike_{part}", "value": "Not installed"} for part in ("service", "driver")]
    _, sink = controllers(fake_context, rows)
    assert {got(sink, f"DDC-{n:02}", "ddc1.corp.test").read for n in range(8, 13)} == {"not_applicable"}


def test_no_answer_to_ping_leaves_the_other_checks(fake_context, monkeypatch):
    def silent(_host):
        raise RemoteError("timeout", "No reply to ping")

    monkeypatch.setattr(server_facts, "ping", silent)
    _, sink = controllers(fake_context)
    assert got(sink, "DDC-03", "ddc1.corp.test").read == "failed"
    assert got(sink, "DDC-13", "ddc1.corp.test").read == "ok"


def test_unreachable_controller_fails_every_remote_check(fake_context):
    _, sink = controllers(fake_context, DOWN, DOWN)
    assert {o.check for o in sink.observations} == set(PACK["controllers"].checks)
    read = {o.check for o in sink.observations if o.read == "ok"}
    assert read == {"DDC-02", "DDC-03", "DDC-04"}
    assert all("did not answer" in o.reason for o in sink.observations if o.read == "failed")


def test_second_controller_gives_the_site_when_the_first_is_down(fake_context):
    answers = {("ddc1", "infra_farm"): DOWN, ("ddc2", "infra_farm"): SITE_ROWS, "server_facts": FACTS}
    ctx, sink = fake_context(answers, controllers=["ddc1", "ddc2"])
    PACK["controllers"].collect(ctx)
    assert got(sink, "DDC-05", "ddc1").value == "Active"  # a short name matches the full one
    assert "does not list" in got(sink, "DDC-05", "ddc2").reason


def test_refused_password_is_not_tried_on_the_next_controller(fake_context):
    refused = RemoteError("auth", "The password was refused")
    ctx, _ = controllers(fake_context, FACTS, refused, ("ddc1", "ddc2"))
    assert [host for host, script, _ in ctx.ps.calls if script == "infra_farm"] == ["ddc1"]


def test_controller_that_is_not_entered_is_reported_but_never_contacted(fake_context):
    other = {**SITE_ROWS[1], "DNSName": "ddc9.corp.test", "MachineName": "CORP\\DDC9", "State": "Failed"}
    ctx, sink = controllers(fake_context, site=[*SITE_ROWS, other])
    assert status(sink, "DDC-05", "ddc9.corp.test") == "error"
    assert got(sink, "DDC-13", "ddc9.corp.test").read == "not_applicable"
    assert "ddc9.corp.test" not in {host for host, _, _ in ctx.ps.calls}


def test_controllers_that_cannot_be_listed(fake_context):
    rows = [SITE_ROWS[0], {"key": "controllers", "error": "Denied"}]
    _, sink = controllers(fake_context, site=rows)
    assert got(sink, "DDC-05", "ddc1.corp.test").reason == "Denied"
    assert got(sink, "DDC-13", "ddc1.corp.test").read == "ok"


def test_no_controllers_entered(fake_context):
    _, sink = controllers(fake_context, entered=())
    assert {o.check for o in sink.observations} == set(PACK["controllers"].checks)
    assert {o.read for o in sink.observations} == {"failed"}


# Connectors and StoreFront -----------------------------------------------------
FAMILIES = [
    ("connectors", "cloud_connectors", "CC-20", "cloud"),
    ("storefront", "storefront_servers", "SF-19", "onprem"),
]


@pytest.mark.parametrize(("pack", "key", "name_check", "kind"), FAMILIES)
def test_healthy_server(fake_context, pack, key, name_check, kind):
    answers = {"server_facts": FACTS, "infra_farm": SITE_ROWS}
    ctx, sink = fake_context(answers, kind=kind, controllers=["ddc1"], **{key: ["srv1"]})
    PACK[pack].collect(ctx)
    assert {o.check for o in sink.observations} == set(PACK[pack].checks)
    failed = {o.check for o in sink.observations if o.read != "ok"}
    # On Citrix Cloud the site name needs the cloud reader, so it is said to be unread.
    assert failed == ({name_check} if kind == "cloud" else set())
    patterns = next(params["patterns"] for _, script, params in ctx.ps.calls if script == "server_facts")
    assert "Citrix*" in patterns and ("W3SVC*" in patterns) == (pack == "storefront")


@pytest.mark.parametrize(("pack", "key", "name_check", "kind"), FAMILIES)
def test_unreachable_server_keeps_every_check(fake_context, pack, key, name_check, kind):
    ctx, sink = fake_context({}, kind=kind, controllers=["ddc1"], **{key: ["srv1"]})
    PACK[pack].collect(ctx)
    assert {o.check for o in sink.observations} == set(PACK[pack].checks)
    assert {o.entity for o in sink.observations} == {"srv1"}
    assert got(sink, name_check, "srv1").read == "failed"


@pytest.mark.parametrize(("pack", "key", "name_check", "kind"), FAMILIES)
def test_no_servers_entered_is_not_applicable(fake_context, pack, key, name_check, kind):
    ctx, sink = fake_context({}, kind=kind)
    PACK[pack].collect(ctx)
    assert {o.check for o in sink.observations} == set(PACK[pack].checks)
    assert {o.read for o in sink.observations} == {"not_applicable"}


def test_a_field_that_errors_on_storefront(fake_context):
    rows = replaced("services", error="Denied")
    ctx, sink = fake_context({"server_facts": rows}, controllers=["ddc1"], storefront_servers=["sf1"])
    PACK["storefront"].collect(ctx)
    assert got(sink, "SF-03", "sf1").reason == "Denied"
    assert got(sink, "SF-09", "sf1").read == "ok"


def test_the_cloud_can_give_the_site_name(fake_context):
    from app.packs.infra_servers import collect_connectors

    ctx, sink = fake_context({"server_facts": FACTS}, kind="cloud", cloud_connectors=["cc1"])
    collect_connectors(ctx, site_name=lambda _ctx: "Cloud site")
    assert got(sink, "CC-20", "cc1").value == "Cloud site"
