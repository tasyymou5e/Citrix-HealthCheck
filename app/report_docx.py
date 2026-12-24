"""A report as a Word file, made with python-docx."""

from __future__ import annotations

import io
import threading
from datetime import UTC, datetime
from xml.sax.saxutils import escape, quoteattr

import docx
from docx.document import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Emu, Mm, Pt, RGBColor

from app.report_html import cut, runs
from app.report_model import (
    SAMPLE_TEXT,
    STATUS_ICON,
    BarChart,
    Cell,
    Heading,
    LineChart,
    Mark,
    Report,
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

STATUS_COLOURS = {"error": "B3261E", "warning": "9A6700", "ok": "0A7D1C"}
SERIES = ("#257de0", "#f47230", "#00b894", "#f2a600")
INK, SOFT, GRID, AXIS = "#191919", "#666666", "#e7e7e7", "#c2c2c2"
WIDE = Mm(180)
_drawing = threading.Lock()


def to_docx(report: Report) -> bytes:
    made = docx.Document()
    _styles(made)
    _frame(made, report)
    if report.logo_png:
        _logo(made, report.logo_png)
    made.add_heading(clean(report.title), 0)
    made.add_paragraph(clean(report.subtitle), style="Subtitle")
    if report.sample:
        made.add_paragraph().add_run(SAMPLE_TEXT).bold = True
    for part in report.parts:
        match part:
            case Heading():
                made.add_heading(clean(part.text), min(part.level, 9))
            case Text():
                _text(made, part)
            case Tiles():
                _tiles(made, part)
            case Table():
                _table(made, part)
            case _:
                _chart(made, part)
    made.add_paragraph(f"Made {clean(report.made)} by Citrix health.", style="Note")
    out = io.BytesIO()
    made.save(out)
    return out.getvalue()


def _styles(made: Document) -> None:
    section = made.sections[0]
    section.page_width, section.page_height = Mm(210), Mm(297)
    section.left_margin = section.right_margin = Mm(15)
    section.top_margin, section.bottom_margin = Mm(20), Mm(18)
    normal = made.styles["Normal"]
    normal.font.name, normal.font.size = "Calibri", Pt(10)
    normal.paragraph_format.space_after = Pt(6)
    for name, points in (
        ("Title", 22),
        ("Subtitle", 11),
        ("Heading 1", 16),
        ("Heading 2", 13),
        ("Heading 3", 11),
    ):
        style = made.styles[name]
        style.font.name, style.font.size = "Calibri", Pt(points)
        style.font.color.rgb = (
            RGBColor(0x66, 0x66, 0x66) if name == "Subtitle" else RGBColor(0x19, 0x19, 0x19)
        )
        style.font.italic = False
        fonts = style.element.rPr.rFonts
        for theme in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
            fonts.attrib.pop(qn(f"w:{theme}"), None)
    caption = made.styles["Caption"]
    caption.font.size, caption.font.color.rgb = Pt(9.5), RGBColor(0x19, 0x19, 0x19)
    caption.paragraph_format.keep_with_next = True
    caption.paragraph_format.space_before, caption.paragraph_format.space_after = Pt(8), Pt(3)
    for name, points in (("Note", 9), ("Lead", 12)):
        style = made.styles.add_style(name, 1)
        style.base_style, style.font.size = normal, Pt(points)
        if name == "Note":
            style.font.color.rgb = RGBColor(0x55, 0x55, 0x55)


def _frame(made: Document, report: Report) -> None:
    """The top and bottom of every page, and the properties of the file."""
    section = made.sections[0]
    head = section.header.paragraphs[0]
    if report.sample:
        run = head.add_run("SAMPLE DATA. Nothing here was read from a real site.  ")
        run.bold, run.font.color.rgb = True, RGBColor(0xB3, 0x26, 0x1E)
    head.add_run(clean(report.title)).font.size = Pt(8.5)
    foot = section.footer.paragraphs[0]
    foot.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    foot.add_run("Page ")
    for name in ("PAGE", "NUMPAGES"):
        if name == "NUMPAGES":
            foot.add_run(" of ")
        foot._p.append(
            parse_xml(f'<w:fldSimple {nsdecls("w")} w:instr="{name}"><w:r><w:t>1</w:t></w:r></w:fldSimple>')
        )
    about = made.core_properties
    about.title, about.author, about.comments = clean(report.title)[:255], "Citrix health", ""
    about.last_modified_by = "Citrix health"
    about.subject = "Sample data" if report.sample else ""
    about.created = about.modified = datetime.now(UTC).replace(tzinfo=None, microsecond=0)


def _logo(made: Document, picture: bytes) -> None:
    try:
        shape = made.add_picture(io.BytesIO(picture))
    except Exception:  # noqa: BLE001 - the picture is a decoration; python-docx has no common error type
        made.add_paragraph("The logo could not be used in this file.", style="Note")
        return
    scale = min(Mm(55) / shape.width, Mm(15) / shape.height, 1)
    shape.width, shape.height = Emu(int(shape.width * scale)), Emu(int(shape.height * scale))
    for side in ("distT", "distB", "distL", "distR"):  # LibreOffice adds a margin when these are missing
        shape._inline.set(side, "0")
    shape._inline.docPr.set("descr", "Logo")


def _text(made: Document, part: Text) -> None:
    made.add_paragraph(clean(part.text), style={"note": "Note", "lead": "Lead"}.get(part.kind, "Normal"))


# Tables are written as XML text: python-docx takes minutes for the thousands of rows of a large site.
def _run(text: str, bold: bool = False, colour: str = "") -> str:
    look = (
        ("<w:b/>" if bold else "") + (f'<w:color w:val="{colour}"/>' if colour else "") + '<w:sz w:val="17"/>'
    )
    return f'<w:r><w:rPr>{look}</w:rPr><w:t xml:space="preserve">{escape(clean(text))}</w:t></w:r>'


def _cell(cell: Cell, wide: int, right: bool, head: bool = False) -> str:
    if isinstance(cell, Mark):
        icon = _run(f"{STATUS_ICON[cell.status]} ", True, STATUS_COLOURS.get(cell.status, "555555"))
        inside = icon + _run(cell.text)
    else:
        inside = _run(cell, head)
    side = '<w:jc w:val="right"/>' if right else ""
    keep = "<w:keepNext/>" if head else ""
    shade = '<w:shd w:val="clear" w:color="auto" w:fill="EFEFEF"/>' if head else ""
    return (
        f'<w:tc><w:tcPr><w:tcW w:w="{wide}" w:type="dxa"/>{shade}</w:tcPr>'
        f'<w:p><w:pPr>{keep}<w:spacing w:before="30" w:after="30"/>{side}</w:pPr>{inside}</w:p></w:tc>'
    )


def _table(made: Document, table: Table) -> None:
    made.add_paragraph(clean(table.caption), style="Caption")
    whole = int(WIDE.pt * 20)
    wides = [whole * w // sum(table.widths) for w in table.widths]
    edge = "".join(
        f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="C2C2C2"/>'
        for side in ("top", "left", "bottom", "right", "insideH", "insideV")
    )
    out = [
        f"<w:tbl {nsdecls('w')}><w:tblPr>",
        f'<w:tblW w:w="{sum(wides)}" w:type="dxa"/><w:tblBorders>{edge}</w:tblBorders>',
        '<w:tblLayout w:type="fixed"/><w:tblCellMar><w:left w:w="70" w:type="dxa"/>'
        '<w:right w:w="70" w:type="dxa"/></w:tblCellMar>',
        '<w:tblLook w:val="0020" w:firstRow="1" w:lastRow="0" w:firstColumn="0" w:lastColumn="0"'
        ' w:noHBand="1" w:noVBand="1"/>',
        f"<w:tblCaption w:val={quoteattr(clean(table.caption))}/>",
        "</w:tblPr><w:tblGrid>",
        "".join(f'<w:gridCol w:w="{w}"/>' for w in wides),
        "</w:tblGrid><w:tr><w:trPr><w:cantSplit/><w:tblHeader/></w:trPr>",
    ]
    right = [i in table.numeric for i in range(len(wides))]
    out += [_cell(c, w, r, True) for c, w, r in zip(table.columns, wides, right, strict=True)]
    out.append("</w:tr>")
    for row in table.rows:
        out.append("<w:tr><w:trPr><w:cantSplit/></w:trPr>")
        out += [_cell(c, w, r) for c, w, r in zip(row, wides, right, strict=True)]
        out.append("</w:tr>")
    out.append("</w:tbl>")
    _add(made, "".join(out))


def _add(made: Document, xml: str) -> None:
    body = made.element.body
    body.insert_element_before(parse_xml(xml), "w:sectPr")
    made.add_paragraph().paragraph_format.space_after = Pt(4)


def _tiles(made: Document, tiles: Tiles) -> None:
    rows: list[tuple[Cell, ...]] = [
        (Mark(status) if status else label, value) for label, value, status in tiles.items
    ]
    _table(made, Table("Key figures", ("What", "Value"), rows, (60, 40), frozenset({1})))


# Charts --------------------------------------------------------------------------
def _chart(made: Document, chart: LineChart | BarChart) -> None:
    made.add_paragraph(clean(chart.title), style="Caption")
    with _drawing:
        picture = _line_png(chart) if isinstance(chart, LineChart) else _bar_png(chart)
    shape = made.add_picture(io.BytesIO(picture), width=WIDE)
    for side in ("distT", "distB", "distL", "distR"):  # LibreOffice adds a margin when these are missing
        shape._inline.set(side, "0")
    shape._inline.docPr.set("descr", clean(chart.description))
    shape._inline.docPr.set("title", clean(chart.title))


def _plain(text: str) -> str:
    """Matplotlib reads text between dollar signs as a formula."""
    return clean(text).replace("$", r"\$")


def _canvas(high: float):  # type: ignore[no-untyped-def]
    # Imported here: it is slow to load, and only reports with charts need it.
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    drawing = Figure(figsize=(7.1, high), dpi=160, facecolor="white", layout="constrained")
    FigureCanvasAgg(drawing)
    axes = drawing.add_subplot()
    for side in ("top", "right"):
        axes.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        axes.spines[side].set_color(AXIS)
    axes.tick_params(colors=SOFT, labelsize=8, length=0, pad=5)
    axes.set_axisbelow(True)
    return drawing, axes


def _saved(drawing, axes, many: bool) -> bytes:  # type: ignore[no-untyped-def]
    if many:
        axes.legend(
            loc="lower left",
            bbox_to_anchor=(0, 1.02),
            ncols=4,
            frameon=False,
            fontsize=8,
            labelcolor=SOFT,
            borderaxespad=0,
        )
    out = io.BytesIO()
    drawing.savefig(out, format="png")
    return out.getvalue()


def _line_png(chart: LineChart) -> bytes:
    drawing, axes = _canvas(2.6)
    marks = ticks(highest(chart))
    axes.set_ylim(0, marks[-1])
    axes.set_yticks(marks, [tick_text(m, chart.unit, marks[-1]) for m in marks])
    axes.set_xlim(-0.5 if len(chart.times) == 1 else 0, max(len(chart.times) - 1, 0.5))
    named = time_ticks(chart.times)
    axes.set_xticks([i for i, _ in named], [text for _, text in named])
    axes.grid(axis="y", color=GRID, linewidth=0.6)
    for n, series in enumerate(chart.series):
        colour, label = SERIES[n % len(SERIES)], _plain(series.name)
        for start, values in runs(series):
            places = range(start, start + len(values))
            dot = "o" if len(values) == 1 else ""
            axes.plot(
                places,
                values,
                color=colour,
                linewidth=1.5,
                marker=dot,
                markersize=4,
                label=label,
                clip_on=False,
            )
            label = "_nolegend_"
    if chart.limit:
        name, value = chart.limit
        axes.axhline(value, color=SOFT, linewidth=1, linestyle=(0, (5, 4)))
        text = f" {_plain(name)} {figure(value, chart.unit)}"
        axes.annotate(
            text, (1, value), xycoords=("axes fraction", "data"), va="center", fontsize=8, color=SOFT
        )
    return _saved(drawing, axes, len(chart.series) > 1)


def _bar_png(chart: BarChart) -> bytes:
    count = len(chart.series)
    drawing, axes = _canvas(0.7 + len(chart.labels) * (0.17 * count + 0.13))
    marks = ticks(highest(chart))
    axes.set_xlim(0, marks[-1] * 1.1)
    axes.set_xticks(marks, [tick_text(m, chart.unit, marks[-1]) for m in marks])
    axes.set_yticks(range(len(chart.labels)), [_plain(cut(label, 34)) for label in chart.labels])
    axes.invert_yaxis()
    axes.grid(axis="x", color=GRID, linewidth=0.6)
    thick = 0.76 / count
    for n, series in enumerate(chart.series):
        places = [g - 0.38 + thick * (n + 0.5) for g in range(len(chart.labels))]
        axes.barh(
            places,
            [v or 0 for v in series.values],
            thick * 0.9,
            color=SERIES[n % len(SERIES)],
            label=_plain(series.name),
        )
        for place, value in zip(places, series.values, strict=True):
            text = f" {figure(value, chart.unit)}"
            axes.text(
                value or 0,
                place,
                text,
                va="center",
                fontsize=7.5,
                color=INK,
                bbox={"facecolor": "white", "edgecolor": "none", "pad": 0.5},
                zorder=3,
            )
    if chart.limit:
        name, value = chart.limit
        axes.axvline(value, color=SOFT, linewidth=1, linestyle=(0, (5, 4)), zorder=2)
        axes.annotate(
            f"{_plain(name)} {figure(value, chart.unit)}",
            (value, 1),
            xycoords=("data", "axes fraction"),
            xytext=(0, 3),
            textcoords="offset points",
            ha="center",
            fontsize=8,
            color=SOFT,
        )
    return _saved(drawing, axes, count > 1)
