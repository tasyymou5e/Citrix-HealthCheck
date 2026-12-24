// What results mean: what changed, which session a number is, and which lines come first.

import { STATUS, STATUS_ORDER } from "./dom.js";
import { number, place, plural } from "./format.js";

const isBad = (status) => status === "error" || status === "warning";
const isFine = (status) => status === "ok" || status === "info";
const keyOf = (item) => `${item.check_id}\n${item.entity}`;

/** The groups of a comparison, most important first: [name, badge, title]. */
export const CHANGES = [
  ["fresh", "error", "New or worse"],
  ["lost", "unknown", "Was a problem, now not known"],
  ["unread", "unknown", "Newly not known"],
  ["eased", "warning", "Less serious than before"],
  ["solved", "ok", "No longer a problem"],
  ["read", "ok", "Was not known, now read"],
  ["gone", "unknown", "Was a problem, no longer checked"],
  ["unasked", "info", "Problems or not known, in packs that were not run then"],
];

/** The group of one change. Either status is undefined when that run does not have the result. */
function groupOf(was, now) {
  if (was === now) return null;
  if (isBad(now))
    return was === "error" && now === "warning" ? "eased" : "fresh";
  if (now === "unknown") return isBad(was) ? "lost" : "unread";
  if (isBad(was)) return isFine(now) ? "solved" : "gone";
  return was === "unknown" && isFine(now) ? "read" : "other";
}

/** What is different from an earlier run. "Not known" never counts as solved. */
export function compare(now, before) {
  const old = new Map(before.results.map((item) => [keyOf(item), item]));
  const packs = new Set(before.packs);
  const seen = new Set();
  const found = Object.fromEntries(CHANGES.map(([name]) => [name, []]));
  const change = new Map();
  let other = 0;
  const put = (group, item) => {
    if (group === "other") other += 1;
    else if (group) found[group].push(item);
  };
  for (const item of now.results) {
    const key = keyOf(item);
    seen.add(key);
    if (!packs.has(item.pack)) {
      change.set(item, "Not checked before");
      if (isBad(item.status) || item.status === "unknown")
        found.unasked.push(item);
      continue;
    }
    const was = old.get(key)?.status;
    change.set(
      item,
      !was
        ? "New here"
        : was === item.status
          ? "Same"
          : `Was ${STATUS[was].label.toLowerCase()}`,
    );
    put(groupOf(was, item.status), item);
  }
  for (const [key, item] of old)
    if (!seen.has(key) && now.packs.includes(item.pack))
      put(groupOf(item.status, undefined), item);
  return { ...found, other, change };
}

// Citrix names a session by a number, or in Citrix Cloud by a long code.
const SESSION_ID = /^(?:\d+|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/i;
const isSession = (item) =>
  ["stuck", "protocol"].includes(item.pack) && SESSION_ID.test(item.entity);

/** Who has each session and on which machine, from the results of the same run. */
export function sessionNames(results) {
  const names = new Map();
  for (const item of results) {
    if (!isSession(item) || item.status === "unknown") continue;
    if (item.check_id !== "STK-07" && item.check_id !== "STK-10") continue;
    if (!names.has(item.entity)) names.set(item.entity, {});
    const one = names.get(item.entity);
    // While a run is going there is only the text of a result.
    const text = item.text === "None" ? "" : item.text;
    if (item.check_id === "STK-07") one.machine = item.value ?? text;
    else
      one.user = item.value
        ? item.value.user || item.value.brokering_user
        : text.split(" (")[0];
  }
  return names;
}

/** Where a result is about. The number of a session says little, so its user and machine come with it. */
export function where(item, names, zone) {
  if (!isSession(item)) return place(item.entity, zone);
  const { user, machine } = names?.get(item.entity) || {};
  return `session ${item.entity}${user ? ` of ${user}` : ""}${machine ? ` on ${machine}` : ""}`;
}

const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);

/** The same at the start of a line. Names of servers and people keep their own first letter. */
export function whereTitle(item, names, zone) {
  const text = where(item, names, zone);
  return isSession(item) ? capital(text) : text;
}

const worst = (items) =>
  [...items].sort(
    (a, b) => STATUS_ORDER.indexOf(a.status) - STATUS_ORDER.indexOf(b.status),
  );
const MANY = {
  error: "with errors",
  warning: "with warnings",
  unknown: "not fully known",
};

/** The problems of a run as lines to read: one for each check, and one for each session. */
export function problemLines(problems, names, zone) {
  const checks = new Map();
  const sessions = new Map();
  for (const item of problems) {
    const [groups, key] = isSession(item)
      ? [sessions, item.entity]
      : [checks, `${item.status} ${item.check_id}`];
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  }
  const lines = [...checks.values()].map((some) => {
    const [first] = some;
    const one = some.length === 1;
    const at = where(first, names, zone);
    return {
      status: first.status,
      count: some.length,
      title: `${first.title}${one && at ? ` on ${at}` : ""}`,
      text: one
        ? first.text
        : `${number(some.length)} places, such as ${at || "the site"}: ${first.text}`,
      statuses: [first.status],
      search: first.title,
    };
  });

  const single = [...sessions.values()].map((some) => {
    const items = worst(some);
    const user = names?.get(items[0].entity)?.user;
    const said = items.slice(0, 3).map((item) => {
      // The user is in the title already.
      const text =
        user && item.text.startsWith(`${user}: `)
          ? item.text.slice(user.length + 2)
          : item.text;
      return `${item.title}: ${text.replace(/\.$/, "")}`;
    });
    if (items.length > 3) said.push(`And ${number(items.length - 3)} more`);
    return {
      status: items[0].status,
      count: 1,
      title: whereTitle(items[0], names, zone),
      text: said.join(". "),
      statuses: [...new Set(items.map((item) => item.status))],
      search: items[0].entity,
      pack: items[0].pack,
      first: said[0],
    };
  });
  if (single.length <= 3) return lines.concat(single);
  // A long list of sessions would push everything else off the page.
  for (const status of Object.keys(MANY)) {
    const some = single.filter((line) => line.status === status);
    if (!some.length) continue;
    const packs = new Set(some.map((line) => line.pack));
    lines.push({
      status,
      count: some.length,
      title: `${plural(some.length, "session")} ${MANY[status]}`,
      text: `Such as ${some[0].title.replace(/^S/, "s")}. ${some[0].first}`,
      statuses: [status],
      pack: packs.size === 1 ? some[0].pack : "",
      search: "session",
    });
  }
  return lines;
}

/** The three findings of the trends, by the name the server gives them. */
export const AREAS = {
  network: "Session response",
  logons: "Logons",
  hosts: "Hosts",
};
const FINDING = {
  ok: ["ok", "Not slow"],
  problem: ["warning", "Slow"],
  unknown: ["unknown", "Not known"],
  not_enough_data: ["unknown", "Not enough readings"],
  not_set_up: ["unknown", "Not set up"],
};
const SLOW = {
  host: "Slow: session hosts",
  network: "Slow: network",
  mixed: "Slow: both",
};

/** The badge of a finding: [status, text]. Only slow sessions have a cause that is worth naming there. */
export function findingLabel(finding, area) {
  const [status, text] = FINDING[finding?.status] || FINDING.unknown;
  const cause = area === "network" && finding?.status === "problem";
  return [status, (cause && SLOW[finding.cause]) || text];
}

/** The field a message of the server is about, and the rest of the message. It starts with the field's label. */
export function namedField(message, labels) {
  const at = message.indexOf(": ");
  const rest = message.slice(at + 2).trim();
  if (at < 1 || !rest) return null;
  const name = message.slice(0, at).toLowerCase();
  const label = labels.find((one) => one.toLowerCase() === name);
  // A value the reader typed keeps its own first letter.
  const value = /^(?!(that|a) ).+ is not /i.test(rest);
  return label ? [label, value ? rest : capital(rest)] : null;
}

const isDay = (text) =>
  /^\d{4}-\d\d-\d\d$/.test(text) && !Number.isNaN(Date.parse(text));

/** What is wrong with a first and a last day, each as "2026-01-31": [error, error]. */
export function dateErrors(from, to) {
  return [
    isDay(from) ? "" : "Choose the first day.",
    !isDay(to)
      ? "Choose the last day."
      : isDay(from) && from > to
        ? "The last day is before the first day."
        : "",
  ];
}
