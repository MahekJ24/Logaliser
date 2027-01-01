const byId = (id) => document.getElementById(id);
const rows = [...document.querySelectorAll("tbody tr")];
const {
  level,
  search,
  sampled,
  logs,
  editor,
  job,
  hosted,
  extended,
  fallback,
  run,
  sample,
} = Object.fromEntries(
  [...document.querySelectorAll("[id]")].map((el) => [el.id, el]),
);

const flowFilter = byId("flowFilter");
function filter() {
  let count = 0;
  for (const row of rows) {
    row.hidden =
      (level.value && row.dataset.level !== level.value) ||
      (sampled.checked && row.dataset.sampled !== "1") ||
      (flowFilter?.value && row.dataset.flow !== flowFilter.value) ||
      !row.textContent.toLowerCase().includes(search.value.toLowerCase());
    if (!row.hidden) count++;
  }
  byId("total").textContent = count + " events";
}

for (const input of [level, sampled, search]) input.oninput = filter;
for (const link of document.querySelectorAll('main a[href^="#L"]')) {
  link.onclick = () => {
    level.value = search.value = "";
    sampled.checked = false;
    if (flowFilter) flowFilter.value = "";
    filter();
    byId(link.hash.slice(1)).scrollIntoView({ block: "center" });
  };
}
byId("browse").onclick = () => byId("dictionary").showModal();
byId("term").oninput = ({ target }) => {
  const query = target.value.trim().toLowerCase();
  const rules = [...document.querySelectorAll("#rules details")];
  for (const rule of rules) {
    rule.hidden = !rule.textContent.toLowerCase().includes(query);
  }
  byId("noRules").hidden = rules.some((rule) => !rule.hidden);
};

byId("new").onclick = () => editor.showModal();
document.querySelectorAll(".close").forEach((button) => {
  button.onclick = () => button.closest("dialog").close();
});

const routes = () => new FormData(job).getAll("route");
let revision = 0;
function resetConsent() {
  revision++;
  const input = logs.value;
  const lines = input
    ? input.split("\n").length - Number(input.endsWith("\n"))
    : 0;
  const bytes = new TextEncoder().encode(input).length;
  byId("inputStats").textContent =
    lines.toLocaleString() + " lines · " + bytes.toLocaleString() + " bytes";
  byId("previewQuality").hidden = true;
  hosted.checked = fallback.checked = false;
  byId("hostedRow").hidden = !routes().some((r) =>
    ["gateway", "openai", "gemini"].includes(r),
  );
  byId("fallbackRow").hidden = !routes().includes("gateway");
  sample.hidden = true;
  byId("error").textContent = "";
}
resetConsent();
logs.oninput = resetConsent;
extended.onchange = resetConsent;
byId("strictInput").onchange = resetConsent;
document
  .querySelectorAll("[name=route]")
  .forEach((box) => (box.onchange = resetConsent));
for (const name of ["example", "recurring", "linked", "branched"]) {
  byId(name).onclick = () => {
    logs.value = byId(name + "Data").content.textContent;
    resetConsent();
  };
}
const scope = byId("timelineService");
if (scope) {
  const phases = [...document.querySelectorAll(".phase")];
  scope.onchange = () => {
    let total = 0;
    for (const phase of phases) {
      phase.hidden = !!scope.value && scope.value !== phase.dataset.svc;
      if (!phase.hidden) total++;
    }
    byId("phaseCount").textContent = total + " of " + phases.length + " events";
  };
}
byId("file").onchange = async (event) => {
  const file = event.target.files[0];
  if (!file) return;
  event.target.value = "";
  logs.value = "";
  resetConsent();
  if (file.size > 262144) {
    byId("error").textContent = "File exceeds 256 KiB.";
    return;
  }
  const reading = revision;
  try {
    const text = new TextDecoder("utf-8", { fatal: true }).decode(
      await file.arrayBuffer(),
    );
    if (reading !== revision) return;
    logs.value = text;
    resetConsent();
    if (!text.trim())
      byId("error").textContent = "This file contains no events.";
  } catch {
    if (reading === revision)
      byId("error").textContent =
        "Cannot read this file as UTF-8 text. Check the encoding and try again.";
  }
};

async function submit(preview) {
  if (!job.reportValidity()) return;
  const selected = routes();
  const error = byId("error");
  error.textContent = "";
  if (!preview && (selected.length < 1 || selected.length > 3)) {
    error.textContent = "Choose one to three routes.";
    return;
  }
  if (
    !preview &&
    !hosted.checked &&
    selected.some((r) => ["gemini", "openai"].includes(r))
  ) {
    error.textContent =
      "Hosted processing requires consent. Review the sampled data first.";
    return;
  }
  const body = preview
    ? { logs: logs.value }
    : {
        logs: logs.value,
        routes: selected,
        allow_hosted: hosted.checked,
        allow_fallback: fallback.checked,
      };
  body.strict_input = byId("strictInput").checked;
  body.extended_evidence = extended.checked;
  for (const field of job.elements) field.disabled = true;
  run.textContent = preview ? "Preparing preview…" : "Investigating…";
  try {
    const response = await fetch(
      preview ? "/api/preview?details=true" : "/api/reports",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      },
    );
    const data = await response.json();
    const quality = byId("previewQuality");
    quality.hidden = !data.quality?.issue_count;
    if (!quality.hidden) {
      const q = data.quality;
      const summary = document.createElement("strong");
      summary.textContent =
        "Input issues · " +
        q.issue_count +
        " flagged · " +
        q.excluded +
        " excluded";
      quality.replaceChildren(summary);
      for (const issue of q.issues) {
        const detail = document.createElement("p");
        detail.textContent = issue.line + " · " + issue.message;
        quality.append(detail);
      }
    }
    if (!response.ok) {
      error.textContent = data.detail;
    } else if (preview) {
      sample.textContent = JSON.stringify(data.sample, null, 2);
      sample.hidden = false;
    } else {
      location.assign(data.url);
    }
  } catch {
    error.textContent = "Connection lost. Check history before trying again.";
  } finally {
    for (const field of job.elements)
      field.disabled = field.hasAttribute("data-unavailable");
    run.textContent = "Run investigation →";
  }
}
byId("preview").onclick = () => submit(true);
job.onsubmit = (event) => {
  event.preventDefault();
  submit(false);
};

if (flowFilter) {
  const choice = byId("flowChoice");
  const flows = [...document.querySelectorAll(".flow")];
  for (const flow of flows) {
    const branch = flow.querySelector(".branch");
    if (!branch) continue;
    const nodes = new Map(
      [...flow.querySelectorAll("[data-line]")].map((a) => [a.dataset.line, a]),
    );
    branch.onchange = () => {
      const path = new Set();
      let line = branch.value;
      while (nodes.has(line) && !path.has(line)) {
        path.add(line);
        line = nodes.get(line).dataset.parent;
      }
      for (const [id, node] of nodes) {
        node.hidden = !path.has(id);
        if (node.dataset.parent) node.previousElementSibling.hidden = node.hidden;
      }
    };
  }
  flowFilter.onchange = filter;
  choice.onchange = () => {
    for (const el of flows) el.hidden = el.dataset.flow !== choice.value;
  };
  byId("inspectFlow").onclick = () => {
    flowFilter.value = choice.value;
    level.value = search.value = "";
    sampled.checked = false;
    filter();
    byId("events").scrollIntoView();
    flowFilter.focus({ preventScroll: true });
  };
}

async function loadSources() {
  const area = byId("sourceRows");
  const reload = byId("refreshSources");
  if (reload.disabled) return;
  reload.disabled = true;
  area.textContent = "Checking sources…";
  try {
    const result = await fetch("/api/sources");
    if (!result.ok) throw Error();
    const sources = await result.json();
    area.textContent = sources.length
      ? ""
      : "No sources have checked in. Manual investigations work without a collector.";
    byId("setupSource").open = !sources.length;
    for (const source of sources) {
      const card = document.createElement("section");
      card.className = "source-row";
      area.append(card);
      function add(tag, text) {
        const node = document.createElement(tag);
        node.textContent = text;
        card.append(node);
        return node;
      }
      add("b", source.name + " · " + source.kind.toUpperCase());
      add("small", source.status + " · " + source.checked).className =
        source.status === "blocked" || source.overdue ? "ERROR" : "";
      if (source.overdue)
        add(
          "p",
          "Poll overdue. Check the worker and its clock. The last result may be stale.",
        ).className = "ERROR";
      else if (source.interval_seconds)
        add(
          "p",
          "Scheduled every " + source.interval_seconds + " s",
        ).className = "summary";
      add("p", source.detail);
      add(
        "p",
        source.events +
          " events · " +
          source.batches +
          " batches · " +
          source.rotations +
          " file changes",
      ).className = "summary";
      if (source.last_report)
        add("a", "Latest report ↗").href = "/reports/" + source.last_report;
    }
  } catch {
    area.textContent = "Could not load sources. Try refreshing.";
  } finally {
    reload.disabled = false;
  }
}
byId("sources").onclick = () => {
  byId("sourceList").showModal();
  loadSources();
};
byId("refreshSources").onclick = loadSources;
