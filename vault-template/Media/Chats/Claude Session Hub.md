---
title: Claude Session Hub
type: Hub
tags:
  - Hub
aliases:
  - Claude Sessions
---

# Claude Session Hub

[[Home]]

> [!abstract] Conversation archive
> Your Claude Code sessions, one note each, copied into `Media/Chats/` by `scripts/sync_claude_sessions.py`. Each reply that used tools opens with a collapsed **Tool activity** callout; subagents get their own notes in `Media/Chats/Background/`, linked to their parent. Names of people with notes in `People/` link to those notes. Add your own thoughts under **My notes** in any session: the importer only rewrites the area between its `claude-transcript` markers, and leaves a transcript you edited by hand alone.

> [!info]- How to run the importer
> Preview first, then write. Run from the repository's `scripts/` folder:
>
> ```sh
> python3 sync_claude_sessions.py --vault <vault>
> python3 sync_claude_sessions.py --vault <vault> --write
> ```
>
> It reads `~/.claude/projects/` (or `--claude-home`). `--vault-only` keeps sessions from other folders out, `--jira-keys ABC` links ticket IDs to task notes in `Tasks/`, and `--iconize` writes Iconize Twemoji shortcodes instead of emoji. The status line below and the **Tool usage** totals update on every write run; don't edit between their markers.

The sample session tagged `example` shows what an imported note looks like; delete it once your own sessions arrive.

<!-- claude-sync-status -->
> [!info] Last sync · not run yet
<!-- /claude-sync-status -->

## Usage dashboard

> [!example]- Charts
> Live charts from each session note's `claude *` properties and the importer's tool counts. Hover for numbers; click a day or bar to open its busiest conversation. **Range** and **Measure** are remembered on this device. Needs Dataview with JavaScript queries enabled.
>
> ```dataviewjs
> await dv.view("Templates/Views/hub-charts", { hub: "claude", folder: "Media/Chats" })
> ```

## Recent activity

![[Media/Chats/Claude Sessions.base#Recent activity]]

## By project

![[Media/Chats/Claude Sessions.base#By project]]

## Tool usage

All-time tool calls across every conversation, subagent and scheduled run, refreshed on each write run. MCP calls are grouped by server. Sessions whose logs Claude Code has since deleted keep their counts (in `Media/Chats/.claude-tool-stats.json`). **Errors** leave out calls you rejected.

<!-- claude-tool-stats -->
> [!abstract] 📊 All time · 1 conversation · 0 subagents · 0 scheduled runs
> **2 tool calls** · ⚠️ 0 errors · ⛔ 0 rejected by you · 🔌 0 MCP calls to 0 servers · 📘 0 skill loads

> [!example]+ 🔌 MCP servers
> No MCP calls yet.

> [!multi-column]
>
> > [!example]+ 🛠️ Built-in tools
> > | Tool | Calls | Errors | Rejected |
> > | --- | --- | --- | --- |
> > | `Edit` | 1 | 0 | 0 |
> > | `Read` | 1 | 0 | 0 |
>
> > [!example]+ 📘 Skills
> > No skills loaded yet.
<!-- /claude-tool-stats -->

## All sessions

![[Media/Chats/Claude Sessions.base#All sessions]]

[[Media/Chats/Claude Sessions.base|Open the full session Base]]

## Linked files

<!-- orphan-links -->
> [!note]- All sessions (1)
>
> **Media/Chats**
> - [[Media/Chats/2026-10-14 Claude 0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d|2026-10-14 Claude 0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d]]
<!-- /orphan-links -->
