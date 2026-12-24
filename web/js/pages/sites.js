// Sites: choose the kind, enter where to run, test the servers, keep accounts and set limits.

import { del, get, post, put } from "../api.js";
import {
  LAYOUT,
  SETTINGS,
  limitGroups,
  limitLabel,
  limitUnit,
} from "../config.js";
import {
  badge,
  busy,
  button,
  check,
  confirmDialog,
  details,
  field,
  fill,
  focusFirstError,
  form,
  h,
  icon,
  input,
  newId,
  notice,
  radios,
  say,
  select,
  table,
} from "../dom.js";
import { browserZone, dateTime, number, plural, zoneNote } from "../format.js";
import { link } from "../main.js";
import { onIdentity } from "../identity.js";
import { ACCOUNT_STATE, signIn } from "../signin.js";
import { meta, rememberSite, sampleMark, sites } from "../state.js";
import { asksWindows, onEdit, testControl } from "../testing.js";

const KIND_TEXT = {
  onprem: [
    "On-premises",
    "Citrix runs on your own servers, with Delivery Controllers.",
  ],
  cloud: [
    "Citrix Cloud",
    "Citrix runs the controllers. You have Cloud Connectors and a customer ID.",
  ],
  demo: [
    "Sample data",
    "An invented hospital, to try every page. Nothing on your network is contacted.",
  ],
};

export async function render(ctx) {
  if (ctx.part === "new") return edit(ctx, null);
  if (ctx.part)
    return edit(ctx, await get(`/api/sites/${ctx.part}`, ctx.signal));
  return overview(ctx);
}

async function overview(ctx) {
  const list = await sites(ctx.signal);
  fill(
    ctx.tools,
    h("a", { class: "btn btn-main", href: link("sites", "new") }, "Add a site"),
  );
  if (!list.length) {
    fill(
      ctx.root,
      h(
        "p",
        { class: "lead" },
        "A site tells the app where to run: which Citrix servers, file shares and addresses to read. Add one to start.",
      ),
    );
    return;
  }
  const targets = (site) => {
    const { config } = site;
    if (site.kind === "demo") return "Invented servers";
    const parts = [
      [config.controllers.length, "controller"],
      [config.cloud_connectors.length, "connector"],
      [config.storefront_servers.length, "StoreFront server"],
      [config.pvs_servers.length, "Provisioning server"],
      [config.profile_shares.length, "profile share"],
      [config.sampled_hosts.length, "sampled host"],
      [
        config.tcp_targets.length + config.ping_targets.length,
        "address to test",
        "addresses to test",
      ],
    ];
    const text = parts
      .filter(([count]) => count)
      .map((part) => plural(...part));
    if (site.kind === "cloud" && config.cloud_customer_id)
      text.unshift(`Customer ${config.cloud_customer_id}`);
    return text.join(", ") || "Nothing entered yet";
  };
  fill(
    ctx.root,
    h(
      "div",
      { class: "panel" },
      table(
        "Sites",
        [
          {
            key: "name",
            label: "Site",
            cell: (site) =>
              h("a", { href: link("sites", String(site.id)) }, site.name),
          },
          {
            key: "kind",
            label: "Kind",
            cell: (site) => KIND_TEXT[site.kind][0],
          },
          { key: "targets", label: "Where it runs", cell: targets },
          {
            key: "accounts",
            label: "Saved accounts",
            cell: (site) =>
              site.kind === "demo"
                ? "None needed"
                : site.accounts.length
                  ? site.accounts.map((one) =>
                      h(
                        "div",
                        null,
                        icon(
                          ACCOUNT_STATE[one.state].status,
                          ACCOUNT_STATE[one.state].text,
                        ),
                        " ",
                        one.username,
                      ),
                    )
                  : "None",
          },
          {
            key: "actions",
            label: "Actions",
            cls: "cell-actions",
            cell: (site) =>
              h(
                "div",
                { class: "actions" },
                h(
                  "a",
                  {
                    class: "btn btn-small",
                    href: link("run", null, { site: site.id }),
                    "aria-label": `Run checks on ${site.name}`,
                  },
                  "Run checks",
                ),
                h(
                  "a",
                  {
                    class: "btn btn-small",
                    href: link("sites", String(site.id)),
                    "aria-label": `Edit ${site.name}`,
                  },
                  "Edit",
                ),
              ),
          },
        ],
        list,
      ),
    ),
  );
}

// Controls: each has .node, .read() and, where it can fail, .error(text).

const asLines = (text) => [
  ...new Set(
    text
      .split(/[\n,;]+/)
      .map((line) => line.trim())
      .filter(Boolean),
  ),
];

function zones() {
  const id = "time-zones";
  if (!document.getElementById(id)) {
    const names =
      typeof Intl.supportedValuesOf === "function"
        ? Intl.supportedValuesOf("timeZone")
        : [];
    document.body.append(
      h(
        "datalist",
        { id },
        ["UTC", ...names].map((name) => h("option", { value: name })),
      ),
    );
  }
  return id;
}

function rowsEditor(def, value, makeRow, addLabel) {
  const box = h("div", { class: "rows" });
  const rows = [];
  const error = h("p", { class: "field-error", role: "alert" });
  const addRow = (item, focus) => {
    const row = makeRow(item);
    row.box = h(
      "div",
      { class: "rows-row" },
      row.controls,
      button(
        "Remove",
        () => {
          rows.splice(rows.indexOf(row), 1);
          row.box.remove();
          box.dispatchEvent(new Event("change", { bubbles: true }));
          more.focus();
        },
        {
          class: "btn btn-small",
          "aria-label": `Remove this line from ${def.label}`,
        },
      ),
    );
    rows.push(row);
    box.append(row.box);
    if (focus) row.controls[0].focus();
  };
  const more = button(addLabel, () => addRow(null, true), {
    class: "btn btn-small",
  });
  value.forEach((item) => addRow(item));
  return {
    node: h(
      "fieldset",
      { class: "field field-wide" },
      h("legend", null, def.label),
      h("p", { class: "help" }, def.help),
      box,
      h("div", null, more),
      error,
    ),
    read: () => rows.map((row) => row.read()).filter(Boolean),
    error: (text) => {
      error.textContent = text || "";
      rows.forEach((row) =>
        text
          ? row.controls[0].setAttribute("aria-invalid", "true")
          : row.controls[0].removeAttribute("aria-invalid"),
      );
    },
  };
}

function control(name, value) {
  const def = SETTINGS[name] || {
    type: "json",
    label: name.replaceAll("_", " "),
    help: "",
  };
  if (def.type === "shares") {
    return rowsEditor(
      def,
      value,
      (item) => {
        const path = input({
          value: item?.path || "",
          placeholder: "\\\\server\\profiles$",
          "aria-label": "Share path",
        });
        const engine = select(
          [
            ["auto", "Work it out"],
            ["FSLogix", "FSLogix"],
            ["CPM", "Citrix Profile Management"],
          ],
          item?.engine || "auto",
          { "aria-label": "Kind of profile" },
        );
        return {
          controls: [path, engine],
          read: () =>
            path.value.trim()
              ? { path: path.value.trim(), engine: engine.value }
              : null,
        };
      },
      "Add a share",
    );
  }
  if (def.type === "endpoints") {
    return rowsEditor(
      def,
      value,
      (item) => {
        const host = input({
          value: item?.host || "",
          placeholder: "storefront.hospital.example",
          "aria-label": "Server name",
        });
        const port = input({
          value: item?.port ?? 443,
          inputmode: "numeric",
          "aria-label": "Port",
        });
        return {
          controls: [host, port],
          read: () =>
            host.value.trim()
              ? { host: host.value.trim(), port: Number(port.value) || 0 }
              : null,
        };
      },
      "Add an address",
    );
  }
  if (def.type === "bool") {
    const box = check(def.label, { checked: value }, def.help);
    const error = h("p", { class: "field-error" });
    return {
      node: h("div", { class: "field field-wide" }, box, error),
      read: () => box.box.checked,
      error: (text) => (error.textContent = text || ""),
    };
  }
  if (def.type === "choice") {
    const node = field(def.label, select(def.options, value), {
      help: def.help,
    });
    return { node, read: () => node.control.value, error: node.error };
  }
  if (def.type === "list") {
    const node = field(
      def.label,
      h("textarea", {
        value: value.join("\n"),
        rows: 3,
        spellcheck: "false",
        autocomplete: "off",
        placeholder: def.placeholder,
      }),
      { help: def.help },
    );
    return { node, read: () => asLines(node.control.value), error: node.error };
  }
  if (def.type === "number") {
    const node = field(
      def.label,
      input({ type: "number", value, min: 1, max: 100000, step: 1 }),
      { help: def.help },
    );
    return {
      node,
      read: () =>
        node.control.value === "" ? null : Number(node.control.value),
      error: node.error,
    };
  }
  if (def.type === "json") {
    // A setting this page has no words for yet: still editable, as its raw value.
    const node = field(def.label, input({ value: JSON.stringify(value) }), {
      help: "Raw value",
    });
    return {
      node,
      read: () => {
        try {
          return JSON.parse(node.control.value);
        } catch {
          return node.control.value;
        }
      },
      error: node.error,
    };
  }
  const list = def.type === "timezone" ? zones() : null;
  const node = field(
    def.label,
    input({ value, list, placeholder: def.placeholder }),
    { help: def.help },
  );
  return { node, read: () => node.control.value.trim(), error: node.error };
}

function limitRow(limit, current, onchange) {
  const { name, fallback } = limit;
  const start = current ?? fallback;
  const id = newId("limit");
  const isList = Array.isArray(fallback);
  let box;
  if (typeof fallback === "boolean") {
    box = select(
      [
        ["true", "Yes"],
        ["false", "No"],
      ],
      String(start),
      { id },
    );
  } else if (typeof fallback === "number")
    box = input({ id, type: "number", step: "any", value: start, min: 0 });
  else if (isList)
    box = h("textarea", {
      id,
      rows: 3,
      value: start.join("\n"),
      spellcheck: "false",
    });
  else box = input({ id, value: start, maxlength: 500 });
  const read = () => {
    if (typeof fallback === "boolean") return box.value === "true";
    if (typeof fallback === "number")
      return box.value === "" ? fallback : Number(box.value);
    return isList ? asLines(box.value) : box.value.trim();
  };
  const text = (value) =>
    typeof value === "boolean"
      ? value
        ? "Yes"
        : "No"
      : isList
        ? value.join(", ")
        : value === ""
          ? "empty"
          : String(value);
  const reset = button(
    "Reset",
    () => {
      box.value = isList ? fallback.join("\n") : String(fallback);
      update();
      box.focus();
    },
    {
      class: "btn btn-small",
      "aria-label": `Reset ${limitLabel(name)} to ${text(fallback)}`,
    },
  );
  const state = h("p", { class: "help" });
  const node = field(
    `${limitLabel(name)}${limitUnit(name) ? ` (${limitUnit(name)})` : ""}`,
    box,
    {
      after: reset,
      help: `Used by ${[...new Set(limit.checks)].slice(0, 3).join(", ")}${new Set(limit.checks).size > 3 ? " and others" : ""}.${isList ? " One per line." : ""}`,
    },
  );
  node.append(state);
  const changed = () => JSON.stringify(read()) !== JSON.stringify(fallback);
  const update = () => {
    const now = changed();
    reset.hidden = !now;
    state.textContent = now
      ? `Changed. The default is ${text(fallback)}.`
      : `Default.`;
    onchange();
  };
  box.addEventListener("input", update);
  return { name, node, read, changed, start: update, error: node.error };
}

async function edit(ctx, site) {
  const about = await meta();
  const defaults = Object.fromEntries(
    about.config.map((one) => [one.name, one.default]),
  );
  // Most people add a site in their own time zone. A site that exists keeps its own.
  if (!site) defaults.timezone = browserZone() || defaults.timezone;
  let kind =
    site?.kind || (KIND_TEXT[ctx.params.kind] ? ctx.params.kind : "onprem");
  ctx.title(site ? site.name : "Add a site");
  if (site) {
    rememberSite(site.id);
    fill(
      ctx.tools,
      sampleMark(site.kind),
      h(
        "a",
        { class: "btn", href: link("run", null, { site: site.id }) },
        "Run checks",
      ),
    );
  }
  const place = h("div", { class: "stack-l" });
  const name = field(
    "Name",
    input({ value: site?.name || "", maxlength: 100, name: "site-name" }),
    { help: "What your team calls this Citrix service." },
  );
  const slot = h("div");
  let parts = {};
  let limits = [];

  const draw = () => {
    const layout = LAYOUT[kind];
    const keep = Object.fromEntries(
      Object.entries(parts).map(([key, one]) => [key, one.read()]),
    );
    const value = (key) => keep[key] ?? site?.config[key] ?? defaults[key];
    parts = {};
    const make = (key) => {
      parts[key] = control(key, value(key));
      return parts[key].node;
    };
    const known = new Set(Object.keys(defaults));
    const first = layout.first.filter((key) => known.has(key)).map(make);
    const placed = new Set([
      ...layout.first,
      ...layout.groups.flatMap((group) => group[2]),
    ]);
    const other =
      kind === "demo"
        ? []
        : [...known].filter((key) => !placed.has(key) && !SETTINGS[key]);
    const groups = [
      ...layout.groups,
      ...(other.length ? [["Other settings", "", other]] : []),
    ].map(([title, note, keys]) =>
      details(
        title,
        h(
          "div",
          { class: "fields" },
          keys.filter((key) => known.has(key)).map(make),
        ),
        { note },
      ),
    );
    const changed = h("span");
    limits = [];
    const count = () => {
      const many = limits.filter((one) => one.changed()).length;
      changed.textContent = many
        ? `${number(many)} changed from the default`
        : "All as the default";
    };
    const limitParts = limitGroups(about.checks, kind).map(([title, list]) =>
      h(
        "div",
        { class: "stack-m" },
        h("h3", null, title),
        h(
          "div",
          { class: "fields" },
          list.map((limit) => {
            const row = limitRow(limit, site?.thresholds[limit.name], count);
            limits.push(row);
            return row.node;
          }),
        ),
      ),
    );
    limits.forEach((row) => row.start());
    fill(
      place,
      h("div", { class: "fields" }, name),
      layout.title ? h("h2", null, layout.title) : null,
      h("div", { class: "fields" }, first),
      h(
        "div",
        null,
        groups,
        details(
          "Limits",
          [
            h(
              "p",
              null,
              "What counts as a warning or an error on this site. Each one can be put back to its default.",
            ),
            limitParts,
          ],
          { note: changed },
        ),
      ),
    );
  };

  const save = h(
    "button",
    { class: "btn btn-main", type: "submit" },
    site ? "Save changes" : "Add this site",
  );
  /** The settings as they stand in the form, or null after marking the one that is missing. */
  const readConfig = () => {
    const config = { ...(site?.config || {}) };
    for (const [key, one] of Object.entries(parts)) {
      one.error("");
      config[key] = one.read();
    }
    const missing = { onprem: "controllers", cloud: "cloud_customer_id" }[kind];
    if (missing && !config[missing].length) {
      parts[missing].error(
        kind === "onprem"
          ? "Enter at least one Delivery Controller."
          : "Enter the customer ID.",
      );
      focusFirstError(place);
      return null;
    }
    return config;
  };
  /** Shows the server's answer at the setting it is about. False when it is about none. */
  const markSetting = (err, text) => {
    // The server starts with the setting, by its label or its key: "Controllers: enter a list".
    const [, key, said] = /^([^:]+): (.+)$/s.exec(err.message || "") || [];
    const target =
      parts[key] ||
      Object.entries(parts).find(
        ([name]) => SETTINGS[name]?.label.toLowerCase() === key?.toLowerCase(),
      )?.[1] ||
      limits.find((one) => one.name === key);
    if (!target) return false;
    target.error(`${said[0].toUpperCase()}${said.slice(1)}`);
    fill(slot, notice("error", h("p", null, text)));
    focusFirstError(place);
    return true;
  };
  const submit = () => {
    name.error(name.control.value.trim() ? "" : "Enter a name.");
    if (!name.control.value.trim()) return name.control.focus();
    const config = readConfig();
    if (!config) return;
    const thresholds = Object.fromEntries(
      limits
        .filter((one) => one.changed())
        .map((one) => [one.name, one.read()]),
    );
    const body = { name: name.control.value.trim(), kind, config, thresholds };
    return busy(save, "Saving", slot, async () => {
      try {
        const saved = site
          ? await put(`/api/sites/${site.id}`, body)
          : await post("/api/sites", body);
        say(site ? "Changes saved" : "Site added");
        const lost =
          site &&
          site.accounts.some((one) => one.state === "ready") &&
          saved.accounts.some((one) => one.state === "needs_password");
        ctx.go(
          "sites",
          String(saved.id),
          site ? (lost ? { note: "accounts" } : {}) : { note: "new" },
        );
      } catch (err) {
        if (!markSetting(err, "Not saved. Look at the marked setting."))
          throw err;
      }
    });
  };
  draw();

  const testSlot = h("div");
  const testButton = h("div", { class: "actions" });
  let test;
  const drawTest = () => {
    test = testPart(site, kind, {
      read() {
        fill(slot);
        const config = readConfig();
        return config && { kind, name: name.control.value.trim(), config };
      },
      failed: (err) =>
        markSetting(err, "Not tested. Look at the marked setting."),
    });
    fill(testSlot, test.node);
    fill(testButton, test.btn, test.result);
    testButton.hidden = !test.btn;
  };
  drawTest();

  const kindChoice = site
    ? null
    : radios(
        "Where does Citrix run?",
        Object.entries(KIND_TEXT).map(([id, [label, help]]) => [
          id,
          label,
          help,
        ]),
        kind,
        (value) => {
          kind = value;
          if (kind === "demo" && !name.control.value)
            name.control.value = "Sample hospital";
          draw();
          drawTest();
        },
        { class: "choices" },
      );
  if (!site && kind === "demo") name.control.value = "Sample hospital";

  const notes = {
    new:
      site?.kind === "demo"
        ? "The sample site is ready. Run the checks, or open Trends to see its last weeks."
        : "The site is added. If you have not tested its servers yet, do that below. Then run the checks.",
    accounts:
      "The servers or connection settings changed, so the saved accounts are locked until you enter their passwords again below.",
  };
  const page = form(
    submit,
    { class: "panel stack-l" },
    kindChoice,
    place,
    testSlot,
    slot,
    h(
      "div",
      { class: "actions" },
      save,
      testButton,
      h(
        "a",
        { class: "btn", href: link("sites") },
        site ? "Back to sites" : "Cancel",
      ),
    ),
  );
  // The name and the limits are not tested.
  onEdit(
    page,
    () => test.changed(),
    () => [name, ...limits.map((one) => one.node)],
  );
  fill(
    ctx.root,
    site && notes[ctx.params.note]
      ? notice(
          ctx.params.note === "accounts" ? "warning" : "good",
          h("p", null, notes[ctx.params.note]),
        )
      : null,
    page,
    site && site.kind !== "demo" ? accountPart(ctx, site) : null,
    site ? deletePart(ctx, site) : null,
  );
}

/**
 * The account to test with and the button. It works on what `read()` gives from the form now, saved or not:
 * {kind, name, config}, or null when something is missing. `failed(err)` shows a refused setting at its
 * field and says whether it could.
 */
function testPart(site, kind, { read, failed }) {
  if (kind === "demo")
    return {
      node: h(
        "p",
        { class: "quiet" },
        "Sample data needs no account and no servers, so there is nothing to test.",
      ),
      changed: () => {},
    };
  const cloud = kind === "cloud";
  const who = signIn(site || { accounts: [] }, {
    windows: cloud
      ? "Only Citrix Cloud and the addresses to connect to or ping are tested. Addresses that Windows PCs test need the account too."
      : "Only the Director OData address and the addresses to connect to or ping are tested. Addresses that Windows PCs test need the account too.",
    cloud,
  });
  const test = testControl("Test servers", {
    title: "Not everything works yet",
    async ask() {
      const form = read();
      if (!form) return null;
      const body = { site_id: site?.id ?? null, ...form };
      // A cloud site may have no server of its own. The Windows account is then not needed at all.
      const leave = cloud && !asksWindows(form.config) ? ["windows"] : [];
      try {
        return await who.send(
          (credentials) => post("/api/sites/test", { ...body, ...credentials }),
          { leave },
        );
      } catch (err) {
        if (failed(err)) return null;
        throw err;
      }
    },
  });
  const node = h(
    "section",
    { class: "stack-m test-part" },
    h("h2", null, "Test the servers"),
    h(
      "p",
      { class: "quiet" },
      `Signs in to each server above and tries each address. You need not save first. A password is tried on one server before the others, so a wrong one does not lock the account. A green check means that the account was accepted and everything answered. It does not prove that the account may read Citrix: the first run shows that.`,
    ),
    who.node,
  );
  // Enter in the form saves. In this part it tests.
  node.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.isComposing) return;
    if (!event.target.matches("input:not([type=radio], [type=checkbox])"))
      return;
    event.preventDefault();
    test.start();
  });
  const stop = onIdentity((reason) =>
    node.isConnected ? test.changed(reason) : stop(),
  );
  return { node, btn: test.btn, result: test.result, changed: test.changed };
}

function accountPart(ctx, site) {
  const kinds = site.kind === "cloud" ? ["windows", "cloud"] : ["windows"];
  const title = {
    windows: "Windows account",
    cloud: "Citrix Cloud API client",
  };
  return h(
    "section",
    { class: "panel stack-m" },
    h("h2", null, "Saved accounts"),
    h(
      "p",
      { class: "quiet" },
      "Schedules need a saved account. Passwords are stored encrypted, are never shown again and only work for this site's servers.",
    ),
    kinds.map((kind) => {
      const saved = site.accounts.find((one) => one.kind === kind);
      const slot = h("div");
      const name = field(
        kind === "windows" ? "User name" : "Client ID",
        input({
          value: saved?.username || "",
          autocomplete: kind === "windows" ? "username" : "off",
          maxlength: 256,
        }),
        {
          help: kind === "windows" ? "As DOMAIN\\name or name@domain" : null,
        },
      );
      const secret = field(
        kind === "windows" ? "Password" : "Client secret",
        input({
          type: "password",
          autocomplete: kind === "windows" ? "current-password" : "off",
          maxlength: 1024,
        }),
      );
      const save = h(
        "button",
        { class: "btn", type: "submit" },
        saved ? "Replace account" : "Save account",
      );
      const submit = () => {
        const body = {
          username: name.control.value.trim(),
          secret: secret.control.value,
        };
        secret.control.value = "";
        name.error(body.username ? "" : "Enter a name.");
        secret.error(body.secret ? "" : "Enter it here.");
        if (!body.username || !body.secret)
          return focusFirstError(name.parentElement);
        return busy(save, "Saving", slot, async () => {
          await put(`/api/sites/${site.id}/accounts/${kind}`, body);
          say("Account saved");
          ctx.go("sites", String(site.id));
        });
      };
      const remove = saved
        ? button(
            "Delete account",
            async () => {
              if (
                !(await confirmDialog(
                  "Delete this saved account?",
                  `${saved.username} is removed from the app. Schedules of this site then pause until an account is saved again.`,
                  "Delete account",
                  { danger: true },
                ))
              )
                return;
              await busy(remove, "Deleting", slot, async () => {
                await del(`/api/sites/${site.id}/accounts/${kind}`);
                say("Account deleted");
                ctx.go("sites", String(site.id));
              });
            },
            { class: "btn btn-danger" },
          )
        : null;
      return form(
        submit,
        { class: "stack-s" },
        h("h3", null, title[kind]),
        saved
          ? h(
              "p",
              null,
              badge(
                ACCOUNT_STATE[saved.state].status,
                ACCOUNT_STATE[saved.state].text,
              ),
              h(
                "span",
                { class: "quiet" },
                `. ${saved.username}, saved ${dateTime(saved.updated_at, site.config.timezone)}${zoneNote(site.config.timezone)}`,
              ),
            )
          : h("p", { class: "quiet" }, "None saved."),
        h("div", { class: "fields" }, name, secret),
        h("div", { class: "actions" }, save, remove),
        slot,
      );
    }),
  );
}

function deletePart(ctx, site) {
  const slot = h("div");
  const remove = button(
    "Delete this site",
    async () => {
      const text = `${site.name} is deleted with its saved accounts, trends and schedules. This cannot be undone. Finished results and the audit trail stay. Nothing on your Citrix servers changes.`;
      if (
        !(await confirmDialog(
          `Delete ${site.name}?`,
          text,
          "Delete this site",
          { danger: true },
        ))
      )
        return;
      await busy(remove, "Deleting", slot, async () => {
        await del(`/api/sites/${site.id}`);
        say("Site deleted");
        ctx.go("sites");
      });
    },
    { class: "btn btn-danger" },
  );
  return h("section", { class: "stack-s" }, slot, h("div", null, remove));
}
