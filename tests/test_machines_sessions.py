"""Stuck sessions, session protocol details and the ctxsession reader."""

from __future__ import annotations

import pytest
from test_machines_helpers import (
    CONTROLLER,
    TCP_TEXT,
    UDP_TEXT,
    ago,
    ctx_rows,
    farm,
    one,
    session,
    status,
)  # fmt: skip

from app.models import RemoteError
from app.packs.machines import PACKS
from app.packs.machines_ctxsession import parse

PACK = {p.id: p for p in PACKS}
STUCK, PROTOCOL = PACK["stuck"], PACK["protocol"]
DETAIL = [f"STK-{n:02}" for n in range(7, 20)]
HOST = "vda1.corp.test"


@pytest.fixture
def run(fake_context):
    def go(pack, rows, **more):
        answers = {"machines_broker": rows, **more.pop("answers", {})}
        ctx, sink = fake_context(answers, controllers=[CONTROLLER], **more)
        pack.collect(ctx)
        sink.ps = ctx.ps
        return sink

    return go


def listed(sink, rule):
    return {o.entity for o in sink.observations if o.check == rule}


def disconnected(uid, **delta):
    return session(uid, state="Disconnected", state_changed=ago(**delta), brokered=ago(hours=1))


def test_two_stuck_sessions_on_one_host_give_two_rows(run):
    sink = run(STUCK, farm(disconnected(1, hours=9), disconnected(2, hours=10)))
    assert listed(sink, "STK-03") == {"1", "2"}
    assert listed(sink, "STK-07") == {"1", "2"}
    assert one(sink, "STK-07", "1").value == HOST


def test_disconnected_limit_is_eight_hours(run):
    sink = run(STUCK, farm(disconnected(1, hours=7, minutes=59), disconnected(2, hours=8, minutes=1)))
    assert listed(sink, "STK-03") == {"2"}
    assert status(sink, "STK-03", "2") == "warning"
    assert status(sink, "STK-13", "2") == "error"


def test_the_limit_can_be_changed(run):
    rows = farm(disconnected(1, hours=5))
    assert listed(run(STUCK, rows), "STK-03") == {"All sessions"}
    assert listed(run(STUCK, rows, thresholds={"stuck_session_hours": 4}), "STK-03") == {"1"}


def test_active_session_brokered_long_ago_is_long_running_not_stuck(run):
    sink = run(STUCK, farm(session(7, state_changed=ago(hours=9), brokered=ago(hours=9))))
    assert status(sink, "STK-05", "7") == status(sink, "STK-06", "7") == "info"
    assert listed(sink, "STK-03") == {"All sessions"}
    assert status(sink, "STK-13", "7") == "info"


def test_nothing_stuck_gives_one_row_for_each_check(run):
    sink = run(STUCK, farm(session(1), session(2)))
    assert len(sink.observations) == len(STUCK.checks)
    for n in range(1, 7):
        assert status(sink, f"STK-0{n}", "All sessions") == "ok"
        assert one(sink, f"STK-0{n}", "All sessions").value == {"sessions_checked": 2}
    assert {status(sink, c, "All sessions") for c in DETAIL} == {"not_applicable"}


def test_each_rule_finds_its_session(run):
    rows = farm(
        session(1, state="Connected", user=None, logon_in_progress=True, state_changed=ago(minutes=11)),
        session(2, app_state="PreLogon", state_changed=ago(minutes=11)),
        session(
            4,
            connection_mode="Unbrokered",
            state_changed=ago(hours=9),
            brokered=None,
            brokering_duration=None,
        ),
    )
    sink = run(STUCK, rows)
    assert listed(sink, "STK-01") == {"1"}
    assert listed(sink, "STK-02") == {"2"}
    assert listed(sink, "STK-04") == {"4"}
    for uid in ("1", "2", "4"):
        for check in DETAIL:
            one(sink, check, uid)
    assert status(sink, "STK-10", "1") == "warning"
    assert status(sink, "STK-14", "1") == "error"
    assert status(sink, "STK-17", "4") == "warning"


def test_a_session_without_a_change_time_is_unknown_not_healthy(run):
    sink = run(STUCK, farm(session(1, state="Disconnected", state_changed=None)))
    assert status(sink, "STK-03", "1") == "unknown"


def test_a_field_citrix_did_not_send_is_unknown(run):
    row = disconnected(1, hours=9)
    del row["client_address"], row["app_state"]
    sink = run(STUCK, farm(row))
    assert (
        status(sink, "STK-16", "1") == status(sink, "STK-12", "1") == status(sink, "STK-02", "1") == "unknown"
    )
    assert status(sink, "STK-03", "1") == "warning"


@pytest.mark.parametrize("pack", [STUCK, PROTOCOL])
def test_no_sessions_and_no_controller(run, pack):
    sink = run(pack, farm())
    assert {(o.check, o.entity, o.read) for o in sink.observations} == {
        (c, "All sessions", "not_applicable") for c in pack.checks
    }
    sink = run(pack, RemoteError("unreachable", "No answer"))
    assert {(o.check, o.read) for o in sink.observations} == {(c, "failed") for c in pack.checks}


def test_sessions_that_could_not_be_listed_are_unknown(run):
    rows = farm()
    rows.insert(2, {"row": "error", "part": "sessions", "error": "Database is down"})
    for pack in (STUCK, PROTOCOL):
        sink = run(pack, rows)
        assert {o.read for o in sink.observations} == {"failed"}
        assert "Database is down" in sink.observations[0].reason


# ctxsession ----------------------------------------------------------------
def test_reads_udp_and_tcp_text():
    udp, tcp = parse(UDP_TEXT + TCP_TEXT)
    assert (udp.session_id, tcp.session_id) == (2, 5)
    assert udp.transport == "UDP" and tcp.transport == "TCP"
    assert udp.edt["Reliable"] == {"bandwidth": "10.5 Mbps", "rtt": "24 ms", "mtu": 1480}
    assert udp.statistics == {"SentBandwidth (bps)": "1200", "LastLatency": "24"}
    assert udp.fields["reducer version"] == "4"
    assert tcp.edt == {}


def test_unknown_text_is_refused_and_empty_text_has_no_sessions():
    assert parse("  \n") == []
    with pytest.raises(ValueError):
        parse("Usage: ctxsession [options]")


def test_protocol_details(run):
    rows = farm(session(10, session_id=2), session(11, session_id=5))
    sink = run(PROTOCOL, rows, answers={"machines_ctxsession": ctx_rows(UDP_TEXT + TCP_TEXT)})
    assert len(sink.ps.calls) == 2  # the farm, then the host once
    assert len(sink.observations) == 2 * len(PROTOCOL.checks)
    assert one(sink, "ICA-01", "10").value == 2
    assert one(sink, "ICA-02", "10").value["transport"] == "UDP -> DTLS -> CGP -> ICA"
    assert one(sink, "ICA-03", "10").value["cipher"] == "AES-256"
    assert one(sink, "ICA-05", "10").value["Reliable"]["mtu"] == 1480
    assert status(sink, "ICA-05", "11") == "not_applicable"
    assert one(sink, "ICA-08", "11").value == "3"


def test_missing_line_is_unknown(run):
    text = UDP_TEXT.replace("  HDX Direct State: Not connected\n", "")
    sink = run(PROTOCOL, farm(session(10)), answers={"machines_ctxsession": ctx_rows(text)})
    assert status(sink, "ICA-07", "10") == "unknown"
    assert status(sink, "ICA-08", "10") == "info"


def test_unknown_format_is_unknown(run):
    sink = run(PROTOCOL, farm(session(10)), answers={"machines_ctxsession": ctx_rows("New layout")})
    assert {o.read for o in sink.observations} == {"failed"}


def test_unreachable_host_and_unlisted_session(run):
    sink = run(PROTOCOL, farm(session(10)))
    assert [o.read for o in sink.observations] == ["failed"] * 8
    sink = run(PROTOCOL, farm(session(10, session_id=99), session(11, session_id=2)),
               answers={"machines_ctxsession": ctx_rows(UDP_TEXT)})  # fmt: skip
    assert status(sink, "ICA-02", "10") == "unknown"
    assert status(sink, "ICA-02", "11") == "info"


def test_session_id_minus_one_is_matched_only_when_there_is_no_doubt(run):
    answers = {"machines_ctxsession": ctx_rows(UDP_TEXT)}
    sink = run(PROTOCOL, farm(session(10, session_id=-1)), answers=answers)
    assert one(sink, "ICA-01", "10").value == 2
    sink = run(PROTOCOL, farm(session(10, session_id=-1), session(11, session_id=-1)), answers=answers)
    assert {status(sink, "ICA-01", "10"), status(sink, "ICA-01", "11")} == {"unknown"}


def test_rdp_and_disconnected_sessions_do_not_apply(run):
    sink = run(PROTOCOL, farm(session(10, protocol="RDP"), session(11, state="Disconnected")))
    assert {o.read for o in sink.observations} == {"not_applicable"}
    assert len(sink.ps.calls) == 1


def test_protocol_host_limit_is_said(run):
    rows = farm(*(session(n, host=f"h{n}") for n in range(1, 4)))
    answers = {"machines_ctxsession": ctx_rows(UDP_TEXT)}
    sink = run(PROTOCOL, rows, answers=answers, max_machines=2)
    assert len(sink.ps.calls) == 3
    skipped = one(sink, "ICA-01", "3")
    assert skipped.read == "failed" and "limit" in skipped.reason
