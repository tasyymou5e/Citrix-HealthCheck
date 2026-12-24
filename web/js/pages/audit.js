// Audit trail: who started or changed what, and whether the record is still whole.

import { download, get, query } from "../api.js";
import {
  busy,
  button,
  details,
  field,
  fill,
  h,
  input,
  notice,
  select,
  showError,
  table,
} from "../dom.js";
import { exactTime, number, plural, zonesNote } from "../format.js";
import { sites } from "../state.js";

const EVENTS = {
  "account.deleted": "Saved account deleted",
  "account.refused": "Account refused",
  "account.saved": "Account saved",
  "account.test_result": "Account test finished",
  "account.tested": "Account test started",
  "account.used": "Account used",
  "app.started": "App started",
  "audit.exported": "Audit trail downloaded",
  "audit.mark_failed": "Daily audit mark not written",
  "audit.viewed": "Audit trail viewed",
  "cleanup.cancelled": "Clean-up cancelled",
  "cleanup.exported": "Clean-up downloaded",
  "cleanup.finished": "Clean-up finished",
  "cleanup.item": "Clean-up of one item",
  "cleanup.previewed": "Clean-up preview made",
  "cleanup.started": "Clean-up started",
  "data.cleaned": "Old data removed",
  "logon.failed": "Sign-in failed",
  "logs.cleared": "Log cleared",
  "logs.exported": "Log downloaded",
  "mail.tested": "Mail test",
  "profile.read": "Folders of a profile read",
  "report.downloaded": "Report downloaded",
  "report.sent": "Report sent by mail",
  "request.failed": "Request failed",
  "request.refused": "Request refused",
  "run.cancelled": "Run cancelled",
  "run.finished": "Run finished",
  "run.started": "Run started",
  "schedule.changed": "Schedule changed",
  "schedule.created": "Schedule added",
  "schedule.deleted": "Schedule deleted",
  "schedule.paused": "Schedule paused",
  "settings.changed": "Settings changed",
  "site.changed": "Site changed",
  "site.created": "Site added",
  "site.deleted": "Site deleted",
  "site.test_result": "Connection test finished",
  "site.tested": "Connection test started",
  "syslog.sent": "Syslog message sent",
};
const PAGE = 100;

const plain = (value) =>
  value === null || value === ""
    ? "none"
    : typeof value === "object"
      ? JSON.stringify(value)
      : String(value);

export async function render(ctx) {
  const names = new Map(
    (await sites(ctx.signal)).map((site) => [site.id, site.name]),
  );
  let event = EVENTS[ctx.params.event] ? ctx.params.event : "";
  let words = "";
  let rows = [];
  let more = false;
  const place = h("div", { class: "panel stack-m" });
  const slot = h("div", { "aria-live": "polite" });

  const draw = () => {
    const asked = words.toLowerCase().split(/\s+/).filter(Boolean);
    const shown = rows.filter((row) => {
      const text =
        `${EVENTS[row.event] || row.event} ${row.operator || ""} ${row.account || ""} ${row.client || ""} ${names.get(row.site_id) || ""} ${JSON.stringify(row.detail)}`.toLowerCase();
      return asked.every((word) => text.includes(word));
    });
    fill(
      place,
      h(
        "p",
        { class: "quiet", role: "status" },
        words
          ? `${number(shown.length)} of the ${plural(rows.length, "loaded entry", "loaded entries")} match.`
          : `${plural(rows.length, "entry", "entries")} loaded, newest first.`,
      ),
      table(
        "Audit trail",
        [
          {
            key: "at",
            label: "Time",
            cls: "nowrap",
            cell: (row) => exactTime(row.at),
          },
          {
            key: "event",
            label: "What happened",
            cell: (row) => EVENTS[row.event] || row.event,
          },
          {
            key: "site_id",
            label: "Site",
            cell: (row) =>
              row.site_id ? names.get(row.site_id) || "Deleted site" : "",
          },
          {
            key: "operator",
            label: "Name stated",
            cell: (row) => row.operator || "None",
          },
          {
            key: "account",
            label: "Citrix account",
            cell: (row) => row.account || "",
          },
          {
            key: "client",
            label: "From",
            cls: "nowrap",
            cell: (row) => row.client || "The app",
          },
          {
            key: "detail",
            label: "Details",
            cell: (row) => {
              const pairs = Object.entries(row.detail || {});
              const list = h(
                "dl",
                { class: "pairs" },
                pairs.map(([name, value]) => [
                  h("dt", null, name.replaceAll("_", " ")),
                  h("dd", null, plain(value)),
                ]),
                h("dt", null, "entry"),
                h("dd", null, String(row.id)),
                h("dt", null, "check code"),
                h("dd", null, row.hash),
              );
              return details(
                pairs.length ? plural(pairs.length, "detail") : "Check code",
                list,
              );
            },
          },
        ],
        shown,
        { empty: "No entries match." },
      ),
      more ? h("div", null, older) : null,
    );
  };
  const load = async (fresh) => {
    const found = await get(
      `/api/audit${query({ event, limit: PAGE, before: fresh ? "" : rows.at(-1)?.id })}`,
      ctx.signal,
    );
    rows = fresh ? found : rows.concat(found);
    more = found.length === PAGE;
    draw();
  };
  const older = button("Load older entries", () =>
    busy(older, "Loading", slot, () => load(false)),
  );

  const verify = button(
    "Verify the trail",
    () =>
      busy(verify, "Verifying", slot, async () => {
        const found = await get("/api/audit/verify", ctx.signal);
        fill(
          slot,
          notice(found.ok ? "good" : "error", [
            h("p", null, found.message),
            h(
              "p",
              { class: "quiet" },
              `The daily marks are kept outside the database.${found.last_anchor ? ` The last one is from ${found.last_anchor}.` : " There is none yet."}`,
            ),
          ]),
        );
      }),
    { class: "btn btn-main" },
  );
  const csv = button("Download CSV", () =>
    busy(csv, "Making the file", slot, () =>
      download("/api/audit.csv", "audit.csv"),
    ),
  );
  fill(ctx.tools, verify, csv);
  let typing = 0;
  fill(
    ctx.root,
    h(
      "div",
      { class: "prose" },
      h(
        "p",
        null,
        "Every start, change and use of an account is written here. Entries cannot be edited in the app, and each one is sealed to the one before it, so a change shows when you verify.",
      ),
      h(
        "p",
        null,
        "The app has no sign-in. The name in an entry is what the person typed in: it is stated, not verified. The address it came from is what the app saw.",
      ),
      h(
        "p",
        null,
        `${zonesNote([""])} That is your browser's time zone, not that of a site.`,
      ),
    ),
    slot,
    h(
      "div",
      { class: "filters" },
      field(
        "What happened",
        select(
          [
            ["", "Everything"],
            ...Object.entries(EVENTS).sort((a, b) => a[1].localeCompare(b[1])),
          ],
          event,
          {
            onchange: async (change) => {
              event = change.target.value;
              ctx.setParams({ event });
              try {
                await load(true);
              } catch (err) {
                if (err.name !== "AbortError")
                  showError(place, err, () => load(true));
              }
            },
          },
        ),
      ),
      field(
        "Find in the loaded entries",
        input({
          type: "search",
          placeholder: "Name, site or address",
          oninput: (change) => {
            clearTimeout(typing);
            typing = setTimeout(() => {
              words = change.target.value.trim();
              draw();
            }, 200);
          },
        }),
        { cls: "field-grow" },
      ),
    ),
    place,
  );
  await load(true);
}
