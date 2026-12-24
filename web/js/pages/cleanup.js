// Clean up: look first, choose what to clean, clean it, and see what became of every item.

import { download, get, post } from "../api.js";
import {
  badge,
  busy,
  button,
  check,
  details,
  dialog,
  field,
  fill,
  form,
  h,
  input,
  notice,
  radios,
  select,
  showError,
  table,
} from "../dom.js";
import { bytes, dateTime, number, plural } from "../format.js";
import { runEnded } from "../identity.js";
import { link } from "../main.js";
import { signIn } from "../signin.js";
import { pickSite, sampleMark, siteField, sites } from "../state.js";

const KINDS = {
  caches: {
    help: "Empties browser, Teams and temporary folders inside Citrix profiles. The programs make them again.",
    what: "cache",
  },
  orphans: {
    help: "Finds Citrix profiles whose account is disabled or gone and that nobody has used for a long time.",
    what: "profile",
  },
  containers: {
    help: "Gives the unused space inside FSLogix containers back to the file server. Nothing inside is deleted.",
    what: "container",
  },
};
const STATE = {
  ready: ["ok", "Can be cleaned"],
  kept: ["info", "Left alone"],
  unknown: ["unknown", "Not known"],
};
const RESULT = {
  working: ["info", "Working"],
  done: ["ok", "Done"],
  partly: ["warning", "Partly done"],
  skipped: ["info", "Left alone"],
  failed: ["error", "Failed"],
};
const STATUS = {
  previewing: ["info", "Looking"],
  ready: ["info", "Preview"],
  cleaning: ["info", "Cleaning"],
  done: ["ok", "Finished"],
  cancelled: ["warning", "Cancelled"],
  failed: ["error", "Failed"],
  interrupted: ["warning", "Interrupted"],
};
const POLL = 1500;
const active = (job) => ["previewing", "cleaning"].includes(job.status);
const mark = ([status, text]) => badge(status, text);

export async function render(ctx) {
  if (ctx.part) return showJob(ctx);
  const list = await sites(ctx.signal);
  if (!list.length) {
    fill(
      ctx.root,
      h("p", { class: "lead" }, "Add a site with its profile shares first."),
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
  const [options, jobs] = await Promise.all([
    get(`/api/cleanup/options?site_id=${site.id}`, ctx.signal),
    get(`/api/cleanup?site_id=${site.id}`, ctx.signal),
  ]);
  fill(
    ctx.root,
    h(
      "div",
      { class: "filters" },
      siteField(list, site, (id) => ctx.go("cleanup", null, { site: id })),
      sampleMark(site.kind),
    ),
    h(
      "p",
      { class: "lead" },
      options.sample
        ? "This is sample data, so nothing is changed anywhere. On a real site this page deletes files on your file servers."
        : "This is the only page that changes something on your servers. A preview comes first and only reads. Nothing is cleaned until you choose it and confirm.",
    ),
    starter(ctx, site, options),
    earlier(site, jobs),
    keepOut(ctx, site, options),
  );
}

// A refused password is forgotten under "Working as", see showJob.
const started = ({ id }) => ({ id, cleanup: id });

// A new preview ----------------------------------------------------------------
function starter(ctx, site, options) {
  const slot = h("div");
  const fields = h("div", { class: "stack-m" });
  const out = h("div");
  const who = options.sample
    ? null
    : signIn(site, { windows: true, cloud: false });
  const go = h(
    "button",
    { type: "submit", class: "btn btn-main" },
    "Look for what can be cleaned",
  );
  let read;
  const kinds = radios(
    "What to clean",
    options.kinds.map((kind) => [kind.id, kind.title, KINDS[kind.id].help]),
    options.kinds.find((kind) => kind.shares.length)?.id || "caches",
    () => show(),
  );

  function show() {
    const kind = options.kinds.find((one) => one.id === kinds.value);
    const why = hindrance(site, options, kind);
    go.disabled = Boolean(why);
    fill(out);
    if (why) {
      fill(
        fields,
        notice(
          "warning",
          why,
          h(
            "a",
            { class: "btn btn-small", href: link("sites", site.id) },
            "Open the site's settings",
          ),
        ),
      );
      return;
    }
    const share = field(
      "Profile share",
      select(
        kind.shares.map((one) => [one.path, one.path]),
        kind.shares[0].path,
      ),
    );
    const own = { caches, orphans, containers }[kind.id](options);
    read = () => ({
      site_id: site.id,
      kind: kind.id,
      root_path: share.control.value,
      settings: own.read(),
    });
    fill(fields, share, own.nodes);
  }
  show();

  async function start() {
    const send = (windows) =>
      post("/api/cleanup/preview", { ...read(), windows }).then(started);
    await busy(go, "Starting", out, async () => {
      const said = who
        ? await who.send(({ windows }) => send(windows))
        : await send(null);
      if (said) ctx.go("cleanup", said.id);
    });
  }
  fill(
    slot,
    form(
      start,
      { class: "panel stack-m" },
      h("h2", null, "New clean-up"),
      kinds,
      fields,
      who?.node,
      who
        ? h(
            "p",
            { class: "help" },
            "To clean, the account needs the right to change and delete files on the share. To shrink containers it must be an administrator of the file server.",
          )
        : null,
      h("div", { class: "actions" }, go),
      out,
    ),
  );
  return slot;
}

function hindrance(site, options, kind) {
  if (!kind.shares.length)
    return kind.id === "containers"
      ? "This site has no share for FSLogix profiles. Add it in the site's settings."
      : "This site has no share for Citrix profiles. Add it in the site's settings.";
  if (kind.id === "orphans" && !options.sample && !options.domain_controller)
    return "Enter a domain controller in the site's settings first. The app asks it which accounts still exist.";
  return null;
}

function caches(options) {
  const boxes = options.caches.map((one) =>
    check(
      one.title,
      { value: one.id, checked: true },
      one.folders
        .map((path) => path.split("\\").slice(2).join("\\"))
        .join(", "),
    ),
  );
  return {
    nodes: h("fieldset", null, h("legend", null, "Folders to empty"), boxes),
    read: () => ({
      caches: boxes.filter((b) => b.box.checked).map((b) => b.box.value),
    }),
  };
}

function orphans() {
  const days = field(
    "Not used for at least",
    input({ type: "number", min: 30, max: 3650, value: 90, required: true }),
    { help: "Days, from 30 to 3,650." },
  );
  const action = radios(
    "What to do with them",
    [
      [
        "archive",
        "Move to an archive folder",
        "They go to _Archived-profiles on the same share and can be moved back. This frees no space.",
      ],
      ["delete", "Delete for good", "They cannot be brought back."],
    ],
    "archive",
  );
  return {
    nodes: [days, action],
    read: () => ({
      inactive_days: Number(days.control.value),
      action: action.value,
    }),
  };
}

function containers() {
  const least = field(
    "Only containers of at least",
    input({
      type: "number",
      min: 1,
      max: 2048,
      step: "any",
      value: 5,
      required: true,
    }),
    { help: "GB. Small containers have little to give back." },
  );
  return {
    nodes: [
      least,
      notice(
        "warning",
        "Shrink containers outside working hours. A person whose container is being shrunk cannot sign in until it is done, and one container can take many minutes.",
      ),
    ],
    read: () => ({ least_gb: Number(least.control.value) }),
  };
}

// Earlier clean-ups --------------------------------------------------------------
function earlier(site, jobs) {
  const zone = site.config.timezone;
  return h(
    "section",
    { class: "panel stack-m" },
    h("h2", null, "Earlier clean-ups"),
    table(
      "Earlier clean-ups",
      [
        {
          key: "created_at",
          label: "Started",
          cell: (job) =>
            h(
              "a",
              { href: link("cleanup", job.id) },
              dateTime(job.created_at, zone),
            ),
        },
        { key: "title", label: "What" },
        { key: "root_path", label: "Share", cls: "cell-name" },
        {
          key: "status",
          label: "Status",
          cell: (job) => mark(STATUS[job.status]),
        },
        {
          key: "done",
          label: "Cleaned",
          num: true,
          cell: (job) =>
            job.started_at
              ? `${number(job.done + job.partly)} of ${number(job.chosen)}`
              : "Nothing yet",
        },
        {
          key: "freed",
          label: "Freed",
          num: true,
          cell: (job) => (job.started_at ? bytes(job.freed) : ""),
        },
      ],
      jobs,
      { empty: "Nothing has been looked at or cleaned on this site yet." },
    ),
  );
}

// Keeping caches out --------------------------------------------------------------
function keepOut(ctx, site, options) {
  const slot = h("div");
  const save = (name, label) => {
    const btn = button(label, () =>
      busy(btn, "Downloading", slot, () =>
        download(`/api/cleanup/files/${name}`, name),
      ),
    );
    return btn;
  };
  return h(
    "section",
    { class: "panel stack-m" },
    h("h2", null, "Keep caches from coming back"),
    h(
      "p",
      null,
      "An emptied cache fills up again unless it is left out of the profile. Test these files with a few people before everybody gets them.",
    ),
    h(
      "div",
      { class: "actions" },
      save("redirections.xml", "Download redirections.xml for FSLogix"),
      save(
        "citrix-profile-exclusions.txt",
        "Download exclusions for Citrix profiles",
      ),
    ),
    slot,
    h(
      "p",
      { class: "help" },
      "FSLogix: put redirections.xml in a folder that everybody can read and name that folder in the policy “Provide RedirXML file to customize redirections”. Citrix: add the lines to the policy “Exclusion list - directories”.",
    ),
    options.sample || !options.session_hosts ? null : readiness(ctx, site),
    h(
      "p",
      null,
      h(
        "a",
        { href: link("guidance", "fslogix") },
        "Check FSLogix itself with the FsLogix.Health tool",
      ),
    ),
  );
}

function readiness(ctx, site) {
  const out = h("div");
  const who = signIn(site, { windows: true, cloud: false });
  const go = button("Check session hosts", () =>
    busy(go, "Checking", out, async () => {
      const said = await who.send(({ windows }) =>
        post("/api/cleanup/readiness", { site_id: site.id, windows }),
      );
      if (said && !ctx.signal.aborted) fill(out, hosts(said));
    }),
  );
  return details(
    "Can FSLogix shrink containers by itself?",
    h(
      "div",
      { class: "stack-m" },
      h(
        "p",
        null,
        "From version 2210, FSLogix shrinks a container at sign-out. This checks the session hosts in the site's settings for what it needs. It only reads.",
      ),
      who.node,
      h("div", { class: "actions" }, go),
      out,
    ),
  );
}

/** The setting counts only where the FSLogix version can do it. */
function shrinks(row, setting) {
  const [major, minor] = String(row.values.version?.value || "")
    .split(".")
    .map(Number);
  if (!(major > 0)) return "Not known, because the version is not known";
  // Version 2210 calls itself 2.9.8361
  const old =
    major >= 1000
      ? major < 2210
      : major < 2 ||
        (major === 2 && minor < 9) ||
        (major === 2 &&
          minor === 9 &&
          Number(String(row.values.version.value).split(".")[2]) < 8361);
  if (old) return mark(["warning", "Not in this version"]);
  if (setting === 0) return mark(["error", "Turned off"]);
  return mark(["ok", setting == null ? "On by default" : "On"]);
}

function hosts(said) {
  const value = (row, key, words) => {
    const found = row.values?.[key];
    if (!found) return row.error ? "" : "Not known";
    if (found.error) return `Not known: ${found.error}`;
    return words(found.value);
  };
  const service = (v) =>
    v == null
      ? mark(["error", "Missing"])
      : v === "Disabled"
        ? mark(["error", "Disabled"])
        : mark(["ok", v]);
  return [
    table(
      "What FSLogix needs to shrink containers",
      [
        { key: "host", label: "Session host", cls: "cell-name" },
        {
          key: "version",
          label: "FSLogix version",
          cell: (r) => r.error || value(r, "version", (v) => v || "Not known"),
        },
        {
          key: "defrag",
          label: "Optimize drives service",
          cell: (r) => value(r, "service:defragsvc", service),
        },
        {
          key: "smphost",
          label: "Storage Spaces service",
          cell: (r) => value(r, "service:smphost", service),
        },
        {
          key: "compact",
          label: "Shrinking at sign-out",
          cell: (r) => value(r, "compact_disk", (v) => shrinks(r, v)),
        },
        {
          key: "log",
          label: "Newest FSLogix log",
          cell: (r) =>
            value(r, "log", (v) =>
              v
                ? `${plural(v.matches, "line")} about shrinking, ${plural(v.errors, "error")}`
                : "No log there",
            ),
        },
      ],
      said.hosts,
    ),
    said.hosts
      .filter((row) => row.values?.compact_disk_elsewhere?.value)
      .map((row) =>
        notice(
          "warning",
          `${row.host}: VHDCompactDisk is set in ${row.values.compact_disk_elsewhere.value}. It has no effect there. FSLogix reads it only from HKLM\\SOFTWARE\\FSLogix\\Apps.`,
        ),
      ),
    h(
      "p",
      { class: "help" },
      "If a service is disabled or missing, set defragsvc (Optimize drives) and smphost (Microsoft Storage Spaces SMP) to Manual by Group Policy. This page does not change settings on servers.",
    ),
    said.left_out
      ? h("p", { class: "help" }, `${plural(said.left_out, "host")} left out.`)
      : null,
  ];
}

// One clean-up --------------------------------------------------------------------
async function showJob(ctx) {
  const slot = h("div", { class: "stack-m" });
  fill(ctx.root, slot);
  const path = `/api/cleanup/${encodeURIComponent(ctx.part)}`;
  const first = await get(path, ctx.signal);
  const site = (await sites(ctx.signal)).find((s) => s.id === first.site_id);
  ctx.title(first.title);
  let shown = "";
  const lost = h("div");
  const show = (job) => {
    fill(lost);
    // While it works only the number moves, so that the page does not jump under a reader.
    const now = `${job.status}|${job.stopping}|${job.done + job.partly + job.skipped + job.failed}`;
    if (now !== shown || !active(job)) {
      const focused = slot.contains(document.activeElement)
        ? document.activeElement.textContent
        : null;
      const top = window.scrollY;
      fill(slot, lost, view(ctx, site, job, path, again));
      if (focused)
        [...slot.querySelectorAll("button, a")]
          .find((one) => one.textContent === focused)
          ?.focus({ preventScroll: true });
      window.scrollTo(0, top);
    }
    const line = slot.querySelector("[data-progress]");
    if (line)
      line.textContent = job.stopping
        ? job.kind === "containers" && job.status === "cleaning"
          ? "Cancelling. The container in hand is finished first, which can take many minutes…"
          : "Cancelling…"
        : `${job.progress || "Working"}…`;
    shown = now;
    clearTimeout(timer);
    if (active(job)) timer = setTimeout(again, POLL);
    else runEnded(job.id, job.message || "");
  };
  let timer;
  const again = async () => {
    if (ctx.signal.aborted) return;
    try {
      show(await get(path, ctx.signal));
    } catch (err) {
      if (ctx.signal.aborted) return;
      if (err.status === 404) return showError(slot, err);
      // Only the page lost sight of it, so what was last known stays
      if (!lost.firstChild)
        fill(
          lost,
          notice(
            "warning",
            "The connection was lost. The clean-up goes on without this page. Trying again.",
          ),
        );
      clearTimeout(timer);
      timer = setTimeout(again, POLL * 3);
    }
  };
  show(first);
}

function view(ctx, site, job, path, again) {
  const zone = site?.config.timezone;
  const cleaned = Boolean(job.started_at);
  const out = h("div");
  const stop = button("Cancel", () =>
    busy(stop, "Cancelling", out, async () => {
      const said = await post(`${path}/cancel`);
      if (!said.cancelled)
        fill(
          out,
          notice("info", "It had already finished, so nothing was cancelled."),
        );
      await again();
    }),
  );
  const save = button("Download as CSV", () =>
    busy(save, "Downloading", out, () =>
      download(`${path}/csv`, "cleanup.csv"),
    ),
  );
  return [
    h(
      "div",
      { class: "filters" },
      mark(STATUS[job.status]),
      sampleMark(job.sample ? "demo" : ""),
      h("span", { class: "cell-name" }, job.root_path),
      h("span", { class: "quiet" }, dateTime(job.created_at, zone)),
    ),
    active(job)
      ? h("p", { class: "loading", role: "status", "data-progress": "" })
      : null,
    job.message && !active(job)
      ? notice(job.status === "failed" ? "error" : "warning", job.message)
      : null,
    job.notes.map((text) => notice("warning", text)),
    job.expired
      ? notice(
          "warning",
          "This preview is more than 24 hours old, so it can no longer be used. Make a new one.",
        )
      : job.good_until && job.ready
        ? h(
            "p",
            { class: "help" },
            `Good until ${dateTime(job.good_until, zone)}.`,
          )
        : null,
    figures(job, cleaned),
    h(
      "div",
      { class: "actions" },
      active(job) ? (job.stopping ? null : stop) : save,
      h(
        "a",
        { class: "btn", href: link("cleanup", null, { site: job.site_id }) },
        "Back to all clean-ups",
      ),
    ),
    out,
    job.status === "previewing"
      ? null
      : job.status === "ready" && job.ready && !job.expired
        ? chooser(ctx, site, job, path, zone)
        : items(job, zone, cleaned),
  ];
}

function figures(job, cleaned) {
  const all = cleaned
    ? [
        [
          `${number(job.done + job.partly)} of ${number(job.chosen)}`,
          "Cleaned",
        ],
        [bytes(job.freed), "Freed"],
        [number(job.skipped), "Left alone"],
        [number(job.failed), "Failed"],
      ]
    : [
        [number(job.ready), "Can be cleaned"],
        [
          bytes(job.ready_bytes || 0),
          job.kind === "containers"
            ? "Size of these containers"
            : "Size of these",
        ],
        [number(job.kept), "Left alone"],
        [number(job.unknown), "Not known"],
      ];
  return h(
    "dl",
    { class: "figures" },
    all.map(([value, label]) =>
      h("div", { class: "figure" }, h("dt", null, label), h("dd", null, value)),
    ),
  );
}

const cut = (job) =>
  job.items > job.shown
    ? h(
        "p",
        { class: "help" },
        `The first ${number(job.shown)} of ${number(job.items)} are shown. The CSV file has all of them.`,
      )
    : null;

function columns(job, zone, cleaned) {
  return [
    {
      key: "path",
      label: job.kind === "containers" ? "Container" : "Profile folder",
      cls: "cell-name",
    },
    { key: "state", label: "Preview", cell: (row) => mark(STATE[row.state]) },
    { key: "reason", label: "Why", cls: "cell-words" },
    {
      key: "bytes",
      label: "Size",
      num: true,
      cell: (row) => (row.bytes == null ? "" : bytes(row.bytes)),
    },
    {
      key: "last_write",
      label: "Last written",
      cell: (row) => (row.last_write ? dateTime(row.last_write, zone) : ""),
    },
    ...(cleaned
      ? [
          {
            key: "result",
            label: "Result",
            cell: (row) =>
              row.result
                ? mark(RESULT[row.result])
                : row.chosen
                  ? "Not done"
                  : "Not chosen",
          },
          { key: "result_text", label: "What happened", cls: "cell-words" },
          {
            key: "freed",
            label: "Freed",
            num: true,
            cell: (row) => (row.freed == null ? "" : bytes(row.freed)),
          },
        ]
      : []),
  ];
}

const items = (job, zone, cleaned) => [
  table("Items", columns(job, zone, cleaned), job.list, {
    empty: "Nothing was found.",
  }),
  cut(job),
];

function chooser(ctx, site, job, path, zone) {
  const chosen = new Set();
  const boxes = new Map();
  const sizes = new Map(job.list.map((row) => [row.n, row.bytes || 0]));
  const count = h("p", { role: "status" });
  const out = h("div");
  const go = button("", () => confirm(ctx, site, job, path, [...chosen]), {
    class: "btn btn-danger",
  });
  const word = job.verb.charAt(0).toUpperCase() + job.verb.slice(1);
  const update = () => {
    const unseen = [...chosen].some((n) => !sizes.has(n));
    const size = [...chosen].reduce((sum, n) => sum + (sizes.get(n) || 0), 0);
    count.textContent = chosen.size
      ? `${plural(chosen.size, KINDS[job.kind].what)} chosen${unseen ? "" : `, ${bytes(size)}`}.`
      : "Nothing is chosen yet.";
    go.textContent = chosen.size ? `${word} ${number(chosen.size)}…` : word;
    go.disabled = !chosen.size;
    all.box.checked = chosen.size === job.ready_ns.length;
    all.box.indeterminate = chosen.size > 0 && !all.box.checked;
  };
  const all = check(
    `Choose all ${number(job.ready_ns.length)} that can be cleaned`,
    {
      onchange: (event) => {
        chosen.clear();
        if (event.target.checked) job.ready_ns.forEach((n) => chosen.add(n));
        for (const [n, box] of boxes) box.checked = chosen.has(n);
        update();
      },
    },
  );
  const pick = (row) => {
    if (row.state !== "ready") return "";
    const box = h("input", {
      type: "checkbox",
      "aria-label": `Choose ${row.path}`,
      onchange: (event) => {
        if (event.target.checked) chosen.add(row.n);
        else chosen.delete(row.n);
        update();
      },
    });
    boxes.set(row.n, box);
    return box;
  };
  const [name, ...rest] = columns(job, zone, false);
  const list = table(
    "Items to choose from",
    [name, { key: "pick", label: "Choose", cell: pick }, ...rest],
    job.list,
  );
  update();
  return [all, list, cut(job), h("div", { class: "actions" }, go, count), out];
}

const WARNING = {
  clean: "The files in these cache folders are deleted for good.",
  archive:
    "These profiles are moved to _Archived-profiles on the same share. They can be moved back by hand.",
  delete:
    "These profiles are deleted for good, with everything in them. Make sure there is a backup.",
  shrink:
    "These containers are attached on the file server and shrunk one after the other. Nobody can sign in with one while it is being shrunk.",
};

function confirm(ctx, site, job, path, chosen) {
  const wanted = `${job.verb} ${chosen.length}`;
  const out = h("div");
  const who = job.sample ? null : signIn(site, { windows: true, cloud: false });
  const typed = field(
    `Type “${wanted}” to confirm`,
    input({ autocomplete: "off", required: true }),
  );
  const nobody =
    job.sessions_known || job.sample
      ? null
      : check(
          "I have made sure that none of these people are signed in",
          { required: true },
          "The app could not find out by itself. This statement is kept in the audit trail.",
        );
  const send = (windows) =>
    post(`${path}/clean`, {
      items: chosen,
      confirm: typed.control.value,
      nobody_signed_in: Boolean(nobody?.box.checked),
      windows,
    }).then(started);
  const go = h(
    "button",
    { type: "submit", class: "btn btn-danger" },
    `${job.verb.charAt(0).toUpperCase()}${job.verb.slice(1)} ${plural(chosen.length, KINDS[job.kind].what)}`,
  );
  const box = dialog(
    "Are you sure?",
    form(
      () =>
        busy(go, "Starting", out, async () => {
          const said = who
            ? await who.send(({ windows }) => send(windows))
            : await send(null);
          if (!said) return;
          box.close();
          ctx.reload();
        }),
      { class: "stack-m" },
      h(
        "p",
        null,
        job.sample
          ? "This is sample data. Nothing is changed."
          : WARNING[job.verb],
      ),
      h("p", { class: "cell-name" }, job.root_path),
      nobody,
      who?.node,
      typed,
      out,
      h(
        "div",
        { class: "actions" },
        go,
        button("Keep everything as it is", () => box.close()),
      ),
    ),
  );
  typed.control.focus();
}
