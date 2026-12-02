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
  batch: null,
  batchTimer: null,
  batchMap: null, // {key: "<template>|<header line>", mapping: {field: column}}
  batchUrl: null,
  net: { devices: [], selected: new Set(), scannedAt: 0 },
  icons: null, // icon library index: [{n: name, c: category, t: [tags]}]
  settings: {}, // printer id -> {items: [...]} | {error}
  settingsLoading: {},
  iconCat: "All",
  iconPick: null,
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
  if (res.status === 401 && !path.startsWith("/api/login")) {
    // session expired / logged out: back to the login page, then return here
    location.href = `/login.html?next=${encodeURIComponent(location.pathname + location.search + location.hash)}`;
    throw new Error("Login required");
  }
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
  el.className = "toast" + (ok === "wait" ? " wait" : ok ? "" : " bad");
  el.textContent = msg;
  $("#toasts").append(el);
  setTimeout(() => el.remove(), ok === true ? 3500 : 7000);
}

/** Toast for a print response: printed, or waiting in the queue for its printer. */
function printedToast(j) {
  if (j.queued) toast(`⏳ ${j.message}`, "wait");
  else toast(`✓ ${j.message}`);
  if (j.queued) refreshQueue();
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
  state.printers.forEach((p) => stampStatus(p.status));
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
  // printers that report their roll (Brother QL) can only print on that roll: offer it first and
  // grey out the others, instead of letting a job fail with "loaded labels are …"
  const detected = p.detects_media ? mediaById(p, p.status?.media_id) : null;
  const autoLabel = detected
    ? `Loaded: ${detected.name}`
    : p.detects_media
      ? "Auto – the roll in the printer"
      : `Default (${mediaById(p, p.default_media)?.name || p.media[0]?.name})`;
  const groups = { continuous: "Continuous rolls", "die-cut": "Die-cut labels", round: "Round labels" };
  const opts = [el("option", { value: "" }, autoLabel)];
  for (const [kind, title] of Object.entries(groups)) {
    const items = p.media.filter((m) => m.kind === kind && !(detected && m.id === detected.id));
    if (!items.length) continue;
    const label = detected ? `${title} – not loaded` : title;
    opts.push(el("optgroup", { label },
      ...items.map((m) => el("option", { value: m.id, disabled: !!detected }, detected ? `${m.name} (not loaded)` : m.name))));
  }
  sel.replaceChildren(...opts);
  const keep = [...sel.options].find((o) => o.value === prev && !o.disabled);
  sel.value = keep ? prev : "";
  updateMediaControls();
  updateMediaWarning();
}

/** Explain a roll mismatch (possible via links or edited history entries). */
function updateMediaWarning() {
  const p = currentPrinter();
  const box = $("#media-warn");
  const chosen = mediaById(p, $("#media").value);
  const loaded = p?.detects_media ? mediaById(p, p.status?.media_id) : null;
  const mismatch = chosen && loaded && chosen.id !== loaded.id;
  box.hidden = !mismatch;
  box.textContent = mismatch
    ? `The printer has ${loaded.name} loaded, so it can't print on ${chosen.name}. Choose "Loaded: ${loaded.name}" (use Label size for a shorter label) or load that roll.`
    : "";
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
  const mode = $("#size-mode").value;
  $("#sizemode-wrap").hidden = !continuous;
  $("#orient-wrap").hidden = !continuous || !!forced || mode === "shortest";
  $("#length-wrap").hidden = !continuous || mode !== "custom";
}

/** Text direction and length for the current "Label size" choice (continuous rolls only). */
function layoutOptions(template = state.template) {
  const m = effectiveMedia();
  const out = { orientation: $("#orientation").value, length_mm: null };
  if (!m || !m.continuous) return out;
  const mode = $("#size-mode").value;
  if (mode === "custom") {
    const len = parseFloat($("#length").value);
    if (len > 0) out.length_mm = len;
  } else if (mode === "shortest") {
    out.length_mm = Math.ceil((m.min_length_dots / m.dpi) * 25.4 * 10) / 10; // QL-700: 12.7 mm
    if (!template?.orientation) out.orientation = m.width_mm >= 50 ? "across" : "banner";
  }
  return out;
}

function sizeModeLabel() {
  const m = effectiveMedia();
  if (m && !m.continuous) return "die-cut";
  const o = layoutOptions();
  const mode = $("#size-mode").value;
  return mode === "shortest" ? `shortest (${o.length_mm} mm)` : mode === "custom" && o.length_mm ? `${o.length_mm} mm long` : "fit to content";
}

/** Traffic-light state of a printer: {cls: ok|warn|bad, label, detail}. */
function printerState(p) {
  const st = p?.status || {};
  if (!p) return { cls: "bad", label: "No printer", detail: "" };
  if (!st.online) return { cls: "bad", label: "Offline", detail: st.message || "" };
  if (st.busy) return { cls: "warn", label: st.message || "Busy…", detail: "" };
  // the battery has its own gauge: drop " · battery 80%" (and a bare "Ready") from the details
  const detail = (st.message || "").replace(/ · battery \d+%$/, "").replace(/^Ready$/, "");
  if (!st.ready) return { cls: "bad", label: "Needs attention", detail: detail || st.message || "" };
  return { cls: "ok", label: "Ready", detail };
}

function showStatus() {
  const p = currentPrinter();
  const box = $("#status");
  const text = box.querySelector("span");
  const s = printerState(p);
  const media = p && mediaById(p, p.status?.media_id);
  let msg = s.label;
  if (s.cls === "ok") msg = media ? `Ready · ${media.name}` : p.status?.message || "Ready";
  else if (s.cls === "bad" && s.detail && s.label === "Needs attention") msg = s.detail;
  box.className = "status " + s.cls;
  text.textContent = msg;
  box.title = (p?.status?.message || "") + " – click for all printers";
}

/** Age of a status reading: server-side age at fetch time + time since the fetch. */
function ago(st) {
  if (st?.age_s == null) return "";
  const s = st.age_s + Math.round((Date.now() - (st._fetched || Date.now())) / 1000);
  return s < 5 ? "just now" : s < 60 ? `${s} s ago` : `${Math.round(s / 60)} min ago`;
}

function stampStatus(st) {
  if (st) st._fetched = Date.now();
  return st;
}

function renderPrinters() {
  const grid = $("#p-grid");
  if (!grid) return;
  const counts = { ok: 0, warn: 0, bad: 0 };
  const current = currentPrinter()?.id;
  grid.replaceChildren(
    ...state.printers.map((p) => {
      const s = printerState(p);
      counts[s.cls]++;
      const st = p.status || {};
      const loaded = mediaById(p, st.media_id);
      const fallback = mediaById(p, p.default_media);
      const rows = [
        ["Model", [p.model, p.driver].filter(Boolean).join(" · ")],
        ["Labels", p.driver === "virtual" ? "any size (saved as PNG files)"
          : loaded ? `${loaded.name} (detected)` : fallback ? `${fallback.name} (set – the printer can't report it)` : "—"],
        ["Connection", p.device || "—"],
        ["Checked", ago(st)],
      ];
      const waiting = (state.queue || []).filter((q) => q.printer === p.id).length;
      if (waiting) rows.push(["Queue", `⏳ ${waiting} job${waiting === 1 ? "" : "s"} waiting`]);
      if (p.detects_media && !loaded) rows[1][1] = fallback ? `${fallback.name} (default)` : "—";
      const battery = st.battery != null
        ? el("div", { class: "battery", title: `Battery ${st.battery}%` },
            el("div", { class: "bar" }, el("i", { style: `width:${Math.max(0, Math.min(100, st.battery))}%`, class: st.battery < 20 ? "low" : "" })),
            el("span", {}, `${st.battery}%`))
        : null;
      const useBtn = el("button", { type: "button", class: "secondary", disabled: p.id === current }, p.id === current ? "Selected" : "Select");
      useBtn.title = "Use this printer for printing";
      useBtn.addEventListener("click", () => {
        $("#printer").value = p.id;
        $("#printer").dispatchEvent(new Event("change"));
        showView("create");
      });
      const checkBtn = el("button", { type: "button", class: "link", title: "Read the printer's status now" }, "↻ Check");
      checkBtn.addEventListener("click", () => checkPrinter(p, checkBtn));
      return el("article", { class: `pcard ${s.cls}` },
        el("header", {},
          el("h3", {}, p.name),
          p.default ? el("span", { class: "badge" }, "default") : null,
        ),
        el("div", { class: "pstate" }, el("i", { class: "dot" }), el("strong", {}, s.label), battery),
        s.detail ? el("p", { class: "pmsg" }, s.detail) : null,
        el("dl", {}, ...rows.flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, v)])),
        p.has_settings ? printerSettingsEl(p) : null,
        el("footer", {}, useBtn, checkBtn),
      );
    }),
  );
  const parts = [];
  if (counts.ok) parts.push(`${counts.ok} ready`);
  if (counts.warn) parts.push(`${counts.warn} busy`);
  if (counts.bad) parts.push(`${counts.bad} need attention or offline`);
  $("#p-summary").textContent = `${state.printers.length} printer${state.printers.length === 1 ? "" : "s"} configured: ${parts.join(", ")}. Updates every 10 s.`;
}

// printer settings stored in the printer itself (e.g. QL-700 auto power-off)
function printerSettingsEl(p) {
  const s = state.settings[p.id];
  if (!s && !state.settingsLoading[p.id]) loadPrinterSettings(p);
  if (!s) return el("p", { class: "muted small psettings" }, "Reading printer settings…");
  if (s.error) return el("p", { class: "muted small psettings" }, `Printer settings unavailable: ${s.error}`);
  return el("div", { class: "psettings" },
    ...s.items.map((item) => {
      if (item.readonly) {
        return el("label", { title: item.help || "" }, item.label, el("span", { class: "pval" }, String(item.value)));
      }
      const sel = el("select", { "aria-label": item.label },
        ...item.options.map((o) => el("option", { value: String(o.value) }, o.label)));
      sel.value = String(item.value);
      sel.addEventListener("change", () => changePrinterSetting(p, item, sel));
      return el("label", { title: item.help || "" }, item.label, sel);
    }),
  );
}

async function loadPrinterSettings(p) {
  state.settingsLoading[p.id] = true;
  try {
    state.settings[p.id] = { items: await (await api(`/api/printers/${encodeURIComponent(p.id)}/settings`)).json() };
  } catch (e) {
    state.settings[p.id] = { error: e.message };
  } finally {
    state.settingsLoading[p.id] = false;
  }
  renderPrinters();
}

async function changePrinterSetting(p, item, sel) {
  const label = sel.selectedOptions[0].textContent;
  const where = item.local ? "label-station uses it for every print on this printer" : "the setting is stored in the printer";
  if (!confirm(`Set "${item.label}" of ${p.name} to "${label}"?\n(${where})`)) {
    sel.value = String(item.value);
    return;
  }
  sel.disabled = true;
  try {
    const chosen = item.options.find((o) => String(o.value) === sel.value);
    const updated = await (await api(`/api/printers/${encodeURIComponent(p.id)}/settings/${item.id}`, {
      method: "PUT", body: { value: chosen ? chosen.value : sel.value },
    })).json();
    const items = state.settings[p.id]?.items || [];
    state.settings[p.id] = { items: items.map((i) => (i.id === updated.id ? updated : i)) };
    const shown = updated.options.find((o) => o.value === updated.value)?.label || updated.value;
    toast(`✓ ${item.label}: ${shown}${item.local ? "" : " (confirmed by the printer)"}`);
  } catch (e) {
    toast(`✗ ${e.message}`, false);
    sel.value = String(item.value);
  } finally {
    sel.disabled = false;
    renderPrinters();
  }
}

async function checkPrinter(p, btn) {
  delete state.settings[p.id]; // re-read printer settings too
  if (btn) { btn.disabled = true; btn.textContent = "Checking…"; }
  try {
    p.status = stampStatus(await (await api(`/api/printers/${encodeURIComponent(p.id)}/status?fresh=true`)).json());
  } catch (e) {
    toast(`Could not check ${p.name}: ${e.message}`, false);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "↻ Check"; }
  }
  renderPrinters();
  showStatus();
}

async function refreshStatus() {
  try {
    const before = currentPrinter()?.status?.media_id;
    const res = await api("/api/printers");
    const fresh = await res.json();
    for (const f of fresh) {
      const p = state.printers.find((x) => x.id === f.id);
      if (p) p.status = stampStatus(f.status);
    }
    showStatus();
    renderPrinters();
    refreshQueue();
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
  $("#pick-network").hidden = t.id !== "device";
  const vals = values || savedValues(t.id);
  $("#fields").replaceChildren(...t.fields.map((f) => fieldEl(f, vals[f.name])));
  updateMediaControls();
  schedulePreview(0);
}

/** SVG can't be decoded on the server: render it to a PNG in the browser first. */
async function svgToPng(file, maxSide = 1200) {
  const url = URL.createObjectURL(file);
  try {
    const img = new Image();
    img.src = url;
    await img.decode();
    let w = img.naturalWidth || 1000, h = img.naturalHeight || 1000;
    const s = maxSide / Math.max(w, h);
    w = Math.max(1, Math.round(w * s));
    h = Math.max(1, Math.round(h * s));
    const c = document.createElement("canvas");
    c.width = w;
    c.height = h;
    const ctx = c.getContext("2d");
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, w, h);
    ctx.drawImage(img, 0, 0, w, h);
    return await new Promise((resolve) => c.toBlob(resolve, "image/png"));
  } finally {
    URL.revokeObjectURL(url);
  }
}

async function uploadImage(file) {
  const isSvg = file.type === "image/svg+xml" || /\.svg$/i.test(file.name);
  const body = isSvg ? await svgToPng(file) : file;
  const res = await fetch("/api/images", {
    method: "POST",
    headers: { "Content-Type": body.type || "application/octet-stream" },
    body,
  });
  const j = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(j.detail || res.statusText);
  return j;
}

function imageFieldEl(f, value) {
  const id = "f-" + f.name;
  const hidden = el("input", { type: "hidden", id, name: f.name });
  hidden.value = value || "";
  const thumb = el("img", { class: "img-thumb", alt: "Selected image" });
  const file = el("input", { type: "file", accept: "image/*,.svg", hidden: true });
  const pick = el("button", { type: "button", class: "secondary" });
  const library = el("button", { type: "button", class: "secondary" }, "Icon library…");
  const remove = el("button", { type: "button", class: "link" }, "Remove");
  const info = el("span", { class: "muted small" });
  const box = el("div", { class: "img-drop", title: "Drop an image here" },
    thumb, el("div", { class: "img-actions" }, el("div", { class: "img-buttons" }, pick, library), remove, info), file, hidden);
  const show = () => {
    const has = !!hidden.value;
    thumb.hidden = !has;
    remove.hidden = !has;
    if (has) thumb.src = `/api/images/${hidden.value}`;
    pick.textContent = has ? "Change image…" : "Choose image…";
    if (!has) info.textContent = "or drop a file here (PNG, JPEG, SVG…)";
  };
  const changed = () => { show(); hidden.dispatchEvent(new Event("input", { bubbles: true })); };
  const upload = async (f) => {
    if (!f) return;
    info.textContent = "Uploading…";
    try {
      const j = await uploadImage(f);
      hidden.value = j.id;
      info.textContent = `${f.name} · ${j.width} × ${j.height} px`;
      changed();
    } catch (e) {
      info.textContent = "";
      toast(`✗ ${e.message}`, false);
      show();
    }
  };
  pick.addEventListener("click", () => file.click());
  library.addEventListener("click", () =>
    openIconLibrary(async (name) => {
      info.textContent = "Adding icon…";
      try {
        const blob = await (await fetch(`icons/${name}.svg`)).blob();
        await upload(new File([blob], `${name}.svg`, { type: "image/svg+xml" }));
      } catch (e) {
        toast(`✗ ${e.message}`, false);
      }
    }),
  );
  remove.addEventListener("click", () => { hidden.value = ""; changed(); });
  file.addEventListener("change", async () => { await upload(file.files[0]); file.value = ""; });
  box.addEventListener("dragover", (e) => { e.preventDefault(); box.classList.add("over"); });
  box.addEventListener("dragleave", () => box.classList.remove("over"));
  box.addEventListener("drop", (e) => { e.preventDefault(); box.classList.remove("over"); upload(e.dataTransfer.files[0]); });
  show();
  return el("div", { class: "field" },
    el("label", { for: id }, f.label, f.required ? el("span", { class: "req" }, " *") : null),
    box,
    f.help ? el("div", { class: "help" }, f.help) : null,
  );
}

// ---------------------------------------------------------------------------------------
// icon library
const ICON_LIMIT = 240;

async function openIconLibrary(onPick) {
  state.iconPick = onPick;
  if (!state.icons) {
    try {
      state.icons = await (await api("icons/index.json")).json();
    } catch (e) {
      toast("Could not load the icon library: " + e.message, false);
      return;
    }
  }
  renderIconCats();
  renderIcons();
  $("#icon-dialog").showModal();
  $("#icon-search").focus();
}

function renderIconCats() {
  const counts = {};
  for (const i of state.icons) counts[i.c] = (counts[i.c] || 0) + 1;
  const cats = ["All", ...Object.keys(counts).sort((a, b) => counts[b] - counts[a])];
  $("#icon-cats").replaceChildren(
    ...cats.map((c) => {
      const b = el("button", { type: "button", class: "tpl" + (c === state.iconCat ? " active" : "") }, c);
      b.addEventListener("click", () => { state.iconCat = c; renderIconCats(); renderIcons(); });
      return b;
    }),
  );
}

function renderIcons() {
  const words = $("#icon-search").value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const matches = state.icons.filter((i) =>
    (state.iconCat === "All" || i.c === state.iconCat) &&
    words.every((w) => i.n.includes(w) || i.t.some((t) => t.includes(w))),
  );
  $("#icon-grid").replaceChildren(
    ...matches.slice(0, ICON_LIMIT).map((i) => {
      const b = el("button", { type: "button", class: "icon-cell", title: i.n },
        el("img", { src: `icons/${i.n}.svg`, alt: "", loading: "lazy" }),
        el("span", {}, i.n.replace(/^brand-/, "").replace(/-/g, " ")),
      );
      b.addEventListener("click", () => {
        $("#icon-dialog").close();
        state.iconPick?.(i.n);
      });
      return b;
    }),
  );
  $("#icon-more").textContent = matches.length > ICON_LIMIT
    ? `Showing ${ICON_LIMIT} of ${matches.length} – type to narrow down`
    : matches.length ? "" : "No icons match.";
}

function fieldEl(f, value) {
  if (f.type === "image") return imageFieldEl(f, value);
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
  return {
    template: state.template.id,
    data: formValues(),
    printer: currentPrinter()?.id,
    media: $("#media").value || null,
    ...layoutOptions(),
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
    (f) => ["text", "textarea", "mac", "image"].includes(f.type) && String(values[f.name] ?? "").trim(),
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
    $("#size").textContent = `${w} × ${h} mm · ${decodeURIComponent(res.headers.get("X-Label-Media-Name") || "")}`;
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
    printedToast(j);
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
      const li = el(
        "li", {},
        el("span", { class: "ico" }, icons[j.template] || "🏷️"),
        el("div", { class: "main", title: "Show the label" },
          el("div", { class: "title" }, j.title),
          el("div", { class: "meta" },
            `${names[j.template] || j.template} · ${j.media} · ${when}`,
            j.copies > 1 ? ` · ×${j.copies}` : "",
            stateNote(j),
          ),
        ),
        el("div", { class: "actions" },
          j.state === "queued"
            ? el("button", { title: "Cancel this waiting job", "aria-label": "Cancel", class: "cancel", onclick: () => cancelJob(j) }, "✖")
            : el("button", { title: "Print again", "aria-label": "Print again", onclick: () => reprint(j) }, "🖨️"),
          el("button", { title: "Edit", "aria-label": "Edit", onclick: () => editJob(j) }, "✏️"),
          fav,
          el("button", { title: "Delete", "aria-label": "Delete", onclick: () => deleteJob(j) }, "🗑️"),
        ),
      );
      bindHistoryPreview(li, j);
      return li;
    }),
  );
  $("#history-empty").hidden = jobs.length > 0;
}

// ---------------------------------------------------------------------------------------
// history previews: hover card (mouse) and tap-to-expand (touch)
const historyPreviews = new Map(); // job id -> Promise<{url, caption}>

function historyPreview(job) {
  if (!historyPreviews.has(job.id)) {
    historyPreviews.set(job.id, (async () => {
      const res = await api(`/api/history/${job.id}/preview`);
      const url = URL.createObjectURL(await res.blob());
      const count = +res.headers.get("X-Label-Count") || 1;
      const size = `${res.headers.get("X-Label-Width-Mm")} × ${res.headers.get("X-Label-Height-Mm")} mm · ${decodeURIComponent(res.headers.get("X-Label-Media-Name") || "")}`;
      return { url, caption: count > 1 ? `first of ${count} labels · ${size}` : size };
    })().catch((e) => {
      historyPreviews.delete(job.id);
      throw e;
    }));
  }
  return historyPreviews.get(job.id);
}

function previewCard(p) {
  return [el("img", { src: p.url, alt: "Label preview" }), el("div", { class: "muted small" }, p.caption)];
}

function bindHistoryPreview(li, job) {
  const main = li.querySelector(".main");
  // tap / click: expand the preview under the entry
  main.addEventListener("click", async () => {
    const open = li.querySelector(".h-inline");
    if (open) { open.remove(); return; }
    hideHistoryPop();
    const box = el("div", { class: "h-inline" }, el("span", { class: "muted small" }, "Loading preview…"));
    li.append(box);
    try {
      box.replaceChildren(...previewCard(await historyPreview(job)));
    } catch (e) {
      box.replaceChildren(el("span", { class: "muted small" }, `Preview unavailable: ${e.message}`));
    }
  });
  // mouse (not touch): floating card after a short hover. Uses the actual pointer type, so
  // touch-screen laptops get hover cards for the mouse and tap-to-expand for fingers.
  let timer = null;
  li.addEventListener("pointerenter", (e) => {
    if (e.pointerType !== "mouse") return;
    timer = setTimeout(async () => {
      if (li.querySelector(".h-inline")) return;
      try {
        const p = await historyPreview(job);
        if (li.matches(":hover")) showHistoryPop(li, p);
      } catch { /* no card if it can't be rendered */ }
    }, 250);
  });
  li.addEventListener("pointerleave", () => { clearTimeout(timer); hideHistoryPop(); });
}

function showHistoryPop(li, p) {
  let pop = $("#h-pop");
  if (!pop) {
    pop = el("div", { id: "h-pop", class: "h-pop", role: "tooltip" });
    document.body.append(pop);
  }
  pop.replaceChildren(...previewCard(p));
  pop.hidden = false;
  const r = li.getBoundingClientRect();
  const left = Math.min(r.left + 56, window.innerWidth - pop.offsetWidth - 12);
  const below = r.bottom + 6;
  const top = below + pop.offsetHeight > window.innerHeight - 8 ? r.top - pop.offsetHeight - 6 : below;
  pop.style.left = `${Math.max(8, left)}px`;
  pop.style.top = `${Math.max(8, top)}px`;
  // the image may still be decoding: re-place it once its size is known
  const img = pop.querySelector("img");
  if (!img.complete) img.addEventListener("load", () => li.matches(":hover") && showHistoryPop(li, p), { once: true });
}

function hideHistoryPop() {
  const pop = $("#h-pop");
  if (pop) pop.hidden = true;
}

function stateNote(j) {
  const reason = (j.message || "").replace(/^Waiting: /, "");
  switch (j.state) {
    case "queued": return el("span", { class: "waiting", title: j.message }, ` · ⏳ waiting – ${reason}`);
    case "printing": return el("span", { class: "waiting" }, " · printing…");
    case "cancelled": return el("span", { class: "muted", title: j.message }, /^Expired/.test(j.message) ? " · expired" : " · cancelled");
    case "failed": return el("span", { class: "fail", title: j.message }, " · failed");
    default: return j.ok ? "" : el("span", { class: "fail", title: j.message }, " · failed");
  }
}

async function cancelJob(job) {
  try {
    await api(`/api/queue/${job.id}/cancel`, { method: "POST" });
    toast("Cancelled the waiting job");
  } catch (e) {
    toast(`✗ ${e.message}`, false);
  }
  loadHistory();
  refreshQueue();
}

// ---------------------------------------------------------------------------------------
// print queue: header badge, printer cards, history refresh
async function refreshQueue() {
  let queue = [];
  try {
    queue = await (await api("/api/queue")).json();
  } catch {
    return;
  }
  const before = JSON.stringify(state.queue || []);
  state.queue = queue;
  const badge = $("#queue-badge");
  badge.hidden = queue.length === 0;
  badge.textContent = `⏳ ${queue.length} waiting`;
  badge.title = queue.map((q) => `${q.title} – ${q.message}`).join("\n");
  if (JSON.stringify(queue) !== before) {
    renderPrinters();
    if ($("#view-history").classList.contains("active")) loadHistory();
  }
}

async function reprint(job) {
  try {
    const j = await (await api(`/api/history/${job.id}/reprint`, { method: "POST" })).json();
    printedToast(j);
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
  if (job.kind === "batch") {
    showView("batch");
    loadBatch(job.template, job.data.rows);
    return;
  }
  $("#orientation").value = job.orientation || "auto";
  $("#length").value = job.length_mm || "";
  $("#size-mode").value = job.length_mm ? "custom" : "auto";
  selectTemplate(job.template, job.data);
}

async function deleteJob(job) {
  if (!confirm(`Delete "${job.title}" from history?`)) return;
  await api(`/api/history/${job.id}`, { method: "DELETE" });
  loadHistory();
}

// ---------------------------------------------------------------------------------------
// batch printing
function batchTemplate() {
  return state.templates.find((t) => t.id === $("#b-template").value) || state.templates[0];
}

function initBatch() {
  const sel = $("#b-template");
  if (!sel.options.length) {
    sel.replaceChildren(...state.templates.map((t) => el("option", { value: t.id }, `${t.icon} ${t.name}`)));
    sel.value = store.get("batchTemplate", "serial");
    if (!sel.value) sel.value = state.templates[0].id;
  }
  updateBatchHint();
  updateBatchSettings();
}

function loadBatch(templateId, rows) {
  initBatch();
  $("#b-template").value = templateId;
  const t = batchTemplate();
  const cols = t.fields.map((f) => f.name).filter((n) => rows.some((r) => r[n] != null && r[n] !== ""));
  const esc = (v) => {
    const s = String(v ?? "");
    return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  $("#b-text").value = [cols.join(","), ...rows.map((r) => cols.map((c) => esc(r[c])).join(","))].join("\n");
  updateBatchHint();
  scheduleBatchParse(0);
}

function updateBatchHint() {
  const t = batchTemplate();
  const names = t.fields.filter((f) => ["text", "textarea", "mac", "date", "number"].includes(f.type)).map((f) => f.name);
  $("#b-hint").textContent = `– columns: ${names.join(", ")}`;
}

function updateBatchSettings() {
  const p = currentPrinter();
  const m = effectiveMedia();
  $("#b-settings").textContent = p
    ? `Prints on ${p.name} · ${m ? m.name : "default labels"} · ${sizeModeLabel()} (change these on the Create tab)`
    : "";
}

function scheduleBatchParse(delay = 400) {
  clearTimeout(state.batchTimer);
  state.batchTimer = setTimeout(parseBatch, delay);
}

async function parseBatch() {
  const text = $("#b-text").value;
  const t = batchTemplate();
  const table = $("#b-table");
  const btn = $("#b-print");
  state.batch = null;
  btn.disabled = true;
  btn.textContent = "Print";
  $("#b-count").textContent = "Labels";
  if (!text.trim()) {
    table.replaceChildren();
    $("#b-preview").hidden = true;
    $("#b-msg").textContent = "Add some lines to see the labels.";
    $("#b-size").textContent = "";
    return;
  }
  // a column mapping chosen by the user applies to this label type + this header line
  const key = `${t.id}|${text.split("\n").find((l) => l.trim()) || ""}`;
  const mapping = state.batchMap?.key === key ? state.batchMap.mapping : null;
  let res;
  try {
    res = await (await api("/api/batch/parse", { method: "POST", body: { template: t.id, text, mapping } })).json();
  } catch (e) {
    table.replaceChildren();
    $("#b-msg").textContent = e.message;
    return;
  }
  state.batch = res;
  renderBatchMapping(t, res, key);
  const fields = Object.fromEntries(t.fields.map((f) => [f.name, f.label]));
  const cols = t.fields.map((f) => f.name).filter((n) => res.rows.some((r) => n in r.data));
  const errors = res.rows.filter((r) => r.error).length;
  table.replaceChildren(
    el("thead", {}, el("tr", {}, el("th", {}, "#"), ...cols.map((c) => el("th", {}, fields[c] || c)), el("th", {}, ""))),
    el(
      "tbody", {},
      ...res.rows.map((r, i) =>
        el("tr", { class: r.error ? "err" : "" },
          el("td", {}, String(i + 1)),
          ...cols.map((c) => el("td", {}, r.data[c] ?? "")),
          el("td", {}, r.error ? `⚠ ${r.error}` : "✓"),
        ),
      ),
    ),
  );
  const n = res.rows.length;
  $("#b-count").textContent = `${n} label${n === 1 ? "" : "s"}${res.header ? " (CSV with header)" : ""}`;
  btn.disabled = n === 0 || errors > 0;
  btn.textContent = errors ? `Fix ${errors} row${errors === 1 ? "" : "s"} first` : `Print ${n} label${n === 1 ? "" : "s"}`;
  const firstOk = res.rows.find((r) => !r.error);
  if (firstOk) previewBatch(t, firstOk.data);
}

function renderBatchMapping(t, res, key) {
  const box = $("#b-map");
  box.hidden = !res.header;
  if (!res.header) return;
  const grid = $("#b-map-grid");
  grid.replaceChildren(
    ...t.fields.map((f) => {
      const sel = el("select", { "aria-label": `Column for ${f.label}` },
        el("option", { value: "" }, "— not used —"),
        ...res.headers.map((h) => el("option", { value: h }, h)),
      );
      sel.value = res.mapping[f.name] || "";
      sel.addEventListener("change", () => {
        const mapping = { ...res.mapping };
        if (sel.value) mapping[f.name] = sel.value;
        else delete mapping[f.name];
        state.batchMap = { key, mapping };
        scheduleBatchParse(0);
      });
      return el("label", { class: f.required && !res.mapping[f.name] ? "missing" : "" },
        el("span", {}, f.label, f.required ? el("span", { class: "req" }, " *") : null), sel);
    }),
  );
}

async function previewBatch(t, data) {
  try {
    const res = await api("/api/preview", {
      method: "POST",
      body: { template: t.id, data, printer: currentPrinter()?.id, media: $("#media").value || null, ...layoutOptions(t) },
    });
    const img = $("#b-preview");
    if (state.batchUrl) URL.revokeObjectURL(state.batchUrl);
    state.batchUrl = URL.createObjectURL(await res.blob());
    img.src = state.batchUrl;
    img.hidden = false;
    $("#b-msg").textContent = "";
    $("#b-size").textContent = `first label · ${res.headers.get("X-Label-Width-Mm")} × ${res.headers.get("X-Label-Height-Mm")} mm`;
  } catch (e) {
    $("#b-preview").hidden = true;
    $("#b-msg").textContent = e.message;
  }
}

async function printBatch(templateId, rows, copies = 1, button = null) {
  const t = state.templates.find((x) => x.id === templateId);
  const original = button?.textContent;
  if (button) { button.disabled = true; button.textContent = "Printing…"; }
  try {
    const j = await (await api("/api/batch/print", {
      method: "POST",
      body: { template: templateId, rows, copies, printer: currentPrinter()?.id, media: $("#media").value || null, ...layoutOptions(t) },
    })).json();
    printedToast(j);
    return true;
  } catch (e) {
    toast(`✗ ${e.message}`, false);
    return false;
  } finally {
    if (button) { button.disabled = false; button.textContent = original; }
    refreshStatus();
  }
}

function bindBatch() {
  $("#b-template").addEventListener("change", () => {
    store.set("batchTemplate", $("#b-template").value);
    updateBatchHint();
    scheduleBatchParse(0);
  });
  $("#b-text").addEventListener("input", () => scheduleBatchParse());
  $("#b-clear").addEventListener("click", () => { $("#b-text").value = ""; scheduleBatchParse(0); });
  $("#b-file").addEventListener("change", async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    $("#b-text").value = await file.text();
    e.target.value = "";
    scheduleBatchParse(0);
  });
  $("#s-gen").addEventListener("click", () => {
    const prefix = $("#s-prefix").value, suffix = $("#s-suffix").value;
    const start = parseInt($("#s-start").value, 10) || 0;
    const count = Math.min(500, Math.max(1, parseInt($("#s-count").value, 10) || 1));
    const digits = Math.min(12, Math.max(0, parseInt($("#s-digits").value, 10) || 0));
    const lines = Array.from({ length: count }, (_, i) => `${prefix}${String(start + i).padStart(digits, "0")}${suffix}`);
    $("#b-text").value = lines.join("\n");
    scheduleBatchParse(0);
  });
  const copies = $("#b-copies");
  $("#b-minus").addEventListener("click", () => { copies.value = Math.max(1, (+copies.value || 1) - 1); });
  $("#b-plus").addEventListener("click", () => { copies.value = Math.min(20, (+copies.value || 1) + 1); });
  $("#b-print").addEventListener("click", async () => {
    if (!state.batch) return;
    const rows = state.batch.rows.map((r) => r.data);
    const n = rows.length * (+copies.value || 1);
    if (n > 10 && !confirm(`Print ${n} labels?`)) return;
    await printBatch(batchTemplate().id, rows, +copies.value || 1, $("#b-print"));
  });
}

// ---------------------------------------------------------------------------------------
// network scan
const VENDOR_NOISE = /[,.]?\s+(inc|ltd|llc|gmbh|co|corp|corporation|limited|company|technologies|technology|trading|\(trading\)|ag|sa|bv|ab|oy|kg)\.?$/i;

function shortVendor(v) {
  let s = (v || "").trim();
  for (let i = 0; i < 4; i++) s = s.replace(VENDOR_NOISE, "").replace(/[,\s]+$/, "");
  return s;
}

function deviceLabelData(d) {
  return { hostname: d.hostname || d.ip, ip: d.ip, mac: d.mac, model: shortVendor(d.vendor), serial: "", qr: "mac" };
}

async function scanNetwork(refresh) {
  const btn = $("#n-scan");
  btn.disabled = true;
  btn.textContent = "Scanning…";
  $("#n-info").textContent = "Scanning the local network (a few seconds)…";
  try {
    const res = await (await api(`/api/network/devices?refresh=${refresh}`)).json();
    state.net.devices = res.devices;
    state.net.scannedAt = res.scanned_at;
    state.net.selected.clear();
    renderNetwork();
  } catch (e) {
    $("#n-info").textContent = e.message;
  } finally {
    btn.disabled = false;
    btn.textContent = "📡 Scan again";
  }
}

function visibleDevices() {
  const q = $("#n-filter").value.trim().toLowerCase();
  if (!q) return state.net.devices;
  return state.net.devices.filter((d) => [d.hostname, d.ip, d.mac, d.vendor].some((v) => (v || "").toLowerCase().includes(q)));
}

function renderNetwork() {
  const list = visibleDevices();
  const sel = state.net.selected;
  const when = state.net.scannedAt ? new Date(state.net.scannedAt * 1000).toLocaleTimeString([], { timeStyle: "short" }) : "";
  $("#n-info").textContent = `${state.net.devices.length} devices found${when ? ` at ${when}` : ""}. Tap “Label” for one device, or tick several and print them together.`;
  const all = el("input", { type: "checkbox", "aria-label": "Select all" });
  all.checked = list.length > 0 && list.every((d) => sel.has(d.ip));
  all.addEventListener("change", () => {
    list.forEach((d) => (all.checked ? sel.add(d.ip) : sel.delete(d.ip)));
    renderNetwork();
  });
  $("#n-table").replaceChildren(
    el("thead", {}, el("tr", {}, el("th", {}, all), el("th", {}, "Name"), el("th", {}, "IP"), el("th", {}, "MAC"), el("th", {}, "Manufacturer"), el("th", {}, ""))),
    el(
      "tbody", {},
      ...list.map((d) => {
        const cb = el("input", { type: "checkbox", "aria-label": `Select ${d.hostname || d.ip}` });
        cb.checked = sel.has(d.ip);
        const toggle = () => { cb.checked ? sel.add(d.ip) : sel.delete(d.ip); updateNetBar(); };
        cb.addEventListener("change", toggle);
        const row = el("tr", {},
          el("td", {}, cb),
          el("td", {}, d.hostname || el("span", { class: "muted" }, "unknown"), d.self ? el("span", { class: "self" }, "this device") : null),
          el("td", { class: "mono" }, d.ip),
          el("td", { class: "mono" }, d.mac),
          el("td", { class: "vendor", title: d.vendor }, d.random_mac ? el("span", { class: "muted" }, "private (random) address") : shortVendor(d.vendor) || "—"),
          el("td", {}, el("button", { type: "button", class: "rowbtn", onclick: (e) => { e.stopPropagation(); labelDevice(d); } }, "Label")),
        );
        row.addEventListener("click", (e) => {
          if (e.target === cb) return;
          cb.checked = !cb.checked;
          toggle();
        });
        return row;
      }),
    ),
  );
  updateNetBar();
}

function updateNetBar() {
  const n = state.net.selected.size;
  $("#n-bar").hidden = n === 0;
  $("#n-selected").textContent = `${n} selected`;
  $("#n-print").textContent = `Print ${n} device label${n === 1 ? "" : "s"}`;
}

function labelDevice(d) {
  showView("create");
  selectTemplate("device", deviceLabelData(d));
}

function bindNetwork() {
  $("#n-scan").addEventListener("click", () => scanNetwork(true));
  $("#n-filter").addEventListener("input", renderNetwork);
  $("#n-batch").addEventListener("click", () => {
    const rows = state.net.devices.filter((d) => state.net.selected.has(d.ip)).map(deviceLabelData);
    if (!rows.length) return;
    showView("batch");
    loadBatch("device", rows);
  });
  $("#n-print").addEventListener("click", async () => {
    const rows = state.net.devices.filter((d) => state.net.selected.has(d.ip)).map(deviceLabelData);
    if (rows.length > 5 && !confirm(`Print ${rows.length} device labels?`)) return;
    if (await printBatch("device", rows, 1, $("#n-print"))) {
      state.net.selected.clear();
      renderNetwork();
    }
  });
}

// ---------------------------------------------------------------------------------------
function showView(name) {
  if (!document.getElementById("view-" + name)) name = "create";
  if (location.hash.slice(1) !== name) history.replaceState(null, "", name === "create" ? location.pathname + location.search : "#" + name);
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.view === name));
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === "view-" + name));
  if (name === "history") loadHistory();
  if (name === "batch") { initBatch(); scheduleBatchParse(0); }
  if (name === "network" && !state.net.scannedAt) scanNetwork(false);
  if (name === "printers") renderPrinters();
}

function bind() {
  document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => showView(t.dataset.view)));
  $("#status").addEventListener("click", () => showView("printers"));
  $("#queue-badge").addEventListener("click", () => showView("history"));
  $("#p-refresh").addEventListener("click", async () => {
    const btn = $("#p-refresh");
    btn.disabled = true;
    await Promise.all(state.printers.map((p) => checkPrinter(p)));
    btn.disabled = false;
  });
  $("#form").addEventListener("input", () => schedulePreview());
  $("#form").addEventListener("change", () => schedulePreview());
  $("#form").addEventListener("submit", (e) => e.preventDefault());
  $("#printer").addEventListener("change", () => {
    store.set("printer", $("#printer").value);
    fillMedia();
    showStatus();
    schedulePreview(0);
  });
  $("#media").addEventListener("change", () => { updateMediaControls(); updateMediaWarning(); schedulePreview(0); });
  $("#orientation").addEventListener("change", () => schedulePreview(0));
  $("#size-mode").addEventListener("change", () => {
    store.set("sizeMode", $("#size-mode").value);
    updateMediaControls();
    schedulePreview(0);
  });
  $("#pick-network").addEventListener("click", () => showView("network"));
  const scan = $("#scan-mode");
  scan.checked = store.get("scanMode", false);
  scan.addEventListener("change", () => store.set("scanMode", scan.checked));
  // Barcode scanners type the code and press Enter: print right away, then select the field
  // so the next scan replaces its content.
  $("#form").addEventListener("keydown", async (e) => {
    if (!scan.checked || e.key !== "Enter" || e.target.tagName !== "INPUT" || e.ctrlKey || e.metaKey) return;
    e.preventDefault();
    await printLabel();
    e.target.select();
  });
  bindBatch();
  bindNetwork();
  $("#icon-close").addEventListener("click", () => $("#icon-dialog").close());
  $("#icon-search").addEventListener("input", () => { clearTimeout(state.iconTimer); state.iconTimer = setTimeout(renderIcons, 120); });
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

async function showUser() {
  try {
    const me = await (await api("/api/me")).json();
    const btn = $("#logout");
    btn.hidden = !me.auth;
    if (!me.auth) return;
    btn.textContent = `${me.user} ⏻`;
    btn.addEventListener("click", async () => {
      await fetch("/api/logout", { method: "POST" });
      location.href = "/login.html";
    });
  } catch { /* not logged in: api() already redirected */ }
}

async function init() {
  $("#size-mode").value = store.get("sizeMode", "auto");
  bind();
  showUser();
  refreshQueue();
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
      if (params.has("media")) { $("#media").value = params.get("media"); updateMediaWarning(); }
      selectTemplate(linked.id, { ...savedValues(linked.id), ...values });
    } else {
      selectTemplate(store.get("template", state.templates[0].id));
    }
  } catch (e) {
    toast("Cannot reach the label server: " + e.message, false);
  }
  if (location.hash.length > 1) showView(location.hash.slice(1)); // bookmarkable tabs: #batch, #network, #history
  setInterval(refreshStatus, 10000);
}

init();
