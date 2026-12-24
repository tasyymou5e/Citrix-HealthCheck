// "Run as": the account under "Working as", a saved account, or one that is typed, used once and cleared.

import { check, field, fill, h, input, notice, radios } from "./dom.js";
import { put } from "./api.js";
import {
  accountLabel,
  answered,
  heldAccount,
  onIdentity,
  sameAccount,
  takeAccount,
  windowsName,
} from "./identity.js";

const lower = (text) => text.charAt(0).toLowerCase() + text.slice(1);

export const ACCOUNT_STATE = {
  ready: { status: "info", text: "Saved" },
  needs_password: {
    status: "warning",
    text: "Enter the password again: the servers or connection settings changed",
  },
  refused: {
    status: "error",
    text: "The password was refused: enter it again",
  },
  none: { status: "unknown", text: "None saved" },
};

const KINDS = {
  windows: {
    legend: "Windows account",
    name: "User name",
    nameHelp:
      "As DOMAIN\\name or name@domain. It needs read access to Citrix and, for server checks, local administrator rights.",
    secret: "Password",
    typed: "Enter a user name and password",
    autocomplete: ["username", "current-password"],
  },
  cloud: {
    legend: "Citrix Cloud API client",
    name: "Client ID",
    nameHelp:
      "Made in the Citrix Cloud console, under Identity and access management, API access. A read-only client is enough.",
    secret: "Client secret",
    typed: "Enter a client ID and secret",
    autocomplete: ["off", "off"],
  },
};

const ONCE = {
  windows:
    "Used once, then cleared from this page. To stop typing it each time, enter it under Working as in the menu.",
  cloud:
    "Used once, then cleared from this page. It is never kept in the browser.",
};

/** The choices for one account, best first. `working` is the account under "Working as". */
export function choices(kind, { working, saved, optional }) {
  const found = [];
  if (kind === "windows" && working)
    found.push([
      "working",
      `Working as: ${accountLabel(working)}`,
      "The password you entered there is used. It is not asked for again.",
    ]);
  if (saved) found.push(["saved", `Saved account: ${saved}`, ""]);
  found.push(["typed", KINDS[kind].typed, ""]);
  if (optional) found.push(["none", "Do not use one", optional]);
  return found;
}

function part(kind, site, { save, optional }) {
  const text = KINDS[kind];
  const saved = site.accounts.find((account) => account.kind === kind);
  const ready = saved?.state === "ready";
  const name = field(
    text.name,
    input({
      autocomplete: text.autocomplete[0],
      maxlength: 256,
      value: ready ? "" : saved?.username || "",
      name: `${kind}-name`,
    }),
    {
      help: text.nameHelp,
    },
  );
  const secret = field(
    text.secret,
    input({
      type: "password",
      autocomplete: text.autocomplete[1],
      maxlength: 1024,
      name: `${kind}-secret`,
    }),
    {
      help: ONCE[kind],
    },
  );
  const keep = save
    ? check(
        "Save this account for next time and for schedules",
        {},
        "It is stored encrypted by the app and tied to this site's servers. If those change, the password must be entered again.",
      )
    : null;
  const typed = h("div", { class: "fields" }, name, secret);
  const choiceSlot = h("div");
  let options = [];
  let choice = null;
  let picked = ""; // what the person chose here, as opposed to what was offered first
  const mode = () => (choice ? choice.value : options[0][0]);
  const show = (value) => {
    typed.hidden = value !== "typed";
    if (keep) keep.hidden = !["typed", "working"].includes(value);
  };
  /** Draws the choices again after "Working as" changed. What was typed or chosen here stays. */
  const offer = () => {
    const before = options.length ? mode() : "";
    const typing = name.control.value !== first || secret.control.value;
    options = choices(kind, {
      working: heldAccount(),
      saved: ready ? saved.username : "",
      optional,
    });
    const has = (id) => options.some(([one]) => one === id);
    const wanted = picked || (typing && before === "typed" ? before : "");
    const start = has(wanted) ? wanted : options[0][0];
    const focused = choiceSlot.contains(document.activeElement);
    choice =
      options.length > 1
        ? radios(text.legend, options, start, (value) => {
            picked = value;
            show(value);
          })
        : null;
    fill(choiceSlot, choice || h("h3", null, text.legend));
    if (focused) choice?.querySelector("input:checked").focus();
    show(start);
  };
  const first = name.control.value;
  offer();
  const node = h(
    "div",
    { class: "stack-m" },
    choiceSlot,
    saved && !ready
      ? notice(
          "warning",
          h(
            "p",
            null,
            `The saved account ${saved.username} cannot be used. ${ACCOUNT_STATE[saved.state].text}.`,
          ),
        )
      : null,
    typed,
    keep,
  );
  if (kind === "windows") {
    const stop = onIdentity(() => (node.isConnected ? offer() : stop()));
  }
  const clear = () => {
    secret.control.value = "";
  };
  const saveAs = ({ username, password }) =>
    keep?.box.checked ? { username, secret: password } : null;
  return {
    kind,
    node,
    clear,
    /** The credential for the server, or false when something is missing. */
    read() {
      const chosen = mode();
      if (chosen === "none") return { credential: null };
      if (chosen === "saved") return { credential: { saved: true } };
      if (chosen === "working") {
        const { id, ...credential } = takeAccount() || {};
        return id
          ? { credential, sent: credential, save: saveAs(credential) }
          : false;
      }
      const username = name.control.value.trim();
      const password = secret.control.value;
      name.error(
        !username
          ? `Enter the ${lower(text.name)}.`
          : kind === "windows" && !windowsName(username)
            ? "Write it as DOMAIN\\name or name@domain."
            : "",
      );
      secret.error(password ? "" : `Enter the ${lower(text.secret)}.`);
      if (
        !username ||
        !password ||
        (kind === "windows" && !windowsName(username))
      )
        return false;
      const credential =
        kind === "windows"
          ? { username, password }
          : { client_id: username, client_secret: password };
      return {
        credential,
        sent: kind === "windows" ? credential : null,
        save: saveAs({ username, password }),
      };
    },
  };
}

/**
 * Asks for what a job needs. need: {windows, cloud}, each true, false or a sentence that says what is
 * left out without it. `send(work)` calls work(credentials) with every password field already empty. Work
 * returns what the server said (see `answered`), so that a refused account is forgotten at once.
 * `leave` names the kinds that this job turns out not to need: they are neither checked nor sent.
 */
export function signIn(site, need, { save = false } = {}) {
  const parts = ["windows", "cloud"]
    .filter((kind) => need[kind])
    .map((kind) =>
      part(kind, site, {
        save,
        optional: typeof need[kind] === "string" ? need[kind] : "",
      }),
    );
  const node = h(
    "div",
    { class: "stack-l" },
    parts.map((one) => one.node),
  );
  return {
    node,
    parts,
    async send(work, { leave = [] } = {}) {
      const asked = parts.filter((one) => !leave.includes(one.kind));
      const got = asked.map((one) => [one, one.read()]);
      if (got.some(([, answer]) => !answer)) {
        node.querySelector("[aria-invalid=true]")?.focus();
        return null;
      }
      asked.forEach((one) => one.clear());
      const credentials = { windows: null, cloud: null };
      const sent = got.find(([, answer]) => answer.sent)?.[1].sent;
      // Only when the answer is there: the account may be kept under "Working as" in the meantime.
      const tell = (said) =>
        sent && answered(sameAccount(sent.username, sent.password), said);
      for (const [one, answer] of got) {
        credentials[one.kind] = answer.credential;
        if (answer.save) {
          await put(`/api/sites/${site.id}/accounts/${one.kind}`, answer.save);
          credentials[one.kind] = { saved: true };
        }
      }
      try {
        const said = await work(credentials);
        tell(said);
        return said;
      } catch (err) {
        tell(err);
        throw err;
      }
    },
  };
}

window.addEventListener("pagehide", () => {
  for (const box of document.querySelectorAll("input[type=password]"))
    box.value = "";
});
