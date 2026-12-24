// Trends: how fast the service was in a period, and the most likely reason when it was slow.

import { download, get, query } from "../api.js";
import {
  barChart,
  columnChart,
  gapBar,
  lineChart,
  missedPoints,
  scatterChart,
  weekGrid,
} from "../charts.js";
import {
  badge,
  busy,
  button,
  check,
  details,
  dialog,
  field,
  fill,
  focusFirstError,
  h,
  input,
  notice,
  select,
  showError,
  table,
} from "../dom.js";
import { AREAS, dateErrors } from "../findings.js";
import {
  dateTime,
  localParts,
  ms,
  number,
  percent,
  plural,
  seconds,
} from "../format.js";
import { link } from "../main.js";
import { pickSite, sampleMark, siteField, sites } from "../state.js";
import { findingBadge } from "./overview.js";

const PERIODS = [
  ["1", "Last 24 hours"],
  ["7", "Last 7 days"],
  ["30", "Last 30 days"],
  ["90", "Last 90 days"],
  ["365", "Last 12 months"],
  ["own", "Choose dates"],
];
const CAUSES = {
  network: { label: "Network", cls: "c1" },
  host: { label: "Host", cls: "c2" },
  mixed: { label: "Both", cls: "c3" },
  unknown: { label: "Not known", cls: "c0" },
};
const SOURCES = {
  latency: "Network readings",
  logons: "Logons",
  failures: "Failed connections",
  hosts: "Host counters",
  probes: "Probes",
};
const DIRECTION = {
  rising: "Getting slower",
  falling: "Getting faster",
  steady: "Steady",
  unknown: "Change not known",
};
const HOST_LABELS = {
  disk_read_ms: ["Disk read time", ms],
  disk_write_ms: ["Disk write time", ms],
  disk_queue: ["Disk queue length", (v) => number(v, 1)],
  cpu_percent: ["Processor in use", (v) => percent(v)],
  memory_percent: ["Memory in use", (v) => percent(v)],
  security_cpu: ["Security agent processor", (v) => percent(v, 1)],
  security_memory_mb: ["Security agent memory", (v) => `${number(v)} MB`],
  imprivata_cpu: ["Imprivata processor", (v) => percent(v, 1)],
  imprivata_memory_mb: ["Imprivata memory", (v) => `${number(v)} MB`],
  browser_count: ["Browser processes", (v) => number(v)],
  browser_cpu: ["Browser processor", (v) => percent(v, 1)],
  browser_memory_mb: ["Browser memory", (v) => `${number(v)} MB`],
  epic_count: ["Epic processes", (v) => number(v)],
  epic_cpu: ["Epic processor", (v) => percent(v, 1)],
  epic_memory_mb: ["Epic memory", (v) => `${number(v)} MB`],
};
const hostLabel = (name) =>
  HOST_LABELS[name] || [name.replaceAll("_", " "), (v) => number(v, 1)];

/** The moment a local day starts in the site's own time zone. */
export function dayStart(date, zone, plusDays = 0) {
  const wanted = Date.parse(`${date}T00:00:00Z`) + plusDays * 86400000;
  if (Number.isNaN(wanted)) return null;
  let at = wanted;
  for (let i = 0; i < 3; i++) {
    const p = localParts(at, zone);
    at +=
      wanted -
      (Date.parse(`${p.day}T00:00:00Z`) + (p.hour * 60 + p.minute) * 60000);
  }
  return new Date(at);
}

export async function render(ctx) {
  const list = await sites(ctx.signal);
  if (!list.length) {
    fill(
      ctx.root,
      h(
        "p",
        { class: "lead" },
        "Trends are collected per site. Add a site first, or use sample data.",
      ),
      h(
        "div",
        null,
        h(
          "a",
          { class: "btn btn-main", href: link("sites", "new") },
          "Add a site",
        ),
      ),
    );
    return;
  }
  const site = pickSite(list, ctx.params.site);
  const zone = site.config.timezone;
  const chosen = {
    period: PERIODS.some(([id]) => id === ctx.params.period)
      ? ctx.params.period
      : "7",
    from: ctx.params.from || "",
    to: ctx.params.to || "",
    compare: ctx.params.compare === "1",
  };
  const place = h("div", { class: "stack-l" });
  const status = h("p", { class: "hidden", role: "status" });
  let asking = null;
  let found = null;

  const range = () => {
    if (chosen.period !== "own") {
      const end = new Date();
      return { start: new Date(end - Number(chosen.period) * 86400000), end };
    }
    return {
      start: dayStart(chosen.from, zone),
      end: dayStart(chosen.to, zone, 1),
    };
  };
  const wanted = () => {
    const { start, end } = range();
    return {
      site_id: site.id,
      start: start.toISOString(),
      end: end.toISOString(),
      compare: chosen.compare,
    };
  };
  /** Marks the days that are wrong and says whether the period can be used. An empty day is marked when asked. */
  const usable = (markEmpty) => {
    if (chosen.period !== "own") return true;
    const errors = dateErrors(chosen.from, chosen.to);
    from.error(markEmpty ? errors[0] : "");
    to.error(markEmpty || chosen.to ? errors[1] : "");
    return !errors.some(Boolean);
  };
  const load = async () => {
    ctx.setParams({
      site: site.id,
      period: chosen.period,
      from: chosen.period === "own" ? chosen.from : "",
      to: chosen.period === "own" ? chosen.to : "",
      compare: chosen.compare ? "1" : "",
    });
    own.hidden = chosen.period !== "own";
    asking?.abort();
    if (!usable()) {
      // The figures of the period before would look like those of the days in the fields.
      found = null;
      status.textContent = "";
      place.classList.remove("is-stale");
      fill(
        place,
        h(
          "p",
          { class: "lead" },
          "Choose the first and the last day to see trends.",
        ),
      );
      return;
    }
    const mine = new AbortController();
    asking = mine;
    ctx.signal.addEventListener("abort", () => mine.abort());
    if (found) place.classList.add("is-stale");
    else fill(place, h("p", { class: "loading" }, "Loading"));
    status.textContent = "Loading trends";
    try {
      found = await get(`/api/trends${query(wanted())}`, mine.signal);
      draw(place, found, site);
      status.textContent = "Trends are ready";
    } catch (err) {
      if (err.name === "AbortError") return;
      found = null;
      status.textContent = "";
      showError(place, err, load);
    }
    place.classList.remove("is-stale");
  };

  const from = field(
    "First day",
    input({
      type: "date",
      value: chosen.from,
      onchange: (event) => ((chosen.from = event.target.value), load()),
    }),
  );
  const to = field(
    "Last day",
    input({
      type: "date",
      value: chosen.to,
      onchange: (event) => ((chosen.to = event.target.value), load()),
    }),
  );
  const own = h("div", { class: "filters", hidden: true }, from, to);
  const before = check("Compare with the period before", {
    checked: chosen.compare,
    onchange: (event) => ((chosen.compare = event.target.checked), load()),
  });
  fill(
    ctx.tools,
    button(
      "Download report",
      () => (usable(true) ? reportDialog(wanted) : focusFirstError(own)),
      { class: "btn btn-main" },
    ),
  );
  fill(
    ctx.root,
    h(
      "div",
      { class: "filters" },
      siteField(list, site, (id) =>
        ctx.go("trends", null, {
          ...chosen,
          site: id,
          compare: chosen.compare ? "1" : "",
        }),
      ),
      field(
        "Period",
        select(PERIODS, chosen.period, {
          onchange: (event) => {
            chosen.period = event.target.value;
            load();
          },
        }),
      ),
      own,
      before,
      sampleMark(site.kind),
    ),
    status,
    place,
  );
  await load();
}

function figure(name, value, note) {
  return h(
    "div",
    { class: "figure" },
    h("dt", null, name),
    h("dd", null, value, note ? h("small", null, note) : null),
  );
}

function change(value) {
  if (value === null || value === undefined)
    return "Change from the period before is not known";
  if (Math.abs(value) < 1) return "Same as the period before";
  return `${percent(Math.abs(value))} ${value > 0 ? "slower" : "faster"} than the period before`;
}

function draw(place, t, site) {
  const { network, logons, hosts, coverage, comparison, limits } = t;
  const zone = t.timezone;
  const common = { times: t.times, step: t.step_seconds, zone };
  const missed = (source) =>
    missedPoints(t.times, t.step_seconds, coverage.sources[source].gaps);
  const shifts = t.detail === "daily" ? [] : site.config.shift_windows;
  const hourly = t.detail === "hourly" && t.times.length <= 24 * 31;
  const any =
    network.count ||
    logons.count ||
    Object.keys(hosts.metrics).length ||
    t.probes.length ||
    t.failures.count ||
    network.machine_average.count;

  const findings = ["network", "logons", "hosts"].map((area) => {
    const finding = t.findings[area];
    return h(
      "div",
      { class: "stack-s" },
      h("h3", null, AREAS[area]),
      h("div", null, findingBadge(finding, area)),
      h("p", null, finding.text),
      finding.reason ? h("p", { class: "quiet" }, finding.reason) : null,
    );
  });
  const summary = h(
    "section",
    { class: "panel stack-m" },
    h("h2", { class: "today" }, t.verdict.text),
    coverage.enough
      ? null
      : notice(
          "unknown",
          h(
            "p",
            null,
            `Only ${percent(coverage.percent)} of this period was read. At least ${percent(coverage.minimum)} is needed for a sure answer.`,
          ),
        ),
    h("div", { class: "charts" }, findings),
    h(
      "p",
      { class: "quiet" },
      h(
        "a",
        { href: link("guidance", "verdicts") },
        "How to read these findings",
      ),
    ),
  );
  if (!any) {
    fill(
      place,
      summary,
      h(
        "section",
        { class: "panel stack-m" },
        h("h2", null, "Nothing was read in this period"),
        h(
          "p",
          null,
          "Readings are collected by a schedule while the app is running.",
        ),
        h(
          "div",
          null,
          h(
            "a",
            { class: "btn btn-main", href: link("schedules") },
            "Set up a schedule",
          ),
        ),
      ),
      coveragePart(t),
    );
    return;
  }

  const old = comparison
    ? (series, label = "Period before") => [
        { name: label, values: series, cls: "c-before", dash: true },
      ]
    : () => [];
  const slowRef = {
    value: limits.rtt_slow_ms,
    label: `Slow from ${ms(limits.rtt_slow_ms)}`,
  };
  const logonRef = {
    value: limits.logon_slow_seconds * 1000,
    label: `Slow from ${number(limits.logon_slow_seconds)} s`,
  };

  const networkPart = h(
    "section",
    { class: "panel stack-m" },
    h("h2", null, AREAS.network),
    h(
      "dl",
      { class: "figures" },
      figure(
        "Typical session round trip",
        ms(network.p50),
        comparison ? `Was ${ms(comparison.network.p50)}` : "Half were faster",
      ),
      figure(
        "Slowest 5% from",
        ms(network.p95),
        comparison
          ? change(comparison.change.rtt_p95)
          : DIRECTION[network.direction],
      ),
      figure(
        "Slow readings",
        percent(network.slow_percent, 1),
        `${number(network.slow)} of ${number(network.count)}`,
      ),
      figure(
        "Network part, typical",
        ms(network.latency.p50),
        `Slowest 5% from ${ms(network.latency.p95)}`,
      ),
    ),
    h(
      "p",
      { class: "quiet" },
      "The session round trip is the time from a key press to the change on screen. The network part is the time on the wire. The rest is time on the host.",
    ),
    h(
      "div",
      { class: "charts" },
      lineChart({
        title: "Session round trip",
        ...common,
        missed: missed("latency"),
        shifts,
        format: ms,
        refs: [slowRef],
        series: [
          {
            name: "Slowest 5% from",
            values: network.series.rtt_p95,
            cls: "c1",
          },
          { name: "Typical", values: network.series.rtt_p50, cls: "c2" },
          ...(comparison
            ? old(
                comparison.network.series.rtt_p95,
                "Slowest 5%, period before",
              )
            : []),
        ],
      }),
      lineChart({
        title: "Network round trip",
        ...common,
        missed: missed("latency"),
        shifts,
        format: ms,
        refs: [
          {
            value: limits.network_slow_ms,
            label: `Slow network from ${ms(limits.network_slow_ms)}`,
          },
        ],
        series: [
          {
            name: "Slowest 5% from",
            values: network.series.network_p95,
            cls: "c1",
          },
          { name: "Typical", values: network.series.network_p50, cls: "c2" },
        ],
      }),
      hourly
        ? weekGrid({
            title: "Slowest 5% of round trips, by hour",
            note: `Times are in ${zone.replaceAll("_", " ")}.`,
            times: t.times,
            values: network.series.rtt_p95,
            zone,
            limit: limits.rtt_slow_ms,
            missed: missed("latency"),
            format: ms,
            shifts,
          })
        : null,
      columnChart({
        title: "Slow readings by likely cause",
        ...common,
        missed: missed("latency"),
        series: Object.entries(CAUSES).map(([id, cause]) => ({
          name: cause.label,
          values: network.series.causes[id],
          cls: cause.cls,
        })),
      }),
      scatterChart({
        title: "Each session: network against total",
        note: network.scatter_note,
        points: network.scatter,
        names: CAUSES,
        limits: { rtt: limits.rtt_slow_ms, network: limits.network_slow_ms },
        format: ms,
      }),
      network.machine_average.count
        ? lineChart({
            title: "Machine average",
            note: "Hourly averages from Citrix, from before this app began to collect. They hide the slowest sessions and are in no other figure.",
            ...common,
            format: ms,
            series: [
              {
                name: "Machine average",
                values: network.machine_average.series,
                cls: "c1",
              },
            ],
          })
        : null,
    ),
  );

  const phases = logons.phases.map((phase) => ({
    name: phase.title,
    value: phase.count ? phase.p95 : null,
    more: [
      ["Typical", phase.count ? seconds(phase.p50) : "Not read"],
      ["Logons", number(phase.count)],
    ],
  }));
  const windows = t.shift_windows.map((one) => ({
    name: one.window,
    value: one.p95,
    more: [
      ["Typical", seconds(one.p50)],
      ["Logons", number(one.count)],
      ["Slow", number(one.slow)],
    ],
  }));
  const logonPart = h(
    "section",
    { class: "panel stack-m" },
    h("h2", null, "Logons"),
    h(
      "dl",
      { class: "figures" },
      figure(
        "Typical logon",
        seconds(logons.p50),
        comparison
          ? `Was ${seconds(comparison.logons.p50)}`
          : "Half were faster",
      ),
      figure(
        "Slowest 5% from",
        seconds(logons.p95),
        comparison
          ? change(comparison.change.logon_p95)
          : DIRECTION[logons.direction],
      ),
      figure(
        "Slow logons",
        percent(logons.slow_percent, 1),
        `${number(logons.slow)} of ${number(logons.count)}`,
      ),
      figure(
        "Slowest phase",
        t.slowest_phase?.title || "Not known",
        t.slowest_phase
          ? `Slowest 5% from ${seconds(t.slowest_phase.p95)}`
          : null,
      ),
    ),
    h(
      "div",
      { class: "charts" },
      lineChart({
        title: "Logon time",
        ...common,
        missed: missed("logons"),
        shifts,
        format: seconds,
        refs: [logonRef],
        series: [
          { name: "Slowest 5% from", values: logons.series.p95, cls: "c1" },
          { name: "Typical", values: logons.series.p50, cls: "c2" },
          ...(comparison
            ? old(comparison.logons.series.p95, "Slowest 5%, period before")
            : []),
        ],
      }),
      barChart({
        title: "Logon time by phase, slowest 5% from",
        note: "Phases can overlap, so they do not add up to the total.",
        rows: phases,
        format: seconds,
        nameLabel: "Phase",
        valueLabel: "Slowest 5% from",
      }),
      windows.length
        ? barChart({
            title: "Logon time at shift changes, slowest 5% from",
            rows: windows,
            format: seconds,
            ref: logonRef,
            nameLabel: "Time of day",
            valueLabel: "Slowest 5% from",
          })
        : null,
      columnChart({
        title: "Failed connections",
        ...common,
        missed: missed("failures"),
        unit: "failures",
        series: [{ name: "Failures", values: t.failures.series, cls: "c2" }],
      }),
      t.failures.by_reason.length
        ? barChart({
            title: "Failed connections by reason",
            rows: t.failures.by_reason.map((one) => ({
              name: one.reason,
              value: one.count,
            })),
            cls: "c2",
            format: number,
            nameLabel: "Reason",
            valueLabel: "Failures",
          })
        : null,
    ),
  );

  fill(
    place,
    summary,
    t.notes.length
      ? notice(
          "info",
          h(
            "ul",
            null,
            t.notes.map((text) => h("li", null, text)),
          ),
        )
      : null,
    networkPart,
    logonPart,
    hostPart(t, { ...common, missed: missed("hosts") }),
    probePart(t, { ...common, missed: missed("probes") }),
    placePart(t),
    coveragePart(t),
  );
}

function hostPart(t, common) {
  const names = Object.keys(t.hosts.metrics);
  const disk = {
    value: t.limits.disk_latency_ms,
    label: `Slow from ${ms(t.limits.disk_latency_ms)}`,
  };
  const main = names.filter((name) =>
    /^(disk_read_ms|disk_write_ms|disk_queue|cpu_percent|memory_percent)$/.test(
      name,
    ),
  );
  const chart = (name) => {
    const [title, format] = hostLabel(name);
    const { series } = t.hosts.metrics[name];
    return lineChart({
      title,
      ...common,
      format,
      refs: /^disk_(read|write)/.test(name) ? [disk] : [],
      series: [
        { name: "Highest 5% from", values: series.p95, cls: "c1" },
        { name: "Typical", values: series.p50, cls: "c2" },
      ],
    });
  };
  const rest = names.filter((name) => !main.includes(name));
  return h(
    "section",
    { class: "panel stack-m" },
    h("h2", null, "Hosts"),
    names.length
      ? [
          h("div", { class: "charts" }, main.map(chart)),
          h(
            "div",
            { class: "stack-s" },
            h("h3", null, "Each host, slowest disk first"),
            table(
              "Hosts",
              [
                { key: "host", label: "Host" },
                {
                  key: "disk_p95",
                  label: "Disk, slowest 5% from",
                  num: true,
                  cell: (row) => ms(row.disk_p95),
                },
                ...main
                  .filter(
                    (name) =>
                      !name.startsWith("disk_r") && !name.startsWith("disk_w"),
                  )
                  .map((name) => ({
                    key: name,
                    label: `${hostLabel(name)[0]}, highest 5% from`,
                    num: true,
                    cell: (row) =>
                      row.metrics[name]
                        ? hostLabel(name)[1](row.metrics[name].p95)
                        : "Not read",
                  })),
              ],
              t.hosts.by_host,
            ),
          ),
          rest.length
            ? details(
                "Programs on the hosts",
                h("div", { class: "charts" }, rest.map(chart)),
                { note: plural(rest.length, "chart") },
              )
            : null,
        ]
      : h(
          "p",
          { class: "quiet" },
          "No host counters were read. Enter sampled hosts on the site's page and turn on collection.",
        ),
  );
}

function probePart(t, common) {
  if (!t.probes.length)
    return h(
      "section",
      { class: "panel stack-s" },
      h("h2", null, "Probes"),
      h(
        "p",
        { class: "quiet" },
        "No probes ran. On the site's page, under Speed and network tests, enter addresses to connect to or to ping.",
      ),
    );
  const name = (one) => `${one.source} to ${one.target}`;
  return h(
    "section",
    { class: "panel stack-m" },
    h("h2", null, "Probes"),
    h(
      "p",
      { class: "quiet" },
      "How long it takes to open a connection or to get a ping back, without a user in between. A firewall may block ping, so lost pings alone do not prove a fault.",
    ),
    table(
      "Probes",
      [
        { key: "source", label: "From and to", cell: name },
        {
          key: "attempts",
          label: "Attempts",
          num: true,
          cell: (one) => number(one.attempts),
        },
        {
          key: "failure_percent",
          label: "Failed",
          num: true,
          cell: (one) => percent(one.failure_percent, 1),
        },
        { key: "p50", label: "Typical", num: true, cell: (one) => ms(one.p50) },
        {
          key: "p95",
          label: "Slowest 5% from",
          num: true,
          cell: (one) => ms(one.p95),
        },
      ],
      t.probes,
    ),
    details(
      "A chart for each probe",
      h(
        "div",
        { class: "charts" },
        t.probes.slice(0, 12).map((one) =>
          lineChart({
            title: name(one),
            ...common,
            format: ms,
            series: [
              { name: "Slowest 5% from", values: one.series.p95, cls: "c1" },
              { name: "Typical", values: one.series.p50, cls: "c2" },
            ],
          }),
        ),
      ),
      { note: t.probes.length > 12 ? "The first 12" : "" },
    ),
  );
}

function placePart(t) {
  const places = [
    ["by_subnet", "Client networks", "Network"],
    ["by_machine", "Machines", "Machine"],
    ["by_group", "Delivery groups", "Delivery group"],
  ];
  const ref = {
    value: t.limits.rtt_slow_ms,
    label: `Slow from ${ms(t.limits.rtt_slow_ms)}`,
  };
  return h(
    "section",
    { class: "panel stack-m" },
    h("h2", null, "Worst places"),
    h(
      "p",
      { class: "quiet" },
      "The ten slowest by session round trip. If one client network stands out, look at the network. If one machine stands out, look at the host.",
    ),
    h(
      "div",
      { class: "charts" },
      places.map(([key, title, label]) =>
        barChart({
          title: `${title}, slowest 5% from`,
          rows: t[key].map((one) => ({
            name: one.name,
            value: one.p95,
            more: [
              ["Typical", ms(one.p50)],
              ["Slow", percent(one.slow_percent, 1)],
              ["Readings", number(one.count)],
            ],
          })),
          format: ms,
          ref,
          nameLabel: label,
          valueLabel: "Slowest 5% from",
        }),
      ),
      t.by_user.length
        ? barChart({
            title: "Slowest logons by person, slowest 5% from",
            note: "People are shown as a code, never by name. The same person keeps the same code.",
            rows: t.by_user.map((one) => ({
              name: one.user,
              value: one.p95,
              more: [
                ["Typical", seconds(one.p50)],
                ["Logons", number(one.count)],
              ],
            })),
            format: seconds,
            nameLabel: "Person (code)",
            valueLabel: "Slowest 5% from",
          })
        : t.by_user_note
          ? h("p", { class: "quiet" }, t.by_user_note)
          : null,
    ),
  );
}

function coveragePart(t) {
  return h(
    "section",
    { class: "panel stack-m" },
    h("h2", null, "What was read, and what was not"),
    h(
      "p",
      { class: "quiet" },
      "Readings are taken only while the app is running. Hatched parts were not read, so nothing is known about them.",
    ),
    Object.entries(t.coverage.sources).map(([id, one]) =>
      h(
        "div",
        { class: "stack-s" },
        h("h3", null, SOURCES[id] || id),
        one.set_up
          ? [
              gapBar(
                t.start,
                t.end,
                one.gaps,
                `${SOURCES[id] || id}: ${percent(one.percent)} of the period was read`,
              ),
              h(
                "p",
                null,
                `${percent(one.percent)} read.`,
                one.failed
                  ? ` ${plural(one.failed, "collection")} failed.`
                  : "",
                one.last_error ? ` Last error: ${one.last_error}` : "",
              ),
              one.gaps.length
                ? details(
                    "Times that were not read",
                    h(
                      "ul",
                      null,
                      one.gaps
                        .slice(0, 50)
                        .map((gap) =>
                          h(
                            "li",
                            null,
                            `${dateTime(gap.start, t.timezone)} to ${dateTime(gap.end, t.timezone)}`,
                          ),
                        ),
                      one.gaps.length > 50
                        ? h(
                            "li",
                            null,
                            `And ${number(one.gaps.length - 50)} more`,
                          )
                        : null,
                    ),
                    { note: plural(one.gaps.length, "gap") },
                  )
                : null,
            ]
          : h("p", null, badge("unknown", "Not set up")),
      ),
    ),
  );
}

function reportDialog(wanted) {
  const slot = h("div");
  const mask = check(
    "Hide user names",
    {},
    "People are shown as User 1, User 2 and so on.",
  );
  get("/api/settings").then(
    (saved) => (mask.box.checked = saved.report.mask_users),
    () => {},
  );
  const make = (kind, label) => {
    const item = button(
      label,
      () =>
        busy(item, "Making the report", slot, () =>
          download(
            `/api/reports/trends.${kind}${query({ ...wanted(), mask_users: mask.box.checked })}`,
            `citrix-trends.${kind}`,
          ),
        ),
      { class: "btn btn-main" },
    );
    return item;
  };
  const box = dialog(
    "Download trend report",
    h(
      "div",
      { class: "stack-m" },
      h("p", null, "The report covers the site and period shown on the page."),
      mask,
      slot,
    ),
    [
      button("Close", () => box.close()),
      make("docx", "Download Word"),
      make("html", "Download HTML"),
    ],
  );
}
