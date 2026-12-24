"""The SMB client: what it asks the library for, and what a person is told when it fails."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import smbclient
from smbprotocol.exceptions import SMBAuthenticationError, SMBConnectionClosed, SMBException, SMBOSError
from smbprotocol.file_info import FileAttributes as Attr
from smbprotocol.open import CreateOptions

from app.connect import smb
from app.connect.smb import Entry, SmbShare
from app.models import RemoteError, Secret, WindowsCredential

PATH = r"\\fs1\profiles"
PASSWORD = "Zebra-Quartz-9"


class Library:
    """Stands in for smbclient, and for the open connection it leaves in the cache."""

    transport = SimpleNamespace(connected=True)
    session_table = {1: "session"}

    def __init__(self, entries=(), sign_in=None, listing=None):
        self.entries, self.sign_in, self.listing = entries, sign_in, listing
        self.sign_ins, self.scans = [], []

    def register_session(self, server, **how):
        self.sign_ins.append((server, how))
        how["connection_cache"]["fs1:445"] = self
        if self.sign_in:
            raise self.sign_in

    def disconnect(self, close):
        self.closed = close is False

    def scandir(self, path, **how):
        self.scans.append((path, how))
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def __iter__(self):
        yield from self.entries
        if self.listing:
            raise self.listing


@pytest.fixture
def library(monkeypatch):
    def make(**kwargs):
        made = Library(**kwargs)
        monkeypatch.setattr(smbclient, "register_session", made.register_session)
        monkeypatch.setattr(smbclient, "scandir", made.scandir)
        return made

    return make


def share():
    return SmbShare(WindowsCredential("CORP\\svc", Secret(PASSWORD)))


def found(name, attributes=0, size=0, written=datetime(2026, 1, 2, tzinfo=UTC)):
    info = SimpleNamespace(file_attributes=attributes, end_of_file=size, last_write_time=written)
    return SimpleNamespace(name=name, smb_info=info)


def nt(status):
    return SMBOSError(status, PATH)


def test_entries_come_from_the_listing(library):
    folder, link = Attr.FILE_ATTRIBUTE_DIRECTORY, Attr.FILE_ATTRIBUTE_REPARSE_POINT
    library(
        entries=[
            found("a.vhdx", 0, 7),
            found("jane", folder),
            found("old", folder | link),
            found("cloud.dat", link, 9),
            found("never", 0, 1, datetime(1601, 1, 1, tzinfo=UTC)),
            found("late", 0, 1, datetime.max),
        ]
    )
    when = datetime(2026, 1, 2, tzinfo=UTC)
    assert list(share().scan(PATH, True)) == [
        Entry("a.vhdx", False, False, 7, when),
        Entry("jane", True, False, 0, when),
        Entry("old", True, True, 0, when),
        Entry("cloud.dat", False, False, 9, when),
        Entry("never", False, False, 1, None),
        Entry("late", False, False, 1, None),
    ]


def test_signing_is_required_and_folders_are_opened_as_links(library):
    used = library()
    one = share()
    list(one.scan(PATH, True))
    list(one.scan(PATH + r"\jane"))
    assert used.sign_ins[0][1]["require_signing"] is True
    options = [how["create_options"] for _, how in used.scans]
    assert options == [0, CreateOptions.FILE_OPEN_REPARSE_POINT]


@pytest.mark.parametrize(
    "path",
    [
        r"\\fs1",
        r"C:\x",
        r"\\fs1\p\..\q",
        r"\\fs1\ipc$",
        r"\\fs1\\p",
        r"\\fs 1;x\p",
        r"\\fs1\p\a:b",
        "",
        r"\\?\UNC\a",
    ],
)
def test_a_path_that_is_not_a_share_is_never_sent(library, path):
    used = library()
    with pytest.raises(RemoteError):
        list(share().scan(path, True))
    assert not used.sign_ins


@pytest.mark.parametrize("status", [0xC000006D, 0xC0000234, 0xC0000072, 0xC0000071])
def test_a_refused_account_is_sent_only_once(library, status):
    used = library(sign_in=nt(status))
    one = share()
    for _ in range(2):
        with pytest.raises(RemoteError) as err:
            list(one.scan(PATH, True))
        assert err.value.kind == "auth"
    assert len(used.sign_ins) == 1


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (nt(0xC0000022), "protocol"),  # no proof of the password at sign-in
        (nt(0xC000005E), "unreachable"),
        (SMBAuthenticationError("no NTLM"), "protocol"),
        (SMBException("Connection timeout of 15 seconds exceeded"), "unreachable"),
        (SMBException("signing needed"), "protocol"),
        (ValueError("Failed to connect to 'fs1:445'"), "unreachable"),
    ],
)
def test_sign_in_failures(library, error, kind):
    library(sign_in=error)
    with pytest.raises(RemoteError) as err:
        share().check(PATH)
    assert err.value.kind == kind


@pytest.mark.parametrize(
    ("error", "kind", "text"),
    [
        (nt(0xC0000022), "denied", "Access denied"),
        (nt(0xC00000CC), "denied", "not found"),
        (nt(0xC000020C), "unreachable", "lost"),
        (nt(0xC0000033), "protocol", "name"),
        (nt(0xC0000999), "protocol", "0xC0000999"),
        (SMBConnectionClosed("closed"), "unreachable", "lost"),
        (UnicodeDecodeError("utf-16", b"x", 0, 1, "bad"), "protocol", "name"),
    ],
)
def test_a_listing_that_fails_keeps_what_came_first(library, error, kind, text):
    library(entries=[found("a")], listing=error)
    got = []
    with pytest.raises(RemoteError, match=text) as err:
        for entry in share().scan(PATH):
            got.append(entry.name)
    assert got == ["a"] and err.value.kind == kind
    assert PASSWORD not in str(err.value)


def test_check_closes_the_connection(library):
    used = library(entries=[found("a")])
    assert share().check(PATH) is None
    assert used.closed


def test_check_ends_when_the_time_runs_out_before_the_sign_in(library, monkeypatch):
    library()
    monkeypatch.setattr(smb, "CHECK_SECONDS", 0.02)

    def slow(*_):
        smb.threading.Event().wait(0.3)
        return "ntlm"

    tried = []
    monkeypatch.setattr(smb, "sign_in_method", slow)
    monkeypatch.setattr(smbclient, "register_session", lambda *a, **k: tried.append(a))
    with pytest.raises(RemoteError) as err:
        share().check(PATH)
    assert err.value.kind == "timeout" and not tried


def test_check_ends_when_the_server_goes_silent(library, monkeypatch):
    used = library()
    monkeypatch.setattr(smb, "CHECK_SECONDS", 0.05)

    def wait(server, **how):
        how["connection_cache"]["fs1:445"] = used
        for _ in range(500):
            if hasattr(used, "closed"):
                raise SMBConnectionClosed("closed")
            smb.threading.Event().wait(0.01)

    monkeypatch.setattr(smbclient, "register_session", wait)
    with pytest.raises(RemoteError) as err:
        share().check(PATH)
    assert err.value.kind == "timeout"
