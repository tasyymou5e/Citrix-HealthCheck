"""A report as one web page: no scripts, nothing loaded from elsewhere, charts drawn as SVG."""

from __future__ import annotations

import base64
import hashlib
from html import escape

from app.report_model import (
    SAMPLE_TEXT,
    STATUS_ICON,
    BarChart,
    Heading,
    LineChart,
    Mark,
    Part,
    Report,
    Series,
    Table,
    Text,
    Tiles,
    clean,
    figure,
    highest,
    tick_text,
    ticks,
    time_ticks,
)

_LIGHT = (
    "--page:#f9f9f9;--surface:#fff;--ink:#191919;--soft:#666;--grid:#e7e7e7;--axis:#c2c2c2;"
    "--s0:#257de0;--s1:#f47230;--s2:#00b894;--s3:#f2a600;"
    "--good:#0aac23;--warn:#fbb315;--bad:#dc3c3d;--link:#1a5fb0;--sample:#fff3d1"
)
_DARK = (
    "--page:#0b0b0b;--surface:#191919;--ink:#efefef;--soft:#9c9c9c;--grid:#303030;--axis:#474747;"
    "--s0:#338ced;--s1:#e76624;--s2:#00a888;--s3:#d28e05;"
    "--good:#0aac23;--warn:#fbb315;--bad:#ea5a5a;--link:#8dbff5;--sample:#3d3008"
)
STYLE = (
    f":root{{color-scheme:light dark;{_LIGHT}}}"
    f"@media (prefers-color-scheme:dark){{:root{{{_DARK}}}}}"
    """
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--ink);font:15px/1.5 system-ui,"Segoe UI",Roboto,sans-serif;
overflow-wrap:anywhere}
main{max-width:1120px;margin:0 auto;padding:24px 20px 48px}
header{margin-bottom:24px}
header img{display:block;max-height:56px;max-width:260px;margin-bottom:16px}
h1{font-size:28px;line-height:1.25;margin:0 0 4px}
h2{font-size:21px;margin:40px 0 12px}
h3{font-size:17px;margin:28px 0 8px}
h4{font-size:15px;margin:20px 0 8px}
p{margin:0 0 12px;max-width:80ch}
.soft,.note{color:var(--soft)}
.note{font-size:14px}
.lead{font-size:18px}
nav{margin-bottom:24px}
nav ul{display:flex;flex-wrap:wrap;gap:4px 20px;margin:0;padding:0;list-style:none}
a{color:var(--link)}
.sample{position:sticky;top:0;z-index:2;background:var(--sample);color:var(--ink);padding:8px 20px;
text-align:center;font-weight:600;border-bottom:1px solid var(--axis)}
.water{position:fixed;inset:0;z-index:1;display:flex;align-items:center;justify-content:center;
pointer-events:none;overflow:hidden}
.water span{font-size:88px;font-weight:700;white-space:nowrap;transform:rotate(-30deg);opacity:.07}
.tiles{display:flex;flex-wrap:wrap;gap:12px;margin:0 0 16px;padding:0}
.tiles div{flex:1 1 130px;background:var(--surface);border:1px solid var(--grid);border-radius:6px;padding:10px 14px}
.tiles dt{color:var(--soft);font-size:13px}
.tiles dd{margin:0;font-size:22px;font-weight:600}
.scroll{overflow-x:auto;margin:0 0 20px}
table{width:100%;min-width:640px;table-layout:fixed;border-collapse:collapse;background:var(--surface);font-size:14px}
caption{text-align:left;font-weight:600;padding:0 0 6px}
th,td{text-align:left;vertical-align:top;padding:6px 10px;border:1px solid var(--grid)}
th{background:var(--page);border-bottom-color:var(--axis)}
.n{text-align:right;font-variant-numeric:tabular-nums}
.mark{white-space:nowrap}
.mark b{display:inline-block;width:1.2em;text-align:center;margin-right:4px;font-weight:700}
.error b{color:var(--bad)}
.warning b{color:var(--warn);-webkit-text-stroke:.5px var(--ink)}
.ok b{color:var(--good)}
.unknown b,.info b,.not_applicable b{color:var(--soft)}
figure{margin:0 0 20px;background:var(--surface);border:1px solid var(--grid);border-radius:6px;padding:12px 14px;
max-width:860px}
figcaption{font-weight:600;margin-bottom:4px}
.legend{display:flex;flex-wrap:wrap;gap:4px 16px;margin:0 0 4px;padding:0;list-style:none;font-size:13px;
color:var(--soft)}
.legend svg{width:14px;height:10px;margin-right:6px}
.chart{display:block;width:100%;height:auto}
.chart text{font-size:12px;fill:var(--soft)}
.chart .v{fill:var(--ink)}
.chart .n{paint-order:stroke;stroke:var(--surface);stroke-width:5px;stroke-linejoin:round}
.g{stroke:var(--grid);stroke-width:1}
.a{stroke:var(--axis);stroke-width:1}
.l{stroke:var(--soft);stroke-width:1.5;stroke-dasharray:5 4}
.h{fill:transparent}
.h:hover{fill:var(--soft);fill-opacity:.12}
.line{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.l0{stroke:var(--s0)}.l1{stroke:var(--s1)}.l2{stroke:var(--s2)}.l3{stroke:var(--s3)}
.f0{fill:var(--s0)}.f1{fill:var(--s1)}.f2{fill:var(--s2)}.f3{fill:var(--s3)}
footer{margin-top:40px;padding-top:12px;border-top:1px solid var(--grid);font-size:13px;color:var(--soft)}
@media print{
"""
    f":root{{color-scheme:light;{_LIGHT};--page:#fff}}"
    """
body{font-size:10pt;print-color-adjust:exact;-webkit-print-color-adjust:exact}
main{max-width:none;padding:0}
nav{display:none}
.sample{position:static}
.scroll{overflow:visible}
table{min-width:0;font-size:8.5pt}
thead{display:table-header-group}
tr,figure,.tiles div{break-inside:avoid}
h2,h3,h4,caption{break-after:avoid}
.h{display:none}
}
@page{size:A4;margin:14mm 12mm 16mm;@bottom-right{content:counter(page) " / " counter(pages);font:9pt sans-serif}}
"""
)
_SAMPLE_PAGE = '@page{@top-center{content:"SAMPLE DATA";font:bold 9pt sans-serif}}\n'
WIDTH, LEFT, RIGHT = 760, 62, 118
COLOURS = 4


def to_html(report: Report) -> bytes:
    style = STYLE + (_SAMPLE_PAGE if report.sample else "")
    digest = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
    policy = (
        f"default-src 'none'; style-src 'sha256-{digest}'; img-src data:; base-uri 'none'; form-action 'none'"
    )
    headings = [p for p in report.parts if isinstance(p, Heading)]
    links = [f'<li><a href="#s{i}">{_t(h.text)}</a></li>' for i, h in enumerate(headings) if h.level == 1]
    logo = base64.b64encode(report.logo_png).decode()
    out = [
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">',
        f'<meta http-equiv="Content-Security-Policy" content="{policy}">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<meta name="referrer" content="no-referrer">',
        f"<title>{'Sample data: ' if report.sample else ''}{_t(report.title)}</title><style>{style}</style></head><body>",
    ]
    if report.sample:
        out.append(f'<div class="sample" role="note">{SAMPLE_TEXT}</div>')
        out.append('<div class="water" aria-hidden="true"><span>SAMPLE DATA</span></div>')
    out.append("<main><header>")
    if logo:
        out.append(f'<img src="data:image/png;base64,{logo}" alt="Logo">')
    out.append(f'<h1>{_t(report.title)}</h1><p class="soft">{_t(report.subtitle)}</p></header>')
    out.append(f'<nav aria-label="Contents"><ul>{"".join(links)}</ul></nav>')
    place = 0
    for part in report.parts:
        if isinstance(part, Heading):
            tag = f"h{min(part.level + 1, 6)}"
            out.append(f'<{tag} id="s{place}">{_t(part.text)}</{tag}>')
            place += 1
        else:
            out.append(_part(part))
    out.append(f"<footer>Made {_t(report.made)} by Citrix health.</footer></main></body></html>\n")
    return "\n".join(out).encode()


def _t(value: object) -> str:
    return escape(clean(value))


def _part(part: Part) -> str:
    match part:
        case Text():
            kind = f' class="{part.kind}"' if part.kind else ""
            return f"<p{kind}>{_t(part.text)}</p>"
        case Tiles():
            items = (
                f"<div><dt>{_mark(status, label) if status else _t(label)}</dt><dd>{_t(value)}</dd></div>"
                for label, value, status in part.items
            )
            return f'<dl class="tiles">{"".join(items)}</dl>'
        case Table():
            return _table(part)
        case LineChart():
            return _figure(part, _line_chart(part))
        case BarChart():
            return _figure(part, _bar_chart(part))
        case _:
            raise TypeError(type(part))


def _mark(status: str, text: str) -> str:
    return f'<span class="mark {status}"><b aria-hidden="true">{STATUS_ICON[status]}</b>{_t(text)}</span>'


def _table(table: Table) -> str:
    kinds = [' class="n"' if i in table.numeric else "" for i in range(len(table.columns))]
    out = [
        f'<div class="scroll" role="region" tabindex="0" aria-label="{_t(table.caption)}">',
        f"<table><caption>{_t(table.caption)}</caption><colgroup>",
        "".join(f'<col width="{w}%">' for w in table.widths),
        "</colgroup><thead><tr>",
        "".join(f'<th scope="col"{k}>{_t(c)}</th>' for c, k in zip(table.columns, kinds, strict=True)),
        "</tr></thead><tbody>",
    ]
    for row in table.rows:
        cells = (
            f"<td{kind}>{_mark(cell.status, cell.text) if isinstance(cell, Mark) else _t(cell)}</td>"
            for cell, kind in zip(row, kinds, strict=True)
        )
        out.append(f"<tr>{''.join(cells)}</tr>")
    out.append("</tbody></table></div>")
    return "".join(out)


# Charts --------------------------------------------------------------------------
def _figure(chart: LineChart | BarChart, drawing: str) -> str:
    legend = ""
    if len(chart.series) > 1:
        items = (
            f'<li><svg viewBox="0 0 14 10" aria-hidden="true"><rect class="f{i % COLOURS}" y="1" width="14"'
            f' height="8" rx="2"/></svg>{_t(s.name)}</li>'
            for i, s in enumerate(chart.series)
        )
        legend = f'<ul class="legend">{"".join(items)}</ul>'
    return f"<figure><figcaption>{_t(chart.title)}</figcaption>{legend}{drawing}</figure>"


def _svg(chart: LineChart | BarChart, height: float, inside: list[str]) -> str:
    return (
        f'<svg class="chart" viewBox="0 0 {WIDTH} {height:g}" role="img" aria-label="{_t(chart.title)}.'
        f' {_t(chart.description)}">{"".join(inside)}</svg>'
    )


def _line_chart(chart: LineChart) -> str:
    height, top, bottom = 250, 12, 220
    marks = ticks(highest(chart))
    most = marks[-1]
    wide = WIDTH - LEFT - RIGHT
    count = len(chart.times)

    def x(i: int) -> float:
        return LEFT + (wide * i / (count - 1) if count > 1 else wide / 2)

    def y(value: float) -> float:
        return bottom - (bottom - top) * value / most

    out = []
    for mark in marks:
        line = "a" if mark == 0 else "g"
        out.append(f'<path class="{line}" d="M{LEFT} {y(mark):.1f}H{LEFT + wide}"/>')
        out.append(
            f'<text x="{LEFT - 8}" y="{y(mark) + 4:.1f}" text-anchor="end">{_t(tick_text(mark, chart.unit, most))}</text>'
        )
    for i, text in time_ticks(chart.times):
        out.append(f'<text x="{x(i):.1f}" y="{bottom + 18}" text-anchor="middle">{_t(text)}</text>')
    taken: list[float] = []
    ends: list[tuple[float, float, str]] = []
    if chart.limit:
        name, value = chart.limit
        out.append(f'<path class="l" d="M{LEFT} {y(value):.1f}H{LEFT + wide}"/>')
        out.append(
            f'<text x="{LEFT + wide + 8}" y="{y(value) + 4:.1f}">{_t(name)} {_t(figure(value, chart.unit))}</text>'
        )
        taken.append(y(value))
    for number, series in enumerate(chart.series):
        colour = number % COLOURS
        last: int | None = None
        for start, values in runs(series):
            last = start + len(values) - 1
            if len(values) == 1:
                out.append(f'<circle class="f{colour}" cx="{x(start):.1f}" cy="{y(values[0]):.1f}" r="3"/>')
                continue
            points = " ".join(f"{x(start + n):.1f},{y(v):.1f}" for n, v in enumerate(values))
            out.append(f'<polyline class="line l{colour}" points="{points}"/>')
        if last is not None and last >= count - 2 and len(chart.series) > 1:
            ends.append((x(last) + 8, y(series.values[last] or 0), series.name))
    # Names at the ends of the lines, unless two would touch. The legend has all names.
    taken += [at for _, at, _ in ends]
    if all(abs(a - b) >= 14 for n, a in enumerate(taken) for b in taken[:n]):
        out += [f'<text class="v" x="{at:.1f}" y="{up + 4:.1f}">{_t(name)}</text>' for at, up, name in ends]
    band = wide / max(count - 1, 1)
    for i, at in enumerate(chart.times):
        read = "; ".join(f"{s.name}: {figure(s.values[i], chart.unit)}" for s in chart.series)
        out.append(
            f'<rect class="h" x="{x(i) - band / 2:.1f}" y="{top}" width="{band:.1f}" height="{bottom - top}">'
            f"<title>{_t(f'{at:%Y-%m-%d %H:%M}. {read}')}</title></rect>"
        )
    return _svg(chart, height, out)


def runs(series: Series) -> list[tuple[int, list[float]]]:
    """The stretches of a line between its gaps: (position of the first value, values)."""
    found: list[tuple[int, list[float]]] = []
    current: list[float] | None = None
    for i, value in enumerate(series.values):
        if value is None:
            current = None
        elif current is None:
            current = [value]
            found.append((i, current))
        else:
            current.append(value)
    return found


def cut(text: str, most: int) -> str:
    text = clean(text)
    return text if len(text) <= most else text[: most - 1] + "…"


def _bar_chart(chart: BarChart) -> str:
    left, top, thick, gap, between = 200, 20 if chart.limit else 6, 16, 2, 12
    wide = WIDTH - left - 80
    group = len(chart.series) * (thick + gap) - gap
    bottom = top + len(chart.labels) * (group + between)
    marks = ticks(highest(chart))
    most = marks[-1]
    out, numbers = [], []
    for mark in marks:
        at = left + wide * mark / most
        out.append(f'<path class="{"a" if mark == 0 else "g"}" d="M{at:.1f} {top}V{bottom}"/>')
        out.append(
            f'<text x="{at:.1f}" y="{bottom + 16}" text-anchor="middle">{_t(tick_text(mark, chart.unit, most))}</text>'
        )
    for g, label in enumerate(chart.labels):
        start = top + between / 2 + g * (group + between)
        out.append(
            f'<text class="v" x="{left - 8}" y="{start + group / 2 + 4:.1f}" text-anchor="end">{_t(cut(label, 30))}</text>'
        )
        for n, series in enumerate(chart.series):
            value, y = series.values[g], start + n * (thick + gap)
            long = wide * (value or 0) / most
            shown = figure(value, chart.unit)
            title = f"<title>{_t(f'{label}, {series.name}: {shown}')}</title>"
            if long > 0:
                r = min(4.0, long)
                shape = (
                    f"M{left} {y:.1f}h{long - r:.1f}a{r:g} {r:g} 0 0 1 {r:g} {r:g}v{thick - 2 * r:g}"
                    f"a{r:g} {r:g} 0 0 1 -{r:g} {r:g}H{left}z"
                )
                out.append(f'<path class="f{n % COLOURS}" d="{shape}">{title}</path>')
            numbers.append(f'<text class="n" x="{left + long + 6:.1f}" y="{y + 12:.1f}">{_t(shown)}</text>')
    if chart.limit:
        name, value = chart.limit
        at = left + wide * value / most
        out.append(f'<path class="l" d="M{at:.1f} {top}V{bottom}"/>')
        out.append(
            f'<text x="{at:.1f}" y="{top - 6}" text-anchor="middle">{_t(name)} {_t(figure(value, chart.unit))}</text>'
        )
    # The numbers come last, so the line of the limit does not run through them.
    return _svg(chart, bottom + 24, out + numbers)
