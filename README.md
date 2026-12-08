[English](README.md) | [繁體中文](README.zh-TW.md)

# Claude Process Manager

A zero-dependency local web dashboard for macOS to inspect background `claude` processes spawned by the Claude Desktop app (Code tab), safely terminate idle processes to reclaim RAM, and reopen closed sessions in Claude Desktop when needed.

> **UI Language Note**: The built-in web UI labels are currently in Traditional Chinese (`zh-Hant`), while all technical documentation, CLI options, and code architecture are documented here in English.

## Overview

When using the **Code** tab in Claude Desktop over extended periods, past sessions often leave background `claude` processes alive. Over time, these accumulate substantial RSS memory and can hit Claude Desktop's internal `[CliGovernor]` limits (`at cap` or `memory pressure`), slowing down new or switched sessions.

Killing PIDs manually from Activity Monitor is risky because it does not show session titles and can easily terminate an active task or a separate terminal `claude` session. **Claude Process Manager** maps each background process to its session metadata, classifies active vs. idle status conservatively, and enforces strict server-side verification before sending `SIGTERM`.

## Features

1. **Summary & Interactive Memory Distribution**
   - Live totals for all `claude` processes, combined RSS memory, and reclaimable idle memory.
   - Proportional memory bar (Idle / Active & Protected / Terminal) supporting mouse hover, keyboard arrow navigation, and click-to-jump highlighting.
   - Automatic detection of `[CliGovernor]` warnings (`at cap` and `memory pressure`) from `~/Library/Logs/Claude/main.log`.
2. **Desktop Session Process Management**
   - Displays session title, working folder, model & effort, RSS usage, uptime, last activity timestamp, and status pill.
   - Separates **Idle (Safe to terminate)** from **Active / Protected** processes.
   - Supports single termination or batch selection presets (idle > 1h / 6h / 24h / all idle), with a confirmation modal showing estimated memory freed. Terminating a background process never deletes conversation history.
3. **Read-Only Terminal Processes & Closed Session Launcher**
   - **Terminal-launched `claude` (Read-Only)**: Lists working directory, sanitized CLI flags (values stripped), and parent process chain—with **no terminate button** to prevent interrupting terminal workflows.
   - **Closed Sessions (No running process)**: Filter by recent 7 / 14 / 30 / 90 days or search by title/folder, and reopen directly in Claude Desktop via `claude://claude.ai/epitaxy/<sessionId>` with Remote Control recovery steps.

## Screenshots

> All screenshots below were rendered using purely synthetic demo data (`~/projects/demo-web-app`, `~/projects/api-service`, etc.).

### Light Mode Overview

![Claude Process Manager Light Mode Dashboard](docs/screenshots/dashboard-light.png)

### Dark Mode & Batch Selection

![Claude Process Manager Dark Mode Batch Selection](docs/screenshots/dashboard-dark-batch.png)

### Graceful Termination Confirmation Sheet (`SIGTERM` Only)

![Claude Process Manager Confirmation Dialog](docs/screenshots/confirm-dialog-dark.png)

## Safety & Security Design

Because this tool inspects local processes and can send signals, multiple defense-in-depth safeguards are built in:

- **Localhost-Only & Cross-Site Protections**:
  - Binds exclusively to `127.0.0.1` (never exposed on external network interfaces).
  - Strictly validates `Host` (`127.0.0.1:<port>` or `localhost:<port>`) to block DNS rebinding, and validates `Origin` against the same allowlist whenever present.
  - Every `POST` endpoint requires `Content-Type: application/json`, custom header `X-Requested-With: claude-proc-manager`, and enforces a 64 KB request body limit.
  - Strict security headers (`Content-Security-Policy` with no inline script/style, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`); frontend uses `textContent` and `createElement` exclusively (zero `innerHTML`).
- **Static File Path Traversal Guard**:
  - Serves only allowlisted extensions (`.html`, `.js`, `.css`, `.svg`, `.png`, `.ico`, `.json`) under `static/`, rejecting `..`, null bytes, dotfiles, and symlink escapes.
- **Zero Secret Leakage**:
  - When reading process environments (`ps eww`), only a regex-validated `CLAUDE_CODE_HOST_SESSION_ID` is extracted; the raw environment string is immediately discarded and never logged, written, or returned (OAuth tokens and API keys never leave memory).
  - Terminal process arguments keep only the binary basename and `--flag` names—all flag values are stripped.
  - `[CliGovernor]` log lines pass through defensive redaction regexes before display.
- **Read-Only Data Sources**:
  - Reads `~/Library/Application Support/Claude/claude-code-sessions/` and `~/Library/Logs/Claude/main.log` strictly read-only via `Path.home()`, emitting allowlisted metadata fields only.
- **Server-Side Re-Verification & Graceful `SIGTERM` Only**:
  - Before signaling any process, the server re-verifies in real time: valid PID (not self), process still exists, binary basename is `claude`, normalized executable path is under `~/Library/Application Support/Claude/claude-code/`, live environment session ID matches the request (preventing PID reuse races), and live status is still `idle`.
  - **Sends `SIGTERM` only (never `SIGKILL`)**, waits up to 5 seconds to verify exit, and records sanitized action logs to `logs/actions.log`.

## Process Status Classification

| Status | Rule | Terminable |
| --- | --- | --- |
| `active` | CPU ≥ 5%, last activity within 3 minutes, or no activity timestamp while process uptime is under 3 minutes | No |
| `busy_children` | Child processes include `zsh`, `bash`, `sh`, `python`, `python3`, or `Python` (non-Python MCP servers do not block) | No |
| `unknown` | Unable to extract a single valid session ID from the process environment | No |
| `idle` | None of the above conditions apply | Yes |

## Architecture & Project Structure

- **Backend (`app.py`)**: Pure Python 3.9+ standard library (`http.server.ThreadingHTTPServer`, `subprocess`, `pathlib`, `argparse`, etc.) with zero third-party dependencies. Collects process tables and working directories via `/bin/ps` and `/usr/sbin/lsof`, using a 5-second snapshot cache and mtime metadata cache. All OS calls are injectable for full mock unit testing.
- **Frontend (`static/`)**: Vanilla HTML5, CSS3, and JavaScript with no build step. Adaptive light/dark Apple-style theme supporting `prefers-reduced-motion`, `prefers-reduced-transparency`, and `prefers-contrast`, plus keyed DOM reconciliation so 15-second refreshes preserve scroll position and focus.

```text
claude-process-manager/
├── app.py              # HTTP server, process scanner, safety verifier, and API routes
├── start.command       # macOS one-click background launcher (opens browser)
├── stop.command        # macOS safe stop script (only stops this project's listener)
├── static/
│   ├── index.html      # Single-page UI layout and confirmation modal sheet
│   ├── app.js          # Polling, keyed DOM reconciliation, batch actions, a11y
│   └── style.css       # Light/dark theme tokens and motion styles
├── tests/
│   └── test_app.py     # Fully mocked unit test suite (parsing, classification, security, port config)
├── docs/
│   └── screenshots/    # Sanitized synthetic-data UI screenshots
├── LICENSE             # MIT License
├── .gitignore
├── README.md           # English documentation
└── README.zh-TW.md     # Traditional Chinese documentation
```

## Requirements

- **OS**: macOS (relies on `/bin/ps`, `/usr/sbin/lsof`, `/usr/bin/open`, and Claude Desktop macOS paths)
- **Python**: Python 3.9+ (compatible with built-in macOS `/usr/bin/python3`; no extra packages required)
- **Application**: Claude Desktop App

## Installation

Clone the repository locally—no virtual environment or package installation is needed:

```zsh
git clone https://github.com/jerry04050711-blip/claude-process-manager.git
cd claude-process-manager
chmod +x start.command stop.command
```

## Usage

### Option 1: macOS `.command` Launchers (Recommended)

Double-click in Finder or run from Terminal:

```zsh
# Start the background server and open http://127.0.0.1:5098/
./start.command

# Stop the background server owned by this directory
./stop.command
```

> **Safety Note**: Both `start.command` and `stop.command` inspect the listening process's working directory and refuse to act if another application already owns the target port.

### Option 2: Run Directly with Python (Foreground)

```zsh
python3 app.py
# Then open http://127.0.0.1:5098/ in your browser
```

### Custom Port Configuration

The server always binds to `127.0.0.1` and defaults to port `5098`. You can override the port via the `PORT` environment variable or `--port` (`-p`) CLI flag (precedence: `--port` > `PORT` > `5098`). The `Host` and `Origin` allowlists automatically update to match.

```zsh
# Via environment variable
PORT=5120 ./start.command
PORT=5120 ./stop.command

# Via CLI argument
python3 app.py --port 5120
```

## Known Limitations

- **Manual Remote Control Recovery**: Terminating a background process switches that session's Remote Control off; Claude Desktop does not auto-restart it. To restore: (1) open the session in Claude Desktop, (2) send any message to respawn the process, and (3) re-enable Remote Control in the session toolbar.
- **App Process Cap (`[CliGovernor] at cap`)**: When Claude Desktop hits its concurrent process cap, opening an older session will not warm-spawn a process until idle ones are cleared; a warning banner appears at the top of the dashboard.
- **Conservative Python Subprocess Guard**: Any `python`/`python3` child process marks a session as `busy_children` to avoid interrupting active scripts (including Python-based MCP servers).
- **Silent Long-Running Tasks**: `lastActivityAt` comes from Claude Desktop session metadata; a long silent task with CPU < 5% and no shell/Python child processes could be classified as `idle`.

## Running Tests

All unit tests replace `ps`, `lsof`, `os.kill`, and `open` with mocks—no real OS processes are signaled and no external applications are opened:

```zsh
# Python syntax check
PYTHONDONTWRITEBYTECODE=1 python3 -m py_compile app.py tests/test_app.py

# Run full unit test suite
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v

# (Optional) Check frontend JS syntax with Node.js
node --check static/app.js
```

## License

This project is licensed under the [MIT License](LICENSE).
