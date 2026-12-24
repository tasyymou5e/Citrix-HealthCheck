// Starts the app: the page list, the address (#/page/part?name=value) and the settings of this browser.

import {
  add,
  button,
  fill,
  h,
  loading,
  say,
  select,
  showError,
} from "./dom.js";
import { ApiError, operator } from "./api.js";
import {
  GONE,
  blockedText,
  accountLabel,
  goneReason,
  heldAccount,
  identityDialog,
  onIdentity,
} from "./identity.js";

const PAGES = [
  ["overview", "Overview"],
  ["sites", "Sites"],
  ["run", "Run checks"],
  ["results", "Results"],
  ["trends", "Trends"],
  ["profiles", "Profiles"],
  ["cleanup", "Clean up"],
  ["fslogix", "FSLogix"],
  ["schedules", "Schedules"],
  ["audit", "Audit trail"],
  ["logs", "Logs"],
  ["settings", "Settings"],
  ["guidance", "Guidance"],
];

const page = document.getElementById("page");
const main = document.getElementById("main");
const menu = document.getElementById("menu");
const sign = document.getElementById("sign");
const who = button("", identityDialog, {
  class: "sign-button",
  id: "who",
  "aria-labelledby": "who-label who",
});
let current = null;
let shown = "";

export const link = (name, part, params) => {
  const search = new URLSearchParams(
    Object.entries(params || {}).filter(
      ([, v]) => v !== "" && v !== null && v !== undefined,
    ),
  ).toString();
  return `#/${name}${part ? `/${encodeURIComponent(part)}` : ""}${search ? `?${search}` : ""}`;
};

function readAddress() {
  const [path, search] = location.hash.replace(/^#\/?/, "").split("?");
  const [name, part] = path.split("/");
  let decoded = null;
  try {
    decoded = part ? decodeURIComponent(part) : null;
  } catch {
    // A broken address opens the page without the part.
  }
  return {
    name: name || "overview",
    part: decoded,
    params: Object.fromEntries(new URLSearchParams(search || "")),
  };
}

async function show() {
  if (location.hash === "#main") return;
  const address = readAddress();
  current?.abort();
  // An answer to a question from the page before would no longer make sense.
  document.querySelectorAll("dialog[open]").forEach((box) => box.close());
  const leaving = new AbortController();
  current = leaving;
  const known = PAGES.find(([id]) => id === address.name);
  const [id, title] = known || ["overview", "Overview"];
  if (!known) history.replaceState(null, "", "#/overview");
  for (const item of document.querySelectorAll("#nav a")) {
    if (item.dataset.page === id) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  }
  openMenu(false);
  const heading = h("h1", { tabindex: "-1" }, title);
  const root = h("div", { class: `page page-${id}` });
  const body = h("div", { class: "page-body" });
  const tools = h("div", { class: "page-tools" });
  add(root, h("div", { class: "page-head" }, heading, tools), body);
  fill(page, root);
  fill(body, loading());
  document.title = `${title} - Citrix health`;
  const { signal } = leaving;
  const left = () => signal.aborted;
  const ctx = {
    root: body,
    tools,
    part: address.part,
    params: known ? address.params : {},
    signal,
    title(text) {
      if (left()) return;
      heading.textContent = text;
      document.title = `${text} - Citrix health`;
    },
    // A slow answer must not pull people back from the page they went to.
    go: (...to) => {
      if (left()) return;
      const next = link(...to);
      if (location.hash === next) show();
      else location.hash = next;
    },
    setParams(params) {
      if (left()) return;
      history.replaceState(null, "", link(id, address.part, params));
    },
    reload: () => left() || show(),
  };
  if (shown) {
    window.scrollTo(0, 0);
    heading.focus({ preventScroll: true });
  }
  shown = id;
  try {
    const module = await pageModule(id);
    if (left()) return;
    await module.render(ctx);
  } catch (err) {
    if (left() || err.name === "AbortError") return;
    showError(body, err, show);
  }
}

/** The page's own file. When it cannot be fetched, the app is the one that is away. */
async function pageModule(id) {
  try {
    return await import(`./pages/${id}.js`);
  } catch (err) {
    if (err instanceof SyntaxError) throw err;
    throw new ApiError(
      "The app did not answer.",
      0,
      "Check that its containers are running in Docker, then try again.",
    );
  }
}

function openMenu(open) {
  sign.classList.toggle("is-open", open);
  menu.setAttribute("aria-expanded", String(open));
}

const THEME = "citrix-health.theme";
function applyTheme(value) {
  if (value === "light" || value === "dark")
    document.documentElement.dataset.theme = value;
  else delete document.documentElement.dataset.theme;
}

function stored(key) {
  try {
    return localStorage.getItem(key) || "";
  } catch {
    return "";
  }
}

function drawWho() {
  const name = operator();
  const account = heldAccount();
  const lines = [name, account && accountLabel(account)].filter(Boolean);
  const note = blockedText(account) || GONE[goneReason()];
  who.title = [...lines, note].filter(Boolean).join("\n");
  fill(
    who,
    lines.map((line) => h("span", null, line)),
    note ? h("span", { class: "sign-note" }, note) : null,
    lines.length || note ? null : "Add your name or account",
  );
}

function drawFoot() {
  const theme = select(
    [
      ["", "As this computer"],
      ["light", "Light"],
      ["dark", "Dark"],
    ],
    stored(THEME),
    {
      id: "theme",
      onchange: (event) => {
        applyTheme(event.target.value);
        try {
          if (event.target.value)
            localStorage.setItem(THEME, event.target.value);
          else localStorage.removeItem(THEME);
        } catch {
          // The choice then lasts until the page is closed.
        }
      },
    },
  );
  fill(
    document.getElementById("sign-foot"),
    h(
      "div",
      null,
      h("span", { class: "sign-label", id: "who-label" }, "Working as"),
      who,
    ),
    h(
      "div",
      null,
      h("label", { class: "sign-label", for: "theme" }, "Colours"),
      theme,
    ),
  );
}

fill(
  document.getElementById("nav"),
  PAGES.map(([id, title]) =>
    h("li", null, h("a", { href: link(id), "data-page": id }, title)),
  ),
);
applyTheme(stored(THEME));
drawFoot();
drawWho();
onIdentity((reason) => {
  drawWho();
  const text = GONE[reason] || (reason && blockedText(heldAccount()));
  if (text) say(text);
});
menu.addEventListener("click", () =>
  openMenu(menu.getAttribute("aria-expanded") !== "true"),
);
document.addEventListener("keydown", (event) => {
  // In a window, Escape closes only that.
  if (document.querySelector("dialog[open]")) return;
  if (event.key === "Escape" && sign.classList.contains("is-open")) {
    openMenu(false);
    menu.focus();
  }
});
document.getElementById("skip").addEventListener("click", (event) => {
  event.preventDefault();
  main.focus();
});
window.addEventListener("hashchange", show);
show();
