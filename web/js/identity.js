// "Working as": the stated name for the audit trail, and the account this page uses on the Citrix servers.
//
// The name is kept in the browser. The account is not: it lives in `held` below, in this tab only, and is
// gone after a reload, when the page closes, after an hour without use and as soon as a server refuses it.

import { get, operator, post, query, setOperator } from "./api.js";
import {
  button,
  dialog,
  field,
  focusFirstError,
  form,
  h,
  input,
  notice,
  radios,
  say,
  select,
} from "./dom.js";
import { dateTime } from "./format.js";
import { isActive, lastSite, sites } from "./state.js";
import { onEdit, testControl } from "./testing.js";

export const IDLE_MINUTES = 60;
const IDLE = IDLE_MINUTES * 60 * 1000;

/** Why the account is gone, when the person did not do it. */
export const GONE = {
  refused: "The account was refused, so it was forgotten. Enter it again.",
  time: `The account was forgotten after ${IDLE_MINUTES} minutes without use.`,
};

// {id, kind, domain, user, username, password, until}. Never exported: see heldAccount. The server does not
// try the account before `until`, a time in milliseconds or 0.
let held = null;
let gone = "";
let lastId = 0;
let timer;
let blockTimer;
let usedAt = 0;
const listeners = new Set();
const runs = new Map(); // run -> the account it was started with

// Names -----------------------------------------------------------------------------

// The same rule as check_windows_name in app/sites.py.
const WINDOWS_NAME =
  /^([^\\/@[\]:;|=,+*?<>"\s]+\\[^\\/[\]:;|=,+*?<>"]+|[^\\@\s]+@[^\\@\s]+)$/;
const UNPRINTABLE = /(?! )[\p{C}\p{Z}]/u;

export const windowsName = (name) =>
  [...name].length <= 256 && !UNPRINTABLE.test(name) && WINDOWS_NAME.test(name);

/** The domain and user in DOMAIN\name or name@domain. A bare name has an empty domain. */
export function splitName(text) {
  const name = text.trim();
  const slash = name.indexOf("\\");
  const at = name.lastIndexOf("@");
  if (at > 0 && at < name.length - 1)
    return { domain: name.slice(at + 1), user: name.slice(slash + 1, at) };
  if (slash > 0)
    return { domain: name.slice(0, slash), user: name.slice(slash + 1) };
  return { domain: "", user: name };
}

/** A DNS name goes behind the user (name@corp.example), a short domain name before it (CORP\name). */
export const joinName = (domain, user) =>
  /[^.]\.[^.]/.test(domain) ? `${user}@${domain}` : `${domain}\\${user}`;

/** What is wrong with an account, by field. Empty when it can be used. */
export function accountErrors({ domain, user, password }) {
  const found = {};
  if (!domain) found.domain = "Enter the domain of the account.";
  else if (!windowsName(joinName(domain, "x")))
    found.domain =
      "Enter only the domain, such as HOSPITAL or hospital.example.";
  if (!user) found.user = "Enter the user name.";
  else if (!found.domain && domain && !windowsName(joinName(domain, user)))
    found.user =
      user.includes(" ") && windowsName(joinName("X", user))
        ? "A user name with a space needs the short domain name, such as HOSPITAL."
        : "This user name has a character that Windows does not allow, or is too long.";
  if (!password) found.password = "Enter the password.";
  return found;
}

// The held account --------------------------------------------------------------------

/** Calls back after each change with the reason: "", "refused", "time" or "blocked". Returns a way to stop. */
export function onIdentity(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function changed(reason = "") {
  for (const listener of [...listeners]) listener(reason);
}

function rest() {
  clearTimeout(timer);
  usedAt = Date.now();
  timer = setTimeout(() => forget("time"), IDLE);
}

// A computer that slept may wake up before its timer does.
const expired = () => held && Date.now() - usedAt >= IDLE;

/** The account without its password: {id, kind, domain, user, username, until}, or null. */
export function heldAccount() {
  if (expired()) forget("time");
  if (!held) return null;
  if (held.until <= Date.now()) held.until = 0;
  const { password: _, ...shown } = held;
  return shown;
}

/** Why the last account is gone, or "". */
export const goneReason = () => gone;

export function holdAccount({ kind, domain, user, password }) {
  const username = joinName(domain, user);
  // The same account entered again keeps its id, as an answer about it may still be on its way.
  const id = sameAccount(username, password) || ++lastId;
  // The server blocks a name, whatever the password.
  const until = held && sameName(held.username, username) ? held.until : 0;
  held = { id, kind, domain, user, username, password, until };
  gone = "";
  rest();
  changed();
}

export function forget(reason = "") {
  if (!held && !gone) return;
  held = null;
  gone = reason;
  clearTimeout(timer);
  clearTimeout(blockTimer);
  changed(reason);
}

const sameName = (one, other) => one.toLowerCase() === other.toLowerCase();

/**
 * {id, username, password} for one request that a person just asked for, or null. Give what the server
 * says to `answered`, so that a refused password is not sent again.
 */
export function takeAccount() {
  if (!heldAccount()) return null;
  rest();
  return { id: held.id, username: held.username, password: held.password };
}

/**
 * The id of the held account when these are its name and password, else null. Ask when the answer is there:
 * the account may have been kept, or replaced, while the server was busy.
 */
export const sameAccount = (username, password) =>
  heldAccount() &&
  sameName(held.username, username) &&
  held.password === password
    ? held.id
    : null;

// Refusals ------------------------------------------------------------------------------

// The words of app/signin.py, app/runs.py and app/routes/profiles.py for a refused Windows account.
const REFUSED = [
  /^(Not tried\. )?The user name or password was refused\./,
  /^The account was refused during the run\./,
  /^The profile could not be read: .* refused the user name or password$/,
];

export const isRefusal = (text) =>
  REFUSED.some((pattern) => pattern.test(text || ""));

// Not a refusal of this password: nothing was tried.
const BLOCKED =
  /^(?:Not tried\. )?This account was refused too often\..* until (\d{4}-\d\d-\d\d) (\d\d:\d\d) UTC\./;

/** Until when the server does not try the Windows account, as a time in milliseconds, or 0. */
export function blockedUntil(text) {
  const [, day, time] = BLOCKED.exec(text || "") || [];
  return day ? Date.parse(`${day}T${time}:00Z`) : 0;
}

/** What to say about an account from heldAccount() that the server does not try for now, or "". */
export const blockedText = (account) =>
  account?.until
    ? `Refused too often. Not tried again until ${dateTime(new Date(account.until).toISOString())}.`
    : "";

/** Whether a line of a test says that the Windows account itself is refused. */
const refusedRow = (row) =>
  row.code
    ? row.account === "windows" && ["password", "account"].includes(row.code)
    : !row.ok && row.target !== "Citrix Cloud" && isRefusal(row.message);

const blockedRow = (row) =>
  row.account === "windows" && row.code === "blocked" && row.until;

function refused(id) {
  // A late answer about an earlier account says nothing about the one that replaced it.
  if (held && held.id === id) forget("refused");
}

function blocked(id, until) {
  if (!held || held.id !== id || held.until === until) return;
  held.until = until;
  clearTimeout(blockTimer);
  // Once more when the time is over, so that the page no longer says it.
  if (until > Date.now())
    blockTimer = setTimeout(() => changed("blocked"), until - Date.now());
  changed("blocked");
}

function told(id, text) {
  if (isRefusal(text)) refused(id);
  else if (blockedUntil(text)) blocked(id, blockedUntil(text));
}

/**
 * `said` is an error, the rows of a connection test, {run, site_id} for a run that has started, or
 * {cleanup} for a clean-up, whose own page says how it ended. */
export function answered(id, said) {
  if (!id || !said) return;
  if (said instanceof Error) {
    told(id, said.message);
  } else if (Array.isArray(said)) {
    const waits = said.find(blockedRow);
    if (said.some(refusedRow)) refused(id);
    else if (waits) blocked(id, Date.parse(waits.until));
    else if (said.some((row) => row.ok && row.account === "windows"))
      blocked(id, 0);
  } else if (said.run) {
    runs.set(said.run, id);
    watch(id, said);
  } else if (said.cleanup) {
    runs.set(said.cleanup, id);
  }
}

/** Says how a run ended. Runs that did not use the held account are ignored. */
export function runEnded(run, message) {
  told(runs.get(run), message);
  runs.delete(run);
}

/** The run goes on when its page is left, so its end is watched here too. */
async function watch(id, { run, site_id }) {
  for (let turn = 0; runs.has(run) && held?.id === id; turn++) {
    // The password is tried in the first moments.
    await new Promise((go) => setTimeout(go, turn < 20 ? 1500 : 10000));
    let row;
    try {
      row = (await get(`/api/runs${query({ site_id, limit: 20 })}`)).find(
        (one) => one.id === run,
      );
    } catch {
      continue; // The app is away for a moment.
    }
    if (row && isActive(row)) continue;
    runEnded(run, row?.message);
  }
  runs.delete(run);
}

// The dialog ------------------------------------------------------------------------------

export const KINDS = {
  none: "None: ask me each time",
  domain: "Domain account",
  service: "Service account",
};

/** "HOSPITAL\svc-citrix, service account" */
export const accountLabel = (account) =>
  account.username + (account.kind === "service" ? ", service account" : "");

/**
 * The account part of the dialog. `read()` checks the fields and gives {kind: "none"},
 * {kind, domain, user, username, password}, or {kind, held: true, ...} when the password was left empty and
 * the held account is meant; false when something is wrong, which is then shown at the field. `extra` is
 * shown below the fields.
 */
export function accountFields(extra) {
  const now = heldAccount();
  const domain = field(
    "Domain",
    input({
      value: now?.domain || "",
      maxlength: 256,
      name: "domain",
      autocapitalize: "none",
    }),
    { help: "The short name, such as HOSPITAL, or the full name." },
  );
  const user = field(
    "User name",
    input({
      value: now?.user || "",
      maxlength: 256,
      name: "username",
      autocomplete: "off",
      autocapitalize: "none",
    }),
    { help: "You can also paste DOMAIN\\name or name@domain here." },
  );
  const password = field(
    "Password",
    input({
      type: "password",
      maxlength: 1024,
      name: "password",
      autocomplete: "new-password", // browsers fill in or save the others
    }),
    {
      help: `Stays in this tab only. It is forgotten when you reload or close the page, after ${IDLE_MINUTES} minutes without use, or when a server refuses it. Do not let the browser save it.${now ? " Leave it empty to keep the one you entered." : ""}`,
    },
  );
  const split = () => {
    const found = splitName(user.control.value);
    if (!found.domain || !found.user) return;
    domain.control.value = found.domain;
    user.control.value = found.user;
    domain.error("");
  };
  user.control.addEventListener("change", split);
  user.control.addEventListener("paste", () => setTimeout(split));
  const fields = h(
    "div",
    { class: "stack-m" },
    h(
      "p",
      { class: "quiet" },
      "This need not be the account that is signed in to this computer. It needs read access to Citrix and, for server checks, local administrator rights. A managed service account (gMSA) has no password to type, so it cannot be used here.",
    ),
    h("div", { class: "fields" }, domain, user),
    password,
    h(
      "p",
      { class: "quiet" },
      "Schedules cannot use it, because they run without this page. For those, save an account on the page of the site. Citrix Cloud needs an API client instead, which you enter for each run or save for the site.",
    ),
    extra,
  );
  const show = (value) => {
    fields.hidden = value === "none";
  };
  const start = now?.kind || "none";
  const kind = radios(
    "Account for the Citrix servers",
    Object.entries(KINDS),
    start,
    show,
  );
  show(start);
  return {
    node: h("div", { class: "stack-m" }, kind, fields),
    edited: fields,
    clear: () => (password.control.value = ""),
    /** After a refusal, so that the same password is not tried or kept by mistake. */
    refuse(code) {
      password.control.value = "";
      password.error(
        code === "account"
          ? "The server did not accept this account. When that is solved, enter the password again."
          : "This password was refused. Enter it again.",
      );
    },
    /** To see whether the account in the fields is still the one that was sent. */
    typed: () =>
      [domain, user, password].map((one) => one.control.value).join("\n"),
    read() {
      if (kind.value === "none") return { kind: "none" };
      split();
      const given = {
        kind: kind.value,
        domain: domain.control.value.trim(),
        user: user.control.value.trim(),
        password: password.control.value,
      };
      const username = joinName(given.domain, given.user);
      const kept = heldAccount();
      const keeps =
        !given.password && Boolean(kept) && sameName(kept.username, username);
      const wrong = accountErrors(keeps ? { ...given, password: "-" } : given);
      domain.error(wrong.domain);
      user.error(wrong.user);
      password.error(wrong.password);
      if (Object.keys(wrong).length) return false;
      return keeps
        ? { kind: given.kind, ...pick(kept), held: true }
        : { ...given, username };
    },
  };
}

const pick = ({ domain, user, username }) => ({ domain, user, username });

/** Keeps what accountFields().read() gave. */
function keep(given) {
  if (given.kind === "none") return forget();
  if (!given.held) return holdAccount(given);
  if (held) held.kind = given.kind;
  changed();
}

const OTHER = "other";

/** The places to test an account: saved sites with servers, and any server by its name. */
export function testPlaces(list, last) {
  const real = list.filter((site) => site.kind !== "demo");
  const wanted =
    real.length === 1 ? real[0] : real.find((s) => `${s.id}` === last);
  const options = [
    ...real.map((site) => [String(site.id), site.name]),
    [OTHER, "Another server"],
  ];
  if (wanted || !real.length)
    return { options, start: wanted ? String(wanted.id) : OTHER };
  return { options: [["", "Choose a site"], ...options], start: "" };
}

/** "Test account": tries what is in the fields now on one server, before it is kept. */
function accountTest() {
  const where = field("Test on", select([[OTHER, "Another server"]], OTHER), {
    help: "Only a server can say whether an account is right. For a site, the first server that answers is asked.",
  });
  const server = field(
    "Server name",
    input({
      maxlength: 253,
      name: "test-server",
      autocapitalize: "none",
      placeholder: "ddc1.hospital.example",
    }),
    { help: "A Windows server with remote management (WinRM) on, port 5985." },
  );
  const show = () => {
    server.hidden = where.control.value !== OTHER;
    where.error("");
    server.error("");
  };
  where.control.addEventListener("change", show);
  sites()
    .then((list) => {
      // Somebody who is already typing a server name keeps it.
      if (server.control.value) return;
      const { options, start } = testPlaces(list, lastSite());
      where.control.replaceChildren(
        ...options.map(([value, text]) => h("option", { value }, text)),
      );
      where.control.value = start;
      show();
    })
    .catch(() => {}); // Without the list a server can still be typed.
  let account;
  const ask = async () => {
    const given = account.read();
    const typed = server.control.value.trim();
    const other = where.control.value === OTHER;
    where.error(where.control.value ? "" : "Choose where to test the account.");
    server.error(other && !typed ? "Enter the name of a server." : "");
    if (!given || !where.control.value || (other && !typed)) {
      focusFirstError(account.node);
      return null;
    }
    const { username, password } = given.held ? takeAccount() || {} : given;
    if (!password) return null;
    const sent = account.typed();
    // Only now: "Save" may have kept this account while the server was busy.
    const answer = (said) => answered(sameAccount(username, password), said);
    try {
      const said = await post("/api/account/test", {
        windows: { username, password },
        ...(other
          ? { server: typed }
          : { site_id: Number(where.control.value) }),
      });
      const refusal = said.find(refusedRow);
      if (refusal && account.typed() === sent) account.refuse(refusal.code);
      answer(said);
      return said;
    } catch (err) {
      answer(err);
      const [, text] = /^controllers: (.+)$/s.exec(err.message) || [];
      if (!text || server.control.value.trim() !== typed) throw err;
      server.error(text.charAt(0).toUpperCase() + text.slice(1));
      focusFirstError(account.node);
      return null;
    }
  };
  const test = testControl("Test account", {
    title: "The account test did not succeed",
    ask,
    accountOnly: true,
  });
  // Enter here tests; in the other fields it saves.
  server.control.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.isComposing) return;
    event.preventDefault();
    test.start();
  });
  return {
    node: h(
      "div",
      { class: "stack-m" },
      h("div", { class: "fields" }, where, server),
      h("div", { class: "actions" }, test.btn, test.result),
    ),
    connect(fields) {
      account = fields;
      onEdit(fields.edited, test.changed);
      const stop = onIdentity((reason) =>
        test.btn.isConnected ? test.changed(reason) : stop(),
      );
    },
  };
}

export function identityDialog() {
  const name = field(
    "Name",
    input({
      value: operator(),
      maxlength: 100,
      autocomplete: "name",
      name: "name",
    }),
    {
      help: "For the audit trail. It is written next to what you start or change. The app has no sign-in, so the name is stated, not verified. It is kept in this browser.",
    },
  );
  const test = accountTest();
  const account = accountFields(test.node);
  test.connect(account);
  // Clear now: the close event waits for the next painted frame.
  const shut = () => {
    account.clear();
    box.close();
  };
  const save = () => {
    const given = account.read();
    if (!given) return focusFirstError(box);
    setOperator(name.control.value.trim());
    keep(given);
    shut();
    say(
      given.kind === "none"
        ? "Saved"
        : "Saved. The password stays in this tab only",
    );
  };
  const state = h("div");
  const showState = () => {
    const text = blockedText(heldAccount()) || GONE[gone];
    state.hidden = !text;
    state.replaceChildren(text ? notice("warning", h("p", null, text)) : "");
  };
  showState();
  const stop = onIdentity(() => (state.isConnected ? showState() : stop()));
  const box = dialog(
    "Working as",
    form(
      save,
      { id: "identity-form", class: "stack-m" },
      state,
      name,
      account.node,
    ),
    [
      button("Cancel", shut),
      heldAccount()
        ? button("Forget account", () => {
            forget();
            shut();
            say("Account forgotten");
          })
        : null,
      h(
        "button",
        { class: "btn btn-main", type: "submit", form: "identity-form" },
        "Save",
      ),
    ],
    { wide: true },
  );
  box.addEventListener("close", account.clear);
  name.control.focus();
  return box;
}

// Also when the browser keeps the page to come back to.
globalThis.addEventListener?.("pagehide", () => forget());
