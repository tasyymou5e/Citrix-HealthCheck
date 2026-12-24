"""Made-up values for the Citrix site, its servers, its licences and its PVS farm."""

from __future__ import annotations

from app.context import Context
from app.demo_site import (
    CONNECTORS,
    CONTROLLERS,
    GROUPS,
    HOSTS,
    LICENCE_SERVER,
    LOST,
    PAUSED,
    PVS_SERVERS,
    RETRYING,
    SITE_NAME,
    STOREFRONTS,
    VDA_VERSION,
    Group,
    Hospital,
    Machine,
    server_ip,
)
from app.packs import infra_checks

LEVEL = "L7_34"
FARM = "PVS farm"
PVS_SITE, STORE = "SAMPLE-MAIN", "SAMPLE-STORE"
VDISKS = {"W": ("SAMPLE-WARD-W11", 14), "E": ("SAMPLE-EPIC-2022", 31)}
GB = 1024**3
NOT_MCS = "This catalog does not use Machine Creation Services"
CACHE_OVERFLOW = 9  # device RAM with overflow to disk


def of(prefix: str) -> tuple[str, ...]:
    return infra_checks.ids(prefix)


# The Citrix site -------------------------------------------------------------
def site(ctx: Context, h: Hospital) -> None:
    for controller in CONTROLLERS:
        ctx.observe("SITE-01", controller, {"80": True, "443": True})
    values = {
        "SITE-02": "Signed in",
        "SITE-03": "Server=SAMPLE-SQL01;Initial Catalog=SampleCitrixSite;Integrated Security=True",
        "SITE-04": SITE_NAME,
        "SITE-05": {"internal": "7.41", "external": "2402"},
        "SITE-06": ["Citrix.Broker.Admin.V2", "Citrix.Host.Admin.V2", "Citrix.MachineCreation.Admin.V2"],
        "SITE-07": LICENCE_SERVER,
        "SITE-08": 27000,
        "SITE-09": "PLT",
        "SITE-10": "Concurrent",
        "SITE-11": False,
        "SITE-12": "n/a",
        "SITE-13": False,
        "SITE-14": True,
    }
    for check, value in values.items():
        ctx.observe(check, SITE_NAME, value)
    changes = (
        (PAUSED, "Machine", 3, 9, None),
        ("SAMPLE-RDS-O02", "Machine", 12, 5, 11.5),
        ("Clinic desktops", "DesktopGroup", 20, 2, 19.9),
    )
    for target, kind, days, hours, ended in changes:
        started = h.ago(days, hours)
        ctx.observe(
            "SITE-15",
            f"{target}|InMaintenanceMode|{started}",
            {
                "user": "SAMPLE\\sample.admin1",
                "property": "InMaintenanceMode",
                "target_type": kind,
                "target": target,
                "new_value": "True",
                "previous_value": "False",
                "started": started,
                "ended": started if ended is None else h.ago(ended),
            },
        )


# Servers ---------------------------------------------------------------------
def _server(ctx: Context, h: Hospital, ids: dict[str, str], name: str, disk_free: float, uptime: int) -> None:
    pick = h.rng("server", name)
    values = {
        "ipv4": [server_ip(name)],
        "ping": "Success",
        "xdping": "HTTP/1.1 100 Continue",
        "crowdstrike": {"service": "Running", "driver": "Running", "agent_id": True},
        "crowdstrike_tags": "SampleServers",
        "crowdstrike_version": "7.29.20108.0",
        "crowdstrike_cid": "5a3b1e" * 5 + "00",
        "crowdstrike_aid": f"{pick.getrandbits(128):032x}",
        "cpu": round(pick.uniform(8, 38), 1),
        "logical_processors": 4,
        "sockets": 2,
        "cores_per_socket": 2,
        "memory_percent": round(pick.uniform(38, 66), 1),
        "memory_gb": 16,
        "os_caption": "Microsoft Windows Server 2022 Standard",
        "os_build": "10.0.20348",
        "uptime": uptime,
    }
    for fact, check in ids.items():
        if fact in values:
            ctx.observe(check, name, values[fact])
    disk = next(check for fact, check in ids.items() if fact.startswith("disk"))
    ctx.observe(disk, f"{name}|C:", round(pick.uniform(34, 61), 1))
    ctx.observe(disk, f"{name}|D:", disk_free)


def controllers(ctx: Context, h: Hospital) -> None:
    registered = [m for m in h.machines if not m.lost]
    for number, name in enumerate(CONTROLLERS):
        ctx.observe("DDC-01", name, "7.41.100.42")
        # The second controller is running out of space for its logs.
        _server(ctx, h, infra_checks.CONTROLLER_FACTS, name, 48.2 if number == 0 else 11.6, 23 + number * 7)
        ctx.observe("DDC-05", name, "Active")
        ctx.observe("DDC-06", name, len(registered[number :: len(CONTROLLERS)]))
        ctx.observe("DDC-07", name, ["ControllerReaper", "Licensing"] if number == 0 else ["ScheduledReboot"])
        ctx.observe("DDC-23", name, SITE_NAME)


def connectors(ctx: Context, h: Hospital) -> None:
    for number, name in enumerate(CONNECTORS):
        _server(ctx, h, infra_checks.CONNECTOR_FACTS, name, 55.0 - 4 * number, 12 + number)
        services = (
            "Citrix Remote Broker Provider",
            "Citrix High Availability Service",
            "Citrix Config Synchronizer",
        )
        ctx.observe(infra_checks.CONNECTOR_FACTS["services"], name, dict.fromkeys(services, "Running"))
        ctx.observe("CC-20", name, SITE_NAME)


def storefront(ctx: Context, h: Hospital) -> None:
    for number, name in enumerate(STOREFRONTS):
        _server(ctx, h, infra_checks.STOREFRONT_FACTS, name, 62.0 - 9 * number, 31 + number)
        # One service on the second server did not start again after its last restart.
        services = {
            "Citrix Configuration Replication": "Running",
            "Citrix Credential Wallet": "Stopped" if number else "Running",
            "Citrix Subscriptions Store": "Running",
        }
        ctx.observe(infra_checks.STOREFRONT_FACTS["services"], name, services)
        ctx.observe("SF-19", name, SITE_NAME)


# Licences --------------------------------------------------------------------
def licensing(ctx: Context, h: Hospital) -> None:
    ctx.observe("LIC-01", LICENCE_SERVER, ["Licensing service", "WMI"])
    ctx.observe("LIC-02", SITE_NAME, h.ago(690))
    for code, quantity, used in (("MPS_PLT_CCU", 150, 96), ("PVS_STD_CCS", 40, 22)):
        entity = f"{LICENCE_SERVER}|{code}"
        ctx.observe("LIC-03", entity, code)
        ctx.observe("LIC-04", entity, quantity)
        ctx.observe("LIC-05", entity, {"in_use": used, "quantity": quantity})
        ctx.observe("LIC-06", entity, {"available": quantity - used, "quantity": quantity})
    products = (
        ("Citrix Virtual Apps and Desktops", "Premium", "Concurrent", 150, 96, -52),  # must be renewed soon
        ("Citrix Provisioning", "Standard", "Concurrent", 40, 22, -301),
    )
    expiry = {}
    for product, edition, kind, quantity, used, ends in products:
        entity = f"{LICENCE_SERVER}|{product}|{edition}|{kind}"
        expiry[f"{product} {edition}"] = h.ago(ends)
        values = {
            "LIC-07": LICENCE_SERVER,
            "LIC-08": product,
            "LIC-09": edition,
            "LIC-10": kind,
            "LIC-11": {"quantity": quantity, "source": "las"},
            "LIC-12": {"in_use": used, "quantity": quantity, "source": "las"},
            "LIC-13": {"available": quantity - used, "quantity": quantity},
            "LIC-14": h.ago(ends),
            "LIC-15": h.ago(ends),
            "LIC-26": quantity,
        }
        for check, value in values.items():
            ctx.observe(check, entity, value)
    first = products[0]
    whole = {
        "LIC-16": {"product": first[0], "edition": first[1], "type": first[2], "quantity": str(first[3])},
        "LIC-17": 96,
        "LIC-18": h.ago(-52),
        "LIC-19": False,
        "LIC-20": "n/a",
        "LIC-21": {"uses_las": True, "status": "OK", "server_answers": True},
        "LIC-22": "Activated",
        "LIC-23": h.ago(-27),
        "LIC-24": expiry,
        "LIC-25": expiry,
    }
    for check, value in whole.items():
        ctx.observe(check, LICENCE_SERVER, value)


# Catalogs and groups ---------------------------------------------------------
def _image_name(group: Group) -> str:
    return "SAMPLE-CLINIC-W11" if group.code == "C" else "SAMPLE-OFFICE-2022"


def catalogs(ctx: Context, h: Hospital) -> None:
    for group in GROUPS:
        machines = h.group_machines(group)
        fixed = group.code == "C"
        values = {
            "CAT-01": len(machines) if fixed else 0,
            "CAT-02": 0 if fixed else len(machines),
            "CAT-03": len(machines),
            "CAT-04": 0,
            "CAT-05": LEVEL,
            "CAT-06": "Static" if fixed else "Random",
            "CAT-07": "PVS" if group.pvs else "MCS",
            "CAT-14": {"current": LEVEL, "versions": {VDA_VERSION: len(machines)}},
            "CAT-15": SITE_NAME,
        }
        if group.pvs:
            ctx.na([f"CAT-{n:02}" for n in range(8, 14)], group.catalog, NOT_MCS)
        else:
            values |= {
                "CAT-08": {
                    "ProvisioningSchemeName": group.catalog,
                    "HostingUnitName": "SAMPLE-HOSTING",
                    "CpuCount": 8 if group.multi else 4,
                    "MemoryMB": 65536 if group.multi else 8192,
                },
                "CAT-09": f"XDHyp:\\HostingUnits\\SAMPLE-HOSTING\\{_image_name(group)}.vm\\Release.snapshot",
                # The clinic image has not been patched for months.
                "CAT-10": h.ago(141 if fixed else 24),
                "CAT-11": False,
                "CAT-12": True,
                "CAT-13": 1024 if group.multi else 512,
            }
        for check, value in values.items():
            ctx.observe(check, group.catalog, value)


def groups(ctx: Context, h: Hospital) -> None:
    for group in GROUPS:
        machines, name = h.group_machines(group), group.name
        lost = sum(m.lost for m in machines)
        paused = sum(m.short == PAUSED for m in machines)
        support = "MultiSession" if group.multi else "SingleSession"
        used = len({p.machine for p in h.people if p.machine.group is group}) * 2 // 3
        values = {
            "DG-01": group.published,
            "DG-02": len(machines),
            "DG-03": len(machines) - lost - paused,
            "DG-04": "Private" if group.code == "C" else "Shared",
            "DG-05": support,
            "DG-06": {"shutdown": False, "session_support": support},
            "DG-07": LEVEL,
            "DG-10": True,
            "DG-11": {"on": False, "user": None, "message": ""},
            "DG-12": {"count": lost, "in_maintenance": False},
            "DG-13": 0,
            "DG-14": 0,
            "DG-15": {"in_maintenance": paused, "total": len(machines)},
            "DG-16": {"in_maintenance": paused, "total": len(machines)},
            "DG-17": {"current": LEVEL, "versions": {VDA_VERSION: len(machines)}},
            "DG-18": SITE_NAME,
        }
        if group.multi:
            ctx.na("DG-08", name, "Counted for single-session groups only")
        else:
            values["DG-08"] = used
        if group.code == "W":
            values["DG-09"] = len(machines) - lost - used
        else:
            ctx.na("DG-09", name, "Counted for shared single-session groups only")
        for check, value in values.items():
            ctx.observe(check, name, value)
    for tag, text in (("SAMPLE-Pilot", "Machines that get updates first"), ("SAMPLE-Epic", "")):
        ctx.observe("TAG-01", tag, tag)
        ctx.observe("TAG-02", tag, text)
        ctx.observe("TAG-03", tag, SITE_NAME)


def failures(ctx: Context, h: Hospital) -> None:
    by_name = {m.short: m for m in h.machines}
    rows = (
        (LOST, 5.4, "RegistrationTimeout", 7),
        (LOST, 3.1, "RegistrationTimeout", 7),
        ("SAMPLE-RDS-O02", 2.2, "ConnectionTimeout", 61),
    )
    for short, hours, reason, number in rows:
        name, at, person = by_name[short].dns, h.ago(hours=hours), f"sample.user{number:02}"
        entity = f"{name}|{at}|{person}"
        values = (name, at, reason, f"SAMPLE\\{person}", f"{person}@sample.example", SITE_NAME)
        for check, value in zip(of("FAIL"), values, strict=True):
            ctx.observe(check, entity, value)


def hypervisors(ctx: Context, h: Hospital) -> None:
    name = "SAMPLE-HYPERVISOR"
    values = (
        name,
        {"state": "On", "user": None, "message": ""},
        True,
        len(h.machines) + len(HOSTS),
        "",
        "",
        "",
        "",
        SITE_NAME,
    )
    for check, value in zip(of("HYP"), values, strict=True):
        ctx.observe(check, name, value)


# PVS -------------------------------------------------------------------------
def pvs_farm(ctx: Context, _h: Hospital) -> None:
    values = {
        "PVF-01": "SAMPLE-PVS-FARM",
        "PVF-02": "SAMPLE-SQL01",
        "PVF-03": "SamplePvsFarm",
        "PVF-04": True,
        "PVF-05": LICENCE_SERVER,
        "OUT-03": {"available_on": list(PVS_SERVERS), "missing_on": []},
    }
    for check, value in values.items():
        ctx.observe(check, FARM, value)


def _targets(h: Hospital) -> list[Machine]:
    return [m for m in h.machines if m.group.pvs]


def pvs_servers(ctx: Context, h: Hospital) -> None:
    targets = len(_targets(h)) - 1  # one does not answer
    for number, name in enumerate(PVS_SERVERS):
        pick = h.rng("pvs", name)
        values = {
            "PVS-01": name,
            "PVS-02": "Success",
            "PVS-03": "Running",
            "PVS-04": "Running",
            "PVS-05": "Running",
            "PVS-06": round(pick.uniform(12, 34), 1),
            "PVS-07": round(pick.uniform(52, 71), 1),
            "PVS-09": 1,
            "PVS-10": (targets + 1 - number) // 2,
        }
        for check, value in values.items():
            ctx.observe(check, name, value)
        ctx.observe("PVS-08", f"{name}|C:", 47.5 - number)
        ctx.observe("PVS-08", f"{name}|D:", 28.4 - number)


def pvs_vdisks(ctx: Context, h: Hospital) -> None:
    for code, (vdisk, version) in VDISKS.items():
        entity = f"{PVS_SITE}|{STORE}|{vdisk}"
        devices = sum(m.group.code == code for m in h.machines)
        for check, value in (
            ("PVD-01", vdisk),
            ("PVD-02", PVS_SITE),
            ("PVD-03", STORE),
            ("PVD-07", [{"version": n, "good": True} for n in (version, version - 1)]),
            ("PVD-08", CACHE_OVERFLOW),
            ("PVD-09", 0),
            ("PVD-10", ""),
        ):
            ctx.observe(check, entity, value)
        for number, count, age in ((version, devices, 24), (version - 1, 0, 55)):
            one = f"{entity}|{number}"
            ctx.observe("PVD-04", one, f"{vdisk}.{number}.vhdx")
            ctx.observe("PVD-05", one, count)
            ctx.observe("PVD-06", one, h.ago(age)[:10])


def pvs_targets(ctx: Context, h: Hospital) -> None:
    for number, machine in enumerate(_targets(h)):
        _target(ctx, h, machine, PVS_SERVERS[number % 2])
    for code, name in (("W", "Ward"), ("E", "Epic"), ("", "Test")):
        devices = sum(m.group.code == code for m in h.machines)
        ctx.observe("PVT-21", f"{PVS_SITE}|{name}", {"included": bool(code), "devices": devices or 2})


def _target(ctx: Context, h: Hospital, machine: Machine, server: str) -> None:
    pick, name = h.rng("target", machine.short), machine.short
    vdisk, version = VDISKS[machine.group.code]
    ctx.observe("PVT-01", name, name)
    ctx.observe("PVT-02", name, "Ward" if machine.group.code == "W" else "Epic")
    ctx.observe("PVT-07", name, f"{vdisk}.{version}.vhdx")
    ctx.observe("PVT-20", name, CACHE_OVERFLOW)
    if machine.lost:
        ctx.observe("PVT-03", name, "TimedOut")
        ctx.observe("PVT-08", name, version)
        ctx.failed([f"PVT-{n:02}" for n in (4, 5, 6, *range(9, 20))], name, "The device did not answer")
        return
    retries = 340 if name == RETRYING else pick.randrange(0, 24)
    own = {
        "PVT-03": "Success",
        "PVT-04": retries,
        "PVT-05": {"retries": retries, "ram_cache_percent": pick.randrange(6, 41)},
        "PVT-06": vdisk,
        "PVT-08": version,
        "PVT-09": server,
        "PVT-10": pick.randrange(34, 62),
        "PVT-11": "2402.0.100.8",
        "PVT-12": 40 * GB,
        "PVT-13": True,
        "PVT-14": CACHE_OVERFLOW,
        "PVT-16": int(pick.uniform(0.2, 3.4) * GB),
        "PVT-17": int(pick.uniform(0.3, 1.9) * GB),
    }
    for check, value in own.items():
        ctx.observe(check, name, value)
    ctx.na(("PVT-15", "PVT-18"), name, "The device caches in RAM with overflow to its disk")
    if ctx.threshold("pvs_default_vdisk", ""):
        ctx.observe("PVT-19", name, vdisk)
    else:
        ctx.na("PVT-19", name, "No default vDisk is set for this site")
