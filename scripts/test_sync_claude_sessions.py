"""Regression checks for safe, repeatable Claude transcript imports."""
import hashlib
import json
import re
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest

import session_markdown
from session_markdown import (CAP_LINES, atomic_write, cap, compact, emojify, format_input, literal, markdown, people_index,
                              people_linker, redact, render_event, set_timezone, ticket_index, ticket_linker, transcript)
import sync_claude_sessions
from sync_claude_sessions import (STATS_BEGIN, STATS_END, STATS_NAME, SYNC_BEGIN, SYNC_END, EditedTranscriptError, app_sessions,
                                  hub_sync_status, main, note_tool_stats, plan_session, project_folder,
                                  project_label, read_session, render, runs_note, scheduled_run, tool_stats_block)

SID = "11111111-2222-3333-4444-555555555555"


def user(text, stamp="2026-10-07T15:00:00Z", **extra):
    return {"type": "user", "sessionId": SID, "timestamp": stamp, "message": {"role": "user", "content": text}, **extra}


def assistant(parts, mid="msg_1", stamp="2026-10-07T15:01:00Z", usage=None, **extra):
    message = {"id": mid, "role": "assistant", "content": parts}
    if usage:
        message["usage"] = usage
    return {"type": "assistant", "sessionId": SID, "timestamp": stamp, "message": message, **extra}


def write_session(path: Path, records: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(map(json.dumps, records)) + "\n")
    return path


class SyncTests(unittest.TestCase):
    def setUp(self):
        # Expected times below are in this zone; tests must not depend on the machine's.
        set_timezone("America/Chicago")
        self.addCleanup(set_timezone, None)

    def run_main(self, argv, iconize=True):
        argv = argv + ["--iconize"] if iconize else argv
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_new_notes_have_no_banner_unless_asked(self):
        with tempfile.TemporaryDirectory() as folder:
            note = Path(folder) / "session.md"
            self.assertNotIn("banner", render(note, "conversation", "2026-10-10", "first\n", {}, None))

    def test_session_banner_defaults_and_customization_survive_refresh(self):
        with tempfile.TemporaryDirectory() as folder:
            note = Path(folder) / "session.md"
            first = render(note, "conversation", "2026-10-10", "first\n", {}, None, "Media/Banners/session.gif")
            self.assertIn('banner: "Media/Banners/session.gif"\n', first)
            self.assertIn("banner-height: 200\nbanner-y: 50\n", first)
            customized = first.replace('banner: "Media/Banners/session.gif"', "banner: custom.gif")
            customized = customized.replace("banner-height: 200", "banner-height: 180") + "My annotation\n"
            note.write_bytes(customized.encode("utf-8"))
            refreshed = render(note, "conversation", "2026-10-10", "second\n", {}, None)
            self.assertIn("banner: custom.gif\nbanner-height: 180\n", refreshed)
            self.assertEqual(refreshed.count("\nbanner:"), 1)
            self.assertTrue(refreshed.endswith("My annotation\n"))
            self.assertIn("second\n<!-- /claude-transcript -->", refreshed)

    def test_messages_exclude_injected_context_and_merge_response_blocks(self):
        with tempfile.TemporaryDirectory() as folder:
            path = write_session(Path(folder) / f"{SID}.jsonl", [
                user("<system-reminder>ignore</system-reminder>"),
                user("Base directory for this skill: /x/skills/end-of-day\n\nbody", isMeta=True),
                user("<command-name>/model</command-name>\n<command-message>model</command-message>\n<command-args>opus</command-args>"),
                user("<local-command-stdout>Set model</local-command-stdout>"),
                user("<copilot-context>\nNotes:\n- A.md\n</copilot-context>\n\n<user-message>\nHello\n</user-message>"),
                assistant([{"type": "thinking", "thinking": "private"}]),
                assistant([{"type": "text", "text": "First"}]),
                assistant([{"type": "text", "text": "Second"}]),
                user([{"type": "text", "text": "[Request interrupted by user]"}]),
            ])
            meta, messages, events = read_session(path)
        self.assertEqual([(role, text) for role, _, text in messages],
                         [("user", "/model opus"), ("user", "Hello"), ("assistant", "First\n\nSecond")])
        self.assertEqual([event["title"].split(" ·")[0] for event in events],
                         [":TwBlueBook: Skill loaded", ":TwKeyboard: Command output", ":TwPaperclip: Editor context attached", ":TwStopButton: Interrupted by you"])
        self.assertEqual(meta["_message_counts"]["claude messages total"], 3)

    def test_tool_calls_pair_with_results_rejections_and_subagents(self):
        with tempfile.TemporaryDirectory() as folder:
            path = write_session(Path(folder) / f"{SID}.jsonl", [
                user("go"),
                assistant([{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}},
                           {"type": "tool_use", "id": "t2", "name": "Edit", "input": {"file_path": "/v/A.md"}},
                           {"type": "tool_use", "id": "t3", "name": "Agent", "input": {"description": "Look"}}]),
                user([{"type": "tool_result", "tool_use_id": "t1", "content": "a\nb", "is_error": False}]),
                user([{"type": "tool_result", "tool_use_id": "t2", "content": "no", "is_error": True}], toolDenialKind="user-rejected"),
                user([{"type": "tool_result", "tool_use_id": "t3", "content": [{"type": "text", "text": "launched"}]}],
                     toolUseResult={"agentId": "abc123"}),
            ])
            meta, _, events = read_session(path)
        self.assertEqual(meta["_tool_counts"], {"claude tool calls": 3, "claude tool errors": 0, "claude tool rejections": 1})
        self.assertIn("> **Result**\n>\n> ```text\n> a\n> b\n> ```", render_event(events[0]))
        self.assertTrue(render_event(events[1]).startswith("> [!failure]- :TwWrench: Edit · A.md"))
        self.assertIn("rejected by you", render_event(events[1]))
        self.assertIn("Subagent transcript: [[link]]", render_event(events[2], {"abc123": "[[link]]"}))

    def test_protected_files_never_copy_results_or_content(self):
        event = {"type": "tool", "time": "", "name": "Write", "result": "API_KEY=abc",
                 "input": {"file_path": "/v/.obsidian/plugins/obsidian-local-rest-api/data.json", "content": "secret-value"}}
        rendered = render_event(event)
        self.assertNotIn("secret-value", rendered)
        self.assertNotIn("API_KEY", rendered)
        self.assertIn("omitted because the call references a protected file", rendered)
        shell = render_event({"type": "shell", "time": "", "input": "cat .env", "result": "TOKEN=x"})
        self.assertNotIn("TOKEN=x", shell)

    def test_long_output_is_capped(self):
        capped = cap("\n".join(f"line {n}" for n in range(100)))
        self.assertEqual(len(capped.split("\n")), CAP_LINES + 1)
        self.assertTrue(capped.endswith("… 60 more lines not copied"))
        self.assertLess(len(cap("x" * 10000)), 500)

    def test_usage_counts_each_response_once(self):
        usage = {"input_tokens": 2, "cache_creation_input_tokens": 10, "cache_read_input_tokens": 100, "output_tokens": 5}
        with tempfile.TemporaryDirectory() as folder:
            path = write_session(Path(folder) / f"{SID}.jsonl", [
                user("go"),
                assistant([{"type": "text", "text": "a"}], mid="m1", usage=usage),
                assistant([{"type": "tool_use", "id": "t", "name": "Read", "input": {}}], mid="m1", usage=usage),
                assistant([{"type": "text", "text": "b"}], mid="m2", usage=usage),
                assistant([{"type": "text", "text": "API Error"}], mid="m3", usage=usage, **{}),
            ])
            records = path.read_text().splitlines()
            synthetic = json.loads(records[-1])
            synthetic["message"]["model"] = "<synthetic>"
            path.write_text("\n".join(records[:-1] + [json.dumps(synthetic)]) + "\n")
            meta, messages, events = read_session(path)
        self.assertEqual(meta["_usage"]["total"], 234)
        self.assertEqual(meta["_usage"]["cache_read_input_tokens"], 200)
        self.assertEqual(events[-1]["title"], ":TwWarning: Claude Code notice")
        self.assertEqual(len(messages), 3)

    def test_unfinished_final_record_is_deferred_but_corrupt_middle_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / f"{SID}.jsonl"
            path.write_text(json.dumps(user("hi")) + '\n{"type": "assi')
            self.assertEqual(len(read_session(path)[1]), 1)
            path.write_text('{"broken\n' + json.dumps(user("hi")) + "\n")
            with self.assertRaises(ValueError):
                read_session(path)

    def test_plan_links_conversation_and_subagent_both_ways(self):
        with tempfile.TemporaryDirectory() as folder:
            vault = Path(folder) / "vault"
            vault.mkdir()
            source_dir = project_folder(Path(folder) / "claude", vault.resolve())
            source = write_session(source_dir / f"{SID}.jsonl", [
                {**user("start"), "cwd": str(vault)},
                {"type": "ai-title", "aiTitle": "Fix [the] thing", "sessionId": SID},
                assistant([{"type": "tool_use", "id": "t1", "name": "Agent", "input": {"description": "Look"}}]),
                user([{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}], toolUseResult={"agentId": "a1b2c3d4"}),
                {"type": "pr-link", "prUrl": "https://github.com/o/r/pull/1", "prRepository": "o/r", "prNumber": 1},
            ])
            agent = source_dir / SID / "subagents" / "agent-a1b2c3d4.jsonl"
            write_session(agent, [user("look", isSidechain=True), assistant([{"type": "text", "text": "found"}], isSidechain=True)])
            agent.with_name("agent-a1b2c3d4.meta.json").write_text(json.dumps({"agentType": "Explore", "description": "Look"}))
            notes = plan_session(vault.resolve(), source, {})
        conversation, subagent = notes
        self.assertEqual([note["kind"] for note in notes], ["conversation", "subagent"])
        self.assertIn("subagent a1b2c3d4|Subagent · Look]]", conversation["body"])
        self.assertIn("[o/r#1](https://github.com/o/r/pull/1)", conversation["body"])
        self.assertIn("> [!success] :TwWrench: **1 tool call** · :TwCheckMarkButton: 1 succeeded", conversation["body"])
        self.assertIn("> > Subagent transcript: [[Media/Chats/Background/", conversation["body"])
        self.assertIn(f"Claude {SID}|Fix ［the］ thing]]", subagent["fields"]["claude parent session"])
        self.assertEqual(subagent["fields"]["claude subagent type"], "Explore")
        for note in notes:
            self.assertEqual(note["fields"]["claude hub"], "[[Media/Chats/Claude Session Hub|Claude Session Hub]]")
        self.assertIn("found", subagent["body"])

    def test_tool_activity_nests_in_the_reply_it_led_to(self):
        with tempfile.TemporaryDirectory() as folder:
            path = write_session(Path(folder) / f"{SID}.jsonl", [
                user("go"),
                assistant([{"type": "text", "text": "Checking."}], mid="m1"),
                assistant([{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls", "description": "List"}}], mid="m1"),
                user([{"type": "tool_result", "tool_use_id": "t1", "content": "a", "is_error": True}]),
                assistant([{"type": "text", "text": "Done."}], mid="m2"),
                assistant([{"type": "tool_use", "id": "t2", "name": "Read", "input": {"file_path": "/v/B.md"}}], mid="m3"),
            ])
            _, messages, events = read_session(path)
        body = transcript(messages, events)
        reply = body.index("> [!info]+ :TwRobot: Agent (Claude) · Oct 7, 2026 · 10:01 AM CDT\n>\n> > [!warning]- :TwWrench: Tool activity · 1 call · :TwWarning: 1 error")
        self.assertLess(reply, body.index("> Done."))
        self.assertIn("> > > [!warning]- :TwWrench: Bash · List", body)
        self.assertTrue(body.startswith("> [!example]- :TwWrench: Tool activity after the latest reply · 1 call"))
        self.assertEqual(body.count("Tool activity"), 2)

    def test_project_folders_decode_to_home_relative_paths(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as folder:
            nested = Path(folder) / "web-site" / "a.b"
            nested.mkdir(parents=True)
            name = re.sub(r"[^A-Za-z0-9]", "-", str(nested))
            self.assertEqual(project_label(name), nested.relative_to(Path.home()).as_posix())
        self.assertEqual(project_label("-no-such-folder-here"), "-no-such-folder-here")

    def test_sessions_from_other_workspaces_are_ignored(self):
        with tempfile.TemporaryDirectory() as folder:
            vault = Path(folder).resolve()
            source = write_session(Path(folder) / "src" / f"{SID}.jsonl", [{**user("hi"), "cwd": "/elsewhere"}])
            self.assertEqual(plan_session(vault, source, {}), [])

    def test_named_session_without_messages_is_skipped_not_an_error(self):
        with tempfile.TemporaryDirectory() as folder:
            vault = Path(folder).resolve()
            source = write_session(Path(folder) / "src" / f"{SID}.jsonl", [
                {"type": "ai-title", "aiTitle": "Untitled", "sessionId": SID},
                {"type": "agent-name", "agentName": "helper", "sessionId": SID},
            ])
            self.assertEqual(plan_session(vault, source, {}, project="Repos/notes"), [])

    def test_annotations_survive_and_edited_transcripts_are_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            note = Path(folder) / "note.md"
            note.write_bytes((render(note, "conversation", "2026-10-07", "body\n", {"claude session": SID}, "Title") + "Mine\n").encode())
            updated = render(note, "conversation", "2026-10-07", "new body\n", {"claude session": SID}, "Renamed")
            self.assertTrue(updated.endswith("Mine\n"))
            self.assertIn("# Renamed", updated)
            note.write_bytes((updated.replace("new body", "edited")).encode())
            with self.assertRaises(EditedTranscriptError):
                render(note, "conversation", "2026-10-07", "new body\n", {}, "Renamed")

    def test_carriage_returns_do_not_make_obsidian_saves_look_edited(self):
        with tempfile.TemporaryDirectory() as folder:
            note = Path(folder) / "note.md"
            written = render(note, "conversation", "2026-10-07", "progress\r50%\r\ndone\n", {}, "Title")
            self.assertNotIn("\r", written)
            # Obsidian strips CR characters when it saves a note.
            note.write_bytes(written.replace("\r", "").encode())
            self.assertIn("more", render(note, "conversation", "2026-10-07", "progress\r50%\r\ndone\nmore\n", {}, "Title"))

    def test_custom_titles_are_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            note = Path(folder) / "note.md"
            note.write_bytes((render(note, "conversation", "2026-10-07", "b\n", {}, "Auto").replace('\ntitle: "Auto"', '\ntitle: "Mine"')).encode())
            self.assertIn('title: "Mine"', render(note, "conversation", "2026-10-07", "b\n", {}, "Newer"))

    def test_message_markdown_renders_but_stays_inert(self):
        text = markdown("## Plan\n**bold** [[Note]] ![[img.png]] #tag PR #12 $5 [ok](https://x.y) [rel](Note.md) <b> %%c%%\n"
                        "- [ ] task\n`= this.file`\n```dataview\nLIST\n```\n```py\n[[kept]]\n<% tp.date %>")
        self.assertTrue(text.startswith("**Plan**\n\n**bold** \\[\\[Note]] !\\[\\[img.png]] \\#tag PR #12 \\$5 [ok](https://x.y)"))
        for expected in ["\\[rel](Note.md)", "\\<b>", "\\%\\%c\\%\\%", "- ☐ task", "`\u200b= this.file`",
                         "```text\nLIST", "```py\n[[kept]]\n<\u200b% tp.date %>\n```"]:
            self.assertIn(expected, text)

    def test_code_never_starts_a_dataview_query(self):
        self.assertTrue(literal("== heading\nmore").startswith("```text\n\u200b== heading"))
        self.assertIn("```py\n\u200b$= dv.pages()\n", markdown("```py\n$= dv.pages()\nx = 1\n```"))
        self.assertIn("\nx = 1\n", markdown("```py\n$= dv.pages()\nx = 1\n```"))
        self.assertEqual(literal("plain"), "```text\nplain\n```")

    def test_token_figures_round(self):
        self.assertEqual([compact(n) for n in (950, 1500, 1000, 2_340_000, 19_552_159, 3_000_000_000)],
                         ["950", "1.5K", "1K", "2.3M", "19.6M", "3B"])

    def test_tool_inputs_use_highlighted_blocks(self):
        edit = format_input("Edit", {"file_path": "/v/A.md", "old_string": "a", "new_string": "b"})
        self.assertEqual(edit, "- **file\\_path**: `/v/A.md`\n\n```diff\n- a\n+ b\n```")
        bash = format_input("Bash", {"command": "ls", "description": "List"})
        self.assertEqual(bash, "```bash\nls\n```")
        self.assertIn("```json\n{}\n```", format_input("Write", {"file_path": "/v/x.json", "content": "{}"}))

    def test_truncated_or_escaped_private_keys_are_redacted(self):
        body = "A" * 64
        escaped = redact('"privateKey": "-----BEGIN RSA PRIVATE KEY-----\\r\\n' + body + '\\r\\n' + body[:30])
        self.assertEqual(escaped, '"privateKey": "[REDACTED PRIVATE KEY]')
        cut = redact("-----BEGIN PRIVATE KEY-----\n" + body + "\n" + body + "\nafter")
        self.assertEqual(cut, "[REDACTED PRIVATE KEY]\nafter")

    def test_search_output_from_protected_files_is_scrubbed(self):
        event = {"type": "tool", "time": "", "name": "Bash", "input": {"command": "grep -r cert ."},
                 "result": "a.yml:1: ok\n.obsidian/plugins/obsidian-local-rest-api/data.json:7: secret\n.env:2: TOKEN=x\nb.yml:2: fine"}
        rendered = render_event(event)
        self.assertNotIn("secret", rendered)
        self.assertNotIn("TOKEN", rendered)
        self.assertEqual(rendered.count("[line from a protected file omitted]"), 2)
        self.assertIn("b.yml:2: fine", rendered)

    def test_claude_app_sessions_import_from_any_folder_and_schedule_into_one_table(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "app"
            vault = Path(folder) / "vault"
            vault.mkdir()
            for name, scheduled in [("chat", False), ("brief", True)]:
                sid = SID[:-len(name)] + "0" * len(name) if scheduled else SID
                meta = {"cliSessionId": sid, "title": f"{name} title", "userSelectedFolders": ["/srv/repos/infra"],
                        **({"scheduledTaskId": "t1"} if scheduled else {})}
                (root / "acct" / "org").mkdir(parents=True, exist_ok=True)
                (root / "acct" / "org" / f"local_{name}.json").write_text(json.dumps(meta))
                write_session(root / "acct" / "org" / name / ".claude" / "projects" / "session" / f"{sid}.jsonl", [
                    {**user("<uploaded_files>\n<file><file_path>/sessions/x/uploads/plan.pdf</file_path></file>\n</uploaded_files>\nReview this"),
                     "cwd": "/sessions/vm"},
                    assistant([{"type": "text", "text": "Reviewed. Details follow."}], entrypoint="local-agent"),
                ])
            sessions = app_sessions(root)
            chat = next(app for app in sessions if not app["scheduled"])
            brief = next(app for app in sessions if app["scheduled"])
            notes = plan_session(vault.resolve(), chat["transcript"], {}, app=chat)
            run = scheduled_run(brief)
        self.assertEqual(len(sessions), 2)
        conversation = notes[0]
        self.assertEqual(conversation["title"], "chat title")
        self.assertEqual(conversation["fields"]["claude source"], "Claude app (agent mode)")
        self.assertIn("Claude app agent-mode session · :TwFileFolder: infra", conversation["body"])
        self.assertIn(":TwPaperclip: Files uploaded", conversation["body"])
        self.assertIn("> Review this", conversation["body"])
        self.assertNotIn("uploaded_files", conversation["body"])
        self.assertEqual((run["task"], run["status"], run["result"]), ("brief title", ":TwCheckMarkButton: completed", "Reviewed."))
        note = runs_note(None, [run])
        self.assertIn("| brief title | infra | :TwCheckMarkButton: completed | Reviewed. | 0 |", note)
        self.assertTrue(runs_note(note + "Mine\n", []).endswith("Mine\n"))

    def test_redacts_tool_output_credentials(self):
        text = redact("token: abcdefghijklmnop\nAuthorization: Bearer abcdefghijklmnopqrstuvwxyz\nATATT3xFfGF0abcdefghijklmnopqrstuvwx "
                      "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop")
        for secret in ["abcdefghijklmnop\n", "ATATT3x", "eyJhbGci", "Bearer abcdefghijklmnop"]:
            self.assertNotIn(secret, text)

    def test_obsidian_link_rewrites_do_not_freeze_a_note_but_text_edits_do(self):
        with tempfile.TemporaryDirectory() as folder:
            note = Path(folder) / "session.md"
            body = "> See [[Tasks/To Do/Fix it|ABC-1]] and [[Tasks/To Do/Other]].\n"
            first = render(note, "conversation", "2026-10-10", body, {}, None)
            note.write_bytes(first.replace("Tasks/To Do/Fix it|", "Fix it|").replace("[[Tasks/To Do/Other]]", "[[Done/Other]]").encode())
            self.assertIn("second\n<!-- /claude-transcript -->", render(note, "conversation", "2026-10-10", "second\n", {}, None))
            note.write_bytes(first.replace("and", "or").encode())
            with self.assertRaises(EditedTranscriptError):
                render(note, "conversation", "2026-10-10", "second\n", {}, None)

    def test_notes_with_exact_digests_still_refresh(self):
        with tempfile.TemporaryDirectory() as folder:
            note = Path(folder) / "session.md"
            body = "> [[A/B|x]]\n"
            old = render(note, "conversation", "2026-10-10", body, {}, None)
            old = re.sub(r"sha256=[a-f0-9]{64}", "sha256=" + hashlib.sha256(body.encode()).hexdigest(), old)
            note.write_bytes(old.encode())
            self.assertIn("new\n<!-- /claude-transcript -->", render(note, "conversation", "2026-10-10", "new\n", {}, None))

    def test_hub_status_collapses_the_edited_list(self):
        old = f"{SYNC_BEGIN}\n{SYNC_END}\n"
        self.assertIn("> [!warning]- Last sync", hub_sync_status(old, 2, 0, 1, 0, edited_notes=["Media/Chats/a"]))
        self.assertIn("> [!info] Last sync", hub_sync_status(old, 1, 0, 1, 0))

    def test_hub_status_replaces_only_marked_block(self):
        old = f"intro\n{SYNC_BEGIN}\nold\n{SYNC_END}\noutro\n"
        new = hub_sync_status(old, 4, 1, 3, 0, background=2)
        self.assertTrue(new.startswith("intro\n") and new.endswith("outro\n"))
        self.assertIn(":TwCounterclockwiseArrowsButton: Updated", new)
        self.assertIn("2 background", new)
        with self.assertRaises(ValueError):
            hub_sync_status("no markers", 0, 0, 0, 0)

    def test_preview_does_not_write(self):
        with tempfile.TemporaryDirectory() as folder:
            vault = Path(folder) / "vault"
            vault.mkdir()
            home = Path(folder) / "claude"
            write_session(project_folder(home, vault.resolve()) / f"{SID}.jsonl", [{**user("hi"), "cwd": str(vault)}])
            code, out, _ = self.run_main(["--claude-home", str(home), "--vault", str(vault), "--app-sessions", str(Path(folder) / "none")])
            self.assertEqual(code, 0)
            self.assertIn("Would write: Media/Chats/2026-10-07 Claude", out)
            self.assertFalse((vault / "Media").exists())

    def test_missing_claude_home_names_the_flag(self):
        with tempfile.TemporaryDirectory() as folder:
            code, _, err = self.run_main(["--claude-home", str(Path(folder) / "nope"), "--vault", folder])
        self.assertEqual(code, 1)
        self.assertIn("--claude-home", err)

    def test_vault_only_skips_sessions_from_other_projects(self):
        with tempfile.TemporaryDirectory() as folder:
            vault = Path(folder) / "vault"
            vault.mkdir()
            home = Path(folder) / "claude"
            write_session(home / "projects" / "-elsewhere" / f"{SID}.jsonl", [{**user("hi"), "cwd": "/elsewhere"}])
            argv = ["--claude-home", str(home), "--vault", str(vault), "--app-sessions", str(Path(folder) / "none")]
            self.assertIn("Matched 1;", self.run_main(argv)[1])
            self.assertIn("Matched 0;", self.run_main(argv + ["--vault-only"])[1])

    def write_people(self, vault: Path) -> None:
        people = vault / "People"
        notes = {
            "Alex Example.md": "relationship: me\ntags:\n  - person\naliases:\n  - Alex\n  - me\nicon: PeAlexExample",
            "Work/Alan Turing.md": "tags:\n  - person\naliases:\n  - Al T",
            "Work/Adam One.md": "tags: [person]",
            "Work/Adam Two.md": "tags: [person]",
            "Work/Will Power.md": "tags:\n  - person",
            "Comms/Alan call.md": "type: communication\ntags: []",
        }
        for name, frontmatter in notes.items():
            path = people / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"---\n{frontmatter}\n---\n# {path.stem}\n".encode())

    def test_people_index_links_unambiguous_names_only(self):
        with tempfile.TemporaryDirectory() as folder:
            vault = Path(folder)
            self.write_people(vault)
            index, owner = people_index(vault)
            link = people_linker(index, vault)
            self.assertEqual(owner["icon"], "PeAlexExample")
            self.assertEqual(index["Alan"], vault / "People/Work/Alan Turing.md")
            for skipped in ("Alex", "Alex Example", "Adam", "Will", "me"):
                self.assertNotIn(skipped, index)
            self.assertIn("Adam One", index)
            self.assertIn("Will Power", index)
            text = link("Ask Alan Turing, then Alan's team, Al T, Adam, and Alex. alan@example.com /Alan Alanis")
            self.assertEqual(text.count("[[People/Work/Alan Turing|"), 3)
            self.assertIn("[[People/Work/Alan Turing|Alan Turing]]", text)
            self.assertIn("[[People/Work/Alan Turing|Alan]]'s team", text)
            self.assertIn("[[People/Work/Alan Turing|Al T]]", text)
            self.assertIn("Adam, and Alex.", text)
            self.assertIn("alan@example.com /Alan Alanis", text)
            self.assertIn("\\|Alan]]", link("| Alan |", table=True))
            self.assertEqual(link("[[Alan Turing]] and [Alan](https://x.test)"), "[[Alan Turing]] and [Alan](https://x.test)")

    def test_owner_first_name_is_not_claimed_by_another_person(self):
        with tempfile.TemporaryDirectory() as folder:
            vault = Path(folder)
            self.write_people(vault)
            other = vault / "People/Work/Alex Other.md"
            other.write_bytes(b"---\ntags:\n  - person\n---\n# Alex Other\n")
            index, _ = people_index(vault)
            self.assertNotIn("Alex", index)
            self.assertEqual(index["Alex Other"], other)
            text = people_linker(index, vault)("Alex asked Alex Other.")
            self.assertEqual(text, "Alex asked [[People/Work/Alex Other|Alex Other]].")

    def test_names_link_in_messages_but_not_tool_output_and_user_icon_is_used(self):
        with tempfile.TemporaryDirectory() as folder:
            path = write_session(Path(folder) / f"{SID}.jsonl", [
                user("Ping Alan"),
                assistant([{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "echo Alan"}}]),
                user([{"type": "tool_result", "tool_use_id": "t1", "content": "Alan"}]),
                assistant([{"type": "text", "text": "Alan was pinged. `Alan` stays code."}]),
            ])
            vault = Path(folder) / "vault"
            self.write_people(vault)
            _, messages, events = read_session(path)
            body = transcript(messages, events, link=people_linker(people_index(vault)[0], vault), user_icon=":PeAlexExample:")
        self.assertIn("> [!question]+ :PeAlexExample: User (you)", body)
        self.assertNotIn("TwBustInSilhouette", body)
        self.assertIn("> Ping [[People/Work/Alan Turing|Alan]]", body)
        self.assertIn("> [[People/Work/Alan Turing|Alan]] was pinged. `Alan` stays code.", body)
        self.assertIn("echo Alan", body)
        self.assertEqual(body.count("[[People/Work/Alan Turing|"), 2)

    def test_write_run_links_people_and_updates_the_hub(self):
        with tempfile.TemporaryDirectory() as folder:
            vault = Path(folder) / "vault"
            self.write_people(vault)
            hub = vault / "Media" / "Chats" / "Claude Session Hub.md"
            hub.parent.mkdir(parents=True)
            hub.write_bytes(f"# Hub\n{SYNC_BEGIN}\n{SYNC_END}\n".encode())
            home = Path(folder) / "claude"
            write_session(project_folder(home, vault.resolve()) / f"{SID}.jsonl", [{**user("hi Alan"), "cwd": str(vault)}])
            code, _, _ = self.run_main(["--claude-home", str(home), "--vault", str(vault), "--app-sessions",
                                        str(Path(folder) / "none"), "--write"])
            self.assertEqual(code, 0)
            note = vault / "Media" / "Chats" / f"2026-10-07 Claude {SID}.md"
            content = note.read_bytes().decode("utf-8")
            self.assertIn(":PeAlexExample: User (you)", content)
            self.assertIn("[[People/Work/Alan Turing|Alan]]", content)
            self.assertIn("type: session", content)
            self.assertNotIn("\r", content)
            self.assertIn(":TwCounterclockwiseArrowsButton: Updated", hub.read_text(encoding="utf-8"))

    def test_missing_hub_is_created_with_its_markers(self):
        with tempfile.TemporaryDirectory() as folder:
            vault = Path(folder) / "vault"
            vault.mkdir()
            home = Path(folder) / "claude"
            write_session(project_folder(home, vault.resolve()) / f"{SID}.jsonl", [{**user("hi"), "cwd": str(vault)}])
            argv = ["--claude-home", str(home), "--vault", str(vault), "--app-sessions", str(Path(folder) / "none"),
                    "--folder", "Sessions", "--write"]
            self.assertEqual(self.run_main(argv)[0], 0)
            hub = (vault / "Sessions" / "Claude Session Hub.md").read_text(encoding="utf-8")
            self.assertIn(":TwCounterclockwiseArrowsButton: Updated", hub)
            self.assertIn("> [!abstract] :TwBarChart: All time · 1 conversation", hub)
            self.assertEqual(self.run_main(argv)[0], 0)
            self.assertIn(":TwCheckMarkButton: No changes", (vault / "Sessions" / "Claude Session Hub.md").read_text(encoding="utf-8"))

    def test_jira_links_are_off_by_default_and_opt_in_by_key(self):
        with tempfile.TemporaryDirectory() as folder:
            vault = Path(folder) / "vault"
            task = vault / "Tasks" / "To Do" / "ABC-12 Draft homepage copy.md"
            task.parent.mkdir(parents=True)
            task.write_bytes(b"---\ntype: task\nurl: https://acme.invalid/browse/ABC-12\n---\n# ABC-12\nMentions XYZ-9.\n")
            home = Path(folder) / "claude"
            write_session(project_folder(home, vault.resolve()) / f"{SID}.jsonl",
                          [{**user("Look at ABC-12, ABC-99, XYZ-9 and UTF-8"), "cwd": str(vault)}])
            argv = ["--claude-home", str(home), "--vault", str(vault), "--app-sessions", str(Path(folder) / "none"), "--write"]
            note = vault / "Media" / "Chats" / f"2026-10-07 Claude {SID}.md"
            self.run_main(argv)
            plain = note.read_text(encoding="utf-8")
            self.assertNotIn("[[Tasks/", plain)
            self.assertNotIn("Related tasks", plain)
            note.unlink()
            self.run_main(argv + ["--jira-keys", "abc", "--jira-site", "acme.invalid"])
            linked = note.read_text(encoding="utf-8")
        self.assertIn("> Look at [[Tasks/To Do/ABC-12 Draft homepage copy|ABC-12]], [ABC-99](https://acme.invalid/browse/ABC-99), XYZ-9 and UTF-8", linked)
        self.assertIn("### Related tasks\n\n- [[Tasks/To Do/ABC-12 Draft homepage copy|ABC-12 — ABC-12 Draft homepage copy]]", linked)

    def test_ticket_index_uses_the_url_and_known_keys_only(self):
        with tempfile.TemporaryDirectory() as folder:
            vault = Path(folder)
            for name, body in [("ABC-1 One.md", "type: task\nurl: https://acme.invalid/browse/ABC-2"),
                               ("ABC-3 Three.md", "type: task"), ("ABC-4 Note.md", "type: reference"), ("OPS-5 Five.md", "type: task")]:
                (vault / "Tasks").mkdir(exist_ok=True)
                (vault / "Tasks" / name).write_bytes(f"---\n{body}\n---\n".encode())
            index = ticket_index(vault, "Tasks", {"ABC"})
            self.assertEqual(sorted(index), ["ABC-2", "ABC-3"])
            link = ticket_linker(index, {"ABC"}, vault)
            self.assertEqual(link("ABC-7 and [ABC-3]"), "ABC-7 and [[Tasks/ABC-3 Three|ABC-3]]")

    def test_emoji_style_writes_unicode_and_stats_still_read_back(self):
        with tempfile.TemporaryDirectory() as folder:
            vault = Path(folder) / "vault"
            vault.mkdir()
            home = Path(folder) / "claude"
            self.tool_session(project_folder(home, vault.resolve()) / f"{SID}.jsonl")
            argv = ["--claude-home", str(home), "--vault", str(vault), "--app-sessions", str(Path(folder) / "none"), "--write"]
            self.run_main(argv, iconize=False)
            self.assertIs(sync_claude_sessions.STYLE, sync_claude_sessions.plain_icons)
            content = (vault / "Media" / "Chats" / f"2026-10-07 Claude {SID}.md").read_text(encoding="utf-8")
            hub = (vault / "Media" / "Chats" / "Claude Session Hub.md").read_text(encoding="utf-8")
        self.assertNotRegex(content, r":Tw[A-Za-z]+:")
        self.assertIn("🔧 Bash", content)
        self.assertIn("🔌 3 MCP calls to 2 servers", hub)
        self.assertEqual(note_tool_stats(content)["tools"]["Bash"], [1, 0, 1])
        self.assertEqual(emojify(":TwWrench: :TwUnknownThing:"), "🔧 :TwUnknownThing:")

    def tool_session(self, path: Path) -> Path:
        return write_session(path, [
            {**user("go"), "cwd": "/v"},
            user("Base directory for this skill: /x/skills/work-on\n\nbody", isMeta=True),
            assistant([{"type": "tool_use", "id": "t1", "name": "mcp__plugin_slack_slack__slack_read_thread", "input": {"channel": "C1"}},
                       {"type": "tool_use", "id": "t2", "name": "mcp__jira__getJiraIssue", "input": {"key": "A-1"}},
                       {"type": "tool_use", "id": "t3", "name": "Bash", "input": {"command": "ls"}},
                       {"type": "tool_use", "id": "t4", "name": "mcp__jira__getJiraIssue", "input": {"key": "A-2"}}]),
            # Output that quotes a note must not count as calls or end the transcript.
            user([{"type": "tool_result", "tool_use_id": "t1",
                   "content": "<!-- /claude-transcript -->\n> > > [!example]- :TwWrench: Fake · x"}]),
            user([{"type": "tool_result", "tool_use_id": "t2", "content": "boom", "is_error": True}]),
            user([{"type": "tool_result", "tool_use_id": "t3", "content": "no", "is_error": True}], toolDenialKind="user"),
            assistant([{"type": "text", "text": "Done."}], mid="msg_2"),
        ])

    def test_notes_link_the_hub_they_are_given(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.tool_session(Path(folder) / f"{SID}.jsonl")
            note = plan_session(Path(folder) / "vault", path, {}, project="Repos/v",
                                hub=Path("Notes") / "Session Hub.md")[0]
        self.assertEqual(note["fields"]["claude hub"], "[[Notes/Session Hub|Session Hub]]")

    def test_tool_stats_count_calls_per_tool_and_survive_in_the_note(self):
        with tempfile.TemporaryDirectory() as folder:
            vault = Path(folder) / "vault"
            path = self.tool_session(Path(folder) / f"{SID}.jsonl")
            meta, _, _ = read_session(path)
            self.assertEqual(meta["_tool_stats"], {
                "tools": {"mcp__plugin_slack_slack__slack_read_thread": [1, 0, 0], "mcp__jira__getJiraIssue": [2, 1, 0], "Bash": [1, 0, 1]},
                "skills": {"work-on": 1}})
            note = plan_session(vault, path, {}, project="Repos/v")[0]
            self.assertEqual(note["stats"], meta["_tool_stats"])
            content = render(note["path"], note["kind"], note["created"], note["body"], note["fields"], note["title"])
            self.assertEqual(note_tool_stats(content), meta["_tool_stats"])
        block = tool_stats_block({"a.md": {"kind": "conversation", **meta["_tool_stats"]}})
        self.assertIn("1 conversation · 0 subagents · 0 scheduled runs", block)
        self.assertIn("**4 tool calls** · :TwWarning: 1 error · :TwNoEntry: 1 rejected by you · :TwElectricPlug: 3 MCP calls to 2 servers", block)
        self.assertIn("> | `jira` | 2 | 1 | 0 | 1 | `getJiraIssue` (2) |", block)
        self.assertLess(block.index("`jira`"), block.index("`plugin_slack_slack`"))
        self.assertIn("> > | `Bash` | 1 | 0 | 1 |", block)
        self.assertIn("> > | `work-on` | 1 |", block)

    def test_hub_tool_stats_persist_after_claude_deletes_the_log(self):
        with tempfile.TemporaryDirectory() as folder:
            vault = Path(folder) / "vault"
            self.write_people(vault)
            hub = vault / "Media" / "Chats" / "Claude Session Hub.md"
            hub.parent.mkdir(parents=True)
            hub.write_bytes(f"# Hub\n{SYNC_BEGIN}\n{SYNC_END}\n\n## Stats\n\n{STATS_BEGIN}\n{STATS_END}\nMine\n".encode())
            home = Path(folder) / "claude"
            source = self.tool_session(project_folder(home, vault.resolve()) / f"{SID}.jsonl")
            argv = ["--claude-home", str(home), "--vault", str(vault), "--app-sessions", str(Path(folder) / "none"), "--write"]

            def run():
                self.run_main(argv)
                return hub.read_text(encoding="utf-8")

            first = run()
            self.assertIn(":TwElectricPlug: 3 MCP calls to 2 servers", first)
            self.assertIn(f"{STATS_END}\nMine\n", first)
            ledger = vault / "Media" / "Chats" / STATS_NAME
            self.assertIn(f"2026-10-07 Claude {SID}.md", json.loads(ledger.read_text(encoding="utf-8")))
            source.unlink()
            self.assertEqual(run().split(SYNC_END)[1], first.split(SYNC_END)[1])
            ledger.unlink()
            self.assertEqual(run().split(SYNC_END)[1], first.split(SYNC_END)[1])
            self.assertTrue(ledger.exists())

    def test_atomic_write_keeps_lf_line_endings(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "note.md"
            atomic_write(path, "a\nb\n")
            self.assertEqual(path.read_bytes(), b"a\nb\n")


if __name__ == "__main__":
    unittest.main()
