"""Replaces the user names in a report. The same person gets the same number everywhere in one report."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from collections.abc import Iterable

NOT_NAMES = {
    "",
    "-",
    "unknown",
    "unknown user",
    "an unknown user",
    "no user",
    "user not known",
    "none",
    "all sessions",
    "all logons",
    "all profiles",
    "all users",
    "whole site",
}
ANYONE = "a user"
_WORD = re.compile(r"[^\W_]+")
_MAIL = re.compile(r"[^\s@|\\/<>\"',;:()\[\]]+@[^\W_][\w-]*(?:\.[\w-]+)*")
_SID = re.compile(r"(?<![^\W_])S-1-(?:5-21|12-1)(?:-\d+)+", re.IGNORECASE)
_HOME = re.compile(r"(?<=[\\/]Users[\\/])[^\\/|:*?\"<>]+", re.IGNORECASE)
_DOMAIN = re.compile(r"(?<![\w.\-\\/])([\w.-]+)\\$")
_AFTER = re.compile(r"@[\w-]+(?:\.[\w-]+)*")
_BEFORE = re.compile(r"[\w-]{1,64}$")
_BEHIND = re.compile(r"[\w-]*")
_ALIAS = re.compile(r"\bUser \d+\b|\ba user\b")


def short(name: str) -> str:
    """ann from CORP\\ann and from ann@corp.example"""
    return name.strip().rsplit("\\", 1)[-1].split("@", 1)[0].strip()


class Masker:
    """`on` False leaves every text as it is."""

    def __init__(
        self, names: Iterable[str], salt: str, on: bool = True, machines: Iterable[str] = ()
    ) -> None:
        self.on = on
        people = {short(n).casefold(): short(n) for n in names if n.strip().casefold() not in NOT_NAMES}
        people = {k: v for k, v in people.items() if k and k not in NOT_NAMES} if on else {}
        # Numbered by a hash, so the numbers do not give away the alphabetical order.
        order = sorted(people, key=lambda n: hashlib.sha256(f"{salt}|{n}".encode()).digest())
        self._alias = {name: f"User {i}" for i, name in enumerate(order, 1)}
        self._domains = {
            n.rsplit("\\", 1)[0].strip().casefold()
            for n in names
            if on and re.fullmatch(r"[^\\]+\\[^\\]+", n)
        }
        self._machines = {m.casefold() for m in machines} if on else set()
        self._by_word: dict[str, list[tuple[str, int]]] = defaultdict(list)
        for name in people:
            first = _WORD.search(name)
            if first and len(name) > 1:
                self._by_word[first[0]].append((name, first.start()))
        for some in self._by_word.values():
            some.sort(key=lambda item: -len(item[0]))

    def name(self, value: str) -> str:
        """A text that is a user name as a whole."""
        if not self.on or value.strip().casefold() in NOT_NAMES:
            return value
        return self._alias.get(short(value).casefold(), ANYONE)

    def text(self, value: str) -> str:
        """Any text that may contain names, such as a message or a path."""
        if not self.on or not value:
            return value
        value = _MAIL.sub(lambda m: self._alias.get(short(m[0]).casefold(), ANYONE), value)
        value = _SID.sub("(user ID)", self._known(value))
        value = _HOME.sub(lambda m: m[0] if _ALIAS.search(m[0]) else ANYONE, value)
        return self._in_domain(value) if self._domains else value

    def _known(self, value: str) -> str:
        out: list[str] = []
        done = 0
        for word in _WORD.finditer(value):
            if word.start() < done:
                continue
            for name, offset in self._by_word.get(word[0].casefold(), ()):
                start = word.start() - offset
                end = start + len(name)
                if start < done or value[start:end].casefold() != name or not self._alone(value, start, end):
                    continue
                before = _DOMAIN.search(value[done:start])
                after = _AFTER.match(value, end)
                out += [value[done : done + before.start() if before else start], self._alias[name]]
                done = after.end() if after else end
                break
        return "".join(out) + value[done:] if out else value

    def _alone(self, value: str, start: int, end: int) -> bool:
        """A name inside a longer word stays. So does one in the name of a known machine, such as VDA-ANN-01."""
        before, after = value[start - 1 : start], value[end : end + 1]
        if before.isalnum() or after.isalnum():
            return False
        if "-" not in (before, after):
            return True
        first, last = _BEFORE.search(value[:start]), _BEHIND.match(value, end)
        return (
            f"{first[0] if first else ''}{value[start:end]}{last[0] if last else ''}".casefold()
            not in self._machines
        )

    def _in_domain(self, value: str) -> str:
        """DOMAIN\\somebody, for a domain that users of this report have, unless it is a known machine."""

        def replace(found: re.Match[str]) -> str:
            domain, name = found[1].casefold(), found[2].casefold()
            if domain not in self._domains or name.endswith("$") or name.split(".")[0] in self._machines:
                return found[0]
            return ANYONE

        return re.sub(r"(?<![\w.\-\\/])([\w.-]+)\\([\w.$-]*[\w$])", replace, value)

    def folder(self, folder: str, user: str) -> str:
        """A profile folder. When the name in it is not recognisable, the whole folder name is replaced."""
        if not self.on:
            return folder
        if not user:
            return "(folder of an unknown user)"
        masked = self.text(folder)
        alias = self.name(user)
        return masked if alias in masked and masked != folder else f"(folder of {alias})"
