// What the Logs page knows apart from drawing: its filters in the address, the question to the server and its rows.

/** Levels from least to most serious, with the sign each one has on other pages. */
export const LEVELS = {
  debug: { label: "Verbose", icon: "not_applicable" },
  info: { label: "Info", icon: "info" },
  warning: { label: "Warning", icon: "warning" },
  error: { label: "Error", icon: "error" },
};
const LEVEL_ORDER = Object.keys(LEVELS);
const LEVEL_CHOICES = {
  debug: "Everything",
  info: "Information and above",
  warning: "Warnings and errors",
  error: "Errors only",
};

/** In the order of the names too, as the server sorts by the names on the left. */
export const AREAS = {
  app: "App",
  audit: "Audit trail",
  checks: "Checks",
  cloud: "Citrix Cloud",
  database: "Database",
  library: "Libraries",
  monitor: "Monitor service",
  notify: "Notifications",
  probe: "Probes",
  reports: "Reports",
  runs: "Runs",
  schedule: "Schedules",
  signin: "Sign-in",
  smb: "SMB shares",
  web: "Web requests",
  winrm: "WinRM",
};

export const RANGES = [
  ["", "All"],
  ["15m", "Last 15 minutes"],
  ["1h", "Last hour"],
  ["1d", "Last day"],
  ["7d", "Last 7 days"],
  ["own", "From and to"],
];
const MINUTES = { "15m": 15, "1h": 60, "1d": 1440, "7d": 10080 };

/** Columns that can be sorted, whether the first click puts the highest on top, and both orders in words. */
export const SORTS = {
  at: { down: true, words: ["Time, newest first", "Time, oldest first"] },
  level: {
    down: true,
    words: ["Level, worst first", "Level, least serious first"],
  },
  area: { down: false, words: ["Area, Z to A", "Area, A to Z"] },
  site: { down: false, words: ["Site, Z to A", "Site, A to Z"] },
  message: { down: false, words: ["Message, Z to A", "Message, A to Z"] },
  duration: {
    down: true,
    words: ["Took, longest first", "Took, shortest first"],
  },
};

export function nextSort({ sort, dir }, key) {
  const down = sort === key ? dir !== "desc" : SORTS[key].down;
  return { sort: key, dir: down ? "desc" : "asc" };
}

export const isNewestFirst = ({ sort, dir }) => sort === "at" && dir === "desc";

const LOCAL_TIME = /^\d{4}-\d\d-\d\dT\d\d:\d\d/;
const localTime = (text) =>
  LOCAL_TIME.test(text || "") && !Number.isNaN(Date.parse(text))
    ? text.slice(0, 16)
    : "";
const one = (choices, value, otherwise) =>
  Object.hasOwn(choices, value ?? "") ? value : otherwise;

/** Filters from the address. What the address has wrong becomes the usual choice. */
export function readFilters(params) {
  const sort = one(SORTS, params.sort, "at");
  const asked = { asc: "asc", desc: "desc" }[params.dir];
  const own = params.time === "own";
  const filters = {
    level: one(LEVELS, params.level, "debug"),
    area: one(AREAS, params.area, ""),
    site: /^\d+$/.test(params.site || "") ? params.site : "",
    time: own ? "own" : one(MINUTES, params.time, ""),
    from: own ? localTime(params.from) : "",
    to: own ? localTime(params.to) : "",
    run: /^[\da-f-]{1,64}$/i.test(params.run || "") ? params.run : "",
    q: (params.q || "").trim(),
    sort,
    dir: asked || (SORTS[sort].down ? "desc" : "asc"),
  };
  filters.follow = params.follow === "1" && isNewestFirst(filters);
  return filters;
}

/** The address of these filters, without what is the usual choice. */
export const toParams = (filters) => ({
  level: filters.level === "debug" ? "" : filters.level,
  area: filters.area,
  site: filters.site,
  time: filters.time,
  from: filters.time === "own" ? filters.from : "",
  to: filters.time === "own" ? filters.to : "",
  run: filters.run,
  q: filters.q,
  sort: isNewestFirst(filters) ? "" : filters.sort,
  dir: isNewestFirst(filters) ? "" : filters.dir,
  follow: filters.follow ? "1" : "",
});

/** The question to the server. Own times are those of the reader's clock, and the last minute counts in full. */
export function toQuery(filters, now = Date.now()) {
  const moment = (value) => new Date(value).toISOString();
  let since = "";
  let until = "";
  if (filters.time === "own") {
    if (filters.from) since = moment(filters.from);
    if (filters.to) until = moment(Date.parse(filters.to) + 59999);
  } else if (filters.time) {
    since = moment(now - MINUTES[filters.time] * 60000);
  }
  return {
    level: filters.level,
    area: filters.area,
    site_id: filters.site,
    run_id: filters.run,
    since,
    until,
    q: filters.q,
    sort: filters.sort,
    dir: filters.dir,
  };
}

export const timesError = ({ time, from, to }) =>
  time === "own" && from && to && from > to
    ? "The end is before the start."
    : "";

export const hasFilters = (filters) =>
  filters.level !== "debug" ||
  ["area", "site", "time", "run", "q"].some((name) => filters[name]);

/** The choices of level, each with the number of entries it would show. */
export function levelChoices(counts, show = String) {
  return LEVEL_ORDER.map((level, i) => {
    const total = LEVEL_ORDER.slice(i).reduce(
      (sum, name) => sum + (counts?.[name] || 0),
      0,
    );
    return [
      level,
      counts
        ? `${LEVEL_CHOICES[level]} (${show(total)})`
        : LEVEL_CHOICES[level],
    ];
  });
}

/** Adds a next page. An entry that moved to it is not shown twice. */
export function appendRows(rows, page) {
  const known = new Set(rows.map((row) => row.id));
  return rows.concat(page.filter((row) => !known.has(row.id)));
}

export const KEEP = 2000;

/**
 * Puts the newest page on top of the loaded rows, newest first. Returns null when there are entries
 * between the two that neither has, or when loaded entries were deleted.
 */
export function mergeNewest(rows, found, since = "") {
  const start = since ? Date.parse(since) : -Infinity;
  const kept = rows.filter((row) => Date.parse(row.at) >= start);
  const known = new Set(kept.map((row) => row.id));
  const fresh = found.rows.filter((row) => !known.has(row.id));
  const touches = fresh.length < found.rows.length || !kept.length;
  if (!touches || kept.length + fresh.length > found.total) {
    // The page holds all there is: nothing can be missing between.
    return found.rows.length === found.total ? found.rows : null;
  }
  return fresh
    .concat(kept)
    .sort((a, b) => Date.parse(b.at) - Date.parse(a.at) || b.id - a.id)
    .slice(0, Math.max(KEEP, rows.length));
}

/** A long message is cut in the table. The details then have all of it. */
export const brief = (text, most = 200) =>
  text.length > most ? `${text.slice(0, most).trimEnd()}…` : text;

/** A value of the details as one text. */
export function detailText(value) {
  if (value === null || value === undefined || value === "") return "None";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value !== "object") return String(value);
  const parts = Array.isArray(value)
    ? value.map(nested)
    : Object.entries(value).map(
        ([name, item]) => `${detailName(name)}: ${nested(item)}`,
      );
  return parts.join(", ") || "None";
}
const nested = (value) =>
  value && typeof value === "object"
    ? JSON.stringify(value)
    : detailText(value);

export const detailName = (name) => name.replaceAll("_", " ");
