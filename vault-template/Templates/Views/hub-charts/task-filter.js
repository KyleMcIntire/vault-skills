// Interactive task filter for the Task Dashboard.
// In the note:  await dv.view("Templates/Views/hub-charts", { hub: "task-filter" })
// Filters the same checkboxes as open-tasks.js by area, note (a daily note, task note or project),
// status, priority and a text search. The choices are remembered per note on this device.
// Iconize shortcodes don't render inside this list, so they are dropped from the shown text.
// Clicking a task's mark ticks or reopens it by editing that one line in its note (Tasks style).

const { DateTime, open } = H;
const app = dv.app;
const today = DateTime.now().startOf("day");

// Folders left out (reference notes, templates, scratch, imported transcripts), and the areas the
// charts split by: first matching folder prefix wins, anything else is "Other". Edit both to match
// your folders (folders.* in .vault-skills.yaml), and keep the dv.pages() source below in step.
const SKIP = [".trash/", ".claude/", "Templates/", "Media/Chats/", "Local/", "Wiki/", "node_modules/"];
const AREAS = [
  ["Daily Notes/", "Daily notes"], ["Tasks/", "Task notes"], ["Meetings/", "Meetings"],
  ["Projects/", "Projects"], ["People/", "People"],
];
const areaOf = path => AREAS.find(([p]) => path.startsWith(p))?.[1] ?? "Other";
const priorityOf = text => (/⏫|🔺/.test(text) ? "high" : /🔼/.test(text) ? "medium" : /🔽|⏬/.test(text) ? "low" : "none");
const day = v => (v ? H.toDate(v)?.startOf("day") ?? null : null);
const clean = text => text
  .replace(/\[\[(?:[^\]|]*\|)?([^\]]*)\]\]/g, "$1")
  .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
  .replace(/:[A-Za-z][A-Za-z0-9]*:\s*/g, "")
  .replace(/\s+/g, " ").trim();

const all = dv.pages('-"Templates" and -"Wiki" and -"Local" and -"Media/Chats"')
  .where(p => !SKIP.some(s => p.file.path.startsWith(s)))
  .flatMap(p => (p.file.tasks.array ? p.file.tasks.array() : [...p.file.tasks]))
  .array()
  .map(t => ({
    path: t.path,
    note: t.path.split("/").pop().replace(/\.md$/, ""),
    area: areaOf(t.path),
    status: t.status === "-" ? "cancelled" : t.checked ? "done" : t.status === "/" ? "progress" : "todo",
    recurring: /🔁/.test(t.text),
    priority: priorityOf(t.text),
    due: day(t.due),
    text: clean(t.text),
    raw: t.text,
    line: t.line,
    mark: t.status,
  }));
if (!all.length) {
  dv.paragraph("No tasks found.");
  return;
}

const STATUS = [["open", "Open (to do + in progress)"], ["todo", "To do"], ["progress", "In progress"], ["done", "Done"], ["cancelled", "Cancelled"], ["all", "Any status"]];
const PRIORITY = [["all", "Any priority"], ["high", "High ⏫"], ["medium", "Medium 🔼"], ["low", "Low 🔽"], ["none", "No priority"]];
const matchStatus = (t, s) => (s === "all" ? true : s === "open" ? t.status === "todo" || t.status === "progress" : t.status === s);

const ctx = H.dashboard({ defaults: { area: "all", note: "all", status: "open", priority: "all", search: "" } });
const { state } = ctx;
if (!AREAS.some(a => a[1] === state.area) && state.area !== "all") state.area = "all";

// ---------- filter bar (built once; the list below redraws) ----------
const bar = H.el(ctx.root, "div", "hc-controls");
const field = (label, build) => {
  const g = H.el(bar, "div", "hc-seg");
  H.el(g, "span", "hc-seg-label", label);
  return build(g);
};
const select = (parent, options, key, onChange) => {
  const s = H.el(parent, "select", "dropdown");
  const fill = opts => {
    s.empty();
    for (const [v, text] of opts) {
      const o = H.el(s, "option", null, text);
      o.value = v;
    }
    s.value = opts.some(o => o[0] === state[key]) ? state[key] : opts[0][0];
    state[key] = s.value;
  };
  fill(options);
  s.addEventListener("change", () => { state[key] = s.value; onChange?.(); ctx.save(); ctx.redraw(); });
  return { el: s, fill };
};

const noteOptions = () => {
  const base = all.filter(t => !t.recurring && (state.area === "all" || t.area === state.area) && matchStatus(t, state.status) && (state.priority === "all" || t.priority === state.priority));
  const counts = new Map();
  for (const t of base) counts.set(t.path, { note: t.note, n: (counts.get(t.path)?.n ?? 0) + 1 });
  const rows = [...counts].sort((a, b) => b[1].n - a[1].n || a[1].note.localeCompare(b[1].note))
    .map(([path, v]) => [path, `${v.note} (${v.n})`]);
  return [["all", `All notes (${base.length} tasks)`], ...rows];
};

let noteSel;
field("Area", g => select(g, [["all", "All areas"], ...AREAS.map(a => [a[1], a[1]]), ["Other", "Other"]], "area", () => { state.note = "all"; noteSel.fill(noteOptions()); }));
field("Status", g => select(g, STATUS, "status", () => noteSel.fill(noteOptions())));
field("Priority", g => select(g, PRIORITY, "priority", () => noteSel.fill(noteOptions())));
field("Note", g => { noteSel = select(g, noteOptions(), "note"); return noteSel; });
field("Search", g => {
  const i = H.el(g, "input");
  i.type = "search";
  i.placeholder = "text, ticket, tag…";
  i.value = state.search;
  let timer;
  i.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => { state.search = i.value; ctx.save(); ctx.redraw(); }, 200);
  });
});


// ---------- toggle a task in its note ----------
// Edits the one line (re-read first, and only if it still matches), the way the Tasks plugin does:
// `- [ ]`/`- [/]` becomes `- [x] … ✅ date`, and reopening removes the date.
const toggleTask = async t => {
  const file = app.vault.getAbstractFileByPath(t.path);
  if (!file) return false;
  let ok = false;
  await app.vault.process(file, data => {
    const nl = data.includes("\r\n") ? "\r\n" : "\n";
    const lines = data.split(nl);
    const m = /^(\s*(?:>\s*)*- \[)([ \/xX])(\] )(.*)$/.exec(lines[t.line] ?? "");
    if (!m) return data;
    const body = m[4];
    if (!body.includes(t.raw.slice(0, 40).replace(/\s*[✅❌📅⏳🛫➕].*$/, ""))) return data;
    const reopening = m[2] === "x" || m[2] === "X";
    let next;
    if (reopening) {
      next = body.replace(/\s*✅\s*\d{4}-\d{2}-\d{2}/, "");
      lines[t.line] = `${m[1]} ${m[3]}${next}`;
    } else {
      const id = /\s\^[\w-]+\s*$/.exec(body);
      const stamp = ` ✅ ${DateTime.now().toISODate()}`;
      next = id ? body.slice(0, id.index) + stamp + id[0] : body.replace(/\s+$/, "") + stamp;
      lines[t.line] = `${m[1]}x${m[3]}${next}`;
    }
    ok = true;
    return lines.join(nl);
  });
  return ok;
};

// ---------- list ----------
const MARK = { todo: "☐", progress: "◐", done: "☑", cancelled: "⊘" };
ctx.chart(null, card => {
  const needle = state.search.trim().toLowerCase();
  const rows = all.filter(t =>
    !t.recurring
    && (state.area === "all" || t.area === state.area)
    && (state.note === "all" || t.path === state.note)
    && matchStatus(t, state.status)
    && (state.priority === "all" || t.priority === state.priority)
    && (!needle || t.raw.toLowerCase().includes(needle) || t.note.toLowerCase().includes(needle)));
  H.head(card, `${rows.length} task${rows.length === 1 ? "" : "s"}`, "Overdue first, then by due date and priority. Click a task to open its note.");
  if (!rows.length) return H.empty(card, "No tasks match these filters.");
  const rank = { high: 0, medium: 1, low: 3, none: 2 };
  rows.sort((a, b) =>
    (a.due ? a.due.toMillis() : Infinity) - (b.due ? b.due.toMillis() : Infinity)
    || rank[a.priority] - rank[b.priority] || a.note.localeCompare(b.note) || a.line - b.line);
  const LIMIT = 150;
  const list = H.el(card, "div", "hc-tasklist");
  for (const t of rows.slice(0, LIMIT)) {
    const row = H.el(list, "div", `hc-taskrow hc-prio-${t.priority}`);
    const mark = H.el(row, "span", `hc-taskmark hc-task-${t.status}`, MARK[t.status]);
    if (t.status === "todo" || t.status === "progress" || t.status === "done") {
      mark.addClass("is-toggle");
      mark.setAttr("title", t.status === "done" ? "Click to reopen" : "Click to mark done");
      mark.addEventListener("click", async e => {
        e.stopPropagation();
        e.preventDefault();
        mark.setAttr("title", "Saving…");
        const ok = await toggleTask(t);
        if (!ok) { mark.setAttr("title", "The note changed; refresh the view"); mark.addClass("is-error"); return; }
        t.status = t.status === "done" ? "todo" : "done";
        mark.className = `hc-taskmark hc-task-${t.status} is-toggle`;
        mark.setText(MARK[t.status]);
        mark.setAttr("title", t.status === "done" ? "Click to reopen" : "Click to mark done");
      });
    }
    const body = H.el(row, "span", "hc-tasktext", t.text.replace(/\s*[📅⏳🛫✅❌➕]\s*\d{4}-\d{2}-\d{2}/g, "").replace(/[⏫🔼🔽🔺⏬]/g, "").trim() || "(empty)");
    const meta = H.el(row, "span", "hc-taskmeta");
    if (t.priority !== "none") meta.appendText({ high: "⏫ ", medium: "🔼 ", low: "🔽 " }[t.priority]);
    if (t.due) {
      const late = t.due < today && t.status !== "done" && t.status !== "cancelled";
      const chip = H.el(meta, "span", late ? "hc-late" : null, `📅 ${t.due.toISODate()} `);
      chip.setAttr("title", late ? "Overdue" : "Due date");
    }
    H.el(meta, "span", "hc-tasknote", t.note);
    row.classList.add("is-clickable");
    row.addEventListener("click", e => open(t.path, e));
  }
  if (rows.length > LIMIT) H.el(list, "div", "hc-card-note", `Showing the first ${LIMIT} of ${rows.length}. Narrow the filters to see the rest.`);
}, { wide: true });

ctx.start();
