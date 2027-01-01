"use strict";
const $ = (id) => document.getElementById(id);
const text = (id, value) => {
  $(id).textContent = value;
};
function node(type, cls, caption) {
  const e = document.createElement(type);
  e.className = cls;
  e.textContent = caption;
  return e;
}
const snapshot = $("snapshot");
const num = (n) => String(n).padStart(2, "0");
const monitor = "http://127.0.0.1:8020";
const names = {
  pass: "Passed",
  fail: "Mismatch",
  next: "Next",
  running: "Collecting",
  wait: "Pending",
  blocked: "Blocked",
};
let data,
  selected = 0,
  busy = false,
  automatic = false,
  attempting = false,
  follow = true;
function stage(index) {
  const row = data.results[index];
  if (row) return row.passed ? "pass" : "fail";
  if (snapshot || index !== data.results.length) return "wait";
  if (data.error) return "blocked";
  return busy || data.running ? "running" : "next";
}
function link(title, url) {
  const a = node("a", "", title + " →");
  a.href = monitor + url;
  a.target = "_blank";
  a.rel = "noopener";
  $("links").append(a);
}
function details() {
  const step = data.plan[selected],
    result = data.results[selected];
  const state = stage(selected);
  text("number", "Case " + num(selected + 1) + " of " + data.plan.length);
  text("badge", names[state]);
  $("badge").className = "pill " + state;
  text("scenario", step.title);
  text("description", step.description);
  text("expectedCode", "HTTP " + step.code);
  text("expected", step.expected);
  text(
    "actualCode",
    result ? "HTTP " + result.code : state === "running" ? "Collecting…" : "—",
  );
  text(
    "actual",
    result
      ? result.actual
      : state === "running"
        ? "Waiting for Nginx and the collector"
        : state === "blocked"
          ? "Check the lab status"
          : "Awaiting request",
  );
  const metrics = $("measure");
  metrics.replaceChildren();
  $("checks").replaceChildren();
  $("links").replaceChildren();
  if (!result) {
    metrics.append(
      node(
        "p",
        "note",
        "The lab checks the actual response, the recorded HTTP status and the resulting incident. Each case uses a fresh trace ID.",
      ),
    );
    return;
  }
  metrics.append(
    node(
      "p",
      "metric",
      result.request_ms +
        " ms request  ·  " +
        result.elapsed_s +
        " s to result  ·  " +
        result.events +
        " events",
    ),
  );
  metrics.append(node("p", "path", result.services.join("  →  ")));
  metrics.append(
    node(
      "p",
      "metric",
      "Checkout outcome · " +
        result.outcome +
        "   /   Top rule · " +
        (result.rule || "none"),
    ),
  );
  if (result.outcome !== step.outcome)
    metrics.append(node("p", "bad", "Expected outcome · " + step.outcome));
  for (const [name, ok] of Object.entries(result.checks)) {
    $("checks").append(
      node("span", ok ? "ok" : "bad", (ok ? "✓  " : "×  ") + name),
    );
  }
  if (snapshot) return;
  if (result.incident) link("Incident", "/incidents#" + result.incident);
  for (const [i, key] of result.reports.entries()) {
    link(
      result.reports.length > 1 ? "Report " + (i + 1) : "Report",
      "/reports/" + key,
    );
  }
}
function render() {
  const done = data.results.length,
    total = data.plan.length,
    passed = data.results.filter((r) => r.passed).length,
    active = busy || data.running;
  const finished = done === total;
  const next = data.plan[done];
  $("all").hidden = finished;
  $("all").textContent = automatic
    ? "Pause after case"
    : done
      ? "Run remaining"
      : "Run all";
  $("all").disabled = !automatic && (active || finished || !!data.error);
  $("next").disabled = active || finished || !!data.error;
  $("next").textContent = finished
    ? "Run complete"
    : active
      ? "Collecting…"
      : "Run case " + num(done + 1) + " →";
  $("error").hidden = !data.error;
  text("error", data.error || "");
  text(
    "status",
    data.error
      ? "Run stopped"
      : finished
        ? done === passed
          ? "All cases passed"
          : "Review mismatches"
        : active
          ? "Collecting · " + next.title
          : "Up next · " + next.title,
  );
  if (snapshot && !finished)
    text("status", "Recorded " + done + " of " + total + " cases");
  text("passed", passed + " passed");
  text("failed", done - passed + " mismatched");
  text("remaining", total - done + " pending");
  $("list").replaceChildren();
  $("track").replaceChildren();
  data.plan.forEach((s, i) => {
    const state = stage(i);
    const item = node("button", "case", "");
    item.setAttribute("aria-pressed", i === selected);
    item.append(
      node("span", "index", num(i + 1)),
      node("strong", "", s.title),
      node("span", "code", data.results[i]?.code || ""),
      node("span", "pill " + state, names[state]),
    );
    item.onclick = () => {
      selected = i;
      follow = false;
      Array.from($("list").children).forEach((el, j) =>
        el.setAttribute("aria-pressed", j === i),
      );
      details();
      if (window.innerWidth < 780)
        $("details").scrollIntoView({ block: "nearest" });
    };
    $("list").append(item);
    $("track").append(node("i", state, ""));
  });
  details();
}
async function fetchState(method = "GET") {
  const options =
    method === "POST"
      ? { method, headers: { "X-Lab-Step": String(data.results.length + 1) } }
      : {};
  const res = await fetch(
    method === "POST" ? "/api/next" : "/api/lab",
    options,
  );
  if (res.status === 409 && method === "POST") return fetchState();
  if (!res.ok) throw Error();
  return res.json();
}
function unavailable() {
  automatic = false;
  $("all").disabled = $("next").disabled = true;
  $("error").hidden = false;
  text(
    "error",
    "Connection interrupted. Reload to check the current case before continuing.",
  );
}
async function run(all) {
  if (attempting || busy || data.running || data.error) return;
  attempting = true;
  automatic = all;
  try {
    do {
      if (data.results.length === data.plan.length) break;
      selected = data.results.length;
      follow = true;
      busy = true;
      render();
      data = await fetchState("POST");
      busy = false;
      if (data.error || data.running) break;
    } while (automatic);
    automatic = false;
    render();
  } catch {
    unavailable();
  } finally {
    attempting = false;
    busy = false;
  }
}
$("all").onclick = () => {
  if (automatic) {
    automatic = false;
    render();
  } else run(true);
};
$("next").onclick = () => run(false);
async function sync() {
  if (attempting || document.hidden) return;
  try {
    const latest = await fetchState();
    if (attempting) return;
    if (!data || JSON.stringify(latest) !== JSON.stringify(data)) {
      data = latest;
      if (follow)
        selected =
          data.running && data.results.length < data.plan.length
            ? data.results.length
            : Math.max(0, data.results.length - 1);
      render();
    }
  } catch {
    if (!attempting) unavailable();
  }
}
if (snapshot) {
  data = JSON.parse(snapshot.textContent);
  data.running = false;
  document.title = "Logaliser · Checkout lab results";
  document.querySelector("h1").textContent = "Checkout lab results";
  document.querySelector(".brand").removeAttribute("href");
  document.querySelector(".tag").textContent = "Recorded run";
  document.querySelector(".intro").textContent =
    "Select a case to compare the expected outcome with the response recorded by Nginx and the offline investigation. Time to result includes the wait for the next collector poll.";
  document.querySelector(".controls").removeAttribute("class");
  $("all").parentElement.hidden = true;
  $("monitor").hidden = true;
  $("save").hidden = true;
  $("json").href = URL.createObjectURL(
    new Blob([snapshot.textContent], { type: "application/json" }),
  );
  const guide = document.querySelector(".guide");
  guide.replaceChildren(node("summary", "", "About these results"));
  guide.append(
    node(
      "p",
      "",
      "The checkout app used PostgreSQL and Redis in an isolated Docker network. The collector read application events and Nginx access records. The checkout app logged database and Redis client errors. A passing case requires the expected response and a matching investigation. These ten controlled requests do not measure general accuracy.",
    ),
  );
  if (data.results.length)
    guide.append(
      node("p", "", "Last observation · " + data.results.at(-1).recorded_at),
    );
  selected = data.results.findIndex((r) => !r.passed);
  if (selected < 0) selected = data.results.length >= 5 ? 4 : 0;
  render();
} else {
  sync();
  setInterval(sync, 3000);
}
