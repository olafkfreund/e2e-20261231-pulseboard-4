/*
 * Pulseboard web page.
 *
 * Talks to the JSON API of the same origin, refreshes itself every few seconds and
 * shows the reason whenever the server refuses a request. Text that comes from users
 * (names, URLs, error messages) is only ever put into the page with textContent, so
 * it is shown as text and never interpreted as HTML.
 */
"use strict";

const REFRESH_MS = 3000;
const REQUEST_TIMEOUT_MS = 10000;

/** An error carrying the HTTP status and the reason the server gave. */
class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

/** Turn a FastAPI ``detail`` value (string or list of validation errors) into text. */
function formatDetail(detail) {
  if (detail === null || detail === undefined) return "";
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((item) => {
        if (item && typeof item === "object") {
          const loc = Array.isArray(item.loc)
            ? item.loc.filter((part) => part !== "body").join(".")
            : "";
          const msg = typeof item.msg === "string" ? item.msg : JSON.stringify(item);
          return loc ? `${loc}: ${msg}` : msg;
        }
        return String(item);
      })
      .join("\n");
  }
  if (typeof detail === "object" && typeof detail.msg === "string") return detail.msg;
  return JSON.stringify(detail);
}

/** Text for a failed response: the server's reason, or the status line. */
function reasonFor(status, statusText, body) {
  const detail = body && typeof body === "object" ? formatDetail(body.detail) : "";
  if (detail) return detail;
  return `Request failed: ${status}${statusText ? " " + statusText : ""}`;
}

/** Format an API timestamp (``2027-03-01T09:00:00Z``) for display, with relative age. */
function formatTime(value, now = Date.now()) {
  if (!value) return "never";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  const seconds = Math.max(0, Math.round((now - date.getTime()) / 1000));
  let ago;
  if (seconds < 60) ago = `${seconds}s ago`;
  else if (seconds < 3600) ago = `${Math.floor(seconds / 60)}m ago`;
  else if (seconds < 86400) ago = `${Math.floor(seconds / 3600)}h ago`;
  else ago = `${Math.floor(seconds / 86400)}d ago`;
  return `${date.toLocaleString()} (${ago})`;
}

/** Build the JSON body for a new monitor from raw form values; empty numbers are left out. */
function buildMonitorPayload(values) {
  const payload = { name: values.name, url: values.url };
  for (const key of ["interval_seconds", "timeout_seconds"]) {
    const raw = (values[key] ?? "").toString().trim();
    if (raw !== "") {
      const num = Number(raw);
      // Send what the user typed when it is not a number, so the server explains why.
      payload[key] = Number.isFinite(num) ? num : raw;
    }
  }
  return payload;
}

/** Only http(s) addresses become links; anything else is shown as plain text. */
function isSafeHref(url) {
  return typeof url === "string" && /^https?:\/\//i.test(url);
}

async function api(method, path, body) {
  const options = { method, headers: { Accept: "application/json" }, cache: "no-store" };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  options.signal = controller.signal;
  let resp;
  let text;
  try {
    resp = await fetch(path, options);
    text = await resp.text();
  } catch (err) {
    throw new ApiError(0, "Cannot reach the Pulseboard server.");
  } finally {
    clearTimeout(timeout);
  }
  if (resp.status === 204) return null;
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch (err) {
      data = null;
    }
  }
  if (!resp.ok) throw new ApiError(resp.status, reasonFor(resp.status, resp.statusText, data));
  return data;
}

/* ---------------------------------------------------------------------------- */
/* Page                                                                          */
/* ---------------------------------------------------------------------------- */

function el(tag, options = {}, children = []) {
  const node = document.createElement(tag);
  if (options.className) node.className = options.className;
  if (options.text !== undefined) node.textContent = String(options.text);
  if (options.title) node.title = String(options.title);
  for (const child of children) node.append(child);
  return node;
}

function initPage() {
  const $ = (id) => document.getElementById(id);
  const ui = {
    statusLine: $("status-line"),
    errorBanner: $("error-banner"),
    errorText: $("error-text"),
    errorClose: $("error-close"),
    summary: $("summary"),
    form: $("add-form"),
    name: $("add-name"),
    url: $("add-url"),
    interval: $("add-interval"),
    timeout: $("add-timeout"),
    submit: $("add-submit"),
    monitorsBody: $("monitors-body"),
    monitorsEmpty: $("monitors-empty"),
    monitorsTable: $("monitors-table"),
    incidentsList: $("incidents-list"),
    incidentsEmpty: $("incidents-empty"),
  };

  let refreshing = false;
  let refreshQueued = false;
  let timer = null;

  function showError(message) {
    ui.errorText.textContent = message;
    ui.errorBanner.hidden = false;
  }

  function clearError() {
    ui.errorText.textContent = "";
    ui.errorBanner.hidden = true;
  }

  ui.errorClose.addEventListener("click", clearError);

  function renderSummary(summary) {
    for (const node of ui.summary.querySelectorAll("[data-key]")) {
      const value = summary[node.dataset.key];
      node.textContent = typeof value === "number" ? String(value) : "–";
    }
  }

  function stateBadge(mon) {
    const state = mon.paused ? "paused" : mon.state;
    const known = ["up", "down", "unknown", "paused"].includes(state) ? state : "unknown";
    return el("span", { className: `badge badge-${known}`, text: state });
  }

  function actionButton(label, className, handler) {
    const button = el("button", { className, text: label });
    button.type = "button";
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        await handler();
      } finally {
        button.disabled = false;
      }
    });
    return button;
  }

  async function runAction(action) {
    try {
      await action();
      clearError();
    } catch (err) {
      showError(err instanceof ApiError ? err.message : String(err));
    }
    await refresh();
  }

  function monitorRow(mon) {
    const row = el("tr", { className: mon.paused ? "is-paused" : "" });
    row.dataset.id = String(mon.id);

    const urlCell = el("td", { className: "url" });
    if (isSafeHref(mon.url)) {
      const link = el("a", { text: mon.url });
      link.href = mon.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      urlCell.append(link);
    } else {
      urlCell.textContent = mon.url;
    }

    const toggle = mon.paused
      ? actionButton("Resume", "", () =>
          runAction(() => api("POST", `/api/monitors/${mon.id}/resume`)))
      : actionButton("Pause", "", () =>
          runAction(() => api("POST", `/api/monitors/${mon.id}/pause`)));
    const remove = actionButton("Delete", "danger", () => {
      if (!window.confirm(`Delete monitor "${mon.name}" with all its checks and incidents?`)) {
        return Promise.resolve();
      }
      return runAction(() => api("DELETE", `/api/monitors/${mon.id}`));
    });
    toggle.setAttribute("aria-label", `${mon.paused ? "Resume" : "Pause"} ${mon.name}`);
    remove.setAttribute("aria-label", `Delete ${mon.name}`);

    row.append(
      el("td", {}, [stateBadge(mon)]),
      el("td", { className: "name", text: mon.name }),
      urlCell,
      el("td", { className: "when", text: `${mon.interval_seconds}s` }),
      el("td", {
        className: "when",
        text: formatTime(mon.last_checked_at),
        title: mon.last_checked_at || "",
      }),
      el("td", { className: "actions" }, [toggle, remove]),
    );
    return row;
  }

  function renderMonitors(monitors) {
    ui.monitorsBody.replaceChildren(...monitors.map(monitorRow));
    ui.monitorsEmpty.hidden = monitors.length > 0;
    ui.monitorsTable.hidden = monitors.length === 0;
  }

  function renderIncidents(incidents, monitors) {
    const names = new Map(monitors.map((m) => [m.id, m.name]));
    const items = incidents.map((inc) => {
      const name = names.get(inc.monitor_id) ?? `Monitor ${inc.monitor_id}`;
      return el("li", {}, [
        el("span", { className: "incident-name", text: `${name} is down` }),
        el("span", {
          className: "incident-when",
          text: `since ${formatTime(inc.started_at)}`,
          title: inc.started_at,
        }),
      ]);
    });
    ui.incidentsList.replaceChildren(...items);
    ui.incidentsEmpty.hidden = incidents.length > 0;
  }

  async function refresh() {
    if (refreshing) {
      refreshQueued = true;
      return;
    }
    refreshing = true;
    try {
      const [monitors, incidents, summary] = await Promise.all([
        api("GET", "/api/monitors"),
        api("GET", "/api/incidents?open=true"),
        api("GET", "/api/summary"),
      ]);
      renderSummary(summary);
      renderMonitors(monitors);
      renderIncidents(incidents, monitors);
      ui.statusLine.textContent = `Updated ${new Date().toLocaleTimeString()}`;
      ui.statusLine.classList.remove("offline");
    } catch (err) {
      const reason = err instanceof ApiError ? err.message : String(err);
      ui.statusLine.textContent = `Update failed: ${reason}`;
      ui.statusLine.classList.add("offline");
    } finally {
      refreshing = false;
    }
    if (refreshQueued) {
      refreshQueued = false;
      await refresh();
    }
  }

  ui.form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const payload = buildMonitorPayload({
      name: ui.name.value,
      url: ui.url.value,
      interval_seconds: ui.interval.value,
      timeout_seconds: ui.timeout.value,
    });
    ui.submit.disabled = true;
    try {
      await api("POST", "/api/monitors", payload);
      clearError();
      ui.form.reset();
      ui.name.focus();
    } catch (err) {
      showError(err instanceof ApiError ? err.message : String(err));
    } finally {
      ui.submit.disabled = false;
    }
    await refresh();
  });

  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      await refresh();
      schedule();
    }, REFRESH_MS);
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refresh();
  });

  refresh().then(schedule);
}

if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initPage);
  } else {
    initPage();
  }
}

