// History requests carry summaries and explicitly selected IDs only.
(() => {
  const get = (id) => document.getElementById(id);
  const current = get("delete");
  const dialog = get("past");
  const list = get("historyList");
  const search = get("findReports");
  const order = get("orderReports");
  const all = get("selectAll");
  const remove = get("deleteSelected");
  const message = get("historyError");
  const selected = new Set();
  const pageSize = 10;
  let entries = [],
    matches = [],
    page = 0,
    busy = false;

  if (current)
    current.onclick = async () => {
      if (
        !confirm(
          "Delete this report from local history? This cannot be undone.",
        )
      )
        return;
      try {
        const response = await fetch("/api/reports/" + current.dataset.id, {
          method: "DELETE",
        });
        if (!response.ok) throw Error();
        location.assign("/");
      } catch {
        alert("Could not confirm deletion. Check history before retrying.");
      }
    };

  function sync() {
    all.checked = !!matches.length && selected.size === matches.length;
    all.indeterminate = !!selected.size && !all.checked;
    all.disabled = busy || !matches.length;
    get("allLabel").textContent =
      (search.value.trim() ? "Select all matches" : "Select all") +
      " (" +
      matches.length +
      ")";
    get("selection").textContent = selected.size + " selected";
    get("clearSelection").hidden = !selected.size;
    remove.disabled = busy || !selected.size;
    for (const input of list.querySelectorAll("input"))
      input.checked = selected.has(input.value);
  }

  function lock(value) {
    busy = value;
    for (const el of dialog.querySelectorAll(
      "button:not(.close), input, select",
    ))
      el.disabled = value;
    dialog.setAttribute("aria-busy", String(value));
    get("prevPage").disabled = busy || page === 0;
    get("nextPage").disabled = busy || (page + 1) * pageSize >= matches.length;
    sync();
  }

  function render() {
    const term = search.value.trim().toLowerCase();
    matches = entries.filter(
      (e) => e.title.toLowerCase().includes(term) || e.id.includes(term),
    );
    if (order.value === "oldest") matches.reverse();
    if (order.value === "title")
      matches.sort((a, b) => a.title.localeCompare(b.title));
    const pages = Math.ceil(matches.length / pageSize);
    page = Math.max(0, Math.min(page, pages - 1));
    const start = page * pageSize;
    list.replaceChildren();
    for (const row of matches.slice(start, start + pageSize)) {
      const item = document.createElement("div");
      item.className = "history-entry";
      const box = document.createElement("input");
      box.type = "checkbox";
      box.value = row.id;
      box.setAttribute(
        "aria-label",
        "Select " + row.title + " " + row.id.slice(0, 8),
      );
      box.onchange = () => {
        if (box.checked) selected.add(row.id);
        else selected.delete(row.id);
        sync();
      };
      const link = document.createElement("a");
      link.href = "/reports/" + row.id;
      link.textContent = row.title;
      const meta = document.createElement("small");
      const active = current?.dataset.id === row.id;
      if (active) link.setAttribute("aria-current", "page");
      meta.textContent =
        (active ? "Open · " : "") +
        row.created +
        " UTC · " +
        row.id.slice(0, 8);
      link.append(meta);
      const rename = document.createElement("button");
      rename.textContent = "Rename";
      rename.className = "plain";
      rename.onclick = () => changeTitle(row);
      const download = document.createElement("a");
      download.href = "/api/reports/" + row.id;
      download.download = "logaliser-" + row.id.slice(0, 8) + ".json";
      download.textContent = "JSON ↓";
      download.setAttribute("aria-label", "Export JSON for " + row.title);
      item.append(box, link, rename, download);
      list.append(item);
    }
    if (!matches.length)
      list.textContent = entries.length
        ? "No reports match this search."
        : "No saved investigations yet.";
    list.scrollTop = 0;
    get("historyPages").hidden = pages <= 1;
    get("pageInfo").textContent = "Page " + (page + 1) + " of " + pages;
    lock(false);
  }

  async function refresh() {
    lock(true);
    selected.clear();
    try {
      const result = await fetch("/api/history");
      if (!result.ok) throw Error();
      entries = await result.json();
    } catch {
      entries = [];
      message.textContent = "Unable to load history. Reopen it to retry.";
    }
    render();
  }

  async function changeTitle(row) {
    const title = prompt(
      "Name this report in local history. Avoid secrets.",
      row.title,
    )?.trim();
    if (!title || title === row.title) return;
    message.textContent = "";
    lock(true);
    try {
      const result = await fetch("/api/reports/" + row.id, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title }),
      });
      if (!result.ok) throw Error();
      row.title = (await result.json()).title;
      selected.clear();
    } catch {
      message.textContent =
        "Rename failed. Use up to 100 printable characters and check that the report still exists.";
    }
    render();
  }
  get("history").onclick = () => {
    dialog.showModal();
    if (busy) return;
    message.textContent = "";
    list.textContent = "Loading history…";
    search.value = "";
    page = 0;
    refresh().then(() => search.focus());
  };
  search.oninput = () => {
    selected.clear();
    page = 0;
    render();
  };
  order.onchange = () => {
    page = 0;
    render();
  };
  all.onchange = () => {
    selected.clear();
    if (all.checked) for (const row of matches) selected.add(row.id);
    sync();
  };
  get("clearSelection").onclick = () => {
    selected.clear();
    sync();
  };
  get("prevPage").onclick = () => {
    page--;
    render();
  };
  get("nextPage").onclick = () => {
    page++;
    render();
  };
  remove.onclick = async () => {
    const ids = [...selected];
    const active = current && selected.has(current.dataset.id);
    const question =
      "Permanently delete " +
      ids.length +
      " selected report" +
      (ids.length === 1 ? "" : "s") +
      " from local history?" +
      (active ? " This includes the open report." : "") +
      "\nThis cannot be undone.";
    if (!ids.length || !confirm(question)) return;
    message.textContent = "";
    lock(true);
    try {
      const result = await fetch("/api/history/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids }),
      });
      if (result.ok && active) {
        location.assign("/");
        return;
      }
      if (!result.ok) message.textContent = (await result.json()).detail;
    } catch {
      message.textContent =
        "Could not confirm deletion. Check the updated list before retrying.";
    }
    await refresh();
  };
})();
