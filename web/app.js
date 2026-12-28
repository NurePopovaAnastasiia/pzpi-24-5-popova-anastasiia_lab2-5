import {labels} from "./text.js";

const $ = id => document.getElementById(id);
const content = $("content");
const notice = $("notice");
let language = localStorage.getItem("diary-language") === "en" ? "en" : "uk";
let unit = localStorage.getItem("diary-unit") === "F" ? "F" : "C";
let account, token, view;
let revision = 0;
const t = key => labels[key]?.[language === "en" ? 1 : 0] ?? key;
const date = value => new Intl.DateTimeFormat(language, {
  dateStyle: "medium", timeStyle: "medium", timeZone: account?.timezone,
}).format(new Date(value));
const number = value => new Intl.NumberFormat(language, {maximumFractionDigits: 3}).format(value);

function node(tag, ...children) {
  const element = document.createElement(tag);
  element.append(...children);
  return element;
}

function control(label, tag, options = {}) {
  const input = Object.assign(node(tag), options);
  return [node("label", t(label), input), input];
}

function select(label, values, selected = values[0], display = t) {
  const [wrapper, input] = control(label, "select");
  for (const value of values) {
    const option = node("option", display(value));
    option.value = value;
    input.append(option);
  }
  input.value = selected;
  return [wrapper, input];
}

function action(label, handler) {
  const button = node("button", t(label));
  button.type = "button";
  button.addEventListener("click", () => run(button, handler));
  return button;
}

function form(label, inputs, submit) {
  const button = node("button", t(label));
  const element = node("form", ...inputs, button);
  element.addEventListener("submit", event => {
    event.preventDefault();
    run(button, submit);
  });
  return element;
}

async function run(button, handler) {
  button.disabled = true;
  notice.textContent = "";
  try {
    await handler();
  } catch (error) {
    showError(error);
  } finally {
    button.disabled = false;
  }
}

function showError(error) {
  if (error.status === 401 && token) logout();
  const message = {401: "unauthorized", 403: "denied", 409: "conflict", 422: "invalidInput"};
  notice.textContent = t(message[error.status] ?? "error");
}

async function api(path, method = "GET", body) {
  const headers = {};
  if (token) headers.Authorization = "Bearer " + token;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(path, {method, headers, body: JSON.stringify(body), cache: "no-store"});
  if (!response.ok) throw Object.assign(new Error("Request failed"), {status: response.status});
  return response.json();
}

function table(headings, rows) {
  if (!rows.length) return node("p", t("empty"));
  const tr = (tag, cells) => node("tr", ...cells.map(cell => node(tag, cell)));
  const wrapper = node("div", node("table",
    node("thead", tr("th", headings.map(t))),
    node("tbody", ...rows.map(cells => tr("td", cells))),
  ));
  wrapper.className = "table";
  return wrapper;
}

function details(rows) {
  return node("dl", ...rows.flatMap(([label, value]) => [node("dt", t(label)), node("dd", value)]));
}

function reading(value, metric, delta = false) {
  if (value === null) return "—";
  if (metric === "pulse") return number(value) + " " + t("bpm");
  const converted = unit === "F" ? value * 1.8 + (delta ? 0 : 32) : value;
  return number(converted) + " °" + unit;
}

function range(row) {
  const metric = row.measurement.metric;
  return row.lower_bound === null ? "—" :
    reading(row.lower_bound, metric) + " – " + reading(row.upper_bound, metric);
}

async function profile() {
  const [nameLabel, name] = control("name", "input", {value: account.name, required: true, maxLength: 80});
  const [zoneLabel, timezone] = control("timezone", "input", {value: account.timezone, required: true});
  const [consentLabel, consent] = control("consent", "input", {type: "checkbox", required: true});
  return [
    details([["email", account.email], ["role", t(account.role)]]),
    form("save", [nameLabel, zoneLabel], async () => {
      account = await api("/me", "PUT", {name: name.value, timezone: timezone.value});
      notice.textContent = t("saved");
    }),
    node("h2", t("export")),
    form("export", [consentLabel], async () => {
      const data = await api("/export", "POST", {consent: consent.checked});
      const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], {type: "application/json;charset=utf-8"}));
      const link = Object.assign(node("a"), {href: url, download: "diary.json"});
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      consent.checked = false;
    }),
  ];
}

async function history() {
  const [symptoms, measurements, timeline] = await Promise.all(
    ["/symptoms", "/measurements", "/timeline"].map(path => api(path)),
  );
  const observations = new Map(measurements.map(({measurement: m}) => ["measurements/" + m.id, m]));
  const [textLabel, text] = control("text", "textarea", {required: true, maxLength: 1500});
  return [
    node("h2", t("symptoms")),
    form("addSymptom", [textLabel], async () => {
      await api("/symptoms", "POST", {text: text.value, source: "web", observed_at: new Date().toISOString()});
      await open("history");
    }),
    table(["date", "source", "text"], symptoms.map(row => [date(row.observed_at), t(row.source), row.text])),
    node("h2", t("measurements")),
    table(["date", "source", "metric", "value", "quality", "status", "range"],
      measurements.map(row => {
        const m = row.measurement;
        return [date(m.observed_at), t(m.source), t(m.metric), reading(m.value, m.metric),
          t(m.quality), t(row.outcome), range(row)];
      })),
    node("h2", t("timeline")),
    table(["date", "source", "references", "text"], timeline.map(row => {
      const m = observations.get(row.reference);
      const description = m
        ? [t(m.metric), reading(m.value, m.metric), t(m.quality)].join(" · ")
        : row.description;
      return [date(row.observed_at), t(row.source), row.reference, description];
    })),
  ];
}

async function stats() {
  const [metricLabel, metric] = select("metric", ["pulse", "surface_temp"]);
  const [sourceLabel, source] = select("source", ["esp32_sim", "esp32_physical"]);
  const [periodLabel, period] = select("period", ["1", "7", "30"], "7", value => value + " " + t("days"));
  const output = node("div");
  async function load() {
    const end = new Date();
    const start = new Date(end.getTime() - Number(period.value) * 86400000);
    const params = new URLSearchParams({
      metric: metric.value, source: source.value, start: start.toISOString(), end: end.toISOString(),
    });
    const result = await api("/stats?" + params);
    output.replaceChildren(
      node("p", date(result.start) + " – " + date(result.end)),
      details([
        ["count", number(result.count)], ["excluded", number(result.excluded)],
        ...["minimum", "maximum", "average"].map(key => [key, reading(result[key], result.metric)]),
      ]),
    );
  }
  await load();
  return [form("refresh", [metricLabel, sourceLabel, periodLabel], load), output];
}

async function alerts() {
  const rows = await api("/alerts");
  if (!rows.length) return [node("p", t("empty"))];
  return rows.map(row => {
    const m = row.measurement;
    const path = "/alerts/" + row.id;
    const card = node("article", node("h2", t(m.metric) + " · " + reading(m.value, m.metric)),
      details([
        ["date", date(m.observed_at)], ["source", t(m.source)], ["range", range(row)],
        ["reason", row.direction ? t(row.direction) + " · " + t("alertNote") : row.reason],
        ["deviation", reading(row.deviation, m.metric, true)], ["version", String(row.rule.version)],
      ]),
      table(["date", "status", "text"], row.responses.map(event => [
        date(event.created_at), t(event.kind), event.note ?? "—",
      ])),
    );
    if (!row.responses.some(event => event.kind === "ack")) {
      card.append(action("acknowledge", async () => {
        await api(path + "/ack", "POST");
        await open("alerts");
      }));
    }
    if (!row.responses.some(event => event.kind === "decision")) {
      const [label, note] = control("decision", "textarea", {required: true, maxLength: 1500});
      card.append(form("saveDecision", [label], async () => {
        await api(path + "/decision", "POST", {note: note.value});
        await open("alerts");
      }));
    }
    return card;
  });
}

async function rules() {
  const [versions, audit] = await Promise.all([api("/rules"), api("/rules/audit")]);
  const [metricLabel, metric] = select("metric", ["pulse", "surface_temp"]);
  const [marginLabel, margin] = control("margin", "input", {
    type: "number", min: 0, max: 100, step: "any", required: true,
  });
  const comparison = node("div");
  const checkOutput = node("div");
  const score = result => String(result.passed) + " / " + result.total;
  const preview = form("preview", [metricLabel, marginLabel], async () => {
    const body = {metric: metric.value, margin: margin.valueAsNumber};
    const result = await api("/rules/preview", "POST", body);
    if (metric.value !== body.metric || margin.valueAsNumber !== body.margin) return;
    comparison.replaceChildren(node("h2", t("check")),
      details([
        ["active", "v" + result.active.version + " · " + score(result.active)],
        ["candidate", number(result.candidate.margin) + " · " + score(result.candidate)],
      ]),
      table(["case", "expected", "active", "candidate"], result.cases.map(row => [
        row.case, t(row.expected), t(row.active_actual), t(row.candidate_actual),
      ])),
      action("publish", async () => {
        await api("/rules", "POST", body);
        await open("rules");
        notice.textContent = t("saved");
      }),
    );
  });
  preview.addEventListener("input", () => comparison.replaceChildren());
  // Keep the publish action tied to the exact input that was previewed.
  preview.addEventListener("submit", () => comparison.replaceChildren());
  return [
    preview, comparison,
    table(["ruleId", "metric", "version", "margin", "date", "check"], versions.map(row => [
      String(row.id), t(row.metric), String(row.version), reading(row.margin, row.metric, true), date(row.created_at),
      action("check", async () => {
        const result = await api("/rules/" + row.id + "/check");
        checkOutput.replaceChildren(node("h2", t("check") + " · v" + result.version),
          details([["matches", score(result)]]),
          table(["case", "expected", "status"], result.cases.map(item => [item.case, t(item.expected), t(item.actual)])),
        );
      }),
    ])), checkOutput,
    node("h2", t("audit")),
    table(["date", "actor", "ruleId"], audit.map(row => [
      date(row.created_at), String(row.actor_id ?? "—"), String(row.object_id ?? "—"),
    ])),
  ];
}

const views = {profile, history, stats, alerts, rules};
async function open(name) {
  if (!account || (name === "rules" && account.role !== "admin")) return;
  const request = ++revision;
  view = name;
  for (const tab of document.querySelectorAll("[data-view]")) {
    tab.setAttribute("aria-current", String(tab.dataset.view === name));
  }
  content.replaceChildren(node("h1", t(name)));
  try {
    const elements = await views[name]();
    if (request === revision) content.append(...elements);
  } catch (error) {
    if (request === revision) showError(error);
  }
}

function logout() {
  ++revision;
  token = account = view = undefined;
  content.replaceChildren();
  notice.textContent = "";
  $("workspace").hidden = $("logout").hidden = true;
  $("auth").hidden = false;
  $("login").reset();
}

function translate() {
  document.documentElement.lang = language;
  document.title = t("title");
  for (const element of document.querySelectorAll("[data-text]")) {
    element.textContent = t(element.dataset.text);
  }
  if (view) open(view);
}

$("language").value = language;
$("unit").value = unit;
$("language").addEventListener("change", () => {
  language = $("language").value;
  localStorage.setItem("diary-language", language);
  translate();
});
$("unit").addEventListener("change", () => {
  unit = $("unit").value;
  localStorage.setItem("diary-unit", unit);
  if (view) open(view);
});
$("logout").addEventListener("click", logout);
for (const tab of document.querySelectorAll("[data-view]")) {
  tab.addEventListener("click", () => { notice.textContent = ""; open(tab.dataset.view); });
}
$("login").addEventListener("submit", event => {
  event.preventDefault();
  const credentials = Object.fromEntries(new FormData(event.currentTarget));
  run(event.submitter, async () => {
    token = (await api("/auth/login", "POST", credentials)).access_token;
    account = await api("/me");
    $("login").reset();
    $("auth").hidden = true;
    $("workspace").hidden = $("logout").hidden = false;
    $("rules-tab").hidden = account.role !== "admin";
    await open("profile");
  });
});
translate();
