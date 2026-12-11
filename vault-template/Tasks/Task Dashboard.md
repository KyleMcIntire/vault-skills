---
title: Task Dashboard
type: Hub
tags:
  - Hub
  - Task
aliases:
  - Open Tasks
banner: "Media/Banners/task-hub.gif"
banner-height: 200
banner-y: 50
---

# Task Dashboard

[[Home]] · [[Tasks/Task Hub|Task Hub]] · [[Projects/Project Hub|Project Hub]]

> [!abstract] Every open `- [ ]` task in one place
> Live Tasks queries over the whole vault. Each query leaves out `.trash/`, `.claude/`, `Templates/`, `Media/Chats/` (imported transcripts), `Local/` and `Wiki/` (reference notes use plain bullets), so only real tasks show. Status marks: `[ ]` to do, `[/]` in progress, `[x]` done, `[-]` cancelled. Priority: `⏫` high, `🔼` medium, `🔽` low. Recurring habits (`🔁`) stay out of the work lists and have their own section. Capture a new task with [[Templates/Task Capture|the Task Capture template]]; colour tasks by status and priority with the `task-styling` CSS snippet.

## Charts

> [!example]- Charts
> Open tasks by area, notes holding the most, tasks done per week, and the undated backlog. Hover for numbers; click a bar to open the note behind it. Needs Dataview with JavaScript queries enabled.
>
> ```dataviewjs
> await dv.view("Templates/Views/hub-charts", { hub: "open-tasks" })
> ```

## Filter tasks

Pick an area, status, priority or a single note, or search by text. Your choices are remembered on this device. Click a task's mark to tick it off (or reopen it) in its note; click the text to open the note.

```dataviewjs
await dv.view("Templates/Views/hub-charts", { hub: "task-filter" })
```

## In progress

```tasks
status.type is IN_PROGRESS
path does not include .trash
path does not include .claude/
path does not include Templates/
path does not include Media/Chats
path does not include Local/
path does not include Wiki/
group by folder
sort by priority
sort by due
```

## Overdue and due this week

Overdue tasks sort first, then the next 7 days.

```tasks
not done
due before in 7 days
is not recurring
path does not include .trash
path does not include .claude/
path does not include Templates/
path does not include Media/Chats
path does not include Local/
path does not include Wiki/
group by due
sort by priority
```

## High and medium priority

```tasks
not done
priority is above none
is not recurring
path does not include .trash
path does not include .claude/
path does not include Templates/
path does not include Media/Chats
path does not include Local/
path does not include Wiki/
group by filename
sort by priority
sort by due
```

## No date, no priority

The backlog that nothing surfaces. Give a task a date or a priority and it moves up into the lists above.

```tasks
not done
no due date
no scheduled date
no start date
priority is none
is not recurring
path does not include .trash
path does not include .claude/
path does not include Templates/
path does not include Media/Chats
path does not include Local/
path does not include Wiki/
group by function task.file.root + "/" + task.file.folder.split("/").slice(0, 2).join("/")
sort by path
short mode
```

## Recurring habits

```tasks
not done
is recurring
path does not include .trash
path does not include .claude/
path does not include Templates/
group by filename
sort by due
short mode
```

## Open over 30 days

Tasks created more than 30 days ago and still open. Cancel them, reschedule them, or finish them. Only tasks with a ➕ created date show here (the Tasks plugin can add one to new tasks).

```tasks
not done
created before 30 days ago
is not recurring
path does not include .trash
path does not include .claude/
path does not include Templates/
path does not include Media/Chats
path does not include Local/
path does not include Wiki/
group by filename
sort by created
short mode
```

## Recently completed

```tasks
done
done after 7 days ago
path does not include .trash
path does not include .claude/
path does not include Templates/
path does not include Media/Chats
sort by done reverse
limit 25
short mode
```
