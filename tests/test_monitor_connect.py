"""The Monitor OData client and the TCP probe."""

from __future__ import annotations

import socket
from urllib.parse import unquote

import pytest
import requests
import responses

from app.connect.odata import ODataClient, service_address
from app.connect.tcp import probe
from app.models import RemoteError, Secret, Site, WindowsCredential

BASE = "https://ddc1.example/Citrix/Monitor/OData/v4/Data"
PLAIN = BASE.replace("https", "http", 1)
ACCOUNT = WindowsCredential("CORP\\svc", Secret("not-a-real-password"))


def client(waits: list[float] | None = None, **config) -> ODataClient:
    config.setdefault("controllers", ["ddc1.example"])
    sleep = (waits if waits is not None else []).append
    return ODataClient(Site(1, "Test", "onprem", config, {}), ACCOUNT, sleep=sleep)


@responses.activate
def test_reads_every_page():
    responses.get(f"{BASE}/Sessions", json={"value": [{"n": 1}], "@odata.nextLink": f"{BASE}/Next?$skip=1"})
    responses.get(f"{BASE}/Next", json={"value": [{"n": 2}]})
    assert [r["n"] for r in client().get("Sessions?$filter=A ge 1")] == [1, 2]
    assert unquote(responses.calls[0].request.url).endswith("Sessions?$filter=A ge 1")


@responses.activate
def test_next_link_to_another_server_stays_on_ours():
    responses.get(
        f"{BASE}/Sessions",
        json={"value": [], "@odata.nextLink": "https://evil.example/Citrix/Monitor/OData/v4/Data/Next"},
    )
    responses.get(f"{BASE}/Next", json={"value": [{"n": 2}]})
    assert [r["n"] for r in client().get("Sessions")] == [2]


@responses.activate
@pytest.mark.parametrize(
    "link", ["https://ddc1.example/other/path", f"{BASE}/../../../x", f"{BASE}/Sessions"]
)
def test_a_bad_or_repeated_next_link_stops(link):
    responses.get(f"{BASE}/Sessions", json={"value": [], "@odata.nextLink": link})
    with pytest.raises(RemoteError, match="page"):
        list(client().get("Sessions"))


@responses.activate
def test_waits_as_asked_when_throttled():
    responses.get(f"{BASE}/Sessions", status=429, headers={"Retry-After": "7"})
    responses.get(f"{BASE}/Sessions", status=503)
    responses.get(f"{BASE}/Sessions", json={"value": [{"n": 1}]})
    waits: list[float] = []
    assert len(list(client(waits).get("Sessions"))) == 1
    assert sum(waits) >= 7


@responses.activate
def test_gives_up_when_throttling_never_ends():
    responses.get(f"{BASE}/Sessions", status=429)
    with pytest.raises(RemoteError, match="busy"):
        list(client().get("Sessions"))
    assert len(responses.calls) == 5


@responses.activate
def test_a_refused_account_is_never_tried_again():
    responses.get(f"{BASE}/Sessions", status=401)
    one = client()
    for _ in range(2):
        with pytest.raises(RemoteError) as caught:
            list(one.get("Sessions"))
        assert caught.value.kind == "auth"
        assert "not-a-real-password" not in str(caught.value)
    assert len(responses.calls) == 1


@responses.activate
@pytest.mark.parametrize(
    ("status", "kind"), [(403, "denied"), (400, "protocol"), (302, "protocol"), (500, "protocol")]
)
def test_other_answers(status, kind):
    responses.get(f"{BASE}/Sessions", status=status, headers={"Location": "https://evil.example/"})
    with pytest.raises(RemoteError) as caught:
        list(client(monitor_url=BASE).get("Sessions"))
    assert caught.value.kind == kind


@responses.activate
def test_uses_http_only_when_https_is_not_offered():
    responses.get(f"{BASE}/Sessions", body=requests.exceptions.ConnectionError("refused"))
    responses.get(f"{PLAIN}/Sessions", json={"value": [{"n": 1}]})
    assert len(list(client().get("Sessions"))) == 1


@responses.activate
def test_an_untrusted_certificate_never_falls_back_to_http():
    responses.get(f"{BASE}/Sessions", body=requests.exceptions.SSLError("bad"))
    responses.get(f"{PLAIN}/Sessions", json={"value": [{"n": 1}]})
    with pytest.raises(RemoteError, match="certificate"):
        list(client().get("Sessions"))


@responses.activate
def test_unreachable_and_not_json():
    responses.get(f"{BASE}/Sessions", body=requests.exceptions.ConnectTimeout("slow"))
    with pytest.raises(RemoteError) as caught:
        list(client(monitor_url=BASE).get("Sessions"))
    assert caught.value.kind == "timeout"
    responses.get(f"{BASE}/Users", body="<html>")
    with pytest.raises(RemoteError, match="not the expected"):
        list(client(monitor_url=BASE).get("Users"))


@pytest.mark.parametrize(
    "given",
    [
        "https://ddc1.example",
        "https://ddc1.example/",
        "https://ddc1.example/Citrix/Monitor",
        BASE,
        f"{BASE}/",
        f"{BASE}/$metadata",
        BASE.lower(),
    ],
)
def test_the_full_monitor_address_is_worked_out(given):
    assert service_address(given) == BASE


def test_another_path_is_kept_and_the_director_page_is_refused():
    other = "https://ddc1.example:8443/monitor-proxy/Data"
    assert service_address(other) == other
    with pytest.raises(ValueError, match="Director web page"):
        service_address("https://director.example/Director/")


@responses.activate
def test_a_server_address_alone_reads_the_monitor_service():
    responses.get(f"{BASE}/Sessions", json={"value": [{"n": 1}]})
    assert len(list(client(controllers=[], monitor_url="https://ddc1.example").get("Sessions"))) == 1


def test_no_address_is_said_plainly():
    with pytest.raises(RemoteError, match="Delivery Controller"):
        list(client(controllers=[]).get("Sessions"))


def test_probe_times_a_real_listener():
    with socket.create_server(("127.0.0.1", 0)) as server:
        times = probe("127.0.0.1", server.getsockname()[1], attempts=3, pause=0)
    assert len(times) == 3
    assert all(t is not None and 0 <= t < 2000 for t in times)


def test_probe_records_a_closed_port_as_failed():
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
    assert probe("127.0.0.1", port, attempts=2, pause=0) == [None, None]


def test_probe_cannot_test_an_unknown_name():
    with pytest.raises(RemoteError, match="could not be found"):
        probe("no-such-host.invalid", 443, attempts=1)


# More than one controller -------------------------------------------------------------
OTHER = BASE.replace("ddc1", "ddc2")
TWO = {"controllers": ["ddc1.example", "ddc2.example"]}


@responses.activate
@pytest.mark.parametrize("answer", [{"body": requests.exceptions.ConnectTimeout("t")}, {"status": 404}])
def test_the_next_controller_answers_when_the_first_does_not(answer):
    responses.get(f"{BASE}/Sessions", **answer)
    responses.get(f"{PLAIN}/Sessions", **answer)
    responses.get(f"{OTHER}/Sessions", json={"value": [{"n": 1}]})
    reader = client(**TWO)
    assert len(list(reader.get("Sessions"))) == 1
    assert len(list(reader.get("Sessions"))) == 1
    asked = [c.request.url.split("/Citrix")[0] for c in responses.calls]
    assert asked == ["https://ddc1.example", "http://ddc1.example"] + ["https://ddc2.example"] * 2


@responses.activate
def test_a_refused_password_is_not_tried_on_the_next_controller():
    responses.get(f"{BASE}/Sessions", status=401)
    responses.get(f"{OTHER}/Sessions", json={"value": [{"n": 1}]})
    reader = client(**TWO)
    for _ in range(2):
        with pytest.raises(RemoteError) as caught:
            list(reader.get("Sessions"))
        assert caught.value.kind == "auth"
    assert len(responses.calls) == 1


@responses.activate
@pytest.mark.parametrize(
    "problem",
    [requests.exceptions.SSLError("certificate verify failed"), requests.exceptions.ReadTimeout("t")],
)
def test_a_controller_that_is_there_is_not_passed_over(problem):
    responses.get(f"{BASE}/Sessions", body=problem)
    responses.get(f"{OTHER}/Sessions", json={"value": [{"n": 1}]})
    with pytest.raises(RemoteError):
        list(client(**TWO).get("Sessions"))
    assert {c.request.url.split("/Citrix")[0] for c in responses.calls} == {"https://ddc1.example"}
