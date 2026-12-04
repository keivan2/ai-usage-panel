# AI Usage Panel

A live dashboard for an old phone (or any browser) that shows what **Claude Code** and **OpenAI Codex CLI** are doing on your computer and how much of your plan limits they have used.

The screen is split in two: Claude Code on one side, Codex on the other. Each side has an animated pixel mascot that sleeps when the agent is idle and bounces while it works, together with a line telling you what it is working on right now.

No dependencies: a single Python standard-library server reads the agents' local log files and serves one HTML page.

## What it shows

For each agent:

| | Claude Code | Codex |
|---|---|---|
| Working / idle state with animated mascot | ✓ | ✓ |
| Current task (session title / your prompt) | ✓ | ✓ |
| Current step (e.g. `Bash: run the tests`) | ✓ | ✓ |
| 5-hour limit % + live reset countdown | ✓ ¹ | ✓ |
| Weekly limit % + reset time | ✓ ¹ | ✓ |
| Context window fill | ✓ ¹ | ✓ |
| Tokens: current 5-hour window, today, last 7 days (input / output / cache) | ✓ | ✓ |
| Model, plan, version, last activity | ✓ | ✓ |
| Update badge (`⬆ update vX` / `⬆ restart for vX`) | ✓ | ✓ |

¹ Needs the statusLine hook below. Claude Code only writes these numbers where a statusLine command can read them.

The page refreshes every 3 seconds. The layout is always landscape: on a portrait screen the whole panel is rotated 90° anticlockwise, so you turn the phone sideways and both agents sit side by side.

## How it works

```
~/.claude/projects/*/*.jsonl ─┐
~/.claude/usage-panel/        ├─> server.py ──HTTP──> phone browser (index.html)
   statusline.json            │   /<token>/api/status
~/.codex/sessions/**/*.jsonl ─┘
```

- **Claude Code** writes every conversation to `~/.claude/projects/<project>/<session>.jsonl`. The server sums token usage from these files (counting each API message once), takes the session title and your last prompt, and reports the most recent tool call as the current step. The agent counts as *working* while the last message is not a finished reply and the log has changed within the last 10 minutes.
- **Claude limits** (5-hour / weekly %, reset times, context size) come from the JSON that Claude Code passes to its statusLine command. `statusline_tap.py` saves that JSON to `~/.claude/usage-panel/statusline.json`.
- **Codex** writes sessions to `~/.codex/sessions/YYYY/MM/DD/*.jsonl`. Its `token_count` events already include rate limits (`primary` = 5 h, `secondary` = weekly), plan type and the context window. `task_started` and `task_complete` events give the working state.
- **Updates:** every 6 hours the server asks the public npm registry for the latest `@anthropic-ai/claude-code` and `@openai/codex` versions, and runs `claude --version` / `codex --version` to see what is installed. For Claude it also compares the version of the running session (from the statusLine data):
  - `⬆ update vX`: a newer version exists than the one you use.
  - `⬆ restart for vX`: the newer version is already installed (e.g. by Claude Code's auto-updater) but the running session is older, so restart it.
  - No badge when you are current, or when the check fails (offline, CLI not found).
- Parsed files are cached by modification time and size, so only changed logs are read again.

These log formats are internal to Claude Code and Codex and are not documented. If a future version changes them, the parser may need small fixes.

## Requirements

- Python 3.8+ (standard library only)
- Linux or macOS with Claude Code and/or Codex CLI in use on the same machine
- A phone, tablet or other browser on the same network

## Setup

### 1. Get the code and configure

```bash
git clone https://github.com/keivan2/ai-usage-panel.git ~/ai-usage-panel
cd ~/ai-usage-panel
cp .env.example .env
```

You can leave `PANEL_TOKEN` empty: on first start the server generates a random token and writes it into `.env`.

### 2. Run the server

Try it once in the foreground:

```bash
python3 server.py
```

To run it permanently as a systemd user service, so it starts when you log in and restarts if it crashes:

```bash
cp ai-usage-panel.service ~/.config/systemd/user/   # edit the path inside if you cloned elsewhere
systemctl --user daemon-reload
systemctl --user enable --now ai-usage-panel
```

If it should also run while you are logged out, run `loginctl enable-linger $USER`.

### 3. Connect Claude Code limits (optional but recommended)

Add this to `~/.claude/settings.json`:

```json
"statusLine": {
  "type": "command",
  "command": "python3 /home/YOU/ai-usage-panel/statusline_tap.py"
}
```

If you already had a statusLine command, put that command into `STATUSLINE_NEXT` in `.env`. The tap saves the data and then runs your old command with the same input, so your terminal status line stays unchanged. Without `STATUSLINE_NEXT` it prints a short `model · 5h N%` line.

Restart Claude Code afterwards. Until Claude Code calls the statusLine command, the panel shows "waiting for Claude Code to report".

### 4. Open it on the phone

Find your computer's LAN address (`ip -4 addr` on Linux) and open this URL in the phone's browser:

```
http://<computer-ip>:8787/<PANEL_TOKEN>/
```

Then:

- **Add to home screen** from the browser menu, so you get an icon.
- **Tap the screen once** to go fullscreen. Browsers allow fullscreen only after a tap, so tap again after each reload.
- **Keep the screen on:** turn on *Developer options → Stay awake* (on while charging), or set a long screen timeout. The page's built-in screen wake lock only works on `https://` or `localhost`.
- **Fixed address:** reserve the computer's IP in your router (DHCP reservation) so the URL doesn't change.

On Fedora Workstation the default firewall zone already allows ports 1025–65535. On other systems you may need to open the port, e.g. `sudo ufw allow 8787/tcp`.

#### Alternative: USB / adb instead of Wi-Fi

Set `PANEL_HOST=127.0.0.1`, connect the phone with adb (USB debugging, or wireless debugging over Wi-Fi), and run:

```bash
adb reverse tcp:8787 tcp:8787
adb shell am start -a android.intent.action.VIEW -d http://localhost:8787/<PANEL_TOKEN>/
```

Nothing is exposed on your network that way. The downside: Android turns wireless debugging off when the phone reboots, so over Wi-Fi this needs a manual step after every reboot.

## Configuration (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `PANEL_TOKEN` | generated | Secret path segment; every request without it gets 404 |
| `PANEL_HOST` | `0.0.0.0` | Bind address (`127.0.0.1` for local / adb only) |
| `PANEL_PORT` | `8787` | Port |
| `STATUSLINE_NEXT` | empty | Existing statusLine command for the tap to pass the data on to |

Environment variables starting with `PANEL_` override `.env`.

## Security

The panel shows your prompts and the commands your agents run, so treat the URL as a password:

- Every path, including the API, requires the token. Wrong or missing token → `404`.
- The traffic is plain HTTP on your LAN. Use it only on a network you trust, or bind to `127.0.0.1` and use adb.
- The server only reads files; it never changes your agents' logs or settings. Its only outbound requests are the version lookups at `registry.npmjs.org`, which send nothing about you.
- To rotate the token, clear `PANEL_TOKEN` in `.env` and restart the service.

## Files

| File | Purpose |
|---|---|
| `server.py` | Log parsing + HTTP server (`/<token>/`, `/<token>/api/status`, `/<token>/manifest.json`) |
| `index.html` | The panel: layout, rotation, mascots and animations, polling |
| `statusline_tap.py` | Claude Code statusLine command that saves the data the panel needs |
| `test_server.py` | Tests for the parsers, the token check, the `.env` loader and the update badge |
| `ai-usage-panel.service` | systemd user unit |
| `.env.example` | Settings template |

## Tests

```bash
python3 -m pytest test_server.py   # or: python3 test_server.py
```

## Troubleshooting

- **"Laptop not reachable"** on the phone: check that the server is running (`systemctl --user status ai-usage-panel`), that the computer's IP hasn't changed, and that both devices are on the same network.
- **Claude limits stay empty:** check that `~/.claude/usage-panel/statusline.json` gets updated while you use Claude Code, and that it contains a `rate_limits` field. Older Claude Code versions may not send it.
  - **Projects can override your statusLine.** A project's `.claude/settings.json` with its own `statusLine` beats `~/.claude/settings.json`, so sessions in that project never call the tap. Find them with `grep -l '"statusLine"' */.claude/settings*.json`, then add the tap's `statusLine` to that project's `.claude/settings.local.json`, which is personal and outranks the project file.
  - Claude Code reads the statusLine setting when it starts, so restart running sessions after changing it.
- **An agent shows "Idle" while it is thinking:** a session counts as working only while its log changed within the last 10 minutes (`STALE` in `server.py`).
- **No update badge though a new version is out:** the check runs at start and then every 6 hours (`UPDATE_EVERY` in `server.py`). Restart the service to check now. The service needs `claude` / `codex` on its `PATH` or in `~/.local/bin` / `~/.npm-global/bin`.
- **Raw status:** `curl http://localhost:8787/<PANEL_TOKEN>/api/status`

## Notes

The mascots are original pixel drawings. The orange critter is a fan rendering inspired by the Claude Code mascot, and the terminal robot for Codex is made up, since Codex has no official mascot. Neither is an official logo. Claude and Claude Code are trademarks of Anthropic; Codex is a trademark of OpenAI. This project is not affiliated with either.
