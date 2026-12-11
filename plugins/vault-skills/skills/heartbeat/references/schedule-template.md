# Running heartbeat on a schedule (optional, macOS)

The skill runs on demand. To get a pulse every 20 minutes during working hours, run a small wrapper from a
LaunchAgent. The wrapper keeps cost low: `gate.py check` finds Jira, mail and calendar candidates without any
model call, then **one** small headless Claude call does the Slack searches and judges everything, prints `NONE`
or bullets plus a `SEEN:` line, and `gate.py commit` records them. It notifies (macOS notification) only when there
are bullets, appends them to `latest.md` in the state folder, and caps the number of Claude calls per day.

Everything in angle brackets is a placeholder you fill in. Nothing here is a real path or account.

| Placeholder | Meaning |
| --- | --- |
| `<VAULT_PATH>` | the vault root |
| `<SCRATCH>` | `folders.scratch` (default `Local`) |
| `<SKILL_DIR>` | this skill's folder in your plugin checkout (holds `gate.py`) |
| `<SLACK_USER_ID>` | `integrations.slack.user_id` |
| `<TEAM_HANDLE>` | `integrations.slack.team_handle` without the `@` (remove that search if you have none) |
| `<GATE_FLAGS>` | the config flags from `SKILL.md` (`--jira-site`, `--me`, `--mailbox`, ...) |
| `<BIN_DIR>`, `<LOG_DIR>` | where the wrapper and the launchd logs live, outside the vault |

A headless run cannot answer questions, so fill in `.vault-skills.yaml` (and the `MAILCAL_*` variables for
`/vault-skills:mail-calendar`) beforehand. If you change the Slack or PR rules in `SKILL.md`, change the prompt here too.

## 1. Wrapper script `<BIN_DIR>/run-heartbeat` (make it executable)

```zsh
#!/bin/zsh
# Heartbeat wrapper: weekdays 07:00-17:00, every 20 min from launchd. Read-only toward everything.
# Pause with: touch <VAULT_PATH>/<SCRATCH>/heartbeat/PAUSE
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
# export MAILCAL_STORE="<account name>" MAILCAL_WEB_BASE="<web mail base URL>"   # see mail-calendar
V="<VAULT_PATH>"
H="$V/<SCRATCH>/heartbeat"
G="<SKILL_DIR>/gate.py"
GF=(--vault "$V" --scratch "<SCRATCH>" <GATE_FLAGS>)
mkdir -p "$H"
[[ -n "$HEARTBEAT_FORCE" ]] || {
  dow=$(date +%u); hr=$(date +%H)
  (( dow <= 5 && 10#$hr >= 7 && 10#$hr < 17 )) || exit 0
}
[[ -e "$H/PAUSE" ]] && exit 0
cd "$V" || exit 1
day=$(date +%F); n=$(cat "$H/count-$day" 2>/dev/null || echo 0)
(( n < 40 )) || { echo "$(date +%T) daily cap reached" >> "$H/heartbeat.log"; exit 0; }

python3 -I "$G" "${GF[@]}" check > "$H/gate.json" 2> "$H/gate.err" \
  || { echo "$(date +%T) gate failed: $(head -c 200 "$H/gate.err")" >> "$H/heartbeat.log"; exit 1; }

PROMPT="Heartbeat check. Unattended: ask nothing, offer nothing, post nothing. Read-only. Read the file $H/gate.json: it holds the window, candidates already found in Jira, mail and the calendar (new since the last run), and Slack ids already reported. Do two things.
1) Slack: load the Slack search tools with ToolSearch, then search (sort timestamp, concise) for mentions (keywords [\"<@<SLACK_USER_ID>>\"], filters after:<slack_after_day>), DMs (filters \"to:<@<SLACK_USER_ID>> after:<slack_after_day>\"), and the <TEAM_HANDLE> handle. Drop anything older than window_start, anything whose ts is in seen_slack, bot and app DMs, the owner's own messages and chatter that asks nothing. Read a thread only if a hit is ambiguous. Ignore PR review requests unless the post names the owner or the <TEAM_HANDLE> group AND slack_get_reactions/thread show nobody looking (no eyes, approval or merged reaction, no 'taking a look' reply).
2) Judge the candidates plus Slack hits: keep only what truly needs the owner's attention now (a direct ask or question, a blocker, an assignment, a meeting about to start, an invite awaiting an answer, an outage). Drop noise and FYIs.
Output EXACTLY one of: the single line NONE, or one bullet per item (who, what they want, link), most urgent first, then a final line 'SEEN: <ids>' with the id of every candidate and Slack hit you reported OR dropped as noise (space separated, Slack ids as slack:<ts>, ids contain no spaces). No other text."

out=$(claude -p "$PROMPT" --model haiku --effort low --permission-mode default --no-session-persistence --output-format json \
  --allowedTools "Read($H/*)" "ToolSearch" "mcp__plugin_slack_slack__slack_search_public_and_private" \
    "mcp__plugin_slack_slack__slack_read_thread" "mcp__plugin_slack_slack__slack_get_reactions" \
  2>> "$H/heartbeat.err" < /dev/null)
rc=$?
echo $((n+1)) > "$H/count-$day"
res=$(print -r -- "$out" | python3 -c "import sys,json;d=json.load(sys.stdin);print(d.get('result',''));print('COST',d.get('total_cost_usd'),file=sys.stderr)" 2>> "$H/heartbeat.log")
if (( rc != 0 )) || [[ -z "$res" ]]; then echo "$(date +%T) claude failed rc=$rc (state not advanced)" >> "$H/heartbeat.log"; exit 1; fi

ids=$(print -r -- "$res" | grep -E '^SEEN:' | sed 's/^SEEN: *//')
body=$(print -r -- "$res" | grep -vE '^SEEN:')
python3 -c 'import json,sys;print(json.dumps(sys.argv[1].split()))' "$ids" | python3 -I "$G" "${GF[@]}" commit -
if [[ "$(print -r -- $body | tr -d '[:space:]')" == "NONE" || -z "${body// /}" ]]; then
  echo "$(date +%T) nothing new" >> "$H/heartbeat.log"
else
  { echo "## Heartbeat $(date '+%a %H:%M')"; echo; print -r -- "$body"; echo; } >> "$H/latest.md"
  echo "$(date +%T) alerted" >> "$H/heartbeat.log"
  [[ -n "$HEARTBEAT_NO_NOTIFY" ]] || osascript -e "display notification \"$(print -r -- $body | head -1 | cut -c1-160 | tr -d '\"\\\\')\" with title \"Heartbeat\""
fi
```

If the gate reported a failed source under `gaps`, you can add `--no-advance` to the `commit` call so the next run covers that window again.

## 2. LaunchAgent `~/Library/LaunchAgents/<LABEL>.plist`

`<LABEL>` is a reverse-DNS name you choose, for example `com.example.heartbeat`.

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string><LABEL></string>
  <key>ProcessType</key><string>Background</string>
  <key>ProgramArguments</key>
  <array><string><BIN_DIR>/run-heartbeat</string></array>
  <key>StartInterval</key><integer>1200</integer>
  <key>WorkingDirectory</key><string><VAULT_PATH></string>
  <key>StandardOutPath</key><string><LOG_DIR>/heartbeat.log</string>
  <key>StandardErrorPath</key><string><LOG_DIR>/heartbeat.err</string>
</dict>
</plist>
```

## 3. Load, test, unload

```bash
HEARTBEAT_FORCE=1 HEARTBEAT_NO_NOTIFY=1 <BIN_DIR>/run-heartbeat   # one run outside working hours, no notification
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/<LABEL>.plist
launchctl bootout gui/$(id -u)/<LABEL>                             # stop scheduling
```

The working-hours check, the 40-call daily cap and the `PAUSE` file all live in the wrapper; change them there.
The state folder is machine-local scratch (`folders.scratch`), so it is never synced or committed.
