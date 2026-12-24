"""The Citrix Cloud client against a fake API. Nothing here leaves the test process."""

from __future__ import annotations

import json
import re
import threading
import traceback
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
import responses

from app.connect.cloud import CloudClient
from app.models import Cancelled, CloudCredential, RemoteError, Secret, Site

US, JAPAN = "https://api.cloud.com", "https://api.citrixcloud.jp"
SECRET = "not-a-real-secret"
TOKENS = f"{US}/cctrustoauth2/acme/tokens/clients"
MACHINES = f"{US}/cvad/manage/Machines"
FAILURES = f"{US}/monitorodata/ConnectionFailureLogs"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.slept = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept += seconds
        self.now += seconds


@pytest.fixture
def api():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


def make(clock=None, **config):
    clock = clock or Clock()
    site = Site(
        1,
        "Test",
        "cloud",
        {"cloud_customer_id": "acme", "cloud_region": "us", "cloud_site_id": "s1"} | config,
        {},
    )
    more = {"sleep": clock.sleep, "clock": clock}
    return CloudClient(site, CloudCredential("client", Secret(SECRET)), **more)


def token(api, name="t1", url=TOKENS, seconds="3600"):
    api.post(url, json={"token_type": "bearer", "access_token": name, "expires_in": seconds})


def fails(call) -> RemoteError:
    with pytest.raises(RemoteError) as caught:
        call()
    assert SECRET not in "".join(traceback.format_exception(caught.value))
    return caught.value


# Sign-in ---------------------------------------------------------------------
def test_sign_in_sends_the_client_credentials_form(api):
    token(api)
    make().sign_in()
    request = api.calls[0].request
    assert parse_qs(request.body) == {
        "grant_type": ["client_credentials"],
        "client_id": ["client"],
        "client_secret": [SECRET],
    }
    assert SECRET not in request.url


@pytest.mark.parametrize(("region", "host"), [("us", US), ("eu", US), ("ap-s", US), ("jp", JAPAN)])
def test_each_region_has_a_fixed_host(api, region, host):
    token(api, url=f"{host}/cctrustoauth2/acme/tokens/clients")
    api.get(f"{host}/cvad/manage/Machines", json={"Items": []})
    assert list(make(cloud_region=region).get("/cvad/manage/Machines")) == []


@pytest.mark.parametrize("region", ["evil.example", "us.evil.example/", "US", "https://evil.example"])
def test_an_unknown_region_never_sends_the_secret(api, region):
    assert fails(lambda: make(cloud_region=region).sign_in()).kind == "protocol"
    assert len(api.calls) == 0


@pytest.mark.parametrize("customer", ["@evil.example/", "../../x", "a/b?c#d"])
def test_an_odd_customer_id_stays_inside_its_part_of_the_address(api, customer):
    api.add_callback(responses.POST, re.compile(".*"), lambda _r: (404, {}, ""))
    fails(lambda: make(cloud_customer_id=customer).sign_in())
    url = urlsplit(api.calls[0].request.url)
    assert url.netloc == "api.cloud.com"
    assert url.path.startswith("/cctrustoauth2/") and url.path.endswith("/tokens/clients")
    assert not url.query and not url.fragment


@pytest.mark.parametrize("customer", ["", "a\r\nX-Evil: 1"])
def test_a_customer_id_that_cannot_be_a_header_is_refused(api, customer):
    assert fails(lambda: make(cloud_customer_id=customer)).kind == "protocol"


def test_a_401_at_sign_in_is_a_refusal_and_is_not_sent_again(api):
    api.post(TOKENS, status=401, json={"error": SECRET})
    client = make()
    assert fails(client.sign_in).kind == "auth"
    assert fails(client.sign_in).kind == "auth"
    assert fails(lambda: list(client.get("/cvad/manage/Machines"))).kind == "auth"
    assert len(api.calls) == 1


@pytest.mark.parametrize("status", [302, 400, 403, 404, 429, 500, 503])
def test_no_other_sign_in_answer_is_a_refusal(api, status):
    api.post(TOKENS, status=status, headers={"Location": "https://evil.example/"})
    err = fails(make().sign_in)
    assert err.kind != "auth" and f"HTTP {status}" in str(err)
    assert {urlsplit(c.request.url).netloc for c in api.calls} == {"api.cloud.com"}


@pytest.mark.parametrize(
    ("problem", "kind"),
    [
        (requests.exceptions.SSLError(SECRET), "unreachable"),
        (requests.exceptions.ConnectTimeout(SECRET), "timeout"),
        (requests.exceptions.ConnectionError(SECRET), "unreachable"),
    ],
)
def test_a_network_problem_at_sign_in_is_not_a_refusal_and_hides_the_request(api, problem, kind):
    api.post(TOKENS, body=problem)
    assert fails(make().sign_in).kind == kind


@pytest.mark.parametrize("answer", [[], {}, {"access_token": None}, {"access_token": "a\nb"}])
def test_an_answer_without_a_usable_token_is_not_a_sign_in(api, answer):
    api.post(TOKENS, json=answer)
    assert fails(make().sign_in).kind == "protocol"


# Requests --------------------------------------------------------------------
def test_data_requests_carry_the_token_customer_and_site(api):
    token(api)
    api.get(MACHINES, json={"Items": []})
    list(make().get("/cvad/manage/Machines"))
    headers = api.calls[1].request.headers
    assert headers["Authorization"] == "CwsAuth Bearer=t1"
    assert headers["Citrix-CustomerId"] == "acme"
    assert headers["Citrix-InstanceId"] == "s1"


def test_a_blank_site_id_uses_the_first_site_of_our_customer(api):
    token(api)
    others = {"Id": "other", "Sites": [{"Id": "wrong"}]}
    ours = {"Id": "Acme", "Sites": [{"Id": "first"}, {"Id": "second"}]}
    api.get(f"{US}/cvad/manage/me", json={"Customers": [others, ours]})
    api.get(MACHINES, json={"Items": []})
    client = make(cloud_site_id="")
    list(client.get("/cvad/manage/Machines"))
    list(client.get("/cvad/manage/Machines"))
    assert "Citrix-InstanceId" not in api.calls[1].request.headers
    assert api.calls[-1].request.headers["Citrix-InstanceId"] == "first"
    assert sum(c.request.url.endswith("/me") for c in api.calls) == 1


@pytest.mark.parametrize("customers", [[], [{"Id": "acme", "Sites": []}], [{"Id": "acme", "Sites": None}]])
def test_a_customer_without_a_site_is_told_so(api, customers):
    token(api)
    api.get(f"{US}/cvad/manage/me", json={"Customers": customers})
    err = fails(lambda: list(make(cloud_site_id="").get("/cvad/manage/Machines")))
    assert "no Citrix DaaS site" in str(err)


def test_one_object_is_given_as_one_row(api):
    token(api)
    api.get(f"{US}/cvad/manage/Sites/s1", json={"Name": "Ward"})
    assert list(make().get("/cvad/manage/Sites/s1")) == [{"Name": "Ward"}]


@pytest.mark.parametrize(
    "path", ["/other", "//evil.example/cvad/manage/x", "https://evil.example/", "@evil.example"]
)
def test_other_addresses_are_refused(api, path):
    fails(lambda: list(make().get(path)))
    assert len(api.calls) == 0


@pytest.mark.parametrize(
    ("status", "kind"), [(302, "protocol"), (400, "protocol"), (403, "denied"), (500, "protocol")]
)
def test_an_error_names_its_status(api, status, kind):
    token(api)
    api.get(MACHINES, status=status, headers={"Location": "https://evil.example/"})
    err = fails(lambda: list(make().get("/cvad/manage/Machines")))
    assert err.kind == kind and f"HTTP {status}" in str(err)
    assert len(api.calls) == 2


@pytest.mark.parametrize("answer", [[1], {"Items": None}, {"Items": ["x"]}])
def test_unexpected_data_is_an_error_not_an_empty_list(api, answer):
    token(api)
    api.get(MACHINES, json=answer)
    assert fails(lambda: list(make().get("/cvad/manage/Machines"))).kind == "protocol"


# Paging ----------------------------------------------------------------------
def test_continuation_tokens_are_followed_and_encoded(api):
    token(api)
    pages = {None: ("a", "x+/=&y"), "x+/=&y": ("b", "z"), "z": ("c", None)}

    def answer(request):
        query = parse_qs(urlsplit(request.url).query)
        assert query["limit"] == ["2"]
        name, more = pages[query.get("continuationToken", [None])[0]]
        return 200, {}, json.dumps({"Items": [{"Name": name}], "ContinuationToken": more})

    api.add_callback(responses.GET, MACHINES, answer)
    assert [m["Name"] for m in make().get("/cvad/manage/Machines?limit=2")] == ["a", "b", "c"]


def test_a_repeated_page_stops_the_read(api):
    token(api)
    api.get(MACHINES, json={"Items": [], "ContinuationToken": "same"})
    assert "twice" in str(fails(lambda: list(make().get("/cvad/manage/Machines"))))


@pytest.mark.parametrize(
    "link",
    [
        f"{FAILURES}?$skip=100",
        "https://evil.example/monitorodata/ConnectionFailureLogs?$skip=100",
        "ConnectionFailureLogs?$skip=100",
    ],
)
def test_monitor_pages_are_read_from_our_own_host(api, link):
    token(api)
    seen = []

    def answer(request):
        seen.append(request.url)
        first = "skip" not in request.url
        page = {"value": [{"Id": len(seen)}]} | ({"@odata.nextLink": link} if first else {})
        return 200, {}, json.dumps(page)

    api.add_callback(responses.GET, FAILURES, answer)
    rows = list(make().get("/monitorodata/ConnectionFailureLogs?$filter=FailureDate ge 2026-12-01T00:00:00Z"))
    assert [r["Id"] for r in rows] == [1, 2]
    assert {urlsplit(url).netloc for url in seen} == {"api.cloud.com"}
    assert " " not in seen[0]


def test_a_monitor_link_to_another_list_is_refused(api):
    token(api)
    api.get(FAILURES, json={"value": [], "@odata.nextLink": f"{US}/cctrustoauth2/x?a=b"})
    fails(lambda: list(make().get("/monitorodata/ConnectionFailureLogs")))
    assert len(api.calls) == 2


# Waiting ---------------------------------------------------------------------
def test_429_waits_as_long_as_asked_and_tries_again(api):
    clock = Clock()
    token(api)
    api.get(MACHINES, status=429, headers={"Retry-After": "17"})
    api.get(MACHINES, json={"Items": [{"Name": "a"}]})
    assert len(list(make(clock).get("/cvad/manage/Machines"))) == 1
    assert clock.slept == 17


@pytest.mark.parametrize("asked", ["999999", "inf", "nan", "-5", "soon"])
def test_a_strange_retry_after_never_waits_too_long(api, asked):
    clock = Clock()
    token(api)
    api.get(MACHINES, status=429, headers={"Retry-After": asked})
    err = fails(lambda: list(make(clock).get("/cvad/manage/Machines")))
    assert err.kind == "timeout" and "HTTP 429" in str(err)
    assert len(api.calls) == 6
    assert 0 < clock.slept <= 240


def test_a_wait_can_be_cancelled(api):
    token(api)
    api.get(MACHINES, status=429, headers={"Retry-After": "60"})
    clock = Clock()

    def check():
        if clock.slept >= 3:
            raise Cancelled

    client = make(clock)
    client._check_cancelled = check
    with pytest.raises(Cancelled):
        list(client.get("/cvad/manage/Machines"))
    assert clock.slept == 3


# Tokens ----------------------------------------------------------------------
def test_a_token_is_replaced_before_it_ends(api):
    clock = Clock()
    token(api, "t1")
    token(api, "t2")
    api.get(MACHINES, json={"Items": []})
    client = make(clock)
    list(client.get("/cvad/manage/Machines"))
    clock.now += 3000
    list(client.get("/cvad/manage/Machines"))
    clock.now += 400
    list(client.get("/cvad/manage/Machines"))
    used = [c.request.headers["Authorization"][-2:] for c in api.calls if c.request.method == "GET"]
    assert used == ["t1", "t1", "t2"]


def test_a_token_that_ends_in_the_middle_of_a_list_is_replaced(api):
    token(api, "t1")
    token(api, "t2")

    def answer(request):
        if "continuationToken" not in request.url:
            return 200, {}, '{"Items": [{"Name": "a"}], "ContinuationToken": "2"}'
        if request.headers["Authorization"].endswith("t1"):
            return 401, {}, ""
        return 200, {}, '{"Items": [{"Name": "b"}]}'

    api.add_callback(responses.GET, MACHINES, answer)
    assert [m["Name"] for m in make().get("/cvad/manage/Machines")] == ["a", "b"]


def test_a_401_with_a_new_token_too_is_an_error_after_one_more_try(api):
    token(api, "t1")
    token(api, "t2")
    api.get(MACHINES, status=401)
    assert fails(lambda: list(make().get("/cvad/manage/Machines"))).kind == "auth"
    assert len(api.calls) == 4


def test_many_threads_share_one_sign_in(api):
    token(api)
    api.get(MACHINES, json={"Items": [{"Name": "a"}]})
    client = make()
    found, barrier = [], threading.Barrier(8)

    def read():
        barrier.wait()
        found.extend(client.get("/cvad/manage/Machines"))

    threads = [threading.Thread(target=read) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(found) == 8
    assert sum(c.request.method == "POST" for c in api.calls) == 1
