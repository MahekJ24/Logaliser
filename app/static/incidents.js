"use strict";
const $ = (id) => document.getElementById(id);
function el(tag, cls = "", value = "") {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  node.textContent = value;
  return node;
}
function add(to, ...nodes) {
  to.append(...nodes);
  return to;
}
function link(text, report, line = "") {
  const a = el("a", "", text);
  a.href = "/reports/" + report + (line ? "#" + line : "");
  return a;
}
function badge(value) {
  return el("span", "badge " + value, value);
}
const names = {
  failure: "Failure",
  impact: "Linked failure",
  recovery: "Recovery signal",
  investigate: "Investigation",
  resolve: "Resolution",
  reopen: "Reopened",
};
function showPaths(panel, events) {
  // Each target has one predecessor. Keep every terminal, including
  // siblings attached to the same earlier batch and earlier recurrences.
  const byLine = new Map();
  const tips = new Map();
  for (const e of events) {
    if (e.late || !["failure", "impact"].includes(e.kind)) continue;
    const key = e.report + e.line;
    byLine.set(key, e);
    tips.delete(e.previous_report + e.previous_line);
    if (e.kind === "impact") tips.set(key, e);
  }
  if (!tips.size) return;
  const path = el("div", "bar path");
  const label = el("b", "", "Linked failures");
  const choice = el("select");
  choice.setAttribute("aria-label", "Choose a linked failure");
  for (const [key, tip] of [...tips].reverse()) {
    const option = el("option", "", tip.service + " · Batch " + tip.batch + " · " + tip.line);
    option.value = key;
    choice.append(option);
  }
  path.append(label, choice);
  choice.hidden = tips.size === 1;
  const route = el("div", "bar route");
  route.setAttribute("aria-live", "polite");
  path.append(route);
  choice.onchange = () => {
    const chain = [];
    const seen = new Set();
    let e = tips.get(choice.value);
    while (e && !seen.has(e)) {
      seen.add(e);
      chain.push(e);
      e = byLine.get(e.previous_report + e.previous_line);
    }
    route.replaceChildren();
    for (const [i, row] of chain.reverse().entries()) {
      if (i) route.append(el("span", "arrow", "→"));
      const a = link(row.service, row.report, row.line);
      a.title = "Batch " + row.batch + " · " + row.line + " · " + row.detail;
      route.append(a);
    }
    const status = chain.at(-1).detail.match(/HTTP 5\d\d/);
    if (status) route.append(el("span", "status", status[0]));
  };
  choice.onchange();
  panel.append(path);
}
function clock(e) {
  if (!e.time) return "No time";
  const time = e.time.split("T").pop().slice(0, 8);
  return e.report ? time : "Operator";
}
function timeline(events) {
  const rows = el("ol", "timeline");
  for (const e of [...events].reverse()) {
    const stamp = el("time", "", clock(e));
    stamp.title = e.time;
    const body = el("div", "event");
    const label = el("strong", "", e.service || names[e.kind]);
    if (e.report) body.append(label);
    body.append(
      el("span", "", (e.late ? "Earlier log received late · " : "") + e.detail),
    );
    const row = add(el("li", e.kind), stamp, body);
    if (e.report)
      row.append(
        link("Batch " + e.batch + " · " + e.line + " →", e.report, e.line),
      );
    else row.append(el("span", "when", e.time.slice(11, 19) + " UTC"));
    rows.append(row);
  }
  return rows;
}
function actionButton(item, action, label, style = "") {
  const b = el("button", style, label);
  b.id = action;
  b.onclick = () => {
    if (
      action === "resolve" &&
      !confirm(
        "Confirm resolution of “" +
          item.title +
          "” on " +
          (item.service || item.source) +
          "? A new failure will reopen it.",
      )
    )
      return;
    refresh({
      url: "/api/incidents/" + item.id + "/status",
      body: { action, revision: item.revision },
    });
  };
  return b;
}
function showCase({ incident: item, activity }) {
  const actions = el("div", "bar actions");
  if (item.state === "open")
    actions.append(actionButton(item, "investigate", "Start investigation"));
  if (item.state === "resolved")
    actions.append(actionButton(item, "reopen", "Reopen"));
  else
    actions.append(
      actionButton(
        item,
        "resolve",
        "Resolve",
        item.state === "recovering" ? "" : "quiet",
      ),
    );
  const tags = add(
    el("div", "bar tags"),
    badge(item.state),
    badge(item.severity),
    el("span", "code", "#" + item.id.slice(0, 8)),
  );
  const title = add(
    el("div", "title"),
    el("h2", "", item.title),
    el(
      "p",
      "muted",
      (item.service || "Unknown service") + "  ·  " + item.source,
    ),
  );
  const head = add(el("div", "bar summary"), title, actions);
  const stats = el("dl", "stats");
  for (const [label, n] of [
    ["Batches", item.batches],
    ["Direct failures", item.failures],
    ["Linked failures", item.impacts],
    ["Recurrences", item.recurrences],
  ]) {
    stats.append(add(el("div"), el("dt", "", label), el("dd", "", n)));
  }
  const panel = $("case");
  panel.replaceChildren(tags, head, stats);
  if (item.state === "recovering")
    panel.append(
      el(
        "p",
        "notice",
        "Recovery observed. Verify sustained health before resolving.",
      ),
    );
  showPaths(panel, activity);
  const caption = add(
    el("div", "bar caption"),
    el("h3", "", "Activity"),
    link("Latest report →", item.latest_report),
  );
  panel.append(caption, timeline(activity));
}
let cached,
  selected = location.hash.slice(1),
  busy = false;
function choose(id) {
  selected = id;
  history.replaceState(null, "", location.pathname + (id ? "#" + id : ""));
}
function renderList(data, items) {
  const active = data.items.filter((i) => i.state !== "resolved").length;
  $("count").textContent =
    active + " active  ·  " + (data.items.length - active) + " resolved";
  if (data.demo) {
    const d = data.demo;
    $("demo").hidden = false;
    $("step").textContent = "Step " + d.step + " of " + d.total;
    $("track").replaceChildren(
      ...Array.from({ length: d.total }, (_, i) =>
        el("i", i < d.step ? "done" : ""),
      ),
    );
    $("topic").textContent = d.title;
    $("description").textContent = d.description;
    $("advance").textContent = d.button + (d.step === d.total ? " ↻" : " →");
    $("advance").onclick = () =>
      refresh({ url: "/api/demo/advance?step=" + d.step, replay: true });
  }
  const rows = items.map((item) => {
    const row = el("button", "entry");
    row.setAttribute("aria-pressed", String(item.id === selected));
    const top = add(
      el("div", "bar"),
      el("b", "", item.service || "Unknown service"),
      badge(item.state),
    );
    row.append(
      top,
      el("strong", "", item.title),
      el("span", "muted", item.source),
    );
    row.onclick = () => refresh({ id: item.id });
    return row;
  });
  $("list").replaceChildren(...rows);
  $("case").hidden = !items.length;
  $("empty").hidden = !!items.length;
  $("hint").textContent = data.items.length
    ? "Try a different state filter."
    : "Start the collector with a configured source. A service error or server response in the 5xx range will appear here.";
}
async function request(url, body, post = false) {
  const opts = post
    ? {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {}),
      }
    : {};
  const res = await fetch(url, opts);
  if (!res.ok) {
    const detail = (await res.json().catch(() => ({}))).detail;
    throw new Error(
      typeof detail === "string"
        ? detail
        : "Unable to load incidents. Refresh to try again.",
    );
  }
  return res.json();
}
async function refresh({ url, body, replay, id, auto = false } = {}) {
  if (busy) return;
  busy = true;
  try {
    if (url) await request(url, body, true);
    const data = await request("/api/incidents");
    if (auto && JSON.stringify(data) === cached && $("error").hidden) return;
    if (replay) $("filter").value = "all";
    const f = $("filter").value;
    const items = data.items.filter(
      (i) => f === "all" || (i.state === "resolved") === (f === "resolved"),
    );
    const preferred =
      items.find((i) => data.demo && i.service === "ledger") || items[0];
    const current =
      (!replay && items.find((i) => i.id === (id || selected))) || preferred;
    const details = current
      ? await request("/api/incidents/" + current.id)
      : null;
    choose(current?.id || "");
    renderList(data, items);
    if (details) showCase(details);
    cached = JSON.stringify(data);
    $("error").hidden = true;
  } catch (error) {
    $("error").textContent = error.message;
    $("error").hidden = false;
  } finally {
    busy = false;
  }
}
$("refresh").onclick = () => refresh();
$("filter").onchange = () => refresh();
refresh();
if (!$("demo"))
  setInterval(() => {
    if (!document.hidden) refresh({ auto: true });
  }, 15000);
