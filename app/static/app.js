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

function filter() {
  let count = 0;
  for (const row of rows) {
    row.hidden =
      (level.value && row.dataset.level !== level.value) ||
      (sampled.checked && row.dataset.sampled !== "1") ||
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
byId("history").onclick = () => byId("past").showModal();
byId("new").onclick = () => editor.showModal();
document.querySelectorAll(".close").forEach((button) => {
  button.onclick = () => button.closest("dialog").close();
});

const routes = () => new FormData(job).getAll("route");
function resetConsent() {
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
document
  .querySelectorAll("[name=route]")
  .forEach((box) => (box.onchange = resetConsent));
byId("recurring").onclick = () => {
  logs.value = byId("recurringData").content.textContent;
  resetConsent();
};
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
byId("example").onclick = () => {
  logs.value = byId("exampleData").content.textContent;
  resetConsent();
};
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
  logs.value = await file.text();
  resetConsent();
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
  body.extended_evidence = extended.checked;
  for (const field of job.elements) field.disabled = true;
  run.textContent = preview ? "Preparing preview…" : "Investigating…";
  try {
    const response = await fetch(preview ? "/api/preview" : "/api/reports", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) {
      error.textContent = data.detail;
    } else if (preview) {
      sample.textContent = JSON.stringify(data, null, 2);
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
const remove = byId("delete");
if (remove)
  remove.onclick = async () => {
    if (!confirm("Delete this report from local history?")) return;
    const response = await fetch("/api/reports/" + remove.dataset.id, {
      method: "DELETE",
    });
    if (response.ok) location.assign("/");
    else alert("Unable to delete report.");
  };
let offset = 20;
const more = byId("more");
if (more)
  more.onclick = async () => {
    more.disabled = true;
    try {
      const entries = await (
        await fetch("/api/reports?offset=" + offset)
      ).json();
      for (const entry of entries) {
        const link = document.createElement("a");
        link.className = "saved";
        link.href = "/reports/" + entry.id;
        link.textContent = entry.title + " · " + entry.created + " UTC";
        more.before(link);
      }
      offset += entries.length;
      more.hidden = entries.length < 20;
    } finally {
      more.disabled = false;
    }
  };
