// Profiles: how big they are, which ones need work, and what is inside one.

import { download, get, post, query } from "../api.js";
import {
  badge,
  busy,
  button,
  dialog,
  field,
  fill,
  form,
  h,
  input,
  notice,
  select,
  showError,
  table,
} from "../dom.js";
import {
  bytes,
  dateTime,
  number,
  percent,
  plural,
  zoneNote,
} from "../format.js";
import { link } from "../main.js";
import { signIn } from "../signin.js";
import {
  RUN_STATUS,
  isActive,
  isComplete,
  pickSite,
  sampleMark,
  siteField,
  sites,
} from "../state.js";

const ENGINE = { FSLogix: "FSLogix", CPM: "Citrix Profile Management" };

export async function render(ctx) {
  const list = await sites(ctx.signal);
  if (!list.length) {
    fill(
      ctx.root,
      h(
        "p",
        { class: "lead" },
        "Add a site with its profile shares first, or use sample data.",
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
  const runs = (
    await get(`/api/runs?site_id=${site.id}&limit=500`, ctx.signal)
  ).filter((run) => !isActive(run) && run.packs.includes("profiles"));
  const top = h(
    "div",
    { class: "filters" },
    siteField(list, site, (id) => ctx.go("profiles", null, { site: id })),
    sampleMark(site.kind),
  );
  if (!runs.length) {
    const shares = site.kind === "demo" || site.config.profile_shares.length;
    fill(
      ctx.root,
      top,
      h(
        "p",
        { class: "lead" },
        shares
          ? "The profiles of this site have not been read yet."
          : "This site has no profile shares yet.",
      ),
      h(
        "div",
        null,
        shares
          ? h(
              "a",
              {
                class: "btn btn-main",
                href: link("run", null, { site: site.id, packs: "profiles" }),
              },
              "Read the profiles",
            )
          : h(
              "a",
              { class: "btn btn-main", href: link("sites", String(site.id)) },
              "Enter the shares",
            ),
      ),
    );
    return;
  }
  const run =
    runs.find((one) => one.id === ctx.params.run) ||
    runs.find(isComplete) ||
    runs[0];
  const state = {
    sort: ctx.params.sort || "size",
    issue: ctx.params.issue || "",
    search: ctx.params.search || "",
    limit: 200,
  };
  const place = h("div", { class: "stack-l" });
  const status = h("p", { class: "hidden", role: "status" });
  const csvSlot = h("div");
  const csv = button(
    "Download CSV",
    () =>
      busy(csv, "Making the file", csvSlot, () =>
        download(`/api/profiles.csv?run_id=${run.id}`, "profiles.csv"),
      ),
    { class: "btn" },
  );
  let asking = null;
  let issueOptions = null;

  const load = async () => {
    ctx.setParams({
      site: site.id,
      run: run === runs[0] ? "" : run.id,
      sort: state.sort === "size" ? "" : state.sort,
      issue: state.issue,
      search: state.search,
    });
    asking?.abort();
    const mine = new AbortController();
    asking = mine;
    ctx.signal.addEventListener("abort", () => mine.abort());
    place.classList.add("is-stale");
    try {
      const found = await get(
        `/api/profiles${query({ run_id: run.id, sort: state.sort, issue: state.issue, search: state.search, limit: state.limit })}`,
        mine.signal,
      );
      if (!issueOptions) {
        issueOptions = found.issues.map((one) =>
          h("option", { value: one.id }, `${one.title} (${number(one.count)})`),
        );
        issue.control.append(...issueOptions);
        issue.control.value = state.issue;
      }
      draw(found);
      status.textContent = `${plural(found.matching, "profile")} found`;
    } catch (err) {
      if (err.name === "AbortError") return;
      showError(place, err, load);
    }
    place.classList.remove("is-stale");
  };
  const again = () => {
    state.limit = 200;
    load();
  };

  const issue = field(
    "Show",
    select(
      [
        ["", "All profiles"],
        ["any", "Any issue"],
      ],
      state.issue,
      { onchange: (event) => ((state.issue = event.target.value), again()) },
    ),
  );
  const sort = field(
    "Sort by",
    select(
      [
        ["size", "Largest first"],
        ["growth", "Most growth first"],
        ["age", "Longest unused first"],
        ["user", "User"],
        ["folder", "Folder"],
        ["engine", "Kind of profile"],
      ],
      state.sort,
      { onchange: (event) => ((state.sort = event.target.value), again()) },
    ),
  );
  let typing = 0;
  const search = field(
    "Find",
    input({
      type: "search",
      value: state.search,
      placeholder: "User, folder or share",
      oninput: (event) => {
        clearTimeout(typing);
        typing = setTimeout(
          () => ((state.search = event.target.value.trim()), again()),
          250,
        );
      },
    }),
    { cls: "field-grow" },
  );

  const draw = (found) => {
    const growth = (row) =>
      row.growth_bytes === null
        ? "Growth not known"
        : row.growth_bytes === 0
          ? "No change"
          : `${row.growth_bytes > 0 ? "+" : "-"}${bytes(Math.abs(row.growth_bytes))}`;
    // Shares are read one after the other, so times in the same minute count as one.
    const sinceText = (at) => `since ${dateTime(at, site.config.timezone)}`;
    const since = [
      ...new Set(
        found.rows
          .filter((row) => row.compared_with)
          .map((row) => sinceText(row.compared_with)),
      ),
    ];
    const titles = new Map(found.issues.map((one) => [one.id, one.title]));
    fill(
      place,
      h(
        "section",
        { class: "panel stack-m" },
        h(
          "dl",
          { class: "figures" },
          [
            ["Profiles", number(found.total), `${plural(found.users, "user")}`],
            [
              "Total size",
              bytes(found.size_bytes),
              found.unread
                ? `Without ${plural(found.unread, "profile")} that could not be read`
                : "All sizes were read",
            ],
          ].map(([name, value, note]) =>
            h(
              "div",
              { class: "figure" },
              h("dt", null, name),
              h("dd", null, value, h("small", null, note)),
            ),
          ),
        ),
        found.unread
          ? notice(
              "unknown",
              h(
                "p",
                null,
                `The size of ${plural(found.unread, "profile")} is not known. The account may have no right to read them.`,
              ),
            )
          : null,
        h(
          "p",
          { class: "quiet" },
          "This page reads names and sizes only. To empty caches or move old profiles away, use the Clean up page. Age alone is no reason to delete a profile.",
        ),
      ),
      h(
        "section",
        { class: "panel stack-m" },
        since.length === 1
          ? h(
              "p",
              { class: "quiet" },
              `Growth is ${since[0]}${zoneNote(site.config.timezone)}.`,
            )
          : null,
        table(
          "Profiles",
          [
            {
              key: "user",
              label: "User",
              cls: "cell-name",
              cell: (row) => [
                h("b", null, row.user || "Not known"),
                h("div", { class: "quiet" }, row.folder),
              ],
            },
            {
              key: "engine",
              label: "Kind",
              cls: "cell-words",
              cell: (row) => ENGINE[row.engine] || row.engine || "Not known",
            },
            {
              key: "size_bytes",
              label: "Size",
              num: true,
              cell: (row) => [
                h("div", { class: "nowrap" }, bytes(row.size_bytes)),
                h("div", { class: "quiet wrap" }, growth(row)),
                row.compared_with && since.length > 1
                  ? h(
                      "div",
                      { class: "quiet wrap" },
                      sinceText(row.compared_with),
                    )
                  : null,
              ],
            },
            {
              key: "last_write",
              label: "Last written",
              cls: "cell-words",
              cell: (row) =>
                row.days_since_last_write === null
                  ? "Not known"
                  : row.days_since_last_write < 1
                    ? "Today"
                    : `${plural(row.days_since_last_write, "day")} ago`,
            },
            {
              key: "largest",
              label: "Largest folder",
              cls: "cell-words",
              cell: (row) => [
                row.largest_folder || "Not known",
                row.largest_folder
                  ? h(
                      "div",
                      { class: "quiet" },
                      bytes(row.largest_folder_bytes),
                    )
                  : null,
                h(
                  "div",
                  null,
                  button("Folders", () => breakdown(site, row), {
                    class: "btn btn-small",
                    "aria-label": `Folders inside the profile of ${row.user || row.folder}`,
                  }),
                ),
              ],
            },
            {
              key: "issues",
              label: "Issues",
              cls: "cell-words",
              cell: (row) =>
                row.issues.length
                  ? row.issues.map((id) =>
                      h("div", null, badge("warning", titles.get(id) || id)),
                    )
                  : row.size_bytes === null
                    ? badge("unknown", "Not read")
                    : "None found",
            },
          ],
          found.rows,
          {
            empty: found.total
              ? "No profile matches these filters."
              : "This run found no profiles.",
          },
        ),
        h(
          "p",
          { class: "quiet" },
          `${number(found.rows.length)} of ${plural(found.matching, "matching profile")} shown.`,
        ),
        found.rows.length < found.matching && state.limit < 10000
          ? h(
              "div",
              null,
              button(
                "Show more",
                () => (
                  (state.limit = Math.min(10000, state.limit + 500)),
                  load()
                ),
              ),
            )
          : null,
      ),
    );
  };

  fill(
    ctx.tools,
    csv,
    h(
      "a",
      {
        class: "btn btn-main",
        href: link("run", null, { site: site.id, packs: "profiles" }),
      },
      "Read again",
    ),
  );
  top.append(
    field(
      `Read on${zoneNote(site.config.timezone)}`,
      select(
        runs.map((one) => [
          one.id,
          dateTime(one.started_at, site.config.timezone) +
            (isComplete(one)
              ? ""
              : ` (${RUN_STATUS[one.status].label.toLowerCase()})`),
        ]),
        run.id,
        {
          onchange: (event) =>
            ctx.go("profiles", null, {
              site: site.id,
              run: event.target.value,
            }),
        },
      ),
    ),
  );
  fill(
    ctx.root,
    top,
    h("div", { class: "filters" }, issue, sort, search),
    csvSlot,
    status,
    place,
  );
  await load();
}

function breakdown(site, row) {
  const container = /\.vhdx?$/i.test(row.folder);
  const path = `${row.root_path}\\${row.folder}`;
  if (container || row.engine === "FSLogix") {
    const box = dialog(
      `Profile of ${row.user || row.folder}`,
      h(
        "div",
        { class: "stack-m" },
        h(
          "p",
          null,
          "This profile is a disk file (a container). The app reads its size but never opens it, so the folders inside are not known.",
        ),
        h(
          "p",
          null,
          "To see what fills it, look at the user's folders on the host while the user is signed in. The guidance page lists what is safe to leave out.",
        ),
        h("p", { class: "quiet" }, path),
      ),
      [
        h(
          "a",
          {
            class: "btn",
            href: link("guidance", "caches"),
            onclick: () => box.close(),
          },
          "What to leave out",
        ),
        h(
          "a",
          {
            class: "btn",
            href: link("guidance", "fslogix"),
            onclick: () => box.close(),
          },
          "Check FSLogix",
        ),
        button("Close", () => box.close(), { class: "btn btn-main" }),
      ],
    );
    return;
  }
  if (site.kind === "demo") {
    const box = dialog(
      `Folders of ${row.user || row.folder}`,
      h(
        "p",
        null,
        "This is sample data, so there is no file share to read. On a real site this lists the largest folders in the profile.",
      ),
      [button("Close", () => box.close(), { class: "btn btn-main" })],
    );
    return;
  }
  const slot = h("div", { "aria-live": "polite" });
  const who = signIn(site, { windows: true, cloud: false });
  const read = h(
    "button",
    { class: "btn btn-main", type: "submit" },
    "Read folders",
  );
  const start = () =>
    busy(read, "Reading", slot, () =>
      who.send(async ({ windows }) => {
        fill(
          slot,
          h(
            "p",
            { class: "loading" },
            "Adding up the folders. This can take up to two minutes…",
          ),
        );
        const found = await post("/api/profiles/breakdown", {
          site_id: site.id,
          root_path: row.root_path,
          folder: row.folder,
          windows,
        });
        fill(
          slot,
          found.complete
            ? null
            : notice(
                "unknown",
                h(
                  "p",
                  null,
                  "Not everything was read, so the sizes below are the least they can be.",
                ),
              ),
          h(
            "p",
            null,
            `${bytes(found.size_bytes)} in ${plural(found.file_count, "file")}.`,
          ),
          table(
            "Folders by size",
            [
              { key: "folder", label: "Folder" },
              {
                key: "bytes",
                label: "Size",
                num: true,
                cell: (one) => bytes(one.bytes),
              },
              {
                key: "share",
                label: "Share",
                num: true,
                cell: (one) =>
                  percent(
                    found.size_bytes
                      ? (one.bytes / found.size_bytes) * 100
                      : null,
                  ),
              },
            ],
            found.folders,
            { stack: false },
          ),
          h(
            "p",
            { class: "quiet" },
            "A folder's size includes the folders inside it.",
          ),
          found.unreadable.length
            ? h(
                "div",
                null,
                h(
                  "h3",
                  null,
                  `${plural(found.unreadable_count, "folder")} could not be read`,
                ),
                h(
                  "ul",
                  null,
                  found.unreadable.map((one) =>
                    h("li", null, `${one.path}: ${one.reason}`),
                  ),
                ),
              )
            : null,
        );
      }),
    );
  const box = dialog(
    `Folders of ${row.user || row.folder}`,
    h(
      "div",
      { class: "stack-m" },
      h("p", { class: "quiet" }, path),
      form(start, { class: "stack-m" }, who.node, h("div", null, read)),
      slot,
    ),
    [button("Close", () => box.close())],
    { wide: true },
  );
}
