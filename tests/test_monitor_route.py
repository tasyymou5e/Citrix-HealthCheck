"""GET /api/trends."""

from datetime import UTC, datetime, timedelta

import pytest
from test_server_kit import kit  # noqa: F401

# ruff: noqa: F811


def ago(hours):
    return (datetime.now(UTC) - timedelta(hours=hours)).isoformat()


def add_readings(kit, site, hours, rtt):
    kit.sql(
        "INSERT INTO session_latency (site_id, session_key, at, rtt_ms, latency_ms, source)"
        " SELECT %s, 's' || n, now() - make_interval(hours => %s) + n * interval '1 second', %s, 5, 'session'"
        " FROM generate_series(1, 40) n",
        site,
        hours,
        rtt,
    )


def test_a_period_with_comparison(kit):
    site = kit.site()
    add_readings(kit, site, 2, 300)
    add_readings(kit, site, 14, 100)
    query = {"site_id": site, "start": ago(12), "end": ago(0), "compare": "true"}
    answer = kit.client.get("/api/trends", params=query)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["network"]["count"] == 40 and body["network"]["slow"] == 40
    assert body["comparison"]["network"]["count"] == 40
    assert body["comparison"]["change"]["rtt_p95"] == pytest.approx(200, abs=1)
    assert body["verdict"]["text"] and len(body["network"]["series"]["rtt_p95"]) == len(body["times"])


def test_the_last_week_by_default_also_when_nothing_was_collected(kit):
    answer = kit.client.get("/api/trends", params={"site_id": kit.site()})
    body = answer.json()
    assert answer.status_code == 200 and body["comparison"] is None
    length = datetime.fromisoformat(body["end"]) - datetime.fromisoformat(body["start"])
    assert timedelta(days=6, hours=22) <= length <= timedelta(days=7, hours=2)
    assert body["verdict"]["status"] != "ok" and body["network"]["p95"] is None


@pytest.mark.parametrize(
    ("query", "status"),
    [
        ({"start": ago(1), "end": ago(2)}, 400),
        ({"start": ago(-5)}, 400),
        ({"start": ago(24 * 900)}, 400),
        ({"end": "0001-01-01T00:00:00+14:00"}, 400),
        ({"start": "yesterday"}, 422),
        ({"site_id": 999}, 404),
    ],
)
def test_wrong_requests_get_a_message(kit, query, status):
    answer = kit.client.get("/api/trends", params={"site_id": kit.site()} | query)
    assert answer.status_code == status and set(answer.json()) == {"message"}
