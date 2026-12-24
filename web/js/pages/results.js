// Results: one run, problems first, with filters, a comparison and downloads.

import { download, get, query } from "../api.js";
import {
  PROBLEMS,
  STATUS,
  STATUS_ORDER,
  badge,
  busy,
  button,
  check,
  dialog,
  field,
  fill,
  h,
  icon,
  input,
  notice,
  select,
  showError,
  table,
} from "../dom.js";
import {
  CHANGES,
  compare,
  sessionNames,
  where,
  whereTitle,
} from "../findings.js";
import {
  dateTime,
  exactTime,
  lasted,
  number,
  plural,
  zoneNote,
  zonesNote,
} from "../format.js";
import { limitLabel, limitUnit } from "../config.js";
import { link } from "../main.js";
import {
  counts,
  isActive,
  meta,
  sampleMark,
  sites,
  verdict,
} from "../state.js";

const PAGE = 200;

export const render = (ctx) => (ctx.part ? one(ctx) : list(ctx));

async function list(ctx) {
  const [all, runs] = await Promise.all([
    sites(ctx.signal),
    get(
      `/api/runs${query({ site_id: ctx.params.site, limit: 200 })}`,
      ctx.signal,
    ),
  ]);
  const zones = zonesOf(all);
  const oneZone = zonesNote(runs.map((run) => zones.get(run.site_id)));
  const control = select(
    [["", "All sites"], ...all.map((site) => [String(site.id), site.name])],
    ctx.params.site || "",
    {
      onchange: (event) =>
        ctx.go("results", null, { site: event.target.value }),
    },
  );
  fill(
    ctx.tools,
    h(
      "a",
      {
        class: "btn btn-main",
        href: link("run", null, { site: ctx.params.site }),
      },
      "Run checks",
    ),
  );
  fill(
    ctx.root,
    all.length > 1
      ? h("div", { class: "filters" }, field("Site", control))
      : null,
    h(
      "div",
      { class: "panel stack-s" },
      table(
        "Runs, newest first",
        [
          {
            key: "started_at",
            label: "Started",
            cls: "nowrap",
            cell: (run) => {
              const zone = zones.get(run.site_id);
              return h(
                "a",
                { href: link(isActive(run) ? "run" : "results", run.id) },
                `${dateTime(run.started_at, zone)}${oneZone ? "" : zoneNote(zone)}`,
              );
            },
          },
          {
            key: "site_name",
            label: "Site",
            cell: (run) => [run.site_name, " ", sampleMark(run.site_kind)],
          },
          {
            key: "verdict",
            label: "Outcome",
            cell: (run) => badge(verdict(run).status, verdict(run).text),
          },
          {
            key: "counts",
            label: "Results",
            cell: (run) => counts(run.counts, PROBLEMS.concat("ok")),
          },
          {
            key: "trigger",
            label: "Started by",
            cell: (run) =>
              run.trigger === "schedule"
                ? "Schedule"
                : run.operator || "A person, no name given",
          },
        ],
        runs,
        { empty: "No runs yet. Run the checks to see results here." },
      ),
      runs.length && oneZone ? h("p", { class: "quiet" }, oneZone) : null,
    ),
    runs.length === 200
      ? h("p", { class: "quiet" }, "The newest 200 runs are listed.")
      : null,
  );
}

/** The time zone of each site. A deleted site has none, so its times are the browser's. */
const zonesOf = (all) =>
  new Map(all.map((site) => [site.id, site.config.timezone]));

async function one(ctx) {
  const [run, all] = await Promise.all([
    get(`/api/runs/${ctx.part}`, ctx.signal),
    sites(ctx.signal),
  ]);
  const zone = zonesOf(all).get(run.site_id);
  const names = sessionNames(run.results);
  const at = (item) => where(item, names, zone);
  const log = h(
    "a",
    { class: "btn", href: link("logs", null, { run: run.id }) },
    "Show log",
  );
  if (isActive(run)) {
    ctx.title(`Results of ${run.site_name}`);
    fill(ctx.tools, log);
    fill(
      ctx.root,
      notice(
        "info",
        h("p", null, "This run is still going."),
        h(
          "a",
          { class: "btn btn-small", href: link("run", run.id) },
          "Follow the run",
        ),
      ),
    );
    return;
  }
  const about = await meta();
  const known = new Map(about.checks.map((item) => [item.id, item]));
  const earlier = (
    run.site_id
      ? await get(
          `/api/runs${query({ site_id: run.site_id, limit: 100 })}`,
          ctx.signal,
        )
      : []
  ).filter(
    (row) =>
      !isActive(row) &&
      row.id !== run.id &&
      new Date(row.started_at) < new Date(run.started_at),
  );
  ctx.title(`Results of ${run.site_name}`);
  fill(
    ctx.tools,
    button("Download report", () => reportDialog(run), {
      class: "btn btn-main",
    }),
    run.site_id
      ? h(
          "a",
          {
            class: "btn",
            href: link("run", null, {
              site: run.site_id,
              packs: run.packs.join(),
            }),
          },
          "Run again",
        )
      : null,
    log,
  );

  const totals = {};
  run.results.forEach(
    (item) => (totals[item.status] = (totals[item.status] || 0) + 1),
  );
  run.counts = totals;
  const judged = verdict(run);
  const asked = (ctx.params.status || "")
    .split(",")
    .filter((status) => STATUS[status]);
  const problems = PROBLEMS.some((status) => totals[status]);
  const filter = {
    status: new Set(
      asked.length
        ? asked
        : problems && !ctx.params.text
          ? PROBLEMS
          : STATUS_ORDER,
    ),
    pack: ctx.params.pack || "",
    text: ctx.params.text || "",
    against: ctx.params.against || "",
  };
  let shown = PAGE;
  let difference = null;

  const listSlot = h("div", { class: "panel stack-m" });
  const compareSlot = h("div");
  const countText = h("p", { class: "quiet", role: "status" });
  const packTitles = new Map(
    run.results.map((item) => [item.pack, item.pack_title]),
  );

  const draw = () => {
    const words = filter.text.toLowerCase().split(/\s+/).filter(Boolean);
    const found = run.results
      .filter(
        (item) =>
          filter.status.has(item.status) &&
          (!filter.pack || item.pack === filter.pack),
      )
      .filter((item) => {
        const text =
          `${item.title} ${item.entity} ${at(item)} ${item.text} ${item.check_id}`.toLowerCase();
        return words.every((word) => text.includes(word));
      })
      .map((item, i) => ({ item, i }))
      .sort(
        (a, b) =>
          STATUS_ORDER.indexOf(a.item.status) -
            STATUS_ORDER.indexOf(b.item.status) || a.i - b.i,
      )
      .map(({ item }) => item);
    countText.textContent = `${number(found.length)} of ${plural(run.results.length, "result")} shown${found.length > shown ? `, the first ${number(shown)} on this page` : ""}.`;
    fill(
      listSlot,
      h("div", { class: "panel-head" }, h("h2", null, "Checks"), countText),
      table(
        "Checks",
        [
          {
            key: "status",
            label: "Result",
            cls: "nowrap",
            cell: (item) => badge(item.status),
          },
          {
            key: "title",
            label: "Check",
            cell: (item) => [
              h("b", null, item.title),
              h("div", { class: "quiet" }, item.pack_title),
            ],
          },
          {
            key: "entity",
            label: "Where",
            cell: (item) => whereTitle(item, names, zone) || "The whole site",
          },
          { key: "text", label: "What was found" },
          ...(difference
            ? [
                {
                  key: "change",
                  label: "Since then",
                  cell: (item) => difference.change.get(item),
                },
              ]
            : []),
          {
            key: "more",
            label: "Details",
            cls: "cell-actions",
            cell: (item) =>
              button(
                "Details",
                () =>
                  detail(
                    run,
                    item,
                    whereTitle(item, names, zone),
                    known.get(item.check_id),
                  ),
                {
                  class: "btn btn-small",
                  "aria-label": `Details of ${item.title}${item.entity ? ` on ${at(item)}` : ""}`,
                },
              ),
          },
        ],
        found.slice(0, shown),
        {
          empty: run.results.length
            ? "Nothing matches these filters."
            : "This run has no results.",
        },
      ),
      found.length > shown
        ? h(
            "div",
            null,
            button(
              `Show ${number(Math.min(PAGE, found.length - shown))} more`,
              () => {
                shown += PAGE;
                draw();
              },
            ),
          )
        : null,
    );
  };
  const changed = () => {
    shown = PAGE;
    ctx.setParams({
      status:
        filter.status.size === STATUS_ORDER.length
          ? ""
          : [...filter.status].join(),
      pack: filter.pack,
      text: filter.text,
      against: filter.against,
    });
    draw();
  };
  const against = async () => {
    difference = null;
    fill(compareSlot);
    if (filter.against) {
      try {
        const before = await get(`/api/runs/${filter.against}`, ctx.signal);
        difference = compare(run, before);
        // A problem that went away can be about a session that only the earlier run has.
        const both = new Map([...sessionNames(before.results), ...names]);
        fill(
          compareSlot,
          differencePart(difference, (item) => where(item, both, zone)),
        );
      } catch (err) {
        if (err.name === "AbortError") return;
        showError(compareSlot, err, against);
      }
    }
    draw();
  };

  const toggles = h(
    "div",
    { class: "toggles", role: "group", "aria-label": "Show results that are" },
    STATUS_ORDER.map((status) => {
      const item = button(
        [
          icon(status),
          ` ${STATUS[status].label} (${number(totals[status] || 0)})`,
        ],
        () => {
          if (filter.status.has(status)) filter.status.delete(status);
          else filter.status.add(status);
          item.setAttribute("aria-pressed", String(filter.status.has(status)));
          changed();
        },
        { class: "toggle", "aria-pressed": String(filter.status.has(status)) },
      );
      return item;
    }),
  );
  let typing = 0;
  const facts = [
    [
      "Run",
      `${exactTime(run.started_at, zone)}${zoneNote(zone)}, took ${lasted(run.started_at, run.finished_at)}`,
    ],
    [
      "Started by",
      run.trigger === "schedule"
        ? "Schedule"
        : run.operator
          ? `${run.operator} (stated, not verified)`
          : "A person, no name given",
    ],
    ["Ran as", run.account || "No account"],
    ["Packs", plural(run.packs.length, "pack")],
  ];
  if (run.excluded_count)
    facts.push([
      "Left out",
      `${plural(run.excluded_count, "machine")} by the site's exclusions`,
    ]);
  fill(
    ctx.root,
    h(
      "section",
      { class: "panel stack-m" },
      h("div", null, sampleMark(run.site_kind)),
      h("p", { class: "lead" }, badge(judged.status, judged.text)),
      run.message
        ? notice(
            run.status === "failed" ? "error" : "unknown",
            h("p", null, run.message),
          )
        : null,
      counts(totals),
      h(
        "dl",
        { class: "pairs" },
        facts.map(([name, value]) => [
          h("dt", null, name),
          h("dd", null, value),
        ]),
      ),
    ),
    h(
      "div",
      { class: "stack-m" },
      toggles,
      h(
        "div",
        { class: "filters" },
        field(
          "Pack",
          select([["", "All packs"], ...packTitles], filter.pack, {
            onchange: (event) => {
              filter.pack = event.target.value;
              changed();
            },
          }),
        ),
        field(
          "Find",
          input({
            type: "search",
            value: filter.text,
            placeholder: "Server, check or words",
            oninput: (event) => {
              clearTimeout(typing);
              typing = setTimeout(() => {
                filter.text = event.target.value.trim();
                changed();
              }, 200);
            },
          }),
          { cls: "field-grow" },
        ),
        earlier.length
          ? field(
              "Compare with",
              select(
                [
                  ["", "No comparison"],
                  ...earlier.map((row, i) => [
                    row.id,
                    `${dateTime(row.started_at, zone)}${i ? "" : " (the run before)"}`,
                  ]),
                ],
                filter.against,
                {
                  onchange: (event) => {
                    filter.against = event.target.value;
                    changed();
                    against();
                  },
                },
              ),
            )
          : null,
      ),
      earlier.length
        ? null
        : h(
            "p",
            { class: "quiet" },
            "There is no earlier run of this site to compare with.",
          ),
    ),
    compareSlot,
    listSlot,
  );
  await against();
}

function differencePart(found, at) {
  const some = CHANGES.filter(([key]) => found[key].length);
  return h(
    "section",
    { class: "panel stack-m" },
    h("h2", null, "Since the earlier run"),
    some.length
      ? null
      : h(
          "p",
          null,
          found.other
            ? `Nothing got better, worse or unknown. ${plural(found.other, "result")} changed in another way, such as a machine that is new or gone.`
            : "No result has another status than before.",
        ),
    some.map(([key, status, title]) =>
      h(
        "div",
        { class: "stack-s" },
        h("h3", null, badge(status, `${title} (${number(found[key].length)})`)),
        h(
          "ul",
          null,
          found[key]
            .slice(0, 10)
            .map((item) =>
              h(
                "li",
                null,
                `${item.title}${item.entity ? ` on ${at(item)}` : ""}: ${item.text}`,
              ),
            ),
          found[key].length > 10
            ? h(
                "li",
                { class: "quiet" },
                `And ${number(found[key].length - 10)} more`,
              )
            : null,
        ),
      ),
    ),
  );
}

/** A stored value as text or as a short list of names and values. */
const readable = (value) => {
  if (value === null || value === undefined) return "Not read";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (value === "") return "Empty";
  if (Array.isArray(value)) {
    if (!value.length) return "None";
    return h(
      "ul",
      null,
      value.map((one) => h("li", null, readable(one))),
    );
  }
  if (typeof value === "object")
    return h(
      "ul",
      null,
      Object.entries(value).map(([name, one]) =>
        h("li", null, `${name.replaceAll("_", " ")}: `, readable(one)),
      ),
    );
  return String(value);
};

function detail(run, item, at, info) {
  const pairs = [
    ["Result", badge(item.status)],
    ["What was found", item.text],
    ["Where", at || "The whole site"],
    [
      "Value",
      [
        readable(item.value),
        item.unit && typeof item.value === "number" ? ` ${item.unit}` : "",
      ],
    ],
    ["Pack", item.pack_title],
    ["Check number", item.check_id],
  ];
  const limits = Object.keys(info?.thresholds || {}).map((name) => {
    const value = run.thresholds?.[name] ?? info.thresholds[name];
    const text = Array.isArray(value)
      ? value.join(", ") || "none"
      : typeof value === "boolean"
        ? value
          ? "Yes"
          : "No"
        : value === ""
          ? "none"
          : value;
    return h(
      "li",
      null,
      `${limitLabel(name)}${typeof value === "number" ? "" : ":"} ${text} ${typeof value === "number" ? limitUnit(name) : ""}`.trim(),
    );
  });
  if (limits.length) pairs.push(["Limits used", h("ul", null, limits)]);
  if (item.status === "unknown")
    pairs.push([
      "What to do",
      "This was not read, so it is not known to be healthy. Use Test servers on the site's page, then run the check again.",
    ]);
  const box = dialog(
    item.title,
    h(
      "dl",
      { class: "pairs" },
      pairs.map(([name, value]) => [h("dt", null, name), h("dd", null, value)]),
    ),
    [button("Close", () => box.close(), { class: "btn btn-main" })],
    { wide: true },
  );
}

function reportDialog(run) {
  const slot = h("div");
  const errors = check(
    "Only errors and warnings",
    {},
    "Leaves out what is fine. What could not be read is always counted.",
  );
  const mask = check(
    "Hide user names",
    {},
    "People are shown as User 1, User 2 and so on.",
  );
  get("/api/settings").then(
    (saved) => (mask.box.checked = saved.report.mask_users),
    () => {},
  );
  const days = select(
    [
      ["0", "None"],
      ["7", "The 7 days before the run"],
      ["30", "The 30 days before the run"],
      ["90", "The 90 days before the run"],
    ],
    "7",
  );
  const make = (kind, label) => {
    const item = button(
      label,
      () =>
        busy(item, "Making the report", slot, () =>
          download(
            `/api/reports/runs/${run.id}.${kind}${query({ errors_only: errors.box.checked, mask_users: mask.box.checked, trend_days: days.value })}`,
            `citrix-health.${kind}`,
          ),
        ),
      { class: "btn btn-main" },
    );
    return item;
  };
  const box = dialog(
    "Download report",
    [
      h(
        "div",
        { class: "stack-m" },
        field("Trends to include", days),
        errors,
        mask,
        h(
          "p",
          { class: "quiet" },
          "The report names your servers. Keep it as safe as other internal papers.",
        ),
        slot,
      ),
    ],
    [
      button("Close", () => box.close()),
      make("docx", "Download Word"),
      make("html", "Download HTML"),
    ],
  );
}
