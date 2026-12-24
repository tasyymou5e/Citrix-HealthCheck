// Settings: mail, syslog, how long data is kept, the log, the sign-in limit and the report.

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
  say,
  select,
} from "../dom.js";
import { namedField } from "../findings.js";
import { ACCOUNT_STATE } from "../signin.js";

const LOGO_LIMIT = 500 * 1024;

export async function render(ctx) {
  const saved = await get("/api/settings", ctx.signal);
  fill(
    ctx.root,
    mail(ctx, saved),
    syslog(ctx, saved),
    retention(ctx, saved),
    logs(ctx, saved),
    limit(ctx, saved),
    report(ctx, saved),
  );
}

/** One group of settings with its own save button, so an error stays next to what caused it. */
function group(ctx, { name, title, text, body, fields, read, extra }) {
  const slot = h("div");
  const save = h(
    "button",
    { class: "btn btn-main", type: "submit" },
    "Save changes",
  );
  const node = form(
    () => {
      fill(slot); // "Saved." from before would stand beside a refusal
      const values = read();
      if (!values) return focusFirstError(node);
      for (const one of fields) one.error("");
      return busy(save, "Saving", slot, async () => {
        try {
          await put("/api/settings", { [name]: values });
        } catch (err) {
          // The server starts with the label of the setting, as in "Recipients: ...".
          const labels = new Map(fields.map((one) => [labelOf(one), one]));
          const found =
            err.isApi && namedField(err.message, [...labels.keys()]);
          if (!found) throw err;
          labels.get(found[0]).error(found[1]);
          focusFirstError(node);
          fill(
            slot,
            notice(
              "error",
              h("p", null, "Not saved. Look at the marked setting."),
            ),
          );
          return;
        }
        say(`${title}: changes saved`);
        fill(slot, notice("good", h("p", null, "Saved.")));
        extra?.onsaved?.(values);
      });
    },
    { class: "panel stack-m", "aria-label": title },
    h("h2", null, title),
    text ? h("p", { class: "quiet" }, text) : null,
    body,
    slot,
    h("div", { class: "actions" }, save, extra?.actions),
  );
  return node;
}

const labelOf = (node) => node.querySelector("label").textContent;

const numberField = (label, value, [min, max], help) =>
  field(label, input({ type: "number", min, max, step: 1, value }), {
    help: `${help ? `${help} ` : ""}From ${min} to ${max}.`,
  });

function wholeNumbers(fields) {
  let good = true;
  const values = {};
  for (const [name, node] of Object.entries(fields)) {
    const { min, max, value } = node.control;
    const ok =
      /^\d+$/.test(value) &&
      Number(value) >= Number(min) &&
      Number(value) <= Number(max);
    node.error(ok ? "" : `Enter a whole number from ${min} to ${max}.`);
    good &&= ok;
    values[name] = Number(value);
  }
  return good ? values : null;
}

function mail(ctx, { mail: now, mail_account: account }) {
  const on = check(
    "Send reports by mail",
    { checked: now.enabled },
    "Schedules decide which reports are sent.",
  );
  const host = field(
    "Mail server",
    input({ value: now.host, placeholder: "smtp.hospital.example" }),
  );
  const port = numberField("Mail server port", now.port, [1, 65535]);
  const tls = field(
    "Mail security",
    select(
      [
        ["starttls", "STARTTLS (usual on port 587)"],
        ["tls", "TLS from the start (usual on port 465)"],
        ["none", "None. The report is sent readable to anyone on the way"],
      ],
      now.tls,
    ),
  );
  const from = field(
    "Sender",
    input({
      type: "email",
      value: now.from,
      placeholder: "citrix-health@hospital.example",
    }),
  );
  const to = field(
    "Recipients",
    h("textarea", {
      rows: 3,
      value: now.to.join("\n"),
      spellcheck: "false",
      autocomplete: "off",
    }),
    { help: "One address per line." },
  );
  const format = field(
    "Send as",
    select(
      [
        ["both", "HTML and Word"],
        ["html", "HTML"],
        ["docx", "Word"],
      ],
      now.format,
    ),
  );
  const password = check("The mail server needs a sign-in", {
    checked: now.use_password,
  });
  const testSlot = h("div", { "aria-live": "polite" });
  const test = button("Send a test mail", () =>
    busy(test, "Sending", testSlot, async () => {
      const found = await post("/api/settings/mail-test");
      fill(
        testSlot,
        notice(
          found.sent ? "good" : "error",
          h(
            "p",
            null,
            found.sent
              ? "The mail server took the test mail. Check that it arrived."
              : `The test mail was not sent. ${found.reason || ""}`,
          ),
        ),
      );
    }),
  );
  const read = () => {
    const ports = wholeNumbers({ port });
    const values = {
      enabled: on.box.checked,
      host: host.control.value.trim(),
      port: ports?.port,
      tls: tls.control.value,
      from: from.control.value.trim(),
      to: to.control.value
        .split(/[\n,;]+/)
        .map((line) => line.trim())
        .filter(Boolean),
      format: format.control.value,
      use_password: password.box.checked,
    };
    // Reports can only be sent when these are known.
    const needed = [
      [host, values.host, "Enter the mail server."],
      [from, values.from, "Enter the sender."],
      [to, values.to.length, "Enter at least one recipient."],
    ];
    let good = Boolean(ports);
    for (const [node, given, text] of needed) {
      const missing = values.enabled && !given;
      node.error(missing ? text : "");
      good &&= !missing;
    }
    return good ? values : null;
  };
  const main = group(ctx, {
    name: "mail",
    title: "Mail",
    text: "The test uses the settings that are saved.",
    body: [
      on,
      h("div", { class: "fields" }, host, port, tls, from, to, format),
      password,
    ],
    fields: [host, port, tls, from, to, format],
    read,
    extra: { actions: test },
  });
  main.querySelector(".actions").after(testSlot);

  const slot = h("div");
  const state = ACCOUNT_STATE[account.state];
  const user = field(
    "User name",
    input({ value: account.username || "", autocomplete: "username" }),
  );
  const secret = field(
    "Password",
    input({
      type: "password",
      autocomplete: "current-password",
      maxlength: 1024,
    }),
  );
  const save = h("button", { class: "btn", type: "submit" }, "Save sign-in");
  const remove = button(
    "Delete sign-in",
    async () => {
      if (
        !(await confirmDialog(
          "Delete the mail sign-in?",
          "The app then sends mail without signing in.",
          "Delete sign-in",
          { danger: true },
        ))
      )
        return;
      await busy(remove, "Deleting", slot, async () => {
        await del("/api/settings/mail-password");
        say("Mail sign-in deleted");
        ctx.reload();
      });
    },
    { class: "btn btn-danger" },
  );
  const sign = form(
    () => {
      const body = {
        username: user.control.value.trim(),
        secret: secret.control.value,
      };
      secret.control.value = "";
      user.error(body.username ? "" : "Enter the user name.");
      secret.error(body.secret ? "" : "Enter the password.");
      if (!body.username || !body.secret) return focusFirstError(sign);
      return busy(save, "Saving", slot, async () => {
        await put("/api/settings/mail-password", body);
        say("Mail sign-in saved");
        ctx.reload();
      });
    },
    { class: "panel stack-m" },
    h("h2", null, "Mail sign-in"),
    h(
      "p",
      null,
      state ? badge(state.status, state.text) : "No sign-in is saved.",
    ),
    h(
      "p",
      { class: "quiet" },
      "Save the mail server first. The password is stored encrypted for that server only and is never shown again.",
    ),
    h("div", { class: "fields" }, user, secret),
    slot,
    h(
      "div",
      { class: "actions" },
      save,
      account.state === "none" ? null : remove,
    ),
  );
  return [main, sign];
}

function syslog(ctx, { syslog: now }) {
  const on = check(
    "Send results to a syslog server",
    { checked: now.enabled },
    "After each run: one message with the totals, then one for each error, warning and value that is not known.",
  );
  const host = field(
    "Syslog server",
    input({ value: now.host, placeholder: "logs.hospital.example" }),
  );
  const port = numberField("Syslog server port", now.port, [1, 65535]);
  const protocol = field(
    "Syslog protocol",
    select(
      [
        ["udp", "UDP (a lost message is not noticed)"],
        ["tcp", "TCP"],
      ],
      now.protocol,
    ),
    { help: "Neither is encrypted. Keep the server on the same network." },
  );
  return group(ctx, {
    name: "syslog",
    title: "Syslog",
    body: [on, h("div", { class: "fields" }, host, port, protocol)],
    fields: [host, port, protocol],
    read: () => {
      const ports = wholeNumbers({ port });
      return (
        ports && {
          enabled: on.box.checked,
          host: host.control.value.trim(),
          port: ports.port,
          protocol: protocol.control.value,
        }
      );
    },
  });
}

function retention(ctx, { retention: now }) {
  const fields = {
    raw_days: numberField(
      "Single readings, in days",
      now.raw_days,
      [1, 365],
      "Older periods keep hourly figures only.",
    ),
    hourly_months: numberField(
      "Hourly figures, in months",
      now.hourly_months,
      [1, 60],
    ),
    run_months: numberField(
      "Runs and their results, in months",
      now.run_months,
      [1, 120],
    ),
  };
  return group(ctx, {
    name: "retention",
    title: "How long data is kept",
    text: "Older data is deleted once a day. A shorter time deletes data at the next clean-up, and it cannot be brought back. The audit trail is always kept.",
    body: h("div", { class: "fields" }, Object.values(fields)),
    fields: Object.values(fields),
    read: () => wholeNumbers(fields),
  });
}

function logs(ctx, { logs: now }) {
  const verbose = check(
    "Verbose log",
    { checked: now.verbose },
    "Also writes each call to a server, each web request and each step of a run. Turn it off to keep only the main events.",
  );
  const fields = {
    keep_days: numberField("Days to keep log entries", now.keep_days, [1, 365]),
    max_mb: numberField(
      "Largest size of the log, in MB",
      now.max_mb,
      [10, 5000],
      "The oldest entries are deleted first.",
    ),
  };
  return group(ctx, {
    name: "logs",
    title: "Logs",
    text: "The app's own log is kept on this computer, apart from the database. Changes apply at once.",
    body: [verbose, h("div", { class: "fields" }, Object.values(fields))],
    fields: Object.values(fields),
    read: () => {
      const values = wholeNumbers(fields);
      return values && { verbose: verbose.box.checked, ...values };
    },
  });
}

function limit(ctx, { logon_limit: now }) {
  const fields = {
    tries: numberField(
      "Refused sign-ins before the app stops",
      now.tries,
      [1, 10],
      "Keep this below the lockout limit of your domain.",
    ),
    minutes: numberField("Within how many minutes", now.minutes, [5, 1440]),
  };
  return group(ctx, {
    name: "logon_limit",
    title: "Sign-in limit",
    text: "The app stops using an account that is refused, so your domain does not lock it.",
    body: h("div", { class: "fields" }, Object.values(fields)),
    fields: Object.values(fields),
    read: () => wholeNumbers(fields),
  });
}

function report(ctx, { report: now }) {
  let logo = now.logo_png_base64;
  const mask = check(
    "Hide user names in reports",
    { checked: now.mask_users },
    "People are shown as User 1, User 2 and so on. You can change this for each download.",
  );
  const view = h("div");
  const file = field(
    "Logo",
    h("input", { type: "file", accept: "image/png" }),
    {
      help: "A PNG picture of at most 500 KB. It is shown at the top of each report.",
    },
  );
  const remove = button(
    "Remove logo",
    () => {
      logo = "";
      file.control.value = "";
      draw();
      file.control.focus();
    },
    { class: "btn btn-small" },
  );
  const draw = () =>
    fill(
      view,
      logo
        ? h(
            "div",
            { class: "stack-s" },
            h("img", {
              class: "logo",
              src: `data:image/png;base64,${logo}`,
              alt: "The logo in the report",
            }),
            h("div", null, remove),
          )
        : h("p", { class: "quiet" }, "No logo is set."),
    );
  file.control.addEventListener("change", async () => {
    const picked = file.control.files[0];
    file.error("");
    if (!picked) return;
    if (picked.type !== "image/png") return file.error("Choose a PNG picture.");
    if (picked.size > LOGO_LIMIT)
      return file.error("That picture is larger than 500 KB.");
    const data = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(reader.error);
      reader.readAsDataURL(picked);
    }).catch(() => "");
    if (!data)
      return file.error("The picture could not be read. Choose it again.");
    const picture = data.split(",")[1];
    // Every PNG file starts with the same eight bytes.
    if (!picture?.startsWith("iVBORw0KGgo"))
      return file.error("That file is not a PNG picture. Choose another one.");
    logo = picture;
    draw();
  });
  draw();
  return group(ctx, {
    name: "report",
    title: "Reports",
    body: [file, view, mask],
    fields: [file],
    read: () => ({ logo_png_base64: logo, mask_users: mask.box.checked }),
  });
}
