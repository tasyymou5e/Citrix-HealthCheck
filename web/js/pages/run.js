// Run: pick a site, packs and an account, then follow the run live.

import { get, post } from "../api.js";
import {
  PROBLEMS,
  STATUS,
  add,
  badge,
  busy,
  button,
  check,
  fill,
  form,
  h,
  icon,
  notice,
  say,
  showError,
} from "../dom.js";
import { sessionNames, where } from "../findings.js";
import { lasted, number, plural } from "../format.js";
import { runEnded } from "../identity.js";
import { link } from "../main.js";
import { signIn } from "../signin.js";
import {
  RUN_STATUS,
  counts,
  groupPacks,
  isActive,
  meta,
  pickSite,
  sampleMark,
  siteField,
  sites,
} from "../state.js";

export const render = (ctx) => (ctx.part ? follow(ctx) : choose(ctx));

async function choose(ctx) {
  const list = await sites(ctx.signal);
  if (!list.length) {
    fill(
      ctx.root,
      h(
        "p",
        { class: "lead" },
        "Add a site first, so the app knows where to run.",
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
  const packs = await get(`/api/sites/${site.id}/packs`, ctx.signal);
  const asked = new Set((ctx.params.packs || "").split(",").filter(Boolean));
  const slow = new Set(["profiles", "protocol"]);
  // Long jobs are chosen on purpose, not by default.
  const chosen = new Set(
    packs
      .filter((pack) =>
        asked.size
          ? asked.has(pack.id)
          : site.kind === "demo" || !slow.has(pack.id),
      )
      .map((pack) => pack.id),
  );
  const boxes = new Map();
  const summary = h("p", { "aria-live": "polite" });
  const whoSlot = h("div", { class: "stack-m" });
  const slot = h("div");
  let who = null;
  let needs = "";

  const update = () => {
    const picked = packs.filter((pack) => chosen.has(pack.id));
    boxes.forEach((box, id) => (box.checked = chosen.has(id)));
    summary.textContent = `${number(picked.length)} of ${plural(packs.length, "pack")} chosen, ${plural(new Set(picked.flatMap((pack) => pack.checks)).size, "check")}.`;
    const windows = picked.some((pack) => pack.windows_required);
    const cloud = picked.some((pack) => pack.cloud_required);
    const useful =
      site.kind === "cloud" &&
      !windows &&
      picked.some((pack) => pack.needs_windows);
    const key = [windows, cloud, useful].join();
    if (key === needs) return;
    needs = key;
    if (site.kind === "demo") {
      fill(
        whoSlot,
        h(
          "p",
          null,
          "Sample data needs no account. Nothing on your network is contacted.",
        ),
      );
      who = signIn(site, {});
      return;
    }
    who = signIn(
      site,
      {
        windows:
          windows ||
          (useful
            ? "Checks that need a Windows server are then shown as not known."
            : false),
        cloud,
      },
      { save: true },
    );
    fill(
      whoSlot,
      h(
        "p",
        { class: "quiet" },
        "The app only reads. It tries the account on one server first, and stops at once if it is refused.",
      ),
      who.node,
    );
  };
  const set = (ids, on) => {
    ids.forEach((id) => (on ? chosen.add(id) : chosen.delete(id)));
    update();
  };

  const groups = groupPacks(packs).map(([title, some]) => {
    const ids = some.map((pack) => pack.id);
    return h(
      "div",
      { class: "pack-group", role: "group", "aria-label": title },
      h(
        "div",
        null,
        h("h3", null, title),
        some.length > 1
          ? h(
              "div",
              { class: "actions" },
              button("All", () => set(ids, true), {
                class: "btn btn-link",
                "aria-label": `Choose all: ${title}`,
              }),
              button("None", () => set(ids, false), {
                class: "btn btn-link",
                "aria-label": `Choose none: ${title}`,
              }),
            )
          : null,
      ),
      h(
        "div",
        { class: "pack-list" },
        some.map((pack) => {
          const box = check(
            pack.title,
            { onchange: (event) => set([pack.id], event.target.checked) },
            pack.description,
          );
          boxes.set(pack.id, box.box);
          return box;
        }),
      ),
    );
  });

  const start = h(
    "button",
    { class: "btn btn-main", type: "submit" },
    "Start run",
  );
  const submit = () => {
    if (!chosen.size) {
      fill(slot, notice("error", h("p", null, "Choose at least one pack.")));
      return null;
    }
    return busy(start, "Starting", slot, () =>
      who.send(async (credentials) => {
        const { id } = await post("/api/runs", {
          site_id: site.id,
          packs: packs
            .filter((pack) => chosen.has(pack.id))
            .map((pack) => pack.id),
          ...credentials,
        });
        ctx.go("run", id);
        return { run: id, site_id: site.id };
      }),
    );
  };
  fill(
    ctx.root,
    form(
      submit,
      { class: "stack-l" },
      h(
        "div",
        { class: "filters" },
        siteField(list, site, (id) => ctx.go("run", null, { site: id })),
        sampleMark(site.kind),
      ),
      h(
        "section",
        { class: "panel" },
        h(
          "div",
          { class: "panel-head" },
          h("h2", null, "What to check"),
          h(
            "div",
            { class: "actions" },
            button(
              "Choose all",
              () =>
                set(
                  packs.map((pack) => pack.id),
                  true,
                ),
              { class: "btn btn-small" },
            ),
            button(
              "Choose none",
              () =>
                set(
                  packs.map((pack) => pack.id),
                  false,
                ),
              { class: "btn btn-small" },
            ),
          ),
        ),
        h(
          "p",
          { class: "quiet" },
          "Only the packs that fit this site and its settings are listed.",
        ),
        groups,
      ),
      h(
        "section",
        { class: "panel stack-m" },
        h("h2", null, "Run as"),
        whoSlot,
      ),
      slot,
      h("div", { class: "actions" }, start, summary),
    ),
  );
  update();
}

async function follow(ctx) {
  const [run, all] = await Promise.all([
    get(`/api/runs/${ctx.part}`, ctx.signal),
    sites(ctx.signal),
  ]);
  const zone = all.find((site) => site.id === run.site_id)?.config.timezone;
  const about = await meta();
  ctx.title(`Run on ${run.site_name}`);
  const titles = new Map(about.packs.map((pack) => [pack.id, pack.title]));
  const seen = new Map(); // check and entity -> [pack, status]: a repeated check replaces its first answer
  const rows = new Map();
  let now = "";
  let finished = !isActive(run);

  const state = h("div", { class: "lead" });
  const doing = h("p", { class: "quiet" });
  const spoken = h("p", { class: "hidden", role: "status" });
  const time = h("span");
  const slot = h("div");
  const tally = h("div");
  const foundBox = h("section", { class: "stack-s", hidden: true });
  const foundList = h("ul", { class: "worst" });
  const foundMore = h("p", { class: "quiet" });
  add(foundBox, h("h2", null, "Found so far"), foundList, foundMore);
  const packList = h(
    "ul",
    { class: "packs" },
    run.packs.map((id) => {
      const text = h("div", { class: "quiet" }, "Waiting");
      const row = h("li", null, h("b", null, titles.get(id) || id), text);
      rows.set(id, { row, text });
      return row;
    }),
  );
  const cancel = button(
    "Cancel run",
    () =>
      busy(cancel, "Cancelling", slot, async () => {
        await post(`/api/runs/${run.id}/cancel`);
        fill(
          slot,
          notice(
            "info",
            h(
              "p",
              null,
              "Cancelling. The run stops after the servers it is reading now.",
            ),
          ),
        );
      }),
    { class: "btn btn-danger" },
  );
  const results = h(
    "a",
    { class: "btn btn-main", href: link("results", run.id), hidden: !finished },
    "See results",
  );
  const actions = h("div", { class: "actions" }, cancel, results);

  const statusLine = (row) => {
    const kind = RUN_STATUS[row.status] || RUN_STATUS.running;
    fill(
      state,
      badge(kind.icon, kind.label),
      row.message && row.message !== RUN_STATUS[row.status]?.label
        ? h("p", { class: "quiet" }, row.message)
        : null,
    );
    cancel.hidden = !isActive(row);
    results.hidden = isActive(row);
  };
  const tick = () => {
    time.textContent = `Time used: ${lasted(run.started_at, run.finished_at)}`;
  };

  // Hundreds of results can come at once: draw at most four times a second.
  let waiting = 0;
  const draw = () => {
    waiting = 0;
    const totals = {};
    const byPack = new Map();
    const bad = [];
    for (const item of seen.values()) {
      totals[item.status] = (totals[item.status] || 0) + 1;
      if (!byPack.has(item.pack)) byPack.set(item.pack, {});
      byPack.get(item.pack)[item.status] =
        (byPack.get(item.pack)[item.status] || 0) + 1;
      if (PROBLEMS.includes(item.status)) bad.push(item);
    }
    fill(tally, seen.size ? counts(totals) : null);
    for (const [id, { row, text }] of rows) {
      row.classList.toggle("is-now", id === now && !finished);
      const values = byPack.get(id);
      if (values) fill(text, counts(values));
      else
        text.textContent = finished
          ? "No results"
          : id === now
            ? "Working"
            : "Waiting";
    }
    bad.sort((a, b) => PROBLEMS.indexOf(a.status) - PROBLEMS.indexOf(b.status));
    foundBox.hidden = !bad.length;
    const names = sessionNames([...seen.values()]);
    fill(
      foundList,
      bad
        .slice(0, 12)
        .map((item) =>
          h(
            "li",
            null,
            icon(item.status, STATUS[item.status].label),
            h(
              "div",
              null,
              h("b", null, item.title),
              item.entity ? ` on ${where(item, names, zone)}` : "",
              h("div", { class: "quiet" }, item.text),
            ),
          ),
        ),
    );
    foundMore.textContent =
      bad.length > 12
        ? `And ${number(bad.length - 12)} more, in the results.`
        : "";
  };
  const redraw = () => {
    waiting ||= setTimeout(draw, 250);
  };

  fill(
    ctx.root,
    run.site_kind === "demo" ? h("div", null, sampleMark("demo")) : null,
    h(
      "section",
      { class: "panel stack-m" },
      state,
      doing,
      h("p", { class: "quiet" }, time),
      tally,
      actions,
      slot,
      spoken,
    ),
    h("section", { class: "panel" }, h("h2", null, "Packs"), packList),
    foundBox,
  );
  statusLine(run);
  tick();
  draw();

  const refresh = async () => {
    const row = await get(`/api/runs/${run.id}`, ctx.signal);
    Object.assign(run, {
      status: row.status,
      message: row.message,
      started_at: row.started_at,
      finished_at: row.finished_at,
    });
    finished = !isActive(row);
    if (finished) {
      runEnded(run.id, row.message);
      seen.clear();
      for (const one of row.results)
        seen.set(`${one.check_id} ${one.entity}`, one);
      doing.textContent = "";
    }
    statusLine(row);
    tick();
    draw();
    return finished;
  };
  if (finished) return void (await refresh());

  const timer = setInterval(tick, 1000);
  const source = new EventSource(
    `/api/runs/${encodeURIComponent(run.id)}/events`,
  );
  const stop = () => {
    clearInterval(timer);
    clearTimeout(waiting);
    source.close();
  };
  ctx.signal.addEventListener("abort", stop);
  const lost = h("div");
  slot.before(lost);
  source.onopen = () => {
    fill(lost);
    if (run.status === "queued") {
      run.status = "running";
      run.started_at ||= new Date().toISOString();
      statusLine(run);
    }
  };
  source.addEventListener("progress", (event) => {
    const data = JSON.parse(event.data);
    if (data.pack && data.pack !== now) {
      now = data.pack;
      spoken.textContent = `Now checking: ${titles.get(now) || now}`;
    }
    doing.textContent = data.text;
    redraw();
  });
  source.addEventListener("result", (event) => {
    const data = JSON.parse(event.data);
    seen.set(`${data.check_id} ${data.entity}`, data);
    redraw();
  });
  source.addEventListener("finished", async (event) => {
    stop();
    slot.replaceChildren();
    const data = JSON.parse(event.data);
    try {
      await refresh();
    } catch (err) {
      return showError(slot, err);
    }
    const label = RUN_STATUS[data.status]?.label || "Finished";
    spoken.textContent =
      data.message && data.message !== label
        ? `${label}. ${data.message}`
        : label;
    say(label);
    if (
      document.activeElement === cancel ||
      document.activeElement === document.body
    )
      results.focus({ preventScroll: true });
  });
  source.onerror = async () => {
    fill(
      lost,
      notice(
        "warning",
        h(
          "p",
          null,
          "The connection to the app was lost. The run goes on without this page. Trying again.",
        ),
      ),
    );
    if (source.readyState !== EventSource.CLOSED) return;
    // The browser gave up: ask from time to time instead.
    while (!ctx.signal.aborted) {
      await new Promise((resolve) => setTimeout(resolve, 5000));
      try {
        if (await refresh()) return (fill(lost), stop());
      } catch {
        // Still away.
      }
    }
  };
}
