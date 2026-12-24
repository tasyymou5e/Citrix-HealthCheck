// Schedules: collect trend readings every few minutes, and run the checks at set times.

import { del, get, post, put } from "../api.js";
import {
  badge,
  busy,
  button,
  check,
  confirmDialog,
  field,
  fill,
  focusFirstError,
  form,
  h,
  input,
  notice,
  radios,
  say,
  select,
  table,
} from "../dom.js";
import { ago, dateTime, plural, zoneNote, zonesNote } from "../format.js";
import { link } from "../main.js";
import { groupPacks, pickSite, sampleMark, sites } from "../state.js";

const DAYS = [
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
  "Sunday",
];
const REPORT = {
  never: "No report by mail",
  always: "Report by mail every time",
  problems: "Report by mail when there are problems",
};
const SOURCES = {
  latency: "Network readings",
  logons: "Logons",
  failures: "Failed connections",
  hosts: "Host counters",
  probes: "Probes",
};

export async function render(ctx) {
  const list = await sites(ctx.signal);
  if (!list.length) {
    fill(
      ctx.root,
      h(
        "p",
        { class: "lead" },
        "Add a site first. Then you can collect readings and run the checks at set times.",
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
  const plans = await get("/api/schedules", ctx.signal);
  if (ctx.part) {
    const plan = plans.find((one) => String(one.id) === ctx.part);
    return edit(ctx, list, plan || null, plans);
  }
  return overview(ctx, list, plans);
}

const days = (values) => {
  if (values.length === 7) return "Every day";
  if (values.join() === "0,1,2,3,4") return "Monday to Friday";
  return values.map((one) => DAYS[one]).join(", ");
};
const when = (plan) =>
  plan.kind === "collection"
    ? plan.every_minutes === 1
      ? "Every minute"
      : `Every ${plural(plan.every_minutes, "minute")}`
    : `${days(plan.days)} at ${plan.at_time} (${plan.timezone.replaceAll("_", " ")})`;

async function overview(ctx, list, plans) {
  fill(
    ctx.tools,
    h(
      "a",
      { class: "btn btn-main", href: link("schedules", "new") },
      "Add a schedule",
    ),
  );
  const state = (plan) => {
    if (plan.paused_reason)
      return [
        badge("error", "Paused"),
        h("div", { class: "quiet" }, plan.paused_reason),
      ];
    if (!plan.enabled) return badge("unknown", "Off");
    return badge("ok", "On");
  };
  const collected = h("section", { class: "panel stack-m" });
  fill(
    ctx.root,
    h(
      "p",
      { class: "lead" },
      "Schedules run only while the app is running. What is missed then shows as not read, never as good.",
    ),
    h(
      "div",
      { class: "panel" },
      table(
        "Schedules",
        [
          {
            key: "site_name",
            label: "Site",
            cell: (plan) =>
              h(
                "a",
                { href: link("schedules", String(plan.id)) },
                plan.site_name,
              ),
          },
          {
            key: "kind",
            label: "What it does",
            cell: (plan) =>
              plan.kind === "collection"
                ? "Collects trend readings"
                : [
                    `Runs ${plural(plan.packs.length, "pack")}`,
                    h("div", { class: "quiet" }, REPORT[plan.send_report]),
                  ],
          },
          { key: "when", label: "When", cell: when },
          { key: "state", label: "State", cell: state },
          {
            key: "last",
            label: "Last time",
            cell: (plan) => [
              plan.last_started
                ? `Started ${ago(plan.last_started)}`
                : "Not run yet",
              plan.last_success
                ? h(
                    "div",
                    { class: "quiet" },
                    `Worked ${ago(plan.last_success)}`,
                  )
                : null,
            ],
          },
          {
            key: "actions",
            label: "Change",
            cls: "cell-actions",
            cell: (plan) =>
              h(
                "a",
                {
                  class: "btn btn-small",
                  href: link("schedules", String(plan.id)),
                  "aria-label": `Change the schedule of ${plan.site_name}`,
                },
                "Change",
              ),
          },
        ],
        plans,
        {
          empty:
            "No schedules yet. Add one to collect trends, or to run the checks before each day starts.",
        },
      ),
    ),
    plans.some((plan) => plan.kind === "collection") ? collected : null,
  );
  if (!collected.isConnected) return;
  const names = new Map(list.map((site) => [site.id, site.name]));
  const reading = [
    ...new Set(
      plans
        .filter((plan) => plan.kind === "collection")
        .map((plan) => plan.site_id),
    ),
  ];
  const zones = new Map(list.map((site) => [site.id, site.config.timezone]));
  let rows;
  try {
    rows = await Promise.all(
      reading.map(async (id) =>
        (await get(`/api/collections?site_id=${id}&limit=50`, ctx.signal)).map(
          (row) => ({ ...row, site_id: id }),
        ),
      ),
    );
  } catch (err) {
    fill(collected, h("h2", null, "Latest collections"));
    return showError(collected.appendChild(h("div")), err);
  }
  rows = rows
    .flat()
    .sort((a, b) => Date.parse(b.window_end) - Date.parse(a.window_end))
    .slice(0, 50);
  const oneZone = zonesNote(rows.map((row) => zones.get(row.site_id)));
  fill(
    collected,
    h("h2", null, "Latest collections"),
    oneZone ? h("p", { class: "quiet" }, oneZone) : null,
    table(
      "Latest collections",
      [
        {
          key: "window_end",
          label: "Until",
          cls: "nowrap",
          cell: (row) => {
            const zone = zones.get(row.site_id);
            return `${dateTime(row.window_end, zone)}${oneZone ? "" : zoneNote(zone)}`;
          },
        },
        ...(list.length > 1
          ? [
              {
                key: "site_id",
                label: "Site",
                cell: (row) => names.get(row.site_id) || "",
              },
            ]
          : []),
        {
          key: "source",
          label: "Source",
          cell: (row) => SOURCES[row.source] || row.source,
        },
        {
          key: "status",
          label: "Result",
          cell: (row) =>
            row.status === "ok"
              ? row.rows
                ? badge("ok", "Read")
                : badge("info", "Read, nothing found")
              : badge("error", "Failed"),
        },
        {
          key: "rows",
          label: "Readings",
          num: true,
          cell: (row) => (row.status === "ok" ? String(row.rows) : "None"),
        },
        { key: "error", label: "Reason", cell: (row) => row.error || "" },
      ],
      rows,
      { empty: "Nothing has been collected yet." },
    ),
  );
}

async function edit(ctx, list, plan, plans) {
  ctx.title(plan ? "Change a schedule" : "Add a schedule");
  if (!plan && ctx.part !== "new") {
    fill(
      ctx.root,
      notice(
        "error",
        h("p", null, "That schedule does not exist any more."),
        h(
          "a",
          { class: "btn btn-small", href: link("schedules") },
          "Back to schedules",
        ),
      ),
    );
    return;
  }
  let site = plan
    ? list.find((one) => one.id === plan.site_id)
    : pickSite(list, ctx.params.site);
  const collects = (one) =>
    plans.some(
      (other) => other.kind === "collection" && other.site_id === one.id,
    );
  let kind = plan?.kind || (collects(site) ? "health" : "collection");
  const slot = h("div");
  const place = h("div", { class: "stack-l" });
  let read = () => ({});

  const draw = async () => {
    const saved =
      site.accounts.some(
        (one) => one.kind === "windows" && one.state === "ready",
      ) ||
      site.accounts.some(
        (one) => one.kind === "cloud" && one.state === "ready",
      );
    const hint =
      site.kind === "demo" || saved
        ? null
        : notice(
            "warning",
            h(
              "p",
              null,
              "This site has no saved account that is ready. A schedule needs one, else it pauses. It cannot use the account under Working as.",
            ),
            h(
              "a",
              { class: "btn btn-small", href: link("sites", String(site.id)) },
              "Save an account",
            ),
          );
    if (kind === "collection") {
      const every = field(
        "Every how many minutes",
        input({
          type: "number",
          min: 1,
          max: 60,
          step: 1,
          value: plan?.every_minutes ?? 5,
        }),
        {
          help: "From 1 to 60. Five is right for most sites: it shows shift changes without loading Citrix.",
        },
      );
      read = () => {
        const value = Number(every.control.value);
        const good = Number.isInteger(value) && value >= 1 && value <= 60;
        every.error(good ? "" : "Enter a whole number from 1 to 60.");
        return good ? { every_minutes: value } : null;
      };
      fill(
        place,
        hint,
        !plan && collects(site)
          ? notice(
              "warning",
              h(
                "p",
                null,
                "This site already collects readings. Change that schedule instead.",
              ),
            )
          : null,
        h("div", { class: "fields" }, every),
      );
      return;
    }
    fill(place, h("p", { class: "loading" }, "Loading"));
    const packs = await get(`/api/sites/${site.id}/packs`, ctx.signal);
    const wanted = new Set(plan?.packs || packs.map((pack) => pack.id));
    const boxes = packs.map((pack) => [
      pack.id,
      check(pack.title, { checked: wanted.has(pack.id) }, pack.description),
    ]);
    const byId = new Map(boxes);
    const dayBoxes = DAYS.map((name, i) =>
      check(name, { checked: (plan?.days || [0, 1, 2, 3, 4]).includes(i) }),
    );
    const at = field(
      "Time",
      input({ type: "time", value: plan?.at_time || "05:30" }),
      {
        help: `In the site's time zone, ${site.config.timezone.replaceAll("_", " ")}.`,
      },
    );
    const report = field(
      "Report by mail",
      select(Object.entries(REPORT), plan?.send_report || "never"),
      { help: "Set up the mail server under Settings first." },
    );
    const dayError = h("p", { class: "field-error", role: "alert" });
    const packError = h("p", { class: "field-error", role: "alert" });
    const all = (on) => boxes.forEach(([, one]) => (one.box.checked = on));
    read = () => {
      const chosenDays = dayBoxes.flatMap((one, i) =>
        one.box.checked ? [i] : [],
      );
      const chosen = boxes
        .filter(([, one]) => one.box.checked)
        .map(([id]) => id);
      dayError.textContent = chosenDays.length
        ? ""
        : "Choose at least one day.";
      packError.textContent = chosen.length ? "" : "Choose at least one pack.";
      at.error(at.control.value ? "" : "Enter a time.");
      return chosenDays.length && chosen.length && at.control.value
        ? {
            packs: chosen,
            days: chosenDays,
            at_time: at.control.value.slice(0, 5),
            send_report: report.control.value,
          }
        : null;
    };
    fill(
      place,
      hint,
      h(
        "fieldset",
        { class: "field" },
        h("legend", null, "Days"),
        h("div", { class: "toggles toggles-wide" }, dayBoxes),
        dayError,
      ),
      h("div", { class: "fields" }, at, report),
      h(
        "fieldset",
        { class: "field" },
        h("legend", null, "Packs"),
        h(
          "div",
          { class: "actions" },
          button("Choose all", () => all(true), { class: "btn btn-small" }),
          button("Choose none", () => all(false), { class: "btn btn-small" }),
        ),
        groupPacks(packs).map(([title, some]) =>
          h(
            "div",
            { class: "pack-group" },
            h("h3", null, title),
            h(
              "div",
              { class: "pack-list" },
              some.map((pack) => byId.get(pack.id)),
            ),
          ),
        ),
        packError,
      ),
    );
  };
  const enabled = check("Turned on", { checked: plan ? plan.enabled : true });
  const save = h(
    "button",
    { class: "btn btn-main", type: "submit" },
    plan ? "Save changes" : "Add this schedule",
  );
  const submit = () => {
    const values = read();
    if (!values) return focusFirstError(place);
    return busy(save, "Saving", slot, async () => {
      const body = {
        site_id: site.id,
        kind,
        enabled: enabled.box.checked,
        ...values,
      };
      await (plan
        ? put(`/api/schedules/${plan.id}`, body)
        : post("/api/schedules", body));
      say(plan ? "Changes saved" : "Schedule added");
      ctx.go("schedules");
    });
  };
  const remove = plan
    ? button(
        "Delete this schedule",
        async () => {
          if (
            !(await confirmDialog(
              "Delete this schedule?",
              "What it already collected stays.",
              "Delete this schedule",
              { danger: true },
            ))
          )
            return;
          await busy(remove, "Deleting", slot, async () => {
            await del(`/api/schedules/${plan.id}`);
            say("Schedule deleted");
            ctx.go("schedules");
          });
        },
        { class: "btn btn-danger" },
      )
    : null;
  const head = plan
    ? h(
        "p",
        { class: "lead" },
        `${plan.site_name}: ${plan.kind === "collection" ? "collects trend readings" : "runs the checks"} `,
        sampleMark(site.kind),
      )
    : [
        h(
          "div",
          { class: "fields" },
          field(
            "Site",
            select(
              list.map((one) => [String(one.id), one.name]),
              String(site.id),
              {
                onchange: (event) => {
                  site = list.find(
                    (one) => String(one.id) === event.target.value,
                  );
                  draw();
                },
              },
            ),
          ),
        ),
        radios(
          "What should it do?",
          [
            [
              "collection",
              "Collect trend readings",
              "Reads network, logon and host figures every few minutes. This fills the Trends page.",
            ],
            [
              "health",
              "Run the checks",
              "Runs the packs you choose on set days, and can send the report.",
            ],
          ],
          kind,
          (value) => {
            kind = value;
            draw();
          },
          { class: "choices" },
        ),
      ];
  fill(
    ctx.root,
    plan?.paused_reason
      ? notice(
          "error",
          h("p", null, `Paused: ${plan.paused_reason}`),
          h("p", null, "Put the cause right, then save to start it again."),
        )
      : null,
    form(
      submit,
      { class: "panel stack-l" },
      head,
      place,
      enabled,
      slot,
      h(
        "div",
        { class: "actions" },
        save,
        h("a", { class: "btn", href: link("schedules") }, "Cancel"),
        remove,
      ),
    ),
  );
  await draw();
}
