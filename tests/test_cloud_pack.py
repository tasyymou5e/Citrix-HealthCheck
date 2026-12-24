"""The packs on a Citrix Cloud site, against a fake Citrix DaaS and Monitor API."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
import responses

from app import catalog
from app.packs import cloud, infrastructure, machines, monitor_sources, server_facts

NOW = datetime.now(UTC).replace(microsecond=0)
PACKS = {p.id: p for p in [*infrastructure.PACKS, *machines.PACKS]}
CLOUD_PACKS = [p.id for p in PACKS.values() if any("cloud" in catalog.checks()[c].kinds for c in p.checks)]


def ago(**parts) -> str:
    return (NOW - timedelta(**parts)).strftime("%Y-%m-%dT%H:%M:%SZ")


def machine(uid=1, **more):
    name = f"vda{uid}"
    return {
        "Id": f"m{uid}",
        "Uid": uid,
        "Name": f"CORP\\{name}",
        "DnsName": f"{name}.corp.test",
        "MachineCatalog": {"Id": "c1", "Name": "Desktops"},
        "DeliveryGroup": {"Id": "g1", "Name": "Ward"},
        "AgentVersion": "2402.0.0.1",
        "AssociatedUsers": [{"SamName": "CORP\\nurse", "PrincipalName": "nurse@corp.test"}],
        "InMaintenanceMode": False,
        "Hosting": {
            "HostingServerName": "esx1",
            "HypervisorConnection": {"Id": "h1", "Name": "vCenter"},
            "ImageOutOfDate": False,
        },
        "LastConnectionTime": "12/1/2026 1:00:00 PM",
        "FormattedLastConnectionTime": ago(days=1),
        "LoadIndex": 100,
        "PowerState": "On",
        "RegistrationState": "Registered",
        "ProvisioningType": "MCS",
        "SessionCount": 1,
        "SessionSupport": "SingleSession",
        "SessionUserName": "CORP\\nurse",
        "Tags": ["Gold"],
        "Metadata": [],
    } | more


def session(uid="s1", **more):
    return {
        "Id": f"id-{uid}",
        "Uid": uid,
        "AppState": "Active",
        "State": "Active",
        "FormattedStateChangeTime": ago(hours=1),
        "Brokering": {"DurationMilliseconds": 900, "FormattedTime": ago(hours=1), "UserName": "CORP\\nurse"},
        "Client": {"IPAddress": "192.0.2.10"},
        "Connection": {"ConnectionMode": "Brokered", "Protocol": "Hdx"},
        "EstablishmentDurationMilliseconds": 1200,
        "LogonInProgress": False,
        "LogoffInProgress": False,
        "Machine": machine(),
        "User": {"SamName": "CORP\\nurse"},
    } | more


SCHEME = {
    "Name": "Desktops",
    "CleanOnBoot": True,
    "CpuCount": 2,
    "MemoryMB": 4096,
    "DiskSizeGB": 60,
    "ResourcePool": {"Name": "Pool"},
    "IdentityPool": {"Name": "Desktops"},
    "MasterImage": {"Name": "gold"},
    "CurrentDiskImage": {"Image": {"XDPath": "XDHyp:\\gold.vm"}, "Date": ago(days=10)},
    "UseFullDiskCloneProvisioning": False,
    "UseWriteBackCache": True,
    "WriteBackCacheDiskSizeGB": 20,
    "WriteBackCacheMemorySizeMB": 256,
}
CATALOG = {
    "Id": "c1",
    "Name": "Desktops",
    "AllocationType": "Random",
    "AssignedCount": 1,
    "UnassignedCount": 1,
    "UsedCount": 1,
    "AvailableUnassignedCount": 1,
    "MinimumFunctionalLevel": "L7_20",
    "ProvisioningType": "MCS",
}
GROUP = {
    "Id": "g1",
    "Name": "Ward",
    "PublishedName": "Ward desktop",
    "DesktopsAvailable": 3,
    "DesktopsUnregistered": 0,
    "Enabled": True,
    "InMaintenanceMode": False,
    "MinimumFunctionalLevel": "L7_20",
    "SessionSupport": "SingleSession",
    "SharingKind": "Shared",
    "TotalDesktops": 4,
}
SITE = {
    "Id": "s1",
    "Name": "cloudsite",
    "ProductVersion": "7.45",
    "ProductEdition": "PLT",
    "LicensingModel": "UserDevice",
    "LicenseServerName": None,
    "LicenseServerPort": None,
    "LicensingGraceHoursLeft": None,
    "LicensingGracePeriodActive": None,
    "ConnectionLeasingEnabled": False,
}
HYPERVISOR = {"Id": "h1", "Name": "vCenter", "InMaintenanceMode": False, "Fault": {"State": "None"}}
FAILURE = {
    "Id": 5,
    "FailureDate": ago(hours=2),
    "ConnectionFailureEnumValue": 3,
    "Machine": {"Name": "CORP\\vda1", "DnsName": "vda1.corp.test"},
    "User": {"Domain": "CORP", "UserName": "nurse", "Upn": "nurse@corp.test"},
}


def change(target, value="True", hours=5, user="CORP\\admin", **more):
    return {
        "Id": "low",
        "User": user,
        "FormattedStartTime": ago(hours=hours),
        "FormattedEndTime": ago(hours=hours),
        "IsSuccessful": True,
        "Details": [
            {
                "PropertyName": "InMaintenanceMode",
                "NewValue": value,
                "PreviousValue": "False" if value == "True" else "True",
                "TargetName": target,
                "TargetType": "Machine",
            }
        ],
    } | more


class FakeCloud:
    """Answers from `data` by path. Lists are cut into pages of `size`. A number is an HTTP error."""

    def __init__(self, mock) -> None:
        self.size = 2
        self.requests: list = []
        self.data = {
            "me": {"Customers": [{"Id": "acme", "Sites": [{"Id": "s1"}]}]},
            "Sites/s1": SITE,
            "Machines": [machine(1), machine(2), machine(3)],
            "Sessions": [session()],
            "MachineCatalogs": [CATALOG],
            "MachineCatalogs/c1": CATALOG | {"ProvisioningScheme": SCHEME},
            "DeliveryGroups": [GROUP],
            "DeliveryGroups/g1": GROUP | {"DesktopsInUse": 1, "ShutdownDesktopsAfterUse": True},
            "Tags": [{"Id": "t1", "Name": "Gold", "Description": None}],
            "hypervisors": [HYPERVISOR],
            "hypervisors/h1": HYPERVISOR,
            "ConfigLog/Operations": [
                {"Id": "o1", "Text": "Turn On Maintenance Mode for vda1"},
                {"Id": "o2", "Text": "Edit tag"},
            ],
            "ConfigLog/Operations/o1/LowLevelOperations": [change("CORP\\vda1")],
            "ConnectionFailureLogs": [FAILURE],
        }
        mock.post(
            "https://api.cloud.com/cctrustoauth2/acme/tokens/clients",
            json={"access_token": "t", "expires_in": "3600"},
        )
        self.route = lambda answer: mock.upsert(
            responses.CallbackResponse(responses.GET, re.compile(".*"), callback=answer)
        )
        self.route(self.answer)

    def empty(self) -> None:
        self.data |= {key: [] for key, value in self.data.items() if isinstance(value, list)}

    def paths(self) -> list[str]:
        return [urlsplit(r.url).path for r in self.requests]

    def answer(self, request):
        self.requests.append(request)
        parts = urlsplit(request.url)
        path = unquote(parts.path).removeprefix("/cvad/manage/").removeprefix("/monitorodata/")
        found = self.data.get(path, 404)
        if isinstance(found, int):
            return found, {}, "{}"
        if isinstance(found, dict):
            return 200, {}, json.dumps(found)
        if parts.path.startswith("/monitorodata/"):
            return 200, {}, json.dumps({"value": found})
        start = int(parse_qs(parts.query).get("continuationToken", ["0"])[0])
        end = start + self.size
        more = str(end) if end < len(found) else None
        return 200, {}, json.dumps({"Items": found[start:end], "ContinuationToken": more})


@pytest.fixture
def fake():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield FakeCloud(mock)


@pytest.fixture
def run(fake, fake_context):
    def make(*packs, windows=False, thresholds=None, **config):
        settings = {
            "cloud_customer_id": "acme",
            "cloud_region": "us",
            "cloud_site_id": "",
            "max_machines": 100,
            "verify_tls": True,
        }
        ctx, sink = fake_context(kind="cloud", thresholds=thresholds, **(settings | config))
        if not windows:
            ctx.windows = None
        for pack in packs:
            PACKS[pack].collect_cloud(ctx)
        return sink

    return make


def seen(sink, check, entity=None):
    found = [o for o in sink.observations if o.check == check and entity in (None, o.entity)]
    assert len(found) == 1, f"{check} {entity}: {[(o.entity, o.read) for o in found]}"
    return found[0]


# Every check -----------------------------------------------------------------
def test_every_pack_with_cloud_checks_has_a_cloud_collector():
    assert CLOUD_PACKS
    assert [p for p in CLOUD_PACKS if PACKS[p].collect_cloud is None] == []


@pytest.mark.parametrize("state", ["full", "empty", "denied"])
@pytest.mark.parametrize("pack", CLOUD_PACKS)
def test_every_cloud_check_is_reported_once_for_each_entity(fake, run, pack, state):
    if state == "empty":
        fake.empty()
    if state == "denied":
        fake.data = dict.fromkeys(fake.data, 403) | {"me": fake.data["me"]}
    sink = run(pack)
    keys = [(o.check, o.entity) for o in sink.observations]
    assert len(keys) == len(set(keys))
    wanted = {c for c in PACKS[pack].checks if "cloud" in catalog.checks()[c].kinds}
    assert wanted <= {check for check, _ in keys}
    for obs in sink.observations:
        assert obs.read == "ok" or obs.reason
        verdict = catalog.evaluate(obs, {})
        assert obs.read != "ok" or verdict.status != "unknown", (obs, verdict)


def test_only_get_requests_reach_the_data_and_one_sign_in_serves_all_packs(fake, run):
    run(*CLOUD_PACKS)
    assert {r.method for r in fake.requests} == {"GET"}
    lists = [p for p in fake.paths() if p.endswith("/Machines")]
    assert len(lists) == 2  # three machines, two to a page, read once for all packs


# Site ------------------------------------------------------------------------
def test_site(run):
    sink = run("site")
    assert seen(sink, "SITE-02").value == "Signed in"
    assert seen(sink, "SITE-04").value == "cloudsite"
    assert seen(sink, "SITE-05").value == {"internal": "7.45"}
    assert seen(sink, "SITE-09").value == "PLT"
    assert seen(sink, "SITE-13").value is False
    for check in ("SITE-06", "SITE-07", "SITE-08", "SITE-11", "SITE-12", "SITE-14"):
        assert seen(sink, check).read == "not_applicable"
    found = seen(sink, "SITE-15")
    assert found.entity.startswith("CORP\\vda1|InMaintenanceMode|")
    assert found.value["user"] == "CORP\\admin" and found.value["new_value"] == "True"


def test_only_log_entries_about_maintenance_are_opened(fake, run):
    fake.data["ConfigLog/Operations"].append(
        {"Id": "o3", "Text": "Set-BrokerMachine", "Parameters": [{"Name": "InMaintenanceMode", "Value": "1"}]}
    )
    fake.data["ConfigLog/Operations/o3/LowLevelOperations"] = [change("CORP\\vda2", hours=1)]
    run("site")
    opened = [p for p in fake.paths() if "LowLevel" in p]
    assert sorted(p.split("/")[-2] for p in opened) == ["o1", "o3"]


def test_a_change_that_failed_is_not_a_change(fake, run):
    fake.data["ConfigLog/Operations/o1/LowLevelOperations"] = [change("CORP\\vda1", IsSuccessful=False)]
    assert seen(run("site"), "SITE-15").read == "not_applicable"


def test_a_refused_log_fails_only_its_own_check(fake, run):
    fake.data["ConfigLog/Operations"] = 403
    sink = run("site")
    assert seen(sink, "SITE-15").read == "failed" and "403" in seen(sink, "SITE-15").reason
    assert seen(sink, "SITE-04").read == "ok"


# Catalogs and groups ---------------------------------------------------------
def test_catalog(run):
    sink = run("catalogs")
    assert seen(sink, "CAT-01").entity == "Desktops"
    assert seen(sink, "CAT-08").value["DiskSize"] == 60
    assert seen(sink, "CAT-09").value == "XDHyp:\\gold.vm"
    assert seen(sink, "CAT-12").value is True
    assert seen(sink, "CAT-13").value == 256
    assert seen(sink, "CAT-14").value == {"current": "L7_20", "versions": {"2402.0.0.1": 3}}
    assert seen(sink, "CAT-15").value == "cloudsite"


def test_a_catalog_whose_details_fail_keeps_its_counts(fake, run):
    fake.data["MachineCatalogs/c1"] = 500
    sink = run("catalogs")
    assert seen(sink, "CAT-01").value == 1
    assert seen(sink, "CAT-09").read == "failed" and "HTTP 500" in seen(sink, "CAT-09").reason


def test_group(fake, run):
    fake.data["Machines"] = [
        machine(1, InMaintenanceMode=True),
        machine(2, PowerState="Unknown", FormattedLastConnectionTime=ago(days=91)),
        machine(3, LastConnectionTime=None, FormattedLastConnectionTime=None),
        machine(4, DeliveryGroup={"Id": "g2", "Name": "Other"}, PowerState="Unknown"),
    ]
    sink = run("groups")
    assert seen(sink, "DG-01").value == "Ward desktop"
    assert seen(sink, "DG-04").value == "Shared"
    assert seen(sink, "DG-06").value == {"shutdown": True, "session_support": "SingleSession"}
    assert seen(sink, "DG-08").value == 1
    assert seen(sink, "DG-13").value == 1
    assert seen(sink, "DG-14").value == 1
    assert seen(sink, "DG-15").value == {"in_maintenance": 1, "total": 4}
    assert seen(sink, "DG-17").value["versions"] == {"2402.0.0.1": 3}
    assert seen(sink, "TAG-02", "Gold").value == ""


def test_a_group_whose_details_fail_says_why(fake, run):
    fake.data["DeliveryGroups/g1"] = 500
    sink = run("groups")
    assert seen(sink, "DG-02").value == 4
    assert "HTTP 500" in seen(sink, "DG-08").reason and "HTTP 500" in seen(sink, "DG-06").reason


def test_group_counts_fail_when_the_machines_cannot_be_read(fake, run):
    fake.data["Machines"] = 403
    sink = run("groups")
    for check in ("DG-13", "DG-14", "DG-15", "DG-17"):
        assert seen(sink, check).read == "failed" and "403" in seen(sink, check).reason


def test_an_unreadable_time_is_not_counted_as_used(fake, run):
    fake.data["Machines"] = [machine(1, LastConnectionTime="soon", FormattedLastConnectionTime=None)]
    assert seen(run("groups"), "DG-14").read == "failed"


def test_who_put_a_group_in_maintenance(fake, run):
    on = {"InMaintenanceMode": True, "Metadata": [{"Name": "MaintenanceModeMessage", "Value": "Patching"}]}
    fake.data["DeliveryGroups/g1"] = fake.data["DeliveryGroups/g1"] | on
    fake.data["ConfigLog/Operations/o1/LowLevelOperations"] = [change("Ward")]
    value = seen(run("groups"), "DG-11").value
    assert value == {"on": True, "user": "CORP\\admin", "message": "Patching"}


# Failures and host connections -----------------------------------------------
def test_failure(fake, run):
    sink = run("failures")
    assert seen(sink, "FAIL-01").value == "vda1.corp.test"
    assert seen(sink, "FAIL-03").value == "Registration timed out"
    assert seen(sink, "FAIL-04").value == "CORP\\nurse"
    assert seen(sink, "FAIL-05").value == "nurse@corp.test"
    query = parse_qs(urlsplit(fake.requests[0].url).query)
    assert query["$filter"][0].startswith("FailureDate ge ")


def test_a_failure_without_a_known_reason_is_still_listed(fake, run):
    fake.data["ConnectionFailureLogs"] = [
        FAILURE | {"ConnectionFailureEnumValue": 1},
        FAILURE | {"ConnectionFailureEnumValue": 999, "User": None, "Machine": None},
    ]
    sink = run("failures")
    assert {o.value for o in sink.observations if o.check == "FAIL-03"} == {"None given", "Code 999"}


def test_failures_are_listed_when_monitor_does_not_join_the_user(fake, run):
    usual = fake.answer

    def answer(request):
        if "User(" in unquote(request.url):
            return 400, {}, "{}"
        return usual(request)

    fake.route(answer)
    fake.data["ConnectionFailureLogs"] = [{k: v for k, v in FAILURE.items() if k != "User"}]
    sink = run("failures")
    assert seen(sink, "FAIL-03").value == "Registration timed out"
    assert seen(sink, "FAIL-04").read == "failed" and seen(sink, "FAIL-05").read == "failed"


def test_the_monitor_pack_reads_through_the_same_client(fake, fake_context):
    settings = {"cloud_customer_id": "acme", "cloud_region": "us", "cloud_site_id": "s1"}
    ctx, _ = fake_context(kind="cloud", **settings)
    rows = monitor_sources.read_failures(ctx, NOW - timedelta(hours=3), NOW)
    assert [row["reason"] for row in rows] == ["Registration timed out"]


def test_host_connection(run):
    sink = run("hypervisors")
    assert seen(sink, "HYP-02").value == {"state": "On", "user": None, "message": ""}
    assert seen(sink, "HYP-03").read == "not_applicable"
    assert seen(sink, "HYP-04").value == 3
    assert seen(sink, "HYP-05").value == ""


def test_host_connection_fault(fake, run):
    fault = {"State": "Failed", "Reason": "No answer", "TimeEntered": ago(hours=1), "DurationInSeconds": 3600}
    fake.data["hypervisors"] = [HYPERVISOR | {"Fault": fault}]
    sink = run("hypervisors")
    assert sink.status("HYP-02", "vCenter") == "error"
    assert seen(sink, "HYP-05").value == "Failed"
    assert seen(sink, "HYP-08").value == 3600
    assert seen(sink, "HYP-07").value.startswith(ago(hours=1)[:-1])


def test_host_connection_in_maintenance_reads_its_message(fake, run):
    fake.data["hypervisors"] = [HYPERVISOR | {"InMaintenanceMode": True}]
    fake.data["hypervisors/h1"] = HYPERVISOR | {
        "Metadata": [{"Name": "MaintenanceModeMessage", "Value": "Moving"}]
    }
    value = seen(run("hypervisors"), "HYP-02").value
    assert value["state"] == "InMaintenanceMode" and value["message"] == "Moving"


# Servers ---------------------------------------------------------------------
def test_servers_without_a_windows_account_are_not_applicable_but_named(run, monkeypatch):
    # Name lookup and ping come from the app itself and need no account.
    monkeypatch.setattr(server_facts, "addresses", lambda _host: ["10.0.0.1"])
    monkeypatch.setattr(server_facts, "ping", lambda _host: "Success")
    monkeypatch.setattr(server_facts, "xdping", lambda _host: "HTTP/1.1 100 Continue")
    sink = run("connectors", "storefront", cloud_connectors=["cc1"], storefront_servers=["sf1"])
    assert seen(sink, "CC-20", "cc1").value == "cloudsite"
    assert seen(sink, "SF-19", "sf1").value == "cloudsite"
    others = [o for o in sink.observations if o.check not in ("CC-20", "SF-19")]
    assert {o.read for o in others} == {"ok", "not_applicable"}
    assert {o.check for o in others if o.read == "ok"} == {"CC-01", "CC-02", "CC-03", "SF-01", "SF-02"}


# Machines and sessions -------------------------------------------------------
@pytest.fixture
def inventory(fake, fake_context):
    def make(**thresholds):
        ctx, _ = fake_context(
            kind="cloud",
            thresholds=thresholds,
            cloud_customer_id="acme",
            cloud_region="us",
            cloud_site_id="s1",
        )
        return cloud.inventory(ctx)

    return make


def test_machine_rows(inventory):
    found = inventory()
    assert found.errors == {} and found.site_name == "cloudsite" and len(found.machines) == 3
    row = found.machines[0]
    assert row["machine_name"] == "CORP\\vda1" and row["dns_name"] == "vda1.corp.test"
    assert row["users"] == ["CORP\\nurse"] and row["tags"] == ["Gold"]
    assert row["hosted_on"] == "esx1" and row["image_out_of_date"] is False
    assert datetime.fromisoformat(row["last_connection"]) == NOW - timedelta(days=1)
    assert found.catalogs["Desktops"]["write_back_cache"] is True


def test_session_rows(inventory):
    row = inventory().sessions[0]
    assert row["uid"] == "s1" and "session_id" not in row
    assert row["protocol"] == "HDX" and row["client_address"] == "192.0.2.10"
    assert row["brokering_duration"] == 900 and row["establishment_duration"] == 1200
    assert row["user"] == "CORP\\nurse" and row["dns_name"] == "vda1.corp.test"


def test_a_session_without_a_confirmed_user_has_no_user(fake, inventory):
    fake.data["Sessions"] = [session(User=None, UntrustedUserName="CORP\\someone")]
    assert inventory().sessions[0]["user"] is None


def test_a_field_citrix_did_not_send_is_left_out(fake, inventory):
    lost = machine(1)
    del lost["AgentVersion"], lost["Hosting"]
    fake.data["Machines"] = [lost]
    row = inventory().machines[0]
    assert not {"agent_version", "hosted_on", "image_out_of_date"} & row.keys()


def test_the_newest_person_to_turn_maintenance_on_is_named(fake, inventory):
    fake.data["Machines"] = [machine(1, InMaintenanceMode=True), machine(2)]
    fake.data["ConfigLog/Operations/o1/LowLevelOperations"] = [
        change("CORP\\vda1", hours=2, user="CORP\\newest"),
        change("CORP\\vda1", hours=9, user="CORP\\oldest"),
        change("CORP\\vda1", value="False", hours=1, user="CORP\\off"),
    ]
    assert inventory().maintenance == {"corp\\vda1": "CORP\\newest"}


def test_the_log_is_read_for_the_days_of_the_limit(fake, inventory):
    fake.data["Machines"] = [machine(1, InMaintenanceMode=True)]
    fake.data["ConfigLog/Operations/o1/LowLevelOperations"] = [change("CORP\\vda1", hours=24 * 40)]
    assert inventory(vda_maintenance_log_days=60).maintenance == {"corp\\vda1": "CORP\\admin"}
    asked = next(r.url for r in fake.requests if "ConfigLog/Operations?" in r.url)
    assert "days=60" in asked


def test_a_part_that_fails_does_not_lose_the_others(fake, inventory):
    fake.data["Sessions"] = 403
    found = inventory()
    assert "403" in found.errors["sessions"] and len(found.machines) == 3


@pytest.mark.parametrize(
    ("text", "wanted"),
    [
        ("2026-12-01T13:00:00Z", "2026-12-01T13:00:00+00:00"),
        ("2026-12-01T13:00:00+02:00", "2026-12-01T11:00:00+00:00"),
        ("12/1/2026 1:00:00 PM", "2026-12-01T13:00:00+00:00"),
        ("soon", None),
        ("", None),
    ],
)
def test_times(text, wanted):
    assert cloud._time(text) == wanted
