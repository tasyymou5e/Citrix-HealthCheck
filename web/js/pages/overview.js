// Overview: is anything wrong now, what to look at first, and how fast sessions were this week.

import { get, post } from "../api.js";
import { missedPoints, weekGrid } from "../charts.js";
import {
  PROBLEMS,
  STATUS,
  badge,
  busy,
  button,
  fill,
  h,
  icon,
  notice,
  showError,
} from "../dom.js";
import {
  AREAS,
  findingLabel,
  problemLines,
  sessionNames,
} from "../findings.js";
import { ago, browserZone, ms, plural } from "../format.js";
import { link } from "../main.js";
import {
  counts,
  isActive,
  isComplete,
  pickSite,
  rememberSite,
  sampleMark,
  sites,
  verdict,
} from "../state.js";

const RANK = { error: 0, unknown: 1, warning: 2, info: 3, ok: 4 };

export async function render(ctx) {
  const list = await sites(ctx.signal);
  if (!list.length) return firstUse(ctx);

  const [plans, ...latest] = await Promise.all([
    get("/api/schedules", ctx.signal),
    ...list.map((site) =>
      get(`/api/runs?site_id=${site.id}&limit=10`, ctx.signal),
    ),
  ]);
  const rows = list.map((site, i) => {
    const runs = latest[i];
    const active = runs.find(isActive);
    const run = runs.find((one) => !isActive(one));
    return { site, active, run, verdict: verdict(run) };
  });
  // The full results are needed only where something is wrong.
  await Promise.all(
    rows.map(async (row) => {
      if (!row.run || !PROBLEMS.some((status) => row.run.counts?.[status]))
        return;
      const full = await get(`/api/runs/${row.run.id}`, ctx.signal);
      row.names = sessionNames(full.results);
      row.problems = full.results.filter((one) =>
        PROBLEMS.includes(one.status),
      );
    }),
  );

  const bad = rows.filter((row) => row.verdict.status === "error");
  const open = rows.filter((row) => row.verdict.status === "unknown");
  const warn = rows.filter((row) => row.verdict.status === "warning");
  const names = (some) =>
    some.length > 3
      ? plural(some.length, "site")
      : new Intl.ListFormat("en").format(some.map((row) => row.site.name));
  const is = (some, one, many) => (some.length === 1 ? one : many);
  const sentence = bad.length
    ? `${names(bad)} ${is(bad, "needs", "need")} attention.`
    : open.length
      ? `${names(open)} ${is(open, "is", "are")} not fully known.`
      : warn.length
        ? `${names(warn)} ${is(warn, "has", "have")} warnings.`
        : "No problems found at the last check.";

  const onlySample = list.every((site) => site.kind === "demo");
  fill(
    ctx.tools,
    onlySample
      ? null
      : h("a", { class: "btn", href: link("sites", "new") }, "Add a site"),
    h("a", { class: "btn btn-main", href: link("run") }, "Run checks"),
  );
  const trend = h("section", { class: "panel stack-m" });
  fill(
    ctx.root,
    onlySample
      ? notice(
          "info",
          h(
            "p",
            null,
            "This is sample data. To check your own Citrix, enter your Delivery Controllers and the Citrix Director OData address, or your Citrix Cloud customer ID.",
          ),
          h(
            "a",
            { class: "btn btn-main", href: link("sites", "new") },
            "Enter your Citrix servers",
          ),
        )
      : null,
    h("p", { class: "today" }, sentence),
    attention(rows, plans),
    siteList(rows),
    trend,
  );
  return network(ctx, list, trend);
}

function attention(rows, plans) {
  const items = [];
  for (const { site, run, problems = [], names } of rows) {
    const where = rows.length > 1 ? `${site.name}: ` : "";
    for (const line of problemLines(problems, names, site.config.timezone)) {
      items.push({
        rank: RANK[line.status] * 1000 - Math.min(line.count, 999),
        status: line.status,
        title: `${where}${line.title}`,
        text: line.text,
        href: link("results", run.id, {
          status: line.statuses.join(),
          pack: line.pack,
          text: line.search,
        }),
      });
    }
    if (run && ["failed", "interrupted"].includes(run.status)) {
      items.push({
        rank: -2000,
        status: "error",
        title: `${where}the last run did not finish`,
        text: run.message || "",
        href: link("results", run.id),
      });
    }
    for (const account of site.accounts) {
      if (account.state === "ready") continue;
      items.push({
        rank: -1000,
        status: account.state === "refused" ? "error" : "warning",
        title: `${where}saved account ${account.username}`,
        text:
          account.state === "refused"
            ? "Its password was refused. Enter it again so schedules can run."
            : "The site's settings changed. Enter its password again so schedules can run.",
        href: link("sites", String(site.id)),
      });
    }
  }
  for (const plan of plans) {
    if (!plan.paused_reason) continue;
    items.push({
      rank: -1500,
      status: "error",
      title: `A schedule of ${plan.site_name} is paused`,
      text: plan.paused_reason,
      href: link("schedules"),
    });
  }
  items.sort((a, b) => a.rank - b.rank);
  if (!items.length) return null;
  return h(
    "section",
    { class: "panel" },
    h("h2", null, "Look at this first"),
    h(
      "ul",
      { class: "worst" },
      items
        .slice(0, 8)
        .map((item) =>
          h(
            "li",
            null,
            icon(item.status, STATUS[item.status].label),
            h(
              "div",
              null,
              h("a", { href: item.href }, item.title),
              h("div", { class: "quiet" }, item.text),
            ),
          ),
        ),
    ),
    items.length > 8
      ? h(
          "p",
          { class: "quiet" },
          `${plural(items.length - 8, "more item")}. Open the results of a site to see all of them.`,
        )
      : null,
  );
}

function siteList(rows) {
  return h(
    "section",
    { class: "panel" },
    h(
      "div",
      { class: "panel-head" },
      h("h2", null, "Latest result per site"),
      h("a", { href: link("sites", "new") }, "Add a site"),
    ),
    h(
      "div",
      { class: "stack-m" },
      rows.map(({ site, active, run, verdict: found }) =>
        h(
          "article",
          { class: "site-line" },
          h(
            "div",
            { class: "stack-s" },
            h("h3", null, site.name, " ", sampleMark(site.kind)),
            h("div", null, badge(found.status, found.text)),
            run ? counts(run.counts) : null,
            h(
              "p",
              { class: "quiet" },
              run
                ? isComplete(run) || isActive(run)
                  ? `Checked ${ago(run.finished_at || run.started_at)}, ${plural(run.packs.length, "pack")}`
                  : `The last run stopped before the end, ${ago(run.finished_at || run.started_at)}. What it did not reach is not known.`
                : "No checks have run on this site.",
            ),
          ),
          h(
            "div",
            { class: "actions" },
            active
              ? h(
                  "a",
                  {
                    class: "btn btn-small",
                    href: link("run", active.id),
                    "aria-label": `Follow the run on ${site.name}`,
                  },
                  "Follow the run",
                )
              : h(
                  "a",
                  {
                    class: "btn btn-small",
                    href: link("run", null, { site: site.id }),
                    "aria-label": `Run checks on ${site.name}`,
                  },
                  "Run checks",
                ),
            run
              ? h(
                  "a",
                  {
                    class: "btn btn-small",
                    href: link("results", run.id),
                    "aria-label": `See results of ${site.name}`,
                  },
                  "See results",
                )
              : null,
          ),
        ),
      ),
    ),
  );
}

async function network(ctx, list, slot) {
  const site = pickSite(list, ctx.params.site);
  const head = h(
    "div",
    { class: "panel-head" },
    h(
      "h2",
      null,
      `${AREAS.network} this week${list.length > 1 ? ` at ${site.name}` : ""}`,
    ),
    h("a", { href: link("trends", null, { site: site.id }) }, "Open trends"),
  );
  const others = list.length > 1 ? list.filter((one) => one !== site) : [];
  const change = others.length
    ? h(
        "div",
        { class: "actions" },
        h("span", { class: "quiet" }, "Show another site:"),
        others.slice(0, 5).map((one) =>
          button(
            one.name,
            () => {
              rememberSite(one.id);
              ctx.setParams({ site: one.id });
              ctx.params.site = one.id;
              network(ctx, list, slot);
            },
            { class: "btn btn-small" },
          ),
        ),
      )
    : null;
  fill(slot, head, h("p", { class: "loading" }, "Loading"));
  try {
    const found = await get(`/api/trends?site_id=${site.id}`, ctx.signal);
    const finding = found.findings.network;
    const none = !found.network.count;
    fill(
      slot,
      head,
      h("div", null, findingBadge(finding, "network")),
      h(
        "div",
        { class: "prose" },
        h("p", null, finding.text),
        finding.reason ? h("p", { class: "quiet" }, finding.reason) : null,
      ),
      none
        ? h(
            "p",
            { class: "quiet" },
            "Readings are collected by a schedule while the app is running. ",
            h("a", { href: link("schedules") }, "Set up a schedule"),
          )
        : weekGrid({
            title: "Slowest 5% of session round trips, by hour",
            note: `Times are in ${found.timezone.replaceAll("_", " ")}.`,
            times: found.times,
            values: found.network.series.rtt_p95,
            zone: found.timezone,
            limit: found.limits.rtt_slow_ms,
            format: ms,
            shifts: site.config.shift_windows,
            missed: missedPoints(
              found.times,
              found.step_seconds,
              found.coverage.sources.latency.gaps,
            ),
          }),
      change,
    );
  } catch (err) {
    if (err.name === "AbortError") return;
    const place = h("div");
    fill(slot, head, place, change);
    showError(place, err, () => network(ctx, list, slot));
  }
}

export const findingBadge = (finding, area) =>
  badge(...findingLabel(finding, area));

function firstUse(ctx) {
  const slot = h("div");
  const sample = button(
    "Try it with sample data",
    () =>
      busy(sample, "Preparing the sample site", slot, async () => {
        fill(
          slot,
          notice(
            "info",
            h(
              "p",
              null,
              "Making an invented hospital with some weeks of history. This can take a minute.",
            ),
          ),
        );
        const site = await post("/api/sites", {
          name: "Sample hospital",
          kind: "demo",
          config: browserZone() ? { timezone: browserZone() } : {},
          thresholds: {},
        });
        rememberSite(site.id);
        let part;
        try {
          const packs = await get(`/api/sites/${site.id}/packs`);
          const run = await post("/api/runs", {
            site_id: site.id,
            packs: packs.map((pack) => pack.id),
            windows: null,
            cloud: null,
          });
          part = run.id;
        } catch {
          // The site is there now: its Run page can start the checks and shows what is wrong.
        }
        ctx.go("run", part);
      }),
    { class: "btn" },
  );
  fill(
    ctx.root,
    h(
      "p",
      { class: "today" },
      "See what is wrong in your Citrix service, and why it is slow.",
    ),
    h(
      "div",
      { class: "prose" },
      h(
        "p",
        null,
        "Add a site to say which Citrix servers to read. Checks only read. Nothing is changed unless you confirm it on the Clean up page.",
      ),
      h(
        "p",
        null,
        "Or look around first with an invented hospital. That contacts nothing on your network.",
      ),
    ),
    h(
      "div",
      { class: "actions" },
      h(
        "a",
        { class: "btn btn-main", href: link("sites", "new") },
        "Add a site",
      ),
      sample,
    ),
    slot,
  );
}
