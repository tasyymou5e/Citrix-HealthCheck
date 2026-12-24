"""The made-up hospital that sample data describes. Same site in, same hospital out.

Names start with SAMPLE and addresses come from the ranges reserved for documentation
(192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24 and 2001:db8::/32), so nothing here can be real."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cached_property

from app.models import Site

DNS = "sample.example"
SITE_NAME = "SAMPLE-HOSPITAL"
CONTROLLERS = ("SAMPLE-DDC01", "SAMPLE-DDC02")
CONNECTORS = ("SAMPLE-CC01", "SAMPLE-CC02")
STOREFRONTS = ("SAMPLE-SF01", "SAMPLE-SF02")
LICENCE_SERVER = "SAMPLE-LIC01"
PVS_SERVERS = ("SAMPLE-PVS01", "SAMPLE-PVS02")
SERVERS = (*CONTROLLERS, *CONNECTORS, *STOREFRONTS, LICENCE_SERVER, *PVS_SERVERS)
HOSTS = ("SAMPLE-HV01", "SAMPLE-HV02", "SAMPLE-HV03")
VDA_VERSION = "2402.0.100.629"
USERS = 90
SUBNETS = {"main": "203.0.113.", "clinic": "198.51.100.", "remote": "2001:db8:20::"}


def now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Group:
    code: str
    catalog: str
    name: str
    published: str
    multi: bool
    pvs: bool
    machines: int
    first_ip: int


GROUPS = (
    Group("W", "Ward desktops", "Ward desktops", "Ward desktop", False, True, 10, 101),
    Group("C", "Clinic desktops", "Clinic desktops", "Clinic desktop", False, False, 8, 121),
    Group("E", "Epic hosts", "Epic apps", "Epic Hyperdrive", True, True, 6, 141),
    Group("O", "Office hosts", "Office apps", "Office apps", True, False, 4, 151),
)

# The story. One machine is lost, and a few others need attention.
LOST = "SAMPLE-VDI-W07"  # does not answer and is not registered
RETRYING = "SAMPLE-VDI-W05"  # many PVS retries
PAUSED = "SAMPLE-VDI-C08"  # in maintenance
OUTDATED = "SAMPLE-VDI-C03"  # runs the old master image
LONG_RUNNING = "SAMPLE-RDS-O03"  # not restarted for weeks
SLOW_DISK = "SAMPLE-RDS-E04"  # slow disk since the incident


@dataclass(frozen=True)
class Machine:
    short: str
    number: int
    group: Group
    ip: str
    host: str
    users: tuple[str, ...] = ()

    @property
    def dns(self) -> str:
        return f"{self.short}.{DNS}"

    @property
    def lost(self) -> bool:
        return self.short == LOST


@dataclass(frozen=True)
class Person:
    name: str
    machine: Machine
    place: str
    address: str
    starts: float  # local hour
    hours: float
    works_weekends: bool


@dataclass
class Hospital:
    site: Site
    today: datetime = field(default_factory=lambda: now().replace(hour=0, minute=0, second=0, microsecond=0))

    def rng(self, *key: object) -> random.Random:
        return random.Random("|".join(map(str, (self.site.id, self.site.name, *key))))  # noqa: S311

    def ago(self, days: float = 0, hours: float = 0) -> str:
        """A moment before the start of today, so that every run of one day says the same."""
        return (self.today - timedelta(days=days, hours=hours)).isoformat()

    @cached_property
    def machines(self) -> list[Machine]:
        found = []
        for group in GROUPS:
            for number in range(1, group.machines + 1):
                short = f"SAMPLE-{'RDS' if group.multi else 'VDI'}-{group.code}{number:02}"
                users = () if group.multi else (user(len(found) + 1),)
                ip = f"192.0.2.{group.first_ip + number - 1}"
                found.append(Machine(short, number, group, ip, HOSTS[len(found) % len(HOSTS)], users))
        return found

    @cached_property
    def people(self) -> list[Person]:
        """Desktop users keep their own machine. Everybody else works on a shared host."""
        own = [m for m in self.machines if not m.group.multi]
        shared = [m for m in self.machines if m.group.multi]
        found = []
        for number in range(1, USERS + 1):
            pick = self.rng("person", number)
            machine = own[number - 1] if number <= len(own) else shared[number % len(shared)]
            if machine.lost:
                machine = own[machine.number - 2]
            place = (
                "clinic" if machine.group.code == "C" else pick.choice(["main"] * 7 + ["clinic", "remote"])
            )
            starts, hours = pick.choice([(7.0, 8.5)] * 5 + [(8.0, 8.5)] * 3 + [(19.0, 12.0)] * 2)
            found.append(
                Person(
                    user(number),
                    machine,
                    place,
                    f"{SUBNETS[place]}{number + 10}",
                    starts + pick.uniform(-0.5, 0.5),
                    hours,
                    pick.random() < 0.45,
                )
            )
        return found

    def group_machines(self, group: Group) -> list[Machine]:
        return [m for m in self.machines if m.group is group]


def user(number: int) -> str:
    return f"SAMPLE\\sample.user{number:02}"


def server_ip(server: str) -> str:
    return f"192.0.2.{11 + SERVERS.index(server)}"
