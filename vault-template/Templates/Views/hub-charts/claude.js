// Claude usage dashboard for the Claude Session Hub.
// In the hub:  await dv.view("Templates/Views/hub-charts", { hub: "claude", folder: "Media/Chats" })
// Reads the frontmatter scripts/sync_claude_sessions.py writes on the session notes under `folder`
// (conversations and Background/ subagents): claude session, claude session kind, claude title,
// claude project, claude last activity, claude tokens total/input/output/cache write/cache read,
// claude cost estimate usd, claude tool calls/errors/rejections. Also reads
// `<folder>/.claude-tool-stats.json`, the importer's per-session tool counts.

const { DateTime, num, toDate, fmt, open } = H;
const folder = input?.folder ?? "Media/Chats";
const now = () => DateTime.now();
// Iconize shortcodes (:TwRobot:) only render in Markdown Iconize processes, so drop them from chart text.
const plain = text => String(text ?? "").replace(/:[A-Z][a-z][A-Za-z0-9]*:\s*/g, "").trim();

const sessions = dv.pages(`"${folder}"`)
  .where(p => p["claude session"] && p["claude last activity"])
  .array()
  .map(p => {
    const when = toDate(p["claude last activity"]);
    return {
      path: p.file.path,
      title: plain(p["claude title"] ?? p.file.name) || p.file.name,
      subagent: String(p["claude session kind"] ?? "") === "subagent",
      // Worktree sessions count toward their repo.
      project: plain(p["claude project"]).replace(/\/\.claude\/worktrees\/[^/]+$/, "") || "(none)",
      when,
      fresh: num(p["claude tokens input"]) + num(p["claude tokens output"]),
      cacheWrite: num(p["claude tokens cache write"]),
      cacheRead: num(p["claude tokens cache read"]),
      tokens: num(p["claude tokens total"]),
      cost: num(p["claude cost estimate usd"]),
      tools: num(p["claude tool calls"]),
      errors: num(p["claude tool errors"]),
      rejections: num(p["claude tool rejections"]),
    };
  })
  .filter(s => s.when);
if (!sessions.length) {
  dv.paragraph(`No Claude session notes with activity under \`${folder}\` yet.`);
  return;
}

// Per-session tool counts from the importer's stats file (a dotfile, so read it through the adapter).
let toolStats = null;
try {
  toolStats = JSON.parse(await dv.app.vault.adapter.read(`${folder}/.claude-tool-stats.json`));
} catch { /* missing on this machine: the tool-mix chart says so */ }

const ctx = H.dashboard({ key: `claude:${folder}`, defaults: { range: "30", metric: "cost" } });
const { state } = ctx;

const METRICS = {
  cost: { label: "Est. cost", format: fmt.money, series: [{ key: "cost", label: "Est. cost", slot: 1 }], of: s => s.cost },
  tokens: {
    label: "Tokens", format: fmt.compact, of: s => s.tokens,
    series: [
      { key: "cacheRead", label: "Cache read", slot: 1 },
      { key: "cacheWrite", label: "Cache write", slot: 2 },
      { key: "fresh", label: "Input + output", slot: 3 },
    ],
  },
  sessions: {
    label: "Sessions", format: fmt.int, of: () => 1,
    series: [{ key: "conversations", label: "Conversations", slot: 1 }, { key: "subagents", label: "Subagents", slot: 2 }],
  },
  tools: { label: "Tool calls", format: fmt.compact, series: [{ key: "tools", label: "Tool calls", slot: 1 }], of: s => s.tools },
};
const unit = () => (state.range === "all" ? "week" : "day");
const rangeStart = () => state.range === "all"
  ? sessions.reduce((m, s) => (s.when < m ? s.when : m), now()).startOf("week")
  : now().startOf("day").minus({ days: Number(state.range) - 1 });
const rangeText = () => (state.range === "all" ? "All time" : `Last ${state.range} days`);

// ---------- live header and tiles ----------
const lastActive = sessions.reduce((m, s) => (s.when > m.when ? s : m));
ctx.live(null, box => {
  const active = sessions.filter(s => !s.subagent && now().diff(s.when, "minutes").minutes <= 15);
  ctx.header(box, `Last session activity ${fmt.ago(lastActive.when)} · ${sessions.length} sessions under ${folder} · refreshes on every sync`, active.length > 0);
  const span = days => {
    const list = sessions.filter(s => s.when >= now().startOf("day").minus({ days: days - 1 }));
    const sum = k => list.reduce((a, s) => a + s[k], 0);
    return { cost: sum("cost"), tokens: sum("tokens"), cacheRead: sum("cacheRead"), tools: sum("tools"),
      errors: sum("errors"), rejections: sum("rejections"), conversations: list.filter(s => !s.subagent).length };
  };
  const m = span(30);
  ctx.tiles(box, [
    {
      value: active.length, label: "Active now", tone: active.length ? "live" : "idle",
      sub: active.length ? active.slice(0, 2).map(s => s.title).join(" · ") : "no activity in the last 15 min",
      onClick: active.length ? e => open(active[0].path, e) : null,
    },
    ...[[1, "Today"], [7, "Last 7 days"], [30, "Last 30 days"]].map(([days, label]) => {
      const s = span(days);
      return { value: fmt.money(s.cost), label: `${label} · est. cost`, sub: `${s.conversations} conversations · ${fmt.compact(s.tokens)} tokens` };
    }),
    { value: fmt.pct(m.errors, m.tools), label: "Tool error rate · 30 days", tone: "2",
      sub: `${m.errors.toLocaleString()} of ${m.tools.toLocaleString()} calls · ${m.rejections} rejected` },
    { value: fmt.pct(m.cacheRead, m.tokens), label: "Cache reads · 30 days", tone: "3", sub: `${fmt.compact(m.cacheRead)} of ${fmt.compact(m.tokens)} tokens` },
  ]);
});

ctx.controls([
  { label: "Range", key: "range", options: [["30", "30 days"], ["90", "90 days"], ["all", "All time"]] },
  { label: "Measure", key: "metric", options: [["cost", "Est. cost"], ["tokens", "Tokens"], ["sessions", "Sessions"], ["tools", "Tool calls"]] },
]);

// ---------- usage over time ----------
ctx.chart(null, card => {
  const metric = METRICS[state.metric];
  H.head(card, `${metric.label} per ${unit()}`, state.metric === "cost"
    ? "Claude Code's running estimate on conversation notes, not a bill. Sessions count on their last-activity day."
    : "Conversations and subagents, on their last-activity day. Click a bar to open its busiest conversation.");
  const buckets = H.bucket(sessions, s => s.when, unit(), rangeStart(), now(),
    () => ({ values: { cost: 0, cacheRead: 0, cacheWrite: 0, fresh: 0, tools: 0, conversations: 0, subagents: 0 }, errors: 0 }),
    (b, s) => {
      b.items.push(s);
      for (const k of ["cost", "cacheRead", "cacheWrite", "fresh", "tools"]) b.values[k] += s[k];
      b.values[s.subagent ? "subagents" : "conversations"] += 1;
      b.errors += s.errors;
    }).map(b => ({ ...b, label: H.tickLabel(b.start, unit()), title: H.periodLabel(b.start, unit()) }));
  H.bars(ctx, card, {
    buckets, series: metric.series, format: metric.format, height: 220,
    tip: b => [{ cls: "hc-tip-muted", label: `${b.values.conversations} conversations · ${b.values.subagents} subagents · ${b.values.tools.toLocaleString()} tool calls` }],
    onClick: b => {
      const top = b.items.filter(s => !s.subagent).sort((p, q) => metric.of(q) - metric.of(p))[0];
      return top ? e => open(top.path, e) : null;
    },
  });
  H.table(card, [unit() === "day" ? "Day" : "Week", ...metric.series.map(x => x.label)],
    buckets.slice().reverse().filter(b => metric.series.some(x => b.values[x.key]))
      .map(b => [b.start.toISODate(), ...metric.series.map(x => metric.format(b.values[x.key]))]));
}, { wide: true });

const grid1 = ctx.grid();
// ---------- activity calendar ----------
ctx.chart(grid1, card => {
  H.head(card, "Activity calendar", "Conversations per day, last 26 weeks. Click a day to open its busiest session.");
  const perDay = new Map();
  for (const s of sessions) {
    if (s.subagent) continue;
    const key = s.when.toISODate();
    const d = perDay.get(key) ?? { n: 0, cost: 0, tools: 0, top: null };
    d.n += 1; d.cost += s.cost; d.tools += s.tools;
    if (!d.top || s.tools > d.top.tools) d.top = s;
    perDay.set(key, d);
  }
  const peak = Math.max(1, ...[...perDay.values()].map(d => d.n));
  const cells = new Map();
  const end = now().startOf("day");
  for (let d = end.startOf("week").minus({ weeks: 25 }); d <= end; d = d.plus({ days: 1 })) {
    const info = perDay.get(d.toISODate());
    cells.set(d.toISODate(), {
      level: H.level(info?.n ?? 0, peak),
      tip: [{ label: "Conversations", value: info?.n ?? 0 },
        info ? { label: "Est. cost", value: fmt.money(info.cost) } : null,
        info ? { label: "Tool calls", value: info.tools.toLocaleString() } : null],
      onClick: info?.top ? e => open(info.top.path, e) : null,
    });
  }
  H.heatmap(ctx, card, { cells, low: "Fewer", high: `More (peak ${peak}/day)` });
});

// ---------- by project ----------
ctx.chart(grid1, card => {
  const metric = METRICS[state.metric];
  H.head(card, `${metric.label} by project`, `${rangeText()}; top 8, the rest grouped as Other.`);
  const totals = new Map();
  for (const s of sessions.filter(s => s.when >= rangeStart())) totals.set(s.project, (totals.get(s.project) ?? 0) + metric.of(s));
  H.ranked(ctx, card, {
    rows: [...totals].map(([name, value]) => ({ label: name.replace(/^Repos\//, ""), title: name, value, name: metric.label })),
    format: metric.format,
  });
});

const grid2 = ctx.grid();
// ---------- cache efficiency ----------
ctx.chart(grid2, card => {
  H.head(card, "Cache-read share of tokens", "Per week. Higher means more of each turn came from the prompt cache instead of fresh input.");
  const weeks = H.bucket(sessions, s => s.when, "week", rangeStart(), now(), () => ({ read: 0, total: 0 }),
    (b, s) => { b.items.push(s); b.read += s.cacheRead; b.total += s.tokens; });
  const points = weeks.filter(w => w.total > 0).map(w => ({
    label: w.start.toFormat("d LLL"), title: H.periodLabel(w.start, "week"), name: "Cache-read share", value: w.read / w.total,
    tip: [{ cls: "hc-tip-muted", label: `${fmt.compact(w.read)} of ${fmt.compact(w.total)} tokens · ${w.items.length} sessions` }],
  }));
  const lo = points.length ? Math.max(0, Math.floor(Math.min(...points.map(p => p.value)) * 10) / 10) : 0;
  H.line(ctx, card, { points, format: fmt.share, lo, hi: 1 });
});

// ---------- tool mix ----------
const GROUPS = [
  { key: "bash", label: "Shell", slot: 1 },
  { key: "files", label: "Files and search", slot: 2 },
  { key: "mcp", label: "MCP servers", slot: 3 },
  { key: "other", label: "Other built-in", slot: 4 },
];
const FILE_TOOLS = new Set(["Read", "Edit", "Write", "MultiEdit", "Grep", "Glob", "NotebookEdit", "LS"]);
const groupOf = name =>
  name.startsWith("mcp__") ? "mcp" : name === "Bash" || name === "bash" ? "bash" : FILE_TOOLS.has(name) ? "files" : "other";
ctx.chart(grid2, card => {
  H.head(card, "Tool calls by kind", "Per week, by session start date; includes sessions whose logs Claude Code has deleted.");
  if (!toolStats) {
    H.empty(card, `No ${folder}/.claude-tool-stats.json on this machine yet; the importer writes it on its next --write run.`);
    return;
  }
  const entries = Object.entries(toolStats)
    .map(([name, entry]) => ({ date: name.match(/(?:^|\/)(\d{4}-\d{2}-\d{2})/)?.[1], tools: entry.tools ?? {} }))
    .filter(e => e.date);
  const weeks = H.bucket(entries, e => DateTime.fromISO(e.date), "week", rangeStart(), now(),
    () => ({ values: { bash: 0, files: 0, mcp: 0, other: 0 }, errors: 0, rejected: 0 }),
    (b, e) => {
      for (const [tool, [calls, errors, rejected]] of Object.entries(e.tools)) {
        b.values[groupOf(tool)] += num(calls); b.errors += num(errors); b.rejected += num(rejected);
      }
    }).map(b => ({ ...b, label: b.start.toFormat("d LLL"), title: H.periodLabel(b.start, "week") }));
  H.bars(ctx, card, {
    buckets: weeks, series: GROUPS, format: fmt.compact, height: 180,
    tip: b => {
      const total = GROUPS.reduce((a, g) => a + b.values[g.key], 0);
      return [{ cls: "hc-tip-muted", label: `${b.errors} errors (${fmt.pct(b.errors, total)}) · ${b.rejected} rejected` }];
    },
  });
  H.table(card, ["Week", ...GROUPS.map(g => g.label), "Errors"],
    weeks.slice().reverse().filter(b => GROUPS.some(g => b.values[g.key]))
      .map(b => [b.start.toISODate(), ...GROUPS.map(g => b.values[g.key].toLocaleString()), b.errors]));
});

ctx.start();
