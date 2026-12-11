// Vault-wide task dashboard for the Task Dashboard note.
// In the note:  await dv.view("Templates/Views/hub-charts", { hub: "open-tasks" })
// Reads every Tasks-plugin checkbox Dataview indexes outside the noise paths (.trash, .claude,
// Templates, Media/Chats, Local, Wiki): ✅ dates give what was finished, 📅/⏳/🛫 dates what is
// scheduled, ➕ the created date, and ⏫🔼🔽 the priority. Areas come from the note's folder.

const { DateTime, fmt, open } = H;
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

const tasks = dv.pages('-"Templates" and -"Wiki" and -"Local" and -"Media/Chats"')
  .where(p => !SKIP.some(s => p.file.path.startsWith(s)))
  .flatMap(p => (p.file.tasks.array ? p.file.tasks.array() : [...p.file.tasks]))
  .array()
  .map(t => ({
    path: t.path,
    name: t.path.split("/").pop().replace(/\.md$/, ""),
    area: areaOf(t.path),
    open: !t.checked && t.status !== "-",
    cancelled: t.status === "-",
    inProgress: t.status === "/",
    recurring: /🔁/.test(t.text),
    priority: priorityOf(t.text),
    due: day(t.due),
    dated: !!(t.due || t.scheduled || t.start),
    created: day(t.created),
    when: day(t.completion),
    done: !!t.completed,
  }));

if (!tasks.length) {
  dv.paragraph("No tasks found.");
  return;
}

const openTasks = tasks.filter(t => t.open);
const work = openTasks.filter(t => !t.recurring);
const overdue = work.filter(t => t.due && t.due < today);
const undated = work.filter(t => !t.dated && t.priority === "none");
const stale = work.filter(t => t.created && today.diff(t.created, "days").days > 30);
const weekStart = today.startOf("week");
const done = tasks.filter(t => t.done && t.when);
const doneThisWeek = done.filter(t => t.when >= weekStart);

const AREA_NAMES = [...AREAS.map(a => a[1]), "Other"];
const slotOf = a => (AREA_NAMES.indexOf(a) % 5) + 1;
const firstIn = list => list[0]?.path;
const perFile = list => [...list.reduce((m, t) => m.set(t.path, (m.get(t.path) ?? 0) + 1), new Map())].sort((a, b) => b[1] - a[1]);

const ctx = H.dashboard({ defaults: { range: "12" } });
const { state } = ctx;
const rangeStart = () => today.startOf("week").minus({ weeks: Number(state.range) - 1 });

ctx.tiles(null, [
  { value: work.length, label: "Open tasks", sub: `${openTasks.length - work.length} recurring habits not counted` },
  { value: work.filter(t => t.inProgress).length, label: "In progress", tone: "2" },
  { value: overdue.length, label: "Overdue", sub: overdue.length ? "click to open the oldest" : "none overdue", tone: overdue.length ? "warn" : "live",
    onClick: overdue.length ? e => open(firstIn(overdue.sort((a, b) => a.due - b.due)), e) : null },
  { value: undated.length, label: "No date or priority", sub: fmt.pct(undated.length, work.length) + " of open tasks", tone: "idle" },
  { value: stale.length, label: "Open over 30 days", sub: "needs a ➕ created date", tone: stale.length ? "warn" : "live" },
  { value: doneThisWeek.length, label: "Done this week", tone: "live" },
]);

ctx.controls([{ label: "Range", key: "range", options: [["8", "8 weeks"], ["12", "12 weeks"], ["26", "26 weeks"]] }]);

// ---------- done per week ----------
const SERIES = AREA_NAMES.slice(0, 4).map((a, i) => ({ key: a, label: a, slot: i + 1 })).concat([{ key: "Other", label: "Other", slot: 5 }]);
const seriesKey = a => (SERIES.some(s => s.key === a) ? a : "Other");
ctx.chart(null, card => {
  H.head(card, "Tasks done per week", "Checkboxes by their ✅ date, split by where they live.");
  const buckets = H.bucket(done, t => t.when, "week", rangeStart(), today,
    () => ({ values: Object.fromEntries(SERIES.map(s => [s.key, 0])) }),
    (b, t) => { b.items.push(t); b.values[seriesKey(t.area)] += 1; })
    .map(b => ({ ...b, label: b.start.toFormat("d LLL"), title: H.periodLabel(b.start, "week") }));
  H.bars(ctx, card, { buckets, series: SERIES, format: fmt.int, height: 190 });
}, { wide: true });

const grid = ctx.grid();

// ---------- open by area ----------
ctx.chart(grid, card => {
  H.head(card, "Open tasks by area", "Not done, not cancelled, habits left out. Click to open the note with the most.");
  const rows = AREA_NAMES.map(a => {
    const list = work.filter(t => t.area === a);
    const top = perFile(list)[0];
    return {
      label: a, value: list.length, name: "Open tasks", slot: slotOf(a),
      tip: [{ label: "No date or priority", value: list.filter(t => !t.dated && t.priority === "none").length },
        { label: "Overdue", value: list.filter(t => t.due && t.due < today).length }],
      onClick: top ? e => open(top[0], e) : null,
    };
  });
  H.ranked(ctx, card, { rows, limit: 0 });
});

// ---------- notes holding the most ----------
ctx.chart(grid, card => {
  H.head(card, "Notes holding the most open tasks", "Top 8. Click to open the note.");
  const rows = perFile(work).map(([path, n]) => ({
    label: path.split("/").pop().replace(/\.md$/, ""), title: path, value: n, name: "Open tasks",
    slot: slotOf(areaOf(path)), onClick: e => open(path, e),
  }));
  H.ranked(ctx, card, { rows, limit: 8 });
});

// ---------- backlog nobody sees ----------
ctx.chart(grid, card => {
  H.head(card, "No date or priority, by area", "Give a task a 📅 or a priority and it moves up into the dashboard lists.");
  const rows = AREA_NAMES.map(a => ({
    label: a, value: undated.filter(t => t.area === a).length, name: "Undated tasks", slot: slotOf(a),
    onClick: e => { const top = perFile(undated.filter(t => t.area === a))[0]; if (top) open(top[0], e); },
  }));
  H.ranked(ctx, card, { rows, limit: 0 });
});

// ---------- priority mix ----------
ctx.chart(grid, card => {
  H.head(card, "Open tasks by priority", "High ⏫, medium 🔼, low 🔽, and none.");
  const rows = [["high", "High ⏫", 3], ["medium", "Medium 🔼", 4], ["low", "Low 🔽", 2], ["none", "None", 5]]
    .map(([k, label, slot]) => ({ label, value: work.filter(t => t.priority === k).length, name: "Open tasks", slot }));
  H.ranked(ctx, card, { rows, limit: 0, sort: false });
});

ctx.start();
