"""The page keeps to the server's content security policy and loads only its own files."""

import re
from pathlib import Path

import pytest

from app import logs, sites

WEB = Path(__file__).resolve().parent.parent / "web"
MODULES = sorted((WEB / "js").rglob("*.js"))
IMPORT = re.compile(
    r"""^(?:import\s+(?:[^;"']*\bfrom\s*)?|export\s*[{*][^;"']*\bfrom\s*)["']([^"']+)["']""", re.M
)
EXPORT = re.compile(r"^export (?:async )?(?:function\*?|const|let|class) (\w+)", re.M)
NAMED = re.compile(r"""import\s*\{([^}]*)\}\s*from\s*["']([^"']+)["']""")


def name_of(path: Path) -> str:
    return path.relative_to(WEB).as_posix()


def test_page_has_no_inline_code_or_styles() -> None:
    html = (WEB / "index.html").read_text("utf-8")
    assert not re.search(r"<style|\sstyle=|\son\w+=|javascript:", html, re.I)
    for tag in re.findall(r"<script[^>]*>", html):
        assert "src=" in tag


def test_page_files_exist() -> None:
    html = (WEB / "index.html").read_text("utf-8")
    links = re.findall(r"""(?:src|href)="(/static/[^"?]+)""", html)
    assert links
    for link in links:
        assert (WEB / link.removeprefix("/static/")).is_file(), link


@pytest.mark.parametrize("path", MODULES, ids=name_of)
def test_module_imports_resolve(path: Path) -> None:
    text = path.read_text("utf-8")
    assert len(IMPORT.findall(text)) == len(re.findall(r"^import\b", text, re.M))
    for target in IMPORT.findall(text):
        assert target.startswith("."), f"{target} is not one of our own files"
        assert (path.parent / target).resolve().is_file(), target
    for names, target in NAMED.findall(text):
        offered = set(EXPORT.findall((path.parent / target).read_text("utf-8")))
        wanted = {name.split(" as ")[0].strip() for name in names.split(",") if name.strip()}
        assert wanted <= offered, f"{target} does not export {sorted(wanted - offered)}"


@pytest.mark.parametrize("path", MODULES, ids=name_of)
def test_module_never_writes_markup_or_runs_text(path: Path) -> None:
    text = path.read_text("utf-8")
    unsafe = r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|setAttribute\(\s*[\"']style"
    assert not re.search(unsafe, text)


@pytest.mark.parametrize("path", MODULES, ids=name_of)
def test_browser_storage_never_holds_a_password(path: Path) -> None:
    for line in path.read_text("utf-8").splitlines():
        if re.search(r"(?:local|session)Storage", line):
            assert not re.search(r"password|secret", line, re.I)


def test_the_working_account_is_kept_in_one_private_variable() -> None:
    """Not in storage, a cookie, the address, the history, the console or anything a page can reach."""
    text = (WEB / "js" / "identity.js").read_text("utf-8")
    places = (
        r"localStorage|sessionStorage|indexedDB|cookie|caches|history\.|location|console\.|window\.|dataset"
    )
    assert not re.search(places, text, re.I)
    assert "held" not in EXPORT.findall(text) and not re.search(r"^export\s*\{", text, re.M)
    assert not re.search(r"value:[^,\n]*password", text)


def test_styles_load_nothing_from_outside() -> None:
    for path in (WEB / "css").glob("*.css"):
        assert not re.search(r"@import|https?:|url\(\s*[\"']?//", path.read_text("utf-8")), path.name


def test_settings_page_has_the_names_the_server_uses() -> None:
    """A message of the server starts with the name of a setting, and the page puts it at that field."""
    page = (WEB / "js" / "pages" / "settings.js").read_text("utf-8")
    assert [name for name in sites.SETTING_NAMES.values() if f'"{name}"' not in page] == []


def test_logs_page_knows_every_area_of_the_log() -> None:
    page = (WEB / "js" / "logs.js").read_text("utf-8")
    areas = page.split("export const AREAS = {")[1].split("}")[0]
    assert sorted(re.findall(r"^  (\w+):", areas, re.M)) == sorted(logs.AREAS)
