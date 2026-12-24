"""Two files for the administrator that keep caches out of profiles, so that they do not fill up again."""

from __future__ import annotations

from xml.sax.saxutils import escape

from app.cleanup_work import CHROME, EDGE, NEW_TEAMS

_BROWSER = ("Cache", "Code Cache", "GPUCache", r"Service Worker\CacheStorage", r"Service Worker\ScriptCache")
_TEAMS_VIEW = rf"{NEW_TEAMS}\EBWebView\WV2Profile_tfw"
_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Windows temporary files and caches",
        (
            r"AppData\Local\Temp",
            r"AppData\Local\CrashDumps",
            r"AppData\Local\D3DSCache",
            r"AppData\Local\Microsoft\Windows\Caches",
            r"AppData\Local\Microsoft\Windows\Explorer",
            r"AppData\Local\Microsoft\Windows\INetCache",
            r"AppData\Local\Microsoft\Windows\WebCache",
        ),
    ),
    ("Microsoft Edge", tuple(rf"{EDGE}\{name}" for name in _BROWSER)),
    ("Google Chrome", tuple(rf"{CHROME}\{name}" for name in _BROWSER)),
    (
        "Microsoft Teams",
        (
            *(rf"{_TEAMS_VIEW}\{name}" for name in ("Cache", "Code Cache", "GPUCache")),
            rf"{NEW_TEAMS}\Logs",
            rf"{NEW_TEAMS}\tmp",
        ),
    ),
    ("Microsoft Office", (r"AppData\Local\Microsoft\Office\16.0\OfficeFileCache",)),
)
_CPM = (
    "Temp",
    "CrashDumps",
    "D3DSCache",
    *(
        rf"{browser}\User Data\Default\{name}"
        for browser in (r"Google\Chrome", r"Microsoft\Edge")
        for name in _BROWSER[:4]
    ),
    r"Microsoft\Teams\Cache",
    r"Microsoft\Teams\GPUCache",
    rf"{_TEAMS_VIEW}\Cache".removeprefix("AppData\\Local\\"),
    rf"{NEW_TEAMS}\Logs".removeprefix("AppData\\Local\\"),
)


def redirections() -> str:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<FrxProfileFolderRedirection ExcludeCommonFolders="0">',
    ]
    lines.append("  <Excludes>")
    for title, paths in _GROUPS:
        lines.append(f"    <!-- {escape(title)} -->")
        lines += [f'    <Exclude Copy="0">{escape(path)}</Exclude>' for path in paths]
    lines += ["  </Excludes>", "</FrxProfileFolderRedirection>"]
    return "\r\n".join(lines) + "\r\n"


def exclusions() -> str:
    return "".join(f"!ctx_localappdata!\\{path}\r\n" for path in _CPM)


FILES = {
    "redirections.xml": ("application/xml", redirections),
    "citrix-profile-exclusions.txt": ("text/plain; charset=utf-8", exclusions),
}
