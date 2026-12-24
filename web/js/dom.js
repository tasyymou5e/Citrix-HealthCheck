// Small helpers that build the page from data. Text only ever goes in as text, never as HTML.

const SVG = "http://www.w3.org/2000/svg";
const PROPERTIES = new Set([
  "value",
  "checked",
  "disabled",
  "selected",
  "indeterminate",
  "multiple",
]);
let lastId = 0;

export const newId = (prefix = "id") => `${prefix}-${++lastId}`;

function build(node, props, kids) {
  for (const [name, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (name === "style") throw new Error("Use a class, or element.style");
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (PROPERTIES.has(name)) node[name] = value;
    else node.setAttribute(name, value === true ? "" : String(value));
  }
  // A list needs its choices before its value can be set.
  add(node, kids);
  if (node.tagName === "SELECT" && props?.value !== undefined)
    node.value = props.value;
  return node;
}

export function add(node, ...kids) {
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    node.append(
      kid instanceof Node ? kid : document.createTextNode(String(kid)),
    );
  }
  return node;
}

export const h = (tag, props, ...kids) =>
  build(document.createElement(tag), props, kids);
export const s = (tag, props, ...kids) =>
  build(document.createElementNS(SVG, tag), props, kids);

export function fill(node, ...kids) {
  node.replaceChildren();
  return add(node, ...kids);
}

/** Every status has its own shape, so colour is never the only sign. Hatched always means "not known". */
export const STATUS = {
  error: { label: "Error", many: "errors", one: "error" },
  warning: { label: "Warning", many: "warnings", one: "warning" },
  unknown: { label: "Not known", many: "not known", one: "not known" },
  info: {
    label: "Information",
    many: "for information",
    one: "for information",
  },
  ok: { label: "OK", many: "OK", one: "OK" },
  not_applicable: {
    label: "Does not apply",
    many: "do not apply",
    one: "does not apply",
  },
};
export const STATUS_ORDER = Object.keys(STATUS);
export const PROBLEMS = ["error", "warning", "unknown"];

const SHAPES = {
  error: () => [
    s("path", { d: "M5 1h6l4 4v6l-4 4H5l-4-4V5z", class: "mark" }),
    s("path", { d: "M5.5 5.5l5 5m0-5l-5 5", class: "cut" }),
  ],
  warning: () => [
    s("path", { d: "M8 1.2L15.4 14.6H.6z", class: "mark" }),
    s("path", { d: "M8 6v4.2M8 12.2v.6", class: "cut" }),
  ],
  unknown: () => [
    s("circle", { cx: 8, cy: 8, r: 6.6, class: "open" }),
    s("path", {
      d: "M6 6.4c0-2.6 4-2.4 4 0 0 1.4-2 1.5-2 3M8 11.3v.6",
      class: "line",
    }),
  ],
  ok: () => [
    s("circle", { cx: 8, cy: 8, r: 7.2, class: "mark" }),
    s("path", { d: "M4.6 8.3l2.4 2.4 4.4-5", class: "cut" }),
  ],
  check: () => [
    s("rect", { x: 1, y: 1, width: 14, height: 14, rx: 2, class: "mark" }),
    s("path", { d: "M4.4 8.4l2.5 2.5 4.7-5.4", class: "cut" }),
  ],
  info: () => [
    s("rect", { x: 1, y: 1, width: 14, height: 14, rx: 2, class: "mark" }),
    s("path", { d: "M8 7.2v4.4M8 4.2v.6", class: "cut" }),
  ],
  not_applicable: () => [s("path", { d: "M3 8h10", class: "line" })],
};

export function icon(status, label) {
  const shape = (SHAPES[status] || SHAPES.unknown)();
  const props = { viewBox: "0 0 16 16", class: `icon icon-${status}` };
  if (label) Object.assign(props, { role: "img", "aria-label": label });
  else props["aria-hidden"] = "true";
  return s("svg", props, shape);
}

export function badge(status, text) {
  return h(
    "span",
    { class: `badge badge-${status}` },
    icon(status),
    text ?? STATUS[status]?.label ?? status,
  );
}

export function notice(kind, content, ...actions) {
  const status =
    { error: "error", warning: "warning", good: "ok", unknown: "unknown" }[
      kind
    ] || "info";
  return h(
    "div",
    { class: `notice notice-${kind}`, role: kind === "error" ? "alert" : null },
    icon(status),
    h("div", { class: "notice-text" }, content),
    actions.length ? h("div", { class: "notice-actions" }, actions) : null,
  );
}

let toastTimer;
export function say(text) {
  const box = document.getElementById("toast");
  box.textContent = text;
  box.classList.add("is-on");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => box.classList.remove("is-on"), 5000);
}

export function button(label, onclick, props = {}) {
  return h(
    "button",
    { type: "button", class: "btn", onclick, ...props },
    label,
  );
}

/** Runs work with the button switched off, and shows any error in `slot`. Returns the result or null. */
export async function busy(btn, label, slot, work) {
  const before = [...btn.childNodes];
  const hadFocus = document.activeElement === btn;
  btn.disabled = true;
  btn.setAttribute("aria-busy", "true");
  if (label) fill(btn, label);
  if (slot) fill(slot);
  try {
    return await work();
  } catch (err) {
    if (err.name !== "AbortError") {
      if (!slot) throw err;
      showError(slot, err);
    }
    return null;
  } finally {
    btn.disabled = false;
    btn.removeAttribute("aria-busy");
    fill(btn, before);
    if (hadFocus && btn.isConnected && document.activeElement === document.body)
      btn.focus();
  }
}

export function showError(slot, err, retry) {
  if (err.name === "AbortError") return;
  if (!err.isApi) console.error(err);
  const text = err.isApi
    ? err.message
    : "This part of the page stopped working. Reload the page and try again.";
  fill(
    slot,
    notice(
      "error",
      [
        h("p", null, text.charAt(0).toUpperCase() + text.slice(1)),
        err.advice ? h("p", { class: "quiet" }, err.advice) : null,
      ],
      retry ? button("Try again", retry, { class: "btn btn-small" }) : [],
    ),
  );
  slot.scrollIntoView?.({ block: "nearest" });
}

export function loading(text = "Loading") {
  return h("p", { class: "loading", role: "status" }, `${text}…`);
}

/** A labelled control. `control` is the input; the wrapper has .control and .error(text). */
export function field(
  label,
  control,
  { help, optional, after, cls = "" } = {},
) {
  control.id ||= newId("f");
  const helpId = help ? `${control.id}-help` : null;
  const errorId = `${control.id}-error`;
  const error = h("p", { class: "field-error", id: errorId });
  control.setAttribute(
    "aria-describedby",
    [helpId, errorId].filter(Boolean).join(" "),
  );
  const node = h(
    "div",
    { class: `field ${cls}` },
    h(
      "label",
      { for: control.id },
      label,
      optional ? h("span", { class: "quiet" }, " (optional)") : null,
    ),
    help ? h("p", { class: "help", id: helpId }, help) : null,
    after ? h("div", { class: "field-row" }, control, after) : control,
    error,
  );
  node.control = control;
  node.error = (text) => {
    error.textContent = text || "";
    if (text) control.setAttribute("aria-invalid", "true");
    else control.removeAttribute("aria-invalid");
  };
  control.addEventListener("input", () => node.error(""));
  return node;
}

export const input = (props = {}) =>
  h("input", {
    type: "text",
    autocomplete: "off",
    spellcheck: "false",
    ...props,
  });

export function select(options, value, props = {}) {
  return h(
    "select",
    { ...props, value },
    options.map(([id, label]) => h("option", { value: id }, label)),
  );
}

export function check(label, props = {}, help) {
  const id = props.id || newId("c");
  const helpId = help ? `${id}-help` : null;
  const box = h("input", {
    type: "checkbox",
    ...props,
    id,
    "aria-describedby": helpId,
  });
  const node = h(
    "div",
    { class: "check" },
    box,
    h(
      "div",
      null,
      h("label", { for: id }, label),
      help ? h("p", { class: "help", id: helpId }, help) : null,
    ),
  );
  node.box = box;
  return node;
}

/** A set of choices where one is picked. options: [value, label, help]. */
export function radios(legend, options, value, onchange, props = {}) {
  const name = newId("r");
  const node = h(
    "fieldset",
    { class: `radios ${props.class || ""}` },
    h("legend", null, legend),
    options.map(([id, label, help]) => {
      const own = newId("ro");
      return h(
        "div",
        { class: "radio" },
        h("input", {
          type: "radio",
          name,
          id: own,
          value: id,
          checked: id === value,
          "aria-describedby": help ? `${own}-help` : null,
          onchange: () => onchange?.(id),
        }),
        h(
          "div",
          null,
          h("label", { for: own }, label),
          help ? h("p", { class: "help", id: `${own}-help` }, help) : null,
        ),
      );
    }),
  );
  Object.defineProperty(node, "value", {
    get: () => node.querySelector("input:checked")?.value,
  });
  return node;
}

/** A form that never reaches the browser's own submit, which the server's policy forbids. */
export function form(onsubmit, props, ...kids) {
  return h(
    "form",
    {
      novalidate: true,
      ...props,
      onsubmit: (event) => {
        event.preventDefault();
        onsubmit(event);
      },
    },
    kids,
  );
}

export function focusFirstError(root) {
  const bad = root.querySelector("[aria-invalid=true]");
  for (
    let node = bad?.closest("details");
    node;
    node = node.parentElement.closest("details")
  )
    node.open = true;
  bad?.focus();
}

export function dialog(title, body, actions = [], { wide } = {}) {
  const id = newId("d");
  const box = h(
    "dialog",
    { class: wide ? "dialog dialog-wide" : "dialog", "aria-labelledby": id },
    h("h2", { id }, title),
    h("div", { class: "dialog-body" }, body),
    h("div", { class: "actions" }, actions),
  );
  const back = document.activeElement;
  box.addEventListener("close", () => {
    box.remove();
    if (back?.isConnected) back.focus();
  });
  document.body.append(box);
  box.showModal();
  return box;
}

export function confirmDialog(title, text, action, { danger } = {}) {
  return new Promise((resolve) => {
    const box = dialog(title, h("p", null, text), [
      button("Keep it", () => box.close(), { autofocus: true }),
      button(
        action,
        () => {
          // Answer now: the close event waits for the next painted frame.
          resolve(true);
          box.close();
        },
        { class: danger ? "btn btn-danger" : "btn btn-main" },
      ),
    ]);
    box.addEventListener("close", () => resolve(false));
  });
}

/**
 * A table that scrolls sideways when it must and becomes a list of records on a phone (stack).
 * columns: {key, label, num, cell(row), sort (true to allow), cls}. sort: {key, down, onsort(key)}.
 */
export function table(
  caption,
  columns,
  rows,
  {
    sort,
    stack = true,
    showCaption,
    empty = "Nothing to show.",
    rowProps,
  } = {},
) {
  if (!rows.length) return h("p", { class: "empty" }, empty);
  const head = columns.map((col) => {
    const cls = [col.num ? "num" : "", col.cls || ""].join(" ").trim() || null;
    if (!col.sort || !sort)
      return h("th", { scope: "col", class: cls }, col.label);
    const on = sort.key === col.key;
    return h(
      "th",
      {
        scope: "col",
        class: cls,
        "aria-sort": on ? (sort.down ? "descending" : "ascending") : null,
      },
      h(
        "button",
        {
          type: "button",
          class: `sorter${on ? (sort.down ? " is-down" : " is-up") : ""}`,
          onclick: () => sort.onsort(col.key),
        },
        col.label,
      ),
    );
  });
  const body = rows.map((row) =>
    h(
      "tr",
      rowProps?.(row),
      columns.map((col, i) => {
        const cell = col.cell ? col.cell(row) : row[col.key];
        const props = {
          class: [col.num ? "num" : "", col.cls || ""].join(" ").trim() || null,
          "data-label": col.label,
        };
        return i === 0
          ? h("th", { scope: "row", ...props }, cell)
          : h("td", props, cell);
      }),
    ),
  );
  return h(
    "div",
    {
      class: "table-wrap",
      role: "region",
      "aria-label": caption,
      tabindex: "0",
    },
    h(
      "table",
      { class: stack ? "stack" : null },
      h("caption", { class: showCaption ? null : "hidden" }, caption),
      h("thead", null, h("tr", null, head)),
      h("tbody", null, body),
    ),
  );
}

export function details(summary, body, { open, cls = "", note } = {}) {
  return h(
    "details",
    { class: `fold ${cls}`, open },
    h(
      "summary",
      null,
      h("span", { class: "fold-title" }, summary),
      note ? h("span", { class: "quiet" }, note) : null,
    ),
    h("div", { class: "fold-body" }, body),
  );
}
