// Logs: what the app itself did, sorted and filtered by the server over all entries it keeps.

import { del, download, get, query } from "../api.js";
import {
  badge,
  busy,
  button,
  check,
  confirmDialog,
  field,
  fill,
  h,
  input,
  loading,
  notice,
  say,
  select,
  showError,
  table,
} from "../dom.js";
import {
  bytes,
  dateTime,
  fullDay,
  ms,
  number,
  plural,
  preciseClock,
  zonesNote,
} from "../format.js";
import {
  AREAS,
  LEVELS,
  RANGES,
  SORTS,
  appendRows,
  brief,
  detailName,
  detailText,
  hasFilters,
  isNewestFirst,
  levelChoices,
  mergeNewest,
  nextSort,
  readFilters,
  timesError,
  toParams,
  toQuery,
} from "../logs.js";
import { link } from "../main.js";
import { sites } from "../state.js";

const PAGE = 100;
const MOST = 500;
const PAUSE = 2500;

const pairs = (list) =>
  h(
    "dl",
    { class: "pairs" },
    list.map(([name, value]) => [h("dt", null, name), h("dd", null, value)]),
  );

function detailRow(row, id) {
  const long = brief(row.message) !== row.message;
  const list = [
    ...(long ? [["whole message", row.message]] : []),
    ...Object.entries(row.detail || {}).map(([name, value]) => [
      detailName(name),
      detailText(value),
    ]),
  ];
  if (row.run_id)
    list.push([
      "run",
      h(
        "span",
        { class: "links" },
        h("a", { href: link("results", row.run_id) }, "Results of this run"),
        h(
          "a",
          { href: link("logs", null, { run: row.run_id }) },
          "All entries of this run",
        ),
      ),
    ]);
  list.push(["time in UTC", row.at], ["entry", String(row.id)]);
  return h(
    "tr",
    { class: "log-more", id },
    h("td", { colspan: 7 }, pairs(list)),
  );
}

/** The table of entries. New entries are put in without touching the rows that are already there. */
function entries(onsort) {
  const opened = new Set();
  const place = h("div", { class: "log-table" });
  const moreId = (row) => `log-more-${row.id}`;
  const toggle = (row, control) => {
    const open = !opened.has(row.id);
    if (open) {
      opened.add(row.id);
      control.closest("tr").after(detailRow(row, moreId(row)));
    } else {
      opened.delete(row.id);
      document.getElementById(moreId(row))?.remove();
    }
    control.setAttribute("aria-expanded", String(open));
  };
  const columns = [
    {
      key: "at",
      label: "Time",
      cls: "log-time",
      cell: (row) =>
        h(
          "time",
          { datetime: row.at },
          h("span", { class: "nowrap" }, preciseClock(row.at)),
          " ",
          h("span", { class: "nowrap quiet" }, fullDay(row.at)),
        ),
    },
    {
      key: "level",
      label: "Level",
      cls: "log-level",
      cell: (row) => badge(LEVELS[row.level]?.icon, LEVELS[row.level]?.label),
    },
    {
      key: "area",
      label: "Area",
      cls: "log-area",
      cell: (row) => AREAS[row.area] || row.area,
    },
    {
      key: "site",
      label: "Site",
      cls: "log-site",
      cell: (row) => row.site_name || "",
    },
    {
      key: "message",
      label: "Message",
      cls: "log-message",
      cell: (row) => brief(row.message),
    },
    {
      key: "duration",
      label: "Took",
      cls: "log-took",
      num: true,
      cell: (row) => (row.duration_ms === null ? "" : ms(row.duration_ms)),
    },
    {
      key: "details",
      label: "Details",
      cls: "log-details cell-actions",
      cell: (row) => {
        const control = button(
          h("span", null, "Details"),
          () => toggle(row, control),
          {
            class: "btn btn-link log-toggle",
            "aria-expanded": "false",
            "aria-label": `Details of entry ${row.id}`,
          },
        );
        return control;
      },
    },
  ].map((col) => ({ ...col, sort: Object.hasOwn(SORTS, col.key) }));

  const build = (rows, filters, empty) =>
    table("Log entries", columns, rows, {
      sort: { key: filters.sort, down: filters.dir === "desc", onsort },
      rowProps: (row) => ({ "data-id": row.id }),
      empty,
    });
  const lines = (root) =>
    new Map(
      [...root.querySelectorAll("tr[data-id]")].map((line) => [
        Number(line.dataset.id),
        line,
      ]),
    );

  return {
    node: place,
    /** Everything anew, after another filter or order. Focus stays on the heading that was used. */
    draw(rows, filters, empty) {
      const sorted = place.contains(document.activeElement?.closest("thead"));
      fill(place, build(rows, filters, empty));
      const drawn = lines(place);
      for (const row of rows) {
        if (!opened.delete(row.id)) continue;
        toggle(row, drawn.get(row.id).querySelector(".log-toggle"));
      }
      if (sorted)
        place
          .querySelectorAll(".sorter")
          [Object.keys(SORTS).indexOf(filters.sort)]?.focus();
    },
    /** The same list with rows added or gone. */
    update(rows, filters, empty) {
      const body = place.querySelector("tbody");
      if (!body || !rows.length) return this.draw(rows, filters, empty);
      const drawn = lines(body);
      const fresh = rows.filter((row) => !drawn.has(row.id));
      if (fresh.length)
        lines(build(fresh, filters)).forEach((line, id) => drawn.set(id, line));
      const wanted = new Set(rows.map((row) => row.id));
      for (const [id, line] of drawn) {
        if (wanted.has(id)) continue;
        document.getElementById(moreId({ id }))?.remove();
        line.remove();
        opened.delete(id);
      }
      let next = body.firstElementChild;
      for (const { id } of rows) {
        const line = drawn.get(id);
        if (line !== next) {
          body.insertBefore(line, next);
          continue;
        }
        next = line.nextElementSibling;
        if (next?.classList.contains("log-more"))
          next = next.nextElementSibling;
      }
    },
  };
}

function storedNotices(stored) {
  const list = [];
  if (!stored.ok)
    list.push(
      notice("error", [
        h("p", null, "The log does not work now. The checks still work."),
        stored.problem ? h("p", null, stored.problem) : null,
      ]),
    );
  if (stored.lost)
    list.push(
      notice(
        "warning",
        h(
          "p",
          null,
          `${plural(stored.lost, "entry", "entries")} could not be written, because of too many at once or a fault of the log.`,
        ),
      ),
    );
  if (!stored.verbose)
    list.push(
      notice(
        "info",
        h(
          "p",
          null,
          "The verbose log is off, so only the main events are written. ",
          h("a", { href: link("settings") }, "Turn it on in the settings"),
          ".",
        ),
      ),
    );
  return list;
}

/** Adds a choice, or gives the one that is there its proper name. */
function addChoice(control, id, label) {
  const known = [...control.options].find((item) => item.value === id);
  if (known) known.textContent = label;
  else control.append(h("option", { value: id }, label));
}

export async function render(ctx) {
  const filters = readFilters(ctx.params);
  let rows = [];
  let last = null;
  let asked = {};
  let turn = new AbortController();
  let paging = false;
  let timer = 0;

  const slot = h("div", { class: "log-slot", "aria-live": "polite" });
  const noticeSlot = h("div", { class: "stack-s", hidden: true });
  const followSlot = h("div", { class: "log-slot" });
  const listSlot = h("div");
  const countText = h("p", { class: "quiet", role: "status" });
  const keptText = h("p", { class: "quiet" });
  const list = entries((key) => sortBy(nextSort(filters, key)));

  const ask = (values, signal) =>
    get(`/api/logs${query(values)}`, signal || turn.signal);
  const empty = () =>
    hasFilters(filters)
      ? "No entries match these filters."
      : "The log is empty.";

  let notices = "";
  const drawAround = () => {
    const { stored, counts, total } = last;
    // Drawn only when they change, as a screen reader reads each new notice aloud.
    const now = JSON.stringify([
      stored.ok,
      stored.problem,
      stored.lost,
      stored.verbose,
    ]);
    if (now !== notices) {
      notices = now;
      fill(noticeSlot, storedNotices(stored));
      noticeSlot.hidden = !noticeSlot.childElementCount;
    }
    countText.textContent = `${number(rows.length)} of ${plural(total, "entry", "entries")} shown.`;
    keptText.textContent = `${plural(stored.entries, "entry", "entries")} kept, ${bytes(stored.bytes)}${stored.oldest ? `, the oldest from ${dateTime(stored.oldest)}` : ""}.`;
    levelChoices(counts, number).forEach(([, label], i) => {
      const item = level.control.options[i];
      if (item.textContent !== label) item.textContent = label;
    });
    for (const row of rows)
      if (row.site_id && row.site_name) seenSite(row.site_id, row.site_name);
    older.hidden = rows.length >= total;
    clearFilters.hidden = !hasFilters(filters);
  };

  const load = async () => {
    turn.abort();
    clearTimeout(timer);
    fill(followSlot);
    const wrong = timesError(filters);
    to.error(wrong);
    if (wrong) return;
    const mine = new AbortController();
    turn = mine;
    list.node.setAttribute("aria-busy", "true");
    try {
      const wanted = toQuery(filters);
      const found = await ask({ ...wanted, limit: PAGE });
      if (mine.signal.aborted) return;
      asked = wanted;
      last = found;
      rows = found.rows;
      if (!list.node.isConnected)
        fill(listSlot, list.node, h("div", null, older));
      list.draw(rows, filters, empty());
      drawAround();
      schedule();
    } catch (err) {
      if (mine.signal.aborted || err.name === "AbortError") return;
      list.node.remove();
      showError(listSlot, err, load);
    } finally {
      if (turn === mine) list.node.removeAttribute("aria-busy");
    }
  };

  const more = async () => {
    const mine = turn;
    paging = true;
    try {
      const found = await ask({
        ...asked,
        limit: PAGE,
        offset: rows.length,
        upto: last.upto,
      });
      if (mine.signal.aborted) return;
      rows = appendRows(rows, found.rows);
      list.update(rows, filters, empty());
      // With nothing new, what is left was deleted meanwhile.
      last = {
        ...last,
        total: found.rows.length ? found.total : rows.length,
      };
      drawAround();
      if (older.hidden)
        list.node.querySelector(".table-wrap")?.focus({ preventScroll: true });
    } finally {
      paging = false;
    }
  };
  const older = button("Load more", () => busy(older, "Loading", slot, more));

  // Following

  const schedule = () => {
    clearTimeout(timer);
    if (filters.follow && !ctx.signal.aborted && !document.hidden)
      timer = setTimeout(refresh, PAUSE);
  };
  const refresh = async () => {
    const mine = turn;
    const stale = () => mine.signal.aborted || !filters.follow || paging;
    try {
      const wanted = toQuery(filters);
      let found = await ask({ ...wanted, limit: PAGE });
      let merged = mergeNewest(rows, found, wanted.since);
      if (!merged) {
        found = await ask({ ...wanted, limit: MOST });
        merged = mergeNewest(rows, found, wanted.since) || found.rows;
      }
      if (!stale()) {
        rows = merged;
        asked = wanted;
        last = found;
        list.update(rows, filters, empty());
        drawAround();
        fill(followSlot);
      }
    } catch (err) {
      if (mine.signal.aborted || err.name === "AbortError") return;
      if (!err.isApi) console.error(err);
      if (!followSlot.childElementCount)
        fill(
          followSlot,
          notice(
            "warning",
            h(
              "p",
              null,
              "New entries cannot be read now. The page keeps trying.",
            ),
          ),
        );
    }
    if (!mine.signal.aborted) schedule();
  };
  document.addEventListener(
    "visibilitychange",
    () => {
      if (document.hidden) clearTimeout(timer);
      else if (filters.follow && last) {
        clearTimeout(timer);
        refresh();
      }
    },
    { signal: ctx.signal },
  );
  ctx.signal.addEventListener("abort", () => {
    clearTimeout(timer);
    turn.abort();
  });

  // Filters

  const changed = () => {
    ctx.setParams(toParams(filters));
    return load();
  };
  const setFollow = (on) => {
    filters.follow = on;
    follow.box.checked = on;
    // The count changes all the time then, which nobody wants read aloud.
    countText.setAttribute("aria-live", on ? "off" : "polite");
  };
  const sortBy = (next) => {
    Object.assign(filters, next);
    order.control.value = `${filters.sort} ${filters.dir}`;
    if (filters.follow && !isNewestFirst(filters)) {
      setFollow(false);
      say("Following stopped, as the newest entries are no longer on top");
    }
    changed();
  };
  const choice = (label, name, options, more) =>
    field(
      label,
      select(options, filters[name], {
        onchange: (event) => {
          filters[name] = event.target.value;
          own.hidden = filters.time !== "own";
          changed();
        },
      }),
      more,
    );
  const moment = (label, name) =>
    field(
      label,
      input({
        type: "datetime-local",
        value: filters[name],
        onchange: (event) => {
          filters[name] = event.target.value.slice(0, 16);
          changed();
        },
      }),
    );
  const level = choice("Level", "level", levelChoices(), { cls: "log-wide" });
  const area = choice("Area", "area", [
    ["", "All areas"],
    ...Object.entries(AREAS),
  ]);
  const site = choice("Site", "site", [
    ["", "All sites"],
    ...(filters.site ? [[filters.site, `Site ${filters.site}`]] : []),
  ]);
  const time = choice("Time", "time", RANGES);
  const run = choice("Run", "run", [
    ["", "All runs"],
    ...(filters.run ? [[filters.run, `Run ${filters.run.slice(0, 8)}`]] : []),
  ]);
  const to = moment("To", "to");
  const own = h(
    "div",
    { class: "filters", hidden: filters.time !== "own" },
    moment("From", "from"),
    to,
  );
  const siteNames = new Map();
  const seenSite = (id, name, sure) => {
    if (siteNames.has(id) && !sure) return;
    siteNames.set(id, name);
    addChoice(site.control, String(id), name);
  };
  let typing = 0;
  const words = field(
    "Find",
    input({
      type: "search",
      value: filters.q,
      maxlength: 200,
      placeholder: "Server, message or other words",
      oninput: (event) => {
        clearTimeout(typing);
        typing = setTimeout(() => {
          filters.q = event.target.value.trim();
          if (!ctx.signal.aborted) changed();
        }, 300);
      },
    }),
    { cls: "field-grow" },
  );
  const clearFilters = button("Clear filters", () => ctx.go("logs"), {
    hidden: true,
  });
  const order = field(
    "Sort by",
    select(
      Object.entries(SORTS).flatMap(
        ([
          key,
          {
            down,
            words: [high, low],
          },
        ]) => {
          const both = [
            [`${key} desc`, high],
            [`${key} asc`, low],
          ];
          return down ? both : both.reverse();
        },
      ),
      `${filters.sort} ${filters.dir}`,
      {
        onchange: (event) => {
          const [sort, dir] = event.target.value.split(" ");
          sortBy({ sort, dir });
        },
      },
    ),
    { cls: "log-order" },
  );
  const follow = check("Follow new entries", {
    checked: filters.follow,
    onchange: (event) => {
      setFollow(event.target.checked);
      if (filters.follow && !isNewestFirst(filters)) {
        sortBy({ sort: "at", dir: "desc" });
        return;
      }
      // The rows stay, also those that were loaded with "Load more".
      ctx.setParams(toParams(filters));
      clearTimeout(timer);
      if (!filters.follow) fill(followSlot);
      else if (list.node.hasAttribute("aria-busy")) return;
      else if (list.node.isConnected) refresh();
      else load();
    },
  });
  setFollow(filters.follow);

  // Files and clearing

  const file = (kind, label) => {
    const item = button(label, () =>
      busy(item, "Making the file", slot, () =>
        download(`/api/logs.${kind}${query(toQuery(filters))}`, `logs.${kind}`),
      ),
    );
    return item;
  };
  const clear = button(
    "Clear log",
    async () => {
      const sure = await confirmDialog(
        "Clear the log?",
        "All entries are deleted, also those that your filters hide. This cannot be undone. The audit trail stays as it is.",
        "Clear log",
        { danger: true },
      );
      if (!sure) return;
      await busy(clear, "Clearing", slot, async () => {
        await del("/api/logs");
        say("Log cleared");
        await load();
      });
    },
    { class: "btn btn-danger" },
  );
  fill(
    ctx.tools,
    file("csv", "Download CSV"),
    file("txt", "Download text"),
    clear,
  );

  fill(
    ctx.root,
    h(
      "div",
      { class: "prose" },
      h(
        "p",
        null,
        "What the app itself did on this computer: runs, calls to your servers, sign-ins and web requests. It names servers and accounts, but holds no passwords. A download has all entries that match your filters.",
      ),
      h("p", { class: "quiet" }, zonesNote([""])),
    ),
    noticeSlot,
    slot,
    h(
      "div",
      { class: "filters" },
      level,
      area,
      site,
      time,
      own,
      run,
      words,
      clearFilters,
    ),
    h(
      "div",
      { class: "panel stack-m" },
      h("div", { class: "log-head" }, follow, order, countText),
      followSlot,
      listSlot,
      keptText,
    ),
  );
  fill(listSlot, loading());
  // The log must stay readable when the database, which knows the sites and runs, is down.
  sites(ctx.signal).then(
    (all) => all.forEach((one) => seenSite(one.id, one.name, true)),
    () => {},
  );
  get("/api/runs?limit=100", ctx.signal).then(
    (all) =>
      all.forEach((one) =>
        addChoice(
          run.control,
          one.id,
          `${dateTime(one.started_at || one.created_at)}, ${one.site_name}`,
        ),
      ),
    () => {},
  );
  await load();
}
