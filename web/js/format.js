// Numbers, sizes and times as people read them. A missing figure is always "Not known", never 0.

export const MISSING = "Not known";
const known = (value) =>
  value !== null && value !== undefined && !Number.isNaN(value);

export function number(value, digits = 0) {
  return known(value)
    ? Number(value).toLocaleString("en-GB", { maximumFractionDigits: digits })
    : MISSING;
}

export const percent = (value, digits = 0) =>
  known(value) ? `${number(value, digits)}%` : MISSING;

export function ms(value) {
  if (!known(value)) return MISSING;
  if (value >= 60000) return `${number(value / 60000, 1)} min`;
  if (value >= 10000) return `${number(value / 1000, 1)} s`;
  return `${number(value, value < 10 ? 1 : 0)} ms`;
}

export const seconds = (value) =>
  known(value) ? `${number(value / 1000, 1)} s` : MISSING;

export function bytes(value) {
  if (!known(value)) return MISSING;
  const sign = value < 0 ? "-" : "";
  let size = Math.abs(value);
  const units = ["bytes", "KB", "MB", "GB", "TB", "PB"];
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }
  return `${sign}${number(size, unit > 2 ? 1 : 0)} ${units[unit]}`;
}

export const plural = (count, one, many = `${one}s`) =>
  `${number(count)} ${count === 1 ? one : many}`;

const formats = new Map();
function formatter(options, zone) {
  const key = JSON.stringify([options, zone]);
  if (!formats.has(key)) {
    try {
      formats.set(
        key,
        new Intl.DateTimeFormat("en-GB", {
          ...options,
          timeZone: zone || undefined,
        }),
      );
    } catch {
      formats.set(key, new Intl.DateTimeFormat("en-GB", options));
    }
  }
  return formats.get(key);
}

const show = (value, options, zone) =>
  value ? formatter(options, zone).format(new Date(value)) : MISSING;
const CLOCK = { hour: "2-digit", minute: "2-digit", hourCycle: "h23" };
export const dateTime = (value, zone) =>
  show(
    value,
    { day: "numeric", month: "short", year: "numeric", ...CLOCK },
    zone,
  );
export const shortTime = (value, zone) =>
  show(
    value,
    { weekday: "short", day: "numeric", month: "short", ...CLOCK },
    zone,
  );
export const exactTime = (value, zone) =>
  show(
    value,
    {
      day: "numeric",
      month: "short",
      year: "numeric",
      ...CLOCK,
      second: "2-digit",
    },
    zone,
  );
/** The clock with milliseconds, for entries that follow each other closely. */
export const preciseClock = (value) =>
  show(value, { ...CLOCK, second: "2-digit", fractionalSecondDigits: 3 });
export const fullDay = (value) =>
  show(value, { day: "numeric", month: "short", year: "numeric" });
export const day = (value, zone) =>
  show(value, { day: "numeric", month: "short" }, zone);
export const weekday = (value, zone) =>
  show(value, { weekday: "short", day: "numeric", month: "short" }, zone);
export const clock = (value, zone) => show(value, CLOCK, zone);

/** The local hour (0 to 23) and a sortable local day of a moment in the site's time zone. */
export function localParts(value, zone) {
  const parts = Object.fromEntries(
    formatter(
      { year: "numeric", month: "2-digit", day: "2-digit", ...CLOCK },
      zone,
    )
      .formatToParts(new Date(value))
      .map((part) => [part.type, part.value]),
  );
  return {
    day: `${parts.year}-${parts.month}-${parts.day}`,
    hour: Number(parts.hour) % 24,
    minute: Number(parts.minute),
  };
}

/** The browser's own time zone, or an empty text when it does not say. */
export function browserZone() {
  const zone = new Intl.DateTimeFormat().resolvedOptions().timeZone;
  return !zone || zone === "Etc/Unknown" ? "" : zone;
}

export const zoneTitle = (zone) => zone.replaceAll("_", " ");

/** A zone to show after a time, or nothing when the times are those of the reader's own clock. */
export function zoneNote(zone) {
  if (!zone) return "";
  try {
    const { timeZone } = new Intl.DateTimeFormat("en-GB", {
      timeZone: zone,
    }).resolvedOptions();
    return timeZone === browserZone() ? "" : ` (${zoneTitle(zone)})`;
  } catch {
    return ""; // The times above fall back to the browser's zone too.
  }
}

/** A sentence that names the zone of all these times, or nothing when they are in more than one. */
export function zonesNote(zones) {
  const all = [...new Set(zones.map((zone) => zone || browserZone()))];
  return all.length === 1 && all[0] ? `Times are in ${zoneTitle(all[0])}.` : "";
}

export function ago(value) {
  if (!value) return MISSING;
  const minutes = Math.round((Date.now() - new Date(value)) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${plural(minutes, "minute")} ago`;
  if (minutes < 48 * 60)
    return `${plural(Math.round(minutes / 60), "hour")} ago`;
  return `${plural(Math.round(minutes / 1440), "day")} ago`;
}

export function lasted(start, end) {
  if (!start) return "Not started";
  const total = Math.max(
    0,
    Math.round((new Date(end || Date.now()) - new Date(start)) / 1000),
  );
  if (total < 60) return plural(total, "second");
  if (total < 3600) return `${Math.floor(total / 60)} min ${total % 60} s`;
  return `${Math.floor(total / 3600)} h ${Math.floor((total % 3600) / 60)} min`;
}

/** Where a result is about. Some names have parts, such as a machine, a time and a user. A time in another zone says so. */
export const place = (entity, zone) =>
  String(entity || "")
    .split("|")
    .filter(Boolean)
    .map((part) =>
      /^\d{4}-\d\d-\d\dT\d\d:\d\d/.test(part)
        ? `${dateTime(part, zone)}${zoneNote(zone)}`
        : part,
    )
    .join(", ");
