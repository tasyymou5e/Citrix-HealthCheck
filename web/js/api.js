// The one place that talks to the server.

export class ApiError extends Error {
  constructor(message, status, advice = "") {
    super(message);
    this.name = "ApiError";
    this.isApi = true;
    this.status = status;
    this.advice = advice;
  }
}

const ADVICE = {
  400: "Check the values and try again.",
  403: "Open the app at http://127.0.0.1 or http://localhost with its own port, then reload this page.",
  404: "It may have been deleted. Go back to the list and choose again.",
  413: "Send less at once, or use a smaller file.",
  422: "Check the marked values, or the user name and password, then try again.",
  429: "Wait until the time given. Check the password with Windows before you try again.",
  502: "Check the server names, the network or VPN, and remote management on the servers.",
  503: "Check that the database container is running, wait a moment, then try again.",
};

const OPERATOR = "citrix-health.operator";

export function operator() {
  try {
    return localStorage.getItem(OPERATOR) || "";
  } catch {
    return "";
  }
}

export function setOperator(name) {
  try {
    if (name) localStorage.setItem(OPERATOR, name.slice(0, 100));
    else localStorage.removeItem(OPERATOR);
  } catch {
    // Storage can be switched off. The name is then only missing from the audit trail.
  }
}

async function send(method, path, body, signal) {
  const headers = { "X-Requested-With": "citrix-health" };
  const name = operator();
  if (name) headers["X-Operator"] = encodeURIComponent(name);
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(path, {
      method,
      headers,
      signal,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (err) {
    if (err.name === "AbortError") throw err;
    throw new ApiError(
      "The app did not answer.",
      0,
      "Check that its containers are running in Docker, then try again.",
    );
  }
  if (response.ok) return response;
  let message = "";
  try {
    message = (await response.json()).message;
  } catch {
    // Not JSON: use the plain sentence below.
  }
  const fallback = `The app could not do this (code ${response.status}).`;
  const advice =
    ADVICE[response.status] ??
    (response.status >= 500 ? "Try again in a moment." : "");
  throw new ApiError(message || fallback, response.status, advice);
}

async function json(method, path, body, signal) {
  const response = await send(method, path, body, signal);
  return response.status === 204 || response.status === 202
    ? null
    : response.json();
}

export const query = (values) => {
  const params = new URLSearchParams();
  for (const [name, value] of Object.entries(values)) {
    if (value !== null && value !== undefined && value !== "")
      params.set(name, value);
  }
  const text = params.toString();
  return text ? `?${text}` : "";
};

export const get = (path, signal) => json("GET", path, undefined, signal);
export const post = (path, body = {}, signal) =>
  json("POST", path, body, signal);
export const put = (path, body, signal) => json("PUT", path, body, signal);
export const del = (path) => json("DELETE", path);

/** Fetches first and saves after, so an error is shown on the page and not saved as a file. */
export async function download(path, fallbackName) {
  const response = await send("GET", path);
  const name =
    /filename="?([^";]+)"?/.exec(
      response.headers.get("Content-Disposition") || "",
    )?.[1] || fallbackName;
  saveFile(await response.blob(), name);
  return name;
}

export function saveFile(blob, name) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}
