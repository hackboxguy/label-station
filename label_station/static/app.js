"use strict";
/* Label Station web UI: no framework, no build step. */

const $ = (sel) => document.querySelector(sel);
const state = {
  templates: [],
  printers: [],
  template: null,
  previewUrl: null,
  previewAbort: null,
  previewTimer: null,
};
const store = {
  get(key, fallback) {
    try { return JSON.parse(localStorage.getItem("ls." + key)) ?? fallback; } catch { return fallback; }
  },
  set(key, value) { localStorage.setItem("ls." + key, JSON.stringify(value)); },
};

// ---------------------------------------------------------------------------------------
async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: opts.body ? { "Content-Type": "application/json" } : {},
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const j = await res.json();
      detail = typeof j.detail === "string" ? j.detail : j.detail?.message || JSON.stringify(j.detail);
    } catch { /* not JSON */ }
    const err = new Error(detail);
    err.status = res.status;
    throw err;
  }
  return res;
}

function toast(msg, ok = true) {
  const el = document.createElement("div");
  el.className = "toast" + (ok ? "" : " bad");
  el.textContent = msg;
  $("#toasts").append(el);
  setTimeout(() => el.remove(), ok ? 3500 : 7000);
}

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v === true) e.setAttribute(k, "");
    else if (v !== false && v != null) e.setAttribute(k, v);
  }
  for (const c of children) if (c != null) e.append(c);
  return e;
}

// ---------------------------------------------------------------------------------------
// printers & status
function currentPrinter() {
  return state.printers.find((p) => p.id === $("#printer").value) || state.printers[0];
}

function mediaById(printer, id) {
  return printer?.media.find((m) => m.id === id);
}

async function loadPrinters() {
  const res = await api("/api/printers");
  state.printers = await res.json();
  const sel = $("#printer");
  const saved = store.get("printer", null);
  sel.replaceChildren(...state.printers.map((p) => el("option", { value: p.id }, p.name)));
  const def = state.printers.find((p) => p.id === saved) || state.printers.find((p) => p.default) || state.printers[0];
  if (def) sel.value = def.id;
  sel.hidden = state.printers.length < 2;
  fillMedia();
  showStatus();
}

function fillMedia() {
  const p = currentPrinter();
  if (!p) return;
  const sel = $("#media");
  const prev = sel.value;
  const detected = mediaById(p, p.status?.media_id);
  const autoLabel = p.detects_media
    ? `Auto – loaded roll${detected ? ` (${detected.name})` : ""}`
    : `Default (${mediaById(p, p.default_media)?.name || p.media[0]?.name})`;
  const groups = { continuous: "Continuous rolls", "die-cut": "Die-cut labels", round: "Round labels" };
  const opts = [el("option", { value: "" }, autoLabel)];
  for (const [kind, title] of Object.entries(groups)) {
    const items = p.media.filter((m) => m.kind === kind);
    if (items.length) opts.push(el("optgroup", { label: title }, ...items.map((m) => el("option", { value: m.id }, m.name))));
  }
  sel.replaceChildren(...opts);
  sel.value = [...sel.options].some((o) => o.value === prev) ? prev : "";
  updateMediaControls();
}

function effectiveMedia() {
  const p = currentPrinter();
  const id = $("#media").value || p?.status?.media_id || p?.default_media;
  return mediaById(p, id);
}

function updateMediaControls() {
  const m = effectiveMedia();
  const continuous = !m || m.continuous;
  const forced = state.template?.orientation;
  $("#orient-wrap").hidden = !continuous || !!forced;
  $("#length-wrap").hidden = !continuous;
}

function showStatus() {
  const p = currentPrinter();
  const box = $("#status");
  const text = box.querySelector("span");
  if (!p) { text.textContent = "No printer"; box.className = "status bad"; return; }
  const st = p.status || {};
  const media = mediaById(p, st.media_id);
  let cls = "ok", msg = st.message || "Ready";
  if (!st.online) { cls = "bad"; msg = "Offline"; }
  else if (st.busy) { cls = "warn"; msg = "Printing…"; }
  else if (!st.ready) { cls = "bad"; }
  else if (media) msg = `Ready · ${media.name}`;
  box.className = "status " + cls;
  text.textContent = msg;
  box.title = st.message || "";
}

async function refreshStatus() {
  try {
    const before = currentPrinter()?.status?.media_id;
    const res = await api("/api/printers");
    const fresh = await res.json();
    for (const f of fresh) {
      const p = state.printers.find((x) => x.id === f.id);
      if (p) p.status = f.status;
    }
    showStatus();
    if (currentPrinter()?.status?.media_id !== before) { fillMedia(); schedulePreview(0); }
  } catch { /* server unreachable; try again later */ }
}

// ---------------------------------------------------------------------------------------
// templates & form
function renderTemplateChips() {
  const box = $("#templates");
  box.replaceChildren(
    ...state.templates.map((t) =>
      el(
        "button",
        { type: "button", class: "tpl", "data-id": t.id, title: t.description, onclick: () => selectTemplate(t.id) },
        el("span", { class: "ico" }, t.icon),
        t.name,
      ),
    ),
  );
}

function savedValues(id) {
  return store.get("values." + id, {});
}

function selectTemplate(id, values = null) {
  const t = state.templates.find((x) => x.id === id) || state.templates[0];
  state.template = t;
  store.set("template", t.id);
  document.querySelectorAll(".tpl").forEach((b) => b.classList.toggle("active", b.dataset.id === t.id));
  $("#tpl-name").textContent = `${t.icon} ${t.name}`;
  $("#tpl-desc").textContent = t.description;
  const vals = values || savedValues(t.id);
  $("#fields").replaceChildren(...t.fields.map((f) => fieldEl(f, vals[f.name])));
  updateMediaControls();
  schedulePreview(0);
}

function fieldEl(f, value) {
  const id = "f-" + f.name;
  const v = value ?? f.default ?? "";
  let input;
  if (f.type === "checkbox") {
    input = el("input", { type: "checkbox", id, name: f.name });
    input.checked = value ?? !!f.default;
    return el("div", { class: "field" }, el("label", { class: "check", for: id }, input, f.label), f.help ? el("div", { class: "help" }, f.help) : null);
  }
  if (f.type === "textarea") {
    input = el("textarea", { id, name: f.name, placeholder: f.placeholder || "", rows: 3 });
    input.value = v;
  } else if (f.type === "select") {
    input = el("select", { id, name: f.name }, ...f.options.map((o) => el("option", { value: o.value }, o.label)));
    input.value = v;
  } else {
    const type = f.type === "number" ? "number" : f.type === "date" ? "date" : "text";
    input = el("input", {
      type, id, name: f.name, placeholder: f.placeholder || "",
      class: f.type === "mac" ? "mono" : null,
      inputmode: f.type === "number" ? "decimal" : null,
      autocapitalize: f.type === "mac" ? "characters" : "off",
      spellcheck: "false",
    });
    input.value = v;
  }
  return el(
    "div",
    { class: "field" },
    el("label", { for: id }, f.label, f.required ? el("span", { class: "req" }, " *") : null),
    input,
    f.help ? el("div", { class: "help" }, f.help) : null,
  );
}

function formValues() {
  const out = {};
  for (const f of state.template.fields) {
    const input = document.getElementById("f-" + f.name);
    if (!input) continue;
    out[f.name] = f.type === "checkbox" ? input.checked : input.value;
  }
  return out;
}

function request() {
  const len = parseFloat($("#length").value);
  return {
    template: state.template.id,
    data: formValues(),
    printer: currentPrinter()?.id,
    media: $("#media").value || null,
    orientation: $("#orientation").value,
    length_mm: $("#length-wrap").hidden || !(len > 0) ? null : len,
  };
}

// ---------------------------------------------------------------------------------------
// preview
function schedulePreview(delay = 250) {
  clearTimeout(state.previewTimer);
  $("#preview").classList.add("stale");
  state.previewTimer = setTimeout(updatePreview, delay);
}

async function updatePreview() {
  if (!state.template) return;
  state.previewAbort?.abort();
  const ctrl = new AbortController();
  state.previewAbort = ctrl;
  const img = $("#preview");
  const msg = $("#preview-msg");
  const values = formValues();
  const typed = state.template.fields.some(
    (f) => ["text", "textarea", "mac"].includes(f.type) && String(values[f.name] ?? "").trim(),
  );
  if (!typed) {
    img.hidden = true;
    msg.textContent = "Start typing to see your label here.";
    $("#size").textContent = "";
    return;
  }
  try {
    const res = await api("/api/preview", { method: "POST", body: request(), signal: ctrl.signal });
    const blob = await res.blob();
    if (state.previewUrl) URL.revokeObjectURL(state.previewUrl);
    state.previewUrl = URL.createObjectURL(blob);
    img.src = state.previewUrl;
    img.hidden = false;
    img.classList.remove("stale");
    msg.textContent = "";
    const w = res.headers.get("X-Label-Width-Mm"), h = res.headers.get("X-Label-Height-Mm");
    $("#size").textContent = `${w} × ${h} mm · ${res.headers.get("X-Label-Media-Name") || ""}`;
  } catch (e) {
    if (e.name === "AbortError") return;
    img.hidden = true;
    msg.textContent = e.status === 400 ? e.message : "Preview unavailable: " + e.message;
    $("#size").textContent = "";
  }
}

// ---------------------------------------------------------------------------------------
// printing
async function printLabel() {
  const btn = $("#print");
  if (btn.disabled) return;
  const body = { ...request(), copies: Math.max(1, parseInt($("#copies").value, 10) || 1) };
  btn.disabled = true;
  btn.textContent = "Printing…";
  try {
    const res = await api("/api/print", { method: "POST", body });
    const j = await res.json();
    toast(`✓ ${j.message}`);
    store.set("values." + state.template.id, formValues());
  } catch (e) {
    toast(`✗ ${e.message}`, false);
  } finally {
    btn.disabled = false;
    btn.textContent = "Print";
    refreshStatus();
  }
}

// ---------------------------------------------------------------------------------------
// history
async function loadHistory() {
  const q = encodeURIComponent($("#search").value.trim());
  const fav = $("#fav-only").checked;
  let jobs = [];
  try {
    jobs = await (await api(`/api/history?limit=100&favorites=${fav}&q=${q}`)).json();
  } catch (e) {
    toast("Could not load history: " + e.message, false);
  }
  const icons = Object.fromEntries(state.templates.map((t) => [t.id, t.icon]));
  const names = Object.fromEntries(state.templates.map((t) => [t.id, t.name]));
  $("#history").replaceChildren(
    ...jobs.map((j) => {
      const when = new Date(j.created_at * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
      const fav = el("button", { class: "fav" + (j.favorite ? " on" : ""), title: "Favourite", "aria-label": "Favourite" }, j.favorite ? "★" : "☆");
      fav.addEventListener("click", async () => {
        j.favorite = !j.favorite;
        await api(`/api/history/${j.id}/favorite`, { method: "POST", body: { favorite: j.favorite } });
        fav.textContent = j.favorite ? "★" : "☆";
        fav.classList.toggle("on", j.favorite);
      });
      return el(
        "li", {},
        el("span", { class: "ico" }, icons[j.template] || "🏷️"),
        el("div", { class: "main" },
          el("div", { class: "title" }, j.title),
          el("div", { class: "meta" },
            `${names[j.template] || j.template} · ${j.media} · ${when}`,
            j.copies > 1 ? ` · ×${j.copies}` : "",
            j.ok ? "" : el("span", { class: "fail", title: j.message }, " · failed"),
          ),
        ),
        el("div", { class: "actions" },
          el("button", { title: "Print again", "aria-label": "Print again", onclick: () => reprint(j) }, "🖨️"),
          el("button", { title: "Edit", "aria-label": "Edit", onclick: () => editJob(j) }, "✏️"),
          fav,
          el("button", { title: "Delete", "aria-label": "Delete", onclick: () => deleteJob(j) }, "🗑️"),
        ),
      );
    }),
  );
  $("#history-empty").hidden = jobs.length > 0;
}

async function reprint(job) {
  try {
    const j = await (await api(`/api/history/${job.id}/reprint`, { method: "POST" })).json();
    toast(`✓ ${j.message}`);
    loadHistory();
  } catch (e) {
    toast(`✗ ${e.message}`, false);
  }
}

function editJob(job) {
  showView("create");
  if (job.printer && state.printers.some((p) => p.id === job.printer)) {
    $("#printer").value = job.printer;
    fillMedia();
  }
  $("#orientation").value = job.orientation || "auto";
  $("#length").value = job.length_mm || "";
  selectTemplate(job.template, job.data);
}

async function deleteJob(job) {
  if (!confirm(`Delete "${job.title}" from history?`)) return;
  await api(`/api/history/${job.id}`, { method: "DELETE" });
  loadHistory();
}

// ---------------------------------------------------------------------------------------
function showView(name) {
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.view === name));
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === "view-" + name));
  if (name === "history") loadHistory();
}

function bind() {
  document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => showView(t.dataset.view)));
  $("#form").addEventListener("input", () => schedulePreview());
  $("#form").addEventListener("change", () => schedulePreview());
  $("#form").addEventListener("submit", (e) => e.preventDefault());
  $("#printer").addEventListener("change", () => {
    store.set("printer", $("#printer").value);
    fillMedia();
    showStatus();
    schedulePreview(0);
  });
  $("#media").addEventListener("change", () => { updateMediaControls(); schedulePreview(0); });
  $("#orientation").addEventListener("change", () => schedulePreview(0));
  $("#length").addEventListener("input", () => schedulePreview());
  $("#print").addEventListener("click", printLabel);
  $("#clear").addEventListener("click", () => {
    store.set("values." + state.template.id, {});
    selectTemplate(state.template.id, {});
  });
  const copies = $("#copies");
  $("#minus").addEventListener("click", () => { copies.value = Math.max(1, (+copies.value || 1) - 1); });
  $("#plus").addEventListener("click", () => { copies.value = Math.min(100, (+copies.value || 1) + 1); });
  $("#search").addEventListener("input", () => { clearTimeout(state.searchTimer); state.searchTimer = setTimeout(loadHistory, 250); });
  $("#fav-only").addEventListener("change", loadHistory);
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && $("#view-create").classList.contains("active")) {
      e.preventDefault();
      printLabel();
    }
  });
}

async function init() {
  bind();
  try {
    state.templates = await (await api("/api/templates")).json();
    renderTemplateChips();
    await loadPrinters();
    // prefill links: /?t=device&hostname=nas-01&mac=...  (handy for bookmarks and phone shortcuts)
    const params = new URLSearchParams(location.search);
    const linked = state.templates.find((t) => t.id === params.get("t"));
    if (linked) {
      const values = {};
      for (const f of linked.fields) if (params.has(f.name)) values[f.name] = params.get(f.name);
      if (params.has("media")) $("#media").value = params.get("media");
      selectTemplate(linked.id, { ...savedValues(linked.id), ...values });
    } else {
      selectTemplate(store.get("template", state.templates[0].id));
    }
  } catch (e) {
    toast("Cannot reach the label server: " + e.message, false);
  }
  setInterval(refreshStatus, 10000);
}

init();
