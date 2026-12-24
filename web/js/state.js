// What several pages need: the server's lists, the sites, and which site was looked at last.

import { get } from "./api.js";
import { STATUS_ORDER, h, icon, STATUS, field, select } from "./dom.js";
import { number } from "./format.js";

let metaPromise;
export function meta() {
  metaPromise ||= get("/api/meta").catch((err) => {
    metaPromise = null;
    throw err;
  });
  return metaPromise;
}

export const sites = (signal) => get("/api/sites", signal);

const LAST = "citrix-health.site";
export function lastSite() {
  try {
    return sessionStorage.getItem(LAST) || "";
  } catch {
    return "";
  }
}
export function rememberSite(id) {
  try {
    sessionStorage.setItem(LAST, String(id));
  } catch {
    // Only a convenience.
  }
}

/** The site named in the address, else the last one looked at, else the first. */
export function pickSite(list, wanted) {
  const by = (id) => list.find((site) => String(site.id) === String(id));
  const site = by(wanted) || by(lastSite()) || list[0];
  if (site) rememberSite(site.id);
  return site;
}

export function siteField(list, site, onchange) {
  const control = select(
    list.map((one) => [
      String(one.id),
      one.kind === "demo" ? `${one.name} (sample data)` : one.name,
    ]),
    String(site.id),
    { onchange: (event) => onchange(event.target.value) },
  );
  return field("Site", control);
}

export const RUN_STATUS = {
  queued: { label: "Waiting to start", icon: "info" },
  running: { label: "Running", icon: "info" },
  done: { label: "Finished", icon: "ok" },
  done_with_unknowns: { label: "Finished, some not known", icon: "unknown" },
  failed: { label: "Failed", icon: "error" },
  cancelled: { label: "Cancelled", icon: "unknown" },
  interrupted: { label: "Interrupted", icon: "unknown" },
};
export const isActive = (run) =>
  run.status === "queued" || run.status === "running";

/** True when every chosen pack had its turn. */
export const isComplete = (run) =>
  run.status === "done" || run.status === "done_with_unknowns";

/** What a run says about the site, worst first. A run that did not finish never looks healthy. */
export function verdict(run) {
  if (!run) return { status: "unknown", text: "Not checked yet" };
  if (isActive(run))
    return { status: "info", text: RUN_STATUS[run.status].label };
  const counts = run.counts || {};
  if (counts.error) return { status: "error", text: "Problems found" };
  if (["failed", "cancelled", "interrupted"].includes(run.status)) {
    return {
      status: "unknown",
      text: `${RUN_STATUS[run.status].label}, so not known`,
    };
  }
  if (counts.warning) return { status: "warning", text: "Warnings found" };
  if (counts.unknown || run.status === "done_with_unknowns")
    return { status: "unknown", text: "Some checks could not be read" };
  if (counts.ok) return { status: "ok", text: "No problems found" };
  return { status: "unknown", text: "Nothing was judged" };
}

export function counts(values, wanted = STATUS_ORDER) {
  const shown = wanted.filter((status) => values?.[status]);
  if (!shown.length) return h("span", { class: "quiet" }, "No results");
  return h(
    "ul",
    { class: "counts" },
    shown.map((status) =>
      h(
        "li",
        null,
        icon(status),
        h("b", null, number(values[status])),
        ` ${values[status] === 1 ? STATUS[status].one : STATUS[status].many}`,
      ),
    ),
  );
}

export const sampleMark = (kind) =>
  kind === "demo" ? h("span", { class: "sample" }, "Sample data") : null;

/** Order of the packs on every page, in the words people use for the parts of a Citrix service. */
export const PACK_GROUPS = [
  [
    "Citrix site",
    [
      "site",
      "controllers",
      "connectors",
      "storefront",
      "licensing",
      "catalogs",
      "groups",
      "failures",
      "hypervisors",
    ],
  ],
  ["Machines and sessions", ["vda-single", "vda-multi", "stuck", "protocol"]],
  [
    "Citrix Provisioning",
    ["pvs-farm", "pvs-servers", "pvs-vdisks", "pvs-targets"],
  ],
  ["User profiles", ["profiles"]],
  ["Speed", ["network", "logons", "hosts"]],
  ["This app", ["output"]],
];

export function groupPacks(packs) {
  const left = new Map(packs.map((pack) => [pack.id, pack]));
  const groups = PACK_GROUPS.map(([title, ids]) => [
    title,
    ids.map((id) => left.get(id)).filter(Boolean),
  ]);
  for (const [, ids] of PACK_GROUPS) ids.forEach((id) => left.delete(id));
  if (left.size) groups.push(["Other checks", [...left.values()]]);
  return groups.filter(([, list]) => list.length);
}
