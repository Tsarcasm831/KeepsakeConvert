"use strict";
const $ = (id) => document.getElementById(id);
const files = new Map();
let names = {};
let choosing = null;
// The key arrives behind the #, which is never sent anywhere, and stays in this window only.
const given = location.hash.slice(1);
if (given) { sessionStorage.setItem("key", given); history.replaceState(null, "", "/"); }
const OURS = { "X-KeepsakeConvert": sessionStorage.getItem("key") || "" };

function make(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c != null));
  return node;
}

function size(bytes) {
  const units = ["bytes", "KB", "MB", "GB"];
  let step = 0;
  while (bytes >= 1024 && step < 3) { bytes /= 1024; step += 1; }
  return `${bytes >= 10 || step === 0 ? Math.round(bytes) : bytes.toFixed(1)} ${units[step]}`;
}

async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(path, { ...options, headers: { ...OURS, ...options.headers } });
  } catch {
    throw new Error("KeepsakeConvert has stopped. Close this window and start it again.");
  }
  const body = response.status === 204 ? {} : await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.error || "Something went wrong. Try again.");
  return body;
}

let problems = [];
function complain(text) {
  if (text) problems.push(text); else problems = [];
  $("notice").textContent = problems.join("\n");
  $("notice").hidden = !problems.length;
}

const MOST = 500;

// Folders arrive as entries that have to be opened one by one.
async function unpack(entry) {
  if (entry.isFile) return [await new Promise((ok, no) => entry.file(ok, no))];
  const reader = entry.createReader();
  const found = [];
  for (;;) {
    const some = await new Promise((ok, no) => reader.readEntries(ok, no)); // at most 100 at a time
    if (!some.length || found.length > MOST) return found;
    for (const inner of some) found.push(...await unpack(inner));
  }
}

const HIDDEN = /^(\.|~\$|desktop\.ini$|thumbs\.db$)/i;

async function dropped(transfer) {
  const entries = [...transfer.items].map((item) => item.webkitGetAsEntry?.()).filter(Boolean);
  if (!entries.some((entry) => entry.isDirectory)) return add(transfer.files);
  try {
    const lists = await Promise.all(entries.map(unpack));
    const found = lists.flat().filter((file) => !HIDDEN.test(file.name));
    if (found.length) await add(found); else complain("There are no files in that folder.");
  } catch {
    complain("That folder could not be read. Try dropping the files themselves.");
  }
}

async function add(list) {
  complain();
  list = [...list];
  const room = MOST - files.size;
  if (list.length > room) {
    complain(`Up to ${MOST} files fit in the list at once, so ${list.length - room} were left out.`);
    list = list.slice(0, room);
  }
  // A few at a time, so that a large batch does not choke the window.
  const queue = list.map((file) => {
    const key = crypto.randomUUID();
    files.set(key, { key, name: file.name, size: file.size, state: "adding" });
    return [key, file];
  });
  draw();
  const worker = async () => { while (queue.length) await upload(...queue.shift()); };
  await Promise.all([worker(), worker(), worker(), worker()]);
}

async function upload(key, file) {
  if (!files.has(key)) return;
  const form = new FormData();
  form.append("file", file);
  try {
    const got = await api("/api/files", { method: "POST", body: form });
    if (!files.has(key)) { api(`/api/files/${got.id}`, { method: "DELETE" }).catch(() => {}); return; }
    files.set(key, { ...got, key, target: got.suggested[0] || "" });
  } catch (error) {
    files.delete(key);
    complain(`${file.name}: ${error.message}`);
  }
  draw();
}

const SMALLER = "smaller";
const label = (target) => (target === SMALLER ? "Make smaller" : target.toUpperCase());

function allTargets(file) {
  return [...Object.values(file.groups || {}).flat(), ...(file.canShrink ? [SMALLER] : [])];
}

function pick(file, target) {
  choose(file, target);
  draw();
}

function choose(file, target) {
  file.target = target;
  if (file.state === "done" || file.state === "failed") { file.state = "ready"; file.notes = []; file.message = ""; }
}

function settings() {
  return { pages: $("pages").value, dpi: +$("dpi").value, quality: +$("quality").value, language: $("language").value || "eng", strong: $("strength").value === "strong" };
}

async function start(file) {
  Object.assign(file, { state: "waiting", message: "Waiting", notes: [] });
  draw();
  try {
    await api(`/api/files/${file.id}/convert`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target: file.target, ...settings() }),
    });
    file.started = true;
    follow();
  } catch (error) {
    Object.assign(file, { state: "failed", message: error.message });
    draw();
  }
}

// One question for the whole list, however long it is.
let following = false;
async function follow() {
  if (following) return;
  following = true;
  const pending = () => [...files.values()].filter((f) => f.started && ["waiting", "working"].includes(f.state));
  try {
    while (pending().length) {
      await new Promise((done) => setTimeout(done, 700));
      const all = new Map((await api("/api/files")).files.map((f) => [f.id, f]));
      let changed = false;
      for (const file of pending()) {
        const now = all.get(file.id);
        if (!now || (now.state === file.state && now.message === file.message)) continue;
        Object.assign(file, { state: now.state, message: now.message, notes: now.notes, result: now.result });
        changed = true;
        if (now.state === "done" || now.state === "failed") {
          file.started = false;
          $("live").textContent = now.state === "done" ? `${file.name} is ready to save.` : `${file.name} could not be converted.`;
        }
      }
      if (changed) draw();
    }
  } catch (error) {
    for (const file of pending()) Object.assign(file, { state: "failed", message: error.message, started: false });
    draw();
  }
  following = false;
}

function remove(file) {
  files.delete(file.key);
  if (file.id) api(`/api/files/${file.id}`, { method: "DELETE" }).catch(() => {});
  draw();
}

async function save(from) {
  let url;
  try { ({ url } = await api(from, { method: "POST" })); } catch (error) { complain(error.message); return; }
  const link = make("a", { href: url, download: "" });
  document.body.append(link);
  link.click();
  link.remove();
}

function choices(file) {
  const shown = [...file.suggested, ...(file.canShrink ? [SMALLER] : [])];
  if (file.target && !shown.includes(file.target)) shown.push(file.target);
  const row = make("div", { className: "choices" });
  row.setAttribute("role", "group");
  row.setAttribute("aria-label", `Convert ${file.name} to`);
  for (const target of shown) {
    const button = make("button", { type: "button", textContent: label(target), title: names[target] || "", onclick: () => pick(file, target) });
    button.setAttribute("aria-pressed", String(target === file.target));
    button.dataset.focus = `${file.key}-${target}`;
    row.append(button);
  }
  const more = make("button", { type: "button", className: "plain", textContent: "More formats", onclick: () => openFormats(file) });
  more.dataset.focus = `${file.key}-more`;
  row.append(more);
  return row;
}

function card(file) {
  const about = file.state === "adding" ? "Reading the file" : `${file.formatName}, ${size(file.size)}`;
  const item = make("li", { className: "file" },
    make("span", { className: "badge", textContent: (file.format || "").toUpperCase() }),
    make("div", {}, make("p", { className: "name", textContent: file.name }), make("p", { className: "about", textContent: about })));
  const drop = make("button", { type: "button", className: "plain", textContent: "Remove", onclick: () => remove(file) });
  drop.setAttribute("aria-label", `Remove ${file.name}`);
  drop.dataset.focus = `${file.key}-remove`;
  item.append(drop);
  const below = make("div", { className: "below" });
  if (["adding", "waiting", "working"].includes(file.state)) {
    const text = file.state === "adding" ? "" : file.message;
    below.append(make("div", { className: "status" }, text ? make("span", { textContent: text }) : null, make("span", { className: "track" })));
  } else {
    below.append(choices(file));
    if (file.state === "done") {
      const button = make("button", { type: "button", className: "primary", textContent: `Save ${file.target === SMALLER ? "smaller file" : label(file.target)}`, onclick: () => save(`/api/files/${file.id}/link`) });
      button.dataset.focus = `${file.key}-save`;
      const zipped = file.result.name.endsWith(".zip") ? " (one file per page or sheet, in a zip)" : "";
      const saved = file.target === SMALLER ? `, ${Math.round(100 - (100 * file.result.size) / file.size)}% smaller` : "";
      const line = make("div", { className: "status" }, button, make("span", { textContent: `Ready, ${size(file.result.size)}${saved}${zipped}` }));
      line.style.marginTop = ".75rem";
      below.append(line);
    } else if (file.state === "failed") {
      const line = make("p", { className: "status failed", textContent: file.message });
      line.style.marginTop = ".6rem";
      below.append(line);
    }
    for (const note of file.notes || []) below.append(make("p", { className: "note", textContent: note }));
  }
  item.append(below);
  return item;
}

// Many changes in a row become one redraw, which keeps long lists quick.
let drawing = 0;
function draw() {
  drawing ||= setTimeout(() => { drawing = 0; paint(); }, 20);
}

function paint() {
  const focus = document.activeElement?.dataset?.focus;
  const list = [...files.values()];
  $("work").hidden = !list.length;
  $("drop").classList.toggle("small", list.length > 0);
  $("drop").querySelector("h2").textContent = list.length ? "Drop more files here" : "Drop your files or folders here";
  $("files").replaceChildren(...list.map(card));

  const known = list.filter((f) => f.groups);
  const shared = known.length ? allTargets(known[0]).filter((t) => known.every((f) => allTargets(f).includes(t))) : [];
  const same = known.length && known.every((f) => f.target === known[0].target) ? known[0].target : "";
  $("all").replaceChildren(make("option", { value: "", textContent: "Choose a format" }),
    ...shared.map((t) => make("option", { value: t, textContent: t === SMALLER ? label(t) : `${t.toUpperCase()}, ${names[t]}` })));
  $("all").value = shared.includes(same) ? same : "";

  const waiting = list.filter((f) => f.state === "ready" || f.state === "failed");
  const busy = list.some((f) => ["adding", "waiting", "working"].includes(f.state));
  const done = list.filter((f) => f.state === "done");
  $("convert-all").disabled = !waiting.length;
  $("convert-all").hidden = !waiting.length && !busy;
  $("convert-all").textContent = waiting.length > 1 ? `Convert ${waiting.length} files` : busy && !waiting.length ? "Converting" : "Convert";
  const going = list.filter((f) => ["waiting", "working"].includes(f.state)).length;
  const failed = list.filter((f) => f.state === "failed").length;
  $("tally").textContent = list.length < 2 || !(going || done.length || failed) ? ""
    : `${done.length} of ${list.length} ready${failed ? `, ${failed} could not be converted` : ""}`;
  $("save-all").hidden = done.length < 2;
  if (focus) document.querySelector(`[data-focus="${CSS.escape(focus)}"]`)?.focus();
}

function openFormats(file) {
  choosing = file;
  $("search").value = "";
  drawFormats();
  $("formats").showModal();
  $("search").focus();
}

function drawFormats() {
  const query = $("search").value.trim().toLowerCase();
  const sections = [];
  for (const [group, list] of Object.entries(choosing.groups)) {
    const match = list.filter((t) => !query || `${t} ${names[t]} ${group}`.toLowerCase().includes(query));
    if (!match.length) continue;
    sections.push(make("section", { className: "group" }, make("h3", { textContent: group }),
      make("div", { className: "options" }, ...match.map((t) => make("button", {
        type: "button", onclick: () => { $("formats").close(); pick(choosing, t); },
      }, make("span", { textContent: t.toUpperCase() }), make("small", { textContent: names[t] }))))));
  }
  $("groups").replaceChildren(...(sections.length ? sections
    : [make("p", { className: "note", textContent: `${choosing.format.toUpperCase()} files can't be converted to that. Try another format.` })]));
}

$("search").addEventListener("input", drawFormats);
$("search").addEventListener("keydown", (event) => {
  if (event.key === "Enter") $("groups").querySelector("button")?.click();
});
for (const button of document.querySelectorAll("[data-close]")) button.onclick = () => button.closest("dialog").close();
for (const dialog of document.querySelectorAll("dialog")) {
  dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
}
$("browse").onclick = () => $("picker").click();
$("picker").onchange = () => { add($("picker").files); $("picker").value = ""; };
$("settings-open").onclick = () => $("settings").showModal();
$("clear").onclick = () => { complain(); [...files.values()].forEach(remove); };
$("all").onchange = () => {
  const wanted = $("all").value; // drawing the list resets it
  if (!wanted) return;
  for (const f of files.values()) if (f.groups && !["waiting", "working"].includes(f.state)) choose(f, wanted);
  draw();
};
$("convert-all").onclick = () => { for (const f of [...files.values()]) if (f.target && (f.state === "ready" || f.state === "failed")) start(f); };
$("save-all").onclick = () => save("/api/bundle");

let depth = 0;
const carriesFiles = (event) => [...(event.dataTransfer?.types || [])].includes("Files");
addEventListener("dragenter", (event) => { if (carriesFiles(event)) { event.preventDefault(); depth += 1; $("veil").hidden = false; } });
addEventListener("dragover", (event) => { if (carriesFiles(event)) event.preventDefault(); });
addEventListener("dragleave", () => { depth = Math.max(0, depth - 1); if (!depth) $("veil").hidden = true; });
addEventListener("drop", (event) => {
  event.preventDefault();
  depth = 0;
  $("veil").hidden = true;
  if (event.dataTransfer.items.length) dropped(event.dataTransfer);
});

api("/api/info").then((info) => {
  names = info.names;
  const languages = new Intl.DisplayNames(["en"], { type: "language" });
  const tongue = (code) => { try { return languages.of(code); } catch { return code; } };
  $("language").replaceChildren(...info.languages.map((c) => make("option", { value: c, textContent: tongue(c) })));
  if (info.languages.includes("eng")) $("language").value = "eng";
  $("language-field").hidden = !info.languages.length;
  const missing = Object.entries(info.engines).filter(([, there]) => !there).map(([name]) => name);
  if (missing.length) complain(`Some formats are unavailable because these are not installed: ${missing.join(", ")}. Run setup.ps1 to add them.`);
  draw();
}).catch((error) => complain(error.message));
setInterval(() => api("/api/ping").catch(() => {}), 30000);
addEventListener("pagehide", () => fetch("/api/goodbye", { method: "POST", headers: OURS, keepalive: true }).catch(() => {}));
