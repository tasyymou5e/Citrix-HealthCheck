// "Test account" and "Test servers": one button, a green check when everything worked, else a window that
// says what did not and what to do. The server gives each line a code (see _code in app/routes/core.py).

import { badge, busy, button, dialog, fill, h } from "./dom.js";
import { dateTime, number, plural } from "./format.js";

const WINDOWS_TARGETS = [
  "controllers",
  "cloud_connectors",
  "storefront_servers",
  "pvs_servers",
  "license_server",
  "sampled_hosts",
  "probe_sources",
  "profile_shares",
];

/** Whether a site has a server that the Windows account signs in to. */
export const asksWindows = (config) =>
  WINDOWS_TARGETS.some((key) => config[key]?.length);

// These answers mean that this or another server accepted the password.
const SIGNED_IN = [
  "denied",
  "share",
  "script",
  "missing_tool",
  "server_refused",
];

const isShare = (row) => row.how.startsWith("File share");
const isWinrm = (row) => row.how.startsWith("Remote management");

/** What to do about a line that did not work, or "" when its message says it all. */
export function advice(row) {
  if (row.account === "cloud") {
    if (["password", "server_refused"].includes(row.code))
      return "Check the client ID and the secret. If the secret is lost, make a new client in the Citrix Cloud console.";
    if (row.code === "blocked") return "Check the client before you try again.";
    return "Check the customer ID and the region, and that this computer can reach Citrix Cloud.";
  }
  switch (row.code) {
    case "password":
      return "Check the domain, the user name and the password. Each wrong try counts towards locking the account in Windows.";
    case "account":
      return "Look at the account in Active Directory. It may have to be unlocked, enabled or renewed, be allowed to sign in there, or need a new password.";
    case "server_refused":
      return "Another server accepted this account. Check that this server is in the same domain or trusts it.";
    case "blocked":
      return "Check the password with Windows before you try again.";
    case "denied":
      return isShare(row)
        ? "Give the account read access to this share and folder."
        : "Give the account local administrator rights on this server.";
    case "share":
      return "Check the share path. It is written as \\\\server\\share.";
    case "name":
      return "Check the spelling, or use the full name, such as ddc1.hospital.example. The app, or the PC that tests it, must find the name in DNS.";
    case "tls":
      return "Add your certificate authority to the app as the README describes, or change the certificate setting of the site.";
    case "no_domain":
      return "Check that the file server can reach a domain controller and is still a member of the domain.";
    case "closed":
    case "timeout":
    case "unreachable":
      if (isWinrm(row))
        return "Check that the server is on, that remote management (WinRM) is on there, and that the firewall allows port 5985, or 5986 for HTTPS.";
      if (isShare(row))
        return "Check that the file server is on and that the firewall allows port 445.";
      if (row.how === "Ping")
        return "The server may still work: many firewalls block ping.";
      return "Check the address and the port, that the service runs, and that no firewall is in the way.";
    case "protocol":
      return isWinrm(row)
        ? "On a site, check its remote management and sign-in method settings. Another server is asked over WinRM on port 5985 and must accept that."
        : "";
    case "failed":
      return "The Logs page has more about it.";
    default:
      return "";
  }
}

const names = (rows, most = 3) => {
  const shown = rows.slice(0, most).map((row) => row.target);
  const more = rows.length - shown.length;
  if (more) return `${shown.join(", ")} and ${number(more)} more`;
  return shown.length > 1
    ? `${shown.slice(0, -1).join(", ")} and ${shown.at(-1)}`
    : shown[0];
};

const until = (row) => (row.until ? ` until ${dateTime(row.until)}` : " yet");

function sentence({ failed, untried, works, rows }, accountOnly) {
  const find = (list, code, account) =>
    list.find((row) => row.code === code && row.account === account);
  const windows = rows.filter((row) => row.account === "windows");
  const accepted = windows.some(
    (row) => row.ok || SIGNED_IN.includes(row.code),
  );
  if (!rows.length)
    return "There was nothing to test. Enter at least one server.";
  const refused = find(failed, "password", "windows");
  if (refused)
    return `${refused.target} refused the user name or password, so the account was not tried anywhere else.`;
  const state = find(failed, "account", "windows");
  if (state)
    return `${state.target} did not accept the account, so it was not tried anywhere else.`;
  if (find(untried, "password", "windows"))
    return "This user name and password were refused a moment ago, so they were not tried again.";
  const blocked = find(untried, "blocked", "windows");
  if (blocked)
    return `This account was refused too often. To avoid locking it out, it is not tried again${until(blocked)}.`;
  if (find(failed, "password", "cloud"))
    return "Citrix Cloud refused the API client.";
  if (find(untried, "password", "cloud"))
    return "This API client was refused a moment ago, so it was not tried again.";
  const waiting = find(untried, "blocked", "cloud");
  if (waiting)
    return `This API client was refused too often. It is not tried again${until(waiting)}.`;
  if (find(untried, "no_server", "windows"))
    return "There is no server to sign in to, so the account was not tested.";
  if (failed.length) {
    const lacks = failed.filter((row) => row.code === "denied");
    if (accepted && lacks.length === failed.length && !untried.length)
      return `The user name and password are right, but the account lacks rights on ${names(lacks)}.`;
    if (windows.length && !accepted)
      return windows.some((row) => row.tried)
        ? "The account could not be tested, because no server could check the password."
        : `${names(failed)} did not work, and the account was not tested.`;
    const start = accepted ? "The account works, but " : "";
    return `${start}${names(failed)} did not${accountOnly ? " answer as expected" : " work"}.`;
  }
  const left = plural(
    untried.length,
    "server or address was",
    "servers and addresses were",
  );
  if (untried.some((row) => row.code === "time"))
    return `The test took too long, so ${left} not tried${works.length ? ". The others work" : ""}.`;
  if (find(untried, "no_account", "windows"))
    return `No Windows account was given, so ${untried.every((row) => row.account) ? plural(untried.length, "server was", "servers were") : left} not tested.`;
  return `${left} not tested.`;
}

/**
 * What the lines of a test mean: {good, text, failed, untried, works}. `good` only when there was something
 * to test, all of it was tried and all of it worked. `text` is then the short words beside the green check.
 */
export function verdict(rows, { accountOnly = false } = {}) {
  const untried = rows.filter((row) => !row.tried);
  const failed = rows.filter((row) => row.tried && !row.ok);
  const works = rows.filter((row) => row.tried && row.ok);
  const good = rows.length > 0 && works.length === rows.length;
  const parts = { good, failed, untried, works, rows };
  if (!good) return { ...parts, text: sentence(parts, accountOnly) };
  const used = (kind) => rows.some((row) => row.account === kind);
  const servers = rows.some((row) => row.account !== "cloud");
  let text = "The servers answered";
  if (accountOnly) text = "Account works";
  else if (used("windows") && used("cloud")) text = "Accounts and servers work";
  else if (used("windows")) text = "Account and servers work";
  else if (used("cloud"))
    text = servers ? "API client and addresses work" : "API client works";
  return { ...parts, text };
}

const plain = (text) =>
  text.replace(/^Not tried[:.] (.)/, (_, first) => first.toUpperCase());

function group(title, rows, line) {
  if (!rows.length) return null;
  return h(
    "section",
    { class: "stack-s" },
    h("h3", null, title),
    h(
      "ul",
      { class: "test-lines" },
      rows.map((row) => h("li", null, line(row))),
    ),
  );
}

/** The window for everything that is not all good. */
function showProblems(title, found) {
  const { failed, untried, works, text } = found;
  const close = () => box.close();
  const reasons = new Set(untried.map((row) => row.message));
  const next = new Set(
    untried
      .filter((row) => ["blocked", "password"].includes(row.code))
      .map(advice),
  );
  const box = dialog(
    title,
    [
      h("p", { class: "lead" }, text),
      [...next].map((line) => h("p", null, line)),
      group("Does not work", failed, (row) => [
        h(
          "p",
          null,
          badge("error", row.target),
          h("span", { class: "quiet" }, ` ${row.how}`),
        ),
        h("p", null, `${row.message.replace(/\.$/, "")}. ${advice(row)}`),
      ]),
      group("Not tried", untried, (row) => [
        h(
          "p",
          null,
          badge("unknown", row.target),
          h("span", { class: "quiet" }, ` ${row.how}`),
        ),
        reasons.size > 1 ? h("p", null, plain(row.message)) : null,
      ]),
      works.length
        ? h(
            "section",
            { class: "stack-s" },
            h("h3", null, "Works"),
            h("p", null, works.map((row) => row.target).join(", ")),
          )
        : null,
    ],
    [button("Close", close, { class: "btn btn-main", autofocus: true })],
    { wide: failed.length + untried.length > 0 },
  );
}

function showFailure(title, err) {
  if (!err.isApi) console.error(err);
  const text = err.isApi
    ? err.message
    : "This part of the page stopped working. Reload the page and try again.";
  const box = dialog(
    title,
    [
      h("p", { class: "lead" }, text.charAt(0).toUpperCase() + text.slice(1)),
      err.advice ? h("p", null, err.advice) : null,
    ],
    [
      button("Close", () => box.close(), {
        class: "btn btn-main",
        autofocus: true,
      }),
    ],
  );
}

/**
 * The button and the place beside it for the result. `ask()` gives the lines of the test, or null when
 * something had to be filled in first. Call `changed` when anything that was tested is no longer the same:
 * the green check goes, and an answer that is still on its way is not shown.
 */
export function testControl(label, { title, ask, accountOnly = false }) {
  const result = h("span", { class: "test-result", "aria-live": "polite" });
  let turn = 0;
  let running = false;
  const changed = (reason) => {
    // This test itself makes the page forget a refused account. Its result still counts.
    if (reason === "blocked" || (running && reason === "refused")) return;
    turn++;
    if (!running) fill(result);
  };
  const start = async () => {
    if (running) return;
    const mine = ++turn;
    let rows = null;
    let problem = null;
    running = true;
    fill(
      result,
      h(
        "span",
        { class: "quiet" },
        "Asking the servers. This can take two minutes…",
      ),
    );
    await busy(btn, "Testing", null, async () => {
      try {
        rows = await ask();
      } catch (err) {
        problem = err;
      }
    });
    running = false;
    fill(result);
    if (!btn.isConnected || (!rows && !problem)) return;
    if (mine !== turn)
      return fill(
        result,
        h(
          "span",
          null,
          "Something changed during the test, so its result is not shown. Test again.",
        ),
      );
    if (problem) return showFailure(title, problem);
    const found = verdict(rows, { accountOnly });
    if (!found.good) return showProblems(title, found);
    fill(result, badge("check", found.text));
  };
  const btn = button(label, start);
  return { btn, result, start, changed };
}

/**
 * Calls back when a person changes something in `node`. A text box counts while it is typed in, not again
 * when it is left. `except` are parts that a test does not use.
 */
export function onEdit(node, changed, except = () => []) {
  const heard = (event) => {
    const text = event.target.matches?.(
      "textarea, input:not([type=radio], [type=checkbox])",
    );
    if (event.type === "change" && text) return;
    if (except().some((part) => part.contains(event.target))) return;
    changed();
  };
  node.addEventListener("input", heard);
  node.addEventListener("change", heard);
}
