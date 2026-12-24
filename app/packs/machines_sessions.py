"""Stuck sessions (STK) and session protocol details (ICA). One row for each session, named by its UID."""

from __future__ import annotations

from typing import Any

from app.context import Context
from app.judge import info, show
from app.models import Check, Judge, RemoteError, Verdict
from app.packs import machines_ctxsession
from app.packs.machines_ctxsession import SessionText
from app.packs.machines_hosts import account, excluded, is_auth, limit_reason
from app.packs.machines_inventory import ALL_SESSIONS, Inventory, Loader, Row, hours_since, inventory
from app.packs.machines_rules import BOTH, Limits, same

HOURS = {"stuck_session_hours": 8}
MINUTES = {"stuck_logon_minutes": 10}
LONG_RUNNING = ("STK-05", "STK-06")
# Fields each rule needs. A field Citrix did not send makes the rule unknown for that session.
RULE_FIELDS = {
    "STK-01": ("state", "user", "logon_in_progress", "state_changed"),
    "STK-02": ("app_state", "state_changed"),
    "STK-03": ("state", "state_changed"),
    "STK-04": ("connection_mode", "state_changed"),
    "STK-05": ("brokered", "brokering_duration", "state_changed", "state"),
    "STK-06": ("brokered", "brokering_duration", "establishment_duration", "state"),
    "STK-13": ("state", "app_state", "state_changed", "brokered"),
}
RULES = tuple(RULE_FIELDS)[:6]
# Shown for each listed session: check, field.
TEXT_DETAILS = {
    "STK-08": "catalog",
    "STK-09": "delivery_group",
    "STK-11": "state",
    "STK-12": "app_state",
    "STK-16": "client_address",
    "STK-17": "connection_mode",
    "STK-18": "protocol",
}
FLAG_DETAILS = {"STK-14": "logon_in_progress", "STK-15": "logoff_in_progress"}


# Rules ---------------------------------------------------------------------
def older(value: float | None, limit: float) -> bool | None:
    return None if value is None else value > limit


def matches(rule: str, f: Row, t: Limits) -> bool | None:
    """Whether a rule lists a session. None: the time of the last change is not known."""
    changed = f["hours_since_change"]
    hours = float(t.get("stuck_session_hours", 8))
    minutes = float(t.get("stuck_logon_minutes", 10)) / 60
    brokered_long_ago = (
        bool(older(f["hours_since_brokering"], hours)) and (f["brokering_duration_ms"] or 0) > 0
    )
    match rule:
        case "STK-01":
            applies = same(f["state"], "Connected") and not f["user"] and f["logon_in_progress"] is True
            return applies and older(changed, minutes)
        case "STK-02":
            return same(f["app_state"], "PreLogon") and older(changed, minutes)
        case "STK-03":
            return not same(f["state"], "Active") and older(changed, hours)
        case "STK-04":
            return same(f["connection_mode"], "Unbrokered") and older(changed, hours)
        case "STK-05":
            return brokered_long_ago and older(changed, hours)
        case "STK-06":
            return brokered_long_ago and (f["establishment_duration_ms"] or 0) > 0
    raise KeyError(rule)


def _age(hours: float | None) -> str:
    if hours is None:
        return "an unknown time"
    return f"{hours * 60:.0f} minutes" if hours < 1 else f"{hours:.1f} hours"


def _rule_judge(rule: str) -> Judge:
    def judge(value: Row, t: Limits) -> Verdict:
        if "sessions_checked" in value:
            return Verdict("ok", f"None found in {value['sessions_checked']} sessions")
        listed = matches(rule, value, t)
        if listed is None:
            return Verdict("unknown", "The time of the last change is not known")
        since = value["hours_since_brokering"] if rule == "STK-06" else value["hours_since_change"]
        who = value["user"] or value["brokering_user"] or "No user"
        text = f"{who}: {value['state']} for {_age(since)}"
        if rule == "STK-06":
            text = f"{who}: {value['state']}, started {_age(since)} ago"
        if not listed:
            return Verdict("ok", f"{text}, within the limit")
        if rule in LONG_RUNNING and same(value["state"], "Active"):
            return Verdict("info", f"Long-running, in use. {text}")
        return Verdict("warning", text)

    return judge


def _user(value: Row, _t: Limits) -> Verdict:
    if value["user"]:
        return Verdict("info", value["user"])
    if value["brokering_user"]:
        return Verdict("warning", f"{value['brokering_user']} (asked for the session, not signed in)")
    return Verdict("error", "No user")


def _changed(f: Row, t: Limits) -> Verdict:
    changed = f["hours_since_change"]
    if changed is None:
        return Verdict("unknown", "The time of the last change is not known")
    hours = float(t["stuck_session_hours"])
    text = f"{_age(changed)} ago"
    starting = same(f["app_state"], "PreLogon") or same(f["state"], "Connected")
    if starting and changed > float(t["stuck_logon_minutes"]) / 60:
        return Verdict("error", text)
    if changed > hours and same(f["state"], "Disconnected"):
        return Verdict("error", text)
    if changed > hours and older(f["hours_since_brokering"], hours):
        if same(f["state"], "Active"):
            return Verdict("info", f"{text}, long-running and in use")
        return Verdict("error", text)
    return Verdict("ok", text)


def _bad(states: dict[Any, str]) -> Judge:
    """Named values are bad, everything else is ok."""

    def judge(value: Any, _t: Limits) -> Verdict:
        found = next((status for bad, status in states.items() if same(value, bad)), "ok")
        return Verdict(found, show(value) if value != "" else "None")  # type: ignore[arg-type]

    return judge


def _shown(value: Any) -> str:
    return "None" if value == "" else show(value)


FACTS_DOC = (
    '{"state", "app_state", "user", "brokering_user", "connection_mode": str, "" when null, '
    '"logon_in_progress": bool|null, "hours_since_change", "hours_since_brokering": number|null, '
    '"brokering_duration_ms", "establishment_duration_ms": number|null}'
)
RULE_DOC = (
    f"{FACTS_DOC}, one row for each session that matches the rule. When none does, one row for "
    '"All sessions" with {"sessions_checked": int}'
)
TEXT_DOC = 'str, "" when Citrix holds nothing'


def _check(check_id: str, title: str, judge: Judge, doc: str, limits: Limits | None = None) -> Check:
    return Check(check_id, title, BOTH, judge, "", doc, dict(limits or {}))


def _rule(check_id: str, title: str, limits: Limits) -> Check:
    return _check(check_id, title, _rule_judge(check_id), RULE_DOC, limits)


STUCK_CHECKS = [
    _rule("STK-01", "Connected with no user during sign-in", MINUTES),
    _rule("STK-02", "Stuck before sign-in", MINUTES),
    _rule("STK-03", "Not active for too long", HOURS),
    _rule("STK-04", "Not brokered and unchanged for too long", HOURS),
    _rule("STK-05", "Brokered long ago with no change", HOURS),
    _rule("STK-06", "Brokered and established long ago", HOURS),
    _check("STK-07", "Machine", info(_shown), 'str: DNS name, or the machine name, "" when neither is known'),
    _check("STK-08", "Machine catalog", info(_shown), TEXT_DOC),
    _check("STK-09", "Delivery group", info(_shown), TEXT_DOC),
    _check(
        "STK-10", "User", _user, '{"user": UserName, "brokering_user": BrokeringUserName}: str, "" when null'
    ),
    _check("STK-11", "Session state", _bad({"Connected": "warning"}), "str: Connected, Active, Disconnected"),
    _check(
        "STK-12", "Application state", _bad({"PreLogon": "warning"}), "str: AppState, for example PreLogon"
    ),
    _check("STK-13", "Last state change", _changed, FACTS_DOC, {**HOURS, **MINUTES}),
    _check("STK-14", "Sign-in in progress", _bad({True: "error"}), "bool"),
    _check("STK-15", "Sign-out in progress", _bad({True: "error"}), "bool"),
    _check("STK-16", "Client address", _bad({"127.0.0.1": "warning"}), TEXT_DOC),
    _check("STK-17", "Connection mode", _bad({"Unbrokered": "warning"}), "str: ConnectionMode"),
    _check("STK-18", "Protocol", _bad({"Console": "error", "RDP": "warning"}), "str: HDX, RDP or Console"),
    _check("STK-19", "Site name", info(_shown), "str: Citrix site name"),
]
PROTOCOL_CHECKS = [
    _check("ICA-01", "Session number", info(), "int: Windows session number on the machine"),
    _check(
        "ICA-02",
        "Connection",
        info(),
        '{"transport", "local_address", "remote_address", "client_address"}: str',
    ),
    _check("ICA-03", "Security", info(), '{"protocol", "cipher", "strength", "ica_encryption"}: str'),
    _check("ICA-04", "ICA statistics", info(), "{statistic name: value as text}"),
    _check(
        "ICA-05",
        "EDT statistics",
        info(),
        '{channel name: {"bandwidth": str, "rtt": str, "mtu": int|null}}. Not applicable over TCP',
    ),
    _check("ICA-06", "Rendezvous version", info(), "str"),
    _check("ICA-07", "HDX Direct state", info(), "str"),
    _check("ICA-08", "Reducer version", info(), "str"),
]
STUCK_IDS = tuple(c.id for c in STUCK_CHECKS)
DETAIL_IDS = STUCK_IDS[6:]
PROTOCOL_IDS = tuple(c.id for c in PROTOCOL_CHECKS)
# Protocol check: {value name: line in the ctxsession text}. A single "" name gives the plain text.
PROTOCOL_LINES = {
    "ICA-02": {
        "transport": "transport protocols",
        "local_address": "local address",
        "remote_address": "remote address",
        "client_address": "client address",
    },
    "ICA-03": {
        "protocol": "security protocol",
        "cipher": "security cipher",
        "strength": "cipher strength",
        "ica_encryption": "ica encryption",
    },
    "ICA-06": {"": "rendezvous version"},
    "ICA-07": {"": "hdx direct state"},
    "ICA-08": {"": "reducer version"},
}


# Collecting ----------------------------------------------------------------
def _sessions(ctx: Context, checks: tuple[str, ...], load: Loader) -> Inventory | None:
    """The list, or None once a missing or empty list has been reported."""
    try:
        inv = load(ctx)
        inv.require("sessions")
    except RemoteError as err:
        ctx.failed(checks, ALL_SESSIONS, err)
        return None
    if not inv.sessions:
        ctx.na(checks, ALL_SESSIONS, "The site has no sessions")
        return None
    return inv


def session_facts(session: Row) -> Row:
    return {
        "state": session.get("state") or "",
        "app_state": session.get("app_state") or "",
        "user": session.get("user") or "",
        "brokering_user": session.get("brokering_user") or "",
        "connection_mode": session.get("connection_mode") or "",
        "logon_in_progress": session.get("logon_in_progress"),
        "hours_since_change": hours_since(session.get("state_changed")),
        "hours_since_brokering": hours_since(session.get("brokered")),
        "brokering_duration_ms": session.get("brokering_duration"),
        "establishment_duration_ms": session.get("establishment_duration"),
    }


def _missing(session: Row, names: tuple[str, ...]) -> str:
    absent = [name for name in names if name not in session]
    return f"Citrix did not return {', '.join(absent)}" if absent else ""


def collect_stuck(ctx: Context, load: Loader = inventory) -> None:
    inv = _sessions(ctx, STUCK_IDS, load)
    if inv is None:
        return
    limits = {name: ctx.threshold(name, default) for name, default in {**HOURS, **MINUTES}.items()}
    listed: dict[str, tuple[Row, Row]] = {}
    reported: set[str] = set()
    for session in inv.sessions:
        ctx.check_cancelled()
        uid, facts = str(session["uid"]), session_facts(session)
        for rule in RULES:
            reason = _missing(session, RULE_FIELDS[rule])
            found = None if reason else matches(rule, facts, limits)
            if found is False:
                continue
            reported.add(rule)
            if found:
                ctx.observe(rule, uid, facts)
                listed[uid] = (session, facts)
            else:
                ctx.failed(rule, uid, reason or "Citrix did not say when the session last changed")
    for rule in RULES:
        if rule not in reported:
            ctx.observe(rule, ALL_SESSIONS, {"sessions_checked": len(inv.sessions)})
    if not listed:
        ctx.na(DETAIL_IDS, ALL_SESSIONS, "No session is listed as stuck or long-running")
    for uid, (session, facts) in listed.items():
        _details(ctx, uid, session, facts, inv)


def _details(ctx: Context, uid: str, session: Row, facts: Row, inv: Inventory) -> None:
    def give(check: str, names: tuple[str, ...], value: Any) -> None:
        if reason := _missing(session, names):
            ctx.failed(check, uid, reason)
        else:
            ctx.observe(check, uid, value)

    give("STK-07", ("dns_name", "machine_name"), session.get("dns_name") or session.get("machine_name") or "")
    for check, name in TEXT_DETAILS.items():
        give(check, (name,), session.get(name) or "")
    for check, name in FLAG_DETAILS.items():
        give(check, (name,), session.get(name))
    users = {"user": facts["user"], "brokering_user": facts["brokering_user"]}
    give("STK-10", ("user", "brokering_user"), users)
    give("STK-13", RULE_FIELDS["STK-13"], facts)
    if inv.site_name:
        ctx.observe("STK-19", uid, inv.site_name)
    else:
        ctx.failed("STK-19", uid, inv.errors.get("site") or "Citrix did not return the site name")


# Protocol details ----------------------------------------------------------
def _skip_reason(ctx: Context, session: Row) -> str:
    protocol = str(session.get("protocol") or "")
    if ctx.windows is None:
        return "No Windows account is set, so machines are not read"
    if excluded(ctx, session):
        return "The machine is on the exclusion list"
    if protocol and not same(protocol, "HDX"):
        return f"The session uses {protocol}, not HDX"
    return "The session is disconnected" if same(session.get("state"), "Disconnected") else ""


def collect_protocol(ctx: Context, load: Loader = inventory) -> None:
    inv = _sessions(ctx, PROTOCOL_IDS, load)
    if inv is None:
        return
    hosts: dict[str, list[Row]] = {}
    on_host: dict[str, int] = {}
    for session in inv.sessions:
        uid, host = str(session["uid"]), str(session.get("dns_name") or "").casefold()
        on_host[host] = on_host.get(host, 0) + 1
        if reason := _skip_reason(ctx, session):
            ctx.na(PROTOCOL_IDS, uid, reason)
        elif not host:
            ctx.failed(PROTOCOL_IDS, uid, "The session's machine has no DNS name in Citrix")
        else:
            hosts.setdefault(host, []).append(session)
    names = sorted(hosts)
    limit = int(ctx.site.get("max_machines"))
    if len(names) > limit:
        ctx.progress(f"Over the machine limit: sessions on {limit} of {len(names)} machines are read")
        reason = limit_reason(limit, len(names), "machines with sessions")
        for host in names[limit:]:
            _fail_host(ctx, hosts[host], reason)
    for host, found in _read_hosts(ctx, names[:limit]):
        if isinstance(found, (RemoteError, str)):
            _fail_host(ctx, hosts[host], found)
        else:
            for session in hosts[host]:
                _protocol(ctx, session, found, on_host[host] == 1)


def _fail_host(ctx: Context, sessions: list[Row], reason: str | RemoteError) -> None:
    for session in sessions:
        ctx.failed(PROTOCOL_IDS, str(session["uid"]), reason)


def _read_hosts(ctx: Context, names: list[str]) -> list[tuple[str, list[SessionText] | RemoteError | str]]:
    gate = account(ctx)
    waiting = list(names)
    results: list[tuple[str, Any]] = []
    while waiting and not gate.proven and not gate.refused:
        ctx.check_cancelled()
        host = waiting.pop(0)
        try:
            found: Any = machines_ctxsession.read_host(ctx, host)
        except RemoteError as err:
            found = err
        if is_auth(found):
            gate.refused = host
        elif not isinstance(found, RemoteError):
            gate.proven = True
        results.append((host, found))
    if gate.refused:
        reason = f"Not tried: {gate.refused} refused the account, and more tries could lock it"
        return results + [(host, reason) for host in waiting]
    if waiting:
        ctx.progress(f"Reading session details on {len(waiting)} machines")
    return results + ctx.map(lambda host: machines_ctxsession.read_host(ctx, host), waiting)


def _protocol(ctx: Context, session: Row, texts: list[SessionText], alone: bool) -> None:
    uid = str(session["uid"])
    try:
        text = machines_ctxsession.find(texts, session.get("session_id"), alone)
    except RemoteError as err:
        ctx.failed(PROTOCOL_IDS, uid, err)
        return
    ctx.observe("ICA-01", uid, text.session_id)
    for check, lines in PROTOCOL_LINES.items():
        absent = [line for line in lines.values() if line not in text.fields]
        if absent:
            ctx.failed(check, uid, f"ctxsession did not report: {', '.join(absent)}")
        else:
            values = {name: text.fields[line] for name, line in lines.items()}
            ctx.observe(check, uid, values.get("", values))
    if text.statistics:
        ctx.observe("ICA-04", uid, text.statistics)
    else:
        ctx.failed("ICA-04", uid, "ctxsession did not report ICA statistics")
    if text.edt:
        ctx.observe("ICA-05", uid, text.edt)
    elif text.transport == "TCP":
        ctx.na("ICA-05", uid, "The session uses TCP, so EDT is not in use")
    else:
        ctx.failed("ICA-05", uid, "ctxsession did not report EDT statistics")
