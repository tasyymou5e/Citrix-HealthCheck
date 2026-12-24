"""What this app itself reports about the run: score, run time, exclusions, title, footer, mail and syslog.

Every value is read from this run's stored results, the saved settings or the audit log. The pack is
last in the catalogue, so the results of the other packs are already stored when it runs."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row

from app import settings, sites
from app.context import Context
from app.judge import show
from app.models import Check, Judge, Pack, Verdict

Conn = psycopg.Connection[dict[str, Any]]
BOTH = frozenset({"onprem", "cloud"})
JUDGED = ("ok", "warning", "error")
LISTED = ("error", "warning", "unknown")
FOOTER = {
    "SITE-03": "database",
    "SITE-07": "licence_server",
    "SITE-08": "licence_port",
    "SITE-09": "licence_edition",
    "SITE-10": "licence_model",
    "SITE-12": "grace_hours_left",
    "SITE-13": "connection_leasing",
    "SITE-14": "local_host_cache",
}
FOOTER_TEXT = {
    "database": "Database",
    "licence_server": "Licence server",
    "licence_port": "Licence port",
    "licence_edition": "Licence edition",
    "licence_model": "Licence model",
    "grace_hours_left": "Licence grace hours left",
    "connection_leasing": "Connection leasing",
    "local_host_cache": "Local host cache",
}
UPTIME, SESSION_HOURS, RETRIES = "vda_uptime_warning_days", "stuck_session_hours", "pvs_retries_warning_above"
RETRIES_DEFAULT = 100


# Rules ---------------------------------------------------------------------
def health_score(counts: dict[str, int]) -> dict[str, int | None]:
    """100 less the share of errors, rounded down. None when no result could be judged."""
    judged = sum(counts.get(s, 0) for s in JUDGED)
    asked = judged + counts.get("unknown", 0)
    return {
        "score": 100 * (judged - counts.get("error", 0)) // judged if judged else None,
        "coverage": 100 * judged // asked if asked else 0,
        "judged": judged,
        "errors": counts.get("error", 0),
    }


def judge_score(value: Any, _t: dict[str, Any]) -> Verdict:
    if value["score"] is None:
        return Verdict("unknown", "Not available. No result of this run could be judged")
    return Verdict(
        "info",
        f"{value['score']} of 100. {value['errors']:,} errors in {value['judged']:,} judged results."
        f" {value['coverage']}% of the results could be judged",
    )


def judge_runtime(value: Any, _t: dict[str, Any]) -> Verdict:
    minutes, seconds = divmod(int(value["seconds"]), 60)
    return Verdict("info", f"{minutes} min {seconds} s so far, started {_moment(value['started'])}")


def judge_exclusions(value: Any, _t: dict[str, Any]) -> Verdict:
    return Verdict("info", f"Left out: {', '.join(value)}" if value else "Nothing is left out")


def judge_errors_only(value: Any, _t: dict[str, Any]) -> Verdict:
    return Verdict(
        "info", f"An errors-only report lists {value['listed']:,} of {value['total']:,} results so far"
    )


def judge_text(value: Any, _t: dict[str, Any]) -> Verdict:
    return Verdict("info", show(value))


def judge_footer(value: Any, _t: dict[str, Any]) -> Verdict:
    score = value["health_score"]
    parts = [f"Health score: {'not available' if score is None else score}"]
    parts.append(f"Uptime limit: {value['uptime_limit_days']:g} days")
    parts.append(f"Longest disconnected time: {value['disconnected_limit_hours']:g} hours")
    parts += [f"{FOOTER_TEXT[k]}: {show(value[k])}" for k in FOOTER_TEXT if value.get(k) not in (None, "")]
    missing = [FOOTER_TEXT[k] for k in value["not_read"]]
    if missing:
        parts.append(f"Not read in this run: {', '.join(missing)}")
    return Verdict("info", ". ".join(parts))


def _sent(value: dict[str, Any], what: str, where: str) -> Verdict:
    last = value["last"]
    if last is None:
        return Verdict("info", f"{where}. No {what} was sent for this site yet")
    if not last["sent"]:
        reason = str(last["reason"] or "No reason was recorded").rstrip(".")
        return Verdict("warning", f"{where}. The last {what} was not sent: {reason}")
    return Verdict("ok", f"{where}. Last sent {_moment(last['at'])}")


def judge_syslog(value: Any, _t: dict[str, Any]) -> Verdict:
    if not value["enabled"]:
        return Verdict("info", "Syslog is off. Turn it on in Settings to send each run to a log server")
    if not value["host"]:
        return Verdict("error", "Syslog is on, but no server is set. Enter the server in Settings")
    return _sent(value, "log", f"To {value['host']} port {value['port']} over {value['protocol'].upper()}")


def judge_mail(value: Any, _t: dict[str, Any]) -> Verdict:
    if not value["enabled"]:
        return Verdict("info", "Email is off. Turn it on in Settings to send reports")
    missing = [
        n
        for n, there in (
            ("a server", value["host"]),
            ("a sender", value["sender"]),
            ("recipients", value["recipients"]),
        )
        if not there
    ]
    if missing:
        return Verdict("error", f"Email is on, but {' and '.join(missing)} must be set in Settings")
    if value["tls"] == "none" and value["password"] != "not_used":  # noqa: S105
        return Verdict(
            "error", "A password is never sent without encryption. Choose STARTTLS or TLS in Settings"
        )
    if value["password"] in ("none", "needs_password", "refused"):
        return Verdict(
            "error", "Email is on, but the mail password is missing or was refused. Enter it again"
        )
    where = f"To {value['recipients']} recipient{'' if value['recipients'] == 1 else 's'} by {value['host']}"
    if value["tls"] == "none":
        return Verdict("warning", f"{where}. Encryption is turned off, so reports travel in clear text")
    return _sent(value, "report", where)


def judge_sites(value: Any, _t: dict[str, Any]) -> Verdict:
    return Verdict(
        "info", f"{value['sites']:,} sites set up, {value['scheduled']:,} with a scheduled health check"
    )


def judge_retries(value: Any, _t: dict[str, Any]) -> Verdict:
    return Verdict("info", f"PVS devices with more than {value:g} retries get a warning")


def _moment(iso: str) -> str:
    return f"{iso[:16].replace('T', ' ')} UTC"


# Checks --------------------------------------------------------------------
def _check(number: int, title: str, judge: Judge, doc: str, **limits: Any) -> Check:
    pvs = number == 11
    return Check(
        id=f"OUT-{number:02}",
        title=title,
        kinds=BOTH,
        judge=judge,
        value_doc=f"{doc}. Entity: site name as set up in the app",
        thresholds=limits,
        needs_pvs=pvs,
    )


_LAST = (
    '"last": null when never sent for this site, else {"at": ISO 8601 UTC, "sent": bool, "reason": str|null}'
)
CHECKS: list[Check] = [
    _check(
        1,
        "Infrastructure health score",
        judge_score,
        'dict {"score": int 0-100|null when nothing could be judged, "coverage": int percent,'
        ' "judged": int, "errors": int}, counted over the stored results of this run',
    ),
    _check(
        2, "Run time", judge_runtime, 'dict {"started": ISO 8601 UTC, "seconds": number until this check ran}'
    ),
    _check(4, "Exclusions", judge_exclusions, "list of str, the name patterns this run leaves out"),
    _check(
        5,
        "Errors-only report",
        judge_errors_only,
        'dict {"listed": int, "total": int}, results of this run that are errors, warnings or unknown, and all',
    ),
    _check(
        6,
        "Report title",
        judge_text,
        "str, '<name in the app> for Site <Citrix site name> v<major.minor>'",
    ),
    _check(
        7,
        "Report footer",
        judge_footer,
        'dict {"health_score": int|null, "uptime_limit_days", "disconnected_limit_hours": number,'
        f' "not_read": list of the next keys that this run did not read, {", ".join(FOOTER_TEXT)}:'
        " the value of the matching site check}",
    ),
    _check(
        8,
        "Syslog",
        judge_syslog,
        f'dict {{"enabled": bool, "host": str, "port": int, "protocol": "udp"|"tcp", {_LAST}}}',
    ),
    _check(
        9,
        "Report by email",
        judge_mail,
        'dict {"enabled": bool, "host": str, "sender": bool, "tls": "starttls"|"tls"|"none", "recipients": int,'
        ' "password": "not_used"|"none"|"needs_password"|"refused"|"ready", ' + _LAST + "}",
    ),
    _check(
        10, "Sites in the app", judge_sites, 'dict {"sites": int, "scheduled": int with a health schedule}'
    ),
    _check(
        11,
        "PVS retry limit",
        judge_retries,
        "number of retries",
        **{RETRIES: RETRIES_DEFAULT},
    ),
]


# Reading -------------------------------------------------------------------
def connect() -> Conn:
    """A short, read-only connection of its own. Collectors get no database."""
    return psycopg.connect(
        settings.database_url(),
        row_factory=dict_row,
        connect_timeout=5,
        options="-c default_transaction_read_only=on -c statement_timeout=15000",
    )


class Unread(Exception):
    """A value could not be read. The text says why."""


class NotAsked(Exception):
    """This run did not include what the value comes from."""


def _run(ctx: Context, conn: Conn) -> dict[str, Any]:
    row = conn.execute(
        "SELECT id, site_name, packs, started_at FROM runs WHERE site_id = %s AND status = 'running'"
        " ORDER BY started_at DESC LIMIT 1",
        (ctx.site.id,),
    ).fetchone()
    if not row:
        raise Unread("The app found no running check for this site in its database")
    return row


def _counts(ctx: Context, conn: Conn) -> dict[str, int]:
    rows = conn.execute(
        "SELECT status, count(*) AS n FROM results WHERE run_id = %s GROUP BY status",
        (_run(ctx, conn)["id"],),
    ).fetchall()
    return {row["status"]: row["n"] for row in rows}


def _values(conn: Conn, run: dict[str, Any], checks: list[str]) -> dict[str, Any]:
    """The first stored value of each check. A check without a value is left out."""
    rows = conn.execute(
        "SELECT DISTINCT ON (check_id) check_id, value FROM results"
        " WHERE run_id = %s AND check_id = ANY(%s) AND value IS NOT NULL ORDER BY check_id, entity",
        (run["id"], checks),
    ).fetchall()
    return {row["check_id"]: row["value"] for row in rows if row["value"] is not None}


def _score(ctx: Context, conn: Conn) -> Any:
    return health_score(_counts(ctx, conn))


def _runtime(ctx: Context, conn: Conn) -> Any:
    started = _run(ctx, conn)["started_at"].astimezone(UTC)
    return {
        "started": started.isoformat(),
        "seconds": max(0.0, round((datetime.now(UTC) - started).total_seconds(), 1)),
    }


def _errors_only(ctx: Context, conn: Conn) -> Any:
    counts = _counts(ctx, conn)
    return {"listed": sum(counts.get(s, 0) for s in LISTED), "total": sum(counts.values())}


def _title(ctx: Context, conn: Conn) -> Any:
    run = _run(ctx, conn)
    found = _values(conn, run, ["SITE-04", "SITE-05", "DDC-01"])
    version = found.get("SITE-05") or found.get("DDC-01")
    if isinstance(version, dict):
        version = version.get("internal") or version.get("external")
    number = re.match(r"\d+\.\d+", str(version or ""))
    if not found.get("SITE-04") or not number:
        if "site" not in run["packs"] or ("controllers" not in run["packs"] and ctx.site.kind != "cloud"):
            raise NotAsked(
                "The title needs the site and controller checks, and this run leaves one of them out"
            )
        raise Unread("This run could not read the Citrix site name and version")
    return f"{run['site_name']} for Site {found['SITE-04']} v{number[0]}"


def _footer(ctx: Context, conn: Conn) -> Any:
    from app import catalog

    run = _run(ctx, conn)
    known = catalog.checks()
    kind = "cloud" if ctx.site.kind == "cloud" else "onprem"
    wanted = [c for c in FOOTER if kind in known[c].kinds]
    found = _values(conn, run, wanted)
    return {
        "health_score": health_score(_counts(ctx, conn))["score"],
        "uptime_limit_days": _limit(ctx, UPTIME),
        "disconnected_limit_hours": _limit(ctx, SESSION_HOURS),
        "not_read": [FOOTER[c] for c in wanted if c not in found],
    } | {FOOTER[c]: value for c, value in found.items()}


def _limit(ctx: Context, name: str) -> Any:
    """The limit in force: the site's own, or the default of the check that uses it."""
    from app import catalog

    default = next(c.thresholds[name] for c in catalog.checks().values() if name in c.thresholds)
    return ctx.threshold(name, default)


def _last_sent(ctx: Context, conn: Conn, event: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT at, detail FROM audit WHERE event = %s AND site_id = %s ORDER BY id DESC LIMIT 1",
        (event, ctx.site.id),
    ).fetchone()
    if not row:
        return None
    detail = row["detail"]
    return {
        "at": row["at"].astimezone(UTC).isoformat(),
        "sent": bool(detail.get("sent")),
        "reason": detail.get("reason"),
    }


def _syslog(ctx: Context, conn: Conn) -> Any:
    saved = settings.stored(conn)["syslog"]
    return {k: saved[k] for k in ("enabled", "host", "port", "protocol")} | {
        "last": _last_sent(ctx, conn, "syslog.sent")
    }


def _mail(ctx: Context, conn: Conn) -> Any:
    saved = settings.stored(conn)["mail"]
    return {
        "enabled": saved["enabled"],
        "host": saved["host"],
        "sender": bool(saved["from"]),
        "tls": saved["tls"],
        "recipients": len(saved["to"]),
        "password": sites.mail_state(conn)["state"] if saved["use_password"] else "not_used",
        "last": _last_sent(ctx, conn, "report.sent"),
    }


def _sites(_ctx: Context, conn: Conn) -> Any:
    return conn.execute(
        "SELECT (SELECT count(*) FROM sites) AS sites, (SELECT count(DISTINCT site_id) FROM schedules"
        " WHERE kind = 'health' AND enabled) AS scheduled"
    ).fetchone()


READERS: dict[str, Callable[[Context, Conn], Any]] = {
    "OUT-01": _score,
    "OUT-02": _runtime,
    "OUT-05": _errors_only,
    "OUT-06": _title,
    "OUT-07": _footer,
    "OUT-08": _syslog,
    "OUT-09": _mail,
    "OUT-10": _sites,
}


def collect(ctx: Context) -> None:
    ctx.progress("Reading the results of this run and the app settings")
    name = ctx.site.name
    ctx.observe("OUT-04", name, [str(p) for p in ctx.site.get("exclusions") or []])
    if ctx.site.get("pvs_servers"):
        ctx.observe("OUT-11", name, ctx.threshold(RETRIES, RETRIES_DEFAULT))
    left = dict(READERS)
    try:
        with connect() as conn:
            for check, read in READERS.items():
                try:
                    ctx.observe(check, name, read(ctx, conn))
                except Unread as err:
                    ctx.failed(check, name, str(err))
                except NotAsked as err:
                    ctx.na(check, name, str(err))
                left.pop(check)
    except (psycopg.Error, OSError, settings.ConfigurationError) as err:
        ctx.failed(left, name, f"The app could not read its own database ({type(err).__name__})")


PACKS = [
    Pack(
        id="output",
        title="Reports and messages",
        description="Checks what the app itself does with a run: health score, run time, exclusions,"
        " report title and footer, email and syslog.",
        checks=tuple(check.id for check in CHECKS),
        collect=collect,
        needs_windows=False,
    )
]
