"""The packs that read the site and the licence server, against made-up script answers."""

from __future__ import annotations

import pytest

from app.models import RemoteError
from app.packs import infrastructure
from app.packs.infra_licensing import needed_support_date
from app.packs.infrastructure import CHECKS, PACKS

BY_ID = {check.id: check for check in CHECKS}
PACK = {pack.id: pack for pack in PACKS}
SITE = "Test"
DOWN = RemoteError("unreachable", "The server did not answer")
SITE_VALUE = {
    "Name": "Paris", "LicenseServerName": "lic1", "LicenseServerPort": 27000, "LicenseEdition": "PLT",
    "LicenseModel": "Concurrent", "LicensingGracePeriodActive": None, "LicensingGraceHoursLeft": None,
    "ConnectionLeasingEnabled": None, "LocalHostCacheEnabled": True, "LicensedSessionsActive": 5,
    "LicensingBurnInDate": "2025-06-15T00:00:00Z",
}  # fmt: skip
CONTROLLER = {"row": "controller", "DNSName": "ddc1", "State": "Active"}
SITE_ROWS = [
    {"key": "site", "value": SITE_VALUE},
    {"key": "database", "value": "Server=sql1"},
    {"key": "snapins", "value": ["Citrix.Broker.Admin.V2"]},
    CONTROLLER,
]


def change(target, user, started="2026-12-01T10:00:00Z", prop="MAINTENANCEMODE"):
    return {
        "row": "change", "user": user, "property": prop, "target_type": "DesktopGroup", "target": target,
        "new_value": "True", "previous_value": "False", "started": started, "ended": None,
    }  # fmt: skip


def farm(**parts):
    """Answers infra_farm by the part it is asked for. A part that is not given is empty."""

    def answer(_host, params):
        rows = {"site": SITE_ROWS, **parts}.get(params["read"], [])
        if isinstance(rows, Exception):
            raise rows
        return rows

    return answer


def run(fake_context, pack, answers, **config):
    ctx, sink = fake_context(answers, **{"controllers": ["ddc1"], **config})
    PACK[pack].collect(ctx)
    keys = [(o.check, o.entity) for o in sink.observations]
    assert len(keys) == len(set(keys))
    assert {o.check for o in sink.observations} == {
        c for c in PACK[pack].checks if ctx.site.kind in BY_ID[c].kinds
    }
    return sink


def got(sink, check, entity=SITE):
    found = [o for o in sink.observations if (o.check, o.entity) == (check, entity)]
    assert len(found) == 1, f"{check} {entity}: {[o.entity for o in sink.observations if o.check == check]}"
    return found[0]


def status(sink, check, entity=SITE):
    found = got(sink, check, entity)
    if found.read != "ok":
        return found.read
    return BY_ID[check].judge(found.value, BY_ID[check].thresholds).status


@pytest.fixture(autouse=True)
def ports(monkeypatch):
    monkeypatch.setattr(infrastructure, "addresses", lambda host: ["10.0.0.1"])
    monkeypatch.setattr(infrastructure, "port_open", lambda address, port: True)


# Every farm pack ---------------------------------------------------------------
@pytest.mark.parametrize("pack", ["catalogs", "groups", "failures", "hypervisors"])
def test_no_controller_answers(fake_context, pack):
    sink = run(fake_context, pack, {"infra_farm": DOWN})
    assert {(o.entity, o.read) for o in sink.observations} == {(SITE, "failed")}
    assert all("ddc1: The server did not answer" in o.reason for o in sink.observations)


@pytest.mark.parametrize("pack", ["catalogs", "groups", "failures", "hypervisors"])
def test_empty_farm(fake_context, pack):
    sink = run(fake_context, pack, {"infra_farm": farm()})
    if pack == "failures":
        assert status(sink, "FAIL-03") == "ok"
    rest = {(o.entity, o.read) for o in sink.observations if o.check != "FAIL-03"}
    assert rest == {(SITE, "not_applicable")}


# Site --------------------------------------------------------------------------
def test_site_is_read(fake_context):
    changes = [change("G1", "CORP\\a"), change("G1", "CORP\\a")]
    sink = run(fake_context, "site", {"infra_farm": farm(audit=changes)})
    assert got(sink, "SITE-01", "ddc1").value == {"80": True, "443": True}
    assert got(sink, "SITE-04").value == "Paris"
    assert got(sink, "SITE-06").value == ["Citrix.Broker.Admin.V2"]
    assert got(sink, "SITE-11").value is False
    assert got(sink, "SITE-12").value == "n/a"
    assert got(sink, "SITE-13").value == ""
    first = "G1|MAINTENANCEMODE|2026-12-01T10:00:00Z"
    assert got(sink, "SITE-15", first).value["user"] == "CORP\\a"
    assert got(sink, "SITE-15", f"{first} (2)").read == "ok"


def test_site_with_no_controller_answering(fake_context):
    sink = run(fake_context, "site", {"infra_farm": DOWN})
    assert {o.read for o in sink.observations if o.check != "SITE-01"} == {"failed"}


def test_site_field_that_errors_or_is_not_there(fake_context):
    value = {k: v for k, v in SITE_VALUE.items() if k != "ConnectionLeasingEnabled"}
    rows = [{"key": "site", "value": value}, {"key": "database", "error": "Denied"}, *SITE_ROWS[2:]]
    sink = run(
        fake_context, "site", {"infra_farm": farm(site=rows, audit=RemoteError("denied", "No rights"))}
    )
    assert got(sink, "SITE-03").reason == "Denied"
    assert "does not report ConnectionLeasingEnabled" in got(sink, "SITE-13").reason
    assert got(sink, "SITE-15").reason == "No rights"
    assert got(sink, "SITE-04").read == "ok"


def test_quiet_audit_is_not_applicable(fake_context):
    assert got(run(fake_context, "site", {"infra_farm": farm()}), "SITE-15").read == "not_applicable"


def test_closed_port_is_an_error_and_an_unknown_name_is_unread(fake_context, monkeypatch):
    monkeypatch.setattr(infrastructure, "port_open", lambda address, port: port == 443)
    assert status(run(fake_context, "site", {"infra_farm": farm()}), "SITE-01", "ddc1") == "error"

    def missing(_host):
        raise RemoteError("unreachable", "The server name could not be found")

    monkeypatch.setattr(infrastructure, "addresses", missing)
    assert got(run(fake_context, "site", {"infra_farm": farm()}), "SITE-01", "ddc1").read == "failed"


def test_no_controllers_entered(fake_context):
    sink = run(fake_context, "site", {}, controllers=[])
    assert {o.read for o in sink.observations} == {"failed"}
    assert all("site settings" in o.reason for o in sink.observations)


# Catalogs ------------------------------------------------------------------------
CATALOG = {
    "row": "catalog", "Name": "C1", "AssignedCount": 1, "UnassignedCount": 0, "UsedCount": 1,
    "AvailableUnassignedCount": 0, "MinimumFunctionalLevel": "L7_9", "AllocationType": "Random",
    "ProvisioningType": "MCS", "versions": {"2402.0.1": 2},
    "scheme": {
        "ProvisioningSchemeName": "C1", "MasterImageVM": "XDHyp:\\HostingUnits\\H\\G.vm\\S.snapshot",
        "MasterImageVMDate": "2020-01-01T00:00:00Z", "UseFullDiskCloneProvisioning": False,
        "UseWriteBackCache": True, "WriteBackCacheMemorySize": None, "HostingUnitName": None,
    },
}  # fmt: skip


def test_catalogs(fake_context):
    manual = {k: v for k, v in CATALOG.items() if k != "scheme"}
    manual |= {"Name": "C2", "ProvisioningType": "Manual"}
    sink = run(fake_context, "catalogs", {"infra_farm": farm(catalogs=[CATALOG, manual])})
    assert status(sink, "CAT-04", "C1") == "info"
    assert "HostingUnitName" not in got(sink, "CAT-08", "C1").value
    assert status(sink, "CAT-10", "C1") == "warning"
    assert got(sink, "CAT-13", "C1").value == ""
    assert status(sink, "CAT-14", "C1") == "warning"
    assert got(sink, "CAT-15", "C2").value == "Paris"
    assert {got(sink, f"CAT-{n:02}", "C2").read for n in range(8, 14)} == {"not_applicable"}


def test_catalog_fields_that_error(fake_context):
    broken = {k: v for k, v in CATALOG.items() if k not in ("scheme", "versions", "UsedCount")}
    broken |= {"scheme_error": "Denied", "versions_error": "Too slow"}
    sink = run(fake_context, "catalogs", {"infra_farm": farm(catalogs=[broken])})
    assert {got(sink, f"CAT-{n:02}", "C1").reason for n in range(8, 14)} == {"Denied"}
    assert got(sink, "CAT-14", "C1").reason == "Too slow"
    assert "does not report UsedCount" in got(sink, "CAT-03", "C1").reason
    assert got(sink, "CAT-01", "C1").read == "ok"


# Groups and tags --------------------------------------------------------------------
GROUP = {
    "row": "group", "Name": "G1", "PublishedName": None, "TotalDesktops": 4, "DesktopsAvailable": 1,
    "DesktopsInUse": 3, "DesktopsUnregistered": 1, "DesktopKind": "Shared", "SessionSupport": "SingleSession",
    "ShutdownDesktopsAfterUse": True, "MinimumFunctionalLevel": "L7_34", "Enabled": True,
    "InMaintenanceMode": True, "message": "Patching", "versions": {"2402.0.1": 4}, "power": {"On": 3, "Unknown": 1},
    "maintenance": {"True": 2, "False": 2}, "unused": {"7": 3},
}  # fmt: skip


def test_groups(fake_context):
    changes = [change("g1", "CORP\\new", "2026-12-02T10:00:00Z"), change("G1", "CORP\\old")]
    shared = {**GROUP, "Name": "G2", "SessionSupport": "MultiSession", "InMaintenanceMode": False}
    shared |= {"power": {}, "maintenance": {"False": 4}, "unused": {}}
    own = {**GROUP, "Name": "G3", "DesktopKind": "Private"}
    parts = farm(
        groups=[GROUP, shared, own], audit=changes, tags=[{"row": "tag", "Name": "T", "Description": None}]
    )
    sink = run(fake_context, "groups", {"infra_farm": parts})
    assert got(sink, "DG-11", "G1").value == {"on": True, "user": "CORP\\new", "message": "Patching"}
    assert status(sink, "DG-12", "G1") == "info"
    assert status(sink, "DG-13", "G1") == "error"
    assert got(sink, "DG-14", "G1").value == 3
    assert status(sink, "DG-15", "G1") == "error"
    assert got(sink, "DG-09", "G1").value == 1
    assert [status(sink, f"DG-{n}", "G2") for n in (11, 12, 13, 14, 15, 16)] == [
        "ok", "warning", "ok", "ok", "ok", "ok",
    ]  # fmt: skip
    assert status(sink, "DG-06", "G2") == "error"
    assert {got(sink, c, "G2").read for c in ("DG-08", "DG-09")} == {"not_applicable"}
    assert got(sink, "DG-09", "G3").read == "not_applicable"
    assert got(sink, "TAG-02", "T").value == ""
    assert got(sink, "TAG-03", "T").value == "Paris"


def test_group_fields_that_error(fake_context):
    broken = {k: v for k, v in GROUP.items() if k not in ("power", "maintenance", "DesktopsUnregistered")}
    broken |= {"power_error": "Denied", "maintenance_error": "Denied"}
    parts = farm(groups=[broken], audit=DOWN, tags=DOWN)
    sink = run(fake_context, "groups", {"infra_farm": parts})
    assert {got(sink, c, "G1").reason for c in ("DG-13", "DG-15", "DG-16")} == {"Denied"}
    assert got(sink, "DG-12", "G1").read == "failed"
    assert got(sink, "DG-11", "G1").value["user"] is None
    assert got(sink, "TAG-01").read == "failed"


# Failures ------------------------------------------------------------------------------
def test_every_failure_has_its_own_row(fake_context):
    one = {
        "row": "failure", "MachineDNSName": "vda1", "BrokeringTime": "2026-12-01T10:00:00Z",
        "ConnectionFailureReason": "Licensing", "BrokeringUserName": "CORP\\a", "BrokeringUserUPN": None,
    }  # fmt: skip
    nobody = {**one, "MachineDNSName": None, "BrokeringUserName": None, "ConnectionFailureReason": None}
    sink = run(fake_context, "failures", {"infra_farm": farm(failures=[one, dict(one), nobody])})
    entity = "vda1|2026-12-01T10:00:00Z|CORP\\a"
    assert status(sink, "FAIL-03", entity) == "warning"
    assert status(sink, "FAIL-03", f"{entity} (2)") == "warning"
    assert got(sink, "FAIL-05", entity).value == ""
    assert got(sink, "FAIL-06", entity).value == "Paris"
    lost = "no machine|2026-12-01T10:00:00Z|no user"
    assert got(sink, "FAIL-01", lost).value == ""
    assert got(sink, "FAIL-03", lost).read == "failed"


# Host connections ------------------------------------------------------------------------
def test_hypervisors(fake_context):
    good = {
        "row": "hypervisor", "Name": "H1", "State": "On", "IsReady": True, "MachineCount": 3, "FaultState": None,
        "FaultReason": None, "TimeFaultStateEntered": None, "FaultStateDuration": None, "message": "",
    }  # fmt: skip
    paused = {**good, "Name": "H2", "State": "InMaintenanceMode", "message": "Move"}
    old = {"row": "hypervisor", "Name": "H3", "State": None}
    parts = farm(hypervisors=[good, paused, old], audit=[change("H2", "CORP\\a")])
    sink = run(fake_context, "hypervisors", {"infra_farm": parts})
    assert (status(sink, "HYP-02", "H1"), status(sink, "HYP-05", "H1")) == ("info", "info")
    assert got(sink, "HYP-02", "H2").value == {
        "state": "InMaintenanceMode",
        "user": "CORP\\a",
        "message": "Move",
    }
    assert got(sink, "HYP-02", "H3").read == "failed"
    assert "does not report FaultState" in got(sink, "HYP-05", "H3").reason


# Licensing ---------------------------------------------------------------------------------
NO_POOLS = [{"key": "pools", "error": "Invalid namespace", "absent": True}]
POOLS = [
    {"key": "pools", "value": 1},
    {"row": "pool", "product": "XDT_PLT_CCS", "count": 110, "in_use": 105, "overdraft": 10},
]
CERT = {"key": "certificate", "value": True}
LICENCE = {
    "row": "license", "source": "las", "product": "CVAD", "edition": "Premium", "type": "CCU", "available": 60,
    "in_use": 40, "expires": "2999-01-01T00:00:00Z", "support_until": "2999-01-01T00:00:00Z",
}  # fmt: skip
ENTITY = "lic1|CVAD|Premium|CCU"
LAS_SITE = [*SITE_ROWS[:3], {**CONTROLLER, "LasConnectionStatus": "OK", "LasActivationStatus": "Activated"}]


def licensing(fake_context, pools=NO_POOLS, inventory=DOWN, site=SITE_ROWS, on_controller=DOWN, **config):
    def answer(host, params):
        rows = pools if params["read"] == "pools" else inventory if host == "lic1" else on_controller
        if isinstance(rows, Exception):
            raise rows
        return rows

    answers = {"infra_licensing": answer, "infra_farm": farm(site=site) if isinstance(site, list) else site}
    return run(fake_context, "licensing", answers, **{"license_server": "lic1", **config})


def test_classic_pools(fake_context):
    sink = licensing(fake_context, POOLS)
    pool = "lic1|XDT_PLT_CCS"
    assert got(sink, "LIC-04", pool).value == 100
    assert status(sink, "LIC-05", pool) == status(sink, "LIC-06", pool) == "error"
    assert got(sink, "LIC-06", f"{pool}|overdraft").value == {"available": 5, "quantity": 10}
    assert got(sink, "LIC-11", "lic1").read == "not_applicable"
    assert status(sink, "LIC-21", "lic1") == "unknown"
    assert got(sink, "LIC-22", "lic1").read == "not_applicable"
    assert status(sink, "LIC-19", "lic1") == "ok"


def test_pool_without_counts_is_unread(fake_context):
    sink = licensing(fake_context, [POOLS[0], {**POOLS[1], "count": None}])
    assert got(sink, "LIC-06", "lic1|XDT_PLT_CCS").read == "failed"


def test_activation_service(fake_context):
    sink = licensing(fake_context, inventory=[CERT, LICENCE], site=LAS_SITE)
    assert got(sink, "LIC-11", ENTITY).value == {"quantity": 100, "source": "las"}
    assert got(sink, "LIC-13", ENTITY).value == {"available": 60, "quantity": 100}
    assert [status(sink, f"LIC-{n}", "lic1") for n in (18, 21, 22, 24, 25)] == ["ok"] * 5
    assert got(sink, "LIC-16", "lic1").value["product"] == "LAS/CCS Concurrent"
    assert got(sink, "LIC-17", "lic1").value == 5
    assert got(sink, "LIC-23", "lic1").value == ""
    assert got(sink, "LIC-04", "lic1").read == "not_applicable"


def test_plain_inventory_counts_the_whole_quantity(fake_context):
    row = {**LICENCE, "source": "inventory", "expires": None, "support_until": None}
    sink = licensing(fake_context, inventory=[CERT, row])
    assert got(sink, "LIC-11", ENTITY).value == {"quantity": 60, "source": "inventory"}
    assert got(sink, "LIC-13", ENTITY).value == {"available": 20, "quantity": 60}
    assert status(sink, "LIC-14", ENTITY) == "info"
    assert got(sink, "LIC-26", ENTITY).read == got(sink, "LIC-18", "lic1").read == "not_applicable"


def test_inventory_is_read_from_the_controller_when_needed(fake_context):
    no_tools = RemoteError("missing_tool", "Not installed")
    sink = licensing(fake_context, inventory=no_tools, on_controller=[CERT, LICENCE])
    assert got(sink, "LIC-08", ENTITY).value == "CVAD"


LAS_ERROR = {"key": "las_inventory", "error": "The activation service request timed out"}


@pytest.mark.parametrize("pools", [NO_POOLS, POOLS])
def test_activation_service_list_that_fails_is_not_an_empty_list(fake_context, pools):
    sink = licensing(fake_context, pools, inventory=[CERT, LAS_ERROR], site=LAS_SITE)
    for check in ("LIC-07", "LIC-11", "LIC-14", "LIC-24", "LIC-25"):
        found = got(sink, check, "lic1")
        assert found.read == "failed" and "timed out" in found.reason


def test_activation_service_list_that_fails_is_read_from_the_controller(fake_context):
    sink = licensing(fake_context, inventory=[CERT, LAS_ERROR], site=LAS_SITE, on_controller=[CERT, LICENCE])
    assert got(sink, "LIC-11", ENTITY).value == {"quantity": 100, "source": "las"}
    assert status(sink, "LIC-24", "lic1") == "ok"


def test_expiry_is_unknown_when_only_the_older_licences_could_be_read(fake_context):
    old = {**LICENCE, "source": "inventory"}
    sink = licensing(fake_context, inventory=[CERT, LAS_ERROR, old], site=LAS_SITE)
    assert got(sink, "LIC-11", ENTITY).value == {"quantity": 60, "source": "inventory"}
    assert [got(sink, check, "lic1").read for check in ("LIC-18", "LIC-24", "LIC-25")] == ["failed"] * 3
    # A site without the activation service loses nothing when that list cannot be read.
    sink = licensing(fake_context, inventory=[CERT, LAS_ERROR, old])
    assert status(sink, "LIC-24", "lic1") == "ok"


def test_an_older_controller_does_not_hide_the_activation_service_error(fake_context):
    """Its snap-in cannot read the activation service, so it gives no error and at most the older licences."""
    sink = licensing(fake_context, inventory=[CERT, LAS_ERROR], site=LAS_SITE, on_controller=[CERT])
    for check in ("LIC-11", "LIC-18", "LIC-24", "LIC-25"):
        found = got(sink, check, "lic1")
        assert found.read == "failed" and "timed out" in found.reason
    old = {**LICENCE, "source": "inventory"}
    sink = licensing(fake_context, inventory=[CERT, LAS_ERROR], site=LAS_SITE, on_controller=[CERT, old])
    assert got(sink, "LIC-11", ENTITY).read == "ok"
    assert [got(sink, check, "lic1").read for check in ("LIC-18", "LIC-24", "LIC-25")] == ["failed"] * 3


def test_expiry_is_unknown_when_nothing_says_which_licences_count(fake_context):
    old = {**LICENCE, "source": "inventory"}
    down = RemoteError("unreachable", "No controller answers")
    sink = licensing(fake_context, inventory=[CERT, LAS_ERROR, old], site=down)
    assert [got(sink, check, "lic1").read for check in ("LIC-24", "LIC-25")] == ["failed"] * 2


def test_licence_server_is_down(fake_context):
    sink = licensing(
        fake_context, pools=DOWN, site=LAS_SITE, on_controller=[{"key": "certificate", "error": "Off"}]
    )
    reason = got(sink, "LIC-11", "lic1").reason
    assert "The server did not answer" in reason and "Off" in reason
    assert got(sink, "LIC-01", "lic1").read == got(sink, "LIC-18", "lic1").read == "failed"
    assert got(sink, "LIC-06", "lic1").read == "failed"
    assert status(sink, "LIC-21", "lic1") == "error"


def test_refused_password_is_tried_once_on_the_licence_server(fake_context):
    refused = RemoteError("auth", "The password was refused")
    answers = {"infra_licensing": refused, "infra_farm": farm()}
    ctx, sink = fake_context(answers, controllers=["ddc1"], license_server="lic1")
    PACK["licensing"].collect(ctx)
    assert [host for host, script, _ in ctx.ps.calls if script == "infra_licensing"] == ["lic1"]
    assert got(sink, "LIC-11", "lic1").reason == "The password was refused"


def test_broken_activation_is_not_mistaken_for_another_licence_type(fake_context):
    site = [*SITE_ROWS[:3], {**CONTROLLER, "LasConnectionStatus": "NotConnected"}]
    sink = licensing(fake_context, site=site)
    assert status(sink, "LIC-21", "lic1") == "error"


def test_site_cannot_be_read(fake_context):
    sink = licensing(fake_context, POOLS, site=DOWN)
    assert {got(sink, f"LIC-{n}", "lic1").read for n in range(16, 24)} == {"failed"}
    assert got(sink, "LIC-02").read == "failed"
    assert got(sink, "LIC-04", "lic1|XDT_PLT_CCS").read == "ok"


def test_licence_without_counts_and_empty_server(fake_context):
    sink = licensing(fake_context, inventory=[CERT, {**LICENCE, "available": None}])
    assert got(sink, "LIC-12", ENTITY).read == "failed"
    assert got(sink, "LIC-08", ENTITY).read == "ok"
    sink = licensing(fake_context, inventory=[CERT])
    assert got(sink, "LIC-11", "lic1").read == "not_applicable"


def test_no_licence_server_entered(fake_context):
    sink = licensing(fake_context, license_server="")
    assert {(o.entity, o.read) for o in sink.observations} == {(SITE, "not_applicable")}


@pytest.mark.parametrize(
    ("site", "date"),
    [
        ({"LicensingBurnIn": "2025.0615"}, "2025-06-15T00:00:00+00:00"),
        ({"LicensingBurnIn": "soon"}, "soon"),
        ({}, ""),
    ],
)
def test_needed_support_date(site, date):
    assert needed_support_date(site) == date
