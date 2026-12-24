// Charts, drawn here so the page needs nothing from outside. Hatching marks time that was not read.
// Every chart can be read by mouse, by touch, by keyboard (arrow keys) and as a table.

import { add, fill, h, newId, s, table } from "./dom.js";
import {
  clock,
  day,
  exactTime,
  localParts,
  MISSING,
  number,
  shortTime,
  weekday,
} from "./format.js";

const known = (v) => v !== null && v !== undefined;

/** Even steps of 1, 2, 2.5 or 5 (times a power of ten), so that every axis label is an exact figure. */
function scale(max, whole = false) {
  const rough = (max > 0 ? max : 1) / 5;
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10]
    .map((n) => n * power)
    .find((n) => n >= rough * 0.999 && (!whole || Number.isInteger(n)));
  return step || 1;
}

const niceTop = (max, whole) => {
  const step = scale(max, whole);
  return Number(
    (Math.ceil((max > 0 ? max : 1) / step - 1e-9) * step).toPrecision(12),
  );
};

function ticks(top, whole) {
  const step = scale(top, whole);
  return Array.from({ length: Math.round(top / step) + 1 }, (_, i) =>
    Number((i * step).toPrecision(12)),
  );
}

/**
 * Which points fall in a time that was not read. gaps: [{start, end}] from the coverage figures.
 * A point without a value outside these gaps was read, but nobody was at work.
 */
export function missedPoints(times, step, gaps) {
  const spans = gaps.map((g) => [+new Date(g.start), +new Date(g.end)]);
  return times.map((t) => {
    const from = +new Date(t);
    const to = from + step * 1000;
    return spans.some(([a, b]) => a < to && b > from);
  });
}

const absent = (missed, i) =>
  !missed || missed[i] ? "Not read" : "No readings";

export const legend = (items) =>
  h(
    "ul",
    { class: "legend-row" },
    items.map(([cls, label, shape]) =>
      h(
        "li",
        null,
        h("span", { class: `key ${cls} ${shape ? `key-${shape}` : ""}` }),
        label,
      ),
    ),
  );

/** Title, legend, plot and table in one figure. */
function frame({ title, note, items, body, tableView, summary }) {
  return h(
    "figure",
    { class: "chart", "aria-label": title },
    h(
      "figcaption",
      { class: "chart-head" },
      h("span", { class: "chart-title" }, title),
      note ? h("span", { class: "chart-note" }, note) : null,
    ),
    summary ? h("p", { class: "chart-note" }, summary) : null,
    items ? legend(items) : null,
    body,
    tableView ? lazyTable(title, tableView) : null,
  );
}

function lazyTable(title, make) {
  const box = h("div");
  const node = h(
    "details",
    { class: "chart-table" },
    h(
      "summary",
      null,
      "Show as a table",
      h("span", { class: "hidden" }, `: ${title}`),
    ),
    box,
  );
  node.addEventListener("toggle", () => {
    if (node.open && !box.firstChild) add(box, make());
  });
  return node;
}

function tipTable(heading, rows, extra) {
  return [
    h("b", null, heading),
    h(
      "table",
      null,
      h(
        "tbody",
        null,
        rows.map(([cls, name, value]) =>
          h(
            "tr",
            null,
            h(
              "td",
              null,
              cls ? h("span", { class: `tip-key ${cls}` }) : null,
              name,
            ),
            h("td", { class: "num" }, value),
          ),
        ),
      ),
    ),
    extra ? h("div", null, extra) : null,
  ];
}

/** Pointer, touch and arrow keys over a row of items. show(index) returns the tooltip and its place. */
function explore(target, plot, count, indexAt, show, hide) {
  const tip = h("div", { class: "tip" });
  const live = h("div", { class: "hidden", "aria-live": "polite" });
  add(plot, tip, live);
  let at = -1;
  const go = (index, speak) => {
    if (index < 0 || index >= count()) return;
    at = index;
    const { content, x, y } = show(index);
    fill(tip, content);
    tip.classList.add("is-on");
    const room = plot.clientWidth - tip.offsetWidth;
    const left = x + 14 > room ? x - tip.offsetWidth - 14 : x + 14;
    tip.style.left = `${Math.max(0, Math.min(room, left))}px`;
    tip.style.top = `${Math.max(0, y)}px`;
    if (speak) {
      const rows = [...tip.querySelectorAll("tr")].map((tr) =>
        [...tr.children].map((td) => td.textContent).join(" "),
      );
      live.textContent = [tip.querySelector("b")?.textContent, ...rows].join(
        ", ",
      );
    }
  };
  const off = () => {
    at = -1;
    tip.classList.remove("is-on");
    hide();
  };
  target.setAttribute("tabindex", "0");
  target.addEventListener("pointermove", (event) => go(indexAt(event)));
  target.addEventListener("pointerdown", (event) => go(indexAt(event)));
  target.addEventListener("pointerleave", off);
  target.addEventListener("blur", off);
  target.addEventListener("keydown", (event) => {
    const step = {
      ArrowRight: 1,
      ArrowDown: 1,
      ArrowLeft: -1,
      ArrowUp: -1,
      PageDown: 24,
      PageUp: -24,
    }[event.key];
    const last = count() - 1;
    if (step)
      go(
        at < 0 ? (step > 0 ? 0 : last) : Math.max(0, Math.min(last, at + step)),
        true,
      );
    else if (event.key === "Home") go(0, true);
    else if (event.key === "End") go(last, true);
    else if (event.key === "Escape") return off();
    else return;
    event.preventDefault();
  });
}

function onWidth(node, draw) {
  let width = 0;
  const watcher = new ResizeObserver(([entry]) => {
    const now = Math.floor(entry.contentRect.width);
    if (now && now !== width) {
      width = now;
      draw(now);
    }
  });
  watcher.observe(node);
}

function timeTicks(times, zone, step, x, width) {
  // Marks at local midnight, or at whole hours when the period is a day or less.
  const span = new Date(times.at(-1)) - new Date(times[0]);
  const marks = [];
  if (span <= 27 * 3600e3) {
    times.forEach((t, i) => {
      const p = localParts(t, zone);
      if (p.minute === 0 && p.hour % 3 === 0)
        marks.push([x(i), clock(t, zone)]);
    });
  } else {
    let before = "";
    times.forEach((t, i) => {
      const p = localParts(t, zone);
      if (p.day !== before && (before || p.hour === 0))
        marks.push([x(i), day(t, zone)]);
      before = p.day;
    });
  }
  const every = Math.max(
    1,
    Math.ceil(marks.length / Math.max(2, Math.floor(width / 64))),
  );
  return marks.filter((_, i) => i % every === 0);
}

const when = (t, step, zone) =>
  step >= 86400 ? weekday(t, zone) : shortTime(t, zone);

/** Runs of points that nothing was read for, as [first, last]. */
function holes(series, missed, has = known) {
  const list = [];
  const length = series[0]?.values.length || 0;
  for (let i = 0; i < length; i++) {
    if (missed && !missed[i]) continue;
    if (series.some((one) => has(one.values[i]))) continue;
    if (list.length && list.at(-1)[1] === i - 1) list.at(-1)[1] = i;
    else list.push([i, i]);
  }
  return list;
}

/**
 * A line for each series over time, on one scale.
 * series: [{name, values, cls: c1|c2|c3|c-before, dash}], refs: [{value, label}].
 */
export function lineChart({
  title,
  note,
  times,
  step,
  zone,
  series,
  refs = [],
  format,
  shifts = [],
  height = 210,
  missed,
}) {
  const id = newId("hatch");
  const svg = s("svg", {
    height,
    role: "img",
    "aria-label": `${title}. Use the arrow keys to read each point, or open the table.`,
  });
  const plot = h("div", { class: "plot" }, svg);
  const main = series.filter((one) => one.cls !== "c-before");
  const gaps = holes(main, missed);
  const any = main.some((one) => one.values.some(known));
  const pad = { top: 14, right: 10, bottom: 24, left: 52 };
  let geometry = null;

  const draw = (width) => {
    const inner = width - pad.left - pad.right;
    const slot = inner / times.length;
    const x = (i) => pad.left + slot * (i + 0.5);
    const values = series.flatMap((one) => one.values.filter(known));
    const highest = values.reduce((a, b) => Math.max(a, b), 0);
    const close = refs
      .filter((ref) => ref.value <= highest * 2.5 || !any)
      .map((ref) => ref.value);
    const top = niceTop(Math.max(highest, ...close) * 1.04);
    const y = (v) => pad.top + (height - pad.top - pad.bottom) * (1 - v / top);
    const base = y(0);
    geometry = { x, y, slot };
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    fill(
      svg,
      s("defs", null, hatch(id)),
      shiftBands(times, step, zone, shifts).map(([a, b]) =>
        s("rect", {
          class: "shift",
          x: x(a) - slot / 2,
          width: slot * (b - a + 1),
          y: pad.top,
          height: base - pad.top,
        }),
      ),
      ticks(top).map((v) => [
        s("line", {
          class: v ? "grid" : "axis",
          x1: pad.left,
          x2: width - pad.right,
          y1: y(v),
          y2: y(v),
        }),
        s(
          "text",
          { x: pad.left - 8, y: y(v) + 4, "text-anchor": "end" },
          format(v),
        ),
      ]),
      timeTicks(times, zone, step, x, inner).map(([at, label]) =>
        s("text", { x: at, y: height - 6, "text-anchor": "middle" }, label),
      ),
      gaps.map(([a, b]) =>
        s("rect", {
          x: x(a) - slot / 2,
          width: slot * (b - a + 1),
          y: pad.top,
          height: base - pad.top,
          fill: `url(#${id})`,
        }),
      ),
      refs
        .filter((ref) => ref.value <= top)
        .map((ref) => [
          s("line", {
            class: "ref",
            x1: pad.left,
            x2: width - pad.right,
            y1: y(ref.value),
            y2: y(ref.value),
          }),
        ]),
      series.map((one) => {
        const parts = [];
        let path = "";
        one.values.forEach((v, i) => {
          if (!known(v)) return;
          const alone = !known(one.values[i - 1]) && !known(one.values[i + 1]);
          if (alone)
            parts.push(
              s("circle", {
                class: `dot ${one.cls}`,
                cx: x(i),
                cy: y(v),
                r: 3.5,
              }),
            );
          else
            path += `${known(one.values[i - 1]) ? "L" : "M"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`;
        });
        return [
          path
            ? s("path", {
                class: `line ${one.cls} ${one.dash ? "line-dash" : ""}`,
                d: path,
              })
            : null,
          parts,
        ];
      }),
      refs
        .filter((ref) => ref.value <= top)
        .map((ref) =>
          s(
            "text",
            {
              class: "ref-text",
              x: width - pad.right,
              y: y(ref.value) - 5,
              "text-anchor": "end",
            },
            ref.label,
          ),
        ),
      s("g", { class: "over" }),
      any
        ? null
        : s(
            "text",
            {
              class: "ref-text",
              x: pad.left + inner / 2,
              y: height / 2,
              "text-anchor": "middle",
            },
            "Nothing was read in this period",
          ),
    );
  };
  onWidth(plot, draw);
  explore(
    svg,
    plot,
    () => times.length,
    (event) =>
      Math.max(
        0,
        Math.min(
          times.length - 1,
          Math.floor((event.offsetX - pad.left) / geometry.slot),
        ),
      ),
    (i) => {
      const { x, y } = geometry;
      fill(
        svg.querySelector(".over"),
        s("line", {
          class: "cross",
          x1: x(i),
          x2: x(i),
          y1: pad.top,
          y2: height - pad.bottom,
        }),
        series.map((one) =>
          known(one.values[i])
            ? s("circle", {
                class: `dot ${one.cls}`,
                cx: x(i),
                cy: y(one.values[i]),
                r: 4.5,
              })
            : null,
        ),
      );
      return {
        x: x(i),
        y: 4,
        content: tipTable(
          when(times[i], step, zone),
          series.map((one) => [
            one.cls,
            one.name,
            known(one.values[i]) ? format(one.values[i]) : absent(missed, i),
          ]),
        ),
      };
    },
    () => fill(svg.querySelector(".over") || h("i")),
  );
  const items =
    series.length > 1 || gaps.length
      ? series.map((one) => [one.cls, one.name, one.dash ? "dash" : ""])
      : [];
  if (gaps.length) items.push(["", "Not read", "hatch"]);
  return frame({
    title,
    note,
    items: items.length ? items : null,
    body: plot,
    tableView: () =>
      table(
        title,
        [
          {
            key: "t",
            label: "Time",
            cell: (i) => exactTime(times[i], zone).slice(0, -3),
            cls: "nowrap",
          },
          ...series.map((one, n) => ({
            key: n,
            label: one.name,
            num: true,
            cell: (i) =>
              known(one.values[i]) ? format(one.values[i]) : absent(missed, i),
          })),
        ],
        times.map((_, i) => i),
        { stack: false },
      ),
  });
}

const hatch = (id) =>
  s(
    "pattern",
    {
      id,
      width: 6,
      height: 6,
      patternUnits: "userSpaceOnUse",
      patternTransform: "rotate(45)",
    },
    s("line", { class: "hatch-line", x1: 0, y1: 0, x2: 0, y2: 6 }),
  );

/** The points that touch a shift change, as index ranges. Only useful up to an hour a point. */
function shiftBands(times, step, zone, windows) {
  if (step > 3600 || times.length > 24 * 8) return [];
  const spans = windows.map((text) =>
    text
      .split("-")
      .map((t) => Number(t.slice(0, 2)) * 60 + Number(t.slice(3, 5))),
  );
  const found = [];
  times.forEach((t, i) => {
    const p = localParts(t, zone);
    const from = p.hour * 60 + p.minute;
    const until = from + step / 60;
    const inside = spans.some(([a, b]) =>
      a <= b ? from < b && until > a : from < b || until > a,
    );
    if (!inside) return;
    if (found.length && found.at(-1)[1] === i - 1) found.at(-1)[1] = i;
    else found.push([i, i]);
  });
  return found;
}

/** Counts stacked by kind over time. Neighbouring hours are added together so that bars stay readable. */
export function columnChart({
  title,
  note,
  times,
  step,
  zone,
  series,
  height = 180,
  unit = "readings",
  missed,
}) {
  const svg = s("svg", {
    height,
    role: "img",
    "aria-label": `${title}. Use the arrow keys to read each bar, or open the table.`,
  });
  const plot = h("div", { class: "plot" }, svg);
  const pad = { top: 10, right: 10, bottom: 24, left: 52 };
  const id = newId("hatch");
  const gaps = missed ? holes(series, missed, Boolean) : [];
  let bins = [];
  let geometry = null;
  const gapAt = (i) => gaps.some(([a, b]) => i >= a && i <= b);
  onWidth(plot, (width) => {
    const inner = width - pad.left - pad.right;
    const size = Math.max(1, Math.ceil(times.length / (inner / 7)));
    bins = [];
    for (let i = 0; i < times.length; i += size) {
      bins.push({
        from: i,
        sums: series.map((one) =>
          one.values.slice(i, i + size).reduce((a, b) => a + (b || 0), 0),
        ),
      });
    }
    const highest = bins.reduce(
      (a, bin) =>
        Math.max(
          a,
          bin.sums.reduce((x, y) => x + y, 0),
        ),
      0,
    );
    const top = niceTop(Math.max(4, highest), true);
    const slot = inner / bins.length;
    const y = (v) => pad.top + (height - pad.top - pad.bottom) * (1 - v / top);
    const thick = Math.min(24, Math.max(2, slot - 2));
    const x = (i) => pad.left + slot * (i + 0.5);
    geometry = { x, y, slot, thick };
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    fill(
      svg,
      s("defs", null, hatch(id)),
      gaps.map(([a, b]) =>
        s("rect", {
          x: pad.left + (inner / times.length) * a,
          width: (inner / times.length) * (b - a + 1),
          y: pad.top,
          height: y(0) - pad.top,
          fill: `url(#${id})`,
        }),
      ),
      ticks(top, true).map((v) => [
        s("line", {
          class: v ? "grid" : "axis",
          x1: pad.left,
          x2: width - pad.right,
          y1: y(v),
          y2: y(v),
        }),
        s(
          "text",
          { x: pad.left - 8, y: y(v) + 4, "text-anchor": "end" },
          number(v),
        ),
      ]),
      timeTicks(
        times,
        zone,
        step,
        (i) => pad.left + (inner / times.length) * (i + 0.5),
        inner,
      ).map(([at, label]) =>
        s("text", { x: at, y: height - 6, "text-anchor": "middle" }, label),
      ),
      bins.map((bin, i) => {
        let sum = 0;
        return bin.sums.map((value, n) => {
          if (!value) return null;
          const low = y(sum);
          sum += value;
          const gap = sum > value ? 1.5 : 0;
          return s("rect", {
            class: `bar ${series[n].cls}`,
            x: x(i) - thick / 2,
            width: thick,
            y: y(sum),
            height: Math.max(1, low - y(sum) - gap),
            rx: Math.min(2, thick / 4),
          });
        });
      }),
      s("g", { class: "over" }),
      highest || gaps.length
        ? null
        : s(
            "text",
            { x: pad.left + inner / 2, y: height / 2, "text-anchor": "middle" },
            "None in this period",
          ),
    );
  });
  explore(
    svg,
    plot,
    () => bins.length,
    (event) =>
      Math.max(
        0,
        Math.min(
          bins.length - 1,
          Math.floor((event.offsetX - pad.left) / geometry.slot),
        ),
      ),
    (i) => {
      const { x } = geometry;
      fill(
        svg.querySelector(".over"),
        s("line", {
          class: "cross",
          x1: x(i),
          x2: x(i),
          y1: pad.top,
          y2: height - pad.bottom,
        }),
      );
      return {
        x: x(i),
        y: 4,
        content: tipTable(
          `From ${when(times[bins[i].from], step, zone)}`,
          series.map((one, n) => [
            one.cls,
            one.name,
            !bins[i].sums[n] && gapAt(bins[i].from)
              ? "Not read"
              : number(bins[i].sums[n]),
          ]),
        ),
      };
    },
    () => fill(svg.querySelector(".over") || h("i")),
  );
  return frame({
    title,
    note,
    items:
      series.length > 1 || gaps.length
        ? [
            ...series.map((one) => [one.cls, one.name, "box"]),
            ...(gaps.length ? [["", "Not read", "hatch"]] : []),
          ]
        : null,
    body: plot,
    tableView: () =>
      table(
        title,
        [
          {
            key: "t",
            label: "Time",
            cell: (i) => exactTime(times[i], zone).slice(0, -3),
            cls: "nowrap",
          },
          ...series.map((one, n) => ({
            key: n,
            label: `${one.name} (${unit})`,
            num: true,
            cell: (i) =>
              !one.values[i] && gapAt(i) ? "Not read" : number(one.values[i]),
          })),
        ],
        times.map((_, i) => i),
        { stack: false },
      ),
  });
}

/**
 * One bar per row. rows: [{name, value, cls?, more: [[label, text]]}]; a null value is hatched.
 * columns name the figures in `more` for the table view.
 */
export function barChart({
  title,
  note,
  rows,
  format,
  ref,
  cls = "c1",
  nameLabel = "Name",
  valueLabel = "Value",
  empty = "Nothing was read in this period.",
}) {
  if (!rows.length)
    return frame({ title, note, body: h("p", { class: "empty" }, empty) });
  const top =
    rows.reduce((a, row) => Math.max(a, row.value || 0), 0) * 1.02 || 1;
  const showRef = ref && ref.value <= top;
  const list = h(
    "div",
    {
      class: "bars",
      role: "img",
      "aria-label": `${title}. Use the arrow keys to read each bar, or open the table.`,
    },
    rows.map((row) => {
      const track = h("div", { class: "bars-track" });
      const bar = h("div", {
        class: known(row.value) ? `bars-fill ${row.cls || cls}` : "bars-none",
      });
      if (known(row.value)) bar.style.width = `${(row.value / top) * 100}%`;
      add(track, bar);
      if (showRef) {
        const line = h("div", { class: "bars-ref" });
        line.style.left = `${(ref.value / top) * 100}%`;
        add(track, line);
      }
      return h(
        "div",
        { class: "bars-row" },
        h("span", { class: "bars-name", title: row.name }, row.name),
        track,
        h(
          "span",
          { class: "num" },
          known(row.value) ? format(row.value) : MISSING,
        ),
      );
    }),
  );
  const plot = h("div", { class: "plot" }, list);
  const items = [...list.children];
  explore(
    list,
    plot,
    () => rows.length,
    (event) =>
      items.findIndex(
        (item) => event.clientY < item.getBoundingClientRect().bottom,
      ),
    (i) => {
      items.forEach((item, n) => item.classList.toggle("is-on", n === i));
      const row = rows[i];
      const track = items[i].querySelector(".bars-track");
      return {
        x: track.offsetLeft + track.offsetWidth * 0.4,
        y: items[i].offsetTop + items[i].offsetHeight,
        content: tipTable(row.name, [
          ["", valueLabel, known(row.value) ? format(row.value) : MISSING],
          ...(row.more || []).map(([a, b]) => ["", a, b]),
        ]),
      };
    },
    () => items.forEach((item) => item.classList.remove("is-on")),
  );
  return frame({
    title,
    note,
    items: showRef ? [["c0", ref.label, "dash"]] : null,
    body: plot,
    tableView: () =>
      table(
        title,
        [
          { key: "name", label: nameLabel },
          {
            key: "value",
            label: valueLabel,
            num: true,
            cell: (row) => (known(row.value) ? format(row.value) : MISSING),
          },
          ...(rows[0].more || []).map(([label], n) => ({
            key: n,
            label,
            num: true,
            cell: (row) => row.more[n][1],
          })),
        ],
        rows,
        { stack: false },
      ),
  });
}

/** Round trip against network time for single readings, coloured by cause. */
export function scatterChart({ title, note, points, names, limits, format }) {
  if (!points.length)
    return frame({
      title,
      body: h("p", { class: "empty" }, note || "No readings in this period."),
    });
  const height = 300;
  const svg = s("svg", {
    height,
    role: "img",
    "aria-label": `${title}. Use the arrow keys to read each point, or open the table.`,
  });
  const plot = h("div", { class: "plot" }, svg);
  const pad = { top: 14, right: 14, bottom: 42, left: 58 };
  const sorted = [...points].sort((a, b) => a.network - b.network);
  // One very slow session must not flatten all the others: the scale ends at the 98th percentile.
  const cut = (pick, least) => {
    const list = sorted.map(pick).sort((a, b) => a - b);
    return niceTop(Math.max(least, list[Math.floor((list.length - 1) * 0.98)]));
  };
  const topX = cut((p) => p.network, limits.network * 1.3);
  const topY = cut((p) => p.rtt, limits.rtt * 1.3);
  const inside = sorted.filter((p) => p.network <= topX && p.rtt <= topY);
  const outside = sorted.length - inside.length;
  let place = [];
  onWidth(plot, (width) => {
    const x = (v) => pad.left + ((width - pad.left - pad.right) * v) / topX;
    const y = (v) => pad.top + (height - pad.top - pad.bottom) * (1 - v / topY);
    place = inside.map((p) => [x(p.network), y(p.rtt)]);
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    fill(
      svg,
      ticks(topY).map((v) => [
        s("line", {
          class: v ? "grid" : "axis",
          x1: pad.left,
          x2: width - pad.right,
          y1: y(v),
          y2: y(v),
        }),
        s(
          "text",
          { x: pad.left - 8, y: y(v) + 4, "text-anchor": "end" },
          format(v),
        ),
      ]),
      ticks(topX).map((v) =>
        s(
          "text",
          { x: x(v), y: height - 24, "text-anchor": "middle" },
          format(v),
        ),
      ),
      s(
        "text",
        { x: width - pad.right, y: height - 6, "text-anchor": "end" },
        "Network round trip",
      ),
      s("line", {
        class: "ref",
        x1: pad.left,
        x2: width - pad.right,
        y1: y(limits.rtt),
        y2: y(limits.rtt),
      }),
      s(
        "text",
        {
          class: "ref-text",
          x: width - pad.right,
          y: y(limits.rtt) - 5,
          "text-anchor": "end",
        },
        `Slow from ${format(limits.rtt)}`,
      ),
      s("line", {
        class: "ref",
        x1: x(limits.network),
        x2: x(limits.network),
        y1: pad.top,
        y2: y(0),
      }),
      s(
        "text",
        { class: "ref-text", x: x(limits.network) + 5, y: pad.top + 8 },
        `Slow network from ${format(limits.network)}`,
      ),
      inside.map((p, i) =>
        s("circle", {
          class: `spot ${names[p.cause]?.cls || "c-rest"}`,
          cx: place[i][0],
          cy: place[i][1],
          r: 4,
        }),
      ),
      s("g", { class: "over" }),
    );
  });
  explore(
    svg,
    plot,
    () => inside.length,
    (event) => {
      let best = -1;
      let near = 900;
      place.forEach(([px, py], i) => {
        const d = (px - event.offsetX) ** 2 + (py - event.offsetY) ** 2;
        if (d < near) [near, best] = [d, i];
      });
      return best;
    },
    (i) => {
      const p = inside[i];
      const cls = names[p.cause]?.cls || "c-rest";
      fill(
        svg.querySelector(".over"),
        s("circle", {
          class: `dot ${cls}`,
          cx: place[i][0],
          cy: place[i][1],
          r: 7,
        }),
      );
      return {
        x: place[i][0],
        y: place[i][1] - 30,
        content: tipTable(names[p.cause]?.label || "Not slow", [
          ["", "Session round trip", format(p.rtt)],
          ["", "Network round trip", format(p.network)],
        ]),
      };
    },
    () => fill(svg.querySelector(".over") || h("i")),
  );
  const seen = new Set(points.map((p) => p.cause));
  return frame({
    title,
    note: outside ? `${outside} beyond the edge, in the table` : note,
    items: [
      ...(seen.has("ok") ? [["c-rest", "Not slow", "box"]] : []),
      ...Object.entries(names)
        .filter(([cause]) => seen.has(cause))
        .map(([, one]) => [one.cls, one.label, "box"]),
    ],
    body: plot,
    tableView: () =>
      table(
        title,
        [
          {
            key: "cause",
            label: "Cause",
            cell: (p) => names[p.cause]?.label || "Not slow",
          },
          {
            key: "rtt",
            label: "Session round trip",
            num: true,
            cell: (p) => format(p.rtt),
          },
          {
            key: "network",
            label: "Network round trip",
            num: true,
            cell: (p) => format(p.network),
          },
        ],
        [...points].sort((a, b) => b.rtt - a.rtt),
        { stack: false },
      ),
  });
}

/** Seven days by 24 hours in the site's own time, so shift changes line up from day to day. */
export function weekGrid({
  title,
  note,
  times,
  values,
  zone,
  limit,
  format,
  shifts = [],
  missed,
}) {
  const cells = new Map();
  const days = [];
  times.forEach((t, i) => {
    const p = localParts(t, zone);
    if (days.at(-1)?.id !== p.day) days.push({ id: p.day, at: t });
    // When the clocks go back an hour comes twice: keep the slower one.
    const before = cells.get(`${p.day} ${p.hour}`);
    if (!before || !known(before.value) || values[i] > before.value)
      cells.set(`${p.day} ${p.hour}`, {
        at: t,
        value: values[i],
        none: absent(missed, i),
      });
  });
  const edges = [limit / 2, limit, limit * 1.5, limit * 2];
  const heat = (v) => `heat-${edges.filter((edge) => v >= edge).length + 1}`;
  const flat = [];
  const grid = h("div", {
    class: "week",
    role: "img",
    "aria-label": `${title}. Use the arrow keys to read each hour, or open the table.`,
  });
  if (shifts.length)
    add(
      grid,
      h("span", { class: "week-day" }, "Shift change"),
      shiftRow(shifts),
    );
  for (const { id, at } of days) {
    add(
      grid,
      h("span", { class: "week-day" }, weekday(at, zone)),
      h(
        "div",
        { class: "week-hours" },
        Array.from({ length: 24 }, (_, hour) => {
          const cell = cells.get(`${id} ${hour}`);
          if (!cell) return h("div", { class: "week-cell is-off" });
          const node = h("div", {
            class: `week-cell ${known(cell.value) ? heat(cell.value) : cell.none === "Not read" ? "is-none" : "is-empty"}`,
          });
          node.dataset.i = flat.length;
          flat.push({ ...cell, node });
          return node;
        }),
      ),
    );
  }
  add(
    grid,
    h("span"),
    h(
      "div",
      { class: "week-hours", "aria-hidden": "true" },
      Array.from({ length: 24 }, (_, hour) =>
        h(
          "span",
          { class: "week-hour" },
          hour % 6 ? "" : String(hour).padStart(2, "0"),
        ),
      ),
    ),
  );
  const plot = h("div", { class: "plot" }, grid);
  let last = null;
  explore(
    grid,
    plot,
    () => flat.length,
    (event) => Number(event.target.dataset?.i ?? -1),
    (i) => {
      last?.classList.remove("is-on");
      last = flat[i].node;
      last.classList.add("is-on");
      return {
        x: last.offsetLeft + last.offsetWidth / 2,
        y: last.offsetTop + last.offsetHeight + 6,
        content: tipTable(shortTime(flat[i].at, zone), [
          [
            "",
            "Slowest 5% from",
            known(flat[i].value) ? format(flat[i].value) : flat[i].none,
          ],
        ]),
      };
    },
    () => last?.classList.remove("is-on"),
  );
  const names = [
    `Under ${format(edges[0])}`,
    `Under ${format(edges[1])}`,
    `Slow, from ${format(edges[1])}`,
    `From ${format(edges[2])}`,
    `From ${format(edges[3])}`,
  ];
  return frame({
    title,
    note,
    items: [
      ...names.map((name, i) => [`heat-${i + 1}`, name, "box"]),
      ...[
        ["", "Not read", "hatch"],
        ["", "No readings", "empty"],
      ].filter(([, name]) =>
        flat.some((cell) => !known(cell.value) && cell.none === name),
      ),
    ],
    body: plot,
    tableView: () =>
      table(
        title,
        [
          {
            key: "at",
            label: "Hour",
            cell: (row) => shortTime(row.at, zone),
            cls: "nowrap",
          },
          {
            key: "value",
            label: "Slowest 5% from",
            num: true,
            cell: (row) => (known(row.value) ? format(row.value) : row.none),
          },
        ],
        flat,
        { stack: false },
      ),
  });
}

function shiftRow(windows) {
  const row = h("div", { class: "week-hours", "aria-hidden": "true" });
  const hours = new Set();
  for (const text of windows) {
    const [from, to] = text
      .split("-")
      .map((t) => Number(t.slice(0, 2)) + Number(t.slice(3, 5)) / 60);
    for (let i = Math.floor(from); from <= to ? i < to : i < to + 24; i++)
      hours.add(i % 24);
  }
  for (const hour of [...hours].sort((a, b) => a - b)) {
    if (hours.has(hour - 1)) continue;
    let end = hour + 1;
    while (hours.has(end)) end += 1;
    const mark = h("div", { class: "week-shift" });
    mark.style.gridColumn = `${hour + 1} / ${end + 1}`;
    add(row, mark);
  }
  return row;
}

/** Which part of a period was read, on one line. */
export function gapBar(start, end, gaps, label) {
  const bar = h("div", { class: "gaps", role: "img", "aria-label": label });
  const from = new Date(start);
  const span = new Date(end) - from;
  for (const gap of gaps) {
    const left = Math.max(0, (new Date(gap.start) - from) / span);
    const right = Math.min(1, (new Date(gap.end) - from) / span);
    const part = h("div", { class: "gaps-none" });
    part.style.left = `${left * 100}%`;
    part.style.width = `${Math.max(0, right - left) * 100}%`;
    add(bar, part);
  }
  return bar;
}
